"""P1-7 Describe a screen: field catalogue validation, unit conversion, the deterministic fast path,
the parse cache, the rate limit, metric conversion and saved-screen CRUD with owner isolation.

No network: the model is a stub passed as llm_caller (or monkeypatched _default_llm), FX is a
lambda, and the db layer points at a throwaway SQLite file."""
from __future__ import annotations

import asyncio
import json
import re
from pathlib import Path

import pytest
from fastapi import HTTPException

from app.backend.services import screener_ai as A

FX = {"HKD": 0.128, "SGD": 0.74}.get


@pytest.fixture(autouse=True)
def _fresh():
    A.clear_cache()
    A.reset_rate_limits()
    yield
    A.clear_cache()
    A.reset_rate_limits()


@pytest.fixture()
def temp_db(monkeypatch, tmp_path):
    from src.data import db
    monkeypatch.delenv("DATABASE_URL", raising=False)
    monkeypatch.setenv("RUN_ARCHIVE_PATH", str(tmp_path / "screener_ai_test.db"))
    db.close_all_connections()
    A._READY["v"] = False
    yield db
    db.close_all_connections()
    A._READY["v"] = False


def _by_field(filters):
    return {(f["field"], f["op"]): f["value"] for f in filters}


# ── validation ─────────────────────────────────────────────────────────────

def test_unknown_field_is_dropped_and_reported():
    valid, dropped, _ = A.validate_filters([
        {"field": "pe", "op": "lte", "value": 15},
        {"field": "moat_score", "op": "gte", "value": 80},
    ], fx=FX)
    assert [f["field"] for f in valid] == ["pe"]
    assert len(dropped) == 1 and "moat_score" in dropped[0]


def test_bad_op_and_bad_enum_value_dropped():
    valid, dropped, _ = A.validate_filters([
        {"field": "pe", "op": "contains", "value": 15},
        {"field": "sector", "op": "eq", "value": "Crypto"},
        {"field": "market", "op": "eq", "value": "hk"},
    ], fx=FX)
    assert valid == [{"field": "market", "op": "eq", "value": "HK"}]
    assert len(dropped) == 2


def test_unit_conversion_percent_multiple_and_money():
    valid, dropped, _ = A.validate_filters([
        {"field": "rev_growth", "op": "gte", "value": "30%"},
        {"field": "pe", "op": "<", "value": "15x"},
        {"field": "market_cap_usd", "op": "gte", "value": "$10bn"},
        {"field": "div_yield", "op": "gt", "value": 4},
    ], fx=FX)
    got = _by_field(valid)
    assert dropped == []
    assert got[("rev_growth", "gte")] == 30.0
    assert got[("pe", "lt")] == 15.0
    assert got[("market_cap_usd", "gte")] == 10e9
    assert got[("div_yield", "gt")] == 4.0


def test_foreign_currency_cap_converted_or_dropped():
    valid, _, _ = A.validate_filters([{"field": "market_cap_usd", "op": "gte", "value": "HK$80bn"}], fx=FX)
    assert valid[0]["value"] == pytest.approx(80e9 * 0.128)
    valid, dropped, _ = A.validate_filters([{"field": "market_cap_usd", "op": "gte", "value": "HK$80bn"}],
                                           fx=lambda c: None)
    assert valid == [] and "HKD" in dropped[0]


def test_bare_small_cap_number_read_as_billions():
    valid, _, _ = A.validate_filters([{"field": "market_cap_usd", "op": "lte", "value": 5}], fx=FX)
    assert valid[0]["value"] == 5e9


def test_ranges_are_clamped_and_noted():
    valid, dropped, notes = A.validate_filters([
        {"field": "composite", "op": "gte", "value": 140},
        {"field": "pe", "op": "between", "value": [30, -5]},
    ], fx=FX)
    got = _by_field(valid)
    assert dropped == []
    assert got[("composite", "gte")] == 100
    assert got[("pe", "between")] == [0.0, 30.0]
    assert len(notes) == 2


def test_magnitude_on_non_money_field_rejected():
    valid, dropped, _ = A.validate_filters([{"field": "pe", "op": "lte", "value": "15bn"}], fx=FX)
    assert valid == [] and dropped


def test_sector_in_single_collapses_to_eq():
    valid, _, _ = A.validate_filters([{"field": "sector", "op": "in", "value": ["technology"]}], fx=FX)
    assert valid == [{"field": "sector", "op": "eq", "value": "Technology"}]


# ── deterministic fast path ────────────────────────────────────────────────

def _rules(q):
    raw, left = A.parse_rules(q, fx=FX)
    valid, dropped, _ = A.validate_filters(raw, fx=FX)
    return _by_field(valid), left, dropped


def test_rules_owner_example_hk_tech():
    got, left, dropped = _rules("profitable HK tech under 15x earnings with net cash")
    assert left == [] and dropped == []
    assert got == {("market", "eq"): "HK", ("theme", "eq"): "china_tech", ("pe", "lte"): 15.0,
                   ("net_margin", "gt"): 0.0, ("net_cash_pct_mcap", "gt"): 0.0}


def test_rules_us_semis_growth():
    got, left, _ = _rules("US semis with revenue growth over 30%")
    assert left == []
    assert got == {("market", "eq"): "US", ("industry", "contains"): "Semiconductor",
                   ("rev_growth", "gte"): 30.0}


@pytest.mark.parametrize("q,key,val", [
    ("P/E below 20", ("pe", "lte"), 20.0),
    ("EV/EBITDA under 8x", ("ev_ebitda", "lte"), 8.0),
    ("ROE above 15%", ("roe", "gte"), 15.0),
    ("over 40% gross margins", ("gross_margin", "gte"), 40.0),
    ("dividend yield over 4%", ("div_yield", "gte"), 4.0),
    ("forward P/E under 12", ("fwd_pe", "lte"), 12.0),
    ("market cap over $50bn", ("market_cap_usd", "gte"), 50e9),
    ("under S$2bn", ("market_cap_usd", "lte"), 2e9 * 0.74),
    ("large caps", ("market_cap_usd", "gte"), 10e9),
    ("mid caps", ("market_cap_usd", "between"), [2e9, 10e9]),
    ("loss-making biotechs", ("net_margin", "lt"), 0.0),
    ("cheapest Singapore REITs", ("sort", "eq"), "valuation"),
])
def test_rules_patterns(q, key, val):
    got, left, _ = _rules(q)
    assert left == [], left
    assert got[key] == pytest.approx(val) if not isinstance(val, str) else got[key] == val


def test_rules_currency_prefix_is_not_a_market():
    got, _, _ = _rules("HK stocks over HK$80bn market cap")
    assert got[("market", "eq")] == "HK"
    assert got[("market_cap_usd", "gte")] == pytest.approx(80e9 * 0.128)


def test_rules_pronoun_us_is_not_a_market_and_turnover_not_over():
    raw, left = A.parse_rules("show us turnover 5x earnings", fx=FX)
    assert not any(f["field"] == "market" for f in raw)
    assert "turnover" in left


def test_frontend_examples_all_parse_on_the_rules_path():
    ts = (Path(__file__).resolve().parents[1] / "app" / "frontend" / "src" / "lib" / "screenerAi.ts").read_text(
        encoding="utf-8")
    block = ts.split("export const EXAMPLE_PROMPTS", 1)[1].split("];", 1)[0]
    examples = re.findall(r"'([^']+)'", block)
    assert len(examples) >= 4
    for q in examples:
        got, left, dropped = _rules(q)
        assert left == [] and dropped == [] and got, (q, left, dropped)


def test_china_maps_to_hong_kong_listings_with_a_note():
    stub = _Stub(None)
    res = A.parse_query("Chinese internet names with net cash and P/E below 20", llm_caller=stub, fx=FX)
    assert stub.calls == 0
    assert _by_field(res["filters"])[("market", "eq")] == "HK"
    assert any("Hong Kong listings" in n for n in res["notes"])


def test_uncovered_markets_reported_not_applied():
    """Mainland A-shares are still not held: reported, never applied to whichever market is on screen."""
    stub = _Stub(None)
    res = A.parse_query("A-shares under 10x earnings", llm_caller=stub, fx=FX)
    assert stub.calls == 0
    assert not any(f["field"] == "market" for f in res["filters"])
    assert any(u.startswith("mainland A-shares") for u in res["unparsed"])


# ── Japan and Korea (owner, 2026-12-06) ─────────────────────────────────────

FX_JK = {"HKD": 0.128, "SGD": 0.74, "JPY": 0.0067, "KRW": 0.00072}.get


@pytest.mark.parametrize("q, market", [
    ("Japanese banks under 1x book", "JP"), ("TOPIX stocks with net cash", "JP"), ("Nikkei names ROE above 10%", "JP"),
    ("tokyo listed autos", "JP"), ("Korean chip stocks with P/E under 15", "KR"), ("KOSDAQ biotech", "KR"),
    ("south korea banks", "KR"), ("KOSPI dividend stocks", "KR"),
])
def test_japan_and_korea_are_markets(q, market):
    got, _, _ = _rules(q)
    assert got[("market", "eq")] == market
    assert not A.market_notes(q)[0]                          # nothing reported as uncovered


def test_japan_korea_in_the_catalogue():
    assert {"JP", "KR"} <= set(A.FIELDS["market"]["values"])


@pytest.mark.parametrize("q, usd", [
    ("Japan companies over ¥1tn", 1e12 * 0.0067), ("japan market cap over JPY 500bn", 500e9 * 0.0067),
    ("korea market cap over 5tn won", 5e12 * 0.00072), ("korean names over ₩10tn", 10e12 * 0.00072),
])
def test_yen_and_won_amounts_convert_at_fx(q, usd):
    raw, left = A.parse_rules(q, fx=FX_JK)
    filters, dropped, _ = A.validate_filters(raw, fx=FX_JK)
    cap = [f for f in filters if f["field"] == "market_cap_usd"]
    assert cap and cap[0]["value"] == pytest.approx(usd) and not dropped


def test_high_dividend_is_a_disclosed_four_percent():
    stub = _Stub(None)
    res = A.parse_query("Japan high dividend stocks", llm_caller=stub, fx=FX_JK)
    assert stub.calls == 0
    f = _by_field(res["filters"])
    assert f[("market", "eq")] == "JP" and f[("div_yield", "gte")] == A.HIGH_YIELD_PCT == 4.0
    assert any("High dividend" in n for n in res["notes"])


def test_hundred_q_score_rule():
    got, left, _ = _rules("US names scoring over 70% on the 100-question checklist")
    assert left == [] and got[("hq_score", "gte")] == 70.0
    got, left, _ = _rules("100-question score above 60%")
    assert left == [] and got[("hq_score", "gte")] == 60.0


def test_rules_leave_vague_words_for_the_model():
    _, left, _ = _rules("turnaround stocks with strong balance sheets")
    assert "turnaround" in left and "balance" in left


# ── parse_query: fast path, model path, cache, rate limit ─────────────────

class _Stub:
    def __init__(self, out):
        self.out, self.calls = out, 0

    def __call__(self, system, user):
        self.calls += 1
        assert "json" in (system + user).lower()          # DeepSeek/DashScope json_mode rule
        assert "FIELD CATALOGUE" in user
        return self.out


def test_fast_path_never_calls_model():
    stub = _Stub(None)
    res = A.parse_query("US semis with revenue growth over 30%", llm_caller=stub, fx=FX)
    assert stub.calls == 0
    assert res["source"] == "rules" and res["unparsed"] == [] and res["cost_usd"] == 0.0
    assert "Revenue growth" in res["explanation"]


def test_model_path_validates_and_reports_unparsed(temp_db):
    stub = _Stub(A._ParseOut(filters=[
        {"field": "score_valuation", "op": "gte", "value": 70},
        {"field": "net_cash_pct_mcap", "op": "gt", "value": 0},
        {"field": "altman_z", "op": "gte", "value": 3},
    ], unparsed=["founder-led"], explanation="cheap = high valuation score"))
    res = A.parse_query("cheap founder-led stocks with strong balance sheets", llm_caller=stub, fx=FX,
                        rate_key="u:1", user_id=1)
    assert stub.calls == 1 and res["source"] == "ai"
    assert {f["field"] for f in res["filters"]} == {"score_valuation", "net_cash_pct_mcap"}
    assert "founder-led" in res["unparsed"]
    assert any("altman_z" in u for u in res["unparsed"])


def test_cache_by_normalized_query(temp_db):
    stub = _Stub(A._ParseOut(filters=[{"field": "score_valuation", "op": "gte", "value": 70}]))
    a = A.parse_query("Turnaround   stocks!", llm_caller=stub, fx=FX)
    b = A.parse_query("turnaround stocks", llm_caller=stub, fx=FX)
    assert stub.calls == 1
    assert a["cached"] is False and b["cached"] is True and b["cost_usd"] == 0.0
    assert a["filters"] == b["filters"]


def test_model_unavailable_falls_back_to_rules_and_is_not_cached(temp_db):
    stub = _Stub(None)
    res = A.parse_query("HK tech with great management", llm_caller=stub, fx=FX)
    assert res["source"] == "rules_partial"
    assert _by_field(res["filters"]) == {("market", "eq"): "HK", ("theme", "eq"): "china_tech"}
    assert any("management" in u for u in res["unparsed"])
    A.parse_query("HK tech with great management", llm_caller=stub, fx=FX)
    assert stub.calls == 2


def test_rate_limit_applies_to_model_calls_only(temp_db, monkeypatch):
    monkeypatch.setattr(A, "LIMITS_SIGNED_OUT", ((2, 3600),))
    stub = _Stub(A._ParseOut(filters=[]))
    for i in range(2):
        A.parse_query(f"vague query number {i}", llm_caller=stub, fx=FX, rate_key="ip:1.2.3.4")
    with pytest.raises(A.RateLimited):
        A.parse_query("vague query number 3", llm_caller=stub, fx=FX, rate_key="ip:1.2.3.4")
    # rules and cache hits still work for the limited caller
    A.parse_query("US semis with revenue growth over 30%", llm_caller=stub, fx=FX, rate_key="ip:1.2.3.4")
    A.parse_query("vague query number 0", llm_caller=stub, fx=FX, rate_key="ip:1.2.3.4")
    # another caller is unaffected
    A.parse_query("vague query number 4", llm_caller=stub, fx=FX, rate_key="ip:5.6.7.8")


def test_empty_and_long_queries_rejected():
    with pytest.raises(ValueError):
        A.parse_query("   ")
    with pytest.raises(ValueError):
        A.parse_query("x" * (A.MAX_QUERY_CHARS + 1))


def test_route_parse_maps_rate_limit_to_429(monkeypatch):
    from app.backend.routes import screener as R

    def boom(*a, **k):
        raise A.RateLimited(42)
    monkeypatch.setattr(A, "parse_query", boom)

    class _Req:
        headers = {}
        client = type("C", (), {"host": "9.9.9.9"})()
        state = type("S", (), {})()
    with pytest.raises(HTTPException) as ei:
        asyncio.run(R.parse_screen(R.ParseRequest(query="anything"), _Req(), None))
    assert ei.value.status_code == 429 and ei.value.headers["Retry-After"] == "42"


# ── metric values ──────────────────────────────────────────────────────────

def test_convert_metrics_units_v2():
    got = A.convert_metrics({"metric_units": 2, "pe": 14.2, "rev_growth": 0.31, "net_margin": -0.05,
                             "net_cash_to_mcap": 0.2, "div_yield": 0.045, "fcf_yield": 0.065, "price_1y": 25.0,
                             "roe": None})
    assert got == {"pe": 14.2, "rev_growth": 31.0, "net_margin": -5.0, "net_cash_pct_mcap": 20.0,
                   "div_yield": 4.5, "fcf_yield": 6.5, "price_1y": 25.0}


@pytest.mark.parametrize("key", ["div_yield", "fcf_yield"])
def test_half_percent_yield_never_reads_as_fifty(key):
    got = A.convert_metrics({"metric_units": 2, key: 0.005})
    assert got[key] == pytest.approx(0.5)
    # and a large yield is not shrunk either: 1.2 (120%) stays 120, never "already percent"
    assert A.convert_metrics({"metric_units": 2, key: 1.2})[key] == pytest.approx(120.0)


def test_v1_rows_drop_only_the_ambiguous_fcf_yield():
    """_fetch_ticker_metrics before the unit stamp: fcf_yield was a ratio or a percent depending on
    the branch, so it is missing; every other field had one known unit and is kept."""
    v1 = {"last_earnings_date": "2026-10-30", "fcf_yield": 5.0, "div_yield": 0.005, "pe": 20.0,
          "rev_growth": 0.1, "price_1y": 12.0}
    got = A.convert_metrics(v1)
    assert "fcf_yield" not in got
    assert got == {"div_yield": 0.5, "pe": 20.0, "rev_growth": 10.0, "price_1y": 12.0}


def test_legacy_fetcher_rows_keep_only_multiples():
    legacy = {"pe": 9.0, "pb": 0.8, "div_yield": 0.5, "roe": 12.0, "fcf_yield": 7.0, "price_1y": 0.2}
    assert A.convert_metrics(legacy) == {"pe": 9.0, "pb": 0.8}


def test_fetch_ticker_metrics_stamps_units_and_fcf_fallback_is_a_ratio(monkeypatch):
    from app.backend.services import screener_service as S

    def fake_get(url, params, timeout=10):
        if url.endswith("/ratios-ttm"):
            return [{"priceToFreeCashFlowRatioTTM": 200.0, "dividendYieldTTM": 0.005}]
        if url.endswith("/key-metrics-ttm"):
            return [{"peRatioTTM": 12.0}]
        return []
    monkeypatch.setattr(S, "_fmp_get", fake_get)
    m = S._fetch_ticker_metrics("ZZZZ", "k")
    assert m["metric_units"] == S.METRIC_UNITS_VERSION == 2
    assert m["fcf_yield"] == pytest.approx(0.005)          # 1 / 200, a ratio -- was 0.5 (percent)
    got = A.convert_metrics(m)
    assert got["fcf_yield"] == pytest.approx(0.5) and got["div_yield"] == pytest.approx(0.5)


def test_metrics_for_reads_kg_cache_including_expired(temp_db):
    db = temp_db
    db.execute("CREATE TABLE IF NOT EXISTS kg_ticker_metrics (ticker TEXT PRIMARY KEY, sector TEXT, industry TEXT, "
               "ttm_metrics_json TEXT, ttm_fetched_at TEXT, ttm_expires_at TEXT, last_earnings_date TEXT, "
               "source TEXT)")
    db.execute("INSERT INTO kg_ticker_metrics (ticker, ttm_metrics_json, ttm_expires_at) VALUES (?, ?, ?)",
               ["AAPL", json.dumps({"metric_units": 2, "pe": 30.0, "roe": 1.5}), "2000-01-01T00:00:00"])
    out = A.metrics_for(["AAPL", "MSFT", "AAPL"])
    assert out["metrics"] == {"AAPL": {"pe": 30.0, "roe": 150.0}}
    assert out["missing"] == ["MSFT"]


def test_metrics_for_adds_hundred_q_scores(temp_db):
    db = temp_db
    db.execute("CREATE TABLE IF NOT EXISTS hq_watchlist (ticker TEXT PRIMARY KEY, tier TEXT NOT NULL, "
               "composite_pct REAL, quant_composite_pct REAL, qual_composite_pct REAL)")
    db.execute("INSERT INTO hq_watchlist (ticker, tier, composite_pct, quant_composite_pct) VALUES (?, ?, ?, ?)",
               ["MSFT", "active_pass", 0.72, 0.8])
    out = A.metrics_for(["MSFT"])
    assert out["metrics"] == {"MSFT": {"hq_score": 72.0, "hq_quant": 80.0}}


def test_fetch_ticker_metrics_computes_net_cash(monkeypatch):
    from app.backend.services import screener_service as S

    def fake_get(url, params, timeout=10):
        if url.endswith("/key-metrics-ttm"):
            return [{"marketCap": 100.0, "enterpriseValueTTM": 80.0, "peRatioTTM": 12.0}]
        return []
    monkeypatch.setattr(S, "_fmp_get", fake_get)
    m = S._fetch_ticker_metrics("ZZZZ", "k")
    assert m["net_cash_to_mcap"] == pytest.approx(0.2)


# ── saved screens ──────────────────────────────────────────────────────────

class _U:
    def __init__(self, uid):
        self.id = uid


def test_saved_screen_crud_and_isolation(temp_db):
    from app.backend.routes import screener as R
    alice, bob = _U(1), _U(2)
    body = R.SavedScreenIn(name="  HK value ", query="profitable HK tech under 15x earnings",
                           filters=[{"field": "market", "op": "eq", "value": "HK"},
                                    {"field": "pe", "op": "lte", "value": 15}])
    row = asyncio.run(R.create_saved_screen(body, alice))
    assert row["name"] == "HK value" and row["filters"][1] == {"field": "pe", "op": "lte", "value": 15.0}

    assert [r["id"] for r in asyncio.run(R.list_saved_screens(alice))["items"]] == [row["id"]]
    assert asyncio.run(R.list_saved_screens(bob))["items"] == []
    for call in (lambda: R.get_saved_screen(row["id"], bob),
                 lambda: R.update_saved_screen(row["id"], R.SavedScreenPatch(name="mine"), bob),
                 lambda: R.delete_saved_screen(row["id"], bob)):
        with pytest.raises(HTTPException) as ei:
            asyncio.run(call())
        assert ei.value.status_code == 404

    upd = asyncio.run(R.update_saved_screen(row["id"], R.SavedScreenPatch(name="HK cheap"), alice))
    assert upd["name"] == "HK cheap" and upd["filters"] == row["filters"]
    assert asyncio.run(R.delete_saved_screen(row["id"], alice)) == {"deleted": True}
    assert asyncio.run(R.list_saved_screens(alice))["items"] == []


def test_saved_screen_rejects_invalid_filters(temp_db):
    from app.backend.routes import screener as R
    body = R.SavedScreenIn(name="bad", filters=[{"field": "moat", "op": "gte", "value": 1}])
    with pytest.raises(HTTPException) as ei:
        asyncio.run(R.create_saved_screen(body, _U(1)))
    assert ei.value.status_code == 422


def test_saved_routes_require_auth():
    from app.backend.routes import deps
    with pytest.raises(HTTPException) as ei:
        deps.require_user(authorization=None, db=None)
    assert ei.value.status_code == 401


def test_saved_screen_cap(temp_db, monkeypatch):
    monkeypatch.setattr(A, "MAX_SAVED_PER_USER", 1)
    A.create_saved(1, "one", "", [])
    with pytest.raises(A.TooMany):
        A.create_saved(1, "two", "", [])


# ── frontend mirror ────────────────────────────────────────────────────────

def test_frontend_field_meta_covers_catalogue():
    ts = (Path(__file__).resolve().parents[1] / "app" / "frontend" / "src" / "lib" / "screenerAi.ts").read_text(
        encoding="utf-8")
    block = ts.split("export const FIELD_META", 1)[1].split("\n};", 1)[0]
    keys = set(re.findall(r"^\s+([a-z_0-9]+):\s*\{", block, flags=re.M))
    assert keys == set(A.FIELDS), (keys ^ set(A.FIELDS))


# ── 2026-12-06 stress-test regressions ─────────────────────────────────────
# Owner: "Singapore REIT with yield more than 6%" returned zero rows. The parse was right; the SG
# screener build fetched every .SI metric, scored it and threw it away, so kg_ticker_metrics (the
# only source of POST /screener/metrics) held no SG rows and every metric filter failed every row.

def _sg_build(monkeypatch):
    from app.backend.services import screener_service as S
    universe = [
        {"canonical": "N2IU.SI", "sector": "Real Estate", "industry": "REIT - Diversified", "name": "MPACT",
         "market_cap": 5.9e9},
        {"canonical": "D05.SI", "sector": "Financial Services", "industry": "Banks - Regional", "name": "DBS",
         "market_cap": 1.2e11},
        {"canonical": "ZZZ.SI", "sector": "Industrials", "industry": "Conglomerates", "name": "Rate-limited",
         "market_cap": 1e9},
    ]
    fetched = {
        "N2IU.SI": {"ticker": "N2IU.SI", "metric_units": 2, "pe": 14.0, "pb": 0.63, "roe": 0.04,
                    "div_yield": 0.0714},
        "D05.SI": {"ticker": "D05.SI", "metric_units": 2, "pe": 11.0, "pb": 1.9, "roe": 0.17, "div_yield": 0.055},
        "ZZZ.SI": {"ticker": "ZZZ.SI", "metric_units": 2, "pe": None, "pb": None, "roe": None,
                   "rev_growth": None, "price_1y": None},
    }
    monkeypatch.setattr(S, "_intl_universe", lambda m: (universe, {}, {}, {}))
    monkeypatch.setattr(S, "_get_fmp_key", lambda: None)
    monkeypatch.setattr(S, "_fetch_ticker_metrics", lambda t, k: dict(fetched[t]))
    monkeypatch.setattr(S, "_compute_fast_vgpm_universe", lambda rows: {})
    monkeypatch.setattr(S, "overlay_exchange_quotes", lambda res, ex: res)
    monkeypatch.setattr(S, "_set_cached", lambda *a, **k: None)
    return S._build_sg_screener("sg_test")


def test_sg_build_persists_metrics_so_sreit_yield_screen_has_rows(temp_db, monkeypatch):
    res = _sg_build(monkeypatch)
    assert res["total"] == 3
    out = A.metrics_for(["N2IU.SI", "D05.SI", "ZZZ.SI"])
    assert out["metrics"]["N2IU.SI"]["div_yield"] == pytest.approx(7.14)
    assert out["metrics"]["D05.SI"]["roe"] == pytest.approx(17.0)
    assert out["missing"] == ["ZZZ.SI"]                     # an all-None (rate-limited) fetch is not cached
    # sector/industry land in their columns; the build's private keys are not stored
    row = dict(temp_db.query("SELECT sector, industry, ttm_metrics_json FROM kg_ticker_metrics "
                             "WHERE ticker = ?", ["N2IU.SI"])[0])
    assert (row["sector"], row["industry"]) == ("Real Estate", "REIT - Diversified")
    assert not any(k.startswith("_") for k in json.loads(row["ttm_metrics_json"]))
    # the owner's query, end to end, keeps the REIT
    parsed = A.parse_query("Singapore REIT with yield more than 6%", llm_caller=_Stub(None), fx=FX)
    by = _by_field(parsed["filters"])
    reit = next(i for i in res["items"] if i["symbol"] == "N2IU.SI")
    assert by[("market", "eq")] == "SG"
    assert by[("industry", "contains")].lower() in reit["industry"].lower()
    assert out["metrics"]["N2IU.SI"]["div_yield"] >= by[("div_yield", "gte")]


def test_sg_persist_skips_rows_served_from_kg_cache(temp_db):
    from app.backend.services import screener_service as S
    n = S._persist_sg_metrics({"A.SI": {"pe": 5.0, "_sector": "X"}, "B.SI": {"pe": 6.0}}, {"A.SI": {"pe": 5.0}})
    assert n == 1
    assert set(A.metrics_for(["A.SI", "B.SI"])["metrics"]) == {"B.SI"}


@pytest.mark.parametrize("q,expect", [
    ("S-REITs yielding above 7%", {("market", "eq"): "SG", ("industry", "contains"): "REIT",
                                   ("div_yield", "gte"): 7.0}),
    ("S-REITs trading below book", {("market", "eq"): "SG", ("industry", "contains"): "REIT", ("pb", "lt"): 1.0}),
    ("singapore industrial reits", {("market", "eq"): "SG", ("industry", "contains"): "REIT - Industrial"}),
    ("HK property developers trading below book", {("market", "eq"): "HK", ("pb", "lt"): 1.0,
                                                   ("industry", "contains"): "Real Estate - Development"}),
    ("chip stocks with P/E under 30", {("industry", "contains"): "Semiconductor", ("pe", "lte"): 30.0}),
    ("US healthcare REITs yielding over 5%", {("market", "eq"): "US", ("div_yield", "gte"): 5.0,
                                              ("industry", "contains"): "REIT - Healthcare"}),
])
def test_rules_stress_regressions(q, expect):
    got, left, dropped = _rules(q)
    assert left == [] and dropped == [], (left, dropped)
    assert got == expect          # "industrial REITs" is never sector Industrials (matched no row)


@pytest.mark.parametrize("q,absent", [
    ("tech stocks excluding semiconductors", "Semiconductor"),
    ("banks but not regional banks", None),
])
def test_negated_industry_is_never_applied_as_a_filter(q, absent):
    stub = _Stub(None)                                    # model down -> rules_partial
    res = A.parse_query(q, llm_caller=stub, fx=FX)
    assert stub.calls == 1 and res["source"] == "rules_partial"
    vals = [f["value"] for f in res["filters"] if f["field"] == "industry"]
    if absent:
        assert absent not in vals
    assert any(w in " ".join(res["unparsed"]) for w in ("excluding", "not"))


# ── shared international build (SG, JP, KR) ─────────────────────────────────

def test_jp_kr_screeners_are_registered_and_refreshed_weekly():
    from app.backend.services import screener_service as S
    assert S.INTL_SCREENERS["JP"]["universe"] == "JPX"
    assert S.INTL_SCREENERS["KR"]["quote_exchanges"] == ("KSC", "KOE")    # KOSPI + KOSDAQ, as the comps pool them
    assert {"jp_fmp_v1", "kr_fmp_v1"} <= set(S._PRIMARY_KEYS)
    import inspect
    src = inspect.getsource(S.run_weekly_screener_refresh)
    assert "get_jp_screener_stocks" in src and "get_kr_screener_stocks" in src
    assert S._MARKET_CCY["JP"] == "JPY" and S._MARKET_CCY["KR"] == "KRW"


def test_jp_build_persists_metrics_and_labels_rows(monkeypatch):
    from app.backend.services import screener_service as S
    from app.backend.services import knowledge_graph as kg
    rows = [{"canonical": "8306.T", "name": "MUFG", "sector": "Financial Services", "industry": "Banks - Diversified",
             "market_cap": 2.5e13, "price": 2000.0, "beta": 0.8},
            {"canonical": "7203.T", "name": "Toyota", "sector": "Consumer Cyclical", "industry": "Auto - Manufacturers",
             "market_cap": 4.0e13, "price": 2800.0, "beta": 0.9}]
    monkeypatch.setattr(S, "_intl_universe", lambda ex: (rows, {}, {}, {}) if ex == "JPX" else ([], {}, {}, {}))
    monkeypatch.setattr(kg, "get_ttm_metrics_cached", lambda tickers: {})
    monkeypatch.setattr(S, "_fetch_ticker_metrics", lambda t, k: {"pe": 10.0, "pb": 0.9, "roe": 0.08,
                                                                  "div_yield": 0.035, "metric_units": 2})
    written = {}
    monkeypatch.setattr(kg, "set_ttm_metrics", lambda m, **kw: written.update(m))
    quoted = []
    monkeypatch.setattr(S, "overlay_exchange_quotes", lambda res, ex: quoted.append(ex) or res)
    monkeypatch.setattr(S, "_set_cached", lambda *a, **k: None)
    out = S._build_intl_screener("JP", "jp_test")
    assert {i["symbol"] for i in out["items"]} == {"8306.T", "7203.T"}
    assert all(i["country"] == "JP" and i["exchange"] == "TSE" for i in out["items"])
    assert set(written) == {"8306.T", "7203.T"}              # the metric filters can read them
    assert quoted == ["JPX"]


def test_kr_build_quotes_both_boards(monkeypatch):
    from app.backend.services import screener_service as S
    from app.backend.services import knowledge_graph as kg
    rows = [{"canonical": "005930.KS", "name": "Samsung", "sector": "Technology", "industry": "Semiconductors",
             "market_cap": 4e14, "price": 70000.0, "beta": 1.0}]
    monkeypatch.setattr(S, "_intl_universe", lambda ex: (rows, {}, {}, {}))
    monkeypatch.setattr(kg, "get_ttm_metrics_cached", lambda tickers: {})
    monkeypatch.setattr(kg, "set_ttm_metrics", lambda m, **kw: None)
    monkeypatch.setattr(S, "_fetch_ticker_metrics", lambda t, k: {"pe": 12.0, "metric_units": 2})
    quoted = []
    monkeypatch.setattr(S, "overlay_exchange_quotes", lambda res, ex: quoted.append(ex) or res)
    monkeypatch.setattr(S, "_set_cached", lambda *a, **k: None)
    out = S._build_intl_screener("KR", "kr_test")
    assert out["items"][0]["country"] == "KR" and quoted == ["KSC", "KOE"]


def test_us_universe_drops_preferreds():
    from app.backend.services import screener_service as S
    assert not S._us_listing({"symbol": "MER-PK", "companyName": "Bank of America Corp Pref", "exchangeShortName": "NYSE"})
    assert not S._us_listing({"symbol": "FITB-PA", "companyName": "Fifth Third Bancorp", "exchangeShortName": "NASDAQ"})
    assert S._us_listing({"symbol": "BAC", "companyName": "Bank of America Corporation", "exchangeShortName": "NYSE"})


def test_trading_houses_are_an_industry_not_stopwords():
    """'trading' and 'companies' are stopwords; 'japanese trading companies' used to read as the whole of Japan."""
    for q in ("japanese trading companies", "Tokyo trading houses", "sogo shosha"):
        got, left, _ = _rules(q)
        assert got[("industry", "contains")] == "Conglomerates", q


# ── 2026-12-06 variant sweep (owner): names that fell off ──────────────────

@pytest.mark.parametrize("q", ["Chinese tech", "China tech stocks", "Hong Kong listed Chinese technology", "HK tech",
                               "Hang Seng tech names"])
def test_china_tech_is_the_theme_not_the_technology_sector(q):
    got, left, _ = _rules(q)
    assert got[("market", "eq")] == "HK" and got[("theme", "eq")] == "china_tech", q
    assert ("sector", "eq") not in got and left == []


def test_china_tech_theme_holds_the_platforms_and_not_telecoms():
    rt = A.row_themes
    assert "china_tech" in rt({"symbol": "00700.HK", "sector": "Communication Services",
                               "industry": "Internet Content & Information"})         # Tencent
    assert "china_tech" in rt({"symbol": "09988.HK", "sector": "Consumer Cyclical", "industry": "Specialty Retail"})
    assert "china_tech" in rt({"symbol": "09999.HK", "sector": "Technology", "industry": "Electronic Gaming & Multimedia"})
    assert "china_tech" not in rt({"symbol": "00941.HK", "sector": "Communication Services",
                                   "industry": "Telecommunications Services"})          # China Mobile
    assert "china_tech" not in rt({"symbol": "02331.HK", "sector": "Consumer Cyclical", "industry": "Specialty Retail"})
    assert rt({"symbol": "MSFT", "sector": "Technology", "industry": "Software"}) == []  # HK listings only


def test_ecommerce_is_a_named_list_not_specialty_retail():
    got, _, _ = _rules("Chinese e-commerce")
    assert got[("theme", "eq")] == "ecommerce"
    assert "ecommerce" in A.row_themes({"symbol": "03690.HK", "industry": "Specialty Retail"})
    assert "ecommerce" in A.row_themes({"symbol": "AMZN", "industry": "Specialty Retail"})
    assert "ecommerce" not in A.row_themes({"symbol": "HD", "industry": "Home Improvement"})


def test_biopharma_is_biotech_and_pharma():
    got, left, _ = _rules("US biopharma")
    assert got[("industry", "in")] == ["Biotechnology", "Drug Manufacturers"] and left == []
    assert "Biotechnology or Drug Manufacturers" in A.describe_filter(
        {"field": "industry", "op": "in", "value": ["Biotechnology", "Drug Manufacturers"]})


def test_industry_in_validates_a_list():
    f, dropped, _ = A.validate_filters([{"field": "industry", "op": "in", "value": ["Biotechnology", " "]}])
    assert f == [{"field": "industry", "op": "contains", "value": "Biotechnology"}] and not dropped


@pytest.mark.parametrize("q, ex", [("NASDAQ tech stocks", "NASDAQ"), ("NYSE banks", "NYSE"), ("nasdaq-listed software", "NASDAQ")])
def test_nasdaq_and_nyse_filter_the_exchange(q, ex):
    got, _, _ = _rules(q)
    assert got[("market", "eq")] == "US" and got[("exchange", "eq")] == ex


def test_us_tech_discloses_where_the_platforms_sit():
    assert any("Alphabet" in n for n in A.market_notes("US tech")[1])
    assert not any("Alphabet" in n for n in A.market_notes("Chinese tech")[1])


def test_every_screener_route_tags_themes():
    src = (Path(__file__).resolve().parents[1] / "app" / "backend" / "routes" / "screener.py").read_text(encoding="utf-8")
    assert src.count("tag_themes(") >= 4                                       # US, HK, SG, JP/KR


def test_intl_universe_loads_deeper_in_financials_and_consumer(monkeypatch):
    from app.backend.services import screener_service as S
    import src.data.regional_comps as rc
    rows = [{"symbol": f"{sec[:2]}{i:04d}.T", "name": f"Co{sec}{i}", "sector": sec, "industry": "X", "market_cap": 1e12 - i,
             "price": 1.0, "beta": 1.0} for sec in ("Financial Services", "Technology") for i in range(80)]
    monkeypatch.setattr(rc, "fetch_universe", lambda m, **k: rows)
    monkeypatch.setattr(rc, "dedupe_universe", lambda r, exclude_names=None: r)
    out, sectors, *_ = S._intl_universe("JPX")
    counts = {s: list(sectors.values()).count(s) for s in set(sectors.values())}
    assert counts == {"Financial Services": 60, "Technology": 30}


# ── vague terms (owner, 2026-12-06) ────────────────────────────────────────

@pytest.mark.parametrize("q, field, op, v", [
    ("US tech with low valuation", "score_valuation", "gte", 70.0),       # used to vanish: "low"/"valuation" stopwords
    ("cheap Chinese tech", "score_valuation", "gte", 70.0),
    ("value stocks in Japan", "score_valuation", "gte", 70.0),
    ("expensive US tech", "score_valuation", "lte", 30.0),
    ("high valuation tech", "score_valuation", "lte", 30.0),
    ("growth stocks for Chinese tech", "score_growth", "gte", 70.0),
    ("high quality Japanese stocks", "score_profitability", "gte", 70.0),  # not the 100-question score
    ("quality compounders", "score_profitability", "gte", 70.0),
    ("Chinese tech with strong momentum", "score_momentum", "gte", 70.0),
    ("beaten down Chinese tech", "score_momentum", "lte", 30.0),
    ("defensive US stocks", "beta", "lte", 0.8),
    ("low risk high yield HK stocks", "beta", "lte", 0.8),
])
def test_vague_terms_have_fixed_readings(q, field, op, v):
    got, left, _ = _rules(q)
    assert got[(field, op)] == v and left == [], q


def test_sort_words_still_win_over_vague_words():
    got, _, _ = _rules("most undervalued US banks")
    assert got[("sort", "eq")] == "valuation" and ("score_valuation", "gte") not in got


def test_score_and_us_small_cap_notes():
    stub = _Stub(None)
    res = A.parse_query("cheap US tech", llm_caller=stub, fx=FX)
    assert stub.calls == 0 and any("0-100 grades" in n for n in res["notes"])
    res = A.parse_query("US companies under $1bn", llm_caller=stub, fx=FX)
    assert any("above $2bn" in n for n in res["notes"])


# ── All markets + market lists (owner, 2026-12-06) ──────────────────────────

def _market_filter(q):
    raw, _ = A.parse_rules(q)
    filters, _, _ = A.validate_filters(raw)
    return [(f["op"], f["value"]) for f in filters if f["field"] == "market"]


@pytest.mark.parametrize("q, want", [
    ("global banks with dividend yield above 5%", [("eq", "ALL")]),
    ("banks across all markets", [("eq", "ALL")]),
    ("worldwide semiconductor stocks", [("eq", "ALL")]),
    ("Asian banks under 1x book", [("in", ["HK", "SG", "JP", "KR"])]),
    ("APAC REITs", [("in", ["HK", "SG", "JP", "KR"])]),
    ("Japanese and Korean chip stocks", [("in", ["JP", "KR"])]),
    ("HK and Singapore REITs", [("in", ["HK", "SG"])]),
    ("global banks in Japan", [("eq", "JP")]),
    ("Singapore reit with yield more than 6%", [("eq", "SG")]),
])
def test_all_markets_and_market_lists(q, want):
    assert _market_filter(q) == want


def test_market_list_of_one_collapses_to_eq_and_all_is_allowed():
    for item, want in [({"field": "market", "op": "in", "value": ["jp"]}, ("eq", "JP")),
                       ({"field": "market", "op": "eq", "value": "all"}, ("eq", "ALL")),
                       ({"field": "market", "op": "in", "value": ["kr", "HK"]}, ("in", ["KR", "HK"]))]:
        filters, dropped, _ = A.validate_filters([item])
        assert [(f["op"], f["value"]) for f in filters] == [want] and not dropped
