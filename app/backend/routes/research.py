"""
app/backend/routes/research.py
================================
Research-Ideas endpoints.

  GET  /research/ideas                         -> list of ideas (SW46 + Complacency)

SW46 (Cassandra Unchained / Scion software-46 valuation):
  GET  /research/ideas/sw46                    -> latest cohort snapshot
  GET  /research/ideas/sw46/{ticker}           -> per-ticker detail
  POST /research/ideas/sw46/refresh            -> run cohort fresh & persist
  GET  /research/ideas/sw46/runs               -> historical run list

Complacency (Ackman-style 4-pillar equity screener):
  GET  /research/ideas/complacency             -> latest cohort snapshot
  GET  /research/ideas/complacency/{ticker}    -> per-ticker detail
  POST /research/ideas/complacency/refresh     -> run cohort fresh & persist
  GET  /research/ideas/complacency/runs        -> historical run list

Fund Flow (geographic rotation across regional equity ETFs):
  GET  /research/ideas/fundflow                -> latest snapshot
  GET  /research/ideas/fundflow/summary        -> just the summary brief
  GET  /research/ideas/fundflow/{region}       -> per-geography detail
  POST /research/ideas/fundflow/refresh        -> run fresh & persist
  GET  /research/ideas/fundflow/runs           -> historical run list
"""
from __future__ import annotations

import asyncio
import logging
import os
import traceback
from concurrent.futures import ThreadPoolExecutor, as_completed

from fastapi import APIRouter, Depends, HTTPException

from app.backend.database.models import User
from app.backend.routes.deps import require_user_or_service, operator_gate
from app.backend.services import sw46_storage, complacency_storage
from app.backend.services import momentum_storage
from app.backend.services import fundflow_storage
from app.backend.services import complacency_job_store as job_store
from app.backend.services import rate_limiter
from app.backend.services import contrarian_storage
from app.backend.services import hk50_storage
from src.research_ideas.sw46.runner import run_sw46
from src.research_ideas.sw46.universe import list_tickers as sw46_list_tickers
from src.research_ideas.hk50.runner import run_hk50
from src.research_ideas.hk50.universe import list_tickers as hk50_list_tickers
from src.research_ideas.complacency.runner import run_complacency, score_one_ticker
from src.research_ideas.complacency.universe import list_tickers as complacency_list_tickers
from src.research_ideas.momentum.runner import run_momentum
from src.research_ideas.momentum.universe import list_tickers as momentum_list_tickers
from src.research_ideas.fundflow.runner import run_fundflow
from src.research_ideas.fundflow.universe import list_regions as fundflow_list_regions
from src.research_ideas.contrarian.idea_generator import generate_idea_of_the_day
from src.research_ideas.contrarian.chat_agent import chat_turn as contrarian_chat_turn


logger = logging.getLogger(__name__)

router = APIRouter()


# ─── Background-task strong-reference set ────────────────────────────────
# Python's asyncio docs (3.11+) explicitly warn:
#   "The event loop only keeps WEAK references to tasks. A task that isn't
#    referenced elsewhere may get garbage-collected at any time, even
#    before it's done."
# So every asyncio.create_task() in this module MUST store the task in this
# set; otherwise the long-running Complacency refresh / force-qual / IoTD
# generation jobs get silently killed mid-flight, leaving the job_store
# row stuck in 'pending' status forever. The done-callback removes the
# task from the set once it completes (success or failure).
_BACKGROUND_TASKS: set[asyncio.Task] = set()


def _spawn_background(coro):
    """Wrap asyncio.create_task with strong-reference + done-cleanup."""
    task = asyncio.create_task(coro)
    _BACKGROUND_TASKS.add(task)
    task.add_done_callback(_BACKGROUND_TASKS.discard)

    def _on_done(t: asyncio.Task):
        try:
            exc = t.exception()
            if exc is not None:
                logger.exception(
                    "Background task %s crashed: %s",
                    t.get_name(), exc,
                )
        except asyncio.CancelledError:
            logger.warning("Background task %s was cancelled", t.get_name())
        except Exception:
            pass

    task.add_done_callback(_on_done)
    return task


async def _maybe_enqueue_research(job_id: str, kind: str, params: dict) -> bool:
    """Queue mode (Phase 2e): Redis available → run the job in the arq worker.

    Returns True when the job was enqueued. Returns False when Redis is
    unavailable or the enqueue fails — the caller then falls back to the
    in-process _spawn_background path, so production behaviour is unchanged
    until the Redis addon exists (Phase 2g).

    The job row is created by the route BEFORE this call; the worker task
    executes the same module-level _execute_* runner, which owns all job
    status transitions, so GET .../jobs/{job_id} polling works in both modes.
    """
    from app.backend.services import queue_client

    if not await queue_client.queue_mode_enabled():
        return False
    try:
        await queue_client.enqueue_research_job(job_id, kind, params)
        return True
    except Exception as exc:
        logger.warning(
            "research job %s (%s) enqueue failed (%s) — in-process fallback",
            job_id, kind, exc,
        )
        return False


# ─── Heartbeat — pulses progress_msg every 30s while a job is running ────
# Without this, the front-end toast text is frozen at the initial "scoring
# NVDA (force_qual)" message for the entire 5-10 min job, and the user
# can't tell if the backend is alive. The heartbeat thread writes
# "scoring NVDA (force_qual) · 3m 15s elapsed" every 30s so the toast
# updates live.
import threading
import time as _time


def _with_heartbeat(job_id: str, base_msg: str, work_fn):
    """
    Run `work_fn()` synchronously while a daemon thread updates the job's
    progress_msg with elapsed time every 30s. Returns the work_fn return
    value. Exceptions propagate.
    """
    stop_flag = threading.Event()
    start_ts = _time.time()

    def _pulse():
        while not stop_flag.wait(30):
            elapsed_s = int(_time.time() - start_ts)
            mm, ss = divmod(elapsed_s, 60)
            try:
                job_store.update_progress(
                    job_id, "running",
                    f"{base_msg} · {mm}m {ss}s elapsed",
                )
            except Exception:
                pass

    hb = threading.Thread(target=_pulse, name=f"hb-{job_id[:8]}", daemon=True)
    hb.start()
    try:
        return work_fn()
    finally:
        stop_flag.set()
        # Don't join hb; daemon will exit naturally. Joining adds latency
        # on the happy-path completion.


# ─── Idea catalogue ────────────────────────────────────────────────────────


@router.get("/ideas")
async def list_research_ideas():
    """Catalogue of research ideas. v1: SW46 + Complacency."""
    latest_sw46 = await asyncio.to_thread(sw46_storage.get_latest_sw46_run)
    latest_compl = await asyncio.to_thread(complacency_storage.get_latest_complacency_run)
    latest_hk50 = await asyncio.to_thread(hk50_storage.get_latest_hk50_run)
    latest_momentum = await asyncio.to_thread(momentum_storage.get_latest_momentum_run)
    latest_fundflow = await asyncio.to_thread(fundflow_storage.get_latest_fundflow_run)

    sw46_meta = {
        "id": "sw46",
        "name": "Burry - SW50 Screener",
        "blurb": (
            "Replication of Michael Burry's Cassandra Unchained / Scion screen, "
            "updated to the 3 Dec 2026 ranking of 60 covered names including "
            "the Generals. SBC cost on the issuance basis (Tragic Algebra, "
            "TT / NEAR-TT / NOT-TT), fully adjusted ROIC that keeps restricted "
            "and regulated cash in the capital base, the five-tier AI "
            "Competitive Threat ladder, and IV15 (the price that returns 15% a "
            "year over 15 years; can be negative). Shown beside his published "
            "figures; research only, not used by our valuation engine."
        ),
        "ticker_count": len(sw46_list_tickers()),
        "last_run_at": latest_sw46.get("created_at") if latest_sw46 else None,
        "last_pooled_delta_e": latest_sw46.get("cohort_pooled_delta_e") if latest_sw46 else None,
        "headline_metric_label": "Pooled ΔE",
    }

    complacency_meta = {
        "id": "complacency",
        "name": "Ackman - Retail Complacency",
        "blurb": (
            "Bill Ackman-style equity screener: detects when price has "
            "decoupled from fundamentals across Valuation, Behavioral, "
            "Technical, and Quality pillars. Composite ≥6/8 + all pillars ≥1 "
            "flags structural complacency."
        ),
        "ticker_count": len(complacency_list_tickers()),
        "last_run_at": latest_compl.get("created_at") if latest_compl else None,
        "last_gate_passers": latest_compl.get("gate_passers") if latest_compl else None,
        "headline_metric_label": "Gate passers",
    }

    # "Research Idea of the Day" — AI-generated contrarian deep-value
    # hypothesis. v1 surfaces just the meta + the latest idea's headline.
    latest_iotd = await asyncio.to_thread(contrarian_storage.get_latest_idea)
    shortlist_count = len(await asyncio.to_thread(contrarian_storage.list_shortlist, 100))
    iotd_meta = {
        "id": "idea_of_the_day",
        "name": "Research Idea of the Day",
        "blurb": (
            "AI-generated deep-value, asymmetric, contrarian hypothesis "
            "with live web-search backing. Discuss with the agent to "
            "stress-test, then add to your shortlist if it earns conviction."
        ),
        "ticker_count": shortlist_count,         # repurposed: # shortlisted
        "headline_metric_label": "Shortlisted",
        "is_ai_generated": True,
        "last_run_at": latest_iotd.get("generated_at") if latest_iotd else None,
        "latest_idea_ticker": latest_iotd.get("ticker") if latest_iotd else None,
        "latest_idea_id": latest_iotd.get("idea_id") if latest_iotd else None,
        "latest_idea_hypothesis": latest_iotd.get("hypothesis") if latest_iotd else None,
        "latest_idea_conviction": latest_iotd.get("conviction_score") if latest_iotd else None,
        # Richer fields for the hero-card excerpt (mode + thematic context
        # + catalyst preview). All optional — frontend renders gracefully
        # if any are null.
        "latest_idea_mode": latest_iotd.get("idea_mode") if latest_iotd else None,
        "latest_idea_region": latest_iotd.get("region") if latest_iotd else None,
        "latest_idea_sector": latest_iotd.get("sector") if latest_iotd else None,
        "latest_idea_company": latest_iotd.get("company_name") if latest_iotd else None,
        "latest_idea_theme": (
            (latest_iotd.get("theme") or latest_iotd.get("industry_theme"))
            if latest_iotd else None
        ),
        "latest_idea_catalyst": latest_iotd.get("primary_catalyst") if latest_iotd else None,
        "latest_idea_vehicle": latest_iotd.get("expression_vehicle") if latest_iotd else None,
    }

    # HK50 — "Long China / HK" two-screener cohort. The hero card shows the
    # top-5 of each screen, so build those preview lists from the latest run.
    def _top5(results: list, key: str) -> list[dict]:
        ranked = sorted(results, key=lambda r: (r.get(key) or 0.0), reverse=True)[:5]
        return [
            {
                "ticker": r.get("ticker"),
                "name": r.get("name"),
                "score": r.get(key),
            }
            for r in ranked
        ]

    hk50_results = (latest_hk50.get("results") or []) if latest_hk50 else []
    hk50_meta = {
        "id": "hk50",
        "name": "Long China / Hong Kong",
        "blurb": (
            "A 50-name China/Hong Kong universe scored by two independent "
            "0-100 screens — High Growth and High Dividend — and valued with "
            "the SW50 IV15 method (Tragic Algebra owner earnings, fully "
            "adjusted ROIC, capital cycle; AICT for software / internet names). "
            "Toggle between the Growth and Dividend rankings."
        ),
        "ticker_count": len(hk50_list_tickers()),
        "last_run_at": latest_hk50.get("created_at") if latest_hk50 else None,
        "last_avg_growth": latest_hk50.get("avg_growth") if latest_hk50 else None,
        "last_avg_dividend": latest_hk50.get("avg_dividend") if latest_hk50 else None,
        "headline_metric_label": "Avg Growth / Dividend",
        "top5_growth": _top5(hk50_results, "growth_score"),
        "top5_dividend": _top5(hk50_results, "dividend_score"),
    }

    # Momentum — dual-direction (LONG + SHORT) sector + ticker screen. The
    # hero card shows the top accelerating-up sectors (long tailwinds) and
    # accelerating-down sectors (short tailwinds), plus lead long/short names.
    def _sector_preview(sectors: list, want_long: bool) -> list[dict]:
        sign = 1 if want_long else -1
        picked = [
            s for s in sectors
            if (s.get("composite") or 0.0) * sign > 0
        ]
        picked.sort(key=lambda s: (s.get("composite") or 0.0), reverse=want_long)
        return [
            {
                "etf": s.get("etf"),
                "label": s.get("label") or s.get("sector"),
                "composite": s.get("composite"),
                "verdict": s.get("verdict"),
            }
            for s in picked[:4]
        ]

    def _lead_tickers(results: list, direction: str) -> list[dict]:
        picked = [r for r in results if r.get("direction") == direction]
        picked.sort(key=lambda r: (r.get("rank") or 9999))
        return [
            {
                "ticker": r.get("ticker"),
                "name": r.get("name"),
                "verdict": r.get("verdict"),
                "composite": r.get("composite"),
                "sector_aligned": r.get("sector_aligned"),
                "sector": r.get("sector") or r.get("sector_etf"),
            }
            for r in picked[:5]
        ]

    mom_sectors = (latest_momentum.get("sectors") or []) if latest_momentum else []
    mom_results = (latest_momentum.get("results") or []) if latest_momentum else []
    momentum_meta = {
        "id": "momentum",
        "name": "Momentum Indicator (US Stocks)",
        "blurb": (
            "Two-layer signed-momentum screen across US sector ETFs and "
            "tickers. Three pillars — STATE (trend), TURN (MACD/SMA/RSI "
            "inflection), ACCELERATION (ROC-of-ROC, ADX, volume) — combine "
            "into a -6..+6 composite. Surfaces both LONG (turning/accelerating "
            "up) and SHORT (turning/accelerating down) ideas, with a "
            "sector-alignment overlay flagging the highest-conviction names."
        ),
        "ticker_count": len(momentum_list_tickers()),
        "last_run_at": latest_momentum.get("created_at") if latest_momentum else None,
        "as_of": latest_momentum.get("as_of") if latest_momentum else None,
        "long_count": latest_momentum.get("long_count") if latest_momentum else None,
        "short_count": latest_momentum.get("short_count") if latest_momentum else None,
        "headline_metric_label": "Long / Short",
        "is_dual_direction": True,
        "top_long_sectors": _sector_preview(mom_sectors, want_long=True),
        "top_short_sectors": _sector_preview(mom_sectors, want_long=False),
        "lead_long_tickers": _lead_tickers(mom_results, "LONG"),
        "lead_short_tickers": _lead_tickers(mom_results, "SHORT"),
    }

    # Fund Flow — geographic rotation screen. The hero card shows the
    # strongest inflow and outflow geographies plus the summary headline, so
    # the catalogue conveys "where money is going" without a drill-in.
    def _flow_preview(regions: list, want_inflow: bool) -> list[dict]:
        sign = 1 if want_inflow else -1
        picked = [r for r in regions if (r.get("composite") or 0.0) * sign > 0]
        picked.sort(key=lambda r: (r.get("composite") or 0.0), reverse=want_inflow)
        return [
            {
                "region": r.get("region"),
                "label": r.get("label"),
                "emoji": r.get("emoji"),
                "composite": r.get("composite"),
                "verdict": r.get("verdict"),
                "rel_flow_z": r.get("rel_flow_z"),
                "implied_flow_21d": r.get("implied_flow_21d"),
            }
            for r in picked[:4]
        ]

    ff_regions = (latest_fundflow.get("regions") or []) if latest_fundflow else []
    ff_summary = (latest_fundflow.get("summary") or {}) if latest_fundflow else {}
    fundflow_meta = {
        "id": "fundflow",
        "name": "Fund Flow (Geographic)",
        "blurb": (
            "Where money is moving across the key regional equity ETFs — US, "
            "Europe, Japan, Korea, China, India, Hong Kong, Singapore and "
            "Indonesia. The same three-pillar signed engine as the sector "
            "momentum screen, applied to money instead of price: PRESSURE "
            "(flow versus a region's own baseline), TURN (fresh inflection), "
            "ACCELERATION (is it strengthening) sum to a -6..+6 composite. "
            "Measured issuer creation/redemption corroborates the tape, and a "
            "rotation overlay shows who is winning share of the world's bid."
        ),
        "ticker_count": len(fundflow_list_regions()),
        "last_run_at": latest_fundflow.get("created_at") if latest_fundflow else None,
        "as_of": latest_fundflow.get("as_of") if latest_fundflow else None,
        "long_count": latest_fundflow.get("inflow_count") if latest_fundflow else None,
        "short_count": latest_fundflow.get("outflow_count") if latest_fundflow else None,
        "headline_metric_label": "Inflow / Outflow",
        "is_dual_direction": True,
        "flow_headline": ff_summary.get("headline"),
        "flow_regime": ff_summary.get("regime"),
        "flow_summary_source": ff_summary.get("summary_source"),
        "top_inflow_regions": _flow_preview(ff_regions, want_inflow=True),
        "top_outflow_regions": _flow_preview(ff_regions, want_inflow=False),
    }

    hundred_q_summary = await asyncio.to_thread(_hundred_q_storage().get_cohort_summary)
    hundred_q_tier_counts = (hundred_q_summary or {}).get("tier_counts") or {}
    hundred_q_meta = {
        "id": "hundred_q",
        "name": "100-Question Screener",
        "blurb": (
            "FengHe Asset Management-style systematic funnel: ~100 quality, "
            "balance-sheet, moat, governance, valuation, and catalyst "
            "questions, scored quant-first (deterministic FMP/EDGAR checks) "
            "with an event-triggered LLM qualitative overlay. Composite "
            "≥65% = Active Pass, 55-64% = On-Deck, <55% = Cool-off "
            "(180-day lockout)."
        ),
        "ticker_count": (hundred_q_summary or {}).get("ticker_count", 0),
        "last_run_at": ((hundred_q_summary or {}).get("latest_run") or {}).get("created_at"),
        "active_pass_count": hundred_q_tier_counts.get("active_pass", 0),
        "on_deck_count": hundred_q_tier_counts.get("on_deck", 0),
        "cooloff_count": hundred_q_tier_counts.get("cooloff", 0),
        "headline_metric_label": "Active Pass",
    }

    return {
        "ideas": [
            iotd_meta, sw46_meta, complacency_meta, hk50_meta,
            momentum_meta, fundflow_meta, hundred_q_meta,
        ]
    }


# ─── Research Idea of the Day (contrarian deep-value) ────────────────────


@router.get("/ideas/idea-of-the-day")
async def get_idea_of_the_day():
    """Latest non-deleted idea, or empty payload if none."""
    try:
        idea = await asyncio.to_thread(contrarian_storage.get_latest_idea)
        if not idea:
            return {"idea": None}
        shortlisted = await asyncio.to_thread(contrarian_storage.is_shortlisted, idea["idea_id"])
        idea["_shortlisted"] = shortlisted
        return {"idea": idea}
    except Exception as exc:
        tb = traceback.format_exc()
        logger.exception("get_idea_of_the_day failed: %s", exc)
        raise HTTPException(status_code=500, detail=f"{exc}\n\n{tb}")


@router.get("/ideas/idea-of-the-day/list")
async def list_recent_ideas(limit: int = 10):
    """Recent generated ideas (non-deleted), most-recent first."""
    try:
        ideas = await asyncio.to_thread(contrarian_storage.list_ideas, limit, False)
        return {"ideas": ideas}
    except Exception as exc:
        tb = traceback.format_exc()
        logger.exception("list_recent_ideas failed: %s", exc)
        raise HTTPException(status_code=500, detail=f"{exc}\n\n{tb}")


def _execute_idea_gen_job(job_id: str, mode: str | None = None) -> None:
    """Background worker for idea generation (~30-90s via Qwen web search)."""
    base_msg = (
        f"Qwen searching the web for contrarian opportunities (mode: {mode})"
        if mode else
        "Qwen searching the web for contrarian opportunities"
    )
    job_store.update_progress(job_id, "running", base_msg)
    try:
        # Exclude tickers from the last 7 generated ideas to avoid same-day duplicates
        recent = contrarian_storage.list_ideas(limit=7, include_deleted=True)
        exclude = [r.get("ticker") for r in recent if r.get("ticker")]

        idea = _with_heartbeat(
            job_id, base_msg,
            lambda: generate_idea_of_the_day(exclude_tickers=exclude, mode=mode),
        )
        if not idea:
            job_store.fail_job(job_id, "generation returned empty (Qwen failed or invalid JSON)")
            return
        contrarian_storage.save_idea(idea)

        # Best-effort Slack push (no-op if SLACK_WEBHOOK_URL not set).
        # Manual generation triggers Slack same as the daily scheduler so
        # users can opt to fire ad-hoc ideas to the channel.
        try:
            import os as _os
            from src.research_ideas.contrarian.notifier import notify_slack
            notify_slack(idea, app_base_url=_os.environ.get("APP_BASE_URL"))
        except Exception as exc:
            logger.warning("Slack notify failed for idea %s: %s", idea.get("idea_id"), exc)

        job_store.complete_job(job_id, idea)
    except Exception as exc:
        logger.exception("idea-of-the-day generation job %s failed: %s", job_id, exc)
        job_store.fail_job(job_id, f"{type(exc).__name__}: {exc}")


@router.post("/ideas/idea-of-the-day/generate", dependencies=[Depends(operator_gate)])
async def trigger_idea_generation(
    mode: str | None = None,
    actor: User | None = Depends(require_user_or_service),
):
    """
    Kick off a new idea-of-the-day generation as a background job.

    Optional `mode` query param forces a specific generation methodology:
      'deep_value'           — bottom-up contrarian US single-stock pick
      'thematic_geographic'  — top-down country/region thesis → stock
      'thematic_sector'      — top-down industry trend → stock
      'special_situation'    — spin-off, M&A arb, restructuring

    If omitted, rotates daily based on date.
    """
    valid_modes = {"deep_value", "thematic_geographic", "thematic_sector", "special_situation"}
    if mode is not None and mode not in valid_modes:
        raise HTTPException(
            status_code=400,
            detail=f"Invalid mode: {mode!r}. Valid: {sorted(valid_modes)}",
        )

    in_flight = job_store.find_in_flight_job("idea_of_the_day_gen")
    if in_flight:
        return {**in_flight, "deduped": True}

    # Per-user rate limits (Phase 3c) — after dedupe, so re-attaching to an
    # in-flight job never consumes quota. Service calls (actor None) exempt.
    await rate_limiter.check_limits(
        user=actor, scope="research",
        daily_limit=30, concurrent_limit=2, slot_ttl_seconds=2100,
    )

    job_id = job_store.create_job("idea_of_the_day_gen",
                                  user_id=actor.id if actor else None)

    if not await _maybe_enqueue_research(job_id, "idea_of_the_day_gen", {"mode": mode}):
        async def _run():
            await asyncio.to_thread(_execute_idea_gen_job, job_id, mode)

        _spawn_background(_run())
    return {"job_id": job_id, "status": "pending", "started_at": None, "deduped": False, "mode": mode}


@router.delete("/ideas/idea-of-the-day/{idea_id}", dependencies=[Depends(operator_gate)])
async def delete_idea(idea_id: str):
    """Soft-delete (preserves chat history). Admin-only (owner, 2026-12-05): the idea of the day is shared by every
    user, so a member could otherwise remove it for everyone."""
    try:
        ok = await asyncio.to_thread(contrarian_storage.soft_delete_idea, idea_id)
        if not ok:
            raise HTTPException(status_code=404, detail=f"Idea {idea_id} not found or already deleted")
        return {"deleted": True, "idea_id": idea_id}
    except HTTPException:
        raise
    except Exception as exc:
        tb = traceback.format_exc()
        logger.exception("delete_idea(%s) failed: %s", idea_id, exc)
        raise HTTPException(status_code=500, detail=f"{exc}\n\n{tb}")


@router.get("/ideas/idea-of-the-day/{idea_id}")
async def get_idea(idea_id: str):
    try:
        idea = await asyncio.to_thread(contrarian_storage.get_idea, idea_id)
        if not idea:
            raise HTTPException(status_code=404, detail=f"Idea {idea_id} not found")
        idea["_shortlisted"] = await asyncio.to_thread(
            contrarian_storage.is_shortlisted, idea_id,
        )
        return idea
    except HTTPException:
        raise
    except Exception as exc:
        tb = traceback.format_exc()
        logger.exception("get_idea(%s) failed: %s", idea_id, exc)
        raise HTTPException(status_code=500, detail=f"{exc}\n\n{tb}")


@router.get("/diag/llm-health")
async def diag_llm_health():
    """
    Diagnostic: which LLM env vars are set on this deployment, and can we
    actually reach Qwen? Returns presence-only for env vars (no key values
    are exposed). Helps debug "DEEP_RESEARCH_API_KEY missing or Qwen failed"
    surfacing in chat / qualitative scoring.

    Run via:  curl https://<your-railway-app>/research/diag/llm-health
    """
    import os as _os

    keys_to_check = [
        "DEEP_RESEARCH_API_KEY",
        "DEEP_RESEARCH_SEARCH_BASE_URL",
        "DEEP_RESEARCH_BASE_URL",
        "DEEP_RESEARCH_MODEL",
        "QWEN_MODEL",
        "COMPLACENCY_QUAL_MODEL",
        "CONTRARIAN_CHAT_MODEL",
        "ALIBABA_API_KEY",
        "DASHSCOPE_API_KEY",
        "TAVILY_API_KEY",
        "FMP_API_KEY",
        "ANTHROPIC_API_KEY",
    ]
    env_state = {
        k: {
            "set": bool(_os.environ.get(k)),
            "length": len(_os.environ.get(k, "")) if _os.environ.get(k) else 0,
        }
        for k in keys_to_check
    }

    # Live Qwen connectivity test — single tiny call so it costs ~$0.0001
    qwen_test: dict = {"ok": False, "error": None, "model": None, "base_url": None, "elapsed_ms": None}
    try:
        from openai import OpenAI
        import time as _time
        api_key = _os.environ.get("DEEP_RESEARCH_API_KEY")
        if not api_key:
            qwen_test["error"] = "DEEP_RESEARCH_API_KEY not set"
        else:
            base_url = _os.environ.get(
                "DEEP_RESEARCH_SEARCH_BASE_URL",
                "https://dashscope-intl.aliyuncs.com/compatible-mode/v1",
            )
            model = _os.environ.get("CONTRARIAN_CHAT_MODEL", "qwen3.6-plus")
            qwen_test["base_url"] = base_url
            qwen_test["model"] = model

            client = OpenAI(api_key=api_key, base_url=base_url, timeout=30)
            t0 = _time.time()
            resp = await asyncio.to_thread(
                lambda: client.chat.completions.create(
                    model=model,
                    messages=[{"role": "user", "content": "Reply with the single word: ok"}],
                    max_tokens=10,
                    temperature=0.0,
                )
            )
            qwen_test["elapsed_ms"] = int((_time.time() - t0) * 1000)
            content = (resp.choices[0].message.content or "").strip()[:30]
            qwen_test["ok"] = True
            qwen_test["sample_response"] = content
    except ImportError as exc:
        qwen_test["error"] = f"openai package not installed: {exc}"
    except Exception as exc:
        qwen_test["error"] = f"{type(exc).__name__}: {str(exc)[:300]}"

    # Throttle stats — visibility into rate-limit coordination
    try:
        from src.research_ideas.complacency import qwen_throttle
        throttle_stats = qwen_throttle.stats()
    except Exception as exc:
        throttle_stats = {"error": str(exc)}

    return {
        "env": env_state,
        "qwen_test": qwen_test,
        "qwen_throttle": throttle_stats,
        "summary": (
            "ALL OK" if (env_state["DEEP_RESEARCH_API_KEY"]["set"] and qwen_test["ok"])
            else "FAILED — see env_state['DEEP_RESEARCH_API_KEY']['set'] and qwen_test['error']"
        ),
    }


@router.get("/ideas/idea-of-the-day/{idea_id}/chat")
async def get_chat(idea_id: str):
    try:
        messages = await asyncio.to_thread(contrarian_storage.list_chat_messages, idea_id)
        return {"idea_id": idea_id, "messages": messages}
    except Exception as exc:
        tb = traceback.format_exc()
        logger.exception("get_chat(%s) failed: %s", idea_id, exc)
        raise HTTPException(status_code=500, detail=f"{exc}\n\n{tb}")


@router.post("/ideas/idea-of-the-day/{idea_id}/chat", dependencies=[Depends(operator_gate)])
async def post_chat(idea_id: str, body: dict):
    """
    Send a user message. Body: {"content": "..."}. Returns the appended
    user message + assistant response (synchronous; chat is fast enough).
    """
    content = (body or {}).get("content", "").strip()
    if not content:
        raise HTTPException(status_code=400, detail="empty message")

    idea = await asyncio.to_thread(contrarian_storage.get_idea, idea_id)
    if not idea:
        raise HTTPException(status_code=404, detail=f"Idea {idea_id} not found")

    history = await asyncio.to_thread(contrarian_storage.list_chat_messages, idea_id)
    user_msg = await asyncio.to_thread(
        contrarian_storage.append_chat_message, idea_id, "user", content, None,
    )
    try:
        response = await asyncio.to_thread(contrarian_chat_turn, idea, history, content)
    except Exception as exc:
        logger.exception("chat_turn failed for %s: %s", idea_id, exc)
        response = None

    # chat_turn now embeds the ACTUAL failure reason in response["content"]
    # (e.g. "missing_env_var:DEEP_RESEARCH_API_KEY" or a specific Qwen API
    # exception) rather than returning None, so the user sees real diagnostic
    # info instead of the generic "DEEP_RESEARCH_API_KEY missing or Qwen failed".
    if response is None:
        assistant_msg = await asyncio.to_thread(
            contrarian_storage.append_chat_message,
            idea_id, "assistant",
            "(agent unavailable - openai package not installed on server; "
            "see GET /research/diag/llm-health for env diagnostics)",
            None,
        )
    else:
        assistant_msg = await asyncio.to_thread(
            contrarian_storage.append_chat_message,
            idea_id, "assistant",
            response.get("content", "(agent unavailable - empty response)"),
            response.get("cost_usd"),
        )
    return {"user_message": user_msg, "assistant_message": assistant_msg}


@router.post("/ideas/idea-of-the-day/{idea_id}/shortlist", dependencies=[Depends(operator_gate)])
async def add_to_shortlist(idea_id: str, body: dict | None = None):
    note = ((body or {}).get("user_note") or None)
    try:
        entry = await asyncio.to_thread(contrarian_storage.add_to_shortlist, idea_id, note)
        if not entry:
            raise HTTPException(status_code=404, detail=f"Idea {idea_id} not found")
        return entry
    except HTTPException:
        raise
    except Exception as exc:
        tb = traceback.format_exc()
        logger.exception("add_to_shortlist(%s) failed: %s", idea_id, exc)
        raise HTTPException(status_code=500, detail=f"{exc}\n\n{tb}")


@router.get("/ideas/idea-of-the-day/shortlist/all")
async def list_shortlist(limit: int = 50):
    try:
        entries = await asyncio.to_thread(contrarian_storage.list_shortlist, limit)
        return {"shortlist": entries}
    except Exception as exc:
        tb = traceback.format_exc()
        logger.exception("list_shortlist failed: %s", exc)
        raise HTTPException(status_code=500, detail=f"{exc}\n\n{tb}")


@router.delete("/ideas/idea-of-the-day/shortlist/{idea_id}", dependencies=[Depends(operator_gate)])
async def remove_from_shortlist(idea_id: str):
    try:
        ok = await asyncio.to_thread(contrarian_storage.remove_from_shortlist, idea_id)
        if not ok:
            raise HTTPException(status_code=404, detail=f"Idea {idea_id} not in shortlist")
        return {"removed": True, "idea_id": idea_id}
    except HTTPException:
        raise
    except Exception as exc:
        tb = traceback.format_exc()
        logger.exception("remove_from_shortlist(%s) failed: %s", idea_id, exc)
        raise HTTPException(status_code=500, detail=f"{exc}\n\n{tb}")


# ─── SW46 endpoints ────────────────────────────────────────────────────────


def _sw50_anchor_meta() -> dict:
    """As-of date, footnotes and rows of the latest published anchor set."""
    try:
        from src.research_ideas.sw46.universe import load_anchor_set
        aset = load_anchor_set()
        return {
            "anchor_as_of": aset.get("as_of"),
            "anchor_source": aset.get("source"),
            "anchor_footnotes": list(aset.get("footnotes") or []),
            "anchor_rows": list(aset.get("rows") or []),
        }
    except Exception as exc:  # noqa: BLE001
        logger.warning("sw50 anchor meta unavailable: %s", exc)
        return {"anchor_as_of": None, "anchor_source": None, "anchor_footnotes": [], "anchor_rows": []}


@router.get("/ideas/sw46")
async def get_sw46_cohort():
    """Most-recent persisted SW46 cohort snapshot, plus the dated published
    anchor set (the investor's own ranking) the run is compared against."""
    try:
        latest = await asyncio.to_thread(sw46_storage.get_latest_sw46_run)
        anchor = _sw50_anchor_meta()
        if not latest:
            # Empty shape (UI shows "No runs yet — click Refresh").
            return {
                "run_id": None,
                "created_at": None,
                "cohort_pooled_delta_e": None,
                "ticker_count": 0,
                "failed_tickers": [],
                "results": [],
                "method_version": None,
                **anchor,
            }
        results = latest.get("results") or []
        is_new = any("window_years" in (r.get("tragic_algebra") or {}) for r in results)
        return {**latest, "method_version": "2026-12" if is_new else "legacy", **anchor}
    except Exception as exc:
        tb = traceback.format_exc()
        logger.exception("get_sw46_cohort failed: %s", exc)
        raise HTTPException(status_code=500, detail=f"{exc}\n\n{tb}")


@router.get("/ideas/sw46/runs")
async def list_sw46_runs(limit: int = 20):
    """Historical SW46 cohort runs (header-only — no results JSON)."""
    try:
        runs = await asyncio.to_thread(sw46_storage.list_sw46_runs, limit)
        return {"runs": runs}
    except Exception as exc:
        tb = traceback.format_exc()
        logger.exception("list_sw46_runs failed: %s", exc)
        raise HTTPException(status_code=500, detail=f"{exc}\n\n{tb}")


@router.get("/ideas/sw46/{ticker}")
async def get_sw46_ticker(ticker: str):
    """Per-ticker detail — pulls from the latest cohort run."""
    ticker = ticker.upper()
    try:
        latest = await asyncio.to_thread(sw46_storage.get_latest_sw46_run)
        if not latest:
            raise HTTPException(status_code=404, detail="No SW50 cohort run yet — refresh first")
        for r in latest.get("results", []):
            if r.get("ticker") == ticker:
                return r
        raise HTTPException(status_code=404, detail=f"{ticker} not in SW50 universe")
    except HTTPException:
        raise
    except Exception as exc:
        tb = traceback.format_exc()
        logger.exception("get_sw46_ticker(%s) failed: %s", ticker, exc)
        raise HTTPException(status_code=500, detail=f"{exc}\n\n{tb}")


@router.post("/ideas/sw46/refresh", dependencies=[Depends(operator_gate)])
async def refresh_sw46(history_years: int = 10, max_workers: int = 6):
    """
    Trigger a fresh cohort run. Synchronous (returns once persisted) —
    the 60-name run takes several minutes (per-year avg-price calls, up to
    four as-reported 10-K pulls and one SEC companyfacts pull per US filer).
    Frontend should display a spinner.
    """
    try:
        cohort = await asyncio.to_thread(
            run_sw46,
            history_years=history_years,
            max_workers=max_workers,
            save=True,
        )
        return {
            "run_id": cohort.run_id,
            "created_at": cohort.created_at,
            "cohort_pooled_delta_e": cohort.pooled_delta_e,
            "ticker_count": cohort.ticker_count,
            "failed_tickers": cohort.failed_tickers,
        }
    except Exception as exc:
        tb = traceback.format_exc()
        logger.exception("refresh_sw46 failed: %s", exc)
        raise HTTPException(status_code=500, detail=f"{exc}\n\n{tb}")


# ─── HK50 ("Long China / HK") endpoints ──────────────────────────────────


@router.get("/ideas/hk50")
async def get_hk50_cohort():
    """Most-recent persisted HK50 cohort snapshot (both screen scores per row)."""
    try:
        latest = await asyncio.to_thread(hk50_storage.get_latest_hk50_run)
        if not latest:
            return {
                "run_id": None,
                "created_at": None,
                "ticker_count": 0,
                "avg_growth": None,
                "avg_dividend": None,
                "median_p_iv15": None,
                "lead_growth_count": 0,
                "eligible_count": 0,
                "displayed_count": 0,
                "enter_threshold": 0.0,
                "stay_threshold": 0.0,
                "promoted": [],
                "relegated": [],
                "failed_tickers": [],
                "results": [],
            }
        return latest
    except Exception as exc:
        tb = traceback.format_exc()
        logger.exception("get_hk50_cohort failed: %s", exc)
        raise HTTPException(status_code=500, detail=f"{exc}\n\n{tb}")


@router.get("/ideas/hk50/runs")
async def list_hk50_runs(limit: int = 20):
    """Historical HK50 cohort runs (header-only — no results JSON)."""
    try:
        runs = await asyncio.to_thread(hk50_storage.list_hk50_runs, limit)
        return {"runs": runs}
    except Exception as exc:
        tb = traceback.format_exc()
        logger.exception("list_hk50_runs failed: %s", exc)
        raise HTTPException(status_code=500, detail=f"{exc}\n\n{tb}")


@router.get("/ideas/hk50/{ticker}")
async def get_hk50_ticker(ticker: str):
    """Per-ticker detail — pulls from the latest cohort run. `ticker` matches
    either the reported (ADR/HK) ticker or the canonical HK ticker."""
    needle = ticker.upper()
    try:
        latest = await asyncio.to_thread(hk50_storage.get_latest_hk50_run)
        if not latest:
            raise HTTPException(status_code=404, detail="No HK50 cohort run yet — refresh first")
        for r in latest.get("results", []):
            if (r.get("ticker") or "").upper() == needle or (r.get("hk_ticker") or "").upper() == needle:
                return r
        raise HTTPException(status_code=404, detail=f"{ticker} not in HK50 universe")
    except HTTPException:
        raise
    except Exception as exc:
        tb = traceback.format_exc()
        logger.exception("get_hk50_ticker(%s) failed: %s", ticker, exc)
        raise HTTPException(status_code=500, detail=f"{exc}\n\n{tb}")


@router.post("/ideas/hk50/refresh", dependencies=[Depends(operator_gate)])
async def refresh_hk50(max_workers: int = 6):
    """
    Trigger a fresh HK50 cohort run. Synchronous (returns once persisted) —
    a full run takes ~2-3 min for 50 names across FMP (ADRs) + AKShare/yfinance
    (native HK). Frontend should display a spinner.
    """
    try:
        cohort = await asyncio.to_thread(
            run_hk50,
            max_workers=max_workers,
            save=True,
        )
        return {
            "run_id": cohort.run_id,
            "created_at": cohort.created_at,
            "ticker_count": cohort.ticker_count,
            "avg_growth": cohort.avg_growth,
            "avg_dividend": cohort.avg_dividend,
            "median_p_iv15": cohort.median_p_iv15,
            "lead_growth_count": cohort.lead_growth_count,
            "failed_tickers": cohort.failed_tickers,
        }
    except Exception as exc:
        tb = traceback.format_exc()
        logger.exception("refresh_hk50 failed: %s", exc)
        raise HTTPException(status_code=500, detail=f"{exc}\n\n{tb}")


# ─── HK50 qualitative deep-research (two-phase, background job) ───────────
# Phase 1 (quant + curated overlay) is ALREADY persisted by /ideas/hk50/refresh
# — the cards show growth/dividend/IV15 + curated policy/moat tiers
# immediately. This job is Phase 2: it runs the LLM web-research qualitative
# pass over the top-N names by lead score, SEQUENTIALLY (one name at a time),
# patching each cohort row's `qualitative` overlay live as sub-metrics land.
#
# SEQUENTIAL at the cohort level is the core 429 defense: each name fires up
# to `max_workers` (3) concurrent Qwen calls; running N names in parallel
# would mean 3×N concurrent calls → guaranteed DashScope 429 cascade. On top
# of that, hk50_qualitative adds the shared qwen_throttle bucket, a 1.5s
# submission stagger, and a per-name deep-research cap.


def _execute_hk50_qual_job(job_id: str, top_n: int, force_refresh: bool) -> None:
    """Phase-2 LLM qualitative worker for the HK50 cohort (see module note)."""
    import os as _os
    from src.research_ideas.hk50.hk50_qualitative import assess_hk50_qualitative

    latest = hk50_storage.get_latest_hk50_run()
    if not latest or not latest.get("results"):
        job_store.fail_job(
            job_id,
            "No HK50 cohort yet — run POST /ideas/hk50/refresh first so the "
            "quant cards exist before deep research.",
        )
        return

    if not _os.environ.get("DEEP_RESEARCH_API_KEY"):
        job_store.complete_job(job_id, {
            "phase2_skipped": "DEEP_RESEARCH_API_KEY missing",
            "ticker_count": latest.get("ticker_count"),
        })
        return

    results = latest.get("results") or []

    def _lead(r: dict) -> float:
        return max(
            float(r.get("growth_score") or 0.0),
            float(r.get("dividend_score") or 0.0),
        )

    # Gate: the DISPLAYED cohort (in_cohort) — the dynamic top-50. These are
    # exactly where a great screen can mask a policy/moat trap (the WuXi Bio /
    # QUANT-RICH case), so they earn the deep-research spend first; bench names
    # below the membership line don't. This also caps LLM cost at <=50 names
    # regardless of how large the eligible pool grows.
    gate = [r for r in results if r.get("in_cohort")]
    if not gate:
        # Back-compat for runs persisted before the dynamic-universe migration
        # (no in_cohort flag): fall back to the old top-N-by-lead behavior.
        gate = sorted(results, key=_lead, reverse=True)[: (top_n or 50)]
    elif top_n and top_n > 0:
        gate = sorted(gate, key=_lead, reverse=True)[:top_n]

    summary = {
        "gate_tickers": [r.get("hk_ticker") or r.get("ticker") for r in gate],
        "qual_scored": [],
        "deep_by_ticker": {},
        "total_deep_escalations": 0,
        "failed": [],
    }

    for idx, r in enumerate(gate, 1):
        hk_ticker = r.get("hk_ticker") or r.get("ticker")
        rep = r.get("ticker") or hk_ticker
        nm = r.get("name") or hk_ticker
        lead = _lead(r)

        def _patch_partial(code, indicator_score, needle=hk_ticker):
            try:
                hk50_storage.update_ticker_in_latest_cohort_partial_qual(
                    needle, code, indicator_score.model_dump(),
                )
            except Exception as exc:
                logger.warning("HK50 partial qual patch %s/%s: %s", needle, code, exc)

        job_store.update_progress(
            job_id, "running",
            f"phase 2: qual {idx}/{len(gate)} · {nm} ({hk_ticker})",
        )

        try:
            qual = assess_hk50_qualitative(
                hk_ticker,
                report_ticker=rep,
                name=nm,
                quant_lead_score=lead,
                use_llm=True,
                force_refresh=force_refresh,
                on_indicator_done=_patch_partial,
            )
            if qual:
                qual.incomplete = qual.incomplete or False
                hk50_storage.set_ticker_qualitative_in_latest_cohort(
                    hk_ticker, qual.model_dump(),
                )
                n_deep = 0
                for dim in (qual.policy, qual.moat):
                    if not dim:
                        continue
                    for s in (dim.indicators or {}).values():
                        if "deep" in (getattr(s, "model_used", "") or "").lower():
                            n_deep += 1
                summary["qual_scored"].append(hk_ticker)
                summary["deep_by_ticker"][hk_ticker] = n_deep
                summary["total_deep_escalations"] += n_deep
        except Exception as exc:
            logger.warning(
                "HK50 phase-2 qual for %s threw — keeping curated/partial: %s",
                hk_ticker, exc,
            )
            summary["failed"].append({"ticker": hk_ticker, "reason": str(exc)[:200]})

    job_store.complete_job(job_id, {
        "run_id": latest.get("run_id"),
        "ticker_count": latest.get("ticker_count"),
        "gate_count": len(gate),
        "phase2_summary": summary,
    })
    logger.info(
        "HK50 qual job %s complete: %d gate names, %d scored, %d deep escalations",
        job_id, len(gate), len(summary["qual_scored"]),
        summary["total_deep_escalations"],
    )


@router.post("/ideas/hk50/qual-deep-research", dependencies=[Depends(operator_gate)])
async def hk50_qual_deep_research(
    top_n: int = 20,
    force_refresh: bool = False,
    actor: User | None = Depends(require_user_or_service),
):
    """
    Kick off the Phase-2 LLM qualitative (Policy + Moat) deep-research pass as
    a BACKGROUND job. The quant cards must already exist (run /refresh first).
    Returns {job_id, status} immediately; poll GET /ideas/hk50/jobs/{job_id}.

    Dedupes: a second click while one is in flight returns the existing job.
    """
    in_flight = job_store.find_in_flight_job("hk50_qual")
    if in_flight:
        return {
            "job_id": in_flight["job_id"],
            "status": in_flight["status"],
            "started_at": in_flight["started_at"],
            "deduped": True,
        }

    # Per-user rate limits (Phase 3c) — after dedupe, so re-attaching to an
    # in-flight job never consumes quota. Service calls (actor None) exempt.
    await rate_limiter.check_limits(
        user=actor, scope="research",
        daily_limit=30, concurrent_limit=2, slot_ttl_seconds=2100,
    )

    job_id = job_store.create_job("hk50_qual", user_id=actor.id if actor else None)

    if not await _maybe_enqueue_research(
        job_id, "hk50_qual", {"top_n": top_n, "force_refresh": force_refresh}
    ):
        async def _run():
            await asyncio.to_thread(_execute_hk50_qual_job, job_id, top_n, force_refresh)

        _spawn_background(_run())
    return {"job_id": job_id, "status": "pending", "started_at": None, "deduped": False}


@router.get("/ideas/hk50/jobs/{job_id}")
async def get_hk50_job(job_id: str):
    """Current state of an HK50 background job (shared job store)."""
    try:
        job = await asyncio.to_thread(job_store.get_job, job_id)
        if not job:
            raise HTTPException(status_code=404, detail=f"Job {job_id} not found")
        return job
    except HTTPException:
        raise
    except Exception as exc:
        tb = traceback.format_exc()
        logger.exception("get_hk50_job(%s) failed: %s", job_id, exc)
        raise HTTPException(status_code=500, detail=f"{exc}\n\n{tb}")


def _execute_hk50_ticker_qual_job(job_id: str, ticker: str, force_refresh: bool) -> None:
    """
    Manual Phase-2 LLM qualitative worker for ONE HK50 name. Mirrors the cohort
    batch worker (_execute_hk50_qual_job) but targets a single ticker the user
    drilled into, so they can deep-research a name on demand without re-running
    the whole top-N gate. Patches the row live; final-stamps when done.
    """
    import os as _os
    from src.research_ideas.hk50.hk50_qualitative import assess_hk50_qualitative

    latest = hk50_storage.get_latest_hk50_run()
    if not latest or not latest.get("results"):
        job_store.fail_job(
            job_id,
            "No HK50 cohort yet — run POST /ideas/hk50/refresh first so the "
            "quant card exists before deep research.",
        )
        return

    if not _os.environ.get("DEEP_RESEARCH_API_KEY"):
        job_store.fail_job(
            job_id,
            "DEEP_RESEARCH_API_KEY is not set on this deployment — cannot run "
            "manual qualitative research.",
        )
        return

    needle = (ticker or "").strip().upper()
    results = latest.get("results") or []
    row = None
    for r in results:
        if (r.get("ticker") or "").upper() == needle or (r.get("hk_ticker") or "").upper() == needle:
            row = r
            break
    if row is None:
        job_store.fail_job(
            job_id,
            f"{needle} is not in the latest HK50 cohort — only cohort names can "
            "be deep-researched.",
        )
        return

    hk_ticker = row.get("hk_ticker") or row.get("ticker")
    rep = row.get("ticker") or hk_ticker
    nm = row.get("name") or hk_ticker
    lead = max(
        float(row.get("growth_score") or 0.0),
        float(row.get("dividend_score") or 0.0),
    )

    def _push_live_row():
        """Surface the freshly-patched cohort row into the job result so the
        drawer can fill in even before the next cohort poll lands."""
        try:
            fresh = hk50_storage.get_latest_hk50_run()
            if not fresh:
                return
            for rr in fresh.get("results", []):
                if (rr.get("hk_ticker") or "").upper() == (hk_ticker or "").upper():
                    job_store.update_running_result(job_id, rr)
                    break
        except Exception:
            pass

    def _patch_partial(code, indicator_score, needle=hk_ticker):
        try:
            hk50_storage.update_ticker_in_latest_cohort_partial_qual(
                needle, code, indicator_score.model_dump(),
            )
        except Exception as exc:
            logger.warning("HK50 partial qual patch %s/%s: %s", needle, code, exc)
        job_store.update_progress(
            job_id, "running",
            f"manual qual · {nm} ({hk_ticker}) · {code}",
        )
        _push_live_row()

    job_store.update_progress(job_id, "running", f"manual qual · {nm} ({hk_ticker})")

    try:
        qual = assess_hk50_qualitative(
            hk_ticker,
            report_ticker=rep,
            name=nm,
            quant_lead_score=lead,
            use_llm=True,
            force_refresh=force_refresh,
            on_indicator_done=_patch_partial,
        )
    except Exception as exc:
        logger.exception("HK50 manual qual for %s threw: %s", hk_ticker, exc)
        job_store.fail_job(
            job_id,
            f"qualitative raised {type(exc).__name__}: {str(exc)[:200]} — "
            "curated/partial preserved",
        )
        return

    n_deep = 0
    if qual:
        qual.incomplete = qual.incomplete or False
        try:
            hk50_storage.set_ticker_qualitative_in_latest_cohort(hk_ticker, qual.model_dump())
        except Exception as exc:
            logger.warning("HK50 final qual stamp for %s failed: %s", hk_ticker, exc)
        for dim in (qual.policy, qual.moat):
            if not dim:
                continue
            for s in (dim.indicators or {}).values():
                if "deep" in (getattr(s, "model_used", "") or "").lower():
                    n_deep += 1

    # Final job result carries the freshly-patched row for the drawer.
    final_row = row
    try:
        fresh = hk50_storage.get_latest_hk50_run()
        if fresh:
            for rr in fresh.get("results", []):
                if (rr.get("hk_ticker") or "").upper() == (hk_ticker or "").upper():
                    final_row = rr
                    break
    except Exception:
        pass

    job_store.complete_job(job_id, {
        "run_id": latest.get("run_id"),
        "hk_ticker": hk_ticker,
        "ticker": rep,
        "conviction": (qual.conviction if qual else None),
        "deep_escalations": n_deep,
        "result": final_row,
    })
    logger.info(
        "HK50 manual qual job %s complete: %s · %d deep escalations",
        job_id, hk_ticker, n_deep,
    )


@router.post("/ideas/hk50/qual/{ticker}", dependencies=[Depends(operator_gate)])
async def hk50_qual_one_ticker(
    ticker: str,
    force_refresh: bool = False,
    actor: User | None = Depends(require_user_or_service),
):
    """
    Manual deep-research for ONE HK50 cohort name. Runs the LLM Policy + Moat
    overlay for a single ticker as a BACKGROUND job, patching the cohort row
    live. Returns {job_id, status} immediately; poll GET /ideas/hk50/jobs/{job_id}
    (shared job store with the batch deep-research).

    Dedupes per-ticker: a second click while one is in flight returns the
    existing job.
    """
    needle = (ticker or "").strip().upper()
    if not needle:
        raise HTTPException(status_code=400, detail="ticker required")

    in_flight = job_store.find_in_flight_job("hk50_qual_ticker", ticker=needle)
    if in_flight:
        return {
            "job_id": in_flight["job_id"],
            "status": in_flight["status"],
            "started_at": in_flight["started_at"],
            "deduped": True,
        }

    # Per-user rate limits (Phase 3c) — after dedupe, so re-attaching to an
    # in-flight job never consumes quota. Service calls (actor None) exempt.
    await rate_limiter.check_limits(
        user=actor, scope="research",
        daily_limit=30, concurrent_limit=2, slot_ttl_seconds=2100,
    )

    job_id = job_store.create_job("hk50_qual_ticker", ticker=needle,
                                  user_id=actor.id if actor else None)

    if not await _maybe_enqueue_research(
        job_id, "hk50_qual_ticker", {"needle": needle, "force_refresh": force_refresh}
    ):
        async def _run():
            await asyncio.to_thread(_execute_hk50_ticker_qual_job, job_id, needle, force_refresh)

        _spawn_background(_run())
    return {"job_id": job_id, "status": "pending", "started_at": None, "deduped": False}


# ─── Complacency endpoints ────────────────────────────────────────────────


@router.get("/ideas/complacency")
async def get_complacency_cohort():
    try:
        latest = await asyncio.to_thread(complacency_storage.get_latest_complacency_run)
        if not latest:
            return {
                "run_id": None,
                "created_at": None,
                "universe": "complacency-default",
                "ticker_count": 0,
                "gate_passers": 0,
                "failed_tickers": [],
                "results": [],
            }
        return latest
    except Exception as exc:
        tb = traceback.format_exc()
        logger.exception("get_complacency_cohort failed: %s", exc)
        raise HTTPException(status_code=500, detail=f"{exc}\n\n{tb}")


@router.get("/ideas/complacency/runs")
async def list_complacency_runs(limit: int = 20):
    try:
        runs = await asyncio.to_thread(complacency_storage.list_complacency_runs, limit)
        return {"runs": runs}
    except Exception as exc:
        tb = traceback.format_exc()
        logger.exception("list_complacency_runs failed: %s", exc)
        raise HTTPException(status_code=500, detail=f"{exc}\n\n{tb}")


@router.get("/ideas/complacency/jobs/{job_id}")
async def get_complacency_job(job_id: str):
    """Return current state of a complacency background job."""
    try:
        job = await asyncio.to_thread(job_store.get_job, job_id)
        if not job:
            raise HTTPException(status_code=404, detail=f"Job {job_id} not found")
        return job
    except HTTPException:
        raise
    except Exception as exc:
        tb = traceback.format_exc()
        logger.exception("get_complacency_job(%s) failed: %s", job_id, exc)
        raise HTTPException(status_code=500, detail=f"{exc}\n\n{tb}")


@router.get("/ideas/complacency/jobs")
async def list_complacency_jobs(limit: int = 20):
    """List recent complacency jobs across all kinds."""
    try:
        jobs = await asyncio.to_thread(job_store.list_recent_jobs, limit)
        return {"jobs": jobs}
    except Exception as exc:
        tb = traceback.format_exc()
        logger.exception("list_complacency_jobs failed: %s", exc)
        raise HTTPException(status_code=500, detail=f"{exc}\n\n{tb}")


@router.get("/ideas/complacency/{ticker}")
async def get_complacency_ticker(ticker: str):
    ticker = ticker.upper()
    try:
        latest = await asyncio.to_thread(complacency_storage.get_latest_complacency_run)
        if not latest:
            raise HTTPException(status_code=404, detail="No Complacency cohort run yet — refresh first")
        for r in latest.get("results", []):
            if r.get("ticker") == ticker:
                return r
        raise HTTPException(status_code=404, detail=f"{ticker} not in Complacency universe")
    except HTTPException:
        raise
    except Exception as exc:
        tb = traceback.format_exc()
        logger.exception("get_complacency_ticker(%s) failed: %s", ticker, exc)
        raise HTTPException(status_code=500, detail=f"{exc}\n\n{tb}")


# ─── Long-running ops use async-job pattern ─────────────────────────────
# Cohort refresh + force-qual re-scoring can take 5-10 min when deep-
# research escalates for multiple indicators. Synchronous HTTP fails on
# iOS Safari (kills fetches on backgrounding / cellular flakes). So we
# return a job_id immediately and let the frontend poll GET /jobs/{id}.


def _execute_refresh_job(job_id: str, max_workers: int) -> None:
    """
    Two-phase master refresh worker.

      PHASE 1 — ALL 50 tickers quant-only, parallel (~30-60s):
        Each ticker → score_one_ticker_quant. Assemble cohort.
        save_complacency_run → FULL COHORT PERSISTED HERE.
        Frontend table immediately shows new verdicts + composites.

      PHASE 2 — Gate-passers (Strong-Short / Watch) only, SEQUENTIAL:
        Run assess_qualitative per ticker, one at a time, to keep the
        Qwen token bucket happy. Per-indicator callback patches the
        cohort row live so users opening the drawer mid-refresh see
        indicators landing in real time.

        Sequential (not parallel) because each gate ticker fires up to
        3 concurrent Qwen calls; running 5 gate tickers in parallel
        would mean 15 concurrent Qwen calls → guaranteed 429 cascade.
    """
    from src.research_ideas.complacency.runner import (
        score_one_ticker_quant, _compute_aggregate,
    )
    from src.research_ideas.complacency.universe import list_tickers, get_ticker_metadata
    from src.research_ideas.complacency.schemas import (
        ComplacencyCohortResult, ComplacencyTickerResult,
    )
    from src.research_ideas.complacency.qualitative import (
        assess_qualitative, INDICATORS, QUAL_CACHE_TTL_DAYS,
    )
    from datetime import datetime, timezone
    import uuid

    # ── PHASE 1: quant only for all tickers, parallel ────────────────
    job_store.update_progress(
        job_id, "running",
        f"phase 1: quant scoring all tickers (parallel)",
    )
    tickers = list_tickers()
    quant_results: dict = {}

    def _quant_one(ticker):
        meta = get_ticker_metadata(ticker)
        return score_one_ticker_quant(
            ticker,
            name=meta.get("name"),
            sector=meta.get("sector"),
            industry=meta.get("industry"),
        )

    # Phase 1 timeouts tuned for Railway FMP rate-limiting resilience:
    #  • per-future 240s: a single FMP 429 triggers a 60s sleep in
    #    _fmp_get (up to 3 attempts = 180s). 240s lets a ticker survive
    #    one or two 429 retries instead of being killed mid-sleep.
    #  • outer 1200s (20 min): 50 tickers ÷ 3 workers, with FMP
    #    rate-limit sleeps factored in. Generous because it's a
    #    background job — Phase 1 cohort saves as soon as the slowest
    #    ticker finishes or times out.
    try:
        with ThreadPoolExecutor(max_workers=max_workers) as ex:
            futures = {ex.submit(_quant_one, t): t for t in tickers}
            done_n = 0
            for fut in as_completed(futures, timeout=1200):
                t = futures[fut]
                try:
                    out = fut.result(timeout=240)
                    quant_results[t] = out
                except Exception as exc:
                    logger.warning("Phase 1 quant for %s failed: %s", t, exc)
                    quant_results[t] = {"ticker": t, "reason": str(exc)[:200]}
                done_n += 1
                # Progress heartbeat every 5 tickers so the toast shows
                # Phase-1 advancement on Railway (long-running fetch).
                if done_n % 5 == 0 or done_n == len(tickers):
                    n_ok = sum(1 for r in quant_results.values()
                               if isinstance(r, ComplacencyTickerResult))
                    job_store.update_progress(
                        job_id, "running",
                        f"phase 1: quant {done_n}/{len(tickers)} fetched ({n_ok} ok)",
                    )
    except Exception as exc:
        logger.exception("Phase 1 (quant) outer timeout/error: %s", exc)

    # Assemble cohort
    results_list = []
    failed_tickers = []
    for t in tickers:
        r = quant_results.get(t)
        if isinstance(r, ComplacencyTickerResult):
            results_list.append(r)
        elif isinstance(r, dict) and r.get("reason"):
            failed_tickers.append({"ticker": t, "reason": r["reason"]})
        else:
            # Future never completed (outer timeout) — record so the
            # failure is visible rather than silently dropped.
            failed_tickers.append({"ticker": t, "reason": "did not complete (outer timeout)"})

    # ── EMPTY-COHORT GUARD ────────────────────────────────────────────
    # CRITICAL: never overwrite a good persisted cohort with an empty
    # one. If Phase 1 produced zero valid tickers (FMP outage, rate-limit
    # cascade, all timeouts), the previous run is far more valuable than
    # a blank table. Fail the job WITHOUT saving, preserving the prior
    # cohort. Surface a SAMPLE of failure reasons so the cause is
    # diagnosable from the error toast / job record.
    if not results_list:
        reason_sample = "; ".join(
            f"{f['ticker']}: {f['reason']}" for f in failed_tickers[:3]
        )
        logger.error(
            "Master refresh job %s: Phase 1 produced 0 valid tickers "
            "(%d failed). NOT overwriting existing cohort. Sample: %s",
            job_id, len(failed_tickers), reason_sample,
        )
        job_store.fail_job(
            job_id,
            f"Refresh produced 0 valid tickers ({len(failed_tickers)} failed). "
            f"Previous cohort preserved. Sample failures: {reason_sample[:300]}",
        )
        return

    results_list.sort(key=lambda r: (-(r.composite or 0.0), r.ticker))
    for i, r in enumerate(results_list, 1):
        r.rank = i
    gate_passers = sum(1 for r in results_list if r.passes_gate)
    cohort = ComplacencyCohortResult(
        run_id=uuid.uuid4().hex[:12],
        created_at=datetime.now(timezone.utc).isoformat(),
        ticker_count=len(results_list),
        gate_passers=gate_passers,
        failed_tickers=failed_tickers,
        results=results_list,
    )
    complacency_storage.save_complacency_run(cohort)

    job_store.update_progress(
        job_id, "running",
        f"phase 1 done · {len(results_list)} tickers · "
        f"{gate_passers} gate passers · starting phase 2 qual...",
    )
    job_store.update_running_result(job_id, {
        "phase": "phase1_done",
        "run_id": cohort.run_id,
        "ticker_count": cohort.ticker_count,
        "gate_passers": cohort.gate_passers,
    })

    # ── PHASE 2: qualitative for gate passers, SEQUENTIAL ────────────
    import os as _os
    if not _os.environ.get("DEEP_RESEARCH_API_KEY"):
        logger.warning("Phase 2 skipped: DEEP_RESEARCH_API_KEY missing")
        job_store.complete_job(job_id, {
            "run_id": cohort.run_id,
            "created_at": cohort.created_at,
            "ticker_count": cohort.ticker_count,
            "gate_passers": cohort.gate_passers,
            "failed_tickers": cohort.failed_tickers,
            "phase2_skipped": "DEEP_RESEARCH_API_KEY missing",
        })
        return

    gate_tickers = [r for r in results_list if r.verdict in ("Strong-Short", "Watch")]
    # Q2: refresh Phase 2 is cache-first, bounded-inline by default.
    #   cache_first_bounded — inline-score ONLY gate-passers with ZERO
    #     fresh cached indicators (newly gated names), capped at
    #     COMPLACENCY_REFRESH_INLINE_BUDGET (default 2, ~2 min each on
    #     the bundled path). Partially-cached names are deferred to the
    #     on-demand qual sweep (which completes them with one bundled
    #     call each). Fully-cached names still run assess_qualitative —
    #     pure cache hits, zero LLM — so their aggregate patch lands and
    #     low-conf deep-bypass upgrades still happen.
    #   full_legacy — the pre-Q2 behavior: every gate-passer scored
    #     inline, sequentially.
    REFRESH_QUAL_MODE = _os.environ.get(
        "COMPLACENCY_REFRESH_QUAL", "cache_first_bounded",
    ).lower()
    INLINE_BUDGET = int(_os.environ.get("COMPLACENCY_REFRESH_INLINE_BUDGET", "2"))
    # Verification accounting — surfaced in the completion result so the
    # user can see EXACTLY what Phase 2 did (was deep research run, or
    # cache reused, etc.) without guessing.
    phase2_summary = {
        "mode": REFRESH_QUAL_MODE,
        "gate_tickers": [t.ticker for t in gate_tickers],
        "qual_scored": [],            # tickers that got a qual assessment
        "deep_research_by_ticker": {},  # ticker -> # indicators that used deep web search
        "total_deep_escalations": 0,
        "fully_cached": [],           # tickers where qual came entirely from cache (no deep)
        "deferred_to_sweep": [],      # Q2: gate-passers left for POST /qual-sweep
        "inline_budget": INLINE_BUDGET if REFRESH_QUAL_MODE == "cache_first_bounded" else None,
    }
    inline_used = 0
    for i, gate_result in enumerate(gate_tickers, 1):
        tkr = gate_result.ticker
        # Per-ticker indicator counter for the heartbeat label (callback
        # fires for preloaded-from-cache indicators too).
        ind_done = {"n": 0}

        def _patch_partial(code, indicator_score, ticker=tkr, idx=i,
                           total=len(gate_tickers)):
            try:
                complacency_storage.update_ticker_in_latest_cohort_partial_qual(
                    ticker, code, indicator_score.model_dump(),
                )
            except Exception as exc:
                logger.warning("Partial qual patch %s/%s: %s", ticker, code, exc)
            # Q0: per-indicator heartbeat. Before this, the refresh label
            # only advanced per TICKER — users saw "qual 1/9 · ARM" frozen
            # for 5-15 min. Now each landed indicator updates the toast
            # within seconds AND keeps the progress-based watchdog alive
            # through long indicators.
            try:
                ind_done["n"] += 1
                deep = " ★DEEP" if "deep" in (indicator_score.model_used or "").lower() else ""
                job_store.update_progress(
                    job_id, "running",
                    f"phase 2: qual {idx}/{total} · {ticker} · "
                    f"{ind_done['n']}/{len(INDICATORS)} {code} = "
                    f"{indicator_score.score}/5 conf "
                    f"{indicator_score.confidence:.0%}{deep}",
                )
            except Exception as exc:
                logger.warning(
                    "Per-indicator heartbeat for %s/%s failed: %s",
                    ticker, code, exc,
                )

        # ── Q2 cache-first gate ───────────────────────────────────────
        if REFRESH_QUAL_MODE == "cache_first_bounded":
            from app.backend.services.qualitative_storage import (
                list_all_for_ticker,
            )
            try:
                n_fresh = len(list_all_for_ticker(tkr, QUAL_CACHE_TTL_DAYS))
            except Exception as exc:
                logger.warning(
                    "qual cache probe for %s failed (%s) — treating as uncached",
                    tkr, exc,
                )
                n_fresh = 0
            if 0 < n_fresh < len(INDICATORS):
                # Partially cached: the Phase-1 row already carries the
                # fresh indicators (rehydrated); the sweep completes the
                # rest with one bundled call. Don't spend inline budget.
                phase2_summary["deferred_to_sweep"].append({
                    "ticker": tkr,
                    "reason": f"partially cached ({n_fresh}/{len(INDICATORS)}) — sweep completes",
                })
                job_store.update_progress(
                    job_id, "running",
                    f"phase 2: qual {i}/{len(gate_tickers)} · {tkr} · "
                    f"deferred to sweep ({n_fresh}/{len(INDICATORS)} cached)",
                )
                continue
            if n_fresh == 0 and inline_used >= INLINE_BUDGET:
                phase2_summary["deferred_to_sweep"].append({
                    "ticker": tkr,
                    "reason": "no fresh cache and inline budget exhausted",
                })
                job_store.update_progress(
                    job_id, "running",
                    f"phase 2: qual {i}/{len(gate_tickers)} · {tkr} · "
                    f"deferred to sweep (inline budget {INLINE_BUDGET} used)",
                )
                continue
            if n_fresh == 0:
                inline_used += 1
            # n_fresh == len(INDICATORS): fully cached → fall through to
            # the free cache path (aggregate patch + deep-bypass upgrades).

        job_store.update_progress(
            job_id, "running",
            f"phase 2: qual {i}/{len(gate_tickers)} · {tkr}",
        )

        try:
            qual = assess_qualitative(
                ticker=tkr,
                name=gate_result.name,
                sector=gate_result.sector,
                quant_passes_gate=gate_result.passes_gate,
                quant_composite=gate_result.composite,
                # force_refresh=False for master refresh: honor 7-day cache.
                # Deep research only RE-RUNS for tickers whose cache is
                # missing/stale. Use per-ticker "Re-score (force fresh)"
                # to force fresh deep research.
                force_refresh=False,
                on_indicator_done=_patch_partial,
            )
            # Final patch with full qual + recomputed aggregate
            final_payload = gate_result.model_dump()
            if qual:
                final_payload["qualitative"] = qual.model_dump()
                final_payload.update(_compute_aggregate(gate_result.composite, qual))
                # Count deep-research escalations for this ticker
                n_deep = sum(
                    1 for s in qual.indicators.values()
                    if "deep" in (s.model_used or "").lower()
                )
                phase2_summary["qual_scored"].append(tkr)
                phase2_summary["deep_research_by_ticker"][tkr] = n_deep
                phase2_summary["total_deep_escalations"] += n_deep
                if n_deep == 0:
                    phase2_summary["fully_cached"].append(tkr)
            try:
                complacency_storage.update_ticker_in_latest_cohort(final_payload)
            except Exception as exc:
                logger.warning("Final qual patch for %s: %s", tkr, exc)
        except Exception as exc:
            logger.warning(
                "Phase 2 qual for %s threw — keeping quant + partial qual: %s",
                tkr, exc,
            )

    job_store.complete_job(job_id, {
        "run_id": cohort.run_id,
        "created_at": cohort.created_at,
        "universe": cohort.universe,
        "ticker_count": cohort.ticker_count,
        "gate_passers": cohort.gate_passers,
        "failed_tickers": cohort.failed_tickers,
        "phase2_tickers_processed": len(gate_tickers),
        "phase2_summary": phase2_summary,
    })
    logger.info(
        "Master refresh job %s complete: %d tickers, %d gate passers, "
        "%d qual-scored, %d deferred to sweep, %d total deep-research escalations",
        job_id, cohort.ticker_count, gate_passers,
        len(phase2_summary["qual_scored"]),
        len(phase2_summary["deferred_to_sweep"]),
        phase2_summary["total_deep_escalations"],
    )


# ─── Q2: on-demand fleet-wide qualitative sweep ──────────────────────────
# Confidence at which a fresh cached indicator counts as "done" for the
# sweep's skip check (same bar as the idempotent-restart preload ratchet).
_SWEEP_HIGH_CONF = 0.70


def _execute_qual_sweep_job(job_id: str, force: bool = False) -> None:
    """
    On-demand qualitative sweep over the FULL complacency universe (Q2).

    Ordering: latest-cohort gate-passers (Strong-Short / Watch) first by
    composite desc, then the rest — an interrupted sweep has always
    covered the names that matter most.

    Resumable: the 7-day per-(ticker, indicator) cache is the checkpoint.
    Tickers whose indicators are ALL fresh and high-conf are skipped in
    O(1) unless force=true; a killed sweep resumes where it stopped.

    Scoring is the bundled path (1 shared evidence pass + 1 LLM call per
    ticker, ~1-3 min). Ticker-level parallelism is capped at
    COMPLACENCY_SWEEP_MAX_WORKERS (default 3): bundled mode keeps each
    ticker at ~1-2 Qwen calls in flight, so 3 tickers ≈ 3-6 calls —
    inside DashScope's burst window; the shared qwen_throttle bucket is
    the second defense.

    force=true passes force_refresh=True AND keep_high_conf_on_force=
    False, so genuinely everything is re-scored (the usual force-refresh
    high-conf preload would keep every fresh high-conf indicator and
    make a force-sweep of a fresh ticker a no-op).
    """
    import os as _os
    from src.research_ideas.complacency.universe import (
        list_tickers, get_ticker_metadata,
    )
    from src.research_ideas.complacency.qualitative import (
        assess_qualitative, INDICATORS, QUAL_CACHE_TTL_DAYS,
    )
    from src.research_ideas.complacency.runner import _compute_aggregate
    from app.backend.services.qualitative_storage import list_all_for_ticker

    max_workers = int(_os.environ.get("COMPLACENCY_SWEEP_MAX_WORKERS", "3"))
    total_indicator_count = len(INDICATORS)

    latest = complacency_storage.get_latest_complacency_run()
    rows: dict = {}
    if latest:
        for r in (latest.get("results") or []):
            t = (r.get("ticker") or "").upper()
            if t:
                rows[t] = r

    universe = list_tickers()
    gate_tickers: set = set()

    def _ordering_key(t):
        row = rows.get(t) or {}
        if (row.get("verdict") or "") in ("Strong-Short", "Watch"):
            gate_tickers.add(t)
            return (0, -(row.get("composite") or 0.0), t)
        return (1, -(row.get("composite") or 0.0), t)

    ordered = sorted(universe, key=_ordering_key)
    n_total = len(ordered)

    def _sweep_one(tkr: str):
        meta = get_ticker_metadata(tkr) or {}
        row = rows.get(tkr) or {}

        # Skip check — all 10 fresh AND high-conf (unless force).
        if not force:
            try:
                fresh = list_all_for_ticker(tkr, QUAL_CACHE_TTL_DAYS)
            except Exception as exc:
                logger.warning("sweep cache probe %s failed: %s", tkr, exc)
                fresh = []
            if (
                len(fresh) >= total_indicator_count
                and all(
                    (c.get("confidence") or 0.0) >= _SWEEP_HIGH_CONF
                    for c in fresh
                )
            ):
                return tkr, "fresh", None

        def _on_indicator_done(code, indicator_score, _tkr=tkr):
            try:
                complacency_storage.update_ticker_in_latest_cohort_partial_qual(
                    _tkr, code, indicator_score.model_dump(),
                )
            except Exception as exc:
                logger.warning("sweep partial patch %s/%s: %s", _tkr, code, exc)
            try:
                job_store.update_progress(
                    job_id, "running",
                    f"sweep · {_tkr} · {code} = {indicator_score.score}/5 "
                    f"conf {indicator_score.confidence:.0%}",
                )
            except Exception:
                pass

        qual = assess_qualitative(
            ticker=tkr,
            name=meta.get("name") or row.get("name") or tkr,
            sector=meta.get("sector") or row.get("sector"),
            quant_passes_gate=bool(row.get("passes_gate", False)),
            quant_composite=float(row.get("composite") or 0.0),
            force_refresh=force,
            keep_high_conf_on_force=not force,
            on_indicator_done=_on_indicator_done,
        )
        if qual is None or not qual.indicators:
            return tkr, "failed", "no indicators scored"

        # Patch the scored ticker into the latest cohort immediately.
        try:
            payload = dict(row) if row else {
                "ticker": tkr,
                "name": meta.get("name") or tkr,
                "sector": meta.get("sector"),
            }
            payload["qualitative"] = qual.model_dump()
            if payload.get("composite") is not None:
                payload.update(_compute_aggregate(payload["composite"], qual))
            complacency_storage.update_ticker_in_latest_cohort(payload)
        except Exception as exc:
            logger.warning("sweep cohort patch for %s failed: %s", tkr, exc)
        n_deep = sum(
            1 for s in qual.indicators.values()
            if "deep" in (s.model_used or "").lower()
        )
        return tkr, "scored", {
            "indicators": len(qual.indicators),
            "deep_escalations": n_deep,
            "cost_usd": round(qual.cost_usd, 4),
            "incomplete": qual.incomplete,
        }

    scored_n = fresh_n = 0
    failed: list = []
    job_store.update_progress(
        job_id, "running",
        f"sweep starting · {n_total} tickers · force={force} · "
        f"{len(gate_tickers)} gate-passers first · workers={max_workers}",
    )
    with ThreadPoolExecutor(max_workers=max_workers) as ex:
        futures = {ex.submit(_sweep_one, t): t for t in ordered}
        done_n = 0
        for fut in as_completed(futures):
            tkr = futures[fut]
            done_n += 1
            try:
                _, outcome, detail = fut.result()
            except Exception as exc:
                logger.exception("qual sweep ticker %s failed: %s", tkr, exc)
                outcome, detail = "failed", f"{type(exc).__name__}: {exc}"[:200]
            if outcome == "scored":
                scored_n += 1
            elif outcome == "fresh":
                fresh_n += 1
            else:
                failed.append({"ticker": tkr, "reason": str(detail)[:200]})
            job_store.update_progress(
                job_id, "running",
                f"sweep {done_n}/{n_total} · {tkr} · {outcome}",
            )

    job_store.complete_job(job_id, {
        "universe": n_total,
        "scored": scored_n,
        "fresh_skipped": fresh_n,
        "failed": failed,
        "force": force,
        "gate_passers_first": sorted(gate_tickers),
    })
    logger.info(
        "Qual sweep job %s complete: %d tickers, %d scored, %d fresh-skipped, "
        "%d failed (force=%s)",
        job_id, n_total, scored_n, fresh_n, len(failed), force,
    )


@router.post("/ideas/complacency/refresh", dependencies=[Depends(operator_gate)])
async def refresh_complacency(
    max_workers: int = 3,
    actor: User | None = Depends(require_user_or_service),
):
    """
    Kicks off a full cohort refresh as a BACKGROUND task. Returns immediately
    with {job_id, status: 'pending'}. Frontend polls
    GET /research/ideas/complacency/jobs/{job_id} for completion.

    If a refresh is already in flight, returns its existing job_id (dedupes).
    """
    in_flight = job_store.find_in_flight_job("refresh")
    if in_flight:
        return {
            "job_id":    in_flight["job_id"],
            "status":    in_flight["status"],
            "started_at": in_flight["started_at"],
            "deduped":   True,
        }

    # Per-user rate limits (Phase 3c) — after dedupe, so re-attaching to an
    # in-flight job never consumes quota. Service calls (actor None) exempt.
    await rate_limiter.check_limits(
        user=actor, scope="research",
        daily_limit=30, concurrent_limit=2, slot_ttl_seconds=2100,
    )

    job_id = job_store.create_job("refresh", user_id=actor.id if actor else None)

    if not await _maybe_enqueue_research(job_id, "refresh", {"max_workers": max_workers}):
        async def _run():
            await asyncio.to_thread(_execute_refresh_job, job_id, max_workers)

        _spawn_background(_run())
    return {
        "job_id":    job_id,
        "status":    "pending",
        "started_at": None,
        "deduped":   False,
    }


def _execute_score_job(job_id: str, ticker: str, force_qual: bool) -> None:
    """
    Two-phase score job worker.

      PHASE 1 — Quant only (~5-15s):
        score_one_ticker_quant → cohort patch → publish running:quant_done
        Even if Phase 2 fails, the new quant verdict + pillars are saved.

      PHASE 2 — Qualitative (~5-12 min, if force_qual or gate verdict):
        assess_qualitative with on_indicator_done callback.
        Each indicator's completion → cohort patch + job result update.
        If we hit the 12-min outer timeout, partial qual is preserved.
    """
    from src.research_ideas.complacency.runner import score_one_ticker_quant

    # ── PHASE 1: quant only ──────────────────────────────────────────
    job_store.update_progress(
        job_id, "running",
        f"phase 1: quant scoring {ticker}",
    )
    try:
        quant_result = score_one_ticker_quant(ticker)
    except Exception as exc:
        logger.exception("Phase 1 (quant) for %s failed: %s", ticker, exc)
        job_store.fail_job(job_id, f"phase 1 failed: {type(exc).__name__}: {exc}")
        return

    if isinstance(quant_result, dict) and quant_result.get("reason"):
        job_store.fail_job(job_id, f"phase 1: {ticker}: {quant_result.get('reason')}")
        return

    quant_payload = (
        quant_result.model_dump() if hasattr(quant_result, "model_dump") else quant_result
    )

    # Patch cohort with quant result (if ticker is in cohort)
    try:
        persisted_quant = complacency_storage.update_ticker_in_latest_cohort(quant_payload)
    except Exception as exc:
        logger.warning("Cohort patch (quant) for %s failed: %s", ticker, exc)
        persisted_quant = False

    quant_payload["_persisted_to_cohort"] = persisted_quant
    job_store.update_running_result(job_id, quant_payload)
    job_store.update_progress(
        job_id, "running",
        f"phase 1 done · {ticker} {quant_result.verdict} · composite "
        f"{quant_result.composite:.1f}/8 · agg {quant_result.aggregate_score or 0}/100",
    )

    # ── PHASE 2: qualitative (conditional) ───────────────────────────
    should_qual = force_qual or quant_result.verdict in ("Strong-Short", "Watch")
    if not should_qual:
        # Pure ad-hoc on Borderline/Pass without force_qual — done after quant
        job_store.complete_job(job_id, quant_payload)
        return

    import os as _os
    if not _os.environ.get("DEEP_RESEARCH_API_KEY"):
        quant_payload["error"] = (
            "DEEP_RESEARCH_API_KEY is not set on this deployment. "
            "Quant saved; qualitative skipped."
        )
        try:
            complacency_storage.update_ticker_in_latest_cohort(quant_payload)
        except Exception:
            pass
        job_store.complete_job(job_id, quant_payload)
        return

    from src.research_ideas.complacency.qualitative import assess_qualitative

    # Callback fires per-indicator: patches cohort row + job result
    indicators_done_count = {"n": 0}
    base_qual_msg = f"phase 2: qual {ticker}"

    def _on_indicator_done(code, indicator_score):
        indicators_done_count["n"] += 1
        n = indicators_done_count["n"]
        # Patch cohort with this single indicator
        try:
            complacency_storage.update_ticker_in_latest_cohort_partial_qual(
                ticker, code, indicator_score.model_dump(),
            )
        except Exception as exc:
            logger.warning(
                "Partial-qual cohort patch for %s/%s failed: %s",
                ticker, code, exc,
            )
        # Update job state with progress
        deep = " ★DEEP" if "deep" in (indicator_score.model_used or "").lower() else ""
        job_store.update_progress(
            job_id, "running",
            f"{base_qual_msg} {n}/10 · {code} = {indicator_score.score}/5 "
            f"conf {indicator_score.confidence:.0%}{deep}",
        )
        # Also update running result so frontend's drawer can pick up the
        # incremental qualitative state without a cohort poll
        try:
            from app.backend.services.complacency_storage import get_latest_complacency_run
            latest = get_latest_complacency_run()
            if latest:
                for r in latest.get("results", []):
                    if (r.get("ticker") or "").upper() == ticker.upper():
                        job_store.update_running_result(job_id, r)
                        break
        except Exception:
            pass

    try:
        qual_assessment = _with_heartbeat(
            job_id, base_qual_msg,
            lambda: assess_qualitative(
                ticker=ticker,
                name=quant_result.name,
                sector=quant_result.sector,
                quant_passes_gate=quant_result.passes_gate,
                quant_composite=quant_result.composite,
                force_refresh=force_qual,
                on_indicator_done=_on_indicator_done,
            ),
        )
    except Exception as exc:
        logger.exception("Phase 2 (qual) for %s failed: %s", ticker, exc)
        # Quant + whatever qual streamed is already in cohort. Complete
        # the job with the latest cohort row state.
        quant_payload["error"] = (
            f"phase 2 raised {type(exc).__name__}: {str(exc)[:200]} — "
            f"quant + partial qual preserved"
        )
        job_store.complete_job(job_id, quant_payload)
        return

    # Phase 2 complete (possibly with some indicators incomplete due to
    # outer timeout). Final cohort row update with full assessment.
    final_payload = quant_payload
    if qual_assessment:
        final_payload["qualitative"] = qual_assessment.model_dump()
        # Recompute aggregate with full assessment
        from src.research_ideas.complacency.runner import _compute_aggregate
        agg = _compute_aggregate(quant_result.composite, qual_assessment)
        final_payload.update(agg)
        if qual_assessment.incomplete:
            final_payload["error"] = (
                f"qualitative completed {len(qual_assessment.indicators)}/10 indicators "
                "(some hit timeout or rate limit) — try Re-score again to fill the gaps "
                "(only failed indicators re-run, high-conf ones preserved)"
            )
    try:
        complacency_storage.update_ticker_in_latest_cohort(final_payload)
    except Exception as exc:
        logger.warning("Final cohort patch for %s failed: %s", ticker, exc)

    job_store.complete_job(job_id, final_payload)


@router.post("/ideas/complacency/qual-sweep", dependencies=[Depends(operator_gate)])
async def complacency_qual_sweep(
    force: bool = False,
    actor: User | None = Depends(require_user_or_service),
):
    """
    Q2: on-demand qualitative sweep of the FULL complacency universe.

    Refresh Phase 2 is cache-first/bounded-inline — names it defers (and
    any partially-cached gate-passers) are completed here on demand.
    Gate-passers first; fresh high-conf tickers skipped unless force.

    Returns {job_id, status: 'pending'} immediately; poll
    GET /research/ideas/complacency/jobs/{job_id}.
    """
    in_flight = job_store.find_in_flight_job("qual_sweep")
    if in_flight:
        return {
            "job_id":    in_flight["job_id"],
            "status":    in_flight["status"],
            "started_at": in_flight["started_at"],
            "deduped":   True,
        }

    await rate_limiter.check_limits(
        user=actor, scope="research",
        daily_limit=30, concurrent_limit=2, slot_ttl_seconds=2100,
    )

    job_id = job_store.create_job("qual_sweep",
                                  user_id=actor.id if actor else None)

    if not await _maybe_enqueue_research(
        job_id, "qual_sweep", {"force": force}
    ):
        async def _run():
            await asyncio.to_thread(_execute_qual_sweep_job, job_id, force)

        _spawn_background(_run())
    return {
        "job_id":    job_id,
        "status":    "pending",
        "started_at": None,
        "deduped":   False,
    }


# ─── R1.e: analyst-report Drive folder sync + R1 assumption reads ──────────


def _execute_drive_sync_job(job_id: str) -> None:
    """Worker-side runner for the analyst-doc Drive sync (kind=drive_sync)."""
    from app.backend.services import drive_sync

    job_store.update_progress(job_id, "running", "listing Drive folder")
    try:
        result = drive_sync.sync_drive_folder(
            on_progress=lambda msg: job_store.update_progress(
                job_id, "running", msg[:200]))
        job_store.complete_job(job_id, result)
    except Exception as exc:
        logger.exception("drive sync job %s failed: %s", job_id, exc)
        job_store.fail_job(job_id, str(exc))


@router.post("/ideas/analyst-docs/sync", dependencies=[Depends(operator_gate)])
async def analyst_docs_sync(
    actor: User | None = Depends(require_user_or_service),
):
    """
    R1.e: on-demand sync of the Drive analyst-report folder (same engine
    the 8am worker cron runs). Lists the folder, matches filenames to
    tickers, downloads changed/new PDFs into research/pdfs/, registers
    them in research/manifest.json and runs R1 extraction on allowed docs.

    Returns {job_id, status: 'pending'}; poll
    GET /research/ideas/complacency/jobs/{job_id}.
    """
    in_flight = job_store.find_in_flight_job("drive_sync")
    if in_flight:
        return {
            "job_id":    in_flight["job_id"],
            "status":    in_flight["status"],
            "started_at": in_flight["started_at"],
            "deduped":   True,
        }

    await rate_limiter.check_limits(
        user=actor, scope="research",
        daily_limit=30, concurrent_limit=2, slot_ttl_seconds=2100,
    )

    job_id = job_store.create_job("drive_sync",
                                  user_id=actor.id if actor else None)

    if not await _maybe_enqueue_research(job_id, "drive_sync", {}):
        async def _run():
            await asyncio.to_thread(_execute_drive_sync_job, job_id)

        _spawn_background(_run())
    return {
        "job_id":    job_id,
        "status":    "pending",
        "started_at": None,
        "deduped":   False,
    }


@router.get("/ideas/analyst-docs/assumptions/{ticker}")
async def analyst_docs_assumptions(ticker: str):
    """R1 read path: current earnings assumptions + analyst-report
    extractions + version trajectory for one ticker (consumed by the
    report UI and usable as a manual cross-check)."""
    from src.memory import assumption_store

    def _gather():
        return {
            "ticker": ticker.upper(),
            "earnings_assumptions":
                assumption_store.get_earnings_assumptions(ticker),
            "analyst_reports":
                assumption_store.get_analyst_reports(ticker),
            "versions":
                assumption_store.get_assumption_versions(ticker, limit=60),
            "open_challenges":
                assumption_store.get_open_challenges(ticker),
            "scorecard":
                assumption_store.get_scorecard_summary(ticker),
        }

    try:
        return await asyncio.to_thread(_gather)
    except Exception as exc:
        logger.exception("analyst_docs_assumptions(%s) failed: %s",
                         ticker, exc)
        raise HTTPException(status_code=500, detail=str(exc))


# ─── R3: Assumption Steward — manual trigger + Assumption Watch read ───────


def _execute_assumption_steward_job(job_id: str,
                                    tickers: list | None = None) -> None:
    """Worker-side runner for the steward (kind=assumption_steward).
    tickers=None → full monitored-universe sweep; else inline pass."""
    job_store.update_progress(job_id, "running",
                              "steward: scanning assumption ledger")
    try:
        from src.memory.assumption_steward import (
            run_steward_inline, run_steward_sweep)
        if tickers:
            result = run_steward_inline(list(tickers), trigger="manual")
        else:
            result = run_steward_sweep()
        job_store.complete_job(job_id, result)
    except Exception as exc:
        logger.exception("assumption steward job %s failed: %s", job_id, exc)
        job_store.fail_job(job_id, str(exc))


@router.post("/ideas/analyst-docs/steward", dependencies=[Depends(operator_gate)])
async def analyst_docs_steward(
    tickers: str | None = None,
    actor: User | None = Depends(require_user_or_service),
):
    """
    R3: on-demand Assumption Steward pass — deterministic anomaly
    detectors over the assumption ledger, challenge persistence,
    scorecard scoring against earnings actuals, and one bundled LLM
    reading per flagged ticker. `tickers` = comma-separated list;
    omitted → full monitored-universe sweep.

    Returns {job_id, status: 'pending'}; poll
    GET /research/ideas/complacency/jobs/{job_id}.
    """
    in_flight = job_store.find_in_flight_job("assumption_steward")
    if in_flight:
        return {
            "job_id":    in_flight["job_id"],
            "status":    in_flight["status"],
            "started_at": in_flight["started_at"],
            "deduped":   True,
        }

    await rate_limiter.check_limits(
        user=actor, scope="research",
        daily_limit=30, concurrent_limit=2, slot_ttl_seconds=2100,
    )

    tkr_list = [t.strip().upper() for t in (tickers or "").split(",")
                if t.strip()] or None
    job_id = job_store.create_job("assumption_steward",
                                  user_id=actor.id if actor else None)

    if not await _maybe_enqueue_research(
            job_id, "assumption_steward", {"tickers": tkr_list}):
        async def _run():
            await asyncio.to_thread(
                _execute_assumption_steward_job, job_id, tkr_list)

        _spawn_background(_run())
    return {
        "job_id":    job_id,
        "status":    "pending",
        "started_at": None,
        "deduped":   False,
    }


@router.get("/ideas/analyst-docs/watch/{ticker}")
async def analyst_docs_watch(ticker: str):
    """R3 read path: the Assumption Watch payload for one ticker —
    open challenges (with LLM readings), variant drivers, source
    hit-rates, and the rendered watch block (consumed by the report
    Assumption Watch card)."""
    from src.memory.assumption_steward import (
        build_assumption_watch, steward_enabled, variant_drivers,
        source_track_record)
    from src.memory import assumption_store

    def _gather():
        if not steward_enabled():
            return {"ticker": ticker.upper(), "enabled": False}
        return {
            "ticker": ticker.upper(),
            "enabled": True,
            "open_challenges":
                assumption_store.get_open_challenges(ticker),
            "variant_drivers": variant_drivers(ticker),
            "track_record": source_track_record(ticker),
            "watch_text": build_assumption_watch(ticker),
        }

    try:
        return await asyncio.to_thread(_gather)
    except Exception as exc:
        logger.exception("analyst_docs_watch(%s) failed: %s", ticker, exc)
        raise HTTPException(status_code=500, detail=str(exc))


@router.post("/ideas/analyst-docs/refresh/{ticker}", dependencies=[Depends(operator_gate)])
async def analyst_docs_refresh_company(
    ticker: str,
    force: bool = False,
    actor: User | None = Depends(require_user_or_service),
):
    """R1 channels 1+2 on demand: fetch the latest EDGAR earnings press
    release + FMP transcript for one ticker, extract assumptions, persist.
    Cache-first: no-op within the same reported quarter unless force."""
    from src.memory.assumption_extract import refresh_company_assumptions

    await rate_limiter.check_limits(
        user=actor, scope="research",
        daily_limit=60, concurrent_limit=3, slot_ttl_seconds=900,
    )
    try:
        result = await asyncio.to_thread(
            refresh_company_assumptions, ticker, force)
        return result
    except Exception as exc:
        logger.exception("analyst_docs_refresh_company(%s) failed: %s",
                         ticker, exc)
        raise HTTPException(status_code=500, detail=str(exc))


@router.post("/ideas/complacency/score/{ticker}")
async def score_complacency_adhoc(
    ticker: str,
    force_qual: bool = False,
    actor: User | None = Depends(require_user_or_service),
):
    """
    Kicks off ad-hoc scoring (with optional force_qual) as a BACKGROUND task.
    Returns {job_id, status: 'pending'} immediately. Frontend polls
    GET /research/ideas/complacency/jobs/{job_id} for completion.

    Used for two flows:
      1. Brand-new ticker not in the curated universe — full fresh score.
      2. Existing-cohort ticker with force_qual=true — runs qualitative
         regardless of verdict; patched back into cohort storage.

    If a job is already in flight for this (ticker, force_qual=any), returns
    its existing job_id (dedupes).
    """
    ticker = ticker.strip().upper()
    if not ticker or not ticker.isalnum() or len(ticker) > 6:
        raise HTTPException(status_code=400, detail=f"Invalid ticker: {ticker!r}")

    in_flight = job_store.find_in_flight_job("score_adhoc", ticker=ticker)
    if in_flight:
        return {
            "job_id":    in_flight["job_id"],
            "status":    in_flight["status"],
            "started_at": in_flight["started_at"],
            "deduped":   True,
        }

    # Metering (go-to-market item 2): a plan feature on every plan, but each
    # call spends LLM money -> a per-user daily cap of its own
    # (COMPLACENCY_SCORE_DAILY_LIMIT, default 10) plus 2 concurrent. After
    # dedupe, so re-attaching to an in-flight job never consumes quota.
    # Service calls (actor None) and admins exempt.
    await rate_limiter.check_feature(actor, "complacency_score")

    job_id = job_store.create_job("score_adhoc", ticker=ticker,
                                  user_id=actor.id if actor else None)

    if not await _maybe_enqueue_research(
        job_id, "score_adhoc", {"ticker": ticker, "force_qual": force_qual}
    ):
        async def _run():
            await asyncio.to_thread(_execute_score_job, job_id, ticker, force_qual)

        _spawn_background(_run())
    return {
        "job_id":    job_id,
        "status":    "pending",
        "started_at": None,
        "deduped":   False,
    }


@router.post("/ideas/complacency/refresh-sectors", dependencies=[Depends(operator_gate)])
async def refresh_complacency_sectors(max_workers: int = 8):
    """
    Manually re-pull S&P 500 EV/Sales + FCF Yield and recompute the per-sector
    medians cached in `sector_medians`. Takes ~5 min on FMP Premium. The
    complacency cohort runner also calls this auto-magically when the cache
    is >7 days old.
    """
    try:
        from src.research_ideas.complacency.sector_medians import refresh_sector_medians
        summary = await asyncio.to_thread(
            refresh_sector_medians, max_workers=max_workers, persist=True
        )
        return summary
    except Exception as exc:
        tb = traceback.format_exc()
        logger.exception("refresh_complacency_sectors failed: %s", exc)
        raise HTTPException(status_code=500, detail=f"{exc}\n\n{tb}")


@router.get("/ideas/complacency/sectors")
async def list_complacency_sector_medians(metric: str = "ev_sales"):
    """Latest cached sector medians for the given metric (default ev_sales)."""
    try:
        from app.backend.services.sector_medians_storage import (
            list_latest_sector_medians,
            get_latest_refresh_timestamp,
        )
        rows = await asyncio.to_thread(list_latest_sector_medians, metric)
        latest_at = await asyncio.to_thread(get_latest_refresh_timestamp)
        return {
            "metric": metric,
            "latest_refresh_at": latest_at,
            "rows": rows,
        }
    except Exception as exc:
        tb = traceback.format_exc()
        logger.exception("list_complacency_sector_medians failed: %s", exc)
        raise HTTPException(status_code=500, detail=f"{exc}\n\n{tb}")


# ─── Momentum (turning & accelerating, long + short) endpoints ───────────


@router.get("/ideas/momentum")
async def get_momentum_cohort():
    """Most-recent persisted momentum cohort snapshot."""
    try:
        latest = await asyncio.to_thread(momentum_storage.get_latest_momentum_run)
        if not latest:
            return {
                "run_id": None,
                "created_at": None,
                "as_of": None,
                "universe": "momentum-default",
                "ticker_count": 0,
                "long_count": 0,
                "short_count": 0,
                "sectors": [],
                "failed_tickers": [],
                "results": [],
            }
        return latest
    except Exception as exc:
        tb = traceback.format_exc()
        logger.exception("get_momentum_cohort failed: %s", exc)
        raise HTTPException(status_code=500, detail=f"{exc}\n\n{tb}")


@router.get("/ideas/momentum/runs")
async def list_momentum_runs(limit: int = 20):
    """Historical momentum cohort runs (header-only — no results JSON)."""
    try:
        runs = await asyncio.to_thread(momentum_storage.list_momentum_runs, limit)
        return {"runs": runs}
    except Exception as exc:
        tb = traceback.format_exc()
        logger.exception("list_momentum_runs failed: %s", exc)
        raise HTTPException(status_code=500, detail=f"{exc}\n\n{tb}")


@router.get("/ideas/momentum/sectors")
async def get_momentum_sectors():
    """Just the sector-momentum map from the latest cohort run."""
    try:
        latest = await asyncio.to_thread(momentum_storage.get_latest_momentum_run)
        if not latest:
            return {"as_of": None, "created_at": None, "sectors": []}
        return {
            "as_of": latest.get("as_of"),
            "created_at": latest.get("created_at"),
            "sectors": latest.get("sectors", []),
        }
    except Exception as exc:
        tb = traceback.format_exc()
        logger.exception("get_momentum_sectors failed: %s", exc)
        raise HTTPException(status_code=500, detail=f"{exc}\n\n{tb}")


@router.get("/ideas/momentum/{ticker}")
async def get_momentum_ticker(ticker: str):
    """Per-ticker detail — pulls from the latest cohort run."""
    ticker = ticker.upper()
    try:
        latest = await asyncio.to_thread(momentum_storage.get_latest_momentum_run)
        if not latest:
            raise HTTPException(status_code=404, detail="No momentum cohort run yet — refresh first")
        for r in latest.get("results", []):
            if r.get("ticker") == ticker:
                return r
        raise HTTPException(status_code=404, detail=f"{ticker} not in momentum universe")
    except HTTPException:
        raise
    except Exception as exc:
        tb = traceback.format_exc()
        logger.exception("get_momentum_ticker(%s) failed: %s", ticker, exc)
        raise HTTPException(status_code=500, detail=f"{exc}\n\n{tb}")


@router.post("/ideas/momentum/refresh", dependencies=[Depends(operator_gate)])
async def refresh_momentum(as_of: str | None = None, max_workers: int = 6):
    """
    Trigger a fresh momentum cohort run. Synchronous (returns once persisted)
    — no LLM calls, so a full ~75-ticker + sector run completes in well under
    a minute on FMP. `as_of` (ISO yyyy-mm-dd) points the screen at a
    historical date (e.g. inside the software sell-down) for validation.
    """
    try:
        cohort = await asyncio.to_thread(
            run_momentum,
            as_of=as_of,
            max_workers=max_workers,
            save=True,
        )
        return {
            "run_id": cohort.run_id,
            "created_at": cohort.created_at,
            "as_of": cohort.as_of,
            "ticker_count": cohort.ticker_count,
            "long_count": cohort.long_count,
            "short_count": cohort.short_count,
            "failed_tickers": cohort.failed_tickers,
        }
    except Exception as exc:
        tb = traceback.format_exc()
        logger.exception("refresh_momentum failed: %s", exc)
        raise HTTPException(status_code=500, detail=f"{exc}\n\n{tb}")


# ─── Fund Flow (geographic rotation) endpoints ────────────────────────────


_EMPTY_FUNDFLOW = {
    "run_id": None,
    "created_at": None,
    "as_of": None,
    "universe": "fundflow-geographic",
    "region_count": 0,
    "inflow_count": 0,
    "outflow_count": 0,
    "summary": None,
    "regions": [],
    "benchmarks": [],
    "failed_regions": [],
}


@router.get("/ideas/fundflow")
async def get_fundflow_cohort():
    """Most-recent persisted geographic fund-flow snapshot."""
    try:
        latest = await asyncio.to_thread(fundflow_storage.get_latest_fundflow_run)
        return latest or dict(_EMPTY_FUNDFLOW)
    except Exception as exc:
        tb = traceback.format_exc()
        logger.exception("get_fundflow_cohort failed: %s", exc)
        raise HTTPException(status_code=500, detail=f"{exc}\n\n{tb}")


@router.get("/ideas/fundflow/runs")
async def list_fundflow_runs(limit: int = 20):
    """Historical fund-flow runs (header-only — no region JSON)."""
    try:
        runs = await asyncio.to_thread(fundflow_storage.list_fundflow_runs, limit)
        return {"runs": runs}
    except Exception as exc:
        tb = traceback.format_exc()
        logger.exception("list_fundflow_runs failed: %s", exc)
        raise HTTPException(status_code=500, detail=f"{exc}\n\n{tb}")


@router.get("/ideas/fundflow/summary")
async def get_fundflow_summary():
    """Just the summary brief from the latest run — for the catalogue card."""
    try:
        latest = await asyncio.to_thread(fundflow_storage.get_latest_fundflow_run)
        if not latest:
            return {"as_of": None, "created_at": None, "summary": None}
        return {
            "as_of": latest.get("as_of"),
            "created_at": latest.get("created_at"),
            "summary": latest.get("summary"),
        }
    except Exception as exc:
        tb = traceback.format_exc()
        logger.exception("get_fundflow_summary failed: %s", exc)
        raise HTTPException(status_code=500, detail=f"{exc}\n\n{tb}")


@router.get("/ideas/fundflow/{region}")
async def get_fundflow_region(region: str):
    """Per-geography detail — pulls from the latest run. Benchmarks included,
    so /fundflow/WORLD resolves as well as /fundflow/JP."""
    key = region.upper()
    try:
        latest = await asyncio.to_thread(fundflow_storage.get_latest_fundflow_run)
        if not latest:
            raise HTTPException(status_code=404, detail="No fund-flow run yet — refresh first")
        for r in (latest.get("regions") or []) + (latest.get("benchmarks") or []):
            if r.get("region") == key:
                return r
        raise HTTPException(status_code=404, detail=f"{key} not in the fund-flow universe")
    except HTTPException:
        raise
    except Exception as exc:
        tb = traceback.format_exc()
        logger.exception("get_fundflow_region(%s) failed: %s", region, exc)
        raise HTTPException(status_code=500, detail=f"{exc}\n\n{tb}")


@router.post("/ideas/fundflow/refresh", dependencies=[Depends(operator_gate)])
async def refresh_fundflow(
    as_of: str | None = None,
    max_workers: int = 8,
    narrate: bool = True,
):
    """
    Trigger a fresh geographic fund-flow run. Synchronous (returns once
    persisted) — ~27 ETFs x 3 FMP calls plus one DeepSeek summary call, so it
    completes in well under two minutes.

    `as_of` (ISO yyyy-mm-dd) points the whole screen at a historical date.
    `narrate=false` skips the DeepSeek write-up and keeps the deterministic
    summary — useful when the model is rate-limited or you want a run that
    depends on nothing but FMP.
    """
    try:
        cohort = await asyncio.to_thread(
            run_fundflow,
            as_of=as_of,
            max_workers=max_workers,
            save=True,
            narrate_summary=narrate,
        )
        return {
            "run_id": cohort.run_id,
            "created_at": cohort.created_at,
            "as_of": cohort.as_of,
            "region_count": cohort.region_count,
            "inflow_count": cohort.inflow_count,
            "outflow_count": cohort.outflow_count,
            "summary_source": cohort.summary.summary_source if cohort.summary else None,
            "failed_regions": cohort.failed_regions,
        }
    except Exception as exc:
        tb = traceback.format_exc()
        logger.exception("refresh_fundflow failed: %s", exc)
        raise HTTPException(status_code=500, detail=f"{exc}\n\n{tb}")


@router.post("/ideas/fundflow/weekly-run", dependencies=[Depends(operator_gate)])
async def run_fundflow_weekly(force: bool = True, notify: bool = True):
    """
    Run the WEEKLY fund-flow cycle on demand — the identical code path the
    Monday scheduler takes, so testing the Slack push exercises the real
    thing rather than a parallel copy.

    force=true  (default) bypasses the 6-day idempotency guard.
    notify=false runs and persists but skips the Slack post.
    """
    try:
        from src.research_ideas.fundflow.scheduler import run_weekly_cycle

        cohort = await asyncio.to_thread(run_weekly_cycle, force, notify)
        if cohort is None:
            return {
                "ran": False,
                "reason": (
                    "skipped — a run completed within the last 6 days (pass force=true)"
                    if not force else "run failed; see server logs"
                ),
            }
        summary = cohort.get("summary") or {}
        return {
            "ran": True,
            "run_id": cohort.get("run_id"),
            "created_at": cohort.get("created_at"),
            "region_count": cohort.get("region_count"),
            "inflow_count": cohort.get("inflow_count"),
            "outflow_count": cohort.get("outflow_count"),
            "summary_source": summary.get("summary_source"),
            "slack_configured": bool(os.environ.get("SLACK_WEBHOOK_URL")),
            "notified": bool(notify and os.environ.get("SLACK_WEBHOOK_URL")),
        }
    except Exception as exc:
        tb = traceback.format_exc()
        logger.exception("run_fundflow_weekly failed: %s", exc)
        raise HTTPException(status_code=500, detail=f"{exc}\n\n{tb}")


# ─── IV15 "price reached fair value" alert sweep ──────────────────────────
# A daily scheduler (src/research_ideas/alerts/iv15_scheduler.py) fires this
# at SGT 08:00. These endpoints let you run it on-demand (dry-run to preview
# without persisting/posting, or live to post to Slack) and inspect state.


@router.post("/ideas/iv15-alerts/run", dependencies=[Depends(operator_gate)])
async def run_iv15_alerts(dry_run: bool = True):
    """Run one IV15 cross sweep across SW46 + HK50.

    dry_run=True (default) computes crossings WITHOUT persisting hysteresis
    state or posting to Slack — safe to call repeatedly to preview. Pass
    dry_run=false to actually persist + push the consolidated Slack alert.
    """
    try:
        from src.research_ideas.alerts.iv15_monitor import run_iv15_sweep
        result = await asyncio.to_thread(run_iv15_sweep, dry_run=dry_run)
        return {
            "dry_run": dry_run,
            "checked": result.checked,
            "fired": [
                {
                    "cohort": a.cohort,
                    "ticker": a.display_ticker,
                    "name": a.name,
                    "live_price": a.live_price,
                    "iv15": a.iv15,
                    "p_iv15": a.live_p_iv15,
                    "currency": a.currency,
                    "aict": a.aict,
                    "conviction": a.conviction,
                }
                for a in result.fired
            ],
            "rearmed": result.rearmed,
            "skipped_no_quote": result.skipped_no_quote,
            "errors": result.errors[:20],
            "posted_to_slack": result.posted_to_slack,
        }
    except Exception as exc:
        tb = traceback.format_exc()
        logger.exception("run_iv15_alerts failed: %s", exc)
        raise HTTPException(status_code=500, detail=f"{exc}\n\n{tb}")


@router.get("/ideas/iv15-alerts/state")
async def get_iv15_alert_state():
    """Current per-(cohort, ticker) hysteresis state + last sweep timestamp."""
    try:
        from app.backend.services import iv15_alert_store as store
        sw46_states = await asyncio.to_thread(store.get_all_states, "sw46")
        hk50_states = await asyncio.to_thread(store.get_all_states, "hk50")
        last_at = await asyncio.to_thread(store.last_sweep_at)
        return {
            "last_sweep_at": last_at,
            "sw46": list(sw46_states.values()),
            "hk50": list(hk50_states.values()),
        }
    except Exception as exc:
        tb = traceback.format_exc()
        logger.exception("get_iv15_alert_state failed: %s", exc)
        raise HTTPException(status_code=500, detail=f"{exc}\n\n{tb}")


# ─── 100-Question Screener (FengHe-style quant+qual funnel) ────────────────
#
#   GET  /research/ideas/hundred-q                    -> tier-count snapshot
#   GET  /research/ideas/hundred-q/tiers/{tier}        -> tickers in one tier
#   GET  /research/ideas/hundred-q/{ticker}            -> full question ledger
#   GET  /research/ideas/hundred-q/{ticker}/history    -> tier-transition log
#   POST /research/ideas/hundred-q/refresh             -> background full quant batch
#   GET  /research/ideas/hundred-q/jobs/{job_id}       -> job status
#   POST /research/ideas/hundred-q/{ticker}/rescore    -> ad-hoc single-ticker rescore
#
# Phase 0-3 backend (quant scorer, qualitative LLM layer, event triggers,
# schedulers) lives in src/research_ideas/hundred_q/ — these routes are
# thin wrappers, per this project's asyncio.to_thread rule for every
# blocking SQLite/FMP/EDGAR/LLM call.

from app.backend.services import complacency_job_store as hundred_q_job_store  # noqa: E402  (shared generic job store, see its own docstring)


@router.get("/ideas/hundred-q")
async def get_hundred_q_cohort():
    try:
        summary = await asyncio.to_thread(_hundred_q_storage().get_cohort_summary)
        if not summary:
            return {"ticker_count": 0, "tier_counts": {}, "latest_run": None}
        return summary
    except Exception as exc:
        tb = traceback.format_exc()
        logger.exception("get_hundred_q_cohort failed: %s", exc)
        raise HTTPException(status_code=500, detail=f"{exc}\n\n{tb}")


@router.get("/ideas/hundred-q/tiers/{tier}")
async def get_hundred_q_tier(tier: str):
    valid = {"active_pass", "on_deck", "cooloff", "not_evaluated"}
    if tier not in valid:
        raise HTTPException(status_code=400, detail=f"tier must be one of {sorted(valid)}")
    try:
        rows = await asyncio.to_thread(_hundred_q_storage().get_watchlist, tier)
        # Per-pillar rollups for the filterable Moat / Management columns (P2-8).
        try:
            from src.research_ideas.hundred_q.scale import pillar_rollups
            rollups = await asyncio.to_thread(pillar_rollups, [r["ticker"] for r in rows])
        except Exception as exc:
            logger.warning("hundred_q pillar rollups failed: %s", exc)
            rollups = {}
        from src.research_ideas.hundred_q.universe import market_of
        for r in rows:
            r["pillars"] = rollups.get(str(r["ticker"]).upper(), {})
            r["market"] = market_of(str(r["ticker"]))   # US, CN, SG, JP, KR (owner, 2026-12-07)
        return {"tier": tier, "tickers": rows}
    except Exception as exc:
        tb = traceback.format_exc()
        logger.exception("get_hundred_q_tier(%s) failed: %s", tier, exc)
        raise HTTPException(status_code=500, detail=f"{exc}\n\n{tb}")


@router.get("/ideas/hundred-q/scale")
async def get_hundred_q_scale():
    """The scoring scale: answer states, the confidence gate, tier cut-offs,
    and every question's yes/no test (P2-8). Static, no I/O."""
    from src.research_ideas.hundred_q.scale import scoring_scale
    return scoring_scale()


@router.get("/ideas/hundred-q/{ticker}")
async def get_hundred_q_ticker(ticker: str):
    try:
        from src.research_ideas.hundred_q.runner import assemble_full_ticker_result
        result = await asyncio.to_thread(assemble_full_ticker_result, ticker)
        if result is None:
            raise HTTPException(status_code=404, detail=f"No hundred-q data for {ticker.upper()} yet — refresh first")
        return result.model_dump()
    except HTTPException:
        raise
    except Exception as exc:
        tb = traceback.format_exc()
        logger.exception("get_hundred_q_ticker(%s) failed: %s", ticker, exc)
        raise HTTPException(status_code=500, detail=f"{exc}\n\n{tb}")


@router.get("/ideas/hundred-q/{ticker}/history")
async def get_hundred_q_ticker_history(ticker: str):
    try:
        rows = await asyncio.to_thread(_hundred_q_storage().get_tier_history, ticker)
        return {"ticker": ticker.upper(), "history": rows}
    except Exception as exc:
        tb = traceback.format_exc()
        logger.exception("get_hundred_q_ticker_history(%s) failed: %s", ticker, exc)
        raise HTTPException(status_code=500, detail=f"{exc}\n\n{tb}")


@router.post("/ideas/hundred-q/refresh", dependencies=[Depends(operator_gate)])
async def refresh_hundred_q(
    actor: User | None = Depends(require_user_or_service),
):
    """
    Kick off a fresh full-universe quant batch as a background job — the
    pilot universe (30 tickers) takes a few minutes, long enough to want
    the same async job-polling pattern complacency's refresh uses rather
    than blocking the request.
    """
    try:
        existing = await asyncio.to_thread(hundred_q_job_store.find_in_flight_job, "hundred_q_refresh")
        if existing:
            return {"job_id": existing["job_id"], "status": existing["status"], "resumed": True}

        # Per-user rate limits (Phase 3c) — after dedupe, so re-attaching to
        # an in-flight job never consumes quota. Service calls exempt.
        await rate_limiter.check_limits(
            user=actor, scope="research",
            daily_limit=30, concurrent_limit=2, slot_ttl_seconds=2100,
        )

        job_id = await asyncio.to_thread(
            hundred_q_job_store.create_job,
            "hundred_q_refresh", None, actor.id if actor else None,
        )

        if not await _maybe_enqueue_research(job_id, "hundred_q_refresh", {}):
            async def _run():
                hundred_q_job_store.update_progress(job_id, "running", "scoring pilot universe...")
                try:
                    from src.research_ideas.hundred_q.runner import run_full_quant_batch
                    cohort = await asyncio.to_thread(run_full_quant_batch, 6, True, None, "adhoc")
                    hundred_q_job_store.complete_job(job_id, {
                        "run_id": cohort.run_id, "ticker_count": cohort.ticker_count,
                        "tier_counts": cohort.tier_counts, "failed_tickers": cohort.failed_tickers,
                    })
                except Exception as exc:
                    logger.exception("hundred_q refresh job %s failed: %s", job_id, exc)
                    hundred_q_job_store.fail_job(job_id, str(exc))

            _spawn_background(_run())
        return {"job_id": job_id, "status": "pending"}
    except Exception as exc:
        tb = traceback.format_exc()
        logger.exception("refresh_hundred_q failed: %s", exc)
        raise HTTPException(status_code=500, detail=f"{exc}\n\n{tb}")


@router.get("/ideas/hundred-q/jobs/{job_id}")
async def get_hundred_q_job(job_id: str):
    try:
        job = await asyncio.to_thread(hundred_q_job_store.get_job, job_id)
        if not job:
            raise HTTPException(status_code=404, detail="job not found")
        return job
    except HTTPException:
        raise
    except Exception as exc:
        tb = traceback.format_exc()
        logger.exception("get_hundred_q_job(%s) failed: %s", job_id, exc)
        raise HTTPException(status_code=500, detail=f"{exc}\n\n{tb}")


@router.post("/ideas/hundred-q/{ticker}/rescore")
async def rescore_hundred_q_ticker(
    ticker: str,
    force_qual: bool = False,
    actor: User | None = Depends(require_user_or_service),
):
    """
    Ad-hoc single-ticker rescore (the UI's "Force rescore" button) — NOT
    the pillar-scoped event-trigger path. force_qual=true re-scores every
    registered qualitative question for this ticker (an explicit,
    user-initiated exception to the "never re-run all ~33" rule).

    Metered (go-to-market item 2): a per-user daily cap
    (HUNDRED_Q_RESCORE_DAILY_LIMIT, default 10) plus 2 concurrent; admins
    and service calls exempt.
    """
    await rate_limiter.check_feature(actor, "hundred_q_rescore")
    try:
        from src.research_ideas.hundred_q.runner import score_ticker_full
        result = await asyncio.to_thread(score_ticker_full, ticker, force_qual)
        if result is None:
            raise HTTPException(status_code=404, detail=f"Could not fetch data for {ticker.upper()}")
        return result.model_dump()
    except HTTPException:
        raise
    except Exception as exc:
        tb = traceback.format_exc()
        logger.exception("rescore_hundred_q_ticker(%s) failed: %s", ticker, exc)
        raise HTTPException(status_code=500, detail=f"{exc}\n\n{tb}")


def _hundred_q_storage():
    from src.research_ideas.hundred_q import storage
    return storage
