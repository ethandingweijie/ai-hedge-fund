"""SW50 owner decisions 3 and 8 (2026-12-05): the forensic capital layer, the
capital-cycle signal, the sourced-input / constants files, and HK50 on the
SW50 engine. Synthetic inputs only (no network)."""
from __future__ import annotations

import json
from pathlib import Path

import pytest

from src.research_ideas.sw46.capital_cycle import compute_capital_cycle, sector_medians
from src.research_ideas.sw46.data_fetch import TickerBundle, YearlyStatement
from src.research_ideas.sw46.forensic_capital import (
    classify_purchase_obligation,
    compute_forensic,
    parse_report,
    summarise_candidates,
)
from src.research_ideas.sw46.iv15 import compute_iv, growth_path
from src.research_ideas.sw46.schemas import AICTResult, CapitalCycleResult, ROICResult, TragicAlgebraResult

DATA = Path(__file__).resolve().parents[1] / "src" / "research_ideas" / "data"


# ── 10-K parser ───────────────────────────────────────────────────────────────

_REPORT = {
    "Policies (Details)": [
        {"Significant Accounting Policies (Details) - USD ($) $ in Millions": ["12 Months Ended"]},
        {"Computer Equipment | Minimum": ["", ""]},
        {"Significant Accounting Policies [Line Items]": ["", ""]},
        {"Estimated useful lives": ["2 years", ""]},
        {"Servers and network assets | Maximum": ["", ""]},
        {"Estimated useful lives": ["5 years 6 months", ""]},
        {"Buildings | Maximum": ["", ""]},
        {"Estimated useful lives": ["30 years", ""]},
    ],
    "PPE (Details)": [
        {"Property and Equipment - Schedule (Details) - USD ($) $ in Millions": ["Dec. 31, 2025", "Dec. 31, 2024"]},
        {"Servers and network assets": ["", ""]},
        {"Property, Plant and Equipment": ["", ""]},
        {"Property and equipment, gross": [98040, 68397]},
        {"Buildings": ["", ""]},
        {"Property and equipment, gross": [55568, 47076]},
        {"Construction in progress": ["", ""]},
        {"Property and equipment, gross": [50521, 26802]},
        {"Less: Accumulated depreciation": [-57326, -43317]},
    ],
    "Leases (Details)": [
        {"Leases - Narrative (Details) - USD ($) $ in Billions": ["Dec. 31, 2025"]},
        {"Leases not yet commenced, future minimum lease payments, current": [5.8]},
        {"Leases not yet commenced, future minimum lease payments, noncurrent": [52.7]},
        {"Prepayments for finance leases not yet commenced": [9.9]},
    ],
    "Commitments": [
        {"Commitments and Contingencies": ["12 Months Ended"]},
        {"Commitments": ["Purchase obligations for product consist primarily of open purchase orders issued "
                         "to independent manufacturers for footwear inventory in the ordinary course."]},
    ],
}


def test_parser_reads_lives_classes_cip_and_unoccupied_leases_with_citations():
    s = summarise_candidates(parse_report(_REPORT))
    assert s["server_life"] == pytest.approx(5.5)                 # minimum row ignored
    assert s["building_life"] == pytest.approx(30)
    assert s["server_gross"] == pytest.approx(98040e6)            # member context, latest column
    assert s["building_gross"] == pytest.approx(55568e6)
    assert s["cip"] == pytest.approx(50521e6)
    assert s["leases_not_commenced"] == pytest.approx(58.5e9)     # current + noncurrent, not the prepayment
    assert "Servers and network assets" in s["server_gross_cite"]
    assert s["purchase_obligation_type"] == "inventory"


def test_purchase_obligation_type_from_the_filings_words():
    assert classify_purchase_obligation(["cloud hosting and compute capacity agreements"]) == "capacity"
    assert classify_purchase_obligation(["inventory purchase orders with contract manufacturers"]) == "inventory"
    assert classify_purchase_obligation(["various obligations"]) == "unspecified"


def test_server_cap_and_cip_charges():
    rec = {"server_life": 6, "server_gross": 120.0, "building_gross": 80.0, "building_life": 40, "cip": 100.0,
           "leases_not_commenced": 7.0}
    f = compute_forensic("X", inputs=rec)
    assert f["server_cap_charge"] == pytest.approx(120 * (1 / 4 - 1 / 6))
    assert f["cip_charge"] == pytest.approx(100 * (0.6 / 4 + 0.4 / 40))
    assert f["leases_not_commenced"] == pytest.approx(7.0)
    # a disclosed life at or below the cap is left alone
    assert compute_forensic("X", inputs={"server_life": 4, "server_gross": 120.0})["server_cap_charge"] == 0.0
    # FX scales money
    assert compute_forensic("X", inputs=rec, fx=2.0)["server_cap_charge"] == pytest.approx(2 * 120 * (1 / 4 - 1 / 6))


def test_sourced_file_cites_every_value():
    doc = json.loads((DATA / "sw50_forensic_capital.json").read_text(encoding="utf-8"))
    for t, rec in doc.items():
        if t.startswith("_") or not rec.get("available", True):
            continue
        for k in ("server_life", "server_gross", "building_gross", "cip", "leases_not_commenced"):
            if rec.get(k):
                assert rec.get(f"{k}_cite"), (t, k)


def test_constants_are_owner_or_proposed_with_rationale():
    doc = json.loads((DATA / "sw50_constants.json").read_text(encoding="utf-8"))
    for name, c in doc["constants"].items():
        assert c["status"] in ("OWNER", "PROPOSED", "ACCEPTED"), name
        assert c.get("rationale"), name
    assert doc["constants"]["server_life_cap_years"]["value"] == 4.0


# ── capital cycle ─────────────────────────────────────────────────────────────

def _cy(fy, capex, da, ppe):
    return YearlyStatement(fiscal_year=fy, report_date=f"{fy}-12-31", capex=capex, dep_amort=da, ppe_net=ppe)


def test_capital_cycle_phases():
    heavy = TickerBundle(ticker="H", years=[_cy(2020 + i, 12, 10, 100 + i) for i in range(5)] + [_cy(2025, 40, 10, 140)])
    r = compute_capital_cycle(heavy, sector="S", sector_median=2.0, sector_peers=4)
    assert r.phase == "heavy" and r.fade and r.intensity == pytest.approx(4.0)
    normal = TickerBundle(ticker="N", years=[_cy(2020 + i, 11, 10, 100) for i in range(6)])
    assert compute_capital_cycle(normal).phase == "normal"
    harvest = TickerBundle(ticker="V", years=[_cy(2020 + i, 5, 10, 100) for i in range(6)])
    assert compute_capital_cycle(harvest).phase == "harvest"
    # structurally capital-heavy but not stepping up -> not faded
    steady = TickerBundle(ticker="S", years=[_cy(2020 + i, 20, 10, 100 + i) for i in range(6)])
    assert compute_capital_cycle(steady).phase != "heavy"
    assert compute_capital_cycle(TickerBundle(ticker="Z", years=[_cy(2025, None, None, None)])).phase == "n/a"
    assert sector_medians({"a": ("S", 1.0), "b": ("S", 3.0), "c": ("T", None)}) == {"S": (2.0, 2)}


def test_heavy_phase_fades_growth_and_lowers_iv15():
    normal = growth_path(0.20, 0.098, 0.03)
    faded = growth_path(0.20, 0.098, 0.03, roic=0.25, cycle=CapitalCycleResult(phase="heavy", fade=True,
                                                                               cost_of_capital=0.10))
    assert len(faded) == 15 and faded[0] == pytest.approx(0.20) and faded[9] == pytest.approx(0.03)
    prod = lambda p: __import__("math").prod(1 + g for g in p)  # noqa: E731
    assert prod(faded) < prod(normal)
    b = TickerBundle(ticker="X", years=[YearlyStatement(fiscal_year=2025, report_date="2025-12-31", net_income=900)],
                     forward_net_income=1000.0, forward_revenue_growth=0.20, current_price=100.0,
                     shares_outstanding=100.0)
    ta = TragicAlgebraResult(pooled_delta_e=1.0, ta_tier="NOT-TT", window_years=10)
    aict = AICTResult(tier="Fortress", growth_haircut=0.0, terminal_multiple=25, blend_buffett_weight=0.5)
    base = compute_iv(b, ta, ROICResult(roic=0.25), aict)
    heavy = compute_iv(b, ta, ROICResult(roic=0.25), aict,
                       cycle=CapitalCycleResult(phase="heavy", fade=True, cost_of_capital=0.10))
    assert heavy.capital_cycle_fade and heavy.iv15_per_share < base.iv15_per_share


# ── HK50 on the SW50 engine ───────────────────────────────────────────────────

def test_hk50_metadata_covers_the_pool_and_profiles_financials():
    from src.research_ideas.hk50.iv15_sw50 import hk50_metadata, load_hk50_method
    from src.research_ideas.hk50.universe import list_tickers
    assert set(list_tickers()) == set(load_hk50_method())
    assert hk50_metadata("1398.HK")["capital_profile"] == "bank"
    assert hk50_metadata("1299.HK")["capital_profile"] == "insurer"
    assert hk50_metadata("0700.HK")["capital_profile"] == "standard"


def test_hk50_iv15_runs_the_sw50_engine_and_flags_proxies():
    from src.research_ideas.hk50.iv15_sw50 import compute_hk50_iv15
    years = [YearlyStatement(fiscal_year=2016 + i, report_date=f"{2016 + i}-12-31", net_income=100.0 + 10 * i,
                             sbc_expense=5.0, avg_share_price=50.0, revenue=1000.0, total_debt=100.0,
                             shareholders_equity=800.0, capex=60.0, dep_amort=50.0, ppe_net=400.0)
             for i in range(8)]
    b = TickerBundle(ticker="0941.HK", years=years, current_price=60.0, shares_outstanding=20.0,
                     forward_net_income=190.0, forward_revenue_growth=0.04, quote_currency="HKD",
                     reported_currency="CNY", fx_rate_applied=1.08, fmp_symbol="0941.HK")
    d = compute_hk50_iv15("0941.HK", "0941.HK", bundle=b)
    assert d.method == "sw50-2026-12" and d.aict == "—"          # non-software: neutral path
    assert d.terminal_multiple is None and d.blend_weight_a == 1.0
    assert d.ta_tier == "NOT-TT" and d.pooled_delta_e is not None
    assert d.iv15 is not None and d.iv15 > 0 and d.p_iv15 == pytest.approx(60.0 / d.iv15)
    assert "omega_proxy_8y" in d.flags and "forensic_unavailable" in d.flags and "fx_CNY_HKD" in d.flags
    assert d.currency == "HKD"


def test_hk50_iv15_software_name_gets_aict_and_fetch_errors_are_na(monkeypatch):
    from src.research_ideas.hk50 import iv15_sw50
    def boom(*a, **k):
        raise ValueError("no FX rate CNY->HKD; refusing to mix currencies")
    monkeypatch.setattr(iv15_sw50, "fetch_hk50_bundle", boom)
    d = iv15_sw50.compute_hk50_iv15("0700.HK", "0700.HK")
    assert d.aict == "Castle"
    assert d.iv15 is None and "refusing to mix" in d.na_reason
