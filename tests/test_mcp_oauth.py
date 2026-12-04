"""MCP connector OAuth (owner, 2026-12-04): what Claude's and ChatGPT's connectors need -- discovery, dynamic and
metadata-document client registration, authorization code + PKCE through the app's consent page, refresh rotation
with replay detection, revocation, and /mcp accepting the access token. No network: temp sqlite, fake users."""
from __future__ import annotations

import base64
import hashlib
import json
import secrets
from types import SimpleNamespace
from urllib.parse import parse_qs, urlparse

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.backend.routes import mcp as mcp_routes
from app.backend.routes import mcp_oauth as oauth_routes
from app.backend.routes.deps import require_user
from app.backend.services import mcp_oauth as oa
from app.backend.services import mcp_server, mcp_tokens
from src.data import db

BASE = "https://api.example.test"
APP = "https://app.example.test"
REDIRECT = "https://claude.ai/api/mcp/auth_callback"
USER = 7


@pytest.fixture
def client(tmp_path, monkeypatch):
    monkeypatch.delenv("DATABASE_URL", raising=False)
    monkeypatch.delenv("REDIS_URL", raising=False)
    monkeypatch.delenv("BILLING_ENFORCED", raising=False)
    monkeypatch.setenv("APP_BASE_URL", APP)
    monkeypatch.setenv("MCP_PUBLIC_URL", BASE)
    monkeypatch.setenv("RUN_ARCHIVE_PATH", str(tmp_path / "run_archive.db"))
    db.close_all_connections()
    monkeypatch.setitem(oa._READY, "path", None)
    monkeypatch.setitem(mcp_tokens._READY, "path", None)
    from app.backend.services import billing
    monkeypatch.setitem(billing._READY, "v", False)
    mcp_server._SUMMARY_CACHE.clear()
    mcp_tokens.reset_local_buckets()
    oa.reset_ip_limits()
    user = SimpleNamespace(id=USER, role="member", email="u@x.test")
    monkeypatch.setattr(mcp_tokens, "load_user", lambda uid: user if uid == USER else None)
    from app.backend.services import analysis_service as svc
    svc._ensure_web_runs_table()
    app = FastAPI()
    app.include_router(mcp_routes.router)
    app.include_router(oauth_routes.router)
    app.dependency_overrides[require_user] = lambda: user
    yield TestClient(app)
    db.close_all_connections()


def _pkce():
    verifier = secrets.token_urlsafe(48)
    challenge = base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).rstrip(b"=").decode()
    return verifier, challenge


def _register(c, **extra):
    r = c.post("/oauth/register", json={"client_name": "Claude", "redirect_uris": [REDIRECT], **extra})
    assert r.status_code == 201, r.text
    return r.json()


def _authorize(c, client_id, challenge, **extra):
    params = {"response_type": "code", "client_id": client_id, "redirect_uri": REDIRECT, "code_challenge": challenge,
              "code_challenge_method": "S256", "state": "st-1", "scope": oa.SCOPE, "resource": f"{BASE}/mcp", **extra}
    return c.get("/oauth/authorize", params=params, allow_redirects=False)


def _consent(c, client_id, challenge, approve=True):
    r = _authorize(c, client_id, challenge)
    assert r.status_code == 302
    loc = r.headers["location"]
    assert loc.startswith(f"{APP}/#/connect/authorize?request=")
    rid = loc.split("request=")[1]
    info = c.get(f"/oauth/requests/{rid}").json()
    assert info["client_name"] == "Claude" and info["redirect_host"] == "claude.ai"
    d = c.post(f"/oauth/requests/{rid}/decision", json={"approve": approve}).json()
    return rid, urlparse(d["redirect"])


def _connect(c):
    reg = _register(c)
    verifier, challenge = _pkce()
    _, back = _consent(c, reg["client_id"], challenge)
    code = parse_qs(back.query)["code"][0]
    r = c.post("/oauth/token", data={"grant_type": "authorization_code", "code": code, "redirect_uri": REDIRECT,
                                     "client_id": reg["client_id"], "code_verifier": verifier,
                                     "resource": f"{BASE}/mcp"})
    assert r.status_code == 200, r.text
    return reg, r.json()


def _mcp(c, token, method="tools/list"):
    return c.post("/mcp", headers={"Authorization": f"Bearer {token}"},
                  json={"jsonrpc": "2.0", "id": 1, "method": method, "params": {}})


# ── discovery ──────────────────────────────────────────────────────────────

def test_discovery_documents(client):
    pr = client.get("/.well-known/oauth-protected-resource/mcp").json()
    assert pr["resource"] == f"{BASE}/mcp" and pr["authorization_servers"] == [BASE]
    assert client.get("/.well-known/oauth-protected-resource").json() == pr
    for path in ("/.well-known/oauth-authorization-server", "/.well-known/openid-configuration"):
        md = client.get(path).json()
        assert md["issuer"] == BASE and md["token_endpoint"] == f"{BASE}/oauth/token"
        assert md["code_challenge_methods_supported"] == ["S256"]
        assert md["registration_endpoint"] == f"{BASE}/oauth/register"
        assert md["client_id_metadata_document_supported"] is True


def test_unauthenticated_mcp_points_at_the_metadata(client):
    r = _mcp(client, "nope")
    assert r.status_code == 401
    assert f'resource_metadata="{BASE}/.well-known/oauth-protected-resource/mcp"' in r.headers["www-authenticate"]


# ── registration ───────────────────────────────────────────────────────────

@pytest.mark.parametrize("uris", [[], ["http://evil.example/cb"], ["https://x.test/cb#frag"], ["notaurl"]])
def test_registration_rejects_bad_redirects(client, uris):
    r = client.post("/oauth/register", json={"redirect_uris": uris})
    assert r.status_code == 400 and r.json()["error"] == "invalid_redirect_uri"


def test_registration_allows_loopback_http_and_issues_secrets_only_to_confidential_clients(client):
    pub = client.post("/oauth/register", json={"redirect_uris": ["http://127.0.0.1:33418/callback"]}).json()
    assert "client_secret" not in pub and pub["token_endpoint_auth_method"] == "none"
    conf = _register(client, token_endpoint_auth_method="client_secret_basic")
    assert conf["client_secret"]


# ── the flow ───────────────────────────────────────────────────────────────

def test_full_flow_and_the_token_reads_mcp(client):
    reg, tok = _connect(client)
    assert tok["token_type"] == "Bearer" and tok["access_token"].startswith("ahfoat_")
    r = _mcp(client, tok["access_token"])
    assert r.status_code == 200 and r.json()["result"]["tools"]
    conns = client.get("/account/mcp-connections").json()["connections"]
    assert [x["client_name"] for x in conns] == ["Claude"]


def test_state_and_issuer_go_back_to_the_client(client):
    reg = _register(client)
    _, back = _consent(client, reg["client_id"], _pkce()[1])
    q = parse_qs(back.query)
    assert back.netloc == "claude.ai" and q["state"] == ["st-1"] and q["iss"] == [BASE]


def test_wrong_verifier_and_code_reuse_fail(client):
    reg = _register(client)
    verifier, challenge = _pkce()
    _, back = _consent(client, reg["client_id"], challenge)
    code = parse_qs(back.query)["code"][0]
    form = {"grant_type": "authorization_code", "code": code, "redirect_uri": REDIRECT, "client_id": reg["client_id"]}
    bad = client.post("/oauth/token", data={**form, "code_verifier": _pkce()[0]})
    assert bad.status_code == 400 and bad.json()["error"] == "invalid_grant"
    ok = client.post("/oauth/token", data={**form, "code_verifier": verifier})
    assert ok.status_code == 200
    again = client.post("/oauth/token", data={**form, "code_verifier": verifier})
    assert again.status_code == 400 and again.json()["error"] == "invalid_grant"


def test_unregistered_redirect_is_shown_never_followed(client):
    reg = _register(client)
    r = _authorize(client, reg["client_id"], _pkce()[1], redirect_uri="https://evil.example/cb")
    assert r.status_code == 400 and "location" not in r.headers and "not registered" in r.text


def test_missing_pkce_goes_back_as_an_error(client):
    reg = _register(client)
    r = _authorize(client, reg["client_id"], "", code_challenge_method="plain")
    q = parse_qs(urlparse(r.headers["location"]).query)
    assert r.status_code == 302 and q["error"] == ["invalid_request"]


def test_wrong_resource_is_refused(client):
    reg = _register(client)
    r = _authorize(client, reg["client_id"], _pkce()[1], resource="https://other.example/mcp")
    assert parse_qs(urlparse(r.headers["location"]).query)["error"] == ["invalid_target"]


def test_decline_returns_access_denied_and_the_request_is_single_use(client):
    reg = _register(client)
    rid, back = _consent(client, reg["client_id"], _pkce()[1], approve=False)
    assert parse_qs(back.query)["error"] == ["access_denied"]
    assert client.post(f"/oauth/requests/{rid}/decision", json={"approve": True}).status_code == 404


def test_no_app_base_url_fails_closed(client, monkeypatch):
    monkeypatch.delenv("APP_BASE_URL")
    reg = _register(client)
    r = _authorize(client, reg["client_id"], _pkce()[1])
    assert r.status_code == 503 and "location" not in r.headers


def test_confidential_client_must_authenticate(client):
    reg = _register(client, token_endpoint_auth_method="client_secret_basic")
    verifier, challenge = _pkce()
    _, back = _consent(client, reg["client_id"], challenge)
    form = {"grant_type": "authorization_code", "code": parse_qs(back.query)["code"][0], "redirect_uri": REDIRECT,
            "code_verifier": verifier}
    r = client.post("/oauth/token", data={**form, "client_id": reg["client_id"]})
    assert r.status_code == 401
    basic = base64.b64encode(f"{reg['client_id']}:{reg['client_secret']}".encode()).decode()
    r = client.post("/oauth/token", data=form, headers={"Authorization": f"Basic {basic}"})
    assert r.status_code == 200


# ── refresh, revoke ────────────────────────────────────────────────────────

def test_refresh_rotates_and_replay_revokes_the_connection(client):
    reg, tok = _connect(client)
    form = {"grant_type": "refresh_token", "client_id": reg["client_id"]}
    r1 = client.post("/oauth/token", data={**form, "refresh_token": tok["refresh_token"]})
    assert r1.status_code == 200 and r1.json()["refresh_token"] != tok["refresh_token"]
    assert _mcp(client, r1.json()["access_token"]).status_code == 200
    replay = client.post("/oauth/token", data={**form, "refresh_token": tok["refresh_token"]})
    assert replay.status_code == 400 and replay.json()["error"] == "invalid_grant"
    assert _mcp(client, r1.json()["access_token"]).status_code == 401          # whole grant gone
    assert client.get("/account/mcp-connections").json()["connections"] == []


def test_refresh_token_is_bound_to_its_client(client):
    _, tok = _connect(client)
    other = client.post("/oauth/register", json={"redirect_uris": ["https://chatgpt.com/cb"]}).json()
    r = client.post("/oauth/token", data={"grant_type": "refresh_token", "client_id": other["client_id"],
                                          "refresh_token": tok["refresh_token"]})
    assert r.status_code == 400


def test_disconnect_and_revoke_kill_the_token(client):
    _, tok = _connect(client)
    gid = client.get("/account/mcp-connections").json()["connections"][0]["id"]
    assert client.delete(f"/account/mcp-connections/{gid}").json()["revoked"] is True
    assert _mcp(client, tok["access_token"]).status_code == 401
    _, tok2 = _connect(client)
    assert client.post("/oauth/revoke", data={"token": tok2["refresh_token"]}).status_code == 200
    assert _mcp(client, tok2["access_token"]).status_code == 401


def test_expired_access_token_is_refused(client):
    _, tok = _connect(client)
    db.execute("UPDATE oauth_tokens SET expires_at = ? WHERE kind = 'access'", ["2000-01-01T00:00:00+00:00"])
    assert _mcp(client, tok["access_token"]).status_code == 401


def test_personal_tokens_still_work(client):
    raw, _ = mcp_tokens.create_token(USER, "cli")
    assert _mcp(client, raw).status_code == 200


# ── metadata-document clients ──────────────────────────────────────────────

CIMD = "https://client.example/oauth/metadata.json"


class _Resp:
    def __init__(self, doc, status=200):
        self.status_code = status
        self.raw = SimpleNamespace(read=lambda n, decode_content=True: json.dumps(doc).encode())

    def close(self):
        pass


def test_url_client_id_uses_its_metadata_document(client, monkeypatch):
    import requests
    monkeypatch.setattr(oa, "_public_host", lambda h: True)
    doc = {"client_id": CIMD, "client_name": "ChatGPT", "redirect_uris": [REDIRECT]}
    monkeypatch.setattr(requests, "get", lambda *a, **k: _Resp(doc))
    verifier, challenge = _pkce()
    r = _authorize(client, CIMD, challenge)
    assert r.status_code == 302 and r.headers["location"].startswith(APP)
    assert oa.get_client(CIMD)["client_name"] == "ChatGPT"


def test_url_client_id_on_a_private_host_is_refused(client, monkeypatch):
    monkeypatch.setattr(oa, "_public_host", lambda h: False)
    r = _authorize(client, "https://10.0.0.5/meta.json", _pkce()[1])
    assert r.status_code == 400 and "location" not in r.headers


def test_metadata_document_must_name_itself(client, monkeypatch):
    import requests
    monkeypatch.setattr(oa, "_public_host", lambda h: True)
    monkeypatch.setattr(requests, "get", lambda *a, **k: _Resp({"client_id": "https://other/x",
                                                                 "redirect_uris": [REDIRECT]}))
    assert _authorize(client, CIMD, _pkce()[1]).status_code == 400


def test_public_host_check_rejects_loopback():
    assert oa._public_host("localhost") is False


# ── wiring ─────────────────────────────────────────────────────────────────

def test_oauth_paths_are_public_in_the_gate_and_get_cors():
    from app.backend import auth_gate
    for p in ("/oauth/authorize", "/oauth/token", "/oauth/register", "/oauth/revoke",
              "/.well-known/oauth-protected-resource/mcp", "/.well-known/oauth-authorization-server",
              "/.well-known/openid-configuration"):
        assert auth_gate._is_public(p), p
    assert not auth_gate._is_public("/oauth/requests/abc")
    assert not auth_gate._is_public("/account/mcp-connections")
    assert mcp_routes._cors_path("/oauth/token") and mcp_routes._cors_path("/.well-known/oauth-authorization-server")
    assert not mcp_routes._cors_path("/oauth/requests/x")


def test_account_deletion_covers_the_oauth_tables():
    from app.backend.services.account_deletion import RAW_TABLES
    names = {t for t, _ in RAW_TABLES}
    assert {"oauth_grants", "oauth_tokens", "oauth_codes"} <= names


def test_iss_is_the_address_sign_in_started_on_even_when_the_app_posts_elsewhere(client, monkeypatch):
    """Regression (owner, 2026-12-04): Claude added the connector at mcp.equitableresearch.app, but the consent page
    posts its decision to the API's Railway host; iss came back as the Railway host and Claude refused the issuer."""
    monkeypatch.delenv("MCP_PUBLIC_URL", raising=False)
    brand = {"x-forwarded-proto": "https", "x-forwarded-host": "mcp.brand.test"}
    other = {"x-forwarded-proto": "https", "x-forwarded-host": "backend.host.test"}
    meta = client.get("/.well-known/oauth-authorization-server", headers=brand).json()
    assert meta["issuer"] == "https://mcp.brand.test"
    reg = client.post("/oauth/register", json={"client_name": "Claude", "redirect_uris": [REDIRECT]}, headers=brand).json()
    verifier, challenge = _pkce()
    r = client.get("/oauth/authorize", headers=brand, allow_redirects=False, params={
        "response_type": "code", "client_id": reg["client_id"], "redirect_uri": REDIRECT, "code_challenge": challenge,
        "code_challenge_method": "S256", "state": "s", "resource": "https://mcp.brand.test/mcp"})
    rid = r.headers["location"].split("request=")[1]
    d = client.post(f"/oauth/requests/{rid}/decision", json={"approve": True}, headers=other).json()
    q = parse_qs(urlparse(d["redirect"]).query)
    assert q["iss"] == [meta["issuer"]]
    tok = client.post("/oauth/token", headers=brand, data={
        "grant_type": "authorization_code", "code": q["code"][0], "redirect_uri": REDIRECT,
        "client_id": reg["client_id"], "code_verifier": verifier, "resource": "https://mcp.brand.test/mcp"})
    assert tok.status_code == 200, tok.text
    listed = client.post("/mcp", headers={**brand, "Authorization": f"Bearer {tok.json()['access_token']}"},
                         json={"jsonrpc": "2.0", "id": 1, "method": "tools/list"})
    assert listed.status_code == 200 and listed.json()["result"]["tools"]


def test_connector_domain_serves_the_brand_icon_and_initialize_names_it(client, monkeypatch):
    for path, ctype in (("/favicon.ico", "image/x-icon"), ("/favicon.svg", "image/svg+xml"),
                        ("/icon-512x512.png", "image/png")):
        r = client.get(path)
        assert r.status_code == 200 and r.headers["content-type"].startswith(ctype) and len(r.content) > 100
    info = mcp_server.server_info()
    assert info["title"] == "Equitable Research" and info["websiteUrl"] == APP
    assert info["icons"][0]["src"] == f"{APP}/icon-512x512.png"
