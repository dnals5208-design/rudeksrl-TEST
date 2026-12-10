from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
import json
import os
from pathlib import Path
import sys
from typing import Mapping, Sequence

from google.oauth2.service_account import Credentials
import gspread

REPO_ROOT = Path(__file__).resolve().parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from scripts.diff_and_report import (
    load_google_creatives,
    load_landing_snapshot,
    load_longevity_state,
    load_naver_snapshots,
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
    NaverKeywordSnapshot,
    load_monitor_config,
)

KST = timezone(timedelta(hours=9))
SCOPES = (
    "https://www.googleapis.com/auth/spreadsheets",
    "https://www.googleapis.com/auth/drive",
)

TAB_DASHBOARD = "📊 종합_대시보드"
TAB_NAVER = "🟢 네이버_검색광고"
TAB_GOOGLE = "🔵 구글_광고투명성"
TAB_PROMO = "🔥 경단기_프로모션"
TAB_PRICE_LOG = "💰 가격_변경이력"

LEGACY_TABS = (
    "시트1",
    "배너_이벤트",
    "가격_CTA",
    "구글광고",
    "변경이력",
    "📊 종합_판단가이드",
    "🔥 프로모션_배너",
    "💰 가격_상품비교",
    "📢 변경이력_구글광고",
)

CHANGE_TYPE_KO: dict[str, str] = {
    "baseline_initialized": "초기 기준선",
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
    "gads_creative_added": "신규 구글광고",
    "gads_creative_removed": "구글광고 종료",
    "naver_rank_changed": "네이버 순위 변동",
    "naver_copy_changed": "네이버 문구 변경",
    "collection_error": "수집 오류",
}

SOURCE_BADGE_KO: dict[str, str] = {
    "naver_ads": "🟢 네이버",
    "google_ads": "🔵 구글",
    "landing": "🔥 경단기사이트",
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
    clean = url.strip()
    if clean.startswith("#gid="):
        safe_label = label.replace('"', "'")
        return f'=HYPERLINK("{clean}", "{safe_label}")'
    if not clean.startswith(("http://", "https://")):
        return "-"
    safe_url = (
        clean.replace('"', "%22")
        .replace(" ", "%20")
        .replace("(", "%28")
        .replace(")", "%29")
    )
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
    spreadsheet: gspread.Spreadsheet, title: str, rows: int, cols: int, rename_from: tuple[str, ...] = ()
) -> gspread.Worksheet:
    try:
        ws = spreadsheet.worksheet(title)
    except gspread.WorksheetNotFound:
        renamed: gspread.Worksheet | None = None
        for old_name in rename_from:
            try:
                ws_old = spreadsheet.worksheet(old_name)
                ws_old.update_title(title)
                renamed = ws_old
                break
            except gspread.WorksheetNotFound:
                continue
        ws = (
            renamed
            if renamed is not None
            else spreadsheet.add_worksheet(title=title, rows=max(rows, 60), cols=max(cols, 9))
        )

    target_rows = max(rows + 5, 45)
    target_cols = max(cols, 7)
    if ws.row_count != target_rows or ws.col_count != target_cols:
        ws.resize(rows=target_rows, cols=target_cols)
    return ws


def _extract_promo_items(
    landings: Sequence[LandingSnapshot],
    longevity: Mapping[str, LongevityRecord],
    today_kst: str,
) -> list[tuple[int, str, str, str, str, str, str, str, str]]:
    """Return sorted tuples: (priority, badge, kind, page, title, date_info, days_str, insight, dest_url)."""
    cutoff_14d = (
        datetime.strptime(today_kst, "%Y-%m-%d").date() - timedelta(days=14)
    ).strftime("%Y-%m-%d")
    items: list[tuple[int, str, str, str, str, str, str, str, str]] = []
    seen_keys: set[str] = set()

    for snap in landings:
        for ev in snap.events:
            if not is_gyung_event(ev.url) or ev.url in seen_keys:
                continue
            seen_keys.add(ev.url)
            rec = longevity.get(f"event::{ev.url}")
            days = rec.survival_days if rec else 1
            dday_label, days_left = compute_deadline_dday(ev.deadline, today_kst)
            if days_left is not None and 0 <= days_left <= 7:
                badge = "⏰ 마감임박"
                prio = 0
                insight = f"{dday_label} 종료 예정 — 마감 직후 후속 프로모션 여부 체크"
            elif days_left is not None and days_left <= 14:
                badge = "📅 곧마감"
                prio = 1
                insight = f"{dday_label} 종료 예정 — 단기 프로모션 교체 타이밍 주시"
            elif days >= 14:
                badge = "🏆 장기유지"
                prio = 3
                insight = f"{days}일 이상 유지 중 — 상시 주력 프로모션"
            else:
                badge = "🟢 진행중"
                prio = 4
                insight = "경단기 진행 중 이벤트"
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
            if is_noise_banner(b.alt, b.src) or b.src in seen_keys:
                continue
            seen_keys.add(b.src)
            title = decode_banner_title(b.alt, b.src)
            dest_url = b.link_url if b.link_url.startswith(("http://", "https://")) else snap.url
            rec = longevity.get(f"banner::{snap.target_id}::{b.alt or b.src}")
            days = rec.survival_days if rec else 1
            if b.upload_date >= cutoff_14d:
                badge = "🔥 최근신규"
                prio = 2
                insight = f"{b.upload_date} 신규 배너 — 경단기가 최근 밀고 있는 강사/상품"
            elif days >= 14:
                badge = "🏆 장기유지"
                prio = 5
                insight = "장기 노출 배너 — 고정 소구점"
            else:
                badge = "🖼️ 노출중"
                prio = 6
                insight = f"{b.upload_date} 제작 배너" if b.upload_date else "페이지 고정 배너"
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
                    dest_url,
                )
            )

    prio2 = sorted([x for x in items if x[0] == 2], key=lambda x: x[5], reverse=True)
    others = sorted(
        [x for x in items if x[0] != 2],
        key=lambda x: (x[0], -len(x[5]), x[3], x[4]),
    )
    return [x for x in others if x[0] < 2] + prio2 + [x for x in others if x[0] > 2]


def build_summary_rows(
    brand: str,
    competitor: str,
    landings: Sequence[LandingSnapshot],
    creatives: Sequence[GoogleCreative],
    recent_events_count: int,
    updated_kst: str,
    longevity: Mapping[str, LongevityRecord] | None = None,
    today_kst: str = "",
    naver_ads: Sequence[NaverKeywordSnapshot] = (),
    tab_gids: Mapping[str, int] | None = None,
) -> tuple[list[list[str]], SheetLayoutSpec]:
    date_str = today_kst or datetime.now(tz=KST).strftime("%Y-%m-%d")
    long_map = longevity or {}
    gids = tab_gids or {}
    promo_items = _extract_promo_items(landings, long_map, date_str)
    urgent_count = sum(1 for x in promo_items if x[0] in (0, 1))
    recent_banner_count = sum(1 for x in promo_items if x[0] == 2)
    naver_gyung_hits = sum(1 for n in naver_ads if n.gyung_rank is not None)
    google_winners = sum(1 for c in creatives if c.longevity_days >= 30)

    def tab_link(tab_title: str) -> str:
        gid = gids.get(tab_title)
        return _hyperlink(f"#gid={gid}", f"{tab_title} 이동 ↗") if gid is not None else tab_title

    rows: list[list[str]] = [
        [f"{competitor} 경쟁사 모니터링 대시보드  |  {brand} 의사결정용", "", "", "", "", "", ""],
        [f"업데이트: {updated_kst}  ·  파란색 '열기 ↗' 셀을 클릭 후 뜨는 팝업 링크를 누르면 이동합니다 (모바일/PC 동일)", "", "", "", "", "", ""],
        [],
        ["🟢 네이버 경단기 노출", "🔵 구글 광고 (30일+ 위너)", "🔥 경단기 신규·마감임박", "📌 누적 변동 감지", "", "", ""],
        [
            f"{naver_gyung_hits} / {len(naver_ads)}건",
            f"{google_winners} / {len(creatives)}건",
            f"신규 {recent_banner_count} · 임박 {urgent_count}건",
            f"{recent_events_count}건",
            "",
            "",
            "",
        ],
        [],
        ["🧭 매체별 확인 포인트 (네이버 vs 구글 vs 경단기 사이트 구분)", "", "", "", "", "", ""],
        ["매체 / 영역", "핵심 확인 신호", "해커스 경찰 판단 및 대응 액션", "", "", "", "바로가기"],
        [
            "🟢 네이버 검색광고 (PC/MO)",
            "해커스 vs 경단기 파워링크 순위·문구",
            "경단기가 1~3위 치고 올라온 키워드 방어 입찰 및 카피 차별화",
            "",
            "",
            "",
            tab_link(TAB_NAVER),
        ],
        [
            "🔵 구글 광고 투명성 센터",
            "🏆 30일+ 장기 생존 위너 소재",
            "구글/유튜브에서 오래 살아남은 에스티유니타스 검증 카피 벤치마킹",
            "",
            "",
            "",
            tab_link(TAB_GOOGLE),
        ],
        [
            "🔥 경단기 자사 사이트 프로모션",
            "🔥 최근신규 배너 / ⏰ 마감임박 이벤트",
            "경단기가 최근 미는 주력 강사·특강 파악 및 마감 직후 신규 프로모션 체크",
            "",
            "",
            "",
            tab_link(TAB_PROMO),
        ],
        [
            "💰 경단기 상품 가격 · 변경이력",
            "최저가·혜택 변동 / Git Diff 타임라인",
            "해커스 경찰 동급 프리패스 실결제가·타사 환승 혜택 갭 즉시 비교",
            "",
            "",
            "",
            tab_link(TAB_PRICE_LOG),
        ],
        [],
        ["🚨 지금 당장 체크할 경단기 핵심 움직임 (마감임박 이벤트 + 최근 14일 신규 배너)", "", "", "", "", "", ""],
        ["신호 배지", "구분", "페이지", "캠페인 · 이벤트명", "시점 / 마감", "해커스 체크포인트", "바로가기"],
    ]

    # Never merge any =HYPERLINK cell; col 6 (G) stays unmerged on every row
    merges: list[tuple[int, int, int, int]] = [
        (0, 1, 0, 7),
        (1, 2, 0, 7),
        (6, 7, 0, 7),
        (7, 8, 2, 6),
        (8, 9, 2, 6),
        (9, 10, 2, 6),
        (10, 11, 2, 6),
        (11, 12, 2, 6),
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
    rows.append(["💰 경단기 자사 사이트 페이지별 요약", "", "", "", "", "", ""])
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
        col_widths=(175, 210, 310, 250, 120, 240, 100),
        frozen_rows=2,
        center_cols=(0, 1, 4, 6),
    )
    return rows, spec


def build_naver_ads_rows(
    naver_ads: Sequence[NaverKeywordSnapshot],
) -> tuple[list[list[str]], SheetLayoutSpec]:
    rows: list[list[str]] = [
        [
            "키워드",
            "디바이스",
            "해커스경찰 순위",
            "경단기 순위",
            "경쟁 판정",
            "경단기 광고 제목 · 설명",
            "해커스경찰 광고 제목 · 설명",
            "상위 TOP 3 노출",
            "네이버 확인",
        ]
    ]
    for ns in naver_ads:
        if not ns.status_ok:
            rows.append(
                [
                    ns.keyword,
                    ns.device,
                    "-",
                    "-",
                    "⚠️ 수집실패",
                    ns.error[:80],
                    "-",
                    "-",
                    _hyperlink(ns.search_url, "네이버 열기 ↗"),
                ]
            )
            continue

        hr_str = f"{ns.hackers_rank}위" if ns.hackers_rank else "미노출"
        gr_str = f"{ns.gyung_rank}위" if ns.gyung_rank else "미노출"
        if ns.gyung_rank is None and ns.hackers_rank is not None:
            verdict = "✅ 해커스 단독/우위"
        elif ns.gyung_rank is not None and ns.hackers_rank is None:
            verdict = "🚨 경단기 단독노출"
        elif ns.gyung_rank is not None and ns.hackers_rank is not None:
            if ns.hackers_rank < ns.gyung_rank:
                verdict = "✅ 해커스 우위"
            elif ns.hackers_rank > ns.gyung_rank:
                verdict = "🚨 경단기 우위"
            else:
                verdict = "⚔️ 동순위"
        else:
            verdict = "➖ 양사 미노출"

        gyung_copy = (
            f"{ns.gyung_title}\n{ns.gyung_desc}".strip() if ns.gyung_title else "-"
        )
        hackers_copy = (
            f"{ns.hackers_title}\n{ns.hackers_desc}".strip() if ns.hackers_title else "-"
        )
        rows.append(
            [
                ns.keyword,
                ns.device,
                hr_str,
                gr_str,
                verdict,
                gyung_copy,
                hackers_copy,
                ns.top3_summary or "-",
                _hyperlink(ns.search_url, "네이버 열기 ↗"),
            ]
        )

    if len(rows) == 1:
        rows.append(["-", "-", "-", "-", "미수집", "한국 IP에서 run_monitor.py --only naver_ads 실행 필요", "-", "-", "-"])

    spec = SheetLayoutSpec(
        table_header_rows=(0,),
        col_widths=(125, 80, 105, 95, 130, 290, 290, 250, 115),
        frozen_rows=1,
        center_cols=(1, 2, 3, 4, 8),
    )
    return rows, spec


def build_google_ads_rows(
    creatives: Sequence[GoogleCreative],
) -> tuple[list[list[str]], SheetLayoutSpec]:
    rows: list[list[str]] = [
        [
            "브랜드 분류",
            "효율 판정",
            "포맷",
            "최초노출일",
            "최근노출일",
            "생존일수",
            "구글/유튜브 광고 카피 (프리뷰 추출)",
            "구글 확인",
        ]
    ]
    ordered = sorted(
        creatives,
        key=lambda c: (
            -int(bool(c.preview_text.strip())),
            -int(c.is_gyung_related),
            -c.longevity_days,
            c.creative_id,
        ),
    )
    for c in ordered:
        brand_label, eff_label = classify_st_unitas_brand(c)
        rows.append(
            [
                brand_label,
                eff_label,
                c.ad_format,
                c.first_shown_date or "-",
                c.last_shown_date or "-",
                f"{c.longevity_days}일",
                c.preview_text or "(이미지/영상 소재 - 우측 링크 클릭해 구글에서 확인)",
                _hyperlink(c.detail_url, "구글 열기 ↗"),
            ]
        )

    spec = SheetLayoutSpec(
        table_header_rows=(0,),
        col_widths=(135, 120, 85, 105, 105, 85, 420, 110),
        frozen_rows=1,
        center_cols=(1, 2, 3, 4, 5, 7),
    )
    return rows, spec


def build_promo_rows(
    landings: Sequence[LandingSnapshot],
    longevity: Mapping[str, LongevityRecord],
    today_kst: str,
) -> tuple[list[list[str]], SheetLayoutSpec]:
    rows: list[list[str]] = [
        ["신호 배지", "구분", "페이지", "캠페인 · 이벤트명", "업로드 / 마감", "관측 생존일", "마케터 해석", "페이지 열기"]
    ]
    for item in _extract_promo_items(landings, longevity, today_kst):
        rows.append(
            [item[1], item[2], item[3], item[4], item[5], item[6], item[7], _hyperlink(item[8], "페이지 열기 ↗")]
        )
    spec = SheetLayoutSpec(
        table_header_rows=(0,),
        col_widths=(115, 95, 165, 310, 120, 90, 310, 110),
        frozen_rows=1,
        center_cols=(0, 1, 4, 5, 7),
    )
    return rows, spec


def build_pricing_and_log_rows(
    landings: Sequence[LandingSnapshot],
    recent_events: Sequence[DiffEvent],
) -> tuple[list[list[str]], SheetLayoutSpec]:
    rows: list[list[str]] = [
        ["💰 경단기 주력 상품 가격 비교 & 핵심 혜택 문구", "", "", "", "", "", ""],
        ["상품 / 페이지", "최저가", "최고가", "노출 가격 전체", "핵심 혜택 · 상품 구성 카피", "A/B 테스트", "페이지 열기"],
    ]
    merges: list[tuple[int, int, int, int]] = [(0, 1, 0, 7)]

    for snap in landings:
        if not snap.prices and snap.kind not in ("freepass",):
            continue
        clean_hl = [h for h in snap.headlines if not is_noise_headline(h)]
        key_copy = " / ".join(clean_hl[:4]) if clean_hl else "-"
        abt_txt = f"🧪 분기 ({snap.abt.variant_count}안)" if snap.abt.abt_detected else "단일안"
        rows.append(
            [
                snap.target_name,
                snap.prices[0] if snap.prices else "-",
                snap.prices[-1] if snap.prices else "-",
                ", ".join(snap.prices) if snap.prices else "-",
                key_copy[:260],
                abt_txt,
                _hyperlink(snap.url, "페이지 열기 ↗"),
            ]
        )

    rows.append([])
    sec2 = len(rows)
    rows.append(["📌 통합 변경 감지 타임라인 (매체 구분: 🟢 네이버 / 🔵 구글 / 🔥 경단기사이트)", "", "", "", "", "", ""])
    merges.append((sec2, sec2 + 1, 0, 7))
    hdr2 = len(rows)
    rows.append(["시각 (KST)", "매체", "대상", "변동 유형", "변경 내용 요약", "변경 전", "변경 후"])

    prioritized = sorted(
        recent_events,
        key=lambda e: (1 if e.change_type == "baseline_initialized" else 0),
    )
    if prioritized:
        for ev in prioritized[:60]:
            rows.append(
                [
                    ev.timestamp_kst,
                    SOURCE_BADGE_KO.get(ev.source, ev.source),
                    ev.target_id,
                    CHANGE_TYPE_KO.get(ev.change_type, ev.change_type),
                    ev.summary,
                    ev.before[:100] or "-",
                    ev.after[:100] or "-",
                ]
            )
    else:
        rows.append(["-", "-", "-", "-", "감지된 변경 이력이 없습니다.", "-", "-"])

    spec = SheetLayoutSpec(
        section_rows=(0, sec2),
        table_header_rows=(1, hdr2),
        merge_ranges=tuple(merges),
        col_widths=(175, 110, 140, 180, 340, 130, 130),
        frozen_rows=0,
        center_cols=(1, 2, 5, 6),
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
                "fields": "userEnteredFormat(backgroundColor,verticalAlignment,wrapStrategy,borders),userEnteredFormat.textFormat(fontFamily,fontSize,foregroundColor,bold)",
            }
        },
    ]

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

        for c_idx, val in enumerate(rows[r_idx]):
            text = str(val)
            if text.startswith("=HYPERLINK("):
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
                                    "textFormat": {
                                        "bold": True,
                                        "foregroundColor": _hex_rgb("#1155CC"),
                                    }
                                }
                            },
                            "fields": "userEnteredFormat.textFormat(bold,foregroundColor)",
                        }
                    }
                )
                continue

            bg_fg: tuple[str, str] | None = None
            if text.startswith(("⏰", "🔥", "🚨")):
                bg_fg = ("#FCE8E6", "#C5221F")
            elif text.startswith(("📅", "🧪", "⚔️")):
                bg_fg = ("#FEF7E0", "#B06000")
            elif text.startswith(("🏆", "✅")):
                bg_fg = ("#E6F4EA", "#137333")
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


def _write_sheet_with_ws(
    ws: gspread.Worksheet,
    rows: Sequence[Sequence[str]],
    spec: SheetLayoutSpec,
) -> tuple[int, list[dict[str, object]]]:
    max_cols = max((len(r) for r in rows), default=1)
    padded = [list(r) + [""] * (max_cols - len(r)) for r in rows]
    target_rows = max(len(padded) + 5, 45)
    target_cols = max(max_cols, 7)
    if ws.row_count != target_rows or ws.col_count != target_cols:
        ws.resize(rows=target_rows, cols=target_cols)
    ws.clear()
    if padded:
        ws.update(values=padded, range_name="A1", value_input_option="USER_ENTERED")
    reqs = _build_format_requests(ws.id, len(padded), max_cols, padded, spec)
    return len(padded), reqs


def resolve_google_sheet_url(config_url: str) -> str:
    env_url = os.environ.get("GOOGLE_SHEET_URL", "").strip()
    return env_url or config_url.strip()


def sync_to_google_sheet(repo_root: Path) -> int:
    creds = _load_credentials()
    if creds is None:
        print(
            "[WARN] GOOGLE_SERVICE_ACCOUNT_JSON / GOOGLE_SERVICE_ACCOUNT_FILE not set. "
            "Skipping Google Sheet sync."
        )
        return 0

    config = load_monitor_config(repo_root / "targets.yaml")
    sheet_url = resolve_google_sheet_url(config.google_sheet_url)
    if not sheet_url:
        print("[WARN] GOOGLE_SHEET_URL / google_sheet_url is empty. Skipping sync.")
        return 0

    landings: list[LandingSnapshot] = []
    for target in config.landing_targets:
        snap = load_landing_snapshot(repo_root / "snapshots" / "landing" / f"{target.id}.json")
        if snap is not None:
            landings.append(snap)

    naver_ads = load_naver_snapshots(repo_root / "snapshots" / "naver_ads" / "powerlink.json")
    creatives = load_google_creatives(
        repo_root / "snapshots" / "google_ads" / "st_unitas_creatives.json"
    )
    longevity = load_longevity_state(repo_root / "reports" / "longevity_state.json")
    recent_events = load_recent_change_log(repo_root / "reports" / "change_log.jsonl", limit=200)

    now_dt = datetime.now(tz=KST)
    today_kst = now_dt.strftime("%Y-%m-%d")
    updated_kst = now_dt.strftime("%Y-%m-%d %H:%M KST")

    client = gspread.authorize(creds)
    spreadsheet = client.open_by_url(sheet_url)

    # Ensure all 5 tabs exist first so dashboard can link directly to each tab's gid
    ws_dash = _ensure_worksheet(spreadsheet, TAB_DASHBOARD, 60, 7, rename_from=("시트1", "📊 종합_판단가이드"))
    ws_naver = _ensure_worksheet(spreadsheet, TAB_NAVER, 60, 9)
    ws_google = _ensure_worksheet(spreadsheet, TAB_GOOGLE, 60, 8, rename_from=("📢 변경이력_구글광고",))
    ws_promo = _ensure_worksheet(spreadsheet, TAB_PROMO, 150, 8, rename_from=("🔥 프로모션_배너",))
    ws_price = _ensure_worksheet(spreadsheet, TAB_PRICE_LOG, 100, 7, rename_from=("💰 가격_상품비교",))

    tab_gids = {
        TAB_DASHBOARD: ws_dash.id,
        TAB_NAVER: ws_naver.id,
        TAB_GOOGLE: ws_google.id,
        TAB_PROMO: ws_promo.id,
        TAB_PRICE_LOG: ws_price.id,
    }

    dash_rows, dash_spec = build_summary_rows(
        config.brand,
        config.competitor,
        landings,
        creatives,
        len(recent_events),
        updated_kst,
        longevity=longevity,
        today_kst=today_kst,
        naver_ads=naver_ads,
        tab_gids=tab_gids,
    )
    naver_rows, naver_spec = build_naver_ads_rows(naver_ads)
    google_rows, google_spec = build_google_ads_rows(creatives)
    promo_rows, promo_spec = build_promo_rows(landings, longevity, today_kst)
    price_rows, price_spec = build_pricing_and_log_rows(landings, recent_events)

    all_format_reqs: list[dict[str, object]] = []
    counts: dict[str, int] = {}

    for ws, rows, spec in (
        (ws_dash, dash_rows, dash_spec),
        (ws_naver, naver_rows, naver_spec),
        (ws_google, google_rows, google_spec),
        (ws_promo, promo_rows, promo_spec),
        (ws_price, price_rows, price_spec),
    ):
        cnt, reqs = _write_sheet_with_ws(ws, rows, spec)
        counts[ws.title] = cnt
        all_format_reqs.extend(reqs)

    keep_titles = {TAB_DASHBOARD, TAB_NAVER, TAB_GOOGLE, TAB_PROMO, TAB_PRICE_LOG}
    for ws in list(spreadsheet.worksheets()):
        if ws.title in LEGACY_TABS and ws.title not in keep_titles:
            spreadsheet.del_worksheet(ws)

    for idx, ws in enumerate((ws_dash, ws_naver, ws_google, ws_promo, ws_price)):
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
