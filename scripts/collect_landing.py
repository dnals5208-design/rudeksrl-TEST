from __future__ import annotations

import asyncio
from dataclasses import dataclass
import hashlib
import json
import os
import re
from typing import Mapping, Sequence
from urllib.parse import parse_qsl, urlencode, urlparse, urlunparse

from playwright.async_api import Browser, Page, ProxySettings, Request, async_playwright

from scripts.models import (
    AbtSummary,
    AbtVariantSummary,
    BannerItem,
    CtaItem,
    EventItem,
    LandingSnapshot,
    LandingTarget,
    UtmLinkItem,
)

VOLATILE_QUERY_KEYS = frozenset(
    {
        "rnd",
        "ts",
        "_t",
        "timestamp",
        "cache",
        "_",
        "cb",
        "nocache",
        "rand",
        "_gl",
        "_ga",
        "gclid",
        "fbclid",
        "nclid",
    }
)

GNB_NOISE_LINES = frozenset(
    {
        "취업/어학",
        "노량진 학원",
        "대구 학원",
        "부산 제휴학원",
        "경남·창원 제휴학원",
        "신림 학원",
        "커넥츠 프랩",
        "경찰학원",
        "일반경찰",
        "경찰승진",
        "경찰간부",
        "경찰특공대",
        "경찰대편입",
        "형사소송법",
        "경찰실무종합",
        "민법총칙",
        "한국사능력검정",
        "G-TELP/TOEIC",
        "로그인",
        "회원가입",
        "장바구니",
        "고객센터",
        "내 강의실",
    }
)

CTA_PATTERN = re.compile(
    r"(구매|신청|수강|받기|할인|패스|이벤트|자세히|보러가기|혜택|무료|예약|인증)"
)
PRICE_PATTERN = re.compile(r"([0-9][0-9,]{2,9})\s*원")
UPLOAD_DATE_PATTERN = re.compile(r"/(20\d{2}-\d{2}-\d{2})/")
DEADLINE_PATTERN = re.compile(r"(~\s*\d{1,2}/\d{1,2}|\d{1,2}\.\d{1,2}\s*마감)")
EXP_COOKIE_PATTERN = re.compile(
    r"(variant|exp_id|expid|ab_test|abtest|split_test|bucket|hackle|optimizely|_vwo)",
    re.IGNORECASE,
)


@dataclass(frozen=True)
class SessionObservation:
    dom_hash: str
    title: str
    prices: tuple[str, ...]
    headlines: tuple[str, ...]
    banners: tuple[BannerItem, ...]
    ctas: tuple[CtaItem, ...]
    events: tuple[EventItem, ...]
    utm_links: tuple[UtmLinkItem, ...]
    trackers: tuple[str, ...]
    experiment_cookies: tuple[str, ...]
    final_url: str


def normalize_space(text: str) -> str:
    return re.sub(r"\s+", " ", text).strip()


def normalize_url(raw_url: str) -> str:
    cleaned = raw_url.strip()
    if not cleaned or cleaned.startswith("javascript:"):
        return cleaned
    parsed = urlparse(cleaned)
    if not parsed.scheme or not parsed.netloc:
        return cleaned
    filtered_qs = [
        (k, v)
        for k, v in parse_qsl(parsed.query, keep_blank_values=True)
        if k.lower() not in VOLATILE_QUERY_KEYS
    ]
    filtered_qs.sort(key=lambda pair: (pair[0], pair[1]))
    normalized_query = urlencode(filtered_qs, doseq=True)
    return urlunparse(
        (parsed.scheme, parsed.netloc.lower(), parsed.path, "", normalized_query, "")
    )


def extract_upload_date(src: str) -> str:
    match = UPLOAD_DATE_PATTERN.search(src)
    return match.group(1) if match else ""


def extract_prices(text: str) -> tuple[str, ...]:
    found: dict[int, str] = {}
    for match in PRICE_PATTERN.finditer(text):
        digits = match.group(1).replace(",", "")
        if not digits.isdigit():
            continue
        amount = int(digits)
        if amount < 1000:
            continue
        found[amount] = f"{amount:,}원"
    return tuple(found[k] for k in sorted(found))


def extract_deadline(text: str) -> str:
    match = DEADLINE_PATTERN.search(text)
    if not match:
        return ""
    return normalize_space(match.group(1)).replace(" ", "")


def extract_utm_links(links: Sequence[Mapping[str, str]]) -> tuple[UtmLinkItem, ...]:
    items: dict[str, UtmLinkItem] = {}
    for link in links:
        href = str(link.get("href", "")).strip()
        if "utm_" not in href.lower():
            continue
        norm = normalize_url(href)
        qs = dict(parse_qsl(urlparse(norm).query))
        items[norm] = UtmLinkItem(
            url=norm,
            utm_source=qs.get("utm_source", ""),
            utm_medium=qs.get("utm_medium", ""),
            utm_campaign=qs.get("utm_campaign", ""),
            utm_content=qs.get("utm_content", ""),
        )
    return tuple(items[k] for k in sorted(items))


def normalize_trackers(
    request_urls: Sequence[str],
    cookie_names: Sequence[str],
    data_layer_events: Sequence[str],
) -> tuple[str, ...]:
    detected: set[str] = set()
    joined_urls = "\n".join(request_urls)

    for m in re.findall(r"\b(G-[A-Z0-9]{6,12})\b", joined_urls):
        detected.add(f"GA4:{m}")
    for m in re.findall(r"\b(AW-[0-9]{7,12})\b", joined_urls):
        detected.add(f"GoogleAds:{m}")
    for m in re.findall(r"\b(GTM-[A-Z0-9]{5,10})\b", joined_urls):
        detected.add(f"GTM:{m}")
    for m in re.findall(r"\b(UA-[0-9]{5,10}-[0-9]{1,3})\b", joined_urls):
        detected.add(f"UA:{m}")
    for m in re.findall(r"facebook\.net/signals/config/([0-9]{8,20})", joined_urls):
        detected.add(f"MetaPixel:{m}")

    url_signatures: tuple[tuple[str, str], ...] = (
        ("kakaocdn.net/kas/static/kp.js", "KakaoPixel"),
        ("bc.ds.kakao.com", "KakaoPixel"),
        ("wcs.naver.net", "NaverWCS"),
        ("buzzvil.com", "BuzzvilPixel"),
        ("optimizely.com", "ABT:Optimizely"),
        ("visualwebsiteoptimizer.com", "ABT:VWO"),
        ("vwo.com", "ABT:VWO"),
        ("hackle.io", "ABT:Hackle"),
        ("amplitude.com", "ABT:Amplitude"),
        ("beusable.net", "UX:Beusable"),
        ("clarity.ms", "UX:Clarity"),
        ("hotjar.com", "UX:Hotjar"),
        ("airbridge.io", "MMP:Airbridge"),
        ("braze.com", "CRM:Braze"),
        ("criteo.", "Retargeting:Criteo"),
        ("widerplanet.com", "Retargeting:Widerplanet"),
        ("momento.dev", "Retargeting:Momento"),
        ("mobon.net", "Retargeting:Mobon"),
    )
    lower_urls = joined_urls.lower()
    for needle, label in url_signatures:
        if needle in lower_urls:
            detected.add(label)

    for c_name in cookie_names:
        if c_name.startswith("_ga_"):
            detected.add(f"GA4:G-{c_name[4:]}")
        elif c_name == "_fbp":
            detected.add("MetaPixel:cookie")
        elif c_name in ("_fwb", "wcs_bt"):
            detected.add("NaverWCS")

    for ev in data_layer_events:
        if ev.strip():
            detected.add(f"dataLayer:{ev.strip()}")

    return tuple(sorted(detected))


def detect_experiment_cookies(cookie_names: Sequence[str]) -> tuple[str, ...]:
    matched = {name for name in cookie_names if EXP_COOKIE_PATTERN.search(name)}
    return tuple(sorted(matched))


def compute_session_hash(
    title: str,
    prices: Sequence[str],
    headlines: Sequence[str],
    banners: Sequence[BannerItem],
    ctas: Sequence[CtaItem],
) -> str:
    payload = {
        "title": title,
        "prices": list(prices),
        "headlines": list(headlines),
        "banners": [b.to_dict() for b in banners],
        "ctas": [c.to_dict() for c in ctas],
    }
    encoded = json.dumps(payload, ensure_ascii=False, sort_keys=True).encode("utf-8")
    return hashlib.sha256(encoded).hexdigest()[:16]


def summarize_abt_sessions(
    sessions_requested: int,
    observations: Sequence[SessionObservation],
) -> AbtSummary:
    if not observations:
        return AbtSummary(
            sessions_requested=sessions_requested,
            sessions_succeeded=0,
            variant_count=0,
            abt_detected=False,
            experiment_cookies=(),
            diff_fields=(),
            variants=(),
        )

    grouped: dict[str, list[SessionObservation]] = {}
    all_exp_cookies: set[str] = set()
    for obs in observations:
        grouped.setdefault(obs.dom_hash, []).append(obs)
        all_exp_cookies.update(obs.experiment_cookies)

    variants: list[AbtVariantSummary] = []
    for dom_hash in sorted(grouped):
        sample = grouped[dom_hash][0]
        variants.append(
            AbtVariantSummary(
                dom_hash=dom_hash,
                count=len(grouped[dom_hash]),
                title=sample.title,
                prices_sample=sample.prices[:10],
                ctas_sample=tuple(c.text for c in sample.ctas[:10]),
            )
        )

    diff_fields: list[str] = []
    if len(grouped) > 1:
        if len({o.title for o in observations}) > 1:
            diff_fields.append("title")
        if len({o.prices for o in observations}) > 1:
            diff_fields.append("prices")
        if len({o.headlines for o in observations}) > 1:
            diff_fields.append("headlines")
        if len({o.banners for o in observations}) > 1:
            diff_fields.append("banners")
        if len({o.ctas for o in observations}) > 1:
            diff_fields.append("ctas")

    return AbtSummary(
        sessions_requested=sessions_requested,
        sessions_succeeded=len(observations),
        variant_count=len(grouped),
        abt_detected=len(grouped) > 1,
        experiment_cookies=tuple(sorted(all_exp_cookies)),
        diff_fields=tuple(diff_fields),
        variants=tuple(variants),
    )


def _extract_banner_link(raw_href: str, page_url: str) -> str:
    href = raw_href.strip()
    if href.startswith("javascript:site_banner_link"):
        m = re.search(r"'(https?://[^']+)'", href)
        if m:
            return normalize_url(m.group(1))
    if href.startswith(("http://", "https://")):
        return normalize_url(href)
    return normalize_url(page_url)


def _normalize_banners(
    raw_imgs: Sequence[Mapping[str, str]], page_url: str = ""
) -> tuple[BannerItem, ...]:
    dedup: dict[tuple[str, str], BannerItem] = {}
    for img in raw_imgs:
        src = normalize_url(str(img.get("src", "")))
        alt = normalize_space(str(img.get("alt", "")))
        if not src or src.startswith("data:"):
            continue
        lower_src = src.lower()
        is_banner_asset = any(
            k in lower_src for k in ("dangiadm", "banner", "event", "main", "promotion")
        )
        if not alt and not is_banner_asset:
            continue
        if "header_logo" in lower_src or "icon" in lower_src:
            continue
        upload_date = extract_upload_date(src)
        link_url = _extract_banner_link(str(img.get("href", "")), page_url)
        dedup[(alt, src)] = BannerItem(
            alt=alt, src=src, upload_date=upload_date, link_url=link_url
        )
    return tuple(dedup[k] for k in sorted(dedup))


def _normalize_ctas(raw_ctas: Sequence[Mapping[str, str]]) -> tuple[CtaItem, ...]:
    dedup: dict[tuple[str, str], CtaItem] = {}
    for item in raw_ctas:
        text = normalize_space(str(item.get("text", "")))[:80]
        href = str(item.get("href", "")).strip()
        if not text or not CTA_PATTERN.search(text):
            continue
        if href.startswith("javascript:site_banner_link"):
            m = re.search(r"'(https?://[^']+)'", href)
            href = normalize_url(m.group(1)) if m else "javascript:banner_link"
        elif href.startswith("javascript:"):
            href = "javascript:action"
        else:
            href = normalize_url(href)
        dedup[(text, href)] = CtaItem(text=text, href=href)
    return tuple(dedup[k] for k in sorted(dedup))


def _normalize_headlines(raw_headings: Sequence[str]) -> tuple[str, ...]:
    seen: set[str] = set()
    for raw in raw_headings:
        text = normalize_space(raw)
        if len(text) < 4 or len(text) > 140:
            continue
        if text in GNB_NOISE_LINES:
            continue
        seen.add(text)
    return tuple(sorted(seen)[:40])


def _normalize_events(
    kind: str, raw_links: Sequence[Mapping[str, str]]
) -> tuple[EventItem, ...]:
    dedup: dict[str, EventItem] = {}
    for link in raw_links:
        href = normalize_url(str(link.get("href", "")))
        text = normalize_space(str(link.get("text", "")))
        if not href.startswith(("http://", "https://")):
            continue
        is_promo = "/promotion/" in href.lower() or (
            kind == "event" and "/event/" in href.lower()
        )
        if not is_promo:
            continue
        if not text or text in ("이벤트", "진행중인 이벤트", "관심 이벤트", "종료된 이벤트"):
            continue
        dedup[href] = EventItem(
            title=text[:120],
            deadline=extract_deadline(text),
            url=href,
        )
    return tuple(dedup[k] for k in sorted(dedup))


def is_blocked_page(status: int, title: str, body_text: str) -> bool:
    if status >= 400 or status <= 0:
        return True
    trimmed_body = body_text.strip()
    if len(trimmed_body) < 500:
        combined = f"{title} {trimmed_body}".lower()
        if any(
            marker in combined
            for marker in ("403 forbidden", "access denied", "cloudfront", "request blocked")
        ):
            return True
    return False


async def _collect_single_session(
    browser: Browser, target: LandingTarget
) -> SessionObservation:
    context = await browser.new_context(
        locale="ko-KR",
        viewport={"width": 1440, "height": 900},
        user_agent=(
            "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
            "AppleWebKit/537.36 (KHTML, like Gecko) "
            "Chrome/131.0.0.0 Safari/537.36"
        ),
    )
    page: Page = await context.new_page()
    request_urls: list[str] = []

    def on_request(req: Request) -> None:
        if req.resource_type in ("script", "xhr", "fetch", "image"):
            request_urls.append(req.url)

    page.on("request", on_request)
    try:
        resp = await page.goto(target.url, wait_until="domcontentloaded", timeout=30000)
        http_status = resp.status if resp is not None else 0
        if http_status >= 400 or http_status == 0:
            raise RuntimeError(f"HTTP {http_status} blocked/failed for {target.url}")
        await page.wait_for_timeout(3000)

        dom_data = await page.evaluate(
            """() => {
                const bodyText = (document.body && document.body.innerText) ? document.body.innerText : "";
                const headings = Array.from(
                    document.querySelectorAll('h1, h2, h3, .tit, .title, [class*="tit"], [class*="pass"], [class*="event"]')
                ).map(el => (el.innerText || "").trim());
                const imgs = Array.from(document.querySelectorAll("img")).map(img => {
                    const anchor = img.closest("a");
                    return {
                        alt: (img.alt || "").trim(),
                        src: img.currentSrc || img.src || "",
                        href: anchor ? (anchor.getAttribute("href") || anchor.href || "") : ""
                    };
                });
                const ctas = Array.from(document.querySelectorAll("a, button")).map(el => ({
                    text: (el.innerText || "").trim(),
                    href: el.href || el.getAttribute("href") || ""
                }));
                const links = Array.from(document.querySelectorAll("a[href]")).map(a => ({
                    text: (a.innerText || a.getAttribute("title") || (a.querySelector("img") ? a.querySelector("img").alt : "") || "").trim(),
                    href: a.href || ""
                }));
                const dlEvents = Array.isArray(window.dataLayer)
                    ? window.dataLayer.map(x => (x && typeof x === "object" && x.event) ? String(x.event) : "").filter(Boolean)
                    : [];
                return {
                    title: document.title || "",
                    finalUrl: location.href,
                    bodyText,
                    headings,
                    imgs,
                    ctas,
                    links,
                    dlEvents
                };
            }"""
        )
        cookies = await context.cookies()
    finally:
        await context.close()

    cookie_names = [str(c.get("name", "")) for c in cookies]
    title = normalize_space(str(dom_data.get("title", "")))
    final_url = normalize_url(str(dom_data.get("finalUrl", target.url)))
    body_text = str(dom_data.get("bodyText", ""))
    if is_blocked_page(http_status, title, body_text):
        raise RuntimeError(f"Blocked/error page detected (status={http_status}, title={title})")

    prices = extract_prices(body_text)
    headlines = _normalize_headlines(
        [str(x) for x in dom_data.get("headings", [])]
    )
    banners = _normalize_banners(dom_data.get("imgs", []), target.url)
    ctas = _normalize_ctas(dom_data.get("ctas", []))
    events = _normalize_events(target.kind, dom_data.get("links", []))
    utm_links = extract_utm_links(dom_data.get("links", []))
    trackers = normalize_trackers(
        request_urls, cookie_names, [str(x) for x in dom_data.get("dlEvents", [])]
    )
    exp_cookies = detect_experiment_cookies(cookie_names)
    dom_hash = compute_session_hash(title, prices, headlines, banners, ctas)

    return SessionObservation(
        dom_hash=dom_hash,
        title=title,
        prices=prices,
        headlines=headlines,
        banners=banners,
        ctas=ctas,
        events=events,
        utm_links=utm_links,
        trackers=trackers,
        experiment_cookies=exp_cookies,
        final_url=final_url,
    )


async def collect_target(
    browser: Browser, target: LandingTarget, max_retries: int = 2
) -> LandingSnapshot:
    observations: list[SessionObservation] = []
    errors: list[str] = []

    for _ in range(target.abt_sessions):
        last_err = ""
        for attempt in range(max_retries + 1):
            try:
                obs = await _collect_single_session(browser, target)
                observations.append(obs)
                last_err = ""
                break
            except Exception as exc:
                last_err = f"{type(exc).__name__}: {exc}"
                if attempt < max_retries:
                    await asyncio.sleep(1.5 * (attempt + 1))
        if last_err:
            errors.append(last_err)

    abt = summarize_abt_sessions(target.abt_sessions, observations)
    if not observations:
        return LandingSnapshot(
            target_id=target.id,
            target_name=target.name,
            kind=target.kind,
            url=target.url,
            final_url=target.url,
            status_ok=False,
            error="; ".join(errors) or "No sessions succeeded",
            title="",
            prices=(),
            headlines=(),
            banners=(),
            ctas=(),
            events=(),
            utm_links=(),
            trackers=(),
            abt=abt,
        )

    # Pick deterministic canonical observation (most frequent variant, tie-break by dom_hash)
    freq: dict[str, int] = {}
    for obs in observations:
        freq[obs.dom_hash] = freq.get(obs.dom_hash, 0) + 1
    canonical = max(observations, key=lambda o: (freq[o.dom_hash], o.dom_hash))
    merged_trackers = tuple(
        sorted({t for obs in observations for t in obs.trackers})
    )

    return LandingSnapshot(
        target_id=target.id,
        target_name=target.name,
        kind=target.kind,
        url=target.url,
        final_url=canonical.final_url,
        status_ok=True,
        error="; ".join(errors),
        title=canonical.title,
        prices=canonical.prices,
        headlines=canonical.headlines,
        banners=canonical.banners,
        ctas=canonical.ctas,
        events=canonical.events,
        utm_links=canonical.utm_links,
        trackers=merged_trackers,
        abt=abt,
    )


async def collect_all_landings(
    targets: Sequence[LandingTarget],
) -> list[LandingSnapshot]:
    snapshots: list[LandingSnapshot] = []
    proxy_url = os.environ.get("LANDING_PROXY_URL", "").strip()
    proxy_cfg: ProxySettings | None = {"server": proxy_url} if proxy_url else None
    async with async_playwright() as p:
        browser = await p.chromium.launch(headless=True, proxy=proxy_cfg)
        try:
            for target in targets:
                snap = await collect_target(browser, target)
                snapshots.append(snap)
        finally:
            await browser.close()
    return snapshots
