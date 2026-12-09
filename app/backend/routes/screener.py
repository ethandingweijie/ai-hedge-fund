"""
app/backend/routes/screener.py
================================
Stock screener endpoint — fetches FMP candidates + joins with internal VGPM data.
"""
import asyncio
import logging
import threading
from typing import Optional

from fastapi import APIRouter, Depends, Header, HTTPException, Query, Request
from pydantic import BaseModel, Field
from sqlalchemy.orm import Session

from app.backend.database import get_db
from app.backend.request_guards import internal_error
from app.backend.routes.deps import operator_gate, require_user
from app.backend.services import screener_ai, screener_service

logger = logging.getLogger(__name__)

router = APIRouter()


# ── Describe a screen (P1-7) ─────────────────────────────────────────────────

def _optional_user(request: Request,
                   authorization: Optional[str] = Header(default=None),
                   db: Session = Depends(get_db)):
    """The signed-in user, or None. Parsing works signed out (wherever the
    screener itself is reachable); saving does not."""
    user = getattr(request.state, "user", None)
    if user is not None:
        return user
    if not authorization or not authorization.startswith("Bearer "):
        return None
    from app.backend.services.auth_service import get_user_from_token
    return get_user_from_token(authorization.removeprefix("Bearer ").strip(), db)


def _client_key(request: Request, user) -> str:
    if user is not None:
        return f"u:{user.id}"
    fwd = (request.headers.get("X-Forwarded-For") or "").split(",")[0].strip()
    host = fwd or (request.client.host if request.client else "") or "unknown"
    return f"ip:{host}"


class ParseRequest(BaseModel):
    query: str = Field(..., min_length=1, max_length=screener_ai.MAX_QUERY_CHARS)


class MetricsRequest(BaseModel):
    symbols: list[str] = Field(default_factory=list)


class SavedScreenIn(BaseModel):
    name: str = Field(..., min_length=1, max_length=80)
    query: str = Field("", max_length=screener_ai.MAX_QUERY_CHARS)
    filters: list[dict] = Field(default_factory=list)


class SavedScreenPatch(BaseModel):
    name: Optional[str] = Field(None, max_length=80)
    query: Optional[str] = Field(None, max_length=screener_ai.MAX_QUERY_CHARS)
    filters: Optional[list[dict]] = None


@router.get("/fields")
async def get_screener_fields():
    """The filter catalogue a parse can return (fields, units, ops, ranges)."""
    return screener_ai.public_catalogue()


@router.post("/parse")
async def parse_screen(body: ParseRequest, request: Request, user=Depends(_optional_user)):
    """Plain English -> {filters, unparsed, explanation, notes, source, cached}.
    Rules first; one cheap model call only for what the rules cannot read.
    Model calls are rate limited per user (per address when signed out)."""
    try:
        return await asyncio.to_thread(
            screener_ai.parse_query, body.query,
            user_id=getattr(user, "id", None), rate_key=_client_key(request, user))
    except screener_ai.RateLimited as exc:
        raise HTTPException(status_code=429,
                            detail="Too many AI screens for now; try again later or edit the filters directly.",
                            headers={"Retry-After": str(exc.retry_after)})
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc))
    except Exception:
        raise internal_error(logger, "parse_screen")


@router.post("/metrics")
async def get_screener_metrics(body: MetricsRequest):
    """Per-ticker values for the metric filters (P/E, growth, margins, net
    cash...), in the catalogue's units, from the screener's TTM cache."""
    if len(body.symbols) > screener_ai.MAX_METRIC_SYMBOLS:
        raise HTTPException(status_code=400,
                            detail=f"At most {screener_ai.MAX_METRIC_SYMBOLS} symbols per request")
    try:
        return await asyncio.to_thread(screener_ai.metrics_for, body.symbols)
    except Exception:
        raise internal_error(logger, "get_screener_metrics")


@router.get("/saved")
async def list_saved_screens(user=Depends(require_user)):
    return {"items": await asyncio.to_thread(screener_ai.list_saved, user.id)}


@router.post("/saved")
async def create_saved_screen(body: SavedScreenIn, user=Depends(require_user)):
    try:
        return await asyncio.to_thread(screener_ai.create_saved, user.id, body.name, body.query, body.filters)
    except screener_ai.TooMany as exc:
        raise HTTPException(status_code=409, detail=str(exc))
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc))


@router.get("/saved/{screen_id}")
async def get_saved_screen(screen_id: str, user=Depends(require_user)):
    row = await asyncio.to_thread(screener_ai.get_saved, user.id, screen_id)
    if row is None:
        raise HTTPException(status_code=404, detail="Saved screen not found")
    return row


@router.put("/saved/{screen_id}")
async def update_saved_screen(screen_id: str, body: SavedScreenPatch, user=Depends(require_user)):
    try:
        row = await asyncio.to_thread(screener_ai.update_saved, user.id, screen_id,
                                      name=body.name, query=body.query, filters=body.filters)
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc))
    if row is None:
        raise HTTPException(status_code=404, detail="Saved screen not found")
    return row


@router.delete("/saved/{screen_id}")
async def delete_saved_screen(screen_id: str, user=Depends(require_user)):
    if not await asyncio.to_thread(screener_ai.delete_saved, user.id, screen_id):
        raise HTTPException(status_code=404, detail="Saved screen not found")
    return {"deleted": True}


@router.get("/stocks")
async def get_screener_stocks(
    sector: Optional[str] = Query(None, description="FMP sector name e.g. Technology"),
    exchange: Optional[str] = Query(None, description="Exchange e.g. NASDAQ, NYSE"),
    country: str = Query("US"),
    marketCapMin: Optional[int] = Query(None, description="Minimum market cap in USD"),
    marketCapMax: Optional[int] = Query(None, description="Maximum market cap in USD"),
    limit: int = Query(100, ge=1, le=500, description="Page size"),
    offset: Optional[int] = Query(None, ge=0, description="Rows to skip (paging)"),
    page: Optional[int] = Query(None, ge=1, description="1-based page; offset = (page-1)*limit"),
    sort: Optional[str] = Query(None, description="score (default) | marketCap | price | change | symbol"),
    order: Optional[str] = Query(None, pattern="^(asc|desc)$"),
    refresh: bool = Query(False, description="Force fresh FMP fetch, bypassing 24h cache"),
    live: bool = Query(True, description="Overlay live quotes (price / day change) on the page"),
):
    """One page of the US screener. Every filter, the sort and the page apply
    to the merged universe: `total` counts all matches and `has_more` says
    whether another page exists. Without offset/page this is page 1, so old
    callers see the same `items` / `total` / `cached` keys as before."""
    try:
        screener_service.normalize_sort(sort)
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc))
    if offset is None:
        offset = (page - 1) * limit if page else 0
    try:
        # Run in thread so blocking FMP/SQLite calls don't stall the event loop.
        result = await asyncio.to_thread(
            screener_service.get_screener_stocks,
            sector=sector,
            exchange=exchange,
            country=country,
            market_cap_more_than=marketCapMin,
            market_cap_lower_than=marketCapMax,
            limit=limit,
            offset=offset,
            sort=sort,
            order=order,
            live=live,
            force_refresh=refresh,
        )
        return screener_ai.tag_themes(result)
    except Exception:
        raise internal_error(logger, "get_screener_stocks")


def _hk_result(refresh: bool) -> dict:
    result = screener_service.get_hk_screener_stocks(force_refresh=refresh)
    # Live price + day change on every row (one FMP call per exchange).
    result = screener_service.overlay_exchange_quotes(result, "HKSE")
    return screener_ai.tag_themes(screener_service.annotate_currency(result, "HK"))


def _sg_result(refresh: bool) -> dict:
    result = screener_service.get_sg_screener_stocks(force_refresh=refresh)
    result = screener_service.overlay_exchange_quotes(result, "SES")
    return screener_ai.tag_themes(screener_service.annotate_currency(result, "SG"))


@router.get("/hk-stocks")
async def get_hk_screener_stocks(
    refresh: bool = Query(False, description="Force fresh AKShare fetch, bypassing 24h cache"),
):
    """HKEX universe with VGPM scores computed within the HK peer universe.
    Rows carry `currency` (listing currency of price and marketCap) and
    `marketCapUsd` (None when no FX rate is available)."""
    try:
        return await asyncio.to_thread(_hk_result, refresh)
    except Exception:
        raise internal_error(logger, "get_hk_screener_stocks")


@router.get("/sg-stocks")
async def get_sg_screener_stocks(
    refresh: bool = Query(False, description="Force fresh yfinance fetch, bypassing 24h cache"),
):
    """SGX universe (depositary receipts excluded) with VGPM scores computed
    within the SG peer universe; currency fields as for /hk-stocks."""
    try:
        return await asyncio.to_thread(_sg_result, refresh)
    except Exception:
        raise internal_error(logger, "get_sg_screener_stocks")


def _intl_result(market: str, refresh: bool) -> dict:
    result = screener_service.get_intl_screener_stocks(market, force_refresh=refresh)
    for ex in screener_service.INTL_SCREENERS[market]["quote_exchanges"]:
        result = screener_service.overlay_exchange_quotes(result, ex)
    return screener_ai.tag_themes(screener_service.annotate_currency(result, market))


@router.get("/jp-stocks")
async def get_jp_screener_stocks(refresh: bool = Query(False, description="Force a fresh FMP build")):
    """Tokyo Stock Exchange universe (largest names per sector) with VGPM scores computed within Japan;
    currency fields as for /hk-stocks (JPY)."""
    try:
        return await asyncio.to_thread(_intl_result, "JP", refresh)
    except Exception:
        raise internal_error(logger, "get_jp_screener_stocks")


@router.get("/kr-stocks")
async def get_kr_screener_stocks(refresh: bool = Query(False, description="Force a fresh FMP build")):
    """KOSPI + KOSDAQ universe (largest names per sector) with VGPM scores computed within Korea;
    currency fields as for /hk-stocks (KRW)."""
    try:
        return await asyncio.to_thread(_intl_result, "KR", refresh)
    except Exception:
        raise internal_error(logger, "get_kr_screener_stocks")


@router.get("/lookup")
async def lookup_ticker(symbol: str = Query(..., description="Ticker symbol or company name to look up")):
    try:
        result = await asyncio.to_thread(screener_service.lookup_ticker, symbol)
    except screener_service.ProviderUnavailable as exc:
        logger.warning("lookup %r: provider unavailable: %s", symbol, exc)
        raise HTTPException(status_code=503,
                            detail="Market data provider unavailable — try again shortly",
                            headers={"Retry-After": "5"})
    if result is None:
        raise HTTPException(status_code=404, detail=f"'{symbol}' not found")
    return result


# Write-back of fresh prices into the screener caches runs behind the
# response, one at a time: it rewrites every cached universe row, and doing
# it inline added its latency to every tick.
_writeback_lock = threading.Lock()


def _write_back(quotes: dict) -> None:
    if not _writeback_lock.acquire(blocking=False):
        return                       # one already running; the next tick catches up
    try:
        screener_service.update_cached_prices(quotes)
    except Exception:
        logger.debug("price write-back failed", exc_info=True)
    finally:
        _writeback_lock.release()


@router.get("/prices")
async def get_live_prices(
    symbols: str = Query(..., description="Comma-separated ticker symbols e.g. AAPL,MSFT,NVDA"),
):
    """Live quotes: {quotes: {symbol: {price, change_pct, volume, marketCap,
    as_of, stale?}}, missing: [...], stale: [...], as_of}.

    Symbols are deduped and capped at MAX_PRICE_SYMBOLS. Quotes come from
    FMP batch-quote behind a ~10 s single-flight cache; `stale` lists
    symbols whose price is not live (provider failed and a recent cached
    value was served, or the provider's own quote is days old — delisted or
    suspended). A price <= 0 is never returned."""
    tickers = screener_service._dedupe_symbols(symbols.split(","))
    if not tickers:
        raise HTTPException(status_code=400, detail="No symbols provided")
    if len(tickers) > screener_service.MAX_PRICE_SYMBOLS:
        raise HTTPException(
            status_code=400,
            detail=f"Too many symbols ({len(tickers)}); at most "
                   f"{screener_service.MAX_PRICE_SYMBOLS} per request")
    detail = await asyncio.to_thread(screener_service.get_live_quotes_detail, tickers)
    fresh = {s: q for s, q in detail["quotes"].items() if not q.get("stale")}
    logger.info("get_live_prices: %d requested, %d live, %d stale, %d missing",
                len(tickers), len(fresh), len(detail["stale"]), len(detail["missing"]))
    if fresh:
        asyncio.get_running_loop().run_in_executor(None, _write_back, fresh)
    return detail


# ── Admin: VGPM backfill ──────────────────────────────────────────────────────

# Phase 5 (multi-replica web): the in-process `_backfill_running` flag only
# protected ONE replica. The guard is now a Redis lock shared with the arq
# worker's scheduled run_vgpm_backfill_task, so the daily job and an admin
# trigger can never run concurrently on ANY replica. When Redis is
# unavailable we degrade to the old per-process flag (single-replica
# semantics, same as pre-Phase 5).
_backfill_running_local = False


@router.post("/admin/backfill-universe", dependencies=[Depends(operator_gate)])
async def backfill_universe(
    passes: int = Query(5, ge=1, le=15, description="Retry passes for rate-limited tickers"),
    delay: int = Query(30, ge=5, le=120, description="Seconds between batches for FMP rate-limit reset"),
    batch_size: int = Query(50, ge=10, le=100, description="Tickers per VGPM scoring batch"),
):
    """Admin endpoint: fetch all US stocks ≥$2B, score VGPM in batches, and
    pre-compute cache entries for every frontend market-cap filter.

    First run takes ~20-25 min (1,400 tickers × 8 FMP calls each).
    Subsequent runs with warm raw_metrics_cache complete in seconds.

    Returns 409 when a backfill is already running — on any web replica or
    in the arq worker (daily scheduled run).
    """
    global _backfill_running_local

    from app.backend.services.redis_locks import (
        VGPM_BACKFILL_LOCK_NAME,
        VGPM_BACKFILL_LOCK_TTL_S,
        try_lock,
        unlock,
    )

    acquired, token = await try_lock(VGPM_BACKFILL_LOCK_NAME, VGPM_BACKFILL_LOCK_TTL_S)
    if not acquired:
        raise HTTPException(status_code=409, detail="Backfill already in progress")
    if token is None:
        # Redis unavailable — fail-open degraded path: per-process guard only.
        if _backfill_running_local:
            raise HTTPException(status_code=409, detail="Backfill already in progress")
        _backfill_running_local = True

    def _run() -> dict:
        return screener_service.backfill_master_universe(
            batch_size=batch_size,
            passes=passes,
            delay=delay,
        )

    try:
        return await asyncio.to_thread(_run)
    finally:
        if token is not None:
            await unlock(VGPM_BACKFILL_LOCK_NAME, token)
        else:
            _backfill_running_local = False
