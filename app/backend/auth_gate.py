"""
app/backend/auth_gate.py
=========================
Deny-by-default authentication gate.

Why a middleware and not a per-route dependency
-----------------------------------------------
Auth used to be opt-in: `require_user` appeared in 2 of the 20 route modules
(auth.py, chat.py), so /analysis, /research, /screener, /watchlist, /flows,
/hedge-fund, /storage and /api-keys were reachable by anyone who knew the URL.
Opt-in auth fails open — every new route file added later is public until
someone remembers to protect it. This middleware inverts that: everything is
protected unless it appears on the allowlist below.

Accepted credentials
--------------------
1. ``Authorization: Bearer <jwt>`` — a user session token from /auth/google or
   /auth/apple. Resolved to a User and attached to ``request.state.user``.
2. The shared admin secret (``DB_UPLOAD_SECRET``), as the ``X-Admin-Secret``
   header -- for service-to-service callers with no user session. Never
   accepted when the env var is unset, so a missing secret cannot degrade into
   "anything passes". The ``?secret=`` query form is OFF (owner, 2026-11-28,
   trust review: a URL secret lands in access logs, browser history and
   referrers, and it unlocks every customer's runs); ADMIN_QUERY_SECRET=on
   re-enables it temporarily for the browser admin dashboard.

Escape hatch
------------
``AUTH_ENFORCED=false`` disables the gate (logs loudly at startup). Intended as
a rollback lever if a deploy breaks; not for normal operation.
"""

from __future__ import annotations

import hmac
import logging
import os
import re

from fastapi import Request, status
from fastapi.responses import JSONResponse
from starlette.middleware.base import BaseHTTPMiddleware

logger = logging.getLogger(__name__)


def auth_enforced() -> bool:
    return os.environ.get("AUTH_ENFORCED", "true").lower() not in ("0", "false", "no")


# ── Allowlist ─────────────────────────────────────────────────────────────────
# Keep this list short and justify every entry.

PUBLIC_PATHS: frozenset[str] = frozenset({
    "/",                    # health probe — Railway healthcheckPath
    "/ping",
    "/health",
    "/favicon.ico",
    "/favicon.svg",          # brand icons (owner, 2026-12-04): the connector domain shows the Equitable icon
    "/icon-512x512.png",
    "/apple-touch-icon.png",
    "/docs",                # OpenAPI UI
    "/redoc",
    "/openapi.json",
    "/auth/google",         # pre-auth by definition: exchanges an id_token
    "/auth/apple",
    "/billing/plans",       # the pricing page renders before sign-in
    "/billing/webhook",     # Stripe; authenticated by its HMAC signature (stripe_billing.verify), not a JWT
    "/analysis/changelog",  # methodology changelog + corrections log (owner, 2026-12-16): a static file, no user data
    "/analysis/covered",    # covered universe list (owner, 2026-12-03): system-run summaries, read-only, no user data
    "/etf/list",            # ETF look-through launch list (owner, 2026-12-09): a static file, no user data
    "/mcp",                 # MCP connector; authenticated by a personal access token in routes/mcp.py, not a JWT
    "/oauth/authorize",     # MCP OAuth (routes/mcp_oauth.py): validates, then sends the browser to the app's consent page
    "/oauth/token",         # client credentials + PKCE / refresh token in the body, not a JWT
    "/oauth/register",      # RFC 7591 dynamic client registration; IP rate-limited
    "/oauth/revoke",        # RFC 7009; the token itself is the credential
})

# Prefix matches. /admin/* is exempt because each of those routes performs its
# own DB_UPLOAD_SECRET check and fails closed when the env var is unset — see
# admin.py, power_law_migrate.py. /analysis/covered/ is the per-name lookup of the
# list above (GET only in routes/analysis.py; same read-only system summaries).
PUBLIC_PREFIXES: tuple[str, ...] = (
    "/admin/",
    "/analysis/covered/",
    "/.well-known/oauth-",              # MCP OAuth discovery documents (public metadata, no user data)
    "/.well-known/openid-configuration",
)


def _is_public(path: str) -> bool:
    if path in PUBLIC_PATHS:
        return True
    return any(path.startswith(prefix) for prefix in PUBLIC_PREFIXES)


# Signed-out READS (P0-3 free tier, owner 2026-12-03): GET only, exact shapes. A visitor may open a covered
# (system) report and company logos before signing up. A token, when sent and valid, is still
# resolved so the route sees the user; a missing or invalid one passes as signed out. The route narrows what a
# signed-out caller gets: GET /analysis/runs/{id} serves system runs only (web_runs.user_id NULL, see
# analysis._anonymous_read_allowed). Exports, overrides and runs stay behind sign-in.
PUBLIC_READ_PATTERNS: tuple[re.Pattern, ...] = (
    re.compile(r"^/analysis/runs/[A-Za-z0-9_\-]{1,64}$"),   # one stored run (system runs only when signed out)
    # The report header's price chart and company name (market data only, no user data). Without these a
    # signed-out reader sees a report with no price and a bare ticker.
    re.compile(r"^/analysis/stock/[^/]{1,24}$"),
    re.compile(r"^/analysis/company/[^/]{1,24}$"),
    re.compile(r"^/market/logo/[^/]{1,24}$"),                 # a company logo URL
    re.compile(r"^/market/logos$"),
    # Compare stored reports (owner, 2026-12-04): signed out sees system reports only (routes/compare.py).
    re.compile(r"^/reports/compare$"),
    re.compile(r"^/reports/compare/universe$"),
)


def _is_public_read(method: str, path: str) -> bool:
    return method in ("GET", "HEAD") and any(p.match(path) for p in PUBLIC_READ_PATTERNS)


def query_secret_allowed() -> bool:
    """ADMIN_QUERY_SECRET=on accepts ?secret= (default off; header only)."""
    return os.environ.get("ADMIN_QUERY_SECRET", "off").strip().lower() in ("1", "on", "true", "yes")


def presented_admin_secret(request: Request, query_value: str = "") -> str:
    """The admin secret the caller presented: the header, or the query value only when allowed."""
    header = request.headers.get("X-Admin-Secret") or ""
    if header:
        return header
    if query_secret_allowed():
        return query_value or request.query_params.get("secret") or ""
    return ""


def _valid_admin_secret(request: Request) -> bool:
    """True if the caller presented the shared service secret."""
    expected = os.environ.get("DB_UPLOAD_SECRET", "")
    if not expected:
        return False        # unset secret must never authenticate anyone
    presented = presented_admin_secret(request)
    return bool(presented) and hmac.compare_digest(presented, expected)


class AuthGateMiddleware(BaseHTTPMiddleware):
    """Rejects unauthenticated requests to any non-allowlisted path."""

    async def dispatch(self, request: Request, call_next):
        # CORS preflight carries no credentials by design.
        if request.method == "OPTIONS":
            return await call_next(request)

        if not auth_enforced() or _is_public(request.url.path):
            return await call_next(request)

        if _valid_admin_secret(request):
            request.state.user = None
            request.state.is_service_call = True
            return await call_next(request)

        authorization = request.headers.get("Authorization", "")
        public_read = _is_public_read(request.method, request.url.path)
        if not authorization.startswith("Bearer "):
            if public_read:
                return await self._as_signed_out(request, call_next)
            return JSONResponse(
                status_code=status.HTTP_401_UNAUTHORIZED,
                content={"detail": "Missing or invalid Authorization header"},
            )

        token = authorization.removeprefix("Bearer ").strip()

        # Own DB session: middleware runs outside the request's dependency
        # graph, so Depends(get_db) is not available here.
        from app.backend.database.connection import SessionLocal
        from app.backend.services.auth_service import get_user_from_token

        db = SessionLocal()
        try:
            user = get_user_from_token(token, db)
            if user is None and public_read:
                return await self._as_signed_out(request, call_next)
            if user is None:
                return JSONResponse(
                    status_code=status.HTTP_401_UNAUTHORIZED,
                    content={"detail": "Invalid or expired token"},
                )
            # Routes that need the caller can read request.state.user instead of
            # decoding the token a second time.
            request.state.user = user
            request.state.user_id = user.id
            request.state.is_service_call = False
        finally:
            db.close()

        return await call_next(request)

    @staticmethod
    async def _as_signed_out(request: Request, call_next):
        request.state.user = None
        request.state.user_id = None
        request.state.is_service_call = False
        request.state.signed_out = True
        return await call_next(request)


def verify_startup_config() -> None:
    """Fail fast on an unsafe production configuration.

    A default JWT signing key means anyone can mint a token for any user id, so
    the process refuses to start rather than serving forged sessions.
    """
    from app.backend.services.auth_service import SECRET_KEY

    if not auth_enforced():
        logger.warning(
            "AUTH_ENFORCED=false — every API route is reachable without "
            "credentials. Do not run this way in production."
        )
        return

    if SECRET_KEY == "change-me-in-production-use-a-long-random-string" or len(SECRET_KEY) < 32:
        raise RuntimeError(
            "JWT_SECRET_KEY is unset, default, or shorter than 32 characters. "
            "Session tokens signed with a guessable key can be forged for any "
            "user. Set JWT_SECRET_KEY to a long random string "
            '(python -c "import secrets; print(secrets.token_urlsafe(48))"), '
            "or set AUTH_ENFORCED=false for local development only."
        )

    if not os.environ.get("DB_UPLOAD_SECRET"):
        logger.warning(
            "DB_UPLOAD_SECRET is unset — /admin/* routes and service-to-service "
            "calls will be rejected."
        )
