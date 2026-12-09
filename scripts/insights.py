from __future__ import annotations

from datetime import date, datetime
import re
from urllib.parse import unquote, urlparse

from scripts.models import GoogleCreative

NOISE_BANNER_ALTS = frozenset(
    {
        "#",
        "닫기",
        "오늘하루 보지 않기",
        "선생님 이미지",
        "중근사마 카페",
        "공숲 커뮤니티",
        "경단기",
    }
)

NOISE_BANNER_SRC_TOKENS = (
    "header_logo",
    "/dim/closed",
    "teacher_img",
    "review_slide",
    "teacher_slide",
    "gongsoop",
    "top_cafe_img",
    "/icon",
)

NOISE_HEADLINE_EXACT = frozenset(
    {
        "개인정보",
        "개인정보 수집 및 이용 동의 (필수)",
        "사용 가능한 쿠폰",
        "혜택 n/a",
        "공지사항",
        "공숲 커뮤니티",
        "경단기 학원",
        "경단기 BEST 강좌 교재",
        "경단기 HOT",
        "경단기 Youtube BEST",
        "경단기 최고의 선생님",
        "T-PASS 타사 환승 재도전 경찰 승진 경찰 간부",
    }
)

NOISE_HEADLINE_SUBSTRINGS = (
    "캐시 결합 상품",
    "개인정보 수집",
    "필수 사항 확인",
)

GYUNG_KEYWORDS = (
    "경단기",
    "경찰",
    "김중근",
    "강해준",
    "김건호",
    "이은영",
    "형사법",
    "경찰학",
    "경파르타",
    "폴카칩",
    "순경",
    "경간부",
)

GONG_KEYWORDS = ("공단기", "psat", "7급", "9급", "소방단기", "기술단기", "공무원")
OTHER_ST_KEYWORDS = ("법무사", "노무사", "감정평가사", "세무사", "변리사", "토익", "리부트")


def is_noise_banner(alt: str, src: str) -> bool:
    clean_alt = alt.strip()
    if clean_alt in NOISE_BANNER_ALTS:
        return True
    lower_src = src.lower()
    if any(tok in lower_src for tok in NOISE_BANNER_SRC_TOKENS):
        return True
    return False


def is_gyung_event(url: str) -> bool:
    parsed = urlparse(url.strip())
    host = parsed.netloc.lower()
    path = parsed.path.lower()
    if host == "gyung.conects.com":
        return True
    if host == "event.conects.com" and "/gyung/" in path:
        return True
    return False


def is_noise_headline(text: str) -> bool:
    clean = text.strip()
    if not clean or clean in NOISE_HEADLINE_EXACT:
        return True
    if any(sub in clean for sub in NOISE_HEADLINE_SUBSTRINGS):
        return True
    return False


def decode_banner_title(alt: str, src: str) -> str:
    clean_alt = alt.strip()
    if clean_alt and clean_alt != "#":
        return clean_alt
    filename = unquote(src.rsplit("/", 1)[-1].split("?", 1)[0])
    return filename or src


def compute_deadline_dday(deadline: str, ref_date_str: str) -> tuple[str, int | None]:
    if not deadline:
        return ("", None)
    match = re.search(r"(\d{1,2})\s*[/\.]\s*(\d{1,2})", deadline)
    if not match:
        return (deadline, None)
    month = int(match.group(1))
    day = int(match.group(2))
    try:
        ref = datetime.strptime(ref_date_str, "%Y-%m-%d").date()
        target = date(ref.year, month, day)
        if (target - ref).days < -180:
            target = date(ref.year + 1, month, day)
    except ValueError:
        return (deadline, None)

    diff = (target - ref).days
    if diff > 0:
        return (f"D-{diff} ({month}/{day})", diff)
    if diff == 0:
        return (f"D-DAY ({month}/{day})", 0)
    return (f"마감경과 ({month}/{day})", diff)


def classify_st_unitas_brand(creative: GoogleCreative) -> tuple[str, str]:
    text = f"{creative.preview_text} {creative.domain}".lower()
    if not creative.preview_text.strip():
        brand = "문구 미추출"
    elif any(k in text for k in GYUNG_KEYWORDS):
        brand = "경단기 / 경찰"
    elif any(k in text for k in GONG_KEYWORDS):
        brand = "공단기 / 공무원"
    elif any(k in text for k in OTHER_ST_KEYWORDS):
        brand = "에스티 타브랜드"
    else:
        brand = "에스티 일반"

    if creative.longevity_days >= 30:
        eff = "🏆 30일+ 위너"
    elif creative.longevity_days >= 14:
        eff = "✅ 2주+ 검증"
    else:
        eff = "🧪 테스트중"
    return (brand, eff)
