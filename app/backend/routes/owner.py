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


@router.post("/steward/proposals/{pid}/approve")
async def approve(pid: str, body: NoteBody, user=Depends(require_admin)):
    from app.backend.services import steward_actions as sa
    try:
        return await sa.approve(pid, by=_who(user), note=body.note or None)
    except sa.StewardActionError as exc:
        raise HTTPException(status_code=exc.status, detail=exc.detail)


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
