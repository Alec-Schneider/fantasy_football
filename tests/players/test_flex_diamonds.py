"""Tests for the flex-diamond finder.

Toy team ``AAA``, weeks 1-5, recent window = last 3 team weeks = {3, 4, 5}:

- ``a`` (RB): xFP 10, snap 0.8 in weeks 1-3, then gone. Plays 1 recent game
  -> he *left*; xfp_before = 10.
- ``b`` (RB): xFP 2 / snap 0.2 in weeks 1-2, xFP 8 / snap 0.6 in weeks 3-5.
  xfp_delta = 8 - 2 = 6, snap_delta = 0.4, vacated_xfp = a's 10.
- ``c`` (WR): flat xFP 5, snap 0.7 all five weeks. Nobody left his group.
"""

from __future__ import annotations

import numpy as np
import pandas as pd
import pytest

from fantasy_analyzer.players.flex_diamonds import (
    compute_usage_signals,
    find_flex_diamonds,
)


def _usage() -> pd.DataFrame:
    rows = []
    for week in range(1, 6):
        if week <= 3:
            rows.append(("a", "RB", week, 10.0, 0.8))
        rows.append(("b", "RB", week, 2.0 if week <= 2 else 8.0, 0.2 if week <= 2 else 0.6))
        rows.append(("c", "WR", week, 5.0, 0.7))
    return pd.DataFrame(
        [
            {
                "season": 2026, "week": w, "gsis_id": g, "team": "AAA",
                "position": pos, "ep_total_fantasy_points_exp": x,
                "offense_snap_pct": s,
            }
            for g, pos, w, x, s in rows
        ]
    )


def _signals() -> pd.DataFrame:
    return compute_usage_signals(_usage(), 2026, 5).set_index("gsis_id")


def test_recent_vs_before_hand_computed():
    b = _signals().loc["b"]
    assert b["xfp_before"] == pytest.approx(2.0)
    assert b["xfp_recent"] == pytest.approx(8.0)
    assert b["xfp_delta"] == pytest.approx(6.0)
    assert b["snap_delta"] == pytest.approx(0.4)
    assert b["recent_games"] == 3


def test_vacated_goes_to_same_group_only():
    s = _signals()
    assert s.loc["b", "vacated_xfp"] == pytest.approx(10.0)
    assert s.loc["c", "vacated_xfp"] == 0.0  # WR group: nobody left
    assert s.loc["a", "vacated_xfp"] == 0.0  # not his own departure


def test_known_injury_counts_as_vacated_even_if_he_played():
    s = compute_usage_signals(_usage(), 2026, 5, unavailable_gsis=["c"]).set_index("gsis_id")
    # c is WR/PASS group; b is RB so unaffected, and c is excluded from his own.
    assert s.loc["c", "vacated_xfp"] == 0.0
    assert s.loc["b", "vacated_xfp"] == pytest.approx(10.0)


def test_too_few_earlier_games_means_no_delta():
    s = compute_usage_signals(_usage(), 2026, 3).set_index("gsis_id")
    # through week 3: recent {1,2,3}, nobody has earlier games.
    assert s["xfp_delta"].isna().all()


def test_empty_usage_returns_empty_frame():
    assert compute_usage_signals(_usage().iloc[0:0], 2026, 5).empty


def _valuation(**overrides) -> pd.DataFrame:
    base = {
        "gsis_id": ["b", "c"], "position": ["RB", "WR"], "team": ["AAA", "AAA"],
        "is_rostered": [False, False], "injury_status": [None, None],
        "projected_ppg": [9.0, 8.0], "ppg_above_replacement": [2.0, 1.0],
        "ppg_to_date": [4.0, 5.0], "xfp_per_game": [6.0, 5.0],
        "full_name": ["B", "C"],
    }
    base.update(overrides)
    return pd.DataFrame(base)


def test_ranking_prefers_growth_and_gates_apply():
    out = find_flex_diamonds(_valuation(), _signals().reset_index())
    assert list(out["gsis_id"]) == ["b", "c"]
    assert out["diamond_rank"].tolist() == [1, 2]
    # regression_gap = clip(6 - 4) = 2 for b, 0 for c
    assert out.set_index("gsis_id").loc["b", "regression_gap"] == pytest.approx(2.0)
    # boost only where snaps rose: b yes (0.4 > 0.05), c no
    assert out.set_index("gsis_id").loc["c", "vacated_boost"] == 0.0


def test_rostered_and_out_players_are_excluded():
    out = find_flex_diamonds(
        _valuation(is_rostered=[True, False], injury_status=[None, "Out"]),
        _signals().reset_index(),
    )
    assert out.empty


def test_snap_gate_drops_small_roles():
    out = find_flex_diamonds(
        _valuation(), _signals().reset_index(), min_recent_snap_share=0.65
    )
    assert list(out["gsis_id"]) == ["c"]  # b's recent snap share is 0.6


def test_tied_players_share_rank_and_missing_signal_is_neutral():
    sig = _signals().reset_index()
    val = _valuation(gsis_id=["c", "c2"], position=["WR", "WR"],
                     projected_ppg=[8.0, 8.0], full_name=["C", "C2"],
                     ppg_above_replacement=[1.0, 1.0], ppg_to_date=[5.0, 5.0],
                     xfp_per_game=[5.0, 5.0])
    twin = sig[sig["gsis_id"] == "c"].assign(gsis_id="c2")
    out = find_flex_diamonds(val, pd.concat([sig, twin], ignore_index=True))
    assert out["diamond_rank"].tolist() == [1, 1]
    assert not np.isnan(out["diamond_score"]).any()
