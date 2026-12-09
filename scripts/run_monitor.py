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
from scripts.diff_and_report import (
    load_google_creatives,
    load_landing_snapshot,
    save_and_diff_all,
)
from scripts.models import GoogleCreative, LandingSnapshot, load_monitor_config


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
    run_gads = only in ("all", "google_ads")

    landings: list[LandingSnapshot] = []
    if run_landing:
        landings = await collect_all_landings(config.landing_targets)
    else:
        landings = _load_preserved_landings(repo_root, config.landing_targets)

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
    if run_landing and not run_gads and ok_landings == 0:
        print("[ERROR] All landing targets failed.", file=sys.stderr)
        for snap in landings:
            print(f"  - {snap.target_id}: {snap.error}", file=sys.stderr)
        return 1
    if run_gads and not run_landing and not creatives and gads_error:
        print(f"[ERROR] Google Ads Transparency failed: {gads_error}", file=sys.stderr)
        return 1
    if run_landing and run_gads and ok_landings == 0 and not creatives:
        print(
            "[ERROR] All landing targets and Google Ads Transparency failed.",
            file=sys.stderr,
        )
        for snap in landings:
            print(f"  - {snap.target_id}: {snap.error}", file=sys.stderr)
        if gads_error:
            print(f"  - google_ads: {gads_error}", file=sys.stderr)
        return 1

    events = save_and_diff_all(
        repo_root=repo_root,
        config=config,
        landings=landings,
        creatives=creatives,
        gads_error=gads_error,
        skip_landing_diff=not run_landing,
        skip_gads_diff=not run_gads,
    )

    print(
        f"[DONE] Mode={only} | Landings OK: {ok_landings}/{len(landings)} | "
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
        choices=("all", "landing", "google_ads"),
        default="all",
        help="Select which collector(s) to run.",
    )
    args = parser.parse_args(argv)
    return asyncio.run(_run_pipeline(REPO_ROOT, str(args.only)))


if __name__ == "__main__":
    raise SystemExit(main())
