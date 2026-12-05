"""CFA round 2, D8 (owner, 2026-12-05): a quarterly guide is never read as a full-year guide -- the gate blocks.

MU (prod 2026-12-03): the Q1 FY27 guide ($60-63bn revenue) was carried as FY2027 guidance (+3.4% on the prior
year) while the model ran FY+1 +85%.
"""
from __future__ import annotations

from src.agents.analysis import dcf_agent as d
from src.agents.industry import deep_research as dr

REV0 = 133.2e9         # FY26 revenue (prod MU run 2d0672e2: street FY+1 +108.1%, 33 analysts)


def _fwd(fy1=277.2e9, n=33):
    return {"_fy1_fy2": {"revenue": {"base": (fy1, 300e9), "bear": (250e9, 260e9), "bull": (300e9, 330e9)},
                         "ebitda": {"base": (190e9, 230e9)}, "eps": {"base": (100.0, 120.0)}},
            "analyst_count_revenue": n, "period_end": "2027-08-31"}


def _mu_block(**g):
    return {"fiscal_year_1": "FY2027", "confidence": "HIGH",
            "guidance": {"revenue": {"low": 60.0, "high": 63.0, "currency": "USD", "scale": "bn"},
                         "quote": "Revenue $60.0B-$63.0B, GM 86.25%, diluted EPS $37.15-$39.15 for fiscal Q1 2027", **g},
            "estimates": {"base": {"revenue_growth_fy1": 0.85}, "bear": {"revenue_growth_fy1": 0.6},
                          "bull": {"revenue_growth_fy1": 1.1}}}


def test_mu_quarterly_guide_is_rejected_and_years_1_2_run_on_the_street():
    flags: list = []
    out = d._apply_scope_gate(_mu_block(), _fwd(), REV0, "USD", flags)
    sf = out["_street_fallback"]
    assert sf["available"] is True
    assert "quarterly guide" in sf["reason"]
    assert out["estimates"]["base"]["revenue_growth_fy1"] == round(277.2e9 / REV0 - 1.0, 6)
    assert out["_research_block"]["estimates"]["base"]["revenue_growth_fy1"] == 0.85
    assert out["_scope_gate"]["quarterly"] and out["_scope_gate"]["gross"]
    assert any(f.startswith("Guidance scope gate (quarterly)") for f in flags)


def test_tagged_period_alone_blocks_even_without_a_street():
    blk = _mu_block(period="Q1")
    blk["guidance"]["quote"] = None
    out = d._apply_scope_gate(blk, None, REV0, "USD", [])
    assert out["_street_fallback"]["available"] is False
    assert out["estimates"] == {}


def test_full_year_guide_passes():
    blk = {"fiscal_year_1": "FY2027", "guidance": {"revenue": {"low": 270.0, "high": 290.0, "scale": "bn"},
                                                   "quote": "Fiscal year 2027 revenue of $270-290bn", "period": "FY"},
           "estimates": {"base": {"revenue_growth_fy1": 280e9 / REV0 - 1.0}}}
    assert d._apply_scope_gate(blk, _fwd(), REV0, "USD", []) is blk


def test_quote_naming_a_quarter_beside_a_full_year_level_is_not_quarterly():
    blk = {"guidance": {"revenue": {"mid": 280.0, "scale": "bn"}, "quote": "raised on the Q3 call to $280bn"},
           "estimates": {"base": {"revenue_growth_fy1": 280e9 / REV0 - 1.0}}}
    chk = d._quarterly_guidance_check(blk, _fwd(), REV0)
    assert chk["quote_names_quarter"] and not chk["quarterly"]


def test_filed_forecast_is_not_gated():
    blk = _mu_block(period="Q1", status="filed")
    assert d._quarterly_guidance_check(blk, _fwd(), REV0) is None


def test_extractor_keeps_the_period():
    parsed = {"guidance": {"period": "Q1", "revenue": {"low": 60, "high": 63, "scale": "bn"}},
              "estimates": {"base": {"revenue_growth_fy1": 0.5}}}
    assert dr._normalize_guidance_estimates(parsed)["guidance"]["period"] == "Q1"
    assert "NEVER a full-year guide" in dr._GUIDANCE_ESTIMATES_SYSTEM
