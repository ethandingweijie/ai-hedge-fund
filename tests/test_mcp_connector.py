"""P3-11 MCP connector (owner, 2026-12-03): JSON-RPC over Streamable HTTP, personal access tokens, read-only tools,
access control, metering and the per-token rate limit. No network: a temp sqlite archive and fixture report rows."""
from __future__ import annotations

import json
import uuid
from datetime import datetime, timedelta
from types import SimpleNamespace

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.backend.routes import mcp as mcp_routes
from app.backend.routes.deps import require_user
from app.backend.services import mcp_server, mcp_tokens
from src.data import db

OWNER, OTHER = 7, 8


# ── fixtures ───────────────────────────────────────────────────────────────

@pytest.fixture
def env(tmp_path, monkeypatch):
    monkeypatch.delenv("DATABASE_URL", raising=False)
    monkeypatch.delenv("REDIS_URL", raising=False)
    monkeypatch.delenv("BILLING_ENFORCED", raising=False)
    monkeypatch.delenv("MCP_RATE_LIMIT_PER_MIN", raising=False)
    monkeypatch.setenv("FILING_WATCH", "on")
    monkeypatch.setenv("APP_BASE_URL", "https://app.example.test")
    monkeypatch.setenv("RUN_ARCHIVE_PATH", str(tmp_path / "run_archive.db"))
    db.close_all_connections()
    from app.backend.services import billing
    monkeypatch.setitem(billing._READY, "v", False)
    monkeypatch.setitem(mcp_tokens._READY, "path", None)
    mcp_server._SUMMARY_CACHE.clear()
    mcp_tokens.reset_local_buckets()
    users = {OWNER: SimpleNamespace(id=OWNER, role="member", email="o@x.test"),
             OTHER: SimpleNamespace(id=OTHER, role="member", email="p@x.test")}
    monkeypatch.setattr(mcp_tokens, "load_user", lambda uid: users.get(uid))
    from app.backend.services import analysis_service as svc
    svc._ensure_web_runs_table()
    yield users
    db.close_all_connections()


def _payload(ticker: str, *, rating="Overweight", target=120.0, price=100.0, iv=140.0, name="Acme Corp", sotp=False):
    dcf_leg = {"kind": "dcf", "value": 150.0, "revenue_base": 5.0e9, "fcf_margin_base": 0.2,
               "growth_schedule": [0.2, 0.15, 0.1], "wacc": 0.09, "tgr": 0.03, "terminal_formula": "value_driver",
               "pv_fcf_per_share": 60.0, "pv_tv_per_share": 90.0, "net_debt": -1.0e9, "shares": 1.0e8,
               "projection_rows": [{"year_label": "Yr 1", "revenue": 6.0e9, "growth_pct": 0.2, "fcf_margin": 0.21,
                                    "fcf": 1.26e9}]}
    pe_leg = {"kind": "equity_multiple", "metric": "EPS (NTM)", "per_share_metric": 5.0, "multiple": 25.0,
              "multiple_parts": {"peer_multiple": 20.0, "peer_source": "peer median pe", "growth_premium": 1.25}}
    base = {"intrinsic_value": iv, "tv_pct": 0.6,
            "method_iv_table": {"DCF (2-stage)": 150.0, "Forward P/E": 125.0, "EPV": 80.0},
            "effective_weights": [{"method": "DCF (2-stage)", "value_key": "DCF (2-stage)", "bucket": "dcf", "weight": 0.6},
                                  {"method": "Forward P/E", "value_key": "Forward P/E", "bucket": "multi", "weight": 0.4}],
            "leg_inputs": {"DCF (2-stage)": dcf_leg, "Forward P/E": pe_leg}}
    entry = {"base": base, "bull": {"intrinsic_value": 180.0}, "bear": {"intrinsic_value": 90.0},
             "12m_targets": {"bear": 95.0, "base": target, "bull": 150.0}, "trading_currency": "USD",
             "profile": "Mature SaaS", "anchor_method": "Forward P/E", "wacc": 0.09,
             "pt_bridge": {"spot": price, "capture": 0.35}, "consensus_pt": {"consensus": 118.0, "high": 140.0},
             "12m_pt_method": "convergence toward intrinsic value: 35% of the gap",
             "wacc_build": {"rating": "AA", "base_breakdown": {"table": "US sector WACC", "lookup": "Tech", "table_rate": 0.095}}}
    if sotp:
        entry["sotp_breakdown"] = {"method": "SOTP", "reporting_currency": "USD", "sentence": "SOTP 130 = segments",
                                   "rows": [{"name": "Cloud", "method": "EV/EBITDA", "multiple": 12.0, "value": 9.0e9,
                                             "value_split_pct": 0.7}], "nav": 1.3e10, "per_share": 130.0, "weight": 0.3}
    decision = {"action": "BUY", "price_target": target, "headline": f"{ticker} headline", "rationale": "Thesis text. " * 5,
                "risks_to_rating": ["Downside risk: demand slows.", "Margin risk."],
                "research_view": {"rating_label": rating, "price": price, "price_as_of": "2026-11-30",
                                  "target_12m": target, "intrinsic_value": iv, "tsr_12m": 0.2,
                                  "callout": "Rating is based on 12-month TSR.",
                                  "coverage": {"note": "Full coverage."}}}
    data = {"dcf_range": {ticker: entry}, "decisions": {ticker: decision}, "sector": "Tech", "profile_name": "Mature SaaS",
            "peer_comparison": {ticker: {ticker: {"is_subject": True, "name": name}}},
            "scenario_analysis": {ticker: {"bull": {"probability": 0.25, "assumptions": "Growth beats."},
                                           "base": {"probability": 0.55, "assumptions": "In line."},
                                           "bear": {"probability": 0.2, "assumptions": "Demand slows."}}},
            "report_disclosures": {ticker: {"data_limitations": ["Narrative figures differ from reported."]}},
            "citation_registry": [{"ref_id": 1, "source_name": "Q3 release", "url": "https://investor.apple.com/q3",
                                   "source_type": "web_search"},
                                  {"ref_id": 2, "source_name": "dup", "url": "https://investor.apple.com/q3"},
                                  {"ref_id": 3, "source_name": "no url"}],
            "tickers": [ticker]}
    return {"ticker": ticker, "run_at": "", "data": data, "decisions": {ticker: decision}}


def _insert(ticker, user_id, *, minutes_ago=10, checkpoint=False, **kw) -> str:
    from app.backend.services import analysis_service as svc
    run_id = str(uuid.uuid4())
    run_at = (datetime.utcnow() - timedelta(minutes=minutes_ago)).isoformat()
    p = {"checkpoint": "phase3"} if checkpoint else _payload(ticker, **kw)
    svc._exec("INSERT INTO web_runs (run_id, run_at, ticker, model_name, full_result_json, is_checkpoint, user_id, "
              "final_action, sector) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
              [run_id, run_at, ticker, "qwen3.8-flash", json.dumps(p), 1 if checkpoint else 0, user_id, "BUY", "Tech"])
    return run_id


@pytest.fixture
def client(env):
    app = FastAPI()
    app.include_router(mcp_routes.router)
    app.include_router(mcp_routes.account_router)
    app.add_middleware(mcp_routes.McpCorsMiddleware)
    current = {"user": env[OWNER]}
    app.dependency_overrides[require_user] = lambda: current["user"]
    c = TestClient(app)
    c.current = current
    return c


def _token(user_id=OWNER) -> str:
    raw, _ = mcp_tokens.create_token(user_id, "test")
    return raw


def _rpc(client, token, method, params=None, id_=1, headers=None):
    body = {"jsonrpc": "2.0", "id": id_, "method": method}
    if params is not None:
        body["params"] = params
    h = {"Authorization": f"Bearer {token}", "Accept": "application/json, text/event-stream", **(headers or {})}
    return client.post("/mcp", json=body, headers=h)


def _call(client, token, name, args=None):
    r = _rpc(client, token, "tools/call", {"name": name, "arguments": args or {}})
    assert r.status_code == 200, r.text
    res = r.json()["result"]
    assert res["content"][0]["type"] == "text"
    assert json.loads(res["content"][0]["text"]) == res["structuredContent"]
    return res


# ── handshake + schemas ────────────────────────────────────────────────────

def test_initialize_negotiates_version_and_lists_tools(client):
    tok = _token()
    r = _rpc(client, tok, "initialize", {"protocolVersion": "2025-06-18", "capabilities": {},
                                         "clientInfo": {"name": "test", "version": "1"}})
    assert r.status_code == 200
    res = r.json()["result"]
    assert r.json()["id"] == 1 and res["protocolVersion"] == "2025-06-18"
    assert res["capabilities"] == {"tools": {"listChanged": False}}
    assert res["serverInfo"]["name"] and "Not investment advice" in res["instructions"]
    # unknown version -> our latest
    r = _rpc(client, tok, "initialize", {"protocolVersion": "1999-01-01"})
    assert r.json()["result"]["protocolVersion"] == mcp_server.LATEST_PROTOCOL_VERSION
    # notifications get 202 and no body
    r = client.post("/mcp", json={"jsonrpc": "2.0", "method": "notifications/initialized"},
                    headers={"Authorization": f"Bearer {tok}"})
    assert r.status_code == 202 and r.content == b""
    assert _rpc(client, tok, "ping", id_="p").json() == {"jsonrpc": "2.0", "id": "p", "result": {}}
    tools = _rpc(client, tok, "tools/list").json()["result"]["tools"]
    assert [t["name"] for t in tools] == ["search_coverage", "get_report", "get_valuation", "get_filing_alerts",
                                              "get_model"]
    for t in tools:
        s = t["inputSchema"]
        assert s["type"] == "object" and isinstance(s["properties"], dict) and t["description"]
        assert t["annotations"]["readOnlyHint"] is True
    assert {t["name"]: t["inputSchema"].get("required") for t in tools}["get_report"] == ["ticker"]


def test_protocol_errors(client):
    tok = _token()
    assert _rpc(client, tok, "nope").json()["error"]["code"] == -32601
    assert _rpc(client, tok, "tools/call", {"name": "delete_everything"}).json()["error"]["code"] == -32602
    r = client.post("/mcp", content=b"{not json", headers={"Authorization": f"Bearer {tok}"})
    assert r.status_code == 400 and r.json()["error"]["code"] == -32700
    r = client.post("/mcp", json={"id": 1, "method": "ping"}, headers={"Authorization": f"Bearer {tok}"})
    assert r.json()["error"]["code"] == -32600
    r = _rpc(client, tok, "ping", headers={"MCP-Protocol-Version": "1999-01-01"})
    assert r.status_code == 400
    assert _rpc(client, tok, "ping", headers={"MCP-Protocol-Version": "2025-06-18"}).status_code == 200
    batch = [{"jsonrpc": "2.0", "id": 1, "method": "ping"}, {"jsonrpc": "2.0", "method": "notifications/initialized"},
             {"jsonrpc": "2.0", "id": 2, "method": "tools/list"}]
    r = client.post("/mcp", json=batch, headers={"Authorization": f"Bearer {tok}"})
    assert [m["id"] for m in r.json()] == [1, 2]
    assert client.get("/mcp", headers={"Authorization": f"Bearer {tok}"}).status_code == 405


def test_cors_open_on_mcp_only(client):
    r = client.options("/mcp", headers={"Origin": "https://inspector.example.test",
                                        "Access-Control-Request-Method": "POST",
                                        "Access-Control-Request-Headers": "authorization, content-type"})
    assert r.status_code == 204 and r.headers["access-control-allow-origin"] == "*"
    assert "Authorization" in r.headers["access-control-allow-headers"]
    r = _rpc(client, _token(), "ping", headers={"Origin": "https://inspector.example.test"})
    assert r.headers["access-control-allow-origin"] == "*"
    assert "access-control-allow-credentials" not in r.headers


# ── auth + tokens ──────────────────────────────────────────────────────────

def test_bad_tokens_are_401(client):
    for h in ({}, {"Authorization": "Bearer nope"}, {"Authorization": "Bearer ahfmcp_" + "x" * 43},
              {"Authorization": "Basic abc"}):
        r = client.post("/mcp", json={"jsonrpc": "2.0", "id": 1, "method": "ping"}, headers=h)
        assert r.status_code == 401 and "Bearer" in r.headers["www-authenticate"]


def test_token_lifecycle_hash_only_and_revoke(client):
    r = client.post("/account/mcp-tokens", json={"name": "Claude\x00 desktop"})
    assert r.status_code == 200
    raw = r.json()["token"]
    info = r.json()["token_info"]
    assert raw.startswith("ahfmcp_") and len(raw) >= 40 and info["name"] == "Claude desktop"
    assert raw.startswith(info["prefix"]) and len(info["prefix"]) < 15
    stored = db.query("SELECT token_hash, prefix FROM mcp_tokens")
    assert len(stored) == 1 and stored[0]["token_hash"] == mcp_tokens.hash_token(raw)
    assert raw not in json.dumps([dict(x) for x in stored])                  # never stored in clear
    listed = client.get("/account/mcp-tokens").json()
    assert [t["id"] for t in listed["tokens"]] == [info["id"]] and "token" not in listed["tokens"][0]
    assert listed["usage"]["limit"] == 300 and listed["usage"]["calls"] == 0
    assert _rpc(client, raw, "ping").status_code == 200
    assert db.query_one("SELECT last_used_at FROM mcp_tokens")["last_used_at"]
    # another user cannot revoke it
    client.current["user"] = SimpleNamespace(id=OTHER, role="member")
    assert client.delete(f"/account/mcp-tokens/{info['id']}").status_code == 404
    client.current["user"] = SimpleNamespace(id=OWNER, role="member")
    assert client.delete(f"/account/mcp-tokens/{info['id']}").status_code == 200
    assert _rpc(client, raw, "ping").status_code == 401
    assert client.get("/account/mcp-tokens").json()["tokens"] == []


def test_token_cap_and_inactive_owner(client, env, monkeypatch):
    for _ in range(mcp_tokens.MAX_ACTIVE_TOKENS):
        mcp_tokens.create_token(OWNER, "t")
    assert client.post("/account/mcp-tokens", json={}).status_code == 409
    tok = _token(OTHER)
    monkeypatch.setattr(mcp_tokens, "load_user", lambda uid: None)            # deleted / deactivated account
    assert _rpc(client, tok, "ping").status_code == 401


# ── tools ──────────────────────────────────────────────────────────────────

def test_search_coverage_scopes_to_own_and_system(client):
    _insert("AAPL", None, minutes_ago=30, name="Apple Inc.", target=250.0)
    _insert("AAPL", None, minutes_ago=5, name="Apple Inc.", target=260.0)          # newer wins
    _insert("MSFT", OWNER, name="Microsoft")
    _insert("NVDA", OTHER, name="Nvidia")                                           # someone else's: hidden
    _insert("TSLA", None, checkpoint=True)                                          # checkpoint: hidden
    res = _call(client, _token(), "search_coverage")
    sc = res["structuredContent"]
    assert {r["ticker"] for r in sc["results"]} == {"AAPL", "MSFT"}
    aapl = next(r for r in sc["results"] if r["ticker"] == "AAPL")
    assert aapl["target_12m"] == 260.0 and aapl["rating"] == "Overweight" and aapl["name"] == "Apple Inc."
    assert aapl["currency"] == "USD" and aapl["source"] == "published"
    assert aapl["report_url"].startswith("https://app.example.test/#/report/")
    assert next(r for r in sc["results"] if r["ticker"] == "MSFT")["source"] == "own"
    q = _call(client, _token(), "search_coverage", {"query": "micro"})["structuredContent"]
    assert [r["ticker"] for r in q["results"]] == ["MSFT"]


def test_get_report_summary_and_access_control(client):
    sys_run = _insert("AAPL", None, name="Apple Inc.")
    _insert("NVDA", OTHER)
    tok = _token()
    res = _call(client, tok, "get_report", {"ticker": "aapl"})
    assert res["isError"] is False
    r = res["structuredContent"]
    assert r["ticker"] == "AAPL" and r["name"] == "Apple Inc." and r["run_id"] == sys_run
    assert r["rating"] == "Overweight" and r["target_12m"] == 120.0 and r["intrinsic_value"] == 140.0
    assert r["price_at_report"] == 100.0 and r["upside_to_target_pct"] == 20.0 and r["currency"] == "USD"
    assert [{k: m[k] for k in ("method", "weight", "value")} for m in r["valuation_methods"]] == [
        {"method": "DCF (2-stage)", "weight": 0.6, "value": 150.0}, {"method": "Forward P/E", "weight": 0.4, "value": 125.0}]
    assert all(m["source"] == "model estimate" for m in r["valuation_methods"])
    assert {k: v for k, v in r["scenarios"]["bear"].items() if k != "source"} == {
        "intrinsic_value": 90.0, "target_12m": 95.0, "probability": 0.2, "assumptions": "Demand slows."}
    assert r["key_risks"][0].startswith("Downside risk") and r["data_limitations"]
    # the P0-2 per-ticker registry (owner, 2026-12-07): every item, numbered as in the web report and PDF
    assert r["sources"][0]["n"] == 1 and r["sources"][0]["title"] == "Q3 release"
    assert r["sources"][0]["url"] == "https://investor.apple.com/q3"
    assert [s["n"] for s in r["sources"]] == list(range(1, len(r["sources"]) + 1))
    assert r["report_url"] == f"https://app.example.test/#/report/{sys_run}" and "Not investment advice" in r["disclaimer"]
    # another user's private report is invisible, even by exact ticker
    denied = _call(client, tok, "get_report", {"ticker": "NVDA"})
    assert denied["isError"] is True and "No report" in denied["structuredContent"]["error"]
    assert _call(client, _token(OTHER), "get_report", {"ticker": "NVDA"})["isError"] is False
    bad = _call(client, tok, "get_report", {"ticker": "../../etc"})
    assert bad["isError"] is True


def test_own_private_report_preferred_when_newer(client):
    _insert("AAPL", None, minutes_ago=60, target=100.0)
    own = _insert("AAPL", OWNER, minutes_ago=5, target=111.0)
    r = _call(client, _token(), "get_report", {"ticker": "AAPL"})["structuredContent"]
    assert r["run_id"] == own and r["source"] == "own" and r["target_12m"] == 111.0
    other = _call(client, _token(OTHER), "get_report", {"ticker": "AAPL"})["structuredContent"]
    assert other["target_12m"] == 100.0 and other["source"] == "published"


def test_review_hold_withholds_numbers(client):
    from app.backend.services import review_holds
    _insert("AAPL", None)
    review_holds.place("AAPL", "Restating segment data.")
    r = _call(client, _token(), "get_report", {"ticker": "AAPL"})["structuredContent"]
    assert r["rating"] == "Under Review" and r["under_review"] is True
    assert "target_12m" not in r and "intrinsic_value" not in r and "scenarios" not in r
    v = _call(client, _token(), "get_valuation", {"ticker": "AAPL"})["structuredContent"]
    assert v["under_review"] is True and "legs" not in v
    s = _call(client, _token(), "search_coverage")["structuredContent"]["results"][0]
    assert s["rating"] == "Under Review" and "target_12m" not in s


def test_get_valuation_detail(client):
    _insert("Z74.SI", None, sotp=True)
    v = _call(client, _token(), "get_valuation", {"ticker": "Z74.SI"})["structuredContent"]
    assert [l["method"] for l in v["legs"]] == ["DCF (2-stage)", "Forward P/E"]
    pe = v["legs"][1]
    assert pe["multiple"] == 25.0 and pe["multiple_derivation"]["peer_multiple"] == 20.0 and pe["weight"] == 0.4
    assert [{k: c[k] for k in ("method", "value")} for c in v["cross_checks"]] == [{"method": "EPV", "value": 80.0}]
    d = v["dcf"]
    assert d["wacc_pct"] == 9.0 and d["terminal_growth_pct"] == 3.0 and d["growth_path_pct"] == [20.0, 15.0, 10.0]
    assert d["terminal_value_share_pct"] == 60.0 and d["projection"][0]["revenue"] == 6.0e9
    assert v["sotp"]["segments"][0] == {"segment": "Cloud", "method": "EV/EBITDA", "multiple": 12.0, "value": 9.0e9,
                                        "share_pct": 70.0}
    assert v["scenarios"]["bull"]["target_12m"] == 150.0 and v["capture"] == 0.35
    assert len(json.dumps(v)) < 6000                                                 # compact


def test_get_filing_alerts(client):
    from app.backend.services import filing_watcher as fw
    fw.ensure_table()
    now = datetime.utcnow()

    def ev(eid, ticker, material, days_ago):
        db.execute("INSERT INTO filing_events (event_id, ticker, source, form, title, url, filed_at, signal, material, "
                   "severity, direction, drivers_json, why, judged_by, created_at) VALUES "
                   "(?, ?, 'sec', '8-K', 'Results', 'https://sec.example.test/x', ?, 'judged', ?, 'high', 'negative', "
                   "'[]', 'Guidance cut.', 'model', ?)",
                   [eid, ticker, (now - timedelta(days=days_ago)).isoformat(timespec="seconds"), material,
                    now.isoformat(timespec="seconds")])

    ev("e1", "AAPL", 1, 2)
    ev("e2", "AAPL", 0, 1)            # routine: not an alert
    ev("e3", "AAPL", 1, 90)           # outside 30 days
    ev("e4", "NVDA", 1, 1)            # not followed by the owner
    _insert("AAPL", None)
    _insert("NVDA", OTHER)
    a = _call(client, _token(), "get_filing_alerts")["structuredContent"]
    assert [x["ticker"] for x in a["alerts"]] == ["AAPL"] and a["alerts"][0]["why"] == "Guidance cut."
    assert a["alerts"][0]["url"] == "https://sec.example.test/x"
    a = _call(client, _token(), "get_filing_alerts", {"ticker": "AAPL", "days": 120})["structuredContent"]
    assert a["count"] == 2
    # the report carries filings made after it
    r = _call(client, _token(), "get_report", {"ticker": "AAPL"})["structuredContent"]
    assert r.get("filings_since_report") is None or all(f["url"] for f in r["filings_since_report"])


def test_get_filing_alerts_lists_material_news_events_as_a_sibling(client):
    """Owner, 2026-12-05: material news events ride beside the filing alerts, marked as news; alerts keep their shape."""
    from app.backend.services import news_event_watcher as nw
    nw.ensure_table()
    at = (datetime.utcnow() - timedelta(days=1)).isoformat(timespec="seconds")
    base = {"headline": "Nvidia CEO testifies to the Senate on China chip smuggling", "url": "https://reuters.example/a",
            "first_at": at, "last_at": at, "filed_at": at, "item_count": 12, "reputable_count": 6, "judged_reputable": 6,
            "triggers": ["testimony"], "terms": ["senate"], "item_ids": ["i1"], "related": [], "severity": "high",
            "direction": "negative", "drivers": ["risk"], "why": "CEO testimony raises export-control risk.",
            "judged_by": "model", "judged_at": at,
            "sources": [{"title": "Huang testifies", "url": "https://reuters.example/a", "site": "reuters.com",
                         "published_at": at, "outlet": "reputable"}]}
    nw._write({**base, "event_id": "news:1", "ticker": "AAPL", "material": True})
    nw._write({**base, "event_id": "news:2", "ticker": "AAPL", "material": False})     # judged, not material
    _insert("AAPL", None)
    a = _call(client, _token(), "get_filing_alerts")["structuredContent"]
    assert a["alerts"] == [] and a["count"] == 0                                       # filings unchanged
    assert a["news_count"] == 1
    n = a["news_events"][0]
    assert n["kind"] == "news" and n["label"] == "Material event (news)" and n["ticker"] == "AAPL"
    assert n["sources"][0]["outlet"] == "reuters.com" and n["why"].startswith("CEO testimony")


# ── metering + rate limit ──────────────────────────────────────────────────

def test_usage_counted_and_enforced_only_when_billing_on(client, monkeypatch):
    _insert("AAPL", None)
    tok = _token()
    _call(client, tok, "search_coverage")
    _rpc(client, tok, "tools/list")                                                 # not metered
    _call(client, tok, "get_report", {"ticker": "AAPL"})
    assert mcp_tokens.calls_this_month(OWNER) == 2
    from app.backend.services import billing
    monkeypatch.setitem(billing.PLANS["free"], "mcp_calls_monthly", 2)
    assert _call(client, tok, "search_coverage")["isError"] is False                 # shadow mode: never blocks
    monkeypatch.setenv("BILLING_ENFORCED", "true")
    res = _call(client, tok, "search_coverage")
    assert res["isError"] is True and "limit reached" in res["structuredContent"]["error"]
    assert billing.mcp_call_limit("professional") is None and billing.mcp_call_limit("starter") is None


def test_rate_limit_per_token(client, monkeypatch):
    monkeypatch.setenv("MCP_RATE_LIMIT_PER_MIN", "3")
    monkeypatch.setattr(mcp_tokens, "time", SimpleNamespace(time=lambda: 1_000_020.0))   # no minute rollover mid-test
    a, b = _token(), _token()
    codes = [_rpc(client, a, "ping").status_code for _ in range(4)]
    assert codes == [200, 200, 200, 429]
    r = _rpc(client, a, "ping")
    assert r.status_code == 429 and int(r.headers["retry-after"]) >= 1
    assert _rpc(client, b, "ping").status_code == 200                              # per token, not per user


def test_local_bucket_resets_each_minute():
    mcp_tokens.reset_local_buckets()
    assert mcp_tokens._local_hit(99, 1, now=120.0)[0] is True
    assert mcp_tokens._local_hit(99, 1, now=150.0)[0] is False
    assert mcp_tokens._local_hit(99, 1, now=181.0)[0] is True


def test_mcp_path_is_public_in_auth_gate_but_token_routes_are_not():
    from app.backend.auth_gate import _is_public
    assert _is_public("/mcp") and not _is_public("/account/mcp-tokens")


def test_full_app_gate_and_cors_order(env, monkeypatch):
    """Through the real app: the auth gate lets /mcp through to its own token check, the /mcp preflight is answered
    for any origin, and the token routes still need a session."""
    monkeypatch.setenv("AUTH_ENFORCED", "false")              # import-time config check only
    import app.backend.main as main
    monkeypatch.setenv("AUTH_ENFORCED", "true")
    c = TestClient(main.app)
    r = c.options("/mcp", headers={"Origin": "https://claude.ai", "Access-Control-Request-Method": "POST"})
    assert r.status_code == 204 and r.headers["access-control-allow-origin"] == "*"
    r = c.post("/mcp", json={"jsonrpc": "2.0", "id": 1, "method": "ping"})
    assert r.status_code == 401 and r.json()["error"]["code"] == -32001          # our check, not the gate's
    tok = _token()
    r = c.post("/mcp", json={"jsonrpc": "2.0", "id": 1, "method": "ping"}, headers={"Authorization": f"Bearer {tok}"})
    assert r.status_code == 200 and r.json()["result"] == {}
    assert c.get("/account/mcp-tokens", headers={"Authorization": f"Bearer {tok}"}).status_code == 401


# ── 2026-12-04 connector test-sweep fixes (owner) ──────────────────────────

def _insert_payload(ticker, payload, user_id=None) -> str:
    from app.backend.services import analysis_service as svc
    run_id = str(uuid.uuid4())
    svc._exec("INSERT INTO web_runs (run_id, run_at, ticker, model_name, full_result_json, is_checkpoint, user_id, "
              "final_action, sector) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
              [run_id, (datetime.utcnow() - timedelta(minutes=5)).isoformat(), ticker, "qwen3.8-flash",
               json.dumps(payload), 0, user_id, "HOLD", "Tech"])
    return run_id


def _unrated_payload(ticker, label="Valuation withheld: the value is 120.4x the share price"):
    p = _payload(ticker)
    e = p["data"]["dcf_range"][ticker]
    e["rating_state"] = {"state": "unrated", "code": "currency_check", "label": "Valuation withheld",
                         "reason": "the value is 120.4x the share price"}
    rv = p["decisions"][ticker]["research_view"]
    rv.update({"rating_label": label, "target_12m": None, "intrinsic_value": None})
    p["data"]["decisions"] = p["decisions"]
    return p


def test_withheld_report_publishes_no_values(client):
    _insert_payload("JKS", _unrated_payload("JKS"))
    tok = _token()
    r = _call(client, tok, "get_report", {"ticker": "JKS"})["structuredContent"]
    assert r["rating"] == "Withheld" and "120.4x" in r["rating_reason"]
    assert "target_12m" not in r and "intrinsic_value" not in r and "upside_to_target_pct" not in r
    assert all("value" not in m for m in r["valuation_methods"])
    assert all("intrinsic_value" not in s and "target_12m" not in s for s in r["scenarios"].values())
    v = _call(client, tok, "get_valuation", {"ticker": "JKS"})["structuredContent"]
    assert v["rating"] == "Withheld" and "legs" not in v and "dcf" not in v and "intrinsic_value" not in v
    assert {m["method"] for m in v["intended_methods"]} == {"DCF (2-stage)", "Forward P/E"}
    s = _call(client, tok, "search_coverage", {"query": "JKS"})["structuredContent"]["results"][0]
    assert s["rating"] == "Withheld" and "target_12m" not in s and s["rating_reason"]


def test_unrated_label_is_split_into_rating_and_reason(client):
    _insert_payload("BILI", _unrated_payload("BILI", "Unrated — too little of the method set could be computed"))
    s = _call(client, _token(), "search_coverage", {"query": "BILI"})["structuredContent"]["results"][0]
    assert s["rating"] == "Unrated" and s["rating_reason"].startswith("too little")


def test_us_listing_and_bare_codes_and_names_resolve(client):
    _insert("09988.HK", None, name="Alibaba Group Holding Limited")
    _insert("8031.T", None, name="Mitsui & Co., Ltd.")
    _insert("00700.HK", None, name="Tencent Holdings Limited")
    _insert("01698.HK", None, name="Tencent Music Entertainment Group")
    tok = _token()
    r = _call(client, tok, "get_report", {"ticker": "BABA"})["structuredContent"]
    assert r["ticker"] == "09988.HK" and "Hong Kong listing" in r["resolved_from"]
    assert _call(client, tok, "get_report", {"ticker": "8031"})["structuredContent"]["ticker"] == "8031.T"
    assert _call(client, tok, "get_valuation", {"ticker": "Alibaba"})["structuredContent"]["ticker"] == "09988.HK"
    amb = _call(client, tok, "get_report", {"ticker": "Tencent"})
    assert amb["isError"] and "00700.HK" in amb["content"][0]["text"] and "01698.HK" in amb["content"][0]["text"]
    zh = _call(client, tok, "search_coverage", {"query": "腾讯控股"})["structuredContent"]["results"]
    assert [x["ticker"] for x in zh] == ["00700.HK"]
    assert _call(client, tok, "get_report", {"ticker": "阿里巴巴"})["structuredContent"]["ticker"] == "09988.HK"


def test_filing_alerts_on_an_unknown_ticker_say_so(client):
    res = _call(client, _token(), "get_filing_alerts", {"ticker": "ZZZZ"})
    assert res["isError"] and "not covered" in res["content"][0]["text"]


def test_zero_weight_methods_are_not_listed_as_legs_and_peer_lists_are_clean(client):
    p = _payload("AAPL")
    base = p["data"]["dcf_range"]["AAPL"]["base"]
    base["effective_weights"].append({"method": "EPV", "value_key": "EPV", "weight": 0.0})
    base["leg_inputs"]["Forward P/E"]["multiple_parts"]["members_used"] = str(
        [{"symbol": "MSFT", "name": "Microsoft Corporation", "market_cap": None, "value": 30.123}])
    p["data"]["decisions"] = p["decisions"]
    _insert_payload("AAPL", p)
    tok = _token()
    r = _call(client, tok, "get_report", {"ticker": "AAPL"})["structuredContent"]
    assert "EPV" not in {m["method"] for m in r["valuation_methods"]}
    v = _call(client, tok, "get_valuation", {"ticker": "AAPL"})["structuredContent"]
    assert "EPV" not in {x["method"] for x in v["legs"]} and "EPV" in {x["method"] for x in v["cross_checks"]}
    pe = next(x for x in v["legs"] if x["method"] == "Forward P/E")
    assert pe["multiple_derivation"]["members_used"] == [{"symbol": "MSFT", "name": "Microsoft Corporation",
                                                          "value": 30.12}]


# ── Loss-maker presentation (connector sweep 2026-12-05) ─────────────────────────────────────────────────────

_LM = {"state": {"kind": "pre_profit_growth"},
       "not_applicable": [{"method": "P/E", "weight": 0.2, "denominator": "net income (TTM)", "denominator_value": -1e9,
                           "moved_to": "EV/NTM Revenue"}],
       "path": {"applied": True, "start": -0.2, "ramp_years": 7,
                "target": {"ebit_margin": 0.22, "source": "peer basket", "status": "PROPOSED",
                           "basis": "median EBIT margin of 5 peers", "members": [{"symbol": "CRM"}]}},
       "runway": {"runway_months": 14.0, "annual_burn": 2.0e9, "burn_basis": "operating cash flow less maintenance capex",
                  "threshold_months": 24, "applied": True, "raise": 1.67e9, "issue_price": 27.89, "dilution": 0.03}}


def _lossmaker_payload(ticker, *, dcf_weight=0.0):
    p = _payload(ticker)
    e = p["data"]["dcf_range"][ticker]
    e["lossmaker"], e["methods_not_applicable"] = _LM, _LM["not_applicable"]
    e["base"]["method_iv_table"]["P/E"] = -4.0
    e["base"]["effective_weights"] = [{"method": "DCF (2-stage)", "value_key": "DCF (2-stage)", "weight": dcf_weight},
                                      {"method": "Forward P/E", "value_key": "Forward P/E", "weight": 1.0 - dcf_weight}]
    e["base"]["profile_weights"] = [{"name": "EV/Revenue", "weight": 0.6}, {"name": "P/E", "weight": 0.4}]
    p["data"]["decisions"] = p["decisions"]
    return p


def test_loss_maker_valuation_states_not_applicable_runway_and_path(client):
    _insert_payload("LMKR", _lossmaker_payload("LMKR"))
    v = _call(client, _token(), "get_valuation", {"ticker": "LMKR"})["structuredContent"]
    lm = v["loss_maker"]
    na = lm["methods_not_applicable"][0]
    assert na["weight"] == 0 and na["reason"].startswith("does not apply to a loss-making company")
    assert "could not be computed" not in json.dumps(v)
    assert all(c["method"] != "P/E" for c in v.get("cross_checks") or [])          # no display-only value
    assert lm["path_to_profitability"]["status"] == "PROPOSED" and lm["path_to_profitability"]["peers"] == ["CRM"]
    assert "14 months" in lm["cash_runway"] and "1.67bn" in lm["cash_runway"] and "3.0% dilution" in lm["cash_runway"]
    # the DCF carries no weight: its figures are not published (NIO published -36.29 beside a zero weight)
    assert "dcf" not in v and "no weight" in v["dcf_note"]
    assert "reinvestment" not in lm["path_to_profitability"]          # no D7 record -> nothing invented


def test_loss_maker_path_states_ramp_reinvestment(client):
    """CFA round 2 D7: the path's FCF is NOPAT less growth reinvestment, stated with its sales-to-capital."""
    p = _lossmaker_payload("LMKR2")
    lm_ = json.loads(json.dumps(_LM))
    lm_["path"]["reinvestment"] = {"by_scenario": {"base": {
        "applied": True, "sales_to_capital": 1.85, "source": "measured marginal sales-to-capital",
        "deduction": [0.01, 0.02, 0.03, 0.04, 0.05, 0.05], "status": "PROPOSED"}}}
    p["data"]["dcf_range"]["LMKR2"]["lossmaker"] = lm_
    _insert_payload("LMKR2", p)
    v = _call(client, _token(), "get_valuation", {"ticker": "LMKR2"})["structuredContent"]
    r = v["loss_maker"]["path_to_profitability"]["reinvestment"]
    assert "sales-to-capital 1.85" in r and "5.0% of revenue by year 5" in r and "PROPOSED" in r


def test_weighted_dcf_is_still_published(client):
    _insert_payload("LMKD", _lossmaker_payload("LMKD", dcf_weight=0.5))
    v = _call(client, _token(), "get_valuation", {"ticker": "LMKD"})["structuredContent"]
    assert v["dcf"]["value_per_share"] == 150.0 and "dcf_note" not in v


def test_unrated_loss_maker_lists_the_intended_methods_and_no_per_share_figure(client):
    p = _lossmaker_payload("LMKU")
    e = p["data"]["dcf_range"]["LMKU"]
    e["rating_state"] = {"state": "unrated", "code": "insufficient_methods",
                         "reason": "only 0% of the profile's intended method weight could be computed"}
    p["decisions"]["LMKU"]["research_view"].update({"rating_label": "Unrated — too little of the method set could be "
                                                                    "computed", "target_12m": None,
                                                    "intrinsic_value": None})
    _insert_payload("LMKU", p)
    v = _call(client, _token(), "get_valuation", {"ticker": "LMKU"})["structuredContent"]
    assert [m["method"] for m in v["intended_methods"]] == ["EV/Revenue", "P/E"]
    assert "27.89" not in json.dumps(v) and "intrinsic_value" not in v
    assert v["loss_maker"]["methods_not_applicable"][0]["weight"] == 0


def test_pre_revenue_name_states_method_input_status_and_runway(client):
    p = _lossmaker_payload("PRVN")
    e = p["data"]["dcf_range"]["PRVN"]
    e["lossmaker"] = {"kind": "pre_revenue", "method": "Project NAV", "cash_runway_months": 105.6,
                      "input": {"kind": "project_nav", "status": "pending"},
                      "balance_sheet": {"annual_burn": 6.0e6, "cash": 5.3e7}}
    e["methods_not_applicable"] = []
    e["rating_state"] = {"state": "unrated", "code": "pre_revenue", "reason": "latest revenue 0.0m"}
    p["decisions"]["PRVN"]["research_view"].update({"rating_label": "Unrated — pre-revenue", "target_12m": None,
                                                    "intrinsic_value": None})
    _insert_payload("PRVN", p)
    v = _call(client, _token(), "get_valuation", {"ticker": "PRVN"})["structuredContent"]
    assert v["loss_maker"] == {"kind": "pre-revenue", "method": "Project NAV",
                               "input": "project_nav: PROPOSED (pending owner review)",
                               "cash_runway": "106 months of cash at the latest burn of 6.0m a year"}


def test_loss_maker_reasons_read_plainly(client):
    p = _lossmaker_payload("LMKR2")
    lm = dict(_LM)
    lm["path"] = {"applied": False, "reason": "no market-derived steady-state margin (EV/EBIT: one path decision per "
                                              "issuer; an industry or profile basket of at least 5 profitable members "
                                              "from this market is needed) and no owner-set target; the DCF keeps "
                                              "today's treatment"}
    lm["runway"] = {"assessed": False, "applied": False, "annual_burn": 5e7,
                    "reason": "no cash balance on file, so the runway is not assessed and no raise is priced"}
    p["data"]["dcf_range"]["LMKR2"]["lossmaker"] = lm
    p["data"]["dcf_range"]["LMKR2"]["ttm_base"] = {"applied": True, "fiscal_year_end": "2025-12-31",
                                                   "quarters": ["2025-12-31", "2026-03-31", "2026-06-30", "2026-09-30"]}
    _insert_payload("LMKR2", p)
    lmo = _call(client, _token(), "get_valuation", {"ticker": "LMKR2"})["structuredContent"]["loss_maker"]
    assert lmo["kind"] == "pre-profit grower"
    r = lmo["path_to_profitability"]["reason"]
    assert "today's treatment" not in r and "at least 5 profitable members" not in r and not r.endswith("…")
    assert lmo["cash_runway"].startswith("not assessed: no cash balance on file")
    assert "trailing twelve months to 2026-09-30" in lmo["valuation_base"]


def test_financial_loss_maker_says_it_is_outside_the_path(client):
    p = _lossmaker_payload("FINL")
    p["data"]["dcf_range"]["FINL"]["lossmaker"] = {
        "state": {"kind": "financial"}, "path": None, "not_applicable": [], "runway": None,
        "out_of_scope": "the Insurance (P&C) profile (a bank, insurer, lender or managed-care business)"}
    p["data"]["dcf_range"]["FINL"]["methods_not_applicable"] = []
    _insert_payload("FINL", p)
    lmo = _call(client, _token(), "get_valuation", {"ticker": "FINL"})["structuredContent"]["loss_maker"]
    assert lmo["kind"] == "financial (outside the loss-maker path)" and "cash_runway" not in lmo
    assert "no equity-raise runway" in lmo["not_on_the_loss_maker_path"]
