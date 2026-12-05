"""Compare stored reports from the landing search (2026-12-04): query grammar, the compare endpoint over sqlite
fixtures, insight rules and the narrative's numeric-leak guard. Nothing here may start an analysis."""
from __future__ import annotations

import json
from datetime import datetime, timedelta
from types import SimpleNamespace

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from src.data import db

NOW = datetime(2026, 12, 4, 12, 0, 0)


def _ts(dt: datetime) -> str:
    return dt.strftime("%Y-%m-%dT%H:%M:%S.%f")


def _payload(ticker, *, rating="Overweight", code="OVERWEIGHT", target=120.0, price=100.0, iv=125.0,
             consensus=110.0, ccy="USD", model_g=0.2, implied_g=0.1, wacc=0.10, bear=90.0, bull=150.0,
             prior_rating=None, name=None, profile="Fabless"):
    ca = {"has_prior": bool(prior_rating), "rating_change": "changed" if prior_rating else "initiation"}
    if prior_rating:
        ca["prior"] = {"date": "2026-11-01", "rating": prior_rating, "target": target * 0.9}
    return {
        "ticker": ticker,
        "decisions": {ticker: {
            "action": "BUY", "headline": f"{ticker} headline", "risks_to_rating": [f"{ticker} risk one", "risk two"],
            "change_attribution": ca,
            "research_view": {"rating_label": rating, "research_rating": code, "target_12m": target, "price": price,
                              "intrinsic_value": iv, "tsr_12m": 0.2, "excess_return_bps": 1000, "price_as_of": "2026-12-01",
                              "benchmark": {"name": "S&P 500", "expected_return": 0.09}}}},
        "data": {
            "sector": "Semiconductor",
            "scenario_analysis": {ticker: {"current_price": price, "12m_price_target": target,
                                           "12m_targets_by_scenario": {"bear": bear, "base": target, "bull": bull},
                                           "bear": {"probability": 0.2}, "base": {"probability": 0.55},
                                           "bull": {"probability": 0.25}}},
            "dcf_range": {ticker: {
                "profile": profile, "wacc": wacc, "trading_currency": ccy,
                "consensus_at_run": ({"target": consensus, "currency": ccy, "low": consensus * 0.5, "high": consensus * 1.5} if consensus else {}),
                "street_consensus": {"analyst_count_eps": 20},
                "reverse_dcf": {"solved": True, "model_cagr10": model_g, "implied_cagr10": implied_g},
                "bear": {"intrinsic_value": iv * 0.7}, "bull": {"intrinsic_value": iv * 1.3},
                "base": {"intrinsic_value": iv, "growth_rate": 0.15, "fcf_margin_start": 0.3, "tgr": 0.025, "tv_pct": 0.45,
                         "method_iv_table": {"DCF": iv * 1.1, "Forward P/E": iv * 0.9, "SOTP (segments)": 1.0},
                         "effective_weights": [{"method": "DCF", "value_key": "DCF", "weight": 0.5},
                                               {"method": "Forward P/E", "value_key": "Forward P/E", "weight": 0.5}]}}},
            "peer_comparison": {ticker: {ticker: {"is_subject": True, "name": name or f"{ticker} Inc", "pe_ratio": 20.0,
                                                  "ev_ebitda": 15.0, "fcf_yield": 0.04, "net_margin": 0.3,
                                                  "industry": "Semiconductors"}}},
        },
    }


@pytest.fixture()
def rc(monkeypatch, tmp_path):
    from app.backend.services import report_compare as mod
    from app.backend.services import covered_universe as cu
    monkeypatch.delenv("DATABASE_URL", raising=False)
    monkeypatch.setenv("COMPARE_NARRATIVE", "on")          # default is off (owner, 2026-12-04); tests opt in
    monkeypatch.setenv("RUN_ARCHIVE_PATH", str(tmp_path / "run_archive.db"))
    db.close_all_connections()
    mod._READY["key"] = None
    cu._READY["key"] = None
    mod._N_CACHE.clear()
    from app.backend.services.analysis_service import _ensure_web_runs_table
    _ensure_web_runs_table()
    yield mod
    mod._N_CACHE.clear()
    db.close_all_connections()


def _run(run_id, ticker, run_at, payload, *, user_id=None, checkpoint=0):
    db.execute("INSERT INTO web_runs (run_id, run_at, ticker, model_name, full_result_json, is_checkpoint, user_id) "
               "VALUES (?, ?, ?, ?, ?, ?, ?)",
               [run_id, _ts(run_at), ticker, "qwen3.8-flash", json.dumps(payload), checkpoint, user_id])


_FX = {"USD": {"rate": 1.0, "fallback": False}, "HKD": {"rate": 0.128, "fallback": True},
       "SGD": {"rate": 0.75, "fallback": False}}


def _fx(ccy):
    return _FX.get(ccy, {"rate": None, "fallback": False})


# ── query grammar (pure) ───────────────────────────────────────────────────

KNOWN = {"NVDA": {"name": "NVIDIA"}, "AMD": {"name": "Advanced Micro Devices"}, "AVGO": {"name": "Broadcom"},
         "09988.HK": {"name": "Alibaba Group"}, "D05.SI": {"name": None}}


@pytest.mark.parametrize("text,kind,tickers,missing", [
    ("NVDA vs AMD vs AVGO", "tickers", ["NVDA", "AMD", "AVGO"], []),
    ("nvda versus amd", "tickers", ["NVDA", "AMD"], []),
    ("compare NVDA AMD", "tickers", ["NVDA", "AMD"], []),
    ("compare MOH UNH CVS", "tickers", [], ["MOH", "UNH", "CVS"]),
    ("NVDA, AMD & ZZZZ", "tickers", ["NVDA", "AMD"], ["ZZZZ"]),
    ("9988 vs nvda", "tickers", ["09988.HK", "NVDA"], []),
    ("d05 vs NVDA", "tickers", ["D05.SI", "NVDA"], []),
    ("Broadcom vs NVIDIA", "tickers", ["AVGO", "NVDA"], []),
    ("NVDA vs NVDA vs AMD", "tickers", ["NVDA", "AMD"], []),
    ("对比 NVDA, AMD", "tickers", ["NVDA", "AMD"], []),
])
def test_parse_ticker_lists(text, kind, tickers, missing):
    from app.backend.services.report_compare import parse_query
    q = parse_query(text, KNOWN)
    assert (q["kind"], q["tickers"], q["missing"]) == (kind, tickers, missing)


def test_parse_peer_sets():
    from app.backend.services.report_compare import parse_query
    q = parse_query("China internet", KNOWN)
    assert q["kind"] == "peers" and q["peer"]["markets"] == ["CN"] and q["peer"]["sectors"] == ["internet"]
    q = parse_query("Singapore banks", KNOWN)
    assert q["kind"] == "peers" and q["peer"]["markets"] == ["SG"] and q["peer"]["sectors"] == ["banks"]
    q = parse_query("compare US semis", KNOWN)
    assert q["peer"]["markets"] == ["US"] and q["peer"]["sectors"] == ["semiconductors"]
    q = parse_query("香港 银行", KNOWN)
    assert q["peer"]["markets"] == ["HK"] and q["peer"]["sectors"] == ["banks"]
    for t in ("peers of NVDA", "NVDA peers", "competitors of nvda"):
        q = parse_query(t, KNOWN)
        assert q["kind"] == "peers_of" and q["peer"]["of"] == "NVDA", t


def test_parse_words_are_not_turned_into_tickers():
    from app.backend.services.report_compare import parse_query
    q = parse_query("Apple, tesla", KNOWN)
    # Words that are not tickers we hold and not ticker-shaped are reported, never offered as a run on "APPLE".
    assert "APPLE" not in q["missing"] and "TESLA" not in q["missing"]
    assert q["kind"] in ("tickers", "none")
    assert parse_query("", KNOWN)["kind"] == "none"
    assert parse_query("what is going on", KNOWN)["kind"] == "none"


def test_peer_matching_rules():
    from app.backend.services.report_compare import classify, matches_peer
    cn = classify("BABA", "Tech", "China Internet Platform")
    assert matches_peer(cn, ["CN"], ["internet"]) and not matches_peer(cn, ["US"], [])
    dbs = classify("D05.SI", "Financials", "Money Center Bank (SG)")
    assert matches_peer(dbs, ["SG"], ["banks"]) and not matches_peer(dbs, ["HK"], ["banks"])
    nv = classify("NVDA", "Semiconductor", "Fabless")
    assert matches_peer(nv, ["US"], ["semiconductors"]) and not matches_peer(nv, [], ["banks"])


# ── extraction ─────────────────────────────────────────────────────────────

def test_extract_reads_published_figures_only():
    from app.backend.services.report_compare import extract
    s = extract("NVDA", _payload("NVDA"))
    assert s["rating"] == "Overweight" and s["target_12m"] == 120.0 and s["price"] == 100.0
    assert s["intrinsic_value"] == 125.0 and s["upside_to_target_pct"] == 20.0 and s["upside_to_iv_pct"] == 25.0
    assert s["consensus_target"] == 110.0 and s["cost_of_capital_pct"] == 10.0
    assert s["model_cagr10_pct"] == 20.0 and s["implied_cagr10_pct"] == 10.0
    # Legs: only the weighted ones, each at its own value from the method table (no display-only legs).
    assert [(l["method"], l["weight"]) for l in s["legs"]] == [("DCF", 0.5), ("Forward P/E", 0.5)]
    assert all(l["method"] != "SOTP (segments)" for l in s["legs"])
    assert s["scenarios"]["bull"]["target_12m"] == 150.0 and s["multiples"]["pe"] == 20.0
    assert s["risks"][0] == "NVDA risk one"


def test_extract_survives_an_empty_payload():
    from app.backend.services.report_compare import extract
    s = extract("X", {})
    assert s["target_12m"] is None and s["legs"] == [] and s["rating"] is None


# ── compare over sqlite ────────────────────────────────────────────────────

def test_compare_reads_latest_readable_report_and_scopes_by_user(rc):
    _run("a1", "NVDA", NOW - timedelta(days=40), _payload("NVDA", rating="Neutral", code="NEUTRAL", target=105.0))
    _run("a2", "NVDA", NOW - timedelta(days=2), _payload("NVDA", prior_rating="Neutral"))
    _run("b1", "AMD", NOW - timedelta(days=3), _payload("AMD", target=90.0, iv=80.0), user_id=7)        # mine
    _run("c1", "AVGO", NOW - timedelta(days=1), _payload("AVGO"), user_id=99)                         # someone else's
    _run("c2", "AVGO", NOW - timedelta(hours=1), _payload("AVGO"), checkpoint=1)                       # checkpoint
    res = rc.compare("NVDA vs AMD vs AVGO", user_id=7, now=NOW, fx_fn=_fx, holds={})
    assert [r["ticker"] for r in res["rows"]] == ["NVDA", "AMD"]
    assert res["missing"] == [{"ticker": "AVGO", "reason": "no_report"}]        # another user's run is never read
    nv = res["rows"][0]
    assert nv["run_id"] == "a2" and nv["freshness"]["band"] == "fresh" and nv["own_report"] is False
    assert [h["run_id"] for h in nv["history"]] == ["a1"] and nv["history"][0]["rating"] == "Neutral"
    assert res["rows"][1]["own_report"] is True
    # Signed-out-equivalent scope (no user): system reports only.
    res2 = rc.compare("NVDA vs AMD", user_id=None, now=NOW, fx_fn=_fx, holds={})
    assert [r["ticker"] for r in res2["rows"]] == ["NVDA"]


def test_compare_never_starts_a_run(rc, monkeypatch):
    from app.backend.services import queue_client

    def boom(*a, **k):
        raise AssertionError("compare must not enqueue an analysis")
    monkeypatch.setattr(queue_client, "enqueue_analysis", boom)
    res = rc.compare("compare MOH UNH", user_id=1, now=NOW, fx_fn=_fx, holds={})
    assert res["rows"] == [] and [m["ticker"] for m in res["missing"]] == ["MOH", "UNH"]


def test_summary_cache_is_versioned(rc):
    _run("a1", "NVDA", NOW, _payload("NVDA"))
    s1 = rc.summary_for("a1", "NVDA")
    row = db.query_one("SELECT version FROM compare_summaries WHERE run_id = ?", ["a1"])
    assert int(row["version"]) == rc.EXTRACT_VERSION
    db.execute("UPDATE compare_summaries SET version = 0, summary_json = ? WHERE run_id = ?", [json.dumps({"stale": 1}), "a1"])
    assert rc.summary_for("a1", "NVDA") == s1                       # old version re-read from the payload


def test_review_hold_withdraws_rating_and_target(rc):
    _run("a1", "NVDA", NOW, _payload("NVDA"))
    _run("b1", "AMD", NOW, _payload("AMD"))
    res = rc.compare("NVDA vs AMD", user_id=None, now=NOW, fx_fn=_fx, holds={"NVDA": {"reason": "filing"}})
    nv = res["rows"][0]
    assert nv["under_review"] and nv["rating"] == "Under review" and nv["target_12m"] is None
    assert nv["intrinsic_value"] is None and nv["scenarios"]["bull"]["target_12m"] is None
    assert nv["usd"]["target_12m"] is None and nv["target_vs_consensus_pct"] is None
    assert any(i["kind"] == "under_review" and i["tickers"] == ["NVDA"] for i in res["insights"])


def test_currency_rows_and_usd_column(rc):
    _run("h1", "09988.HK", NOW, _payload("09988.HK", ccy="HKD", price=80.0, target=100.0, iv=110.0, consensus=120.0))
    _run("s1", "D05.SI", NOW, _payload("D05.SI", ccy="SGD", price=40.0, target=44.0, iv=46.0, consensus=None))
    _run("u1", "NVDA", NOW, _payload("NVDA"))
    res = rc.compare("9988 vs D05 vs NVDA", user_id=None, now=NOW, fx_fn=_fx, holds={})
    by = {r["ticker"]: r for r in res["rows"]}
    assert by["09988.HK"]["currency"] == "HKD" and by["09988.HK"]["price"] == 80.0       # listing currency kept
    assert by["09988.HK"]["usd"]["price"] == pytest.approx(10.24) and by["09988.HK"]["fx_fallback"] is True
    assert by["D05.SI"]["usd"]["target_12m"] == pytest.approx(33.0)
    assert by["NVDA"]["usd"]["price"] == 100.0
    mix = next(i for i in res["insights"] if i["kind"] == "mixed_currencies")
    assert mix["values"]["currencies"] == ["HKD", "SGD", "USD"] and mix["values"]["fallback_fx"] is True


def test_unconvertible_currency_has_no_usd_figure(rc):
    _run("k1", "005930.KS", NOW, _payload("005930.KS", ccy="KRW"))
    res = rc.compare("005930.KS, NVDA", user_id=None, now=NOW, fx_fn=_fx, holds={})
    r = res["rows"][0]
    assert r["fx_to_usd"] is None and r["usd"]["price"] is None and r["price"] == 100.0   # never 1.0


def test_consensus_in_another_currency_is_not_compared(rc):
    p = _payload("09988.HK", ccy="HKD")
    p["data"]["dcf_range"]["09988.HK"]["consensus_at_run"]["currency"] = "USD"
    _run("h1", "09988.HK", NOW, p)
    r = rc.compare("9988", user_id=None, now=NOW, fx_fn=_fx, holds={})["rows"][0]
    assert r["target_vs_consensus_pct"] is None and r["usd"]["consensus_target"] is None


def test_peer_set_from_stored_reports(rc):
    _run("d", "D05.SI", NOW, _payload("D05.SI", ccy="SGD", profile="Money Center Bank (SG)"))
    _run("u", "U11.SI", NOW, _payload("U11.SI", ccy="SGD", profile="Money Center Bank (SG)"))
    _run("z", "Z74.SI", NOW, _payload("Z74.SI", ccy="SGD", profile="Telco / Infrastructure (SG)"))
    _run("n", "NVDA", NOW, _payload("NVDA"))
    res = rc.compare("Singapore banks", user_id=None, now=NOW, fx_fn=_fx, holds={})
    assert res["query"]["kind"] == "peers" and sorted(res["query"]["tickers"]) == ["D05.SI", "U11.SI"]
    assert res["query"]["peer"] == {"markets": ["SG"], "sectors": ["banks"], "of": None, "profile": None}


def test_peers_of_a_name(rc):
    for t in ("NVDA", "AVGO", "MRVL"):
        _run(t, t, NOW, _payload(t))
    _run("JPM", "JPM", NOW, _payload("JPM", profile="Money Center Bank"))
    res = rc.compare("peers of NVDA", user_id=None, now=NOW, fx_fn=_fx, holds={})
    assert res["query"]["kind"] == "peers_of" and res["query"]["tickers"][0] == "NVDA"
    assert "JPM" not in res["query"]["tickers"] and {"AVGO", "MRVL"} <= set(res["query"]["tickers"])


def test_cap_on_rows(rc):
    for i in range(12):
        t = f"T{i:02d}"
        _run(t, t, NOW, _payload(t))
    res = rc.compare(", ".join(f"T{i:02d}" for i in range(12)), user_id=None, now=NOW, fx_fn=_fx, holds={})
    assert len(res["rows"]) == rc.MAX_TICKERS and res["query"]["truncated"] == 12 - rc.MAX_TICKERS


# ── insights (pure) ────────────────────────────────────────────────────────

def _row(t, *, up_iv=None, up_t=None, vs_c=None, model=None, implied=None, rating="Overweight", age=1.0,
         run_at=None, ccy="USD", ke=None, bear=None, bull=None, price=100.0, prior=None, review=False):
    return {"ticker": t, "rating": rating, "under_review": review, "upside_to_iv_pct": up_iv, "upside_to_target_pct": up_t,
            "target_vs_consensus_pct": vs_c, "model_cagr10_pct": model, "implied_cagr10_pct": implied,
            "cost_of_capital_pct": ke, "price": price, "target_12m": 110.0, "consensus_target": 100.0, "currency": ccy,
            "fx_to_usd": 1.0, "fx_fallback": False,
            "scenarios": {"bear": {"target_12m": bear}, "base": {"target_12m": None}, "bull": {"target_12m": bull}},
            "freshness": {"age_days": age, "band": "fresh" if age < 7 else ("aging" if age <= 30 else "stale")},
            "run_at": _ts(run_at or (NOW - timedelta(days=age))), "change": {"prior_rating": prior}, "history": []}


def test_insight_rules():
    from app.backend.services.report_compare import insights
    rows = [_row("A", up_iv=30.0, up_t=10.0, vs_c=-25.0, model=20.0, implied=10.0, ke=12.0, bear=80, bull=160),
            _row("B", up_iv=-5.0, up_t=15.0, vs_c=5.0, model=8.0, implied=9.0, ke=8.0, bear=95, bull=115,
                 rating="Neutral", prior="Overweight"),
            _row("C", up_iv=10.0, up_t=2.0, age=60.0)]
    by = {i["kind"]: i for i in insights(rows, now=NOW)}
    assert by["cheapest_vs_value"]["tickers"] == ["A", "B"] and by["cheapest_vs_value"]["values"]["spread_pp"] == 35.0
    assert by["top_target_upside"]["tickers"] == ["B", "C"]
    assert by["widest_consensus_gap"]["tickers"] == ["A"] and by["widest_consensus_gap"]["values"]["direction"] == "below"
    assert by["growth_vs_implied"]["tickers"] == ["A", "B"] and by["growth_vs_implied"]["values"]["top_gap_pp"] == 10.0
    assert by["widest_scenario_range"]["tickers"] == ["A", "B"]
    assert by["cost_of_capital_spread"]["values"] == {"top": 12.0, "bottom": 8.0}
    assert by["rating_split"]["values"]["groups"] == {"Buy": ["A", "C"], "Hold": ["B"]}
    assert by["rating_changed"]["tickers"] == ["B"] and by["rating_changed"]["values"] == {"from": "Buy", "to": "Hold", "prior_date": None}
    assert by["stale_reports"]["tickers"] == ["C"]
    assert by["mixed_report_dates"]["values"]["span_days"] >= 58
    assert "mixed_currencies" not in by and "under_review" not in by


def test_insights_need_two_figures_and_skip_held_names():
    from app.backend.services.report_compare import insights
    rows = [_row("A", up_iv=30.0), _row("B", up_iv=None, review=True, rating="Under review")]
    kinds = {i["kind"] for i in insights(rows, now=NOW)}
    assert "cheapest_vs_value" not in kinds and "under_review" in kinds
    assert insights([], now=NOW) == []


def test_insights_same_rating_and_top_upside_dedup():
    from app.backend.services.report_compare import insights
    rows = [_row("A", up_iv=30.0, up_t=20.0), _row("B", up_iv=5.0, up_t=1.0)]
    kinds = [i["kind"] for i in insights(rows, now=NOW)]
    assert "rating_same" in kinds and "top_target_upside" not in kinds     # same leader as cheapest: said once


def test_freshness_bands():
    from app.backend.services.report_compare import freshness
    assert freshness(_ts(NOW - timedelta(days=2)), NOW)["band"] == "fresh"
    assert freshness(_ts(NOW - timedelta(days=10)), NOW)["band"] == "aging"
    assert freshness(_ts(NOW - timedelta(days=31)), NOW)["band"] == "stale"
    assert freshness("2026-11-26 11:22:44", NOW)["band"] == "aging"
    assert freshness(None, NOW)["band"] == "unknown"


# ── narrative guard ────────────────────────────────────────────────────────

def test_leak_guard():
    from app.backend.services.report_compare import leaked_figures
    src = "NVDA target USD 180.23 (19.8% upside); 1,250.50 and 2026-11-28; ke 12.20%"
    assert leaked_figures(src, "NVDA's 180.23 target is 19.8% above; 1250.5 and 12.2%.") == set()
    assert leaked_figures(src, "Upside of 25% to 200.") == {"25", "200"}
    assert leaked_figures(src, "Two of 3 names.") == set()                  # single digits are words


def _two_rows(rc):
    _run("a", "NVDA", NOW, _payload("NVDA"))
    _run("b", "AMD", NOW, _payload("AMD", target=90.0, iv=80.0))
    return rc.compare("NVDA vs AMD", user_id=None, now=NOW, fx_fn=_fx, holds={})


def test_narrative_ok_withheld_and_off(rc, monkeypatch):
    res = _two_rows(rc)
    good = rc.narrative(res, narrator=lambda s, u: "NVDA screens cheaper: 25.0% below its intrinsic value of USD 125.00.")
    assert good["status"] == "ok" and good["narrative"].startswith("NVDA")
    rc._N_CACHE.clear()
    bad = rc.narrative(res, narrator=lambda s, u: "NVDA could reach 400 in a year.")
    assert bad["status"] == "withheld" and bad["narrative"] is None and bad["leaked"] == ["400"]
    rc._N_CACHE.clear()
    monkeypatch.setenv("COMPARE_NARRATIVE", "off")
    assert rc.narrative(res, narrator=lambda s, u: "x")["status"] == "disabled"
    monkeypatch.setenv("COMPARE_NARRATIVE", "on")
    one = {"rows": res["rows"][:1], "insights": []}
    assert rc.narrative(one, narrator=lambda s, u: "x")["status"] == "too_few"
    assert rc.narrative(res, narrator=lambda s, u: None)["status"] == "unavailable"


@pytest.mark.parametrize("value", [None, "", "off", "0", "maybe"])
def test_narrative_defaults_off(rc, monkeypatch, value):
    if value is None:
        monkeypatch.delenv("COMPARE_NARRATIVE", raising=False)
    else:
        monkeypatch.setenv("COMPARE_NARRATIVE", value)
    res = _two_rows(rc)
    assert res["narrative_enabled"] is False
    assert rc.narrative(res, narrator=lambda s, u: "x")["status"] == "disabled"


@pytest.mark.parametrize("value", ["on", "1", "true", "YES"])
def test_narrative_on_only_when_explicit(rc, monkeypatch, value):
    monkeypatch.setenv("COMPARE_NARRATIVE", value)
    assert _two_rows(rc)["narrative_enabled"] is True


def test_narrative_facts_hold_only_stored_numbers(rc):
    res = _two_rows(rc)
    facts = rc.facts_block(res)
    assert "USD 120.00" in facts and "20.0% upside" in facts and "insight cheapest_vs_value" in facts


# ── routes ─────────────────────────────────────────────────────────────────

def _client(user_id=7):
    from app.backend.routes import compare as route
    from app.backend.routes import deps
    app = FastAPI()
    app.include_router(route.router)
    if user_id is not None:
        app.dependency_overrides[deps.require_user] = lambda: SimpleNamespace(id=user_id)
        app.dependency_overrides[route.optional_user_id] = lambda: user_id
    return TestClient(app)


def test_routes(rc, monkeypatch):
    monkeypatch.setattr(rc, "default_fx", _fx)
    _run("a", "NVDA", datetime.now() - timedelta(days=1), _payload("NVDA"))
    _run("b", "AMD", datetime.now() - timedelta(days=1), _payload("AMD"), user_id=7)
    c = _client()
    r = c.get("/reports/compare", params={"q": "NVDA vs AMD vs AVGO"})
    assert r.status_code == 200, r.text
    body = r.json()
    assert [x["ticker"] for x in body["rows"]] == ["NVDA", "AMD"] and body["missing"][0]["ticker"] == "AVGO"
    assert c.get("/reports/compare", params={"tickers": "NVDA,AMD"}).json()["query"]["tickers"] == ["NVDA", "AMD"]
    assert c.get("/reports/compare").status_code == 422
    u = c.get("/reports/compare/universe").json()
    assert {x["ticker"] for x in u} == {"NVDA", "AMD"}
    monkeypatch.setattr(rc, "_default_narrator", lambda s, u: "Two reports compared.")
    n = c.post("/reports/compare/narrative", json={"tickers": ["NVDA", "AMD"]})
    assert n.status_code == 200 and n.json()["status"] == "ok"
    assert c.post("/reports/compare/narrative", json={"tickers": ["NVDA"]}).status_code == 422


def test_signed_out_reads_system_reports_only(rc, monkeypatch):
    """Owner 2026-12-04: signed-out visitors compare covered names, and never see any user's own run."""
    monkeypatch.setattr(rc, "default_fx", _fx)
    monkeypatch.setattr(rc, "_held", lambda: {})
    _run("sys-nvda", "NVDA", datetime.now() - timedelta(days=1), _payload("NVDA"))
    _run("own-amd", "AMD", datetime.now() - timedelta(days=1), _payload("AMD"), user_id=7)
    _run("own-nvda", "NVDA", datetime.now(), _payload("NVDA", target=999.0), user_id=7)   # newer, user-owned
    c = _client(user_id=None)
    r = c.get("/reports/compare", params={"q": "NVDA vs AMD"})
    assert r.status_code == 200, r.text
    body = r.json()
    assert [x["ticker"] for x in body["rows"]] == ["NVDA"] and body["rows"][0]["run_id"] == "sys-nvda"
    assert [m["ticker"] for m in body["missing"]] == ["AMD"]
    assert "own-" not in r.text and "999" not in r.text
    u = c.get("/reports/compare/universe")
    assert u.status_code == 200 and [(x["ticker"], x["run_id"]) for x in u.json()] == [("NVDA", "sys-nvda")]
    # An invalid token reads as signed out, never as someone.
    bad = c.get("/reports/compare/universe", headers={"Authorization": "Bearer not-a-token"})
    assert bad.status_code == 200 and [x["run_id"] for x in bad.json()] == ["sys-nvda"]
    # The narrative stays signed-in.
    assert c.post("/reports/compare/narrative", json={"tickers": ["NVDA", "AMD"]}).status_code == 401


def test_signed_out_service_scope_never_reads_user_runs(rc):
    _run("sys", "MSFT", NOW, _payload("MSFT"))
    _run("mine", "MSFT", NOW + timedelta(hours=1), _payload("MSFT"), user_id=7)
    _run("theirs", "AAPL", NOW, _payload("AAPL"), user_id=8)
    anon = rc.readable_index(None)
    assert set(anon) == {"MSFT"} and anon["MSFT"]["run_id"] == "sys" and anon["MSFT"]["history"] == []
    me = rc.readable_index(7)
    assert me["MSFT"]["run_id"] == "mine" and "AAPL" not in me


def test_signed_out_closed_when_free_tier_disallows(rc, monkeypatch):
    from app.backend.services import billing
    monkeypatch.setitem(billing.FREE_TIER, "signed_out_reads", False)
    c = _client(user_id=None)
    assert c.get("/reports/compare/universe").status_code == 401
    assert c.get("/reports/compare", params={"q": "NVDA vs AMD"}).status_code == 401


def test_auth_gate_lists_compare_as_public_get_only():
    from app.backend.auth_gate import _is_public_read
    assert _is_public_read("GET", "/reports/compare") and _is_public_read("GET", "/reports/compare/universe")
    assert not _is_public_read("POST", "/reports/compare/narrative")
    assert not _is_public_read("GET", "/reports/compare/narrative")
    assert not _is_public_read("POST", "/reports/compare")


def test_hidden_runs_are_skipped(rc):
    """Owner 2026-12-04: a run on the History hide list is not compared (by run_id or archive_run_id)."""
    _run("keep", "NVDA", NOW - timedelta(days=2), _payload("NVDA"))
    _run("gone", "NVDA", NOW, _payload("NVDA"))
    _run("amd-web", "AMD", NOW, _payload("AMD"))
    db.execute("UPDATE web_runs SET archive_run_id = ? WHERE run_id = ?", ["arch-amd", "amd-web"])
    db.execute("INSERT INTO history_hidden_runs (run_id, hidden_at) VALUES (?, ?)", ["gone", _ts(NOW)])
    db.execute("INSERT INTO history_hidden_runs (run_id, hidden_at) VALUES (?, ?)", ["arch-amd", _ts(NOW)])
    idx = rc.readable_index(None)
    assert idx["NVDA"]["run_id"] == "keep" and "AMD" not in idx
    assert all(h["run_id"] != "gone" for h in idx["NVDA"]["history"])


def test_china_is_an_explicit_list():
    from app.backend.services.report_compare import CHINA_EXPOSURE_LISTINGS, china_exposed, classify, matches_peer
    for t in ("00005.HK", "02888.HK", "01299.HK", "00388.HK", "00001.HK", "D05.SI", "NVDA"):
        assert not china_exposed(t), t
    for t in ("00700.HK", "BABA", "PDD", "00939.HK", "600519.SS", "000002.SZ", "900905.SS"):
        assert china_exposed(t), t
    assert not matches_peer(classify("00005.HK"), ["CN"], [])
    assert matches_peer(classify("00005.HK"), ["HK"], [])
    assert matches_peer(classify("PDD", covered_market="US-China"), ["CN"], [])
    assert not matches_peer(classify("PDD"), ["US"], [])
    # Every covered China name is on the list.
    from src.data.covered_universe import load
    for e in load():
        if e["market"] in ("HK", "US-China"):
            assert e["ticker"] in CHINA_EXPOSURE_LISTINGS, e["ticker"]


def test_old_buy_and_new_overweight_are_the_same_rating():
    from app.backend.services.report_compare import insights, plain_rating
    assert plain_rating("Overweight") == plain_rating("Buy") == "Buy"
    assert plain_rating("Short") == "Sell" and plain_rating("Neutral", "NEUTRAL") == "Hold"
    assert plain_rating("Overweight", under_review=True) == "Under review" and plain_rating(None) is None
    rows = [_row("A", rating="Overweight", prior="Buy"), _row("B", rating="Buy")]
    kinds = {i["kind"]: i for i in insights(rows, now=NOW)}
    assert "rating_changed" not in kinds and kinds["rating_same"]["values"]["rating"] == "Buy"


def test_china_ai_players_is_a_peer_set_of_ai_names_only():
    """Owner, 2026-12-05: "China ai players" started an analysis. It is a peer set: China x AI, where AI means the
    AI / compute industries plus the named platforms, never every China internet platform."""
    from app.backend.services.report_compare import classify, matches_peer, parse_query
    q = parse_query("China ai players", {})
    assert q["kind"] == "peers" and q["peer"]["markets"] == ["CN"] and q["peer"]["sectors"] == ["ai"]
    hit = lambda t: matches_peer(classify(t), ["CN"], ["ai"])  # noqa: E731
    for t in ("09988.HK", "00700.HK", "09888.HK", "00020.HK", "09660.HK", "03896.HK", "00981.HK"):
        assert hit(t), t
    for t in ("03690.HK", "PDD", "JD", "01810.HK", "00005.HK", "NVDA"):
        assert not hit(t), t
    assert parse_query("US AI", {})["peer"] == {"markets": ["US"], "sectors": ["ai"], "of": None}
    assert matches_peer(classify("NVDA"), ["US"], ["ai"]) and matches_peer(classify("CRWV"), ["US"], ["ai"])
    # "ai" is a whole word: retail and airlines are not AI.
    assert parse_query("US retail", {})["peer"]["sectors"] == ["consumer"]
