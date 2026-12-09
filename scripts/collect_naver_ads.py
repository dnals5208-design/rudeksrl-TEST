from __future__ import annotations

import asyncio
import random
import re
from typing import Sequence
from urllib.parse import quote_plus

from bs4 import BeautifulSoup
from playwright.async_api import Browser, async_playwright

from scripts.models import NaverAdEntry, NaverAdsConfig, NaverKeywordSnapshot

NAVER_UI_NOISE = (
    "네이버 아이디로 로그인 가능합니다",
    "네이버 아이디로 로그인",
    "네이버페이",
    "Naver Pay",
    "네이버 로그인",
    "서비스 자세히 보기",
    "서비스 보기",
    "광고집행기간",
    "공식",
    "톡톡",
    "파워링크",
)

PC_UA = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
    "AppleWebKit/537.36 (KHTML, like Gecko) "
    "Chrome/131.0.0.0 Safari/537.36"
)
MO_UA = (
    "Mozilla/5.0 (Linux; Android 13; SM-S908B) "
    "AppleWebKit/537.36 (KHTML, like Gecko) "
    "Chrome/131.0.0.0 Mobile Safari/537.36"
)


def clean_naver_ad_text(text: str) -> str:
    if not text:
        return ""
    cleaned = text
    for noise in NAVER_UI_NOISE:
        cleaned = cleaned.replace(noise, " ")
    return re.sub(r"\s+", " ", cleaned).strip()


def build_naver_ad_search_url(keyword: str, device: str) -> str:
    encoded = quote_plus(keyword)
    if device == "PC":
        return f"https://ad.search.naver.com/search.naver?where=ad&query={encoded}"
    return f"https://m.ad.search.naver.com/search.naver?where=m_expd&query={encoded}"


def parse_naver_powerlink_html(html: str) -> list[NaverAdEntry]:
    if not html.strip():
        return []
    soup = BeautifulSoup(html, "html.parser")

    candidates = soup.select("ol.lst_type > li[data-index], ul.lst_type > li[data-index]")
    if not candidates:
        container = (
            soup.select_one("ol.lst_type, ul.lst_type")
            or soup.select_one(".ad_section ol, .ad_section ul")
            or soup.select_one("#content ol, #content ul")
        )
        if container is not None:
            candidates = container.find_all("li", recursive=False)
    if not candidates:
        candidates = soup.select("ul > li, ol > li")

    entries: list[NaverAdEntry] = []
    rank = 1
    for item in candidates:
        url_el = item.select_one(
            ".url, .etc, .url_area, .ad_domain, .domain, span.url, .txt_url, a.txt_link, a.url, a.lnk_url"
        )
        if url_el is None:
            continue
        if item.select_one('.ad_brand, .brand_ad, [class*="brand"]') is not None:
            continue

        display_url = clean_naver_ad_text(url_el.get_text(" ", strip=True))
        title_els = item.select(".tit_wrap, .tit_area, .lnk_tit, .tit, .inner_tit, a.txt_link")
        title_raw = ""
        if title_els:
            title_raw = max(
                (el.get_text(" ", strip=True) for el in title_els),
                key=len,
                default="",
            )
        if not title_raw:
            anchor_texts = [
                a.get_text(" ", strip=True)
                for a in item.select("a")
                if len(a.get_text(" ", strip=True)) > 2
                and display_url not in a.get_text(" ", strip=True)
            ]
            if anchor_texts:
                title_raw = max(anchor_texts, key=len)

        desc_el = item.select_one(".desc_area, .dsc, .ad_dsc, .link_desc, a.desc")
        if desc_el is not None:
            desc_raw = desc_el.get_text(" ", strip=True)
        else:
            full = item.get_text(" ", strip=True)
            if title_raw:
                full = full.replace(title_raw, " ")
            if display_url:
                full = full.replace(display_url, " ")
            desc_raw = full

        title = clean_naver_ad_text(title_raw)[:100]
        desc = clean_naver_ad_text(desc_raw)[:180]
        if len(title) <= 1:
            continue

        entries.append(
            NaverAdEntry(
                rank=rank,
                title=title,
                desc=desc,
                display_url=display_url[:100],
            )
        )
        rank += 1

    return entries


def _matches_any(entry: NaverAdEntry, identifiers: Sequence[str]) -> bool:
    combined = f"{entry.display_url} {entry.title} {entry.desc}".lower()
    return any(iden.lower() in combined for iden in identifiers)


def summarize_naver_keyword(
    keyword: str,
    device: str,
    entries: Sequence[NaverAdEntry],
    hackers_identifiers: Sequence[str],
    gyung_identifiers: Sequence[str],
    search_url: str,
    error: str = "",
) -> NaverKeywordSnapshot:
    if error and not entries:
        return NaverKeywordSnapshot(
            keyword=keyword,
            device=device,
            status_ok=False,
            error=error,
            total_ads=0,
            hackers_rank=None,
            hackers_title="",
            hackers_desc="",
            gyung_rank=None,
            gyung_title="",
            gyung_desc="",
            top3_summary="",
            search_url=search_url,
        )

    hackers_hit = next(
        (e for e in entries if _matches_any(e, hackers_identifiers)),
        None,
    )
    gyung_hit = next(
        (e for e in entries if _matches_any(e, gyung_identifiers)),
        None,
    )
    top3 = " / ".join(
        f"{e.rank}.{e.title[:22]}" for e in entries[:3]
    )

    return NaverKeywordSnapshot(
        keyword=keyword,
        device=device,
        status_ok=True,
        error=error,
        total_ads=len(entries),
        hackers_rank=hackers_hit.rank if hackers_hit else None,
        hackers_title=hackers_hit.title if hackers_hit else "",
        hackers_desc=hackers_hit.desc if hackers_hit else "",
        gyung_rank=gyung_hit.rank if gyung_hit else None,
        gyung_title=gyung_hit.title if gyung_hit else "",
        gyung_desc=gyung_hit.desc if gyung_hit else "",
        top3_summary=top3,
        search_url=search_url,
    )


async def _collect_one_keyword(
    browser: Browser,
    keyword: str,
    device: str,
    config: NaverAdsConfig,
    max_retries: int = 2,
) -> NaverKeywordSnapshot:
    search_url = build_naver_ad_search_url(keyword, device)
    ua = MO_UA if device == "MO" else PC_UA
    last_err = ""

    for attempt in range(max_retries + 1):
        context = await browser.new_context(
            locale="ko-KR",
            viewport={"width": 390, "height": 844}
            if device == "MO"
            else {"width": 1440, "height": 900},
            user_agent=ua,
        )
        page = await context.new_page()
        try:
            await asyncio.sleep(random.uniform(0.4, 0.9))
            resp = await page.goto(search_url, wait_until="domcontentloaded", timeout=20000)
            status = resp.status if resp is not None else 0
            if status >= 400 or status == 0:
                raise RuntimeError(f"HTTP {status} for {search_url}")
            await page.wait_for_timeout(1000)
            html = await page.content()
            entries = parse_naver_powerlink_html(html)
            if not entries and attempt < max_retries:
                last_err = "Empty ad list"
                await asyncio.sleep(1.5 * (attempt + 1))
                continue
            return summarize_naver_keyword(
                keyword=keyword,
                device=device,
                entries=entries,
                hackers_identifiers=config.hackers_identifiers,
                gyung_identifiers=config.gyung_identifiers,
                search_url=search_url,
            )
        except Exception as exc:
            last_err = f"{type(exc).__name__}: {exc}"
            if attempt < max_retries:
                await asyncio.sleep(1.5 * (attempt + 1))
        finally:
            await context.close()

    return summarize_naver_keyword(
        keyword=keyword,
        device=device,
        entries=(),
        hackers_identifiers=config.hackers_identifiers,
        gyung_identifiers=config.gyung_identifiers,
        search_url=search_url,
        error=last_err or "Failed to collect Naver ads",
    )


async def collect_naver_search_ads(
    config: NaverAdsConfig,
) -> list[NaverKeywordSnapshot]:
    if not config.keywords:
        return []
    results: list[NaverKeywordSnapshot] = []
    async with async_playwright() as p:
        browser = await p.chromium.launch(headless=True)
        try:
            for kw in config.keywords:
                for dev in config.devices:
                    snap = await _collect_one_keyword(browser, kw, dev, config)
                    results.append(snap)
        finally:
            await browser.close()
    results.sort(key=lambda s: (s.keyword, s.device))
    return results
