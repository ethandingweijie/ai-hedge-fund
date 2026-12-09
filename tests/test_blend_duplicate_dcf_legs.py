"""One valuation counts once in the blend (analyst review 2026-12-09, CRWD).

Every DCF-family name without a projection of its own ("DCF (FCF+)", "NRR-adj DCF", "Rev DCF (ARR)", an unbounded
"Backlog DCF") runs the same `_project_dcf` call on the same inputs as the core "DCF". The Cybersecurity profile
weighted "DCF (FCF+)" 0.30 and "NRR-adj DCF" 0.25, so CRWD's one DCF (11.04) carried 55% of the blend under two names
and showed a third time as the core "DCF" cross-check. Growth SaaS weighted one projection 80% under three names.
"""
from __future__ import annotations

import pytest

from src.agents.analysis.dcf_agent import _blend_methods, _cross_check_methods

CYBER = [
    {"name": "DCF (FCF+)",  "weight": 0.30, "anchor": True},
    {"name": "NRR-adj DCF", "weight": 0.25},
    {"name": "EV/Revenue",  "weight": 0.20},
    {"name": "P/E",         "weight": 0.15},
    {"name": "EV/EBITDA",   "weight": 0.10},
]
DCF = 11.041019396618
VALUES = {"DCF": DCF, "DCF (FCF+)": DCF, "NRR-adj DCF": DCF, "EV/Revenue": 72.95, "P/E": 12.29, "EV/EBITDA": 27.9,
          "Forward P/E": 12.29, "Forward EV/EBITDA": 27.9, "SOTP (segments)": 71.73}


def _blend(methods=CYBER, values=VALUES):
    flags: list[str] = []
    iv, bd = _blend_methods(profile_methods=methods, method_values=values, c_macro=0.0, forward_flags=flags,
                            dcf_tv_fraction=0.5)
    return iv, bd, flags


def test_same_projection_votes_once_and_survivors_renormalise():
    iv, bd, flags = _blend()
    eff = {w["method"]: w["weight"] for w in bd["effective_weights"]}
    assert "NRR-adj DCF" not in eff
    assert eff["DCF (FCF+)"] == pytest.approx(0.30 / 0.75, abs=1e-6)
    assert eff["EV/Revenue"] == pytest.approx(0.20 / 0.75, abs=1e-6)
    expected = (0.30 * DCF + 0.20 * 72.95 + 0.15 * 12.29 + 0.10 * 27.9) / 0.75
    assert iv == pytest.approx(expected)
    assert bd["duplicate_legs"] == [{"method": "NRR-adj DCF", "value_key": "NRR-adj DCF", "duplicate_of": "DCF (FCF+)",
                                     "weight": 0.25, "value": round(DCF, 4)}]
    # not a failed leg: not dropped, not a degraded anchor, and the profile's distinct legs all voted
    assert bd["legs_dropped"] == [] and bd["anchor_degraded"] is None
    assert bd["weight_surviving"] == pytest.approx(1.0)
    assert any("same projection as DCF (FCF+)" in f for f in flags)


def test_distinct_dcf_projections_both_vote():
    vals = {**VALUES, "NRR-adj DCF": 14.2}
    _, bd, _ = _blend(values=vals)
    assert {w["method"] for w in bd["effective_weights"]} >= {"DCF (FCF+)", "NRR-adj DCF"}
    assert bd["duplicate_legs"] == []


def test_equal_multiple_and_dcf_values_are_not_merged():
    # identity is checked between DCF-family legs only
    vals = {**VALUES, "EV/EBITDA": DCF}
    _, bd, _ = _blend(values=vals)
    assert "EV/EBITDA" in {w["method"] for w in bd["effective_weights"]}


def test_growth_saas_three_names_one_projection():
    gs = [{"name": "NRR-adj DCF", "weight": 0.35, "anchor": True}, {"name": "DCF", "weight": 0.25},
          {"name": "Rev DCF (ARR)", "weight": 0.20}, {"name": "EV/Revenue", "weight": 0.20}]
    vals = {"NRR-adj DCF": 50.0, "DCF": 50.0, "Rev DCF (ARR)": 50.0, "EV/Revenue": 100.0}
    iv, bd, _ = _blend(methods=gs, values=vals)
    assert [d["method"] for d in bd["duplicate_legs"]] == ["DCF", "Rev DCF (ARR)"]
    assert iv == pytest.approx((0.35 * 50 + 0.20 * 100) / 0.55)


def test_kill_switch_restores_the_old_blend(monkeypatch):
    monkeypatch.setenv("DEDUPE_DCF_LEGS", "off")
    iv, bd, _ = _blend()
    assert iv == pytest.approx(0.55 * DCF + 0.20 * 72.95 + 0.15 * 12.29 + 0.10 * 27.9)
    assert bd["duplicate_legs"] == []


def test_cross_checks_do_not_repeat_a_weighted_leg_under_another_name():
    _, bd, _ = _blend()
    table = {k: round(v, 2) for k, v in VALUES.items()}
    xc = _cross_check_methods(table, bd["effective_weights"])
    # core "DCF" is the weighted DCF (FCF+); Forward P/E / Forward EV/EBITDA are the forward-priced P/E / EV/EBITDA legs
    assert xc == ["SOTP (segments)"]


def test_cross_check_kept_when_values_differ():
    eff = [{"method": "P/E", "value_key": "P/E", "weight": 0.5}, {"method": "DCF (FCF+)", "value_key": "DCF (FCF+)",
                                                                   "weight": 0.5}]
    xc = _cross_check_methods({"P/E": 20.0, "Forward P/E": 24.0, "DCF (FCF+)": 10.0, "DCF": 9.0}, eff)
    assert xc == ["DCF", "Forward P/E"]
