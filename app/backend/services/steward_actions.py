"""Owner actions on the valuation steward's proposals (src/monitoring/steward.py).

approve() dispatches on the proposal's kind:

  revalue          enqueue the standard analysis pipeline for the ticker (server model, no user, no credit) under the
                   same distributed dedup slot a customer's run claims, so it never runs beside one. The new run
                   passes every existing gate; the steward's next pass records it as the proposal's "after" and flags
                   a base-target move beyond 20%.
  template_update  accept the proposed holdco template version (src/data/holdco_template_store.py): from then on
                   holdco_sotp.template_for() reads it instead of the repo file. With revalue=True a re-valuation of
                   the ticker is queued as well (the same path, and the same daily cap, as a revalue proposal).
  routing_update   accept the proposed route (src/data/routing_overlay_store.py) for a name with no code pin: from then
                   on get_wacc_profile_for_ticker (and the sub-cohort lookup) read it; it also becomes an exemplar for
                   the next name like it. revalue=True queues a re-valuation, as for a template.
  captive_input_update
                   accept the proposed captive-finance input version (src/data/captive_input_store.py): from then on
                   segment_earnings_sotp.captive_input() reads it instead of src/data/captive_finance_inputs.json.
                   revalue=True queues a re-valuation of the ticker as well, exactly as for a template.
"""
from __future__ import annotations

import asyncio
import logging
import uuid
from typing import Optional

logger = logging.getLogger(__name__)


class StewardActionError(Exception):
    def __init__(self, status: int, detail: str):
        super().__init__(detail)
        self.status = status
        self.detail = detail


async def _enqueue_revaluation(pid: str, ticker: str, *, enqueue=None, claim=None, release=None) -> str:
    from src.monitoring import steward
    from app.backend.services import queue_client

    if await asyncio.to_thread(steward.reruns_today) >= steward.MAX_RERUNS_PER_DAY:
        raise StewardActionError(429, f"{steward.MAX_RERUNS_PER_DAY} re-valuations already approved today "
                                      f"(STEWARD_MAX_RERUNS_PER_DAY)")
    enqueue = enqueue or queue_client.enqueue_analysis
    claim = claim or queue_client.claim_run
    release = release or queue_client.release_run
    key = queue_client.build_dedup_key(ticker)
    run_id = str(uuid.uuid4())
    if not await claim(key, run_id):
        raise StewardActionError(409, f"an analysis of {ticker} is running now; approve again once it finishes")
    try:
        from app.backend.routes.analysis import _run_model
        await enqueue(ticker=ticker, model_name=_run_model(), api_keys={}, user_id=None, run_id=run_id)
    except Exception as exc:                               # noqa: BLE001
        await release(key)
        await asyncio.to_thread(steward.mark_failed, pid, f"{type(exc).__name__}: {exc}")
        raise StewardActionError(503, f"enqueue failed: {exc}")
    return run_id


async def approve(pid: str, by: str = "owner", note: Optional[str] = None, *, revalue: bool = False, enqueue=None,
                  claim=None, release=None) -> dict:
    from src.monitoring import steward

    p = await asyncio.to_thread(steward.get_proposal, pid)
    if not p:
        raise StewardActionError(404, f"no proposal {pid}")
    if p["status"] != "pending":
        raise StewardActionError(409, f"proposal {pid} is {p['status']}, not pending")
    if p.get("kind") in ("template_update", "captive_input_update", "routing_update"):
        return await _approve_template(p, by, note, revalue=revalue, enqueue=enqueue, claim=claim, release=release)
    ticker = p["ticker"]
    run_id = await _enqueue_revaluation(pid, ticker, enqueue=enqueue, claim=claim, release=release)
    if not await asyncio.to_thread(steward.mark_approved, pid, run_id, by, note):
        logger.warning("steward: proposal %s changed state while approving; run %s already enqueued", pid, run_id)
    return {"id": pid, "ticker": ticker, "status": "running", "run_id": run_id}


async def _approve_template(p: dict, by: str, note: Optional[str], *, revalue: bool, enqueue=None, claim=None,
                            release=None) -> dict:
    """Accept the overlay version the proposal carries (a holdco template, or a captive-finance input); optionally
    queue a re-valuation on it."""
    if p.get("kind") == "captive_input_update":
        from src.data import captive_input_store as store
    elif p.get("kind") == "routing_update":
        from src.data import routing_overlay_store as store
    else:
        from src.data import holdco_template_store as store
    from src.monitoring import steward

    pid, ticker = p["id"], p["ticker"]
    v = await asyncio.to_thread(store.version_for_proposal, pid)
    if not v or v.get("status") != "proposed":
        raise StewardActionError(409, f"proposal {pid} has no proposed version to accept")
    if not await asyncio.to_thread(store.accept, ticker, v["version"], by, note):
        raise StewardActionError(409, f"version {ticker} v{v['version']} could not be accepted")
    run_id = None
    if revalue:
        try:
            run_id = await _enqueue_revaluation(pid, ticker, enqueue=enqueue, claim=claim, release=release)
        except StewardActionError as exc:
            # The template IS accepted; only the re-run failed. Record that, and say so.
            await asyncio.to_thread(steward.mark_template_accepted, pid, by, note,
                                    {"accepted_version": v["version"], "revalue_error": exc.detail})
            return {"id": pid, "ticker": ticker, "status": "done", "accepted_version": v["version"],
                    "revalue_error": exc.detail}
    await asyncio.to_thread(steward.mark_template_accepted, pid, by, note,
                            {"accepted_version": v["version"]}, run_id)
    return {"id": pid, "ticker": ticker, "status": "running" if run_id else "done", "accepted_version": v["version"],
            "run_id": run_id}
