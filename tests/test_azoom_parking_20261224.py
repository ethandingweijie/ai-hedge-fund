"""Azoom (owner, 2026-12-24): a parking operator, not property; a guided EPS is tested in its own year; the 2030 sales
ambition is a high-case input; Tokyo dividends are the declared ones."""
import pytest

from src.agents.analysis import guidance_forecast as gf

HIST = {"revenue": 17.045e9, "ebit_margin": 0.178, "da_pct_revenue": 0.012, "tax_rate": 0.30, "interest": 0.0}
SHARES = 12.363e6


def _targets(**kw):
    t = {"g1": 0.29, "g2": 0.25, "m1": 0.182, "m2": 0.188, "eps1": 224.0, "eps2": 280.0, "T": 2,
         "target": {"metric": "revenue", "year_index": 4, "value": 50e9, "target_year": "FY2030"}}
    t.update(kw)
    return t


def test_fy2_eps_is_not_set_against_the_2030_sales():
    d = gf.deconstruct(_targets(), dict(HIST), SHARES, gf.load_cfg(), 0.17)
    assert "margin_T_conflicting" not in d and d["eps_year_index"] == 2
    assert d["margin_T_guided"] == pytest.approx(0.176, abs=0.002)
    assert d["horizon_years"] == 4 and d["revenue_T"] == pytest.approx(50e9)
    assert d["ebit_T_implied"] == pytest.approx(50e9 * d["margin_T_guided"])


def test_the_switch_restores_the_old_test(monkeypatch):
    monkeypatch.setenv("EPS_YEAR_MATCH", "off")
    d = gf.deconstruct(_targets(), dict(HIST), SHARES, gf.load_cfg(), 0.17)
    assert d["margin_T_guided"] < 0.11


def test_a_real_conflict_in_the_eps_year_still_acts():
    d = gf.deconstruct(_targets(eps2=120.0), dict(HIST), SHARES, gf.load_cfg(), 0.17)
    assert d["margin_T_conflicting"] == pytest.approx(0.176, abs=0.002) and d["margin_T_guided"] < 0.10


def test_a_medium_term_margin_target_stands():
    t = _targets(eps2=120.0, target={"metric": "operating_margin", "year_index": 4, "value": 0.25, "target_year": "FY2030"})
    d = gf.deconstruct(t, dict(HIST), SHARES, gf.load_cfg(), 0.17)
    assert d["margin_T_guided"] == pytest.approx(0.25)


def test_without_a_later_target_nothing_moves(monkeypatch):
    a = gf.deconstruct(_targets(target=None), dict(HIST), SHARES, gf.load_cfg(), 0.17)
    monkeypatch.setenv("EPS_YEAR_MATCH", "off")
    b = gf.deconstruct(_targets(target=None), dict(HIST), SHARES, gf.load_cfg(), 0.17)
    assert a == b


def test_high_case_only_target():
    e = {"revenue_growth_fy1": 0.29, "revenue_growth_fy2": 0.25, "eps_fy1": 224, "eps_fy2": 280}
    block = {"fiscal_year_1": "FY2027", "estimates": {"bear": e, "base": e, "bull": e}, "_target_scenarios": ["bull"],
             "medium_term_target": {"metric": "revenue", "target_year": "FY2030", "mid": 50e9, "high": 50e9, "low": 50e9}}
    assert gf.targets_for(block, "base", HIST)["target"] is None and "high case only" in gf.targets_for(block, "base", HIST)["target_dropped"]
    assert gf.targets_for(block, "bull", HIST)["target"]["value"] == 50e9


def test_azoom_routes_as_a_parking_operator():
    from src.data import sector_profiles as sp
    from src.data.industry_profile_map import profile_for_ticker
    assert profile_for_ticker("3496.T", "Real Estate - Services") == ("Industrials", "Parking Operator")
    from src.data import regional_comps as rc
    b = rc.CROSS_MARKET_BASKETS["Parking Operator"]
    assert b["symbols"] == ("4666.T", "2353.T", "4809.T") and b["markets"] == ("JPX",)
    assert [m["name"] for m in sp.INDUSTRY_VALUATION_PROFILES["Industrials"]["Parking Operator"]["methods"]] == ["DCF", "EV/EBIT"]


def _q(vals, dates=("2026-10-31", "2026-07-31", "2026-04-30", "2026-01-31", "2025-10-31", "2025-07-31", "2025-04-30")):
    return [{"date": d, "ebit": v, "ebitda": v * 2} for d, v in zip(dates, vals)]


def test_a_closing_quarter_that_breaks_the_reported_year_is_taken_out():
    from src.data.regional_comps import reconcile_ttm_to_reported_year as rec
    fy = [{"date": "2026-10-31", "ebit": 40.0, "ebitda": 80.0}]
    out = rec("4666.T", {"ev_ebit": 8.0, "ev_ebitda": 4.0, "pe": 9.0}, fy, _q([20.0, 10.0, 10.0, 10.0]))
    assert out["ev_ebit"] == pytest.approx(10.0) and out["ev_ebitda"] == pytest.approx(5.0) and out["pe"] == 9.0
    # next quarter: the bad closing quarter is still in the window
    nxt = [{"date": "2027-01-31", "ebit": 12.0, "ebitda": 24.0}] + _q([20.0, 10.0, 10.0, 10.0])
    assert rec("4666.T", {"ev_ebit": 8.0}, fy, nxt)["ev_ebit"] == pytest.approx(8.0 * 52 / 42)
    same = {"ev_ebit": 8.0}
    assert rec("4666.T", same, fy, _q([10.0, 10.0, 10.0, 10.0])) is same or rec("4666.T", same, fy, _q([10.0] * 4)) == same
    assert rec("4666.T", same, [], []) == same
