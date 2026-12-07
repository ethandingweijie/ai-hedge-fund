"""SEC companyfacts for US filers: the filed revenue, net income, equity, cover-page shares and debt.

One call per filer (https://data.sec.gov/api/xbrl/companyfacts/CIK##########.json, ~4 MB, ~1.5 s), no key, a
User-Agent and <=10 requests a second (the throttle in src/data/sec_edgar.py is reused). The CIK comes from the
existing resolver: sec_segments._resolve_filer (ADR aliases, share-class hyphens) then sec_edgar.resolve_cik.

Concept choice is the probe's (plan section 2, AAPL/MSFT/V on 2026-12-01):
  * revenue: an ordered list, because the tag varies by filer and by year (AAPL moved to
    RevenueFromContractWithCustomerExcludingAssessedTax; MSFT's `Revenues` stops in 2010). The concept whose
    newest annual value is newest wins; list order breaks a tie.
  * equity: StockholdersEquity (parent). V's stops in 2011 -- the newest-wins rule then takes the total-equity
    concept if it is newer, and says so (`concept`).
  * shares: dei:EntityCommonStockSharesOutstanding, the cover-page count with its own as-of date. companyfacts
    drops dimensions, so a multi-class cover page arrives as several values with one accession and one date:
    they are summed and `classes` says how many. V tags its classes only dimensionally, so its newest
    undimensioned value is from 2010: a cover count older than 18 months is not used.
  * Periods are chosen by `end` and duration (350-380 days, form 10-K/20-F/40-F), never by list position.

Everything is soft: any failure returns None.
"""
from __future__ import annotations

import logging
from datetime import date, datetime, timezone
from typing import Any, Callable, Optional

logger = logging.getLogger(__name__)

COMPANYFACTS_URL = "https://data.sec.gov/api/xbrl/companyfacts/CIK{cik}.json"
FILING_INDEX_URL = "https://www.sec.gov/Archives/edgar/data/{cik_int}/{accn_nodash}/"
_UA = "AI-Hedge-Fund (research@aihedgefund.local)"
_ANNUAL_FORMS = ("10-K", "10-K/A", "20-F", "20-F/A", "40-F", "40-F/A", "10-KT")
_TIMEOUT_S = 20.0
_SHARES_MAX_AGE_DAYS = 548

_CONCEPTS: dict[str, tuple[str, ...]] = {
    "revenue": ("RevenueFromContractWithCustomerExcludingAssessedTax", "Revenues",
                "RevenueFromContractWithCustomerIncludingAssessedTax", "SalesRevenueNet",
                "RevenuesNetOfInterestExpense", "Revenue"),
    "net_income": ("NetIncomeLoss", "ProfitLossAttributableToOwnersOfParent", "NetIncomeLossAvailableToCommonStockholdersBasic"),
    "equity": ("StockholdersEquity", "EquityAttributableToOwnersOfParent",
               "StockholdersEquityIncludingPortionAttributableToNoncontrollingInterest", "Equity"),
    "operating_income": ("OperatingIncomeLoss", "ProfitLossFromOperatingActivities"),
}
#: Owner, 2026-12-07 (second pass, D&A split): depreciation of PP&E and amortisation of intangibles as filed, the
#: D&A total they add to, and the intangibles balance (ex-goodwill) the amortisation runs off. FMP's statements carry
#: D&A only; the forecast's D&A schedule rolls each part on its own base (guidance_forecast.da_split_history).
_DA_SPLIT_CONCEPTS: dict[str, tuple[tuple[str, ...], bool]] = {
    "depreciation": (("Depreciation",), True),
    "amortization_of_intangibles": (("AmortizationOfIntangibleAssets",), True),
    "depreciation_and_amortization": (("DepreciationDepletionAndAmortization", "DepreciationAmortizationAndAccretionNet",
                                       "DepreciationAndAmortization"), True),
    "intangibles_ex_goodwill": (("IntangibleAssetsNetExcludingGoodwill", "FiniteLivedIntangibleAssetsNet"), False),
}
#: total debt "where cheap": the single concept when filed, else noncurrent + current (+ commercial paper)
_DEBT_SINGLE = ("LongTermDebt", "DebtLongtermAndShorttermCombinedAmount")
_DEBT_PARTS = ("LongTermDebtNoncurrent", "LongTermDebtCurrent", "CommercialPaper", "ShortTermBorrowings")
_FLOW_FIELDS = ("revenue", "net_income", "operating_income")
#: Remaining capacity under committed credit facilities (instant), read by the loss-maker runway.
_UNDRAWN_CREDIT = ("LineOfCreditFacilityRemainingBorrowingCapacity",)


def _default_fetch_json(url: str) -> Optional[dict]:
    try:
        import requests
        from src.data.sec_edgar import _throttle
        _throttle()
        r = requests.get(url, headers={"User-Agent": _UA, "Accept-Encoding": "gzip, deflate"}, timeout=_TIMEOUT_S)
        return r.json() if r.status_code == 200 else None
    except Exception as exc:                               # noqa: BLE001
        logger.info("sec_facts: fetch failed %s: %s", url, exc)
        return None


def resolve_cik(ticker: str) -> Optional[str]:
    """Zero-padded CIK through the existing resolvers, or None (non-US listing, unknown ticker)."""
    try:
        from src.tools.sec_segments import _resolve_filer
        filer = _resolve_filer(ticker)
        if not filer:
            return None
        from src.data.sec_edgar import resolve_cik as _rc
        return _rc(filer)
    except Exception:                                      # noqa: BLE001
        return None


def _d(s: Any) -> Optional[date]:
    try:
        return date.fromisoformat(str(s)[:10])
    except (TypeError, ValueError):
        return None


def _annual_values(units: dict, unit_pref: Optional[str]) -> tuple[Optional[str], list[dict]]:
    """(unit, [annual facts newest first, one per period end, latest filing wins])."""
    unit = unit_pref if unit_pref and unit_pref in units else next(
        (u for u in units if u.isalpha() and len(u) == 3), None)
    if not unit:
        return None, []
    best: dict[str, dict] = {}
    for x in units.get(unit) or []:
        if x.get("form") not in _ANNUAL_FORMS or x.get("val") is None:
            continue
        end, start = _d(x.get("end")), _d(x.get("start"))
        if not end:
            continue
        if start is not None and not (350 <= (end - start).days <= 380):
            continue                                       # a quarter inside a 10-K, or a stub period
        k = end.isoformat() + ("D" if start else "I")
        if k not in best or str(x.get("filed") or "") > str(best[k].get("filed") or ""):
            best[k] = x
    rows = sorted(best.values(), key=lambda x: str(x.get("end")), reverse=True)
    return unit, rows


def _pick_concept(taxonomies: dict, names: tuple[str, ...], unit_pref: Optional[str], flow: bool) -> Optional[dict]:
    """The concept whose newest annual value is newest (list order breaks ties)."""
    best = None
    for rank, name in enumerate(names):
        for tax in ("us-gaap", "ifrs-full"):
            c = (taxonomies.get(tax) or {}).get(name)
            if not c:
                continue
            unit, rows = _annual_values(c.get("units") or {}, unit_pref)
            rows = [r for r in rows if bool(r.get("start")) == flow]
            if not rows:
                continue
            key = (str(rows[0].get("end")), -rank)
            if best is None or key > best["key"]:
                best = {"key": key, "concept": f"{tax}:{name}", "unit": unit, "rows": rows,
                        "basis": "IFRS" if tax == "ifrs-full" else "US GAAP"}
    return best


def _fact(r: dict, concept: str, months: Optional[int]) -> dict:
    return {"value": float(r["val"]), "period_end": str(r.get("end"))[:10], "months": months,
            "fy": r.get("fy"), "form": r.get("form"), "accn": r.get("accn"), "filed": r.get("filed"),
            "concept": concept}


def parse_companyfacts(doc: dict, today: Optional[date] = None) -> Optional[dict]:
    """The canonical filed-facts record from a companyfacts document, or None when it holds nothing usable."""
    if not isinstance(doc, dict) or not isinstance(doc.get("facts"), dict):
        return None
    today = today or date.today()
    tax = doc["facts"]
    facts: dict[str, list] = {}
    unit = None
    basis = None
    picks: dict[str, dict] = {}
    for field, names in _CONCEPTS.items():
        p = _pick_concept(tax, names, unit, flow=field in _FLOW_FIELDS)
        if not p:
            continue
        unit = unit or p["unit"]
        basis = basis or p["basis"]
        picks[field] = p
        facts[field] = [_fact(r, p["concept"], 12 if field in _FLOW_FIELDS else None) for r in p["rows"][:3]]
    # the D&A split (2026-12-07): only alongside a record that already has its flows; never the record's lead
    if facts:
        for field, (names, flow) in _DA_SPLIT_CONCEPTS.items():
            p = _pick_concept(tax, names, unit, flow=flow)
            if p:
                facts[field] = [_fact(r, p["concept"], 12 if flow else None) for r in p["rows"][:3]]
    # total debt
    debt_rows: list[dict] = []
    single = _pick_concept(tax, _DEBT_SINGLE, unit, flow=False)
    if single:
        debt_rows = [_fact(r, single["concept"], None) for r in single["rows"][:3]]
    else:
        parts = {n: _pick_concept(tax, (n,), unit, flow=False) for n in _DEBT_PARTS}
        ends = sorted({str(r.get("end")) for p in parts.values() if p for r in p["rows"][:3]}, reverse=True)
        for end in ends[:3]:
            tot, used, accn = 0.0, [], None
            for n, p in parts.items():
                row = next((r for r in (p or {}).get("rows") or [] if str(r.get("end")) == end), None)
                if row:
                    tot += float(row["val"])
                    used.append(n)
                    accn = accn or row.get("accn")
            if "LongTermDebtNoncurrent" in used:
                debt_rows.append({"value": tot, "period_end": end[:10], "months": None, "accn": accn,
                                  "concept": "+".join(used)})
    if debt_rows:
        facts["total_debt"] = debt_rows

    # cover-page shares (dei), summed across classes filed under one accession and date
    shares = None
    so = (((tax.get("dei") or {}).get("EntityCommonStockSharesOutstanding") or {}).get("units") or {}).get("shares") or []
    if so:
        newest = max(so, key=lambda x: (str(x.get("end")), str(x.get("filed"))))
        same = [x for x in so if x.get("accn") == newest.get("accn") and x.get("end") == newest.get("end")]
        vals = sorted({float(x["val"]) for x in same if x.get("val") is not None})
        end = _d(newest.get("end"))
        if vals and end and (today - end).days <= _SHARES_MAX_AGE_DAYS:
            shares = {"outstanding": sum(vals), "as_of": end.isoformat(), "classes": len(vals),
                      "class_values": vals if len(vals) > 1 else None, "accn": newest.get("accn"),
                      "form": newest.get("form"), "filed": newest.get("filed"),
                      "basis": "cover page (dei:EntityCommonStockSharesOutstanding)"}
        elif vals and end:
            shares = {"stale": True, "as_of": end.isoformat(), "note": "the newest undimensioned cover-page count "
                      f"is from {end.isoformat()}; share classes are tagged only by dimension, which companyfacts omits"}
    # Undrawn committed credit (owner, 2026-12-05: the loss-maker runway counts it as liquidity where filed). The newest
    # undimensioned LineOfCreditFacilityRemainingBorrowingCapacity, no older than the cover-page window.
    liquidity = None
    lc = _pick_concept(tax, _UNDRAWN_CREDIT, unit, flow=False)
    if lc and lc.get("rows"):
        r0 = lc["rows"][0]
        end = _d(r0.get("end"))
        if end and (today - end).days <= _SHARES_MAX_AGE_DAYS and float(r0.get("val") or 0) > 0:
            liquidity = {"undrawn_credit": _fact(r0, lc["concept"], None)}
    if not facts and not shares:
        return None
    # the record's document: the newest annual filing that supplied a flow
    lead = None
    for f in ("revenue", "net_income", "equity"):
        if facts.get(f):
            r = facts[f][0]
            if lead is None or str(r.get("filed") or "") > str(lead.get("filed") or ""):
                lead = r
    cik = str(doc.get("cik") or "").lstrip("0")
    accn = (lead or {}).get("accn") or (shares or {}).get("accn")
    url = (FILING_INDEX_URL.format(cik_int=cik, accn_nodash=str(accn).replace("-", ""))
           if cik and accn else None)
    return {
        "source": "sec_companyfacts", "doc_id": accn, "cik": str(doc.get("cik") or "").zfill(10),
        "entity": doc.get("entityName"), "currency": unit, "basis": basis,
        "form": (lead or {}).get("form"), "filed": (lead or {}).get("filed"),
        "period_end": (lead or {}).get("period_end"), "url": url,
        "facts": facts, "shares": shares,
        **({"liquidity": liquidity} if liquidity else {}),
        "fetched_at": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
    }


def fetch_sec_facts(ticker: str, fetch_json: Optional[Callable[[str], Optional[dict]]] = None,
                    cik: Optional[str] = None) -> Optional[dict]:
    """Fetch and parse one filer's companyfacts. None on any failure (no CIK, HTTP error, nothing usable)."""
    cik = cik or resolve_cik(ticker)
    if not cik:
        return None
    doc = (fetch_json or _default_fetch_json)(COMPANYFACTS_URL.format(cik=str(cik).zfill(10)))
    try:
        rec = parse_companyfacts(doc) if doc else None
    except Exception as exc:                               # noqa: BLE001
        logger.info("sec_facts: parse failed for %s: %s", ticker, exc)
        return None
    if rec:
        rec["ticker"] = ticker
    return rec
