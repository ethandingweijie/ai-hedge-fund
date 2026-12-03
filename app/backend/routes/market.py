"""
app/backend/routes/market.py
============================
Public market metadata (P0-3, owner 2026-12-03): company logos.

GET /market/logo/{ticker}         -> {"ticker", "url"}       url null = no logo, show the letter circle
GET /market/logos?tickers=A,B,C   -> {"logos": {A: url|null, ...}}   up to company_logo.MAX_BATCH tickers

Public (auth_gate.PUBLIC_READ_PATTERNS): the landing page renders logos before sign-in. Only a URL is returned --
no user data -- and every lookup is cached per ticker (company_logo), so a repeat costs no FMP call.
"""
from __future__ import annotations

import asyncio

from fastapi import APIRouter, HTTPException, Query, Response

from app.backend.services import company_logo

router = APIRouter(prefix="/market", tags=["market"])

#: Browsers may keep the answer for a day; logos change rarely and a miss is re-checked server-side daily anyway.
_CACHE_HEADER = "public, max-age=86400"


@router.get("/logo/{ticker}")
async def get_logo(ticker: str, response: Response):
    t = company_logo.normalize(ticker)
    if t is None:
        raise HTTPException(status_code=422, detail="Not a ticker")
    url = await asyncio.to_thread(company_logo.logo_url, t)
    response.headers["Cache-Control"] = _CACHE_HEADER
    return {"ticker": t, "url": url}


@router.get("/logos")
async def get_logos(response: Response, tickers: str = Query(..., max_length=2000)):
    asked = [x for x in (tickers or "").split(",") if x.strip()]
    if not asked:
        return {"logos": {}}
    logos = await asyncio.to_thread(company_logo.logo_urls, asked)
    response.headers["Cache-Control"] = _CACHE_HEADER
    return {"logos": logos}
