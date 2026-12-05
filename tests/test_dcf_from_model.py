"""CFA round 2, D2 (owner, 2026-12-05): one forecast. The DCF's explicit-year FCFF is read off the three-statement
model -- EBIT x (1 - t) + D&A - capex - change in NWC, SBC expensed and not added back -- when the model's invariants
pass; otherwise the forecast's own path, flagged DEGRADED. Banks, insurers and property keep their own paths."""
from __future__ import annotations

import inspect

import pytest

from src.agents.analysis import dcf_agent as d

TAX = 0.20


def _fc(fx=1.0, ebit_m=0.30, gate=0.0):
    rows, rev_prev = [], 100.0
    for t in range(1, 11):
        rev = rev_prev * 1.05
        ebit, da, capex, dnwc, noi = rev * ebit_m, rev * 0.04, rev * 0.05, (rev - rev_prev) * 0.1, rev * 0.01
        nopat = ebit * (1 - TAX)
        ufcf = nopat + da - capex - dnwc + noi - (gate * rev if t >= 6 else 0.0)
        rows.append({k: v * fx for k, v in dict(revenue=rev, ebit=ebit, da=da, capex=capex, delta_nwc=dnwc, nopat=nopat,
                                                 ufcf=ufcf, non_operating_income=noi, net_income=nopat).items()}
                    | {"year": t, "growth": 0.05, "amortisation": 0.0})
        rev_prev = rev
    return {"rows": rows, "fcf_margin_schedule": [r["ufcf"] / r["revenue"] for r in rows], "history": {"tax_rate": TAX}}


def _ctx(fx=1.0, gm=None):
    opening = {"fy_label": "FY2025", "fiscal_year": 2025, "revenue": 100.0, "cash": 20.0, "sti": 0.0, "receivables": 10.0,
               "inventory": 5.0, "other_current_assets": 0.0, "ppe": 50.0, "goodwill_intangibles": 0.0,
               "other_noncurrent_assets": 0.0, "payables": 8.0, "short_term_debt": 0.0, "other_current_liabilities": 0.0,
               "long_term_debt": 10.0, "other_noncurrent_liabilities": 0.0, "equity": 67.0, "minority_interest": 0.0,
               "retained_earnings": 40.0, "shares": 10.0}
    a = {"opex_ex_da_ratio": {"value": None if gm is not None else 0.2}, "gross_margin": {"value": gm, "source": "history"},
         "sbc_pct": {"value": 0.03}}
    return {"opening_balance_sheet": opening, "statement_assumptions": a, "fx_to_valuation": fx, "statements_family_ok": True}


def test_model_fcff_is_the_forecast_path_when_the_lines_agree():
    fc = _fc()
    r = d._dcf_margins_from_model(fc, _ctx())
    assert r["used"] and r["model_years"] == 10
    assert r["margin_schedule"] == pytest.approx(fc["fcf_margin_schedule"], abs=1e-6)
    assert "not added back" in r["formula"]


def test_currency_and_the_cash_conversion_gate_carry():
    fc = _fc(fx=1.08, gate=0.02)
    r = d._dcf_margins_from_model(fc, _ctx(fx=1.08))
    assert r["used"] and r["margin_schedule"] == pytest.approx(fc["fcf_margin_schedule"], abs=1e-6)


def test_ebit_above_gross_profit_falls_back():
    r = d._dcf_margins_from_model(_fc(ebit_m=0.70), _ctx(gm=0.31))     # MU 2026-12: EBIT 72.9% vs GP 31.1%
    assert r["used"] is False and "EBIT" in r["reason"] and "gross profit" in r["reason"]


def test_balance_sheet_families_and_the_kill_switch(monkeypatch):
    assert d._dcf_margins_from_model(_fc(), {**_ctx(), "statements_family_ok": False}) is None
    monkeypatch.setenv("DCF_FROM_MODEL", "off")
    assert d._dcf_margins_from_model(_fc(), _ctx()) is None


def test_no_opening_sheet_is_a_disclosed_fallback():
    r = d._dcf_margins_from_model(_fc(), {**_ctx(), "opening_balance_sheet": None})
    assert r["used"] is False and "balance sheet" in r["reason"]


def test_agent_and_override_recompute_both_read_the_model():
    assert "_dcf_margins_from_model(_gf, _fc_ctx)" in inspect.getsource(d.run_dcf_agent)
    assert "DEGRADED: the three-statement model did not pass its invariants" in inspect.getsource(d.run_dcf_agent)
    from app.backend.services import estimate_override_service as eos
    assert "_dcf_margins_from_model(fc, ctx)" in inspect.getsource(eos.recompute)
