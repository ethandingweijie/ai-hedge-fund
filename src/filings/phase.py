"""Phase 2.7b: filed facts for each ticker, next to the filing refs (src/pipeline.py front block).

Fills state["data"]["filing_facts"][ticker] with the canonical record (sec_facts / tdnet_facts shape) for US
filers (SEC companyfacts) and Tokyo listings (TDnet 決算短信 summary XBRL). Other markets get nothing yet.

Soft-fail throughout: a ticker whose facts cannot be read is simply absent, and the run continues on FMP.
FILING_FACTS=off turns the phase off (golden replays pin it off; tests default it off in conftest).
"""
from __future__ import annotations

import logging
import os
import time
from datetime import datetime, timezone
from typing import Callable, Optional

logger = logging.getLogger(__name__)

#: A companyfacts record younger than this is reused without a fetch (a new 10-Q/10-K appears at most daily).
SEC_CACHE_TTL_S = 24 * 3600.0


def enabled() -> bool:
    return os.environ.get("FILING_FACTS", "on").strip().lower() not in ("0", "off", "false", "no")


def market_of(ticker: str) -> Optional[str]:
    """'JP' for a Tokyo listing, 'US' for a US-listed ticker (incl. ADRs and BRK-B style classes), else None."""
    t = (ticker or "").strip().upper()
    if not t:
        return None
    try:
        from src.markets.japan import is_jp_ticker
        if is_jp_ticker(t):
            return "JP"
    except Exception:                                      # noqa: BLE001
        pass
    if "." in t:
        head, _, suffix = t.rpartition(".")
        # BRK.B / BF.B are US share classes; every other dotted suffix is an exchange (.HK, .SI, .KS, .SS, ...)
        if not (len(suffix) == 1 and suffix.isalpha() and head.isalpha()):
            return None
    return "US"


def _age_s(stamp: Optional[str]) -> float:
    try:
        dt = datetime.strptime(str(stamp)[:19], "%Y-%m-%dT%H:%M:%S").replace(tzinfo=timezone.utc)
        return (datetime.now(timezone.utc) - dt).total_seconds()
    except (TypeError, ValueError):
        return float("inf")


def facts_for_us(ticker: str, fetch: Optional[Callable] = None) -> Optional[dict]:
    from src.filings import store
    from src.filings.sec_facts import fetch_sec_facts
    cached = store.latest_for(ticker, "sec_companyfacts")
    if cached and _age_s(cached.get("_cached_fetched_at")) < SEC_CACHE_TTL_S:
        cached["cache"] = "hit"
        return cached
    rec = fetch_sec_facts(ticker, fetch_json=fetch)
    if rec and rec.get("doc_id"):
        store.save(rec)
        rec["cache"] = "miss"
        return rec
    if cached:
        cached["cache"] = "stale"
        return cached
    return rec


def facts_for_jp(ticker: str, ref: Optional[dict], fetch: Optional[Callable] = None,
                 tanshin_lookup: Optional[Callable] = None) -> Optional[dict]:
    from src.filings import store
    from src.filings.tdnet_facts import doc_id_from_url, fetch_tdnet_facts, tdnet_ref_for
    tref = tdnet_ref_for(ticker, ref, tanshin_lookup=tanshin_lookup)
    if tref:
        doc = doc_id_from_url(tref.get("xbrl_url"))
        hit = store.get("tdnet_summary", doc) if doc else None
        if hit:
            hit["cache"] = "hit"
            return hit
        rec = fetch_tdnet_facts(ticker, tref, fetch_bytes=fetch)
        if rec and rec.get("doc_id"):
            store.save(rec)
            rec["cache"] = "miss"
            return rec
    # TDnet keeps about a month: past that, the newest cached tanshin is still the newest filed figure
    cached = store.latest_for(ticker, "tdnet_summary")
    if cached:
        cached["cache"] = "stale"
    return cached


def run_filing_facts(state: dict) -> dict:
    """Fill state["data"]["filing_facts"]. Never raises."""
    data = state.setdefault("data", {})
    out = data.setdefault("filing_facts", {})
    if not enabled():
        return state
    refs = data.get("edgar_filing_refs") or {}
    for ticker in data.get("tickers") or []:
        t0 = time.perf_counter()
        try:
            mkt = market_of(ticker)
            if mkt == "US":
                rec = facts_for_us(ticker)
            elif mkt == "JP":
                rec = facts_for_jp(ticker, refs.get(ticker))
            else:
                rec = None
        except Exception as exc:                           # noqa: BLE001 -- a filing read never fails a run
            logger.warning("filing_facts: %s failed: %s", ticker, exc)
            rec = None
        dt = time.perf_counter() - t0
        if rec:
            out[ticker] = rec
            sh = (rec.get("shares") or {})
            print(f"  [filing_facts] {ticker}: {rec.get('source')} {rec.get('form') or ''} "
                  f"doc={rec.get('doc_id')} period={rec.get('period_end')} "
                  f"shares={sh.get('outstanding')} cache={rec.get('cache')} ({dt:.1f}s)")
        else:
            print(f"  [filing_facts] {ticker}: none ({dt:.1f}s)")
    return state
