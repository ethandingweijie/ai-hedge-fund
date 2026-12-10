"""Owner, 2026-12-07 (MRVL): a revenue medium-term target is a level -- its stated unit applies.

Marvell's Investor Day target (FY2031 revenue $70-90bn, $80bn midpoint; SEC Form 425, Q3 FY27 call) was stored as
{"mid": 80, "unit": "USD bn"} and used as $80: the forecast back-solved a -97.5% CAGR and the DCF projected FCF
margins in the millions of percent, hidden behind the 60% cap and the -5% floor (DCF leg 9.18)."""
from __future__ import annotations

import pytest

from src.agents.analysis import guidance_forecast as G


@pytest.mark.parametrize("unit,mult,ccy", [
    ("USD bn", 1e9, "USD"), ("USDbn", 1e9, "USD"), ("USDm", 1e6, "USD"), ("HKD million", 1e6, "HKD"),
    ("Rmb billion", 1e9, "CNY"), ("RMB 亿", 1e8, "CNY"), ("JPY tn", 1e12, "JPY"), ("INR crore", 1e7, "INR"),
    ("USD", None, "USD"), ("decimal", None, None), ("USD per share", None, "USD"), (None, None, None)])
def test_target_unit_scale(unit, mult, ccy):
    assert G.target_unit_scale(unit) == (mult, ccy)


@pytest.mark.parametrize("unit,mult,ccy", [
    ("百万円", 1e6, None), ("JPY 百万円", 1e6, "JPY"), ("百万元", 1e6, None), ("千元", 1e3, None), ("千円", 1e3, None),
    ("万亿", 1e12, None), ("RMB 万亿元", 1e12, "CNY"), ("亿元", 1e8, None), ("億円", 1e8, None), ("兆円", 1e12, None),
    ("万元", 1e4, None), ("千万元", 1e7, None), ("CNY 100m", 1e8, "CNY"), ("RMB 100 million", 1e8, "CNY"),
    ("hundred million yuan", 1e8, None), ("USD 100m", 1e8, "USD"), ("USD 1000m", 1e6, "USD"), ("USD m", 1e6, "USD")])
def test_target_unit_scale_cjk_and_hundred_million(unit, mult, ccy):
    """2026-12-10 valuation review: 百万 (1e6) was read as 万 (1e4), 万亿 as 亿, 千 not at all, "100m" as 1e6."""
    assert G.target_unit_scale(unit) == (mult, ccy)


def _block(unit="USD bn", ccy_eps=None):
    return {"fiscal_year_1": "FY2027", "fiscal_year_2": "FY2028",
            "estimates": {s: {"revenue_growth_fy1": 0.489, "revenue_growth_fy2": 0.803} for s in ("bear", "base", "bull")},
            "medium_term_target": {"metric": "revenue", "target_year": "FY2031", "low": 70.0, "mid": 80.0, "high": 90.0,
                                   "unit": unit, "basis": "investor day", "scope": "company"}}


#: three filed years of revenue at about 34-42bn (the shared guidance-forecast fixture's shape)
_SERIES = [{"revenue": 34e9, "ebit": 1.6e9, "net_income": 1.1e9, "interest_expense": 110e6, "depreciation_and_amortization": 180e6,
            "capital_expenditure": -120e6, "change_in_working_capital": -200e6, "shares_outstanding": 58e6, "invested_capital": 7e9},
           {"revenue": 38e9, "ebit": 1.9e9, "net_income": 1.3e9, "interest_expense": 110e6, "depreciation_and_amortization": 190e6,
            "capital_expenditure": -140e6, "change_in_working_capital": -250e6, "shares_outstanding": 56e6, "invested_capital": 7.5e9},
           {"revenue": 42e9, "ebit": 1.2e9, "net_income": 0.75e9, "interest_expense": 120e6, "depreciation_and_amortization": 200e6,
            "capital_expenditure": -150e6, "change_in_working_capital": -100e6, "shares_outstanding": 52e6, "invested_capital": 8e9}]


def _fc(unit, scenario="base", **kw):
    return G.build_forecast(_block(unit), scenario=scenario, series=_SERIES, profile_name="Fabless", sector="Semiconductor",
                            wacc=0.10, tgr=0.025, shares=52e6, net_debt=1e9, spot=190.0, peer_ev_ebitda=12.0,
                            market_growth=0.097, **kw)


def test_a_revenue_target_in_bn_is_scaled_and_the_path_reaches_it():
    fc = _fc("USD bn", valuation_currency="USD")
    assert fc["target"]["value"] == pytest.approx(80e9) and fc["target"]["value_as_stated"] == 80.0
    rev = [r["revenue"] for r in fc["rows"]]
    assert rev[4] == pytest.approx(80e9, rel=1e-6)                  # the path reaches the stated target year's level
    assert all(g > -0.5 for g in fc["growth_schedule"])              # no -99.8% collapse toward a raw "80"
    assert all(-1.0 < m < 1.0 for m in fc["fcf_margin_schedule"])


def test_bear_and_bull_take_the_low_and_high_of_the_range():
    assert _fc("USD bn", "bear", valuation_currency="USD")["target"]["value"] == pytest.approx(70e9)
    assert _fc("USD bn", "bull", valuation_currency="USD")["target"]["value"] == pytest.approx(90e9)


def test_a_target_in_the_filing_currency_is_converted_to_the_valuation_currency():
    fc = _fc("CNY bn", valuation_currency="HKD", fx_to_valuation=1.08)
    assert fc["target"]["value"] == pytest.approx(80e9 * 1.08)
    same = _fc("HKD bn", valuation_currency="HKD", fx_to_valuation=1.08)
    assert same["target"]["value"] == pytest.approx(80e9)
