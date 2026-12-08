"""Find diamond-in-the-rough flex pickups from usage, not from points.

Late in the season a free agent's points-to-date describe a role he may no
longer have: a starter's injury hands a backup a workload that last month's
box scores do not show. Expected fantasy points (xFP, from nflverse
``ffopportunity``) and offensive snap share measure the *role* directly and
update the week it changes. This module turns them into four per-player
signals and one ranking.

Signals (regular season, weeks ``<= through_week``)
--------------------------------------------------------------------------

For a player with team-weeks ``W`` (weeks his team appears in the usage
frame), ``R`` the last ``recent_weeks`` of them and ``E`` the earlier ones:

- ``xfp_recent`` / ``xfp_before`` -- mean ``ep_total_fantasy_points_exp``
  over the weeks he **played** in ``R`` / ``E``. ``xfp_delta`` is the
  difference, and is ``NaN`` (no credit) unless he played at least
  :data:`MIN_BEFORE_GAMES` games in ``E`` and at least one in ``R``.
- ``snap_delta`` -- the same difference on ``offense_snap_pct``.
- ``vacated_xfp`` -- for each team and position group, the summed
  ``xfp_before`` of teammates who *left*: those with ``xfp_before >=``
  :data:`MIN_VACATED_XFP` who played at most one game in ``R``, or whose
  Sleeper status is currently unavailable (Out/IR/...). The group is RB for
  an RB and WR+TE for a WR or TE, because carries and targets are what
  move. The candidate himself is excluded.
- ``vacated_boost`` -- ``vacated_xfp`` only where ``snap_delta`` exceeds
  :data:`MIN_BOOST_SNAP_DELTA`, else 0. Backtested 2022-2025, raw vacated
  opportunity has no predictive power (Spearman 0.00 against next-3-week
  points beyond points-to-date; teammates leaving does not mean *this*
  player inherits the work), but it does where his snaps are visibly
  rising (+0.35 ppg vs -0.31 for the vacated-but-flat group). The score
  therefore uses the boosted form.
- ``regression_gap`` -- season ``xfp_per_game`` minus ``ppg_to_date``.
  Positive means he has scored less than his opportunity predicts, which
  mean-reverts upward. Clipped to +/- :data:`REGRESSION_CLIP`.

The score
--------------------------------------------------------------------------

Within the candidate pool (free agents who clear the gates below), each
signal and ``ppg_above_replacement`` is converted to a percentile in
``[0, 1]`` (average rank for ties; a missing signal gets the neutral 0.5 so
it neither helps nor hurts), then::

    diamond_score = sum(weight[s] * percentile[s])

with :data:`DEFAULT_SIGNAL_WEIGHTS`. The weights are a documented
assumption informed by ``scripts/backtest_flex_diamonds.py``; they rank
candidates, they do not estimate points. ``projected_ppg`` is the existing
projection and is shown, not re-derived.

Gates (a candidate must pass all)
--------------------------------------------------------------------------

Flex-eligible position (RB/WR/TE), not rostered, an NFL team, not currently
unavailable by :mod:`~fantasy_analyzer.players.availability`, and at least
``min_recent_snap_share`` snap share over ``R`` -- a role too small to
flex-start is not a diamond however fast it grew.

Everything here is a regular-season measure; playoff weeks are dropped.
"""

from __future__ import annotations

from typing import Iterable, Optional

import numpy as np
import pandas as pd

from fantasy_analyzer.players.availability import (
    UNAVAILABLE_INJURY_STATUSES,
    normalize_injury_status,
)

FLEX_POSITIONS = ("RB", "WR", "TE")

#: Earlier games required for a before/after comparison to mean anything.
MIN_BEFORE_GAMES = 2

#: A teammate must have averaged at least this much xFP to count as vacating.
MIN_VACATED_XFP = 4.0

#: Snap-share gain (0-1) a player needs before vacated work counts for him.
MIN_BOOST_SNAP_DELTA = 0.05

#: Positive-regression credit is capped so one fluky week cannot dominate.
REGRESSION_CLIP = 6.0

#: Default recent window (team games).
DEFAULT_RECENT_WEEKS = 3

#: Default snap-share floor over the recent window.
DEFAULT_MIN_RECENT_SNAP_SHARE = 0.25

#: Score weights. An assumption, not a fit: see the module docstring.
DEFAULT_SIGNAL_WEIGHTS = {
    "regression_gap": 0.35,
    "snap_delta": 0.25,
    "xfp_delta": 0.10,
    "vacated_boost": 0.05,
    "ppg_above_replacement": 0.25,
}

#: Position group whose departures free up work for a given position.
_VACATE_GROUP = {"RB": "RB", "WR": "PASS", "TE": "PASS"}

_XFP = "ep_total_fantasy_points_exp"
_SNAP = "offense_snap_pct"

SIGNAL_COLUMNS = [
    "gsis_id",
    "team",
    "position",
    "recent_games",
    "xfp_recent",
    "xfp_before",
    "xfp_delta",
    "snap_recent",
    "snap_before",
    "snap_delta",
    "vacated_xfp",
]


def _group(position: object) -> Optional[str]:
    """Position group used for vacated opportunity, or ``None``."""
    return _VACATE_GROUP.get(str(position))


def compute_usage_signals(
    usage: pd.DataFrame,
    season: int,
    through_week: int,
    *,
    recent_weeks: int = DEFAULT_RECENT_WEEKS,
    unavailable_gsis: Iterable[str] = (),
) -> pd.DataFrame:
    """Per-player recent-vs-earlier usage and vacated team opportunity.

    Args:
        usage: ``load_usage_player_weeks`` output (``season``, ``week``,
            ``gsis_id``, ``team``, ``position``, ``offense_snap_pct``,
            ``ep_total_fantasy_points_exp``).
        season: Season to read.
        through_week: Last completed week to include.
        recent_weeks: Size of the recent window, in team games.
        unavailable_gsis: Players known to be out now (Sleeper status). Their
            earlier xFP counts as vacated even if they played last week.

    Returns:
        One row per flex-position player with usage this season, columns
        :data:`SIGNAL_COLUMNS`. Empty (with those columns) if no data.
    """
    frame = usage[
        (usage["season"] == season)
        & (usage["week"] <= through_week)
        & usage["position"].isin(FLEX_POSITIONS)
    ].copy()
    if frame.empty:
        return pd.DataFrame(columns=SIGNAL_COLUMNS)

    frame["gsis_id"] = frame["gsis_id"].astype(str)
    # A player's *current* team is the team of his latest row.
    frame = frame.sort_values(["gsis_id", "week"])
    team_weeks = frame.groupby("team")["week"].apply(lambda s: sorted(set(s)))
    recent_by_team = {
        team: set(weeks[-recent_weeks:]) for team, weeks in team_weeks.items()
    }

    rows = []
    for gsis_id, player in frame.groupby("gsis_id", sort=False):
        latest = player.iloc[-1]
        team = latest["team"]
        recent_set = recent_by_team.get(team, set())
        in_recent = player["week"].isin(recent_set) & (player["team"] == team)
        recent = player[in_recent]
        before = player[~in_recent]
        row = {
            "gsis_id": gsis_id,
            "team": team,
            "position": latest["position"],
            "recent_games": int(len(recent)),
            "xfp_recent": recent[_XFP].mean() if len(recent) else np.nan,
            "xfp_before": before[_XFP].mean() if len(before) else np.nan,
            "snap_recent": recent[_SNAP].mean() if len(recent) else np.nan,
            "snap_before": before[_SNAP].mean() if len(before) else np.nan,
            "_before_games": int(before[_XFP].notna().sum()),
        }
        rows.append(row)
    signals = pd.DataFrame(rows)

    comparable = (signals["_before_games"] >= MIN_BEFORE_GAMES) & (
        signals["recent_games"] >= 1
    )
    signals["xfp_delta"] = (signals["xfp_recent"] - signals["xfp_before"]).where(
        comparable
    )
    signals["snap_delta"] = (signals["snap_recent"] - signals["snap_before"]).where(
        comparable
    )

    out_now = {str(g) for g in unavailable_gsis}
    left = signals[
        (signals["xfp_before"] >= MIN_VACATED_XFP)
        & ((signals["recent_games"] <= 1) | signals["gsis_id"].isin(out_now))
    ].copy()
    left["group"] = left["position"].map(_group)
    pool = left.groupby(["team", "group"])["xfp_before"].sum()
    left_xfp = left.set_index("gsis_id")["xfp_before"]

    vacated = []
    for row in signals.itertuples(index=False):
        total = float(pool.get((row.team, _group(row.position)), 0.0))
        if row.gsis_id in left_xfp.index:
            total -= float(left_xfp[row.gsis_id])
        vacated.append(max(total, 0.0))
    signals["vacated_xfp"] = vacated
    return signals[SIGNAL_COLUMNS].reset_index(drop=True)


def _percentile(values: pd.Series) -> pd.Series:
    """Average-rank percentile in [0, 1]; missing -> neutral 0.5."""
    if values.notna().sum() == 0:
        return pd.Series(0.5, index=values.index)
    ranks = values.rank(method="average", na_option="keep")
    count = float(values.notna().sum())
    pct = (ranks - 0.5) / count
    return pct.fillna(0.5)


def find_flex_diamonds(
    valuation: pd.DataFrame,
    signals: pd.DataFrame,
    *,
    min_recent_snap_share: float = DEFAULT_MIN_RECENT_SNAP_SHARE,
    weights: Optional[dict[str, float]] = None,
    top: Optional[int] = None,
) -> pd.DataFrame:
    """Rank free-agent flex candidates by role growth and opportunity.

    Args:
        valuation: The dashboard's full-universe valuation frame. Needs
            ``gsis_id``, ``position``, ``is_rostered``, ``injury_status``,
            ``team``, ``projected_ppg``, ``ppg_above_replacement``,
            ``ppg_to_date`` and ``xfp_per_game``.
        signals: :func:`compute_usage_signals` output.
        min_recent_snap_share: Gate on ``snap_recent`` (0-1 scale).
        weights: Score weights; defaults to :data:`DEFAULT_SIGNAL_WEIGHTS`.
        top: Keep only the best ``top`` rows.

    Returns:
        Candidates sorted by ``diamond_score`` descending (ties broken by
        ``projected_ppg`` then ``gsis_id``) with the valuation columns,
        every signal, ``regression_gap``, ``diamond_score`` and
        ``diamond_rank``. Empty if nothing passes the gates.
    """
    weights = weights or DEFAULT_SIGNAL_WEIGHTS
    if valuation.empty or signals.empty:
        return pd.DataFrame()

    pool = valuation[
        valuation["position"].isin(FLEX_POSITIONS)
        & ~valuation["is_rostered"].astype(bool)
        & valuation["team"].notna()
        & valuation["gsis_id"].notna()
    ].copy()
    pool["injury_status"] = pool["injury_status"].map(normalize_injury_status)
    pool = pool[~pool["injury_status"].isin(UNAVAILABLE_INJURY_STATUSES)]
    pool["gsis_id"] = pool["gsis_id"].astype(str)

    merged = pool.merge(
        signals.drop(columns=["team", "position"]), on="gsis_id", how="inner"
    )
    merged = merged[
        merged["snap_recent"].fillna(0.0) >= min_recent_snap_share
    ].copy()
    if merged.empty:
        return merged

    gap = (merged["xfp_per_game"] - merged["ppg_to_date"]).clip(
        -REGRESSION_CLIP, REGRESSION_CLIP
    )
    merged["regression_gap"] = gap
    merged["vacated_boost"] = merged["vacated_xfp"].where(
        merged["snap_delta"] > MIN_BOOST_SNAP_DELTA, 0.0
    )

    score = pd.Series(0.0, index=merged.index)
    for name, weight in weights.items():
        score += weight * _percentile(merged[name])
    merged["diamond_score"] = score

    merged = merged.sort_values(
        ["diamond_score", "projected_ppg", "gsis_id"],
        ascending=[False, False, True],
        kind="stable",
    ).reset_index(drop=True)
    merged["diamond_rank"] = merged["diamond_score"].round(9).rank(
        method="min", ascending=False
    ).astype(int)
    return merged.head(top) if top else merged
