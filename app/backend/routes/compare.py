"""Compare stored reports (landing search, 2026-12-04).

GET  /reports/compare?q=...            the comparison for a landing-search text ("NVDA vs AMD", "Singapore banks")
GET  /reports/compare?tickers=A,B,C    the comparison for an explicit list
GET  /reports/compare/universe         the names the caller can compare (autocomplete)
POST /reports/compare/narrative        optional AI summary over the same rows, numeric-leak guarded

The two GETs are public reads (auth_gate.PUBLIC_READ_PATTERNS, owner 2026-12-04): signed out, they see system
reports only (web_runs.user_id NULL, the same rule as billing.anonymous_may_read); with a valid token, system reports
plus the caller's own. Other users' runs are never read. The narrative POST stays signed-in. Nothing here starts an
analysis or spends a credit. Blocking DB / FX work runs in asyncio.to_thread.
"""
from __future__ import annotations

import asyncio
import logging
from typing import Optional

from fastapi import APIRouter, Depends, Header, HTTPException, Query
from pydantic import BaseModel, Field
from sqlalchemy.orm import Session

from app.backend.database import get_db

from app.backend.request_guards import internal_error
from app.backend.routes.deps import require_user
from app.backend.services import report_compare
from app.backend.services.auth_service import get_user_from_token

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


def optional_user_id(authorization: Optional[str] = Header(default=None),
                     db: Session = Depends(get_db)) -> Optional[int]:
    """The caller's user id from a valid Bearer token, else None (signed out). A missing or invalid token reads as
    signed out, like auth_gate's public-read rule. Signed out is allowed only while billing.FREE_TIER lets signed-out
    visitors read covered reports."""
    uid = None
    if authorization and authorization.startswith("Bearer "):
        user = get_user_from_token(authorization.removeprefix("Bearer ").strip(), db)
        uid = user.id if user else None
    if uid is None:
        from app.backend.services import billing
        if not billing.FREE_TIER.get("signed_out_reads"):
            raise HTTPException(status_code=401, detail="Missing or invalid Authorization header")
    return uid


@router.get("")
async def get_compare(q: Optional[str] = Query(default=None, max_length=_MAX_Q),
                      tickers: Optional[str] = Query(default=None, max_length=200),
                      user_id: Optional[int] = Depends(optional_user_id)):
    if not (q and q.strip()) and not tickers:
        raise HTTPException(status_code=422, detail="q or tickers is required")
    tl = _tickers(tickers)
    try:
        return await asyncio.to_thread(report_compare.compare, q, tl, user_id=user_id)
    except HTTPException:
        raise
    except Exception:
        raise internal_error(logger, "report_compare.compare")


@router.get("/universe")
async def get_universe(user_id: Optional[int] = Depends(optional_user_id)):
    try:
        return await asyncio.to_thread(report_compare.universe, user_id)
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
