"""P0-3 (owner, 2026-12-03): free tier rules, signed-out reads of covered reports, company logos. No network."""
from types import SimpleNamespace

import pytest
from fastapi import FastAPI, Request
from fastapi.testclient import TestClient

from app.backend.services import billing as b
from app.backend.services import company_logo as cl


# ── free tier config ───────────────────────────────────────────────────────

def test_free_tier_is_one_config_place_and_published_with_the_plans():
    pub = b.public_plans()
    ft = pub["free_tier"]
    free = next(p for p in pub["plans"] if p["id"] == "free")
    assert free["card_required"] is False and free["price_monthly"] == 0
    assert ft["credits"] == b.PLANS["free"]["credits"] == free["credits"]
    assert ft["covered_runs"] == b.PLANS["free"]["credits"] // b.CREDIT_COSTS["covered"]
    assert ft["new_ticker_runs"] == b.PLANS["free"]["credits"] // b.CREDIT_COSTS["new"]
    assert ft["covered_reports_free"] and ft["signed_out_reads"] and ft["card_required"] is False
    assert {"run", "pdf_export", "excel_export"} <= set(ft["signup_for"])
    for p in pub["plans"]:                                     # every plan reads covered reports free
        assert p["covered_reports_free"] is True
        assert p["card_required"] is (p["id"] != "free")


def test_free_tier_amount_follows_the_plan_row(monkeypatch):
    monkeypatch.setitem(b.PLANS["free"], "credits", 6)
    ft = b.free_tier_summary()
    assert (ft["credits"], ft["covered_runs"], ft["new_ticker_runs"]) == (6, 6, 3)


def test_free_plan_has_no_exports():
    assert b.PLANS["free"]["pdf_export"] is False and b.PLANS["free"]["excel_export"] is False


def test_signed_out_visitors_read_system_runs_only(monkeypatch):
    assert b.anonymous_may_read({"user_id": None, "model_name": "qwen3.8-flash"}) is True
    assert b.anonymous_may_read({"user_id": 7, "model_name": "qwen3.8-flash"}) is False
    assert b.anonymous_may_read(None) is False                  # unknown run: never for a signed-out visitor
    monkeypatch.setitem(b.FREE_TIER, "signed_out_reads", False)
    assert b.anonymous_may_read({"user_id": None}) is False


def test_get_run_applies_the_signed_out_rule(monkeypatch):
    from app.backend.routes import analysis as a
    from app.backend.services import analysis_service
    import inspect
    assert "_anonymous_read_allowed" in inspect.getsource(a.get_run)
    metas = {"sys": {"user_id": None, "model_name": None}, "mine": {"user_id": 7, "model_name": None}}
    monkeypatch.setattr(analysis_service, "get_run_meta", lambda rid: metas.get(rid))
    monkeypatch.setattr(a, "auth_enforced", lambda: True)
    anon = SimpleNamespace(state=SimpleNamespace())
    assert a._anonymous_read_allowed("sys", anon, None) is True
    assert a._anonymous_read_allowed("mine", anon, None) is False
    assert a._anonymous_read_allowed("missing", anon, None) is False
    assert a._anonymous_read_allowed("mine", anon, 9) is True   # signed in: get_run_result's own rule applies
    svc = SimpleNamespace(state=SimpleNamespace(is_service_call=True))
    assert a._anonymous_read_allowed("mine", svc, None) is True
    monkeypatch.setattr(a, "auth_enforced", lambda: False)     # local dev with the gate off: unchanged
    assert a._anonymous_read_allowed("mine", anon, None) is True


# ── auth gate: public reads ────────────────────────────────────────────────

def _gate_app():
    from app.backend.auth_gate import AuthGateMiddleware
    app = FastAPI()
    app.add_middleware(AuthGateMiddleware)

    def _who(request: Request):
        return {"user": getattr(request.state, "user_id", None),
                "signed_out": getattr(request.state, "signed_out", False)}

    for path in ("/analysis/runs/{rid}", "/analysis/runs/{rid}/workbook", "/analysis/runs/{rid}/report.pdf",
                 "/analysis/covered", "/market/logo/{t}", "/market/logos", "/billing/me", "/analysis/run",
                 "/analysis/stock/{t}", "/analysis/company/{t}", "/analysis/news/{t}",
                 "/analysis/popular-tickers"):
        app.add_api_route(path, _who, methods=["GET", "POST"])
    return app


@pytest.fixture
def gate(monkeypatch):
    monkeypatch.setenv("AUTH_ENFORCED", "true")
    monkeypatch.delenv("DB_UPLOAD_SECRET", raising=False)
    from app.backend.services import auth_service
    monkeypatch.setattr(auth_service, "get_user_from_token",
                        lambda tok, db: SimpleNamespace(id=7) if tok == "good" else None)
    from app.backend.database import connection
    monkeypatch.setattr(connection, "SessionLocal", lambda: SimpleNamespace(close=lambda: None))
    return TestClient(_gate_app())


def test_gate_lets_signed_out_visitors_read_but_not_act(gate):
    for path in ("/analysis/runs/abc-123", "/analysis/covered", "/market/logo/AAPL", "/market/logos?tickers=AAPL",
                 "/analysis/stock/BABA?period=1y", "/analysis/company/00700.HK", "/analysis/popular-tickers?limit=15"):
        r = gate.get(path)
        assert r.status_code == 200, path
        assert r.json() == {"user": None, "signed_out": True}
    for path in ("/analysis/runs/abc-123/workbook", "/analysis/runs/abc-123/report.pdf", "/billing/me",
                 "/analysis/news/BABA"):
        assert gate.get(path).status_code == 401, path
    assert gate.post("/analysis/run").status_code == 401         # starting a run needs an account
    assert gate.post("/analysis/runs/abc-123").status_code == 401  # public reads are GET only


def test_gate_still_resolves_a_token_on_public_reads(gate):
    r = gate.get("/analysis/runs/abc-123", headers={"Authorization": "Bearer good"})
    assert r.json() == {"user": 7, "signed_out": False}
    r = gate.get("/analysis/runs/abc-123", headers={"Authorization": "Bearer expired"})
    assert r.status_code == 200 and r.json()["signed_out"] is True   # stale token: read as signed out
    assert gate.get("/billing/me", headers={"Authorization": "Bearer expired"}).status_code == 401


def test_popular_tape_is_served_from_a_short_cache(monkeypatch):
    """The public landing's tape must not refetch prices per visitor (P0-3)."""
    import asyncio
    import time
    from app.backend.routes import analysis as a
    rows = [{"ticker": "NVDA", "price": 1.0, "change": 0.1, "change_pct": 10.0}]
    monkeypatch.setitem(a._POPULAR_CACHE, 15, (time.monotonic() + 60, rows))
    assert asyncio.run(a.get_popular_tickers(limit=15)) is rows
    assert a._POPULAR_TTL_S <= 600


def test_market_routes_are_mounted():
    from app.backend.routes import api_router
    paths = {getattr(r, "path", "") for r in api_router.routes}
    assert {"/market/logo/{ticker}", "/market/logos"} <= paths


# ── logo resolver ──────────────────────────────────────────────────────────

@pytest.fixture(autouse=True)
def _fresh_logo_cache():
    cl.clear_cache()
    yield
    cl.clear_cache()


def test_logo_from_the_profile_image_and_cached():
    calls = []

    def fetch(t):
        calls.append(t)
        return {"symbol": t, "image": f"https://financialmodelingprep.com/image-stock/{t}.png"}

    assert cl.logo_url("aapl", fetcher=fetch, now=0) == "https://financialmodelingprep.com/image-stock/AAPL.png"
    assert cl.logo_url("AAPL", fetcher=fetch, now=100) == "https://financialmodelingprep.com/image-stock/AAPL.png"
    assert calls == ["AAPL"]                                   # second read from cache
    cl.logo_url("AAPL", fetcher=fetch, now=cl.HIT_TTL_S + 1)
    assert calls == ["AAPL", "AAPL"]                           # refetched after the TTL


def test_hk_tickers_resolve_in_canonical_form():
    seen = []
    cl.logo_url("700.HK", fetcher=lambda t: seen.append(t) or {"image": "https://x.test/a.png"}, now=0)
    assert seen == ["00700.HK"]                                # the default fetcher maps this to FMP's 0700.HK


def test_default_fetcher_asks_fmp_in_its_symbol_form(monkeypatch):
    import src.tools.api as api
    asked = {}

    def fake_get(path, params, key, uncap=False):
        asked["path"], asked["params"] = path, params
        return [{"image": "https://financialmodelingprep.com/image-stock/0700.HK.png"}]

    monkeypatch.setattr(api, "_fmp_get", fake_get)
    assert cl.logo_url("00700.HK", now=0) == "https://financialmodelingprep.com/image-stock/0700.HK.png"
    assert asked["path"].endswith("/profile") and asked["params"] == {"symbol": "0700.HK"}


def test_misses_and_errors_cache_for_less_time():
    n = {"c": 0}

    def none(t):
        n["c"] += 1
        return None

    assert cl.logo_url("ZZZZ", fetcher=none, now=0) is None
    cl.logo_url("ZZZZ", fetcher=none, now=cl.MISS_TTL_S - 1)
    assert n["c"] == 1
    cl.logo_url("ZZZZ", fetcher=none, now=cl.MISS_TTL_S + 1)
    assert n["c"] == 2

    def boom(t):
        n["c"] += 1
        raise RuntimeError("fmp down")

    assert cl.logo_url("QQQQ", fetcher=boom, now=0) is None   # never raises
    cl.logo_url("QQQQ", fetcher=boom, now=cl.ERROR_TTL_S + 1)
    assert n["c"] == 4


def test_only_safe_https_urls_and_ticker_shaped_input():
    assert cl.logo_url("AAPL", fetcher=lambda t: {"image": "http://insecure.test/a.png"}, now=0) is None
    cl.clear_cache()
    assert cl.logo_url("AAPL", fetcher=lambda t: {"image": 'https://x.test/a.png" onerror="x'}, now=0) is None
    called = []
    assert cl.logo_url("../etc/passwd", fetcher=lambda t: called.append(t), now=0) is None
    assert cl.logo_url("", fetcher=lambda t: called.append(t), now=0) is None
    assert called == []


def test_batch_dedupes_and_caps():
    got = cl.logo_urls(["aapl", "AAPL", "msft"], fetcher=lambda t: {"image": f"https://x.test/{t}.png"}, now=0)
    assert got == {"AAPL": "https://x.test/AAPL.png", "MSFT": "https://x.test/MSFT.png"}
    many = [f"T{i}" for i in range(cl.MAX_BATCH + 10)]
    assert len(cl.logo_urls(many, fetcher=lambda t: None, now=0)) == cl.MAX_BATCH


def test_logo_routes(monkeypatch):
    from app.backend.routes import market
    monkeypatch.setattr(cl, "_default_fetcher", lambda t: {"image": f"https://x.test/{t}.png"})
    app = FastAPI()
    app.include_router(market.router)
    c = TestClient(app)
    r = c.get("/market/logo/msft")
    assert r.status_code == 200 and r.json() == {"ticker": "MSFT", "url": "https://x.test/MSFT.png"}
    assert "max-age" in r.headers.get("cache-control", "")
    assert c.get("/market/logos?tickers=MSFT,00700.HK").json()["logos"]["00700.HK"] == "https://x.test/00700.HK.png"
    assert c.get("/market/logo/bad%20ticker!").status_code == 422
