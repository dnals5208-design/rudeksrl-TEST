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
from scripts.collect_naver_ads import (
    parse_naver_powerlink_html,
    summarize_naver_keyword,
)
from scripts.diff_and_report import (
    diff_landing_snapshot,
    diff_naver_snapshots,
    load_longevity_state,
    save_and_diff_all,
    update_longevity_state,
)
from scripts.insights import (
    classify_st_unitas_brand,
    compute_deadline_dday,
    decode_banner_title,
    is_gyung_event,
    is_noise_banner,
)
from scripts.sync_gsheet import _hyperlink, build_summary_rows, resolve_google_sheet_url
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

    def test_insights_filters_and_tracker_free_dashboard(self) -> None:
        self.assertTrue(is_noise_banner("닫기", "https://un-static.conects.com/closed.png"))
        self.assertTrue(is_noise_banner("선생님 이미지", "https://un-static.conects.com/teacher_slide1.png"))
        self.assertFalse(is_noise_banner("김건호T 티징배너", "https://static.conects.com/admin/2026-12-03/a.png"))

        self.assertTrue(is_gyung_event("https://gyung.conects.com/promotion/2026/10/khj"))
        self.assertTrue(is_gyung_event("https://event.conects.com/gyung/promotion/2026/12/kgh"))
        self.assertFalse(is_gyung_event("https://acagong.conects.com/gong/academy/promotion/2023/self_taught"))

        self.assertEqual(decode_banner_title("#", "https://example.com/%EA%B0%95%ED%95%B4%EC%A4%80.png"), "강해준.png")
        dday_str, days_left = compute_deadline_dday("~12/13", "2026-12-09")
        self.assertEqual(dday_str, "D-4 (12/13)")
        self.assertEqual(days_left, 4)

        cleaned_preview = extract_korean_preview_text(r"\x3e공단기 \x3e9급 환급 프리패스")
        self.assertNotIn("x3e", cleaned_preview)
        self.assertIn("공단기", cleaned_preview)

        creative_winner = GoogleCreative(
            creative_id="CR_W",
            advertiser_id="AR1",
            advertiser_name="(주)에스티유니타스",
            domain="conects.com",
            ad_format="VIDEO",
            first_shown_date="2026-11-01",
            last_shown_date="2026-12-09",
            longevity_days=39,
            preview_text="경단기 김중근 형사법 프리패스",
            is_gyung_related=True,
            matched_keywords=("경단기", "김중근"),
            detail_url="https://adstransparency.google.com/advertiser/AR1/creative/CR_W",
        )
        brand_label, eff_label = classify_st_unitas_brand(creative_winner)
        self.assertEqual(brand_label, "경단기 / 경찰")
        self.assertIn("30일+ 위너", eff_label)

        snap_with_trackers = LandingSnapshot(
            target_id="gyung_main",
            target_name="경단기 메인",
            kind="main",
            url="https://gyung.conects.com/",
            final_url="https://gyung.conects.com/",
            status_ok=True,
            error="",
            title="경단기",
            prices=("810,000원",),
            headlines=("경단기 환급",),
            banners=(
                BannerItem(
                    alt="김건호T 티징배너",
                    src="https://static.conects.com/admin/2026-12-03/banner.png",
                    upload_date="2026-12-03",
                ),
            ),
            ctas=(),
            events=(),
            utm_links=(),
            trackers=("BuzzvilPixel", "GA4:G-4NYE000N25"),
            abt=AbtSummary(6, 6, 1, False, (), (), ()),
        )
        rows, _spec = build_summary_rows(
            "해커스 경찰",
            "경단기",
            [snap_with_trackers],
            [creative_winner],
            3,
            "2026-12-09 16:00 KST",
            today_kst="2026-12-09",
        )
        flattened = "\n".join("\t".join(r) for r in rows)
        self.assertNotIn("GA4:", flattened)
        self.assertNotIn("BuzzvilPixel", flattened)
        self.assertIn("매체별 확인 포인트", flattened)

    def test_naver_parser_diff_banner_links_and_hyperlink(self) -> None:
        html = """
        <ol class="lst_type">
          <li data-index="1">
            <a class="lnk_tit">해커스경찰 패스 0원</a>
            <div class="ad_dsc">경찰공무원 전 강좌 무제한 수강</div>
            <span class="url">epolice.hackers.com</span>
          </li>
          <li data-index="2">
            <a class="lnk_tit">경단기 2027 프리패스</a>
            <div class="ad_dsc">최대 50만원 즉시할인</div>
            <span class="url">gyung.conects.com</span>
          </li>
        </ol>
        """
        entries = parse_naver_powerlink_html(html)
        self.assertEqual(len(entries), 2)
        snap1 = summarize_naver_keyword(
            "경찰공무원",
            "PC",
            entries,
            ("epolice.hackers",),
            ("gyung.conects", "경단기"),
            "https://ad.search.naver.com/search.naver?where=ad&query=경찰공무원",
        )
        self.assertEqual(snap1.hackers_rank, 1)
        self.assertEqual(snap1.gyung_rank, 2)

        swapped_entries = [
            parse_naver_powerlink_html(
                '<ol class="lst_type"><li data-index="1"><a class="lnk_tit">경단기 2027 프리패스</a><div class="ad_dsc">최대 50만원 즉시할인</div><span class="url">gyung.conects.com</span></li><li data-index="2"><a class="lnk_tit">해커스경찰 패스 0원</a><div class="ad_dsc">경찰공무원 전 강좌 무제한 수강</div><span class="url">epolice.hackers.com</span></li></ol>'
            )
        ][0]
        snap2 = summarize_naver_keyword(
            "경찰공무원",
            "PC",
            swapped_entries,
            ("epolice.hackers",),
            ("gyung.conects", "경단기"),
            "https://ad.search.naver.com/search.naver?where=ad&query=경찰공무원",
        )
        events = diff_naver_snapshots([snap1], [snap2], "2026-12-09 16:30 KST", had_baseline=True)
        self.assertTrue(any(e.change_type == "naver_rank_changed" for e in events))

        banners = _normalize_banners(
            [
                {
                    "alt": "김건호 이벤트",
                    "src": "https://static.conects.com/dangiadm_dangicokr/admin/2026-12-03/kgh.png",
                    "href": "javascript:site_banner_link('LINK','_blank','https://event.conects.com/gyung/promotion/2026/12/kgh_launch')",
                }
            ],
            page_url="https://gyung.conects.com/",
        )
        self.assertEqual(banners[0].link_url, "https://event.conects.com/gyung/promotion/2026/12/kgh_launch")

        self.assertEqual(
            _hyperlink("https://example.com/a (1).png", "열기 ↗"),
            '=HYPERLINK("https://example.com/a%20%281%29.png", "열기 ↗")',
        )
        self.assertEqual(_hyperlink("#gid=123", "이동 ↗"), '=HYPERLINK("#gid=123", "이동 ↗")')
        self.assertEqual(_hyperlink("javascript:void(0)"), "-")

    def test_resolve_google_sheet_url_prefers_env(self) -> None:
        import os

        old_val = os.environ.get("GOOGLE_SHEET_URL")
        try:
            os.environ["GOOGLE_SHEET_URL"] = "https://docs.google.com/spreadsheets/d/env_id/edit"
            self.assertEqual(
                resolve_google_sheet_url("https://docs.google.com/spreadsheets/d/cfg_id/edit"),
                "https://docs.google.com/spreadsheets/d/env_id/edit",
            )
            os.environ.pop("GOOGLE_SHEET_URL", None)
            self.assertEqual(
                resolve_google_sheet_url("https://docs.google.com/spreadsheets/d/cfg_id/edit"),
                "https://docs.google.com/spreadsheets/d/cfg_id/edit",
            )
        finally:
            if old_val is not None:
                os.environ["GOOGLE_SHEET_URL"] = old_val
            else:
                os.environ.pop("GOOGLE_SHEET_URL", None)


if __name__ == "__main__":
    unittest.main()
