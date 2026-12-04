"""
app/backend/routes/mcp.py
==========================
P3-11 MCP connector (owner, 2026-12-03). Two routers:

  POST   /mcp                          the MCP server (Streamable HTTP, JSON responses). Auth: a personal access token,
                                       `Authorization: Bearer ahfmcp_...` -- NOT a session JWT. Public in auth_gate
                                       because it authenticates itself here.
  GET    /mcp, DELETE /mcp             405: no server-initiated SSE stream and no sessions in v1 (the spec allows both)
  GET    /account/mcp-tokens           the caller's tokens (prefix, name, dates) + this month's usage   (JWT)
  POST   /account/mcp-tokens           {name?} -> the new token, shown ONCE                               (JWT)
  DELETE /account/mcp-tokens/{id}      revoke                                                             (JWT)

CORS: MCP clients are mostly server-side (Claude and ChatGPT call from their own servers), but browser clients such as
the MCP Inspector need CORS. /mcp carries no cookies and authenticates by bearer token, so any origin is safe there:
`McpCorsMiddleware` answers its preflight and sets `Access-Control-Allow-Origin: *` (without credentials) on /mcp
only; every other path keeps the app's origin allowlist.
"""
from __future__ import annotations

import asyncio
import json
import logging
from typing import Any, Optional

from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.responses import JSONResponse, Response

from app.backend.routes.deps import require_user
from app.backend.services import mcp_oauth, mcp_server, mcp_tokens

logger = logging.getLogger(__name__)

router = APIRouter(tags=["mcp"])
account_router = APIRouter(prefix="/account/mcp-tokens", tags=["mcp"])

MCP_PATH = "/mcp"
MAX_BODY_BYTES = 256 * 1024
MAX_BATCH = 20


def _rpc_error_response(status: int, code: int, message: str, headers: Optional[dict] = None) -> JSONResponse:
    return JSONResponse(status_code=status, headers=headers or {},
                        content={"jsonrpc": "2.0", "id": None, "error": {"code": code, "message": message}})


def _bearer(request: Request) -> Optional[str]:
    auth = request.headers.get("Authorization") or ""
    if not auth.lower().startswith("bearer "):
        return None
    return auth[7:].strip() or None


@router.post(MCP_PATH)
async def mcp_post(request: Request):
    from app.backend.routes.mcp_oauth import request_base
    www_auth = mcp_oauth.www_authenticate(request_base(request))
    raw = _bearer(request)
    # Two credentials: an OAuth access token (Claude / ChatGPT connectors, owner 2026-12-04) or a personal access token.
    ident, rl_key = None, None
    if raw and raw.startswith(mcp_oauth.ACCESS_PREFIX):
        ident = await asyncio.to_thread(mcp_oauth.verify_access_token, raw)
        rl_key = f"o{ident['grant_id']}" if ident else None
    elif raw:
        ident = await asyncio.to_thread(mcp_tokens.verify_token, raw)
        rl_key = ident["token_id"] if ident else None
    if not ident:
        return _rpc_error_response(401, -32001, "Unauthorized: connect from Claude or ChatGPT (sign-in opens "
                                   "automatically), or create a token in Menu > Connections and send it as "
                                   "'Authorization: Bearer <token>'.", {"WWW-Authenticate": www_auth})
    user = await asyncio.to_thread(mcp_tokens.load_user, ident["user_id"])
    if user is None:
        return _rpc_error_response(401, -32001, "Unauthorized: this token's account is not active.",
                                   {"WWW-Authenticate": www_auth})

    allowed, retry_after = await mcp_tokens.rate_limit(rl_key)
    if not allowed:
        return _rpc_error_response(429, -32002, f"Rate limit: at most {mcp_tokens.rate_limit_per_min()} requests a "
                                   "minute per token. Retry shortly.", {"Retry-After": str(retry_after)})

    pv = request.headers.get("MCP-Protocol-Version")
    if pv and pv not in mcp_server.SUPPORTED_PROTOCOL_VERSIONS:
        return _rpc_error_response(400, mcp_server.JSONRPC_INVALID_REQUEST,
                                   f"Unsupported MCP-Protocol-Version: {pv[:20]}")

    body = await request.body()
    if len(body) > MAX_BODY_BYTES:
        return _rpc_error_response(413, mcp_server.JSONRPC_INVALID_REQUEST, "Request too large")
    try:
        msg: Any = json.loads(body or b"")
    except (ValueError, UnicodeDecodeError):
        return _rpc_error_response(400, mcp_server.JSONRPC_PARSE_ERROR, "Parse error")

    def _handle_all():
        handle = lambda m: mcp_server.handle_message(                       # noqa: E731
            m, user, quota_check=mcp_tokens.quota_message, record=lambda u: mcp_tokens.record_call(u.id))
        if isinstance(msg, list):
            if not msg or len(msg) > MAX_BATCH:
                return {"jsonrpc": "2.0", "id": None,
                        "error": {"code": mcp_server.JSONRPC_INVALID_REQUEST, "message": "Invalid Request"}}
            out = [r for r in (handle(m) for m in msg) if r is not None]
            return out or None
        return handle(msg)

    result = await asyncio.to_thread(_handle_all)
    if result is None:                      # notifications / client responses only
        return Response(status_code=202)
    return JSONResponse(result)


@router.get(MCP_PATH)
async def mcp_get():
    return Response(status_code=405, headers={"Allow": "POST"})


@router.delete(MCP_PATH)
async def mcp_delete():
    return Response(status_code=405, headers={"Allow": "POST"})


# ── token management (signed-in users) ─────────────────────────────────────

@account_router.get("")
async def list_tokens(user=Depends(require_user)):
    return await asyncio.to_thread(mcp_tokens.summary_for, user)


@account_router.post("")
async def create_token(request: Request, user=Depends(require_user)):
    try:
        body = await request.json()
    except Exception:                                       # noqa: BLE001
        body = {}
    name = body.get("name") if isinstance(body, dict) else None
    try:
        raw, row = await asyncio.to_thread(mcp_tokens.create_token, user.id, name if isinstance(name, str) else None)
    except mcp_tokens.TokenLimit as exc:
        raise HTTPException(status_code=409, detail=str(exc))
    return {"token": raw, "token_info": row,
            "note": "Copy this token now: it is shown only once. Anyone with it can read your research."}


@account_router.delete("/{token_id}")
async def revoke_token(token_id: int, user=Depends(require_user)):
    ok = await asyncio.to_thread(mcp_tokens.revoke_token, user.id, token_id)
    if not ok:
        raise HTTPException(status_code=404, detail="Token not found")
    return {"revoked": True, "id": token_id}


# ── CORS for /mcp only ─────────────────────────────────────────────────────

_CORS_HEADERS = [
    (b"access-control-allow-origin", b"*"),
    (b"access-control-expose-headers", b"Mcp-Session-Id, MCP-Protocol-Version, WWW-Authenticate, Retry-After"),
]
_PREFLIGHT_HEADERS = _CORS_HEADERS + [
    (b"access-control-allow-methods", b"POST, GET, DELETE, OPTIONS"),
    (b"access-control-allow-headers",
     b"Authorization, Content-Type, Accept, Mcp-Session-Id, MCP-Protocol-Version, Last-Event-ID"),
    (b"access-control-max-age", b"600"),
]
_STRIP = {b"access-control-allow-origin", b"access-control-allow-credentials", b"access-control-expose-headers",
          b"vary"}


_CORS_PATHS = {MCP_PATH, "/oauth/token", "/oauth/register", "/oauth/revoke"}


def _cors_path(path: str) -> bool:
    """/mcp plus the OAuth endpoints a browser client (e.g. the MCP Inspector) calls directly. /oauth/authorize is
    a browser navigation, and /oauth/requests/* use the session JWT under the app's own CORS allowlist."""
    return path in _CORS_PATHS or path.startswith("/.well-known/oauth-") or         path.startswith("/.well-known/openid-configuration")


class McpCorsMiddleware:
    """Pure ASGI: open CORS on /mcp (bearer-token auth, no cookies), untouched everywhere else. Registered last so it
    is the outermost layer and answers /mcp preflights before the app-wide allowlist CORS can reject them."""

    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send):
        if scope.get("type") != "http" or not _cors_path(scope.get("path") or ""):
            return await self.app(scope, receive, send)
        if scope.get("method") == "OPTIONS":
            await send({"type": "http.response.start", "status": 204, "headers": _PREFLIGHT_HEADERS})
            await send({"type": "http.response.body", "body": b""})
            return

        async def _send(message):
            if message.get("type") == "http.response.start":
                headers = [(k, v) for k, v in message.get("headers", []) if k.lower() not in _STRIP]
                message = {**message, "headers": headers + _CORS_HEADERS}
            await send(message)

        return await self.app(scope, receive, _send)
