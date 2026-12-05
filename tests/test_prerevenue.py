"""Loss-maker gap 1 (2026-12-05, LOSSMAKER_VALUATION): pre-revenue names get an explicit state, never a silent skip.

Pure-function tests of src/agents/analysis/prerevenue.py and the review-gated project_nav input kind; the engine
wiring is replayed in tests/test_lossmaker_gaps.py.
"""
from __future__ import annotations

import pytest

from src.agents.analysis import prerevenue as pr
from src.agents.industry import gemini_params as gp
from src.data import industry_inputs as ii


def test_npv_is_restated_only_by_the_rate():
    v, basis = pr.restate_npv(1000.0, 0.08, 0.08, irr=0.2, capex=500.0, life=20, build_years=3)
    assert v == 1000.0 and "own rate" in basis
    v10, _ = pr.restate_npv(1000.0, 0.08, 0.10, irr=0.2, capex=500.0, life=20, build_years=3)
    v12, b12 = pr.restate_npv(1000.0, 0.08, 0.12, irr=0.2, capex=500.0, life=20, build_years=3)
    assert 1000.0 > v10 > v12 > 0 and "restated from 8% to 12%" in b12
    # Without IRR, capex and life there is nothing to restate with: the study NPV stands and the basis says so.
    v, basis = pr.restate_npv(1000.0, 0.08, 0.10)
    assert v == 1000.0 and "states no IRR, capex and life" in basis


def test_project_nav_risks_by_stage_and_ownership_and_prices_the_raise():
    inp = {"projects": [{"project": "X", "study_type": "FS", "stage": "permitted", "npv": 1000e6, "study_rate": 0.10,
                         "ownership": 0.6, "capex": 500e6}], "committed_funding": 100e6}
    r = pr.project_nav(inp, scenario="base", cash=200e6, debt=50e6, shares=100e6, ga_annual=0.0, spot=5.0, burn=None)
    assert r["projects"][0]["stage"] == "permitted"
    assert r["risked_npv"] == pytest.approx(1000e6 * pr.STAGE_RISK["permitted"] * 0.6)
    assert r["equity"] == pytest.approx(r["risked_npv"] + 200e6 - 50e6)
    # Funding need = 0.6 x 500m capex - 200m cash - 100m committed = 0: no raise.
    assert r["dilution"] is None and r["value_per_share"] == pytest.approx(r["equity"] / 100e6)
    # A financed project needs no raise; a study-stage one does, at spot less the issue discount.
    inp["projects"][0]["stage"] = "study"
    inp["committed_funding"] = 0.0
    r = pr.project_nav(inp, scenario="base", cash=200e6, debt=50e6, shares=100e6, ga_annual=0.0, spot=5.0, burn=None)
    assert r["projects"][0]["stage_risk"] == pr.STAGE_RISK["FS"]
    assert r["dilution"]["raise"] == pytest.approx(100e6) and r["dilution"]["issue_price"] == pytest.approx(4.5)


def _status(s):
    return lambda kind: ({"status": s} if s else {})


ROW = {"cash_and_equivalents": 100e6, "total_debt": 0.0, "shares_outstanding": 50e6, "operating_cash_flow": -40e6,
       "report_period": "2025-12-31"}


@pytest.mark.parametrize("status,needle", [(None, "none on file"), ("pending", "one is PROPOSED (pending), not accepted")])
def test_no_accepted_input_is_unrated_with_the_reason_and_no_value(status, needle):
    e = pr.entry(ticker="X", sector="Basic Materials", industry="Other Industrial Metals & Mining", is_biopharma=False,
                 row=ROW, spot=2.0, currency="USD", revenue=0.0, years_with_revenue=0, input_status=_status(status))
    rs = e["rating_state"]
    assert rs["state"] == "unrated" and rs["code"] == "pre_revenue" and needle in rs["reason"]
    assert rs["indicative_iv"] is None and all(e[s]["intrinsic_value"] is None for s in ("bear", "base", "bull"))
    assert e["anchor_method"] == pr.PROJECT_NAV and e["lossmaker"]["input"]["kind"] == "project_nav"
    assert e["lossmaker"]["cash_runway_months"] == pytest.approx(30.0)


def test_accepted_input_gives_an_indicative_value_only():
    proj = {"projects": [{"project": "X", "study_type": "PFS", "stage": "study", "npv": 400e6, "study_rate": 0.08,
                          "irr": 0.22, "capex": 100e6, "life": 15, "ownership": 1.0}]}
    e = pr.entry(ticker="X", sector="Basic Materials", industry="Gold", is_biopharma=False, row=ROW, spot=2.0,
                 currency="USD", revenue=0.0, years_with_revenue=0, input_status=_status("accepted"),
                 project_inputs=proj)
    rs = e["rating_state"]
    assert rs["state"] == "unrated" and set(rs["indicative_iv"]) == {"bear", "base", "bull"}
    assert rs["indicative_iv"]["bear"] < rs["indicative_iv"]["base"] < rs["indicative_iv"]["bull"]
    assert e["base"]["intrinsic_value"] is None and e["12m_targets"]["base"] is None


def test_a_business_with_no_pre_revenue_method_says_so():
    e = pr.entry(ticker="X", sector="Industrials", industry="Airlines", is_biopharma=False, row=ROW, spot=2.0,
                 currency="USD", revenue=0.0, years_with_revenue=0, input_status=_status(None))
    assert "no valuation method applies to a pre-revenue Industrials" in e["rating_state"]["reason"]
    assert e["anchor_method"] is None and e["lossmaker"]["input"] is None


def test_project_nav_is_a_review_gated_kind_that_never_overlays():
    assert "project_nav" in ii.KINDS and "project_nav" in ii.NO_OVERLAY
    assert ii.BOUNDS["project_nav"] == ("market_cap", 0.2, 30.0)
    assert gp.INDUSTRY_INPUT_SCHEMAS["project_nav"] is gp.ProjectNavInputs


def test_project_nav_to_engine_converts_and_drops_uncited_projects():
    cite = lambda v, s="mn": {"value": v, "currency": "USD", "scale": s, "period": "2025",          # noqa: E731
                              "source_url": "https://x", "quote": "q"}
    ratio = lambda v: {"value": v, "period": "2025", "source_url": "https://x", "quote": "q"}        # noqa: E731
    data = {"as_of": "2026-12-05", "projects": [
        {"project": "A", "commodity": "tungsten", "study_type": "PEA", "study_date": "2025-06", "stage": "study",
         "after_tax_npv": cite(300), "discount_rate": ratio(8), "after_tax_irr": ratio(0.25), "initial_capex": cite(150),
         "mine_life_years": 12, "ownership_pct": 100},
        {"project": "B", "commodity": "gold", "study_type": "PFS", "study_date": "2024", "stage": "study",
         "after_tax_npv": cite(200), "discount_rate": ratio(0.4), "ownership_pct": 1.0}]}
    out = gp.project_nav_to_engine(data, lambda c: 1.0)
    assert [p["project"] for p in out["projects"]] == ["A"] and out["dropped"][0]["project"] == "B"
    a = out["projects"][0]
    assert a["npv"] == 300e6 and a["study_rate"] == 0.08 and a["ownership"] == 1.0 and a["irr"] == 0.25
