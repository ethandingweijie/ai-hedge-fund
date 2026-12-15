"""
src/research_ideas/sw46/data_fetch.py
======================================
FMP wrappers that retrieve everything the Tragic Algebra + ROIC + IV15
pipeline needs for one ticker. Uses src/tools/api.py for the standard
income/balance/cash-flow merge, then makes a small number of raw FMP
calls for fields that search_line_items() doesn't surface (RSU tax
withholding, short-term investments, lease liabilities, average price).
"""
from __future__ import annotations

import datetime as _dt
import os
import re
import time
from dataclasses import dataclass
from typing import Optional

import requests

from src.tools.api import (
    _fmp_get,
    _safe_float,
    _STABLE,
    get_market_cap,
    get_analyst_estimates,
    search_line_items,
)


# ------ Yearly cash-flow / balance-sheet rows we don't get cleanly from
# search_line_items(): re-fetch raw FMP statements once to grab the extra
# fields. Keep this minimal — one cash-flow call + one balance-sheet call
# per ticker.


@dataclass
class YearlyStatement:
    fiscal_year: int
    report_date: str
    # Income / cash-flow
    net_income: Optional[float] = None
    sbc_expense: Optional[float] = None
    common_stock_repurchased: Optional[float] = None
    common_stock_issued: Optional[float] = None
    # RSU tax-withholding lines (FMP exposes these inconsistently; we try
    # several alternate names and fall back to estimator if all blank).
    rsu_tax_withholding: Optional[float] = None
    rsu_tax_withholding_estimated: bool = False
    interest_income: Optional[float] = None
    capital_lease_payments: Optional[float] = None
    revenue: Optional[float] = None
    pretax_income: Optional[float] = None
    income_tax_expense: Optional[float] = None
    # Issuance-basis SBC cost inputs (Dec 2026 method, Omega = C + V).
    # employee_cash_proceeds = Ce: cash received from employee option
    #   exercises and ESPP purchases (as-reported cash-flow line; FMP
    #   commonStockIssuance as fallback, which can include non-employee issuance).
    # vest_value_filed = fair value at vesting of RSU/PSU/restricted awards
    #   vested in the year (gross of shares withheld for tax).
    # option_intrinsic_filed = intrinsic value of options exercised.
    # espp_intrinsic_filed = intrinsic value (discount) of ESPP purchases.
    employee_cash_proceeds: Optional[float] = None
    employee_cash_proceeds_source: str = "none"   # "filed" | "fmp_issuance" | "none"
    vest_value_filed: Optional[float] = None
    option_intrinsic_filed: Optional[float] = None
    espp_intrinsic_filed: Optional[float] = None
    # Balance sheet
    cash_and_equivalents: Optional[float] = None
    short_term_investments: Optional[float] = None
    long_term_investments: Optional[float] = None
    total_debt: Optional[float] = None
    long_term_operating_leases: Optional[float] = None
    shareholders_equity: Optional[float] = None
    diluted_shares: Optional[float] = None
    # Capital cycle (capex / D&A, asset growth)
    capex: Optional[float] = None            # capital expenditure (positive)
    dep_amort: Optional[float] = None        # depreciation & amortisation (cash-flow add-back)
    ppe_net: Optional[float] = None          # net PP&E
    # Financials capital profile (HK50 banks / insurers, 2026-12-05)
    dividends_paid: Optional[float] = None   # common dividends paid (positive)
    goodwill_intangibles: Optional[float] = None
    # Derived
    avg_share_price: Optional[float] = None


@dataclass
class TickerBundle:
    ticker: str
    years: list[YearlyStatement]
    market_cap: Optional[float] = None
    current_price: Optional[float] = None
    shares_outstanding: Optional[float] = None
    forward_revenue_growth: Optional[float] = None
    forward_net_income: Optional[float] = None   # consensus Y+1 net income
    reported_currency: str = "USD"
    # Listing currency of current_price (and of the per-share IV15).
    quote_currency: str = "USD"
    fmp_symbol: Optional[str] = None
    # FX applied to every money field when the filings are in another
    # currency than the listing (JD/BABA CNY->USD, BIRK EUR->USD). 1.0 = none.
    fx_rate_applied: float = 1.0
    fx_source: str = "identity"
    # Average price for the two fiscal years BEFORE the window (drift proxy).
    pre_window_avg_prices: Optional[dict] = None
    # SEC companyfacts balance-sheet items for the ROIC capital base (latest
    # annual, money in the listing currency after FX). Keys: lt_marketable_securities,
    # restricted_cash, purchase_obligations, customer_float, crypto_assets,
    # loans_held_for_settlement. Values None when not filed.
    capital_items: Optional[dict] = None
    capital_items_concepts: Optional[dict] = None
    # Currency the FMP consensus is quoted in, detected per name (2026-12-05):
    # "reporting" | "listing" | "ambiguous" (treated as reporting) | "n/a".
    estimates_currency: str = "n/a"
    estimates_ratio: Optional[float] = None    # last-FY consensus revenue / reported revenue
    # Consensus FY+1..FY+3 in the listing currency, [(period_end, revenue, net_income)] (2026-12-15): read by the
    # forward-basis constants (forward_growth_years, forward_trough_ratio). Empty when FMP has none.
    forward_path: Optional[list] = None


# ─── FMP fetchers ──────────────────────────────────────────────────────────


def _fetch_annual_income_statement(ticker: str, limit: int) -> list[dict]:
    data = _fmp_get(
        f"{_STABLE}/income-statement",
        {"symbol": ticker, "period": "annual", "limit": limit},
        api_key=None,
        uncap=True,
    )
    return data if isinstance(data, list) else []


def _fetch_annual_balance_sheet(ticker: str, limit: int) -> list[dict]:
    data = _fmp_get(
        f"{_STABLE}/balance-sheet-statement",
        {"symbol": ticker, "period": "annual", "limit": limit},
        api_key=None,
        uncap=True,
    )
    return data if isinstance(data, list) else []


def _fetch_annual_cash_flow(ticker: str, limit: int) -> list[dict]:
    data = _fmp_get(
        f"{_STABLE}/cash-flow-statement",
        {"symbol": ticker, "period": "annual", "limit": limit},
        api_key=None,
        uncap=True,
    )
    return data if isinstance(data, list) else []


# ─── As-reported 10-K extractor (the real C source) ───────────────────────
#
# `/stable/financial-reports-json` returns the issuer's 10-K as nested
# sections, each preserving the original GAAP line names. This is the only
# FMP endpoint that exposes "Payments for taxes related to net share
# settlement of equity awards" — i.e. C in the Tragic Algebra formula.
#
# Each annual report typically contains THREE fiscal years of cash-flow data
# (current + 2 prior), so one call covers a 3-year window. For a 7-year
# history we fetch the latest report + one report from 3 years earlier and
# merge by fiscal year.


# Match the C line under any of its common GAAP wordings. Patterns are
# checked top-to-bottom; first match wins.
#
# Observed wordings across tickers tested:
#   AAPL : "Payments for taxes related to net share settlement of equity awards"
#   NOW  : "Taxes paid related to net share settlement of equity awards"
#   FRSH : "Payment of withholding taxes on net share settlement of equity awards"
#   GOOG : "Tax withholding payments related to net share settlement of stock awards"
#   META : "Net taxes paid related to net share settlement of equity awards"
#   MSFT : (not broken out — lumped into "Common stock repurchased")
#   CRM  : (not broken out — lumped into "Common stock repurchased")
#
# The catch-all anchor is "net share settlement" + a tax/withhold word within
# 40 chars on either side. That's tight enough to avoid false positives
# (lease lines, equity-awards narratives) but flexible on word order.
_C_LINE_PATTERNS: list[re.Pattern] = [
    re.compile(
        r"(?:tax|withhold)\w*[\s\w]{0,40}net\s+share\s+settlement"
        r"|net\s+share\s+settlement[\s\w]{0,40}(?:tax|withhold)",
        re.IGNORECASE,
    ),
    re.compile(r"tax\s+withholding\s+(?:on|related\s+to|for)\s+(?:RSU|restricted\s+stock|equity\s+awards?|share[-\s]based|stock[-\s]based)", re.IGNORECASE),
    re.compile(r"payments?\s+of\s+withholding\s+tax", re.IGNORECASE),
]

# Match operating-lease and finance/capital-lease principal-payment lines
# in the 10-K "Supplemental Cash Flow Information Related to Leases" section.
# Sum any positive matches per year — that gives total annual lease cash outflow.
_LEASE_OPERATING_PATTERNS: list[re.Pattern] = [
    re.compile(r"operating\s+cash\s+flows?\s+from\s+operating\s+leases?", re.IGNORECASE),
    re.compile(r"cash\s+paid.*operating\s+leases?", re.IGNORECASE),
]

_LEASE_FINANCING_PATTERNS: list[re.Pattern] = [
    # Note: "Financing cash flows from finance leases" is the principal portion;
    # "Operating cash flows from finance leases" is the interest portion — both
    # are real cash outflows; we sum them.
    re.compile(r"financing\s+cash\s+flows?\s+from\s+finance\s+leases?", re.IGNORECASE),
    re.compile(r"operating\s+cash\s+flows?\s+from\s+finance\s+leases?", re.IGNORECASE),
    re.compile(r"principal\s+payments?\s+(?:on|of|under)\s+(?:finance|capital)\s+leases?", re.IGNORECASE),
    re.compile(r"repayments?\s+of\s+(?:finance|capital)\s+lease", re.IGNORECASE),
]


def _fetch_financial_report(ticker: str, year: int, period: str = "FY") -> Optional[dict]:
    """One as-reported 10-K (or 10-Q if period is Q1..Q4) from FMP."""
    data = _fmp_get(
        f"{_STABLE}/financial-reports-json",
        {"symbol": ticker, "year": year, "period": period},
        api_key=None,
        uncap=True,
    )
    if isinstance(data, list) and data:
        return data[0]
    if isinstance(data, dict):
        return data
    return None


def _parse_fiscal_year(label: str) -> Optional[int]:
    """Extract the four-digit year from labels like 'Sep. 24, 2022' or '2024-06-30'."""
    if not label:
        return None
    m = re.search(r"\b(20\d{2}|19\d{2})\b", str(label))
    return int(m.group(1)) if m else None


def _parse_units(header: str) -> float:
    """Return the USD multiplier from the section header (e.g. '$ in Millions' -> 1e6)."""
    if not header:
        return 1.0
    h = str(header).lower()
    if "in billions" in h:
        return 1e9
    if "in millions" in h:
        return 1e6
    if "in thousands" in h:
        return 1e3
    return 1.0


def _extract_c_per_year(report: dict) -> dict[int, float]:
    """
    Walk every section of a financial-reports-json response, find any row whose
    key matches a C-line pattern, parse the 'items' array to map columns to
    fiscal years, and return {fiscal_year: dollars_in_USD}.

    Returns {} if no C line is found (issuer doesn't break it out).
    """
    out: dict[int, float] = {}
    if not isinstance(report, dict):
        return out

    for section_name, rows in report.items():
        if not isinstance(rows, list) or not rows:
            continue

        # Section header is the FIRST row's first key; carries the unit annotation.
        section_header_key = None
        if isinstance(rows[0], dict):
            for k in rows[0].keys():
                section_header_key = k
                break
        units_mult = _parse_units(section_header_key or "")

        # Find the 'items' row to learn what fiscal years each column represents.
        items_labels: list[str] = []
        for row in rows:
            if isinstance(row, dict) and "items" in row:
                items_labels = row["items"]
                break
        if not items_labels:
            continue
        year_by_index = {i: _parse_fiscal_year(lbl) for i, lbl in enumerate(items_labels)}

        # Scan every other row's key for a C-line match.
        for row in rows:
            if not isinstance(row, dict):
                continue
            for key, vals in row.items():
                if key == "items":
                    continue
                if not isinstance(vals, list):
                    continue
                if not any(p.search(str(key)) for p in _C_LINE_PATTERNS):
                    continue
                # Match! Pull values column-by-column.
                for i, v in enumerate(vals):
                    fy = year_by_index.get(i)
                    if fy is None:
                        continue
                    try:
                        f = float(v) if v not in (None, "", " ") else None
                    except (TypeError, ValueError):
                        continue
                    if f is None:
                        continue
                    val = abs(f) * units_mult  # cash outflow often reported as negative
                    # Don't overwrite if already populated from a higher-priority section.
                    out.setdefault(fy, val)
    return out


def _extract_lease_payments_per_year(report: dict) -> dict[int, float]:
    """
    Walk every section of the 10-K JSON and sum any rows matching operating-
    lease or finance-lease principal-payment patterns. The MSFT-style
    "Supplemental Cash Flow Information Related to Leases" section is the
    canonical home; other issuers put lease cash flows directly on the
    main statement.

    Returns {fiscal_year: total_annual_lease_cash_outflow_USD}.
    """
    out: dict[int, float] = {}
    if not isinstance(report, dict):
        return out

    for section_name, rows in report.items():
        if not isinstance(rows, list) or not rows:
            continue

        section_header_key = None
        if isinstance(rows[0], dict):
            for k in rows[0].keys():
                section_header_key = k
                break
        units_mult = _parse_units(section_header_key or "")

        items_labels: list[str] = []
        for row in rows:
            if isinstance(row, dict) and "items" in row:
                items_labels = row["items"]
                break
        if not items_labels:
            continue
        year_by_index = {i: _parse_fiscal_year(lbl) for i, lbl in enumerate(items_labels)}

        # Track which patterns already fired for each year IN THIS SECTION to
        # avoid double-counting (e.g. several "operating cash flows from
        # finance leases" wording variants might match the same row).
        seen_pattern_year: set = set()

        for row in rows:
            if not isinstance(row, dict):
                continue
            for key, vals in row.items():
                if key == "items":
                    continue
                if not isinstance(vals, list):
                    continue
                matched = None
                for p in _LEASE_OPERATING_PATTERNS:
                    if p.search(str(key)):
                        matched = ("op", p.pattern)
                        break
                if matched is None:
                    for p in _LEASE_FINANCING_PATTERNS:
                        if p.search(str(key)):
                            matched = ("fin", p.pattern)
                            break
                if matched is None:
                    continue
                for i, v in enumerate(vals):
                    fy = year_by_index.get(i)
                    if fy is None:
                        continue
                    sig = (section_name, matched[0], matched[1], fy)
                    if sig in seen_pattern_year:
                        continue
                    seen_pattern_year.add(sig)
                    try:
                        f = float(v) if v not in (None, "", " ") else None
                    except (TypeError, ValueError):
                        continue
                    if f is None:
                        continue
                    out[fy] = out.get(fy, 0.0) + abs(f) * units_mult
    return out


# ─── Issuance-basis SBC rows (Dec 2026 method) ────────────────────────────
#
# Omega = C + V with C = Cw - Ce and V = I x P. Under net share settlement the
# shares withheld for tax are paid in cash (Cw), so Cw + I_rsu x P equals the
# fair value at vesting of the awards that vested. For options, I_opt x P - Ce
# is the intrinsic value at exercise; for ESPP it is the purchase discount.
# Hence Omega = vest-date fair value of RSU/PSU awards vested
#             + intrinsic value of options exercised
#             + ESPP discount,
# which is what the 10-K equity-award notes disclose. The rows below read those
# disclosures; V is then backed out as Omega - C.

_VEST_VALUE_PAT = re.compile(
    r"fair\s+value\s+of\s+.{0,90}?\b(vested|released|delivered)\b"
    # ServiceNow-style RSU narrative: the label is exactly this (balances read
    # "vested and expected to vest" / "vested and exercisable" and are excluded).
    r"|^\s*aggregate\s+intrinsic\s+value,?\s+vested\s*$", re.IGNORECASE)
_VEST_VALUE_EXCLUDE = re.compile(
    r"grant[-\s]?date|expected|unvested|non-?vested|outstanding|per\s+share|weighted|"
    r"exercisable|options?\b|unrecognized|remaining", re.IGNORECASE)
_OPTION_INTRINSIC_PAT = re.compile(
    r"intrinsic\s+value\s+of\s+.{0,40}?(options?|awards?)\s+exercised", re.IGNORECASE)
_ESPP_INTRINSIC_PAT = re.compile(
    r"intrinsic\s+value\s+of\s+(shares|stock)\s+purchased|intrinsic\s+value.{0,30}(espp|purchase\s+plan)",
    re.IGNORECASE)
_EMPLOYEE_PROCEEDS_PAT = re.compile(
    r"proceeds\s+(from|of)\s+.{0,70}?(employee\s+stock|employee\s+share|stock\s+plans?|equity\s+(award|plan|incentive)s?|"
    r"share[-\s]based|stock[-\s]based|exercises?\s+of\s+(stock\s+|share\s+)?options?|options?\s+exercised|"
    r"purchase\s+plans?|incentive\s+plans?|re-?issuance\s+of\s+treasury\s+stock)",
    re.IGNORECASE)
_CURRENCY_CODES = re.compile(r"\b(USD|CNY|EUR|AUD|HKD|JPY|GBP|CHF|ILS|BRL)\b")


def _money_units(header: str) -> Optional[float]:
    """USD-style money multiplier from a section header, or None when the
    header names more than one currency (20-F dual-currency tables)."""
    h = str(header or "")
    if len(set(re.findall(r"[¥€£]", h))) > 0 and "$" in h:
        return None
    m = re.search(r"[$€£¥]\s*in\s*(billions|millions|thousands)", h, re.IGNORECASE)
    if m:
        return {"billions": 1e9, "millions": 1e6, "thousands": 1e3}[m.group(1).lower()]
    return _parse_units(h)


def _extract_issuance_rows(report: dict) -> dict[int, dict[str, float]]:
    """{fiscal_year: {"vest_value", "option_intrinsic", "espp_intrinsic",
    "employee_proceeds"}} read from one as-reported 10-K.

    Identical rows repeated across "(Tables)"/"(Details)" sections are counted
    once (dedupe on label + value vector); distinct award classes with the
    same label (ADBE's RSU and performance-share schedules) are summed. Only
    numeric cells count, and sections whose column labels name several
    currencies are skipped (no FX guessing inside a 20-F table)."""
    out: dict[int, dict[str, float]] = {}
    if not isinstance(report, dict):
        return out
    seen: set = set()
    for section_name, rows in report.items():
        if not isinstance(rows, list) or not rows or not isinstance(rows[0], dict):
            continue
        header = next(iter(rows[0].keys()), "")
        units = _money_units(header)
        if units is None:
            continue
        items_labels: list = []
        for row in rows:
            if isinstance(row, dict) and "items" in row:
                items_labels = row["items"] or []
                break
        if not items_labels:
            continue
        if len(set(_CURRENCY_CODES.findall(" ".join(str(x) for x in items_labels if x)))) > 1:
            continue
        year_by_index = {i: _parse_fiscal_year(lbl) for i, lbl in enumerate(items_labels)}
        is_cash_flow = "cash flow" in str(section_name).lower()
        for row in rows:
            if not isinstance(row, dict):
                continue
            for key, vals in row.items():
                if key == "items" or not isinstance(vals, list):
                    continue
                k = str(key)
                kind = None
                if _OPTION_INTRINSIC_PAT.search(k):
                    kind = "option_intrinsic"
                elif _ESPP_INTRINSIC_PAT.search(k):
                    kind = "espp_intrinsic"
                elif _VEST_VALUE_PAT.search(k) and not _VEST_VALUE_EXCLUDE.search(k):
                    kind = "vest_value"
                elif is_cash_flow and _EMPLOYEE_PROCEEDS_PAT.search(k):
                    kind = "employee_proceeds"
                if kind is None:
                    continue
                sig = (kind, k.strip().lower(), tuple(str(v) for v in vals))
                if sig in seen:
                    continue
                seen.add(sig)
                for i, v in enumerate(vals):
                    fy = year_by_index.get(i)
                    if fy is None or isinstance(v, bool) or not isinstance(v, (int, float)):
                        continue
                    slot = out.setdefault(fy, {})
                    slot[kind] = slot.get(kind, 0.0) + abs(float(v)) * units
    return out


def fetch_lease_payments_history(ticker: str, fiscal_years: list[int]) -> dict[int, float]:
    """
    Mirror of fetch_c_history but for lease cash outflows. Walks back the
    same way; each annual report covers ~3 years of supplemental disclosures.
    """
    if not fiscal_years:
        return {}

    target_years = sorted(set(fiscal_years), reverse=True)
    out: dict[int, float] = {}

    while target_years:
        request_year = target_years[0]
        report = _fetch_financial_report(ticker, request_year, period="FY")
        time.sleep(0.20)
        if report:
            found = _extract_lease_payments_per_year(report)
            for fy, v in found.items():
                out.setdefault(fy, v)
        target_years = [y for y in target_years if y not in out and y > request_year - 3]
        if not report or (request_year in target_years):
            target_years = [y for y in target_years if y < request_year - 2]
        if len(out) == 0 and target_years and target_years[0] == request_year:
            break

    return out


def fetch_10k_supplements_history(
    ticker: str, fiscal_years: list[int]
) -> dict[int, dict]:
    """
    One pass over /stable/financial-reports-json that extracts BOTH:
      - C (RSU tax-withholding cash outflow)
      - Lease cash payments (operating + finance/capital combined)
    from each year's 10-K. Each annual report typically contains ~3 fiscal
    years of supplemental data, so a 7-year window needs at most 3 API calls.

    Strategy: for each fiscal year still needing data, pick the next request
    year (highest remaining) that is NOT within ±2 years of a year we've
    already requested. After fetching, remove satisfied years from the
    needed list. Stop when no candidates remain.

    Returns {fiscal_year: {"c": float | None, "lease_pmts": float | None}}.
    Years where the issuer doesn't break a line out simply lack that key.
    """
    if not fiscal_years:
        return {}

    needed = sorted(set(fiscal_years), reverse=True)
    tried_with_data: list[int] = []   # requests that produced at least one match
    tried_all: list[int] = []         # every request attempt (avoid infinite loop)
    out: dict[int, dict] = {}

    while needed:
        # Eligible candidate years: not within ±2 of a SUCCESSFUL prior request
        # (which would already have covered them), and not previously tried.
        candidates = [
            y for y in needed
            if not any(abs(y - t) <= 2 for t in tried_with_data)
            and y not in tried_all
        ]
        if not candidates:
            break
        request_year = max(candidates)
        tried_all.append(request_year)

        report = _fetch_financial_report(ticker, request_year, period="FY")
        time.sleep(0.20)
        if report:
            c_found = _extract_c_per_year(report)
            lease_found = _extract_lease_payments_per_year(report)
            iss_found = _extract_issuance_rows(report)
            added_any = False
            for fy in set(list(c_found.keys()) + list(lease_found.keys())):
                slot = out.setdefault(fy, {})
                if fy in c_found:
                    slot.setdefault("c", c_found[fy])
                    added_any = True
                if fy in lease_found:
                    slot.setdefault("lease_pmts", lease_found[fy])
                    added_any = True
            # Issuance rows: the newest report that discloses a year wins
            # (later 10-Ks restate prior years under the current presentation).
            for fy, kinds in iss_found.items():
                slot = out.setdefault(fy, {})
                for kind, val in kinds.items():
                    slot.setdefault(kind, val)
                added_any = True
            if added_any:
                tried_with_data.append(request_year)

        needed = [y for y in needed if y not in out]

    return out


def fetch_c_history(ticker: str, fiscal_years: list[int]) -> dict[int, float]:
    """Back-compat wrapper. Use fetch_10k_supplements_history() instead."""
    sup = fetch_10k_supplements_history(ticker, fiscal_years)
    return {fy: v["c"] for fy, v in sup.items() if "c" in v}


# ─── End as-reported extractor ────────────────────────────────────────────


def _fetch_quote(ticker: str) -> Optional[dict]:
    data = _fmp_get(
        f"{_STABLE}/quote",
        {"symbol": ticker},
        api_key=None,
        uncap=True,
    )
    if isinstance(data, list) and data:
        return data[0]
    return None


def _fetch_year_avg_price(ticker: str, year: int) -> Optional[float]:
    """Avg of daily close over the fiscal year. One quote-history call per year."""
    start = f"{year}-01-01"
    end = f"{year}-12-31"
    data = _fmp_get(
        f"{_STABLE}/historical-price-eod/light",
        {"symbol": ticker, "from": start, "to": end},
        api_key=None,
        uncap=True,
    )
    if not isinstance(data, list) or not data:
        return None
    prices = [_safe_float(r.get("price")) for r in data if r.get("price") is not None]
    prices = [p for p in prices if p is not None]
    if not prices:
        return None
    return sum(prices) / len(prices)


# ─── Field extractors with multiple alternate FMP names ────────────────────


def _pick(row: dict, *keys, default=None):
    for k in keys:
        v = row.get(k)
        if v is not None and v != "":
            return v
    return default


def _extract_rsu_tax_withholding(cf_row: dict) -> Optional[float]:
    """
    FMP /stable/cash-flow-statement does NOT expose RSU tax withholding as a
    discrete line — it's bundled into `otherFinancingActivities`. Returning
    None here forces tragic_algebra._estimate_C() to take the SBC * 0.37
    fallback path (the article notes ~37% IRS withholding on RSU vesting).
    Field kept as a hook in case FMP exposes it for paid-tier accounts;
    if you find a working field name, add it to the _pick() list below.
    """
    raw = _pick(
        cf_row,
        # No working name in FMP /stable/ as of 2026. Listed for future hope:
        "taxesPaidForNetShareSettlementOfEquityAwards",
        "paymentsRelatedToTaxWithholdingForShareBasedCompensation",
        "employeeTaxesPaidRelatedToNetShareSettlement",
    )
    val = _safe_float(raw)
    if val is None:
        return None
    return abs(val)


def _extract_capital_lease_payments(cf_row: dict) -> Optional[float]:
    """
    FMP /stable/cash-flow-statement does NOT break out lease payments as a
    discrete line either. They're inside `otherFinancingActivities`. We
    return None and roic.py treats that as 0 in the OE adjustment. To get a
    real number, parse it from the 10-K MD&A and add a per-ticker override
    JSON (analogous to sw46_purchase_obligations.json).
    """
    raw = _pick(
        cf_row,
        "paymentsOfCapitalLeaseObligations",  # not in /stable/ — kept for FMP plan upgrades
        "repaymentsOfCapitalLeaseObligations",
        "principalPaymentsUnderCapitalLeases",
    )
    val = _safe_float(raw)
    if val is None:
        return None
    return abs(val)


def _extract_interest_income(income_row: dict) -> Optional[float]:
    """FMP /stable/income-statement exposes `interestIncome` for most issuers."""
    raw = _pick(
        income_row,
        "interestIncome",
        "netInterestIncome",
        "nonOperatingIncomeExcludingInterest",  # rare last-resort
    )
    val = _safe_float(raw)
    if val is None or val < 0:
        return None
    return val


def _extract_lt_operating_leases(bal_row: dict) -> Optional[float]:
    """
    For the ROIC denominator we want LONG-TERM (non-current) lease
    obligations only — the current portion stays in working capital, which
    is part of the productive capital base.

    FMP /stable/balance-sheet-statement actually exposes the split:
      capitalLeaseObligationsCurrent     <- skip (in WC)
      capitalLeaseObligationsNonCurrent  <- THIS is what we want
      capitalLeaseObligations            <- TOTAL (sum of the two)

    Verified on MSFT 2024-06-30:
      capitalLeaseObligations          = 69.0B
      capitalLeaseObligationsNonCurrent = ~67B  (most of the total)
      capitalLeaseObligationsCurrent    = ~2B

    Note: post-ASC-842, this lump now includes operating leases too, not
    just finance/capital leases — the field name is legacy. We use it as
    a proxy for "all LT lease obligations" which is the right ROIC input.
    """
    raw = _pick(
        bal_row,
        "capitalLeaseObligationsNonCurrent",  # PRIMARY — what we want
        "capitalLeaseObligations",            # fallback if split not provided
        "operatingLeaseLiabilitiesNonCurrent",
        "longTermOperatingLeaseLiabilities",
    )
    return _safe_float(raw)


# ─── SEC companyfacts: ROIC capital-base items ─────────────────────────────
#
# Fully adjusted ROIC subtracts only freely deployable cash and ADDS productive
# capital that the balance sheet carries outside debt + equity. These items are
# read from SEC companyfacts (US-GAAP filers, incl. 20-F filers that tag in
# us-gaap). A missing tag means "not filed / not separately tagged" -> 0 with
# the concept recorded as None so the UI can say so.

_SEC_CAPITAL_CONCEPTS: dict[str, tuple[tuple[str, ...], ...]] = {
    # each entry: alternative groups; within a group the values are SUMMED
    # (current + noncurrent), the first group that yields anything wins.
    "lt_marketable_securities": (
        ("MarketableSecuritiesNoncurrent",),
        ("AvailableForSaleSecuritiesDebtSecuritiesNoncurrent",),
    ),
    "restricted_cash": (
        ("RestrictedCashAndCashEquivalents",),
        ("RestrictedCash",),
        ("RestrictedCashAndCashEquivalentsAtCarryingValue", "RestrictedCashAndCashEquivalentsNoncurrent"),
        ("RestrictedCashCurrent", "RestrictedCashNoncurrent"),
    ),
    "purchase_obligations": (
        ("UnrecordedUnconditionalPurchaseObligationBalanceSheetAmount",),
        ("PurchaseObligation",),
    ),
    "customer_float": (
        ("FundsHeldForClients",),
    ),
    "crypto_assets": (
        ("CryptoAssetFairValue",),
        ("CryptoAssetFairValueCurrent", "CryptoAssetFairValueNoncurrent"),
    ),
    "loans_held_for_settlement": (
        ("LoansReceivableHeldForSaleNetReportedAmount",),
    ),
    # Leases (forensic capital layer): finance leases stay in capital and are
    # debt-like; only the LT OPERATING lease liability is subtracted.
    "finance_lease_liabilities": (
        ("FinanceLeaseLiability",),
        ("FinanceLeaseLiabilityCurrent", "FinanceLeaseLiabilityNoncurrent"),
    ),
    "operating_lease_noncurrent": (
        ("OperatingLeaseLiabilityNoncurrent",),
    ),
}


def fetch_sec_capital_items(symbol: str, reported_currency: str,
                            latest_fy_end: Optional[str] = None,
                            fetch_json=None) -> tuple[dict, dict]:
    """({item: value|None}, {item: concept|None}) from SEC companyfacts.

    Values are in the reporting currency (FX is applied by the caller). Soft:
    any failure -> all None. Instants older than ~18 months before the latest
    fiscal year end are ignored (a tag the filer stopped using)."""
    values: dict = {k: None for k in _SEC_CAPITAL_CONCEPTS}
    concepts: dict = {k: None for k in _SEC_CAPITAL_CONCEPTS}
    try:
        from src.filings.sec_facts import (
            COMPANYFACTS_URL, _annual_values, _default_fetch_json, resolve_cik,
        )
    except Exception:
        return values, concepts
    cik = resolve_cik(symbol) if "." not in symbol else None
    if not cik:
        return values, concepts
    doc = (fetch_json or _default_fetch_json)(COMPANYFACTS_URL.format(cik=cik))
    if not doc:
        return values, concepts
    gaap = (doc.get("facts") or {}).get("us-gaap") or {}
    cutoff = None
    if latest_fy_end:
        try:
            d = _dt.date.fromisoformat(latest_fy_end[:10])
            cutoff = (d - _dt.timedelta(days=548)).isoformat()
        except ValueError:
            cutoff = None

    def _latest_instant(concept: str) -> Optional[tuple[float, str]]:
        c = gaap.get(concept)
        if not c:
            return None
        _unit, rows = _annual_values(c.get("units") or {}, reported_currency)
        if _unit != reported_currency:
            return None
        rows = [r for r in rows if not r.get("start")]
        if not rows:
            return None
        end = str(rows[0].get("end"))[:10]
        if cutoff and end < cutoff:
            return None
        return float(rows[0]["val"]), end

    for item, groups in _SEC_CAPITAL_CONCEPTS.items():
        for group in groups:
            parts = [(_c, _latest_instant(_c)) for _c in group]
            got = [(c, p) for c, p in parts if p is not None]
            if not got:
                continue
            # parts of one group must share the same balance-sheet date
            newest = max(p[1] for _c, p in got)
            same = [(c, p) for c, p in got if p[1] == newest]
            values[item] = sum(p[0] for _c, p in same)
            concepts[item] = "+".join(c for c, _p in same)
            break
    return values, concepts


# Money fields on YearlyStatement that FX conversion touches.
_YEAR_MONEY_FIELDS = (
    "net_income", "sbc_expense", "common_stock_repurchased", "common_stock_issued",
    "rsu_tax_withholding", "interest_income", "capital_lease_payments", "revenue",
    "pretax_income", "income_tax_expense", "employee_cash_proceeds", "vest_value_filed",
    "option_intrinsic_filed", "espp_intrinsic_filed", "cash_and_equivalents",
    "short_term_investments", "long_term_investments", "total_debt",
    "long_term_operating_leases", "shareholders_equity", "capex", "dep_amort", "ppe_net",
    "dividends_paid", "goodwill_intangibles",
)


def _abs_or_none(v: Optional[float]) -> Optional[float]:
    return abs(v) if v is not None else None


def _apply_fx(years: list[YearlyStatement], rate: float) -> None:
    for y in years:
        for f in _YEAR_MONEY_FIELDS:
            v = getattr(y, f, None)
            if v is not None:
                setattr(y, f, v * rate)


def _avg_prices_by_year(symbol: str, years: list[int]) -> dict[int, Optional[float]]:
    out: dict[int, Optional[float]] = {}
    for yr in years:
        out[yr] = _fetch_year_avg_price(symbol, yr)
        time.sleep(0.15)
    return out


# ─── Public bundler ────────────────────────────────────────────────────────




def fetch_ticker_bundle(
    ticker: str,
    history_years: int = 10,
    fmp_symbol: Optional[str] = None,
    quote_currency: Optional[str] = None,
) -> Optional[TickerBundle]:
    """
    Fetch everything one SW50 ticker needs. history_years in [4, 11] per the
    published method (pooled dE over 4-11 years). Returns None on hard failure
    (e.g., FMP 404).

    ticker is the display ticker; fmp_symbol is the data symbol when they
    differ (TPW -> TPW.AX, LVMH -> MC.PA). quote_currency is the listing
    currency of the price; when the filings are in another currency (JD/BABA
    file in CNY, BIRK in EUR, all quoted in USD) every money field is converted
    at the current FX rate. If no rate is available the bundle is NOT built
    (raises ValueError) rather than mixing currencies.
    """
    symbol = fmp_symbol or ticker
    limit = max(4, min(history_years, 11))

    income = _fetch_annual_income_statement(symbol, limit)
    time.sleep(0.25)
    balance = _fetch_annual_balance_sheet(symbol, limit)
    time.sleep(0.25)
    cashflow = _fetch_annual_cash_flow(symbol, limit)
    time.sleep(0.25)
    quote = _fetch_quote(symbol)

    if not income:
        return None

    bal_by_date = {r["date"]: r for r in balance if "date" in r}
    cf_by_date = {r["date"]: r for r in cashflow if "date" in r}
    reported_currency = income[0].get("reportedCurrency", "USD") if income else "USD"
    quote_ccy = (quote_currency or reported_currency or "USD").upper()

    years: list[YearlyStatement] = []
    for row in income:
        date_str = row.get("date", "")
        if not date_str:
            continue
        try:
            fy = int(date_str[:4])
        except ValueError:
            continue

        bal_row = bal_by_date.get(date_str, {})
        cf_row = cf_by_date.get(date_str, {})

        rsu = _extract_rsu_tax_withholding(cf_row)
        fmp_issuance = _safe_float(cf_row.get("commonStockIssuance") or cf_row.get("commonStockIssued"))

        ys = YearlyStatement(
            fiscal_year=fy,
            report_date=date_str,
            net_income=_safe_float(row.get("netIncome")),
            sbc_expense=_safe_float(cf_row.get("stockBasedCompensation")),
            common_stock_repurchased=_safe_float(cf_row.get("commonStockRepurchased")),
            common_stock_issued=fmp_issuance,
            rsu_tax_withholding=rsu,
            rsu_tax_withholding_estimated=(rsu is None),
            interest_income=_extract_interest_income(row),
            capital_lease_payments=_extract_capital_lease_payments(cf_row),
            revenue=_safe_float(row.get("revenue")),
            pretax_income=_safe_float(row.get("incomeBeforeTax")),
            income_tax_expense=_safe_float(row.get("incomeTaxExpense")),
            employee_cash_proceeds=abs(fmp_issuance) if fmp_issuance is not None else None,
            employee_cash_proceeds_source="fmp_issuance" if fmp_issuance is not None else "none",
            cash_and_equivalents=_safe_float(bal_row.get("cashAndCashEquivalents")),
            short_term_investments=_safe_float(bal_row.get("shortTermInvestments")),
            long_term_investments=_safe_float(bal_row.get("longTermInvestments")),
            total_debt=_safe_float(bal_row.get("totalDebt")),
            long_term_operating_leases=_extract_lt_operating_leases(bal_row),
            shareholders_equity=_safe_float(bal_row.get("totalStockholdersEquity")),
            diluted_shares=_safe_float(row.get("weightedAverageShsOutDil")),
            capex=_abs_or_none(_safe_float(cf_row.get("capitalExpenditure"))),
            dep_amort=_safe_float(cf_row.get("depreciationAndAmortization")),
            ppe_net=_safe_float(bal_row.get("propertyPlantEquipmentNet")),
            dividends_paid=_abs_or_none(_safe_float(
                cf_row.get("commonDividendsPaid") if cf_row.get("commonDividendsPaid") is not None
                else cf_row.get("netDividendsPaid") if cf_row.get("netDividendsPaid") is not None
                else cf_row.get("dividendsPaid"))),
            goodwill_intangibles=_safe_float(bal_row.get("goodwillAndIntangibleAssets")),
        )
        years.append(ys)

    # Sort old -> new for stable downstream loops
    years.sort(key=lambda x: x.fiscal_year)

    # ── As-reported 10-K(s): C, lease payments and the issuance-basis rows ──
    # `/stable/financial-reports-json` exposes the original GAAP lines that
    # /stable/cash-flow-statement flattens away. One annual report covers
    # ~3 fiscal years (current + 2 prior). Extracted per year:
    #   - Cw (tax withheld on net share settlement) from the financing CF
    #   - lease cash payments (operating + finance)
    #   - vest-date fair value of awards vested, intrinsic value of options
    #     exercised, ESPP intrinsic value (equity-award notes)
    #   - Ce (proceeds from employee option exercises / ESPP) from the CF
    # Foreign-listed symbols (TPW.AX, MC.PA) have no 10-K: skipped.
    sup: dict = {}
    if "." not in symbol:
        try:
            sup = fetch_10k_supplements_history(symbol, [y.fiscal_year for y in years])
        except Exception:
            sup = {}
    for ys in years:
        slot = sup.get(ys.fiscal_year, {})
        real_c = slot.get("c")
        if real_c is not None:
            ys.rsu_tax_withholding = real_c
            ys.rsu_tax_withholding_estimated = False
        real_lease_pmts = slot.get("lease_pmts")
        if real_lease_pmts is not None:
            ys.capital_lease_payments = real_lease_pmts
        if slot.get("vest_value") is not None:
            ys.vest_value_filed = slot["vest_value"]
        if slot.get("option_intrinsic") is not None:
            ys.option_intrinsic_filed = slot["option_intrinsic"]
        if slot.get("espp_intrinsic") is not None:
            ys.espp_intrinsic_filed = slot["espp_intrinsic"]
        if slot.get("employee_proceeds") is not None:
            ys.employee_cash_proceeds = slot["employee_proceeds"]
            ys.employee_cash_proceeds_source = "filed"

    # Average price per fiscal year, plus the two years before the window
    # (the grant-to-vest drift proxy compares year t with year t-2).
    pre_window: dict = {}
    if years:
        fys = [y.fiscal_year for y in years]
        prices = _avg_prices_by_year(symbol, list(range(min(fys) - 2, max(fys) + 1)))
        for ys in years:
            ys.avg_share_price = prices.get(ys.fiscal_year)
        pre_window = {k: v for k, v in prices.items() if k < min(fys)}

    # Forward revenue growth + forward NI from analyst consensus (used by IV15).
    # NOTE: FMP's /stable/analyst-estimates returns fiscal years FURTHEST-first
    # and truncates to the API `limit`; fetch a generous window so the
    # ascending-sorted estimates[0] is the genuine NEXT fiscal year (Y+1).
    # "Next" is relative to the LAST REPORTED fiscal year, not today: a year
    # that has closed but is not yet reported (ADBE FY ends late Nov, reports
    # mid-Dec) is still Y+1 — anchoring on today skipped it and turned fwd
    # growth into a two-year number.
    # Estimate currency (2026-12-05 fix): FMP quotes some foreign-listed names'
    # consensus in the REPORTING currency (JD, CATL, Tencent: CNY) and others
    # in the LISTING currency (CR Beer 0291.HK: HKD; BABA ADR: USD), with no
    # currency field. Detected per name from the consensus row for the LAST
    # REPORTED fiscal year: its revenue / reported revenue is ~1 when the
    # consensus is in the reporting currency and ~fx when it is in the
    # listing currency. Converted below once the FX rate is known.
    fwd_rev_raw = None      # Y+1 consensus revenue, consensus currency
    fwd_rows_raw: list = []  # Y+1..Y+3 consensus rows, consensus currency
    fwd_ni_raw = None
    last_fy_est_rev = None  # consensus revenue for the last reported FY
    last_fy_est_ni = None
    try:
        last_fy_end = years[-1].report_date[:10] if years else _dt.date.today().isoformat()
        probe_from = (_dt.date.fromisoformat(last_fy_end) - _dt.timedelta(days=40)).isoformat()
        # Rows straight from FMP, uncapped: the shared get_analyst_estimates
        # goes through the free-tier 5-row cap, and FMP returns newest first,
        # so a name with 5+ forward years (BABA) lost its last-FY row and the
        # currency test went blind. Fallback: the shared helper.
        rows = _fetch_estimate_rows(symbol)
        if rows is None:
            rows = [(str(getattr(e, "period_end", "") or "")[:10], e.revenue_avg, e.net_income_avg)
                    for e in (get_analyst_estimates(symbol, end_date=probe_from, period="annual", limit=12) or [])]
        rows = sorted(r for r in rows if r[0] > probe_from)
        if rows and years:
            ym = last_fy_end[:7]
            cur = [r for r in rows if r[0][:7] == ym]
            fwd = [r for r in rows if r[0][:7] > ym]
            if cur:
                last_fy_est_rev, last_fy_est_ni = cur[0][1], cur[0][2]
            if fwd:
                fwd_rev_raw, fwd_ni_raw = fwd[0][1], fwd[0][2]   # nearest forward year
                fwd_rows_raw = fwd[:3]
    except Exception:
        pass

    # SEC companyfacts capital-base items (US-GAAP filers only).
    cap_vals, cap_concepts = ({}, {})
    if "." not in symbol and years:
        try:
            cap_vals, cap_concepts = fetch_sec_capital_items(
                symbol, reported_currency, latest_fy_end=years[-1].report_date)
        except Exception:
            cap_vals, cap_concepts = ({}, {})

    # ── Currency: filings vs listing ─────────────────────────────────────
    fx_rate = 1.0
    fx_source = "identity"
    if reported_currency and reported_currency.upper() != quote_ccy:
        from src.tools.api import get_fx_rate_detail
        detail = get_fx_rate_detail(reported_currency, quote_ccy)
        if not detail.get("rate"):
            raise ValueError(
                f"no FX rate {reported_currency}->{quote_ccy}; refusing to mix currencies")
        fx_rate = float(detail["rate"])
        fx_source = str(detail.get("source") or "live")
        _apply_fx(years, fx_rate)
        cap_vals = {k: (v * fx_rate if v is not None else None) for k, v in cap_vals.items()}

    # Consensus -> listing currency. years[] are already in the listing currency.
    # Revenue and net income are tested separately: FMP can quote BABA's
    # consensus revenue in CNY and its net income in USD.
    est_ccy, est_ratio = estimate_currency(last_fy_est_rev, (years[-1].revenue / fx_rate) if (
        years and years[-1].revenue) else None, fx_rate)
    ni_ccy, _ni_ratio = estimate_currency(last_fy_est_ni, (years[-1].net_income / fx_rate) if (
        years and years[-1].net_income) else None, fx_rate, loose=True)
    if ni_ccy in ("n/a", "ambiguous"):
        ni_ccy = est_ccy
    est_fx = 1.0 if est_ccy == "listing" else fx_rate
    ni_fx = 1.0 if ni_ccy == "listing" else fx_rate
    fwd_ni = fwd_ni_raw * ni_fx if fwd_ni_raw is not None else None
    fwd_rev = None
    last_rev = years[-1].revenue if years else None
    if fwd_rev_raw and last_rev and last_rev > 0:
        fwd_rev = (fwd_rev_raw * est_fx) / last_rev - 1.0
    fwd_path = [(d_, (r_ * est_fx if r_ is not None else None), (n_ * ni_fx if n_ is not None else None))
                for d_, r_, n_ in fwd_rows_raw]
    if ni_ccy != est_ccy:
        est_ccy = f"revenue {est_ccy}, net income {ni_ccy}"

    current_price = _safe_float(quote.get("price")) if quote else None
    market_cap = _safe_float(quote.get("marketCap")) if quote else None
    # Shares from market cap / price: split-safe (a latest-FY weighted count
    # can pre-date a split, e.g. BKNG) and ADS-consistent for ADRs.
    shares_now = None
    if market_cap and current_price and current_price > 0:
        shares_now = market_cap / current_price
    if shares_now is None and quote:
        shares_now = _safe_float(quote.get("sharesOutstanding"))
    if shares_now is None and years:
        shares_now = years[-1].diluted_shares

    return TickerBundle(
        ticker=ticker,
        years=years,
        market_cap=market_cap,
        current_price=current_price,
        shares_outstanding=shares_now,
        forward_revenue_growth=fwd_rev,
        forward_net_income=fwd_ni,
        forward_path=fwd_path,
        reported_currency=reported_currency,
        quote_currency=quote_ccy,
        fmp_symbol=symbol,
        fx_rate_applied=fx_rate,
        fx_source=fx_source,
        pre_window_avg_prices=pre_window,
        capital_items=cap_vals,
        capital_items_concepts=cap_concepts,
        estimates_currency=est_ccy,
        estimates_ratio=est_ratio,
    )


def _fetch_estimate_rows(symbol: str, limit: int = 12) -> Optional[list[tuple[str, Optional[float], Optional[float]]]]:
    """(period_end, revenueAvg, netIncomeAvg) for every annual consensus row
    FMP returns, uncapped. None when the call fails (caller falls back)."""
    try:
        from src.tools.api import _STABLE, _fmp_get
        data = _fmp_get(f"{_STABLE}/analyst-estimates",
                        {"symbol": symbol, "period": "annual", "limit": limit}, None, uncap=True)
    except Exception:
        return None
    if not data or not isinstance(data, list):
        return None
    out = []
    for r in data:
        d = str(r.get("date") or "")[:10]
        if d:
            out.append((d, r.get("revenueAvg", r.get("estimatedRevenueAvg")),
                        r.get("netIncomeAvg", r.get("estimatedNetIncomeAvg"))))
    return out


def estimate_currency(last_fy_est: Optional[float], last_fy_actual_reporting: Optional[float],
                      fx_rate: float, loose: bool = False) -> tuple[str, Optional[float]]:
    """Which currency FMP's consensus is in: ("reporting" | "listing" |
    "ambiguous" | "n/a", ratio). ratio = last-FY consensus / reported actual
    (reporting currency). Same currency -> 'reporting'. Otherwise the ratio is
    compared with 1 and with fx in log distance; within 6% of one anchor and
    closer to it than to the other decides, else 'ambiguous' (treated as
    reporting, the historical assumption, and flagged).
    loose (net income, whose consensus misses actuals by more than revenue's):
    only when the two anchors are far apart (|log fx| > 0.5, e.g. CNY vs USD)
    and the ratio is at least twice as close to one of them."""
    import math
    if not last_fy_est or not last_fy_actual_reporting or last_fy_actual_reporting <= 0 or last_fy_est <= 0:
        return ("reporting" if abs(fx_rate - 1.0) < 1e-9 else "n/a"), None
    ratio = last_fy_est / last_fy_actual_reporting
    if abs(fx_rate - 1.0) < 1e-9:
        return "reporting", ratio
    d_rep = abs(math.log(ratio))
    d_lst = abs(math.log(ratio / fx_rate))
    if loose:
        if abs(math.log(fx_rate)) <= 0.5:
            return "ambiguous", ratio
        if d_lst * 2 <= d_rep:
            return "listing", ratio
        if d_rep * 2 <= d_lst:
            return "reporting", ratio
        return "ambiguous", ratio
    tol = math.log(1.06)
    if d_lst < d_rep and d_lst <= tol:
        return "listing", ratio
    if d_rep < d_lst and d_rep <= tol:
        return "reporting", ratio
    return "ambiguous", ratio
