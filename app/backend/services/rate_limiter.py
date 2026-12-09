"""
app/backend/services/rate_limiter.py
=====================================
Per-user rate limits for pipeline-starting endpoints (Phase 3c) and the
per-feature daily caps on LLM-backed screen scoring (go-to-market item 2).

Two dimensions per scope, both enforced atomically in Redis via Lua:

* daily      — pipeline starts per UTC day (INCR counter that expires at
               day end).
* concurrent — slots in a sorted set of tokens scored by start time.
               Entries older than the scope's window are pruned on every
               check. Scopes that release (analysis, owner 2026-12-09) hand
               the caller a SlotLease: the slot is freed the moment the run
               ends -- success, failure, cancel or queue expiry -- and the
               window is only a SAFETY TTL for a run that crashed without
               releasing. Other scopes keep the rolling window (starts per
               window).

Release is exactly-once across processes: `bind_run(run_id, lease)` parks the
lease under `ratelimit:lease:<run_id>` (Redis, GETDEL on release) or, when the
slot was taken by the in-process fallback, in this process's dict (pop on
release). Every terminal path calls `release_run(run_id)`; only the first one
finds the lease, the rest are no-ops.

DEGRADES, DOES NOT FAIL OPEN (security review 2026-12-09, B6): no Redis,
Redis unreachable, or a Redis error mid-check → the same limits are
enforced by an in-process limiter (same keys, same semantics) instead of
allowing everything. The fallback is per process: with N web processes a
user can get up to N× the limit, and counters restart when the process
does — a bounded leak, not an open door. It never fails CLOSED: refusing
all traffic because Redis is down would take the site down with it. The
degraded state is logged once per interval and reported by `status()`
(surfaced in /admin/diag as "rate_limiter").

Exemptions: service callers (no user identity — schedulers, the
X-Admin-Secret path) and users with role='admin' (operators must stay
able to debug a saturated system).
"""
from __future__ import annotations

import json
import logging
import os
import threading
import time
import uuid
from dataclasses import asdict, dataclass
from datetime import datetime, timezone
from typing import Optional

from fastapi import HTTPException

logger = logging.getLogger(__name__)

_KEY_PREFIX = "ratelimit"

# R2 failure surfacing — a dead Redis must leave a trace. Warn throttled to
# once per window (per request would spam while down).
_FAIL_OPEN_WARNED_AT = 0.0
_FAIL_OPEN_WARN_INTERVAL_S = 300.0

# Degraded-mode bookkeeping for status() / /admin/diag.
_DEGRADED = {
    "active": False,          # last check ran on the in-process limiter
    "since": None,            # ISO time the current degraded stretch began
    "last_at": None,          # ISO time of the most recent fallback check
    "reason": None,           # "redis_unavailable" | "redis_error: <Type>"
    "fallback_checks": 0,     # fallback checks since process start
}

# ---------------------------------------------------------------------------
# Per-feature daily caps (go-to-market item 2: metering). LLM-backed screen
# scoring open to every plan; each call spends model money, so each account
# gets a daily cap per feature. Env override: <ENV>=<int>; "-1"/"off" = no cap,
# "0" = feature off for members. Admins and service callers are exempt.
# ---------------------------------------------------------------------------
FEATURE_LIMITS: dict[str, dict] = {
    # POST /research/ideas/complacency/score/{ticker} — background job, quant
    # + qualitative LLM pass (~minutes).
    "complacency_score": {
        "env": "COMPLACENCY_SCORE_DAILY_LIMIT", "daily": 10,
        "concurrent": 2, "slot_ttl_seconds": 2100,
    },
    # POST /research/ideas/hundred-q/{ticker}/rescore — synchronous; with
    # force_qual it re-asks every qualitative question (~33 LLM calls).
    "hundred_q_rescore": {
        "env": "HUNDRED_Q_RESCORE_DAILY_LIMIT", "daily": 10,
        "concurrent": 2, "slot_ttl_seconds": 600,
    },
}


def feature_daily_limit(feature: str) -> Optional[int]:
    """The feature's per-user daily cap: env override, else the default. None = no cap."""
    spec = FEATURE_LIMITS[feature]
    raw = os.environ.get(spec["env"], "").strip().lower()
    if not raw:
        return spec["daily"]
    if raw in ("off", "none", "unlimited", "-1"):
        return None
    try:
        n = int(raw)
    except ValueError:
        logger.warning("rate_limiter: %s=%r is not an integer — using default %s",
                       spec["env"], raw, spec["daily"])
        return spec["daily"]
    return None if n < 0 else n


async def check_feature(user, feature: str) -> None:
    """Enforce a metered feature's per-user caps (raises HTTPException 429)."""
    spec = FEATURE_LIMITS[feature]
    await check_limits(
        user=user, scope=feature,
        daily_limit=feature_daily_limit(feature),
        concurrent_limit=spec["concurrent"],
        slot_ttl_seconds=spec["slot_ttl_seconds"],
    )


# Lua: prune expired slots, then acquire one if below the limit.
# KEYS[1]=sorted-set key; ARGV: prune_cutoff, limit, now_score, token, key_ttl
_SLOT_ACQUIRE_LUA = """
redis.call('ZREMRANGEBYSCORE', KEYS[1], '-inf', ARGV[1])
if redis.call('ZCARD', KEYS[1]) < tonumber(ARGV[2]) then
  redis.call('ZADD', KEYS[1], ARGV[3], ARGV[4])
  redis.call('EXPIRE', KEYS[1], tonumber(ARGV[5]))
  return 1
end
return 0
"""

# Lua: atomic first-use-of-day increment with expiry.
# KEYS[1]=counter key; ARGV[1]=ttl seconds (until UTC midnight)
_DAILY_INCR_LUA = """
local n = redis.call('INCR', KEYS[1])
if n == 1 then
  redis.call('EXPIRE', KEYS[1], tonumber(ARGV[1]))
end
return n
"""


class _LocalLimiter:
    """In-process stand-in for the two Lua scripts (Redis-down fallback).

    Same key layout and semantics: daily counters keyed by UTC day, slot
    windows pruned by score. Guarded by a lock (route handlers are async,
    but check_limits may also be reached from threads). Memory is bounded:
    counters for other days are dropped on the first check of a new day and
    emptied slot windows are deleted.
    """

    def __init__(self):
        self._lock = threading.Lock()
        self._counters: dict[str, int] = {}
        self._counter_day: Optional[str] = None
        self._slots: dict[str, dict[str, float]] = {}

    def incr_daily(self, key: str, day: str) -> int:
        with self._lock:
            if self._counter_day != day:
                self._counters = {k: v for k, v in self._counters.items()
                                  if k.endswith(":" + day)}
                self._counter_day = day
            n = self._counters.get(key, 0) + 1
            self._counters[key] = n
            return n

    def acquire_slot(self, key: str, prune_cutoff: float, limit: int,
                     now: float, token: str) -> int:
        with self._lock:
            members = self._slots.get(key, {})
            members = {m: s for m, s in members.items() if s > prune_cutoff}
            if len(members) < limit:
                members[token] = now
                self._slots[key] = members
                return 1
            self._slots[key] = members
            return 0

    def release_slot(self, key: str, token: str) -> bool:
        with self._lock:
            members = self._slots.get(key)
            if not members or token not in members:
                return False
            members.pop(token, None)
            if not members:
                self._slots.pop(key, None)
            return True

    def reset(self) -> None:
        with self._lock:
            self._counters.clear()
            self._counter_day = None
            self._slots.clear()
            _LOCAL_LEASES.clear()


_LOCAL = _LocalLimiter()


# ---------------------------------------------------------------------------
# Slot leases (owner, 2026-12-09): release the concurrency slot when the run ends.
# ---------------------------------------------------------------------------
_LEASE_PREFIX = f"{_KEY_PREFIX}:lease:"


@dataclass
class SlotLease:
    """One held concurrency slot: enough to free it from any process."""
    scope: str
    user_id: int
    token: str
    backend: str            # "redis" | "local" (the B6 in-process fallback took it)
    ttl_s: int              # the safety TTL the slot was taken with

    @property
    def key(self) -> str:
        return f"{_KEY_PREFIX}:{self.scope}:active:{self.user_id}"

    def to_json(self) -> str:
        return json.dumps(asdict(self))

    @classmethod
    def from_json(cls, raw) -> Optional["SlotLease"]:
        try:
            d = json.loads(raw if isinstance(raw, str) else raw.decode())
            return cls(**d)
        except Exception:                                   # noqa: BLE001
            return None


#: run_id -> lease for slots taken by the in-process fallback (only this process can free them)
_LOCAL_LEASES: dict[str, SlotLease] = {}
_LEASES_LOCK = threading.Lock()


async def release(lease: Optional[SlotLease]) -> bool:
    """Free the slot now. True = a slot was removed (False: already freed, expired, or Redis unreachable -- the
    safety TTL then frees it). Never raises."""
    if lease is None:
        return False
    if lease.backend == "local":
        return _LOCAL.release_slot(lease.key, lease.token)
    try:
        r = await _redis_or_none()
        if r is None:
            logger.warning("rate_limiter: Redis down -- %s slot for user %s frees by its safety TTL",
                           lease.scope, lease.user_id)
            return False
        return bool(int(await r.zrem(lease.key, lease.token) or 0))
    except Exception as exc:                                # noqa: BLE001
        logger.warning("rate_limiter: slot release failed (%s) -- frees by its safety TTL", exc)
        return False


async def bind_run(run_id: str, lease: Optional[SlotLease]) -> None:
    """Park the lease under the run id so whichever process ends the run can free it (release_run)."""
    if lease is None or not run_id:
        return
    if lease.backend == "redis":
        try:
            r = await _redis_or_none()
            if r is not None:
                await r.set(_LEASE_PREFIX + run_id, lease.to_json(), ex=int(lease.ttl_s) + 300)
                return
        except Exception as exc:                            # noqa: BLE001
            logger.warning("rate_limiter: could not park the lease for run %s (%s) -- kept in process", run_id, exc)
    with _LEASES_LOCK:
        _LOCAL_LEASES[run_id] = lease


async def release_run(run_id: Optional[str]) -> bool:
    """Free the slot bound to this run, exactly once: the first caller takes the lease (pop / GETDEL), later
    callers find nothing. True = this call freed it."""
    if not run_id:
        return False
    with _LEASES_LOCK:
        lease = _LOCAL_LEASES.pop(run_id, None)
    if lease is None:
        try:
            r = await _redis_or_none()
            if r is not None:
                raw = await r.getdel(_LEASE_PREFIX + run_id)
                lease = SlotLease.from_json(raw) if raw else None
        except Exception as exc:                            # noqa: BLE001
            logger.warning("rate_limiter: lease lookup for run %s failed (%s)", run_id, exc)
            return False
    return await release(lease)


class _LocalBackend:
    """Adapter so check_limits drives the local limiter through the same
    eval(script, numkeys, *args) calls it makes against Redis."""

    async def eval(self, script, numkeys, *args):
        key = args[0]
        if script is _SLOT_ACQUIRE_LUA:
            prune_cutoff, limit, now, token, _ttl = args[1:]
            return _LOCAL.acquire_slot(key, float(prune_cutoff), int(limit),
                                       float(now), token)
        return _LOCAL.incr_daily(key, key.rsplit(":", 1)[1])


_LOCAL_BACKEND = _LocalBackend()


def _seconds_until_utc_midnight() -> int:
    now = datetime.now(timezone.utc)
    return 86400 - (now.hour * 3600 + now.minute * 60 + now.second) + 60


async def _redis_or_none():
    """Connected Redis client, or None when unavailable (→ local fallback)."""
    from app.backend.services.redis_client import get_redis, redis_ready
    if not await redis_ready():
        return None
    return await get_redis()


def _mark_degraded(reason: str) -> None:
    global _FAIL_OPEN_WARNED_AT
    now_iso = datetime.now(timezone.utc).isoformat(timespec="seconds")
    if not _DEGRADED["active"]:
        _DEGRADED["since"] = now_iso
    _DEGRADED.update(active=True, last_at=now_iso, reason=reason)
    _DEGRADED["fallback_checks"] += 1
    _now = time.monotonic()
    if _now - _FAIL_OPEN_WARNED_AT >= _FAIL_OPEN_WARN_INTERVAL_S:
        _FAIL_OPEN_WARNED_AT = _now
        logger.warning(
            "rate_limiter: Redis %s — limits enforced by the in-process "
            "fallback (per process, counters reset on restart)", reason)


def _mark_healthy() -> None:
    if _DEGRADED["active"]:
        logger.info("rate_limiter: Redis back — limits enforced in Redis again")
        _DEGRADED.update(active=False, since=None, reason=None)


def status() -> dict:
    """Limiter health for /admin/diag: degraded = enforcing in-process only."""
    return {
        "mode": "in_process_fallback" if _DEGRADED["active"] else "redis",
        "degraded": bool(_DEGRADED["active"]),
        "degraded_since": _DEGRADED["since"],
        "last_fallback_at": _DEGRADED["last_at"],
        "reason": _DEGRADED["reason"],
        "fallback_checks": _DEGRADED["fallback_checks"],
        "feature_daily_limits": {f: feature_daily_limit(f) for f in FEATURE_LIMITS},
    }


async def _enforce(r, *, user_id, scope: str, daily_limit: Optional[int],
                   concurrent_limit: Optional[int], slot_ttl_seconds: int,
                   retry_after_s: Optional[int] = None) -> Optional[str]:
    """Returns the slot token when a concurrency slot was taken."""
    # Daily cap first: INCR is atomic; a rejected request leaves one
    # extra count, which is harmless (the user is at their cap anyway
    # and the counter resets at UTC midnight).
    if daily_limit is not None:
        day = datetime.now(timezone.utc).strftime("%Y%m%d")
        daily_key = f"{_KEY_PREFIX}:{scope}:daily:{user_id}:{day}"
        used = await r.eval(
            _DAILY_INCR_LUA, 1, daily_key,
            str(_seconds_until_utc_midnight()),
        )
        if int(used) > daily_limit:
            raise HTTPException(
                status_code=429,
                detail=(f"Daily {scope} limit reached ({daily_limit}/day). "
                        f"Resets at UTC midnight."),
                headers={"Retry-After": str(_seconds_until_utc_midnight())},
            )

    # Concurrency cap: acquire a slot in the rolling window.
    if concurrent_limit is not None:
        active_key = f"{_KEY_PREFIX}:{scope}:active:{user_id}"
        now = time.time()
        token = uuid.uuid4().hex
        acquired = await r.eval(
            _SLOT_ACQUIRE_LUA, 1, active_key,
            str(now - slot_ttl_seconds),   # prune cutoff
            str(concurrent_limit),
            str(now),
            token,
            str(slot_ttl_seconds + 60),    # whole-key TTL backstop
        )
        if not int(acquired):
            raise HTTPException(
                status_code=429,
                detail=(f"Too many concurrent {scope} runs "
                        f"(limit {concurrent_limit}). "
                        f"Wait for one to finish and retry."),
                headers={"Retry-After": str(retry_after_s or slot_ttl_seconds)},
            )
        return token
    return None


async def check_limits(
    *,
    user,                      # User ORM row or None (service call)
    scope: str,                # "analysis" | "research" | "hedge_fund" | a FEATURE_LIMITS key
    daily_limit: Optional[int],
    concurrent_limit: Optional[int],
    slot_ttl_seconds: int,
    retry_after_s: Optional[int] = None,
) -> Optional[SlotLease]:
    """Raise HTTPException(429) when the user is over the scope's limits.

    Returns the SlotLease when a concurrency slot was taken (None otherwise). A caller that releases on completion
    binds it to its run (bind_run) and frees it with release_run / release; one that ignores it keeps the old
    rolling-window behaviour (the slot ages out after slot_ttl_seconds).

    Always allows when: user is None (service/scheduler call), the user is
    an admin, or both limits are None. When Redis is unavailable or errors,
    the same limits are enforced in-process (see module docstring).
    """
    if user is None or (daily_limit is None and concurrent_limit is None):
        return None
    if getattr(user, "role", "member") == "admin":
        return None

    kw = dict(user_id=user.id, scope=scope, daily_limit=daily_limit,
              concurrent_limit=concurrent_limit,
              slot_ttl_seconds=slot_ttl_seconds, retry_after_s=retry_after_s)

    def _lease(token, backend):
        return SlotLease(scope, user.id, token, backend, int(slot_ttl_seconds)) if token else None
    try:
        r = await _redis_or_none()
    except Exception as exc:                                  # noqa: BLE001
        r, reason = None, f"error: {type(exc).__name__}"
    else:
        reason = "unavailable"

    if r is not None:
        try:
            token = await _enforce(r, **kw)
            _mark_healthy()
            return _lease(token, "redis")
        except HTTPException:
            raise
        except Exception as exc:                              # noqa: BLE001
            reason = f"error: {type(exc).__name__}"
            logger.debug("rate_limiter: Redis check failed", exc_info=True)

    _mark_degraded(reason)
    try:
        return _lease(await _enforce(_LOCAL_BACKEND, **kw), "local")
    except HTTPException:
        raise
    except Exception:
        # The in-process limiter is plain dict arithmetic; if even it breaks,
        # allow rather than take the endpoint down (never fail closed).
        logger.exception("rate_limiter: in-process fallback failed — allowing request")
        return None
