from __future__ import annotations

from dataclasses import dataclass, field
import json
from pathlib import Path
from typing import Mapping, Sequence
import yaml


@dataclass(frozen=True)
class LandingTarget:
    id: str
    name: str
    url: str
    kind: str
    abt_sessions: int = 1

    def __post_init__(self) -> None:
        if not self.id.strip():
            raise ValueError("LandingTarget.id must not be empty")
        if not self.name.strip():
            raise ValueError(f"LandingTarget({self.id}).name must not be empty")
        if not self.url.startswith(("http://", "https://")):
            raise ValueError(f"LandingTarget({self.id}).url must be http(s): {self.url}")
        if self.kind not in ("main", "freepass", "event", "promotion"):
            raise ValueError(f"LandingTarget({self.id}).kind invalid: {self.kind}")
        if self.abt_sessions < 1:
            raise ValueError(f"LandingTarget({self.id}).abt_sessions must be >= 1")


@dataclass(frozen=True)
class GoogleAdsConfig:
    advertiser_id: str
    advertiser_name: str
    region: str
    gyung_keywords: tuple[str, ...]

    def __post_init__(self) -> None:
        if not self.advertiser_id.startswith("AR"):
            raise ValueError(f"Invalid advertiser_id: {self.advertiser_id}")
        if not self.region.strip():
            raise ValueError("GoogleAdsConfig.region must not be empty")


@dataclass(frozen=True)
class NaverAdsConfig:
    keywords: tuple[str, ...] = ()
    devices: tuple[str, ...] = ("PC", "MO")
    hackers_identifiers: tuple[str, ...] = ()
    gyung_identifiers: tuple[str, ...] = ()

    def __post_init__(self) -> None:
        for dev in self.devices:
            if dev not in ("PC", "MO"):
                raise ValueError(f"NaverAdsConfig.devices invalid: {dev}")


@dataclass(frozen=True)
class MonitorConfig:
    brand: str
    competitor: str
    google_sheet_url: str
    landing_targets: tuple[LandingTarget, ...]
    google_ads_transparency: GoogleAdsConfig
    naver_search_ads: NaverAdsConfig = field(default_factory=NaverAdsConfig)


@dataclass(frozen=True)
class BannerItem:
    alt: str
    src: str
    upload_date: str
    link_url: str = ""

    def to_dict(self) -> dict[str, str]:
        return {
            "alt": self.alt,
            "src": self.src,
            "upload_date": self.upload_date,
            "link_url": self.link_url,
        }

    @classmethod
    def from_dict(cls, data: Mapping[str, object]) -> BannerItem:
        return cls(
            alt=str(data.get("alt", "")),
            src=str(data.get("src", "")),
            upload_date=str(data.get("upload_date", "")),
            link_url=str(data.get("link_url", "")),
        )


@dataclass(frozen=True)
class CtaItem:
    text: str
    href: str

    def to_dict(self) -> dict[str, str]:
        return {"text": self.text, "href": self.href}

    @classmethod
    def from_dict(cls, data: Mapping[str, object]) -> CtaItem:
        return cls(text=str(data.get("text", "")), href=str(data.get("href", "")))


@dataclass(frozen=True)
class EventItem:
    title: str
    deadline: str
    url: str

    def to_dict(self) -> dict[str, str]:
        return {"title": self.title, "deadline": self.deadline, "url": self.url}

    @classmethod
    def from_dict(cls, data: Mapping[str, object]) -> EventItem:
        return cls(
            title=str(data.get("title", "")),
            deadline=str(data.get("deadline", "")),
            url=str(data.get("url", "")),
        )


@dataclass(frozen=True)
class UtmLinkItem:
    url: str
    utm_source: str
    utm_medium: str
    utm_campaign: str
    utm_content: str

    def to_dict(self) -> dict[str, str]:
        return {
            "url": self.url,
            "utm_source": self.utm_source,
            "utm_medium": self.utm_medium,
            "utm_campaign": self.utm_campaign,
            "utm_content": self.utm_content,
        }

    @classmethod
    def from_dict(cls, data: Mapping[str, object]) -> UtmLinkItem:
        return cls(
            url=str(data.get("url", "")),
            utm_source=str(data.get("utm_source", "")),
            utm_medium=str(data.get("utm_medium", "")),
            utm_campaign=str(data.get("utm_campaign", "")),
            utm_content=str(data.get("utm_content", "")),
        )


@dataclass(frozen=True)
class AbtVariantSummary:
    dom_hash: str
    count: int
    title: str
    prices_sample: tuple[str, ...]
    ctas_sample: tuple[str, ...]

    def to_dict(self) -> dict[str, object]:
        return {
            "dom_hash": self.dom_hash,
            "count": self.count,
            "title": self.title,
            "prices_sample": list(self.prices_sample),
            "ctas_sample": list(self.ctas_sample),
        }

    @classmethod
    def from_dict(cls, data: Mapping[str, object]) -> AbtVariantSummary:
        raw_prices = data.get("prices_sample", [])
        raw_ctas = data.get("ctas_sample", [])
        return cls(
            dom_hash=str(data.get("dom_hash", "")),
            count=int(str(data.get("count", 0))),
            title=str(data.get("title", "")),
            prices_sample=tuple(str(x) for x in raw_prices) if isinstance(raw_prices, list) else (),
            ctas_sample=tuple(str(x) for x in raw_ctas) if isinstance(raw_ctas, list) else (),
        )


@dataclass(frozen=True)
class AbtSummary:
    sessions_requested: int
    sessions_succeeded: int
    variant_count: int
    abt_detected: bool
    experiment_cookies: tuple[str, ...]
    diff_fields: tuple[str, ...]
    variants: tuple[AbtVariantSummary, ...]

    def to_dict(self) -> dict[str, object]:
        return {
            "sessions_requested": self.sessions_requested,
            "sessions_succeeded": self.sessions_succeeded,
            "variant_count": self.variant_count,
            "abt_detected": self.abt_detected,
            "experiment_cookies": list(self.experiment_cookies),
            "diff_fields": list(self.diff_fields),
            "variants": [v.to_dict() for v in self.variants],
        }

    @classmethod
    def from_dict(cls, data: Mapping[str, object]) -> AbtSummary:
        raw_cookies = data.get("experiment_cookies", [])
        raw_diff = data.get("diff_fields", [])
        raw_vars = data.get("variants", [])
        return cls(
            sessions_requested=int(str(data.get("sessions_requested", 1))),
            sessions_succeeded=int(str(data.get("sessions_succeeded", 0))),
            variant_count=int(str(data.get("variant_count", 0))),
            abt_detected=bool(data.get("abt_detected", False)),
            experiment_cookies=tuple(str(x) for x in raw_cookies) if isinstance(raw_cookies, list) else (),
            diff_fields=tuple(str(x) for x in raw_diff) if isinstance(raw_diff, list) else (),
            variants=tuple(
                AbtVariantSummary.from_dict(v) for v in raw_vars if isinstance(v, Mapping)
            )
            if isinstance(raw_vars, list)
            else (),
        )


@dataclass(frozen=True)
class LandingSnapshot:
    target_id: str
    target_name: str
    kind: str
    url: str
    final_url: str
    status_ok: bool
    error: str
    title: str
    prices: tuple[str, ...]
    headlines: tuple[str, ...]
    banners: tuple[BannerItem, ...]
    ctas: tuple[CtaItem, ...]
    events: tuple[EventItem, ...]
    utm_links: tuple[UtmLinkItem, ...]
    trackers: tuple[str, ...]
    abt: AbtSummary

    def to_dict(self) -> dict[str, object]:
        return {
            "target_id": self.target_id,
            "target_name": self.target_name,
            "kind": self.kind,
            "url": self.url,
            "final_url": self.final_url,
            "status_ok": self.status_ok,
            "error": self.error,
            "title": self.title,
            "prices": list(self.prices),
            "headlines": list(self.headlines),
            "banners": [b.to_dict() for b in self.banners],
            "ctas": [c.to_dict() for c in self.ctas],
            "events": [e.to_dict() for e in self.events],
            "utm_links": [u.to_dict() for u in self.utm_links],
            "trackers": list(self.trackers),
            "abt": self.abt.to_dict(),
        }

    @classmethod
    def from_dict(cls, data: Mapping[str, object]) -> LandingSnapshot:
        raw_prices = data.get("prices", [])
        raw_headlines = data.get("headlines", [])
        raw_banners = data.get("banners", [])
        raw_ctas = data.get("ctas", [])
        raw_events = data.get("events", [])
        raw_utm = data.get("utm_links", [])
        raw_trackers = data.get("trackers", [])
        raw_abt = data.get("abt", {})
        return cls(
            target_id=str(data.get("target_id", "")),
            target_name=str(data.get("target_name", "")),
            kind=str(data.get("kind", "")),
            url=str(data.get("url", "")),
            final_url=str(data.get("final_url", "")),
            status_ok=bool(data.get("status_ok", False)),
            error=str(data.get("error", "")),
            title=str(data.get("title", "")),
            prices=tuple(str(x) for x in raw_prices) if isinstance(raw_prices, list) else (),
            headlines=tuple(str(x) for x in raw_headlines) if isinstance(raw_headlines, list) else (),
            banners=tuple(BannerItem.from_dict(x) for x in raw_banners if isinstance(x, Mapping))
            if isinstance(raw_banners, list)
            else (),
            ctas=tuple(CtaItem.from_dict(x) for x in raw_ctas if isinstance(x, Mapping))
            if isinstance(raw_ctas, list)
            else (),
            events=tuple(EventItem.from_dict(x) for x in raw_events if isinstance(x, Mapping))
            if isinstance(raw_events, list)
            else (),
            utm_links=tuple(UtmLinkItem.from_dict(x) for x in raw_utm if isinstance(x, Mapping))
            if isinstance(raw_utm, list)
            else (),
            trackers=tuple(str(x) for x in raw_trackers) if isinstance(raw_trackers, list) else (),
            abt=AbtSummary.from_dict(raw_abt)
            if isinstance(raw_abt, Mapping)
            else AbtSummary(1, 0, 0, False, (), (), ()),
        )


@dataclass(frozen=True)
class GoogleCreative:
    creative_id: str
    advertiser_id: str
    advertiser_name: str
    domain: str
    ad_format: str
    first_shown_date: str
    last_shown_date: str
    longevity_days: int
    preview_text: str
    is_gyung_related: bool
    matched_keywords: tuple[str, ...]
    detail_url: str

    def to_dict(self) -> dict[str, object]:
        return {
            "creative_id": self.creative_id,
            "advertiser_id": self.advertiser_id,
            "advertiser_name": self.advertiser_name,
            "domain": self.domain,
            "ad_format": self.ad_format,
            "first_shown_date": self.first_shown_date,
            "last_shown_date": self.last_shown_date,
            "longevity_days": self.longevity_days,
            "preview_text": self.preview_text,
            "is_gyung_related": self.is_gyung_related,
            "matched_keywords": list(self.matched_keywords),
            "detail_url": self.detail_url,
        }

    @classmethod
    def from_dict(cls, data: Mapping[str, object]) -> GoogleCreative:
        raw_kw = data.get("matched_keywords", [])
        return cls(
            creative_id=str(data.get("creative_id", "")),
            advertiser_id=str(data.get("advertiser_id", "")),
            advertiser_name=str(data.get("advertiser_name", "")),
            domain=str(data.get("domain", "")),
            ad_format=str(data.get("ad_format", "")),
            first_shown_date=str(data.get("first_shown_date", "")),
            last_shown_date=str(data.get("last_shown_date", "")),
            longevity_days=int(str(data.get("longevity_days", 0))),
            preview_text=str(data.get("preview_text", "")),
            is_gyung_related=bool(data.get("is_gyung_related", False)),
            matched_keywords=tuple(str(x) for x in raw_kw) if isinstance(raw_kw, list) else (),
            detail_url=str(data.get("detail_url", "")),
        )


@dataclass(frozen=True)
class NaverAdEntry:
    rank: int
    title: str
    desc: str
    display_url: str

    def to_dict(self) -> dict[str, object]:
        return {
            "rank": self.rank,
            "title": self.title,
            "desc": self.desc,
            "display_url": self.display_url,
        }

    @classmethod
    def from_dict(cls, data: Mapping[str, object]) -> NaverAdEntry:
        return cls(
            rank=int(str(data.get("rank", 0))),
            title=str(data.get("title", "")),
            desc=str(data.get("desc", "")),
            display_url=str(data.get("display_url", "")),
        )


@dataclass(frozen=True)
class NaverKeywordSnapshot:
    keyword: str
    device: str
    status_ok: bool
    error: str
    total_ads: int
    hackers_rank: int | None
    hackers_title: str
    hackers_desc: str
    gyung_rank: int | None
    gyung_title: str
    gyung_desc: str
    top3_summary: str
    search_url: str

    def to_dict(self) -> dict[str, object]:
        return {
            "keyword": self.keyword,
            "device": self.device,
            "status_ok": self.status_ok,
            "error": self.error,
            "total_ads": self.total_ads,
            "hackers_rank": self.hackers_rank,
            "hackers_title": self.hackers_title,
            "hackers_desc": self.hackers_desc,
            "gyung_rank": self.gyung_rank,
            "gyung_title": self.gyung_title,
            "gyung_desc": self.gyung_desc,
            "top3_summary": self.top3_summary,
            "search_url": self.search_url,
        }

    @classmethod
    def from_dict(cls, data: Mapping[str, object]) -> NaverKeywordSnapshot:
        raw_hr = data.get("hackers_rank")
        raw_gr = data.get("gyung_rank")
        return cls(
            keyword=str(data.get("keyword", "")),
            device=str(data.get("device", "")),
            status_ok=bool(data.get("status_ok", False)),
            error=str(data.get("error", "")),
            total_ads=int(str(data.get("total_ads", 0))),
            hackers_rank=int(str(raw_hr)) if raw_hr is not None else None,
            hackers_title=str(data.get("hackers_title", "")),
            hackers_desc=str(data.get("hackers_desc", "")),
            gyung_rank=int(str(raw_gr)) if raw_gr is not None else None,
            gyung_title=str(data.get("gyung_title", "")),
            gyung_desc=str(data.get("gyung_desc", "")),
            top3_summary=str(data.get("top3_summary", "")),
            search_url=str(data.get("search_url", "")),
        )


@dataclass(frozen=True)
class DiffEvent:
    timestamp_kst: str
    source: str
    target_id: str
    change_type: str
    summary: str
    before: str = ""
    after: str = ""

    def to_dict(self) -> dict[str, str]:
        return {
            "timestamp_kst": self.timestamp_kst,
            "source": self.source,
            "target_id": self.target_id,
            "change_type": self.change_type,
            "summary": self.summary,
            "before": self.before,
            "after": self.after,
        }

    @classmethod
    def from_dict(cls, data: Mapping[str, object]) -> DiffEvent:
        return cls(
            timestamp_kst=str(data.get("timestamp_kst", "")),
            source=str(data.get("source", "")),
            target_id=str(data.get("target_id", "")),
            change_type=str(data.get("change_type", "")),
            summary=str(data.get("summary", "")),
            before=str(data.get("before", "")),
            after=str(data.get("after", "")),
        )


@dataclass(frozen=True)
class LongevityRecord:
    key: str
    category: str
    target_id: str
    label: str
    detail_url: str
    first_seen_date: str
    last_seen_date: str
    survival_days: int
    status: str

    def to_dict(self) -> dict[str, object]:
        return {
            "key": self.key,
            "category": self.category,
            "target_id": self.target_id,
            "label": self.label,
            "detail_url": self.detail_url,
            "first_seen_date": self.first_seen_date,
            "last_seen_date": self.last_seen_date,
            "survival_days": self.survival_days,
            "status": self.status,
        }

    @classmethod
    def from_dict(cls, data: Mapping[str, object]) -> LongevityRecord:
        return cls(
            key=str(data.get("key", "")),
            category=str(data.get("category", "")),
            target_id=str(data.get("target_id", "")),
            label=str(data.get("label", "")),
            detail_url=str(data.get("detail_url", "")),
            first_seen_date=str(data.get("first_seen_date", "")),
            last_seen_date=str(data.get("last_seen_date", "")),
            survival_days=int(str(data.get("survival_days", 1))),
            status=str(data.get("status", "active")),
        )


def load_monitor_config(path: Path) -> MonitorConfig:
    if not path.exists():
        raise FileNotFoundError(f"Config file not found: {path}")
    raw = yaml.safe_load(path.read_text(encoding="utf-8"))
    if not isinstance(raw, Mapping):
        raise ValueError("targets.yaml root must be a mapping")

    raw_targets = raw.get("landing_targets")
    if not isinstance(raw_targets, Sequence) or isinstance(raw_targets, (str, bytes)):
        raise ValueError("landing_targets must be a list")

    targets: list[LandingTarget] = []
    seen_ids: set[str] = set()
    for entry in raw_targets:
        if not isinstance(entry, Mapping):
            raise ValueError("Each landing target must be a mapping")
        target = LandingTarget(
            id=str(entry.get("id", "")),
            name=str(entry.get("name", "")),
            url=str(entry.get("url", "")),
            kind=str(entry.get("kind", "")),
            abt_sessions=int(str(entry.get("abt_sessions", 1))),
        )
        if target.id in seen_ids:
            raise ValueError(f"Duplicate landing target id: {target.id}")
        seen_ids.add(target.id)
        targets.append(target)

    raw_gads = raw.get("google_ads_transparency")
    if not isinstance(raw_gads, Mapping):
        raise ValueError("google_ads_transparency must be a mapping")
    raw_kw = raw_gads.get("gyung_keywords", [])
    keywords = tuple(str(k).strip() for k in raw_kw if str(k).strip()) if isinstance(raw_kw, Sequence) else ()
    gads_cfg = GoogleAdsConfig(
        advertiser_id=str(raw_gads.get("advertiser_id", "")),
        advertiser_name=str(raw_gads.get("advertiser_name", "")),
        region=str(raw_gads.get("region", "KR")),
        gyung_keywords=keywords,
    )

    raw_naver = raw.get("naver_search_ads", {})
    if not isinstance(raw_naver, Mapping):
        raise ValueError("naver_search_ads must be a mapping")
    naver_cfg = NaverAdsConfig(
        keywords=tuple(str(k).strip() for k in raw_naver.get("keywords", []) if str(k).strip()),
        devices=tuple(str(d).strip().upper() for d in raw_naver.get("devices", ["PC", "MO"]) if str(d).strip()),
        hackers_identifiers=tuple(
            str(x).strip() for x in raw_naver.get("hackers_identifiers", []) if str(x).strip()
        ),
        gyung_identifiers=tuple(
            str(x).strip() for x in raw_naver.get("gyung_identifiers", []) if str(x).strip()
        ),
    )

    brand = str(raw.get("brand", "")).strip()
    competitor = str(raw.get("competitor", "")).strip()
    sheet_url = str(raw.get("google_sheet_url", "")).strip()
    if not brand or not competitor:
        raise ValueError("brand and competitor must not be empty")

    return MonitorConfig(
        brand=brand,
        competitor=competitor,
        google_sheet_url=sheet_url,
        landing_targets=tuple(targets),
        google_ads_transparency=gads_cfg,
        naver_search_ads=naver_cfg,
    )


def write_canonical_json(path: Path, payload: object) -> bool:
    """Write deterministic JSON and return True if file contents changed."""
    path.parent.mkdir(parents=True, exist_ok=True)
    serialized = json.dumps(payload, ensure_ascii=False, indent=2, sort_keys=True) + "\n"
    if path.exists() and path.read_text(encoding="utf-8") == serialized:
        return False
    path.write_text(serialized, encoding="utf-8")
    return True
