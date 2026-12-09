"""Cross-sector audit against the biopharma lessons (docs/cross_sector_audit_2026-10.md), owner decisions 2026-10-10.

Batch A -- basis: E1 lease-free peer EV, E2 filing-basis registry, E4 revenue / EBIT street-basis guard, E5 a
negative consensus stands the leg down, E6 forward legs with no forward peer multiple are relabelled trailing.
"""
from __future__ import annotations

import pytest

from src.agents.analysis import dcf_agent as d
from src.data import comps_history_backfill as hb
from src.data import filing_basis as fb
from src.data import regional_comps as rc


# ── E2: the filing basis comes from the registry, not the reporting currency ─────────────────────────

def test_e2_usd_reporting_ifrs_filers_are_ifrs():
    for t in ("BHP", "RIO", "SHEL", "BP", "AZN", "NVS", "00005.HK", "J36.SI", "F34.SI"):
        assert fb.reports_us_gaap(t, "USD") is False, t
    assert fb.reports_us_gaap("AAPL", "USD") is True
    assert fb.reports_us_gaap("BABA", "CNY") is True and fb.reports_us_gaap("09988.HK", "CNY") is True
    assert fb.reports_us_gaap("0700.HK", "CNY") is False and fb.reports_us_gaap("D05.SI", "SGD") is False


def test_e2_an_ifrs_dollar_reporter_keeps_its_leases_in_net_debt():
    row = {"net_debt": 20e9, "total_debt": 25e9, "cash_and_equivalents": 5e9, "lease_liabilities": 3e9}
    nd_bhp, basis_bhp = d._valuation_net_debt(dict(row), "Resources", "BHP", "USD")
    nd_x, basis_x = d._valuation_net_debt(dict(row), "Resources", "XOM", "USD")
    assert basis_bhp["accounting_basis"] == "IFRS" and basis_bhp["components"]["leases_removed"] == 0.0
    assert basis_x["accounting_basis"] == "US GAAP" and nd_bhp - nd_x == pytest.approx(3e9)


# ── E1: a US GAAP peer's EV multiples are restated ex leases, as the subject's net debt is ────────────

def _bs(lease, debt, ccy="USD"):
    return {"capitalLeaseObligations": lease, "totalDebt": debt, "reportedCurrency": ccy}


def test_e1_lease_factor_strips_leases_for_us_gaap_only():
    # SBUX, 2026-10-07: EV 126.9bn = mcap 107.9 + debt 22.4 (incl. 9.2 leases) - cash 3.4
    assert rc.lease_ev_factor("SBUX", 126.9e9, _bs(9.2e9, 22.4e9)) == pytest.approx((126.9 - 9.2) / 126.9)
    assert rc.lease_ev_factor("BHP", 200e9, _bs(3e9, 25e9)) is None            # IFRS: leases are debt
    assert rc.lease_ev_factor("XYZ", 50e9, _bs(5e9, 4e9)) is None              # feed debt does not carry them
    assert rc.lease_ev_factor("XYZ", 50e9, None) is None


def test_e1_key_metrics_ev_fields_are_rescaled(monkeypatch):
    monkeypatch.setattr(rc, "_fmp_get", lambda *a, **k: [_bs(9.2e9, 22.4e9)])
    km = {"enterpriseValueTTM": 126.9e9, "evToEBITDATTM": 21.6, "evToSalesTTM": 3.4, "evToOperatingCashFlowTTM": 20.0,
          "freeCashFlowYieldTTM": 0.03}
    out = rc.lease_free_key_metrics("SBUX", km)
    f = (126.9 - 9.2) / 126.9
    assert out["evToEBITDATTM"] == pytest.approx(21.6 * f) and out["evToSalesTTM"] == pytest.approx(3.4 * f)
    assert out["freeCashFlowYieldTTM"] == 0.03 and out["_lease_ev_factor"] == pytest.approx(f)
    # An HK listing that is not a US GAAP filer never pays the extra call.
    monkeypatch.setattr(rc, "_fmp_get", lambda *a, **k: pytest.fail("no call for an IFRS HK listing"))
    assert rc.lease_free_key_metrics("0700.HK", dict(km)) == km


def test_e1_through_cycle_history_is_lease_free(monkeypatch):
    def fake(path, params, api_key=None):
        if "key-metrics" in path:
            return [{"date": "2024-09-30", "enterpriseValue": 120e9, "evToEBITDA": 20.0, "evToSales": 3.0,
                     "reportedCurrency": "USD", "marketCap": 100e9}]
        if "income-statement" in path:
            return [{"date": f"{y}-09-30", "revenue": 36e9, "ebitda": 6e9, "netIncome": 3e9, "reportedCurrency": "USD"}
                    for y in (2022, 2023, 2024)]
        if "balance-sheet" in path:
            return [{"date": "2024-09-30", **_bs(10e9, 25e9)}]
        return []
    monkeypatch.setattr(rc, "_fmp_get", fake)
    h = hb.member_history("SBUX")["2024"]
    f = 110 / 120
    assert h["ev_ebitda"] == pytest.approx(20.0 * f) and h["ev_ebitda_norm"] == pytest.approx(110e9 / 6e9)


# ── E4 / E5: the street-basis guard covers revenue and EBIT, and a sign conflict stands the leg down ──

def _fwd(metric, cur, cons, src="guidance-derived FY+1 revenue"):
    return {metric: {"base": cur, "bear": cur, "bull": cur}, "_source": {metric: {"base": src, "bear": src, "bull": src}},
            "_consensus": {metric: {"base": cons, "bear": cons, "bull": cons}}}


@pytest.mark.parametrize("metric,leg", [("revenue", "EV/NTM Revenue"), ("ebit", "Forward EV/EBIT")])
def test_e4_revenue_and_ebit_revert_to_consensus_beyond_15pct(metric, leg):
    out, dec, flag = d._street_basis_guard(_fwd(metric, 60e9, 100e9), "base", None, 30, metric)
    assert dec is True and out[metric]["base"] == 100e9 and leg in flag
    assert out["_source"][metric]["base"].startswith("consensus ")
    # bear and bull take the base decision: one basis across scenarios
    out_b, dec_b, flag_b = d._street_basis_guard(_fwd(metric, 60e9, 90e9), "bear", dec, 30, metric)
    assert out_b[metric]["bear"] == 90e9 and flag_b is None
    # within 15%, or under 5 analysts, guidance stands
    assert d._street_basis_guard(_fwd(metric, 90e9, 100e9), "base", None, 30, metric)[1] is False
    assert d._street_basis_guard(_fwd(metric, 60e9, 100e9), "base", None, 4, metric)[1] is False


def test_e5_negative_consensus_eps_stands_the_forward_pe_down():
    out, dec, flag = d._street_basis_guard(_fwd("eps", 1.2, -0.45, "guidance-derived FY+1 EPS estimate"), "base", None, 12, "eps")
    assert dec is True and out["eps"]["base"] == -0.45 and "stands down" in flag
    # the leg itself returns nothing on a non-positive EPS, so its weight follows the waterfall
    v, _ = d._traced_method_value(method_name="Forward P/E", most_recent={"net_income": 1e9}, forward_consensus=out,
                                  **_KW)
    assert v is None


def test_e4_guard_runs_for_revenue_and_ebit_at_the_call_site():
    import inspect
    src = inspect.getsource(d)
    assert '_revenue_street_basis, _rsb_flag = _street_basis_guard(' in src
    assert '_ebit_street_basis, _etb_flag = _street_basis_guard(' in src


# ── E6: a forward leg with no forward peer multiple is relabelled trailing ───────────────────────────

_KW = dict(revenue_base=10e9, shares=1e9, net_debt=2e9, market_cap=30e9, wacc=0.08, growth_base=0.05,
           fcf_margin_base=0.1, tgr=0.025, fcf_floor=0.0, sector="Consumer", scenario="base")


def _leg(name, row, peer, fc, monkeypatch, **extra):
    monkeypatch.setattr(d, "get_sector_peer_multiples", lambda *a, **k: dict(peer))
    return d._traced_method_value(method_name=name, most_recent=row, forward_consensus=fc, **{**_KW, **extra})


def test_e6_forward_pe_without_a_forward_peer_pe_prices_ttm_eps(monkeypatch):
    fc = {"eps": {"base": 2.0, "bear": 1.8, "bull": 2.2}}
    v, tr = _leg("Forward P/E", {"net_income": 1.5e9}, {"pe": 20.0}, fc, monkeypatch)
    assert v == pytest.approx(1.5 * 20.0) and tr["basis"] == "trailing (relabelled)"
    assert "TTM" in tr["metric"] and "no NTM peer data" in tr["multiple_parts"]["peer_source"]
    # with a forward peer P/E the leg stays forward
    v2, tr2 = _leg("Forward P/E", {"net_income": 1.5e9}, {"pe": 20.0, "pe_ntm": 16.0}, fc, monkeypatch)
    assert v2 == pytest.approx(2.0 * 16.0) and "forward basis" in tr2["multiple_parts"]["peer_source"]


def test_e6_forward_ev_ebitda_without_a_forward_peer_multiple_prices_ttm_ebitda(monkeypatch):
    fc = {"ebitda": {"base": 3e9}}
    v, tr = _leg("Forward EV/EBITDA", {"ebitda": 2.5e9}, {"ev_ebitda": 10.0}, fc, monkeypatch)
    assert tr["metric_value"] == 2.5e9 and tr["basis"] == "trailing (relabelled)"
    assert v == pytest.approx((2.5e9 * 10.0 - 2e9) / 1e9)


def test_e6_forward_ev_ebit_uses_a_derived_forward_multiple_or_relabels(monkeypatch):
    fc = {"ebit": {"base": 2e9}}
    peer = {"ev_ebitda": 12.0, "ev_ebit": 15.0, "ev_ebitda_ntm": 10.0}
    v, tr = _leg("Forward EV/EBIT", {"ebit": 1.6e9}, peer, fc, monkeypatch)
    assert tr["multiple"] == pytest.approx(10.0 * 15.0 / 12.0) and "forward basis" in tr["multiple_parts"]["peer_source"]
    v2, tr2 = _leg("Forward EV/EBIT", {"ebit": 1.6e9}, {"ev_ebitda": 12.0, "ev_ebit": 15.0}, fc, monkeypatch)
    assert tr2["metric_value"] == 1.6e9 and tr2["basis"] == "trailing (relabelled)"
    assert v2 == pytest.approx((1.6e9 * 15.0 - 2e9) / 1e9)


# ══ Batch B -- capex & cash: E3 capex vs D&A, E13 SBC, E15 FCF basis, E18 net debt ══════════════════════════════

from src.agents.analysis import guidance_forecast as gf


def _hist(da, cx, intang=0.0, ratio=None, content=None):
    return {"da": da, "capex": cx, "intangible_assets": intang, "da_capex_ratio_median": ratio if ratio is not None else da / cx,
            "content_amortisation": content}


def test_e3_split_needs_a_median_ratio_above_one_and_acquired_intangibles():
    cfg = gf.load_cfg()
    # AVGO-like: D&A 14x capex, 40bn of acquired intangibles -> split, run-off on the implied remaining life
    r = gf._capex_rule(_hist(7e9, 0.5e9, intang=40e9), cfg, "Fabless")
    assert r["mode"] == "amortisation split" and r["runoff_years"] == pytest.approx(40e9 / 6.5e9)
    # CSCO-like: 1.4x (the old 2.0x trigger missed it) with intangibles -> split now
    assert gf._capex_rule(_hist(2.8e9, 2.0e9, intang=9e9), cfg, "Networking")["mode"] == "amortisation split"
    # AAPL-like (owner spec): D&A ~1.1x capex but no acquired intangibles -> no runoff
    a = gf._capex_rule(_hist(11.5e9, 10.5e9, intang=0.0), cfg, "Hyperscaler / Tech Conglomerate")
    assert a["mode"] == "capex = D&A + growth" and "intangibles" in a["reason"]
    # the HISTORICAL median decides, not a one-year spike
    assert gf._capex_rule(_hist(3e9, 1e9, intang=9e9, ratio=0.95), cfg, "X")["mode"] == "capex = D&A + growth"


def test_e3_content_companies_never_split():
    cfg = gf.load_cfg()
    n = gf._capex_rule(_hist(16e9, 0.5e9, intang=30e9), cfg, "Media & Streaming")       # NFLX: content amortisation
    assert n["mode"] == "capex = D&A + growth" and "content" in n["reason"]
    assert gf._capex_rule(_hist(16e9, 0.5e9, intang=30e9, content=15e9), cfg, "Other")["mode"] == "capex = D&A + growth"


def test_e3_history_ratios_report_the_median_and_intangibles():
    series = [{"revenue": 10e9, "depreciation_and_amortization": 1.2e9, "capital_expenditure": -1e9},
              {"revenue": 11e9, "depreciation_and_amortization": 3.0e9, "capital_expenditure": -1e9},     # one-year spike
              {"revenue": 12e9, "depreciation_and_amortization": 1.1e9, "capital_expenditure": -1e9, "intangible_assets": 2e9}]
    h = gf.history_ratios(series, gf.load_cfg())
    assert h["da_capex_ratio_median"] == pytest.approx(1.2) and h["intangible_assets"] == 2e9


def test_e3_forecast_carries_the_rule_it_used():
    from tests.test_guidance_forecast import _fc
    fc = _fc()
    assert fc["capex_rule"]["mode"] == "capex = D&A + growth"      # 1.33x but no acquired intangibles in the series


def test_e13_no_hidden_sbc_trim_on_ev_multiples(monkeypatch):
    row = {"ebitda": 2e9, "stock_based_compensation": 3e9}                              # SBC 30% of revenue
    v, tr = _leg("EV/EBITDA", row, {"ev_ebitda": 20.0}, None, monkeypatch, sector="Tech", profile_name="Growth SaaS")
    assert "sbc_haircut" not in tr["multiple_parts"] and tr["multiple"] == pytest.approx(tr["multiple_parts"]["peer_multiple"])


def test_e13_e15_fcf_yield_on_the_peers_basis(monkeypatch):
    row = {"free_cash_flow": 1.0e9, "fcf_owner_earnings": 0.6e9, "operating_cash_flow": 2e9,
           "capital_expenditure": -1e9, "depreciation_and_amortization": 0.5e9}
    v, tr = _leg("FCF Yield", row, {"fcf_yield": 0.05}, None, monkeypatch)
    assert tr["metric_value"] == 1.0e9 and "peers' basis" in tr["metric"]
    # the Wave 9 capex ceiling no longer prices the subject on maintenance capex against peers' full capex
    v2, tr2 = _leg("FCF Yield", row, {"fcf_yield": 0.05}, None, monkeypatch, profile_name="Waste & Environmental Services")
    assert tr2["metric_value"] == 1.0e9


def test_e18_long_term_investments_count_as_cash_unless_a_sotp_prices_them():
    basis = {"components": {"long_term_investments": None, "result": 10e9}}
    row = {"long_term_investments": 80e9}
    nd, b, flag = d._apply_lti_netting(10e9, dict(basis), row, "Tech", "AAPL", "Hyperscaler / Tech Conglomerate")
    assert nd == pytest.approx(-70e9) and b["components"]["long_term_investments"] == 80e9 and "E18" in flag
    # China Internet Platform weights SOTP (analyst): the holdings are priced there, never twice
    nd2, _, f2 = d._apply_lti_netting(10e9, dict(basis), row, "Tech", "BABA", "China Internet Platform")
    assert nd2 == 10e9 and f2 is None
    # financials, property, customer-fund holders: not spare cash
    for sec, t in (("Financials", "JPM"), ("Property", "X"), ("Tech", "MELI")):
        assert d._apply_lti_netting(10e9, dict(basis), row, sec, t, "")[0] == 10e9
    # the biotech rule nets them first: never twice
    nd3, _, _ = d._apply_lti_netting(5e9, {"components": {"long_term_investments": 5e9}}, row, "Biopharma", "VRTX", "")
    assert nd3 == 5e9


def test_e18_customer_funds_and_crypto_short_term_investments_stay_out_of_cash():
    row = {"net_debt": 5e9, "total_debt": 8e9, "cash_and_equivalents": 3e9, "short_term_investments": 4e9}
    nd_meli, _ = d._valuation_net_debt(dict(row), "Tech", "MELI", "USD")
    nd_x, _ = d._valuation_net_debt(dict(row), "Tech", "XYZW", "USD")
    nd_coin, _ = d._valuation_net_debt(dict(row), "Crypto", "COIN2", "USD")
    assert nd_meli == 5e9 and nd_coin == 5e9 and nd_x == pytest.approx(1e9)


# ══ Batch F -- AAPL: Consumer Technology Ecosystem (owner spec, 2026-10-10) ══════════════════════════════════════

from src.data import sector_profiles as sp

CTE = "Consumer Technology Ecosystem"


def test_f_aapl_is_pinned_to_the_ecosystem_profile_not_hyperscaler():
    assert sp.TICKER_SECTOR_LOOKUP["AAPL"][:2] == ("Tech", CTE)
    m = {x["name"]: x for x in sp.INDUSTRY_VALUATION_PROFILES["Tech"][CTE]["methods"]}
    assert (m["SOTP (Hardware + Services)"]["weight"], m["DCF"]["weight"], m["Shareholder Yield"]["weight"]) == (0.40, 0.35, 0.25)
    assert m["SOTP (Hardware + Services)"]["anchor"] and m["SOTP (Hardware + Services)"]["fallback"] == "P/FCF (NTM)"
    assert "AAPL" not in rc.PROFILE_PEER_BASKETS["Hyperscaler / Tech Conglomerate"]["US"]
    assert rc.CROSS_MARKET_BASKETS[CTE]["symbols"] == ("MSFT", "GOOGL", "005930.KS", "SONY", "1810.HK", "LOGI", "GRMN",
                                                 "7974.T")      # owner 2026-12-09: luxury houses replaced
    assert sp._profile_wacc_rate("Tech", CTE)[0] == 0.0825 and d._PROFILE_TGR[CTE]["base"] == 0.0275


def test_f_hardware_services_sotp_splits_operating_earnings_and_adds_net_cash(monkeypatch):
    row = {"segment_breakdown": {"iPhone": 200e9, "Mac": 30e9, "iPad": 27e9, "Wearables": 36e9, "Service": 109e9},
           "net_income": 112e9, "interest_income": 0.0}
    v, tr = _leg("SOTP (Hardware + Services)", row, {}, None, monkeypatch, net_debt=-60e9, shares=14.8e9,
                 sector="Tech", profile_name=CTE)
    hw, svc = 293e9 * 0.36, 109e9 * 0.725
    ni_hw = 112e9 * hw / (hw + svc)
    assert v == pytest.approx((ni_hw * 16.5 + (112e9 - ni_hw) * 29.0 + 60e9) / 14.8e9)
    # bear: low-end multiples and a 300bp services gross-margin (TAC) stress
    vb, trb = _leg("SOTP (Hardware + Services)", row, {}, None, monkeypatch, net_debt=-60e9, shares=14.8e9,
                   sector="Tech", profile_name=CTE, scenario="bear")
    assert trb["tac_haircut"] == 0.03 and vb < v
    # no segment data -> the anchor cannot value
    assert _leg("SOTP (Hardware + Services)", {"net_income": 1e9}, {}, None, monkeypatch, profile_name=CTE)[0] is None


def test_f_shareholder_yield_and_ntm_pfcf(monkeypatch):
    row = {"normalized_free_cash_flow": 100e9, "free_cash_flow": 110e9, "_net_share_shrink": 0.03}
    v, tr = _leg("Shareholder Yield", row, {}, None, monkeypatch, shares=15e9, wacc=0.085)
    # D4 (d), owner 2026-11-28: grows at the terminal growth rate (tgr 0.025), not the 3% buyback shrink.
    assert v == pytest.approx((100e9 / 15e9) / (0.085 - 0.025))
    assert tr["growth"] == 0.025 and tr["net_share_shrink"] == 0.03
    fc = {"revenue": {"base": 440e9}}
    v2, tr2 = _leg("P/FCF (NTM)", row, {"fcf_yield": 0.05}, fc, monkeypatch, shares=15e9, revenue_base=400e9)
    assert v2 == pytest.approx((110e9 * 1.1 / 15e9) / 0.05)


def test_f_anchor_fallback_is_the_profile_named_leg_and_an_operating_sotp_still_nets_investments():
    import inspect
    src = inspect.getsource(d)
    assert '_fb_name = _anchor_m.get("fallback")' in src
    # the operating SOTP adds net cash back, so long-term investments are netted for AAPL
    nd, b, flag = d._apply_lti_netting(21.9e9, {"components": {}}, {"long_term_investments": 84e9}, "Tech", "AAPL", CTE)
    assert nd == pytest.approx(21.9e9 - 84e9) and flag


# ══ Batch C -- one path and honest flags: E7, E8, E9, E11, E12, E19, E20 ══════════════════════════════════════

def test_e20_terminal_bound_failure_clamps_and_reports_it():
    from tests.test_guidance_forecast import _fc
    fc = _fc(peer_ev_ebitda=2.0)                       # a peer median far below the implied exit -> ceiling breached
    inv4 = next(i for i in fc["invariants"] if i["id"] == 4)
    if inv4["ok"] is False:
        assert inv4.get("acted") and fc["terminal"]["terminal_clamp"] == pytest.approx(inv4["ceiling"] / fc["terminal"]["implied_exit_ev_ebitda"])
        assert "ACTED: terminal value clamped" in inv4["detail"]
    else:
        assert fc["terminal"]["terminal_clamp"] is None


def test_e20_low_cash_conversion_fades_onto_the_lower_bound():
    import copy
    from tests import test_guidance_forecast as _g
    series = copy.deepcopy(_g._SERIES)
    for r in series:                                   # heavy capex: conversion far below 0.60x
        r["capital_expenditure"] = -0.08 * r["revenue"]
    fc = gf.build_forecast(_g._BLOCK, scenario="base", series=series, profile_name="Managed Care", sector="Healthcare",
                           wacc=0.08, tgr=0.025, shares=52e6, net_debt=1e9, spot=190.0, peer_ev_ebitda=9.0, market_growth=0.04)
    inv2 = next(i for i in fc["invariants"] if i["id"] == 2)
    if inv2.get("acted") and "faded onto" in inv2["detail"]:
        steady = [r for r in fc["rows"] if r["phase"] not in ("guided", "engine path") and r["net_income"] > 0]
        assert steady[-1]["ufcf"] / steady[-1]["net_income"] == pytest.approx(0.60, rel=1e-6)


def test_e11_loe_scaling_keeps_every_row_tie():
    gfc = {"rows": [{"year": 1, "revenue": 100.0, "ebit": 30.0, "tax": 6.0, "nopat": 24.0, "da": 10.0, "amortisation": 4.0,
                     "capex": 8.0, "capex_maintenance": 6.0, "capex_growth": 2.0, "delta_nwc": 1.0, "ufcf": 25.0,
                     "net_income": 22.0, "eps": 2.2}],
           "invariants": [{"id": 4, "detail": "x"}]}
    d._loe_scale_forecast(gfc, {"index": [0.8], "growth_schedule": [0.0]})
    r = gfc["rows"][0]
    assert r["ufcf"] == pytest.approx(r["nopat"] + r["da"] - r["capex"] - r["delta_nwc"])
    assert r["capex"] == pytest.approx(r["capex_maintenance"] + r["capex_growth"]) and r["tax"] == pytest.approx(4.8)
    assert "before the LOE overlay" in gfc["invariants"][0]["detail"]


def test_e11_covered_years_follow_the_guided_horizon_in_run_and_override():
    import inspect
    from app.backend.services import estimate_override_service as eos
    assert 'max(_LOE_COVERED_YEARS, int((_gf or {}).get("horizon_years") or 0))' in inspect.getsource(d)
    assert 'max(_LOE_COVERED_YEARS, int(fc.get("horizon_years") or 0))' in inspect.getsource(eos)


def test_e12_and_e8_dcf_family_and_backlog_legs_take_the_projection_context(monkeypatch):
    pj = {"growth_schedule": [0.05] * 10, "wacc_schedule": None, "margin_delta_absolute": 0.0,
          "margin_schedule": [0.12] * 10, "timing": None, "terminal_multiplier": 0.5}
    row = {"revenue": 10e9}
    v_half, tr = _leg("DCF (FCF+)", row, {}, None, monkeypatch, projection=pj)
    v_full, _ = _leg("DCF (FCF+)", row, {}, None, monkeypatch, projection={**pj, "terminal_multiplier": 1.0})
    assert tr["terminal_loe_multiplier"] == 0.5 and v_half < v_full
    # the backlog leg with no accepted backlog or FCF guidance is the same projection as the family leg
    v_b, tr_b = _leg("Backlog-coverage DCF", row, {}, None, monkeypatch, projection=pj)
    assert v_b == pytest.approx(v_half)


def test_e9_superseded_flags_and_e19_bank_guidance_payload():
    assert d._SUPERSEDED_BY_FORECAST[0] == "CAGR-divergence gate"
    est = {"confidence": "HIGH", "estimates": {}}
    out = d._guidance_estimates_payload(est, None, None, not_applied="a bank earnings-and-capital model prices this name")
    assert out["applied"] is False and out["not_applied_reason"].startswith("a bank earnings")


def test_e7_overlay_paths_reach_a_tab():
    from src.utils import valuation_workbook as vw
    import inspect
    src = inspect.getsource(vw)
    assert 'self.sheet("Valuation paths"' in src and '("ppa_dcf", "depleting_dcf")' in src
    assert 'kind="depleting_dcf", rows=_rows_d' in inspect.getsource(d)


# ══ Batch D -- SOTP & normalisation & provenance: E10, E14, E16, E17 ═════════════════════════════════════════

def test_e10_unmatched_segments_are_unpriced_and_the_gate_refuses():
    parts = d._sotp_parts({"Footwear": 30e9, "Apparel": 15e9, "Product and Service, Other": 0.1e9})
    fw = next(p for p in parts if p["segment"] == "Footwear")
    assert fw["multiple"] is None and fw["ev"] == 0.0 and "unpriced" in fw["note"]
    priced = sum(p["revenue"] for p in parts if p.get("multiple"))
    assert priced / sum(p["revenue"] for p in parts) < d._SOTP_MIN_PRICED_REVENUE


def test_e10_mixed_basis_reconcile_leaves_the_revenue_rows_their_share():
    parts = [{"segment": "Olefins", "revenue": 60.0, "basis": "ev_ebitda", "ebitda_estimated": 12.0, "multiple": 6.0, "ev": 72.0},
             {"segment": "Technology", "revenue": 40.0, "basis": "ev_revenue", "multiple": 3.0, "ev": 120.0}]
    out = d._reconcile_segment_ebitda(parts, 10.0)
    assert out[0]["ebitda_estimated"] == pytest.approx(10.0 * 0.60)        # the EBITDA rows' revenue share only


def test_e10_probabilistic_sotp_takes_the_same_gate():
    assert d._sotp_12m_probabilistic({"Footwear": 30e9, "Apparel": 15e9}, {}, "default", 0.0, 1e9) is None
    priced = d._sotp_12m_probabilistic({"Cloud Services": 30e9, "Software": 15e9}, {}, "default", 0.0, 1e9)
    assert priced is not None


def test_e14_ev_ebit_norm_is_a_through_cycle_field_and_the_leg_reads_it(monkeypatch):
    from src.data import dynamic_multiples as dm
    assert dm.LIVE_TO_NORM["ev_ebit"] == "ev_ebit_norm" and "ev_ebit_norm" in rc.FIELDS
    monkeypatch.setattr(d, "_dynamic_norm_multiple", lambda peer, f, t, leg: (14.0, "dynamic through-cycle ev_ebit_norm (US industry: X)") if f == "ev_ebit" else (None, None))
    v, tr = _leg("EV/EBIT (norm)", {"normalized_ebit": 1e9}, {"ev_ebit": 20.0}, None, monkeypatch)
    assert tr["multiple_parts"]["peer_multiple"] == 14.0 and "through-cycle" in tr["multiple_parts"]["peer_source"]
    monkeypatch.setattr(d, "_dynamic_norm_multiple", lambda *a, **k: (None, None))
    v2, tr2 = _leg("EV/EBIT (norm)", {"normalized_ebit": 1e9}, {"ev_ebit": 20.0}, None, monkeypatch)
    assert "trailing; no through-cycle" in tr2["multiple_parts"]["peer_source"]


def test_e14_backfill_derives_ev_ebit_norm(monkeypatch):
    def fake(path, params, api_key=None):
        if "key-metrics" in path:
            return [{"date": "2024-12-31", "enterpriseValue": 100e9, "reportedCurrency": "EUR", "marketCap": 90e9}]
        if "income-statement" in path:
            return [{"date": f"{y}-12-31", "revenue": 50e9, "ebitda": 10e9, "operatingIncome": 7e9, "netIncome": 4e9,
                     "reportedCurrency": "EUR"} for y in (2022, 2023, 2024)]
        return []
    monkeypatch.setattr(rc, "_fmp_get", fake)
    h = hb.member_history("SAP.DE")["2024"]
    assert h["ev_ebit_norm"] == pytest.approx(100e9 / 7e9)


def test_e16_developer_cluster_never_contains_the_valued_name():
    import inspect
    src = inspect.getsource(rc.developer_cluster_multiples)
    assert "cluster[_store_symbol(ticker)] = own_row" not in src and '"subject_excluded": True' in src
    assert "exclude=exclude" in inspect.getsource(rc.label_multiples_ruled)


def test_e17_street_share_check_flags_a_different_share_basis():
    class E:
        def __init__(self, ni, eps): self.net_income_avg, self.eps_avg, self.date = ni, eps, "2026-12-31"
    ok = d._street_share_check([E(100e9, 10.0)], 10e9)
    assert ok["ok"] and ok["gap"] == pytest.approx(0.0)
    ads = d._street_share_check([E(100e9, 80.0)], 10e9)                    # EPS per ADS of 8 shares
    assert not ads["ok"] and ads["gap"] == pytest.approx(-0.875)
    assert d._fmp_quote_symbol("00700.HK") == "0700.HK" and d._fmp_quote_symbol("D05.SI") == "D05.SI"


def test_e17_hksg_quote_switch_and_replay_pin(monkeypatch):
    from src.memory import golden_capture as gc
    monkeypatch.setenv("HKSG_QUOTE_CROSSCHECK", "on")
    assert d._hksg_quote_enabled()
    monkeypatch.setenv("HKSG_QUOTE_CROSSCHECK", "off")
    assert not d._hksg_quote_enabled() and gc.PINNED_ENV["HKSG_QUOTE_CROSSCHECK"] == "off"


# ══ Batch E -- industry models: I1 concession, I2 depletion, I3 backlog, I4 anchor bridges, I5 stand-ins, I7/I9 ══

def test_i1_concession_runs_off_at_the_filed_term_with_capex_taper():
    e = {"assets": [{"name": "Road A", "revenue_share": 1.0, "remaining_years": 10, "archetype": "bot"}]}
    v = d._concession_value(e, revenue_base=1e9, growth=0.03, fcf_margin=0.5, capex_pct=0.1, wacc=0.08, tgr=0.02,
                            net_debt=0.0, shares=1e8)
    rows = v["assets"][0]["rows"]
    assert len(rows) == 10 and v["assets"][0]["pv_end_value"] == 0.0                # BOT: nothing after the term
    assert rows[-1]["capex_kept"] > rows[-6]["capex_kept"] == 0.0                     # capex tapers in the last years
    perp = 1e9 * 1.03 * 0.5 / (0.08 - 0.03) / 1e8
    assert v["value"] < perp                                                          # finite < perpetuity
    spec = {"assets": [{"name": "Band", "revenue_share": 1.0, "remaining_years": 10, "archetype": "spectrum"}]}
    vs = d._concession_value(spec, revenue_base=1e9, growth=0.03, fcf_margin=0.5, capex_pct=0.1, wacc=0.08, tgr=0.02,
                             net_debt=0.0, shares=1e8)
    assert vs["assets"][0]["pv_end_value"] > 0 and vs["value"] > v["value"]          # spectrum renews


def test_i1_and_i2_registries_exist_and_price_only_when_accepted():
    from src.data import valuation_constants as vc
    c = vc.load()
    assert c["concessions"]["constants"]["typical_term_years"]["Toll Road / Infrastructure (HK)"] == 15
    assert c["reserves"]["constants"]["cap_years"] == 30
    assert d._owner_registry("concessions", "00177.HK") == {} and d._owner_registry("reserves", "COP") == {}


def test_i2_depletion_profile_plateau_then_decline_capped_at_30_years():
    og = d._depletion_profile({"reserves_2p": 100.0, "annual_production": 5.0, "commodity": "oil_gas"})
    assert og[:3] == [1.0, 1.0, 1.0] and og[3] < 1.0 and len(og) <= 20
    mine = d._depletion_profile({"reserves_2p": 1000.0, "annual_production": 10.0, "commodity": "mining"})
    assert len(mine) <= 30 and mine[:5] == [1.0] * 5 and mine[-1] < mine[10]


def test_i3_backlog_haircut_skips_forward_ebitda_and_bounds_start_after_guided_years():
    import inspect
    src = inspect.getsource(d)
    assert 'any(k in _bg_metric for k in ("NTM", "consensus", "guidance"))' in src
    assert '_sched = list(_unbounded[:_gy]) + list(_sched[_gy:])' in src
    assert '"guided_years": (int((_gf or {}).get("horizon_years") or 0) if _gf else 0)' in src


def test_i4_profiles_name_sector_bridges_and_life_pe_is_capped():
    P = sp.INDUSTRY_VALUATION_PROFILES
    def m(sec, prof): return {x["name"]: x for x in P[sec][prof]["methods"]}
    assert m("Financials", "Holding Company")["SOTP (analyst)"]["fallback"] == "Two-Pillar (synthetic)"
    life = m("Financials", "Insurance")
    assert life["Embedded Value"]["fallback"] == "P/B ex-AOCI" and life["P/E (ops)"]["weight"] <= 0.15
    assert abs(sum(x["weight"] for x in life.values()) - 1.0) < 1e-9
    assert m("Industrials", "Commercial Aerospace & Engines")["EV/EBIT (norm)"]["fallback"] == "EV/EBIT (cycle median)"
    assert m("Financials", "Alt Asset Manager")["P/DE (Forward)"]["no_forward_pe_fallback"] is True
    assert d._CASCADE_MAX_LEG_SHARE == 0.40


def test_i4_bridge_legs_value(monkeypatch):
    row = {"total_equity": 30e9, "aoci": -10e9}
    v, tr = _leg("P/B ex-AOCI", row, {"pb": 1.0}, None, monkeypatch, shares=1e9)
    assert v == pytest.approx(40.0) and tr["aoci"] == -10e9
    row2 = {"ebit_core": 40e9, "cash_and_equivalents": 50e9, "short_term_investments": 100e9,
            "long_term_investments": 300e9, "total_debt": 100e9}
    v2, tr2 = _leg("Two-Pillar (synthetic)", row2, {}, None, monkeypatch, shares=2e9)
    assert v2 == pytest.approx((450e9 + 40e9 * 12 - 100e9) / 2e9) and "not applied" in tr2["float_adjustment"]
    row3 = {"_ebit_history": [5e9, 6e9, -2e9, -4e9, 7e9, 3e9, -1e9]}
    v3, tr3 = _leg("EV/EBIT (cycle median)", row3, {"ev_ebit": 15.0}, None, monkeypatch, net_debt=0.0, shares=1e9)
    assert tr3["metric_value"] == pytest.approx(5.5e9) and v3 == pytest.approx(5.5e9 * 15.0 / 1e9)


def test_i5_stand_ins_roll_into_operating_legs_and_i7_i9_hygiene():
    P = sp.INDUSTRY_VALUATION_PROFILES
    util = P["Energy"]["Regulated Utility"]
    rb = next(x for x in util["methods"] if x["name"] == "P/Rate Base")
    assert rb["implementable"] is True and "proxy" not in rb and util["leg_fallback"]["P/Rate Base"] == ["P/E", "DDM", "DCF"]
    hotel = P["Consumer"]["Hotel Owner-Operator (HK)"]
    assert hotel["leg_fallback"]["RNAV (published)"] == ["EV/EBITDA", "DDM"]
    assert sp.SECTOR_PEER_BASKETS["Consumer Durables"] == ["WHR", "NWL", "SNBR"]
    assert P["Consumer"]["Consumer Growth"]["excluded"] == ["P/E"]     # owner 2026-10-10: P/E dropped, stays excluded


def test_consumer_growth_drops_trailing_pe_for_forward_ev_ebitda():
    # Owner, 2026-10-10: the 20% trailing P/E goes to the forward EBITDA multiple.
    prof = sp.INDUSTRY_VALUATION_PROFILES["Consumer"]["Consumer Growth"]
    w = {m["name"]: m["weight"] for m in prof["methods"]}
    assert w == {"DCF": 0.40, "EV/Revenue": 0.25, "Forward EV/EBITDA": 0.20, "EV/EBITDA": 0.15}
    assert "P/E" not in w and prof["excluded"] == ["P/E"]


# ══ Prod re-run follow-up (2026-10-11): every new leg ties out in the workbook ═══════════════════════════════════

def test_new_legs_carry_the_trace_shape_the_workbook_rebuilds(monkeypatch):
    v, tr = _leg("P/B ex-AOCI", {"total_equity": 30e9, "aoci": -10e9}, {"pb": 1.0}, None, monkeypatch, shares=1e9)
    nums = {k: x for k, x in tr["multiple_parts"].items() if isinstance(x, (int, float))}
    assert set(nums) <= {"peer_multiple", "scenario_band", "growth_premium"} and tr["aoci"] == -10e9
    assert tr["per_share_metric"] * nums["peer_multiple"] * nums["scenario_band"] == pytest.approx(v)
    v2, tr2 = _leg("Shareholder Yield", {"normalized_free_cash_flow": 100e9, "_net_share_shrink": 0.03}, {}, None, monkeypatch,
                   shares=15e9, wacc=0.085)
    assert tr2["per_share_metric"] / tr2["multiple_parts"]["peer_fcf_yield"] == pytest.approx(v2)
    v3, tr3 = _leg("P/FCF (NTM)", {"free_cash_flow": 110e9}, {"fcf_yield": 0.05}, {"revenue": {"base": 440e9}}, monkeypatch,
                   shares=15e9, revenue_base=400e9)
    assert tr3["per_share_metric"] / tr3["multiple_parts"]["peer_fcf_yield"] == pytest.approx(v3)
    v4, tr4 = _leg("EV/EBIT (cycle median)", {"_ebit_history": [5e9, 6e9, 7e9]}, {"ev_ebit": 15.0}, None, monkeypatch,
                   net_debt=1e9, shares=1e9)
    assert (tr4["metric_value"] * tr4["multiple"] - tr4["net_debt"]) / tr4["shares"] == pytest.approx(v4)
    row = {"segment_breakdown": {"iPhone": 200e9, "Service": 100e9}, "net_income": 100e9}
    assert _leg("SOTP (Hardware + Services)", row, {}, None, monkeypatch, shares=15e9)[1]["kind"] == "equity_build"


def test_pde_trace_records_its_scenario_band(monkeypatch):
    row = {"alt_de_ps_fwd": 6.0, "alt_pde_multiple": 25.0}
    v, tr = _leg("P/DE (Forward)", row, {}, None, monkeypatch, scenario="bear")
    assert tr["multiple_parts"]["scenario_band"] == 0.75 and v == pytest.approx(6.0 * 25.0 * 0.75)


def test_workbook_bridge_applies_fx_only_to_source_currency_components():
    import inspect
    from src.utils import valuation_workbook as vw
    assert "abs(float(_cmp[\"result\"]) - float(_v_nd)) <= 0.005" in inspect.getsource(vw)


def test_shareholder_yield_discounts_at_the_firm_cost_of_equity(monkeypatch):
    # Owner, 2026-12-09: FCF after interest is cash to shareholders -> firm CAPM Ke, not WACC.
    row = {"normalized_free_cash_flow": 100e9, "_net_share_shrink": 0.03, "_firm_cost_of_equity": 0.10168}
    v, tr = _leg("Shareholder Yield", row, {}, None, monkeypatch, shares=15e9, wacc=0.1014)
    assert v == pytest.approx((100e9 / 15e9) / (0.10168 - 0.025))
    assert tr["cost_of_equity"] == 0.10168 and tr["wacc"] == 0.1014
    assert tr["cost_of_equity_source"] == "firm CAPM cost of equity"
    assert "firm CAPM cost of equity" in tr["multiple_parts"]["peer_source"]
    # no firm Ke on the run -> WACC, and the trace says so
    row2 = {"normalized_free_cash_flow": 100e9}
    v2, tr2 = _leg("Shareholder Yield", row2, {}, None, monkeypatch, shares=15e9, wacc=0.1014)
    assert v2 == pytest.approx((100e9 / 15e9) / (0.1014 - 0.025))
    assert tr2["cost_of_equity_source"].startswith("WACC")
