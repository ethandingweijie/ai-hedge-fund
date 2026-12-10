"""
app/backend/worker.py
=====================
arq worker process — runs long jobs OUTSIDE the web process.

Start (Railway worker service, Phase 2g):
    arq app.backend.worker.WorkerSettings

Phase 2c of the scalability plan. This module is purely additive: nothing
enqueues these tasks until Phases 2d-2f switch the routes over, so deploying
it changes no production behaviour. When REDIS_URL is unset the web app keeps
running everything in-process exactly as today.

Tasks
-----
run_analysis_pipeline_task(ctx, ticker, model_name, api_keys,
                           user_id, run_id)
    Full analysis pipeline. run_id is minted by the WEB process at
    enqueue time so SSE clients can subscribe to progress:{run_id} before the
    job even starts. The `selected_agents` kwarg is still ACCEPTED (jobs
    enqueued before the M2 Track E deploy carry it) but ignored — the
    investor committee is decommissioned.

run_research_job_task(ctx, job_id, kind, params)
    /research/* background jobs. The complacency kinds are module-level sync
    runners in routes/research.py that manage their own job-store state; the
    worker just executes them on a thread.

run_hedge_fund_graph_task(ctx, run_id, user_id, request_payload)
    Agent-graph run reconstructed from the serialised HedgeFundRequest.

Progress crosses the process boundary via app.backend.services.progress_bus
(Redis pub/sub + replay buffer); web SSE endpoints subscribe to the channel
for their run_id. Terminal events always carry "completed": True so
subscribers know when to stop.
"""
from __future__ import annotations

import asyncio
import logging
import os
import uuid
from datetime import datetime, timezone
from typing import Any, Optional

from arq.connections import RedisSettings
from arq.worker import func as _arq_func

from app.backend.services import progress_bus

logger = logging.getLogger(__name__)

QUEUE_NAME = "arq:queue"


# ── Infra ──────────────────────────────────────────────────────────────────────

def build_redis_settings() -> RedisSettings:
    """arq connection settings from REDIS_URL (localhost fallback for dev)."""
    return RedisSettings.from_dsn(os.environ.get("REDIS_URL", "redis://localhost:6379"))


def _utcnow_iso() -> str:
    return datetime.now(timezone.utc).isoformat().replace("+00:00", "Z")


# ── Task 1: analysis pipeline ─────────────────────────────────────────────────

async def run_analysis_pipeline_task(
    ctx: dict,
    ticker: str,
    model_name: str,
    api_keys: dict,
    selected_agents: Optional[list[str]] = None,  # legacy kwarg — accepted
    # for jobs enqueued before the M2 Track E deploy; ignored (never
    # forwarded). Removing it would TypeError on unpickled pre-deploy jobs.
    user_id: Optional[int] = None,
    run_id: Optional[str] = None,
) -> dict:
    """Run the analysis pipeline, streaming progress over the bus.

    on_phase is a SYNC callback invoked from inside the pipeline, so events
    are queued and drained by a single forwarder task — this preserves event
    ordering (sequential create_task calls could interleave their awaits).
    """
    from app.backend.services import analysis_service

    if not run_id:
        run_id = str(uuid.uuid4())
    ticker_key = ticker.upper()
    loop = asyncio.get_running_loop()

    # A0: time the job sat queued before a worker took it. arq puts the
    # enqueue timestamp in ctx; the pipeline's own timers cannot see it.
    _enqueued = ctx.get("enqueue_time") if isinstance(ctx, dict) else None
    if isinstance(_enqueued, datetime):
        if _enqueued.tzinfo is None:
            _enqueued = _enqueued.replace(tzinfo=timezone.utc)
        _wait_s = (datetime.now(timezone.utc) - _enqueued).total_seconds()
        print(f"  [timing] queue_wait ({ticker_key}): {max(0.0, _wait_s):.1f}s")

    q: asyncio.Queue = asyncio.Queue()

    async def _forwarder() -> None:
        while True:
            item = await q.get()
            if item is None:
                return
            full_event, phase_event, tk = item
            try:
                await progress_bus.publish_event(run_id, full_event)
                await progress_bus.set_phase_event(
                    tk, phase_event["phase"], phase_event
                )
            except Exception as exc:
                logger.warning("worker: progress publish failed: %s", exc)

    fwd = loop.create_task(_forwarder())

    def on_phase(
        phase: str,
        status: str,
        summary: str,
        reasoning: str = "",
        ev_ticker: Optional[str] = None,
        timestamp: Optional[str] = None,
        partial_data: Optional[dict] = None,
    ) -> None:
        event: dict[str, Any] = {"phase": phase, "status": status, "summary": summary}
        if reasoning:
            event["reasoning"] = reasoning
        if ev_ticker:
            event["ticker"] = ev_ticker
        if timestamp:
            event["timestamp"] = timestamp
        if partial_data:
            event["partial_data"] = partial_data
        phase_event = {
            "phase": phase, "status": status, "summary": summary,
            "timestamp": timestamp or "",
        }
        q.put_nowait((event, phase_event, (ev_ticker or ticker).upper()))

    # Item 3 (owner, 2026-11-28): one global cap on analyses running at once, across every worker replica. Over the
    # cap the run waits its turn and the user sees its place in the queue (services/admission.py).
    from app.backend.services import admission as _admission

    async def _queued(ahead: int, eta_min: int) -> None:
        await progress_bus.publish_event(run_id, {
            "phase": "pipeline_queued", "status": "running",
            "summary": (f"Queued: {ahead} {'analysis' if ahead == 1 else 'analyses'} ahead of yours "
                        f"(about {eta_min} min)"),
            "queue_position": ahead, "eta_minutes": eta_min})

    # Readiness item 5: a system run (covered build, sweep -- PRIORITY "batch", set in _on_job_start) waits behind
    # every customer's run in the admission line.
    try:
        from src.llm.global_limiter import PRIORITY as _PRIORITY
        _prio = _PRIORITY.get()
    except Exception:                                       # noqa: BLE001
        _prio = "interactive"
    _slot = await _admission.acquire(run_id, on_wait=_queued, priority=_prio)
    try:
        try:
            rid, _result = await analysis_service.run_analysis_pipeline(
                ticker=ticker,
                model_name=model_name,
                api_keys=api_keys,
                on_phase=on_phase,
                user_id=user_id,
                run_id=run_id,
            )
        except Exception as exc:
            q.put_nowait(None)
            await fwd
            err = {
                "phase": "pipeline_error",
                "status": "error",
                "summary": f"{type(exc).__name__}: {exc}",
                "run_id": run_id,
                "completed": True,
            }
            await progress_bus.publish_event(run_id, err)
            await progress_bus.set_phase_event(ticker_key, "pipeline_error", err)
            raise
        finally:
            # Ensure the forwarder never outlives the task even on odd exits.
            if not fwd.done():
                q.put_nowait(None)
                await fwd

        marker = {
            "phase": "pipeline_complete",
            "status": "done",
            "summary": f"Run completed: {rid}",
            "timestamp": _utcnow_iso(),
            "run_id": rid,
            "completed": True,
        }
        await progress_bus.publish_event(run_id, marker)
        await progress_bus.set_phase_event(ticker_key, "pipeline_complete", marker)

        # Mirror the web route: keep the ticker's live-phase state around for
        # ~2 min so reconnecting/polling clients can observe completion.
        async def _cleanup() -> None:
            await asyncio.sleep(120)
            await progress_bus.clear_ticker(ticker)

        loop.create_task(_cleanup())
        return {"run_id": rid, "ticker": ticker, "ok": True}
    finally:
        if _slot:
            await _admission.release(run_id)               # item 3: give the global run slot back
        # Owner, 2026-12-09: free the customer's per-user concurrency slot now that the run is over (success, failure
        # or cancel). Exactly once: the web stream's terminal event calls the same release_run; only one finds it.
        try:
            from app.backend.services import rate_limiter as _rl
            await _rl.release_run(run_id)
        except Exception as exc:                            # noqa: BLE001
            logger.warning("worker: concurrency slot release failed for %s: %s", run_id, exc)
        # Release the distributed dedup slot on EVERY exit path (success,
        # pipeline error, unexpected exception) — otherwise an immediate
        # re-run of the same ticker waits out the full 65-min DEDUP_TTL, and
        # a crashed run leaves its slot locked until expiry. In-process runs
        # never claim a Redis slot, so the DEL is a no-op there;
        # release_run also swallows Redis failures itself. Per-ticker key
        # (M2 Track E). NOTE: pre-deploy jobs claimed the old
        # "ticker::agents" key — those slots simply expire via TTL.
        try:
            from app.backend.services import queue_client
            await queue_client.release_run(
                queue_client.build_dedup_key(ticker))
        except Exception as exc:
            logger.warning("worker: dedup release failed: %s", exc)


# ── Task 2: research jobs ──────────────────────────────────────────────────────

#: Kinds accepted by run_research_job_task. The complacency kinds map to
#: module-level sync runners in routes/research.py (they manage their own
#: job-store state); hundred_q_refresh is handled inline below.
RESEARCH_KINDS = {
    "idea_of_the_day_gen",
    "hk50_qual",
    "hk50_qual_ticker",
    "refresh",
    "score_adhoc",
    "hundred_q_refresh",
    "qual_sweep",
    "drive_sync",
    "assumption_steward",
}


async def run_research_job_task(
    ctx: dict,
    job_id: str,
    kind: str,
    params: Optional[dict] = None,
) -> dict:
    """Execute one /research/* background job by kind.

    `params` carries the route's query params verbatim (e.g. {"mode": ...},
    {"top_n": 20, "force_refresh": false}). Job state (pending/running/
    complete/failed) is maintained by the runners themselves via the job
    store, so web polling endpoints work unchanged.
    """
    params = params or {}

    if kind == "hundred_q_refresh":
        await _run_hundred_q_refresh(job_id)
        return {"job_id": job_id, "kind": kind, "ok": True}

    # Lazy import: routes/research.py pulls in the whole research stack.
    from app.backend.routes import research as R

    runners = {
        "idea_of_the_day_gen": lambda: R._execute_idea_gen_job(
            job_id, params.get("mode")),
        "hk50_qual": lambda: R._execute_hk50_qual_job(
            job_id, int(params.get("top_n", 20)), bool(params.get("force_refresh", False))),
        "hk50_qual_ticker": lambda: R._execute_hk50_ticker_qual_job(
            job_id, params["needle"], bool(params.get("force_refresh", False))),
        "refresh": lambda: R._execute_refresh_job(
            job_id, int(params.get("max_workers", 3))),
        "score_adhoc": lambda: R._execute_score_job(
            job_id, params["ticker"], bool(params.get("force_qual", False))),
        "qual_sweep": lambda: R._execute_qual_sweep_job(
            job_id, bool(params.get("force", False))),
        "drive_sync": lambda: R._execute_drive_sync_job(job_id),
        "assumption_steward": lambda: R._execute_assumption_steward_job(
            job_id, params.get("tickers")),
    }
    fn = runners.get(kind)
    if fn is None:
        # Fail the job row explicitly — a bare raise leaves it 'pending'
        # in the job store, and find_in_flight_job then dedupes against
        # the zombie for ~30 min (seen live with the pre-Q worker image,
        # 2026-08-17 qual_sweep incident).
        from app.backend.services import complacency_job_store as job_store
        job_store.fail_job(job_id, f"unknown research job kind: {kind!r}")
        return {"job_id": job_id, "kind": kind,
                "ok": False, "error": f"unknown kind {kind!r}"}
    await asyncio.to_thread(fn)
    return {"job_id": job_id, "kind": kind, "ok": True}


async def _run_hundred_q_refresh(job_id: str) -> None:
    """Same logic as the route's inline closure, worker-side."""
    from app.backend.services import complacency_job_store as job_store

    job_store.update_progress(job_id, "running", "scoring pilot universe...")
    try:
        from src.research_ideas.hundred_q.runner import run_full_quant_batch

        cohort = await asyncio.to_thread(run_full_quant_batch, 6, True, None, "adhoc")
        job_store.complete_job(job_id, {
            "run_id": cohort.run_id,
            "ticker_count": cohort.ticker_count,
            "tier_counts": cohort.tier_counts,
            "failed_tickers": cohort.failed_tickers,
        })
    except Exception as exc:
        logger.exception("hundred_q refresh job %s failed: %s", job_id, exc)
        job_store.fail_job(job_id, str(exc))


# ── Task 3: hedge-fund graph run ───────────────────────────────────────────────

async def run_hedge_fund_graph_task(
    ctx: dict,
    run_id: str,
    user_id: Optional[int],
    request_payload: dict,
) -> dict:
    """Execute an agent graph from a serialised HedgeFundRequest.

    The web process hydrates API keys into the payload BEFORE enqueueing
    (the worker has no request-scoped DB session to resolve them lazily).
    Progress streams over the bus; the parsed final payload (decisions /
    analyst_signals / current_prices — same shape as the in-process route's
    CompleteEvent data) is returned via arq's result store, which the web
    SSE layer fetches after the graph_complete terminal event.
    """
    from app.backend.models.schemas import HedgeFundRequest
    from app.backend.services.graph import (
        create_graph,
        parse_hedge_fund_response,
        run_graph_async,
    )
    from app.backend.services.portfolio import create_portfolio
    from src.utils.progress import progress

    req = HedgeFundRequest(**request_payload)
    graph = create_graph(
        graph_nodes=req.graph_nodes,
        graph_edges=req.graph_edges,
    ).compile()
    portfolio = create_portfolio(
        req.initial_cash, req.margin_requirement, req.tickers,
        req.portfolio_positions,
    )

    model_provider = req.model_provider
    if hasattr(model_provider, "value"):
        model_provider = model_provider.value

    # Tag every progress event emitted on this task's context with run_id so
    # our handler can filter out other concurrent runs (same mechanism the
    # fixed web route uses).
    progress.set_run_id(run_id)
    loop = asyncio.get_running_loop()

    def _handler(agent_name, tk, status, analysis, timestamp,
                 partial_data=None, event_run_id=None):
        if event_run_id is not None and event_run_id != run_id:
            return
        event: dict[str, Any] = {
            "phase": "agent_progress",
            "agent": agent_name,
            "ticker": tk,
            "status": status,
            "timestamp": timestamp,
            "analysis": analysis,
        }
        if partial_data:
            event["partial_data"] = partial_data
        t = loop.create_task(progress_bus.publish_event(run_id, event))
        t.add_done_callback(_log_publish_outcome)

    progress.register_handler(_handler)
    try:
        result = await run_graph_async(
            graph=graph,
            portfolio=portfolio,
            tickers=req.tickers,
            start_date=req.start_date,
            end_date=req.end_date,
            model_name=req.model_name,
            model_provider=model_provider,
            request=req,
        )
    except Exception as exc:
        err = {
            "phase": "graph_error",
            "status": "error",
            "summary": f"{type(exc).__name__}: {exc}",
            "run_id": run_id,
            "completed": True,
        }
        await progress_bus.publish_event(run_id, err)
        raise
    finally:
        progress.unregister_handler(_handler)

    await progress_bus.publish_event(run_id, {
        "phase": "graph_complete",
        "status": "done",
        "summary": f"Graph run completed: {run_id}",
        "timestamp": _utcnow_iso(),
        "run_id": run_id,
        "completed": True,
    })

    # Same shape as the in-process route's CompleteEvent data. None when the
    # graph produced no messages — the web layer turns that into the same
    # "Failed to generate hedge fund decisions" error the old path emitted.
    final_data = None
    if result and result.get("messages"):
        final_data = {
            "decisions": parse_hedge_fund_response(result["messages"][-1].content),
            "analyst_signals": result.get("data", {}).get("analyst_signals", {}),
            "current_prices": result.get("data", {}).get("current_prices", {}),
        }
    return {"run_id": run_id, "user_id": user_id, "ok": bool(result),
            "final_data": final_data}


# ── Tasks 4-10: scheduled jobs (Phase 4) ─────────────────────────────────────
# The dedicated scheduler service (app/backend/scheduler_service.py) owns the
# fire TIMES and enqueues these at each slot; the heavy work runs here. Every
# cycle function keeps its own DB-timestamp idempotency check, so a double
# enqueue (overlapping deploys, accidental second replica) is a cheap no-op.

def _sched_gate_outcome(name: str, gate_fn) -> bool:
    """R2 — classify a scheduled cycle whose result was falsy/absent.

    Returns True when the slot's idempotency gate is satisfied (the cycle
    succeeded OR was a legitimate duplicate skip). Returns False when the
    gate is still open — the cycle silently failed — and logs a loud,
    grep-able warning; the scheduler service's recheck loop retries such
    slots until the gate is written or the slot rolls over.
    """
    try:
        done = bool(gate_fn())
    except Exception as exc:
        logger.warning("[sched] %s: gate check failed (%s) — treating slot as open",
                       name, exc)
        return False
    if not done:
        logger.warning(
            "[sched] %s: cycle returned no result and its gate is still open "
            "— scheduler recheck will retry", name)
    return done


def _vgpm_backfill_due() -> bool:
    """VGPM idempotency gate — True when master_universe has NOT been
    backfilled since today's 09:00 UTC slot (Railway containers run UTC,
    matching the old in-web behaviour). Module-level so the scheduler
    service's recheck loop can call the same gate the worker uses."""
    from app.backend.services.screener_service import (
        _ensure_tables, _get_master_universe_cached_at,
    )
    try:
        _ensure_tables()
        cached_at = _get_master_universe_cached_at()
    except Exception:
        return True  # introspection failed — let the backfill itself decide
    if not cached_at:
        return True
    try:
        last = datetime.fromisoformat(cached_at)
        if last.tzinfo is None:
            last = last.replace(tzinfo=timezone.utc)
        slot = datetime.now(timezone.utc).replace(
            hour=9, minute=0, second=0, microsecond=0)
        return last < slot
    except Exception:
        return True


async def run_vgpm_backfill_task(ctx: dict) -> dict:
    """Daily VGPM master-universe backfill (ex-web-process as of Phase 4).

    Idempotency moved verbatim from main.py::_should_backfill_now: skip if
    master_universe was already backfilled since today's 09:00 UTC slot.
    """
    if not await asyncio.to_thread(_vgpm_backfill_due):
        logger.info("vgpm backfill task: already ran since today's 09:00 UTC slot — skipping")
        return {"ran": False}

    # Phase 5 (multi-replica web): same Redis lock the admin route
    # /screener/admin/backfill-universe takes. If an admin-triggered backfill
    # is running on a web replica, skip this scheduled run — they share one
    # FMP token bucket and must not overlap. Fail-open when Redis is down
    # (the DB-timestamp gate above still provides idempotency).
    from app.backend.services.redis_locks import (
        VGPM_BACKFILL_LOCK_NAME,
        VGPM_BACKFILL_LOCK_TTL_S,
        try_lock,
        unlock,
    )

    acquired, token = await try_lock(VGPM_BACKFILL_LOCK_NAME, VGPM_BACKFILL_LOCK_TTL_S)
    if not acquired:
        logger.info("vgpm backfill task: lock held (admin backfill in progress) — skipping")
        return {"ran": False}

    def _run():
        from app.backend.services.screener_service import backfill_master_universe
        logger.info("vgpm backfill task: starting full backfill...")
        return backfill_master_universe(batch_size=50, passes=5, delay=8)

    try:
        result = await asyncio.to_thread(_run)
    finally:
        await unlock(VGPM_BACKFILL_LOCK_NAME, token)
    logger.info("vgpm backfill task: complete — %d/%d scored",
                result.get("scored", 0), result.get("total", 0))
    return {"ran": True, "scored": result.get("scored"), "total": result.get("total")}


async def run_idea_of_the_day_task(ctx: dict) -> dict:
    """Daily research-idea generation. The cycle self-gates on its 20h
    idempotency window and handles its own Slack notification. R2: a falsy
    outcome is classified via the gate so silent failures surface."""
    from src.research_ideas.contrarian import scheduler as _s
    try:
        await asyncio.to_thread(_s._generate_and_notify)
    except Exception as exc:
        logger.warning("[sched] idea_of_the_day raised %s: %s", type(exc).__name__, exc)
    ran = await asyncio.to_thread(
        _sched_gate_outcome, "idea_of_the_day", _s._idea_already_generated_today)
    return {"ran": ran}


async def run_iv15_sweep_task(ctx: dict) -> dict:
    """Daily IV15 fair-value sweep. Self-gates on its 20h window."""
    from src.research_ideas.alerts import iv15_scheduler as _s
    try:
        await asyncio.to_thread(_s._run_sweep_cycle)
    except Exception as exc:
        logger.warning("[sched] iv15_sweep raised %s: %s", type(exc).__name__, exc)
    ran = await asyncio.to_thread(
        _sched_gate_outcome, "iv15_sweep", _s._swept_today)
    return {"ran": ran}


async def run_fundflow_brief_task(ctx: dict) -> dict:
    """Weekly geographic fund-flow brief. Self-gates on its ~6-day window."""
    from src.research_ideas.fundflow import scheduler as _s
    payload = None
    try:
        payload = await asyncio.to_thread(_s.run_weekly_cycle)
    except Exception as exc:
        logger.warning("[sched] fundflow_brief raised %s: %s", type(exc).__name__, exc)
    if payload is not None:
        return {"ran": True}
    ran = await asyncio.to_thread(
        _sched_gate_outcome, "fundflow_brief", _s._already_ran_this_week)
    return {"ran": ran}


async def _run_news_ingest(tier: str) -> dict:
    """One news sweep, shared by both tiers."""
    from app.backend.services import news_ingest
    try:
        report = await news_ingest.ingest_watched(tier=tier)
    except Exception as exc:                               # noqa: BLE001
        logger.warning("[sched] news_ingest(%s) raised %s: %s",
                       tier, type(exc).__name__, exc)
        return {"tier": tier, "error": str(exc)[:200]}
    logger.info("[sched] news_ingest %s: %s", tier, report)
    return report


async def run_news_fast_task(ctx: dict) -> dict:
    """HK and SG news, every fifteen minutes.

    These are the only tickers a short cadence helps. HKEXnews carries filings
    within minutes of release and yfinance is same-day, so the delay between
    publication and the page is genuinely the poll interval.
    """
    return await _run_news_ingest("fast")


async def run_news_slow_task(ctx: dict) -> dict:
    """US news, hourly — and hourly is not a compromise, it is the ceiling.

    FMP is the only US source and publishes on a ~4.4 hour delay: measured
    2026-09-13, the newest item on four independent FMP feeds was 264-271
    minutes old simultaneously. A fifteen-minute cadence would re-fetch the
    same stale articles sixteen times an hour and learn nothing, at four times
    the API cost.

    Also prunes: news_store.prune() drops items past 45 days. It existed from
    the start and nothing called it, so the table had no ceiling at all.
    """
    report = await _run_news_ingest("slow")
    try:
        from app.backend.services import news_store
        removed = await asyncio.to_thread(news_store.prune)
        report["pruned"] = removed
    except Exception as exc:                               # noqa: BLE001
        logger.warning("[sched] news prune raised %s: %s",
                       type(exc).__name__, exc)
    return report


async def run_valuation_outcomes_task(ctx: dict) -> dict:
    """Daily: label every valuation horizon that has matured (B2).

    Consensus at run time, then realised price at 30/90/180/365 days, into
    valuation_outcomes; also fills the ±5% action outcome so the M1 lesson
    loop has something to trigger on. The first sweep is the backfill.
    """
    from src.memory import valuation_outcomes as vo
    try:
        report = await asyncio.to_thread(vo.score_matured)
        report["actions"] = await asyncio.to_thread(vo.score_actions)
        # Self-learning layer (2026-10-03): the flat ledger and the print-scored loops.
        # Each loop is guarded inside run_daily; the whole sweep is guarded here.
        try:
            from src.memory import learning_sweep as _ls
            report["learning"] = await asyncio.to_thread(_ls.run_daily)
        except Exception as exc:                           # noqa: BLE001
            report["learning"] = {"error": str(exc)[:200]}
        # B6 FT4: the live canary for a promoted calibration. It reads the
        # labels this sweep just wrote, so it runs after them; it rolls a
        # regressing calibration back on its own.
        try:
            from src.memory import calibration_review as _review
            report["canary"] = await asyncio.to_thread(_review.canary_check)
        except Exception as exc:                           # noqa: BLE001
            report["canary"] = {"error": str(exc)[:200]}
        try:
            from src.memory import calibration_review as _review_pt
            report["canary_pt"] = await asyncio.to_thread(_review_pt.canary_check, family="pt")
        except Exception as exc:                           # noqa: BLE001
            report["canary_pt"] = {"error": str(exc)[:200]}
        await asyncio.to_thread(vo.mark_swept, report)
    except Exception as exc:                               # noqa: BLE001
        logger.warning("[sched] valuation_outcomes raised %s: %s",
                       type(exc).__name__, exc)
        return {"error": str(exc)[:200]}
    logger.info("[sched] valuation_outcomes: %s", report)
    return report


async def run_calibration_fit_task(ctx: dict) -> dict:
    """Weekly: fit a calibration proposal from the outcome ledger (B4).

    Backtested before it is stored; a passing proposal enters shadow, a
    failing one is kept as 'rejected' with its reasons. Nothing is promoted
    here -- that is a human decision (B6).
    """
    from src.memory import calibration_fit as cf
    try:
        report = await asyncio.to_thread(cf.fit_and_record)
        # Self-learning layer: the est family (guidance / archetype growth adjustments,
        # scored on reported prints) is proposed on the same weekly clock.
        try:
            from src.memory import estimate_outcomes as _eo
            report["est"] = await asyncio.to_thread(_eo.propose_est)
        except Exception as exc:                           # noqa: BLE001
            report["est"] = {"error": str(exc)[:200]}
        # Loops 3 and 4: the target family on the long price horizons (dormant until
        # px_180d labels exist; reports insufficient_data until then).
        try:
            report["pt"] = await asyncio.to_thread(cf.fit_and_record, family="pt")
        except Exception as exc:                           # noqa: BLE001
            report["pt"] = {"error": str(exc)[:200]}
        try:
            from src.memory import gate_outcomes as _go
            report["gates"] = await asyncio.to_thread(_go.propose)
        except Exception as exc:                           # noqa: BLE001
            report["gates"] = {"error": str(exc)[:200]}
        await asyncio.to_thread(cf.mark_fit_run, report)
    except Exception as exc:                               # noqa: BLE001
        logger.warning("[sched] calibration_fit raised %s: %s",
                       type(exc).__name__, exc)
        return {"error": str(exc)[:200]}
    logger.info("[sched] calibration_fit: %s", {k: report.get(k) for k in
                                                ("status", "version_id", "horizon")})
    return {k: report.get(k) for k in ("status", "version_id", "horizon",
                                       "backtest_verdict", "est", "pt", "gates")}


async def run_regional_comps_refresh_task(ctx: dict) -> dict:
    """Weekly exchange-comp refresh for US, HK and SG.

    Rebuilds the industry/sector medians the valuation ladder reads. Without
    a fresh table the ladder falls through to the static sector tables — no
    error, just coarser and staler multiples. Self-gates on its ~6-day
    window, and treats a partially-completed run as not done.
    """
    from src.data import regional_comps as _rc
    payload = None
    try:
        payload = await asyncio.to_thread(_rc.run_weekly_refresh)
    except Exception as exc:
        logger.warning("[sched] regional_comps_refresh raised %s: %s",
                       type(exc).__name__, exc)
    if payload is not None:
        for market, res in payload.items():
            logger.info("[sched] regional_comps %s: %s", market, res)
        return {"ran": True, "markets": sorted(payload)}
    ran = await asyncio.to_thread(
        _sched_gate_outcome, "regional_comps_refresh", _rc.already_ran_this_week)
    return {"ran": ran}


async def run_screener_refresh_task(ctx: dict) -> dict:
    """Weekly screener cache refresh for US, HK and SG (Sat 01:00 UTC =
    SGT 09:00). Re-fetches the universes from FMP and rewrites the cache
    rows with an 8-day TTL so no user ever hits a cold full-universe
    fetch. Self-gates on its ~6-day window; a partially-completed run
    counts as not done.
    """
    from app.backend.services import screener_service as _ss
    payload = None
    try:
        payload = await asyncio.to_thread(_ss.run_weekly_screener_refresh)
    except Exception as exc:
        logger.warning("[sched] screener_cache_refresh raised %s: %s",
                       type(exc).__name__, exc)
    if payload is not None:
        for market, res in payload.items():
            logger.info("[sched] screener_cache_refresh %s: %s", market, res)
        return {"ran": True, "markets": sorted(payload)}
    ran = await asyncio.to_thread(
        _sched_gate_outcome, "screener_cache_refresh",
        lambda: not _ss.screener_refresh_due())
    return {"ran": ran}


async def run_hundred_q_daily_sweep_task(ctx: dict) -> dict:
    """Daily 100-Q event-trigger sweep. Self-gates on its 20h window."""
    from src.research_ideas.hundred_q import scheduler as _s
    fired = None
    try:
        fired = await asyncio.to_thread(_s.run_daily_sweep_cycle)
    except Exception as exc:
        logger.warning("[sched] hundred_q_daily_sweep raised %s: %s", type(exc).__name__, exc)
    if fired is not None:
        return {"ran": True}
    ran = await asyncio.to_thread(
        _sched_gate_outcome, "hundred_q_daily_sweep",
        lambda: _s._already_ran_within("daily_trigger_sweep", hours=_s._DAILY_IDEMPOTENCY_HOURS))
    return {"ran": ran}


async def run_hundred_q_weekly_batch_task(ctx: dict) -> dict:
    """Weekly 100-Q full quant batch. Self-gates on its ~6-day window."""
    from src.research_ideas.hundred_q import scheduler as _s
    cohort = None
    try:
        cohort = await asyncio.to_thread(_s.run_weekly_batch_cycle)
    except Exception as exc:
        logger.warning("[sched] hundred_q_weekly_batch raised %s: %s", type(exc).__name__, exc)
    if cohort is not None:
        return {"ran": True}
    ran = await asyncio.to_thread(
        _sched_gate_outcome, "hundred_q_weekly_batch",
        lambda: _s._already_ran_within("weekly_quant", hours=_s._WEEKLY_IDEMPOTENCY_HOURS))
    return {"ran": ran}


async def run_hundred_q_backstop_task(ctx: dict) -> dict:
    """Quarterly 100-Q annual backstop. Self-gates on its ~80-day window."""
    from src.research_ideas.hundred_q import scheduler as _s
    touched = None
    try:
        touched = await asyncio.to_thread(_s.run_backstop_cycle)
    except Exception as exc:
        logger.warning("[sched] hundred_q_backstop raised %s: %s", type(exc).__name__, exc)
    if touched is not None:
        return {"ran": True}
    ran = await asyncio.to_thread(
        _sched_gate_outcome, "hundred_q_backstop",
        lambda: _s._already_ran_within("annual_backstop", days=_s._BACKSTOP_IDEMPOTENCY_DAYS))
    return {"ran": ran}


async def run_comps_history_backfill_task(ctx: dict) -> dict:
    """Quarterly through-cycle comps history backfill (Phase 2, owner 2026-09-21).

    The weekly comps refresh records each week's measured medians, but it sees
    only one year of every member's earnings, so it cannot form the
    through-cycle multiples the dynamic multiples engine fits on. This rebuilds
    them from annual filings for US, HKSE and SES. It takes about two hours,
    so it carries its own timeout (see WorkerSettings.functions) rather than
    raising the 60-minute cap every other job lives under. Self-gates on an
    80-day window.
    """
    from src.data import comps_history_backfill as _bf
    out = None
    try:
        out = await asyncio.to_thread(_bf.run_quarterly_backfill)
    except Exception as exc:
        logger.warning("[sched] comps_history_backfill raised %s: %s", type(exc).__name__, exc)
    if out is not None:
        return {"ran": True, "markets": out}
    ran = await asyncio.to_thread(
        _sched_gate_outcome, "comps_history_backfill", _bf.already_ran_this_quarter)
    return {"ran": ran}


#: The backfill's own timeout. US took ~70 minutes, HK ~50 and SG ~5 on the
#: first run; four hours covers a slow FMP day without letting a hung run sit
#: forever.
COMPS_HISTORY_BACKFILL_TIMEOUT_S = 4 * 3600


async def run_maintenance_task(ctx: dict) -> dict:
    """R2 — daily housekeeping: prune abandoned web_runs checkpoint rows.

    A successful run upserts its row to is_checkpoint=0, so rows still
    carrying is_checkpoint=1 past CHECKPOINT_RETENTION_DAYS (default 14) are
    crashed/abandoned runs nobody can resume from anymore. Final rows are
    never touched.
    """
    from app.backend.services.analysis_service import cleanup_stale_checkpoints
    deleted = await asyncio.to_thread(cleanup_stale_checkpoints)
    logger.info("[sched] maintenance: removed %d stale checkpoint rows", deleted)
    return {"ran": True, "deleted": deleted}


async def _queue_snapshot() -> Optional[dict]:
    """The /admin/diag `queue` section, from this process's Redis (None when Redis is absent)."""
    try:
        from app.backend.services import redis_client as _rc
        if not await _rc.redis_ready(force=True):
            return {"redis_ready": False}
        r = await _rc.get_redis()
        snap = {"redis_ready": True, "queued": await r.zcard("arq:queue"),
                "worker_health": await r.get("arq:queue:health-check")}
        keys = []
        async for k in r.scan_iter(match="arq:in-progress:*", count=200):
            keys.append(k)
        snap["in_progress"] = keys[:25]
        return snap
    except Exception:  # noqa: BLE001
        return None


async def run_prod_health_task(ctx: dict) -> dict:
    """Roadmap #4 -- the daily production health report: silent fallbacks (static multiples, static FX), engine
    failures, comps and scheduled-job freshness, owner reviews due, worker heartbeat. Records one row and posts to
    Slack only when a check warns or fails."""
    from src.monitoring import prod_health
    report = await asyncio.to_thread(prod_health.compute_health, await _queue_snapshot())
    try:
        await asyncio.to_thread(prod_health.record, report)
    except Exception as exc:  # noqa: BLE001
        logger.warning("[sched] prod_health: record failed: %s", exc)
    posted = await asyncio.to_thread(prod_health.post_to_slack, report)
    logger.info("[sched] prod_health: %s (%s), slack=%s", report["status"], report["counts"], posted)
    return {"ran": True, "status": report["status"], "counts": report["counts"], "slack": posted}


async def run_canary_task(ctx: dict) -> dict:
    """Roadmap #4 part 2 -- the nightly valuation canary: the golden fixtures replayed on the deployed code against
    the pinned snapshot, and live runs whose IV moved with no deploy / constants / estimate / comps change between.
    Records one row; the 23:30 UTC health report carries it to Slack."""
    from src.monitoring import canary
    report = await asyncio.to_thread(canary.run_canary)
    try:
        await asyncio.to_thread(canary.record, report)
    except Exception as exc:  # noqa: BLE001
        logger.warning("[sched] canary: record failed: %s", exc)
    logger.info("[sched] canary: %s at %s", report["status"], report.get("commit"))
    return {"ran": True, "status": report["status"], "commit": report.get("commit")}


async def run_filing_watch_task(ctx: dict) -> dict:
    """Filing and event watcher (owner, 2026-12-02), hourly: SEC EDGAR, HKEXnews, TDnet, DART and cninfo for every
    watched / held / reported ticker; routine filings dropped by type, the rest judged for materiality against the
    ticker's last report; non-routine filings land in the News feed and are pushed live."""
    from app.backend.services import filing_watcher
    res = await filing_watcher.run_poll()
    logger.info("[sched] filing_watch: %s", {k: v for k, v in res.items() if k != "material_events"})
    out = {"ran": True, **{k: res.get(k) for k in ("tickers", "new", "judged", "material", "news_items")}}
    # Owner, 2026-12-05: material news events, piggy-backed on the same hourly slot and run AFTER the filing poll so
    # the hour's filings are on file for the judge (NEWS_EVENT_WATCH=off stops it; a failure never fails the task).
    try:
        from app.backend.services import news_event_watcher
        nres = await news_event_watcher.run_poll()
        logger.info("[sched] news_events: %s", {k: v for k, v in nres.items() if k != "material_events"})
        out["news_events"] = {k: nres.get(k) for k in ("enabled", "stories", "qualifying", "judged", "material")}
    except Exception as exc:                               # noqa: BLE001
        logger.warning("[sched] news_events failed: %s", exc)
        out["news_events"] = {"error": str(exc)[:200]}
    return out


async def run_steward_task(ctx: dict) -> dict:
    """Valuation steward (owner, 2026-12-02), 23:45 UTC after the health report: data hygiene (stale comps, the
    cross-market through-cycle baskets, TDnet forecast capture), the issue ledger, and re-valuation proposals that
    wait for the owner's approval. Records one digest row; posts to Slack when something is new or pending."""
    from src.monitoring import steward
    digest = await asyncio.to_thread(steward.run_steward)
    posted = await asyncio.to_thread(steward.post_to_slack, digest)
    logger.info("[sched] steward: %s, new=%d regressions=%d pending=%d, slack=%s", digest.get("status"),
                len(digest.get("new") or []), len(digest.get("regressions") or []),
                len(digest.get("proposals_pending") or []), posted)
    return {"ran": True, "status": digest.get("status")}


async def run_covered_build_task(ctx: dict, tickers: Optional[list[str]] = None, max_runs: Optional[int] = None,
                                 trigger: str = "nightly") -> dict:
    """Covered universe builder (owner, 2026-12-03), 20:00 UTC off-peak: enqueue system runs (user_id None, batch
    priority) for covered names with no report, a material filing since their report, or a report older than
    COVERED_REFRESH_DAYS. Kill switch COVERED_UNIVERSE=off."""
    from app.backend.services import covered_universe
    res = await covered_universe.build_pass(tickers=tickers, max_runs=max_runs, trigger=trigger)
    return {"ran": True, "enabled": res.get("enabled"), "enqueued": len(res.get("enqueued") or []),
            "skipped": len(res.get("skipped") or []), "error": res.get("error")}


async def run_index_weights_task(ctx: dict, force: bool = False) -> dict:
    """China index constituent weights for the ETF look-through (owner, 2026-12-10): download each CSIndex
    closeweight file whose stored copy predates the last month end. Blocking HTTP + parse, so off the loop."""
    from app.backend.services import index_weights
    res = await asyncio.to_thread(index_weights.refresh, None, force=force)
    return {"ran": True, "result": res}


def _log_publish_outcome(task: asyncio.Task) -> None:
    if not task.cancelled() and task.exception():
        logger.warning("worker: progress publish failed: %s", task.exception())


# ── R1.e: Drive analyst-report folder sync ──────────────────────────────────

async def run_drive_sync_task(ctx: dict) -> dict:
    """Sync the user's Drive analyst-report folder into the research
    manifest + run R1 extraction (arq cron, every morning; also enqueued
    by POST /research/ideas/analyst-docs/sync via run_research_job_task).

    No-op when DRIVE_SYNC_FOLDER is unset.
    """
    from app.backend.services import complacency_job_store as job_store

    if not os.environ.get("DRIVE_SYNC_FOLDER"):
        logger.info("[drive_sync] DRIVE_SYNC_FOLDER unset — cron no-op")
        return {"ran": False, "skipped": True}

    job_id = job_store.create_job("drive_sync")
    job_store.update_progress(job_id, "running", "listing Drive folder")
    try:
        from app.backend.services import drive_sync
        result = await asyncio.to_thread(
            drive_sync.sync_drive_folder,
            None, None, None,
            lambda msg: job_store.update_progress(job_id, "running", msg[:200]),
        )
        job_store.complete_job(job_id, result)
        # Learning digest. Silent on a no-op day, so a message in the channel
        # always means something changed. Never allowed to fail the sync.
        try:
            from src.research_ideas.alerts.drive_sync_slack import (
                post_drive_sync_digest,
            )
            await asyncio.to_thread(post_drive_sync_digest, result)
        except Exception as _exc:
            logger.warning("drive_sync digest skipped: %s", _exc)
        return {"ran": True, "job_id": job_id, "result": result}
    except Exception as exc:
        logger.exception("drive sync failed: %s", exc)
        job_store.fail_job(job_id, str(exc))
        return {"ran": True, "job_id": job_id, "error": str(exc)}


# ── R3: Assumption Steward weekly sweep ─────────────────────────────────────

async def run_assumption_steward_sweep_task(ctx: dict) -> dict:
    """R3 weekly Assumption Steward sweep (arq cron — registered only when
    ASSUMPTION_STEWARD_SWEEP_HOUR is set; unset = inline-only operation
    after ingests). No-op when ASSUMPTION_STEWARD=false."""
    try:
        from src.memory.assumption_steward import run_steward_sweep
        result = await asyncio.to_thread(run_steward_sweep)
        return {"ran": True, "result": result}
    except Exception as exc:
        logger.exception("assumption steward sweep failed: %s", exc)
        return {"ran": True, "error": str(exc)}


# ── WorkerSettings — arq entry point ──────────────────────────────────────────

def _worker_max_jobs() -> int:
    """WORKER_MAX_JOBS (default 10): concurrent jobs per worker process. Invalid / < 1 -> 10."""
    try:
        n = int(os.environ.get("WORKER_MAX_JOBS", "10") or 10)
    except (TypeError, ValueError):
        return 10
    return n if n >= 1 else 10


async def _on_job_start(ctx: dict) -> None:
    """Item 3 (owner, 2026-11-28): scheduled / cron jobs draw on the shared Qwen limiter at BATCH priority -- they
    keep LLM_BATCH_RESERVE of the bucket free for customers. arq runs this inside the job's own task before creating
    the job coroutine, so the setting reaches that job (and the threads it spawns) and nothing else."""
    try:
        jid = str(ctx.get("job_id") or "")
        # "batch:" = system analyses enqueued at batch priority (covered-universe builder, owner 2026-12-03).
        if jid.startswith(("sched:", "cron:", "batch:")):
            from src.llm.global_limiter import PRIORITY
            PRIORITY.set("batch")
    except Exception:                                       # noqa: BLE001
        pass


async def _on_startup(ctx: dict) -> None:
    # Per-run LLM cost metering (pricing 2026-11-28): pipelines run in this process.
    from src.llm import cost_meter as _cost_meter
    _cost_meter.install()
    logger.info(
        "arq worker started: queue=%s max_jobs=%d job_timeout=%ds",
        QUEUE_NAME, WorkerSettings.max_jobs, WorkerSettings.job_timeout,
    )


async def _on_shutdown(ctx: dict) -> None:
    from app.backend.services.redis_client import close_redis
    from src.llm import cost_meter as _cost_meter

    await asyncio.to_thread(_cost_meter.flush_unattributed)
    await close_redis()
    logger.info("arq worker stopped")


class WorkerSettings:
    """arq settings — run with: arq app.backend.worker.WorkerSettings"""

    functions = [
        run_analysis_pipeline_task,
        run_research_job_task,
        run_hedge_fund_graph_task,
        # Phase 4 — scheduled jobs enqueued by app/backend/scheduler_service.py
        run_vgpm_backfill_task,
        run_idea_of_the_day_task,
        run_iv15_sweep_task,
        run_fundflow_brief_task,
        run_news_fast_task,
        run_news_slow_task,
        run_valuation_outcomes_task,
        run_calibration_fit_task,
        run_regional_comps_refresh_task,
        run_screener_refresh_task,
        run_hundred_q_daily_sweep_task,
        run_hundred_q_weekly_batch_task,
        run_hundred_q_backstop_task,
        # Phase 2 — quarterly through-cycle comps history. Registered with its
        # own timeout: at ~2h it would be killed by the 60-minute job_timeout.
        _arq_func(run_comps_history_backfill_task,
                  timeout=COMPS_HISTORY_BACKFILL_TIMEOUT_S),
        # R2 — daily housekeeping (stale-checkpoint prune etc.)
        run_maintenance_task,
        # R1.e — analyst-report Drive folder sync (also manual via
        # POST /research/ideas/analyst-docs/sync → run_research_job_task)
        run_drive_sync_task,
        # R3 — Assumption Steward weekly sweep (cron registered below only
        # when ASSUMPTION_STEWARD_SWEEP_HOUR is set)
        run_assumption_steward_sweep_task,
        # Roadmap #4 -- daily production health report (scheduler_service: prod_health, 23:30 UTC)
        run_prod_health_task,
        # Roadmap #4 part 2 -- nightly valuation canary (scheduler_service: canary, 22:30 UTC)
        run_canary_task,
        # Valuation steward (owner, 2026-12-02; scheduler_service: steward, 23:45 UTC)
        run_steward_task,
        # Filing and event watcher (owner, 2026-12-02; scheduler_service: filing_watch, hourly)
        run_filing_watch_task,
        # Covered universe builder (owner, 2026-12-03; scheduler_service: covered_build, 20:00 UTC)
        run_covered_build_task,
        # China index weights for ETF look-through (owner, 2026-12-10; scheduler_service: index_weights, 02:40 UTC)
        run_index_weights_task,
    ]
    # R1.e — arq-native daily cron. Railway workers run UTC, so set
    # DRIVE_SYNC_CRON_HOUR to the UTC hour matching local 8am (this knob
    # is deliberately UTC-documented). No-op when DRIVE_SYNC_FOLDER unset.
    # R3 — weekly steward sweep cron only when ASSUMPTION_STEWARD_SWEEP_HOUR
    # is set (unset = inline-only operation after ingests). UTC hour.
    try:
        from arq import cron as _cron
        _drive_sync_hour = int(os.environ.get("DRIVE_SYNC_CRON_HOUR", "8"))
        cron_jobs = [
            _cron(run_drive_sync_task, hour={_drive_sync_hour}, minute={7},
                  unique=True),
        ]
        _steward_sweep_hour = os.environ.get("ASSUMPTION_STEWARD_SWEEP_HOUR",
                                             "").strip()
        if _steward_sweep_hour:
            cron_jobs.append(
                _cron(run_assumption_steward_sweep_task, week_day={1},
                      hour={int(_steward_sweep_hour)}, minute={23},
                      unique=True),
            )
    except Exception:  # pragma: no cover — arq always present in the worker
        cron_jobs = []
    queue_name = QUEUE_NAME
    redis_settings = build_redis_settings()
    # plan: 10 concurrent pipelines per worker. WORKER_MAX_JOBS overrides (readiness item 5: lets the load harness and a
    # bigger worker box size it without a code change); default unchanged.
    max_jobs = _worker_max_jobs()
    job_timeout = 3600       # 60 min — deep research ~12 min, full VGPM backfill
                             # can exceed 30 min; timeout is a cap, not a delay
    keep_result = 3600       # results retrievable for 1 h after completion
    retry_jobs = False       # failed pipelines are surfaced, not silently retried
    health_check_interval = 60
    on_startup = _on_startup
    on_job_start = _on_job_start
    on_shutdown = _on_shutdown
