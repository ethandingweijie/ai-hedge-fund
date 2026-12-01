"""A bank's total income from its own filing (owner request, 2026-12-02: HSBC).

The bank earnings-and-capital model opens on the latest year's total income (net interest income + fees + trading
and other operating income, before credit losses). The provider's "revenue" is not stable for some banks -- HSBC's
reads as gross interest plus non-interest income in only 2 of 5 years -- so since 2026-11-27 the statements rule
withholds it and the model is not built. This module supplies the FILED figure instead, from the SEC company facts
of a filer that tags it:

    ifrs-full:RevenueAndOperatingIncome   (IFRS 20-F filers: HSBC's "net operating income before change in expected
                                           credit losses and other credit impairment charges")

Used only when the statements rule has withheld the provider's figure, only for the same fiscal year as the model's
opening, and only in the filing's own currency (converted with the run's own FX rate by the caller).
Kill switch: BANK_FILED_TOTAL_INCOME=off.
"""
from __future__ import annotations

import logging
import os
import threading
import time
from datetime import date
from typing import Callable, Optional

logger = logging.getLogger(__name__)

#: listing -> SEC filer, for banks whose listing here is not the SEC ticker. Narrow on purpose: this is not a
#: dual listing (src/data/dual_listings.py routes segments, SOTP and consensus; this routes one filed figure).
FILER_ALIAS: dict[str, str] = {"00005.HK": "HSBC"}
CONCEPTS: tuple[tuple[str, str], ...] = (("ifrs-full", "RevenueAndOperatingIncome"),)
ANNUAL_FORMS = ("20-F", "20-F/A", "10-K", "10-K/A")
#: fiscal-year ends within this many days count as the same year (52/53-week and month-end conventions).
END_TOLERANCE_DAYS = 10

_CACHE: dict[str, tuple[float, Optional[dict]]] = {}
_LOCK = threading.Lock()
_TTL_S = 12 * 3600


def enabled() -> bool:
    return os.environ.get("BANK_FILED_TOTAL_INCOME", "on").strip().lower() not in ("0", "off", "false", "no")


def _canon(ticker: str) -> str:
    t = (ticker or "").strip().upper()
    try:
        from src.tools.ticker_canonical import canonical_ticker
        return (canonical_ticker(t) or t).upper()
    except Exception:                                      # noqa: BLE001
        return t


def _companyfacts(cik: str, fetch_json: Optional[Callable[[str], Optional[dict]]]) -> Optional[dict]:
    if fetch_json is None:
        with _LOCK:
            hit = _CACHE.get(cik)
            if hit and time.time() - hit[0] < _TTL_S:
                return hit[1]
        from src.filings.sec_facts import _default_fetch_json
        doc = _default_fetch_json(f"https://data.sec.gov/api/xbrl/companyfacts/CIK{cik}.json")
        with _LOCK:
            _CACHE[cik] = (time.time(), doc)
        return doc
    return fetch_json(f"https://data.sec.gov/api/xbrl/companyfacts/CIK{cik}.json")


def _d(s) -> Optional[date]:
    try:
        return date.fromisoformat(str(s)[:10])
    except (TypeError, ValueError):
        return None


def _doc_for(ticker: str, fetch_json, cik: Optional[str]) -> Optional[dict]:
    t = _canon(ticker)
    if cik is None:
        from src.filings.sec_facts import resolve_cik
        cik = resolve_cik(FILER_ALIAS.get(t, t))
    if not cik:
        return None
    return _companyfacts(str(cik).zfill(10), fetch_json) or {}


def _fact(doc: dict, tax: str, concept: str, fy_end: Optional[str], *, flow: bool, positive: bool = True) -> Optional[dict]:
    """One annual fact for the fiscal year ending `fy_end` (a flow spans ~a year; a balance is the year-end instant)."""
    want = _d(fy_end)
    units = (((doc.get("facts") or {}).get(tax) or {}).get(concept) or {}).get("units") or {}
    for unit, rows in units.items():
        keep = []
        for r in rows:
            if r.get("form") not in ANNUAL_FORMS or not _d(r.get("end")):
                continue
            if flow and not (_d(r.get("start")) and 350 <= (_d(r["end"]) - _d(r["start"])).days <= 380):
                continue
            if not flow and r.get("start"):
                continue
            if want is not None and abs((_d(r["end"]) - want).days) > END_TOLERANCE_DAYS:
                continue
            keep.append(r)
        if not keep:
            continue
        # the latest filing of that year wins (a 20-F/A restates)
        r = sorted(keep, key=lambda r: (r["end"], str(r.get("filed") or "")))[-1]
        v = r.get("val")
        if not isinstance(v, (int, float)) or (positive and v <= 0):
            continue
        return {"value": float(v), "unit": unit, "end": r["end"], "concept": f"{tax}:{concept}",
                "form": r.get("form"), "accn": r.get("accn"), "filed": r.get("filed")}
    return None


def filed_total_income(ticker: str, fy_end: Optional[str], *, fetch_json=None, cik: Optional[str] = None) -> Optional[dict]:
    """{value, unit, end, concept, form, accn, filed} for the fiscal year ending `fy_end`, or None. Never raises."""
    if not enabled():
        return None
    try:
        doc = _doc_for(ticker, fetch_json, cik)
        if not doc:
            return None
        for tax, concept in CONCEPTS:
            hit = _fact(doc, tax, concept, fy_end, flow=True)
            if hit:
                return hit
        return None
    except Exception as exc:                               # noqa: BLE001
        logger.info("bank_income: %s failed: %s", ticker, exc)
        return None


#: Owner, 2026-12-02 (HSBC, option B): the model's credit-cost base and tax rate from the same filing.
LOAN_CONCEPTS = (("ifrs-full", "LoansAndAdvancesToCustomers"),)
ASSET_CONCEPTS = (("ifrs-full", "Assets"),)
TAX_CONCEPTS = (("ifrs-full", "IncomeTaxExpenseContinuingOperations"),)
PBT_CONCEPTS = (("ifrs-full", "ProfitLossBeforeTax"),)


def filed_bank_inputs(ticker: str, fy_end: Optional[str], *, fetch_json=None, cik: Optional[str] = None) -> dict:
    """{loan_share_of_assets, tax_rate} from the filing for the year ending `fy_end`, each {value, source} with the
    filed figures behind it; a key is absent when the filing does not give both of its parts. Never raises."""
    out: dict = {}
    if not enabled():
        return out
    try:
        doc = _doc_for(ticker, fetch_json, cik)
        if not doc:
            return out

        def first(concepts, flow, positive=True):
            for tax, concept in concepts:
                hit = _fact(doc, tax, concept, fy_end, flow=flow, positive=positive)
                if hit:
                    return hit
            return None

        loans, assets = first(LOAN_CONCEPTS, False), first(ASSET_CONCEPTS, False)
        if loans and assets and loans["unit"] == assets["unit"] and assets["value"] > 0:
            out["loan_share_of_assets"] = {
                "value": loans["value"] / assets["value"],
                "source": (f"filing: customer loans {loans['value'] / 1e9:,.1f}bn / total assets {assets['value'] / 1e9:,.1f}bn "
                           f"{loans['unit']} at {loans['end']} ({loans['form']} {loans['accn']})")}
        tax, pbt = first(TAX_CONCEPTS, True, positive=False), first(PBT_CONCEPTS, True)
        if tax and pbt and tax["unit"] == pbt["unit"] and pbt["value"] > 0:
            out["tax_rate"] = {
                "value": abs(tax["value"]) / pbt["value"],
                "source": (f"filing: income tax {abs(tax['value']) / 1e9:,.2f}bn / profit before tax {pbt['value'] / 1e9:,.2f}bn "
                           f"{tax['unit']} for the year to {tax['end']} ({tax['form']} {tax['accn']})")}
        return out
    except Exception as exc:                               # noqa: BLE001
        logger.info("bank_income: inputs %s failed: %s", ticker, exc)
        return out
