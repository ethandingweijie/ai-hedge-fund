"""100-Question screener across markets (owner, 2026-12-07): China, Singapore, Japan and Korea join the US pilot.

Pins the universe, the per-market scoring context, the US-only data left unanswered elsewhere, the USD conversion,
the Knowledge-Graph schema guard (the market screener's short-key rows left every ratio question unanswered), and
the qualitative layer searching by company name with no SEC filings outside the US.
"""
from __future__ import annotations

from collections import Counter

import pytest

from src.research_ideas.hundred_q import data_fetch as df
from src.research_ideas.hundred_q import qualitative as ql
from src.research_ideas.hundred_q import runner
from src.research_ideas.hundred_q.data_fetch import HundredQBundle
from src.research_ideas.hundred_q.universe import (
    get_ticker_metadata, load_universe, market_from_suffix, market_of, search_name,
)


# ── universe ────────────────────────────────────────────────────────────────

def test_the_universe_holds_twenty_names_in_each_new_market_and_the_us_pilot():
    rows = load_universe()
    assert len({r["ticker"] for r in rows}) == len(rows)
    by = Counter(r.get("market") or market_from_suffix(r["ticker"]) for r in rows)
    assert by == {"US": 30, "CN": 20, "SG": 20, "JP": 20, "KR": 20}
    for r in rows:
        assert r["sector"] and r["industry"] and r["name"], r


def test_a_mainland_company_listed_in_hong_kong_is_china():
    assert market_of("00700.HK") == "CN"
    assert market_of("600519.SS") == "CN"
    assert market_from_suffix("00700.HK") == "HK"
    assert market_of("7203.T") == "JP" and market_of("005930.KS") == "KR" and market_of("D05.SI") == "SG"
    assert market_of("AAPL") == "US"
    assert get_ticker_metadata("D05.SI")["market"] == "SG"


def test_search_name_drops_legal_suffixes_but_not_letters_of_a_name():
    assert search_name("00700.HK") == "Tencent"
    assert search_name("7203.T") == "Toyota Motor"
    assert search_name("005930.KS") == "Samsung Electronics"
    assert search_name("COST") == "Costco"


# ── scoring context ─────────────────────────────────────────────────────────

def _b(ticker, market, sector, om):
    return HundredQBundle(ticker=ticker, sector=sector, market=market, operating_margin=om)


def test_a_market_with_three_names_in_the_sector_uses_its_own_median_else_the_sector_across_markets(monkeypatch):
    monkeypatch.setattr(runner, "risk_free_for", lambda m: 0.04)
    jp = [_b(f"J{i}.T", "JP", "Industrials", v) for i, v in enumerate((0.05, 0.06, 0.07))]
    us = [_b(f"U{i}", "US", "Industrials", v) for i, v in enumerate((0.20, 0.22, 0.24))]
    kr = [_b("K0.KS", "KR", "Industrials", 0.30)]
    allb = jp + us + kr
    allm = runner._compute_sector_medians(allb)
    assert runner._ctx_for(jp[0], allb, allm)["sector_medians"]["Industrials"]["operating_margin"] == pytest.approx(0.06)
    assert runner._ctx_for(us[0], allb, allm)["sector_medians"]["Industrials"]["operating_margin"] == pytest.approx(0.22)
    # Korea has one industrial: compared with all seven
    assert runner._ctx_for(kr[0], allb, allm)["sector_medians"]["Industrials"]["operating_margin"] == pytest.approx(0.20)


def test_the_us_keeps_the_fixed_rate_and_other_markets_take_their_local_ten_year(monkeypatch):
    import src.data.capm as capm
    monkeypatch.setattr(capm, "risk_free", lambda m: ({"JP": 0.027, "KR": 0.0378}[m], "owner-set"))
    assert runner.risk_free_for("US") == runner.RISK_FREE_RATE
    assert runner.risk_free_for("JP") == pytest.approx(0.027)
    assert runner.risk_free_for("KR") == pytest.approx(0.0378)
    monkeypatch.setattr(capm, "risk_free", lambda m: (_ for _ in ()).throw(RuntimeError("down")))
    assert runner.risk_free_for("SG") == runner.RISK_FREE_RATE


# ── bundle fetch ────────────────────────────────────────────────────────────

class _FM:
    def __init__(self, **kw):
        self._d = kw

    def model_dump(self):
        return dict(self._d)


def _wire(monkeypatch, kg_row, calls, ccy="JPY", rate=0.0062):
    monkeypatch.setattr(df, "get_ttm_metrics_cached", lambda ts: {ts[0]: kg_row} if kg_row else {})
    monkeypatch.setattr(df, "set_ttm_metrics", lambda d, source=None: calls.append(("kg_write", list(d))))

    def fm(t, end_date=None, period="ttm", limit=1):
        if period == "ttm":
            calls.append(("live_ttm", t))
            return [_FM(market_cap=40e12, return_on_equity=0.11, price_to_earnings_ratio=10.2, operating_margin=0.1)]
        return []
    monkeypatch.setattr(df, "get_financial_metrics", fm)
    monkeypatch.setattr(df, "search_line_items", lambda *a, **k: [])
    monkeypatch.setattr(df, "get_financial_scores", lambda t: None)
    monkeypatch.setattr(df, "get_earnings_surprises", lambda *a, **k: [])
    monkeypatch.setattr(df, "get_listing_currency", lambda t: ccy)
    monkeypatch.setattr(df, "get_fx_rate", lambda a, b="USD": rate)
    monkeypatch.setattr(df, "get_adv", lambda t, days=30: {"adv_dollars": 1e11, "last_price": 3000.0})
    monkeypatch.setattr(df, "_fetch_insider_ad_ratio_12mo", lambda t: calls.append(("edgar", t)) or 0.7)
    monkeypatch.setattr(df, "get_short_interest", lambda t: calls.append(("short", t)) or [{"short_percent": 1.0}])


def test_a_screener_shaped_cache_row_is_not_read_as_this_screens_metrics_and_is_left_in_place(monkeypatch):
    calls: list = []
    screener_row = {"roe": 0.11, "pe": 10.2, "pb": 1.1, "gross_margin": 0.2, "net_margin": 0.09, "asset_turnover": 0.6}
    _wire(monkeypatch, screener_row, calls)
    b = df.fetch_ticker_bundle("7203.T", get_ticker_metadata("7203.T"))
    assert ("live_ttm", "7203.T") in calls
    assert b.return_on_equity == pytest.approx(0.11) and b.price_to_earnings_ratio == pytest.approx(10.2)
    assert not any(c[0] == "kg_write" for c in calls)


def test_a_cache_row_in_this_screens_own_shape_is_used(monkeypatch):
    calls: list = []
    _wire(monkeypatch, {"return_on_equity": 0.3, "price_to_earnings_ratio": 25.0, "market_cap": 3e12}, calls,
          ccy="USD", rate=1.0)
    b = df.fetch_ticker_bundle("MSFT", get_ticker_metadata("MSFT"))
    assert ("live_ttm", "MSFT") not in calls
    assert b.return_on_equity == pytest.approx(0.3) and b.market_cap == pytest.approx(3e12)


def test_outside_the_us_insider_and_short_interest_stay_unanswered_and_amounts_are_usd(monkeypatch):
    calls: list = []
    _wire(monkeypatch, None, calls)
    b = df.fetch_ticker_bundle("7203.T", get_ticker_metadata("7203.T"))
    assert not any(c[0] in ("edgar", "short") for c in calls)
    assert b.insider_ad_ratio_12mo is None and b.short_percent_float is None
    assert b.market == "JP" and b.listing_currency == "JPY"
    assert b.market_cap == pytest.approx(40e12 * 0.0062)
    assert b.avg_dollar_volume == pytest.approx(1e11 * 0.0062)
    assert ("kg_write", ["7203.T"]) in calls            # no row there: this screen's own row is stored


def test_no_fx_rate_drops_the_amount_rather_than_reading_yen_as_dollars(monkeypatch):
    calls: list = []
    _wire(monkeypatch, None, calls, rate=None)
    b = df.fetch_ticker_bundle("7203.T", get_ticker_metadata("7203.T"))
    assert b.market_cap is None and b.avg_dollar_volume is None


def test_the_us_still_reads_insider_and_short_interest(monkeypatch):
    calls: list = []
    _wire(monkeypatch, None, calls, ccy="USD", rate=1.0)
    b = df.fetch_ticker_bundle("AAPL", get_ticker_metadata("AAPL"))
    assert ("edgar", "AAPL") in calls and ("short", "AAPL") in calls
    assert b.insider_ad_ratio_12mo == pytest.approx(0.7) and b.avg_dollar_volume == pytest.approx(1e11)


# ── triggers ────────────────────────────────────────────────────────────────

def test_the_daily_sweep_runs_no_edgar_checks_outside_the_us(monkeypatch):
    from src.triggers import detectors as d
    from src.triggers import state as st
    seen: list = []
    monkeypatch.setattr(d, "new_edgar_filing", lambda t, form: seen.append((t, form)) or (False, "", None))
    monkeypatch.setattr(d, "form4_net_buy", lambda t: seen.append((t, "form4")) or (False, "", None))
    monkeypatch.setattr(d, "earnings_reported", lambda t: seen.append((t, "earn")) or (False, "", None))
    monkeypatch.setattr(d, "price_shock", lambda t, threshold_pct=8.0: seen.append((t, "px")) or (False, "", None))
    monkeypatch.setattr(runner.storage, "load_trigger_state", lambda: {})
    monkeypatch.setattr(runner.storage, "save_trigger_state", lambda s: None)
    monkeypatch.setattr(runner.storage, "record_sweep_run", lambda *a, **k: None)
    monkeypatch.setattr(st, "load_state", lambda path=None: {})
    runner.run_daily_trigger_sweep(["7203.T", "AAPL"])
    assert {f for t, f in seen if t == "7203.T"} == {"earn", "px"}
    assert {f for t, f in seen if t == "AAPL"} == {"10-K", "10-Q", "DEF 14A", "form4", "earn", "px"}


# ── qualitative layer ───────────────────────────────────────────────────────

def test_qualitative_evidence_outside_the_us_skips_sec_and_searches_by_name(monkeypatch):
    queries: list = []
    for fn in ("fetch_sec_10k_sections", "fetch_sec_def14a_excerpt", "fetch_sec_recent_8k", "fetch_stock_news"):
        monkeypatch.setattr(ql, fn, lambda *a, _fn=fn, **k: pytest.fail(f"{_fn} called for a non-US listing"))
    monkeypatch.setattr(ql, "tavily_search", lambda q, days=0, max_results=0: queries.append(q) or [])
    for qid, qdef in ql._QUAL_INDICATORS.items():
        if "gather" in qdef:
            qdef["gather"]("7203.T")
    assert queries and all('"Toyota Motor"' in q for q in queries)
    assert not any("7203" in q for q in queries)


def test_the_us_qualitative_evidence_still_reads_the_10k_and_searches_the_ticker(monkeypatch):
    queries: list = []
    hit: list = []
    monkeypatch.setattr(ql, "fetch_sec_10k_sections", lambda t: hit.append(t) or {})
    monkeypatch.setattr(ql, "tavily_search", lambda q, days=0, max_results=0: queries.append(q) or [])
    ql._gather_evidence_market_share("AAPL")
    assert hit == ["AAPL"] and queries and queries[0].startswith('"AAPL"')


def test_the_prompt_tells_the_model_a_foreign_listing_files_no_10k():
    p = ql._build_user_prompt("7203.T", "Toyota", "Consumer Cyclical", "q", "Use the DEF 14A.", [])
    assert "LISTING: Japan" in p and "annual report" in p
    assert "LISTING" not in ql._build_user_prompt("AAPL", "Apple", "Technology", "q", "r", [])
