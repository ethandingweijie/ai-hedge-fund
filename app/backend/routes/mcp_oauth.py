"""
app/backend/routes/mcp_oauth.py
================================
OAuth 2.1 endpoints for the MCP connector (owner, 2026-12-04); see services/mcp_oauth.py for the design.

Public (auth_gate allowlist; each authenticates itself or is a discovery document):
  GET  /.well-known/oauth-protected-resource[/mcp]       RFC 9728
  GET  /.well-known/oauth-authorization-server[/mcp]     RFC 8414
  GET  /.well-known/openid-configuration                 same document (some clients look here first)
  POST /oauth/register                                   RFC 7591 dynamic client registration
  GET  /oauth/authorize                                  validates, then redirects to the app's consent page
  POST /oauth/token                                      authorization_code (PKCE) and refresh_token grants
  POST /oauth/revoke                                     RFC 7009

Signed-in (session JWT):
  GET  /oauth/requests/{id}                              what the consent page shows
  POST /oauth/requests/{id}/decision {approve}           -> {redirect}: the browser goes there
  GET  /account/mcp-connections                          connected apps
  DELETE /account/mcp-connections/{id}                   disconnect

Form bodies are parsed with urllib (python-multipart is not installed; a lock change forces a full prod reinstall).
"""
from __future__ import annotations

import asyncio
import base64
import html
import json
import logging
from pathlib import Path
from typing import Optional
from urllib.parse import parse_qsl, unquote

from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.responses import HTMLResponse, JSONResponse, RedirectResponse, Response

from app.backend.routes.deps import require_user
from app.backend.services import mcp_oauth as oa

logger = logging.getLogger(__name__)

router = APIRouter(tags=["mcp-oauth"])

_NO_STORE = {"Cache-Control": "no-store", "Pragma": "no-cache"}
MAX_FORM_BYTES = 16 * 1024


def request_base(request: Request) -> str:
    """The public origin as the proxy saw it (Railway terminates TLS and forwards the scheme)."""
    proto = (request.headers.get("x-forwarded-proto") or request.url.scheme or "https").split(",")[0].strip()
    host = (request.headers.get("x-forwarded-host") or request.headers.get("host") or request.url.netloc)
    return oa.issuer(f"{proto}://{host.split(',')[0].strip()}")


def _ip(request: Request) -> str:
    fwd = request.headers.get("x-forwarded-for")
    return (fwd.split(",")[0].strip() if fwd else (request.client.host if request.client else "")) or "?"


async def _form(request: Request) -> dict:
    body = await request.body()
    if len(body) > MAX_FORM_BYTES:
        raise oa.OAuthError("invalid_request", "Request too large", 413)
    ctype = (request.headers.get("content-type") or "").lower()
    if "application/json" in ctype:
        try:
            d = json.loads(body or b"{}")
        except ValueError:
            raise oa.OAuthError("invalid_request", "Malformed JSON body")
        return {k: v for k, v in d.items() if isinstance(v, str)} if isinstance(d, dict) else {}
    try:
        pairs = parse_qsl(body.decode("utf-8"), keep_blank_values=False, strict_parsing=False)
    except UnicodeDecodeError:
        raise oa.OAuthError("invalid_request", "Body must be UTF-8 form data")
    out: dict = {}
    for k, v in pairs:
        if k in out:
            raise oa.OAuthError("invalid_request", f"Parameter repeated: {k[:30]}")
        out[k] = v
    return out


def _basic(request: Request) -> tuple[Optional[str], Optional[str]]:
    auth = request.headers.get("authorization") or ""
    if not auth.lower().startswith("basic "):
        return None, None
    try:
        cid, _, secret = base64.b64decode(auth[6:].strip()).decode("utf-8").partition(":")
    except Exception:                                       # noqa: BLE001
        raise oa.OAuthError("invalid_client", "Malformed Basic credentials", 401)
    return unquote(cid) or None, unquote(secret) or None


def _err(e: oa.OAuthError) -> JSONResponse:
    headers = dict(_NO_STORE)
    if e.status == 401:
        headers["WWW-Authenticate"] = 'Basic realm="oauth"'
    return JSONResponse(status_code=e.status, content=e.body(), headers=headers)


# ── discovery ──────────────────────────────────────────────────────────────

@router.get("/.well-known/oauth-protected-resource")
@router.get("/.well-known/oauth-protected-resource/mcp")
async def protected_resource(request: Request):
    return JSONResponse(oa.protected_resource_metadata(request_base(request)),
                        headers={"Cache-Control": "public, max-age=3600"})


@router.get("/.well-known/oauth-authorization-server")
@router.get("/.well-known/oauth-authorization-server/mcp")
@router.get("/.well-known/openid-configuration")
@router.get("/.well-known/openid-configuration/mcp")
async def authorization_server(request: Request):
    return JSONResponse(oa.authorization_server_metadata(request_base(request)),
                        headers={"Cache-Control": "public, max-age=3600"})


# ── brand icons ────────────────────────────────────────────────────────────
# Claude and ChatGPT show a connector's icon from its domain (mcp.equitableresearch.app), so the backend serves the
# Equitable icon set itself (copies of app/frontend/public; owner, 2026-12-04).

_BRAND_DIR = Path(__file__).resolve().parent.parent / "static" / "brand"
_BRAND = {"favicon.ico": "image/x-icon", "favicon.svg": "image/svg+xml", "icon-512x512.png": "image/png",
          "apple-touch-icon.png": "image/png"}


def _brand_icon(name: str) -> Response:
    try:
        data = (_BRAND_DIR / name).read_bytes()
    except OSError:
        return Response(status_code=404)
    return Response(data, media_type=_BRAND[name], headers={"Cache-Control": "public, max-age=86400"})


@router.get("/favicon.ico", include_in_schema=False)
async def favicon_ico():
    return _brand_icon("favicon.ico")


@router.get("/favicon.svg", include_in_schema=False)
async def favicon_svg():
    return _brand_icon("favicon.svg")


@router.get("/icon-512x512.png", include_in_schema=False)
async def icon_png():
    return _brand_icon("icon-512x512.png")


@router.get("/apple-touch-icon.png", include_in_schema=False)
async def apple_icon():
    return _brand_icon("apple-touch-icon.png")


# ── registration ───────────────────────────────────────────────────────────

@router.post("/oauth/register")
async def register(request: Request):
    if not oa.ip_allowed("register", _ip(request)):
        return JSONResponse(status_code=429, content={"error": "slow_down",
                                                      "error_description": "Too many registrations"})
    try:
        body = await request.body()
        if len(body) > MAX_FORM_BYTES:
            raise oa.OAuthError("invalid_client_metadata", "Request too large")
        try:
            meta = json.loads(body or b"{}")
        except ValueError:
            raise oa.OAuthError("invalid_client_metadata", "Body must be JSON")
        out = await asyncio.to_thread(oa.register_client, meta)
    except oa.OAuthError as e:
        return _err(e)
    return JSONResponse(status_code=201, content=out, headers=_NO_STORE)


# ── authorize ──────────────────────────────────────────────────────────────

def _error_page(message: str, status: int = 400) -> HTMLResponse:
    body = ("<!doctype html><meta charset=utf-8><meta name=viewport content='width=device-width'>"
            "<title>Connection failed</title><body style='font-family:system-ui,sans-serif;max-width:36rem;"
            "margin:4rem auto;padding:0 1rem;line-height:1.5'><h1 style='font-size:1.25rem'>This connection "
            f"could not start</h1><p>{html.escape(message)}</p><p>Go back to Claude or ChatGPT and add the "
            "connector again.</p></body>")
    return HTMLResponse(body, status_code=status, headers=_NO_STORE)


@router.get("/oauth/authorize")
async def authorize(request: Request):
    if not oa.ip_allowed("authorize", _ip(request)):
        return _error_page("Too many attempts. Wait a minute and try again.", 429)
    params = dict(request.query_params)
    try:
        consent, back = await asyncio.to_thread(oa.start_authorization, params, request_base(request))
    except oa.OAuthError as e:
        return _error_page(e.description, e.status if e.status != 401 else 400)
    return RedirectResponse(consent or back, status_code=302, headers=_NO_STORE)


@router.get("/oauth/requests/{rid}")
async def describe(rid: str, user=Depends(require_user)):
    try:
        return await asyncio.to_thread(oa.describe_request, rid)
    except oa.OAuthError as e:
        raise HTTPException(status_code=e.status, detail=e.description)


@router.post("/oauth/requests/{rid}/decision")
async def decision(rid: str, request: Request, user=Depends(require_user)):
    try:
        body = await request.json()
    except Exception:                                       # noqa: BLE001
        body = {}
    approve = bool(isinstance(body, dict) and body.get("approve") is True)
    try:
        url = await asyncio.to_thread(oa.decide, rid, user.id, approve, request_base(request))
    except oa.OAuthError as e:
        raise HTTPException(status_code=e.status, detail=e.description)
    return {"redirect": url}


# ── token + revoke ─────────────────────────────────────────────────────────

@router.post("/oauth/token")
async def token(request: Request):
    if not oa.ip_allowed("token", _ip(request)):
        return JSONResponse(status_code=429, content={"error": "slow_down", "error_description": "Too many requests"},
                            headers=_NO_STORE)
    try:
        form = await _form(request)
        b_id, b_secret = _basic(request)
        if b_id:
            if form.get("client_id") and form["client_id"] != b_id:
                raise oa.OAuthError("invalid_client", "client_id mismatch", 401)
            form["client_id"] = b_id
        secret = b_secret or form.get("client_secret")
        out = await asyncio.to_thread(oa.exchange, form, secret, request_base(request))
    except oa.OAuthError as e:
        return _err(e)
    return JSONResponse(out, headers=_NO_STORE)


@router.post("/oauth/revoke")
async def revoke(request: Request):
    try:
        form = await _form(request)
        b_id, b_secret = _basic(request)
        await asyncio.to_thread(oa.revoke_token, form.get("token"), b_id or form.get("client_id"),
                                b_secret or form.get("client_secret"))
    except oa.OAuthError as e:
        return _err(e)
    return JSONResponse({}, headers=_NO_STORE)


# ── connected apps (signed-in) ─────────────────────────────────────────────

@router.get("/account/mcp-connections")
async def connections(user=Depends(require_user)):
    return {"connections": await asyncio.to_thread(oa.list_grants, user.id)}


@router.delete("/account/mcp-connections/{grant_id}")
async def disconnect(grant_id: int, user=Depends(require_user)):
    if not await asyncio.to_thread(oa.revoke_grant, user.id, grant_id):
        raise HTTPException(status_code=404, detail="Connection not found")
    return {"revoked": True, "id": grant_id}
