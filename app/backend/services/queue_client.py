"""
app/backend/services/queue_client.py
=====================================
Web-process helpers for queue mode (Phase 2d).

When Redis is reachable, /analysis/run hands execution to the arq worker
(app/backend/worker.py) and streams progress back over progress_bus.
When Redis is absent every helper here reports "unavailable" and the
route falls back to the in-process execution path — so production keeps
working identically until the Redis addon exists.

Redis keys:
- analysis_dedup:{ticker}   STRING run_id, SETNX, TTL 65 min
  Distributed replacement for the in-memory _in_flight dict: the value is
  the runner's run_id so waiters can subscribe to the same bus channel.
  (Per-ticker since M2 Track E — the investor committee and its agent-list
  dimension are decommissioned.)

Customers first in the arq queue (readiness item 5, 2026-12-09). arq takes
due jobs lowest score first, and a job's score is its enqueue time -- so a
sweep's or a covered build's jobs that fell due earlier ran before a
customer who arrived later. A customer's job (analysis / research /
hedge-fund) is now scored QUEUE_INTERACTIVE_BOOST_S (default 6 h) in the
past, which puts it ahead of every system job enqueued in that window and
keeps first-come order among customers. ANALYSIS_QUEUE_PRIORITY=off restores
plain enqueue-time order. System jobs ("batch:", "sched:", "cron:" ids) are
never boosted.
"""
from __future__ import annotations

import logging
import os
import time
from datetime import datetime, timezone
from typing import Optional

from app.backend.services.redis_client import get_redis, redis_ready

logger = logging.getLogger(__name__)

DEDUP_PREFIX = "analysis_dedup:"
# The dedup slot must outlive the longest job the worker may run
# (WorkerSettings.job_timeout = 3600s) — a 35-60 min run that lost its slot
# mid-flight allowed a duplicate pipeline for the same ticker to be
# enqueued (previously 1800 < 3600). The worker releases the slot in a
# finally-block on completion/failure; the TTL only has to cover runs that
# die hard (worker kill/crash) and never get the chance.
DEDUP_TTL = 3900  # 65 min — worker job_timeout (60 min) + 5 min slack
ENQUEUE_EXPIRES = 1800  # 30 min — unclaimed jobs expire out of the queue
#: arq job-id prefixes of system work (worker._on_job_start runs them at batch priority on the LLM limiter)
SYSTEM_JOB_PREFIXES = ("batch:", "sched:", "cron:")
ARQ_JOB_KEY_PREFIX = "arq:job:"


def interactive_priority_enabled() -> bool:
    return os.environ.get("ANALYSIS_QUEUE_PRIORITY", "on").strip().lower() not in ("0", "off", "false", "no")


def interactive_boost_s() -> float:
    try:
        return max(0.0, float(os.environ.get("QUEUE_INTERACTIVE_BOOST_S", "21600") or 21600))
    except (TypeError, ValueError):
        return 21600.0


def _interactive_score_kwargs(job_id: str) -> dict:
    """arq enqueue kwargs that put a customer's job ahead of system jobs (see the module doc). {} = plain order."""
    if not interactive_priority_enabled() or job_id.startswith(SYSTEM_JOB_PREFIXES):
        return {}
    boost = interactive_boost_s()
    if boost <= 0:
        return {}
    return {"_defer_until": datetime.fromtimestamp(time.time() - boost, tz=timezone.utc)}


def build_dedup_key(ticker: str) -> str:
    """Canonical dedup slot key for one analysis run.

    MUST stay identical between the web claim site (routes/analysis.py) and
    the worker release (worker.run_analysis_pipeline_task). Per-ticker since
    the investor committee was decommissioned (M2 Track E).
    """
    return ticker

_arq_pool = None


async def queue_mode_enabled() -> bool:
    """True when Redis answers — queue mode is safe to use."""
    return await redis_ready()


async def claim_run(dedup_key: str, run_id: str) -> bool:
    """SETNX the dedup slot. True → this caller is the runner."""
    r = await get_redis()
    ok = await r.set(DEDUP_PREFIX + dedup_key, run_id, nx=True, ex=DEDUP_TTL)
    return bool(ok)


async def get_runner_run_id(dedup_key: str) -> Optional[str]:
    """The run_id currently holding the dedup slot, or None."""
    r = await get_redis()
    return await r.get(DEDUP_PREFIX + dedup_key)


async def release_run(dedup_key: str) -> None:
    """Drop the dedup slot (used when enqueue fails after claiming)."""
    try:
        r = await get_redis()
        await r.delete(DEDUP_PREFIX + dedup_key)
    except Exception as exc:
        logger.warning("queue_client: dedup release failed: %s", exc)


async def get_arq_pool():
    """Shared arq Redis pool for enqueueing (lazy-created)."""
    global _arq_pool
    if _arq_pool is None:
        from arq import create_pool

        from app.backend.worker import build_redis_settings

        _arq_pool = await create_pool(build_redis_settings())
    return _arq_pool


async def enqueue_analysis(
    ticker: str,
    model_name: str,
    api_keys: dict,
    user_id: Optional[int],
    run_id: str,
    job_prefix: str = "analysis",
    defer_s: float = 0.0,
) -> None:
    """Enqueue the pipeline task. Raises on Redis/arq failure.

    job_prefix: the arq job id is f"{job_prefix}:{run_id}". A "batch:" prefix (the covered-universe builder) makes
    the worker run the job at BATCH priority on the shared LLM limiter (worker._on_job_start), so customers' runs
    go first. defer_s staggers system runs; the unclaimed-job expiry is extended by the same amount."""
    from app.backend.worker import QUEUE_NAME

    pool = await get_arq_pool()
    job_id = f"{job_prefix}:{run_id}"
    extra = {"_defer_by": defer_s} if defer_s and defer_s > 0 else _interactive_score_kwargs(job_id)
    await pool.enqueue_job(
        "run_analysis_pipeline_task",
        ticker=ticker,
        model_name=model_name,
        api_keys=api_keys,
        user_id=user_id,
        run_id=run_id,
        _job_id=job_id,
        _queue_name=QUEUE_NAME,
        _expires=ENQUEUE_EXPIRES + (int(defer_s) if defer_s and defer_s > 0 else 0),
        **extra,
    )


async def enqueue_research_job(job_id: str, kind: str, params: dict) -> None:
    """Enqueue a /research/* background job. Raises on Redis/arq failure.

    The job row already exists in the job store (created by the route before
    enqueueing); the worker task executes the module-level runner which owns
    all status transitions (pending → running → complete/failed), so the
    polling endpoints work identically in both modes.
    """
    from app.backend.worker import QUEUE_NAME

    pool = await get_arq_pool()
    await pool.enqueue_job(
        "run_research_job_task",
        job_id=job_id,
        kind=kind,
        params=params,
        _job_id=f"research:{job_id}",
        _queue_name=QUEUE_NAME,
        _expires=ENQUEUE_EXPIRES,
        **_interactive_score_kwargs(f"research:{job_id}"),
    )


async def enqueue_hedge_fund_run(run_id: str, user_id: Optional[int],
                                 request_payload: dict):
    """Enqueue a hedge-fund graph run. Raises on Redis/arq failure.

    Returns the arq Job handle — after the bus emits graph_complete the web
    SSE layer awaits job.result() to fetch the parsed final payload.
    """
    from app.backend.worker import QUEUE_NAME

    pool = await get_arq_pool()
    return await pool.enqueue_job(
        "run_hedge_fund_graph_task",
        run_id=run_id,
        user_id=user_id,
        request_payload=request_payload,
        _job_id=f"hedgefund:{run_id}",
        _queue_name=QUEUE_NAME,
        _expires=ENQUEUE_EXPIRES,
        **_interactive_score_kwargs(f"hedgefund:{run_id}"),
    )


# ── Queue visibility (readiness item 5) ────────────────────────────────────

def _is_system_job(job_id) -> bool:
    jid = job_id if isinstance(job_id, str) else (job_id.decode() if job_id else "")
    return jid.startswith(SYSTEM_JOB_PREFIXES)


async def job_position(job_id: str) -> Optional[int]:
    """Jobs ahead of `job_id` in the arq queue that a worker will take first (0 = next). None = not queued
    (a worker took it, it expired, or Redis failed)."""
    from app.backend.worker import QUEUE_NAME
    try:
        r = await get_redis()
        rank = await r.zrank(QUEUE_NAME, job_id)
        return None if rank is None else int(rank)
    except Exception as exc:                                # noqa: BLE001
        logger.debug("queue_client: job_position failed: %s", exc)
        return None


async def abandon_unstarted(job_id: str, dedup_key: str, run_id: str) -> bool:
    """A customer's job that never left the queue: take it out (so it cannot run later for nobody) and free the
    ticker's dedup slot if this run still holds it -- otherwise the next request for the ticker would wait on a run
    that will never start, for the slot's full 65-minute TTL. True = the job was still queued and was removed."""
    from app.backend.worker import QUEUE_NAME
    try:
        r = await get_redis()
        removed = int(await r.zrem(QUEUE_NAME, job_id) or 0)
        if removed:
            await r.delete(ARQ_JOB_KEY_PREFIX + job_id)
        holder = await r.get(DEDUP_PREFIX + dedup_key)
        if holder is not None and (holder if isinstance(holder, str) else holder.decode()) == run_id:
            await r.delete(DEDUP_PREFIX + dedup_key)
        return bool(removed)
    except Exception as exc:                                # noqa: BLE001
        logger.warning("queue_client: abandon_unstarted(%s) failed: %s", job_id, exc)
        return False


async def queue_backlog() -> dict:
    """For /admin/diag and load shedding: jobs due now (customer / system) and jobs deferred into the future."""
    from app.backend.worker import QUEUE_NAME
    r = await get_redis()
    now_ms = time.time() * 1000.0
    due = await r.zrangebyscore(QUEUE_NAME, "-inf", now_ms)
    deferred = int(await r.zcount(QUEUE_NAME, f"({now_ms}", "+inf"))
    customer = sum(1 for j in due if not _is_system_job(j))
    return {"due_customer": customer, "due_system": len(due) - customer, "deferred": deferred,
            "interactive_priority": interactive_priority_enabled()}


def shed_threshold() -> int:
    """ANALYSIS_QUEUE_SHED_AT: refuse a NEW run (503, before any credit is reserved) while this many customer jobs
    are already due and unclaimed. 0 (default) = never refuse."""
    try:
        return max(0, int(os.environ.get("ANALYSIS_QUEUE_SHED_AT", "0") or 0))
    except (TypeError, ValueError):
        return 0
