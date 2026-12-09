from __future__ import annotations

from datetime import datetime, timedelta, timezone
from pathlib import Path
import tempfile
import unittest

from scripts.collect_google_ads import (
    compute_longevity_days,
    extract_korean_preview_text,
    match_gyung_keywords,
    parse_search_creatives_items,
)
from scripts.collect_landing import (
    SessionObservation,
    _normalize_banners,
    compute_session_hash,
    detect_experiment_cookies,
    extract_prices,
    extract_upload_date,
    is_blocked_page,
    normalize_trackers,
    normalize_url,
    summarize_abt_sessions,
)
from scripts.diff_and_report import (
    diff_landing_snapshot,
    load_longevity_state,
    save_and_diff_all,
    update_longevity_state,
)
from scripts.models import (
    AbtSummary,
    BannerItem,
    CtaItem,
    GoogleAdsConfig,
    GoogleCreative,
    LandingSnapshot,
    LandingTarget,
    MonitorConfig,
)

KST = timezone(timedelta(hours=9))


def _make_snapshot(
    target_id: str = "gyung_main",
    prices: tuple[str, ...] = ("810,000원", "1,310,000원"),
    banners: tuple[BannerItem, ...] = (
        BannerItem(
            alt="김건호T 티징배너",
            src="https://static.conects.com/dangiadm_dangicokr/admin/2026-12-03/banner.png",
            upload_date="2026-12-03",
        ),
    ),
    abt_detected: bool = False,
    variant_count: int = 1,
) -> LandingSnapshot:
    return LandingSnapshot(
        target_id=target_id,
        target_name="경단기 메인",
        kind="main",
        url="https://gyung.conects.com/",
        final_url="https://gyung.conects.com/",
        status_ok=True,
        error="",
        title="경단기",
        prices=prices,
        headlines=("경단기 환급 프리패스",),
        banners=banners,
        ctas=(CtaItem(text="프리패스 구매하기", href="https://gyung.conects.com/freepass/police_employment"),),
        events=(),
        utm_links=(),
        trackers=("GA4:G-4NYE000N25",),
        abt=AbtSummary(
            sessions_requested=6,
            sessions_succeeded=6,
            variant_count=variant_count,
            abt_detected=abt_detected,
            experiment_cookies=(),
            diff_fields=("prices",) if abt_detected else (),
            variants=(),
        ),
    )


class MonitorUnitTests(unittest.TestCase):
    def test_extract_prices_and_normalize_url(self) -> None:
        text = "수강료 1,310,000 원 / 할인가 810,000원 / 쿠폰 810,000원 / 포인트 500원"
        self.assertEqual(extract_prices(text), ("810,000원", "1,310,000원"))

        raw = "https://gyung.conects.com/freepass/police_employment?rnd=12345&utm_content=var_a&ts=999#top"
        self.assertEqual(
            normalize_url(raw),
            "https://gyung.conects.com/freepass/police_employment?utm_content=var_a",
        )

    def test_banner_upload_date_and_dedup(self) -> None:
        src = "https://static.conects.com/dangiadm_dangicokr/admin/2026-12-03/banner.png?ts=111"
        self.assertEqual(extract_upload_date(src), "2026-12-03")
        banners = _normalize_banners(
            [
                {"alt": " 김건호T   티징배너 ", "src": src},
                {"alt": "김건호T 티징배너", "src": "https://static.conects.com/dangiadm_dangicokr/admin/2026-12-03/banner.png?ts=222"},
                {"alt": "경단기", "src": "https://un-static.conects.com/header_logo_gyung.gif"},
            ]
        )
        self.assertEqual(len(banners), 1)
        self.assertEqual(banners[0].upload_date, "2026-12-03")

    def test_abt_session_detection(self) -> None:
        b1 = (BannerItem(alt="A", src="https://example.com/a.png", upload_date=""),)
        c1 = (CtaItem(text="지금 구매", href="https://example.com/buy"),)
        h1 = compute_session_hash("경단기", ("810,000원",), ("메인",), b1, c1)
        h2 = compute_session_hash("경단기", ("760,000원",), ("메인",), b1, c1)

        same_obs = [
            SessionObservation(
                dom_hash=h1,
                title="경단기",
                prices=("810,000원",),
                headlines=("메인",),
                banners=b1,
                ctas=c1,
                events=(),
                utm_links=(),
                trackers=(),
                experiment_cookies=(),
                final_url="https://gyung.conects.com/",
            )
            for _ in range(3)
        ]
        summary_single = summarize_abt_sessions(3, same_obs)
        self.assertFalse(summary_single.abt_detected)
        self.assertEqual(summary_single.variant_count, 1)

        split_obs = same_obs[:2] + [
            SessionObservation(
                dom_hash=h2,
                title="경단기",
                prices=("760,000원",),
                headlines=("메인",),
                banners=b1,
                ctas=c1,
                events=(),
                utm_links=(),
                trackers=(),
                experiment_cookies=("exp_variant",),
                final_url="https://gyung.conects.com/",
            )
        ]
        summary_split = summarize_abt_sessions(3, split_obs)
        self.assertTrue(summary_split.abt_detected)
        self.assertEqual(summary_split.variant_count, 2)
        self.assertIn("prices", summary_split.diff_fields)
        self.assertEqual(summary_split.experiment_cookies, ("exp_variant",))

    def test_trackers_and_exp_cookies(self) -> None:
        trackers = normalize_trackers(
            [
                "https://analytics.google.com/g/collect?tid=G-4NYE000N25",
                "https://cdn.hackle.io/sdk.js",
            ],
            ["_ga_4NYE000N25", "wcs_bt"],
            ["view_item"],
        )
        self.assertIn("GA4:G-4NYE000N25", trackers)
        self.assertIn("ABT:Hackle", trackers)
        self.assertIn("NaverWCS", trackers)
        self.assertIn("dataLayer:view_item", trackers)
        self.assertEqual(
            detect_experiment_cookies(["_ga", "hackle_session", "variant_id"]),
            ("hackle_session", "variant_id"),
        )

    def test_diff_idempotency_and_longevity_accumulation(self) -> None:
        old_snap = _make_snapshot()
        self.assertEqual(
            diff_landing_snapshot(old_snap, old_snap, "2026-12-09 15:00 KST"), []
        )

        new_snap = _make_snapshot(
            prices=("790,000원", "1,310,000원"),
            abt_detected=True,
            variant_count=2,
        )
        events = diff_landing_snapshot(old_snap, new_snap, "2026-12-09 15:00 KST")
        types = {e.change_type for e in events}
        self.assertIn("price_added", types)
        self.assertIn("price_removed", types)
        self.assertIn("abt_detected", types)

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            cfg = MonitorConfig(
                brand="해커스 경찰",
                competitor="경단기",
                google_sheet_url="",
                landing_targets=(
                    LandingTarget(
                        id="gyung_main",
                        name="경단기 메인",
                        url="https://gyung.conects.com/",
                        kind="main",
                        abt_sessions=1,
                    ),
                ),
                google_ads_transparency=GoogleAdsConfig(
                    advertiser_id="AR10240318330023968769",
                    advertiser_name="(주)에스티유니타스",
                    region="KR",
                    gyung_keywords=("경단기", "김중근"),
                ),
            )
            dt_day1 = datetime(2026, 12, 9, 15, 0, tzinfo=KST)
            save_and_diff_all(root, cfg, [old_snap], [], "", run_dt=dt_day1)

            # Same-day rerun with identical data -> 0 diff events
            events_day1_rerun = save_and_diff_all(
                root, cfg, [old_snap], [], "", run_dt=dt_day1
            )
            self.assertEqual(events_day1_rerun, [])

            # Day 5 run -> longevity survival_days becomes 5
            dt_day5 = datetime(2026, 12, 13, 15, 0, tzinfo=KST)
            save_and_diff_all(root, cfg, [old_snap], [], "", run_dt=dt_day5)
            state = load_longevity_state(root / "reports" / "longevity_state.json")
            banner_key = "banner::gyung_main::김건호T 티징배너"
            self.assertEqual(state[banner_key].survival_days, 5)
            self.assertEqual(state[banner_key].status, "active")

            # Also verify update_longevity_state directly marks missing items inactive
            state2 = update_longevity_state(state, [_make_snapshot(banners=())], [], "2026-12-14")
            self.assertEqual(state2[banner_key].status, "inactive")

    def test_google_ads_parsing_and_keyword_tagging(self) -> None:
        cfg = GoogleAdsConfig(
            advertiser_id="AR10240318330023968769",
            advertiser_name="(주)에스티유니타스",
            region="KR",
            gyung_keywords=("경단기", "김중근"),
        )
        js_body = 'fletchCallback("경단기 김중근 형사법 프리패스 최대 50만원 할인");'
        preview = extract_korean_preview_text(js_body)
        self.assertIn("경단기", preview)
        matched, kws = match_gyung_keywords(preview, cfg.gyung_keywords)
        self.assertTrue(matched)
        self.assertEqual(kws, ("경단기", "김중근"))

        items = [
            {
                "1": "AR10240318330023968769",
                "2": "CR111",
                "3": {"1": {"4": "https://displayads-formats.googleusercontent.com/ads/preview/content.js?creativeId=999"}},
                "4": 1,
                "6": {"1": "1767225600"},
                "7": {"1": "1767657600"},
                "12": "(주)에스티유니타스",
                "14": "conects.com",
            }
        ]
        creatives = parse_search_creatives_items(items, {"999": preview}, cfg)
        self.assertEqual(len(creatives), 1)
        self.assertIsInstance(creatives[0], GoogleCreative)
        self.assertEqual(creatives[0].ad_format, "TEXT")
        self.assertTrue(creatives[0].is_gyung_related)
        self.assertEqual(
            compute_longevity_days(creatives[0].first_shown_date, creatives[0].last_shown_date),
            creatives[0].longevity_days,
        )

    def test_blocked_page_detection_and_skip_landing_preservation(self) -> None:
        self.assertTrue(is_blocked_page(403, "403 Forbidden", "403 Forbidden"))
        self.assertTrue(is_blocked_page(200, "Access Denied", "CloudFront blocked"))
        self.assertFalse(is_blocked_page(200, "경단기", "정상 페이지 내용입니다. " * 40))

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            cfg = MonitorConfig(
                brand="해커스 경찰",
                competitor="경단기",
                google_sheet_url="",
                landing_targets=(
                    LandingTarget(
                        id="gyung_main",
                        name="경단기 메인",
                        url="https://gyung.conects.com/",
                        kind="main",
                        abt_sessions=1,
                    ),
                ),
                google_ads_transparency=GoogleAdsConfig(
                    advertiser_id="AR10240318330023968769",
                    advertiser_name="(주)에스티유니타스",
                    region="KR",
                    gyung_keywords=("경단기",),
                ),
            )
            snap = _make_snapshot()
            dt1 = datetime(2026, 12, 9, 15, 0, tzinfo=KST)
            save_and_diff_all(root, cfg, [snap], [], "", run_dt=dt1)
            snap_file = root / "snapshots" / "landing" / "gyung_main.json"
            original_content = snap_file.read_text(encoding="utf-8")

            # Simulate --only google_ads on day 2: landing snapshot & landing longevity stay untouched
            dt2 = datetime(2026, 12, 10, 15, 0, tzinfo=KST)
            creative = GoogleCreative(
                creative_id="CR1",
                advertiser_id="AR10240318330023968769",
                advertiser_name="(주)에스티유니타스",
                domain="conects.com",
                ad_format="TEXT",
                first_shown_date="2026-12-01",
                last_shown_date="2026-12-10",
                longevity_days=10,
                preview_text="경단기",
                is_gyung_related=True,
                matched_keywords=("경단기",),
                detail_url="https://adstransparency.google.com/advertiser/AR10240318330023968769/creative/CR1?region=KR",
            )
            save_and_diff_all(
                root,
                cfg,
                [snap],
                [creative],
                "",
                run_dt=dt2,
                skip_landing_diff=True,
            )
            self.assertEqual(snap_file.read_text(encoding="utf-8"), original_content)
            state = load_longevity_state(root / "reports" / "longevity_state.json")
            self.assertEqual(state["banner::gyung_main::김건호T 티징배너"].last_seen_date, "2026-12-09")
            self.assertEqual(state["banner::gyung_main::김건호T 티징배너"].survival_days, 1)
            self.assertEqual(state["gads::CR1"].survival_days, 10)


if __name__ == "__main__":
    unittest.main()
