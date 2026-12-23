"""
app/backend/routes/analysis.py
================================
SSE-streaming endpoint for the 10-phase advanced pipeline,
plus read endpoints for run history and archive summary.
"""

import asyncio
import functools
import json
import logging
import os
import re
import uuid
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Optional

from fastapi import (APIRouter, Depends, Header, HTTPException, Query,
                     Request)
from fastapi.responses import StreamingResponse
from sqlalchemy.orm import Session

from app.backend.database import get_db
from app.backend.services.api_key_service import ApiKeyService
from app.backend.services import analysis_service
from app.backend.services import progress_bus
from app.backend.auth_gate import auth_enforced
from app.backend.request_guards import (internal_error, validate_model_input,
                                        validate_ticker_input)
from src.tools.ticker_canonical import canonical_ticker
from app.backend.services.auth_service import get_user_from_token

logger = logging.getLogger(__name__)

#: Every run -- research and every pipeline phase -- is on Qwen (owner, 2026-11-28: the landing-page
#: Qwen/Anthropic toggle is removed). The server PINS the model: a `model` in the request body is shape-checked for
#: old clients and otherwise ignored, so no client (or stale bundle defaulting to Claude) can start an Anthropic run.
#: RUN_MODEL is the owner's rollback lever.
_DEFAULT_RUN_MODEL = "qwen3.8-flash"


def _run_model() -> str:
    return (os.environ.get("RUN_MODEL") or "").strip() or _DEFAULT_RUN_MODEL


# ── Per-ticker deduplication: one pipeline at a time per ticker ──────────────
@dataclass(eq=False)
class _InFlightSlot:
    """One in-process run holding a ticker's dedup slot.

    Identity matters: a run releases the slot only while it still holds THIS
    object, so a cancel-then-resubmit (run B claims the ticker while run A is
    still unwinding) can never have A's cleanup remove B's slot.
    """
    run_id: str
    user_id: Optional[int] = None
    model_name: Optional[str] = None
    event: asyncio.Event = field(default_factory=asyncio.Event)


_in_flight: dict[str, _InFlightSlot] = {}
_in_flight_lock: asyncio.Lock = asyncio.Lock()

# Owner of each queue-mode run this process enqueued (run_id -> user_id), so a
# cancel can be ownership-checked before the worker's first checkpoint row
# exists. Bounded; the web_runs row is the fallback source.
_queue_run_owners: dict[str, Optional[int]] = {}
_QUEUE_RUN_OWNERS_MAX = 500


async def _scoped_cached_run(ticker: str, within_minutes: int,
                             user_id: Optional[int],
                             model_name: Optional[str]) -> Optional[dict]:
    """get_cached_run off the event loop, scoped to caller + provider family."""
    return await asyncio.to_thread(functools.partial(
        analysis_service.get_cached_run, ticker,
        within_minutes=within_minutes, user_id=user_id, model_name=model_name,
    ))

# ── Global pipeline cap: at most 5 concurrent pipelines ──────────────────────
_pipeline_semaphore: asyncio.Semaphore = asyncio.Semaphore(5)

# ── Live phase status per ticker (read-only endpoint for reconnecting clients) ─
# Stores ALL phases per ticker so reconnecting clients can rebuild the full
# progress bar, not just the current phase.
_live_phases: dict[str, dict] = {}       # ticker → latest progress event dict
_live_phase_maps: dict[str, dict] = {}   # ticker → {phase_name: event_dict, ...}

# ── Load .env.local once at import time so FMP_API_KEY and others are available
# for the standalone endpoints (news, financials, intelligence) that run outside
# the pipeline thread and don't benefit from analysis_service's loader.
def _load_env_local() -> None:
    """Load .env.local from the project root into os.environ (always overrides process env).

    No-op under pytest: tests/conftest.py strips the API keys so the suite
    cannot reach a live provider, and loading with override=True hands them
    straight back for every test that runs afterwards.
    """
    import sys as _sys
    if os.environ.get("PYTEST_CURRENT_TEST") or "pytest" in _sys.modules:
        return
    project_root = Path(__file__).parent.parent.parent.parent
    env_file = project_root / ".env.local"
    if not env_file.exists():
        return
    try:
        from dotenv import load_dotenv
        load_dotenv(env_file, override=True)   # .env.local wins over process env (e.g. Claude Code settings)
    except ImportError:
        # dotenv not installed — parse manually
        for line in env_file.read_text(encoding="utf-8").splitlines():
            line = line.strip()
            if line and not line.startswith("#") and "=" in line:
                k, _, v = line.partition("=")
                k = k.strip()
                if k:
                    os.environ[k] = v.strip().strip('"').strip("'")

_load_env_local()


def _get_fmp_key() -> str:
    """Return FMP_API_KEY, re-loading .env.local if needed."""
    key = os.environ.get("FMP_API_KEY", "")
    if not key:
        _load_env_local()
        key = os.environ.get("FMP_API_KEY", "")
    return key

router = APIRouter(prefix="/analysis")


def _get_user_id(request: Request, db: Session) -> Optional[int]:
    """Extract user_id from Bearer token if present. Returns None for unauthenticated requests."""
    auth = request.headers.get("Authorization", "")
    if auth.startswith("Bearer "):
        token = auth[7:]
        user = get_user_from_token(token, db)
        return user.id if user else None
    return None


def _get_user(request: Request, db: Session):
    """Resolve the calling User (or None) — like _get_user_id but returns
    the full row so callers can read role / pipeline-limit columns."""
    auth = request.headers.get("Authorization", "")
    if auth.startswith("Bearer "):
        return get_user_from_token(auth[7:], db)
    return None


def _is_admin_user(user) -> bool:
    return user is not None and str(getattr(user, "role", "") or "").lower() == "admin"


def _require_run_writer(run_id: str, request: Request, db: Session):
    """Security review 2026-12-09 (B2): a change that every reader of a run sees (an estimate override, regenerated
    PM text) is for the run's owner; a system run (user_id NULL, the covered universe) only for an admin. Returns the
    caller. 401 signed out, 404 unknown run, 403 otherwise."""
    user = _get_user(request, db)
    if user is None:
        raise HTTPException(status_code=401, detail="Sign in to change estimates")
    meta = analysis_service.get_run_meta(run_id)
    if meta is None:
        raise HTTPException(status_code=404, detail="Run not found")
    if _is_admin_user(user) or (meta["user_id"] is not None and meta["user_id"] == user.id):
        return user
    raise HTTPException(status_code=403, detail="Only the run's owner can change its estimates; "
                                                "run your own analysis to set estimates")


def _inprocess_fallback_enabled() -> bool:
    """ANALYSIS_INPROCESS_FALLBACK (default on): when queue mode is on but enqueueing failed, run in the web process."""
    return os.environ.get("ANALYSIS_INPROCESS_FALLBACK", "on").strip().lower() not in ("0", "off", "false", "no")


async def _shed_if_saturated() -> None:
    """503 + Retry-After when ANALYSIS_QUEUE_SHED_AT customer jobs are already waiting for a worker. No-op when the
    threshold is 0 (default), queue mode is off, or Redis errors."""
    from app.backend.services import queue_client
    limit = queue_client.shed_threshold()
    if limit <= 0:
        return
    try:
        if not await queue_client.queue_mode_enabled():
            return
        backlog = await queue_client.queue_backlog()
    except Exception as exc:                                # noqa: BLE001
        logger.warning("load shedding check failed (%s) -- allowing the run", exc)
        return
    if backlog.get("due_customer", 0) >= limit:
        raise HTTPException(
            status_code=503,
            detail=("Analyses are in high demand right now and yours would wait too long to start. "
                    "No credit was used -- please try again in a few minutes."),
            headers={"Retry-After": "300"},
        )


# ── POST /analysis/run ────────────────────────────────────────────────────────

def _analysis_slot_ttl() -> int:
    """ANALYSIS_SLOT_SAFETY_TTL_S (default 5700 = 30 min queue + 60 min job + 5): the per-user concurrency slot is
    released when the run ends (owner, 2026-12-09); this only frees the slot of a run that crashed without releasing."""
    try:
        return max(300, int(os.environ.get("ANALYSIS_SLOT_SAFETY_TTL_S", "5700") or 5700))
    except (TypeError, ValueError):
        return 5700


async def _release_when_done(gen, lease):
    """Stream `gen`, then free the caller's concurrency slot however the stream ends (a waiter joining someone else's
    run holds a slot only while it waits)."""
    from app.backend.services import rate_limiter
    try:
        async for chunk in gen:
            yield chunk
    finally:
        await rate_limiter.release(lease)


@router.post("/run")
async def run_analysis(body: dict, request: Request, db: Session = Depends(get_db)):
    """POST /analysis/run -- see _run_analysis. Owner, 2026-12-09: the per-user concurrency slot taken inside is
    freed when the run ends. Any path that returns or raises WITHOUT handing the slot to a run or a stream
    (cached replay, 409, 503, an error before the run starts) frees it here."""
    box: dict = {}
    try:
        resp = await _run_analysis(body, request, db, box)
    except BaseException:
        if box.get("lease") is not None and not box.get("owned"):
            from app.backend.services import rate_limiter
            await rate_limiter.release(box["lease"])
        raise
    if box.get("lease") is not None and not box.get("owned"):
        from app.backend.services import rate_limiter
        await rate_limiter.release(box["lease"])
    return resp


async def _run_analysis(body: dict, request: Request, db: Session, box: dict):
    """
    Start a full 10-phase pipeline run for a ticker.
    Returns a text/event-stream SSE response with:
      event: start
      event: progress  (repeated)
      event: heartbeat (keepalive, every 60 s of silence)
      event: complete  {run_id, ticker}
      event: error     {error}
    """
    # Shape-check the input BEFORE anything else (cache lookup, rate limit,
    # run start): `AAPL;DROP`, `../../ETC`, NUL bytes, 50-char and full-width
    # strings used to pass, and a non-string ticker raised a 500.
    if not isinstance(body, dict):
        raise HTTPException(status_code=422, detail="request body must be an object")
    _raw_ticker = validate_ticker_input(body.get("ticker"))
    validate_model_input(body.get("model"), _DEFAULT_RUN_MODEL)   # shape check only; the server picks the model
    model_name = _run_model()
    # Normalise HK/SG tickers to their canonical form so the routing cache
    # and web_runs DB always see a consistent key regardless of input format.
    ticker = canonical_ticker(_raw_ticker)
    # M2 Track E: the investor committee is decommissioned — runs are
    # per-ticker with no agent selection. A legacy "agents" body key from
    # older frontends is silently ignored.

    if not ticker:
        raise HTTPException(status_code=422, detail="ticker is required")

    # ── Extract authenticated user (optional — unauthenticated runs stored with NULL user_id)
    _caller = _get_user(request, db)
    user_id = _caller.id if _caller else None

    # ── Market development (owner, 2026-11-28): an ask_id folds a VERIFIED development from POST /analysis/ask into
    # this run. Checked against the server's stored ask (owner, verified, unused, < 24 h, ticker affected) before
    # credits; bound to the run id once one exists. Such a run always runs fresh: no cached replay, no joining
    # someone else's in-flight run.
    _ask_id = None
    if body.get("ask_id") is not None:
        from app.backend.services import market_ask as _ma
        try:
            await asyncio.to_thread(_ma.check_bindable, body.get("ask_id"), _caller, ticker)
        except _ma.AskError as _ae:
            raise HTTPException(status_code=_ae.status, detail=_ae.detail)
        _ask_id = body.get("ask_id")

    # ── Cache check (fast path, no lock) ─────────────────────────────────────
    # Scoped to (ticker, caller, provider family): another user's run would
    # 404 on get_run_result's ownership check, and the other provider's run is
    # not what the Qwen/Anthropic toggle asked for.
    cached = None if _ask_id else await _scoped_cached_run(ticker, 30, user_id, model_name)
    if cached:
        async def cached_event_generator():
            yield f"event: start\ndata: {json.dumps({'ticker': ticker, 'model': model_name})}\n\n"
            yield (
                f"event: cached\ndata: "
                f"{json.dumps({'run_id': cached['run_id'], 'ticker': ticker, 'run_at': cached['run_at']})}\n\n"
            )
        return StreamingResponse(
            cached_event_generator(),
            media_type="text/event-stream",
            headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
        )

    # ── Load shedding (readiness item 5; ANALYSIS_QUEUE_SHED_AT, default 0 = off): with that many customers' runs
    # already due and unclaimed, a new run could only sit in the queue until it expires -- say so now, before any
    # credit is reserved, instead of after 30 minutes. Admins are never refused. Fails open.
    if not _is_admin_user(_caller):
        await _shed_if_saturated()

    # ── Plan credits (pricing 2026-11-28) — after the cache fast path, so a
    # cached replay is free. Shadow-recorded until BILLING_ENFORCED; then a
    # plan limit fails CLOSED, unlike the capacity guards below.
    from app.backend.services import billing as _billing
    try:
        await asyncio.to_thread(_billing.reserve_run, _caller, ticker, None, model_name)
    except _billing.LimitReached as _lr:
        raise HTTPException(status_code=402, detail=_lr.detail)

    # ── Per-user rate limits (Phase 3c) — checked after the cache fast path
    # so cached replays don't consume quota. Counts only real pipeline
    # starts; enforced in-process while Redis is absent (B6, 2026-12-09).
    # Owner, 2026-12-09: the concurrency slot is RELEASED when the run ends (success, failure, cancel, queue expiry);
    # the TTL only covers a run that crashed without releasing. The lease is handed to the run below (box["owned"]).
    from app.backend.services import rate_limiter
    _lease = await rate_limiter.check_limits(
        user=_caller, scope="analysis",
        daily_limit=_caller.daily_pipeline_limit if _caller else None,
        concurrent_limit=(await asyncio.to_thread(_billing.concurrent_limit, _caller)) if _caller else None,
        slot_ttl_seconds=_analysis_slot_ttl(),
        retry_after_s=60,
    )
    box["lease"] = _lease

    # ── Queue mode (Phase 2d): Redis available → execute in the arq worker ──
    # Progress streams back over progress_bus (Redis pub/sub); the runner's
    # run_id is minted here so clients can subscribe before the job starts.
    # Falls through to the in-process path below when Redis is unavailable or
    # enqueueing fails, so behaviour is unchanged until the Redis addon exists.
    from app.backend.services import queue_client
    if await queue_client.queue_mode_enabled():
        try:
            _q_api_keys = await asyncio.to_thread(ApiKeyService(db).get_api_keys_dict, user_id)
            _queued = await _start_queue_run(
                ticker, model_name, user_id, _q_api_keys, ask_id=_ask_id, lease_box=box
            )
        except HTTPException:
            raise
        except Exception as exc:
            logger.warning("queue mode unavailable (%s) — in-process fallback", exc)
            _queued = None
        if _queued is not None:
            return _queued
        # Readiness item 5: with queue mode ON, a failure here used to run the full pipeline inside the WEB process
        # (outside admission and the worker cap) -- under load, every transient error becomes a web-side pipeline.
        # ANALYSIS_INPROCESS_FALLBACK=off answers 503 instead; default on keeps the old behaviour.
        if not _inprocess_fallback_enabled():
            raise HTTPException(status_code=503, headers={"Retry-After": "60"},
                                detail="The analysis service is briefly unavailable; please try again in a minute. "
                                       "The credit held for this run is returned automatically within the hour.")

    # ── Dedup lock: prevent duplicate pipelines for the same ticker ──────────
    # Uses a per-ticker asyncio.Event so that concurrent requests for the
    # same analysis wait for the first pipeline to finish, then reuse its
    # cached result instead of launching N identical pipelines.
    _dedup_key = ticker
    _wait_slot: _InFlightSlot | None = None
    _run_slot: _InFlightSlot | None = None
    _cached_in_lock: dict | None = None

    async with _in_flight_lock:
        # Re-check inside the lock to close the TOCTOU gap (another request may
        # have finished the pipeline between our fast-path check and here).
        _cached_in_lock = None if _ask_id else await _scoped_cached_run(ticker, 30, user_id, model_name)
        if not _cached_in_lock:
            if _dedup_key in _in_flight and _ask_id:
                raise HTTPException(status_code=409, detail=_ASK_BUSY.format(t=ticker))
            if _dedup_key in _in_flight:
                # A pipeline for this ticker is already running —
                # grab its slot so we can wait for it.
                _wait_slot = _in_flight[_dedup_key]
            else:
                # We are the first — claim the dedup slot. The run id is
                # minted HERE (not inside the pipeline) so a cancel can target
                # exactly this run from the moment the slot exists.
                _run_slot = _InFlightSlot(run_id=str(uuid.uuid4()),
                                          user_id=user_id, model_name=model_name)
                _in_flight[_dedup_key] = _run_slot

    if _run_slot is not None and _ask_id:
        from app.backend.services import market_ask as _ma
        if not await asyncio.to_thread(_ma.bind_run, _ask_id, ticker, _run_slot.run_id):
            async with _in_flight_lock:
                if _in_flight.get(_dedup_key) is _run_slot:
                    _in_flight.pop(_dedup_key, None)
            raise HTTPException(status_code=409, detail="This question has already updated an analysis.")

    if _cached_in_lock:
        async def cached_in_lock_generator():
            yield f"event: start\ndata: {json.dumps({'ticker': ticker, 'model': model_name})}\n\n"
            yield (
                f"event: cached\ndata: "
                f"{json.dumps({'run_id': _cached_in_lock['run_id'], 'ticker': ticker, 'run_at': _cached_in_lock['run_at']})}\n\n"
            )
        return StreamingResponse(
            cached_in_lock_generator(),
            media_type="text/event-stream",
            headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
        )

    if _wait_slot is not None:
        # Waiter path: another request for the same ticker is already in-flight.
        # Wait up to 15 min for it to finish, polling every 30s.  If it finishes
        # successfully we reuse its cached result.  If it fails or times out we
        # tell the client to retry — this cleans up the stale dedup entry so the
        # NEXT request becomes the runner instead of also waiting on a dead event.
        _wait_event = _wait_slot.event
        # A run started by another account or on the other provider cannot be
        # handed to this caller (ownership / provider scope), so when it ends
        # this caller has to start its own.
        _same_scope = (
            _wait_slot.user_id == user_id
            and analysis_service.provider_family(_wait_slot.model_name)
            == analysis_service.provider_family(model_name)
        )

        async def waiting_generator():
            yield f"event: start\ndata: {json.dumps({'ticker': ticker, 'model': model_name, 'total_done_phases': 0})}\n\n"
            _wait_msg = "Analysis already in progress for " + ticker + " \u2014 awaiting result\u2026"
            yield f"event: progress\ndata: {json.dumps({'phase': 'pipeline_queued', 'status': 'running', 'summary': _wait_msg})}\n\n"
            _total_waited = 0
            _MAX_WAIT = 900  # 15 min — deep research + valuation can take 10-12 min
            _orphaned = False
            while _total_waited < _MAX_WAIT:
                try:
                    await asyncio.wait_for(_wait_event.wait(), timeout=30.0)
                    break
                except asyncio.TimeoutError:
                    _total_waited += 30
                    # Check if the dedup slot was orphaned (runner crashed/restarted
                    # or uvicorn reload wiped the in-memory dict)
                    async with _in_flight_lock:
                        if _in_flight.get(_dedup_key) is not _wait_slot:
                            _orphaned = True
                            break
                    yield "event: heartbeat\ndata: {}\n\n"
            else:
                # Timeout exhausted — force-clean the stale dedup entry so ALL
                # subsequent requests can become runners instead of also waiting.
                # Only if it is still the slot we waited on: a newer run's slot
                # is not stale.
                async with _in_flight_lock:
                    if _in_flight.get(_dedup_key) is _wait_slot:
                        _in_flight.pop(_dedup_key, None)
                yield f"event: error\ndata: {json.dumps({'error': 'Timed out waiting for in-progress analysis (15 min). The next request will start a fresh run.'})}\n\n"
                return

            # Runner finished (event was set) or was orphaned — check for cached result
            _result = await _scoped_cached_run(ticker, 5, user_id, model_name)
            if _result:
                yield (
                    f"event: cached\ndata: "
                    f"{json.dumps({'run_id': _result['run_id'], 'ticker': ticker, 'run_at': _result['run_at']})}\n\n"
                )
            elif not _same_scope:
                _msg = ("Another analysis of " + ticker + " has just finished"
                        " — please retry to start your own run.")
                yield f"event: error\ndata: {json.dumps({'error': _msg})}\n\n"
            else:
                # Runner failed or produced no result — tell client to retry.
                # The dedup slot is already cleaned up by the runner's finally block.
                _reason = "Previous analysis was orphaned" if _orphaned else "Previous analysis failed"
                yield f"event: error\ndata: {json.dumps({'error': _reason + ' — please retry to start a fresh run.'})}\n\n"
        box["owned"] = True                                 # the waiter's slot is freed when its stream ends
        return StreamingResponse(
            _release_when_done(waiting_generator(), box.get("lease")),
            media_type="text/event-stream",
            headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
        )

    # ── Runner path: we hold the dedup slot, proceed with the pipeline ────────
    # Load API keys from DB — the caller's own keys override globals (3e)
    try:
        api_keys = await asyncio.to_thread(ApiKeyService(db).get_api_keys_dict, user_id)
    except Exception:
        # The generator (whose finally releases the slot) never starts, so
        # release it here or the ticker stays blocked for this process's life.
        async with _in_flight_lock:
            if _in_flight.get(_dedup_key) is _run_slot:
                _in_flight.pop(_dedup_key, None)
        _run_slot.event.set()
        raise internal_error(logger, "run_analysis api-key load")
    _run_id = _run_slot.run_id
    # The run owns the caller's concurrency slot from here: _run()'s finally frees it (success, failure, cancel).
    await rate_limiter.bind_run(_run_id, box.get("lease"))
    box["owned"] = True
    # A fresh phase map for this run: the previous run's map (and its
    # pipeline_complete marker) must not bleed into this one's status.
    _live_phases.pop(ticker.upper(), None)
    _live_phase_maps[ticker.upper()] = {}

    async def event_generator():
        result_container: dict = {}
        error_container: dict = {}
        phase_events: asyncio.Queue = asyncio.Queue()

        # Always-terminal phases of the fixed pipeline (committee decommissioned,
        # M2 Track E — no investor-agents synthetic event).
        # Fixed breakdown (16) — phases that actually fire a terminal status in
        # the WEB pipeline (the old 20 counted seven CLI-only "system" phases —
        # fundamentals/growth_agent/news_sentiment/sentiment/technicals/
        # valuation/advanced_portfolio_manager — that never emit here, which
        # capped an honest run's bar at ~65%):
        #   Pipeline "✓" (9):  macro_regime_classifier, strategic_router, intelligence_agents,
        #                       deep_research_agent, industry_specialist, dcf_engine,
        #                       phase7_complete, advanced_risk_manager, portfolio_manager
        #   Memory terminal (1): archive_cache ("✓ Research memory checked", M2 progress fix)
        #   Other terminal (6): edgar_hkex_resolver, power_law_agent, value_trap_agent,
        #                       data_router, deep_research ("Cache HIT…" on reuse runs),
        #                       sector_card (conditional — bar tolerates firing above this)
        _FIXED_DONE_COUNT = 16
        _total_done = _FIXED_DONE_COUNT
        yield f"event: start\ndata: {json.dumps({'ticker': ticker, 'model': model_name, 'total_done_phases': _total_done})}\n\n"

        def _on_phase_sync(
            phase: str,
            status: str,
            summary: str,
            reasoning: str = "",
            ticker: str | None = None,
            timestamp: str | None = None,
            partial_data: dict | None = None,
        ):
            """Called from within run_analysis_pipeline (async context)."""
            try:
                event: dict = {"phase": phase, "status": status, "summary": summary}
                if reasoning:
                    event["reasoning"] = reasoning
                if ticker:
                    event["ticker"] = ticker
                if timestamp:
                    event["timestamp"] = timestamp
                if partial_data:
                    event["partial_data"] = partial_data
                phase_events.put_nowait(event)
                # A cancelled run still unwinding must not write into the
                # live state of the run that has since claimed this ticker.
                if _in_flight.get(_dedup_key) is not _run_slot:
                    return
                # Store latest phase for read-only status endpoint
                _tk = ticker.upper() if ticker else ""
                _phase_event = {
                    "phase": phase, "status": status, "summary": summary,
                    "timestamp": timestamp or "",
                }
                _live_phases[_tk] = _phase_event
                # Accumulate all phases so reconnecting clients can rebuild progress bar
                if _tk not in _live_phase_maps:
                    _live_phase_maps[_tk] = {}
                _live_phase_maps[_tk][phase] = _phase_event
            except Exception:
                pass

        async def _run():
            try:
                async with _pipeline_semaphore:
                    run_id, result = await analysis_service.run_analysis_pipeline(
                        ticker=ticker,
                        model_name=model_name,
                        api_keys=api_keys,
                        on_phase=_on_phase_sync,
                        user_id=user_id,
                        run_id=_run_id,
                    )
                result_container["run_id"] = run_id
                result_container["result"] = result
            except Exception as exc:
                # The pipeline's RuntimeError carries the worker traceback;
                # log it, send the client only the first line.
                logger.warning("analysis run %s (%s) failed: %s", _run_id, ticker, exc)
                _first = (str(exc).strip().splitlines() or ["Analysis failed"])[0]
                error_container["error"] = _first[:300]
            finally:
                # Release the dedup slot and wake any waiters BEFORE signalling
                # __pipeline_done__ so waiters can fetch the result while this
                # SSE stream is still closing. Only OUR slot: after a cancel a
                # resubmitted run may already hold this ticker.
                async with _in_flight_lock:
                    _superseded = (_dedup_key in _in_flight
                                   and _in_flight[_dedup_key] is not _run_slot)
                    if not _superseded:
                        _in_flight.pop(_dedup_key, None)

                # Write a synthetic "pipeline_complete" phase marker so reconnecting
                # clients can detect completion even if the DB write hasn't landed yet.
                # This stays in _live_phases for 120s before normal cleanup.
                # Skipped when superseded: the live state is the newer run's.
                if not _superseded:
                    _tk_done = ticker.upper()
                    _completion_marker = {
                        "phase": "pipeline_complete",
                        "status": "done",
                        "summary": f"Run completed: {result_container.get('run_id', '')}",
                        "timestamp": datetime.utcnow().isoformat() + "Z",
                        "run_id": result_container.get("run_id", ""),
                        "completed": True,
                    }
                    _live_phases[_tk_done] = _completion_marker
                    _done_map = _live_phase_maps.setdefault(_tk_done, {})
                    _done_map["pipeline_complete"] = _completion_marker

                    # Delayed cleanup — give clients 2 min to poll and see
                    # completion. Pops only this run's state, never a newer
                    # run's that started inside the window.
                    async def _delayed_cleanup():
                        await asyncio.sleep(120)
                        if _live_phases.get(_tk_done) is _completion_marker:
                            _live_phases.pop(_tk_done, None)
                        if _live_phase_maps.get(_tk_done) is _done_map:
                            _live_phase_maps.pop(_tk_done, None)
                    asyncio.create_task(_delayed_cleanup())

                _run_slot.event.set()
                await rate_limiter.release_run(_run_id)     # owner 2026-12-09: free the user's concurrency slot
                await phase_events.put(
                    {"phase": "__pipeline_done__", "status": "done", "summary": ""}
                )

        pipeline_task = asyncio.create_task(_run())

        # Same 30-min cap as queue mode (_QUEUE_STREAM_DEADLINE): without it
        # a hung in-process run keeps this stream heartbeating forever and
        # the client never sees an error. On expiry the pipeline task keeps
        # running in the background (its result still lands in history) and
        # the in-process dedup slot is released by _run()'s finally block.
        _loop = asyncio.get_event_loop()
        _stream_deadline = _loop.time() + _QUEUE_STREAM_DEADLINE
        while True:
            try:
                event = await asyncio.wait_for(phase_events.get(), timeout=60.0)
            except asyncio.TimeoutError:
                if _loop.time() > _stream_deadline:
                    yield (
                        f"event: error\ndata: "
                        f"{json.dumps({'error': 'Timed out waiting for the analysis to complete (30 min).'})}\n\n"
                    )
                    return
                yield "event: heartbeat\ndata: {}\n\n"
                continue

            if event["phase"] == "__pipeline_done__":
                break

            yield f"event: progress\ndata: {json.dumps(event)}\n\n"

        await pipeline_task

        if error_container:
            yield f"event: error\ndata: {json.dumps({'error': error_container['error']})}\n\n"
        else:
            yield (
                f"event: complete\ndata: "
                f"{json.dumps({'run_id': result_container['run_id'], 'ticker': ticker})}\n\n"
            )

    return StreamingResponse(
        event_generator(),
        media_type="text/event-stream",
        headers={
            "Cache-Control": "no-cache",
            "X-Accel-Buffering": "no",
        },
    )


# ── Queue-mode execution (Phase 2d) ──────────────────────────────────────────
# With Redis available the pipeline runs in the arq worker and the SSE stream
# is sourced from progress_bus (Redis pub/sub + replay buffer) instead of an
# in-process asyncio.Queue. The dedup slot lives in Redis (SETNX) so it works
# across replicas. Waiters subscribe to the RUNNER'S bus channel and receive
# the full replayed progress history.

# Terminal phases of the fixed pipeline breakdown (mirrors event_generator).
_FIXED_DONE_COUNT = 16
# 30-min cap on a CLIENT STREAM. The worker job_timeout is 60 min, so a
# long run keeps running after this fires — but the client is released with
# an error instead of heartbeating forever (and can pick the run up from
# history). Applies to both the queue-mode stream and the in-process stream.
_QUEUE_STREAM_DEADLINE = 1800
#: seconds between queue-position checks while a customer's job waits for a worker (readiness item 5)
_QUEUE_POSITION_POLL_S = 15.0


_ASK_BUSY = ("An analysis of {t} is running right now. Once it finishes, ask again to fold this development "
             "into the new report.")


async def _start_queue_run(
    ticker: str,
    model_name: str,
    user_id: Optional[int],
    api_keys: dict,
    ask_id: Optional[str] = None,
    lease_box: Optional[dict] = None,
):
    """Claim the distributed dedup slot and enqueue the pipeline.

    Returns a StreamingResponse (runner or waiter flavour), or None when the
    caller should fall back to the in-process path (claim lost to a race with
    no readable holder, or the enqueue itself failed).

    lease_box (owner, 2026-12-09): {"lease": SlotLease | None}. A runner binds the lease to its run id (freed by the
    worker's finally, the stream's terminal event or the never-started cleanup -- whichever comes first); a waiter
    frees it when its stream ends. Either way lease_box["owned"] is set; on None / raise the caller still owns it.
    """
    from app.backend.services import queue_client, rate_limiter
    _lease = (lease_box or {}).get("lease")

    # Canonical key construction — MUST match the worker-side release in
    # worker.run_analysis_pipeline_task (queue_client.build_dedup_key).
    dedup_key = queue_client.build_dedup_key(ticker)

    run_id = str(uuid.uuid4())
    is_runner = await queue_client.claim_run(dedup_key, run_id)
    if not is_runner:
        runner_id = await queue_client.get_runner_run_id(dedup_key)
        if runner_id is None:
            # Slot expired between our failed SETNX and GET — try to reclaim.
            run_id = str(uuid.uuid4())
            is_runner = await queue_client.claim_run(dedup_key, run_id)
            if not is_runner:
                runner_id = await queue_client.get_runner_run_id(dedup_key)
        if not is_runner:
            if not runner_id:
                return None  # neither claim nor read worked — fall back
            if ask_id:
                raise HTTPException(status_code=409, detail=_ASK_BUSY.format(t=ticker))
            if lease_box is not None:
                lease_box["owned"] = True
            return StreamingResponse(
                _release_when_done(_queue_stream_generator(runner_id, ticker, model_name, waiter=True,
                                                           user_id=user_id), _lease),
                media_type="text/event-stream",
                headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
            )

    if ask_id:
        from app.backend.services import market_ask as _ma
        if not await asyncio.to_thread(_ma.bind_run, ask_id, ticker, run_id):
            await queue_client.release_run(dedup_key)
            raise HTTPException(status_code=409, detail="This question has already updated an analysis.")

    try:
        await queue_client.enqueue_analysis(
            ticker=ticker,
            model_name=model_name,
            api_keys=api_keys,
            user_id=user_id,
            run_id=run_id,
        )
    except Exception as exc:
        logger.warning("enqueue failed (%s) — falling back to in-process run", exc)
        await queue_client.release_run(dedup_key)
        return None

    # The run owns the caller's concurrency slot from here (owner, 2026-12-09).
    await rate_limiter.bind_run(run_id, _lease)
    if lease_box is not None:
        lease_box["owned"] = True

    _queue_run_owners[run_id] = user_id
    while len(_queue_run_owners) > _QUEUE_RUN_OWNERS_MAX:
        _queue_run_owners.pop(next(iter(_queue_run_owners)))

    return StreamingResponse(
        _queue_stream_generator(run_id, ticker, model_name, waiter=False,
                                user_id=user_id),
        media_type="text/event-stream",
        headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
    )


async def _queue_stream_generator(
    run_id: str,
    ticker: str,
    model_name: str,
    waiter: bool,
    user_id: Optional[int] = None,
):
    """SSE stream sourced from progress_bus. Emits the same event contract as
    the in-process path: start / progress / heartbeat / cached / complete / error."""

    if waiter:
        yield (
            f"event: start\ndata: "
            f"{json.dumps({'ticker': ticker, 'model': model_name, 'total_done_phases': 0})}\n\n"
        )
        _wait_msg = "Analysis already in progress for " + ticker + " — awaiting result…"
        yield (
            f"event: progress\ndata: "
            f"{json.dumps({'phase': 'pipeline_queued', 'status': 'running', 'summary': _wait_msg})}\n\n"
        )
    else:
        total_done = _FIXED_DONE_COUNT
        yield (
            f"event: start\ndata: "
            f"{json.dumps({'ticker': ticker, 'model': model_name, 'total_done_phases': total_done})}\n\n"
        )

    loop = asyncio.get_event_loop()
    deadline = loop.time() + _QUEUE_STREAM_DEADLINE
    stream = progress_bus.iter_events(run_id)
    # Readiness item 5: until the worker's first event, the job is still in the arq queue. Poll its place every
    # _QUEUE_POSITION_POLL_S and show it (the admission line already does this once a worker holds the job), and if it
    # never starts by the deadline take it out and free the ticker's dedup slot (a job that expires unclaimed never
    # reaches the worker's release, so the next request for the ticker would wait on it for 65 min).
    _from_queue = queue_client_job_id = None
    if not waiter:
        from app.backend.services import queue_client as _qc
        _from_queue = _qc
        queue_client_job_id = f"analysis:{run_id}"
    # One pending read of the stream, kept across timeouts. asyncio.wait_for(stream.__anext__()) CANCELS the read on a
    # timeout, which closes the async generator -- the next read raised StopAsyncIteration and the SSE ended with no
    # terminal event after the first 60 s of silence (e.g. a job waiting for a worker). Found in readiness item 5.
    _pending: list = [None]

    async def _next_event(timeout: float):
        if _pending[0] is None:
            _pending[0] = asyncio.ensure_future(stream.__anext__())
        done, _ = await asyncio.wait({_pending[0]}, timeout=timeout)
        if not done:
            raise asyncio.TimeoutError
        task, _pending[0] = _pending[0], None
        return task.result()                                # StopAsyncIteration when the stream ended

    started = waiter
    last_pos = None
    try:
        while True:
            try:
                event = await _next_event(60.0 if started else _QUEUE_POSITION_POLL_S)
            except asyncio.TimeoutError:
                if loop.time() > deadline:
                    if not started and _from_queue is not None:
                        if await _from_queue.abandon_unstarted(queue_client_job_id,
                                                               _from_queue.build_dedup_key(ticker), run_id):
                            # Removed before any worker took it: the run is over, free the user's slot. (If a
                            # worker took it meanwhile, its finally frees the slot instead.)
                            from app.backend.services import rate_limiter as _rl
                            await _rl.release_run(run_id)
                        _busy = ("The analysis service is busy and your run did not start within 30 minutes. "
                                 "Please try again shortly.")
                        yield f"event: error\ndata: {json.dumps({'error': _busy})}\n\n"
                        return
                    yield (
                        f"event: error\ndata: "
                        f"{json.dumps({'error': 'Timed out waiting for the analysis worker (30 min).'})}\n\n"
                    )
                    return
                if not started and _from_queue is not None:
                    pos = await _from_queue.job_position(queue_client_job_id)
                    if pos is not None and pos != last_pos:
                        last_pos = pos
                        _ahead = "analysis" if pos == 1 else "analyses"
                        yield (f"event: progress\ndata: " + json.dumps({
                            "phase": "pipeline_queued", "status": "running",
                            "summary": (f"Waiting for a free analyst: {pos} {_ahead} ahead of yours" if pos
                                        else "Starting shortly: yours is next in line"),
                            "queue_position": pos}) + "\n\n")
                        continue
                yield "event: heartbeat\ndata: {}\n\n"
                continue
            except StopAsyncIteration:
                break
            started = True

            if event.get("completed") and not waiter:
                # Owner, 2026-12-09: the run ended -- free the user's concurrency slot. The worker's finally does
                # the same; release_run takes the lease once, so whichever is first frees it. This one also covers
                # a slot the web's in-process fallback took (B6), which the worker process cannot see.
                from app.backend.services import rate_limiter as _rl
                await _rl.release_run(run_id)

            if event.get("completed"):
                if event.get("phase") == "pipeline_error" or event.get("status") == "error":
                    yield (
                        f"event: error\ndata: "
                        f"{json.dumps({'error': event.get('summary', 'Analysis failed')})}\n\n"
                    )
                elif waiter:
                    # Match the in-process waiter contract: hand back the cached run
                    # -- scoped to this caller and provider family.
                    cached = await _scoped_cached_run(ticker, 5, user_id, model_name)
                    if cached:
                        yield (
                            f"event: cached\ndata: "
                            f"{json.dumps({'run_id': cached['run_id'], 'ticker': ticker, 'run_at': cached['run_at']})}\n\n"
                        )
                    elif not await _run_in_scope(run_id, user_id, model_name):
                        # The runner's run belongs to another account or provider:
                        # handing back its id would 404 (or show the wrong model).
                        _msg = ("Another analysis of " + ticker + " has just finished"
                                " — please retry to start your own run.")
                        yield f"event: error\ndata: {json.dumps({'error': _msg})}\n\n"
                    else:
                        yield (
                            f"event: complete\ndata: "
                            f"{json.dumps({'run_id': run_id, 'ticker': ticker})}\n\n"
                        )
                else:
                    yield (
                        f"event: complete\ndata: "
                        f"{json.dumps({'run_id': run_id, 'ticker': ticker})}\n\n"
                    )
                return
            yield f"event: progress\ndata: {json.dumps(event)}\n\n"
    finally:
        if _pending[0] is not None and not _pending[0].done():
            _pending[0].cancel()
        try:
            await stream.aclose()
        except Exception:                                   # noqa: BLE001
            pass


async def _run_in_scope(run_id: str, user_id: Optional[int],
                        model_name: Optional[str]) -> bool:
    """Whether *run_id* may be handed to this caller as their result.

    Unknown runs (no web_runs row yet, DB unreadable) keep the legacy
    behaviour (True); get_run_result still enforces ownership on read.
    """
    try:
        meta = await asyncio.to_thread(analysis_service.get_run_meta, run_id)
    except Exception:
        return True
    if not meta:
        return True
    owner = meta.get("user_id")
    if owner is not None and owner != user_id:
        return False
    if meta.get("model_name") and (
        analysis_service.provider_family(meta["model_name"])
        != analysis_service.provider_family(model_name)
    ):
        return False
    return True


# ── GET /analysis/runs ────────────────────────────────────────────────────────

@router.get("/runs")
async def get_runs(
    request: Request,
    ticker: Optional[str] = Query(None),
    sector: Optional[str] = Query(None),
    regime: Optional[str] = Query(None),
    action: Optional[str] = Query(None),
    outcome: Optional[str] = Query(None),
    date_from: Optional[str] = Query(None),
    date_to: Optional[str] = Query(None),
    page: int = Query(1, ge=1),
    page_size: int = Query(20, ge=1, le=100),
    db: Session = Depends(get_db),
):
    _user = _get_user(request, db)
    user_id = _user.id if _user else None
    # Privacy fix (owner, 2026-12-09): members see only their own runs. Admins keep the system / archive view.
    # Local dev with the auth gate off and no sign-in keeps the old all-runs list.
    own_only = (not _is_admin_user(_user)) and (_user is not None or auth_enforced())
    # Plan history window (pricing 2026-11-28): enforced only under BILLING_ENFORCED.
    from app.backend.services import billing as _billing
    _cut = await asyncio.to_thread(_billing.history_cutoff, _user)
    if _cut and (not date_from or date_from < _cut):
        date_from = _cut
    try:
        import functools
        return await asyncio.to_thread(
            functools.partial(
                analysis_service.get_history,
                ticker=ticker,
                sector=sector,
                regime=regime,
                action=action,
                outcome=outcome,
                date_from=date_from,
                date_to=date_to,
                page=page,
                page_size=page_size,
                user_id=user_id,
                own_only=own_only,
            )
        )
    except Exception:
        raise internal_error(logger, "get_history")


# ── Covered universe (owner, 2026-12-03, P0-1) ────────────────────────────────
# The names the system keeps a finished report on. Public (auth_gate allowlist): the Coverage page and the
# search "Ready" tag render before sign-in. Summaries only -- the report itself is read via /analysis/runs/{id}.

@router.get("/covered")
async def list_covered():
    """[{ticker, name, market, currency, run_id, run_at, rating, rating_code, target, spot, upside_pct,
    under_review, status: ready|queued|missing, refreshing}] in universe order."""
    from app.backend.services import covered_universe
    try:
        return await asyncio.to_thread(covered_universe.coverage_list)
    except Exception:
        raise internal_error(logger, "list_covered")


# ── Public methodology changelog + corrections log (trust item 6, owner 2026-12-16) ──────────────────────────
# A static file (src/data/public_changelog.json): no user data. Public (auth_gate allowlist) so the Methodology page
# reads before sign-in.

@router.get("/changelog")
async def get_changelog():
    """{entries: [{id, date, kind: method|correction, markets, title, summary, effect?, fix?, commit?}]}, newest first."""
    from src.memory import report_change
    try:
        return {"entries": await asyncio.to_thread(report_change.load_changelog)}
    except Exception:
        raise internal_error(logger, "get_changelog")


@router.get("/covered/{ticker}")
async def get_covered(ticker: str):
    """The newest system report of a covered name (any spelling: 9988, 9988.HK, 09988.HK); 404 when the name is not
    covered or has no system report yet."""
    from app.backend.services import covered_universe
    validate_ticker_input(ticker)
    try:
        row = await asyncio.to_thread(covered_universe.covered_report, ticker)
    except Exception:
        raise internal_error(logger, f"get_covered({ticker})")
    if row is None:
        raise HTTPException(status_code=404, detail="No covered report for this ticker")
    return row


# ── GET /analysis/runs/{run_id} ───────────────────────────────────────────────

def _anonymous_read_allowed(run_id: str, request: Request, user_id: Optional[int]) -> bool:
    """P0-3 (owner, 2026-12-03): a signed-out visitor may open a system report (web_runs.user_id NULL, e.g. the
    covered universe), never a user's own run. Signed-in and service callers keep get_run_result's own rule.
    With the auth gate off (local dev) nothing changes."""
    if user_id is not None or getattr(request.state, "is_service_call", False) or not auth_enforced():
        return True
    from app.backend.services import billing as _billing
    return _billing.anonymous_may_read(analysis_service.get_run_meta(run_id))


@router.get("/runs/{run_id}")
async def get_run(run_id: str, request: Request, db: Session = Depends(get_db)):
    await asyncio.to_thread(_run_in_plan_history, run_id, request, db)
    user_id = _get_user_id(request, db)
    try:
        _allowed = await asyncio.to_thread(_anonymous_read_allowed, run_id, request, user_id)
    except Exception:                                                   # noqa: BLE001
        _allowed = False                                                # fail closed for signed-out reads
    if not _allowed:
        # 404, not 401: whether a private run exists is not the visitor's business.
        raise HTTPException(status_code=404, detail="Run not found")
    try:
        result = await asyncio.to_thread(analysis_service.get_run_result, run_id, user_id=user_id)
        if result is None:
            raise HTTPException(status_code=404, detail="Run not found")
        return result
    except HTTPException:
        raise
    except Exception:
        raise internal_error(logger, f"get_run_result({run_id})")


# ── GET /analysis/runs/{run_id}/workbook ─────────────────────────────────────

@router.get("/runs/{run_id}/workbook")
async def get_run_workbook(run_id: str, request: Request, ticker: Optional[str] = None,
                           db: Session = Depends(get_db)):
    """The run's valuation as a traceable Excel workbook (live formulas).

    Same access rule as GET /runs/{run_id}: the workbook is built only from a
    run `get_run_result` returns for this user.
    """
    from fastapi.responses import Response
    from app.backend.services import workbook_export_service as wx
    from app.backend.services import billing as _billing
    try:
        await asyncio.to_thread(_billing.check_feature, _get_user(request, db), "excel_export")
    except _billing.LimitReached as _lr:
        raise HTTPException(status_code=402, detail=_lr.detail)
    await asyncio.to_thread(_run_in_plan_history, run_id, request, db)
    user_id = _get_user_id(request, db)
    result = await asyncio.to_thread(analysis_service.get_run_result, run_id, user_id=user_id)
    if result is None:
        raise HTTPException(status_code=404, detail="Run not found")
    try:
        blob, filename = await asyncio.to_thread(
            wx.build_run_workbook, {**result, "run_id": run_id},
            canonical_ticker(ticker) if ticker else None)
    except KeyError:
        raise HTTPException(status_code=404, detail="No valuation for that ticker in this run")
    except Exception:
        logger.exception("workbook export failed for %s", run_id)
        raise HTTPException(status_code=500, detail="Workbook export failed")
    return Response(
        content=blob,
        media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        headers={"Content-Disposition": f'attachment; filename="{filename}"'},
    )


# ── GET /analysis/runs/{run_id}/report.pdf ───────────────────────────────────

@router.get("/runs/{run_id}/report.pdf")
async def get_run_report_pdf(run_id: str, request: Request, ticker: Optional[str] = None,
                             db: Session = Depends(get_db)):
    """The run's investment report as a PDF (same renderer as the CLI report).

    Same access rule as GET /runs/{run_id}.
    """
    from fastapi.responses import Response
    from app.backend.services import workbook_export_service as wx
    from app.backend.services import billing as _billing
    try:
        await asyncio.to_thread(_billing.check_feature, _get_user(request, db), "pdf_export")
    except _billing.LimitReached as _lr:
        raise HTTPException(status_code=402, detail=_lr.detail)
    await asyncio.to_thread(_run_in_plan_history, run_id, request, db)
    user_id = _get_user_id(request, db)
    result = await asyncio.to_thread(analysis_service.get_run_result, run_id, user_id=user_id)
    if result is None:
        raise HTTPException(status_code=404, detail="Run not found")
    try:
        blob, filename = await asyncio.to_thread(
            wx.build_run_pdf, {**result, "run_id": run_id},
            canonical_ticker(ticker) if ticker else None)
    except KeyError:
        raise HTTPException(status_code=404, detail="No result for that ticker in this run")
    except Exception:
        logger.exception("pdf export failed for %s", run_id)
        raise HTTPException(status_code=500, detail="PDF export failed")
    return Response(content=blob, media_type="application/pdf",
                    headers={"Content-Disposition": f'attachment; filename="{filename}"'})


# ── DELETE /analysis/runs/{run_id} ───────────────────────────────────────────

@router.delete("/runs/{run_id}")
async def delete_run(run_id: str, request: Request, db: Session = Depends(get_db)):
    """Remove a run from History: a user removes only their own runs; system (covered) runs only an admin."""
    user = _get_user(request, db)
    if user is None:
        raise HTTPException(status_code=401, detail="Sign in to delete a run")
    user_id = None if _is_admin_user(user) else user.id
    try:
        deleted = await asyncio.to_thread(analysis_service.delete_run, run_id, user_id=user_id)
        if not deleted:
            raise HTTPException(status_code=404, detail="Run not found")
        return {"deleted": run_id}
    except HTTPException:
        raise
    except Exception:
        raise internal_error(logger, f"delete_run({run_id})")


# ── Dead-worker detection for /analysis/status ────────────────────────────────
#: What the polling endpoint reports when the phase map says a run is live but
#: no worker can be executing it. A distinct string, not a blank: the client
#: needs to be able to tell "finished" from "was killed" and say so.
_STATUS_CONTAINER_TERMINATED = "CONTAINER_TERMINATED_PRE_COMPLETION"

#: arq writes its own health string every `health_check_interval = 60` s
#: (worker.py:887), so `j_ongoing` can legitimately lag a job claimed
#: milliseconds ago. Two intervals is the smallest grace that cannot fire on a
#: run that has just started. MY CHOICE, not the owner's — they asked for "a
#: dead heartbeat" without naming a window.
_HEARTBEAT_GRACE_S = 120.0

#: arq's own key, already read by admin.py's /admin/diag queue section.
_ARQ_HEALTH_KEY = "arq:queue:health-check"
_J_ONGOING_RE = re.compile(r"j_ongoing=(\d+)")


async def _worker_heartbeat_dead(ticker: str, latest: dict) -> bool:
    """True when the run this phase map belongs to cannot still be executing.

    `in_progress` is inferred as `not latest.completed`, so a container killed
    mid-phase leaves the ticker reporting a live run that no process is running
    — until `_LIVE_TTL` (600 s) expires the map. That is a production incident,
    not a hypothesis: a redeploy SIGKILLed a worker 25 s into phase 4.5, the
    phase map survived with no `completed` marker, and the UI showed "Computing
    the valuation model" for over an hour while the browser polled 505 times.

    Two signals, BOTH required, because either alone is wrong:

      * **arq's health key absent/expired.** 60 s interval, 61 s TTL, so no key
        means no healthy worker is attached to this queue — the same reading
        `admin.py` already makes. Covers a worker that is gone and has not been
        replaced.
      * **`j_ongoing=0` inside that key.** Covers what the first signal cannot:
        a REDEPLOY, where the old container died and a new one is up and healthy
        — the key exists, yet it is executing nothing. This is the incident's
        actual shape, and a key-existence check alone would have missed it for
        the whole window after the replacement came up.

    The timestamp bound is what keeps this from firing on a live run: the map
    must also have gone quiet for longer than `_HEARTBEAT_GRACE_S`. It matters
    because a legitimate phase can be silent for a long time — deep research
    runs ~12 min — and silence alone is not death.

    Deliberately conservative: EVERY ambiguity resolves to "still running".
    Redis unreadable, health string unparseable, timestamp missing or naive
    (`web_runs.run_at` and `ticker_routing_cache.last_updated` are both written
    on a naive-local clock, so a naive stamp here would be unboundable rather
    than merely wrong), a run this web process is executing in-process with
    queue mode off, or `j_ongoing >= 1` — with `max_jobs = 10` another ticker's
    job keeps the count non-zero, so an orphan can hide behind a live run. That
    is a false negative by design; a false positive would tell a user their
    in-flight valuation is dead while it is still computing.

    The phase map is NOT deleted. An invariant that erases the evidence of its
    own violation cannot be audited — the map is the only record of which phase
    the container died in.
    """
    # An in-process run writes the same phase map but is not the worker's job,
    # so the worker's `j_ongoing` says nothing about it.
    async with _in_flight_lock:
        if ticker in _in_flight:
            return False

    ts = latest.get("timestamp")
    if not ts:
        return False
    try:
        when = datetime.fromisoformat(str(ts))
    except ValueError:
        return False
    if when.tzinfo is None:
        return False
    if (datetime.now(timezone.utc) - when).total_seconds() < _HEARTBEAT_GRACE_S:
        return False

    try:
        from app.backend.services import redis_client as _rc
        if not await _rc.redis_ready():
            return False
        r = await _rc.get_redis()
        if r is None:
            return False
        health = await r.get(_ARQ_HEALTH_KEY)
    except Exception as exc:                                   # noqa: BLE001
        logger.warning("heartbeat guard: Redis read failed for %s: %s", ticker, exc)
        return False

    if not health:
        # No healthy worker is consuming this queue at all.
        return True

    m = _J_ONGOING_RE.search(str(health))
    if not m:
        # arq changed its health string, or something else owns the key. The
        # guard goes inert rather than guessing — loudly, because an inert
        # guard is indistinguishable from a healthy system in the response.
        logger.warning("heartbeat guard: unparseable %s value %r — guard inert "
                       "(expected 'j_ongoing=N')", _ARQ_HEALTH_KEY, str(health)[:120])
        return False
    return int(m.group(1)) == 0


# ── GET /analysis/status/{ticker} — read-only live phase for reconnecting clients
@router.get("/status/{ticker}")
async def get_pipeline_status(ticker: str):
    """Return the latest progress phase for an in-flight pipeline run.
    Safe to call repeatedly — read-only, never triggers a new run.
    Returns null fields if no run is in progress for this ticker."""
    # MUST canonicalise: run_analysis() stores progress under the canonical
    # key ("2888" -> "02888.HK"), so looking up the raw form returned an empty
    # phase map and the client's progress bar froze mid-run with no error.
    t = canonical_ticker(ticker)
    # Queue mode (Phase 2d): the worker publishes live phases to progress_bus.
    # Consult the bus first — when a queued run is in flight this is the only
    # place its state lives. When nothing is there, fall through to the local
    # in-process dicts (the only source when Redis is absent).
    from app.backend.services import progress_bus

    bus_map = await progress_bus.get_phase_map(t)
    if bus_map:
        latest = bus_map.get("__latest__") or {}
        in_progress = not bool(latest.get("completed"))
        status = latest.get("status")
        summary = latest.get("summary")
        if in_progress and await _worker_heartbeat_dead(t, latest):
            # `phase`, `all_phases` and `timestamp` are left exactly as the
            # dead container wrote them: WHICH phase it died in is the useful
            # part of the answer, and rewriting it would destroy the evidence.
            in_progress = False
            status = _STATUS_CONTAINER_TERMINATED
            summary = (f"Run terminated before completion — no worker was "
                       f"executing it and the last phase ({latest.get('phase')}) "
                       f"never reported in. Re-run the analysis.")
            logger.warning("heartbeat guard: %s reported in_progress off an "
                           "orphaned phase map (last phase %r, timestamp %r) — "
                           "flipped to %s", t, latest.get("phase"),
                           latest.get("timestamp"), _STATUS_CONTAINER_TERMINATED)
        return {
            "ticker": t,
            "in_progress": in_progress,
            "phase": latest.get("phase"),
            "status": status,
            "summary": summary,
            "timestamp": latest.get("timestamp"),
            "all_phases": {
                k: v for k, v in bus_map.items() if k != "__latest__" and v
            },
        }
    phase_info = _live_phases.get(t)
    in_progress = False
    async with _in_flight_lock:
        # Per-ticker dedup keys since the committee was decommissioned (M2 E).
        in_progress = t in _in_flight
    # Return all accumulated phases so reconnecting clients can rebuild progress bar
    all_phases = _live_phase_maps.get(t, {})
    return {
        "ticker": t,
        "in_progress": in_progress,
        "phase": phase_info.get("phase") if phase_info else None,
        "status": phase_info.get("status") if phase_info else None,
        "summary": phase_info.get("summary") if phase_info else None,
        "timestamp": phase_info.get("timestamp") if phase_info else None,
        "all_phases": all_phases,  # {phase_name: {phase, status, summary, timestamp}, ...}
    }


# ── GET /analysis/pulse — M2 Track C1: Gemini-Flash-style instant recall ─────
#
# Two-beat SSE per ticker:
#   beat 1  pulse_prior  (<0.5 s, DB only) — last report's decision/PT/thesis
#   beat 2  pulse_delta  (~10-25 s)        — one freshness search since then
# Always terminates: every failure soft-fails into a well-formed event.
# Same-day repeats serve beat 2 from the complacency_web_research cache
# (kind='pulse'); concurrent pulses for one ticker are single-flighted.

_PULSE_KIND = "pulse"
_PULSE_LOCKS: dict[str, asyncio.Lock] = {}
_PULSE_LOCKS_GUARD = asyncio.Lock()
# Detached beat-2 tasks by ticker: a second request (e.g. the frontend's
# silent retry after an edge-proxy disconnect) joins the running task
# instead of paying for a duplicate search.
_PULSE_INFLIGHT: dict[str, asyncio.Task] = {}
# While a beat-2 search runs (~10-25 s) the stream goes quiet; emit an SSE
# comment frame every N seconds so idle-timeout proxies don't sever it.
_PULSE_KEEPALIVE_S = 10.0


@router.post("/cancel/{ticker}")
async def cancel_analysis(ticker: str, request: Request, db: Session = Depends(get_db)):
    """Cancel an in-flight run and remove the partial row it leaves behind.

    Pressing Cancel used to only stop the browser reading the stream. The
    server kept going, so the run finished invisibly, held its dedup slot for
    the full 65-minute TTL, and left an is_checkpoint=1 row that the user saw
    as a run stuck forever.

    Cancellation is cooperative: the pipeline runs in a worker thread that
    cannot be killed safely, so a flag is set and the run unwinds at its next
    checkpoint. Everything else here is cleanup, and each step is guarded
    separately -- a cancel must never fail loudly.
    """
    # MUST match the normalisation run_analysis() applies, or the dedup key and
    # the stored ticker will not match and the cancel silently no-ops. HK and SG
    # tickers are canonicalised there (e.g. 700.HK -> 00700.HK), and SG is
    # exactly where this matters most.
    t = canonical_ticker(validate_ticker_input(ticker))
    if not t:
        raise HTTPException(status_code=422, detail="ticker required")

    # ── Who is asking, and whose run is this? ───────────────────────────────
    # A cancel used to need no ownership at all: any caller could stop any
    # user's run and purge every user's checkpoint rows for the ticker.
    _caller = _get_user(request, db)
    caller_id = _caller.id if _caller else None
    _state = getattr(request, "state", None)
    is_service = bool(getattr(_state, "is_service_call", False))
    enforced = auth_enforced()
    if enforced and caller_id is None and not is_service:
        raise HTTPException(status_code=401, detail="authentication required")

    target_run_id: Optional[str] = None
    owner_known = False
    owner: Optional[int] = None
    queue_runner = False

    async with _in_flight_lock:
        slot = _in_flight.get(t)
    if slot is not None:
        target_run_id, owner, owner_known = slot.run_id, slot.user_id, True
    else:
        try:
            from app.backend.services import queue_client
            runner_id = await queue_client.get_runner_run_id(
                queue_client.build_dedup_key(t))
        except Exception as exc:
            logger.warning("[cancel] %s: runner lookup failed: %s", t, exc)
            runner_id = None
        if runner_id:
            target_run_id, queue_runner = runner_id, True
            if runner_id in _queue_run_owners:
                owner, owner_known = _queue_run_owners[runner_id], True
            else:
                try:
                    meta = await asyncio.to_thread(analysis_service.get_run_meta, runner_id)
                except Exception:
                    meta = None
                if meta is not None:
                    owner, owner_known = meta.get("user_id"), True

    if owner_known and owner is not None and not is_service:
        # Unauthenticated callers only get here with auth off (local dev),
        # where every run is reachable anyway -- same rule as get_run_result.
        if caller_id is not None and caller_id != owner:
            raise HTTPException(status_code=403, detail="not your run")
        if caller_id is None and enforced:
            raise HTTPException(status_code=403, detail="not your run")

    # "cancelled" stays True (cleanup ran) for the existing client contract;
    # run_id says which run was flagged, None when nothing was in flight.
    result = {"ticker": t, "cancelled": True, "run_id": target_run_id}

    # 1. Ask THIS run to stop at its next checkpoint (per run id: a run
    #    resubmitted right after the cancel is a different run and unaffected).
    if target_run_id:
        try:
            analysis_service.request_cancel(run_id=target_run_id)
        except Exception as exc:
            logger.warning("[cancel] %s: flag failed: %s", t, exc)

    # 2. Release the distributed dedup slot so the ticker can be re-run at
    #    once, rather than waiting out the 65-minute TTL.
    result["slot_released"] = False
    if queue_runner:
        try:
            from app.backend.services import queue_client
            await queue_client.release_run(queue_client.build_dedup_key(t))
            result["slot_released"] = True
        except Exception as exc:
            logger.warning("[cancel] %s: dedup release failed: %s", t, exc)

    # 3. Unblock the in-process dedup waiters, if this run took that path --
    #    only the slot we checked ownership of.
    if slot is not None:
        try:
            async with _in_flight_lock:
                if _in_flight.get(t) is slot:
                    _in_flight.pop(t, None)
            slot.event.set()
            result["slot_released"] = True
        except Exception as exc:
            logger.warning("[cancel] %s: in-flight clear failed: %s", t, exc)

    # 4. Drop live phase state so a reconnecting client is not shown the
    #    cancelled run's progress as if it were still going.
    try:
        await progress_bus.clear_ticker(t)
    except Exception as exc:
        logger.warning("[cancel] %s: progress bus clear failed: %s", t, exc)
    _live_phases.pop(t, None)
    _live_phase_maps.pop(t, None)

    # 5. Remove partial rows: this run's, plus the caller's own abandoned
    #    checkpoints for the ticker -- never another user's. Guarded on
    #    is_checkpoint = 1 inside purge_run_rows, so a completed run is never
    #    deleted.
    removed = 0
    try:
        if target_run_id:
            removed += await asyncio.to_thread(
                analysis_service.purge_run_rows, t, run_id=target_run_id)
        removed += await asyncio.to_thread(functools.partial(
            analysis_service.purge_run_rows, t, user_id=caller_id,
            all_users=(caller_id is None and (is_service or not enforced)),
        ))
    except Exception as exc:
        logger.warning("[cancel] %s: row purge failed: %s", t, exc)
    result["rows_removed"] = removed

    logger.info("[cancel] %s: run=%s slot_released=%s rows_removed=%s",
                t, target_run_id, result.get("slot_released"), result.get("rows_removed"))
    return result


def _pulse_today() -> str:
    from datetime import timezone as _tz
    return datetime.now(_tz.utc).strftime("%Y-%m-%d")


async def _pulse_lock_for(ticker: str) -> asyncio.Lock:
    async with _PULSE_LOCKS_GUARD:
        lk = _PULSE_LOCKS.get(ticker)
        if lk is None:
            lk = asyncio.Lock()
            _PULSE_LOCKS[ticker] = lk
        return lk


def _pulse_cache_get_delta(ticker: str) -> dict | None:
    """Same-day pulse cache. Blocking — call via asyncio.to_thread."""
    try:
        from src.research_ideas.complacency import web_research as _wr
        payload = _wr._cache_get(ticker, _PULSE_KIND, "", max_age_days=1)
        if payload and payload.get("pulse_date") == _pulse_today():
            return payload.get("delta")
    except Exception as exc:
        logger.warning("pulse cache read failed (%s): %s", ticker, exc)
    return None


def _pulse_cache_put_delta(ticker: str, delta: dict) -> None:
    """Blocking — call via asyncio.to_thread. Soft-fail: cache is a courtesy.
    Delegates to the shared writer (mirror of the pipeline's write-through)
    so both producers stamp the same payload shape."""
    from src.memory import freshness
    freshness.publish_pulse_delta(ticker, delta)


def _pulse_discovery_search(ticker: str) -> dict:
    """No prior coverage: one bounded Qwen search for latest developments.
    Blocking — call via asyncio.to_thread. Never raises."""
    from src.memory import freshness
    out = freshness.base_delta(None)
    out["discovery"] = True
    if not freshness._freshness_enabled():
        out["verdict"] = "check disabled"
        return out
    try:
        from src.research_ideas.complacency.web_research import qwen_web_search
        text = qwen_web_search(
            f"{ticker} stock latest developments news this week",
            system_prompt=(
                "You report the latest dated developments for an equity. "
                "Be factual, dated, and concise. Respond in plain text."
            ),
            max_chars=6000,
            request_timeout_s=30.0,
        )
        if text:
            out["brief"] = text[:2000]
            out["verdict"] = "discovery brief — no prior report to compare against"
        else:
            out["verdict"] = "no fresh results"
    except Exception as exc:
        logger.warning("pulse discovery search failed (%s): %s", ticker, exc)
        out["verdict"] = "search unavailable"
    return out


async def _pulse_search_and_put(ticker: str, prior: dict | None) -> dict:
    """Beat-2 search + cache write as ONE unit, run as a detached task:
    even if the client stream dies mid-search (edge proxies drop SSE
    connections), the result still lands in the pulse cache — the next
    pulse (or the frontend's silent retry) serves it instantly instead of
    paying for another search. Never raises: soft-fails into a well-formed
    delta."""
    try:
        if prior:
            from src.memory import freshness
            delta = await asyncio.to_thread(
                freshness.run_freshness_search,
                ticker=ticker,
                prior=prior,
                request_timeout_s=30.0,
            )
        else:
            delta = await asyncio.to_thread(_pulse_discovery_search, ticker)
        await asyncio.to_thread(_pulse_cache_put_delta, ticker, delta)
        return delta
    except Exception as exc:
        logger.warning("pulse beat-2 search failed (%s): %s", ticker, exc)
        return {"material": None, "events": [], "verdict": "check unavailable"}


@router.post("/ask")
async def ask_market(body: dict, request: Request, db: Session = Depends(get_db)):
    """Answer a question about a recent market development (owner, 2026-11-28). One web search; free, capped per
    plan per day. Returns the answer, its sources, whether the development is VERIFIED, and the affected tickers with
    their latest shared analysis and the credit cost of updating it. See services/market_ask.py."""
    if not isinstance(body, dict):
        raise HTTPException(status_code=422, detail="request body must be an object")
    from app.backend.services import market_ask as _ma
    _caller = _get_user(request, db)
    _hint = body.get("ticker")
    if _hint is not None:
        _hint = canonical_ticker(validate_ticker_input(_hint))
    try:
        return await asyncio.to_thread(_ma.ask, _caller, body.get("question"), _hint)
    except _ma.AskError as _ae:
        raise HTTPException(status_code=_ae.status, detail=_ae.detail)


@router.get("/pulse")
async def pulse(request: Request, ticker: str = Query(...)):
    """Instant 'recent developments' for a ticker (SSE). Read-only: never
    starts a pipeline run. See the section header above for the contract."""
    t = canonical_ticker(ticker)
    if not t:
        raise HTTPException(status_code=400, detail="ticker is required")

    async def _pulse_generator():
        def _sse(name: str, data: dict) -> str:
            return f"event: {name}\ndata: {json.dumps(data)}\n\n"
        try:
            # ── beat 1: accumulated knowledge (DB only) ─────────────────
            from src.memory import report_recap
            prior = await asyncio.to_thread(report_recap.get_recent_recap, t)
            if prior:
                recap_json = prior.get("recap_json") or {}
                yield _sse("pulse_prior", {
                    "ticker": t,
                    "covered": True,
                    "run_id": prior.get("run_id"),
                    "run_at": prior.get("run_at"),
                    "age_days": prior.get("age_days"),
                    "price_at_run": prior.get("price_at_run"),
                    "final_action": prior.get("final_action"),
                    "price_target": recap_json.get("price_target"),
                    "recap_text": prior.get("recap_text"),
                    "catalysts": recap_json.get("catalysts") or [],
                })
            else:
                yield _sse("pulse_prior", {
                    "ticker": t,
                    "covered": False,
                    "summary": "No prior coverage for this ticker — discovery mode.",
                })

            # ── beat 2: one freshness search (cached same-day, single-flight) ──
            delta = await asyncio.to_thread(_pulse_cache_get_delta, t)
            from_cache = delta is not None
            if delta is None:
                lock = await _pulse_lock_for(t)
                async with lock:
                    # Re-check inside the lock — the leader may have filled it.
                    delta = await asyncio.to_thread(_pulse_cache_get_delta, t)
                    from_cache = delta is not None
                    if delta is None:
                        # Detached task: the search + cache write survive a
                        # client disconnect mid-search (see _pulse_search_and_put).
                        _beat2 = _PULSE_INFLIGHT.get(t)
                        if _beat2 is None or _beat2.done():
                            _beat2 = asyncio.ensure_future(
                                _pulse_search_and_put(t, prior))
                            _PULSE_INFLIGHT[t] = _beat2
                            _beat2.add_done_callback(
                                lambda _tk, _t=t: _PULSE_INFLIGHT.pop(_t, None))
                        while True:
                            try:
                                delta = await asyncio.wait_for(
                                    asyncio.shield(_beat2),
                                    timeout=_PULSE_KEEPALIVE_S,
                                )
                                break
                            except asyncio.TimeoutError:
                                # Still searching — keep the stream warm. SSE
                                # comment frames are ignored by EventSource and
                                # by PulseCard's parser (no event:/data: lines).
                                yield ": keep-alive\n\n"

            yield _sse("pulse_delta", {
                "ticker": t,
                "from_cache": from_cache,
                **(delta or {"material": None, "events": [],
                             "verdict": "check unavailable"}),
            })
            yield _sse("pulse_complete", {"ticker": t})
        except Exception as exc:
            logger.warning("pulse stream failed (%s): %s", t, exc)
            yield _sse("pulse_error", {"ticker": t, "error": str(exc)})
            yield _sse("pulse_complete", {"ticker": t})

    return StreamingResponse(
        _pulse_generator(),
        media_type="text/event-stream",
        headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
    )


# ── GET /analysis/popular-tickers ────────────────────────────────────────────

@router.get("/popular-tickers")
async def get_popular_tickers(limit: int = Query(default=15, ge=1, le=50)):
    """
    Return the most frequently analysed tickers from the run archive,
    each enriched with today's price change vs the previous close (via yfinance).
    """
    from app.backend.services.analysis_service import _ensure_web_runs_table
    from src.data import db as archive_db
    import yfinance as yf
    from concurrent.futures import ThreadPoolExecutor

    # ── 1. Fetch top tickers by run count in the last 3 days ──────────────────
    def _fetch_popular() -> list[str]:
        try:
            _ensure_web_runs_table()
            # run_at is ISO text; compare against a Python-computed cutoff —
            # SQLite's datetime('now', '-3 days') has no Postgres equivalent,
            # and string comparison keeps both dialects behaving identically.
            cutoff = (datetime.now() - timedelta(days=3)).strftime("%Y-%m-%dT%H:%M:%S")
            rows = archive_db.query(
                """
                SELECT ticker, COUNT(*) AS run_count
                FROM (
                    SELECT ticker FROM web_runs
                     WHERE run_at >= ?
                    UNION ALL
                    SELECT ts.ticker
                      FROM ticker_signals ts
                      JOIN runs r ON r.run_id = ts.run_id
                     WHERE r.run_at >= ?
                ) t
                GROUP BY ticker
                ORDER BY run_count DESC
                LIMIT ?
                """,
                [cutoff, cutoff, limit],
            )
            # Fallback: if no runs in last 3 days, widen to all-time so the
            # tape isn't empty for low-traffic deployments.
            if not rows:
                rows = archive_db.query(
                    """
                    SELECT ticker, COUNT(*) AS run_count
                    FROM (
                        SELECT ticker FROM web_runs
                        UNION ALL
                        SELECT ticker FROM ticker_signals
                    ) t
                    GROUP BY ticker
                    ORDER BY run_count DESC
                    LIMIT ?
                    """,
                    [limit],
                )
            return [r["ticker"] for r in rows]
        except Exception:
            return []

    popular = await asyncio.to_thread(_fetch_popular)

    if not popular:
        return []

    # ── 2. Fetch price change for each ticker in parallel ────────────────────
    import math as _math
    def _safe_round(v: float, d: int = 2) -> float | None:
        """Round v to d decimals, returning None for NaN/Inf (not JSON-serialisable).
        Without this guard, a NaN from yfinance's `history()` (occasional upstream
        glitch) propagates through `float()` and `round()` and causes FastAPI's
        JSON encoder to raise `ValueError: Out of range float values are not JSON
        compliant`, 500'ing the whole endpoint."""
        if v is None: return None
        try:
            if _math.isnan(v) or _math.isinf(v): return None
            return round(v, d)
        except (TypeError, ValueError):
            return None

    def _price_change(ticker: str) -> dict:
        try:
            from src.tools.hk.ticker import is_hk_ticker as _is_hk, to_yfinance_code as _to_yf
            yf_sym = _to_yf(ticker) if _is_hk(ticker) else ticker
            hist = yf.Ticker(yf_sym).history(period="5d")
            # yfinance >= 1.x passes Yahoo's trailing incomplete bar straight
            # through — the current/pre-open session arrives as a row with a
            # NaN close. Drop incomplete rows and use the last two FINALIZED
            # closes, otherwise every chip blanks out until mid-session.
            closes = hist["Close"].dropna()
            if len(closes) >= 2:
                prev  = float(closes.iloc[-2])
                curr  = float(closes.iloc[-1])
                # Reject rows where yfinance returned Inf (~0.5% of fetches)
                if _math.isinf(prev) or _math.isinf(curr):
                    raise ValueError(f"yfinance returned non-finite close for {ticker}")
                chg   = curr - prev
                chg_pct = (chg / prev) * 100 if prev else 0.0
                return {
                    "ticker":   ticker,
                    "price":    _safe_round(curr, 2),
                    "change":   _safe_round(chg, 2),
                    "change_pct": _safe_round(chg_pct, 2),
                }
        except Exception:
            pass
        return {"ticker": ticker, "price": None, "change": None, "change_pct": None}

    def _fetch_prices() -> list[dict]:
        with ThreadPoolExecutor(max_workers=min(len(popular), 10)) as pool:
            return list(pool.map(_price_change, popular))

    return await asyncio.to_thread(_fetch_prices)


# ── GET /analysis/search?q=... ───────────────────────────────────────────────

@router.get("/search")
async def search_companies(q: str = Query(default="", min_length=1), limit: int = Query(default=8, ge=1, le=20)):
    """
    Search for companies by name OR ticker symbol.
    Strategy:
      1. yfinance Search (primary) — Yahoo Finance full-text search, works for
         both company names ("Alibaba") and symbols ("BABA"), no API key needed.
      2. FMP /stable/search (secondary) — supplements when yfinance misses edge cases.
    Returns [{ticker, name, exchange, type}] deduplicated, ordered by Yahoo relevance score.
    """
    import asyncio
    q = q.strip()
    if not q:
        return []

    seen: set[str] = set()
    results: list[dict] = []

    # ── 0. China A-shares: Chinese names / codes FMP and Yahoo miss ("贵州茅台", "SH600519") ─
    try:
        from src.markets.china import search_local as _cn_search
        for _row in _cn_search(q, limit):
            seen.add(_row["ticker"])
            results.append(_row)
    except Exception:
        pass

    # ── 0a. ETF look-through launch list (owner, 2026-12-09): a fund code or name on the list is offered as an ETF
    # (A-share fund codes such as 510300.SS never reach the stock searches above) ─
    try:
        from app.backend.services.etf_lookthrough import load_universe as _etf_uni, fund_key as _etf_key
        _qk, _ql = _etf_key(q), q.lower()
        _qcodes = {_qk, _etf_key(f"{q}.HK") if q.isdigit() and len(q) <= 5 else _qk}
        _by_name = 0
        for _e in _etf_uni():
            if len(results) >= limit:
                break
            _code = _e["ticker"].split(".")[0]
            _code_hit = _e["ticker"] in _qcodes or (q.isdigit() and len(q) == 6 and _code == q)
            _name_hit = not _code_hit and len(_ql) >= 4 and _ql in _e["name"].lower() and _by_name < 3
            if (_code_hit or _name_hit) and _e["ticker"] not in seen:
                _by_name += int(_name_hit)
                seen.add(_e["ticker"])
                _ex = {"HK": "HKSE", "SG": "SES", "CN": "SHH" if _e["ticker"].endswith(".SS") else "SHZ",
                       "JP": "JPX", "KR": "KSC"}.get(_e["listing"], "AMEX")
                results.append({"ticker": _e["ticker"], "name": _e["name"], "exchange": _ex, "type": "etf"})
    except Exception:
        pass

    # ── 0b. Chinese names of covered names ("腾讯", "苹果", "星展银行") -- the connector's map (owner, 2026-12-05) ─
    if any("一" <= ch <= "鿿" for ch in q):
        try:
            from app.backend.services.mcp_server import ZH_NAMES as _ZH
            try:
                from src.data.covered_universe import load as _load_uni
                _uni = {e["ticker"]: e for e in _load_uni()}
            except Exception:
                _uni = {}
            for _t, _names in _ZH.items():
                if len(results) >= limit:
                    break
                if _t in seen or not any(q in n or n in q for n in _names.split()):
                    continue
                _e = _uni.get(_t) or {}
                _ex = "HKSE" if _t.endswith(".HK") else "SES" if _t.endswith(".SI") else "JPX" if _t.endswith(".T") else "US"
                seen.add(_t)
                results.append({"ticker": _t, "name": f"{_names.split()[0]} · {_e.get('name') or _t}",
                                "exchange": _ex, "type": "equity"})
        except Exception:
            pass

    # ── 1. yfinance Search — primary, handles name + symbol ──────────────────
    def _yf_search() -> list[dict]:
        import yfinance as yf
        out = []
        try:
            sr = yf.Search(q, max_results=limit)
            for item in (sr.quotes or []):
                sym  = (item.get("symbol") or "").strip().upper()
                name = (item.get("longname") or item.get("shortname") or sym).strip()
                exch = (item.get("exchDisp") or item.get("exchange") or "").strip()
                qtype = item.get("quoteType", "EQUITY")
                # Filter to equities and ETFs only (skip CURRENCY, FUTURE, etc.)
                if sym and qtype in ("EQUITY", "ETF") and sym not in seen:
                    seen.add(sym)
                    out.append({"ticker": sym, "name": name, "exchange": exch, "type": qtype.lower()})
        except Exception:
            pass
        return out

    try:
        results = results + await asyncio.to_thread(_yf_search)
    except Exception:
        pass

    # ── 2. FMP /stable/search — secondary top-up if yfinance returned few hits ─
    fmp_key = _get_fmp_key()
    if fmp_key and len(results) < 4:
        import httpx
        try:
            async with httpx.AsyncClient(timeout=5.0) as client:
                resp = await client.get(
                    "https://financialmodelingprep.com/stable/search",
                    params={"query": q, "limit": limit, "apikey": fmp_key},
                )
            if resp.status_code == 200:
                for item in (resp.json() or []):
                    sym  = (item.get("symbol") or "").strip().upper()
                    name = (item.get("name") or item.get("companyName") or sym).strip()
                    exch = (item.get("exchangeShortName") or item.get("exchange") or "").strip()
                    if sym and sym not in seen:
                        seen.add(sym)
                        results.append({"ticker": sym, "name": name, "exchange": exch, "type": "stock"})
        except Exception:
            pass

    return results[:limit]


# ── GET /analysis/companies (batch) ──────────────────────────────────────────

@router.get("/companies")
async def get_company_names_batch(tickers: str):
    """Return company names/sector/industry for a comma-separated list of tickers.

    Uses company_name_cache (7-day TTL) → screener caches → yfinance fallback.
    Much faster than N individual /company/{ticker} calls.
    """
    import asyncio
    from app.backend.services.screener_service import get_company_names
    ticker_list = [t.strip().upper() for t in tickers.split(",") if t.strip()]
    if not ticker_list:
        return {}
    result = await asyncio.to_thread(get_company_names, ticker_list)
    return result


# ── GET /analysis/company/{ticker} ───────────────────────────────────────────

_COMPANY_INFO_TIMEOUT_S = 8.0


@router.get("/company/{ticker}")
async def get_company_info(ticker: str):
    """Return company profile for a ticker symbol (via yfinance): name, sector, industry."""
    from src.tools.hk.ticker import is_hk_ticker, to_yfinance_code, to_akshare_code

    sym = ticker.upper()
    # HK tickers need 4-digit yfinance format (e.g. "6862.HK"), not canonical "06862.HK"
    hk = is_hk_ticker(sym)
    yf_sym = to_yfinance_code(sym) if hk else sym

    # ── Static fallback names for common HKEX stocks ──────────────────────────
    # Populated when yfinance returns no name (e.g. rate-limited or delisted check)
    _HK_NAMES: dict[str, str] = {
        "00700": "Tencent Holdings Ltd",
        "09988": "Alibaba Group Holding",
        "03690": "Meituan",
        "09618": "JD.com Inc",
        "09999": "NetEase Inc",
        "00941": "China Mobile Ltd",
        "00762": "China Unicom Hong Kong",
        "00883": "CNOOC Ltd",
        "00857": "PetroChina Co Ltd",
        "00386": "Sinopec Corp",
        "00005": "HSBC Holdings",
        "01299": "AIA Group Ltd",
        "02318": "Ping An Insurance",
        "03988": "Bank of China Ltd",
        "01398": "ICBC",
        "00939": "China Construction Bank",
        "00001": "CK Hutchison Holdings",
        "00016": "Sun Hung Kai Properties",
        "00012": "Henderson Land Development",
        "00688": "China Overseas Land",
        "01113": "CK Asset Holdings",
        "01177": "Sino Biopharmaceutical",
        "02269": "Wuxi Biologics",
        "06862": "Haidilao International",
        "00669": "Techtronic Industries",
        "00322": "Tingyi (Cayman Islands) Holding",
        "00151": "Want Want China Holdings",
        "01024": "Kuaishou Technology",
        "03750": "CATL (HK)",
        "09888": "Baidu Inc",
        "09901": "New Oriental Education",
        "06690": "Haier Smart Home",
        "02015": "Li Auto Inc",
        "09868": "XPeng Inc",
        "09866": "NIO Inc",
    }

    name: str | None = None
    sector: str | None = None
    industry: str | None = None

    # yfinance .info is a blocking HTTP call: inline, 20 concurrent requests
    # froze the whole server for ~6 s. Off the loop, with a timeout so a hung
    # Yahoo request degrades to the fallbacks below.
    try:
        import yfinance as yf
        info = await asyncio.wait_for(
            asyncio.to_thread(lambda: yf.Ticker(yf_sym).info),
            timeout=_COMPANY_INFO_TIMEOUT_S,
        ) or {}
        name     = info.get("longName") or info.get("shortName") or None
        sector   = info.get("sector") or None
        industry = info.get("industry") or None
    except Exception:
        pass

    # ── AKShare fallback for HK tickers (name only) ───────────────────────────
    if not name and hk:
        ak_code = to_akshare_code(sym)   # e.g. "06862"
        # 1. Static lookup first (instant, no network)
        name = _HK_NAMES.get(ak_code)
        # 2. AKShare live lookup (catches tickers not in the static dict)
        if not name:
            try:
                import akshare as ak
                df = await asyncio.wait_for(
                    asyncio.to_thread(ak.stock_hk_spot_em),
                    timeout=_COMPANY_INFO_TIMEOUT_S,
                )
                hit = df[df["代码"] == ak_code]
                if not hit.empty:
                    raw = str(hit.iloc[0].get("名称", "") or "").strip()
                    if raw:
                        name = raw
            except Exception:
                pass

    # Avoid showing the ticker code as the "company name"
    if name and name.upper() in (sym.upper(), yf_sym.upper()):
        name = None

    return {
        "ticker":   sym,
        "name":     name or sym,
        "sector":   sector,
        "industry": industry,
    }


# ── GET /analysis/stock/{ticker} ─────────────────────────────────────────────

@router.get("/stock/{ticker}")
async def get_stock_data(ticker: str, period: str = "1y"):
    """
    Return OHLC price history and 8 financial metrics for a ticker.
    Primary source: yfinance (works for US + HK).
    HK gap-fill: AKShare indicator / growth / valuation endpoints.
    """
    import math
    import yfinance as yf
    try:
        from src.tools.hk.ticker import is_hk_ticker, to_yfinance_code
    except ImportError:
        def is_hk_ticker(t): return False
        def to_yfinance_code(t): return t

    def _safe(v):
        """Coerce to float, replacing NaN/Inf with None."""
        if v is None:
            return None
        try:
            f = float(v)
            return None if (math.isnan(f) or math.isinf(f)) else f
        except (TypeError, ValueError):
            return None

    sym    = ticker.upper()
    hk     = is_hk_ticker(sym)
    # yfinance uses hyphens for share-class tickers (BRK-B, BF-B) even though
    # users type them with dots (BRK.B). Normalise for yfinance only — the
    # canonical symbol stored + returned to the client stays the user input.
    if hk:
        yf_sym = to_yfinance_code(sym)
    elif "." in sym and not sym.endswith((".HK", ".SI", ".SZ", ".SS", ".T", ".KS", ".KQ")):
        yf_sym = sym.replace(".", "-")
    else:
        yf_sym = sym

    # ── US tickers: FMP historical-price-eod/full for charts (FAST) + ─────────
    #     parallel FMP TTM fetches for metrics. yfinance history was the main
    #     latency culprit (1s → 10s regression after adding FMP gap-fills);
    #     FMP's CDN-served historical endpoint is ~5x faster and we parallelize
    #     all four FMP calls (history + key-metrics + ratios + quote) via
    #     asyncio.gather. yfinance.info is kept for non-FMP-exposed fields
    #     (totalCash, totalDebt, fiftyTwoWeekHigh/Low fallbacks) but runs in
    #     parallel with the FMP fan-out — no sequential blocking.
    history: list[dict] = []
    info: dict = {}
    km: dict = {}
    rt: dict = {}
    q: dict = {}
    use_fmp_for_us = (not hk) and ("." not in sym or sym.endswith((".HK", ".SI", ".SZ", ".SS", ".T", ".KS", ".KQ")) is False)
    # Detect SG: FMP doesn't cover .SI tickers, fall through to yf-only path
    try:
        from src.tools.sg.ticker import is_sg_ticker as _is_sg
        _sg = _is_sg(sym)
    except Exception:
        _sg = False
    if _sg:
        use_fmp_for_us = False   # SG → yfinance only
    if sym.endswith((".SS", ".SZ")):
        use_fmp_for_us = True    # China A-shares: FMP covers quotes, history and TTM metrics (verified 2026-11-28)

    # Map FMP period param (we only need a couple of lookbacks; FMP returns full history)
    _fmp_days = {"1mo": 30, "3mo": 90, "6mo": 180, "1y": 365, "2y": 730,
                 "5y": 1825, "10y": 3650}.get(period, 365)

    if use_fmp_for_us:
        # Parallelize: FMP history + yf.info + FMP key-metrics + ratios + quote
        from src.tools.api import _fmp_get, _STABLE, _get_key
        api_key = _get_key(None)

        async def _fmp_history():
            if not api_key:
                return []
            try:
                raw = await asyncio.to_thread(
                    _fmp_get, f"{_STABLE}/historical-price-eod/full",
                    {"symbol": sym}, api_key,
                )
                if not isinstance(raw, list):
                    return []
                # FMP returns newest-first; slice to _fmp_days then reverse to oldest-first
                out: list[dict] = []
                from datetime import datetime as _dt2, timedelta as _td2
                cutoff = _dt2.now() - _td2(days=_fmp_days)
                for bar in raw:
                    d = bar.get("date") or ""
                    c = _safe(bar.get("close"))
                    if not d or c is None:
                        continue
                    try:
                        if _dt2.strptime(d[:10], "%Y-%m-%d") < cutoff:
                            continue
                    except Exception:
                        continue
                    out.append({"date": d[:10], "close": round(c, 2)})
                out.sort(key=lambda x: x["date"])
                return out
            except Exception:
                return []

        async def _yf_info_only():
            # Only the .info dict — no .history() since FMP handles charts now
            try:
                return await asyncio.to_thread(lambda: yf.Ticker(yf_sym).info)
            except Exception:
                return {}

        async def _fmp_km():
            if not api_key:
                return {}
            try:
                raw = await asyncio.to_thread(
                    _fmp_get, f"{_STABLE}/key-metrics-ttm",
                    {"symbol": sym}, api_key,
                )
                if isinstance(raw, list) and raw:
                    return raw[0]
                return raw if isinstance(raw, dict) else {}
            except Exception:
                return {}

        async def _fmp_rt():
            if not api_key:
                return {}
            try:
                raw = await asyncio.to_thread(
                    _fmp_get, f"{_STABLE}/ratios-ttm",
                    {"symbol": sym}, api_key,
                )
                if isinstance(raw, list) and raw:
                    return raw[0]
                return raw if isinstance(raw, dict) else {}
            except Exception:
                return {}

        async def _fmp_quote():
            if not api_key:
                return {}
            try:
                raw = await asyncio.to_thread(
                    _fmp_get, f"{_STABLE}/quote",
                    {"symbol": sym}, api_key,
                )
                if isinstance(raw, list) and raw:
                    return raw[0]
                return raw if isinstance(raw, dict) else {}
            except Exception:
                return {}

        history, info, km, rt, q = await asyncio.gather(
            _fmp_history(), _yf_info_only(), _fmp_km(), _fmp_rt(), _fmp_quote()
        )
    else:
        # HK / SG / other non-US: yfinance only (FMP doesn't cover)
        try:
            t    = yf.Ticker(yf_sym)
            hist = await asyncio.to_thread(lambda: t.history(period=period))
            info = await asyncio.to_thread(lambda: t.info)
            history = [
                {"date": idx.strftime("%Y-%m-%d"), "close": round(c, 2)}
                for idx, row in hist.iterrows()
                if (c := _safe(row.get("Close"))) is not None
            ]
        except Exception as exc:
            raise HTTPException(status_code=500, detail=str(exc))

    try:
        total_cash = _safe(info.get("totalCash"))
        total_debt = _safe(info.get("totalDebt"))
        net_cash   = (total_cash - total_debt) if (total_cash is not None and total_debt is not None) else None
        metrics: dict = {
            "market_cap":                 _safe(info.get("marketCap")),
            "revenue":                    _safe(info.get("totalRevenue")),
            "free_cash_flow":             _safe(info.get("freeCashflow")),
            "net_margin":                 _safe(info.get("profitMargins")),
            "pe_ratio":                   _safe(info.get("trailingPE")),
            # yfinance has priceToSalesTrailing12Months on most tickers — use
            # it as the baseline; FMP overwrites for US tickers (more current).
            "price_to_sales":             _safe(info.get("priceToSalesTrailing12Months")),
            "revenue_growth":             _safe(info.get("revenueGrowth")),
            "ev_to_ebitda":               _safe(info.get("enterpriseToEbitda")),
            "return_on_equity":           _safe(info.get("returnOnEquity")),
            "return_on_assets":           _safe(info.get("returnOnAssets")),
            "return_on_invested_capital": None,  # FMP-filled below for US tickers
            "free_cash_flow_yield":       None,  # FMP-filled below; else computed
            "total_cash":                 total_cash,
            "total_debt":                 total_debt,
            "net_cash":                   net_cash,
            "fifty_two_week_high":        _safe(info.get("fiftyTwoWeekHigh")),
            "fifty_two_week_low":         _safe(info.get("fiftyTwoWeekLow")),
            "price_to_book":              _safe(info.get("priceToBook")),
            "eps_ttm":                    _safe(info.get("trailingEps")),
            # NOT info.get("dividendYield") — yfinance has a long-standing bug
            # where that field sometimes returns a raw percentage-scale
            # artifact (e.g. 1.0 for a stock yielding ~0.75%) instead of the
            # actual fraction. trailingAnnualDividendYield is the reliable one.
            "dividend_yield":             _safe(info.get("trailingAnnualDividendYield")),
            "day_high":                   _safe(info.get("dayHigh")),
            "day_low":                    _safe(info.get("dayLow")),
            "prev_close":                 _safe(info.get("previousClose")),
            "volume":                     _safe(info.get("volume")),
        }
    except Exception as exc:
        raise HTTPException(status_code=500, detail=str(exc))

    # ── US: apply pre-fetched FMP TTM gap-fill to key stats ──────────────────
    # km, rt, q were fetched in parallel with history + info above via
    # asyncio.gather — no additional round trips here. FMP TTM values prefer
    # over yfinance .info because they update more frequently on
    # enterpriseToEbitda / profitMargins / 52wk range.
    if use_fmp_for_us and (km or rt or q):
        def _prefer_fmp(key: str, fmp_value):
            fv = _safe(fmp_value)
            if fv is not None:
                metrics[key] = fv

        _prefer_fmp("market_cap",                 km.get("marketCap"))
        _prefer_fmp("ev_to_ebitda",               km.get("evToEBITDATTM"))
        _prefer_fmp("return_on_equity",           km.get("returnOnEquityTTM"))
        _prefer_fmp("return_on_assets",           km.get("returnOnAssetsTTM"))
        _prefer_fmp("return_on_invested_capital", km.get("returnOnInvestedCapitalTTM"))
        _prefer_fmp("free_cash_flow_yield",       km.get("freeCashFlowYieldTTM"))

        _prefer_fmp("pe_ratio",                   rt.get("priceToEarningsRatioTTM"))
        _prefer_fmp("price_to_sales",             rt.get("priceToSalesRatioTTM"))
        _prefer_fmp("net_margin",                 rt.get("netProfitMarginTTM"))

        _prefer_fmp("fifty_two_week_high",        q.get("yearHigh"))
        _prefer_fmp("fifty_two_week_low",         q.get("yearLow"))

        _prefer_fmp("price_to_book",              km.get("pbRatioTTM") or rt.get("priceToBookRatioTTM"))
        _prefer_fmp("eps_ttm",                     rt.get("netIncomePerShareTTM"))
        _prefer_fmp("dividend_yield",              rt.get("dividendYieldTTM"))
        _prefer_fmp("day_high",                    q.get("dayHigh"))
        _prefer_fmp("day_low",                     q.get("dayLow"))
        _prefer_fmp("prev_close",                  q.get("previousClose"))
        _prefer_fmp("volume",                      q.get("volume"))
    # Final fallback — ROA as a proxy for ROIC when neither FMP nor HK path filled it
    if metrics["return_on_invested_capital"] is None and metrics.get("return_on_assets") is not None:
        metrics["return_on_invested_capital"] = metrics["return_on_assets"]

    # ── HK gap-fill: AKShare fills any None values that yfinance missed ───────
    if hk:
        try:
            from src.tools.hk.ticker import to_akshare_code
            from src.tools.hk.financial_metrics import (
                _fetch_indicator, _fetch_growth, _fetch_valuation, _extract_market_cap,
            )
            from src.tools.hk._utils import _parse_float
            import akshare as ak

            ak_code   = to_akshare_code(sym)
            indicator = _fetch_indicator(ak, ak_code)
            growth    = _fetch_growth(ak, ak_code)
            valuation = _fetch_valuation(ak, ak_code)

            # Market cap (亿HKD → HKD; _extract_market_cap handles unit detection)
            if metrics["market_cap"] is None:
                metrics["market_cap"] = _extract_market_cap(indicator)
            # Revenue (raw value from AKShare is already in full units)
            if metrics["revenue"] is None:
                metrics["revenue"] = _safe(_parse_float(indicator.get("revenue")))
            # Net margin (AKShare gives %, divide by 100)
            if metrics["net_margin"] is None:
                v = _parse_float(indicator.get("net_margin"))
                metrics["net_margin"] = v / 100 if v is not None else None
            # ROE (AKShare gives %, divide by 100)
            if metrics["return_on_equity"] is None:
                v = _parse_float(indicator.get("return_on_equity"))
                metrics["return_on_equity"] = v / 100 if v is not None else None
            # P/E — valuation TTM preferred; indicator as fallback
            if metrics["pe_ratio"] is None:
                metrics["pe_ratio"] = _safe(
                    _parse_float(valuation.get("price_to_earnings_ratio"))
                    or _parse_float(indicator.get("price_to_earnings_ratio"))
                )
            # Revenue growth YoY (AKShare gives %, divide by 100)
            if metrics["revenue_growth"] is None:
                v = _parse_float(growth.get("revenue_growth"))
                metrics["revenue_growth"] = v / 100 if v is not None else None
            # EV/EBITDA not available from AKShare snapshot;
            # use P/CF TTM as the closest proxy
            if metrics["ev_to_ebitda"] is None:
                metrics["ev_to_ebitda"] = _safe(
                    _parse_float(valuation.get("price_to_cash_flow_ratio"))
                )
        except Exception:
            pass   # HK gap-fill is best-effort; silently degrade

    # ── Final computed fallbacks (market-agnostic) ──────────────────────────
    # HK / SG tickers that didn't get FMP coverage still benefit from these
    # arithmetic derivations. Keep them LAST so any primary-source value wins.
    mc  = metrics.get("market_cap")
    rev = metrics.get("revenue")
    fcf = metrics.get("free_cash_flow")
    if metrics.get("price_to_sales") is None and mc and rev and rev > 0:
        metrics["price_to_sales"] = mc / rev
    if metrics.get("free_cash_flow_yield") is None and fcf is not None and mc and mc > 0:
        metrics["free_cash_flow_yield"] = fcf / mc

    return {"ticker": ticker.upper(), "history": history, "metrics": metrics}


# ── Revenue Segmentation helpers ─────────────────────────────────────────────

def _fmp_segmentation(fmp_path: str, ticker: str, period: str) -> dict:
    """Shared fetch+shape helper for FMP segmentation endpoints.

    Returns a response dict with `segments` sorted by revenue desc and each
    entry carrying `pct` of total and (when prior year is available) `yoy_pct`.
    """
    sym = ticker.upper()
    try:
        from src.tools.api import _fmp_get, _STABLE, _get_key
    except ImportError:
        raise HTTPException(status_code=500, detail="FMP tools not available")

    api_key = _get_key(None)
    if not api_key:
        raise HTTPException(status_code=503, detail="FMP_API_KEY not configured")

    try:
        raw = _fmp_get(
            f"{_STABLE}/{fmp_path}",
            {"symbol": sym, "period": period, "structure": "flat"},
            api_key,
        )
    except Exception as exc:
        raise HTTPException(status_code=502, detail=f"FMP error: {exc}")

    if not isinstance(raw, list) or not raw:
        # Company doesn't report this segmentation (common for pure service
        # cos, holding cos, REITs, some Asian tickers).
        return {
            "ticker":        sym,
            "fiscal_year":   None,
            "period":        None,
            "currency":      None,
            "total_revenue": None,
            "segments":      [],
        }

    # FMP sorts newest first per symbol (verified 2026-04-20).
    current = raw[0] if isinstance(raw[0], dict) else {}
    # Prior comparable: for annual this is the prior year (index 1). For
    # quarter we want the same quarter last year (index 4) to get true YoY
    # growth; if the company only has <4 quarters of history, fall back to
    # the immediately prior quarter (QoQ) so something renders.
    prior_idx = 4 if period == "quarter" else 1
    if len(raw) > prior_idx and isinstance(raw[prior_idx], dict):
        prior = raw[prior_idx]
    elif len(raw) > 1 and isinstance(raw[1], dict):
        prior = raw[1]
    else:
        prior = {}

    cur_data   = current.get("data") or {}
    prior_data = prior.get("data") or {}
    if not isinstance(cur_data, dict):
        cur_data = {}
    if not isinstance(prior_data, dict):
        prior_data = {}

    def _num(v):
        try:
            f = float(v)
            return None if f != f else f  # filter NaN
        except (TypeError, ValueError):
            return None

    cur_items = [(name, _num(v)) for name, v in cur_data.items() if _num(v) is not None and _num(v) != 0]
    total_revenue = sum(v for _, v in cur_items) if cur_items else None

    segments = []
    for name, rev in sorted(cur_items, key=lambda kv: kv[1], reverse=True):
        pct = (rev / total_revenue * 100.0) if total_revenue else None
        prev = _num(prior_data.get(name))
        yoy_pct = ((rev - prev) / prev * 100.0) if (prev is not None and prev != 0) else None
        segments.append({
            "name":    name,
            "revenue": rev,
            "pct":     pct,
            "yoy_pct": yoy_pct,
        })

    return {
        "ticker":        sym,
        "fiscal_year":   current.get("fiscalYear"),
        "period":        current.get("period"),
        "currency":      current.get("reportedCurrency"),
        "total_revenue": total_revenue,
        "segments":      segments,
    }


# ── GET /analysis/revenue-segmentation/{ticker} ──────────────────────────────

@router.get("/revenue-segmentation/{ticker}")
async def get_revenue_product_segmentation(ticker: str, period: str = "annual"):
    """Product-level revenue breakdown via FMP
    /stable/revenue-product-segmentation. See _fmp_segmentation for shape."""
    return _fmp_segmentation("revenue-product-segmentation", ticker, period)


# ── GET /analysis/revenue-geo-segmentation/{ticker} ──────────────────────────

@router.get("/revenue-geo-segmentation/{ticker}")
async def get_revenue_geo_segmentation(ticker: str, period: str = "annual"):
    """Geographic revenue breakdown via FMP
    /stable/revenue-geographic-segmentation. Same response shape as product
    segmentation — segment names are regions (e.g. "Americas Segment",
    "Greater China Segment") instead of product lines."""
    return _fmp_segmentation("revenue-geographic-segmentation", ticker, period)


# ── GET /analysis/multiple-history/{ticker} ──────────────────────────────────

@router.get("/multiple-history/{ticker}")
async def get_multiple_history(ticker: str, field: str = "pe", current: Optional[float] = None):
    """Owner, 2026-12-03 (P1-6): the company's own fiscal year-end multiple over five years (FMP annual), with
    the average, sd and range, and where `current` (the report's own reading, passed by the client so the
    chart and the scatter show one figure) sits against them. Cached per ticker/field/day."""
    from src.data import quality_price as _qp
    if field not in _qp.MULTIPLE_DEFS:
        raise HTTPException(status_code=400, detail=f"field must be one of {sorted(_qp.MULTIPLE_DEFS)}")
    t = canonical_ticker(ticker) or ticker
    try:
        return await asyncio.to_thread(_qp.fetch_multiple_history, t, field, current=current)
    except Exception:
        raise internal_error(logger, f"multiple_history({t})")


# ── GET /analysis/intelligence/{ticker} ──────────────────────────────────────

@router.get("/intelligence/{ticker}")
async def get_intelligence(ticker: str):
    """
    Compute all five intelligence-agent metrics live from FMP + yfinance.
    Returns the same field schema the pipeline agents produce so IntelligenceGrid
    renders rich data for every run (archived or fresh).

    FMP endpoints used:
      /v4/insider-trading          → Insider Activity
      /v3/earnings-surprises       → Analyst Revisions surprise streak
      /v3/analyst-estimates        → Analyst count + estimate dispersion
      /v3/stock_news               → News Sentiment (keyword scoring)
      /v3/income-statement         → Earnings Quality (accrual, cash conversion)
      /v3/cash-flow-statement      → Earnings Quality (OCF)
      /v3/balance-sheet-statement  → Earnings Quality (total assets)
    yfinance:
      ticker.info                  → Short Interest (shortPercentOfFloat, shortRatio)
    """
    import asyncio as _aio
    from datetime import datetime, timedelta, timezone

    try:
        import requests as _req
    except ImportError:
        raise HTTPException(status_code=503, detail="requests not installed")

    fmp_key = _get_fmp_key()
    if not fmp_key:
        raise HTTPException(status_code=503, detail="FMP_API_KEY not configured — add it to .env.local")

    from src.tools.hk.ticker import is_hk_ticker as _is_hk, to_yfinance_code as _to_yf

    sym = ticker.strip().upper()
    # yfinance needs 4-digit format for HK tickers (e.g. "0700.HK" not "00700.HK")
    yf_sym = _to_yf(sym) if _is_hk(sym) else sym

    # ── helper: fire FMP call in thread ──────────────────────────────────────
    def _fmp(path: str, **params) -> list | dict:
        # FMP has no data for HK-listed stocks — skip all FMP calls silently
        if _is_hk(sym):
            return []
        params["apikey"] = fmp_key
        url = f"https://financialmodelingprep.com{path}"
        try:
            r = _req.get(url, params=params, timeout=12)
            r.raise_for_status()
            return r.json()
        except Exception:
            return []

    # ── helper: yfinance short interest + earnings history in one thread ─────
    def _yf_all() -> dict:
        try:
            import yfinance as yf
            import pandas as pd
            t = yf.Ticker(yf_sym)
            info = t.info
            sf = info.get("shortPercentOfFloat")
            sr = info.get("shortRatio")           # days-to-cover
            # Earnings history — used as fallback when FMP has no EPS data (e.g. foreign ADRs)
            earnings_hist: list = []
            try:
                df = t.earnings_dates
                if df is not None and not df.empty:
                    for _, row in df.iterrows():
                        try:
                            est = row.get("EPS Estimate")
                            act = row.get("Reported EPS")
                            if est is None or act is None:
                                continue
                            if pd.isna(est) or pd.isna(act):
                                continue
                            earnings_hist.append({"epsActual": float(act), "epsEstimated": float(est)})
                        except Exception:
                            continue
            except Exception:
                pass
            return {
                "short_float_pct":  round(float(sf) * 100, 2) if sf else None,
                "days_to_cover":    round(float(sr), 1) if sr else None,
                "borrow_rate_pct":  None,          # not in yfinance .info
                "earnings_hist":    earnings_hist[:8],
            }
        except Exception:
            return {"short_float_pct": None, "days_to_cover": None,
                    "borrow_rate_pct": None, "earnings_hist": []}

    # ── fire all calls concurrently (8 FMP stable + 1 yfinance) ─────────────
    (
        insider_raw,
        surprises_raw,
        estimates_raw,
        analyst_est_raw,
        news_raw,
        income_raw,
        cf_raw,
        bs_raw,
        yf_raw,
    ) = await _aio.gather(
        _aio.to_thread(_fmp, "/stable/insider-trading/search", symbol=sym, limit=40),
        _aio.to_thread(_fmp, "/stable/earnings",               symbol=sym, limit=8),
        _aio.to_thread(_fmp, "/stable/price-target-consensus", symbol=sym),
        _aio.to_thread(_fmp, "/stable/analyst-estimates",      symbol=sym, limit=4),
        # `symbols` (plural). NOT `tickers`, and NOT `symbol`: FMP ignores an
        # unrecognised filter and returns an unfiltered US feed, so this call
        # was attaching the same Apple articles to every ticker -- TSLA,
        # 0700.HK and D05.SI alike -- and those articles then scored the
        # news_sentiment signal and filled top_headlines. src/tools/api.py:972
        # documents the trap; this call site had it.
        _aio.to_thread(_fmp, "/stable/news/stock",             symbols=sym, limit=30),
        _aio.to_thread(_fmp, "/stable/income-statement",       symbol=sym, period="annual", limit=4),
        _aio.to_thread(_fmp, "/stable/cash-flow-statement",    symbol=sym, period="annual", limit=4),
        _aio.to_thread(_fmp, "/stable/balance-sheet-statement",symbol=sym, period="annual", limit=4),
        _aio.to_thread(_yf_all),
    )

    now = datetime.now(timezone.utc)

    # ─────────────────────────────────────────────────────────────────────────
    # 1. INSIDER ACTIVITY
    # ─────────────────────────────────────────────────────────────────────────
    BUY_TYPES  = {"P", "P-Purchase", "Buy", "Purchase"}
    SELL_TYPES = {"S", "S-Sale", "Sell", "Sale"}

    net_30d = net_90d = net_12m = 0.0
    buy_val_12m = sell_val_12m = 0.0
    buyers_30d: set = set()
    key_txns: list = []

    for t in (insider_raw if isinstance(insider_raw, list) else []):
        raw_date = t.get("transactionDate") or t.get("filingDate") or ""
        try:
            txn_dt = datetime.fromisoformat(raw_date.replace("Z", "+00:00"))
            if txn_dt.tzinfo is None:
                txn_dt = txn_dt.replace(tzinfo=timezone.utc)
        except Exception:
            continue

        t_type = str(t.get("transactionType", ""))
        shares = float(t.get("securitiesTransacted") or 0)
        price  = float(t.get("price") or 0)
        value  = shares * price
        is_buy  = t_type in BUY_TYPES
        is_sell = t_type in SELL_TYPES

        days_ago = (now - txn_dt).days
        if days_ago <= 365:
            if is_buy:  buy_val_12m  += value
            if is_sell: sell_val_12m += value
        if days_ago <= 90:
            net_90d += value if is_buy else -value if is_sell else 0
        if days_ago <= 30:
            net_30d += value if is_buy else -value if is_sell else 0
            if is_buy:
                buyers_30d.add(t.get("reportingName", ""))
        if value > 0:
            key_txns.append({
                "name": t.get("reportingName", ""),
                "type": "BUY" if is_buy else "SELL" if is_sell else t_type,
                "value": round(value),
                "date":  raw_date[:10],
                "price": price,
            })

    net_12m = buy_val_12m - sell_val_12m
    bsr = round(buy_val_12m / sell_val_12m, 2) if sell_val_12m > 0 else (None if buy_val_12m == 0 else 99.0)
    cluster_buy = len(buyers_30d) >= 2
    conviction_sell = any(
        t.get("securitiesTransacted", 0) * t.get("price", 0) >= 5_000_000
        and str(t.get("transactionType", "")) in SELL_TYPES
        for t in (insider_raw if isinstance(insider_raw, list) else [])
    )
    if net_30d > 0 and cluster_buy:
        ia_signal = "BULLISH"
    elif net_30d < -200_000 or conviction_sell:
        ia_signal = "BEARISH"
    elif net_12m > 0:
        ia_signal = "BULLISH"
    elif net_12m < 0:
        ia_signal = "BEARISH"
    else:
        ia_signal = "NEUTRAL"

    key_txns_sorted = sorted(key_txns, key=lambda x: -x["value"])[:5]

    insider_activity = {
        "signal":               ia_signal,
        "net_buying_30d_usd":   round(net_30d),
        "net_buying_90d_usd":   round(net_90d),
        "net_buying_12m_usd":   round(net_12m),
        "buy_sell_ratio_12m":   bsr,
        "cluster_buy":          cluster_buy,
        "conviction_sell_flag": conviction_sell,
        "key_transactions":     key_txns_sorted,
        "data_source":          "FMP",
    }

    # ─────────────────────────────────────────────────────────────────────────
    # 2. ANALYST REVISIONS
    # ─────────────────────────────────────────────────────────────────────────
    # /stable/earnings field names: epsActual / epsEstimated
    # Legacy /v3/earnings-surprises used: actualEarningResult / estimatedEarning
    # yfinance earnings_dates used as fallback for foreign ADRs with no FMP EPS data
    fmp_surp = surprises_raw if isinstance(surprises_raw, list) else []
    yf_surp  = yf_raw.get("earnings_hist", []) if isinstance(yf_raw, dict) else []
    # prefer FMP data; fall back to yfinance when FMP records lack epsActual
    fmp_has_eps = any(
        s.get("epsActual") is not None or s.get("actualEarningResult") is not None
        for s in fmp_surp
    )
    surp_list = fmp_surp if fmp_has_eps else (yf_surp or fmp_surp)
    streak = 0
    beats = misses = 0
    for s in surp_list[:8]:
        actual = s.get("epsActual") or s.get("actualEarningResult")
        est    = s.get("epsEstimated") or s.get("estimatedEarning")
        if actual is None or est is None:
            break
        is_beat = float(actual) >= float(est)
        if is_beat:
            beats += 1
        else:
            misses += 1
        if streak == 0:
            streak = 1 if is_beat else -1
        elif (streak > 0 and is_beat) or (streak < 0 and not is_beat):
            streak += (1 if streak > 0 else -1)
        else:
            break  # streak broken

    if beats > misses:
        surp_dir = "BEAT"
    elif misses > beats:
        surp_dir = "MISS"
    elif beats == 0 and misses == 0:
        surp_dir = "UNKNOWN"
    else:
        surp_dir = "MIXED"

    # Analyst estimates — primary: /stable/analyst-estimates (has EPS + revenue ranges)
    # Fallback dispersion: /stable/price-target-consensus (targetHigh/Low/Consensus)
    ae_list  = analyst_est_raw if isinstance(analyst_est_raw, list) else []
    pt_list  = estimates_raw   if isinstance(estimates_raw,   list) else []
    analyst_count  = 0
    eps_dispersion = None
    rev_dispersion = None

    if ae_list and isinstance(ae_list[0], dict):
        ae = ae_list[0]
        # Analyst count
        analyst_count = int(
            ae.get("numberAnalystsEstimatedEps") or
            ae.get("numberAnalystsEstimatedRevenue") or 0
        )
        # EPS dispersion from analyst-estimates
        eps_avg = float(ae.get("estimatedEpsAvg")  or 0)
        eps_hi  = float(ae.get("estimatedEpsHigh") or 0)
        eps_lo  = float(ae.get("estimatedEpsLow")  or 0)
        if eps_avg != 0 and eps_hi and eps_lo:
            eps_dispersion = round((eps_hi - eps_lo) / abs(eps_avg) * 100, 1)
        # Revenue dispersion
        rev_avg = float(ae.get("estimatedRevenueAvg")  or 0)
        rev_hi  = float(ae.get("estimatedRevenueHigh") or 0)
        rev_lo  = float(ae.get("estimatedRevenueLow")  or 0)
        if rev_avg != 0 and rev_hi and rev_lo:
            rev_dispersion = round((rev_hi - rev_lo) / abs(rev_avg) * 100, 1)

    # If analyst-estimates had no EPS range, fall back to price-target-consensus spread
    if eps_dispersion is None and pt_list and isinstance(pt_list[0], dict):
        pt = pt_list[0]
        pt_hi  = float(pt.get("targetHigh")      or 0)
        pt_lo  = float(pt.get("targetLow")        or 0)
        pt_avg = float(pt.get("targetConsensus")  or 0)
        if pt_avg != 0 and pt_hi and pt_lo:
            eps_dispersion = round((pt_hi - pt_lo) / abs(pt_avg) * 100, 1)

    if eps_dispersion is None:
        est_disp_str = "UNKNOWN"
    elif eps_dispersion < 10:
        est_disp_str = "LOW"
    elif eps_dispersion < 25:
        est_disp_str = "MEDIUM"
    else:
        est_disp_str = "HIGH"

    if streak >= 3:
        rev_dir = "ACCELERATING_UP"
    elif streak == 2:
        rev_dir = "STABLE"
    elif streak == 1:
        rev_dir = "STABLE"
    elif streak <= -2:
        rev_dir = "ACCELERATING_DOWN"
    else:
        rev_dir = "UNKNOWN"

    analyst_revisions = {
        "revision_direction":      rev_dir,
        "surprise_streak":         streak,
        "surprise_direction":      surp_dir,
        "estimate_dispersion":     est_disp_str,
        "eps_dispersion_pct":      eps_dispersion,
        "revenue_dispersion_pct":  rev_dispersion,
        "analyst_count":           analyst_count,
    }

    # ─────────────────────────────────────────────────────────────────────────
    # 3. NEWS SENTIMENT  (keyword scoring on titles + text)
    # ─────────────────────────────────────────────────────────────────────────
    BULLISH_KW = {"beat", "surge", "record", "strong", "upgrade", "outperform",
                  "growth", "profit", "expand", "raise", "buy", "positive", "gain",
                  "rise", "exceed", "accelerat"}
    BEARISH_KW = {"miss", "decline", "fall", "concern", "risk", "downgrade",
                  "underperform", "weak", "loss", "cut", "disappoint", "warning",
                  "drop", "slump", "below", "slow"}

    articles = news_raw if isinstance(news_raw, list) else []
    bullish_n = bearish_n = neutral_n = pr_n = 0
    scores: list[float] = []
    headlines: list[str] = []

    for a in articles:
        text = f"{a.get('title','')} {a.get('text','')[:200]}".lower()
        b = sum(1 for kw in BULLISH_KW if kw in text)
        be = sum(1 for kw in BEARISH_KW if kw in text)
        score = (b - be) / max(b + be, 1)
        scores.append(score)
        if b > be:
            bullish_n += 1
        elif be > b:
            bearish_n += 1
        else:
            neutral_n += 1
        site = (a.get("site") or "").lower()
        if any(x in site for x in ["prnewswire", "businesswire", "globenewswire", "ir.", "investor"]):
            pr_n += 1
        if a.get("title"):
            headlines.append(a["title"])

    composite = round(sum(scores) / len(scores), 3) if scores else 0.0
    if composite > 0.1:
        ns_signal = "BULLISH"
    elif composite < -0.1:
        ns_signal = "BEARISH"
    else:
        ns_signal = "NEUTRAL"

    news_sentiment = {
        "signal":               ns_signal,
        "composite_score":      composite,
        "article_count":        len(articles),
        "bullish_count":        bullish_n,
        "bearish_count":        bearish_n,
        "neutral_count":        neutral_n,
        "press_release_count":  pr_n,
        "volume_spike":         len(articles) > 20,
        "top_headlines":        headlines[:5],
        # FMP carries no news rows for HKEX or SGX, so an Asian ticker now
        # returns zero articles where it used to return Apple's. Zero articles
        # scores composite 0.0 and reads as NEUTRAL, which is a different
        # wrong answer -- say which one this is.
        "no_coverage":          not articles,
    }

    # ─────────────────────────────────────────────────────────────────────────
    # 4. EARNINGS QUALITY
    # ─────────────────────────────────────────────────────────────────────────
    is_list = income_raw if isinstance(income_raw, list) else []
    cf_list = cf_raw if isinstance(cf_raw, list) else []
    bs_list = bs_raw if isinstance(bs_raw, list) else []

    accrual_ratios: list[float] = []
    ccr_list: list[float] = []
    fcf_ni_list: list[float] = []

    n = min(len(is_list), len(cf_list), len(bs_list), 3)
    for i in range(n):
        ni   = float(is_list[i].get("netIncome") or 0)
        ocf  = float(cf_list[i].get("operatingCashFlow") or 0)
        fcf  = float(cf_list[i].get("freeCashFlow") or 0)
        ta   = float(bs_list[i].get("totalAssets") or 1)
        if ta:
            accrual_ratios.append((ni - ocf) / ta)
        if ni and ni != 0:
            ccr_list.append(ocf / ni)
            fcf_ni_list.append(fcf / ni)

    avg_accrual  = sum(accrual_ratios) / len(accrual_ratios) if accrual_ratios else None
    avg_ccr      = sum(ccr_list) / len(ccr_list) if ccr_list else None
    avg_fcf_ni   = sum(fcf_ni_list) / len(fcf_ni_list) if fcf_ni_list else None

    # Accrual flag: lower (more negative) is better (OCF > NI)
    if avg_accrual is None:
        accrual_flag = "UNKNOWN"
    elif avg_accrual < -0.03:
        accrual_flag = "GREEN"    # OCF consistently exceeds NI
    elif avg_accrual < 0.05:
        accrual_flag = "AMBER"
    else:
        accrual_flag = "RED"

    # Cash conversion ratio: OCF / NI — want ≥ 0.9
    if avg_ccr is None:
        ccr_flag = "UNKNOWN"
    elif avg_ccr >= 0.9:
        ccr_flag = "GREEN"
    elif avg_ccr >= 0.6:
        ccr_flag = "AMBER"
    else:
        ccr_flag = "RED"

    # FCF / NI alignment
    if avg_fcf_ni is None:
        fcf_ni_flag = "UNKNOWN"
    elif avg_fcf_ni >= 0.7:
        fcf_ni_flag = "GREEN"
    elif avg_fcf_ni >= 0.4:
        fcf_ni_flag = "AMBER"
    else:
        fcf_ni_flag = "RED"

    # SBC drag from latest income statement
    sbc_drag = None
    sbc_flag = "UNKNOWN"
    if is_list and cf_list:
        rev = float(is_list[0].get("revenue") or 0)
        sbc = float(cf_list[0].get("stockBasedCompensation") or 0)
        if rev > 0:
            sbc_drag = round(sbc / rev * 100, 1)
            sbc_flag = "HIGH" if sbc_drag > 10 else "MEDIUM" if sbc_drag > 5 else "LOW"

    # Composite quality score
    score_map = {"GREEN": 10, "AMBER": 5, "RED": 0, "UNKNOWN": 5}
    flags_vals = [score_map[accrual_flag], score_map[ccr_flag], score_map[fcf_ni_flag]]
    eq_score = round(sum(flags_vals) / len(flags_vals) / 10 * 10, 1) if flags_vals else 5.0

    if eq_score >= 8:
        eq_verdict = "HIGH"
    elif eq_score >= 5:
        eq_verdict = "MEDIUM"
    else:
        eq_verdict = "LOW"

    earnings_quality = {
        "quality_verdict":       eq_verdict,
        "overall_quality_score": eq_score,
        "accrual_flag":          accrual_flag,
        "accrual_trend":         "IMPROVING" if len(accrual_ratios) >= 2 and accrual_ratios[-1] < accrual_ratios[0] else "STABLE",
        "cash_conversion_flag":  ccr_flag,
        "cash_conversion_ratio": round(avg_ccr, 2) if avg_ccr is not None else None,
        "fcf_ni_divergence":     fcf_ni_flag,
        "sbc_drag_pct":          sbc_drag,
        "sbc_drag_flag":         sbc_flag,
        "pre_earnings_risk":     "LOW" if accrual_flag == "GREEN" and ccr_flag == "GREEN" else "HIGH" if accrual_flag == "RED" else "MEDIUM",
        "data_quality":          "FULL" if n >= 3 else "PARTIAL" if n >= 1 else "INSUFFICIENT",
        "flags":                 ([f"Accrual ratio elevated ({avg_accrual:.3f})"] if avg_accrual and avg_accrual > 0.05 else []) +
                                 ([f"Cash conversion weak ({avg_ccr:.2f}x)"] if avg_ccr and avg_ccr < 0.6 else []),
    }

    # ─────────────────────────────────────────────────────────────────────────
    # 5. SHORT INTEREST  (yfinance — already fetched concurrently above)
    # ─────────────────────────────────────────────────────────────────────────
    yf_si  = yf_raw if isinstance(yf_raw, dict) else {}
    sf_pct = yf_si.get("short_float_pct")
    dtc    = yf_si.get("days_to_cover")

    if sf_pct is None:
        si_signal = "UNKNOWN"
    elif sf_pct > 20:
        si_signal = "HEAVILY_SHORTED"
    elif sf_pct > 10:
        si_signal = "MODERATELY_SHORTED"
    else:
        si_signal = "LOW_SHORT_INTEREST"

    squeeze_risk = (sf_pct or 0) > 20 and (dtc or 0) > 7
    crowded      = (sf_pct or 0) > 15

    short_interest = {
        "signal":               si_signal,
        "short_float_pct":      sf_pct,
        "days_to_cover":        dtc,
        "borrow_rate_pct":      yf_si.get("borrow_rate_pct"),
        "short_interest_trend": None,         # historical SI trend requires premium data
        "squeeze_risk":         squeeze_risk,
        "crowded_trade":        crowded,
        "short_float_flag":     "HIGH" if (sf_pct or 0) > 20 else "MEDIUM" if (sf_pct or 0) > 10 else "LOW",
    }

    return {
        "ticker":            sym,
        "insider_activity":  insider_activity,
        "analyst_revisions": analyst_revisions,
        "news_sentiment":    news_sentiment,
        "earnings_quality":  earnings_quality,
        "short_interest":    short_interest,
    }


# ── GET /analysis/news/{ticker} ──────────────────────────────────────────────

# ── News ────────────────────────────────────────────────────────────────────
#: Re-poll a ticker no more often than this when someone opens its page. The
#: scheduled sweep is the normal path; this is the cold-start safety net.
_NEWS_MAX_AGE_MINUTES = 15


def _news_user_id(authorization: Optional[str] = Header(default=None),
                  db: Session = Depends(get_db)) -> Optional[int]:
    """Same optional-auth shape as routes/watchlist.py -- the feed works
    signed-out against the shared watchlist and scopes to the user when a
    token is present."""
    if not authorization or not authorization.startswith("Bearer "):
        return None
    try:
        user = get_user_from_token(
            authorization.removeprefix("Bearer ").strip(), db)
        return user.id if user else None
    except Exception:                                      # noqa: BLE001
        return None


def _news_article(item: dict) -> dict:
    """Store row -> the shape NewsPanel already renders, plus provenance.

    `publishedDate` and `site` keep their names so the existing component and
    its NewsArticle type keep working unchanged.
    """
    return {
        "id":            item.get("item_id"),
        "title":         item.get("title") or "",
        "text":          item.get("summary") or "",
        "url":           item.get("url") or "",
        "publishedDate": item.get("published_at") or "",
        "site":          item.get("site") or "",
        "image":         item.get("image") or "",
        "symbol":        item.get("ticker") or "",
        "tier":          item.get("source_tier") or "aggregator",
    }


#: Comment-frame cadence. Matches /analysis/pulse, which sends these because
#: edge proxies sever an idle SSE connection; a news stream is idle by nature.
_NEWS_KEEPALIVE_S = 10.0

#: Hard stop on one subscription. A phone that locks mid-stream leaves the
#: server holding a reader that will never be read, and the client reconnects
#: on its own when it wakes.
_NEWS_STREAM_DEADLINE_S = 1800.0


@router.get("/news/stream")
async def stream_news(request: Request, tickers: str = Query(default="")):
    """Push new items for `tickers` as they are ingested.

    Snapshot first, then this: the page loads from the store and subscribes
    here for what arrives afterwards, so the bus replays nothing on connect --
    replaying would render headlines the page is already showing.

    `tickers` is a comma-separated list; empty means the caller's watchlist.
    """
    from app.backend.services import news_bus, news_ingest

    syms = [t.strip().upper() for t in (tickers or "").split(",") if t.strip()]
    if not syms:
        syms = news_ingest.watchlist_tickers()
    if not syms:
        raise HTTPException(status_code=400, detail="no tickers to stream")

    async def _generator():
        def _sse(name: str, data: dict) -> str:
            return (f"event: {name}\n"
                    f"data: {json.dumps(data, default=str)}\n\n")

        started = asyncio.get_event_loop().time()
        yield _sse("news_open", {"tickers": syms})
        agen = news_bus.iter_items(syms).__aiter__()
        try:
            while True:
                if await request.is_disconnected():
                    break
                if asyncio.get_event_loop().time() - started > _NEWS_STREAM_DEADLINE_S:
                    yield _sse("news_closed", {"reason": "deadline"})
                    break
                try:
                    item = await asyncio.wait_for(agen.__anext__(),
                                                  timeout=_NEWS_KEEPALIVE_S)
                except asyncio.TimeoutError:
                    # Nothing published. Keep the connection warm; comment
                    # frames carry no event:/data: lines so the client parser
                    # ignores them.
                    yield ": keep-alive\n\n"
                    continue
                except StopAsyncIteration:
                    break
                yield _sse("news_item", _news_article(item))
        except asyncio.CancelledError:
            raise
        except Exception as exc:                           # noqa: BLE001
            logger.warning("news stream failed (%s): %s", syms[:3], exc)
        finally:
            try:
                await agen.aclose()
            except Exception:                              # noqa: BLE001
                pass

    return StreamingResponse(
        _generator(),
        media_type="text/event-stream",
        headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
    )


@router.get("/news/feed")
async def get_news_feed(limit: int = 40,
                        user_id: Optional[int] = Depends(_news_user_id)):
    """Merged news across whatever this user asked to monitor.

    The watchlist IS the subscription: a ticker appears here because someone
    added it. Served from the store, so opening the page is a local read.
    Tickers the store has never seen are ingested once, in parallel, and only
    those -- a warm watchlist costs nothing.
    """
    from app.backend.services import news_ingest, news_store

    tickers = news_ingest.watchlist_tickers(user_id=user_id)
    if not tickers:
        return {"tickers": [], "articles": [], "cold": []}

    cold = [t for t in tickers
            if not news_store.is_fresh(t, _NEWS_MAX_AGE_MINUTES)]
    if cold:
        await asyncio.gather(*[news_ingest.ingest_ticker(t) for t in cold],
                             return_exceptions=True)

    items = news_store.get_items_multi(tickers, limit=limit)
    return {"tickers": tickers, "cold": cold,
            "articles": [_news_article(i) for i in items]}


@router.get("/news/terminal")
async def get_news_terminal(scope: Optional[str] = None, min_importance: int = 0, sort: str = "latest",
                            hours: int = 48, ticker: Optional[str] = None, limit: int = 150,
                            user_id: Optional[int] = Depends(_news_user_id)):
    """The news terminal: stories (clustered news + non-routine filings) across a scope, scored and ranked.

    scope: mine (holdings + watchlist) | holdings | watchlist | covered; omitted -> mine, or covered when the reader
    follows nothing. Served from the stores the sweeps write; see services/news_terminal.py.
    """
    from app.backend.services import news_ingest, news_store, news_terminal
    # A ticker the store has never polled (just added to a watchlist) is ingested once here, as the old feed did;
    # everything else is the sweep's job, so a warm scope costs nothing.
    if scope == "ticker" and ticker:
        sc, tickers = "ticker", [ticker.strip().upper()]
    else:
        sc = scope if scope in news_terminal.SCOPES else await asyncio.to_thread(news_terminal.default_scope, user_id)
        tickers = await asyncio.to_thread(news_terminal.scope_tickers, sc, user_id)
    # one company (the report's News tab) keeps the old per-ticker endpoint's 15-minute freshness
    max_age = _NEWS_MAX_AGE_MINUTES if sc == "ticker" else 60 * 24 * 365
    never = (await asyncio.to_thread(
        lambda: [t for t in tickers if not news_store.is_fresh(t, max_age)]))[:12]
    if never:
        await asyncio.gather(*[news_ingest.ingest_ticker(t) for t in never], return_exceptions=True)
    scope = sc
    return await asyncio.to_thread(
        news_terminal.feed, scope, user_id, min_importance=min_importance,
        sort="top" if sort == "top" else "latest", hours=hours, ticker=ticker, limit=max(1, min(limit, 300)))


@router.get("/earnings-calendar")
async def get_earnings_calendar(scope: Optional[str] = None, days: int = 60, ticker: Optional[str] = None,
                                user_id: Optional[int] = Depends(_news_user_id)):
    """Next results date, FMP consensus and last quarter's actual vs estimate per ticker in the scope, with the
    results filing linked as soon as the filing watcher sees it. See services/earnings_board.py."""
    from app.backend.services import earnings_board
    return await asyncio.to_thread(earnings_board.calendar, scope, user_id, days=days, ticker=ticker)


@router.get("/news/{ticker}")
async def get_news(ticker: str, limit: int = 8):
    """Latest news for one ticker, served from the store.

    This used to call FMP on every page open, filter to an allow-list of about
    twenty-five western domains, and return nothing at all for HK or SG --
    FMP publishes no news rows for either venue. It now reads the local store,
    which is filled by adapters that already route by market (US to FMP, HK to
    AKShare and HKEXnews, SG to yfinance), and ingests on the spot only when a
    ticker has never been polled.

    Provenance rides along per item as `tier` rather than deciding what is
    shown. An unrecognised Chinese or Singaporean publisher is the only
    coverage those tickers have.
    """
    from app.backend.services import news_ingest, news_store

    sym = (ticker or "").strip().upper()
    if not sym:
        raise HTTPException(status_code=400, detail="ticker required")

    if not news_store.is_fresh(sym, _NEWS_MAX_AGE_MINUTES):
        try:
            await news_ingest.ingest_ticker(sym)
        except Exception as exc:                           # noqa: BLE001
            logger.warning("news ingest on read failed for %s: %s", sym, exc)

    items = news_store.get_items(sym, limit=limit)
    return {"ticker": sym, "articles": [_news_article(i) for i in items],
            "no_coverage": not items}


# ── GET /analysis/financials/{ticker} ────────────────────────────────────────

def _sg_financial_items(rows: list, period: str, industry: Optional[str] = None) -> list[dict]:
    """Chart items from engine line items, oldest first. Pure (no I/O) so it can be tested.

    * operating income is the REPORTED line, as on the report's statements and in the workbook;
    * a year whose cost classification breaks from its own history is marked `not_comparable`
      (src/tools/financial_statements.noncomparable_flags, the test the other two surfaces run);
    * a bank's revenue is total income (NII + non-interest income), never FMP's gross revenue.
    """
    from datetime import datetime as _dt
    from src.tools.financial_statements import noncomparable_flags

    recs = []
    for li in rows:
        d = li.model_dump() if hasattr(li, "model_dump") else dict(li)
        rp = str(d.get("report_period") or d.get("date") or "")[:10]
        recs.append({"_date": rp, **d})
    recs.sort(key=lambda x: x["_date"])
    is_bank = "bank" in str(industry or "").lower()
    flags = [None] * len(recs) if (is_bank or period == "quarter") else noncomparable_flags(recs)
    bank_ti = None
    if is_bank:
        # One derivation across the series (financial_statements.bank_total_income_series): a year that
        # cannot be put on NII + non-interest income is not comparable, never FMP's revenue.
        from src.tools.financial_statements import bank_total_income_series
        bank_ti = bank_total_income_series(recs) if period != "quarter" else None
        if bank_ti:
            flags = [w for _v, w in bank_ti]
    items = []
    for idx, (rec, why) in enumerate(zip(recs, flags)):
        rp = rec["_date"]
        if period == "quarter":
            try:
                dd = _dt.strptime(rp, "%Y-%m-%d")
                label = f"Q{(dd.month - 1) // 3 + 1} {dd.year}"
            except ValueError:
                label = rp
        else:
            label = f"FY{rp[:4]}" if rp else "—"
        revenue = rec.get("revenue")
        if is_bank:
            from src.agents.analysis.dcf_agent import _bank_total_income
            revenue = bank_ti[idx][0] if bank_ti else _bank_total_income(rec)
        item = {"date": rp, "period_label": label, "revenue": revenue,
                "net_income": rec.get("net_income"), "operating_income": rec.get("operating_income")}
        if why:
            item["not_comparable"] = why
        items.append(item)
    return items


@router.get("/financials/{ticker}")
async def get_financials(ticker: str, period: str = "annual"):
    """
    Fetch income-statement time-series.
    HK tickers (numeric, e.g. "06862" or "06862.HK") → AKShare via search_hk_line_items.
    All others → FMP API.
    period: "annual"  → last 5 fiscal years
            "quarter" → last 20 quarters (~5 years)
    Returns items sorted oldest→newest with:
      date, period_label, revenue, net_income, operating_income
    """
    from datetime import datetime as _dt

    sym = ticker.strip().upper()

    # ── HK ticker path ────────────────────────────────────────────────────────
    try:
        from src.tools.hk.ticker import is_hk_ticker, to_canonical
        _hk = is_hk_ticker(sym)
    except Exception:
        _hk = False

    if _hk:
        try:
            from src.tools.hk.line_items import search_hk_line_items
            canonical   = to_canonical(sym)
            period_arg  = "quarterly" if period == "quarter" else "annual"
            limit       = 20 if period == "quarter" else 5
            rows = await asyncio.to_thread(
                search_hk_line_items,
                canonical,
                ["revenue", "operating_income", "net_income"],
                end_date=_dt.now().strftime("%Y-%m-%d"),
                period=period_arg,
                limit=limit,
            )
        except Exception as exc:
            raise HTTPException(status_code=500, detail=f"AKShare financials error: {exc}")

        items = []
        for li in rows:
            report_period = getattr(li, "report_period", None) or ""
            # Build a readable label: "FY2024" or "Q3 2024"
            if period == "quarter":
                # report_period is typically "2024-09-30"
                try:
                    d = _dt.strptime(report_period[:10], "%Y-%m-%d")
                    q = (d.month - 1) // 3 + 1
                    label = f"Q{q} {d.year}"
                except Exception:
                    label = report_period[:10]
            else:
                year = report_period[:4] if report_period else "—"
                label = f"FY{year}"

            items.append({
                "date":             report_period[:10],
                "period_label":     label,
                "revenue":          getattr(li, "revenue", None),
                "net_income":       getattr(li, "net_income", None),
                "operating_income": getattr(li, "operating_income", None),
            })

        # Sort oldest → newest
        items.sort(key=lambda x: x["date"])
        ccy = next((getattr(li, "currency", None) for li in rows if getattr(li, "currency", None)), None)
        return {"ticker": sym, "period_type": period, "currency": ccy, "items": items}

    # ── SGX ticker path (yfinance) ────────────────────────────────────────────
    # FMP Starter plan returns 402 Payment Required for .SI tickers. Route
    # to yfinance via search_sg_line_items — same pattern as HK → AKShare.
    try:
        from src.tools.sg.ticker import is_sg_ticker
        _sg = is_sg_ticker(sym)
    except Exception:
        _sg = False

    if _sg:
        # Owner request 2026-11-27 (Singtel FY2025): the chart read yfinance directly (operating income 1,146.6m)
        # while the report's statements and the Excel export read FMP through search_line_items (2,366.2m). One
        # source for all three: the engine's own line-item path (FMP first, yfinance only when FMP serves
        # nothing), the same comparability test, and a bank's total income rather than its gross revenue.
        try:
            from src.tools.api import get_company_industry, search_line_items
            period_arg = "quarterly" if period == "quarter" else "annual"
            limit = 20 if period == "quarter" else 5
            rows = await asyncio.to_thread(
                search_line_items,
                sym,
                ["revenue", "operating_income", "net_income", "cost_of_revenue", "gross_profit",
                 "interest_income", "interest_expense"],
                _dt.now().strftime("%Y-%m-%d"),
                period_arg,
                limit,
            )
            industry = await asyncio.to_thread(get_company_industry, sym)
        except Exception as exc:
            raise HTTPException(status_code=500, detail=f"financials error for {sym}: {exc}")
        ccy = next((getattr(li, "currency", None) for li in (rows or []) if getattr(li, "currency", None)), None)
        return {"ticker": sym, "period_type": period, "currency": ccy,
                "items": _sg_financial_items(rows or [], period, industry)}

    # ── US / non-HK / non-SG path (FMP) ───────────────────────────────────────
    try:
        import requests as _req
    except ImportError:
        raise HTTPException(status_code=503, detail="requests package not installed")

    fmp_key = _get_fmp_key()
    if not fmp_key:
        raise HTTPException(status_code=503, detail="FMP_API_KEY not configured — add it to .env.local")

    base = "https://financialmodelingprep.com/stable/income-statement"
    if period == "quarter":
        url = f"{base}?symbol={sym}&period=quarter&limit=20&apikey={fmp_key}"
    else:
        url = f"{base}?symbol={sym}&limit=5&apikey={fmp_key}"

    import time as _time

    # Retry with backoff on 429 (FMP rate limit) — backfill may be consuming quota
    raw = None
    last_exc = None
    for attempt in range(3):
        try:
            resp = await asyncio.to_thread(lambda: _req.get(url, timeout=15))
            if resp.status_code == 429:
                wait = 5 * (attempt + 1)
                logger.warning("FMP 429 on income-statement for %s, retry %d in %ds", sym, attempt + 1, wait)
                await asyncio.to_thread(lambda: _time.sleep(wait))
                continue
            resp.raise_for_status()
            raw = resp.json()
            break
        except Exception as exc:
            last_exc = exc
            if attempt < 2:
                await asyncio.to_thread(lambda: _time.sleep(3))
    if raw is None:
        raise HTTPException(status_code=500, detail=str(last_exc or "FMP rate limited after retries"))

    if not isinstance(raw, list):
        raise HTTPException(status_code=502, detail="Unexpected FMP response")

    # Sort oldest → newest
    raw_sorted = sorted(raw, key=lambda x: x.get("date", ""))

    items = []
    for row in raw_sorted:
        cal_year = row.get("fiscalYear", "") or row.get("calendarYear", "")
        per      = row.get("period", "FY")
        if per == "FY":
            label = f"FY{cal_year}"
        else:
            label = f"{per} {cal_year}"

        items.append({
            "date":             row.get("date", ""),
            "period_label":     label,
            "revenue":          row.get("revenue"),
            "net_income":       row.get("netIncome"),
            "operating_income": row.get("operatingIncome"),
        })

    ccy = next((r.get("reportedCurrency") for r in raw_sorted if r.get("reportedCurrency")), None)
    return {"ticker": sym, "period_type": period, "currency": ccy, "items": items}


# ── GET /analysis/summary ─────────────────────────────────────────────────────

@router.get("/summary")
async def get_summary():
    try:
        return await asyncio.to_thread(analysis_service.get_archive_summary)
    except Exception:
        raise internal_error(logger, "get_archive_summary")


# ── POST /analysis/research-summary ──────────────────────────────────────────

class ResearchSummaryRequest(BaseModel if False else object):
    pass

from pydantic import BaseModel as _BaseModel

class _ResearchSummaryReq(_BaseModel):
    run_id: str
    ticker: str
    industry_brief: Optional[str] = None
    deep_research: Optional[str] = None

_RESEARCH_SUMMARY_PROMPT = """You are a senior equity analyst covering U.S. financials. Summarize the research section from deep research and industry intelligence brief into 200 words across four dimensions.

Output format rules (strictly follow):
- Each dimension must start with its label on its own line (e.g. "Industry Structure"), followed by 1-3 bullet points starting with "•"
- Do NOT use markdown bold (**), asterisks, or any special characters for headers
- Write in complete, professional sentences
- Separate each section with a blank line
- Total output must not exceed 200 words

Dimensions to cover:
1. Industry Structure — moat durability, competitive dynamics, 3-year tailwinds/headwinds
2. Corporate Developments — board changes, capital accretion, DU/AI platform progress
3. Growth Potential — guaranteed book expansion, g-fee revenue growth, origination cycle recovery; quantify where possible
4. Key Risks — top 2-3 KPI thresholds that would invalidate the thesis

Tone: precise, evidence-based, investment-grade. Written for a portfolio manager forming a view in under 5 minutes.

---
INDUSTRY INTELLIGENCE BRIEF:
{industry_brief}

---
DEEP RESEARCH:
{deep_research}
"""

@router.post("/research-summary")
async def post_research_summary(body: _ResearchSummaryReq, request: Request, db: Session = Depends(get_db)):
    """Generate a 200-word analyst summary from industry brief + deep research via Qwen.
    Result is cached in DB by run_id — subsequent calls for the same run return instantly.

    Security review 2026-12-09 (B3): the summary is shared by every reader of the run, so it is built from the run's
    STORED brief and research, for a run the caller may read (a system run, their own, or any run for an admin) --
    never from text in the request (that let one account write any report's summary, and made this an unmetered LLM
    endpoint). The request's industry_brief / deep_research fields are accepted and ignored."""
    from app.backend.database.models import ResearchSummaryCache

    # ── Reject empty run_id — prevents caching a stale summary that would be
    # served to every subsequent streaming session (all share run_id='').
    if not body.run_id or not body.run_id.strip():
        raise HTTPException(status_code=400, detail="run_id is required")

    # ── The caller must be able to read the run (cached or not) ───────────────
    src_ = await asyncio.to_thread(analysis_service.get_research_sources, body.run_id)
    if src_ is None:
        raise HTTPException(status_code=404, detail="Run not found")
    _caller = _get_user(request, db)
    if not (src_["user_id"] is None or _is_admin_user(_caller)
            or (_caller is not None and _caller.id == src_["user_id"])):
        raise HTTPException(status_code=404, detail="Run not found")

    # ── Cache hit ──────────────────────────────────────────────────────────────
    cached = db.query(ResearchSummaryCache).filter(
        ResearchSummaryCache.run_id == body.run_id
    ).first()
    if cached:
        return {"summary": cached.summary, "cached": True}

    # ── Generate via Qwen, from the stored run ─────────────────────────────────
    industry_brief = (src_["industry_brief"] or "").strip()
    deep_research   = (src_["deep_research"]  or "").strip()

    if not industry_brief and not deep_research:
        raise HTTPException(status_code=400, detail="No source content provided")

    # ── Cross-contamination guard ─────────────────────────────────────────────
    # Prevent caching another ticker's research under the wrong run_id.
    # The frontend may send stale props during navigation transitions.
    _ticker_upper = body.ticker.upper() if body.ticker else ""
    _content_sample = (industry_brief + " " + deep_research)[:2000].upper()
    if _ticker_upper and _ticker_upper not in _content_sample:
        # Content doesn't mention the ticker — likely stale props from previous report
        raise HTTPException(
            status_code=400,
            detail=f"Content does not reference {_ticker_upper} — possible cross-contamination"
        )

    prompt = _RESEARCH_SUMMARY_PROMPT.format(
        industry_brief=industry_brief[:8000] or "(not available)",
        deep_research=deep_research[:8000]   or "(not available)",
    )

    api_key  = os.environ.get("DEEP_RESEARCH_API_KEY", "")
    base_url = os.environ.get("DEEP_RESEARCH_SEARCH_BASE_URL",
                              "https://dashscope-intl.aliyuncs.com/compatible-mode/v1")
    model    = os.environ.get("QWEN_MODEL", "qwen-plus")

    if not api_key:
        raise HTTPException(status_code=503, detail="DEEP_RESEARCH_API_KEY not configured")

    import httpx as _httpx

    async def _call_qwen() -> str:
        headers = {
            "Authorization": f"Bearer {api_key}",
            "Content-Type": "application/json",
        }
        payload: dict = {
            "model": model,
            "messages": [{"role": "user", "content": prompt}],
            "max_tokens": 600,
            "temperature": 0.3,
        }
        # Qwen 3.x thinking models can spend a long time on reasoning_content
        # that we don't need for a short summary — disable it via the
        # DashScope OpenAI-compatible API parameter.
        if "qwen3" in model.lower():
            payload["enable_thinking"] = False

        last_err: Exception | None = None
        for attempt in range(3):
            try:
                async with _httpx.AsyncClient(timeout=120) as client:
                    r = await client.post(f"{base_url}/chat/completions",
                                          headers=headers, json=payload)
                    if r.status_code >= 400:
                        body_text = r.text[:500]
                        logger.error(
                            "research-summary Qwen HTTP %s (attempt %d): %s",
                            r.status_code, attempt + 1, body_text,
                        )
                        r.raise_for_status()
                    resp = r.json()
                    content = resp["choices"][0]["message"]["content"]
                    if content is None:
                        # Thinking models may return content=null; fall back to reasoning
                        content = resp["choices"][0]["message"].get("reasoning_content", "")
                    return (content or "").strip()
            except _httpx.TimeoutException as exc:
                last_err = exc
                logger.warning("research-summary Qwen timeout (attempt %d)", attempt + 1)
                if attempt < 2:
                    import asyncio
                    await asyncio.sleep(2 * (attempt + 1))
            except _httpx.HTTPStatusError as exc:
                last_err = exc
                if attempt < 2 and exc.response.status_code in (429, 500, 502, 503):
                    import asyncio
                    await asyncio.sleep(2 * (attempt + 1))
                else:
                    raise
        raise last_err or RuntimeError("Qwen call failed after retries")

    try:
        summary = await _call_qwen()
    except Exception as exc:
        detail = str(exc) or type(exc).__name__
        logger.error("research-summary Qwen call failed: %s", detail)
        raise HTTPException(status_code=502, detail=f"LLM call failed: {detail}")

    # ── Persist to DB ──────────────────────────────────────────────────────────
    try:
        row = ResearchSummaryCache(
            run_id=body.run_id,
            ticker=body.ticker,
            summary=summary,
        )
        db.add(row)
        db.commit()
    except Exception as exc:
        logger.warning("Failed to cache research summary: %s", exc)
        db.rollback()

    return {"summary": summary, "cached": False}


# ── Interactive valuation agent (owner, 2026-10-03) ──────────────────────────
# The user sees the agent work the estimate out, changes what they disagree with,
# and the change flows to the page, the PDF and the workbook through one override
# that is applied on read (estimate_override_service). The agent answers questions
# about its reasoning and PROPOSES overrides; only the user's save writes one.

class _EstimateOverrideReq(_BaseModel):
    ticker: str
    overrides: dict
    note: Optional[str] = None


class _EstimateAskReq(_BaseModel):
    ticker: str
    question: str
    history: Optional[list[dict]] = None


def _run_in_plan_history(run_id: str, request: Request, db: Session) -> None:
    """Plan history window on a single run (pricing 2026-11-28); a no-op unless BILLING_ENFORCED."""
    from app.backend.services import billing as _billing
    try:
        _billing.check_run_history(_get_user(request, db), run_id)
    except _billing.LimitReached as _lr:
        raise HTTPException(status_code=402, detail=_lr.detail)


def _owned_run_or_404(run_id: str, request: Request, db: Session, apply_overrides: bool = True) -> tuple[Optional[int], dict]:
    _run_in_plan_history(run_id, request, db)
    user_id = _get_user_id(request, db)
    result = analysis_service.get_run_result(run_id, user_id=user_id, apply_overrides=apply_overrides)
    if result is None:
        raise HTTPException(status_code=404, detail="Run not found")
    return user_id, result


@router.get("/runs/{run_id}/estimates")
async def get_estimate_override(run_id: str, request: Request, ticker: str, db: Session = Depends(get_db)):
    from app.backend.services import estimate_override_service as eo
    _owned_run_or_404(run_id, request, db, apply_overrides=False)
    rec = await asyncio.to_thread(eo.get_active, run_id, canonical_ticker(ticker))
    return {"override": rec}


@router.post("/runs/{run_id}/estimates/preview")
async def preview_estimate_override(run_id: str, body: _EstimateOverrideReq, request: Request, db: Session = Depends(get_db)):
    """Recompute the forecast, the DCF leg, the blend and the targets with the user's numbers; nothing is saved."""
    from app.backend.services import estimate_override_service as eo
    _, result = await asyncio.to_thread(_owned_run_or_404, run_id, request, db, False)
    t = canonical_ticker(body.ticker)
    try:
        return await asyncio.to_thread(eo.recompute, result, t, body.overrides)
    except KeyError:
        raise HTTPException(status_code=404, detail="No valuation for that ticker in this run")
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc))


@router.put("/runs/{run_id}/estimates")
async def save_estimate_override(run_id: str, body: _EstimateOverrideReq, request: Request, db: Session = Depends(get_db)):
    """Save the override (one active per run and ticker) and return the run as every surface now reads it."""
    from app.backend.services import estimate_override_service as eo
    await asyncio.to_thread(_require_run_writer, run_id, request, db)
    user_id, result = await asyncio.to_thread(_owned_run_or_404, run_id, request, db, False)
    t = canonical_ticker(body.ticker)
    try:
        res = await asyncio.to_thread(eo.recompute, result, t, body.overrides)
    except KeyError:
        raise HTTPException(status_code=404, detail="No valuation for that ticker in this run")
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc))
    rec = await asyncio.to_thread(eo.save, run_id, t, user_id, res["overrides"], body.note, res)
    updated = await asyncio.to_thread(analysis_service.get_run_result, run_id, user_id)
    return {"override": {k: rec[k] for k in ("id", "ticker", "note", "created_at")}, "result": res, "run": updated}


@router.delete("/runs/{run_id}/estimates")
async def clear_estimate_override(run_id: str, request: Request, ticker: str, db: Session = Depends(get_db)):
    """Revert to the agent's estimates: the override is deactivated, the stored run was never changed."""
    from app.backend.services import estimate_override_service as eo
    await asyncio.to_thread(_require_run_writer, run_id, request, db)
    user_id, _ = await asyncio.to_thread(_owned_run_or_404, run_id, request, db, False)
    t = canonical_ticker(ticker)
    n = await asyncio.to_thread(eo.clear, run_id, t)
    updated = await asyncio.to_thread(analysis_service.get_run_result, run_id, user_id)
    return {"cleared": n, "run": updated}


@router.post("/runs/{run_id}/estimates/ask")
async def ask_estimate_agent(run_id: str, body: _EstimateAskReq, request: Request, db: Session = Depends(get_db)):
    """Query the agent about its estimates. It answers from the run's trace and may propose an override."""
    from app.backend.services import estimate_agent_service as ea
    _, result = await asyncio.to_thread(_owned_run_or_404, run_id, request, db, True)
    t = canonical_ticker(body.ticker)
    if t not in ((result.get("data") or {}).get("dcf_range") or {}):
        raise HTTPException(status_code=404, detail="No valuation for that ticker in this run")
    try:
        return await asyncio.to_thread(ea.ask, result, t, body.question, body.history)
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc))
    except RuntimeError as exc:
        raise HTTPException(status_code=503, detail=str(exc))
    except Exception:
        logger.exception("estimate agent failed for %s", run_id)
        raise HTTPException(status_code=502, detail="The estimate agent did not answer")


@router.post("/runs/{run_id}/estimates/regenerate")
async def regenerate_pm_text(run_id: str, request: Request, ticker: str, db: Session = Depends(get_db)):
    """On the user's request only: rewrite the PM rationale and headline on the overridden run (one LLM call).
    The text rides the active override record and is applied on read; revert removes it with the override."""
    from app.backend.services import estimate_override_service as eo
    from app.backend.services import estimate_agent_service as ea
    await asyncio.to_thread(_require_run_writer, run_id, request, db)
    user_id, result = await asyncio.to_thread(_owned_run_or_404, run_id, request, db, True)
    t = canonical_ticker(ticker)
    rec = await asyncio.to_thread(eo.get_active, run_id, t)
    if not rec:
        raise HTTPException(status_code=409, detail="No active estimate override on this run; the PM text already matches the agent's valuation")
    try:
        pm = await asyncio.to_thread(ea.regenerate_pm, result, t)
    except KeyError:
        raise HTTPException(status_code=404, detail="No valuation for that ticker in this run")
    except Exception:
        logger.exception("PM regeneration failed for %s", run_id)
        raise HTTPException(status_code=502, detail="The portfolio manager did not answer")
    await asyncio.to_thread(eo.attach_pm, rec, pm)
    updated = await asyncio.to_thread(analysis_service.get_run_result, run_id, user_id)
    return {"pm": pm, "run": updated}
