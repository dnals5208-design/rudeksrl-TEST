from __future__ import annotations

from dataclasses import dataclass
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
from scripts.insights import (
    classify_st_unitas_brand,
    compute_deadline_dday,
    decode_banner_title,
    is_gyung_event,
    is_noise_banner,
    is_noise_headline,
)
from scripts.models import (
    DiffEvent,
    GoogleCreative,
    LandingSnapshot,
    LongevityRecord,
    load_monitor_config,
)

KST = timezone(timedelta(hours=9))
SCOPES = (
    "https://www.googleapis.com/auth/spreadsheets",
    "https://www.googleapis.com/auth/drive",
)

TAB_DASHBOARD = "📊 종합_판단가이드"
TAB_PROMO = "🔥 프로모션_배너"
TAB_PRICING = "💰 가격_상품비교"
TAB_CHANGES_ADS = "📢 변경이력_구글광고"
LEGACY_TABS = ("시트1", "배너_이벤트", "가격_CTA", "구글광고", "변경이력")

CHANGE_TYPE_KO: dict[str, str] = {
    "baseline_initialized": "초기 기준선 저장",
    "price_added": "신규 가격 추가",
    "price_removed": "기존 가격 제거",
    "banner_added": "신규 배너 등록",
    "banner_removed": "기존 배너 종료",
    "event_added": "신규 이벤트 오픈",
    "event_removed": "이벤트 종료",
    "cta_added": "CTA 버튼 추가",
    "cta_removed": "CTA 버튼 제거",
    "headline_changed": "핵심 문구 변경",
    "abt_detected": "A/B 테스트 감지",
    "gads_creative_added": "신규 구글광고 집행",
    "gads_creative_removed": "구글광고 노출 종료",
    "collection_error": "수집 오류",
}


@dataclass(frozen=True)
class SheetLayoutSpec:
    title_rows: tuple[int, ...] = ()
    subtitle_rows: tuple[int, ...] = ()
    section_rows: tuple[int, ...] = ()
    table_header_rows: tuple[int, ...] = ()
    kpi_label_row: int | None = None
    kpi_value_row: int | None = None
    merge_ranges: tuple[tuple[int, int, int, int], ...] = ()
    col_widths: tuple[int, ...] = ()
    frozen_rows: int = 0
    center_cols: tuple[int, ...] = ()


def _hex_rgb(hex_color: str) -> dict[str, float]:
    h = hex_color.lstrip("#")
    return {
        "red": int(h[0:2], 16) / 255.0,
        "green": int(h[2:4], 16) / 255.0,
        "blue": int(h[4:6], 16) / 255.0,
    }


def _hyperlink(url: str, label: str = "열기 ↗") -> str:
    if not url or not url.startswith(("http://", "https://")):
        return "-"
    safe_url = url.replace('"', "%22")
    safe_label = label.replace('"', "'")
    return f'=HYPERLINK("{safe_url}", "{safe_label}")'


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


def _ensure_worksheet(
    spreadsheet: gspread.Spreadsheet, title: str, rows: int, cols: int, rename_from: str = ""
) -> gspread.Worksheet:
    try:
        ws = spreadsheet.worksheet(title)
    except gspread.WorksheetNotFound:
        if rename_from:
            try:
                ws = spreadsheet.worksheet(rename_from)
                ws.update_title(title)
            except gspread.WorksheetNotFound:
                ws = spreadsheet.add_worksheet(title=title, rows=max(rows, 80), cols=max(cols, 8))
        else:
            ws = spreadsheet.add_worksheet(title=title, rows=max(rows, 80), cols=max(cols, 8))

    target_rows = max(rows + 5, 50)
    target_cols = max(cols, 6)
    if ws.row_count != target_rows or ws.col_count != target_cols:
        ws.resize(rows=target_rows, cols=target_cols)
    return ws


def _extract_promo_items(
    landings: Sequence[LandingSnapshot],
    longevity: dict[str, LongevityRecord],
    today_kst: str,
) -> list[tuple[int, str, str, str, str, str, str, str, str]]:
    """Return sorted tuples: (priority, badge, kind, page, title, date_info, days_str, insight, url)."""
    cutoff_14d = (
        datetime.strptime(today_kst, "%Y-%m-%d").date() - timedelta(days=14)
    ).strftime("%Y-%m-%d")
    items: list[tuple[int, str, str, str, str, str, str, str, str]] = []
    seen_urls: set[str] = set()

    for snap in landings:
        for ev in snap.events:
            if not is_gyung_event(ev.url) or ev.url in seen_urls:
                continue
            seen_urls.add(ev.url)
            rec = longevity.get(f"event::{ev.url}")
            days = rec.survival_days if rec else 1
            dday_label, days_left = compute_deadline_dday(ev.deadline, today_kst)
            if days_left is not None and 0 <= days_left <= 7:
                badge = "⏰ 마감임박"
                prio = 0
                insight = f"{dday_label} 종료 예정 — 마감 직후 후속 이벤트·혜택 전환 여부 체크"
            elif days_left is not None and days_left <= 14:
                badge = "📅 곧마감"
                prio = 1
                insight = f"{dday_label} 종료 예정 — 주력 단기 프로모션 여부 추적"
            elif days >= 14:
                badge = "🏆 장기유지"
                prio = 3
                insight = f"{days}일 이상 유지 중 — 검증된 상시/주력 프로모션 가능성"
            else:
                badge = "🟢 진행중"
                prio = 4
                insight = "경단기 상시/강사 이벤트 모니터링 대상"
            items.append(
                (
                    prio,
                    badge,
                    "이벤트",
                    snap.target_name,
                    ev.title,
                    dday_label or "-",
                    f"{days}일",
                    insight,
                    ev.url,
                )
            )

        for b in snap.banners:
            if is_noise_banner(b.alt, b.src) or b.src in seen_urls:
                continue
            seen_urls.add(b.src)
            title = decode_banner_title(b.alt, b.src)
            rec = longevity.get(f"banner::{snap.target_id}::{b.alt or b.src}")
            days = rec.survival_days if rec else 1
            if b.upload_date >= cutoff_14d:
                badge = "🔥 최근신규"
                prio = 2
                insight = f"{b.upload_date} 신규 제작 배너 — 최근 경단기가 힘주고 있는 주력 소구/강사"
            elif days >= 14:
                badge = "🏆 장기유지"
                prio = 5
                insight = "장기 노출 배너 — 검증된 고정 소구점"
            else:
                badge = "🖼️ 노출중"
                prio = 6
                insight = (
                    f"{b.upload_date} 제작 배너" if b.upload_date else "페이지 고정/상시 배너"
                )
            items.append(
                (
                    prio,
                    badge,
                    "캠페인배너",
                    snap.target_name,
                    title,
                    b.upload_date or "-",
                    f"{days}일",
                    insight,
                    b.src,
                )
            )

    items.sort(key=lambda x: (x[0], -len(x[5]), x[5] if x[0] != 2 else "", x[3], x[4]))
    # Keep recent banners newest-first inside prio 2
    prio2 = sorted([x for x in items if x[0] == 2], key=lambda x: x[5], reverse=True)
    others = [x for x in items if x[0] != 2]
    merged = [x for x in others if x[0] < 2] + prio2 + [x for x in others if x[0] > 2]
    return merged


def build_summary_rows(
    brand: str,
    competitor: str,
    landings: Sequence[LandingSnapshot],
    creatives: Sequence[GoogleCreative],
    recent_events_count: int,
    updated_kst: str,
    longevity: dict[str, LongevityRecord] | None = None,
    today_kst: str = "",
) -> tuple[list[list[str]], SheetLayoutSpec]:
    date_str = today_kst or datetime.now(tz=KST).strftime("%Y-%m-%d")
    long_map = longevity or {}
    promo_items = _extract_promo_items(landings, long_map, date_str)
    gyung_event_count = sum(1 for x in promo_items if x[2] == "이벤트")
    urgent_count = sum(1 for x in promo_items if x[0] in (0, 1))
    recent_banner_count = sum(1 for x in promo_items if x[0] == 2)
    ok_count = sum(1 for s in landings if s.status_ok)

    rows: list[list[str]] = [
        [f"{competitor} 경쟁사 모니터링 대시보드  |  {brand} 의사결정용", "", "", "", "", "", ""],
        [f"최종 업데이트: {updated_kst}  ·  대상: 경단기(gyung.conects.com) + 에스티유니타스 구글광고", "", "", "", "", "", ""],
        [],
        ["감시 페이지 정상", "진행 중 경단기 이벤트", "최근 14일 신규 배너", "누적 변동 감지", "", "", ""],
        [
            f"{ok_count} / {len(landings)} 페이지",
            f"{gyung_event_count}건 (마감임박 {urgent_count}건)",
            f"{recent_banner_count}건",
            f"{recent_events_count}건",
            "",
            "",
            "",
        ],
        [],
        ["🧭 이 시트로 무엇을 보고 어떻게 판단하나요? (해커스 경찰 마케터 가이드)", "", "", "", "", "", ""],
        ["확인 영역", "주목할 신호", "해커스 경찰 판단 및 대응 액션", "확인할 탭", "", "", ""],
        [
            "1. 신규 배너 · 강사 공세",
            "🔥 최근신규 (14일 이내 제작)",
            "경단기가 현재 예산을 집중하는 주력 강사·상품 파악 → 해커스 동일 과목 배너/검색광고 방어",
            TAB_PROMO,
            "",
            "",
            "",
        ],
        [
            "2. 이벤트 마감 임박",
            "⏰ 마감임박 (D-7 이내)",
            "마감 직후 신규 프로모션·가격 개편 여부를 익일 확인하고 자사 프로모션 일정 조율",
            TAB_PROMO,
            "",
            "",
            "",
        ],
        [
            "3. 프리패스 가격 · 혜택 변동",
            "최저가 · 할인가 · 캐시 변동",
            "해커스 경찰 동급 패스(환급/비환급) 실결제가·타사 환승 혜택 갭 즉시 점검",
            TAB_PRICING,
            "",
            "",
            "",
        ],
        [
            "4. 장기 생존 소재 (위너)",
            "🏆 14일~30일 이상 유지",
            "전환 효율이 검증된 '위너 카피·오퍼'로 판단 → 해커스 광고/랜딩 소구점 벤치마킹",
            TAB_CHANGES_ADS,
            "",
            "",
            "",
        ],
        [],
        ["🚨 지금 당장 체크할 경단기 핵심 움직임 (마감임박 이벤트 + 최근 14일 신규 배너)", "", "", "", "", "", ""],
        ["신호 배지", "구분", "페이지", "캠페인 · 이벤트명", "시점 / 마감", "해커스 체크포인트", "바로가기"],
    ]

    merges: list[tuple[int, int, int, int]] = [
        (0, 1, 0, 7),
        (1, 2, 0, 7),
        (6, 7, 0, 7),
        (8, 9, 3, 7),
        (9, 10, 3, 7),
        (10, 11, 3, 7),
        (11, 12, 3, 7),
        (13, 14, 0, 7),
    ]

    highlight_items = [x for x in promo_items if x[0] in (0, 1, 2)][:12]
    if highlight_items:
        for item in highlight_items:
            rows.append(
                [item[1], item[2], item[3], item[4], item[5], item[7], _hyperlink(item[8])]
            )
    else:
        rows.append(["🟢 특이없음", "-", "-", "최근 14일 신규 배너 및 D-14 마감 임박 이벤트 없음", "-", "-", "-"])

    rows.append([])
    sec3_row = len(rows)
    rows.append(["💰 경단기 주력 상품 · 페이지별 요약", "", "", "", "", "", ""])
    merges.append((sec3_row, sec3_row + 1, 0, 7))
    hdr3_row = len(rows)
    rows.append(["상품 / 페이지", "수집상태", "가격대 (최저 ~ 최고)", "경단기 이벤트", "배너 수", "A/B 테스트 여부", "바로가기"])

    for snap in landings:
        price_range = f"{snap.prices[0]} ~ {snap.prices[-1]}" if snap.prices else "가격 표기 없음"
        ev_cnt = sum(1 for ev in snap.events if is_gyung_event(ev.url))
        bn_cnt = sum(1 for b in snap.banners if not is_noise_banner(b.alt, b.src))
        abt_txt = (
            f"🧪 분기 감지 ({snap.abt.variant_count}안: {', '.join(snap.abt.diff_fields)})"
            if snap.abt.abt_detected
            else "단일안"
        )
        rows.append(
            [
                snap.target_name,
                "정상" if snap.status_ok else f"오류: {snap.error[:40]}",
                price_range,
                f"{ev_cnt}건",
                f"{bn_cnt}건",
                abt_txt,
                _hyperlink(snap.url),
            ]
        )

    spec = SheetLayoutSpec(
        title_rows=(0,),
        subtitle_rows=(1,),
        section_rows=(6, 13, sec3_row),
        table_header_rows=(7, 14, hdr3_row),
        kpi_label_row=3,
        kpi_value_row=4,
        merge_ranges=tuple(merges),
        col_widths=(150, 180, 280, 260, 120, 250, 95),
        frozen_rows=2,
        center_cols=(0, 1, 4, 6),
    )
    return rows, spec


def build_promo_rows(
    landings: Sequence[LandingSnapshot],
    longevity: dict[str, LongevityRecord],
    today_kst: str,
) -> tuple[list[list[str]], SheetLayoutSpec]:
    rows: list[list[str]] = [
        ["신호 배지", "구분", "페이지", "캠페인 · 이벤트명", "업로드 / 마감", "관측 생존일", "마케터 해석", "바로가기"]
    ]
    for item in _extract_promo_items(landings, longevity, today_kst):
        rows.append(
            [item[1], item[2], item[3], item[4], item[5], item[6], item[7], _hyperlink(item[8])]
        )
    spec = SheetLayoutSpec(
        table_header_rows=(0,),
        col_widths=(115, 95, 165, 310, 120, 90, 320, 90),
        frozen_rows=1,
        center_cols=(0, 1, 4, 5, 7),
    )
    return rows, spec


def build_pricing_rows(
    landings: Sequence[LandingSnapshot],
) -> tuple[list[list[str]], SheetLayoutSpec]:
    rows: list[list[str]] = [
        ["경단기 주력 상품 가격 비교 & 프로모션 소구 문구", "", "", "", "", "", ""],
        ["상품 / 페이지", "최저가", "최고가", "노출 가격 전체", "핵심 혜택 · 상품 구성 카피", "A/B 테스트", "바로가기"],
    ]
    merges: list[tuple[int, int, int, int]] = [(0, 1, 0, 7)]

    for snap in landings:
        if not snap.prices and snap.kind not in ("freepass",):
            continue
        clean_hl = [h for h in snap.headlines if not is_noise_headline(h)]
        key_copy = " / ".join(clean_hl[:4]) if clean_hl else "-"
        abt_txt = (
            f"🧪 분기 ({snap.abt.variant_count}안)"
            if snap.abt.abt_detected
            else "단일안"
        )
        rows.append(
            [
                snap.target_name,
                snap.prices[0] if snap.prices else "-",
                snap.prices[-1] if snap.prices else "-",
                ", ".join(snap.prices) if snap.prices else "-",
                key_copy[:260],
                abt_txt,
                _hyperlink(snap.url),
            ]
        )

    rows.append([])
    sec2 = len(rows)
    rows.append(["📝 상품별 핵심 카피 & CTA 상세 (UI 노이즈 제외)", "", "", "", "", "", ""])
    merges.append((sec2, sec2 + 1, 0, 7))
    hdr2 = len(rows)
    rows.append(["페이지", "구분", "마케팅 카피 / CTA 문구", "연결 URL", "", "", ""])
    for snap in landings:
        for hl in snap.headlines:
            if is_noise_headline(hl):
                continue
            r_idx = len(rows)
            rows.append([snap.target_name, "상품카피", hl, _hyperlink(snap.url), "", "", ""])
            merges.append((r_idx, r_idx + 1, 3, 7))
        for cta in snap.ctas:
            if cta.text in ("무료강좌", "수강신청", "이벤트", "프리패스", "이벤트 유의사항"):
                continue
            r_idx = len(rows)
            rows.append([snap.target_name, "CTA버튼", cta.text, _hyperlink(cta.href), "", "", ""])
            merges.append((r_idx, r_idx + 1, 3, 7))

    spec = SheetLayoutSpec(
        section_rows=(0, sec2),
        table_header_rows=(1, hdr2),
        merge_ranges=tuple(merges),
        col_widths=(175, 100, 100, 260, 340, 110, 90),
        frozen_rows=2,
        center_cols=(1, 2, 5, 6),
    )
    return rows, spec


def build_changes_and_gads_rows(
    recent_events: Sequence[DiffEvent],
    creatives: Sequence[GoogleCreative],
) -> tuple[list[list[str]], SheetLayoutSpec]:
    rows: list[list[str]] = [
        ["📌 경단기 & 구글광고 변경 감지 타임라인 (Git Diff 기록)", "", "", "", "", "", "", ""],
        ["시각 (KST)", "대상", "변동 유형", "변경 내용 요약", "변경 전", "변경 후", "", ""],
    ]
    merges: list[tuple[int, int, int, int]] = [(0, 1, 0, 8)]

    prioritized_events = sorted(
        recent_events,
        key=lambda e: (1 if e.change_type == "baseline_initialized" else 0),
    )
    if prioritized_events:
        for ev in prioritized_events[:40]:
            r_idx = len(rows)
            rows.append(
                [
                    ev.timestamp_kst,
                    ev.target_id,
                    CHANGE_TYPE_KO.get(ev.change_type, ev.change_type),
                    ev.summary,
                    ev.before[:120] or "-",
                    ev.after[:120] or "-",
                    "",
                    "",
                ]
            )
            merges.append((r_idx, r_idx + 1, 5, 8))
    else:
        r_idx = len(rows)
        rows.append(["-", "-", "-", "감지된 변경 이력이 없습니다.", "-", "-", "", ""])
        merges.append((r_idx, r_idx + 1, 5, 8))

    rows.append([])
    sec2 = len(rows)
    rows.append(["🎯 에스티유니타스 구글 광고 투명성 센터 (30일+ 위너 소재 벤치마킹)", "", "", "", "", "", "", ""])
    merges.append((sec2, sec2 + 1, 0, 8))
    hdr2 = len(rows)
    rows.append(["브랜드 분류", "효율 판정", "포맷", "최초노출일", "최근노출일", "생존일수", "광고 카피 (프리뷰 추출)", "광고 보기"])

    ordered_ads = sorted(
        creatives,
        key=lambda c: (
            -int(bool(c.preview_text.strip())),
            -int(c.is_gyung_related),
            -c.longevity_days,
            c.creative_id,
        ),
    )
    for c in ordered_ads:
        brand_label, eff_label = classify_st_unitas_brand(c)
        rows.append(
            [
                brand_label,
                eff_label,
                c.ad_format,
                c.first_shown_date or "-",
                c.last_shown_date or "-",
                f"{c.longevity_days}일",
                c.preview_text or "(이미지/영상 소재 - 클릭해 직접 확인)",
                _hyperlink(c.detail_url),
            ]
        )

    spec = SheetLayoutSpec(
        section_rows=(0, sec2),
        table_header_rows=(1, hdr2),
        merge_ranges=tuple(merges),
        col_widths=(135, 120, 125, 110, 110, 85, 390, 90),
        frozen_rows=0,
        center_cols=(1, 2, 3, 4, 5, 7),
    )
    return rows, spec


def _build_format_requests(
    sheet_id: int,
    row_count: int,
    col_count: int,
    rows: Sequence[Sequence[str]],
    spec: SheetLayoutSpec,
) -> list[dict[str, object]]:
    reqs: list[dict[str, object]] = [
        {
            "unmergeCells": {
                "range": {
                    "sheetId": sheet_id,
                    "startRowIndex": 0,
                    "endRowIndex": max(row_count + 20, 50),
                    "startColumnIndex": 0,
                    "endColumnIndex": col_count,
                }
            }
        },
        {
            "updateSheetProperties": {
                "properties": {
                    "sheetId": sheet_id,
                    "gridProperties": {"frozenRowCount": spec.frozen_rows},
                },
                "fields": "gridProperties.frozenRowCount",
            }
        },
        {
            "repeatCell": {
                "range": {
                    "sheetId": sheet_id,
                    "startRowIndex": 0,
                    "endRowIndex": row_count,
                    "startColumnIndex": 0,
                    "endColumnIndex": col_count,
                },
                "cell": {
                    "userEnteredFormat": {
                        "backgroundColor": _hex_rgb("#FFFFFF"),
                        "textFormat": {
                            "fontFamily": "Noto Sans KR",
                            "fontSize": 10,
                            "foregroundColor": _hex_rgb("#1E293B"),
                            "bold": False,
                        },
                        "verticalAlignment": "MIDDLE",
                        "wrapStrategy": "WRAP",
                        "borders": {
                            "top": {"style": "SOLID", "color": _hex_rgb("#E2E8F0")},
                            "bottom": {"style": "SOLID", "color": _hex_rgb("#E2E8F0")},
                            "left": {"style": "SOLID", "color": _hex_rgb("#E2E8F0")},
                            "right": {"style": "SOLID", "color": _hex_rgb("#E2E8F0")},
                        },
                    }
                },
                "fields": "userEnteredFormat(backgroundColor,textFormat,verticalAlignment,wrapStrategy,borders)",
            }
        },
    ]

    # Column widths & center alignments
    for idx, width in enumerate(spec.col_widths[:col_count]):
        reqs.append(
            {
                "updateDimensionProperties": {
                    "range": {
                        "sheetId": sheet_id,
                        "dimension": "COLUMNS",
                        "startIndex": idx,
                        "endIndex": idx + 1,
                    },
                    "properties": {"pixelSize": width},
                    "fields": "pixelSize",
                }
            }
        )
    for col_idx in spec.center_cols:
        if col_idx < col_count:
            reqs.append(
                {
                    "repeatCell": {
                        "range": {
                            "sheetId": sheet_id,
                            "startRowIndex": 0,
                            "endRowIndex": row_count,
                            "startColumnIndex": col_idx,
                            "endColumnIndex": col_idx + 1,
                        },
                        "cell": {"userEnteredFormat": {"horizontalAlignment": "CENTER"}},
                        "fields": "userEnteredFormat.horizontalAlignment",
                    }
                }
            )

    # Zebra striping for ordinary data rows
    special_rows = (
        set(spec.title_rows)
        | set(spec.subtitle_rows)
        | set(spec.section_rows)
        | set(spec.table_header_rows)
    )
    if spec.kpi_label_row is not None:
        special_rows.add(spec.kpi_label_row)
    if spec.kpi_value_row is not None:
        special_rows.add(spec.kpi_value_row)

    for r_idx in range(row_count):
        if r_idx in special_rows:
            continue
        if not any(str(cell).strip() for cell in rows[r_idx]):
            continue
        if r_idx % 2 == 1:
            reqs.append(
                {
                    "repeatCell": {
                        "range": {
                            "sheetId": sheet_id,
                            "startRowIndex": r_idx,
                            "endRowIndex": r_idx + 1,
                            "startColumnIndex": 0,
                            "endColumnIndex": col_count,
                        },
                        "cell": {"userEnteredFormat": {"backgroundColor": _hex_rgb("#F8FAFC")}},
                        "fields": "userEnteredFormat.backgroundColor",
                    }
                }
            )

        # Badge cell color accents
        for c_idx, val in enumerate(rows[r_idx]):
            text = str(val)
            bg_fg: tuple[str, str] | None = None
            if text.startswith(("⏰", "🔥")):
                bg_fg = ("#FCE8E6", "#C5221F")
            elif text.startswith("📅"):
                bg_fg = ("#FEF7E0", "#B06000")
            elif text.startswith("🏆"):
                bg_fg = ("#E6F4EA", "#137333")
            elif text.startswith("✅"):
                bg_fg = ("#E8F0FE", "#1967D2")
            elif text.startswith("🧪"):
                bg_fg = ("#FEF7E0", "#B06000")
            if bg_fg is not None:
                reqs.append(
                    {
                        "repeatCell": {
                            "range": {
                                "sheetId": sheet_id,
                                "startRowIndex": r_idx,
                                "endRowIndex": r_idx + 1,
                                "startColumnIndex": c_idx,
                                "endColumnIndex": c_idx + 1,
                            },
                            "cell": {
                                "userEnteredFormat": {
                                    "backgroundColor": _hex_rgb(bg_fg[0]),
                                    "textFormat": {
                                        "bold": True,
                                        "foregroundColor": _hex_rgb(bg_fg[1]),
                                    },
                                }
                            },
                            "fields": "userEnteredFormat(backgroundColor,textFormat.bold,textFormat.foregroundColor)",
                        }
                    }
                )

    reqs.append(
        {
            "autoResizeDimensions": {
                "dimensions": {
                    "sheetId": sheet_id,
                    "dimension": "ROWS",
                    "startIndex": 0,
                    "endIndex": row_count,
                }
            }
        }
    )

    def style_band(
        row_indices: Sequence[int], bg: str, fg: str, font_size: int, align: str = "LEFT", height: int = 30
    ) -> None:
        for r_idx in row_indices:
            reqs.append(
                {
                    "repeatCell": {
                        "range": {
                            "sheetId": sheet_id,
                            "startRowIndex": r_idx,
                            "endRowIndex": r_idx + 1,
                            "startColumnIndex": 0,
                            "endColumnIndex": col_count,
                        },
                        "cell": {
                            "userEnteredFormat": {
                                "backgroundColor": _hex_rgb(bg),
                                "horizontalAlignment": align,
                                "textFormat": {
                                    "fontFamily": "Noto Sans KR",
                                    "fontSize": font_size,
                                    "bold": True,
                                    "foregroundColor": _hex_rgb(fg),
                                },
                            }
                        },
                        "fields": "userEnteredFormat(backgroundColor,horizontalAlignment,textFormat)",
                    }
                }
            )
            reqs.append(
                {
                    "updateDimensionProperties": {
                        "range": {
                            "sheetId": sheet_id,
                            "dimension": "ROWS",
                            "startIndex": r_idx,
                            "endIndex": r_idx + 1,
                        },
                        "properties": {"pixelSize": height},
                        "fields": "pixelSize",
                    }
                }
            )

    style_band(spec.title_rows, "#1B365D", "#FFFFFF", 14, "LEFT", 44)
    style_band(spec.subtitle_rows, "#E8F0FE", "#1E3A8A", 10, "LEFT", 28)
    style_band(spec.section_rows, "#2C5282", "#FFFFFF", 11, "LEFT", 32)
    style_band(spec.table_header_rows, "#334155", "#FFFFFF", 10, "CENTER", 30)

    if spec.kpi_label_row is not None and spec.kpi_value_row is not None:
        reqs.append(
            {
                "repeatCell": {
                    "range": {
                        "sheetId": sheet_id,
                        "startRowIndex": spec.kpi_label_row,
                        "endRowIndex": spec.kpi_label_row + 1,
                        "startColumnIndex": 0,
                        "endColumnIndex": 4,
                    },
                    "cell": {
                        "userEnteredFormat": {
                            "backgroundColor": _hex_rgb("#F1F5F9"),
                            "horizontalAlignment": "CENTER",
                            "textFormat": {
                                "bold": True,
                                "fontSize": 10,
                                "foregroundColor": _hex_rgb("#475569"),
                            },
                        }
                    },
                    "fields": "userEnteredFormat(backgroundColor,horizontalAlignment,textFormat)",
                }
            }
        )
        reqs.append(
            {
                "repeatCell": {
                    "range": {
                        "sheetId": sheet_id,
                        "startRowIndex": spec.kpi_value_row,
                        "endRowIndex": spec.kpi_value_row + 1,
                        "startColumnIndex": 0,
                        "endColumnIndex": 4,
                    },
                    "cell": {
                        "userEnteredFormat": {
                            "backgroundColor": _hex_rgb("#EFF6FF"),
                            "horizontalAlignment": "CENTER",
                            "textFormat": {
                                "bold": True,
                                "fontSize": 13,
                                "foregroundColor": _hex_rgb("#1D4ED8"),
                            },
                        }
                    },
                    "fields": "userEnteredFormat(backgroundColor,horizontalAlignment,textFormat)",
                }
            }
        )
        reqs.append(
            {
                "updateDimensionProperties": {
                    "range": {
                        "sheetId": sheet_id,
                        "dimension": "ROWS",
                        "startIndex": spec.kpi_value_row,
                        "endIndex": spec.kpi_value_row + 1,
                    },
                    "properties": {"pixelSize": 36},
                    "fields": "pixelSize",
                }
            }
        )

    for r1, r2, c1, c2 in spec.merge_ranges:
        reqs.append(
            {
                "mergeCells": {
                    "range": {
                        "sheetId": sheet_id,
                        "startRowIndex": r1,
                        "endRowIndex": r2,
                        "startColumnIndex": c1,
                        "endColumnIndex": c2,
                    },
                    "mergeType": "MERGE_ALL",
                }
            }
        )

    return reqs


def _write_and_collect_formats(
    spreadsheet: gspread.Spreadsheet,
    title: str,
    rows: Sequence[Sequence[str]],
    spec: SheetLayoutSpec,
    rename_from: str = "",
) -> tuple[int, list[dict[str, object]]]:
    max_cols = max((len(r) for r in rows), default=1)
    padded = [list(r) + [""] * (max_cols - len(r)) for r in rows]
    ws = _ensure_worksheet(spreadsheet, title, len(padded), max_cols, rename_from=rename_from)
    ws.clear()
    if padded:
        ws.update(values=padded, range_name="A1", value_input_option="USER_ENTERED")
    reqs = _build_format_requests(ws.id, len(padded), max_cols, padded, spec)
    return len(padded), reqs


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

    now_dt = datetime.now(tz=KST)
    today_kst = now_dt.strftime("%Y-%m-%d")
    updated_kst = now_dt.strftime("%Y-%m-%d %H:%M KST")

    client = gspread.authorize(creds)
    spreadsheet = client.open_by_url(config.google_sheet_url)

    dash_rows, dash_spec = build_summary_rows(
        config.brand,
        config.competitor,
        landings,
        creatives,
        len(recent_events),
        updated_kst,
        longevity=longevity,
        today_kst=today_kst,
    )
    promo_rows, promo_spec = build_promo_rows(landings, longevity, today_kst)
    price_rows, price_spec = build_pricing_rows(landings)
    chg_rows, chg_spec = build_changes_and_gads_rows(recent_events, creatives)

    all_format_reqs: list[dict[str, object]] = []
    counts: dict[str, int] = {}

    for title, rows, spec, rename_from in (
        (TAB_DASHBOARD, dash_rows, dash_spec, "시트1"),
        (TAB_PROMO, promo_rows, promo_spec, ""),
        (TAB_PRICING, price_rows, price_spec, ""),
        (TAB_CHANGES_ADS, chg_rows, chg_spec, ""),
    ):
        cnt, reqs = _write_and_collect_formats(
            spreadsheet, title, rows, spec, rename_from=rename_from
        )
        counts[title] = cnt
        all_format_reqs.extend(reqs)

    # Remove legacy raw tabs if present
    keep_titles = {TAB_DASHBOARD, TAB_PROMO, TAB_PRICING, TAB_CHANGES_ADS}
    for ws in list(spreadsheet.worksheets()):
        if ws.title in LEGACY_TABS and ws.title not in keep_titles:
            spreadsheet.del_worksheet(ws)

    # Reorder tabs cleanly and apply all visual formatting in one batch
    for idx, tab_title in enumerate((TAB_DASHBOARD, TAB_PROMO, TAB_PRICING, TAB_CHANGES_ADS)):
        ws = spreadsheet.worksheet(tab_title)
        all_format_reqs.append(
            {
                "updateSheetProperties": {
                    "properties": {"sheetId": ws.id, "index": idx},
                    "fields": "index",
                }
            }
        )

    if all_format_reqs:
        spreadsheet.batch_update({"requests": all_format_reqs})

    print(f"[DONE] Synced & formatted Google Sheet '{spreadsheet.title}': {counts}")
    return 0


def main() -> int:
    return sync_to_google_sheet(REPO_ROOT)


if __name__ == "__main__":
    raise SystemExit(main())
