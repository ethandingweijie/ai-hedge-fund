"""CFA round 2, D3 (owner, 2026-12-05): a relative leg's bear / bull = the scenario's own metric x the median peer
multiple, not a fixed +/-25% band on the base value. The band survives only as a disclosed fallback."""
from __future__ import annotations

import inspect

import pytest

from src.agents.analysis import dcf_agent as d

EST = {"estimates": {"bear": {"revenue_growth_fy1": 0.55, "ebitda_margin_fy1": 0.62, "eps_fy1": 75.0},
                     "base": {"revenue_growth_fy1": 0.85, "ebitda_margin_fy1": 0.80, "eps_fy1": 150.0},
                     "bull": {"revenue_growth_fy1": 1.10, "ebitda_margin_fy1": 0.85, "eps_fy1": 185.0}}}
FC = {"eps": {"bear": 90.0, "base": 100.0, "bull": 115.0}, "ebit": {"bear": 8.0, "base": 10.0, "bull": 12.0},
      "ebitda": {"bear": 18.0, "base": 20.0, "bull": 23.0}, "revenue": {"bear": 95.0, "base": 100.0, "bull": 104.0}}


def test_research_scenarios_first_then_the_street():
    r = d._scenario_metric_ratios(EST, FC)
    assert r["eps"]["bear"] == pytest.approx(0.5) and r["eps"]["bull"] == pytest.approx(185 / 150)
    assert r["revenue"]["bear"] == pytest.approx(1.55 / 1.85)
    assert r["ebitda"]["bull"] == pytest.approx(2.10 * 0.85 / (1.85 * 0.80))
    assert r["eps"]["source"].startswith("research")
    # EBIT has no research field: the street's low / average / high
    assert r["ebit"]["bear"] == pytest.approx(0.8) and r["ebit"]["source"].startswith("street")


def test_street_only_and_bad_ratios_are_dropped():
    r = d._scenario_metric_ratios(None, {**FC, "eps": {"bear": 120.0, "base": 100.0, "bull": 130.0}})
    assert "eps" not in r                        # bear above base: not a scenario
    r = d._scenario_metric_ratios(None, {**FC, "revenue": {"bear": 10.0, "base": 100.0, "bull": 104.0}})
    assert "revenue" not in r                    # 0.1x: outside the bounds


def test_factor_uses_the_scenario_metric_and_says_so():
    mr = {"_scenario_metric_ratios": d._scenario_metric_ratios(EST, FC)}
    f, rec = d._scenario_metric_factor("P/E", "bear", mr)
    assert f == pytest.approx(0.5) and rec["basis"] == "scenario metric" and rec["family"] == "eps"
    f, rec = d._scenario_metric_factor("EV/EBITDA", "bull", mr)
    assert f == pytest.approx(2.10 * 0.85 / (1.85 * 0.80))
    assert d._scenario_metric_factor("P/E", "base", mr)[0] == 1.0


def test_band_is_a_disclosed_fallback():
    f, rec = d._scenario_metric_factor("P/BV", "bear", {"_scenario_metric_ratios": {}})
    assert f == 0.75 and rec["basis"] == "band fallback" and "disclosed" in rec["reason"]
    f, rec = d._scenario_metric_factor("P/E", "bull", {})
    assert f == 1.25 and "no bull eps forecast" in rec["reason"]


def test_bank_driver_legs_keep_their_sign_and_are_not_called_a_band():
    f, rec = d._scenario_metric_factor("GGM (P/B)", "bear", {"_scenario_metric_ratios": d._scenario_metric_ratios(EST, FC)})
    assert f < 1.0 and rec["basis"] == "scenario drivers"


def test_kill_switch(monkeypatch):
    monkeypatch.setenv("SCENARIO_METRIC_LEGS", "off")
    mr = {"_scenario_metric_ratios": d._scenario_metric_ratios(EST, FC)}
    assert d._scenario_metric_factor("P/E", "bear", mr)[0] == 0.75


def test_the_leg_dispatcher_reads_the_factor_not_a_fixed_band():
    src = inspect.getsource(d._compute_method_value)
    assert "_scenario_metric_factor(method_name, scenario, most_recent)" in src
    assert 'scenario_mult = {"bear": 0.75, "base": 1.00, "bull": 1.25}' not in src
