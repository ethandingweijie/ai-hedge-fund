"""CFA round 2, D6 (owner, 2026-12-05): a life insurer is anchored on P/EV. The stated embedded value is rolled to
the valuation date (opening EV + expected return + VNB - dividends; variances 0), and P/BV's weight rolls into the
Embedded Value leg when it prices -- book is a cross-check, not a weighted leg."""
from __future__ import annotations

import inspect
from datetime import date

import pytest

from src.agents.analysis import dcf_agent as d
from src.agents.industry import gemini_params as gp
from src.data import industry_inputs as ii
from src.data.sector_profiles import INDUSTRY_VALUATION_PROFILES


def test_period_end():
    assert d._ev_period_end("1H2026") == date(2026, 6, 30)
    assert d._ev_period_end("FY2025") == date(2025, 12, 31)
    assert d._ev_period_end("9M2026") == date(2026, 9, 30)
    assert d._ev_period_end(None) is None


def test_ping_an_roll_forward():
    # 02318.HK: EV 86.58/share at 1H2026; FY2025 VNB 36,897mn on group EV 1,567,800mn
    vte = 36897.0 / 1567800.0
    r = d._embedded_value_roll_forward(86.58, period_label="1H2026", valuation_date="2026-12-05",
                                       cost_of_equity=0.10, vnb_to_ev=vte, dps=2.6)
    t = (date(2026, 12, 5) - date(2026, 6, 30)).days / 365.25
    exp = 86.58 * 1.10 ** t + (vte * 86.58 - 2.6) * t
    assert r["rolled"] and r["ev_rolled"] == pytest.approx(exp, abs=1e-3)
    assert r["variances"] == 0.0 and "variances" in r["note"]
    assert r["vnb_added"] == pytest.approx(vte * 86.58 * t, abs=1e-3)


def test_stale_or_current_ev_is_not_rolled():
    r = d._embedded_value_roll_forward(10.0, period_label="FY2023", valuation_date="2026-12-05", cost_of_equity=0.1)
    assert r["rolled"] is False and "not rolled" in r["reason"]
    r = d._embedded_value_roll_forward(10.0, period_label="FY2026", valuation_date="2026-12-05", cost_of_equity=0.1)
    assert r["rolled"] is False
    assert d._embedded_value_roll_forward(10.0, period_label="n/a", valuation_date="2026-12-05", cost_of_equity=0.1) is None


def test_engine_input_carries_vnb_share_and_period():
    e = ((ii.load().get("tickers") or {}).get("02318.HK") or {}).get("embedded_value")
    if not e:
        pytest.skip("no 02318.HK embedded_value entry in this checkout")
    out = gp.embedded_value_to_engine(ii.canonical_data(e), lambda c: 1.0)
    assert out["ev_period"] == "1H2026"
    assert out["vnb_to_ev"] == pytest.approx(36897.0 / 1567800.0)


def test_pbv_weight_rolls_into_the_ev_anchor():
    rows = INDUSTRY_VALUATION_PROFILES["Financials"]["Insurance"]["methods"]
    out, rec = d._roll_leg_weight(rows, "P/BV", ["Embedded Value"])
    w = {m["name"]: m["weight"] for m in out}
    assert "P/BV" not in w and w["Embedded Value"] == pytest.approx(0.80)
    src = inspect.getsource(d.run_dcf_agent)
    assert '_roll_leg_weight(_eff_profile_methods, "P/BV", ["Embedded Value"])' in src
    assert "P/EV anchor not available" in src


def test_leg_reads_the_rolled_ev():
    src = inspect.getsource(d._compute_method_value)
    assert "_embedded_value_roll_forward(" in src and '_switch_on("EV_ROLL_FORWARD")' in src
