"""Bank model drivers (2026-12-24, DBS / HSBC): the cost ratio comes from reported pre-tax profit, not a 50% default, and
one period's loan growth fades to terminal growth instead of running for five years."""
import pytest

from src.agents.analysis import bank_model as bm

OPEN = {"ticker": "T.SI", "fiscal_year": 2025, "total_assets": 880.0, "equity": 69.0, "shares": 2.84, "total_income": 24.1, "pretax": 13.0,
        "tax": 2.0, "net_income": 11.0, "goodwill_intangibles": 6.0}


def _a(metrics=None, fam=None, **kw):
    return bm.bank_assumptions(dict(OPEN), metrics or {}, {"family_metrics": {"bank": fam or {}}}, coe=0.09, **kw)


def test_the_ratio_returns_reported_pretax_profit():
    a = _a()
    cti, ls = a["cost_to_income_fy1"]["value"], a["loan_share_of_assets"]["value"]
    assert "pre-tax profit" in a["cost_to_income_fy1"]["source"]
    assert 24.1 * (1 - cti) - 880.0 * ls * a["credit_cost_bps_fy1"]["value"] / 1e4 == pytest.approx(13.0)


def test_guidance_and_research_still_come_first():
    assert _a(fam={"cost_to_income_fy1": 0.42})["cost_to_income_fy1"]["value"] == 0.42
    assert _a({"efficiency_ratio": 0.46})["cost_to_income_fy1"]["value"] == 0.46


def test_unguided_growth_fades_and_guided_growth_does_not():
    r = bm.build_bank(dict(OPEN), _a({"loan_growth_yoy": 0.08}, terminal_growth=0.03))["rows"]["asset_growth"]
    assert r[0] == pytest.approx(0.08) and r[-1] == pytest.approx(0.03) and all(x >= y for x, y in zip(r, r[1:]))
    a = _a({}, {"loan_growth_fy1": 0.08, "loan_growth_fy2": 0.07}, terminal_growth=0.03)
    assert "asset_growth_terminal" not in a


def test_no_pretax_keeps_the_default():
    o = {k: v for k, v in OPEN.items() if k != "pretax"}
    assert bm.bank_assumptions(o, {}, {}, coe=0.09)["cost_to_income_fy1"]["value"] == 0.50
