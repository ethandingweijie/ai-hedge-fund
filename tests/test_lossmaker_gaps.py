"""Loss-maker gaps round (owner "go with recommendation", 2026-12-05): docs/LOSSMAKER_VALUATION.md section 7.

Pure-function tests run in process; the real-name checks replay tests/fixtures/lossmaker_real in a fresh interpreter
(the same helper as tests/test_lossmaker_real.py).
"""
from __future__ import annotations

import pytest

from src.agents.analysis import dcf_agent as da
from tests.test_lossmaker_real import _replay


def _flags(e: dict) -> list:
    return [str(f) for sc in ("bear", "base", "bull") for f in ((e.get(sc) or {}).get("forward_flags") or [])]


# ── Item 1 (gap 13): EV/EBITDA on the basket's operating basis ───────────────────────────────────────────────

def _peer(ev_ebitda: dict, ev_ebit: dict, key="Software - Infrastructure") -> dict:
    cell = lambda vals: {"basis": "industry", "key": key, "exchange": "US",               # noqa: E731
                         "members_used": [{"symbol": s, "value": v} for s, v in vals.items()]}
    return {"_comp_basis": {"ev_ebitda": cell(ev_ebitda), "ev_ebit": cell(ev_ebit)}}


SOFTWARE = _peer({"A": 16.0, "B": 12.0, "C": 24.0, "D": 30.0}, {"A": 20.0, "B": 15.0, "C": 30.0, "D": 37.5})  # 0.8 each


def test_basket_conversion_is_ev_ebitda_over_ev_ebit_per_member():
    bc = da._basket_ebit_conversion(SOFTWARE)
    assert bc["conversion"] == pytest.approx(0.8) and len(bc["members"]) == 4


def test_ebitda_that_does_not_cover_depreciation_is_not_priced_on_a_capital_light_basket():
    v, rec = da._ebitda_on_basket_basis(SOFTWARE, 8.24e9, -0.52e9, "NTM consensus")
    assert v is None and rec["subject_conversion"] < 0 and rec["basket_conversion"] == pytest.approx(0.8)


def test_low_conversion_ebitda_is_restated_to_ebit_on_the_basket_basis():
    v, rec = da._ebitda_on_basket_basis(SOFTWARE, 2.468e9, 0.20e9, "trailing")
    assert v == pytest.approx(0.20e9 / 0.8) and rec["restated_ebitda"] == pytest.approx(v)


def test_ebitda_on_the_basket_basis_is_untouched():
    assert da._ebitda_on_basket_basis(SOFTWARE, 1.0e9, 0.45e9, "trailing") == (1.0e9, None)   # 0.45 >= 0.5 x 0.8


def test_no_measure_when_the_two_multiples_come_from_different_baskets():
    p = SOFTWARE["_comp_basis"]
    mixed = {"_comp_basis": {"ev_ebitda": p["ev_ebitda"], "ev_ebit": {**p["ev_ebit"], "key": "Other"}}}
    assert da._ebitda_on_basket_basis(mixed, 8.0e9, -1.0e9, "trailing") == (8.0e9, None)


@pytest.mark.parametrize("flag", ["off", "on"])
def test_crwv_ev_ebitda_no_longer_prices_gpu_depreciation_as_profit(flag):
    """CRWV's EV/EBITDA read 463.10 per share (9.7x spot) on the software basket's forward multiple."""
    e = _replay("CRWV", flag)["entry"]
    mv = (e.get("base") or {}).get("method_values") or {}
    assert not (mv.get("EV/EBITDA") or 0) > 100
    assert any("converts" in f and "EBITDA" in f for f in _flags(e))


# ── Item 2 (gap 11): a delisted listing is refused, with the reason stated ──────────────────────────────────

WBA_LAST_TRADE = 1756411200          # FMP quote timestamp for WBA, 2025-08-28 (taken private)


def test_listing_refused_when_the_provider_says_it_no_longer_trades():
    r = da._listing_inactive("2026-12-04", WBA_LAST_TRADE, [], False)
    assert r and "no longer actively trading" in r and "2025-08-28" in r


def test_listing_refused_on_a_stale_last_trade_alone():
    r = da._listing_inactive("2026-12-04", WBA_LAST_TRADE, None, None)
    assert r and "463 days" in r


def test_a_close_in_the_week_wins_over_every_other_field():
    assert da._listing_inactive("2026-12-04", WBA_LAST_TRADE, [object()], False) is None


def test_a_recent_trade_is_a_listing():
    assert da._listing_inactive("2026-12-04", 1796418001, [], True) is None
    assert da._listing_inactive("2026-12-04", None, [], None) is None


def test_delisted_name_is_not_valued_and_the_report_says_why():
    """WBA-shaped synthetic run: statements and a last quote are served, there is no price history."""
    from unittest import mock
    from scripts import lossmaker_before_after as lba
    from src.memory import golden_capture as gc
    from src.tools import api as _api
    from src.utils.report_disclosures import data_limitations

    case = next(c for c in lba.cases() if c["ticker"] == "SYN_SAAS")
    t, px = "SYN_WBA", 11.98

    def fmp_get(path, params, api_key, **_k):
        if (params or {}).get("symbol") != t:
            return None
        return [{"symbol": t, "price": px, "marketCap": px * case["shares"], "timestamp": WBA_LAST_TRADE}]

    state = {"data": {"tickers": [t], "end_date": "2026-12-04", "sector": case["sector"],
                      "profile_names": {t: case["profile"]},
                      "macro_regime": {"risk_appetite": "neutral", "rate_direction": "neutral",
                                       "volatility_regime": "medium"}}, "metadata": {}}
    with gc.pinned_env(), \
            mock.patch.object(da, "search_line_items", lambda *a, **k: case["rows"]), \
            mock.patch.object(da, "get_prices", lambda *a, **k: []), \
            mock.patch.object(da, "get_analyst_estimates", lambda *a, **k: []), \
            mock.patch.object(da, "get_fx_rate", lambda *a, **k: 1.0), \
            mock.patch.object(da, "get_revenue_product_segmentation", lambda *a, **k: []), \
            mock.patch.object(da, "get_price_target_consensus", lambda *a, **k: None), \
            mock.patch("src.data.regional_comps.get_fmp_classification",
                       lambda *_a, **_k: {"is_actively_trading": False, "country": "US"}), \
            mock.patch.object(_api, "_fmp_get", fmp_get):
        out = da.run_dcf_agent(state)
    skip = (out["data"].get("dcf_skip_reasons") or {}).get(t)
    assert str(skip).startswith("not_listed:") and "2025-08-28" in skip
    assert not (out["data"].get("dcf_range") or {}).get(t)
    assert any("not actively trading" in ln for ln in data_limitations(out["data"], t))


# ── Item 3 (gap 7): deep-tech and GPU-cloud routing, own basket only (LOSSMAKER_VALUATION) ─────────────────────

from src.agents.analysis import lossmaker as lm                                         # noqa: E402


def test_sub_floor_years_carry_no_margin():
    rows = [{"period": "2023-12-31", "revenue": 1.03e6, "net_income": -513e6},
            {"period": "2024-12-31", "revenue": 0.136e6, "net_income": -608e6},
            {"period": "2025-12-31", "revenue": 148.8e6, "net_income": -900e6}]
    assert lm.sub_floor_periods(rows) == ["2023", "2024"]
    out = lm.drop_sub_floor_revenue(rows)
    assert [r["revenue"] for r in out] == [None, None, 148.8e6] and rows[0]["revenue"] == 1.03e6
    # one usable year is not a mean: the normalised figure is not computed (JOBY's -246.7bn)
    assert da._normalized_earnings(out, "net_income", window=5) is None


def test_deep_tech_routes_by_label_and_never_moves_a_curated_profile():
    r = lm.deep_tech_route(winner="industry_map", profile="Airlines", industry="Airlines, Airports & Air Services",
                           revenue_usd=148.8e6, mean_oe_margin=-1663.0)
    assert r["profile"] == "Pre-revenue Aerospace / eVTOL" and r["deep_tech"]
    r = lm.deep_tech_route(winner="router", profile="Mature Platform", industry="Computer Hardware",
                           revenue_usd=80e6, mean_oe_margin=-6.3)
    assert r["profile"] == "Quantum Computing / Pre-revenue Hardware"
    assert lm.deep_tech_route(winner="ticker_override", profile="Defense Tech & Space", industry="Aerospace & Defense",
                              revenue_usd=50e6, mean_oe_margin=-2.0) is None
    assert lm.deep_tech_route(winner="router", profile="Growth SaaS", industry="Software - Application",
                              revenue_usd=2e9, mean_oe_margin=-0.2) is None


def test_gpu_cloud_is_read_off_capital_intensity():
    r = lm.deep_tech_route(winner="industry_map", profile="Mature SaaS", industry="Software - Infrastructure",
                           revenue_usd=5e9, mean_oe_margin=-0.3, revenue=5e9, capex=-12e9, da=-2.5e9)
    assert r["profile"] == "AI Infrastructure / Neocloud" and not r["deep_tech"]
    assert lm.deep_tech_route(winner="industry_map", profile="Mature SaaS", industry="Software - Infrastructure",
                              revenue_usd=5e9, mean_oe_margin=-0.3, revenue=5e9, capex=-1e9, da=-0.4e9) is None


def test_own_basket_only_refuses_the_label_and_other_profiles():
    ind = {"basis": "industry", "key": "Airlines, Airports & Air Services", "exchange": "US", "peer_count": 9}
    other = {"basis": "profile", "key": "Mature Platform", "exchange": "US", "peer_count": 5}
    own = {"basis": "profile", "key": "Quantum Computing (US)", "exchange": "XMKT", "peer_count": 5}
    keys = ("Quantum Computing (US)", "Quantum Computing / Pre-revenue Hardware")
    assert lm.basket_problem(ind, market="US", own_profile_only=keys)
    assert lm.basket_problem(other, market="US", own_profile_only=keys)
    assert lm.basket_problem(own, market="US", own_profile_only=keys) is None      # XMKT held for its US home
    assert lm.basket_problem(own, market="HKSE", own_profile_only=keys)            # not another market's
    kept, refused = lm.foreign_basket_legs(
        [{"name": "EV/Fwd Rev", "weight": 0.45}, {"name": "Rev DCF (Target Margin)", "weight": 0.35}],
        {"ev_revenue_ntm": other}, basket="Quantum Computing (US)", market="US", own_keys=keys)
    assert [m["name"] for m in kept] == ["Rev DCF (Target Margin)"] and refused[0]["method"] == "EV/Fwd Rev"


def test_loss_maker_baskets_are_read_only_under_the_flag(monkeypatch):
    from src.data import regional_comps as rc
    from src.data.sector_profiles import INDUSTRY_VALUATION_PROFILES as ivp
    from src.data.sector_kpi_framework import SECTOR_KPI_FRAMEWORK as kpi
    from src.data.capm import PROFILE_INDUSTRY
    for prof, basket in rc.LOSSMAKER_PROFILE_BASKETS.items():
        spec = rc.CROSS_MARKET_BASKETS[basket]
        assert spec["markets"] == () and spec["home"] == "US" and len(spec["symbols"]) >= 4
        assert prof in kpi and prof in PROFILE_INDUSTRY
        assert any(prof in v for v in ivp.values())
        for k in kpi[prof]["kpis"]:
            assert k.get("fmt") in (None, "usd", "pct", "x")
    seen = []
    monkeypatch.setattr(rc, "basket_multiples", lambda *a, **k: seen.append(a[2]) or {"ev_revenue": {"value": 1.0}})
    assert rc.lossmaker_profile_basket("US", "Quantum Computing / Pre-revenue Hardware", exclude="IONQ")
    assert rc.lossmaker_profile_basket("HKSE", "Quantum Computing / Pre-revenue Hardware") == {}
    assert seen == ["Quantum Computing (US)"]
    seen.clear()                    # profile_basket_multiples (every flag-off reader) never reaches them
    rc.profile_basket_multiples("US", "AI Infrastructure / Neocloud", exclude="CRWV")
    assert seen == []


@pytest.mark.parametrize("name,prof", [("JOBY", "Pre-revenue Aerospace / eVTOL"),
                                       ("IONQ", "Quantum Computing / Pre-revenue Hardware")])
def test_deep_tech_flag_on_takes_its_profile_and_no_borrowed_basket(name, prof):
    e = _replay(name, "on")["entry"]
    assert ((e.get("lossmaker") or {}).get("own_basket_only") or {}).get("profile") == prof
    assert any(f.startswith(f"Profile {prof} (from ") for f in _flags(e))
    assert not any(k in ((e.get("base") or {}).get("method_values") or {}) for k in ("EV/Revenue", "EV/Fwd Rev"))
    assert any("prices only on its own profile basket" in f for f in _flags(e))
    if name == "JOBY":
        assert any("leave out FY2023, FY2024" in f for f in _flags(e))


@pytest.mark.parametrize("name", ["JOBY", "IONQ"])
def test_deep_tech_flag_off_keeps_todays_route(name):
    e = _replay(name, "off")["entry"]
    assert e.get("lossmaker") is None and not any("LOSSMAKER_VALUATION" in f for f in _flags(e))


# ── Item 4 (gap 8): no revenue multiple on a gross margin at or below zero (LOSSMAKER_VALUATION) ───────────────

def test_negative_gross_margin_refuses_every_revenue_leg():
    rows = [{"name": "EV/Revenue", "weight": 0.10}, {"name": "EV/NTM Revenue", "weight": 0.3},
            {"name": "EV/Gross Profit", "weight": 0.2}, {"name": "DCF", "weight": 0.4}]
    kept, na = lm.negative_gross_margin_legs(rows, gross_profit=-0.23e9, revenue=0.66e9)
    assert [m["name"] for m in kept] == ["DCF"]
    assert {r["method"] for r in na} == {"EV/Revenue", "EV/NTM Revenue", "EV/Gross Profit"}
    assert all("PROPOSED (not built)" in r["kept_reason"] for r in na)
    assert lm.negative_gross_margin_legs(rows, gross_profit=0.01e9, revenue=0.66e9) == (rows, [])


def test_wolf_flag_on_publishes_no_revenue_multiple_and_flag_off_is_unchanged():
    on = _replay("WOLF", "on")["entry"]
    assert "EV/Revenue" not in ((on.get("base") or {}).get("method_values") or {})
    assert "EV/Revenue" in [r.get("method") for r in on.get("methods_not_applicable") or []]
    off = _replay("WOLF", "off")["entry"]
    assert ((off.get("rating_state") or {}).get("indicative_iv") or {}).get("base") == pytest.approx(104.60)
    assert not off.get("methods_not_applicable")


# ── Item 5 (gap 1): pre-revenue names get an explicit Unrated state (LOSSMAKER_VALUATION) ─────────────────────

@pytest.mark.parametrize("name,method", [("VKTX", "rNPV (Pipeline)"), ("GMTL", "Project NAV"),
                                         ("PPTA", "Project NAV"), ("LAC", "Project NAV")])
def test_pre_revenue_flag_on_names_the_method_and_the_pending_input(name, method):
    r = _replay(name, "on")
    rs = (r["entry"] or {}).get("rating_state") or {}
    assert r["skip"] is None and rs.get("state") == "unrated" and rs.get("code") == "pre_revenue"
    assert method in rs["reason"] and "PROPOSED (pending), not accepted" in rs["reason"]
    assert not rs.get("indicative_iv")
    assert all(((r["entry"] or {}).get(s) or {}).get("intrinsic_value") is None for s in ("bear", "base", "bull"))


@pytest.mark.parametrize("name", ["VKTX", "PPTA", "LAC"])
def test_pre_revenue_flag_off_is_the_same_skip(name):
    r = _replay(name, "off")
    assert not r["entry"] and r["skip"] == "insufficient_history: only_0_years_min_2"


# ── Item 6 (gap 9): consensus forward legs net of SBC (general, not behind the flag) ──────────────────────────

def _fc(ebitda1, eps1, rev1=10.0e9):
    return {"revenue": {"bear": 9.0e9, "base": rev1, "bull": 11.0e9},
            "ebitda": {"base": ebitda1}, "eps": {"base": eps1},
            "_fy1_fy2": {"revenue": {"base": (rev1, None)}, "ebitda": {"base": (ebitda1, None)},
                         "eps": {"base": (eps1, None)}}}


# Trailing: revenue 8bn, SBC 0.8bn (10%), GAAP EBITDA 1.0bn (12.5%), net income 0.2bn (2.5%), 1bn shares.
TRAILING = {"revenue": 8.0e9, "stock_based_compensation": 0.8e9, "ebitda": 1.0e9, "net_income": 0.2e9}


def test_adjusted_consensus_is_restated_by_sbc_scaled_to_the_forward_year(monkeypatch):
    monkeypatch.delenv("CONSENSUS_SBC_RESTATE", raising=False)
    # FY+1 EBITDA 2.5bn on 10bn = 25% vs GAAP 12.5%: gap 12.5pp >= 0.5 x 10% -> adjusted.
    rs = da._consensus_sbc_restatement(_fc(2.5e9, 0.9), TRAILING, shares=1.0e9, tax_rate=0.2)
    eb = rs["metrics"]["ebitda"]
    assert eb["adjusted"] and eb["amount"] == {"bear": pytest.approx(0.9e9), "base": pytest.approx(1.0e9),
                                               "bull": pytest.approx(1.1e9)}
    # EPS 0.9 -> margin 9% vs 2.5%: gap 6.5pp >= 0.5 x 10% x 0.8 = 4pp -> adjusted, after tax per share.
    assert rs["metrics"]["eps"]["amount"]["base"] == pytest.approx(0.8)
    fc = {**_fc(2.5e9, 0.9), "_sbc_restate": rs}
    v, rec = da._sbc_restated_forward(fc, "ebitda", "base", 2.5e9)
    assert v == pytest.approx(1.5e9) and rec["status"] == "PROPOSED"
    assert "adds back stock-based compensation" in da._sbc_restate_flag("Forward EV/EBITDA", rec)


def test_gaap_basis_consensus_is_left_alone(monkeypatch):
    monkeypatch.delenv("CONSENSUS_SBC_RESTATE", raising=False)
    # FY+1 EBITDA 1.4bn on 10bn = 14% vs GAAP 12.5%: gap 1.5pp < 5pp -> GAAP basis, not restated.
    rs = da._consensus_sbc_restatement(_fc(1.4e9, 0.3), TRAILING, shares=1.0e9, tax_rate=0.2)
    assert rs["metrics"]["ebitda"]["adjusted"] is False and "amount" not in rs["metrics"]["ebitda"]
    v, rec = da._sbc_restated_forward({**_fc(1.4e9, 0.3), "_sbc_restate": rs}, "ebitda", "base", 1.4e9)
    assert v == 1.4e9 and rec is None


def test_immaterial_sbc_and_the_kill_switch_restate_nothing(monkeypatch):
    monkeypatch.delenv("CONSENSUS_SBC_RESTATE", raising=False)
    low = {**TRAILING, "stock_based_compensation": 0.02e9}                                   # 0.25% < 0.5%
    assert da._consensus_sbc_restatement(_fc(2.5e9, 0.9), low, shares=1.0e9, tax_rate=0.2) is None
    monkeypatch.setenv("CONSENSUS_SBC_RESTATE", "off")
    assert da._consensus_sbc_restatement(_fc(2.5e9, 0.9), TRAILING, shares=1.0e9, tax_rate=0.2) is None


def test_guidance_sourced_figure_is_not_restated(monkeypatch):
    monkeypatch.delenv("CONSENSUS_SBC_RESTATE", raising=False)
    rs = da._consensus_sbc_restatement(_fc(2.5e9, 0.9), TRAILING, shares=1.0e9, tax_rate=0.2)
    fc = {**_fc(2.5e9, 0.9), "_sbc_restate": rs, "_source": {"ebitda": {"base": "company guidance (2G)"}}}
    assert da._sbc_restated_forward(fc, "ebitda", "base", 2.5e9) == (2.5e9, None)


@pytest.mark.parametrize("flag", ["off", "on"])
def test_pton_forward_legs_price_consensus_net_of_sbc(flag):
    e = _replay("PTON", flag)["entry"]
    fl = [f for f in _flags(e) if "adds back stock-based compensation" in f]
    assert any(f.startswith("Forward P/E") for f in fl) and any(f.startswith("Forward EV/EBITDA") for f in fl)


# ── Review fixes F1-F10 (owner "go", 2026-12-05; the reviewer's pins are tests/test_lossmaker_review.py) ─────────

from src.agents.analysis import lossmaker as _lm  # noqa: E402


def test_f9_non_finite_numbers_are_never_signals():
    assert _lm._num(float("inf")) is None and _lm._num(float("nan")) is None and _lm._num(2.0) == 2.0
    st = _lm.detect(latest_oe_margin=0.1, mean_oe_margin=0.1, net_income=5.0, ebit=6.0, ebitda=float("-inf"),
                    growth=0.2)
    assert st["is_lossmaker"] is False                      # an infinite EBITDA is not a loss signal


def test_f9_a_burner_with_no_cash_is_runway_not_assessed_and_says_so():
    rw = _lm.runway(cash=None, free_cash_flow=-50e6, shares=1e8, spot=10.0)
    assert rw["assessed"] is False and rw["applied"] is False and "not assessed" in rw["reason"]
    assert any(f.startswith("Cash runway not assessed") for f in _lm.describe({"runway": rw}))
    assert _lm.runway(cash=None, free_cash_flow=50e6, shares=1e8, spot=10.0) is None      # no burn, no question


@pytest.mark.parametrize("profile,industry,hit", [
    ("Insurance (P&C)", None, True), ("Card Issuer & Consumer Lender", None, True), ("Managed Care", None, True),
    ("Regional Bank", None, True), ("Mature SaaS", "Financial - Credit Services", True),
    ("Mature SaaS", "Healthcare Plans", True), ("Mature SaaS", "Software - Application", False), (None, None, False)])
def test_f3_financial_scope(profile, industry, hit):
    assert bool(_lm.financial_reason(profile, industry)) is hit


def test_f3_detect_puts_a_financial_out_of_scope():
    st = _lm.detect(latest_oe_margin=-0.1, mean_oe_margin=-0.1, net_income=-1.0, ebit=-1.0, ebitda=-1.0,
                    growth=0.4, financial="the Insurance (P&C) profile")
    assert st["kind"] == "financial" and st["financial"]


def test_f2_f5_phase_in_is_continuous_in_growth_and_gap():
    w = [_lm.phase_in(growth=g, start=-0.05, target=0.20)["weight"] for g in (0.04, 0.05, 0.0501, 0.10, 0.15, 0.30)]
    assert w[0] == w[1] == 0.0 and 0 < w[2] < 0.01 and w[3] == pytest.approx(0.5) and w[4] == w[5] == 1.0
    g = [_lm.phase_in(growth=0.30, start=s_, target=0.20)["weight"] for s_ in (0.25, 0.20, 0.15, 0.10, -0.5)]
    assert g == [0.0, 0.0, pytest.approx(0.5), 1.0, 1.0]
    assert _lm.phase_in(growth=None, start=0.0, target=0.2)["weight"] == 0.0


def test_f5_growth_is_measured_on_the_ttm_basis():
    from types import SimpleNamespace as NS
    li = lambda d, r: NS(**{**{f: None for f in _lm.TTM_FLOW_FIELDS}, "report_period": d, "revenue": r})  # noqa: E731
    fy = NS(**{**{f: None for f in _lm.TTM_FLOW_FIELDS}, "report_period": "2025-12-31", "revenue": 10e9, "ebit": -1e9})
    q8 = [li(d, r) for d, r in (("2026-09-30", 3.3e9), ("2026-06-30", 3.0e9), ("2026-03-31", 2.9e9),
                                 ("2025-12-31", 2.8e9), ("2025-09-30", 2.6e9), ("2025-06-30", 2.5e9),
                                 ("2025-03-31", 2.45e9), ("2024-12-31", 2.45e9))]
    rec = _lm.ttm_base([fy], q8)["record"]
    assert rec["growth"] == pytest.approx(12.0 / 10.0 - 1.0) and rec["growth_basis"].startswith("TTM over the prior")
    rec4 = _lm.ttm_base([fy], q8[:4])["record"]
    assert rec4["growth"] == pytest.approx(1.2 ** (365 / 273) - 1.0, rel=1e-6) and "annualised" in rec4["growth_basis"]


def test_f8_secondary_listing_takes_no_path_on_its_own_market():
    assert _lm.primary_listing("03896.HK") == "KC" and _lm.primary_listing("09868.HK") == "XPEV"
    assert _lm.primary_listing("KC") is None
    assert "one path decision per issuer" in _lm.secondary_listing_problem("03896.HK", "HK")
    assert _lm.secondary_listing_problem("03896.HK", "US") is None
    assert _lm.secondary_listing_problem("KC", "US") is None


def test_f10_a_break_even_year_is_not_a_profitable_history():
    assert _lm.PROFIT_HISTORY_MARGIN == 0.03


def test_f1_blend_keeps_a_path_dcf_below_zero_at_its_own_value(monkeypatch):
    monkeypatch.setenv("LOSSMAKER_VALUATION", "on")
    rows = [{"name": "DCF", "weight": 0.6, "implementable": True}, {"name": "EV/Revenue", "weight": 0.4,
                                                                    "implementable": True}]
    flags: list = []
    iv, bd = da._blend_methods(rows, {"DCF": -10.0, "EV/Revenue": 50.0}, 0.0, flags, 0.0,
                               keep_nonpositive=frozenset({"DCF"}))
    assert iv == pytest.approx(0.6 * -10.0 + 0.4 * 50.0)
    assert any("votes at its own value" in f for f in flags)
    iv0, _ = da._blend_methods(rows, {"DCF": -10.0, "EV/Revenue": 50.0}, 0.0, [], 0.0)
    assert iv0 == pytest.approx(50.0)                     # without the path the old drop stands


def test_f7_added_rows_do_not_count_toward_coverage():
    rows = [{"name": "P/E", "weight": 0.7, "implementable": True},
            {"name": "EV/NTM Revenue", "weight": 0.3, "implementable": True}]
    _iv, bd = da._blend_methods(rows, {"P/E": None, "EV/NTM Revenue": 20.0}, 0.0, [], 0.0,
                                uncounted=frozenset({"EV/NTM Revenue"}))
    assert bd["weight_surviving"] == 0.0


def test_f9_an_infinite_leg_prices_nothing_on_the_flag(monkeypatch):
    rows = [{"name": "EV/EBITDA", "weight": 0.5, "implementable": True},
            {"name": "EV/Revenue", "weight": 0.5, "implementable": True}]
    monkeypatch.setenv("LOSSMAKER_VALUATION", "on")
    iv, _ = da._blend_methods(rows, {"EV/EBITDA": float("inf"), "EV/Revenue": 40.0}, 0.0, [], 0.0)
    assert iv == pytest.approx(40.0)
