"""
app/backend/services/mcp_oauth.py
==================================
OAuth 2.1 for the MCP connector (owner, 2026-12-04): what Claude's custom connectors and ChatGPT's connectors need to
sign a user in. Personal access tokens (mcp_tokens.py) keep working for clients that take a header.

The MCP authorization spec (2025-06-18 / 2025-11-25) in the parts a remote server must implement:
  * Protected Resource Metadata (RFC 9728) naming this server as the authorization server, and a 401 from /mcp whose
    WWW-Authenticate carries `resource_metadata`.
  * Authorization Server Metadata (RFC 8414; also served as openid-configuration, which some clients try first).
  * Client registration two ways: Dynamic Client Registration (RFC 7591) and Client ID Metadata Documents (an HTTPS
    client_id whose JSON lists the redirect URIs; fetched with an SSRF guard).
  * Authorization code + PKCE (S256 only), exact redirect_uri match, `resource` (RFC 8707) checked against /mcp.
  * Refresh tokens rotate; presenting a rotated refresh token again revokes the whole grant (replay detection).

Consent happens in the web app, not here: /oauth/authorize validates the request, stores it for ten minutes and
redirects to `{APP_BASE_URL}/#/connect/authorize?request=<id>`. The signed-in user approves or denies there; the app
posts the decision with the session JWT and the browser goes on to the client's redirect_uri.

Tokens are opaque (`ahfoat_` access, 1 hour; `ahfort_` refresh, 30 days); only SHA-256 hashes are stored. One grant
per (user, client) authorization; the user lists and revokes grants in Menu > Connections. Read-only scope.

Tables (lazy CREATE TABLE IF NOT EXISTS; no ALTER of an existing table): oauth_clients, oauth_requests, oauth_codes,
oauth_grants, oauth_tokens.
"""
from __future__ import annotations

import base64
import hashlib
import hmac
import ipaddress
import json
import logging
import os
import re
import secrets
import socket
import threading
import time
from datetime import datetime, timedelta, timezone
from typing import Any, Optional
from urllib.parse import urlencode, urlparse

logger = logging.getLogger(__name__)

SCOPE = "research:read"
ACCESS_PREFIX = "ahfoat_"
REFRESH_PREFIX = "ahfort_"
ACCESS_TTL_S = 3600
REFRESH_TTL_S = 30 * 24 * 3600
REQUEST_TTL_S = 600
CODE_TTL_S = 300
MAX_REDIRECT_URIS = 10
MAX_CLIENT_NAME = 80
CIMD_MAX_BYTES = 16 * 1024
CIMD_TIMEOUT_S = 5
CIMD_CACHE_S = 24 * 3600
_TOKEN_RE = re.compile(r"^ahfo[ar]t_[A-Za-z0-9_\-]{32,64}$")
_VERIFIER_RE = re.compile(r"^[A-Za-z0-9\-._~]{43,128}$")
_CHALLENGE_RE = re.compile(r"^[A-Za-z0-9\-_]{43}$")


class OAuthError(Exception):
    """An RFC 6749 error: `error` code, description, HTTP status."""

    def __init__(self, error: str, description: str, status: int = 400):
        super().__init__(description)
        self.error, self.description, self.status = error, description, status

    def body(self) -> dict:
        return {"error": self.error, "error_description": self.description}


# ── time, hashing, rows ────────────────────────────────────────────────────

def _now() -> datetime:
    return datetime.now(timezone.utc)


def _iso(dt: Optional[datetime] = None) -> str:
    return (dt or _now()).isoformat(timespec="seconds")


def _parse(v) -> Optional[datetime]:
    if not v:
        return None
    try:
        d = datetime.fromisoformat(str(v))
    except ValueError:
        return None
    return d if d.tzinfo else d.replace(tzinfo=timezone.utc)


def _h(raw: str) -> str:
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()


def _get(row, key, idx):
    if row is None:
        return None
    if isinstance(row, dict):
        return row.get(key)
    try:
        return row[key]
    except (KeyError, IndexError, TypeError):
        return row[idx]


# ── base URLs ──────────────────────────────────────────────────────────────

def issuer(request_base: Optional[str] = None) -> str:
    """This server's public origin. MCP_PUBLIC_URL when set (the Railway domain), else the request's own origin
    as the proxy reports it."""
    return ((os.environ.get("MCP_PUBLIC_URL") or "").strip().rstrip("/") or (request_base or "").rstrip("/"))


def resource_url(base: str) -> str:
    return f"{base}/mcp"


def app_base_url() -> str:
    return (os.environ.get("APP_BASE_URL") or "").strip().rstrip("/")


def protected_resource_metadata(base: str) -> dict:
    return {"resource": resource_url(base), "authorization_servers": [base], "scopes_supported": [SCOPE],
            "bearer_methods_supported": ["header"], "resource_name": "Equitable research",
            "resource_documentation": f"{app_base_url() or base}/#/menu"}


def authorization_server_metadata(base: str) -> dict:
    return {
        "issuer": base,
        "authorization_endpoint": f"{base}/oauth/authorize",
        "token_endpoint": f"{base}/oauth/token",
        "registration_endpoint": f"{base}/oauth/register",
        "revocation_endpoint": f"{base}/oauth/revoke",
        "scopes_supported": [SCOPE],
        "response_types_supported": ["code"],
        "response_modes_supported": ["query"],
        "grant_types_supported": ["authorization_code", "refresh_token"],
        "code_challenge_methods_supported": ["S256"],
        "token_endpoint_auth_methods_supported": ["none", "client_secret_post", "client_secret_basic"],
        "revocation_endpoint_auth_methods_supported": ["none", "client_secret_post", "client_secret_basic"],
        "client_id_metadata_document_supported": True,
        "service_documentation": f"{app_base_url() or base}/#/menu",
    }


def www_authenticate(base: str, error: Optional[str] = "invalid_token") -> str:
    parts = ['Bearer realm="mcp"', f'resource_metadata="{base}/.well-known/oauth-protected-resource/mcp"',
             f'scope="{SCOPE}"']
    if error:
        parts.append(f'error="{error}"')
    return ", ".join(parts)


# ── tables ─────────────────────────────────────────────────────────────────

_READY = {"path": None}
_LOCK = threading.Lock()


def ensure_tables() -> None:
    from src.data import db
    key = "pg" if db.is_postgres() else db.get_db_path()
    if _READY["path"] == key:
        return
    with _LOCK:
        if _READY["path"] == key:
            return
        pk = "BIGSERIAL PRIMARY KEY" if db.is_postgres() else "INTEGER PRIMARY KEY AUTOINCREMENT"
        db.ensure_table("CREATE TABLE IF NOT EXISTS oauth_clients (client_id TEXT PRIMARY KEY, kind TEXT NOT NULL, "
                        "client_name TEXT, client_uri TEXT, redirect_uris TEXT NOT NULL, "
                        "token_endpoint_auth_method TEXT NOT NULL, client_secret_hash TEXT, "
                        "created_at TEXT NOT NULL, fetched_at TEXT)")
        db.ensure_table("CREATE TABLE IF NOT EXISTS oauth_requests (id TEXT PRIMARY KEY, client_id TEXT NOT NULL, "
                        "redirect_uri TEXT NOT NULL, code_challenge TEXT NOT NULL, scope TEXT NOT NULL, "
                        "resource TEXT, state TEXT, created_at TEXT NOT NULL, expires_at TEXT NOT NULL, "
                        "decided_at TEXT)")
        db.ensure_table("CREATE TABLE IF NOT EXISTS oauth_codes (code_hash TEXT PRIMARY KEY, request_id TEXT NOT NULL, "
                        "user_id INTEGER NOT NULL, client_id TEXT NOT NULL, redirect_uri TEXT NOT NULL, "
                        "code_challenge TEXT NOT NULL, scope TEXT NOT NULL, resource TEXT, "
                        "expires_at TEXT NOT NULL, used_at TEXT)")
        db.ensure_table(f"CREATE TABLE IF NOT EXISTS oauth_grants (id {pk}, user_id INTEGER NOT NULL, "
                        "client_id TEXT NOT NULL, client_name TEXT, scope TEXT NOT NULL, resource TEXT, "
                        "created_at TEXT NOT NULL, last_used_at TEXT, revoked_at TEXT)")
        db.execute("CREATE INDEX IF NOT EXISTS idx_oauth_grants_user ON oauth_grants (user_id)")
        db.ensure_table("CREATE TABLE IF NOT EXISTS oauth_tokens (token_hash TEXT PRIMARY KEY, "
                        "grant_id INTEGER NOT NULL, user_id INTEGER NOT NULL, kind TEXT NOT NULL, "
                        "created_at TEXT NOT NULL, expires_at TEXT NOT NULL, used_at TEXT, revoked_at TEXT)")
        db.execute("CREATE INDEX IF NOT EXISTS idx_oauth_tokens_grant ON oauth_tokens (grant_id)")
        _READY["path"] = key


def _sweep() -> None:
    """Drop expired requests and codes (cheap; called on new authorizations)."""
    from src.data import db
    cutoff = _iso(_now() - timedelta(hours=1))
    try:
        db.execute("DELETE FROM oauth_requests WHERE expires_at < ?", [cutoff])
        db.execute("DELETE FROM oauth_codes WHERE expires_at < ?", [cutoff])
        db.execute("DELETE FROM oauth_tokens WHERE expires_at < ?", [_iso(_now() - timedelta(days=1))])
    except Exception as exc:                                # noqa: BLE001
        logger.info("oauth sweep failed: %s", type(exc).__name__)


# ── redirect URIs ──────────────────────────────────────────────────────────

_LOOPBACK = {"localhost", "127.0.0.1", "[::1]", "::1"}


def valid_redirect_uri(uri: Any) -> bool:
    """https anywhere; http only on a loopback host (native and desktop clients). No fragment, no userinfo."""
    if not isinstance(uri, str) or len(uri) > 2000:
        return False
    try:
        p = urlparse(uri)
    except ValueError:
        return False
    if p.fragment or p.username or p.password or not p.hostname:
        return False
    if p.scheme == "https":
        return True
    return p.scheme == "http" and (p.hostname or "").lower() in _LOOPBACK


def _clean(s: Any, n: int) -> Optional[str]:
    if not isinstance(s, str):
        return None
    s = re.sub(r"[\x00-\x1f\x7f]", "", s).strip()
    return s[:n] or None


# ── clients: dynamic registration ──────────────────────────────────────────

def register_client(meta: Any) -> dict:
    """RFC 7591. Returns the registration response (client_secret only for a confidential client, once)."""
    if not isinstance(meta, dict):
        raise OAuthError("invalid_client_metadata", "Body must be a JSON object")
    uris = meta.get("redirect_uris")
    if not isinstance(uris, list) or not uris or len(uris) > MAX_REDIRECT_URIS:
        raise OAuthError("invalid_redirect_uri", f"redirect_uris must list 1 to {MAX_REDIRECT_URIS} URIs")
    if not all(valid_redirect_uri(u) for u in uris):
        raise OAuthError("invalid_redirect_uri", "Each redirect URI must be https (or http on localhost), "
                                                 "without a fragment")
    method = meta.get("token_endpoint_auth_method") or "none"
    if method not in ("none", "client_secret_post", "client_secret_basic"):
        raise OAuthError("invalid_client_metadata", f"Unsupported token_endpoint_auth_method: {str(method)[:40]}")
    grants = meta.get("grant_types") or ["authorization_code", "refresh_token"]
    if not isinstance(grants, list) or "authorization_code" not in grants or \
            any(g not in ("authorization_code", "refresh_token") for g in grants):
        raise OAuthError("invalid_client_metadata", "grant_types may be authorization_code and refresh_token only")
    rtypes = meta.get("response_types") or ["code"]
    if rtypes != ["code"]:
        raise OAuthError("invalid_client_metadata", "response_types must be [\"code\"]")
    from src.data import db
    ensure_tables()
    client_id = "ahfc_" + secrets.token_urlsafe(18)
    secret = secrets.token_urlsafe(32) if method != "none" else None
    name = _clean(meta.get("client_name"), MAX_CLIENT_NAME)
    client_uri = meta.get("client_uri") if isinstance(meta.get("client_uri"), str) and \
        str(meta.get("client_uri")).startswith("https://") else None
    now = _iso()
    db.execute("INSERT INTO oauth_clients (client_id, kind, client_name, client_uri, redirect_uris, "
               "token_endpoint_auth_method, client_secret_hash, created_at) VALUES (?, 'dcr', ?, ?, ?, ?, ?, ?)",
               [client_id, name, client_uri, json.dumps(uris), method, _h(secret) if secret else None, now])
    out = {"client_id": client_id, "client_id_issued_at": int(_now().timestamp()), "redirect_uris": uris,
           "token_endpoint_auth_method": method, "grant_types": grants, "response_types": ["code"],
           "scope": SCOPE}
    if name:
        out["client_name"] = name
    if secret:
        out["client_secret"] = secret
        out["client_secret_expires_at"] = 0
    return out


# ── clients: metadata documents (HTTPS client_id) ──────────────────────────

def _public_host(host: str) -> bool:
    """Every address the host resolves to is public (no loopback, private, link-local, reserved)."""
    try:
        infos = socket.getaddrinfo(host, 443, proto=socket.IPPROTO_TCP)
    except OSError:
        return False
    for info in infos:
        try:
            ip = ipaddress.ip_address(info[4][0])
        except ValueError:
            return False
        if not ip.is_global:
            return False
    return bool(infos)


def _fetch_cimd(client_id: str) -> dict:
    import requests
    p = urlparse(client_id)
    if p.scheme != "https" or not p.hostname or p.username or p.password or p.fragment or p.path in ("", "/"):
        raise OAuthError("invalid_client", "A URL client_id must be an https URL with a path")
    if not _public_host(p.hostname):
        raise OAuthError("invalid_client", "The client metadata host is not reachable from here")
    try:
        r = requests.get(client_id, timeout=CIMD_TIMEOUT_S, allow_redirects=False, stream=True,
                         headers={"Accept": "application/json"})
        if r.status_code != 200:
            raise OAuthError("invalid_client", f"Client metadata document returned HTTP {r.status_code}")
        body = r.raw.read(CIMD_MAX_BYTES + 1, decode_content=True)
        r.close()
    except OAuthError:
        raise
    except Exception as exc:                                # noqa: BLE001
        raise OAuthError("invalid_client", f"Client metadata document unavailable ({type(exc).__name__})")
    if len(body) > CIMD_MAX_BYTES:
        raise OAuthError("invalid_client", "Client metadata document too large")
    try:
        doc = json.loads(body)
    except ValueError:
        raise OAuthError("invalid_client", "Client metadata document is not JSON")
    if not isinstance(doc, dict) or doc.get("client_id") != client_id:
        raise OAuthError("invalid_client", "Client metadata document client_id does not match its URL")
    uris = doc.get("redirect_uris")
    if not isinstance(uris, list) or not uris or len(uris) > MAX_REDIRECT_URIS or \
            not all(valid_redirect_uri(u) for u in uris):
        raise OAuthError("invalid_client", "Client metadata document has no valid redirect_uris")
    method = doc.get("token_endpoint_auth_method") or "none"
    if method != "none":
        # A metadata-document client cannot hold a secret we issued; private_key_jwt is not supported here.
        raise OAuthError("invalid_client", "Only public clients (token_endpoint_auth_method none) may use a URL "
                                           "client_id")
    return doc


def get_client(client_id: Any) -> dict:
    """The client record {client_id, kind, client_name, client_uri, redirect_uris, token_endpoint_auth_method,
    client_secret_hash}; fetches (and caches) a metadata document for an https client_id."""
    if not isinstance(client_id, str) or not client_id or len(client_id) > 500:
        raise OAuthError("invalid_client", "Unknown client")
    from src.data import db
    ensure_tables()
    row = db.query_one("SELECT client_id, kind, client_name, client_uri, redirect_uris, token_endpoint_auth_method, "
                       "client_secret_hash, fetched_at FROM oauth_clients WHERE client_id = ?", [client_id])
    if client_id.startswith("https://"):
        fresh = row is not None and (_parse(_get(row, "fetched_at", 7)) or _now() - timedelta(days=9)) > \
            _now() - timedelta(seconds=CIMD_CACHE_S)
        if not fresh:
            doc = _fetch_cimd(client_id)
            name = _clean(doc.get("client_name"), MAX_CLIENT_NAME)
            curi = doc.get("client_uri") if isinstance(doc.get("client_uri"), str) and \
                str(doc.get("client_uri")).startswith("https://") else None
            if row is None:
                db.execute("INSERT INTO oauth_clients (client_id, kind, client_name, client_uri, redirect_uris, "
                           "token_endpoint_auth_method, created_at, fetched_at) VALUES (?, 'cimd', ?, ?, ?, 'none', "
                           "?, ?)", [client_id, name, curi, json.dumps(doc["redirect_uris"]), _iso(), _iso()])
            else:
                db.execute("UPDATE oauth_clients SET client_name = ?, client_uri = ?, redirect_uris = ?, "
                           "fetched_at = ? WHERE client_id = ?",
                           [name, curi, json.dumps(doc["redirect_uris"]), _iso(), client_id])
            return {"client_id": client_id, "kind": "cimd", "client_name": name, "client_uri": curi,
                    "redirect_uris": doc["redirect_uris"], "token_endpoint_auth_method": "none",
                    "client_secret_hash": None}
    if row is None:
        raise OAuthError("invalid_client", "Unknown client")
    keys = ("client_id", "kind", "client_name", "client_uri", "redirect_uris", "token_endpoint_auth_method",
            "client_secret_hash")
    c = {k: _get(row, k, i) for i, k in enumerate(keys)}
    c["redirect_uris"] = json.loads(c["redirect_uris"] or "[]")
    return c


def authenticate_client(client: dict, secret: Optional[str]) -> None:
    if client["token_endpoint_auth_method"] == "none":
        return
    if not secret or not client.get("client_secret_hash") or \
            not hmac.compare_digest(_h(secret), str(client["client_secret_hash"])):
        raise OAuthError("invalid_client", "Client authentication failed", 401)


def display_name(client: dict) -> str:
    name = client.get("client_name")
    if name:
        return name
    host = urlparse((client.get("redirect_uris") or [""])[0]).hostname or ""
    return host or "An MCP client"


# ── authorize ──────────────────────────────────────────────────────────────

def start_authorization(params: dict, base: str) -> tuple[Optional[str], Optional[str]]:
    """Validate an /oauth/authorize request. Returns (consent_url, None) to send the browser to the app, or
    (None, client_redirect_with_error) when the error can go back to a verified redirect_uri. Raises OAuthError when it
    cannot (unknown client or unregistered redirect_uri): the caller shows the error itself, never redirects."""
    client = get_client(params.get("client_id"))
    redirect_uri = params.get("redirect_uri")
    uris = client["redirect_uris"]
    if redirect_uri is None and len(uris) == 1:
        redirect_uri = uris[0]
    if redirect_uri not in uris:
        raise OAuthError("invalid_request", "redirect_uri is not registered for this client")
    state = params.get("state")

    def back(error: str, desc: str) -> tuple[None, str]:
        return None, _with_query(redirect_uri, {"error": error, "error_description": desc, "state": state,
                                                "iss": base})

    if params.get("response_type") != "code":
        return back("unsupported_response_type", "response_type must be code")
    challenge, method = params.get("code_challenge"), params.get("code_challenge_method") or "plain"
    if not challenge or method != "S256" or not _CHALLENGE_RE.match(str(challenge)):
        return back("invalid_request", "PKCE with code_challenge_method S256 is required")
    scope = (params.get("scope") or SCOPE).strip()
    if any(s not in (SCOPE,) for s in scope.split()):
        return back("invalid_scope", f"Supported scope: {SCOPE}")
    resource = params.get("resource")
    if resource and resource.rstrip("/") not in (resource_url(base), base):
        return back("invalid_target", "resource must be this server's /mcp endpoint")
    if not app_base_url():
        raise OAuthError("server_error", "Sign-in is not configured on this server (APP_BASE_URL is unset)", 503)
    from src.data import db
    ensure_tables()
    _sweep()
    rid = secrets.token_urlsafe(24)
    now = _now()
    db.execute("INSERT INTO oauth_requests (id, client_id, redirect_uri, code_challenge, scope, resource, state, "
               "created_at, expires_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
               [rid, client["client_id"], redirect_uri, challenge, SCOPE, resource_url(base), state,
                _iso(now), _iso(now + timedelta(seconds=REQUEST_TTL_S))])
    return f"{app_base_url()}/#/connect/authorize?request={rid}", None


def _with_query(uri: str, params: dict) -> str:
    q = urlencode({k: v for k, v in params.items() if v is not None})
    return uri + ("&" if urlparse(uri).query else "?") + q


def _load_request(rid: Any) -> dict:
    if not isinstance(rid, str) or not rid or len(rid) > 100:
        raise OAuthError("invalid_request", "Unknown or expired sign-in request", 404)
    from src.data import db
    ensure_tables()
    row = db.query_one("SELECT id, client_id, redirect_uri, code_challenge, scope, resource, state, expires_at, "
                       "decided_at FROM oauth_requests WHERE id = ?", [rid])
    keys = ("id", "client_id", "redirect_uri", "code_challenge", "scope", "resource", "state", "expires_at",
            "decided_at")
    r = {k: _get(row, k, i) for i, k in enumerate(keys)} if row else None
    if not r or r["decided_at"] or (_parse(r["expires_at"]) or _now()) <= _now():
        raise OAuthError("invalid_request", "This sign-in request has expired or was already used. Start the "
                                            "connection again from Claude or ChatGPT.", 404)
    return r


def describe_request(rid: Any) -> dict:
    """What the consent screen shows."""
    r = _load_request(rid)
    client = get_client(r["client_id"])
    return {"client_name": display_name(client), "client_uri": client.get("client_uri"),
            "redirect_host": urlparse(r["redirect_uri"]).hostname, "scope": r["scope"],
            "access": ["Read the latest report for any company you can see in the app: rating, target, valuation, "
                       "risks and sources", "Read material filing alerts for your watchlist and holdings"],
            "never": ["Start analyses or spend credits", "Change your account, watchlist or holdings"],
            "expires_at": r["expires_at"]}


def decide(rid: Any, user_id: int, approve: bool, base: str) -> str:
    """Record the user's decision; returns where the browser goes next (the client's redirect_uri)."""
    r = _load_request(rid)
    # iss (RFC 9207) must be the issuer the client discovered, i.e. the address the sign-in STARTED on. The consent
    # page posts this decision to the app's own API host, which can differ (mcp.equitableresearch.app vs the Railway
    # host): Claude rejects the mismatch. The request's stored resource is "<issuer>/mcp".
    res = (r.get("resource") or "").rstrip("/")
    base = res[: -len("/mcp")] if res.endswith("/mcp") else base
    from src.data import db
    n = db.execute("UPDATE oauth_requests SET decided_at = ? WHERE id = ? AND decided_at IS NULL", [_iso(), r["id"]])
    if not n:
        raise OAuthError("invalid_request", "This sign-in request was already used", 409)
    if not approve:
        return _with_query(r["redirect_uri"], {"error": "access_denied", "error_description": "The user declined",
                                               "state": r["state"], "iss": base})
    code = secrets.token_urlsafe(32)
    db.execute("INSERT INTO oauth_codes (code_hash, request_id, user_id, client_id, redirect_uri, code_challenge, "
               "scope, resource, expires_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
               [_h(code), r["id"], int(user_id), r["client_id"], r["redirect_uri"], r["code_challenge"], r["scope"],
                r["resource"], _iso(_now() + timedelta(seconds=CODE_TTL_S))])
    return _with_query(r["redirect_uri"], {"code": code, "state": r["state"], "iss": base})


# ── token endpoint ─────────────────────────────────────────────────────────

def _pkce_ok(verifier: Any, challenge: str) -> bool:
    if not isinstance(verifier, str) or not _VERIFIER_RE.match(verifier):
        return False
    calc = base64.urlsafe_b64encode(hashlib.sha256(verifier.encode("ascii")).digest()).rstrip(b"=").decode()
    return hmac.compare_digest(calc, challenge)


def _issue(grant_id: int, user_id: int) -> dict:
    from src.data import db
    access = ACCESS_PREFIX + secrets.token_urlsafe(32)
    refresh = REFRESH_PREFIX + secrets.token_urlsafe(32)
    now = _now()
    db.execute("INSERT INTO oauth_tokens (token_hash, grant_id, user_id, kind, created_at, expires_at) "
               "VALUES (?, ?, ?, 'access', ?, ?)",
               [_h(access), grant_id, user_id, _iso(now), _iso(now + timedelta(seconds=ACCESS_TTL_S))])
    db.execute("INSERT INTO oauth_tokens (token_hash, grant_id, user_id, kind, created_at, expires_at) "
               "VALUES (?, ?, ?, 'refresh', ?, ?)",
               [_h(refresh), grant_id, user_id, _iso(now), _iso(now + timedelta(seconds=REFRESH_TTL_S))])
    return {"access_token": access, "token_type": "Bearer", "expires_in": ACCESS_TTL_S, "refresh_token": refresh,
            "scope": SCOPE}


def revoke_grant_id(grant_id: int) -> None:
    from src.data import db
    now = _iso()
    db.execute("UPDATE oauth_grants SET revoked_at = ? WHERE id = ? AND revoked_at IS NULL", [now, grant_id])
    db.execute("UPDATE oauth_tokens SET revoked_at = ? WHERE grant_id = ? AND revoked_at IS NULL", [now, grant_id])


def exchange(form: dict, client_secret: Optional[str], base: str) -> dict:
    """POST /oauth/token for both grant types. Raises OAuthError."""
    from src.data import db
    ensure_tables()
    gt = form.get("grant_type")
    client = get_client(form.get("client_id"))
    authenticate_client(client, client_secret)
    resource = form.get("resource")
    if resource and resource.rstrip("/") not in (resource_url(base), base):
        raise OAuthError("invalid_target", "resource must be this server's /mcp endpoint")
    if gt == "authorization_code":
        code = form.get("code")
        if not isinstance(code, str) or not code:
            raise OAuthError("invalid_request", "code is required")
        row = db.query_one("SELECT code_hash, user_id, client_id, redirect_uri, code_challenge, scope, resource, "
                           "expires_at, used_at FROM oauth_codes WHERE code_hash = ?", [_h(code)])
        keys = ("code_hash", "user_id", "client_id", "redirect_uri", "code_challenge", "scope", "resource",
                "expires_at", "used_at")
        c = {k: _get(row, k, i) for i, k in enumerate(keys)} if row else None
        if not c or c["client_id"] != client["client_id"]:
            raise OAuthError("invalid_grant", "Invalid authorization code")
        if c["used_at"] or (_parse(c["expires_at"]) or _now()) <= _now():
            raise OAuthError("invalid_grant", "Authorization code expired or already used")
        if form.get("redirect_uri", c["redirect_uri"]) != c["redirect_uri"]:
            raise OAuthError("invalid_grant", "redirect_uri does not match the authorization request")
        if not _pkce_ok(form.get("code_verifier"), c["code_challenge"]):
            raise OAuthError("invalid_grant", "PKCE verification failed")
        if not db.execute("UPDATE oauth_codes SET used_at = ? WHERE code_hash = ? AND used_at IS NULL",
                          [_iso(), c["code_hash"]]):
            raise OAuthError("invalid_grant", "Authorization code already used")
        db.execute("INSERT INTO oauth_grants (user_id, client_id, client_name, scope, resource, created_at) "
                   "VALUES (?, ?, ?, ?, ?, ?)",
                   [int(c["user_id"]), client["client_id"], display_name(client), c["scope"], c["resource"], _iso()])
        g = db.query_one("SELECT id FROM oauth_grants WHERE user_id = ? AND client_id = ? ORDER BY id DESC LIMIT 1",
                         [int(c["user_id"]), client["client_id"]])
        return _issue(int(_get(g, "id", 0)), int(c["user_id"]))
    if gt == "refresh_token":
        raw = form.get("refresh_token")
        if not isinstance(raw, str) or not _TOKEN_RE.match(raw) or not raw.startswith(REFRESH_PREFIX):
            raise OAuthError("invalid_grant", "Invalid refresh token")
        row = db.query_one("SELECT t.token_hash, t.grant_id, t.user_id, t.expires_at, t.used_at, "
                           "t.revoked_at AS t_revoked, g.client_id, g.revoked_at AS g_revoked FROM oauth_tokens t JOIN oauth_grants g ON g.id = t.grant_id "
                           "WHERE t.token_hash = ? AND t.kind = 'refresh'", [_h(raw)])
        if not row:
            raise OAuthError("invalid_grant", "Invalid refresh token")
        th, gid, uid, exp, used, rev, cid, grev = (_get(row, k, i) for i, k in enumerate(
            ("token_hash", "grant_id", "user_id", "expires_at", "used_at", "t_revoked", "client_id", "g_revoked")))
        if cid != client["client_id"]:
            raise OAuthError("invalid_grant", "Refresh token was issued to another client")
        if used:
            revoke_grant_id(int(gid))                       # replay of a rotated token: kill the grant
            raise OAuthError("invalid_grant", "Refresh token already used; the connection was revoked")
        if rev or grev or (_parse(exp) or _now()) <= _now():
            raise OAuthError("invalid_grant", "Refresh token expired or revoked")
        if not db.execute("UPDATE oauth_tokens SET used_at = ? WHERE token_hash = ? AND used_at IS NULL",
                          [_iso(), th]):
            revoke_grant_id(int(gid))
            raise OAuthError("invalid_grant", "Refresh token already used; the connection was revoked")
        return _issue(int(gid), int(uid))
    raise OAuthError("unsupported_grant_type", "grant_type must be authorization_code or refresh_token")


def revoke_token(raw: Any, client_id: Any, client_secret: Optional[str]) -> None:
    """RFC 7009: revoking either token ends the connection. Unknown tokens succeed silently."""
    if not isinstance(raw, str) or not _TOKEN_RE.match(raw):
        return
    from src.data import db
    ensure_tables()
    row = db.query_one("SELECT t.grant_id, g.client_id FROM oauth_tokens t JOIN oauth_grants g ON g.id = t.grant_id "
                       "WHERE t.token_hash = ?", [_h(raw)])
    if not row:
        return
    if client_id:
        client = get_client(client_id)
        authenticate_client(client, client_secret)
        if client["client_id"] != _get(row, "client_id", 1):
            return
    revoke_grant_id(int(_get(row, "grant_id", 0)))


# ── resource side: /mcp ────────────────────────────────────────────────────

_TOUCH_S = 60


def verify_access_token(raw: Optional[str]) -> Optional[dict]:
    """{grant_id, user_id} for a live access token, else None."""
    if not raw or not _TOKEN_RE.match(raw) or not raw.startswith(ACCESS_PREFIX):
        return None
    from src.data import db
    ensure_tables()
    h = _h(raw)
    row = db.query_one("SELECT t.token_hash, t.grant_id, t.user_id, t.expires_at, t.revoked_at AS t_revoked, "
                       "g.revoked_at AS g_revoked, g.last_used_at FROM oauth_tokens t JOIN oauth_grants g ON g.id = t.grant_id "
                       "WHERE t.token_hash = ? AND t.kind = 'access'", [h])
    if not row:
        return None
    th, gid, uid, exp, rev, grev, last = (_get(row, k, i) for i, k in enumerate(
        ("token_hash", "grant_id", "user_id", "expires_at", "t_revoked", "g_revoked", "last_used_at")))
    if not hmac.compare_digest(str(th), h) or rev or grev or (_parse(exp) or _now()) <= _now():
        return None
    lu = _parse(last)
    if lu is None or (_now() - lu).total_seconds() >= _TOUCH_S:
        try:
            db.execute("UPDATE oauth_grants SET last_used_at = ? WHERE id = ?", [_iso(), int(gid)])
        except Exception as exc:                            # noqa: BLE001
            logger.info("oauth: last_used_at update failed: %s", type(exc).__name__)
    return {"grant_id": int(gid), "user_id": int(uid)}


# ── user-facing grant management ───────────────────────────────────────────

def list_grants(user_id: int) -> list[dict]:
    from src.data import db
    ensure_tables()
    rows = db.query("SELECT id, client_name, created_at, last_used_at FROM oauth_grants WHERE user_id = ? AND "
                    "revoked_at IS NULL ORDER BY created_at DESC, id DESC", [int(user_id)]) or []
    return [{"id": int(_get(r, "id", 0)), "client_name": _get(r, "client_name", 1) or "MCP client",
             "created_at": _get(r, "created_at", 2), "last_used_at": _get(r, "last_used_at", 3)} for r in rows]


def revoke_grant(user_id: int, grant_id: int) -> bool:
    from src.data import db
    ensure_tables()
    row = db.query_one("SELECT id FROM oauth_grants WHERE id = ? AND user_id = ? AND revoked_at IS NULL",
                       [int(grant_id), int(user_id)])
    if not row:
        return False
    revoke_grant_id(int(grant_id))
    return True


# ── abuse limits on the unauthenticated endpoints ──────────────────────────

_IP_HITS: dict[tuple[str, str, int], int] = {}
_IP_LOCK = threading.Lock()
IP_LIMITS = {"register": 20, "token": 60, "authorize": 60}


def ip_allowed(kind: str, ip: str) -> bool:
    window = int(time.time() // 60)
    key = (kind, ip or "?", window)
    with _IP_LOCK:
        n = _IP_HITS.get(key, 0) + 1
        _IP_HITS[key] = n
        if len(_IP_HITS) > 20_000:
            for k in [k for k in _IP_HITS if k[2] != window]:
                _IP_HITS.pop(k, None)
    return n <= IP_LIMITS.get(kind, 60)


def reset_ip_limits() -> None:
    with _IP_LOCK:
        _IP_HITS.clear()
