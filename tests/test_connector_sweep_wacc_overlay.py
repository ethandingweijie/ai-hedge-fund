"""Connector sweep 2026-12-04, issue 2: the regime overlay is retired with the firm CAPM (owner, 2026-11-25).

AAPL's connector valuation showed "Tech profile 8.25% + macro_overlay 1.5%" beside a 10.29% WACC. The rate itself was
the firm CAPM (the table rate and its overlay were replaced), but the table path still added +150bp in a risk-off
regime for every profile the firm CAPM does not price (capm.FINANCIAL_PROFILES), and the connector published the
replaced table build as if it were the rate's."""
from __future__ import annotations

import pytest

from app.backend.services import mcp_server
from src.data import capm
from src.data import sector_profiles as sp


@pytest.fixture(autouse=True)
def _firm_capm_on(monkeypatch):
    monkeypatch.delenv("FIRM_CAPM", raising=False)


@pytest.mark.parametrize("regime", ["risk-off", "risk-on", "neutral"])
@pytest.mark.parametrize("profile", sorted(capm.FINANCIAL_PROFILES) + ["Consumer Technology Ecosystem", ""])
def test_no_profile_carries_a_regime_overlay(regime, profile):
    sector = "Financials" if profile in capm.FINANCIAL_PROFILES else "Tech"
    for hk, sg in ((False, False), (True, False), (False, True)):
        b = sp.wacc_base_breakdown(sector, 0.0, macro_regime=regime, profile=profile, is_hk=hk, is_sg=sg)
        neutral = sp.wacc_base_breakdown(sector, 0.0, macro_regime="neutral", profile=profile, is_hk=hk, is_sg=sg)
        assert b["macro_overlay"] == 0.0
        assert b["wacc"] == neutral["wacc"]
        assert sp.get_wacc_for_exchange(sector, 0.0, macro_regime=regime, profile=profile,
                                        is_hk=hk, is_sg=sg) == neutral["wacc"]
    assert sp.get_wacc(sector, 0.0, macro_regime=regime, profile=profile) == sp.get_wacc(sector, 0.0, "neutral", profile)


def test_the_rollback_lever_restores_the_overlay(monkeypatch):
    monkeypatch.setenv("FIRM_CAPM", "off")
    assert sp.macro_wacc_overlay("risk-off") == 0.015
    assert sp.macro_wacc_overlay("risk-on") == -0.005
    b = sp.wacc_base_breakdown("Financials", 0.0, macro_regime="risk-off", profile="Money Center Bank")
    assert b["macro_overlay"] == 0.015


def _entry(firm: bool) -> dict:
    wb = {"rating": "AA", "rating_source": "agency",
          "base_breakdown": {"table": "Tech profile WACC (Damodaran)", "lookup": "Consumer Technology Ecosystem",
                             "table_rate": 0.0825, "macro_regime": "risk-off", "macro_overlay": 0.015}}
    if firm:
        wb["firm_capm"] = {"wacc": 0.10287, "industry": "Computers/Peripherals", "beta_levered": 1.1922,
                           "rf": 0.0506, "rf_source": "FRED DGS10 (latest)", "erp": 0.0441, "crp": 0.0,
                           "cost_of_equity": 0.10318, "cost_of_debt": 0.0462, "dv_ratio": 0.0046,
                           "table_rate_replaced": 0.0975}
    return {"base": {"leg_inputs": {"DCF": {"kind": "dcf", "value": 136.76, "wacc": 0.10287}}},
            "wacc": 0.1029, "wacc_build": wb}


def test_connector_publishes_the_firm_capm_build_not_the_replaced_table_rate():
    out = mcp_server._dcf(_entry(firm=True))["wacc_build"]
    assert out["basis"] == "firm CAPM"
    assert out["wacc_pct"] == 10.29 and out["cost_of_equity_pct"] == 10.32 and out["beta"] == 1.192
    assert "macro_overlay_pct" not in out and "table_rate_pct" not in out


def test_connector_keeps_the_table_build_where_the_table_rate_is_the_rate():
    out = mcp_server._dcf(_entry(firm=False))["wacc_build"]
    assert out["basis"] == "sector / profile table" and out["table_rate_pct"] == 8.2


def test_one_lever_retires_every_overlay(monkeypatch):
    """Owner, 2026-12-04 (2a): regime, insider and research-risk loadings are all off unless FIRM_CAPM=off."""
    assert capm.overlays_retired() is True
    monkeypatch.setenv("FIRM_CAPM", "off")
    assert capm.overlays_retired() is False


# ── Owner, 2026-12-04 (3b): impairments and write-offs leave the mid-cycle EBITDA ──────────────────────────────

def _sndk_rows():
    # FMP SNDK FY24 / FY25 (USD bn): goodwill fell 1.83bn in FY25, other operating expenses 1.884bn
    return [{"period": "2024-06-28", "ebitda": -0.239e9, "ebit": -0.463e9, "goodwill": 6.65e9,
             "other_operating_expenses": 0.024e9},
            {"period": "2025-06-27", "ebitda": -1.253e9, "ebit": -1.416e9, "goodwill": 4.82e9,
             "other_operating_expenses": 1.884e9}]


def test_goodwill_write_off_is_added_back_to_ebitda_and_ebit():
    from src.agents.analysis.dcf_agent import _add_back_write_offs
    rows = _sndk_rows()
    done = _add_back_write_offs(rows)
    assert done == [("2025", pytest.approx(1.83e9))]
    assert rows[1]["ebitda"] == pytest.approx(-1.253e9 + 1.83e9)
    assert rows[1]["ebit"] == pytest.approx(-1.416e9 + 1.83e9)
    assert rows[0]["ebitda"] == -0.239e9


def test_a_disposal_with_no_operating_charge_adds_nothing():
    from src.agents.analysis.dcf_agent import _add_back_write_offs
    rows = _sndk_rows()
    rows[1]["other_operating_expenses"] = 0.0          # goodwill left with a sold business: no charge booked
    assert _add_back_write_offs(rows) == [] and rows[1]["ebitda"] == -1.253e9
    rows = _sndk_rows()
    rows[1]["other_operating_expenses"] = 0.4e9         # the add-back never exceeds the charge booked
    _add_back_write_offs(rows)
    assert rows[1]["ebitda"] == pytest.approx(-1.253e9 + 0.4e9)
    rows = _sndk_rows()
    rows[1]["goodwill"] = None
    assert _add_back_write_offs(rows) == []


def test_an_add_back_does_not_change_which_years_are_outliers():
    """SNDK FY22-FY26 EBITDA margins: the add-back of FY23 / FY25 write-offs narrowed the spread until the FY26 peak
    became an IQR outlier and the mid-cycle EBITDA fell 1.52bn -> 0.45bn. Outlier years are picked on the reported
    margins; the mean is over the adjusted ones, so excluding a write-off can only raise the figure."""
    from src.agents.analysis.dcf_agent import _add_back_write_offs, _normalized_earnings
    rev = [9.75e9, 6.09e9, 6.66e9, 7.36e9, 20.25e9]
    ebitda = [1.741e9, -1.523e9, -0.239e9, -1.253e9, 13.239e9]
    gw = [7.887e9, 7.212e9, 7.207e9, 4.999e9, 4.994e9]
    oe = [0.016e9, 0.74e9, 0.024e9, 1.884e9, 0.079e9]
    rows = [{"period": f"{2022 + i}-06-30", "revenue": rev[i], "ebitda": ebitda[i], "ebit": ebitda[i],
             "goodwill": gw[i], "other_operating_expenses": oe[i]} for i in range(5)]
    reported = [dict(r) for r in rows]
    before = _normalized_earnings(reported, "ebitda")
    _add_back_write_offs(rows)
    after = _normalized_earnings(rows, "ebitda", outlier_series=reported)
    assert before == pytest.approx(1.522e9, rel=1e-3)
    assert after > before
    adj = [r["ebitda"] / r["revenue"] for r in rows]
    assert after == pytest.approx(sum(adj) / 5 * rev[-1])      # all five years kept, as on the reported margins
    assert _normalized_earnings(rows, "ebitda") < before        # without the reported mask the peak drops out
