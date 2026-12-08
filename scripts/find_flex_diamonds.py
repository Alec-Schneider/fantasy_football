"""Rank free-agent flex pickups by role growth (FFA-119).

Reads the per-league valuation CSVs ``build_dashboard.py`` wrote and the local
snap/xFP caches, and writes ``<out-dir>/diamonds/<slug>_week<N>.csv`` plus a
printed top list per league. Method and gates: ``players/flex_diamonds.py``;
evidence: ``scripts/backtest_flex_diamonds.py``.

    python scripts/build_dashboard.py          # writes the valuations
    python scripts/find_flex_diamonds.py --top 12
"""

from __future__ import annotations

import argparse
import re
import sys
from pathlib import Path

import pandas as pd

from fantasy_analyzer.players.availability import (
    UNAVAILABLE_INJURY_STATUSES,
    normalize_injury_status,
)
from fantasy_analyzer.players.flex_diamonds import (
    DEFAULT_RECENT_WEEKS,
    compute_usage_signals,
    find_flex_diamonds,
)
from fantasy_analyzer.players.usage import load_usage_player_weeks

SHOW = [
    "diamond_rank", "full_name", "position", "team", "projected_ppg",
    "ppg_to_date", "xfp_per_game", "regression_gap", "snap_before",
    "snap_recent", "xfp_before", "xfp_recent", "vacated_xfp", "injury_status",
    "diamond_score",
]


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--out-dir", type=Path, default=Path("scripts/output/dashboard"))
    parser.add_argument("--season", type=int, default=2026)
    parser.add_argument("--top", type=int, default=12)
    parser.add_argument("--recent-weeks", type=int, default=DEFAULT_RECENT_WEEKS)
    args = parser.parse_args(argv)

    usage = load_usage_player_weeks([args.season])
    through = int(usage.loc[usage["season"] == args.season, "week"].max())
    destination = args.out_dir / "diamonds"
    destination.mkdir(parents=True, exist_ok=True)
    pd.set_option("display.width", 200, "display.max_columns", 30)

    latest: dict[str, tuple[int, Path]] = {}
    for path in (args.out_dir / "valuations").glob("*_week*.csv"):
        match = re.match(r"(.+)_week(\d+)\.csv", path.name)
        if match and int(match.group(2)) >= latest.get(match.group(1), (-1, path))[0]:
            latest[match.group(1)] = (int(match.group(2)), path)
    for slug, (week, path) in sorted(latest.items()):
        valuation = pd.read_csv(path, dtype={"gsis_id": str, "player_id": str})
        if "gsis_id" not in valuation.columns:
            print(f"{slug}: valuation has no gsis_id; rebuild the dashboard first")
            continue
        status = valuation["injury_status"].map(normalize_injury_status)
        out_now = valuation.loc[status.isin(UNAVAILABLE_INJURY_STATUSES), "gsis_id"]
        signals = compute_usage_signals(
            usage, args.season, through,
            recent_weeks=args.recent_weeks,
            unavailable_gsis=out_now.dropna(),
        )
        diamonds = find_flex_diamonds(valuation, signals)
        diamonds.to_csv(destination / f"{slug}_week{week}.csv", index=False)
        print(f"\n== {slug}: week {week} flex diamonds (usage through week {through}) ==")
        print(diamonds[[c for c in SHOW if c in diamonds.columns]].head(args.top)
              .round(2).to_string(index=False))
    return 0


if __name__ == "__main__":
    sys.exit(main())
