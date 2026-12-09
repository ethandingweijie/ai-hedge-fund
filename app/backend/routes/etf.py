"""ETF look-through page (owner, 2026-12-09).

GET /etf/list        public: the launch list (src/data/etf_lookthrough_universe.json) the landing search tags "ETF"
GET /etf/{ticker}    signed in: the ETF page (services/etf_lookthrough.build_page). Charges ETF_VIEW_CREDITS through
                     the run ledger (billing.reserve_etf_view) only when the page publishes a look-through value, once
                     per user per fund per billing.ETF_VIEW_WINDOW_H. 402 with the plan-limit detail when enforced and
                     out of credits, like a run start. Never starts a run or a screen.
"""
from __future__ import annotations

import asyncio
import logging

from fastapi import APIRouter, Depends, HTTPException

from app.backend.routes.deps import require_user
from app.backend.services import billing, etf_lookthrough

logger = logging.getLogger(__name__)
router = APIRouter(prefix="/etf", tags=["etf"])


@router.get("/list")
async def etf_list():
    return {"funds": await asyncio.to_thread(etf_lookthrough.public_list),
            "credits": billing.ETF_VIEW_CREDITS, "window_hours": billing.ETF_VIEW_WINDOW_H,
            "coverage_threshold": etf_lookthrough.COVERAGE_THRESHOLD}


@router.get("/{ticker}")
async def etf_page(ticker: str, user=Depends(require_user)):
    t = (ticker or "").strip().upper()
    if not etf_lookthrough.valid_ticker(t):
        raise HTTPException(status_code=422, detail="invalid ticker")
    try:
        page = await asyncio.to_thread(etf_lookthrough.build_page, t)
    except Exception:
        logger.exception("etf page failed for %s", t)
        raise HTTPException(status_code=502, detail="Fund data could not be loaded right now. Please try again.")
    charge = {"charged": False, "credits": 0, "reason": "free", "window_hours": billing.ETF_VIEW_WINDOW_H}
    if etf_lookthrough.chargeable(page):
        try:
            res = await asyncio.to_thread(billing.reserve_etf_view, user, page["ticker"])
        except billing.LimitReached as lr:
            raise HTTPException(status_code=402, detail=lr.detail)
        charge = {k: res.get(k) for k in ("charged", "credits", "reason", "window_hours")}
    page["billing"] = charge
    return page
