"""Tokyo listings: actuals and share counts from the TDnet 決算短信 summary XBRL (no key, no LLM).

The XBRL zip URL is on the TDnet ref (`xbrl_url`, set by japan_filings.resolve_filing_ref). For a name whose ref
is an ADR 20-F (Toyota, Sony: japan.ADR_20F), the resolver never looked at TDnet, so the latest tanshin is looked
up here. TDnet keeps about a month of releases; after that the phase falls back to the cached record
(src/filings/store.py), which is why the record is cached by document.
"""
from __future__ import annotations

import logging
import re
from datetime import datetime, timezone
from typing import Callable, Optional

from src.filings.tdnet_xbrl import parse_tdnet_summary_xbrl

logger = logging.getLogger(__name__)

_UA = "Mozilla/5.0 (research client; filings facts)"
_TIMEOUT_S = 30.0
_MAX_BYTES = 8_000_000
_DOC_RE = re.compile(r"/([0-9A-Za-z]+)\.zip(?:$|\?)")


def doc_id_from_url(url: Optional[str]) -> Optional[str]:
    """TDnet's document number from the zip URL (…/inbs/081220261030561115.zip -> 081220261030561115)."""
    m = _DOC_RE.search(str(url or ""))
    return m.group(1) if m else None


def _default_fetch_bytes(url: str) -> Optional[bytes]:
    try:
        import requests
        r = requests.get(url, headers={"User-Agent": _UA}, timeout=_TIMEOUT_S, stream=True)
        if r.status_code != 200:
            return None
        buf = bytearray()
        for chunk in r.iter_content(65536):
            buf.extend(chunk)
            if len(buf) > _MAX_BYTES:
                return None
        return bytes(buf)
    except Exception as exc:                               # noqa: BLE001
        logger.info("tdnet_facts: fetch failed %s: %s", url, exc)
        return None


def tdnet_ref_for(ticker: str, ref: Optional[dict],
                  tanshin_lookup: Optional[Callable[[str], Optional[dict]]] = None) -> Optional[dict]:
    """{xbrl_url, pdf_url, date, fy_end, quarter, title} for the latest tanshin, from the ref when it is a TDnet
    ref, else a fresh TDnet lookup (an ADR ref). None when TDnet has nothing (outside its ~31-day window)."""
    r = ref or {}
    if r.get("source") == "TDnet" and r.get("xbrl_url"):
        return {"xbrl_url": r.get("xbrl_url"), "pdf_url": r.get("filing_url"), "date": r.get("filing_date"),
                "fy_end": r.get("period_of_report"), "quarter": r.get("quarter"), "title": r.get("title")}
    try:
        if tanshin_lookup is None:
            from src.markets.japan_filings import latest_tanshin as tanshin_lookup
        row = tanshin_lookup(ticker)
    except Exception:                                      # noqa: BLE001
        row = None
    if not row or not row.get("xbrl_url"):
        return None
    return {"xbrl_url": row.get("xbrl_url"), "pdf_url": row.get("pdf_url"), "date": row.get("date"),
            "fy_end": row.get("fy_end"), "quarter": row.get("quarter"), "title": row.get("title")}


def record_from_summary(parsed: dict, tref: dict) -> Optional[dict]:
    """The canonical filed-facts record (same shape as sec_facts) from a parsed summary."""
    if not parsed or parsed.get("error"):
        return None
    facts: dict[str, list] = {}
    for f in parsed.get("facts") or []:
        if f.get("kind") != "actual" or f.get("field", "").startswith("shares_"):
            continue
        if f.get("period_end") is None:
            continue
        facts.setdefault(f["field"], []).append(
            {"value": f["value"], "period_end": f["period_end"], "months": f["months"],
             "consolidated": f["consolidated"], "concept": f["element"]})
    for rows in facts.values():
        # consolidated first, then newest
        rows.sort(key=lambda r: (not r["consolidated"], r["period_end"]), reverse=False)
        rows.sort(key=lambda r: r["period_end"], reverse=True)
    q = parsed.get("quarter")
    shares = dict(parsed.get("shares") or {})
    if shares:
        shares["basis"] = "issued including treasury - treasury (決算短信 summary)"
        shares["classes"] = 1
    return {
        "source": "tdnet_summary", "doc_id": doc_id_from_url(tref.get("xbrl_url")),
        "currency": parsed.get("currency") or "JPY", "basis": parsed.get("basis"),
        "form": f"決算短信 Q{q}" if q and q != 4 else "決算短信 (full year)",
        "filed": parsed.get("filing_date") or tref.get("date"),
        "period_end": parsed.get("period_end"), "period_months": parsed.get("period_months"),
        "fiscal_year_end": parsed.get("fiscal_year_end"),
        "url": tref.get("pdf_url") or tref.get("xbrl_url"), "xbrl_url": tref.get("xbrl_url"),
        "title": tref.get("title"),
        "facts": facts, "shares": shares or None,
        "forecast": parsed.get("forecast") or {}, "forecast_revised": parsed.get("forecast_revised"),
        "dividend_forecast": parsed.get("dividend_forecast") or {},
        "fetched_at": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
    }


def fetch_tdnet_facts(ticker: str, tref: dict,
                      fetch_bytes: Optional[Callable[[str], Optional[bytes]]] = None) -> Optional[dict]:
    """Download the zip `tref` points at and read it. None on any failure."""
    url = (tref or {}).get("xbrl_url")
    if not url:
        return None
    blob = (fetch_bytes or _default_fetch_bytes)(url)
    if not blob:
        return None
    try:
        parsed = parse_tdnet_summary_xbrl(blob, fy_end_hint=tref.get("fy_end"))
        rec = record_from_summary(parsed, tref)
    except Exception as exc:                               # noqa: BLE001
        logger.info("tdnet_facts: parse failed for %s: %s", ticker, exc)
        return None
    if rec:
        rec["ticker"] = ticker
    return rec
