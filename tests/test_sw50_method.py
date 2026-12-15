"""SW50 (Burry / Cassandra Unchained research idea) — the 2026-12 method.

Pins the published calculations on synthetic bundles (no network):
  * Tragic Algebra on the issuance basis: Omega = C + V, C = Cw - Ce, V = I x P,
    OE = N + G - Omega, pooled dE = sum(OE)/sum(N) over 4-11 years, TT classes
  * fully adjusted ROIC with the freely-deployable-cash rule and other capital
  * AICT special rule (borrowed AI cannot reach Chapel) and the tier table
  * IV15 that can be negative
  * universe / anchor data integrity (60 names, Generals, AUD/EUR listings)
  * isolation: the main valuation engine never imports this research idea
"""
from __future__ import annotations

import json
from pathlib import Path

import pytest

from src.research_ideas.sw46 import aict as aict_mod
from src.research_ideas.sw46.composite_score import compute_composite
from src.research_ideas.sw46.data_fetch import (
    TickerBundle,
    YearlyStatement,
    _apply_fx,
    _extract_issuance_rows,
)
from src.research_ideas.sw46.iv15 import compute_iv
from src.research_ideas.sw46.roic import compute_roic
from src.research_ideas.sw46.schemas import AICTResult, ROICResult
from src.research_ideas.sw46.tragic_algebra import (
    classify_ta,
    compute_omega,
    compute_tragic_algebra,
)
from src.research_ideas.sw46.universe import (
    load_aict_table,
    load_anchor_set,
    load_anchors,
    load_universe,
)

ROOT = Path(__file__).resolve().parents[1]


def _year(fy, n, g, *, vest=None, opt=None, cw=None, ce=None, price=100.0, **kw):
    return YearlyStatement(
        fiscal_year=fy, report_date=f"{fy}-12-31", net_income=n, sbc_expense=g,
        vest_value_filed=vest, option_intrinsic_filed=opt, rsu_tax_withholding=cw,
        employee_cash_proceeds=ce, avg_share_price=price, revenue=10 * n if n else None, **kw)


def _bundle(years, ticker="ADBE", **kw):
    return TickerBundle(ticker=ticker, years=years, current_price=kw.pop("price", 100.0),
                        shares_outstanding=kw.pop("shares", 100.0), **kw)


# ── Tragic Algebra ────────────────────────────────────────────────────────────

def test_filed_omega_is_vest_value_plus_option_intrinsic():
    y = _year(2025, 1000, 200, vest=250, opt=30, cw=80, ce=20)
    omega, basis, comps, drift = compute_omega(y, {})
    assert basis == "filed"
    assert omega == pytest.approx(280)
    assert drift is None
    assert comps == {"vest_value": 250, "option_intrinsic": 30}


def test_proxy_omega_reprices_gaap_sbc_by_two_year_price_drift():
    y = _year(2025, 1000, 200, price=150.0)
    omega, basis, _c, drift = compute_omega(y, {2025: 150.0, 2023: 100.0})
    assert basis == "proxy"
    assert drift == pytest.approx(1.5)
    assert omega == pytest.approx(300)


def test_proxy_drift_is_clamped_and_neutral_without_history():
    y = _year(2025, 1000, 200, price=1000.0)
    assert compute_omega(y, {2025: 1000.0, 2023: 10.0})[3] == pytest.approx(2.5)
    assert compute_omega(y, {2025: 1000.0})[0] == pytest.approx(200)


def test_omega_splits_into_c_and_v_and_oe_is_n_plus_g_minus_omega():
    years = [_year(2020 + i, 1000, 200, vest=260, cw=90, ce=30, price=50.0) for i in range(5)]
    ta = compute_tragic_algebra(_bundle(years))
    y = ta.years[-1]
    assert y.cash_cost == pytest.approx(60)              # C = Cw - Ce
    assert y.issuance_value == pytest.approx(200)        # V = Omega - C
    assert y.omega == pytest.approx(y.cash_cost + y.issuance_value)
    assert y.shares_issued_to_employees == pytest.approx(4)   # I = V / P
    assert y.owner_earnings == pytest.approx(1000 + 200 - 260)
    assert y.delta_e == pytest.approx(0.94)
    assert ta.filed_omega_years == 5 and ta.proxy_omega_years == 0


def test_pooled_delta_e_is_earnings_weighted():
    years = [
        _year(2020, 100, 50, vest=150),    # OE 0     dE 0.0
        _year(2021, 100, 50, vest=50),     # OE 100   dE 1.0
        _year(2022, 1000, 50, vest=50),    # OE 1000  dE 1.0
        _year(2023, 1000, 50, vest=250),   # OE 800   dE 0.8
    ]
    ta = compute_tragic_algebra(_bundle(years))
    assert ta.window_years == 4
    assert ta.pooled_delta_e == pytest.approx(1900 / 2200)
    assert ta.ta_tier == "NOT-TT"


def test_window_below_four_years_is_na():
    years = [_year(2023 + i, 1000, 100, vest=100) for i in range(3)]
    ta = compute_tragic_algebra(_bundle(years))
    assert ta.pooled_delta_e is None
    assert ta.ta_tier == "N/A"
    assert "4-11" in (ta.ta_tier_reason or "")


def test_window_caps_at_eleven_years():
    years = [_year(2010 + i, 1000, 100, vest=100) for i in range(14)]
    ta = compute_tragic_algebra(_bundle(years))
    assert ta.window_years == 11
    assert ta.years[0].fiscal_year == 2013


@pytest.mark.parametrize("de,tier", [(0.95, "NOT-TT"), (0.85, "NOT-TT"), (0.7, "NEAR-TT"),
                                     (0.6, "NEAR-TT"), (0.3, "TT"), (-0.5, "TT")])
def test_ta_classes(de, tier):
    assert classify_ta(de, 1000.0, 10)[0] == tier


def test_negative_summed_income_is_na():
    assert classify_ta(1.2, -50.0, 10)[0] == "N/A"


# ── fully adjusted ROIC ───────────────────────────────────────────────────────

def _bs_year(**kw):
    base = dict(fiscal_year=2025, report_date="2025-12-31", net_income=1000, sbc_expense=0,
                total_debt=2000, shareholders_equity=6000, cash_and_equivalents=1500,
                short_term_investments=500, long_term_investments=9999,
                long_term_operating_leases=300, interest_income=50, capital_lease_payments=20)
    base.update(kw)
    return YearlyStatement(**base)


def _ta_stub(oe):
    from src.research_ideas.sw46.schemas import TragicAlgebraResult
    return TragicAlgebraResult(latest_owner_earnings=oe)


def test_roic_standard_subtracts_freely_deployable_cash_and_adds_other_capital():
    b = _bundle([_bs_year()], ticker="ADBE", capital_items={
        "lt_marketable_securities": 400.0, "restricted_cash": 70.0, "purchase_obligations": 1000.0,
        "customer_float": 5000.0, "crypto_assets": None, "loans_held_for_settlement": None})
    r = compute_roic(b, _ta_stub(1200.0))
    # LT marketable securities from the filed tag, NOT FMP longTermInvestments
    assert r.net_cash == pytest.approx(1500 + 500 + 400)
    # restricted cash + purchase obligations are productive capital; customer
    # float only counts for the float profile (ADBE is standard)
    assert r.other_capital == pytest.approx(1070)
    assert r.denominator == pytest.approx(8000 - 300 - 2400 + 1070)
    assert r.numerator == pytest.approx(1200 - 50 - 20 - sum(r.other_expense_items.values()))
    assert r.roic == pytest.approx(r.numerator / r.denominator)


def test_roic_float_profile_shows_but_excludes_customer_float():
    # owner decision 5 (2026-12-05): float is shown, not in the capital base
    b = _bundle([_bs_year()], ticker="PAYC", capital_items={
        "lt_marketable_securities": 0.0, "restricted_cash": 300.0, "purchase_obligations": 0.0,
        "customer_float": 5000.0, "crypto_assets": 0.0, "loans_held_for_settlement": 250.0})
    r = compute_roic(b, _ta_stub(1200.0))
    assert r.capital_profile == "float"
    assert "customer_float" not in r.other_capital_items
    assert r.excluded_capital_items == {"customer_float": 5000.0, "loans_held_for_settlement": 250.0,
                                        "restricted_cash_customer_funds": 300.0}
    assert r.other_capital == pytest.approx(0.0)


def test_roic_bank_keeps_regulated_cash_in_the_base():
    b = _bundle([_bs_year()], ticker="JPM", capital_items={"restricted_cash": 900.0})
    r = compute_roic(b, _ta_stub(1200.0))
    assert r.capital_profile == "bank"
    assert r.net_cash == 0.0
    assert r.denominator == pytest.approx(6000)          # equity only
    assert r.numerator == pytest.approx(1200 - 20 - sum(r.other_expense_items.values()))


def test_roic_falls_back_to_fmp_lt_investments_when_no_tag():
    b = _bundle([_bs_year()], ticker="ADBE", capital_items={})
    r = compute_roic(b, _ta_stub(1200.0))
    assert r.net_cash_items["lt_marketable_securities"] == pytest.approx(9999)
    assert "proxy" in (r.other_capital_sources.get("lt_marketable_securities") or "")


def test_msft_forensic_depreciation_is_server_cap_plus_cip_from_the_sourced_file():
    from src.research_ideas.sw46.forensic_capital import load_forensic_inputs
    rec = load_forensic_inputs()["MSFT"]
    b = _bundle([_bs_year(pretax_income=None)], ticker="MSFT", capital_items={})
    r = compute_roic(b, _ta_stub(1e11))
    srv, bld = rec["server_gross"], rec["building_gross"]
    server_cap = srv * (1 / 4 - 1 / rec["server_life"])            # 6y -> 4y cap
    w = srv / (srv + bld)
    cip = 100e9 * (w / 4 + (1 - w) / rec["building_life"])           # $100bn footnote CIP
    assert r.other_expense_items["forensic_depreciation"] == pytest.approx((server_cap + cip) * 0.81)
    # his published basis ($100bn / 6y) is kept alongside as the calibration check
    assert r.forensic["cip_charge_published_basis"] == pytest.approx(100e9 / 6)
    # leases signed but not yet commenced are capital
    assert r.other_capital_items["leases_not_commenced"] == pytest.approx(rec["leases_not_commenced"])


def test_operating_leases_from_sec_tag_keep_finance_leases_in_capital():
    b = _bundle([_bs_year()], ticker="ADBE", capital_items={
        "operating_lease_noncurrent": 120.0, "finance_lease_liabilities": 180.0})
    b.capital_items_concepts = {"operating_lease_noncurrent": "OperatingLeaseLiabilityNoncurrent"}
    r = compute_roic(b, _ta_stub(1200.0))
    assert r.lt_operating_leases == pytest.approx(120.0)        # not the FMP 300 lump
    assert r.lt_operating_leases_source.startswith("sec:")
    assert r.finance_lease_liabilities == pytest.approx(180.0)


# ── AICT ──────────────────────────────────────────────────────────────────────

def test_borrowed_ai_cannot_reach_chapel():
    assert aict_mod.check_special_rules("Chapel", "borrowed")
    assert aict_mod.check_special_rules("Castle", "borrowed")
    assert aict_mod.check_special_rules("Stone", "borrowed") is None
    assert aict_mod.check_special_rules("Chapel", "owned") is None


def test_classify_enforces_rule_on_a_borrowed_chapel(monkeypatch):
    monkeypatch.setattr(aict_mod, "load_aict_table",
                        lambda: {"XX": {"tier": "Chapel", "ai_ownership": "borrowed"}})
    r = aict_mod.classify_aict("XX")
    assert r.tier == "Stone"
    assert r.rule_check


def test_tier_table_follows_definitions_and_keeps_the_published_tier():
    # owner decision 6 (2026-12-05): tiers by the written definitions; the
    # chart tier is kept as published_tier
    table = load_aict_table()
    anchors = load_anchors()                                 # the latest set (2026-12-12: 67 names)
    decided = {"LULU": "Stone", "BBW": "Stone", "CHWY": "Stone", "PLTR": "Castle", "NVDA": "Chapel",
               # owner 2026-12-05 sweep: definitions applied consistently
               **{t: "Fortress" for t in ("DECK", "CROX", "SFM", "MOH", "GE", "WCN", "LLY", "AVGO", "BABA")},
               "JD": "Castle", "MELI": "Castle", "MS": "Castle",
               "TPW": "Stone", "U": "Chapel", "GPN": "Stone", "FOUR": "Stone",
               # 2026-12-15: the seven names of the 2026-12-12 set, by the same definitions
               # owner 2026-12-15: these four follow his published tier
               "JDL": "Castle", "SLM": "Castle", "BYD": "Castle", "NKE": "Chapel"}
    for row in load_universe():
        t = row["ticker"]
        assert t in table, t
        assert table[t].get("rationale"), t
        assert table[t]["published_tier"] == anchors[t]["tier"], t
        assert table[t]["tier"] == decided.get(t, anchors[t]["tier"]), t
        assert aict_mod.check_special_rules(table[t]["tier"], table[t].get("ai_ownership")) is None, t
    r = aict_mod.classify_aict("PLTR")
    assert r.tier == "Castle" and r.published_tier == "Stone" and r.differs_from_published
    assert not aict_mod.classify_aict("NVDA").differs_from_published


# ── IV15 ──────────────────────────────────────────────────────────────────────

def _ta_for(de):
    from src.research_ideas.sw46.schemas import TragicAlgebraResult
    tier = classify_ta(de, 1000.0, 10)[0]
    return TragicAlgebraResult(pooled_delta_e=de, ta_tier=tier, window_years=10, sum_net_income=1000.0)


def test_iv15_applies_pooled_de_to_forward_net_income():
    b = _bundle([_year(2025, 900, 100)], forward_net_income=1000.0, forward_revenue_growth=0.05)
    iv = compute_iv(b, _ta_for(0.9), ROICResult(roic=0.2), AICTResult(tier="Castle", growth_haircut=0.1,
                                                                    terminal_multiple=20, blend_buffett_weight=0.45))
    assert iv.base_oe == pytest.approx(900)
    assert iv.retention_source == "pooled_de"
    assert iv.iv15_per_share > 0


def test_iv15_is_negative_when_sbc_cost_exceeds_earnings():
    b = _bundle([_year(2025, 900, 100)], forward_net_income=1000.0, forward_revenue_growth=0.25)
    aict = AICTResult(tier="Chapel", growth_haircut=0.2, terminal_multiple=17, blend_buffett_weight=0.42)
    iv = compute_iv(b, _ta_for(-0.4), ROICResult(roic=0.3), aict)
    assert iv.base_oe == pytest.approx(-400)
    assert iv.iv15_per_share < 0
    # losses are not compounded: zero growth on a negative base
    assert iv.growth_year1_5 == 0.0
    comp = compute_composite(b, _ta_for(-0.4), ROICResult(roic=0.3), aict, iv)
    assert comp.iv15_negative is True
    assert comp.p_iv15 is None
    assert comp.pts_p_iv15 == -2.0


def test_iv15_is_na_when_de_undefined_and_scores_no_valuation_points():
    # owner decision 2 (2026-12-05): no tier-default retention, no invented IV15
    from src.research_ideas.sw46.schemas import TragicAlgebraResult
    b = _bundle([_year(2025, -50, 100)], forward_net_income=1000.0)
    ta = TragicAlgebraResult(ta_tier="N/A", ta_tier_reason="only 2 positive-net-income fiscal years")
    iv = compute_iv(b, ta, ROICResult(), AICTResult(tier="Stone"))
    assert iv.iv15_per_share is None and iv.base_oe is None
    assert "pooled dE N/A" in iv.na_reason
    comp = compute_composite(b, ta, ROICResult(), AICTResult(tier="Stone"), iv)
    assert comp.iv15_na is True
    assert comp.pts_p_iv15 == 0.0          # not the -2 penalty of a negative IV15


def test_pooled_delta_e_uses_positive_income_years_only():
    years = [_year(2016 + i, 1000, 100, vest=100) for i in range(4)]
    years += [_year(2020, -5000, 100, vest=400), _year(2021, -10, 100, vest=100)]
    ta = compute_tragic_algebra(_bundle(years))
    assert ta.window_years == 4 and ta.loss_years_excluded == 2
    assert ta.pooled_delta_e == pytest.approx(1.0)
    assert [y.in_pool for y in ta.years] == [True] * 4 + [False] * 2
    short = compute_tragic_algebra(_bundle(years[2:]))
    assert short.pooled_delta_e is None and short.ta_tier == "N/A"
    assert "positive-net-income" in short.ta_tier_reason


def test_recurring_other_expense_reduces_the_iv_base_but_normalised_tax_does_not():
    b = _bundle([_year(2025, 900, 100)], forward_net_income=1000.0)
    roic = ROICResult(roic=0.2, other_expense_items={"normalised_tax": 50.0, "forensic_depreciation": 100.0})
    iv = compute_iv(b, _ta_for(1.0), roic, AICTResult(tier="Fortress"))
    assert iv.base_oe == pytest.approx(900)


# ── as-reported extractor + FX ───────────────────────────────────────────────

def test_issuance_rows_extractor_dedupes_and_sums_award_classes():
    rep = {
        "Cash flows - USD ($) $ in Millions": [
            {"Consolidated Statements of Cash Flows - USD ($) $ in Millions": ["12 Months Ended"]},
            {"items": ["Nov. 28, 2025", "Nov. 29, 2024"]},
            {"Proceeds from re-issuance of treasury stock": [348, 361]},
        ],
        "RSU schedule": [
            {"RSU (Details) - USD ($) $ in Millions": [""]},
            {"items": ["Nov. 28, 2025", "Nov. 29, 2024"]},
            {"Total fair value of restricted stock units vested": [1350, 1870]},
            {"Weighted-average grant date fair value, vested (in USD per share)": [400.0, 380.0]},
        ],
        "RSU schedule (Tables)": [
            {"RSU (Tables) - USD ($) $ in Millions": [""]},
            {"items": ["Nov. 28, 2025", "Nov. 29, 2024"]},
            {"Total fair value of restricted stock units vested": [1350, 1870]},
        ],
        "PSU schedule": [
            {"PSU (Details) - USD ($) $ in Millions": [""]},
            {"items": ["Nov. 28, 2025", "Nov. 29, 2024"]},
            {"Total fair value of restricted stock units vested": [49, 63]},
            {"Total intrinsic value of options exercised": [12, 35]},
        ],
        "20-F dual currency": [
            {"SBC ¥ in Millions, $ in Millions": [""]},
            {"items": ["Dec. 31, 2025 CNY (¥)", "Dec. 31, 2025 USD ($)"]},
            {"Total fair value of RSUs vested": [2947, 412]},
        ],
    }
    out = _extract_issuance_rows(rep)
    assert out[2025]["vest_value"] == pytest.approx((1350 + 49) * 1e6)
    assert out[2024]["vest_value"] == pytest.approx((1870 + 63) * 1e6)
    assert out[2025]["option_intrinsic"] == pytest.approx(12e6)
    assert out[2025]["employee_proceeds"] == pytest.approx(348e6)


def test_apply_fx_converts_money_fields_only():
    y = _year(2025, 1000.0, 100.0, vest=50.0, price=80.0)
    _apply_fx([y], 0.15)
    assert y.net_income == pytest.approx(150)
    assert y.vest_value_filed == pytest.approx(7.5)
    assert y.avg_share_price == pytest.approx(80.0)   # quote-currency price untouched


# ── data integrity ───────────────────────────────────────────────────────────

def test_universe_is_the_published_names():
    uni = load_universe()
    anchors = load_anchors()                                 # 2026-12-12: the 60 of 2026-12-03 plus seven
    assert len(uni) == 67
    assert {r["ticker"] for r in uni} == set(anchors)
    assert set(load_anchors("2026-12-03")) < set(anchors)
    assert set(anchors) - set(load_anchors("2026-12-03")) == {"JDL", "MEITUAN", "TENCENT", "XIAOMI", "SLM", "BYD", "NKE"}
    by = {r["ticker"]: r for r in uni}
    assert (by["TPW"]["fmp_symbol"], by["TPW"]["currency"]) == ("TPW.AX", "AUD")
    assert (by["LVMH"]["fmp_symbol"], by["LVMH"]["currency"]) == ("MC.PA", "EUR")
    assert (by["TENCENT"]["fmp_symbol"], by["TENCENT"]["currency"]) == ("0700.HK", "HKD")
    generals = {t for t, r in by.items() if r["general"]}
    assert generals == {"LLY", "JPM", "GE", "KO", "CTAS", "COST", "AAPL", "MS", "WMT", "WCN", "CRWD", "PANW"}
    assert {t for t, r in by.items() if r["on_map"]} == {"AAPL", "CRWD", "PANW"}
    for t, a in anchors.items():
        assert a["general"] == by[t]["general"], t
        assert a["currency"] == by[t]["currency"], t


def test_anchor_sets_are_dated_and_history_is_kept():
    dec = load_anchor_set("2026-12-03")
    jun = load_anchor_set("2026-06-04")
    assert dec["as_of"] == "2026-12-03" and len(dec["rows"]) == 60
    assert [r["rank"] for r in dec["rows"]] == list(range(1, 61))
    assert jun["as_of"] == "2026-06-04" and {r["ticker"] for r in jun["rows"]} >= {"ADBE", "NOW"}
    latest = load_anchor_set()
    assert latest["as_of"] == "2026-12-12" and latest["prices_as_of"] == "2026-12-14" and len(latest["rows"]) == 67
    assert [r["rank"] for r in latest["rows"]] == list(range(1, 68))
    assert {r["ticker"] for r in latest["rows"] if r["iv15"] < 0} == {"FOUR", "ORCL", "GPN"}
    by = {r["ticker"]: r for r in latest["rows"]}
    assert by["BIRK"]["iv8"] == 190.89 and by["BIRK"]["implied_return"] == 0.168 and by["CHWY"]["rank_prev"] == 57
    assert by["PLTR"]["implied_return"] is None and by["PLTR"]["implied_return_note"] == "<3.5%"
    assert by["JDL"]["currency"] == "HKD" and by["LVMH"]["currency"] == "EUR" and by["MSFT"]["name"] == "Microsoft"
    negs = {r["ticker"] for r in dec["rows"] if r["iv15"] < 0}
    assert negs == {"FOUR", "ORCL", "GPN"}
    assert all(r["p_iv15"] is None for r in dec["rows"] if r["iv15"] < 0)


def test_main_engine_does_not_import_the_research_idea():
    """SW50 is the investor's ranking inside a research idea; it must never feed
    our valuation engine."""
    for p in (ROOT / "src" / "agents").rglob("*.py"):
        text = p.read_text(encoding="utf-8", errors="ignore")
        assert "from src.research_ideas.sw46" not in text, p
        assert "import src.research_ideas.sw46" not in text, p
        assert "sw50_anchors" not in text, p


def test_alert_loader_quotes_the_listing_symbol(monkeypatch):
    from src.research_ideas.alerts import iv15_monitor
    from app.backend.services import sw46_storage
    monkeypatch.setattr(sw46_storage, "get_latest_sw46_run", lambda: {"results": [
        {"ticker": "LVMH", "quote_symbol": "MC.PA", "currency": "EUR", "name": "LVMH",
         "iv15": {"iv15_per_share": 180.0}, "price": 400.0, "aict": {"tier": "Fortress"}},
        {"ticker": "ORCL", "name": "Oracle", "iv15": {"iv15_per_share": -70.0}, "price": 100.0},
        {"ticker": "ADBE", "name": "Adobe", "iv15": {"iv15_per_share": 230.0}, "price": 216.0},
    ]})
    cands = {c.display_ticker: c for c in iv15_monitor.load_sw46_candidates()}
    assert cands["LVMH"].quote_symbol == "MC.PA" and cands["LVMH"].currency == "EUR"
    assert cands["ADBE"].quote_symbol == "ADBE" and cands["ADBE"].currency == "USD"
    assert "ORCL" not in cands                      # negative IV15 is never an alert level


# ── Forward basis (owner 2026-12-15) ─────────────────────────────────────────

def test_stage_one_growth_uses_the_three_year_consensus_cagr():
    """One dip year in FY+1 (Xiaomi) no longer sets five years of growth."""
    from src.research_ideas.sw46.iv15 import _forward_growth
    b = _bundle([_year(2025, 100, 0)], forward_revenue_growth=-0.05,
                forward_path=[("2026-12-31", 950.0, 90.0), ("2027-12-31", 1100.0, 110.0), ("2028-12-31", 1260.0, 130.0)])
    assert _forward_growth(b) == pytest.approx((1260.0 / 1000.0) ** (1 / 3) - 1)
    # only FY+1 available -> the original FY+1 rule
    b1 = _bundle([_year(2025, 100, 0)], forward_revenue_growth=-0.05, forward_path=[("2026-12-31", 950.0, 90.0)])
    assert _forward_growth(b1) == -0.05


def test_trough_year_is_replaced_by_next_year_discounted():
    """FY+1 NI below half of FY+2 (Meituan price war) -> base on FY+2 / 1.15."""
    from src.research_ideas.sw46.iv15 import _forward_net_income
    b = _bundle([_year(2025, 100, 0)], forward_net_income=0.55,
                forward_path=[("2026-12-31", 4210.0, 0.55), ("2027-12-31", 4819.0, 21.57)])
    ni, src = _forward_net_income(b)
    assert ni == pytest.approx(21.57 / 1.15) and "trough" in src
    normal = _bundle([_year(2025, 100, 0)], forward_net_income=15.0,
                     forward_path=[("2026-12-31", 4210.0, 15.0), ("2027-12-31", 4819.0, 21.57)])
    assert _forward_net_income(normal) == (15.0, "consensus")
