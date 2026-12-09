from __future__ import annotations

from datetime import datetime, timedelta, timezone
import json
import os
from pathlib import Path
import sys
from typing import Sequence

from google.oauth2.service_account import Credentials
import gspread

REPO_ROOT = Path(__file__).resolve().parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from scripts.diff_and_report import (
    load_google_creatives,
    load_landing_snapshot,
    load_longevity_state,
    load_recent_change_log,
)
from scripts.models import GoogleCreative, LandingSnapshot, LongevityRecord, load_monitor_config

KST = timezone(timedelta(hours=9))
SCOPES = (
    "https://www.googleapis.com/auth/spreadsheets",
    "https://www.googleapis.com/auth/drive",
)


def _load_credentials() -> Credentials | None:
    raw_json = os.environ.get("GOOGLE_SERVICE_ACCOUNT_JSON", "").strip()
    if raw_json:
        info = json.loads(raw_json)
        if not isinstance(info, dict):
            raise ValueError("GOOGLE_SERVICE_ACCOUNT_JSON must decode to a JSON object")
        return Credentials.from_service_account_info(info, scopes=SCOPES)

    file_path = os.environ.get("GOOGLE_SERVICE_ACCOUNT_FILE", "").strip()
    if file_path:
        path = Path(file_path)
        if not path.exists():
            raise FileNotFoundError(f"Service account file not found: {path}")
        return Credentials.from_service_account_file(str(path), scopes=SCOPES)

    return None


def _get_or_create_worksheet(
    spreadsheet: gspread.Spreadsheet, title: str, rows: int, cols: int
) -> gspread.Worksheet:
    try:
        ws = spreadsheet.worksheet(title)
        if ws.row_count < rows or ws.col_count < cols:
            ws.resize(rows=max(ws.row_count, rows), cols=max(ws.col_count, cols))
        return ws
    except gspread.WorksheetNotFound:
        return spreadsheet.add_worksheet(title=title, rows=max(rows, 100), cols=max(cols, 10))


def _write_table(
    spreadsheet: gspread.Spreadsheet, title: str, rows: Sequence[Sequence[str | int]]
) -> int:
    safe_rows = [[str(cell) if not isinstance(cell, int) else cell for cell in row] for row in rows]
    max_cols = max((len(r) for r in safe_rows), default=1)
    ws = _get_or_create_worksheet(spreadsheet, title, len(safe_rows) + 10, max_cols)
    ws.clear()
    if safe_rows:
        ws.update(values=safe_rows, range_name="A1")
    return len(safe_rows)


def build_summary_rows(
    brand: str,
    competitor: str,
    landings: Sequence[LandingSnapshot],
    creatives: Sequence[GoogleCreative],
    recent_events_count: int,
    updated_kst: str,
) -> list[list[str]]:
    abt_pages = [s.target_name for s in landings if s.abt.abt_detected]
    gyung_ads = [c for c in creatives if c.is_gyung_related]
    rows: list[list[str]] = [
        ["항목", "값", "비고"],
        ["모니터링 기준", f"{brand} vs {competitor}", "경단기 경쟁사 자동 추적"],
        ["마지막 동기화 (KST)", updated_kst, "GitHub Actions / 로컬 실행"],
        ["감시 페이지 수", f"{sum(1 for s in landings if s.status_ok)} / {len(landings)}", "정상 수집 / 전체"],
        ["ABT 분기 감지 페이지", ", ".join(abt_pages) if abt_pages else "없음", "다중 클린 세션 기준"],
        ["구글 광고 투명성 소재", f"{len(creatives)}건 (경단기 관련 {len(gyung_ads)}건)", "(주)에스티유니타스 기준"],
        ["누적 변경 이력(최근 조회)", f"{recent_events_count}건", "변경이력 탭 참조"],
        [],
        ["페이지", "상태", "주요 가격(최대 6개)", "배너 수", "이벤트 수", "ABT 변형수", "트래커"],
    ]
    for snap in landings:
        rows.append(
            [
                snap.target_name,
                "정상" if snap.status_ok else f"오류: {snap.error[:60]}",
                ", ".join(snap.prices[:6]) if snap.prices else "-",
                str(len(snap.banners)),
                str(len(snap.events)),
                str(snap.abt.variant_count),
                ", ".join(snap.trackers[:6]) if snap.trackers else "-",
            ]
        )
    return rows


def build_banner_event_rows(
    landings: Sequence[LandingSnapshot],
    longevity: dict[str, LongevityRecord],
) -> list[list[str]]:
    rows: list[list[str]] = [
        ["구분", "페이지", "제목/ALT", "업로드일/마감일", "최초관측일", "최근관측일", "생존일수", "상태", "URL"]
    ]
    for snap in landings:
        for b in snap.banners:
            key = f"banner::{snap.target_id}::{b.alt or b.src}"
            rec = longevity.get(key)
            rows.append(
                [
                    "배너",
                    snap.target_name,
                    b.alt or b.src.rsplit("/", 1)[-1],
                    b.upload_date or "-",
                    rec.first_seen_date if rec else "-",
                    rec.last_seen_date if rec else "-",
                    str(rec.survival_days) if rec else "1",
                    rec.status if rec else "active",
                    b.src,
                ]
            )
        for ev in snap.events:
            key = f"event::{ev.url}"
            rec = longevity.get(key)
            rows.append(
                [
                    "이벤트",
                    snap.target_name,
                    ev.title,
                    ev.deadline or "-",
                    rec.first_seen_date if rec else "-",
                    rec.last_seen_date if rec else "-",
                    str(rec.survival_days) if rec else "1",
                    rec.status if rec else "active",
                    ev.url,
                ]
            )
    return rows


def build_price_cta_rows(landings: Sequence[LandingSnapshot]) -> list[list[str]]:
    rows: list[list[str]] = [["페이지", "구분", "내용", "링크/비고"]]
    for snap in landings:
        for price in snap.prices:
            rows.append([snap.target_name, "가격", price, snap.url])
        for cta in snap.ctas:
            rows.append([snap.target_name, "CTA", cta.text, cta.href])
        for hl in snap.headlines[:15]:
            rows.append([snap.target_name, "헤드라인", hl, snap.url])
    return rows


def build_google_ads_rows(creatives: Sequence[GoogleCreative]) -> list[list[str]]:
    rows: list[list[str]] = [
        ["소재ID", "포맷", "경단기추정", "최초노출일", "최근노출일", "생존일수", "문구추출", "상세링크"]
    ]
    ordered = sorted(
        creatives,
        key=lambda c: (-int(c.is_gyung_related), -c.longevity_days, c.creative_id),
    )
    for c in ordered:
        rows.append(
            [
                c.creative_id,
                c.ad_format,
                ", ".join(c.matched_keywords) if c.is_gyung_related else "-",
                c.first_shown_date or "-",
                c.last_shown_date or "-",
                str(c.longevity_days),
                c.preview_text or "-",
                c.detail_url,
            ]
        )
    return rows


def sync_to_google_sheet(repo_root: Path) -> int:
    creds = _load_credentials()
    if creds is None:
        print(
            "[WARN] GOOGLE_SERVICE_ACCOUNT_JSON / GOOGLE_SERVICE_ACCOUNT_FILE not set. "
            "Skipping Google Sheet sync."
        )
        return 0

    config = load_monitor_config(repo_root / "targets.yaml")
    if not config.google_sheet_url:
        print("[WARN] google_sheet_url is empty in targets.yaml. Skipping sync.")
        return 0

    landings: list[LandingSnapshot] = []
    for target in config.landing_targets:
        snap = load_landing_snapshot(repo_root / "snapshots" / "landing" / f"{target.id}.json")
        if snap is not None:
            landings.append(snap)

    creatives = load_google_creatives(
        repo_root / "snapshots" / "google_ads" / "st_unitas_creatives.json"
    )
    longevity = load_longevity_state(repo_root / "reports" / "longevity_state.json")
    recent_events = load_recent_change_log(repo_root / "reports" / "change_log.jsonl", limit=200)

    updated_kst = datetime.now(tz=KST).strftime("%Y-%m-%d %H:%M KST")

    client = gspread.authorize(creds)
    spreadsheet = client.open_by_url(config.google_sheet_url)

    summary_rows = build_summary_rows(
        config.brand, config.competitor, landings, creatives, len(recent_events), updated_kst
    )
    banner_rows = build_banner_event_rows(landings, longevity)
    price_rows = build_price_cta_rows(landings)
    gads_rows = build_google_ads_rows(creatives)
    changelog_rows: list[list[str]] = [
        ["시각(KST)", "출처", "대상", "유형", "요약", "변경전", "변경후"]
    ]
    for ev in recent_events:
        changelog_rows.append(
            [ev.timestamp_kst, ev.source, ev.target_id, ev.change_type, ev.summary, ev.before, ev.after]
        )

    counts = {
        "시트1": _write_table(spreadsheet, "시트1", summary_rows),
        "배너_이벤트": _write_table(spreadsheet, "배너_이벤트", banner_rows),
        "가격_CTA": _write_table(spreadsheet, "가격_CTA", price_rows),
        "구글광고": _write_table(spreadsheet, "구글광고", gads_rows),
        "변경이력": _write_table(spreadsheet, "변경이력", changelog_rows),
    }
    print(f"[DONE] Synced Google Sheet '{spreadsheet.title}': {counts}")
    return 0


def main() -> int:
    return sync_to_google_sheet(REPO_ROOT)


if __name__ == "__main__":
    raise SystemExit(main())
