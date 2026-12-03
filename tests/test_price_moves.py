"""Why it moved (P1-5, owner 2026-12-03): abnormal moves are found deterministically, each is explained only by an item
dated next to it (never by an invented line), the result is cached per ticker and range, and the endpoint has a stable
shape. No network: every fetcher is injected."""
from __future__ import annotations

from datetime import date, datetime, timedelta, timezone

import pytest

from app.backend.services import price_moves as ss
from src.data import db


@pytest.fixture()
def temp_db(monkeypatch, tmp_path):
    monkeypatch.delenv("DATABASE_URL", raising=False)
    monkeypatch.setenv("RUN_ARCHIVE_PATH", str(tmp_path / "run_archive.db"))
    monkeypatch.setattr(ss, "_ready_key", None)
    db.close_all_connections()
    yield
    db.close_all_connections()


def _series(n: int = 200, start: date = date(2026, 1, 1), shocks: dict[int, float] | None = None,
            wiggle: float = 0.01) -> tuple[list[str], list[float]]:
    """Business-day dates and closes alternating +/- `wiggle`, with `shocks` (index -> return) applied."""
    dates, closes = [], []
    d, px = start, 100.0
    i = 0
    while len(dates) < n:
        if d.weekday() < 5:
            if i:
                r = (shocks or {}).get(i, wiggle if i % 2 else -wiggle)
                px *= 1 + r
            dates.append(d.isoformat())
            closes.append(px)
            i += 1
        d += timedelta(days=1)
    return dates, closes


# ── detection ──────────────────────────────────────────────────────────────

def test_threshold_floor_and_sigma():
    # 1% wiggle -> stdev ~1% -> 2.5 sigma = 2.5%, so the 4% floor binds: a 3.5% day is not a move, 6% is.
    dates, closes = _series(shocks={100: 0.035, 150: 0.06})
    moves = ss.detect_moves(dates, closes)
    assert [m["date"] for m in moves] == [dates[150]]
    assert moves[0]["move_pct"] == pytest.approx(6.0, abs=0.01)
    assert moves[0]["threshold_pct"] == pytest.approx(4.0)
    assert moves[0]["trigger"] == "absolute"


def test_volatile_name_needs_a_bigger_move():
    # 3% wiggle -> 2.5 sigma ~7.5%: a 6% day is noise for this stock, a 12% day is not.
    dates, closes = _series(wiggle=0.03, shocks={120: 0.06, 160: -0.12})
    moves = ss.detect_moves(dates, closes)
    assert [m["date"] for m in moves] == [dates[160]]
    assert moves[0]["threshold_pct"] > 7.0
    assert moves[0]["move_pct"] < 0


def test_consecutive_same_sign_days_merge_and_compound():
    dates, closes = _series(shocks={100: 0.06, 101: 0.05, 140: 0.07, 141: -0.08})
    moves = ss.detect_moves(dates, closes)
    first = moves[0]
    assert (first["start_date"], first["date"], first["days"]) == (dates[100], dates[101], 2)
    assert first["move_pct"] == pytest.approx((1.06 * 1.05 - 1) * 100, abs=0.01)
    # opposite signs on consecutive days stay two markers
    assert [m["date"] for m in moves[1:]] == [dates[140], dates[141]]


def test_cap_keeps_largest_and_returns_oldest_first():
    shocks = {60 + 10 * j: 0.05 + 0.01 * j for j in range(10)}        # 5%..14%
    dates, closes = _series(shocks=shocks)
    moves = ss.detect_moves(dates, closes, cap=3)
    assert len(moves) == 3
    assert [m["move_pct"] for m in moves] == pytest.approx([12.0, 13.0, 14.0], abs=0.01)
    assert [m["date"] for m in moves] == sorted(m["date"] for m in moves)


def test_visible_from_filters_before_capping():
    dates, closes = _series(shocks={80: 0.20, 150: 0.05})
    moves = ss.detect_moves(dates, closes, visible_from=dates[120], cap=1)
    assert [m["date"] for m in moves] == [dates[150]]


def test_market_relative_move_is_flagged():
    dates, closes = _series(shocks={150: -0.005})
    idx = dict(zip(dates, _series(shocks={150: -0.07}, wiggle=0.002)[1]))
    moves = ss.detect_moves(dates, closes, idx)
    assert [m["date"] for m in moves] == [dates[150]]
    m = moves[0]
    assert m["trigger"] == "relative"
    assert m["index_move_pct"] == pytest.approx(-7.0, abs=0.01)
    assert m["rel_move_pct"] == pytest.approx(6.5, abs=0.05)


def test_short_series_and_bad_prices_do_not_raise():
    assert ss.detect_moves([], []) == []
    assert ss.detect_moves(["2026-01-02"], [10.0]) == []
    assert ss.detect_moves(["2026-01-02", "2026-01-05", "2026-01-06"], [0.0, 10.0, 11.0])[0]["move_pct"] == 10.0


# ── attribution ────────────────────────────────────────────────────────────

CAL = ["2026-03-02", "2026-03-03", "2026-03-04", "2026-03-05", "2026-03-06", "2026-03-09", "2026-03-10", "2026-03-11"]
MOVE = {"date": "2026-03-05", "start_date": "2026-03-05", "days": 1, "move_pct": -9.0, "rel_move_pct": None,
        "index_move_pct": None, "threshold_pct": 4.0, "trigger": "absolute"}


def _news(d, title, tier="aggregator", url=None):
    return {"kind": "news", "date": d, "title": title, "url": url or f"https://n/{d}/{abs(hash(title))}",
            "source_name": "site", "tier": tier}


def test_window_is_one_trading_day_either_side():
    items = [_news("2026-03-03", "too early: stock falls"), _news("2026-03-09", "too late: stock falls"),
             _news("2026-03-04", "Shares fall after downgrade")]
    out = ss.attribute(MOVE, items, CAL)
    assert out["cause"] == "Shares fall after downgrade"
    assert out["source_type"] == "news" and out["source_url"].startswith("https://n/2026-03-04")


def test_weekend_news_maps_to_next_session():
    move = {**MOVE, "date": "2026-03-09", "start_date": "2026-03-09"}
    out = ss.attribute(move, [_news("2026-03-07", "Weekend probe announced")], CAL)
    assert out["cause"] == "Weekend probe announced"


def test_no_match_says_so_and_has_no_source():
    out = ss.attribute(MOVE, [_news("2026-03-11", "Unrelated later story")], CAL)
    assert out["cause"] == ss.NO_NEWS
    assert out["source_type"] is None and out["source_url"] is None and out["cause_kind"] is None


def test_earnings_beat_everything_and_borrow_the_results_filing_link():
    items = [
        _news("2026-03-05", "Stock plunges on weak guidance", tier="authoritative"),
        {"kind": "earnings", "date": "2026-03-04", "title": "Quarterly results", "url": None,
         "source_name": "Earnings calendar", "eps_actual": 1.10, "eps_estimated": 1.25},
        {"kind": "filing", "date": "2026-03-04", "title": "8-K items 2.02, 9.01", "url": "https://sec/8k",
         "source_name": "SEC EDGAR", "form": "8-K", "signal": "high", "category": "results", "material": False},
    ]
    out = ss.attribute(MOVE, items, CAL)
    assert out["cause"] == "Quarterly results: EPS 1.10 missed the 1.25 expected"
    assert out["cause_kind"] == "earnings"
    assert out["source_url"] == "https://sec/8k" and out["source_type"] == "filing"
    assert out["also"] and out["also"][0]["title"] == "Stock plunges on weak guidance"


def test_material_filing_uses_the_judges_why():
    items = [_news("2026-03-05", "Shares drop"),
             {"kind": "filing", "date": "2026-03-05", "title": "PROFIT WARNING", "url": "https://hkex/pw.pdf",
              "source_name": "HKEXnews", "signal": "high", "category": "guidance", "material": True,
              "why": "Profit warning: H2 net profit to fall 40-50%."}]
    out = ss.attribute(MOVE, items, CAL)
    assert out["cause"] == "Profit warning: H2 net profit to fall 40-50%."
    assert out["source_url"] == "https://hkex/pw.pdf"


def test_sec_filing_without_judge_gets_a_label_not_prose():
    items = [{"kind": "filing", "date": "2026-03-05", "title": "8-K items 2.01", "url": "https://sec/x",
              "source_name": "SEC EDGAR", "form": "8-K", "signal": "high", "category": "mna", "material": False}]
    assert ss.attribute(MOVE, items, CAL)["cause"] == "Acquisition or disposal (8-K)"


def test_news_prefers_move_words_then_tier():
    items = [_news("2026-03-05", "5 stocks to watch this week", tier="authoritative"),
             _news("2026-03-05", "Company shares tumble as CEO resigns", tier="aggregator")]
    assert ss.attribute(MOVE, items, CAL)["cause"] == "Company shares tumble as CEO resigns"


def test_weak_aggregator_headline_is_never_the_cause_but_is_listed():
    flow = _news("2026-03-05", "港股通（沪）净买入18.28亿港元")
    out = ss.attribute(MOVE, [flow], CAL)
    assert out["cause"] == ss.NO_NEWS and out["source_url"] is None
    assert out["also"] == [{"title": flow["title"], "url": flow["url"], "source_type": "news"}]
    # the same line from a wire is allowed; a Chinese results headline is strong on its own
    assert ss.attribute(MOVE, [{**flow, "tier": "authoritative"}], CAL)["cause"] == flow["title"]
    assert ss.attribute(MOVE, [_news("2026-03-05", "阿里巴巴季度业绩不及预期")], CAL)["cause_kind"] == "news"


def test_junk_is_never_a_source_or_context():
    junk = _news("2026-03-05", "Shareholder alert: investors who lost money, class action deadline")
    earn = {"kind": "earnings", "date": "2026-03-05", "title": "Quarterly results", "url": None,
            "source_name": "Earnings calendar", "eps_actual": None, "eps_estimated": None}
    out = ss.attribute(MOVE, [junk, earn], CAL)
    assert out["cause"] == "Quarterly results" and out["source_url"] is None and out["also"] == []
    assert ss.headline_score("Shares plunge after guidance cut", -1) == 3
    assert ss.headline_score("Shares plunge after guidance cut", 1) == 1


def test_foreign_issuer_report_label():
    items = [{"kind": "filing", "date": "2026-03-05", "title": "6-K", "url": "https://sec/6k", "source_name": "SEC EDGAR",
              "form": "6-K", "signal": "medium", "category": "disclosure", "material": False}]
    assert ss.attribute(MOVE, items, CAL)["cause"] == "Foreign issuer report (6-K)"


def test_llm_only_picks_among_tied_items_and_bad_picks_are_ignored():
    items = [_news("2026-03-05", "Shares fall on tariff news"), _news("2026-03-05", "Shares fall after FDA letter")]
    picked = ss.attribute(MOVE, items, CAL, llm_pick=lambda m, c: 1)
    assert picked["picked_by"] == "model" and picked["cause"] == items[1]["title"]
    for bad in (lambda m, c: 7, lambda m, c: None, lambda m, c: (_ for _ in ()).throw(RuntimeError("x"))):
        out = ss.attribute(MOVE, items, CAL, llm_pick=bad)
        assert out["picked_by"] == "rule" and out["cause"] in {i["title"] for i in items}


def test_llm_is_off_by_default(monkeypatch):
    monkeypatch.delenv("PRICE_MOVES_LLM", raising=False)
    assert ss.llm_enabled() is False


# ── compute + cache ────────────────────────────────────────────────────────

TODAY = date(2026, 12, 3)


def _closes_fn(shock_day: int = 250):
    dates, closes = _series(n=330, start=date(2025, 8, 1), shocks={shock_day: -0.10})

    def fn(sym, start, end):
        if sym == "SPY":
            return []
        return [(d, c) for d, c in zip(dates, closes) if start <= d <= end]
    return fn, dates


def test_compute_moves_shape():
    fn, dates = _closes_fn()
    seen = {}

    def items_fn(ticker, moves, start, end):
        seen["moves"] = moves
        return [_news(moves[0]["date"], "Shares slump after guidance cut", url="https://n/1")]

    out = ss.compute_moves("NVDA", "1Y", today=TODAY, closes_fn=fn, items_fn=items_fn, llm_pick=None)
    assert out["ticker"] == "NVDA" and out["range"] == "1Y" and out["index"] is None
    assert out["thresholds"] == {"z_mult": 2.5, "floor_pct": 4.0, "vol_window": 60, "match_window_days": 1}
    ev = out["events"]
    assert len(ev) == 1 and ev[0]["date"] == dates[250]
    for k in ("date", "start_date", "move_pct", "rel_move_pct", "cause", "source_type", "source_url", "source_title"):
        assert k in ev[0]
    assert ev[0]["cause"] == "Shares slump after guidance cut"


def test_compute_moves_unknown_range_and_no_prices():
    assert ss.compute_moves("NVDA", "1D", today=TODAY, closes_fn=lambda *a: [])["events"] == []
    assert ss.compute_moves("NVDA", "1Y", today=TODAY, closes_fn=lambda *a: [])["error"] == "no_prices"


def test_cache_ttl(temp_db):
    calls = []

    def compute(t, rk, today=None):
        calls.append((t, rk))
        return {"ticker": t, "range": rk, "events": [{"date": "2026-11-01", "cause": "x"}], "index": None}

    t0 = datetime(2026, 12, 3, 1, 0, tzinfo=timezone.utc)
    a = ss.get_moves("nvda", "1y", now=t0, compute=compute)
    b = ss.get_moves("NVDA", "1Y", now=t0 + timedelta(hours=ss.TTL_HOURS - 1), compute=compute)
    assert a["cached"] is False and b["cached"] is True and b["events"] == a["events"]
    assert len(calls) == 1
    c = ss.get_moves("NVDA", "1Y", now=t0 + timedelta(hours=ss.TTL_HOURS + 1), compute=compute)
    assert c["cached"] is False and len(calls) == 2
    ss.get_moves("NVDA", "3M", now=t0, compute=compute)          # ranges cache separately
    assert len(calls) == 3


def test_failed_refresh_serves_stale_and_errors_are_not_cached(temp_db):
    t0 = datetime(2026, 12, 3, 1, 0, tzinfo=timezone.utc)
    ss.get_moves("MU", "1Y", now=t0, compute=lambda t, rk, today=None: {"ticker": t, "range": rk, "events": [1]})

    def boom(*a, **k):
        raise RuntimeError("fmp down")
    later = t0 + timedelta(hours=ss.TTL_HOURS + 2)
    out = ss.get_moves("MU", "1Y", now=later, compute=boom)
    assert out["stale"] is True and out["events"] == [1]
    # no prices on a cold ticker: answered, not cached
    calls = []

    def empty(t, rk, today=None):
        calls.append(1)
        return {"ticker": t, "range": rk, "events": [], "error": "no_prices"}
    ss.get_moves("AMD", "1Y", now=t0, compute=empty)
    ss.get_moves("AMD", "1Y", now=t0, compute=empty)
    assert len(calls) == 2


def test_version_bump_invalidates(temp_db, monkeypatch):
    calls = []

    def compute(t, rk, today=None):
        calls.append(1)
        return {"ticker": t, "range": rk, "events": []}
    t0 = datetime(2026, 12, 3, 1, 0, tzinfo=timezone.utc)
    ss.get_moves("AAPL", "1Y", now=t0, compute=compute)
    monkeypatch.setattr(ss, "VERSION", ss.VERSION + 1)
    ss.get_moves("AAPL", "1Y", now=t0, compute=compute)
    assert len(calls) == 2


# ── endpoint ───────────────────────────────────────────────────────────────

def test_endpoint_shape(monkeypatch):
    from fastapi import FastAPI
    from fastapi.testclient import TestClient
    from app.backend.routes.price_moves import router

    got = {}

    def fake(t, rk):
        got["args"] = (t, rk)
        return {"ticker": t, "range": rk, "events": [{"date": "2026-11-20", "move_pct": -8.1, "cause": "c",
                                                      "source_url": "https://x"}], "index": "SPY", "cached": True}
    monkeypatch.setattr(ss, "get_moves", fake)
    app = FastAPI()
    app.include_router(router)
    c = TestClient(app)
    r = c.get("/market/moves/nvda?range=3m")
    assert r.status_code == 200 and got["args"] == ("NVDA", "3M")
    body = r.json()
    assert set(body) >= {"ticker", "range", "events", "index"} and body["events"][0]["move_pct"] == -8.1
    assert c.get("/market/moves/NVDA?range=1D").json()["events"] == []
    assert c.get("/market/moves/NVDA?range=10Y").status_code == 400


def test_router_is_mounted():
    from app.backend.routes import api_router
    assert any(getattr(r, "path", "") == "/market/moves/{ticker}" for r in api_router.routes)
