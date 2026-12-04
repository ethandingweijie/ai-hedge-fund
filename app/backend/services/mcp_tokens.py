"""
app/backend/services/mcp_tokens.py
===================================
Personal access tokens, metering and the per-token rate limit for the MCP connector (P3-11, owner 2026-12-03).

A signed-in user creates a token in Settings ("Connect to Claude / ChatGPT") and pastes it into the assistant's
connector as `Authorization: Bearer <token>`. The token is shown once; only its SHA-256 is stored. Tokens are
long random strings (256 bits), so an unsalted fast hash is the right tool: there is nothing to brute-force, and a
hash lookup keeps verification to one indexed read.

Storage: two NEW tables, created lazily (CREATE TABLE IF NOT EXISTS; no ALTER of any existing table, so no
schema-guard risk):
  mcp_tokens  one row per token: owner, name, sha256, display prefix, created / last used / revoked
  mcp_usage   one row per user per calendar month (UTC): tools/call count

Metering: every tools/call counts. The plan allowance lives in billing.PLANS (`mcp_calls_monthly`: Free 300, paid
unlimited) and is enforced only while BILLING_ENFORCED is on (billing.enforced()); admins are exempt.

Rate limit: a per-token fixed one-minute window (MCP_RATE_LIMIT_PER_MIN, default 60). Redis when REDIS_URL is set
(shared across web replicas), else in-process. Like the other capacity guards it FAILS OPEN to the in-process
bucket on a Redis error -- it is a guardrail, not a security boundary (the token is).
"""
from __future__ import annotations

import hashlib
import hmac
import logging
import os
import re
import secrets
import threading
import time
from datetime import datetime, timezone
from typing import Any, Optional

logger = logging.getLogger(__name__)

TOKEN_PREFIX = "ahfmcp_"
#: characters of the token kept for display ("ahfmcp_AbCd...") -- not enough to guess the rest.
DISPLAY_PREFIX_LEN = len(TOKEN_PREFIX) + 4
MAX_ACTIVE_TOKENS = 10
NAME_MAX = 60
#: last_used_at is written at most once a minute per token (one write per call would be wasteful).
_TOUCH_INTERVAL_S = 60
_TOKEN_RE = re.compile(r"^ahfmcp_[A-Za-z0-9_\-]{32,64}$")


def rate_limit_per_min() -> int:
    try:
        return max(1, int(os.environ.get("MCP_RATE_LIMIT_PER_MIN", "60") or 60))
    except ValueError:
        return 60


def _now() -> datetime:
    return datetime.now(timezone.utc)


def _iso(dt: Optional[datetime] = None) -> str:
    return (dt or _now()).astimezone(timezone.utc).replace(tzinfo=None).isoformat(timespec="seconds")


def _parse(v) -> Optional[datetime]:
    if not v:
        return None
    if isinstance(v, datetime):
        return v if v.tzinfo else v.replace(tzinfo=timezone.utc)
    try:
        d = datetime.fromisoformat(str(v))
    except ValueError:
        return None
    return d if d.tzinfo else d.replace(tzinfo=timezone.utc)


def _get(row, key, idx):
    try:
        return row[key]
    except Exception:                                       # noqa: BLE001
        return row[idx]


def hash_token(raw: str) -> str:
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()


# ── tables ─────────────────────────────────────────────────────────────────

_READY = {"path": None}


def ensure_tables() -> None:
    from src.data import db
    key = "pg" if db.is_postgres() else db.get_db_path()
    if _READY["path"] == key:
        return
    pk = "BIGSERIAL PRIMARY KEY" if db.is_postgres() else "INTEGER PRIMARY KEY AUTOINCREMENT"
    db.ensure_table(f"CREATE TABLE IF NOT EXISTS mcp_tokens (id {pk}, user_id INTEGER NOT NULL, name TEXT NOT NULL, "
                    "token_hash TEXT NOT NULL UNIQUE, prefix TEXT NOT NULL, created_at TEXT NOT NULL, "
                    "last_used_at TEXT, revoked_at TEXT)")
    db.execute("CREATE INDEX IF NOT EXISTS idx_mcp_tokens_user ON mcp_tokens (user_id)")
    db.ensure_table("CREATE TABLE IF NOT EXISTS mcp_usage (user_id INTEGER NOT NULL, period TEXT NOT NULL, "
                    "calls INTEGER NOT NULL DEFAULT 0, updated_at TEXT, PRIMARY KEY (user_id, period))")
    _READY["path"] = key


# ── tokens ─────────────────────────────────────────────────────────────────

class TokenLimit(Exception):
    pass


def _clean_name(name: Optional[str]) -> str:
    s = re.sub(r"[\x00-\x1f\x7f]", "", str(name or "")).strip()
    return (s or "MCP connector")[:NAME_MAX]


def _public(row) -> dict:
    keys = ("id", "name", "prefix", "created_at", "last_used_at", "revoked_at")
    d = {k: _get(row, k, i) for i, k in enumerate(keys)}
    d["id"] = int(d["id"])
    d["active"] = d["revoked_at"] is None
    return d


def create_token(user_id: int, name: Optional[str] = None) -> tuple[str, dict]:
    """Create a token for the user. Returns (raw token -- show once, never stored; public row)."""
    from src.data import db
    ensure_tables()
    active = db.query_one("SELECT COUNT(*) AS n FROM mcp_tokens WHERE user_id = ? AND revoked_at IS NULL", [user_id])
    if int(_get(active, "n", 0) or 0) >= MAX_ACTIVE_TOKENS:
        raise TokenLimit(f"At most {MAX_ACTIVE_TOKENS} active tokens: revoke one first.")
    raw = TOKEN_PREFIX + secrets.token_urlsafe(32)
    prefix = raw[:DISPLAY_PREFIX_LEN]
    created = _iso()
    db.execute("INSERT INTO mcp_tokens (user_id, name, token_hash, prefix, created_at) VALUES (?, ?, ?, ?, ?)",
               [user_id, _clean_name(name), hash_token(raw), prefix, created])
    row = db.query_one("SELECT id, name, prefix, created_at, last_used_at, revoked_at FROM mcp_tokens "
                       "WHERE token_hash = ?", [hash_token(raw)])
    return raw, _public(row)


def list_tokens(user_id: int, include_revoked: bool = False) -> list[dict]:
    from src.data import db
    ensure_tables()
    sql = ("SELECT id, name, prefix, created_at, last_used_at, revoked_at FROM mcp_tokens WHERE user_id = ?"
           + ("" if include_revoked else " AND revoked_at IS NULL") + " ORDER BY created_at DESC, id DESC")
    return [_public(r) for r in (db.query(sql, [user_id]) or [])]


def revoke_token(user_id: int, token_id: int) -> bool:
    """Revoke one of the user's own tokens. False when it is not theirs or already revoked."""
    from src.data import db
    ensure_tables()
    return bool(db.execute("UPDATE mcp_tokens SET revoked_at = ? WHERE id = ? AND user_id = ? AND revoked_at IS NULL",
                           [_iso(), int(token_id), int(user_id)]))


def verify_token(raw: Optional[str]) -> Optional[dict]:
    """{token_id, user_id} for a live token, else None. Never logs the token."""
    if not raw or not _TOKEN_RE.match(raw):
        return None
    from src.data import db
    ensure_tables()
    h = hash_token(raw)
    row = db.query_one("SELECT id, user_id, token_hash, last_used_at FROM mcp_tokens "
                       "WHERE token_hash = ? AND revoked_at IS NULL", [h])
    if not row or not hmac.compare_digest(str(_get(row, "token_hash", 2)), h):
        return None
    token_id, user_id = int(_get(row, "id", 0)), int(_get(row, "user_id", 1))
    last = _parse(_get(row, "last_used_at", 3))
    if last is None or (_now() - last).total_seconds() >= _TOUCH_INTERVAL_S:
        try:
            db.execute("UPDATE mcp_tokens SET last_used_at = ? WHERE id = ?", [_iso(), token_id])
        except Exception as exc:                            # noqa: BLE001
            logger.info("mcp: last_used_at update failed for token %s: %s", token_id, type(exc).__name__)
    return {"token_id": token_id, "user_id": user_id}


def load_user(user_id: int):
    """The token owner's User row, or None when the account is gone or deactivated."""
    from app.backend.database.connection import SessionLocal
    from app.backend.database.models import User
    s = SessionLocal()
    try:
        user = s.query(User).filter(User.id == user_id).first()
        if user is None or user.is_active is False:
            return None
        s.expunge(user)
        return user
    finally:
        s.close()


# ── metering ───────────────────────────────────────────────────────────────

def _period(now: Optional[datetime] = None) -> str:
    return (now or _now()).strftime("%Y-%m")


def calls_this_month(user_id: int, now: Optional[datetime] = None) -> int:
    from src.data import db
    ensure_tables()
    row = db.query_one("SELECT calls FROM mcp_usage WHERE user_id = ? AND period = ?", [user_id, _period(now)])
    return int(_get(row, "calls", 0) or 0) if row else 0


def record_call(user_id: int, now: Optional[datetime] = None) -> None:
    from src.data import db
    ensure_tables()
    db.execute("INSERT INTO mcp_usage (user_id, period, calls, updated_at) VALUES (?, ?, 1, ?) "
               "ON CONFLICT (user_id, period) DO UPDATE SET calls = mcp_usage.calls + 1, updated_at = excluded.updated_at",
               [user_id, _period(now), _iso(now)])


def usage(user) -> dict:
    """This month's calls and the plan allowance (None = unlimited)."""
    from app.backend.services import billing
    plan = billing.plan_for(user)
    limit = billing.mcp_call_limit(plan)
    return {"period": _period(), "calls": calls_this_month(user.id), "limit": limit, "plan": plan,
            "enforced": billing.enforced()}


def quota_message(user) -> Optional[str]:
    """A refusal message when the user is over the monthly allowance and billing is enforced, else None.
    Fails closed under enforcement (a read error refuses), like the run allowance."""
    from app.backend.services import billing
    if not billing.enforced() or str(getattr(user, "role", "") or "").lower() == "admin":
        return None
    try:
        plan = billing.plan_for(user)
        limit = billing.mcp_call_limit(plan)
        if limit is None:
            return None
        used = calls_this_month(user.id)
    except Exception as exc:                                # noqa: BLE001
        logger.warning("mcp: quota check failed for user %s: %s", getattr(user, "id", None), exc)
        return "Usage could not be checked right now. Please try again shortly."
    if used >= limit:
        return (f"Monthly connector limit reached ({limit} calls on the {billing.PLANS[plan]['name']} plan). "
                "It resets at the start of next month (UTC), or upgrade on the Pricing page for unlimited calls.")
    return None


# ── rate limit ─────────────────────────────────────────────────────────────

_BUCKETS: dict = {}       # token id (PAT) or 'o<grant id>' (OAuth) -> (window, n)
_BUCKETS_LOCK = threading.Lock()


def _local_hit(token_id, limit: int, now: Optional[float] = None) -> tuple[bool, int]:
    t = time.time() if now is None else now
    window = int(t // 60)
    with _BUCKETS_LOCK:
        w, n = _BUCKETS.get(token_id, (window, 0))
        if w != window:
            w, n = window, 0
        n += 1
        _BUCKETS[token_id] = (w, n)
        if len(_BUCKETS) > 10_000:                          # drop stale windows
            for k in [k for k, (ww, _) in _BUCKETS.items() if ww != window]:
                _BUCKETS.pop(k, None)
    return n <= limit, int(60 - (t % 60)) + 1


def reset_local_buckets() -> None:
    with _BUCKETS_LOCK:
        _BUCKETS.clear()


async def rate_limit(token_id) -> tuple[bool, int]:
    """(allowed, retry_after_seconds) for one request on this token."""
    limit = rate_limit_per_min()
    if os.environ.get("REDIS_URL"):
        try:
            from app.backend.services.redis_client import get_redis, redis_ready
            if await redis_ready():
                r = await get_redis()
                t = time.time()
                key = f"mcp:rl:{token_id}:{int(t // 60)}"
                n = await r.incr(key)
                if n == 1:
                    await r.expire(key, 120)
                return int(n) <= limit, int(60 - (t % 60)) + 1
        except Exception as exc:                            # noqa: BLE001
            logger.info("mcp: redis rate limit unavailable (%s); in-process bucket", type(exc).__name__)
    return _local_hit(token_id, limit)


def summary_for(user) -> dict[str, Any]:
    """GET /account/mcp-tokens body: the user's tokens and this month's usage."""
    return {"tokens": list_tokens(user.id), "usage": usage(user), "max_active": MAX_ACTIVE_TOKENS,
            "rate_limit_per_min": rate_limit_per_min()}
