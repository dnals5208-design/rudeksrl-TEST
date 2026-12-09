from __future__ import annotations

import argparse
import asyncio
from pathlib import Path
import sys

REPO_ROOT = Path(__file__).resolve().parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from scripts.collect_google_ads import collect_google_ads_transparency
from scripts.collect_landing import collect_all_landings
from scripts.collect_naver_ads import collect_naver_search_ads
from scripts.diff_and_report import (
    load_google_creatives,
    load_landing_snapshot,
    load_naver_snapshots,
    save_and_diff_all,
)
from scripts.models import (
    GoogleCreative,
    LandingSnapshot,
    NaverKeywordSnapshot,
    load_monitor_config,
)


def _load_preserved_landings(
    repo_root: Path, config_targets: tuple[object, ...]
) -> list[LandingSnapshot]:
    preserved: list[LandingSnapshot] = []
    for t in config_targets:
        target_id = getattr(t, "id", "")
        snap = load_landing_snapshot(repo_root / "snapshots" / "landing" / f"{target_id}.json")
        if snap is not None:
            preserved.append(snap)
    return preserved


async def _run_pipeline(repo_root: Path, only: str) -> int:
    config_path = repo_root / "targets.yaml"
    config = load_monitor_config(config_path)

    run_landing = only in ("all", "landing")
    run_naver = only in ("all", "naver_ads")
    run_gads = only in ("all", "google_ads")

    landings: list[LandingSnapshot] = (
        await collect_all_landings(config.landing_targets)
        if run_landing
        else _load_preserved_landings(repo_root, config.landing_targets)
    )

    naver_ads: list[NaverKeywordSnapshot] = (
        await collect_naver_search_ads(config.naver_search_ads)
        if run_naver
        else load_naver_snapshots(repo_root / "snapshots" / "naver_ads" / "powerlink.json")
    )

    creatives: list[GoogleCreative] = []
    gads_error = ""
    if run_gads:
        creatives, gads_error = await collect_google_ads_transparency(
            config.google_ads_transparency
        )
    else:
        creatives = load_google_creatives(
            repo_root / "snapshots" / "google_ads" / "st_unitas_creatives.json"
        )

    ok_landings = sum(1 for snap in landings if snap.status_ok)
    ok_naver = sum(1 for snap in naver_ads if snap.status_ok)

    if run_landing and not run_gads and not run_naver and ok_landings == 0:
        print("[ERROR] All landing targets failed.", file=sys.stderr)
        return 1
    if run_naver and not run_landing and not run_gads and ok_naver == 0:
        print("[ERROR] All Naver search ad keywords failed.", file=sys.stderr)
        return 1
    if run_gads and not run_landing and not run_naver and not creatives and gads_error:
        print(f"[ERROR] Google Ads Transparency failed: {gads_error}", file=sys.stderr)
        return 1
    if run_landing and run_gads and run_naver and ok_landings == 0 and ok_naver == 0 and not creatives:
        print("[ERROR] All collectors failed.", file=sys.stderr)
        return 1

    events = save_and_diff_all(
        repo_root=repo_root,
        config=config,
        landings=landings,
        creatives=creatives,
        gads_error=gads_error,
        skip_landing_diff=not run_landing,
        skip_gads_diff=not run_gads,
        naver_ads=naver_ads,
        skip_naver_diff=not run_naver,
    )

    print(
        f"[DONE] Mode={only} | Landings OK: {ok_landings}/{len(landings)} | "
        f"Naver Ads OK: {ok_naver}/{len(naver_ads)} | "
        f"Google Ads Creatives: {len(creatives)} | Diff Events: {len(events)}"
    )
    for ev in events[:15]:
        print(f"  * [{ev.change_type}] {ev.summary}")
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Run Gyeongdangi competitor monitoring pipeline."
    )
    parser.add_argument(
        "--only",
        choices=("all", "landing", "naver_ads", "google_ads"),
        default="all",
        help="Select which collector(s) to run.",
    )
    args = parser.parse_args(argv)
    return asyncio.run(_run_pipeline(REPO_ROOT, str(args.only)))


if __name__ == "__main__":
    raise SystemExit(main())
