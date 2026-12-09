"""Japan recommendation 4 (owner, 2026-12-02): the Trading House (Sogo Shosha) profile -- P/E 0.5 + P/B (ROE vs CoE)
0.5, weights accepted; P/E on reported profit; the justified P/B on the ten-year MEDIAN reported ROE. No network."""
import json
from pathlib import Path

import pytest

from src.agents.analysis import cycle
from src.agents.analysis import dcf_agent

TRADING = ("8058.T", "8001.T", "8031.T", "8053.T", "8002.T")


def test_trading_houses_route_to_their_own_profile():
    from src.data.industry_profile_map import _load, ticker_overrides
    from src.data.sector_profiles import INDUSTRY_VALUATION_PROFILES as P
    prof = P["Industrials"]["Trading House (Sogo Shosha)"]
    assert [(m["name"], m["weight"]) for m in prof["methods"]] == [("P/E", 0.5), ("P/B (ROE vs CoE)", 0.5)]
    assert next(m for m in prof["methods"] if m["anchor"])["name"] == "P/E"
    live = ticker_overrides()
    assert _load()["version"] >= 30                      # v31 (2026-12-09) added the SBG / Hanwha holdco routes
    for t in TRADING:
        assert live[t] == ("Industrials", "Trading House (Sogo Shosha)")
    pins = json.loads((Path(__file__).resolve().parents[1] / "src/markets/japan_profile_pins.json")
                      .read_text(encoding="utf-8"))["pins"]
    for t in TRADING:
        assert pins[t]["proposed"] == ["Industrials", "Trading House (Sogo Shosha)"]


def test_trading_house_basket_and_beta():
    from src.data import capm, regional_comps as rc
    assert rc.PROFILE_PEER_BASKETS["Trading House (Sogo Shosha)"]["JPX"] == TRADING + ("8015.T", "2768.T")
    assert capm.PROFILE_INDUSTRY["Trading House (Sogo Shosha)"] == capm.PROFILE_INDUSTRY["Blended Industrial OpCo"]


_ROW = {"revenue": 14e12, "net_income": 900e9, "normalized_net_income": 800e9, "total_equity": 6e12,
        "book_value_per_share": 4000.0, "shares_outstanding": 1.5e9, "net_debt": 3e12, "ebitda": 1e12,
        "ebit": 0.8e12, "_firm_cost_of_equity": 0.085}


def _pb(scenario="base", row=None):
    r = dict(_ROW if row is None else row)
    return dcf_agent._compute_method_value(
        method_name="P/B (ROE vs CoE)", most_recent=r, revenue_base=r["revenue"], shares=1.5e9,
        net_debt=r["net_debt"], market_cap=5e12, wacc=0.06, growth_base=0.02, fcf_margin_base=0.05, tgr=0.015,
        fcf_floor=0.0, sector="Industrials", scenario=scenario, reported_currency="JPY", is_hk=False,
        growth_premium=1.0, sbc_pe_discount=1.0, profile_name="Trading House (Sogo Shosha)", ticker="8001.T",
        end_date="2026-12-01")


def test_justified_pb_uses_normalised_roe_and_the_firm_cost_of_equity():
    roe = 800e9 / 6e12
    pb = (roe - 0.015) / (0.085 - 0.015)
    assert _pb() == pytest.approx(round(4000.0 * pb, 4))


def test_justified_pb_falls_back_to_the_five_year_mean_reported_roe():
    row = dict(_ROW, _roe_mean_5y=0.12, _roe_mean_5y_n=5)
    assert _pb(row=row) == pytest.approx(round(4000.0 * (0.12 - 0.015) / (0.085 - 0.015), 4))


def test_trading_house_pe_prices_reported_not_core_profit():
    row = dict(_ROW, net_income_core=300e9)
    common = dict(most_recent=row, revenue_base=row["revenue"], shares=1.5e9, net_debt=row["net_debt"],
                  market_cap=5e12, wacc=0.06, growth_base=0.02, fcf_margin_base=0.05, tgr=0.015, fcf_floor=0.0,
                  sector="Industrials", scenario="base", reported_currency="JPY", is_hk=False, growth_premium=1.0,
                  sbc_pe_discount=1.0, ticker="8001.T", end_date="2026-12-01")
    th = dcf_agent._compute_method_value(method_name="P/E", profile_name="Trading House (Sogo Shosha)", **common)
    other = dcf_agent._compute_method_value(method_name="P/E", profile_name="Blended Industrial OpCo", **common)
    assert th and other and th / other == pytest.approx(900e9 / 300e9, rel=0.02)


def test_justified_pb_falls_back_to_wacc_and_moves_drivers_by_scenario():
    no_ke = {k: v for k, v in _ROW.items() if k != "_firm_cost_of_equity"}
    roe = 800e9 / 6e12
    assert _pb(row=no_ke) == pytest.approx(round(4000.0 * (roe - 0.015) / (0.06 - 0.015), 4))
    assert _pb("bear") < _pb("base") < _pb("bull")


# ── ten-year median reported ROE (owner, 2026-12-02) ─────────────────────────

def _stmts(nis, eqs, start=2015):
    """FMP-shaped income statements (nis) and balance sheets (eqs, one longer: the first year's opening equity)."""
    inc = [{"date": f"{start + 1 + i}-03-31", "fiscalYear": str(start + i), "netIncome": ni} for i, ni in enumerate(nis)]
    bs = [{"date": f"{start + i}-03-31", "totalStockholdersEquity": e} for i, e in enumerate(eqs)]
    return inc, bs


def test_reported_roe_is_profit_over_average_equity():
    inc, bs = _stmts([110.0], [1000.0, 1200.0])
    r = cycle.roe_rows(inc, bs)[0]
    assert r["roe"] == pytest.approx(110.0 / 1100.0) and r["equity_basis"] == "average equity"
    inc, bs = _stmts([110.0], [1100.0])
    bs[0]["date"] = "2016-03-31"                       # no prior year on file: closing equity
    assert cycle.roe_rows(inc, bs)[0]["roe"] == pytest.approx(0.1)


def test_ten_year_median_not_the_five_year_mean():
    # a loss year and a resource peak in ten years: the median ignores both, a five-year mean takes the peak
    roes = [0.09, 0.11, 0.10, 0.10, -0.13, 0.15, 0.23, 0.22, 0.14, 0.13]
    eq = 1000.0
    inc = [{"date": f"{2017 + i}-03-31", "netIncome": r * eq} for i, r in enumerate(roes)]
    bs = [{"date": f"{2016 + i}-03-31", "totalStockholdersEquity": eq} for i in range(11)]
    tc = cycle.through_cycle_roe(cycle.roe_rows(inc, bs))
    assert tc["n"] == 10 and tc["value"] == pytest.approx(0.12)
    assert tc["fy_first"] == "2017-03" and tc["fy_last"] == "2026-03"
    assert sum(roes[-5:]) / 5 == pytest.approx(0.174)


def test_fewer_than_ten_years_uses_what_exists_with_a_minimum_of_five():
    rows = [{"period": f"{2020 + i}-03-31", "fiscal_year": str(2019 + i), "roe": r, "equity_basis": "average equity"}
            for i, r in enumerate([0.08, 0.12, 0.10, 0.20, 0.11, 0.09])]
    tc = cycle.through_cycle_roe(rows)
    assert tc["n"] == 6 and tc["value"] == pytest.approx(0.105)
    assert cycle.through_cycle_roe(rows[:4]) is None
    assert cycle.through_cycle_roe(rows * 3)["n"] == 10            # never more than the window


def _pb_traced(row):
    r = dict(row)
    return dcf_agent._traced_method_value(
        method_name="P/B (ROE vs CoE)", most_recent=r, revenue_base=r["revenue"], shares=1.5e9,
        net_debt=r["net_debt"], market_cap=5e12, wacc=0.06, growth_base=0.02, fcf_margin_base=0.05, tgr=0.015,
        fcf_floor=0.0, sector="Industrials", scenario="base", reported_currency="JPY", is_hk=False,
        growth_premium=1.0, sbc_pe_discount=1.0, profile_name="Trading House (Sogo Shosha)", ticker="8001.T",
        end_date="2026-12-01")


_TC = {"value": 0.105, "n": 10, "window": 10, "fy_first": "2017-03", "fy_last": "2026-03",
       "years": [["2026-03", 0.1]], "equity_basis": "average equity"}


def test_justified_pb_reads_the_ten_year_median_over_the_five_year_mean():
    row = dict(_ROW, _roe_mean_5y=0.12, _roe_mean_5y_n=5, _roe_through_cycle=_TC)
    v, trace = _pb_traced(row)
    assert v == pytest.approx(round(4000.0 * (0.105 - 0.015) / (0.085 - 0.015), 4))
    basis = trace["assumptions"]["basis"]
    assert "10-year median reported ROE (FY to 2017-03 .. 2026-03; profit attributable / average equity)" in basis
    assert trace["assumptions"]["roe_window"]["n"] == 10


def test_a_short_history_states_the_window_used():
    v, trace = _pb_traced(dict(_ROW, _roe_through_cycle=dict(_TC, n=7, fy_first="2020-03")))
    assert v == pytest.approx(round(4000.0 * (0.105 - 0.015) / (0.085 - 0.015), 4))
    assert "7-year median reported ROE" in trace["assumptions"]["basis"]
    assert "7 of the 10-year window on file" in trace["assumptions"]["basis"]


def test_without_ten_year_history_the_five_year_mean_stands_and_says_so():
    v, trace = _pb_traced(dict(_ROW, _roe_mean_5y=0.12, _roe_mean_5y_n=5, _roe_through_cycle=None))
    assert v == pytest.approx(round(4000.0 * (0.12 - 0.015) / (0.085 - 0.015), 4))
    assert "fewer than five years of ROE history on file" in trace["assumptions"]["basis"]
    assert "roe_window" not in trace["assumptions"]


def test_the_median_applies_to_the_trading_house_profile_only():
    assert dcf_agent._PB_ROE_MEDIAN_PROFILES == frozenset({"Trading House (Sogo Shosha)"})


def test_golden_replay_pins_the_roe_history_fetch_off(monkeypatch):
    from src.memory import golden_capture as gc
    assert gc.PINNED_ENV["PB_ROE_LONG_HISTORY"] == "off"
    monkeypatch.setenv("PB_ROE_LONG_HISTORY", "off")
    assert cycle.fetch_roe_history("8058.T") == []


def test_the_fallback_row_is_accepted():
    from src.data.sector_profiles import SECTOR_PEER_MULTIPLES
    assert SECTOR_PEER_MULTIPLES["Trading House (Sogo Shosha)"] == {"pe": 13.8, "pb": 1.78, "pe_ntm": 12.7}
