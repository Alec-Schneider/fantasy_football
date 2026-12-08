"""Backtest the flex-diamond signals on past seasons.

For each (season, cutoff week) it computes the signals from usage through the
cutoff, then asks whether they predict the *next three weeks* of actual points
(``ep_total_fantasy_points``, a PPR-style total) **beyond what points-to-date
already says**. Target: ``next3_ppg - to_date_ppg``. Reported per signal:
Spearman rank correlation with the target, and the mean target for the top
quintile vs the rest. Pooled OLS coefficients (signals standardised) inform
the weights in ``flex_diamonds.DEFAULT_SIGNAL_WEIGHTS``.

Only the signals computable from usage history are tested (not
``ppg_above_replacement``, which needs a projection per week).

    python scripts/backtest_flex_diamonds.py --start 2022 --end 2025
"""

from __future__ import annotations

import argparse
import sys

import numpy as np
import pandas as pd

from fantasy_analyzer.players.flex_diamonds import (
    DEFAULT_MIN_RECENT_SNAP_SHARE,
    compute_usage_signals,
)
from fantasy_analyzer.players.usage import load_usage_player_weeks

ACTUAL = "ep_total_fantasy_points"


def build_rows(usage: pd.DataFrame, season: int, cutoff: int) -> pd.DataFrame:
    signals = compute_usage_signals(usage, season, cutoff)
    cur = usage[(usage["season"] == season) & usage["position"].isin(["RB", "WR", "TE"])]
    cur = cur.assign(gsis_id=cur["gsis_id"].astype(str))
    past = cur[cur["week"] <= cutoff].groupby("gsis_id")[ACTUAL].agg(["mean", "count"])
    nxt = cur[(cur["week"] > cutoff) & (cur["week"] <= cutoff + 3)]
    nxt = nxt.groupby("gsis_id")[ACTUAL].agg(["mean", "count"])
    out = signals.merge(past.add_prefix("td_"), left_on="gsis_id", right_index=True)
    out = out.merge(nxt.add_prefix("nx_"), left_on="gsis_id", right_index=True)
    out["xfp_td"] = cur[cur["week"] <= cutoff].groupby("gsis_id")[
        "ep_total_fantasy_points_exp"
    ].mean().reindex(out["gsis_id"]).values
    out["regression_gap"] = (out["xfp_td"] - out["td_mean"]).clip(-6, 6)
    out["vacated_boost"] = out["vacated_xfp"].where(out["snap_delta"] > 0.05, 0.0)
    out["target"] = out["nx_mean"] - out["td_mean"]
    out["season"], out["cutoff"] = season, cutoff
    out = out[(out["snap_recent"] >= DEFAULT_MIN_RECENT_SNAP_SHARE) & (out["td_count"] >= 3)]
    return out


def main(argv=None) -> int:
    p = argparse.ArgumentParser()
    p.add_argument("--start", type=int, default=2022)
    p.add_argument("--end", type=int, default=2025)
    p.add_argument("--cutoffs", type=int, nargs="+", default=[8, 10, 12])
    args = p.parse_args(argv)
    usage = load_usage_player_weeks(range(args.start, args.end + 1))
    rows = pd.concat(
        [build_rows(usage, s, c) for s in range(args.start, args.end + 1) for c in args.cutoffs],
        ignore_index=True,
    ).dropna(subset=["target"])
    print(f"rows: {len(rows)}  mean target: {rows['target'].mean():+.2f} ppg")
    signals = ["regression_gap", "snap_delta", "xfp_delta", "vacated_xfp", "vacated_boost"]
    for s in signals:
        d = rows.dropna(subset=[s])
        rho = d[s].rank().corr(d["target"].rank())
        q = d[s] >= d[s].quantile(0.8)
        print(
            f"{s:15s} n={len(d):5d} spearman={rho:+.3f}  top-quintile target "
            f"{d.loc[q, 'target'].mean():+.2f} vs rest {d.loc[~q, 'target'].mean():+.2f}"
        )
    d = rows.dropna(subset=[x for x in signals if x != 'vacated_xfp'])
    cols = [x for x in signals if x != 'vacated_xfp']
    X = (d[cols] - d[cols].mean()) / d[cols].std()
    X.insert(0, "c", 1.0)
    beta, *_ = np.linalg.lstsq(X.values, d["target"].values, rcond=None)
    print("pooled OLS (standardised):", dict(zip(X.columns, np.round(beta, 3))))
    return 0


if __name__ == "__main__":
    sys.exit(main())
