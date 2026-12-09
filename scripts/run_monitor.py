from __future__ import annotations

import asyncio
from pathlib import Path
import sys

REPO_ROOT = Path(__file__).resolve().parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from scripts.collect_google_ads import collect_google_ads_transparency
from scripts.collect_landing import collect_all_landings
from scripts.diff_and_report import save_and_diff_all
from scripts.models import load_monitor_config


async def _run_pipeline(repo_root: Path) -> int:
    config_path = repo_root / "targets.yaml"
    config = load_monitor_config(config_path)

    landings = await collect_all_landings(config.landing_targets)
    creatives, gads_error = await collect_google_ads_transparency(
        config.google_ads_transparency
    )

    ok_landings = sum(1 for snap in landings if snap.status_ok)
    if ok_landings == 0 and not creatives:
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
    )

    print(
        f"[DONE] Landings OK: {ok_landings}/{len(landings)}, "
        f"Google Ads Creatives: {len(creatives)}, Diff Events: {len(events)}"
    )
    for ev in events[:15]:
        print(f"  * [{ev.change_type}] {ev.summary}")
    return 0


def main() -> int:
    return asyncio.run(_run_pipeline(REPO_ROOT))


if __name__ == "__main__":
    raise SystemExit(main())
