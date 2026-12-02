"""Captive-finance input refresh (owner, 2026-12-02): keeps the accepted inputs behind the Japan segment-earnings SOTP's
captive rows (src/data/captive_finance_inputs.json, read by segment_earnings_sotp.captive_input()) a year current,
inside the nightly steward pass.

The figures are a fiscal-year-end balance sheet the EDINET segment note does not tag, read from the companies' own
documents. Per entry, every night:

1. **Stale** (a steward issue, kind ``captive_input_stale``): the live input's ``as_of`` is more than 300 days before
   the period end of the segment note the engine reads (segment_earnings_sotp.CAPTIVE_STALE_DAYS) -- the engine then
   leaves the captive row unpriced, and the issue names both dates.
2. **Newer fiscal year** -- detection, fetch, parse, validate, propose:

   7203.T Toyota   the FY's Financial Summary PDF ({FY}_4q_summary_en.pdf, FY = the fiscal year ending March of that
                   year), "Consolidated Statement of Financial Position on Non-Financial Services Businesses and
                   Financial Services Business", (Financial Services Business) block: equity = total assets - total
                   liabilities; net debt = short-term and current portion of long-term debt + long-term debt - cash.
                   Looked for once a TDnet 決算短信 for 7203.T is recorded after the FY end (filing_events), or
                   TOYOTA_CLOCK_DAYS after it when the watcher has none. A missing PDF is an issue, never a guess.
                   Validated: the block's subtotals add up, assets > liabilities, debt and cash non-negative, and
                   assets - liabilities = equity within rounding when the block shows equity.
   7267.T Honda    American Honda Finance Corp. (SEC CIK 0000864270): a 10-K in the submissions feed whose report date
                   is after ``as_of``; equity (StockholdersEquity), total debt incl. CP and bank loans
                   (DebtLongtermAndShorttermCombinedAmount), cash (CashAndCashEquivalentsAtCarryingValue) and assets
                   from companyfacts for that accession and date; USDJPY at the FY end (FMP); grossed up to Honda's
                   Financial Services segment by coverage = AHFC assets (JPY) / segment assets (EDINET note of the
                   same FY). Validated: coverage in [0.5, 1.0]; when Honda's gross finance-subsidiary liabilities are
                   supplied, AHFC debt / them in [0.5, 1.0] and within 0.10 of the coverage.

   A candidate passes as a ``captive_input_update`` proposal (old vs new figures, % changes, full sourcing) with a
   PROPOSED row in captive_input_versions (src/data/captive_input_store.py). A fetch, parse or validation failure
   is a steward issue (``captive_refresh_error``), never a proposal. Idempotent: no proposal while one is pending for
   the ticker, and a candidate already proposed, accepted or rejected (same as_of and figures) is not proposed again.

Nothing applies without the owner: approving accepts the version, and captive_input() reads it from then on.
Network calls live only here, behind injectable `Sources`. Kill switch STEWARD_CAPTIVE_REFRESH=off.
"""
from __future__ import annotations

import json
import logging
import os
import re
import uuid
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta, timezone
from typing import Callable, Optional

logger = logging.getLogger(__name__)

ENV = "STEWARD_CAPTIVE_REFRESH"
KIND_STALE = "captive_input_stale"
KIND_ERROR = "captive_refresh_error"
PROPOSAL_KIND = "captive_input_update"

AHFC_CIK = "0000864270"
SEC_SUBMISSIONS_URL = f"https://data.sec.gov/submissions/CIK{AHFC_CIK}.json"
SEC_FACTS_URL = f"https://data.sec.gov/api/xbrl/companyfacts/CIK{AHFC_CIK}.json"
SEC_ARCHIVE_URL = "https://www.sec.gov/Archives/edgar/data/{cik}/{acc}/{doc}"
TOYOTA_PDF_URL = "https://global.toyota/pages/global_toyota/ir/financial-results/{fy}_4q_summary_en.pdf"
FMP_FX_URL = "https://financialmodelingprep.com/stable/historical-price-eod/light"

#: Toyota reports its full year in early May; without a recorded TDnet event the PDF is looked for this long after
#: the FY end (the watcher only covers names with a report or a watchlist entry).
TOYOTA_CLOCK_DAYS = 75
COVERAGE_RANGE = (0.5, 1.0)
GROSS_LIAB_TOLERANCE = 0.10
ROUNDING_M = 2.0                       # yen millions: subtotals in the table may differ by rounding

AHFC_CONCEPTS = {
    "stockholders_equity_attributable": "StockholdersEquity",
    "total_debt": "DebtLongtermAndShorttermCombinedAmount",
    "cash_and_cash_equivalents": "CashAndCashEquivalentsAtCarryingValue",
    "total_assets": "Assets",
}
AHFC_TOTAL_EQUITY = "StockholdersEquityIncludingPortionAttributableToNoncontrollingInterest"


class RefreshError(Exception):
    """A fetch / parse / validation failure: becomes a steward issue, never a proposal."""

    def __init__(self, stage: str, msg: str, evidence: Optional[dict] = None):
        super().__init__(msg)
        self.stage = stage
        self.evidence = evidence or {}


def enabled() -> bool:
    return os.environ.get(ENV, "on").strip().lower() not in ("0", "off", "false", "no")


def _today() -> date:
    return datetime.now(timezone.utc).date()


def _d(s) -> Optional[date]:
    try:
        return date.fromisoformat(str(s or "")[:10])
    except ValueError:
        return None


def _row(r, key, idx):
    try:
        return r[key]
    except Exception:                                      # noqa: BLE001
        return r[idx]


# ── network (defaults; every one is injectable through Sources) ────────────

def _sec_json(url: str) -> Optional[dict]:
    import requests
    from src.data.sec_edgar import _SEC_UA, _throttle
    _throttle()
    r = requests.get(url, headers={"User-Agent": _SEC_UA, "Accept-Encoding": "gzip, deflate"}, timeout=30)
    if r.status_code == 404:
        return None
    r.raise_for_status()
    return r.json()


def _get_pdf(url: str) -> Optional[bytes]:
    """The PDF's bytes, or None when the URL does not serve a PDF (404, or an HTML error page)."""
    import requests
    r = requests.get(url, headers={"User-Agent": "Mozilla/5.0 (research client; captive refresh)"}, timeout=40)
    if r.status_code == 404:
        return None
    r.raise_for_status()
    return r.content if r.content[:5] == b"%PDF-" else None


def _fmp_usdjpy(day: date) -> Optional[dict]:
    """USDJPY end of day on `day` (or the last print in the week before it): {rate, date, source}."""
    import requests
    key = os.environ.get("FMP_API_KEY")
    if not key:
        return None
    r = requests.get(FMP_FX_URL, params={"symbol": "USDJPY", "from": (day - timedelta(days=7)).isoformat(),
                                         "to": day.isoformat(), "apikey": key}, timeout=20)
    r.raise_for_status()
    rows = [x for x in (r.json() or []) if _d(x.get("date")) and _d(x.get("date")) <= day]
    rows.sort(key=lambda x: x["date"], reverse=True)
    for x in rows:
        v = x.get("price", x.get("close"))
        if isinstance(v, (int, float)) and v > 0:
            return {"rate": float(v), "date": str(x["date"])[:10], "source": f"FMP USDJPY end-of-day {x['date'][:10]}"}
    return None


def _edinet_fs_segment_assets(ticker: str, fy_end: date) -> Optional[dict]:
    """The Financial Services segment's assets (full JPY) from the EDINET 有価証券報告書 note for the FY ending
    `fy_end`, or None when that year's note is not on EDINET (yet)."""
    from src.tools import edinet_segments as es
    fn = es.get_segment_footnote(ticker, _today().isoformat())
    if not fn or _d(fn.get("period_end")) != fy_end:
        return None
    for s in fn.get("segments") or []:
        if "FinancialServices" in str(s.get("member") or "") and isinstance(s.get("assets"), (int, float)):
            return {"assets": float(s["assets"]), "period_end": fn.get("period_end"), "doc_id": fn.get("doc_id"),
                    "source_url": fn.get("source_url"), "segment": s.get("name")}
    return None


def _segment_period_end(ticker: str) -> Optional[str]:
    """The period end of the segment note the engine reads today (segment_providers, EDINET for Tokyo names)."""
    from src.tools.segment_providers import get_segment_footnote
    fn = get_segment_footnote(ticker, _today().isoformat(), profit_only_ok=True)
    return (fn or {}).get("period_end")


def _toyota_results_events(ticker: str, since: date) -> list[dict]:
    from src.monitoring.holdco_refresh import periodic_filings_since
    return [f for f in periodic_filings_since(ticker, since)
            if str(f.get("source") or "").upper().startswith("TDNET")]


@dataclass
class Sources:
    sec_json: Callable[[str], Optional[dict]] = _sec_json
    pdf: Callable[[str], Optional[bytes]] = _get_pdf
    usdjpy: Callable[[date], Optional[dict]] = _fmp_usdjpy
    segment_assets: Callable[[str, date], Optional[dict]] = _edinet_fs_segment_assets
    #: Honda's disclosed gross finance-subsidiary liabilities (JPY) for the FY, when a source has them; the business
    #: report states it in prose only, so the default has none and the cross-check is recorded as not available.
    gross_finance_liabilities: Callable[[str, date], Optional[float]] = field(default=lambda t, d: None)
    segment_period_end: Callable[[str], Optional[str]] = _segment_period_end
    results_events: Callable[[str, date], list] = _toyota_results_events
    pdf_text: Optional[Callable[[bytes], list[str]]] = None


def pdf_pages(blob: bytes) -> list[str]:
    import fitz                                            # PyMuPDF
    doc = fitz.open(stream=blob, filetype="pdf")
    return [doc[i].get_text("text") for i in range(doc.page_count)]


# ── the live entries ───────────────────────────────────────────────────────

def live_entries() -> dict[str, dict]:
    """Every captive entry as the engine would read it: the repo file, the latest accepted overlay version on top."""
    from src.agents.analysis import segment_earnings_sotp as ses
    doc = json.loads(ses._CAPTIVE_INPUTS_PATH.read_text(encoding="utf-8"))
    out = {str(t).upper(): dict(e) for t, e in (doc.get("entries") or {}).items()}
    try:
        from src.data import captive_input_store as store
        out.update(store.accepted_overlays())
    except Exception:                                      # noqa: BLE001
        pass
    return out


def _version_of(e: dict):
    return e.get("_overlay_version") or "repo"


def _march_ends_after(as_of: date, today: date, lag_days: int) -> list[date]:
    """Fiscal year ends (March 31) after `as_of` that are at least `lag_days` behind today, newest first."""
    out = []
    y = as_of.year if as_of < date(as_of.year, 3, 31) else as_of.year + 1
    while date(y, 3, 31) + timedelta(days=lag_days) <= today:
        out.append(date(y, 3, 31))
        y += 1
    return list(reversed(out))


# ── Toyota: the Financial Summary's financial-services balance sheet ───────

_FS_HEADER = "Consolidated Statement of Financial Position on Non-Financial Services Businesses"
_MONTHS = ("January|February|March|April|May|June|July|August|September|October|November|December")
_DATE_RE = re.compile(rf"\b({_MONTHS}) (\d{{1,2}}), (\d{{4}})\b")
_NUM_RE = re.compile(r"^\(?-?[\d,]+(?:\.\d+)?\)?$|^[－\-—–]$")


def _num(s: str) -> float:
    s = s.strip()
    if s in ("－", "-", "—", "–"):
        return 0.0
    neg = s.startswith("(") and s.endswith(")")
    v = float(s.strip("()").replace(",", ""))
    return -v if neg else v


def _date_label(d: date) -> str:
    return f"{d.strftime('%B')} {d.day}, {d.year}"


def parse_toyota_fs(text: str, fy_end: date) -> dict:
    """{components (yen millions), column} of the (Financial Services Business) block at `fy_end`. Raises
    RefreshError('parse', ...) when the statement, the column or a required line is missing."""
    i = text.find(_FS_HEADER)
    if i < 0:
        raise RefreshError("parse", "the 'Consolidated Statement of Financial Position on Non-Financial Services "
                                    "Businesses and Financial Services Business' was not found")
    body = text[i:]
    cut = body.find("Consolidated Statement of Income on")
    if cut > 0:
        body = body[:cut]
    cols: list[str] = []
    for m in _DATE_RE.finditer(body[:800]):
        lab = m.group(0)
        if lab not in cols:
            cols.append(lab)
    want = _date_label(fy_end)
    if want not in cols:
        raise RefreshError("parse", f"no '{want}' column in the statement (columns: {', '.join(cols) or 'none'})",
                           {"columns": cols})
    col = cols.index(want)
    lines = [ln.strip() for ln in body.splitlines() if ln.strip()]
    side = block = section = None
    vals: dict[tuple, float] = {}
    k = 0
    while k < len(lines):
        ln = lines[k]
        if ln in ("Assets", "Liabilities"):
            side = ln.lower()
        elif ln.startswith("(Financial Services Business)"):
            block = "fs"
        elif ln.startswith("(Non-Financial Services Businesses)"):
            block = "nfs"
        elif ln.startswith("(Elimination)"):
            block = "elim"
        elif ln.startswith("(Consolidated)") and ln == "(Consolidated)":
            block = "cons"
        elif ln in ("Current assets", "Non-current assets", "Current liabilities", "Non-current liabilities"):
            section = "current" if ln.startswith("Current") else "non_current"
        elif not _NUM_RE.match(ln) and not _DATE_RE.fullmatch(ln):
            nums = []
            j = k + 1
            while j < len(lines) and _NUM_RE.match(lines[j]):
                nums.append(lines[j])
                j += 1
            if len(nums) >= len(cols) and block:
                vals.setdefault((side, block, section, ln), _num(nums[col]))
                k = j
                continue
        k += 1

    def fs(side_, label, sec=None):
        for (s, b, c, lab), v in vals.items():
            if s == side_ and b == "fs" and lab == label and (sec is None or c == sec):
                return v
        return None

    comp = {
        "total_assets": fs("assets", "Total assets"),
        "total_liabilities": fs("liabilities", "Total liabilities"),
        "short_term_and_current_portion_of_long_term_debt": fs("liabilities",
                                                               "Short-term and current portion of long-term debt"),
        "long_term_debt": fs("liabilities", "Long-term debt"),
        "cash_and_cash_equivalents": fs("assets", "Cash and cash equivalents"),
    }
    missing = [k_ for k_, v in comp.items() if v is None]
    if missing:
        raise RefreshError("parse", f"Financial Services Business block: {', '.join(missing)} not found in the "
                                    f"'{want}' column", {"found": sorted({lab for (_, b, _, lab) in vals if b == 'fs'})})
    extra = {
        "receivables_related_to_financial_services_current": fs("assets", "Receivables related to financial services",
                                                                "current"),
        "receivables_related_to_financial_services_non_current": fs("assets",
                                                                    "Receivables related to financial services",
                                                                    "non_current"),
        "other_non_current_assets": fs("assets", "Other", "non_current"),
        "total_current_assets": fs("assets", "Total current assets"),
        "total_non_current_assets": fs("assets", "Total non-current assets"),
        "total_current_liabilities": fs("liabilities", "Total current liabilities"),
        "total_non_current_liabilities": fs("liabilities", "Total non-current liabilities"),
    }
    eq = None
    for (s, b, _, lab), v in vals.items():
        if b == "fs" and re.search(r"\bequity\b", lab, re.I) and re.search(r"total", lab, re.I):
            eq = v
            break
    elim = {"assets": next((v for (s, b, _, lab), v in vals.items() if b == "elim" and lab == "Elimination of assets"),
                           None),
            "liabilities": next((v for (s, b, _, lab), v in vals.items()
                                 if b == "elim" and lab == "Elimination of liabilities"), None)}
    comp.update({k_: v for k_, v in extra.items() if v is not None})
    if eq is not None:
        comp["total_equity"] = eq
    return {"components": comp, "column": want, "elimination": elim}


def validate_toyota(comp: dict) -> list[str]:
    """Checks passed (strings); raises RefreshError('validate', ...) on the first failure."""
    ok = []
    for k in ("short_term_and_current_portion_of_long_term_debt", "long_term_debt", "cash_and_cash_equivalents"):
        if comp[k] < 0:
            raise RefreshError("validate", f"{k} is negative ({comp[k]:,.0f}m)", {"components": comp})
    ok.append("debt components and cash non-negative")
    a, liab = comp["total_assets"], comp["total_liabilities"]
    if not (a > liab > 0):
        raise RefreshError("validate", f"total assets {a:,.0f}m vs total liabilities {liab:,.0f}m: no positive "
                                       f"segment equity", {"components": comp})
    ok.append("total assets > total liabilities > 0")
    for side, parts in (("total_assets", ("total_current_assets", "total_non_current_assets")),
                        ("total_liabilities", ("total_current_liabilities", "total_non_current_liabilities"))):
        if all(isinstance(comp.get(p), (int, float)) for p in parts):
            s = sum(comp[p] for p in parts)
            if abs(s - comp[side]) > ROUNDING_M:
                raise RefreshError("validate", f"{side} {comp[side]:,.0f}m does not equal current + non-current "
                                               f"{s:,.0f}m", {"components": comp})
            ok.append(f"{side} = current + non-current")
    if isinstance(comp.get("total_equity"), (int, float)):
        if abs(a - liab - comp["total_equity"]) > ROUNDING_M:
            raise RefreshError("validate", f"assets - liabilities {a - liab:,.0f}m does not equal the block's equity "
                                           f"{comp['total_equity']:,.0f}m", {"components": comp})
        ok.append("assets - liabilities = equity shown in the block")
    debt = comp["short_term_and_current_portion_of_long_term_debt"] + comp["long_term_debt"]
    if debt > liab + ROUNDING_M:
        raise RefreshError("validate", f"debt {debt:,.0f}m exceeds total liabilities {liab:,.0f}m",
                           {"components": comp})
    ok.append("debt within total liabilities")
    return ok


def toyota_candidate(ticker: str, current: dict, fy_end: date, sources: Sources) -> dict:
    """Read, parse and validate the FY's Financial Summary; the candidate entry. Raises RefreshError."""
    url = TOYOTA_PDF_URL.format(fy=fy_end.year)
    try:
        blob = sources.pdf(url)
    except Exception as exc:                               # noqa: BLE001
        raise RefreshError("fetch", f"Financial Summary {url}: {type(exc).__name__}: {exc}", {"url": url})
    if not blob:
        raise RefreshError("fetch", f"FY{fy_end.year} Financial Summary not found at {url} (the URL pattern "
                                    f"{{FY}}_4q_summary_en.pdf did not resolve; not guessed)", {"url": url})
    pages = (sources.pdf_text or pdf_pages)(blob)
    start = next((n for n, p in enumerate(pages) if _FS_HEADER in p), None)
    if start is None:
        raise RefreshError("parse", f"{url}: the financial-services statement of financial position was not found",
                           {"url": url, "pages": len(pages)})
    parsed = parse_toyota_fs("\n".join(pages[start:start + 3]), fy_end)
    comp = {k: (int(v) if float(v).is_integer() else v) for k, v in parsed["components"].items()}
    checks = validate_toyota(comp)
    eq_m = comp["total_assets"] - comp["total_liabilities"]
    debt_m = comp["short_term_and_current_portion_of_long_term_debt"] + comp["long_term_debt"]
    nd_m = debt_m - comp["cash_and_cash_equivalents"]
    col = parsed["column"]
    printed = re.search(r"\n\s*(\d{1,3})\s*$", pages[start])
    pp = f"page {printed.group(1)} on (PDF page {start + 1} on)" if printed else f"PDF page {start + 1} on"
    elim = parsed.get("elimination") or {}
    cand = {
        "arm": current.get("arm") or "Toyota Financial Services (Financial Services Business)",
        "status": f"PROPOSED (steward captive refresh {_today().isoformat()})",
        "currency": "JPY",
        "as_of": fy_end.isoformat(),
        "tangible_equity": eq_m * 1e6,
        "tangible_equity_basis": (f"SEGMENT equity, not tangible: Financial Services Business total assets "
                                  f"{comp['total_assets']:,.0f}m less total liabilities {comp['total_liabilities']:,.0f}m "
                                  f"= {eq_m:,.0f}m (as the accepted prior year; no tangible deduction is possible from "
                                  f"this table)."),
        "net_debt": nd_m * 1e6,
        "net_debt_basis": (f"Financial Services Business: short-term and current portion of long-term debt "
                           f"{comp['short_term_and_current_portion_of_long_term_debt']:,.0f}m + long-term debt "
                           f"{comp['long_term_debt']:,.0f}m = {debt_m:,.0f}m, less cash and cash equivalents "
                           f"{comp['cash_and_cash_equivalents']:,.0f}m."),
        "components_millions": comp,
        "source": f"Toyota Motor Corporation, FY{fy_end.year} Financial Summary (Consolidated Financial Results, "
                  f"IFRS), English translation",
        "source_url": url,
        "where": (f"{pp}: 'Consolidated Statement of Financial Position on Non-Financial Services Businesses and "
                  f"Financial Services Business', column {col}, (Financial Services Business) block"),
        "units": "table in yen millions; tangible_equity / net_debt above in full yen",
        "checks": checks,
        "read_by": f"steward captive refresh {_today().isoformat()} (src/monitoring/captive_refresh.py)",
        "previous": {k: current.get(k) for k in ("as_of", "tangible_equity", "net_debt")},
    }
    if elim.get("assets") is not None or elim.get("liabilities") is not None:
        cand["note"] = (f"Before elimination of intersegment balances (assets elimination "
                        f"{abs(elim.get('assets') or 0):,.0f}m, liabilities {abs(elim.get('liabilities') or 0):,.0f}m "
                        f"at the consolidated level).")
    return cand


def toyota_detect(ticker: str, current: dict, today: date, sources: Sources) -> tuple[Optional[date], str]:
    """(the FY end to read, why) or (None, why not)."""
    as_of = _d(current.get("as_of"))
    if as_of is None:
        return None, "no as_of on the entry"
    for fy_end in _march_ends_after(as_of, today, 0):
        events = []
        try:
            events = sources.results_events(ticker, fy_end) or []
        except Exception:                                  # noqa: BLE001
            events = []
        if events:
            return fy_end, (f"TDnet 決算短信 {events[0].get('title')!r} filed {str(events[0].get('filed_at'))[:10]} "
                            f"after the FY end {fy_end.isoformat()}")
        if (today - fy_end).days >= TOYOTA_CLOCK_DAYS:
            return fy_end, (f"{(today - fy_end).days} days since the FY end {fy_end.isoformat()} (no TDnet results "
                            f"event recorded; clock {TOYOTA_CLOCK_DAYS} days)")
    return None, f"no fiscal year ended after {as_of.isoformat()} has reported yet"


# ── Honda: AHFC 10-K (SEC XBRL), grossed up to the segment ─────────────────

def newer_10k(submissions: dict, as_of: date) -> Optional[dict]:
    """The newest AHFC 10-K whose report date is after `as_of`: {accession, report_date, filed, primary_document}."""
    r = ((submissions or {}).get("filings") or {}).get("recent") or {}
    best = None
    for i, form in enumerate(r.get("form") or []):
        if form != "10-K":
            continue
        rd = _d((r.get("reportDate") or [None])[i] if i < len(r.get("reportDate") or []) else None)
        if rd is None or rd <= as_of:
            continue
        if best is None or rd > best["report_date"]:
            best = {"accession": r["accessionNumber"][i], "report_date": rd, "filed": r["filingDate"][i],
                    "primary_document": (r.get("primaryDocument") or [""] * (i + 1))[i]}
    return best


def ahfc_values(facts: dict, accession: str, end: date) -> dict:
    """USD values of the AHFC concepts for that 10-K and balance-sheet date. Raises RefreshError('parse', ...)."""
    gaap = ((facts or {}).get("facts") or {}).get("us-gaap") or {}

    def pick(concept):
        for x in ((gaap.get(concept) or {}).get("units") or {}).get("USD") or []:
            if x.get("accn") == accession and _d(x.get("end")) == end and isinstance(x.get("val"), (int, float)):
                return float(x["val"])
        return None

    out = {k: pick(c) for k, c in AHFC_CONCEPTS.items()}
    missing = [f"{AHFC_CONCEPTS[k]}" for k, v in out.items() if v is None]
    if missing:
        raise RefreshError("parse", f"AHFC companyfacts: {', '.join(missing)} not found for accession {accession} at "
                                    f"{end.isoformat()}", {"accession": accession, "end": end.isoformat()})
    tot = pick(AHFC_TOTAL_EQUITY)
    if tot is not None:
        out["noncontrolling_interest"] = tot - out["stockholders_equity_attributable"]
    return out


def honda_candidate(ticker: str, current: dict, filing: dict, sources: Sources) -> dict:
    """Read, convert, gross up and validate the AHFC 10-K; the candidate entry. Raises RefreshError."""
    end, acc = filing["report_date"], filing["accession"]
    try:
        facts = sources.sec_json(SEC_FACTS_URL)
    except Exception as exc:                               # noqa: BLE001
        raise RefreshError("fetch", f"SEC companyfacts: {type(exc).__name__}: {exc}", {"url": SEC_FACTS_URL})
    if not facts:
        raise RefreshError("fetch", "SEC companyfacts for AHFC returned nothing", {"url": SEC_FACTS_URL})
    usd = ahfc_values(facts, acc, end)
    try:
        fx = sources.usdjpy(end)
    except Exception as exc:                               # noqa: BLE001
        raise RefreshError("fetch", f"USDJPY {end.isoformat()}: {type(exc).__name__}: {exc}")
    if not fx or not isinstance(fx.get("rate"), (int, float)) or fx["rate"] <= 0:
        raise RefreshError("fetch", f"no USDJPY end-of-day rate for {end.isoformat()}")
    try:
        seg = sources.segment_assets(ticker, end)
    except Exception as exc:                               # noqa: BLE001
        raise RefreshError("fetch", f"segment assets: {type(exc).__name__}: {exc}")
    if not seg or not isinstance(seg.get("assets"), (int, float)) or seg["assets"] <= 0:
        raise RefreshError("fetch", f"Honda Financial Services segment assets for the FY ended {end.isoformat()} are "
                                    f"not available from the EDINET segment note (yet): the gross-up needs them",
                           {"fy_end": end.isoformat()})
    rate = float(fx["rate"])
    m = 1e6
    eq_jpy = usd["stockholders_equity_attributable"] * rate
    assets_jpy = usd["total_assets"] * rate
    debt_jpy = usd["total_debt"] * rate
    nd_usd = usd["total_debt"] - usd["cash_and_cash_equivalents"]
    nd_jpy = nd_usd * rate
    cov = assets_jpy / float(seg["assets"])
    checks = []
    if usd["stockholders_equity_attributable"] <= 0:
        raise RefreshError("validate", "AHFC stockholders' equity is not positive", {"usd": usd})
    if usd["total_debt"] < 0 or usd["cash_and_cash_equivalents"] < 0:
        raise RefreshError("validate", "AHFC debt or cash is negative", {"usd": usd})
    checks.append("equity positive; debt and cash non-negative")
    if not (COVERAGE_RANGE[0] <= cov <= COVERAGE_RANGE[1]):
        raise RefreshError("validate", f"coverage {cov:.1%} (AHFC assets JPY {assets_jpy / 1e12:,.2f}tn / segment "
                                       f"assets JPY {seg['assets'] / 1e12:,.2f}tn) is outside "
                                       f"{COVERAGE_RANGE[0]:.0%}-{COVERAGE_RANGE[1]:.0%}",
                           {"coverage": cov, "usd": usd, "fx": fx, "segment_assets": seg["assets"]})
    checks.append(f"coverage {cov:.1%} within {COVERAGE_RANGE[0]:.0%}-{COVERAGE_RANGE[1]:.0%}")
    gross = None
    try:
        gross = sources.gross_finance_liabilities(ticker, end)
    except Exception:                                      # noqa: BLE001
        gross = None
    if isinstance(gross, (int, float)) and gross > 0:
        share = debt_jpy / gross
        if not (COVERAGE_RANGE[0] <= share <= COVERAGE_RANGE[1]) or abs(share - cov) > GROSS_LIAB_TOLERANCE:
            raise RefreshError("validate", f"AHFC debt JPY {debt_jpy / 1e9:,.1f}bn is {share:.1%} of Honda's gross "
                                           f"finance-subsidiary liabilities JPY {gross / 1e9:,.1f}bn, against coverage "
                                           f"{cov:.1%}", {"share": share, "coverage": cov})
        checks.append(f"AHFC debt {share:.1%} of Honda's gross finance-subsidiary liabilities, consistent with the "
                      f"coverage")
    else:
        checks.append("cross-check vs Honda's gross finance-subsidiary liabilities: not available (prose disclosure)")
    te = round(eq_jpy / cov / 1e8) * 1e8
    nd = round(nd_jpy / cov / 1e8) * 1e8
    acc_nodash = acc.replace("-", "")
    url = SEC_ARCHIVE_URL.format(cik=int(AHFC_CIK), acc=acc_nodash, doc=filing.get("primary_document") or "")
    seg_m = round(float(seg["assets"]) / m)
    comps = {k: round(v / m) for k, v in usd.items()}
    return {
        "arm": current.get("arm") or "Honda Financial Services Business (finance subsidiaries)",
        "status": f"PROPOSED (steward captive refresh {_today().isoformat()})",
        "currency": "JPY",
        "as_of": end.isoformat(),
        "tangible_equity": te,
        "net_debt": nd,
        "segment_assets_millions": seg_m,
        "coverage": round(cov, 4),
        "fx_usdjpy": rate,
        "fx_date": fx.get("date") or end.isoformat(),
        "fx_source": fx.get("source") or f"FMP USDJPY end-of-day {end.isoformat()}",
        "tangible_equity_basis": (
            f"American Honda Finance Corp. (AHFC) equity attributable USD {comps['stockholders_equity_attributable']:,}m "
            f"(book = tangible, as the accepted prior year), converted at USDJPY {rate:g} ({fx.get('date')}) = JPY "
            f"{eq_jpy / 1e9:,.1f}bn, then GROSSED UP to Honda's whole Financial Services segment by asset share: AHFC "
            f"assets USD {comps['total_assets']:,}m = JPY {assets_jpy / 1e9:,.1f}bn vs segment assets JPY "
            f"{seg['assets'] / 1e9:,.1f}bn -> coverage {cov:.1%}."),
        "net_debt_basis": (
            f"AHFC total debt USD {comps['total_debt']:,}m (incl. commercial paper and bank loans) less cash USD "
            f"{comps['cash_and_cash_equivalents']:,}m (restricted cash excluded) = USD {nd_usd / m:,.0f}m = JPY "
            f"{nd_jpy / 1e9:,.1f}bn at {rate:g}, grossed up by the same {cov:.1%} coverage."),
        "us_only_alternative": {"tangible_equity": round(eq_jpy / 1e8) * 1e8, "net_debt": round(nd_jpy / 1e8) * 1e8,
                                "coverage": round(cov, 4),
                                "note": "AHFC alone, not grossed up. Not usable as-is: the engine's RoTE would divide "
                                        "the whole segment's profit by US-only equity."},
        "ahfc_components_usd_millions": comps,
        "ahfc_source": (f"American Honda Finance Corporation, Form 10-K for the fiscal year ended {end.isoformat()}, "
                        f"filed {filing.get('filed')} (accession {acc}), consolidated balance sheet; values read from "
                        f"the filing's XBRL (SEC companyfacts: {', '.join(AHFC_CONCEPTS.values())})"),
        "ahfc_source_url": url,
        "source": "AHFC Form 10-K (SEC XBRL) grossed up to Honda's Financial Services segment by asset share",
        "source_url": url,
        "where": (f"SEC companyfacts CIK{AHFC_CIK}, accession {acc}, period end {end.isoformat()}; segment assets "
                  f"from the EDINET segment note {seg.get('doc_id') or ''} ({seg.get('segment') or 'Financial Services'})"
                  ).strip(),
        "segment_assets_source": seg.get("source_url"),
        "units": "full JPY",
        "checks": checks,
        "read_by": f"steward captive refresh {_today().isoformat()} (src/monitoring/captive_refresh.py)",
        "previous": {k: current.get(k) for k in ("as_of", "tangible_equity", "net_debt")},
    }


def honda_detect(ticker: str, current: dict, today: date, sources: Sources) -> tuple[Optional[dict], str]:
    as_of = _d(current.get("as_of"))
    if as_of is None:
        return None, "no as_of on the entry"
    try:
        sub = sources.sec_json(SEC_SUBMISSIONS_URL)
    except Exception as exc:                               # noqa: BLE001
        raise RefreshError("fetch", f"SEC submissions: {type(exc).__name__}: {exc}", {"url": SEC_SUBMISSIONS_URL})
    if not sub:
        raise RefreshError("fetch", "SEC submissions for AHFC returned nothing", {"url": SEC_SUBMISSIONS_URL})
    f = newer_10k(sub, as_of)
    if not f:
        return None, f"no AHFC 10-K for a fiscal year after {as_of.isoformat()}"
    return f, f"AHFC 10-K for {f['report_date'].isoformat()} filed {f['filed']} (accession {f['accession']})"


# ── candidates for each entry ──────────────────────────────────────────────

def read_candidate(ticker: str, current: dict, today: date, sources: Sources) -> dict:
    """{status: 'none' | 'candidate', why, candidate?}. Raises RefreshError on a fetch / parse / validation failure."""
    t = ticker.upper()
    if t == "7203.T":
        fy_end, why = toyota_detect(t, current, today, sources)
        if fy_end is None:
            return {"status": "none", "why": why}
        return {"status": "candidate", "why": why, "candidate": toyota_candidate(t, current, fy_end, sources)}
    if t == "7267.T":
        filing, why = honda_detect(t, current, today, sources)
        if filing is None:
            return {"status": "none", "why": why}
        return {"status": "candidate", "why": why, "candidate": honda_candidate(t, current, filing, sources)}
    return {"status": "none", "why": "no automatic refresh for this entry"}


def _coverage_of(e: dict) -> Optional[float]:
    if isinstance(e.get("coverage"), (int, float)):
        return float(e["coverage"])
    alt = (e.get("us_only_alternative") or {}).get("coverage")
    return float(alt) if isinstance(alt, (int, float)) else None


def _fx_of(e: dict) -> Optional[float]:
    for k, v in e.items():
        if k.startswith("fx_usdjpy") and isinstance(v, (int, float)):
            return float(v)
    return None


def entry_diff(ticker: str, old: dict, new: dict) -> dict:
    """The before -> after table the Owner Console renders (money in full units of `currency`)."""
    def row(label, a, b, unit="money"):
        ch = (b / a - 1.0) if (isinstance(a, (int, float)) and isinstance(b, (int, float)) and a) else None
        return {"label": label, "before": a, "after": b, "change_pct": ch, "unit": unit}

    rows = [row("Tangible equity", old.get("tangible_equity"), new.get("tangible_equity")),
            row("Net debt", old.get("net_debt"), new.get("net_debt"))]
    oc, nc = old.get("components_millions") or {}, new.get("components_millions") or {}
    for k, lab in (("total_assets", "Total assets"), ("total_liabilities", "Total liabilities")):
        if isinstance(nc.get(k), (int, float)):
            rows.append(row(lab, (oc.get(k) or 0) * 1e6 or None, nc[k] * 1e6))
    if ticker.upper() == "7267.T" or new.get("coverage") is not None:
        if isinstance(new.get("segment_assets_millions"), (int, float)):
            rows.append(row("Segment assets", (old.get("segment_assets_millions") or 0) * 1e6 or None,
                            new["segment_assets_millions"] * 1e6))
        rows.append(row("Coverage (AHFC / segment assets)", _coverage_of(old), _coverage_of(new), "ratio"))
        rows.append(row("USDJPY at FY end", _fx_of(old), _fx_of(new), "rate"))
    return {"ticker": ticker.upper(), "arm": new.get("arm"), "currency": new.get("currency") or "JPY",
            "as_of_before": old.get("as_of"), "as_of_after": new.get("as_of"), "rows": rows,
            "source": new.get("source"), "source_url": new.get("source_url"), "where": new.get("where"),
            "fx_source": new.get("fx_source"), "checks": new.get("checks") or [],
            "version_before": _version_of(old)}


def _pending_proposal(ticker: str) -> Optional[str]:
    from src.data import db
    row = db.query_one("SELECT id FROM steward_proposals WHERE ticker = ? AND kind = ? AND status = 'pending' "
                       "ORDER BY created_at DESC LIMIT 1", [ticker.upper(), PROPOSAL_KIND])
    return _row(row, "id", 0) if row else None


def propose_candidate(ticker: str, candidate: dict, *, diff: dict, before: dict, why: str) -> dict:
    """A captive_input_update proposal carrying a PROPOSED overlay version."""
    from src.data import db
    from src.data import captive_input_store as store
    from src.monitoring import steward as sw
    t = ticker.upper()
    pid = uuid.uuid4().hex[:12]
    version = store.propose(t, candidate, source=f"captive_refresh:{why}"[:300], diff=diff, proposal_id=pid)
    moves = "; ".join(f"{r['label']} {r['change_pct']:+.1%}" for r in diff["rows"]
                      if r.get("change_pct") is not None and r["unit"] == "money")
    cause = {"code": "captive_refresh", "captive_version": version, "captive": diff,
             "why": (f"Captive finance input for FY ended {candidate.get('as_of')} (now {before.get('as_of')}): {why}. "
                     f"{moves}")}
    db.execute("INSERT INTO steward_proposals (id, created_at, ticker, kind, status, causes_json, before_json) "
               "VALUES (?, ?, ?, ?, 'pending', ?, ?)",
               [pid, sw._iso(), t, PROPOSAL_KIND, json.dumps([cause], default=str), json.dumps(before, default=str)])
    return {"id": pid, "ticker": t, "version": version, "as_of": candidate.get("as_of")}


# ── the pass ───────────────────────────────────────────────────────────────

def run(*, today: Optional[date] = None, write: bool = True, entries: Optional[dict] = None,
        sources: Optional[Sources] = None, propose: bool = True) -> dict:
    """One captive refresh pass. write=False is the dry run: nothing is proposed or recorded.

    Returns {findings, checked, stale_checked, candidates, proposals, hygiene, errors}. Never raises."""
    from src.agents.analysis import segment_earnings_sotp as ses
    from src.monitoring import steward as sw
    today = today or _today()
    out: dict = {"findings": [], "checked": [], "stale_checked": [], "candidates": {}, "proposals": [],
                 "hygiene": [], "errors": []}
    if not enabled():
        out["disabled"] = True
        return out
    sources = sources or Sources()
    try:
        entries = live_entries() if entries is None else entries
    except Exception as exc:                               # noqa: BLE001
        out["errors"].append(f"entries: {exc}")
        return out
    for t, e in sorted(entries.items()):
        t = t.upper()
        out["checked"].append(t)
        try:
            # ── 1. stale against the segment note the engine reads ──
            if str(e.get("status") or "").lower() == "accepted":
                pe = None
                try:
                    pe = sources.segment_period_end(t)
                except Exception as exc:                   # noqa: BLE001
                    out["hygiene"].append(f"{t}: segment note period end not read ({type(exc).__name__}: {exc})")
                if pe:
                    out["stale_checked"].append(t)
                    why = ses.captive_stale(e.get("as_of"), pe)
                    if why:
                        out["findings"].append(sw.finding(
                            KIND_STALE, f"{t} {why}: the segment SOTP leaves the captive row unpriced until a newer "
                                        f"input is accepted", ticker=t, key="stale", severity=sw.SEV_WARN,
                            evidence={"as_of": e.get("as_of"), "segment_period_end": pe,
                                      "input_version": _version_of(e)}))
                elif pe is None:
                    out["hygiene"].append(f"{t}: no segment note period end (staleness not checked)")
            # ── 2. a newer fiscal year ──
            if write:
                pid = _pending_proposal(t)
                if pid:
                    out["candidates"][t] = {"status": "pending", "why": f"proposal {pid} awaits the owner"}
                    out["hygiene"].append(f"{t}: captive_input_update {pid} pending; not re-read")
                    continue
            try:
                res = read_candidate(t, e, today, sources)
            except RefreshError as err:
                out["candidates"][t] = {"status": "error", "stage": err.stage, "why": str(err)}
                out["findings"].append(sw.finding(
                    KIND_ERROR, f"{t} captive input refresh {err.stage} failed: {err}", ticker=t, key=err.stage,
                    severity=sw.SEV_WARN, evidence={"stage": err.stage, "error": str(err), **err.evidence}))
                continue
            if res["status"] != "candidate":
                out["candidates"][t] = res
                out["hygiene"].append(f"{t}: {res['why']}")
                continue
            from src.data import captive_input_store as store
            cand = res["candidate"]
            key = store.candidate_key(cand)
            prior = store.decided_candidate(t, key) if write else None
            if prior:
                out["candidates"][t] = {"status": "known", "why": f"candidate {key} already {prior['status']} "
                                                                  f"(v{prior['version']})"}
                out["hygiene"].append(f"{t}: captive candidate for {cand.get('as_of')} already {prior['status']} "
                                      f"(v{prior['version']}); not re-proposed")
                continue
            diff = entry_diff(t, e, cand)
            before = {"as_of": e.get("as_of"), "tangible_equity": e.get("tangible_equity"),
                      "net_debt": e.get("net_debt"), "currency": e.get("currency") or "JPY",
                      "input_version": _version_of(e)}
            out["candidates"][t] = {"status": "candidate", "why": res["why"], "candidate": cand, "diff": diff}
            if write and propose:
                out["proposals"].append(propose_candidate(t, cand, diff=diff, before=before, why=res["why"]))
            else:
                out["proposals"].append({"ticker": t, "dry_run": True, "as_of": cand.get("as_of"), "diff": diff})
        except Exception as exc:                           # noqa: BLE001
            out["errors"].append(f"{t}: {type(exc).__name__}: {exc}")
            out["findings"].append(sw.finding(KIND_ERROR, f"{t} captive input refresh error: {type(exc).__name__}",
                                              ticker=t, key="error", severity=sw.SEV_WARN,
                                              evidence={"error": str(exc)}))
    return out
