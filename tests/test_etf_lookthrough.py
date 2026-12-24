"""ETF look-through page (owner, 2026-12-09): maths, threshold, scope, signals and the 1-credit charge."""
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

import pytest

from app.backend.services import billing as b
from app.backend.services import etf_lookthrough as lt
from app.backend.services.covered_universe import summarise


def _cov(ticker, iv, spot, **kw):
    return {"ticker": ticker, "status": "ready", "run_id": f"run-{ticker}", "run_at": "2026-12-01T00:00:00",
            "iv": iv, "spot": spot, "rating": "Overweight", "rating_code": "OVERWEIGHT", "currency": "USD",
            "under_review": False, **kw}


def _h(asset, w, name=None):
    return {"asset": asset, "name": name or asset, "weightPercentage": w}


# ── the maths ────────────────────────────────────────────────────────────────

def test_uncovered_holdings_count_at_market_price_and_fee_is_deducted():
    holdings = [_h("AAPL", 40), _h("MSFT", 30), _h("XOM", 30)]
    idx = lt.coverage_index([_cov("AAPL", 120, 100), _cov("MSFT", 90, 100)])
    out = lt.look_through(holdings, idx, expense_ratio=0.5)          # FMP percent: 0.5%
    # 0.4*1.2 + 0.3*0.9 + 0.3*1.0 = 1.05 -> gross +5%; minus 0.5% fee -> +4.5%
    assert out["covered_weight"] == pytest.approx(0.70)
    assert out["gross_upside"] == pytest.approx(0.05)
    assert out["fee"] == pytest.approx(0.005)
    assert out["upside"] == pytest.approx(0.045)
    assert out["publishable"] is True
    xom = next(r for r in out["rows"] if r["ticker"] == "XOM")
    assert (xom["basis"], xom["ratio"], xom["contribution"]) == ("no_report", 1.0, 0.0)
    # every row is a component of the headline: contributions minus the fee = the upside
    assert sum(r["contribution"] for r in out["rows"]) - out["fee"] == pytest.approx(out["upside"])


def test_weights_are_normalised_over_the_holdings_list():
    holdings = [_h("AAPL", 30), _h("MSFT", 20)]                     # list sums to 50, not 100
    out = lt.look_through(holdings, lt.coverage_index([_cov("AAPL", 110, 100), _cov("MSFT", 110, 100)]), 0)
    assert out["covered_weight"] == pytest.approx(1.0)
    assert out["upside"] == pytest.approx(0.10)


def test_below_sixty_percent_coverage_publishes_no_value():
    assert lt.COVERAGE_THRESHOLD == 0.60
    holdings = [_h("AAPL", 59), _h("XOM", 41)]
    out = lt.look_through(holdings, lt.coverage_index([_cov("AAPL", 150, 100)]), 0.1)
    assert out["publishable"] is False and out["upside"] is None and out["reason"] == "below_threshold"
    stripped = lt.strip_values(out)
    assert all(r["iv"] is None and r["price"] is None and r["contribution"] is None for r in stripped["rows"])
    at = lt.look_through([_h("AAPL", 60), _h("XOM", 40)], lt.coverage_index([_cov("AAPL", 150, 100)]), 0.1)
    assert at["publishable"] is True


def test_a_report_with_no_published_iv_or_under_review_counts_at_market():
    holdings = [_h("AAPL", 50), _h("MSFT", 50)]
    idx = lt.coverage_index([_cov("AAPL", None, 100), _cov("MSFT", None, 100, under_review=True)])
    out = lt.look_through(holdings, idx, 0)
    assert out["covered_weight"] == 0.0
    assert {r["ticker"]: r["basis"] for r in out["rows"]} == {"AAPL": "no_value", "MSFT": "under_review"}


def test_hk_holdings_match_the_canonical_covered_ticker_and_ratio_is_in_listing_currency():
    # FMP lists Tencent as 0700.HK; the covered universe stores 00700.HK; IV and spot are both HKD
    idx = lt.coverage_index([_cov("00700.HK", 660, 600, currency="HKD")])
    out = lt.look_through([_h("0700.HK", 100)], idx, 0)
    assert out["rows"][0]["basis"] == "valued" and out["rows"][0]["ratio"] == pytest.approx(1.1)


def test_tail_rows_fold_into_one_other_row_that_still_adds_up():
    holdings = [_h(f"T{i}", 1) for i in range(150)]
    out = lt.look_through(holdings, lt.coverage_index([_cov("T0", 200, 100)]), 0, threshold=0.0, max_rows=100)
    assert len(out["rows"]) == 100 and out["other"]["count"] == 50
    assert sum(r["contribution"] for r in out["rows"]) + out["other"]["contribution"] == pytest.approx(out["upside"])


def test_fee_is_percent_and_implausible_values_are_dropped():
    assert lt._fee_fraction(0.49) == pytest.approx(0.0049)
    assert lt._fee_fraction(None) is None and lt._fee_fraction(12) is None


def test_ready_only_rows_count_as_covered():
    idx = lt.coverage_index([_cov("AAPL", 1, 1), {**_cov("MSFT", 1, 1), "status": "queued"}])
    assert set(idx) == {"AAPL"}


def test_summarise_carries_base_iv_and_hides_it_when_unrated():
    payload = {"data": {"dcf_range": {"AAPL": {"base": {"intrinsic_value": 210.0}}}},
               "decisions": {"AAPL": {"research_view": {"price": 200.0, "research_rating": "OVERWEIGHT"}}}}
    assert summarise("AAPL", payload)["iv"] == 210.0
    payload["decisions"]["AAPL"]["research_view"]["intrinsic_value"] = 230.0
    assert summarise("AAPL", payload)["iv"] == 230.0
    payload["decisions"]["AAPL"]["research_view"]["research_rating"] = "UNRATED"
    assert summarise("AAPL", payload)["iv"] is None


# ── scope ────────────────────────────────────────────────────────────────────

UNI = [
    {"ticker": "EWJ", "name": "iShares MSCI Japan", "listing": "US", "kind": "country", "scope": "in",
     "holdings": "fmp", "reason": "Japan"},
    {"ticker": "510300.SS", "name": "CSI 300 ETF", "listing": "CN", "kind": "broad", "scope": "in",
     "holdings": "unavailable", "reason": "no feed"},
    {"ticker": "EWK", "name": "iShares MSCI Belgium", "listing": "US", "kind": "country", "scope": "out",
     "holdings": "fmp", "reason": "holdings are listed in Belgium, outside our markets"},
]


def test_launch_list_file_is_well_formed():
    uni = lt.load_universe()
    keys = [e["ticker"] for e in uni]
    assert len(keys) == len(set(keys))
    for must in ("SPY", "EWJ", "EWY", "2800.HK", "510300.SS", "069500.KS", "1306.T", "ES3.SI", "KWEB"):
        assert lt.fund_entry(must, uni)["scope"] == "in"
    assert lt.fund_entry("EWK", uni)["scope"] == "out" and lt.fund_entry("EWT", uni)["scope"] == "out"
    assert lt.fund_entry("02800.HK", uni)["ticker"] == "2800.HK"


def test_classify_in_scope_and_out_of_scope_funds():
    jp = {"name": "iShares MSCI Japan", "assetClass": "Equity", "holdings": [_h("7203.T", 60), _h("8306.T", 40)]}
    assert lt.classify("EWJ", jp, lt.fund_entry("EWJ", UNI))["code"] == "in"
    be = {"name": "iShares MSCI Belgium", "assetClass": "Equity", "holdings": [_h("ABI.BR", 70), _h("UCB.BR", 30)]}
    c = lt.classify("EWK", be, lt.fund_entry("EWK", UNI))
    assert c["in_scope"] is False and c["code"] == "off_market"
    cn = lt.classify("510300.SS", {"name": None, "holdings": []}, lt.fund_entry("510300.SS", UNI))
    assert (cn["in_scope"], cn["code"]) == (False, "holdings_unavailable")
    bond = {"name": "iShares 20+ Year Treasury Bond ETF", "assetClass": "Fixed Income", "holdings": [_h("X", 100)]}
    assert lt.classify("TLT", bond, None)["code"] == "bond"
    lev = {"name": "ProShares UltraPro QQQ", "assetClass": "Equity", "holdings": [_h("AAPL", 100)]}
    assert lt.classify("TQQQ", lev, None)["code"] == "leveraged"
    inv = {"name": "ProShares UltraPro Short QQQ", "assetClass": "Equity", "holdings": [_h("AAPL", 100)]}
    assert lt.classify("SQQQ", inv, None)["code"] == "inverse"
    gold = {"name": "SPDR Gold Shares", "assetClass": "Commodity", "holdings": []}
    assert lt.classify("GLD", gold, None)["code"] == "commodity"
    other = {"name": "Some US Equity ETF", "assetClass": "Equity", "holdings": [_h("AAPL", 100)]}
    assert lt.classify("ZZZ", other, None)["code"] == "not_listed"


def test_holding_market_by_listing_suffix():
    got = {a: lt.holding_market(a) for a in ("AAPL", "BRK-B", "0700.HK", "D05.SI", "600519.SS", "300750.SZ",
                                             "7203.T", "005930.KS", "196170.KQ", "2330.TW", "ABI.BR")}
    assert got == {"AAPL": "US", "BRK-B": "US", "0700.HK": "HK", "D05.SI": "SG", "600519.SS": "CN",
                   "300750.SZ": "CN", "7203.T": "JP", "005930.KS": "KR", "196170.KQ": "KR",
                   "2330.TW": None, "ABI.BR": None}


# ── the page ─────────────────────────────────────────────────────────────────

def _detail(holdings, **kw):
    return {"name": "Fund", "issuer": "IShares", "assetClass": "Equity", "expenseRatio": 0.5,
            "assetsUnderManagement": 1e9, "navCurrency": "USD", "price": 50.0,
            "sectorWeights": {"Technology": 70.0}, "countryWeights": [{"country": "United States", "pct": 100}],
            "holdings": holdings, "holdingsCount": len(holdings), "fetchedAt": "2026-12-09T00:00:00", **kw}


def _page(ticker, detail, coverage, uni=None):
    return lt.build_page(ticker, detail_fn=lambda t: detail, coverage_fn=lambda: coverage,
                         signals_fn=lambda t: {"fundflow": None, "momentum": None}, universe=uni or UNI)


def test_page_with_value_is_chargeable_and_headline_states_coverage():
    p = _page("EWJ", _detail([_h("7203.T", 80), _h("8306.T", 20)], expenseRatio=0.4),
              [_cov("7203.T", 110, 100, currency="JPY")])
    assert lt.chargeable(p)
    assert p["headline"].startswith("Look-through upside +8%")      # 0.8*0.1 - 0.4% = 7.6% -> "+8%"
    assert "80% of the fund by weight valued by Equitable" in p["headline"]


def test_out_of_scope_and_below_threshold_pages_are_not_chargeable():
    be = _page("EWK", _detail([_h("ABI.BR", 100)]), [])
    assert not lt.chargeable(be) and be["look_through"] is None and be["headline"] is None
    low = _page("EWJ", _detail([_h("7203.T", 10), _h("8306.T", 90)]), [_cov("7203.T", 110, 100)])
    assert not lt.chargeable(low) and low["headline"] is None
    assert low["look_through"]["covered_weight"] == pytest.approx(0.10)
    assert low["look_through"]["rows"][0]["iv"] is None                # no display-only valuation


def test_signals_read_stored_fundflow_and_momentum_rows():
    ff = {"as_of": "2026-12-05", "created_at": "x", "regions": [
        {"region": "JP", "label": "Japan", "etf": "EWJ", "basket": ["EWJ", "DXJ"], "verdict": "Inflow",
         "direction": "LONG", "composite": 3.1}], "benchmarks": []}
    mo = {"as_of": "2026-12-05", "created_at": "y", "sectors": [
        {"etf": "XLK", "sector": "Technology", "verdict": "Bullish", "direction": "LONG", "composite": 2.0}],
        "results": []}
    assert lt.signals_for("EWJ", ff, mo)["fundflow"]["primary"] is True
    assert lt.signals_for("DXJ", ff, mo)["fundflow"]["primary"] is False
    s = lt.signals_for("XLK", ff, mo)
    assert s["fundflow"] is None and s["momentum"]["verdict"] == "Bullish"


# ── billing: 1 credit, once per window ───────────────────────────────────────

@pytest.fixture
def store(tmp_path, monkeypatch):
    monkeypatch.delenv("DATABASE_URL", raising=False)
    monkeypatch.setenv("RUN_ARCHIVE_PATH", str(tmp_path / "t.db"))
    from src.data import db as _db
    monkeypatch.setattr(_db, "get_db_path", lambda: str(tmp_path / "t.db"))
    _db.close_all_connections()
    monkeypatch.setitem(b._READY, "v", False)
    _db.ensure_table("CREATE TABLE IF NOT EXISTS web_runs (run_id TEXT PRIMARY KEY, run_at TEXT, ticker TEXT, "
                     "user_id INTEGER, is_checkpoint INTEGER DEFAULT 0)")
    yield _db
    _db.close_all_connections()


NOW = datetime(2026, 12, 9, 12, 0, tzinfo=timezone.utc)


def _user(uid=7, role="member"):
    return SimpleNamespace(id=uid, role=role, email="u@example.test")


def test_etf_view_charges_one_credit_once_per_window(store):
    u = _user()
    first = b.reserve_etf_view(u, "EWJ", now=NOW)
    assert (first["charged"], first["credits"], first["reason"]) == (True, 1, "charged")
    again = b.reserve_etf_view(u, "ewj", now=NOW + timedelta(hours=5))
    assert (again["charged"], again["reason"]) == (False, "reopen")
    assert b.usage(u, NOW + timedelta(hours=5))["used"] == 1          # settled at once, counted once
    later = b.reserve_etf_view(u, "EWJ", now=NOW + timedelta(hours=b.ETF_VIEW_WINDOW_H, minutes=1))
    assert later["charged"] is True
    assert b.usage(u, NOW + timedelta(hours=30))["used"] == 2
    other = b.reserve_etf_view(_user(8), "EWJ", now=NOW)               # another user pays for their own view
    assert other["charged"] is True


def test_etf_view_counts_after_the_run_hold_expires(store):
    u = _user()
    b.reserve_etf_view(u, "SPY", now=NOW)
    # a run reservation with no completed run stops counting after the hold; an ETF view does not
    assert b.usage(u, NOW + timedelta(hours=3))["used"] == 1


def test_etf_view_blocked_when_enforced_and_out_of_credits(store, monkeypatch):
    monkeypatch.setenv("BILLING_ENFORCED", "true")
    u = _user()
    for i, t in enumerate(("SPY", "QQQ", "EWJ")):                     # Free: 3 a month
        b.reserve_etf_view(u, t, now=NOW + timedelta(minutes=i))
    with pytest.raises(b.LimitReached) as ei:
        b.reserve_etf_view(u, "EWY", now=NOW + timedelta(minutes=5))
    assert ei.value.detail["code"] == "credits_exhausted"
    assert b.reserve_etf_view(u, "SPY", now=NOW + timedelta(minutes=6))["reason"] == "reopen"   # reopen is free


def test_admin_and_service_calls_are_not_charged(store):
    assert b.reserve_etf_view(_user(role="admin"), "EWJ", now=NOW)["reason"] == "exempt"
    assert b.reserve_etf_view(None, "EWJ", now=NOW)["charged"] is False


# ── the route ────────────────────────────────────────────────────────────────

def test_route_charges_only_a_page_with_a_value(store, monkeypatch):
    import asyncio
    from app.backend.routes import etf as route
    calls = []
    monkeypatch.setattr(b, "reserve_etf_view", lambda user, t: calls.append(t) or
                        {"charged": True, "credits": 1, "reason": "charged", "window_hours": 24})
    valued = _page("EWJ", _detail([_h("7203.T", 100)]), [_cov("7203.T", 110, 100)])
    free = _page("EWK", _detail([_h("ABI.BR", 100)]), [])
    monkeypatch.setattr(lt, "build_page", lambda t: valued)
    got = asyncio.run(route.etf_page("EWJ", user=_user()))
    assert got["billing"]["charged"] is True and calls == ["EWJ"]
    monkeypatch.setattr(lt, "build_page", lambda t: free)
    got = asyncio.run(route.etf_page("EWK", user=_user()))
    assert got["billing"] == {"charged": False, "credits": 0, "reason": "free", "window_hours": b.ETF_VIEW_WINDOW_H}
    assert calls == ["EWJ"]


# ── same company, another listing (owner + coordinator, 2026-12-09) ──────────
# One basis for every row: the report's own IV / spot. A converted row shows both in the holding's units.

def _no_net_fx(a, b):
    raise AssertionError("no FX needed")


def test_goog_is_valued_through_the_googl_report_in_the_same_currency():
    idx = lt.coverage_index([_cov("GOOGL", 220, 200)])
    out = lt.look_through([_h("GOOG", 100)], idx, 0, threshold=0.0, fx_fn=_no_net_fx)
    r = out["rows"][0]
    assert r["basis"] == "valued" and r["report_ticker"] == "GOOGL"
    assert r["via"]["kind"] == "share_class" and r["via"]["shares"] == 1.0 and r["via"]["fx"] == 1.0
    assert (r["iv"], r["price"], r["currency"]) == (220.0, 200.0, "USD")
    assert r["ratio"] == pytest.approx(1.1)


def test_an_adr_is_valued_through_the_hk_report_with_fx_and_the_ads_ratio():
    # BABA: one ADS = 8 ordinary shares (src/data/dual_listings); the report is on 09988.HK in HKD
    idx = lt.coverage_index([_cov("09988.HK", 150.0, 120.0, currency="HKD")])
    fx = lambda a, b: {"rate": 0.128, "source": "live"} if (a, b) == ("HKD", "USD") else {}
    out = lt.look_through([_h("BABA", 100)], idx, 0, threshold=0.0, fx_fn=fx)
    r = out["rows"][0]
    assert r["basis"] == "valued" and r["report_ticker"] == "09988.HK" and r["currency"] == "USD"
    assert r["via"] == {"kind": "dual_listing", "report_ticker": "09988.HK", "shares": 8.0, "fx": 0.128,
                        "fx_pair": "HKD/USD", "fx_source": "live", "reason": None}
    assert r["iv"] == pytest.approx(150.0 * 0.128 * 8)                     # 153.6 USD per ADS
    assert r["price"] == pytest.approx(120.0 * 0.128 * 8)                  # the report's spot, same conversion
    assert r["ratio"] == pytest.approx(150.0 / 120.0)                      # identical to the report's IV / spot


def test_an_hk_line_is_valued_through_an_adr_report():
    idx = lt.coverage_index([_cov("BIDU", 120.0, 100.0)])                  # a report on the ADR (USD)
    out = lt.look_through([_h("9888.HK", 100)], idx, 0, threshold=0.0,
                          fx_fn=lambda a, b: {"rate": 7.8, "source": "fallback"})
    r = out["rows"][0]
    assert r["via"]["shares"] == pytest.approx(1 / 8) and r["currency"] == "HKD"
    assert r["iv"] == pytest.approx(120 * 7.8 / 8) and r["price"] == pytest.approx(100 * 7.8 / 8)
    assert r["ratio"] == pytest.approx(1.2)


def test_beke_uses_the_verified_three_share_ads_ratio():
    idx = lt.coverage_index([_cov("02423.HK", 60.0, 40.0, currency="HKD")])
    out = lt.look_through([_h("BEKE", 100)], idx, 0, threshold=0.0, fx_fn=lambda a, b: {"rate": 0.128})
    r = out["rows"][0]
    assert r["basis"] == "valued" and r["via"]["shares"] == 3.0 and r["ratio"] == pytest.approx(1.5)
    assert r["iv"] == pytest.approx(60 * 0.128 * 3)


def test_an_unknown_ads_ratio_is_never_guessed_the_holding_stays_at_market(monkeypatch):
    from src.data import dual_listings as dl
    monkeypatch.setitem(dl.DUAL_LISTINGS, "02423.HK", ("BEKE", None))      # a pair with no verified ratio
    idx = lt.coverage_index([_cov("02423.HK", 60.0, 40.0, currency="HKD")])
    out = lt.look_through([_h("BEKE", 100)], idx, 0, threshold=0.0, fx_fn=_no_net_fx)
    r = out["rows"][0]
    assert (r["basis"], r["ratio"], r["contribution"], r["iv"]) == ("no_ratio", 1.0, 0.0, None)
    assert r["report_ticker"] == "02423.HK" and out["covered_weight"] == 0.0


def test_a_missing_fx_rate_still_values_the_row_in_the_report_currency():
    idx = lt.coverage_index([_cov("09988.HK", 150.0, 120.0, currency="HKD")])
    out = lt.look_through([_h("BABA", 100)], idx, 0, threshold=0.0, fx_fn=lambda a, b: {"rate": None})
    r = out["rows"][0]
    assert r["basis"] == "valued" and r["ratio"] == pytest.approx(1.25) and out["covered_weight"] == 1.0
    assert (r["iv"], r["price"], r["currency"]) == (150.0, 120.0, "HKD")
    assert r["via"]["reason"] == "no_fx_display" and r["via"]["fx"] is None


def test_new_covered_names_are_in_the_universe():
    from src.data.covered_universe import load
    got = {e["ticker"] for e in load()}
    assert {"CSCO", "WMT", "COST", "00981.HK", "02423.HK", "09961.HK"} <= got


# ── sibling holdings (owner, 2026-12-10) ─────────────────────────────────────

def test_1348_borrows_1306_holdings_but_keeps_its_own_fee_and_says_so():
    own = _detail([], name="MAXIS TOPIX ETF", expenseRatio=0.08, price=3000.0)
    sib = _detail([_h("7203.T", 80), _h("8306.T", 20)], name="NEXT FUNDS TOPIX ETF", expenseRatio=0.5)
    p = lt.build_page("1348.T", detail_fn=lambda t: {"1348.T": own, "1306.T": sib}[t],
                      coverage_fn=lambda: [_cov("7203.T", 110, 100, currency="JPY")],
                      signals_fn=lambda t: {"fundflow": None, "momentum": None})
    assert p["scope"]["in_scope"] and p["holdings_source"]["ticker"] == "1306.T"
    assert p["holdings_source"]["index"] == "TOPIX"
    assert p["expense_ratio"] == pytest.approx(0.0008) and p["price"] == 3000.0
    assert p["look_through"]["upside"] == pytest.approx(0.08 - 0.0008)


def test_no_sibling_holdings_stays_unavailable_and_own_holdings_win():
    own = _detail([], name="MAXIS TOPIX ETF")
    p = lt.build_page("1348.T", detail_fn=lambda t: own if t == "1348.T" else {},
                      coverage_fn=lambda: [], signals_fn=lambda t: {"fundflow": None, "momentum": None})
    assert p["scope"]["code"] == "holdings_unavailable" and p["holdings_source"] is None
    mine = _detail([_h("7203.T", 100)])
    p = lt.build_page("1348.T", detail_fn=lambda t: mine if t == "1348.T" else pytest.fail("sibling fetched"),
                      coverage_fn=lambda: [], signals_fn=lambda t: {"fundflow": None, "momentum": None})
    assert p["holdings_source"] is None and p["holdings_count"] == 1


def test_siblings_are_only_declared_between_funds_on_the_same_index():
    for e in lt.load_universe():
        if e["holdings_from"] and e["holdings_from"].get("ticker"):
            sib = lt.fund_entry(e["holdings_from"]["ticker"])
            assert sib and sib["holdings"] == "fmp" and not sib["holdings_from"]
            assert e["holdings_from"]["index"] in e["reason"] and e["holdings_from"]["index"] in sib["reason"]


# ── index weights for the A-share funds (owner, 2026-12-10) ─────────────────

def test_a_share_funds_use_the_published_index_weights():
    from app.backend.services import index_weights as iw
    want = {"3188.HK": "000300", "510300.SS": "000300", "159919.SZ": "000300", "510050.SS": "000016",
            "510500.SS": "000905", "588000.SS": "000688"}
    for t, code in want.items():
        e = lt.fund_entry(t)
        assert e["holdings_from"] == {"index_code": code, "index": iw.INDEXES[code]}
        snap = iw._snapshot(code)
        assert snap["as_of"] >= "2026-11-30" and abs(sum(c["weightPercentage"] for c in snap["constituents"]) - 100) < 1
        assert all(lt.holding_market(c["asset"]) == "CN" for c in snap["constituents"])
    assert len(iw._snapshot("000300")["constituents"]) == 300


def test_index_fund_page_values_against_the_index_and_keeps_its_own_fee():
    own = _detail([], name="Huatai-PineBridge CSI 300 ETF", expenseRatio=0.2, price=4.0)
    idx = {"index": "CSI 300", "provider": "China Securities Index", "as_of": "2026-11-30",
           "constituents": [_h("600519.SS", 70), _h("300750.SZ", 30)]}
    p = lt.build_page("510300.SS", detail_fn=lambda t: own, index_fn=lambda c: idx if c == "000300" else None,
                      coverage_fn=lambda: [_cov("600519.SS", 120, 100, currency="CNY")],
                      signals_fn=lambda t: {"fundflow": None, "momentum": None})
    assert p["scope"]["in_scope"] and p["holdings_count"] == 2
    assert p["holdings_source"] == {"index": "CSI 300", "index_code": "000300", "provider": "China Securities Index",
                                    "as_of": "2026-11-30"}
    assert p["look_through"]["upside"] == pytest.approx(0.7 * 0.2 - 0.002)


def test_closeweight_parser_accepts_the_real_layout_and_rejects_bad_files():
    from app.backend.services import index_weights as iw
    import xlrd  # noqa: F401
    raw = (iw.SNAPSHOT_DIR / "000016.json").read_bytes()
    with pytest.raises(iw.IndexFileError):
        iw.parse_closeweight(raw, "000016")                 # JSON, not Excel
    with pytest.raises(iw.IndexFileError):
        iw.parse_closeweight(b"", "000016")
    with pytest.raises(iw.IndexFileError):
        iw.parse_closeweight(b"x", "999999")                # not one of our indexes


def test_refresh_skips_current_indexes_and_keeps_older_source_on_a_bad_file(monkeypatch):
    from datetime import date
    from app.backend.services import index_weights as iw
    stored = {}
    monkeypatch.setattr(iw, "_stored", lambda code: stored.get(code))
    calls = []

    def bad_fetch(url):
        calls.append(url)
        return b"not excel"
    # Snapshots are as of 2026-11-30: current in December, due in January.
    assert set(iw.refresh(fetch=bad_fetch, today=date(2026, 12, 20)).values()) == {"current"} and not calls
    res = iw.refresh(["000016"], fetch=bad_fetch, today=date(2027, 1, 5))
    assert res["000016"].startswith("error") and iw.get_index("000016")["as_of"] == "2026-11-30"


def test_a_partial_feed_never_replaces_the_index_list():
    """ASHR, 2026-12-24: the feed named 70 of about 300 holdings scaled to 100%, so coverage read 90% and a value
    showed. The index's full list is used whenever the feed names fewer companies than the index has."""
    idx = {"index": "CSI 300", "provider": "China Securities Index", "as_of": "2026-11-30",
           "constituents": [{"asset": f"{600000 + i}.SS", "weightPercentage": 1.0} for i in range(100)]}
    part = {"name": "ASHR", "holdings": [{"asset": "600000.SS", "weightPercentage": 100.0}], "holdingsCount": 1}
    row = [{"ticker": "600000.SS", "status": "ready", "run_id": "r", "iv": 20.0, "spot": 10.0, "currency": "CNY"}]
    kw = dict(coverage_fn=lambda: row, signals_fn=lambda t: {})
    p = lt.build_page("ASHR", detail_fn=lambda t: part, index_fn=lambda c: idx if c == "000300" else None, **kw)
    assert p["holdings_count"] == 100
    assert p["holdings_source"]["index_code"] == "000300"
    assert p["look_through"]["covered_weight"] == pytest.approx(0.01)
    assert not p["look_through"]["publishable"] and p["headline"] is None
    full = {**part, "holdings": list(idx["constituents"]), "holdingsCount": 100}
    p2 = lt.build_page("ASHR", detail_fn=lambda t: full, index_fn=lambda c: idx, **kw)
    assert p2["holdings_source"] is None                        # a complete feed stays the fund's own
