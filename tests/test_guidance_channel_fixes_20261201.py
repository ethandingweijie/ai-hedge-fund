"""Guidance → valuation channel fixes and the TDnet filed forecast (owner, 2026-12-01).

Fixtures are trimmed production payloads (tests/fixtures/guidance):
  * Kioxia 285A.T, run 8af51035: research FY+1 revenue growth +3.3% (the extractor's 3.27 = +327% divided by 100)
    against a street FY+1 of ¥9.98tn on a ¥2.34tn base; the estimates were applied and the margin / EPS did not carry.
  * Visa V, run e9c3a1c5: consensus "EPS" 0.12 (12% EPS growth in the EPS field).
"""
from __future__ import annotations

import copy
import io
import json
import zipfile
from pathlib import Path

import pytest

from src.agents.analysis import dcf_agent as d
from src.agents.analysis import guidance_forecast as gf
from src.filings import tdnet_forecast as tf

_FX = Path(__file__).parent / "fixtures" / "guidance"


def _load(name: str) -> dict:
    return json.loads((_FX / name).read_text(encoding="utf-8"))


KIOXIA = _load("kioxia_285A_T.json")
VISA = _load("visa_V.json")


def _fwd(street: dict, ebitda_margin: float | None = None) -> dict:
    """forward_consensus in the shape the DCF agent builds (`_fy1_fy2` per scenario; base only here)."""
    r1, r2 = street["revenue"]["fy1"], street["revenue"]["fy2"]
    e1, e2 = street["eps"]["fy1"], street["eps"]["fy2"]
    f12 = {"revenue": {"base": (r1, r2)}, "eps": {"base": (e1, e2)}}
    if ebitda_margin is not None:
        f12["ebitda"] = {"base": (r1 * ebitda_margin, r2 * ebitda_margin)}
    return {"_fy1_fy2": f12, "analyst_count_revenue": street["analyst_count_revenue"],
            "analyst_count_eps": street["analyst_count_eps"], "period_end": street["fy1_period"]}


# ── 1. scope gate ───────────────────────────────────────────────────────────

def test_kioxia_research_growth_is_gated_and_the_street_runs_years_1_2():
    blk = KIOXIA["research_block"]
    fwd = _fwd(KIOXIA["street_consensus"], ebitda_margin=0.75)
    chk = d._scope_gate_check(blk, fwd, KIOXIA["revenue_base"])
    assert chk["gross"] is True
    assert chk["research_growth_fy1"] == pytest.approx(0.0327) and chk["street_growth_fy1"] == pytest.approx(3.268, abs=1e-3)
    flags: list = []
    out = d._apply_scope_gate(blk, fwd, KIOXIA["revenue_base"], "JPY", flags)
    base = out["estimates"]["base"]
    assert base["revenue_growth_fy1"] == pytest.approx(3.268, abs=1e-3)              # ¥9.98tn / ¥2.34tn - 1
    assert base["ebitda_margin_fy1"] == pytest.approx(0.75) and base["eps_fy1"] == pytest.approx(3475.8722, abs=1e-3)
    assert out["_eps_in_valuation_ccy"] and out["_research_block"]["estimates"] == blk["estimates"]
    assert any(f.startswith("Guidance scope gate:") and "not applied" in f for f in flags)
    # the payload: applied=false with the plain reason; `estimates` are what ran, the research's kept and labelled
    pay = d._guidance_estimates_payload(out, {"schedule": [3.27, 0.35], "explicit_years": 2, "fade_years": 4,
                                              "source": "guidance forecast (Platform & network scale)"})
    assert pay["applied"] is False
    assert "gross disagreement" in pay["not_applied_reason"] and "street consensus" in pay["not_applied_reason"]
    assert pay["street_fallback"]["applied"] is True and pay["street_fallback"]["analysts"] == 12
    assert pay["research_estimates"]["base"]["revenue_growth_fy1"] == pytest.approx(0.0327)
    assert pay["estimates"]["base"]["revenue_growth_fy1"] == pytest.approx(3.268, abs=1e-3)
    assert pay["channel"]["source"].startswith("street consensus (FMP analyst estimates, 12 analysts)")
    assert not any(k.startswith("_") for k in pay)


def test_visa_research_growth_is_not_gated():
    blk = VISA["research_block"]
    assert d._apply_scope_gate(blk, _fwd(VISA["street_consensus"]), VISA["revenue_base"], "USD") is blk


@pytest.mark.parametrize("g_res,g_st,gross", [
    (0.60, 0.80, False),     # 20 points apart, ratio 1.125: in the band, runs (flagged by the E9 check)
    (0.05, 0.25, False),     # 20 points, ratio 1.19
    (0.05, 0.60, True),      # 55 points, ratio 1.52
    (0.10, -0.30, True),     # 40 points, ratio 0.64
    (0.10, 0.22, False),     # 12 points: under the 15-point floor
])
def test_the_gate_needs_both_a_15_point_gap_and_a_ratio_outside_the_band(g_res, g_st, gross):
    blk = {"fiscal_year_1": "FY2027", "estimates": {"base": {"revenue_growth_fy1": g_res}}}
    fwd = {"_fy1_fy2": {"revenue": {"base": (100.0 * (1 + g_st), None)}}, "analyst_count_revenue": 9, "period_end": "2027-03-31"}
    assert d._scope_gate_check(blk, fwd, 100.0)["gross"] is gross


def test_the_gate_skips_filed_forecasts_user_overrides_thin_coverage_and_other_years():
    fwd = {"_fy1_fy2": {"revenue": {"base": (400.0, None)}}, "analyst_count_revenue": 9, "period_end": "2027-03-31"}
    base = {"fiscal_year_1": "FY2027", "estimates": {"base": {"revenue_growth_fy1": 0.03}}}
    assert d._scope_gate_check(base, fwd, 100.0)["gross"] is True
    assert d._scope_gate_check({**base, "guidance": {"status": "filed"}}, fwd, 100.0) is None
    assert d._scope_gate_check({**base, "user_override": {"id": "x"}}, fwd, 100.0) is None
    assert d._scope_gate_check(base, {**fwd, "analyst_count_revenue": 3}, 100.0) is None
    assert d._scope_gate_check({**base, "fiscal_year_1": "FY2028"}, fwd, 100.0) is None


def test_no_street_to_fall_back_on_drops_the_research_estimates():
    blk = {"fiscal_year_1": "FY2027", "estimates": {"base": {"revenue_growth_fy1": 0.03}}}
    chk = {"research_growth_fy1": 0.03, "street_growth_fy1": 3.0, "diff": -2.97, "ratio": 3.9, "analysts": 9, "gross": True}
    out = d._street_fallback_block(blk, {"_fy1_fy2": {}}, 100.0, chk)
    assert out["estimates"] == {} and out["_street_fallback"]["available"] is False
    pay = d._guidance_estimates_payload(out, None)
    assert pay["applied"] is False and "engine's own path runs" in pay["not_applied_reason"]


# ── 2. margin / EPS carry ───────────────────────────────────────────────────

def _kioxia_forecast(block):
    return gf.build_forecast(block, scenario="base", series=[], profile_name="IDM / Foundry", sector="Semiconductor",
                             wacc=0.099, tgr=0.025, shares=KIOXIA["shares_outstanding"], net_debt=-1.07e12, spot=8327.0,
                             peer_ev_ebitda=8.9, market_growth=0.054, hist=copy.deepcopy(KIOXIA["history"]))


def test_before_the_fix_kioxia_year_1_ran_a_30_6pct_margin_and_eps_279():
    y1 = KIOXIA["guidance_forecast_year1"]
    assert y1["ebit_margin"] == pytest.approx(0.3056, abs=1e-3) and y1["eps"] == pytest.approx(279.5, abs=0.5)


def test_the_street_fallback_margin_reaches_dcf_years_1_and_2():
    blk = d._apply_scope_gate(KIOXIA["research_block"], _fwd(KIOXIA["street_consensus"], ebitda_margin=0.75),
                              KIOXIA["revenue_base"], "JPY")
    fc = _kioxia_forecast(blk)
    da = KIOXIA["history"]["da_pct_revenue"]
    assert fc["rows"][0]["ebit_margin"] == pytest.approx(0.75 - da, abs=1e-6)        # 61.6%, not the 30.6% curve point
    assert fc["rows"][1]["ebit_margin"] == pytest.approx(0.75 - da, abs=1e-6)
    mc = fc["margin_carry"]
    assert mc["carried"] and [y["year"] for y in mc["years"]] == [1, 2] and mc["reason"] is None
    # EPS follows: the model's year-1 EPS is within 25% of the street's (D&A at the history's intensity), not 279
    e1 = mc["eps"][0]
    assert e1["estimate"] == pytest.approx(3475.87, abs=0.01) and e1["model"] > 2500


def test_an_unsupported_off_basis_margin_is_still_rebased_and_says_why():
    # the research's own block: 75% EBITDA on +3% growth, no street margin, EPS that cannot be earned -- rebased
    fc = _kioxia_forecast(copy.deepcopy(KIOXIA["research_block"]))
    assert "margin_basis_rebased" in fc["deconstruction"]
    assert fc["margin_carry"]["carried"] and "only its guided change" in fc["margin_carry"]["reason"]
    h = KIOXIA["history"]
    shift = (h["ebit_margin"] + h["da_pct_revenue"]) - 0.75
    assert fc["rows"][0]["ebit_margin"] == pytest.approx(0.75 + shift - h["da_pct_revenue"], abs=1e-6)   # = the actual


def test_street_support_carries_a_margin_far_from_history():
    blk = copy.deepcopy(KIOXIA["research_block"])
    blk["_street_ebitda_margin_fy1"] = 0.74
    fc = _kioxia_forecast(blk)
    assert "margin_basis_rebased" not in fc["deconstruction"]
    assert fc["deconstruction"]["margin_support"]["street_supports"] is True
    assert fc["rows"][0]["ebit_margin"] == pytest.approx(0.75 - KIOXIA["history"]["da_pct_revenue"], abs=1e-6)


def test_an_impossible_margin_is_never_carried():
    blk = copy.deepcopy(KIOXIA["research_block"])
    for sc in blk["estimates"].values():
        sc["ebitda_margin_fy1"] = 0.99
    blk["_street_ebitda_margin_fy1"] = 0.99
    fc = _kioxia_forecast(blk)
    assert "margin_basis_rebased" in fc["deconstruction"]


def test_eps_only_estimates_set_the_margin_of_years_1_and_2_visa_shape():
    # Visa's block: growth and EPS, no margin. Year 1 used to sit on the curve; now the EPS-implied margin.
    h = {"revenue": 40.0e9, "ebit": 26.0e9, "ebit_margin": 0.65, "da": 1.0e9, "da_pct_revenue": 0.025, "capex": 1.2e9,
         "net_income": 21.0e9, "interest": 0.6e9, "shares": 1.95e9, "tax_rate": 0.18, "tax_rate_source": "history",
         "capex_alpha": 0.0, "nwc_intensity": 0.0, "buyback_median": 15e9, "roic_median": 0.4, "years": 5, "fy0": 2026,
         "non_operating_ratio": 0.0, "non_operating_ratio_used": 0.0}
    blk = copy.deepcopy(VISA["research_block"])
    blk["consensus"]["eps_fy1"] = None
    fc = gf.build_forecast(blk, scenario="base", series=[], profile_name="Payments Network", sector="Financial Services",
                           wacc=0.085, tgr=0.025, shares=1.95e9, net_debt=5e9, spot=330.0, peer_ev_ebitda=20.0,
                           market_growth=0.08, hist=h, valuation_currency="USD")
    mc = fc["margin_carry"]
    assert mc["carried"] and all(y["basis"] == "EBIT margin implied by EPS" for y in mc["years"])
    assert fc["rows"][0]["eps"] == pytest.approx(blk["estimates"]["base"]["eps_fy1"], rel=1e-6)


def test_margin_carry_record_for_banks_and_the_growth_only_channel():
    assert "bank" in d._margin_carry_record(None, {"estimates": {}}, True, None)["reason"]
    assert "growth only" in d._margin_carry_record(None, {"estimates": {}}, False, {"schedule": [0.1]})["reason"]
    assert d._margin_carry_record(None, {}, False, None) is None


# ── 3. consensus EPS sanity ─────────────────────────────────────────────────

def test_visa_consensus_eps_that_is_a_growth_rate_is_rejected():
    blk = VISA["research_block"]
    assert blk["consensus"]["eps_fy1"] == 0.12
    out = d._consensus_eps_sanity(blk, 12.5)
    assert out["consensus"]["eps_fy1"] is None and out["consensus"]["eps_fy1_rejected"] == 0.12
    assert "growth rate" in out["consensus"]["eps_fy1_note"]
    assert blk["consensus"]["eps_fy1"] == 0.12                                        # input untouched
    # the model's own EPS is enough without a trailing figure; a real sub-1 EPS on a small earner stands
    assert d._consensus_eps_sanity(blk, None)["consensus"]["eps_fy1"] is None
    small = {"consensus": {"eps_fy1": 0.45}, "estimates": {"base": {"eps_fy1": 0.5}}}
    assert d._consensus_eps_sanity(small, 0.4)["consensus"]["eps_fy1"] == 0.45
    assert d._consensus_eps_sanity(KIOXIA["research_block"], 342.0)["consensus"]["eps_fy1"] == 3515.0


def test_the_normaliser_rejects_eps_quoted_as_a_percentage_or_below_one_against_its_own_eps():
    from src.agents.industry import deep_research as dr
    base = {"estimates": {"base": {"revenue_growth_fy1": 0.11, "eps_fy1": 15.04}}, "confidence": "HIGH"}
    out = dr._normalize_guidance_estimates({**base, "consensus": {"eps_fy1": "12% growth"}})
    assert out["consensus"]["eps_fy1"] is None and "growth rate" in out["consensus"]["eps_fy1_note"]
    out = dr._normalize_guidance_estimates({**base, "consensus": {"eps_fy1": 0.12}})
    assert out["consensus"]["eps_fy1"] is None and "0.12" in out["consensus"]["eps_fy1_note"]
    out = dr._normalize_guidance_estimates({**base, "consensus": {"eps_fy1": 15.38}})
    assert out["consensus"]["eps_fy1"] == 15.38 and "eps_fy1_note" not in out["consensus"]


# ── 4. TDnet filed forecast ─────────────────────────────────────────────────

def _ix(name, ctx, val, scale="6", sign=None, nil=False):
    if nil:
        return f'<ix:nonFraction name="tse-ed-t:{name}" contextRef="{ctx}" unitRef="JPY" xsi:nil="true"/>'
    s = f' sign="{sign}"' if sign else ""
    return (f'<ix:nonFraction name="tse-ed-t:{name}" contextRef="{ctx}" unitRef="JPY" decimals="-6" scale="{scale}"'
            f'{s} format="ixt:num-dot-decimal"><span>{val}</span></ix:nonFraction>')


_C = "CurrentYearDuration_ConsolidatedMember_ForecastMember"
#: Toyota 7203.T's 2026-11-05 summary, the forecast facts as filed (IFRS element names).
_TOYOTA = "".join([
    '<ix:nonNumeric name="tse-ed-t:FiscalYearEnd" contextRef="CurrentYearInstant">2027-03-31</ix:nonNumeric>',
    '<ix:nonNumeric name="tse-ed-t:FilingDate" contextRef="CurrentAccumulatedQ2Instant">2026年11月５日</ix:nonNumeric>',
    '<ix:nonNumeric name="tse-ed-t:CorrectionOfConsolidatedFinancialForecastInThisQuarter" contextRef="' + _C + '">有</ix:nonNumeric>',
    _ix("OperatingRevenuesIFRS", "CurrentAccumulatedQ2Duration_ConsolidatedMember_ResultMember", "25,000,000"),
    _ix("OperatingRevenuesIFRS", _C, "53,500,000"),
    _ix("ChangeInOperatingRevenuesIFRS", _C, "5.6", scale="-2"),
    _ix("OperatingIncomeIFRS", _C, "3,900,000"),
    _ix("ProfitAttributableToOwnersOfParentIFRS", _C, "3,570,000"),
    _ix("ChangeInProfitAttributableToOwnersOfParentIFRS", _C, "7.2", scale="-2", sign="-"),
    _ix("BasicEarningsPerShareIFRS", _C, "299.95", scale="0"),
    _ix("DividendPerShare", "CurrentYearDuration_AnnualMember_NonConsolidatedMember_ForecastMember", "100.00", scale="0"),
    _ix("DividendPerShare", "CurrentYearDuration_ThirdQuarterMember_NonConsolidatedMember_ForecastMember", None, nil=True),
])
#: A J-GAAP filer with a range forecast (Upper / Lower), an annual tanshin (NextYearDuration) -- names as Nintendo's.
_JGAAP_RANGE = "".join([
    '<ix:nonNumeric name="tse-ed-t:FiscalYearEnd" contextRef="CurrentYearInstant">2026-03-31</ix:nonNumeric>',
    _ix("NetSales", "NextYearDuration_ConsolidatedMember_UpperMember", "2,100,000"),
    _ix("NetSales", "NextYearDuration_ConsolidatedMember_LowerMember", "1,900,000"),
    _ix("NetSales", "NextYearDuration_ConsolidatedMember_ForecastMember", None, nil=True),
    _ix("NetSales", "CurrentYearDuration_ConsolidatedMember_ResultMember", "2,314,000"),
    _ix("OperatingIncome", "NextYearDuration_ConsolidatedMember_ForecastMember", "370,000"),
    _ix("NetIncomePerShare", "NextYearDuration_ConsolidatedMember_ForecastMember", "268.90", scale="0"),
])
#: A company that withholds its forecast (Kioxia, SoftBank Group): prose only.
_WITHHELD = ('<ix:nonNumeric name="tse-ed-t:PreambleToForecasts" contextRef="' + _C + '">業績予想は開示しておりません</ix:nonNumeric>'
             + _ix("DividendPerShare", "CurrentYearDuration_AnnualMember_NonConsolidatedMember_ForecastMember", None, nil=True))


def _zip(doc: str) -> bytes:
    b = io.BytesIO()
    with zipfile.ZipFile(b, "w") as z:
        z.writestr("XBRLData/Summary/tse-scedifsy-72030-20261105372030-ixbrl.htm", doc)
        z.writestr("XBRLData/Attachment/qualitative.htm", "<html/>")
    return b.getvalue()


def test_ifrs_summary_forecast_is_parsed_with_scale_sign_and_nil():
    fc = tf.parse_summary_ixbrl(_TOYOTA)
    assert fc["revenue"]["mid"] == 53.5e12 and fc["operating_income"]["mid"] == 3.9e12 and fc["net_income"]["mid"] == 3.57e12
    assert fc["eps"]["mid"] == 299.95 and fc["dps"]["mid"] == 100.0
    assert fc["change_pct"] == {"revenue": pytest.approx(0.056), "net_income": pytest.approx(-0.072)}
    assert fc["fy_end"] == "2027-03-31" and fc["filing_date"] == "2026-11-05" and fc["revised"] is True
    assert fc["elements"]["revenue"] == "OperatingRevenues" and fc["consolidated"] is True


def test_jgaap_range_forecast_in_an_annual_tanshin_is_next_year():
    fc = tf.parse_summary_ixbrl(_JGAAP_RANGE)
    assert fc["period"] == "next" and fc["fy_end"] == "2027-03-31"
    assert fc["revenue"] == {"low": 1.9e12, "mid": 2.0e12, "high": 2.1e12}
    assert fc["operating_income"]["mid"] == 3.7e11 and fc["eps"]["mid"] == 268.9 and fc["elements"]["eps"] == "NetIncomePerShare"


def test_a_withheld_forecast_is_none_and_a_zip_is_read():
    assert tf.parse_summary_ixbrl(_WITHHELD) is None
    assert tf.parse_tdnet_zip(_zip(_TOYOTA))["revenue"]["mid"] == 53.5e12
    assert tf.parse_tdnet_zip(b"not a zip") is None


def _toyota_fc():
    fc = tf.parse_summary_ixbrl(_TOYOTA)
    return tf._finish(fc, {"xbrl_url": "https://www.release.tdnet.info/inbs/x.zip", "date": "2026-11-05", "basis": "IFRS"})


def test_the_filed_forecast_replaces_web_guidance_and_anchors_the_scenarios():
    web = {"fiscal_year_1": "FY2027", "fiscal_year_2": "FY2028", "confidence": "MEDIUM",
           "guidance": {"source": "Nikkei, 2026-11-06", "status": "reaffirmed", "revenue_growth": {"mid": 0.04}},
           "consensus": {"eps_fy1": 320.0},
           "estimates": {"bear": {"revenue_growth_fy1": 0.02, "revenue_growth_fy2": 0.03, "eps_fy1": 270.0, "eps_fy2": 290.0,
                                  "ebitda_margin_fy1": 0.11, "ebitda_margin_fy2": 0.115},
                         "base": {"revenue_growth_fy1": 0.04, "revenue_growth_fy2": 0.04, "eps_fy1": 300.0, "eps_fy2": 320.0,
                                  "ebitda_margin_fy1": 0.12, "ebitda_margin_fy2": 0.125},
                         "bull": {"revenue_growth_fy1": 0.06, "revenue_growth_fy2": 0.05, "eps_fy1": 330.0, "eps_fy2": 350.0,
                                  "ebitda_margin_fy1": 0.13, "ebitda_margin_fy2": 0.135}}}
    out, note = tf.apply_to_block(web, _toyota_fc(), revenue_fy0=50.685e12, fy0_year=2026, da_pct=0.047)
    g = out["guidance"]
    assert g["status"] == "filed" and g["source"] == "決算短信 forecast (TDnet), 2026-11-05" and out["confidence"] == "HIGH"
    assert g["revenue_growth"]["mid"] == pytest.approx(53.5 / 50.685 - 1) and g["dps"]["mid"] == 100.0
    assert g["eps"]["eps_basis"].startswith("reported") and out["_eps_filed"] is True
    e = out["estimates"]
    g_f = 53.5 / 50.685 - 1
    assert e["base"]["revenue_growth_fy1"] == pytest.approx(g_f, abs=1e-6)
    assert e["bear"]["revenue_growth_fy1"] == pytest.approx(g_f - 0.02, abs=1e-6)      # the model's offset kept
    assert e["base"]["eps_fy1"] == pytest.approx(299.95) and e["bull"]["eps_fy1"] == pytest.approx(299.95 * 1.1, rel=1e-6)
    assert e["base"]["ebitda_margin_fy1"] == pytest.approx(3.9 / 53.5 + 0.047, abs=1e-6)
    assert e["base"]["ebitda_margin_fy2"] == pytest.approx(0.125 + (3.9 / 53.5 + 0.047 - 0.12), abs=1e-6)
    assert e["base"]["revenue_growth_fy2"] == 0.04                                     # FY+2 stays the model's
    assert out["filed_forecast"]["replaced_guidance_source"] == "Nikkei, 2026-11-06" and note is None
    assert out["citations"][0] == g["source"] and web["guidance"]["status"] == "reaffirmed"   # input untouched


def test_a_basis_gap_takes_the_filings_own_change_and_stale_years_are_refused():
    out, note = tf.apply_to_block({}, _toyota_fc(), revenue_fy0=45.0e12, fy0_year=2026, da_pct=0.047)
    assert out["estimates"]["base"]["revenue_growth_fy1"] == pytest.approx(0.056) and "another revenue basis" in note
    blk = {"guidance": {"status": "new"}}
    same, why = tf.apply_to_block(blk, _toyota_fc(), revenue_fy0=50e12, fy0_year=2027)
    assert same is blk and "already reported" in why


def test_the_engine_hook_applies_the_forecast_and_flags_it(monkeypatch):
    monkeypatch.setattr(tf, "latest_forecast", lambda t, ref=None, **k: _toyota_fc())
    monkeypatch.setattr(tf, "enabled", lambda: True)
    flags: list = []
    out = d._apply_tdnet_forecast({}, "7203.T", {"data": {}}, {"period": "2026-03-31", "revenue": 50.685e12}, [],
                                  50.685e12, "JPY", flags)
    assert out["guidance"]["status"] == "filed" and any(f.startswith("Company forecast from the filing") for f in flags)
    assert d._apply_tdnet_forecast({}, "AAPL", {"data": {}}, {}, [], 1.0, "USD", flags) == {}
    flags.clear()
    assert d._apply_tdnet_forecast({"x": 1}, "7203.T", {"data": {}}, {"period": "2026-03-31"}, [], 1.0, "USD", flags) == {"x": 1}
    assert "not applied" in flags[0]


def test_latest_forecast_fetches_stores_and_reads_back(monkeypatch, tmp_path):
    monkeypatch.setenv("RUN_ARCHIVE_PATH", str(tmp_path / "ra.db"))
    monkeypatch.delenv("DATABASE_URL", raising=False)
    monkeypatch.setenv("TDNET_FORECAST", "on")
    monkeypatch.setattr(tf, "_ready_key", None)
    tf._MEM.clear()
    calls = []
    row = {"xbrl_url": "https://www.release.tdnet.info/inbs/t.zip", "date": "2026-11-05", "basis": "IFRS", "title": "x"}
    fc = tf.latest_forecast("7203.T", fetch_bytes=lambda u: calls.append(u) or _zip(_TOYOTA),
                            tanshin_lookup=lambda t: row, use_memory=False)
    assert fc["source"] == "決算短信 forecast (TDnet), 2026-11-05" and fc["url"] == row["xbrl_url"] and len(calls) == 1
    # the same filing again: read from the table, no download
    again = tf.latest_forecast("7203.T", fetch_bytes=lambda u: calls.append(u), tanshin_lookup=lambda t: row, use_memory=False)
    assert again["revenue"]["mid"] == 53.5e12 and len(calls) == 1
    # TDnet no longer lists it (a month later): the stored forecast for a year not yet ended
    monkeypatch.setattr(tf, "date", type("D", (), {"today": staticmethod(lambda: __import__("datetime").date(2026, 12, 20))}))
    later = tf.latest_forecast("7203.T", fetch_bytes=lambda u: None, tanshin_lookup=lambda t: None, use_memory=False)
    assert later and later["fy_end"] == "2027-03-31"


def test_kill_switch_non_jp_and_timeout(monkeypatch, tmp_path):
    monkeypatch.setenv("RUN_ARCHIVE_PATH", str(tmp_path / "ra.db"))
    monkeypatch.delenv("DATABASE_URL", raising=False)
    monkeypatch.setattr(tf, "_ready_key", None)
    tf._MEM.clear()
    boom = lambda *a, **k: (_ for _ in ()).throw(AssertionError("network"))   # noqa: E731
    monkeypatch.setenv("TDNET_FORECAST", "off")
    assert tf.latest_forecast("7203.T", fetch_bytes=boom, tanshin_lookup=boom) is None
    monkeypatch.setenv("TDNET_FORECAST", "on")
    assert tf.latest_forecast("AAPL", fetch_bytes=boom, tanshin_lookup=boom) is None
    import time as _t
    slow = lambda t: (_t.sleep(3), None)[1]                                    # noqa: E731
    t0 = _t.monotonic()
    assert tf.latest_forecast("6758.T", tanshin_lookup=slow, timeout_s=1.0, use_memory=False) is None
    assert _t.monotonic() - t0 < 2.5


def test_golden_replay_and_the_suite_pin_the_forecast_off():
    from src.memory.golden_capture import PINNED_ENV
    assert PINNED_ENV["TDNET_FORECAST"] == "off"


def test_a_filed_eps_gap_is_not_a_share_count_failure():
    h = copy.deepcopy(KIOXIA["history"])
    blk = {"fiscal_year_1": "FY2027", "confidence": "HIGH", "_eps_filed": True,
           "estimates": {"base": {"revenue_growth_fy1": 0.05, "ebitda_margin_fy1": 0.50, "eps_fy1": 900.0}}}
    fc = gf.build_forecast(blk, scenario="base", series=[], profile_name="IDM / Foundry", sector="Semiconductor",
                           wacc=0.099, tgr=0.025, shares=KIOXIA["shares_outstanding"], net_debt=0.0, spot=8000.0,
                           peer_ev_ebitda=8.9, market_growth=0.05, hist=h)
    inv3 = next(i for i in fc["invariants"] if i["id"] == 3)
    assert inv3["ok"] is None and inv3["detail"].startswith("n/a: the EPS is the company's filed forecast")


# ── 5. surfaces: PDF and Excel ──────────────────────────────────────────────

def _payload_kioxia():
    blk = d._apply_scope_gate(KIOXIA["research_block"], _fwd(KIOXIA["street_consensus"], ebitda_margin=0.75),
                              KIOXIA["revenue_base"], "JPY")
    fc = _kioxia_forecast(blk)
    return d._guidance_estimates_payload(blk, {"schedule": fc["growth_schedule"], "explicit_years": 2, "fade_years": 4,
                                               "source": "guidance forecast"}, margin_carry=fc["margin_carry"])


def _payload_toyota_and_visa():
    out, _ = tf.apply_to_block({}, _toyota_fc(), revenue_fy0=50.685e12, fy0_year=2026, da_pct=0.047)
    toy = d._guidance_estimates_payload(out, {"schedule": [0.055], "explicit_years": 1, "fade_years": 4})
    visa = d._guidance_estimates_payload(d._consensus_eps_sanity(VISA["research_block"], 12.5),
                                         {"schedule": [0.113, 0.11], "explicit_years": 2, "fade_years": 4})
    return toy, visa


def _pdf_text(payload):
    from reportlab.lib.styles import ParagraphStyle, getSampleStyleSheet
    from src.utils import pdf_report as pr
    styles = getSampleStyleSheet()
    styles.add(ParagraphStyle(name="RptSubsection", parent=styles["Heading3"]))
    out = pr._guidance_estimates_block_pdf({"guidance_estimates": payload}, styles, 400.0)
    table = [o for o in out if o.__class__.__name__ == "Table"][0]
    cells = " | ".join(getattr(c, "text", str(c)) for row in table._cellvalues for c in row)
    return " ".join(getattr(o, "text", "") for o in out), cells


def test_the_pdf_shows_the_gate_reason_the_filed_source_and_the_eps_note():
    t, cells = _pdf_text(_payload_kioxia())
    assert "Research estimates NOT applied" in t and "gross disagreement" in t and "not applied: revenue growth" in t
    assert "Margin and EPS in DCF years 1-2" in t and "+326.8%" in cells                 # the street growth that ran
    toy, visa = _payload_toyota_and_visa()
    t, _ = _pdf_text(toy)
    assert "Company forecast (filed)" in t and "TDnet" in t and "revenue ¥53,500.0bn" in t
    t, cells = _pdf_text(visa)
    assert "Consensus EPS shown as —" in t and "0.12" not in cells.split("EPS FY2027")[1].split("|")[2]


def _ws(payload):
    import openpyxl
    from src.utils import valuation_workbook as vw
    book = vw._Book.__new__(vw._Book)
    book.wb, book.tabs, book.dr = openpyxl.Workbook(), [], {"guidance_estimates": payload}
    book.guidance_tab()
    ws = book.wb["Guidance"]
    return [str(c.value) for row in ws.iter_rows() for c in row if c.value is not None]


def test_the_workbook_shows_the_gate_reason_the_filed_source_and_the_eps_note():
    vals = _ws(_payload_kioxia())
    assert any("NOT APPLIED (scope gate)" in v for v in vals) and any("gross disagreement" in v for v in vals)
    assert any(v.startswith("Street consensus the DCF ran on") for v in vals)
    assert any(v.startswith("Margin and EPS carried") for v in vals)
    toy, visa = _payload_toyota_and_visa()
    assert any(v.startswith("Source: 決算短信 forecast (TDnet), 2026-11-05") for v in _ws(toy))
    vv = _ws(visa)
    i = vv.index("EPS")                                    # the consensus EPS row: "—", then the reason
    assert vv[i + 1] == "—" and "growth rate" in vv[i + 2]
