"""GET /market/moves/{ticker}?range=1Y -- why-it-moved markers for the report's price chart (P1-5, owner 2026-12-03).

The work lives in app/backend/services/price_moves.py; this route only validates the range and keeps the blocking
compute (data calls + cache) off the event loop.
"""
from __future__ import annotations

import asyncio

from fastapi import APIRouter, HTTPException

router = APIRouter(prefix="/market", tags=["market"])

_ALLOWED = {"1D", "1W", "1M", "3M", "1Y", "3Y", "5Y"}


@router.get("/moves/{ticker}")
async def get_price_moves(ticker: str, range: str = "1Y"):   # noqa: A002 -- the query parameter is called range
    from app.backend.services import price_moves

    sym = (ticker or "").strip().upper()
    rk = (range or "1Y").strip().upper()
    if not sym or len(sym) > 20:
        raise HTTPException(status_code=400, detail="ticker required")
    if rk not in _ALLOWED:
        raise HTTPException(status_code=400, detail=f"range must be one of {sorted(_ALLOWED)}")
    if rk not in price_moves.RANGES:                         # 1D is intraday: no daily moves to mark
        return {"ticker": sym, "range": rk, "events": [], "index": None, "cached": False}
    return await asyncio.to_thread(price_moves.get_moves, sym, rk)
