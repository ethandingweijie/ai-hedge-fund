"""Owner actions on the valuation steward's proposals (src/monitoring/steward.py).

approve() is the only path by which the steward changes a published value: it enqueues the standard analysis
pipeline for the ticker (server model, no user, no credit) under the same distributed dedup slot a customer's run
claims, so it never runs beside one. The new run passes every existing gate; the steward's next pass records it as
the proposal's "after" and flags a base-target move beyond 20%.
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


async def approve(pid: str, by: str = "owner", note: Optional[str] = None, *, enqueue=None, claim=None,
                  release=None) -> dict:
    from src.monitoring import steward
    from app.backend.services import queue_client

    p = await asyncio.to_thread(steward.get_proposal, pid)
    if not p:
        raise StewardActionError(404, f"no proposal {pid}")
    if p["status"] != "pending":
        raise StewardActionError(409, f"proposal {pid} is {p['status']}, not pending")
    if await asyncio.to_thread(steward.reruns_today) >= steward.MAX_RERUNS_PER_DAY:
        raise StewardActionError(429, f"{steward.MAX_RERUNS_PER_DAY} re-valuations already approved today "
                                      f"(STEWARD_MAX_RERUNS_PER_DAY)")
    enqueue = enqueue or queue_client.enqueue_analysis
    claim = claim or queue_client.claim_run
    release = release or queue_client.release_run
    ticker = p["ticker"]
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
    if not await asyncio.to_thread(steward.mark_approved, pid, run_id, by, note):
        logger.warning("steward: proposal %s changed state while approving; run %s already enqueued", pid, run_id)
    return {"id": pid, "ticker": ticker, "status": "running", "run_id": run_id}
