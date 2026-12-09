"""Global admission control for analyses (owner, 2026-11-28, item 3).

Every worker -- however many replicas run -- shares ONE cap on analyses running at once (ANALYSIS_MAX_CONCURRENT,
default 25: Qwen's 2.5M TPM / ~40k TPM per run, with headroom). A run takes a slot on a lease in Redis before its
pipeline starts and gives it back when it ends; a lease that outlives a dead worker expires on its own. When the cap is
reached a run WAITS -- first come, first served -- and its user sees "Queued: N analyses ahead (about M min)" instead of
an error. Per-user fairness is enforced earlier, at the route: each plan has its own concurrent-run cap
(billing.CONCURRENT_BY_PLAN), so one account can never fill the queue.

No Redis -> no admission control (the run proceeds, as before). Kill switch: ANALYSIS_ADMISSION=off.

Batch priority (readiness item 5, 2026-12-09). A run started by the system at batch priority (covered-universe builds,
the pre-launch sweep, scheduled jobs: the worker's PRIORITY contextvar is "batch") waits BEHIND every customer's run in
the line, whatever their arrival order -- a 600-name sweep can never put customers at the back of a queue.
  ANALYSIS_BATCH_PRIORITY      on (default) | off -- off = one first-come line, as before
  ANALYSIS_BATCH_RESERVE       slots of the cap that batch runs may never take (default 0 = none)
  ANALYSIS_BATCH_MAX_CONCURRENT  most batch runs holding a slot at once (default 0 = no separate cap)
"""
from __future__ import annotations

import asyncio
import logging
import math
import os
import time
from typing import Awaitable, Callable, Optional

logger = logging.getLogger(__name__)

ACTIVE_KEY = "admission:active"
WAITING_KEY = "admission:waiting"
#: the batch runs among ACTIVE_KEY (same leases), for ANALYSIS_BATCH_MAX_CONCURRENT
ACTIVE_BATCH_KEY = "admission:active:batch"
#: a batch waiter's score is its arrival time plus this, so it ranks behind every customer's run (still FIFO among
#: batch runs). ~317 years: no real arrival time can close the gap.
BATCH_SCORE_OFFSET = 1e10
#: a slot outlives its run by at most this (the job timeout is 60 min)
LEASE_S = 65 * 60
#: average analysis wall time, for the queue ETA shown to users
AVG_RUN_MIN = 7.5

# KEYS: active zset, waiting zset, active-batch zset.
# ARGV: now, run_id, cap, lease_s, wait_score, is_batch (0/1), batch_cap (0 = none), batch_reserve.
# Returns -1 when the slot is granted, else the number of runs ahead in the queue.
_TAKE = """
local now = tonumber(ARGV[1]); local cap = tonumber(ARGV[3])
local is_batch = tonumber(ARGV[6]) == 1
local bcap = tonumber(ARGV[7]); local reserve = tonumber(ARGV[8])
redis.call('ZREMRANGEBYSCORE', KEYS[1], '-inf', now)
redis.call('ZREMRANGEBYSCORE', KEYS[3], '-inf', now)
redis.call('ZADD', KEYS[2], 'NX', tonumber(ARGV[5]), ARGV[2])
local active = redis.call('ZCARD', KEYS[1])
local rank = redis.call('ZRANK', KEYS[2], ARGV[2])
local free = cap - active
local ok = active < cap and rank < free
if ok and is_batch then
  if rank >= (cap - reserve - active) then ok = false end
  if bcap > 0 and redis.call('ZCARD', KEYS[3]) >= bcap then ok = false end
end
if ok then
  redis.call('ZADD', KEYS[1], now + tonumber(ARGV[4]), ARGV[2])
  redis.call('EXPIRE', KEYS[1], tonumber(ARGV[4]))
  if is_batch then
    redis.call('ZADD', KEYS[3], now + tonumber(ARGV[4]), ARGV[2])
    redis.call('EXPIRE', KEYS[3], tonumber(ARGV[4]))
  end
  redis.call('ZREM', KEYS[2], ARGV[2])
  return -1
end
redis.call('EXPIRE', KEYS[2], 7200)
-- at least 1: a batch run held back by the reserve / batch cap can rank inside the free slots (-1 = granted)
return math.max(1, rank - math.max(0, free) + 1)
"""


def cap() -> int:
    try:
        return max(1, int(os.environ.get("ANALYSIS_MAX_CONCURRENT", "25")))
    except (TypeError, ValueError):
        return 25


def enabled() -> bool:
    return os.environ.get("ANALYSIS_ADMISSION", "on").strip().lower() not in ("0", "off", "false", "no")


def batch_priority_enabled() -> bool:
    return os.environ.get("ANALYSIS_BATCH_PRIORITY", "on").strip().lower() not in ("0", "off", "false", "no")


def _int_env(name: str, default: int) -> int:
    try:
        return max(0, int(os.environ.get(name, str(default)) or default))
    except (TypeError, ValueError):
        return default


def batch_reserve() -> int:
    """ANALYSIS_BATCH_RESERVE: slots of the cap only customers' runs may take (default 0)."""
    return min(_int_env("ANALYSIS_BATCH_RESERVE", 0), max(0, cap() - 1))


def batch_max_concurrent() -> int:
    """ANALYSIS_BATCH_MAX_CONCURRENT: most batch runs holding a slot at once; 0 (default) = no separate cap."""
    return _int_env("ANALYSIS_BATCH_MAX_CONCURRENT", 0)


def eta_minutes(ahead: int, slots: Optional[int] = None) -> int:
    """Rough wait: every `slots` runs ahead take one average run time to clear."""
    return max(1, math.ceil((ahead / float(slots or cap())) * AVG_RUN_MIN) if ahead > 0 else 1)


async def _redis():
    try:
        from app.backend.services.redis_client import get_redis, redis_ready
        if not await redis_ready():
            return None
        return await get_redis()
    except Exception:                                       # noqa: BLE001
        return None


async def acquire(run_id: str, on_wait: Optional[Callable[[int, int], Awaitable[None]]] = None,
                  poll_s: float = 3.0, max_wait_s: float = 30 * 60, redis_client=None,
                  priority: str = "interactive") -> bool:
    """Take a run slot, waiting in line when the cap is reached. True = holding a slot (release it); False = admission
    is off or unavailable, or the wait timed out -- the run proceeds without one. priority "batch" = a system run:
    it lines up behind every customer's run (ANALYSIS_BATCH_PRIORITY) and honours the batch reserve / cap."""
    if not enabled():
        return False
    r = redis_client or await _redis()
    if r is None:
        return False
    is_batch = str(priority or "").lower() == "batch"
    arrived = time.time()
    score = arrived + (BATCH_SCORE_OFFSET if is_batch and batch_priority_enabled() else 0.0)
    start, last_ahead = time.monotonic(), None
    try:
        while True:
            ahead = int(await r.eval(_TAKE, 3, ACTIVE_KEY, WAITING_KEY, ACTIVE_BATCH_KEY, time.time(), run_id, cap(),
                                     LEASE_S, score, 1 if is_batch else 0, batch_max_concurrent(), batch_reserve()))
            if ahead < 0:
                return True
            if on_wait and ahead != last_ahead:
                try:
                    await on_wait(ahead, eta_minutes(ahead))
                except Exception:                           # noqa: BLE001
                    pass
                last_ahead = ahead
            if time.monotonic() - start > max_wait_s:
                logger.warning("admission: %s waited %.0f s -- proceeding without a slot", run_id, max_wait_s)
                await r.zrem(WAITING_KEY, run_id)
                return False
            await asyncio.sleep(poll_s)
    except Exception as exc:                                # noqa: BLE001
        logger.warning("admission: Redis error (%s) -- run proceeds without a slot", exc)
        return False


async def release(run_id: str, redis_client=None) -> None:
    r = redis_client or await _redis()
    if r is None:
        return
    try:
        await r.zrem(ACTIVE_KEY, run_id)
        await r.zrem(ACTIVE_BATCH_KEY, run_id)
        await r.zrem(WAITING_KEY, run_id)
    except Exception as exc:                                # noqa: BLE001
        logger.warning("admission: release failed for %s: %s", run_id, exc)


async def snapshot(redis_client=None) -> dict:
    """For /admin/diag: the cap, runs holding a slot, runs waiting -- split customer / batch -- and how long the
    customer at the head of the line has waited."""
    r = redis_client or await _redis()
    if r is None:
        return {"enabled": enabled(), "redis": False, "cap": cap()}
    try:
        now = time.time()
        await r.zremrangebyscore(ACTIVE_KEY, "-inf", now)
        await r.zremrangebyscore(ACTIVE_BATCH_KEY, "-inf", now)
        waiting = await r.zcard(WAITING_KEY)
        waiting_batch = await r.zcount(WAITING_KEY, BATCH_SCORE_OFFSET, "+inf")
        head = await r.zrangebyscore(WAITING_KEY, "-inf", f"({BATCH_SCORE_OFFSET}", start=0, num=1, withscores=True)
        head_wait_s = round(max(0.0, now - float(head[0][1])), 1) if head else 0.0
        return {"enabled": enabled(), "redis": True, "cap": cap(), "active": await r.zcard(ACTIVE_KEY),
                "active_batch": await r.zcard(ACTIVE_BATCH_KEY), "waiting": waiting,
                "waiting_interactive": waiting - waiting_batch, "waiting_batch": waiting_batch,
                "head_wait_s": head_wait_s, "batch_priority": batch_priority_enabled(),
                "batch_reserve": batch_reserve(), "batch_max_concurrent": batch_max_concurrent()}
    except Exception as exc:                                # noqa: BLE001
        return {"enabled": enabled(), "redis": False, "cap": cap(), "error": str(exc)[:200]}
