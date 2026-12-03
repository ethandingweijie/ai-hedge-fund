"""Owner console API (owner, 2026-12-02): the valuation steward's queue, issues and review holds, for the app.

Every route requires an admin: a signed-in user with role='admin' (or the X-Admin-Secret service header) via
`deps.require_admin`. These are thin wrappers over the same services the /admin/steward* secret routes use, so the
web console and the CLI act identically; the decision is recorded under the signed-in owner's id.
"""
from __future__ import annotations

import asyncio
from typing import Optional

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field

from app.backend.routes.deps import require_admin

router = APIRouter()


def _who(user) -> str:
    return f"owner:{getattr(user, 'id', 'service')}"


class NoteBody(BaseModel):
    note: str = Field(default="", max_length=1000)


class ApproveBody(NoteBody):
    #: template_update proposals: also queue a re-valuation on the accepted template (revalue proposals always run).
    revalue: bool = False


class RollbackBody(NoteBody):
    #: the version to make live again; None reverts to the repo template file.
    version: Optional[int] = None


class HoldBody(BaseModel):
    ticker: str = Field(min_length=1, max_length=20)
    reason: str = Field(min_length=20, max_length=600)


@router.get("/steward")
async def overview(user=Depends(require_admin)):
    """Latest digest, proposals (pending, running, recently decided), open issues and active review holds."""
    from src.monitoring import steward
    from app.backend.services import review_holds as rh
    digest = await asyncio.to_thread(steward.latest_digest)
    recent = await asyncio.to_thread(steward.list_proposals, None, 60)
    return {
        "digest": digest,
        "digest_text": steward.format_text(digest) if digest else None,
        "pending": [p for p in recent if p["status"] == "pending"],
        "running": [p for p in recent if p["status"] == "running"],
        "decided": [p for p in recent if p["status"] in ("done", "rejected", "failed")][:30],
        "issues": await asyncio.to_thread(steward.open_issues, 300),
        "holds": await asyncio.to_thread(rh.list_active),
    }


@router.post("/steward/run")
async def run_pass(user=Depends(require_admin)):
    """A detection pass now (no hygiene: comps / TDnet refreshes belong to the nightly job)."""
    from src.monitoring import steward
    d = await asyncio.to_thread(steward.run_steward, hygiene=False)
    return {"digest": d, "digest_text": steward.format_text(d)}


class CoveredBuildBody(BaseModel):
    #: limit the pass to these names (any spelling); they are rebuilt even when their report is current.
    #: ["ALL"] rebuilds every covered name (the initial build).
    tickers: Optional[list[str]] = Field(default=None, max_length=100)
    #: overrides COVERED_MAX_RUNS_PER_PASS for this pass (the initial build of all 35 names: 35).
    max: Optional[int] = Field(default=None, ge=0, le=100)


@router.get("/covered")
async def covered_overview(user=Depends(require_admin)):
    """Covered universe (owner, 2026-12-03): every name's report state, the last builder pass, recent builds."""
    from app.backend.services import covered_universe
    return {"names": await asyncio.to_thread(covered_universe.coverage_list, False),
            "last_pass": await asyncio.to_thread(covered_universe.last_pass),
            "builds": await asyncio.to_thread(covered_universe.recent_builds, 60),
            "enabled": covered_universe.enabled(), "refresh_days": covered_universe.refresh_days(),
            "max_per_pass": covered_universe.max_per_pass()}


@router.post("/covered/build")
async def covered_build(body: CoveredBuildBody, user=Depends(require_admin)):
    """A builder pass now (system runs, no credit): missing reports, material filings, and any names listed."""
    from app.backend.services import covered_universe
    return await covered_universe.build_pass(tickers=body.tickers or None, max_runs=body.max,
                                             trigger=f"owner:{getattr(user, 'id', 'service')}")


@router.post("/steward/proposals/{pid}/approve")
async def approve(pid: str, body: ApproveBody, user=Depends(require_admin)):
    from app.backend.services import steward_actions as sa
    try:
        return await sa.approve(pid, by=_who(user), note=body.note or None, revalue=body.revalue)
    except sa.StewardActionError as exc:
        raise HTTPException(status_code=exc.status, detail=exc.detail)


@router.get("/holdco/{ticker}/versions")
async def holdco_versions(ticker: str, user=Depends(require_admin)):
    """Every database version of a holdco template (proposed / accepted / superseded / rejected), newest first."""
    from src.data import holdco_template_store as store
    return {"ticker": ticker.upper(), "versions": await asyncio.to_thread(store.list_versions, ticker)}


@router.post("/holdco/{ticker}/rollback")
async def holdco_rollback(ticker: str, body: RollbackBody, user=Depends(require_admin)):
    """Make an earlier version live again (version=N), or revert to the repo template file (version omitted)."""
    from src.data import holdco_template_store as store
    if not body.note.strip():
        raise HTTPException(status_code=400, detail="Say why in a line, so the rollback is on record")
    if body.version is None:
        n = await asyncio.to_thread(store.revert_to_baseline, ticker, _who(user), body.note.strip())
        return {"ticker": ticker.upper(), "live": "repo", "superseded": n}
    if not await asyncio.to_thread(store.accept, ticker, body.version, _who(user), f"rollback: {body.note.strip()}"):
        raise HTTPException(status_code=404, detail=f"no acceptable version {body.version} for {ticker.upper()}")
    return {"ticker": ticker.upper(), "live": body.version}


@router.get("/captive/{ticker}/versions")
async def captive_versions(ticker: str, user=Depends(require_admin)):
    """Every database version of a captive-finance input (proposed / accepted / superseded / rejected), newest first."""
    from src.data import captive_input_store as store
    return {"ticker": ticker.upper(), "versions": await asyncio.to_thread(store.list_versions, ticker)}


@router.post("/captive/{ticker}/rollback")
async def captive_rollback(ticker: str, body: RollbackBody, user=Depends(require_admin)):
    """Make an earlier captive input version live again (version=N), or revert to the repo input file (omitted)."""
    from src.data import captive_input_store as store
    if not body.note.strip():
        raise HTTPException(status_code=400, detail="Say why in a line, so the rollback is on record")
    if body.version is None:
        n = await asyncio.to_thread(store.revert_to_baseline, ticker, _who(user), body.note.strip())
        return {"ticker": ticker.upper(), "live": "repo", "superseded": n}
    if not await asyncio.to_thread(store.accept, ticker, body.version, _who(user), f"rollback: {body.note.strip()}"):
        raise HTTPException(status_code=404, detail=f"no acceptable version {body.version} for {ticker.upper()}")
    return {"ticker": ticker.upper(), "live": body.version}


@router.post("/steward/proposals/{pid}/reject")
async def reject(pid: str, body: NoteBody, user=Depends(require_admin)):
    from src.monitoring import steward
    if not body.note.strip():
        raise HTTPException(status_code=400, detail="Say why in a line, so the decision is on record")
    if not await asyncio.to_thread(steward.reject, pid, body.note.strip(), _who(user)):
        raise HTTPException(status_code=409, detail=f"proposal {pid} is not pending")
    return {"id": pid, "status": "rejected"}


@router.post("/steward/issues/{fingerprint}/settle")
async def settle(fingerprint: str, body: NoteBody, user=Depends(require_admin)):
    from src.monitoring import steward
    if not body.note.strip():
        raise HTTPException(status_code=400, detail="A settle needs the decision, in a line")
    if not await asyncio.to_thread(steward.settle, fingerprint, body.note.strip(), _who(user)):
        raise HTTPException(status_code=404, detail=f"no issue {fingerprint}")
    return {"fingerprint": fingerprint, "status": "settled"}


@router.post("/steward/issues/{fingerprint}/reopen")
async def reopen(fingerprint: str, user=Depends(require_admin)):
    from src.monitoring import steward
    if not await asyncio.to_thread(steward.reopen, fingerprint):
        raise HTTPException(status_code=404, detail=f"no issue {fingerprint}")
    return {"fingerprint": fingerprint, "status": "open"}


@router.post("/holds")
async def place_hold(body: HoldBody, user=Depends(require_admin)):
    from app.backend.services import review_holds as rh
    return await asyncio.to_thread(rh.place, body.ticker, body.reason, _who(user))


@router.post("/holds/{ticker}/lift")
async def lift_hold(ticker: str, body: NoteBody, user=Depends(require_admin)):
    from app.backend.services import review_holds as rh
    if not await asyncio.to_thread(rh.lift, ticker, body.note or "lifted", _who(user)):
        raise HTTPException(status_code=404, detail=f"no active hold on {ticker}")
    return {"ticker": ticker.upper(), "active": False}
