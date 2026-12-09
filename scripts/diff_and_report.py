from __future__ import annotations

from datetime import datetime, timedelta, timezone
import json
from pathlib import Path
from typing import Mapping, Sequence

from scripts.insights import (
    classify_st_unitas_brand,
    compute_deadline_dday,
    decode_banner_title,
    is_gyung_event,
    is_noise_banner,
)
from scripts.models import (
    DiffEvent,
    GoogleAdsConfig,
    GoogleCreative,
    LandingSnapshot,
    LongevityRecord,
    MonitorConfig,
    write_canonical_json,
)

KST = timezone(timedelta(hours=9))


def now_kst() -> datetime:
    return datetime.now(tz=KST)


def _date_diff_days(start_date: str, end_date: str) -> int:
    try:
        d1 = datetime.strptime(start_date, "%Y-%m-%d").date()
        d2 = datetime.strptime(end_date, "%Y-%m-%d").date()
        return max(1, (d2 - d1).days + 1)
    except ValueError:
        return 1


def load_landing_snapshot(path: Path) -> LandingSnapshot | None:
    if not path.exists():
        return None
    raw = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(raw, Mapping):
        return None
    return LandingSnapshot.from_dict(raw)


def load_google_creatives(path: Path) -> list[GoogleCreative]:
    if not path.exists():
        return []
    raw = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(raw, Mapping):
        return []
    items = raw.get("creatives", [])
    if not isinstance(items, list):
        return []
    return [GoogleCreative.from_dict(x) for x in items if isinstance(x, Mapping)]


def diff_landing_snapshot(
    old: LandingSnapshot | None,
    new: LandingSnapshot,
    timestamp_kst: str,
) -> list[DiffEvent]:
    if not new.status_ok:
        return [
            DiffEvent(
                timestamp_kst=timestamp_kst,
                source="landing",
                target_id=new.target_id,
                change_type="collection_error",
                summary=f"[{new.target_name}] 수집 실패: {new.error[:180]}",
            )
        ]

    if old is None:
        return [
            DiffEvent(
                timestamp_kst=timestamp_kst,
                source="landing",
                target_id=new.target_id,
                change_type="baseline_initialized",
                summary=(
                    f"[{new.target_name}] 초기 스냅샷 구축 "
                    f"(가격 {len(new.prices)}건, 배너 {len(new.banners)}건, 이벤트 {len(new.events)}건)"
                ),
            )
        ]

    events: list[DiffEvent] = []

    old_prices = set(old.prices)
    new_prices = set(new.prices)
    for p in sorted(new_prices - old_prices):
        events.append(
            DiffEvent(
                timestamp_kst=timestamp_kst,
                source="landing",
                target_id=new.target_id,
                change_type="price_added",
                summary=f"[{new.target_name}] 신규 가격 표기: {p}",
                after=p,
            )
        )
    for p in sorted(old_prices - new_prices):
        events.append(
            DiffEvent(
                timestamp_kst=timestamp_kst,
                source="landing",
                target_id=new.target_id,
                change_type="price_removed",
                summary=f"[{new.target_name}] 가격 표기 제거: {p}",
                before=p,
            )
        )

    old_banners = {(b.alt, b.src): b for b in old.banners}
    new_banners = {(b.alt, b.src): b for b in new.banners}
    for key in sorted(set(new_banners) - set(old_banners)):
        b = new_banners[key]
        label = b.alt or b.src.rsplit("/", 1)[-1]
        events.append(
            DiffEvent(
                timestamp_kst=timestamp_kst,
                source="landing",
                target_id=new.target_id,
                change_type="banner_added",
                summary=f"[{new.target_name}] 신규 배너: {label}",
                after=b.src,
            )
        )
    for key in sorted(set(old_banners) - set(new_banners)):
        b = old_banners[key]
        label = b.alt or b.src.rsplit("/", 1)[-1]
        events.append(
            DiffEvent(
                timestamp_kst=timestamp_kst,
                source="landing",
                target_id=new.target_id,
                change_type="banner_removed",
                summary=f"[{new.target_name}] 배너 종료/변경: {label}",
                before=b.src,
            )
        )

    old_events = {e.url: e for e in old.events}
    new_events = {e.url: e for e in new.events}
    for url in sorted(set(new_events) - set(old_events)):
        ev = new_events[url]
        events.append(
            DiffEvent(
                timestamp_kst=timestamp_kst,
                source="landing",
                target_id=new.target_id,
                change_type="event_added",
                summary=f"[{new.target_name}] 신규 이벤트: {ev.title}",
                after=ev.url,
            )
        )
    for url in sorted(set(old_events) - set(new_events)):
        ev = old_events[url]
        events.append(
            DiffEvent(
                timestamp_kst=timestamp_kst,
                source="landing",
                target_id=new.target_id,
                change_type="event_removed",
                summary=f"[{new.target_name}] 이벤트 종료: {ev.title}",
                before=ev.url,
            )
        )

    old_ctas = {(c.text, c.href) for c in old.ctas}
    new_ctas = {(c.text, c.href) for c in new.ctas}
    for text, href in sorted(new_ctas - old_ctas):
        events.append(
            DiffEvent(
                timestamp_kst=timestamp_kst,
                source="landing",
                target_id=new.target_id,
                change_type="cta_added",
                summary=f"[{new.target_name}] CTA 추가: {text}",
                after=href,
            )
        )
    for text, href in sorted(old_ctas - new_ctas):
        events.append(
            DiffEvent(
                timestamp_kst=timestamp_kst,
                source="landing",
                target_id=new.target_id,
                change_type="cta_removed",
                summary=f"[{new.target_name}] CTA 제거: {text}",
                before=href,
            )
        )

    old_headlines = set(old.headlines)
    new_headlines = set(new.headlines)
    added_hl = sorted(new_headlines - old_headlines)
    removed_hl = sorted(old_headlines - new_headlines)
    if added_hl or removed_hl:
        events.append(
            DiffEvent(
                timestamp_kst=timestamp_kst,
                source="landing",
                target_id=new.target_id,
                change_type="headline_changed",
                summary=(
                    f"[{new.target_name}] 헤드라인/카피 변동 "
                    f"(+{len(added_hl)} / -{len(removed_hl)})"
                ),
                before=" | ".join(removed_hl[:5]),
                after=" | ".join(added_hl[:5]),
            )
        )

    if new.abt.abt_detected and (
        not old.abt.abt_detected
        or old.abt.variant_count != new.abt.variant_count
        or old.abt.diff_fields != new.abt.diff_fields
    ):
        events.append(
            DiffEvent(
                timestamp_kst=timestamp_kst,
                source="landing",
                target_id=new.target_id,
                change_type="abt_detected",
                summary=(
                    f"[{new.target_name}] 클라이언트 사이드 ABT 분기 감지 "
                    f"(변형 {new.abt.variant_count}종, 차이: {', '.join(new.abt.diff_fields)})"
                ),
                after=json.dumps([v.to_dict() for v in new.abt.variants], ensure_ascii=False),
            )
        )

    return events


def diff_google_creatives(
    old: Sequence[GoogleCreative],
    new: Sequence[GoogleCreative],
    error: str,
    timestamp_kst: str,
    had_baseline: bool,
) -> list[DiffEvent]:
    if not new and error:
        return [
            DiffEvent(
                timestamp_kst=timestamp_kst,
                source="google_ads",
                target_id="st_unitas",
                change_type="collection_error",
                summary=f"[구글 광고 투명성 센터] 수집 실패: {error[:180]}",
            )
        ]

    if not had_baseline:
        return [
            DiffEvent(
                timestamp_kst=timestamp_kst,
                source="google_ads",
                target_id="st_unitas",
                change_type="baseline_initialized",
                summary=f"[구글 광고 투명성 센터] 초기 스냅샷 구축 (소재 {len(new)}건)",
            )
        ]

    old_map = {c.creative_id: c for c in old}
    new_map = {c.creative_id: c for c in new}
    events: list[DiffEvent] = []

    for cid in sorted(set(new_map) - set(old_map)):
        c = new_map[cid]
        tag = " [경단기 추정]" if c.is_gyung_related else ""
        events.append(
            DiffEvent(
                timestamp_kst=timestamp_kst,
                source="google_ads",
                target_id="st_unitas",
                change_type="gads_creative_added",
                summary=f"[구글 광고{tag}] 신규 소재 {cid} ({c.ad_format}): {c.preview_text[:80]}",
                after=c.detail_url,
            )
        )

    for cid in sorted(set(old_map) - set(new_map)):
        c = old_map[cid]
        events.append(
            DiffEvent(
                timestamp_kst=timestamp_kst,
                source="google_ads",
                target_id="st_unitas",
                change_type="gads_creative_removed",
                summary=f"[구글 광고] 노출 목록에서 제외 {cid} ({c.ad_format})",
                before=c.detail_url,
            )
        )

    return events


def load_longevity_state(path: Path) -> dict[str, LongevityRecord]:
    if not path.exists():
        return {}
    raw = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(raw, Mapping):
        return {}
    records: dict[str, LongevityRecord] = {}
    for key, val in raw.items():
        if isinstance(val, Mapping):
            records[str(key)] = LongevityRecord.from_dict(val)
    return records


def update_longevity_state(
    existing: Mapping[str, LongevityRecord],
    landings: Sequence[LandingSnapshot],
    creatives: Sequence[GoogleCreative],
    today_kst: str,
    skip_landing: bool = False,
    skip_gads: bool = False,
) -> dict[str, LongevityRecord]:
    updated: dict[str, LongevityRecord] = {}
    for k, v in existing.items():
        if (skip_landing and v.category != "google_ad") or (
            skip_gads and v.category == "google_ad"
        ):
            updated[k] = v
        else:
            updated[k] = LongevityRecord(
                key=v.key,
                category=v.category,
                target_id=v.target_id,
                label=v.label,
                detail_url=v.detail_url,
                first_seen_date=v.first_seen_date,
                last_seen_date=v.last_seen_date,
                survival_days=v.survival_days,
                status="inactive",
            )

    def mark_active(
        key: str, category: str, target_id: str, label: str, detail_url: str,
        override_first: str = "", override_last: str = "", override_days: int = 0
    ) -> None:
        prev = updated.get(key)
        first_seen = override_first or (prev.first_seen_date if prev else today_kst)
        last_seen = override_last or today_kst
        days = override_days or _date_diff_days(first_seen, last_seen)
        updated[key] = LongevityRecord(
            key=key,
            category=category,
            target_id=target_id,
            label=label,
            detail_url=detail_url,
            first_seen_date=first_seen,
            last_seen_date=last_seen,
            survival_days=days,
            status="active",
        )

    if not skip_landing:
        for snap in landings:
            if not snap.status_ok:
                # Keep previous active status for targets that temporarily errored
                for k, v in existing.items():
                    if v.target_id == snap.target_id and v.status == "active":
                        updated[k] = v
                continue
            for b in snap.banners:
                label = b.alt or b.src.rsplit("/", 1)[-1]
                key = f"banner::{snap.target_id}::{b.alt or b.src}"
                mark_active(key, "banner", snap.target_id, label, b.src)
            for ev in snap.events:
                key = f"event::{ev.url}"
                mark_active(key, "event", snap.target_id, ev.title, ev.url)
            for price in snap.prices:
                key = f"price::{snap.target_id}::{price}"
                mark_active(key, "price", snap.target_id, price, snap.url)

    if not skip_gads:
        for c in creatives:
            key = f"gads::{c.creative_id}"
            label = c.preview_text[:100] if c.preview_text else f"{c.ad_format} ({c.domain})"
            mark_active(
                key,
                "google_ad",
                "st_unitas",
                label,
                c.detail_url,
                override_first=c.first_shown_date or today_kst,
                override_last=c.last_shown_date or today_kst,
                override_days=c.longevity_days or 1,
            )

    return {k: updated[k] for k in sorted(updated)}


def append_change_log(path: Path, events: Sequence[DiffEvent]) -> None:
    if not events:
        return
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a", encoding="utf-8") as f:
        for ev in events:
            f.write(json.dumps(ev.to_dict(), ensure_ascii=False, sort_keys=True) + "\n")


def load_recent_change_log(path: Path, limit: int = 30) -> list[DiffEvent]:
    if not path.exists():
        return []
    lines = [ln.strip() for ln in path.read_text(encoding="utf-8").splitlines() if ln.strip()]
    parsed: list[DiffEvent] = []
    for ln in lines[-limit:]:
        raw = json.loads(ln)
        if isinstance(raw, Mapping):
            parsed.append(DiffEvent.from_dict(raw))
    parsed.reverse()
    return parsed


def build_latest_report(
    config: MonitorConfig,
    landings: Sequence[LandingSnapshot],
    creatives: Sequence[GoogleCreative],
    longevity: Mapping[str, LongevityRecord],
    recent_events: Sequence[DiffEvent],
    today_kst: str,
) -> str:
    last_change_ts = recent_events[0].timestamp_kst if recent_events else today_kst
    cutoff_14d = (
        datetime.strptime(today_kst, "%Y-%m-%d").date() - timedelta(days=14)
    ).strftime("%Y-%m-%d")

    recent_banners: list[tuple[str, str, str, str]] = []
    urgent_events: list[tuple[str, str, str, str]] = []
    seen_banners: set[str] = set()
    seen_events: set[str] = set()

    for snap in landings:
        for b in snap.banners:
            if is_noise_banner(b.alt, b.src):
                continue
            title = decode_banner_title(b.alt, b.src)
            if b.upload_date >= cutoff_14d and b.src not in seen_banners:
                seen_banners.add(b.src)
                recent_banners.append((b.upload_date, snap.target_name, title, b.src))
        for ev in snap.events:
            if not is_gyung_event(ev.url) or ev.url in seen_events:
                continue
            seen_events.add(ev.url)
            dday_label, days_left = compute_deadline_dday(ev.deadline, today_kst)
            if days_left is not None and days_left <= 14:
                urgent_events.append((dday_label, snap.target_name, ev.title, ev.url))

    lines: list[str] = [
        f"# {config.competitor} 경쟁사 모니터링 리포트 ({config.brand} 의사결정용)",
        "",
        f"- **기준일 (KST):** {today_kst} (최근 변동 감지: {last_change_ts})",
        f"- **감시 현황:** 경단기 {sum(1 for s in landings if s.status_ok)}/{len(landings)}개 페이지 정상 · 구글 광고 {len(creatives)}건",
        "",
        "## 0. 해커스 경찰 마케터 핵심 체크포인트",
        "",
        f"- **최근 14일 신규 배너 ({len(recent_banners)}건):** 경단기가 현재 광고·메인 노출을 집중하는 신규 강사/프로모션입니다.",
        f"- **마감 임박 이벤트 ({len(urgent_events)}건):** D-14 이내 종료 예정 이벤트로, 마감 직후 대체 프로모션 여부를 체크하세요.",
        "- **가격·ABT 변동:** 아래 가격표 및 ABT 분기 감지 여부를 보고 해커스 경찰 동급 프리패스 가격/혜택 갭을 점검하세요.",
        "",
    ]

    if urgent_events or recent_banners:
        lines.append("| 구분 | 시점/마감 | 페이지 | 내용 |")
        lines.append("| --- | --- | --- | --- |")
        for dday_label, tname, title, url in urgent_events[:10]:
            lines.append(f"| ⏰ 마감임박 | {dday_label} | {tname} | [{title}]({url}) |")
        for up_date, tname, title, src in sorted(recent_banners, reverse=True)[:10]:
            lines.append(f"| 🔥 신규배너 | {up_date} | {tname} | [{title}]({src}) |")
        lines.append("")

    lines.extend(["## 1. 최근 변경 이력 (Git Diff 요약)", ""])
    if recent_events:
        lines.append("| 시각(KST) | 대상 | 유형 | 요약 |")
        lines.append("| --- | --- | --- | --- |")
        for ev in recent_events[:15]:
            lines.append(
                f"| {ev.timestamp_kst} | {ev.target_id} | `{ev.change_type}` | {ev.summary} |"
            )
    else:
        lines.append("- 기록된 변경 이력이 아직 없습니다.")

    lines.extend(["", "## 2. 경단기 상품별 가격대 & A/B 테스트 현황", ""])
    lines.append("| 페이지 | 최저가~최고가 | 노출 가격 | A/B 테스트 | 상태 |")
    lines.append("| --- | --- | --- | --- | --- |")
    for snap in landings:
        price_range = f"{snap.prices[0]} ~ {snap.prices[-1]}" if snap.prices else "-"
        prices_str = ", ".join(snap.prices[:6]) if snap.prices else "-"
        abt_str = (
            f"진행중 ({snap.abt.variant_count}안: {', '.join(snap.abt.diff_fields)})"
            if snap.abt.abt_detected
            else "단일안"
        )
        status_str = "정상" if snap.status_ok else f"오류: {snap.error[:60]}"
        lines.append(
            f"| [{snap.target_name}]({snap.url}) | {price_range} | {prices_str} | {abt_str} | {status_str} |"
        )

    lines.extend(["", "## 3. 경단기 주요 배너 & 이벤트 (노이즈 제외 · 생존일수)", ""])
    lines.append("| 구분 | 페이지 | 캠페인 · 이벤트명 | 업로드·마감 | 최초관측 | 생존일수 |")
    lines.append("| --- | --- | --- | --- | --- | --- |")
    for snap in landings:
        for b in snap.banners:
            if is_noise_banner(b.alt, b.src):
                continue
            key = f"banner::{snap.target_id}::{b.alt or b.src}"
            rec = longevity.get(key)
            first_d = rec.first_seen_date if rec else today_kst
            days = rec.survival_days if rec else 1
            title = decode_banner_title(b.alt, b.src)
            lines.append(
                f"| 배너 | {snap.target_name} | [{title}]({b.src}) | {b.upload_date or '-'} | {first_d} | {days}일 |"
            )
        for ev in snap.events:
            if not is_gyung_event(ev.url):
                continue
            key = f"event::{ev.url}"
            rec = longevity.get(key)
            first_d = rec.first_seen_date if rec else today_kst
            days = rec.survival_days if rec else 1
            dday_label, _ = compute_deadline_dday(ev.deadline, today_kst)
            lines.append(
                f"| 이벤트 | {snap.target_name} | [{ev.title}]({ev.url}) | {dday_label or '-'} | {first_d} | {days}일 |"
            )

    lines.extend(["", "## 4. 에스티유니타스 구글 광고 (효율 위너 판별)", ""])
    lines.append("| 브랜드 분류 | 효율 판정 | 포맷 | 최초노출 | 최근노출 | 생존일수 | 문구(프리뷰 추출) |")
    lines.append("| --- | --- | --- | --- | --- | --- | --- |")
    sorted_creatives = sorted(
        creatives,
        key=lambda c: (
            -int(bool(c.preview_text.strip())),
            -int(c.is_gyung_related),
            -c.longevity_days,
            c.creative_id,
        ),
    )
    for c in sorted_creatives[:20]:
        brand_label, eff_label = classify_st_unitas_brand(c)
        snippet = (c.preview_text[:70] + "...") if len(c.preview_text) > 70 else (c.preview_text or "-")
        snippet = snippet.replace("|", "/")
        lines.append(
            f"| {brand_label} | {eff_label} | {c.ad_format} | "
            f"{c.first_shown_date or '-'} | {c.last_shown_date or '-'} | {c.longevity_days}일 | [{snippet}]({c.detail_url}) |"
        )

    return "\n".join(lines) + "\n"


def save_and_diff_all(
    repo_root: Path,
    config: MonitorConfig,
    landings: Sequence[LandingSnapshot],
    creatives: Sequence[GoogleCreative],
    gads_error: str,
    run_dt: datetime | None = None,
    skip_landing_diff: bool = False,
    skip_gads_diff: bool = False,
) -> list[DiffEvent]:
    current_dt = run_dt or now_kst()
    today_kst = current_dt.strftime("%Y-%m-%d")
    timestamp_kst = current_dt.strftime("%Y-%m-%d %H:%M KST")

    snapshots_dir = repo_root / "snapshots"
    landing_dir = snapshots_dir / "landing"
    gads_path = snapshots_dir / "google_ads" / "st_unitas_creatives.json"
    reports_dir = repo_root / "reports"
    longevity_path = reports_dir / "longevity_state.json"
    change_log_path = reports_dir / "change_log.jsonl"
    report_md_path = reports_dir / "LATEST_REPORT.md"

    all_events: list[DiffEvent] = []
    effective_landings: list[LandingSnapshot] = []

    if skip_landing_diff:
        effective_landings = list(landings)
    else:
        for snap in landings:
            snap_path = landing_dir / f"{snap.target_id}.json"
            old_snap = load_landing_snapshot(snap_path)
            events = diff_landing_snapshot(old_snap, snap, timestamp_kst)
            all_events.extend(events)

            if snap.status_ok:
                write_canonical_json(snap_path, snap.to_dict())
                effective_landings.append(snap)
            elif old_snap is not None:
                effective_landings.append(old_snap)
            else:
                effective_landings.append(snap)

    had_gads_baseline = gads_path.exists()
    old_creatives = load_google_creatives(gads_path)
    if skip_gads_diff:
        effective_creatives = list(creatives) if creatives else old_creatives
    else:
        gads_events = diff_google_creatives(
            old_creatives, creatives, gads_error, timestamp_kst, had_gads_baseline
        )
        all_events.extend(gads_events)

        effective_creatives = list(creatives)
        if creatives or (not gads_error and not had_gads_baseline):
            gads_payload = {
                "advertiser_id": config.google_ads_transparency.advertiser_id,
                "advertiser_name": config.google_ads_transparency.advertiser_name,
                "region": config.google_ads_transparency.region,
                "creatives": [c.to_dict() for c in creatives],
            }
            write_canonical_json(gads_path, gads_payload)
        elif old_creatives:
            effective_creatives = old_creatives

    existing_longevity = load_longevity_state(longevity_path)
    new_longevity = update_longevity_state(
        existing_longevity,
        effective_landings,
        effective_creatives,
        today_kst,
        skip_landing=skip_landing_diff,
        skip_gads=skip_gads_diff,
    )
    write_canonical_json(
        longevity_path,
        {k: v.to_dict() for k, v in new_longevity.items()},
    )

    append_change_log(change_log_path, all_events)
    recent_events = load_recent_change_log(change_log_path, limit=30)

    report_md = build_latest_report(
        config=config,
        landings=effective_landings,
        creatives=effective_creatives,
        longevity=new_longevity,
        recent_events=recent_events,
        today_kst=today_kst,
    )
    reports_dir.mkdir(parents=True, exist_ok=True)
    if not report_md_path.exists() or report_md_path.read_text(encoding="utf-8") != report_md:
        report_md_path.write_text(report_md, encoding="utf-8")

    return all_events
