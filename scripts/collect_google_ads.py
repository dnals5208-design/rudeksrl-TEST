from __future__ import annotations

from datetime import datetime, timedelta, timezone
import re
from typing import Mapping, Sequence
from urllib.parse import parse_qs, urlparse

from playwright.async_api import Response, async_playwright

from scripts.models import GoogleAdsConfig, GoogleCreative

KST = timezone(timedelta(hours=9))

FORMAT_MAP: dict[int, str] = {
    1: "TEXT",
    2: "IMAGE",
    3: "VIDEO",
}

PREVIEW_NOISE_PATTERNS = (
    "fletchCallback",
    "googleusercontent",
    "adstransparency",
)


def map_ad_format(raw_format: object) -> str:
    if isinstance(raw_format, int):
        return FORMAT_MAP.get(raw_format, f"UNKNOWN({raw_format})")
    return "UNKNOWN"


def unix_ts_to_kst_date(raw_ts: object) -> str:
    if raw_ts is None:
        return ""
    try:
        seconds = int(str(raw_ts))
    except ValueError:
        return ""
    if seconds <= 0:
        return ""
    return datetime.fromtimestamp(seconds, tz=KST).strftime("%Y-%m-%d")


def compute_longevity_days(first_date: str, last_date: str) -> int:
    if not first_date or not last_date:
        return 0
    try:
        d1 = datetime.strptime(first_date, "%Y-%m-%d").date()
        d2 = datetime.strptime(last_date, "%Y-%m-%d").date()
    except ValueError:
        return 0
    return max(1, (d2 - d1).days + 1)


def extract_korean_preview_text(js_body: str, max_len: int = 240) -> str:
    if not js_body:
        return ""
    decoded = (
        js_body.replace("\\x27", "'")
        .replace("\\x22", '"')
        .replace("\\x3e", " ")
        .replace("\\x3c", " ")
        .replace("\\u0027", "'")
        .replace("\\u0022", '"')
        .replace("\\u003e", " ")
        .replace("\\u003c", " ")
    )
    decoded = re.sub(r"\bx(?:3e|3c|27|22)\b", " ", decoded, flags=re.IGNORECASE)
    decoded = re.sub(r"\bx(?:3e|3c|27|22)(?=[가-힣A-Za-z0-9])", " ", decoded, flags=re.IGNORECASE)
    candidates = re.findall(r"[가-힣0-9A-Za-z·\-\+\s%~!,\.\(\)\[\]]{4,80}", decoded)
    cleaned: list[str] = []
    seen: set[str] = set()
    for raw in candidates:
        text = re.sub(r"\s+", " ", raw).strip(" \"'\\,")
        if not re.search(r"[가-힣]{2,}", text):
            continue
        if any(noise in text for noise in PREVIEW_NOISE_PATTERNS):
            continue
        if text not in seen:
            seen.add(text)
            cleaned.append(text)
        if len(cleaned) >= 8:
            break
    joined = " | ".join(cleaned)
    return joined[:max_len]


def match_gyung_keywords(
    text: str, keywords: Sequence[str]
) -> tuple[bool, tuple[str, ...]]:
    lower_text = text.lower()
    matched = tuple(
        sorted({kw for kw in keywords if kw.lower() in lower_text})
    )
    return (len(matched) > 0, matched)


def _extract_numeric_creative_id(preview_url: str) -> str:
    if not preview_url:
        return ""
    qs = parse_qs(urlparse(preview_url).query)
    vals = qs.get("creativeId", [])
    return vals[0] if vals else ""


def parse_search_creatives_items(
    raw_items: Sequence[Mapping[str, object]],
    preview_by_numeric_id: Mapping[str, str],
    config: GoogleAdsConfig,
) -> list[GoogleCreative]:
    by_id: dict[str, GoogleCreative] = {}
    for item in raw_items:
        creative_id = str(item.get("2", "")).strip()
        if not creative_id:
            continue
        advertiser_id = str(item.get("1", config.advertiser_id)).strip()
        advertiser_name = str(item.get("12", config.advertiser_name)).strip()
        domain = str(item.get("14", "")).strip()
        ad_format = map_ad_format(item.get("4"))

        raw_first = item.get("6")
        first_ts = raw_first.get("1") if isinstance(raw_first, Mapping) else None
        raw_last = item.get("7")
        last_ts = raw_last.get("1") if isinstance(raw_last, Mapping) else None

        first_date = unix_ts_to_kst_date(first_ts)
        last_date = unix_ts_to_kst_date(last_ts)
        longevity = compute_longevity_days(first_date, last_date)

        preview_url = ""
        field3 = item.get("3")
        if isinstance(field3, Mapping):
            sub1 = field3.get("1")
            if isinstance(sub1, Mapping):
                preview_url = str(sub1.get("4", ""))

        numeric_id = _extract_numeric_creative_id(preview_url)
        preview_text = preview_by_numeric_id.get(numeric_id, "")
        is_gyung, matched_kw = match_gyung_keywords(
            f"{preview_text} {domain} {advertiser_name}", config.gyung_keywords
        )
        detail_url = (
            f"https://adstransparency.google.com/advertiser/"
            f"{advertiser_id}/creative/{creative_id}?region={config.region}"
        )

        by_id[creative_id] = GoogleCreative(
            creative_id=creative_id,
            advertiser_id=advertiser_id,
            advertiser_name=advertiser_name,
            domain=domain,
            ad_format=ad_format,
            first_shown_date=first_date,
            last_shown_date=last_date,
            longevity_days=longevity,
            preview_text=preview_text,
            is_gyung_related=is_gyung,
            matched_keywords=matched_kw,
            detail_url=detail_url,
        )

    return [by_id[k] for k in sorted(by_id)]


async def collect_google_ads_transparency(
    config: GoogleAdsConfig,
) -> tuple[list[GoogleCreative], str]:
    """Passively capture SearchCreatives RPC and preview scripts from Google Ads Transparency."""
    raw_items: list[Mapping[str, object]] = []
    preview_by_numeric_id: dict[str, str] = {}
    errors: list[str] = []

    target_urls = (
        f"https://adstransparency.google.com/advertiser/{config.advertiser_id}"
        f"?region={config.region}&format=TEXT",
        f"https://adstransparency.google.com/advertiser/{config.advertiser_id}"
        f"?region={config.region}",
    )

    async with async_playwright() as p:
        browser = await p.chromium.launch(headless=True)
        context = await browser.new_context(
            locale="ko-KR", viewport={"width": 1440, "height": 900}
        )
        page = await context.new_page()

        async def on_response(resp: Response) -> None:
            url = resp.url
            if "SearchCreatives" in url and resp.status == 200:
                try:
                    data = await resp.json()
                    if isinstance(data, Mapping):
                        items = data.get("1")
                        if isinstance(items, list):
                            for entry in items:
                                if isinstance(entry, Mapping):
                                    raw_items.append(entry)
                except Exception as exc:
                    errors.append(f"SearchCreatives parse error: {exc}")
            elif (
                "displayads-formats.googleusercontent.com/ads/preview/content.js"
                in url
                and resp.status == 200
            ):
                numeric_id = _extract_numeric_creative_id(url)
                if numeric_id:
                    try:
                        body = await resp.text()
                        extracted = extract_korean_preview_text(body)
                        if extracted:
                            preview_by_numeric_id[numeric_id] = extracted
                    except Exception as exc:
                        errors.append(f"Preview response error: {exc}")

        page.on("response", on_response)
        try:
            for url in target_urls:
                try:
                    await page.goto(url, wait_until="domcontentloaded", timeout=30000)
                    await page.wait_for_timeout(4500)
                except Exception as exc:
                    errors.append(f"Navigation error ({url}): {exc}")
        finally:
            await context.close()
            await browser.close()

    creatives = parse_search_creatives_items(
        raw_items, preview_by_numeric_id, config
    )
    return creatives, "; ".join(errors)
