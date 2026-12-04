"""Compare stored reports (landing search, 2026-12-04).

GET  /reports/compare?q=...            the comparison for a landing-search text ("NVDA vs AMD", "Singapore banks")
GET  /reports/compare?tickers=A,B,C    the comparison for an explicit list
GET  /reports/compare/universe         the names the caller can compare (autocomplete)
POST /reports/compare/narrative        optional AI summary over the same rows, numeric-leak guarded

Signed-in only (require_user). Reads finished reports the caller may already open -- system reports and the caller's
own -- and never starts an analysis or spends a credit. Blocking DB / FX work runs in asyncio.to_thread.
"""
from __future__ import annotations

import asyncio
import logging
from typing import Optional

from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel, Field

from app.backend.request_guards import internal_error
from app.backend.routes.deps import require_user
from app.backend.services import report_compare

logger = logging.getLogger(__name__)
router = APIRouter(prefix="/reports/compare", tags=["compare"])

_MAX_Q = 200


def _tickers(raw: Optional[str]) -> Optional[list[str]]:
    if not raw:
        return None
    out = [t.strip() for t in raw.split(",") if t.strip()]
    if len(out) > report_compare.MAX_TICKERS * 2:
        raise HTTPException(status_code=422, detail=f"at most {report_compare.MAX_TICKERS} tickers")
    for t in out:
        if len(t) > 16:
            raise HTTPException(status_code=422, detail="ticker too long")
    return out


@router.get("")
async def get_compare(q: Optional[str] = Query(default=None, max_length=_MAX_Q),
                      tickers: Optional[str] = Query(default=None, max_length=200),
                      user=Depends(require_user)):
    if not (q and q.strip()) and not tickers:
        raise HTTPException(status_code=422, detail="q or tickers is required")
    tl = _tickers(tickers)
    try:
        return await asyncio.to_thread(report_compare.compare, q, tl, user_id=user.id)
    except HTTPException:
        raise
    except Exception:
        raise internal_error(logger, "report_compare.compare")


@router.get("/universe")
async def get_universe(user=Depends(require_user)):
    try:
        return await asyncio.to_thread(report_compare.universe, user.id)
    except Exception:
        raise internal_error(logger, "report_compare.universe")


class NarrativeRequest(BaseModel):
    tickers: list[str] = Field(min_length=2, max_length=report_compare.MAX_TICKERS)


@router.post("/narrative")
async def post_narrative(body: NarrativeRequest, user=Depends(require_user)):
    """Rebuilds the rows server-side from the stored reports (never trusts figures sent by the client)."""
    tl = _tickers(",".join(body.tickers))

    def _run():
        res = report_compare.compare(None, tl, user_id=user.id)
        return report_compare.narrative(res, user_id=user.id)
    try:
        return await asyncio.to_thread(_run)
    except Exception:
        raise internal_error(logger, "report_compare.narrative")
