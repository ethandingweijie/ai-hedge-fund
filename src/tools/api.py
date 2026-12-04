"""
src/tools/api.py — Financial Modeling Prep (FMP) adapter
=========================================================
All public function signatures are IDENTICAL to the previous implementation.
No other file in the codebase requires any changes.

API key priority (checked in order):
  1. FMP_API_KEY                   ← set this in .env.local
  2. FINANCIAL_DATASETS_API_KEY    ← legacy fallback

FMP stable base URL: https://financialmodelingprep.com/stable/
  (/api/v3 was deprecated August 2025 — legacy accounts only)

Free tier covers: prices, financials, ratios, key-metrics, market-cap.
News requires FMP Starter ($22/mo+).
Insider trades (/stable/insider-trading/search) require FMP Ultimate ($149/mo).
The pipeline degrades gracefully when plan-gated endpoints return empty.
"""

import datetime
import os
import time

import pandas as pd
import requests

from src.data.cache import get_cache
from src.tools.hk.ticker import is_hk_ticker, to_canonical
from src.tools.intl_provider import detect_market, fmp_forced, try_fmp
from src.tools.sg.ticker import is_sg_ticker, to_canonical as _sg_canonical
from src.data.models import (
    AnalystEstimates,
    CompanyNews,
    FinancialMetrics,
    Price,
    LineItem,
    InsiderTrade,
    CompanyFactsResponse,
    # response wrappers kept for import compatibility
    CompanyNewsResponse,
    FinancialMetricsResponse,
    PriceResponse,
    LineItemResponse,
    InsiderTradeResponse,
)

_cache = get_cache()
_STABLE = "https://financialmodelingprep.com/stable"
_V4     = "https://financialmodelingprep.com/api/v4"   # legacy — avoid; prefer /stable/ equivalents
_FREE_LIMIT = 5

# Max rows /historical-price-eod/light will return for one request.
_EOD_ROW_CAP = 5000   # FMP free tier hard-cap (prices, financials). Paid endpoints bypass via uncap=True


# ── API key resolution ─────────────────────────────────────────────────────────

def _get_key(api_key: str | None) -> str | None:
    # run_config.getenv() consults the current run's key overlay before falling
    # back to os.environ, so concurrent web runs each use their own caller's key
    # instead of whichever run wrote to os.environ last.
    from src.utils.run_config import getenv as _cfg_getenv

    return (
        api_key
        or _cfg_getenv("FMP_API_KEY")
        or _cfg_getenv("FINANCIAL_DATASETS_API_KEY")
    )


# ── FMP camelCase → snake_case field name tables ───────────────────────────────
# Based on actual /stable/ endpoint responses (verified 2026-03-14).

_INCOME_MAP: dict[str, str] = {
    "revenue":                           "revenue",
    "grossProfit":                       "gross_profit",
    "costOfRevenue":                     "cost_of_revenue",            # Tech/Payment: gross margin + EV/GP
    "operatingIncome":                   "operating_income",
    "operatingExpenses":                 "operating_expense",          # Bank: efficiency ratio denominator
    "netIncome":                         "net_income",
    "ebitda":                            "ebitda",
    "ebit":                              "ebit",
    "researchAndDevelopmentExpenses":    "research_and_development",
    "depreciationAndAmortization":       "depreciation_and_amortization",
    "epsDiluted":                        "earnings_per_share",
    "weightedAverageShsOutDil":          "shares_outstanding",
    # The basic count exists only to measure dilution against the diluted one:
    # the engine values on a CURRENT share count (market cap / price, which is
    # basic and current) and scales it by this filing's diluted/basic ratio, so
    # recency and dilution both survive. See the shares block in dcf_agent.
    "weightedAverageShsOut":             "shares_outstanding_basic",
    "interestExpense":                   "interest_expense",
    "incomeTaxExpense":                  "income_tax_expense",
    # Sector-specific additions
    "interestIncome":                    "interest_income",            # Financials: NIM reconstruction
    "provisionForCreditLosses":          "provision_for_loan_losses",  # Financials: credit cycle signal
    # ── Three-statement view ────────────────────────────────────────
    # Needed to present an income statement the way an analyst note does
    # rather than a flat field list. `net_interest_income` is the bank
    # top line — the DBS/OCBC notes lead with NII + non-II, never with
    # revenue and cost of revenue.
    "sellingGeneralAndAdministrativeExpenses": "selling_general_admin",
    "incomeBeforeTax":                   "pretax_income",
    "netInterestIncome":                 "net_interest_income",
    "costAndExpenses":                   "cost_and_expenses",
    "totalOtherIncomeExpensesNet":       "other_income_expense",
    # Connector sweep 2026-12-04 (owner 3b): the operating "other expenses" line, where FMP books impairments and
    # write-offs (SNDK FY25 1.88bn, its goodwill impairment); caps the write-off the normalisation adds back.
    "otherExpenses":                     "other_operating_expenses",
}

_BALANCE_MAP: dict[str, str] = {
    "totalAssets":                       "total_assets",
    "totalCurrentAssets":                "current_assets",
    "totalLiabilities":                  "total_liabilities",
    "totalCurrentLiabilities":           "current_liabilities",
    "longTermDebt":                      "long_term_debt",
    "totalDebt":                         "total_debt",
    "netDebt":                           "net_debt",
    "accountsReceivables":               "accounts_receivable",
    "netReceivables":                    "accounts_receivable",   # fallback
    "cashAndCashEquivalents":            "cash_and_equivalents",
    "totalStockholdersEquity":           "shareholders_equity",
    # Sector-specific additions
    "deferredRevenue":                   "deferred_revenue",           # Tech: SaaS ARR proxy
    # Goodwill + intangibles — FMP exposes THREE related fields:
    #   goodwill                     = $52.73B (just goodwill)
    #   intangibleAssets             = $11.73B (just intangibles, excl goodwill)
    #   goodwillAndIntangibleAssets  = $64.46B (sum of the above)
    # We want `intangible_assets` to be JUST intangibles (no goodwill) so that
    # TBV = equity − goodwill − intangible_assets doesn't double-count goodwill.
    # Previous mapping used goodwillAndIntangibleAssets → intangible_assets which
    # caused every bank TBV to hit the 70%-of-equity floor. JPM TBV went from
    # an incorrect $90.81/sh to the correct $106.85/sh after this fix.
    "intangibleAssets":                  "intangible_assets",          # Just intangibles (excl goodwill) — PRIMARY
    "goodwillAndIntangibleAssets":       "goodwill_plus_intangibles",  # Combined — fallback name, don't strip twice
    "goodwill":                          "goodwill",                   # Biopharma: acquisition pipeline
    # Bank-specific additions (Tier 2 bank UI) — loan book + deposit base.
    # FMP coverage is inconsistent: some tickers populate these fields
    # (regional banks, some foreign banks), major US money-center banks
    # (JPM / BAC / C) return None. Non-bank tickers naturally return None.
    # Downstream code falls back to research-extracted loan_growth_yoy when
    # these remain None.
    "netLoans":                          "loans_receivable",
    "loansAndLeasesReceivables":         "loans_receivable",           # FMP alt name
    "loansHeldForInvestment":            "loans_held_for_investment",
    "totalDeposits":                     "total_deposits",
    "customerDeposits":                  "total_deposits",             # FMP alt
    "shortTermDeposits":                 "short_term_deposits",
    # Earnings quality additions
    #
    # ONLY `accountPayables` (no 's') — the balance-sheet STOCK. Do not add
    # `accountsPayables` back. That spelling is the CASH-FLOW statement's
    # working-capital DELTA, and `search_line_items` merges the four statements
    # into one flat dict before translating ({**cf, **bal, **rt, **inc}), so a
    # balance-sheet key can only displace a cash-flow key of the SAME name.
    # FMP's balance sheet spells the stock `accountPayables` and its cash flow
    # spells the delta `accountsPayables`; with both spellings mapping to
    # `accounts_payable` and the translation being first-wins over `_ALL_MAPS`,
    # the delta won on 36 of 36 names measured (2026-09-17):
    #     AAPL  0.902bn delta instead of 69.86bn stock  (77x understated)
    #     COST  0.404bn          "      19.78bn          (49x)
    #     BABA  0.000bn          "     358.55bn          (total loss)
    #     HOOD / ICE / CME / BN4.SI / U96.SI / C38U.SI went NEGATIVE, which a
    #     payable stock never is and a payable delta routinely is.
    # Consumers were reading a flow as a level: DPO / cash-conversion cycle,
    # earnings_quality_agent._BALANCE_FIELDS, the financial-statements table and
    # dcf_agent's Tier-2 customer-balance ratio. Pinned by
    # tests/test_cashflow_delta_shadowing.py.
    "accountPayables":                   "accounts_payable",           # FMP balance-sheet spelling
    # Customer-balance proxy lines for the balance-sheet-financial gate
    # (_is_balance_sheet_financial, dcf_agent). The feed has NO dedicated
    # customer-payables or margin-receivables line (checked 2026-09-16), so
    # customer balances sit in these generic ones: SCHW's bank deposits are in
    # `otherCurrentLiabilities` (US$255.8bn of US$491.0bn assets), PYPL's
    # customer funds likewise (US$40.2bn of US$80.2bn), HOOD's in
    # `otherPayables` (US$12.0bn of US$38.1bn).
    #
    # ⚠ FMP reports `otherCurrentLiabilities` as a NEGATIVE balancing plug for
    # some issuers — CME −0.07bn, S68.SI −1.15bn, 0388.HK −53.29bn against
    # +53.08bn of real payables. The consumer floors each line at zero before
    # summing; a negative "customer balance" would subtract genuine payables
    # out of the ratio and understate the very funding dependence the gate
    # exists to detect.
    "otherPayables":                     "other_payables",
    "otherCurrentLiabilities":           "other_current_liabilities",
    # ── Three-statement view ────────────────────────────────────────
    # NOTE: FMP also returns `totalEquity` (incl. minority interest). It is
    # deliberately NOT mapped — `total_equity` is derived from
    # `shareholders_equity` and feeds the bank GGM / BVPS path, so
    # remapping it would move bank valuations without touching that code.
    "inventory":                         "inventory",
    "propertyPlantEquipmentNet":         "property_plant_equipment",
    "retainedEarnings":                  "retained_earnings",
    "shortTermDebt":                     "short_term_debt",
    "shortTermInvestments":              "short_term_investments",
    "longTermInvestments":               "long_term_investments",   # plan IV3: biotech treasury
    "minorityInterest":                  "minority_interest",
    "preferredStock":                    "preferred_equity",   # owner bridge, 2026-09-26
    # Lease liabilities inside FMP's totalDebt (owner, 2026-10-04, plan 1C.2): the bridge states its
    # lease basis and takes operating leases out for US GAAP filers, whose EBITDA and FCF already
    # carry the lease cost.
    "capitalLeaseObligations":           "lease_liabilities",
    # Cross-sector audit I4 (owner, 2026-10-10): a life insurer's book ex AOCI (unrealised bond marks), the bridge
    # its failed embedded-value anchor rolls onto.
    "accumulatedOtherComprehensiveIncomeLoss": "aoci",
    "totalNonCurrentAssets":             "non_current_assets",
    "totalNonCurrentLiabilities":        "non_current_liabilities",
}

_CASHFLOW_MAP: dict[str, str] = {
    "operatingCashFlow":                 "operating_cash_flow",
    "freeCashFlow":                      "free_cash_flow",
    "capitalExpenditure":                "capital_expenditure",
    "netDividendsPaid":                  "dividends_and_distributions",
    "commonDividendsPaid":               "dividends_and_distributions",
    # Sector-specific additions
    "stockBasedCompensation":            "stock_based_compensation",   # Tech: dilution signal
    "commonStockRepurchased":            "share_buyback",              # Bank: buyback-aware retention
    # ── Three-statement view ────────────────────────────────────────
    # The investing/financing subtotals and the working-capital swing are
    # what make a cash flow statement readable as a statement rather than
    # as three loose numbers.
    "netCashProvidedByInvestingActivities": "investing_cash_flow",
    "netCashProvidedByFinancingActivities": "financing_cash_flow",
    "changeInWorkingCapital":            "change_in_working_capital",
    "netChangeInCash":                   "net_change_in_cash",
    "netDebtIssuance":                   "net_debt_issuance",
    "acquisitionsNet":                   "acquisitions_net",
    "cashAtEndOfPeriod":                 "cash_at_end_of_period",
    "incomeTaxesPaid":                   "income_taxes_paid",
    "interestPaid":                      "interest_paid",
}

# Ratios endpoint — annual fields (no suffix); TTM fields have 'TTM' suffix
_RATIOS_MAP: dict[str, str] = {
    "grossProfitMargin":                 "gross_margin",
    "netProfitMargin":                   "net_margin",
    "operatingProfitMargin":             "operating_margin",
    "priceToEarningsRatio":              "price_to_earnings_ratio",
    "priceToBookRatio":                  "price_to_book_ratio",
    "priceToSalesRatio":                 "price_to_sales_ratio",
    "debtToEquityRatio":                 "debt_to_equity",
    "debtToAssetsRatio":                 "debt_to_assets",
    "currentRatio":                      "current_ratio",
    "quickRatio":                        "quick_ratio",
    "cashRatio":                         "cash_ratio",
    "interestCoverageRatio":             "interest_coverage",
    "dividendPayoutRatio":               "payout_ratio",
    "operatingCashFlowRatio":            "operating_cash_flow_ratio",
    "bookValuePerShare":                 "book_value_per_share",
    # Bank-specific: FMP pre-computes TBV/sh matching the bank's own reporting
    # convention (excludes goodwill + "soft" intangibles; retains MSRs and other
    # tangible-reported items). Prefer this over our derivation when present —
    # reconciles to JPM's Q4'25 reported $107.56/sh.
    "tangibleBookValuePerShare":         "tangible_book_value_per_share",
    "freeCashFlowPerShare":              "free_cash_flow_per_share",
    "operatingCashFlowPerShare":         "operating_cash_flow_per_share",
    "dividendPerShare":                  "dividends_per_share",        # Bank/REIT DDM input
    "receivablesTurnover":               "receivables_turnover",
    "inventoryTurnover":                 "inventory_turnover",
    "assetTurnover":                     "asset_turnover",
    "daysOfSalesOutstanding":            "days_sales_outstanding",  # actually in key-metrics
}

# Key-metrics endpoint — annual fields
_KEY_METRICS_MAP: dict[str, str] = {
    "marketCap":                         "market_cap",
    "enterpriseValue":                   "enterprise_value",
    "evToSales":                         "enterprise_value_to_revenue_ratio",
    "evToEBITDA":                        "enterprise_value_to_ebitda_ratio",
    "freeCashFlowYield":                 "free_cash_flow_yield",
    "returnOnEquity":                    "return_on_equity",
    "returnOnAssets":                    "return_on_assets",
    "returnOnInvestedCapital":           "return_on_invested_capital",
    "investedCapital":                   "invested_capital",   # ROIC vs WACC denominator
    "currentRatio":                      "current_ratio",
    "daysOfSalesOutstanding":            "days_sales_outstanding",
    "operatingCycle":                    "operating_cycle",
    "earningsYield":                     "earnings_yield",
    "netDebtToEBITDA":                   "net_debt_ebitda",
    "workingCapital":                    "working_capital",
    "assetTurnover":                     "asset_turnover",
    "inventoryTurnover":                 "inventory_turnover",
    "receivablesTurnover":               "receivables_turnover",
}

# TTM suffix → strip 'TTM' and map the same base names
_KEY_METRICS_TTM_MAP: dict[str, str] = {
    "marketCap":                         "market_cap",
    "enterpriseValueTTM":                "enterprise_value",
    "evToSalesTTM":                      "enterprise_value_to_revenue_ratio",
    "evToEBITDATTM":                     "enterprise_value_to_ebitda_ratio",
    "freeCashFlowYieldTTM":              "free_cash_flow_yield",
    "returnOnEquityTTM":                 "return_on_equity",
    "returnOnAssetsTTM":                 "return_on_assets",
    "returnOnInvestedCapitalTTM":        "return_on_invested_capital",
    "currentRatioTTM":                   "current_ratio",
    "daysOfSalesOutstandingTTM":         "days_sales_outstanding",
    "earningsYieldTTM":                  "earnings_yield",
    "netDebtToEBITDATTM":               "net_debt_ebitda",
    "workingCapitalTTM":                 "working_capital",
    "assetTurnoverTTM":                  "asset_turnover",
    "inventoryTurnoverTTM":              "inventory_turnover",
}

_RATIOS_TTM_MAP: dict[str, str] = {
    "grossProfitMarginTTM":              "gross_margin",
    "netProfitMarginTTM":               "net_margin",
    "operatingProfitMarginTTM":          "operating_margin",
    "priceToEarningsRatioTTM":           "price_to_earnings_ratio",
    "priceToBookRatioTTM":               "price_to_book_ratio",
    "priceToSalesRatioTTM":              "price_to_sales_ratio",
    "debtToEquityRatioTTM":              "debt_to_equity",
    "debtToAssetsRatioTTM":              "debt_to_assets",
    "currentRatioTTM":                   "current_ratio",
    "quickRatioTTM":                     "quick_ratio",
    "cashRatioTTM":                      "cash_ratio",
    "interestCoverageRatioTTM":          "interest_coverage",
    "dividendPayoutRatioTTM":            "payout_ratio",
    # Dimensionless ratios — currency-safe for ADRs (the per-share fields below
    # are in reporting currency, but yield/PEG are unitless so they're safe to
    # map directly). dividendYieldTTM previously unmapped → dividend_yield was
    # always None for every FMP/ADR ticker, silently breaking dividend screens.
    "dividendYieldTTM":                  "dividend_yield",
    "priceToEarningsGrowthRatioTTM":     "peg_ratio",
    "bookValuePerShareTTM":              "book_value_per_share",
    "freeCashFlowPerShareTTM":           "free_cash_flow_per_share",
    "receivablesTurnoverTTM":            "receivables_turnover",
    "inventoryTurnoverTTM":              "inventory_turnover",
    "assetTurnoverTTM":                  "asset_turnover",
    "operatingCashFlowRatioTTM":         "operating_cash_flow_ratio",
}


# ── HTTP helpers ───────────────────────────────────────────────────────────────

def _make_api_request(
    url: str,
    headers: dict,
    method: str = "GET",
    json_data: dict = None,
    max_retries: int = 3,
) -> requests.Response:
    """HTTP request with linear back-off on 429."""
    for attempt in range(max_retries + 1):
        if method.upper() == "POST":
            response = requests.post(url, headers=headers, json=json_data)
        else:
            response = requests.get(url, headers=headers)
        if response.status_code == 429 and attempt < max_retries:
            delay = 60 + (30 * attempt)
            print(f"Rate limited. Attempt {attempt + 1}/{max_retries + 1}. Waiting {delay}s...")
            time.sleep(delay)
            continue
        return response
    return response


# ── FMP request throttle ──────────────────────────────────────────────────
# Prevents the burst that triggers FMP's rate limiter (HTTP 429). Without
# this, the Complacency master refresh fires ~400 calls (50 tickers × 8)
# in a tight window; on rate-limited egress IPs (e.g. Railway shared) FMP
# 429s, and _fmp_get's 60s-per-429 sleeps stack up across 8 calls/ticker
# (up to 180s each) — stalling worker threads far past their timeout and
# producing the "did not complete (outer timeout)" empty-cohort failure.
#
# A simple token bucket smooths the call rate below FMP's threshold so
# 429s rarely fire. This bucket is now the SHARED rate limiter for every FMP
# caller in the process, including app/backend/services/screener_service.py
# (which used to call requests.get directly with no throttle at all — see
# acquire_fmp_token() below). Tunable:
#   FMP_MAX_RPS            — refill rate (default 46 req/s ≈ 2,760/min: owner's FMP Ultimate plan is 3,000/min,
#                            ~8% headroom; 2026-11-28 -- was 11.5 for a 750/min plan. Historic note:
#                            the shared budget across screener + live
#                            pipeline traffic, ~7% headroom under a 750/min
#                            plan ceiling)
#   FMP_BURST              — bucket capacity (default 100; was 25 — absorbs the
#                            screener's up-to-20-in-flight concurrency
#                            without instantly draining)
#   FMP_THROTTLE_DISABLED  — set "true" to bypass entirely
import threading as _fmp_threading

_FMP_THROTTLE_DISABLED = os.environ.get("FMP_THROTTLE_DISABLED", "false").lower() == "true"
_FMP_MAX_RPS = float(os.environ.get("FMP_MAX_RPS", "46"))
_FMP_BURST = float(os.environ.get("FMP_BURST", "100"))
_fmp_throttle_lock = _fmp_threading.Lock()
_fmp_tokens = _FMP_BURST
_fmp_last_refill = time.monotonic()


def _fmp_acquire() -> None:
    """Block until an FMP token is available (token-bucket rate limit).

    Item 3 (owner, 2026-11-28): the SHARED Redis bucket first -- the plan's ~750 calls/min is one budget across the
    web service, every worker and the screener, not one per process; this process-local bucket only when Redis is
    unavailable."""
    if _FMP_THROTTLE_DISABLED:
        return
    try:
        from src.llm import global_limiter as _gl
        if _gl.try_acquire_fixed("fmp", _FMP_MAX_RPS, _FMP_BURST) is not None:
            return
    except Exception:                                       # noqa: BLE001
        pass
    global _fmp_tokens, _fmp_last_refill
    while True:
        with _fmp_throttle_lock:
            now = time.monotonic()
            _fmp_tokens = min(_FMP_BURST, _fmp_tokens + (now - _fmp_last_refill) * _FMP_MAX_RPS)
            _fmp_last_refill = now
            if _fmp_tokens >= 1.0:
                _fmp_tokens -= 1.0
                return
            wait = (1.0 - _fmp_tokens) / _FMP_MAX_RPS
        time.sleep(min(wait, 1.0))


def acquire_fmp_token() -> None:
    """Public entry point for the shared FMP token bucket — call this before
    any direct `requests.get` to a financialmodelingprep.com endpoint from
    outside this module (e.g. screener_service.py's own FMP calls)."""
    _fmp_acquire()


def _fmp_get(path: str, params: dict, api_key: str | None, uncap: bool = False) -> list | dict | None:
    """
    GET from FMP stable API, appending apikey to every request.
    Retries on 429 (rate-limit) and 402 (burst-throttle — FMP free tier quirk).
    Hard-fails on 401/403/404 (auth / plan restriction / not found).

    uncap=True  — bypass _FREE_LIMIT cap; use for paid-plan endpoints
                  (insider-trading, news) where you want full result sets.
    uncap=False — cap limit at _FREE_LIMIT=5 (safe default for free tier).
    """
    key = _get_key(api_key)
    capped = dict(params)
    if "limit" in capped and not uncap:
        capped["limit"] = min(int(capped["limit"]), _FREE_LIMIT)
    full_params = {**capped, "apikey": key or ""}

    # Build a short label for logging (strip base URL, hide key)
    endpoint = path.replace(_STABLE, "").replace(_V4, "v4").lstrip("/")
    # economic-indicators use 'name'; treasury-rates use neither — fall back to '?'
    symbol = params.get("symbol", params.get("symbols", params.get("name", "?")))
    key_status = "key=OK" if key else "key=MISSING"

    for attempt in range(3):
        _fmp_acquire()  # token-bucket throttle — smooths burst below FMP's rate limit
        try:
            resp = requests.get(path, params=full_params, timeout=15)
        except requests.RequestException as exc:
            print(f"  [FMP] {endpoint} ({symbol}) — network error: {exc}")
            time.sleep(1)
            continue

        if resp.status_code == 200:
            try:
                data = resp.json()
                count = len(data) if isinstance(data, list) else (1 if data else 0)
                print(f"  [FMP] {endpoint} ({symbol}) — {resp.status_code} OK, {count} record(s) [{key_status}]")
                return data
            except Exception:
                print(f"  [FMP] {endpoint} ({symbol}) — 200 but JSON parse failed")
                return None

        if resp.status_code == 429:
            # Shorter sleep (was 60s). With the token-bucket throttle now
            # smoothing the call rate, a 429 should be rare; when it does
            # fire, a 20s backoff is enough for FMP's window to clear
            # WITHOUT stalling worker threads past their per-future timeout
            # (the old 60s × 3-attempt = 180s/call was the cause of the
            # "did not complete (outer timeout)" master-refresh failure).
            delay = 20 * (attempt + 1)  # 20s, 40s, 60s
            print(f"  [FMP] {endpoint} ({symbol}) — 429 rate-limited, waiting {delay}s (attempt {attempt+1}/3)...")
            time.sleep(delay)
            continue

        if resp.status_code == 402:
            print(f"  [FMP] {endpoint} ({symbol}) — 402 burst-throttle (attempt {attempt+1}/3)")
            if attempt < 2:
                time.sleep(1.5 + attempt * 1.5)
                continue
            print(f"  [FMP] {endpoint} ({symbol}) — 402 giving up (plan restriction or quota)")
            return None

        if resp.status_code in (401, 403, 404):
            print(f"  [FMP] {endpoint} ({symbol}) — {resp.status_code} (auth/plan/not-found)")
            return None

        print(f"  [FMP] {endpoint} ({symbol}) — {resp.status_code} unexpected, retrying...")
        time.sleep(1)

    return None


# key-metrics-ttm and ratios-ttm carry no reportedCurrency field (verified
# 2026-08-27: 43 and 62 keys, none currency-related). Defaulting to USD was
# harmless while only US names took this path; with HK/SG on FMP it would
# label Tencent's CNY metrics as USD. Resolve once per symbol from the
# income statement and memoize for the process.
_TTM_CURRENCY_CACHE: dict[str, str] = {}


def _reported_currency(symbol: str, api_key: str | None) -> str:
    """Reporting currency for a symbol, from the latest income statement.

    Falls back to "USD" — the safe assumption for the US path, and no worse
    than the previous unconditional default when the lookup fails.
    """
    if symbol in _TTM_CURRENCY_CACHE:
        return _TTM_CURRENCY_CACHE[symbol]
    ccy = "USD"
    try:
        rows = _fmp_get(f"{_STABLE}/income-statement",
                        {"symbol": symbol, "period": "annual", "limit": 1}, api_key)
        if isinstance(rows, list) and rows:
            got = (rows[0].get("reportedCurrency") or "").strip().upper()
            if got:
                ccy = got
    except Exception:
        pass
    _TTM_CURRENCY_CACHE[symbol] = ccy
    return ccy


def _fmp_period(period: str) -> str:
    return "quarter" if period in ("quarterly", "quarter") else "annual"


def _safe_float(val) -> float | None:
    if val is None:
        return None
    try:
        return float(val)
    except (TypeError, ValueError):
        return None


# ── 1. Prices ──────────────────────────────────────────────────────────────────

def get_prices(
    ticker: str,
    start_date: str,
    end_date: str,
    api_key: str = None,
) -> list[Price]:
    """
    Daily EOD prices from FMP stable/historical-price-eod/light.
    Response: {symbol, date, price, volume} — price used as close.
    """
    # ── HK routing ────────────────────────────────────────────────────────
    if is_hk_ticker(ticker) and not fmp_forced():
        served = try_fmp("hk", ticker,
                         lambda s: get_prices(s, start_date, end_date, api_key),
                         what="prices")
        if served is not None:
            return served
        from src.tools.hk import get_hk_prices
        canonical = to_canonical(ticker)
        cache_key = f"hk_{canonical}_{start_date}_{end_date}"
        if cached := _cache.get_prices(cache_key):
            return [Price(**p) for p in cached]
        result = get_hk_prices(canonical, start_date, end_date)
        if result:
            _cache.set_prices(cache_key, [p.model_dump() for p in result])
        return result
    # ── SG routing ────────────────────────────────────────────────────────
    if is_sg_ticker(ticker) and not fmp_forced():
        served = try_fmp("sg", ticker,
                         lambda s: get_prices(s, start_date, end_date, api_key),
                         what="prices")
        if served is not None:
            return served
        from src.tools.sg import get_sg_prices
        canonical = _sg_canonical(ticker)
        cache_key = f"sg_{canonical}_{start_date}_{end_date}"
        if cached := _cache.get_prices(cache_key):
            return [Price(**p) for p in cached]
        result = get_sg_prices(canonical, start_date, end_date)
        if result:
            _cache.set_prices(cache_key, [p.model_dump() if hasattr(p, 'model_dump') else p for p in result])
        return result if isinstance(result, list) and result and isinstance(result[0], Price) else [Price(**p) for p in (result or [])]
    # ── US / FMP path ─────────────────────────────────────────────────────
    cache_key = f"fmp_{ticker}_{start_date}_{end_date}"
    if cached := _cache.get_prices(cache_key):
        return [Price(**p) for p in cached]

    # B4: serve from any cached SUPERSET window instead of re-fetching.
    # Several pipeline phases request overlapping windows for the same
    # ticker (data_router start→end, 4.7 sparkline 365d, ADV 30d, …);
    # set_prices merges by date, so the widest earlier fetch already
    # contains every row a narrower window needs.
    if covered := _cache.get_prices_covering(f"fmp_{ticker}_", start_date, end_date):
        _cache.set_prices(cache_key, covered)   # pin exact key for repeat hits
        return [Price(**p) for p in covered]

    data = _fmp_get(
        f"{_STABLE}/historical-price-eod/light",
        {"symbol": ticker, "from": start_date, "to": end_date},
        api_key,
    )
    if not data or not isinstance(data, list):
        return []

    # FMP's light EOD endpoint returns at most 5,000 rows, and when a range
    # exceeds that it returns the most RECENT 5,000 — silently dropping the
    # oldest end. Verified 2026-08-27: 0005.HK from 1997 comes back starting
    # 2006-05-23. Crisis replay fetches one event window at a time so it
    # stays well clear, but a caller asking for multi-decade history would
    # get quietly truncated data, so say so.
    if len(data) >= _EOD_ROW_CAP:
        logger.warning(
            "get_prices(%s, %s..%s) hit the %d-row FMP cap — older rows were "
            "dropped; split the range into chunks for full history",
            ticker, start_date, end_date, _EOD_ROW_CAP)

    prices: list[Price] = []
    for row in data:
        try:
            price_val = float(row.get("price") or row.get("close") or 0)
            prices.append(Price(
                open=price_val,
                close=price_val,
                high=price_val,
                low=price_val,
                volume=int(row.get("volume") or 0),
                time=row["date"],
            ))
        except Exception:
            continue

    prices.sort(key=lambda p: p.time)
    _cache.set_prices(cache_key, [p.model_dump() for p in prices])
    return prices


def get_adv(ticker: str, days: int = 30, api_key: str = None) -> dict:
    """
    Average Daily Volume (ADV) over the most recent `days` trading sessions.

    Reuses get_prices() → historical-price-eod/light (free tier, returns volume).
    Window is 1.6× requested days to guarantee `days` trading rows after
    stripping weekends and holidays.

    Returns:
        {
          "adv_shares":  float,   # mean daily shares traded
          "last_price":  float,   # most recent close
          "adv_dollars": float,   # adv_shares × last_price
          "days_used":   int,     # actual trading days averaged
        }
    or {} on API failure / no volume data.
    """
    from datetime import datetime, timedelta
    end_date   = datetime.today().strftime("%Y-%m-%d")
    start_date = (datetime.today() - timedelta(days=int(days * 1.6))).strftime("%Y-%m-%d")

    prices = get_prices(ticker, start_date, end_date, api_key=api_key)
    if not prices:
        return {}

    # prices are sorted ascending by get_prices(); take the most recent `days` rows
    recent  = prices[-days:]
    volumes = [p.volume for p in recent if p.volume and p.volume > 0]
    if not volumes:
        return {}

    adv_shares = sum(volumes) / len(volumes)
    last_price = recent[-1].close
    return {
        "adv_shares":  adv_shares,
        "last_price":  last_price,
        "adv_dollars": adv_shares * last_price,
        "days_used":   len(volumes),
    }


# ── 2. Financial Metrics ───────────────────────────────────────────────────────

def get_financial_metrics(
    ticker: str,
    end_date: str,
    period: str = "ttm",
    limit: int = 10,
    api_key: str = None,
) -> list[FinancialMetrics]:
    """
    Merge FMP key-metrics + ratios into FinancialMetrics.
    TTM: uses key-metrics-ttm + ratios-ttm (single record, TTM-suffix fields).
    Annual/quarterly: uses key-metrics + ratios (date-keyed, no suffix).
    """
    # ── HK routing ────────────────────────────────────────────────────────
    if is_hk_ticker(ticker) and not fmp_forced():
        served = try_fmp("hk", ticker,
                         lambda s: get_financial_metrics(s, end_date, period, limit, api_key),
                         what="financial metrics")
        if served is not None:
            return served
        from src.tools.hk import get_hk_financial_metrics
        canonical = to_canonical(ticker)
        cache_key = f"hk_metrics_{canonical}_{period}_{end_date}_{limit}"
        if cached := _cache.get_financial_metrics(cache_key):
            return [FinancialMetrics(**m) for m in cached]
        result = get_hk_financial_metrics(canonical, end_date, period, limit)
        if result:
            _cache.set_financial_metrics(cache_key, [m.model_dump() for m in result])
        return result
    # ── SG routing ────────────────────────────────────────────────────────
    # FMP gives SG real statement history; the legacy yfinance path below is
    # a single TTM snapshot (note its cache key ignores period/end_date), so
    # it is a fallback only.
    if is_sg_ticker(ticker) and not fmp_forced():
        served = try_fmp("sg", ticker,
                         lambda s: get_financial_metrics(s, end_date, period, limit, api_key),
                         what="financial metrics")
        if served is not None:
            return served
        from src.tools.sg import get_sg_financial_metrics
        canonical = _sg_canonical(ticker)
        cache_key = f"sg_metrics_{canonical}"
        if cached := _cache.get_financial_metrics(cache_key):
            return [FinancialMetrics(**m) for m in cached]
        raw = get_sg_financial_metrics(canonical)
        if raw:
            # SG returns short keys — map to FinancialMetrics pydantic field names
            _SG_KEY_MAP = {
                "pe": "price_to_earnings_ratio",
                "pb": "price_to_book_ratio",
                "ev_ebitda": "enterprise_value_to_ebitda_ratio",
                "ev_sales": "enterprise_value_to_revenue_ratio",
                "peg": "peg_ratio",
                "fcf_yield": "free_cash_flow_yield",
                "roe": "return_on_equity",
                "roa": "return_on_assets",
                "roic": "return_on_invested_capital",
                "eps": "earnings_per_share",
                "div_yield": "dividend_yield",
                "price_to_sales": "price_to_sales_ratio",
            }
            # Start with all model fields set to None, then overlay what we have
            mapped: dict = {f: None for f in FinancialMetrics.model_fields}
            mapped.update({
                "ticker": canonical,
                "report_period": end_date or "",
                "period": period,
                "currency": raw.get("currency", "SGD"),
            })
            # Map short keys → long model field names
            for short_k, long_k in _SG_KEY_MAP.items():
                if short_k in raw and long_k in FinancialMetrics.model_fields:
                    mapped[long_k] = raw[short_k]
            # Pass through keys that already match model field names (market_cap, net_margin, gross_margin, etc.)
            for k, v in raw.items():
                if k in FinancialMetrics.model_fields and k not in ("ticker", "report_period", "period", "currency"):
                    mapped[k] = v
            try:
                fm = FinancialMetrics(**mapped)
                _cache.set_financial_metrics(cache_key, [fm.model_dump()])
                return [fm]
            except Exception as e:
                logger.warning(f"SG FinancialMetrics validation failed for {canonical}: {e}")
        return []
    # ── US / FMP path ─────────────────────────────────────────────────────
    cache_key = f"fmp_metrics_{ticker}_{period}_{end_date}_{limit}"
    if cached := _cache.get_financial_metrics(cache_key):
        return [FinancialMetrics(**m) for m in cached]

    if period == "ttm":
        km_data = _fmp_get(f"{_STABLE}/key-metrics-ttm", {"symbol": ticker}, api_key)
        rt_data = _fmp_get(f"{_STABLE}/ratios-ttm", {"symbol": ticker}, api_key)
        km_row = (km_data[0] if isinstance(km_data, list) and km_data
                  else km_data if isinstance(km_data, dict) else {}) or {}
        rt_row = (rt_data[0] if isinstance(rt_data, list) and rt_data
                  else rt_data if isinstance(rt_data, dict) else {}) or {}
        merged = {**km_row, **rt_row}
        if "reportedCurrency" not in merged and (is_hk_ticker(ticker) or is_sg_ticker(ticker)):
            merged["reportedCurrency"] = _reported_currency(ticker, api_key)
        rows = [{"_date": end_date, "_period": "ttm", **merged}]
        km_field_map = _KEY_METRICS_TTM_MAP
        rt_field_map = _RATIOS_TTM_MAP
    else:
        fmp_p = _fmp_period(period)
        km_data = _fmp_get(f"{_STABLE}/key-metrics",
                           {"symbol": ticker, "period": fmp_p, "limit": limit}, api_key) or []
        rt_data = _fmp_get(f"{_STABLE}/ratios",
                           {"symbol": ticker, "period": fmp_p, "limit": limit}, api_key) or []
        rt_by_date = {r["date"]: r for r in rt_data if "date" in r}
        rows = []
        for km in km_data:
            d = km.get("date", "")
            if d > end_date:
                continue
            merged = {**km, **rt_by_date.get(d, {})}
            rows.append({"_date": d, "_period": fmp_p, **merged})
        km_field_map = _KEY_METRICS_MAP
        rt_field_map = _RATIOS_MAP

    result: list[FinancialMetrics] = []
    for row in rows[:limit]:
        fields: dict = {
            "ticker": ticker,
            "report_period": row["_date"],
            "period": row["_period"],
            "currency": row.get("reportedCurrency", "USD"),
        }
        for fmp_key, our_key in {**km_field_map, **rt_field_map}.items():
            if our_key not in fields:
                v = _safe_float(row.get(fmp_key))
                if v is not None:
                    fields[our_key] = v
        # Fill required model fields with None if missing
        required = [
            "market_cap", "enterprise_value", "price_to_earnings_ratio", "price_to_book_ratio",
            "price_to_sales_ratio", "enterprise_value_to_ebitda_ratio",
            "enterprise_value_to_revenue_ratio", "free_cash_flow_yield", "peg_ratio",
            "gross_margin", "operating_margin", "net_margin", "return_on_equity",
            "return_on_assets", "return_on_invested_capital", "asset_turnover",
            "inventory_turnover", "receivables_turnover", "days_sales_outstanding",
            "operating_cycle", "working_capital_turnover", "current_ratio", "quick_ratio",
            "cash_ratio", "operating_cash_flow_ratio", "debt_to_equity", "debt_to_assets",
            "interest_coverage", "revenue_growth", "earnings_growth", "book_value_growth",
            "earnings_per_share_growth", "free_cash_flow_growth", "operating_income_growth",
            "ebitda_growth", "payout_ratio", "earnings_per_share", "book_value_per_share",
            "free_cash_flow_per_share",
        ]
        for f in required:
            fields.setdefault(f, None)
        try:
            result.append(FinancialMetrics(**fields))
        except Exception:
            continue

    _cache.set_financial_metrics(cache_key, [m.model_dump() for m in result])
    return result


# ── 3. Search Line Items ───────────────────────────────────────────────────────

# A1: one run asks for the same four statements on the same ticker up to six
# times (data router, earnings quality x3, the knowledge-graph fallback, the
# router on a cache miss) -- four requests plus 0.75 s of pacing each time.
# Statements change quarterly, so a copy minutes old is indistinguishable from
# a refetch. Keyed by what the request actually sends; the requested FIELDS and
# the end_date cut are applied afterwards, so callers asking for different line
# items share one fetch. FMP_STATEMENT_CACHE_TTL_S=0 disables.
import threading as _threading

_STATEMENT_CACHE: dict[tuple, tuple[float, tuple]] = {}
_STATEMENT_CACHE_LOCK = _threading.Lock()
_STATEMENT_CACHE_MAX = 256


def _statement_cache_ttl_s() -> float:
    try:
        return max(0.0, float(os.environ.get("FMP_STATEMENT_CACHE_TTL_S", "900")))
    except ValueError:
        return 900.0


def _statement_cache_get(key: tuple):
    ttl = _statement_cache_ttl_s()
    if ttl <= 0:
        return None
    with _STATEMENT_CACHE_LOCK:
        hit = _STATEMENT_CACHE.get(key)
    if not hit or time.monotonic() - hit[0] > ttl:
        return None
    return hit[1]


def _statement_cache_put(key: tuple, value: tuple) -> None:
    if _statement_cache_ttl_s() <= 0:
        return
    with _STATEMENT_CACHE_LOCK:
        _STATEMENT_CACHE[key] = (time.monotonic(), value)
        while len(_STATEMENT_CACHE) > _STATEMENT_CACHE_MAX:
            oldest = min(_STATEMENT_CACHE, key=lambda k: _STATEMENT_CACHE[k][0])
            _STATEMENT_CACHE.pop(oldest, None)


# ── Statement data gaps ──────────────────────────────────────────────────────
# A partial statement fetch (e.g. income present, balance sheet empty after a
# 402/timeout) is NOT cached, but the caller still gets what was fetched: its
# balance-sheet lines (total_debt, cash, equity) come back None. That must not
# look like clean data, so each partial fetch is recorded here, per ticker, with
# a wall-clock timestamp. The pipeline reads the gaps recorded since its run
# started (statement_gaps(ticker, since=...)) into report_disclosures
# data_limitations. Bounded: a few events per ticker, a capped ticker set.
_STATEMENT_NAMES = ("income", "balance", "cashflow")
_STATEMENT_LABELS = {"income": "income statement", "balance": "balance sheet",
                     "cashflow": "cash-flow statement", "ratios": "financial ratios"}
_STATEMENT_GAPS: dict[str, list[dict]] = {}
_STATEMENT_GAPS_LOCK = _threading.Lock()
_STATEMENT_GAPS_PER_TICKER = 16
_STATEMENT_GAPS_MAX_TICKERS = 512


def _record_statement_gap(ticker: str, period: str, missing: list[str]) -> None:
    if not missing:
        return
    key = str(ticker or "").upper()
    ev = {"period": period, "missing": list(missing), "at": time.time()}
    with _STATEMENT_GAPS_LOCK:
        evs = _STATEMENT_GAPS.setdefault(key, [])
        evs.append(ev)
        del evs[:-_STATEMENT_GAPS_PER_TICKER]
        while len(_STATEMENT_GAPS) > _STATEMENT_GAPS_MAX_TICKERS:
            oldest = min(_STATEMENT_GAPS, key=lambda k: _STATEMENT_GAPS[k][-1]["at"] if _STATEMENT_GAPS[k] else 0)
            _STATEMENT_GAPS.pop(oldest, None)


def statement_gaps(ticker: str, since: float | None = None) -> list[dict]:
    """Partial FMP statement fetches recorded for `ticker` (optionally only
    those at or after the wall-clock time `since`), merged per period:
    [{"period": "annual", "missing": ["balance", ...]}]. [] when none."""
    keys = {str(ticker or "").upper()}
    # HK/SG requests reach the FMP body under the FMP symbol (try_fmp), so the
    # gap is recorded under that symbol, not the run's ticker.
    try:
        from src.tools.intl_provider import fmp_symbol
        _mkt = detect_market(ticker)
        if _mkt:
            _sym = fmp_symbol(ticker, _mkt)
            if _sym:
                keys.add(str(_sym).upper())
    except Exception:                                      # noqa: BLE001
        pass
    with _STATEMENT_GAPS_LOCK:
        evs = [ev for k in keys for ev in (_STATEMENT_GAPS.get(k) or [])]
    by_period: dict[str, list[str]] = {}
    for ev in evs:
        if since is not None and ev["at"] < since:
            continue
        cur = by_period.setdefault(ev["period"], [])
        for m in ev["missing"]:
            if m not in cur:
                cur.append(m)
    return [{"period": p, "missing": m} for p, m in by_period.items() if m]


def statement_gap_text(gaps: list[dict]) -> list[str]:
    """Plain-English data-limitation lines for statement_gaps() output."""
    out = []
    for g in gaps or []:
        names = [_STATEMENT_LABELS.get(m, m) for m in g.get("missing") or []]
        if not names:
            continue
        per = "quarterly" if g.get("period") == "quarter" else "annual"
        out.append(
            f"The data provider did not return the {per} {', '.join(names)} for this run; "
            "figures from it (such as debt, cash and equity) may be missing or estimated.")
    return out


def search_line_items(
    ticker: str,
    line_items: list[str],
    end_date: str,
    period: str = "ttm",
    limit: int = 10,
    api_key: str = None,
) -> list[LineItem]:
    """
    Fetch income statement + balance sheet + cash flow + ratios from FMP,
    merge by date, translate camelCase → snake_case, return only the
    requested fields as LineItem objects (extra="allow" accepts all attrs).
    """
    # ── HK routing ────────────────────────────────────────────────────────
    if is_hk_ticker(ticker) and not fmp_forced():
        served = try_fmp("hk", ticker,
                         lambda s: search_line_items(s, line_items, end_date, period, limit, api_key),
                         what="line items")
        if served is not None:
            return served
        from src.tools.hk import search_hk_line_items
        canonical = to_canonical(ticker)
        return search_hk_line_items(canonical, line_items, end_date, period, limit)
    # ── SG routing ────────────────────────────────────────────────────────
    if is_sg_ticker(ticker) and not fmp_forced():
        served = try_fmp("sg", ticker,
                         lambda s: search_line_items(s, line_items, end_date, period, limit, api_key),
                         what="line items")
        if served is not None:
            return served
        from src.tools.sg import search_sg_line_items
        canonical = _sg_canonical(ticker)
        raw = search_sg_line_items(canonical, line_items, period, limit)
        # Convert dicts to LineItem models — inject required base fields
        result = []
        for row in raw:
            li_data = {
                "ticker": canonical,
                "report_period": row.get("date", ""),
                "period": period,
                "currency": "SGD",
            }
            # Add all requested line item values (extra="allow" on LineItem)
            for k, v in row.items():
                if k not in ("date", "period_label"):
                    li_data[k] = v
            try:
                result.append(LineItem(**li_data))
            except Exception:
                pass
        return result
    # ── US / FMP path ─────────────────────────────────────────────────────
    fmp_p = _fmp_period(period)
    fetch_limit = max(limit + 2, 10)

    _stmt_key = (ticker, fmp_p, fetch_limit)
    _stmts = _statement_cache_get(_stmt_key)
    if _stmts is None:
        # Small delay between calls avoids burst-throttle 402s on FMP free tier
        income   = _fmp_get(f"{_STABLE}/income-statement",
                            {"symbol": ticker, "period": fmp_p, "limit": fetch_limit}, api_key) or []
        time.sleep(0.25)
        balance  = _fmp_get(f"{_STABLE}/balance-sheet-statement",
                            {"symbol": ticker, "period": fmp_p, "limit": fetch_limit}, api_key) or []
        time.sleep(0.25)
        cashflow = _fmp_get(f"{_STABLE}/cash-flow-statement",
                            {"symbol": ticker, "period": fmp_p, "limit": fetch_limit}, api_key) or []
        time.sleep(0.25)
        ratios   = _fmp_get(f"{_STABLE}/ratios",
                            {"symbol": ticker, "period": fmp_p, "limit": fetch_limit}, api_key) or []
        _stmts = (income, balance, cashflow, ratios)
        # An empty statement is a failed or unsupported fetch, not a fact
        # worth remembering -- the next caller should try again. Only a fetch
        # with all three financial statements is cached; a partial one is
        # returned uncached and recorded as a data gap so the report can say
        # so (balance-sheet None values used to persist for the cache TTL and
        # read as clean data).
        _missing = [n for n, rows in zip(_STATEMENT_NAMES, (income, balance, cashflow)) if not rows]
        if not _missing:
            _statement_cache_put(_stmt_key, _stmts)
        else:
            _record_statement_gap(ticker, fmp_p, _missing)
            print(f"  [FMP] {ticker}: partial statements ({fmp_p}) -- missing "
                  f"{', '.join(_missing)}; not cached")
    income, balance, cashflow, ratios = _stmts

    bal_by_date = {r["date"]: r for r in balance  if "date" in r}
    cf_by_date  = {r["date"]: r for r in cashflow if "date" in r}
    rt_by_date  = {r["date"]: r for r in ratios   if "date" in r}

    _ALL_MAPS = {**_INCOME_MAP, **_BALANCE_MAP, **_CASHFLOW_MAP, **_RATIOS_MAP}

    result: list[LineItem] = []

    for inc in income:
        date = inc.get("date", "")
        if not date or date > end_date:
            continue

        # The income statement is authoritative for its own lines and is
        # therefore merged LAST.
        #
        # The cash flow statement also carries `netIncome` and
        # `depreciationAndAmortization`, and for several issuers those are
        # NOT the income-statement figures. With income merged first they
        # were silently overwritten: DBS FY2024 net income became
        # S$12,884mn (pre-tax profit) instead of S$11,289mn, and OCBC was
        # out by 20.7%. That figure feeds EPS, ROE and hence the bank GGM
        # target P/B, so the error reached the target price. Singapore and
        # Hong Kong banks and REITs were worst affected; US large caps
        # happened to agree on both statements and looked fine.
        merged = {
            **cf_by_date.get(date, {}),
            **bal_by_date.get(date, {}),
            **rt_by_date.get(date, {}),
            **inc,
        }

        # Translate camelCase → snake_case
        snake: dict = {}
        for fmp_key, our_key in _ALL_MAPS.items():
            val = _safe_float(merged.get(fmp_key))
            if val is not None and our_key not in snake:
                snake[our_key] = val

        # Derived: gross_margin from grossProfit / revenue
        if "gross_margin" not in snake:
            gp = _safe_float(merged.get("grossProfit"))
            rev = snake.get("revenue") or _safe_float(merged.get("revenue"))
            if gp and rev and rev != 0:
                snake["gross_margin"] = gp / rev

        # Derived: net_debt fallback
        if "net_debt" not in snake:
            td = snake.get("total_debt")
            cash = snake.get("cash_and_equivalents")
            if td is not None and cash is not None:
                snake["net_debt"] = td - cash

        # Derived: total_equity alias for shareholders_equity.
        # CRITICAL — without this, _extract_annual_series in dcf_agent reads
        # `total_equity` via getattr and gets None (FMP populates
        # shareholders_equity only via _BALANCE_MAP). That silently broke the
        # Tier 2 bank 2-stage Residual Income model (returns None when equity
        # is None → blend empty → dcf_range empty → save_run skipped → JPM /
        # any bank never persists → "portfolio manager did not print"
        # symptom). Several legacy agents (Munger, Pabrai, Fisher, Druckenmiller)
        # read shareholders_equity, so we keep that key AND propagate to
        # total_equity for the bank/REIT paths.
        if "shareholders_equity" in snake and "total_equity" not in snake:
            snake["total_equity"] = snake["shareholders_equity"]

        # Derived: invested_capital = total_debt + total_equity − cash.
        # FMP exposes this in /stable/key-metrics which search_line_items
        # doesn't fetch (only 4 endpoints: income, balance, cashflow, ratios).
        # Deriving here keeps ROIC vs WACC + LBO method branches working
        # without an extra round trip.
        if "invested_capital" not in snake:
            td   = snake.get("total_debt")
            eq   = snake.get("total_equity") or snake.get("shareholders_equity")
            cash = snake.get("cash_and_equivalents") or 0
            if td is not None and eq is not None:
                snake["invested_capital"] = td + eq - cash

        # Derived: book_value_per_share from ratios if not present
        # (already handled by _RATIOS_MAP → "bookValuePerShare")
        # FMP's bookValuePerShare is TOTAL equity (incl. minority interest) per share; a shareholder's book is the
        # parent's. Restated on shareholders' equity (audit 2026-11-25 HK/SG): Ping An CNY 78.23 -> 55.27, its
        # P/BV leg 41% high on Ping An Bank's outside holders. FMP totalEquity = totalStockholdersEquity + minority.
        _bv, _se, _mi = snake.get("book_value_per_share"), snake.get("shareholders_equity"), snake.get("minority_interest")
        if (isinstance(_bv, (int, float)) and _bv > 0 and isinstance(_se, (int, float)) and _se > 0
                and isinstance(_mi, (int, float)) and _mi > 0):
            snake["book_value_per_share"] = float(_bv) * float(_se) / (float(_se) + float(_mi))

        item_fields: dict = {
            "ticker":        ticker,
            "report_period": date,
            "period":        merged.get("period", fmp_p),
            "currency":      merged.get("reportedCurrency", "USD"),
        }
        for field in line_items:
            if field in snake:
                item_fields[field] = snake[field]

        try:
            result.append(LineItem(**item_fields))
        except Exception:
            continue

        if len(result) >= limit:
            break

    return result


# ── 4. Insider Trades ─────────────────────────────────────────────────────────

# ── HK/SG coverage gaps ───────────────────────────────────────────────────────
# FMP serves HKEX and SGX well for profile, quote, the three statements,
# key-metrics, ratios, prices and analyst estimates. It has NO rows for these
# five datasets on either venue -- verified live against /stable on an Ultimate
# key with AAPL as the control, so it is dataset coverage, not plan gating:
#
#     news/stock · insider-trading/search · insider-trading/statistics
#     price-target-consensus · revenue product + geographic segmentation
#
# Insider is SEC Form 4 by construction, so HK/SG will never appear in it.
#
# Scope note: company news and insider TRADES are excluded on purpose. They
# have legacy HK/SG branches (src/tools/{hk,sg}/news.py and insider_trades.py)
# that return real rows, so flagging them would be false. Only the datasets with
# no provider at all are noted:
#
#     insider statistics · price-target consensus
#     revenue product + geographic segmentation
#
# Those return empty for HK/SG by design. Without a word of explanation that
# looks like a bug, so each notes itself once per market.
#
# CAUTION if FMP news is ever revisited: /stable/news/stock silently IGNORES a
# `symbol=` (singular) param and returns an unfiltered US feed -- U96.SI,
# 0700.HK and even a nonsense ZZZZ.XX all returned identical AAPL articles. The
# real filter is `symbols=` (plural), which correctly returns 0 for HK/SG. Do
# not "fix" an empty result by switching to the singular param; that silently
# attaches Apple headlines to Asian stocks.
_UNCOVERED_LOGGED: set[tuple[str, str]] = set()


def _note_uncovered(dataset: str, ticker: str) -> None:
    """Log once per (dataset, market) that FMP has no HK/SG data for it."""
    try:
        market = detect_market(ticker)
    except Exception:
        return
    if not market:
        return  # US — covered, nothing to say
    key = (dataset, market)
    if key in _UNCOVERED_LOGGED:
        return
    _UNCOVERED_LOGGED.add(key)
    # print(), not logging: this module reports through print throughout (the
    # "[FMP] ..." lines), and there is no logger bound here.
    print(
        f"  [coverage] {market.upper()}: FMP has no {dataset} data for this "
        f"venue (e.g. {ticker}) - empty result is by design, not a failure"
    )


def get_insider_trades(
    ticker: str,
    end_date: str,
    start_date: str | None = None,
    limit: int = 1000,
    api_key: str = None,
) -> list[InsiderTrade]:
    """
    Insider trades from FMP.
    Endpoint: /stable/insider-trading/search?symbol=TICKER&page=N&limit=100
    Requires FMP Ultimate plan ($149/mo). Returns empty list on lower tiers (403).
    The pipeline degrades gracefully — value trap agent still runs on remaining
    4 indicators when insider data is unavailable.

    Date filtering: /stable/insider-trading/search has no date range query params.
    Filtering is applied client-side after fetching each page.
    Pagination stops early once transactions fall before start_date.
    """
    # ── HK routing ────────────────────────────────────────────────────────
    # NOT routed to FMP: /insider-trading/search returns empty for HK and SG
    # even on global coverage (verified 2026-08-27) — it is a US SEC Form 4
    # feed. AKShare/legacy stays primary here.
    if is_hk_ticker(ticker):
        from src.tools.hk import get_hk_insider_trades
        canonical = to_canonical(ticker)
        cache_key = f"hk_insider_{canonical}_{start_date or 'none'}_{end_date}_{limit}"
        if cached := _cache.get_insider_trades(cache_key):
            return [InsiderTrade(**t) for t in cached]
        result = get_hk_insider_trades(canonical, end_date, start_date, limit)
        if result:
            _cache.set_insider_trades(cache_key, [t.model_dump() for t in result])
        return result
    # ── SG routing ────────────────────────────────────────────────────────
    if is_sg_ticker(ticker):
        from src.tools.sg import get_sg_insider_trades
        canonical = _sg_canonical(ticker)
        raw = get_sg_insider_trades(canonical, start_date or "", end_date, limit)
        if not raw:
            return []
        # Fill missing InsiderTrade fields with None defaults
        result = []
        for t in raw:
            trade = {f: None for f in InsiderTrade.model_fields}
            trade.update(t)
            trade.setdefault("filing_date", t.get("transaction_date", ""))
            try:
                result.append(InsiderTrade(**trade))
            except Exception:
                pass
        return result
    # ── US / FMP path ─────────────────────────────────────────────────────
    cache_key = f"fmp_insider_{ticker}_{start_date or 'none'}_{end_date}_{limit}"
    if cached := _cache.get_insider_trades(cache_key):
        return [InsiderTrade(**t) for t in cached]

    all_trades: list[InsiderTrade] = []
    page = 0

    while len(all_trades) < limit:
        # uncap=True — paid endpoint, needs up to 100 records per page
        params: dict = {"symbol": ticker, "page": page, "limit": 100}
        data = _fmp_get(f"{_STABLE}/insider-trading/search", params, api_key, uncap=True)
        if not data or not isinstance(data, list):
            break

        passed_start = False
        for row in data:
            # Only open-market discretionary transactions carry signal.
            # Exclude awards (A-Award), exemptions (M-Exempt), tax withholding
            # (F-InKindConsideration), gifts (G-Gift), and other non-market types.
            tx_type = row.get("transactionType", "")
            if tx_type and tx_type not in ("P-Purchase", "S-Sale"):
                continue

            # Stable API field (corrected from v4 typo acquistionOrDisposition)
            acq = row.get("acquisitionOrDisposition", "A")
            shares = _safe_float(row.get("securitiesTransacted")) or 0.0
            if acq == "D":
                shares = -abs(shares)

            price_val   = _safe_float(row.get("price")) or 0.0
            owned_after  = _safe_float(row.get("securitiesOwned"))
            owned_before = (owned_after - shares) if owned_after is not None else None

            owner_type  = row.get("typeOfOwner", "") or ""
            filing_date = (row.get("filingDate") or end_date or "")[:10]
            trans_date  = (row.get("transactionDate") or "")[:10]

            # Client-side date filtering
            if end_date and trans_date and trans_date > end_date:
                continue
            if start_date and trans_date and trans_date < start_date:
                # Results are ordered newest-first; once we're before start_date
                # all remaining rows on this and further pages are also too old
                passed_start = True
                break

            try:
                all_trades.append(InsiderTrade(
                    ticker=row.get("symbol", ticker),
                    issuer=row.get("issuerName"),
                    name=row.get("reportingName"),
                    title=owner_type or None,
                    is_board_director=any(
                        kw in owner_type.lower() for kw in ("director", "board")
                    ),
                    transaction_date=trans_date or None,
                    transaction_shares=shares,
                    transaction_price_per_share=price_val or None,
                    transaction_value=abs(shares) * price_val if (shares and price_val) else None,
                    shares_owned_before_transaction=owned_before,
                    shares_owned_after_transaction=owned_after,
                    security_title=row.get("securityName"),
                    filing_date=filing_date,
                ))
            except Exception:
                continue

        if passed_start or len(data) < 100:
            break
        page += 1

    if all_trades:
        _cache.set_insider_trades(cache_key, [t.model_dump() for t in all_trades])
    return all_trades[:limit]


def get_insider_statistics(
    ticker: str,
    api_key: str = None,
) -> dict:
    """
    Aggregated insider trade statistics from FMP.
    Endpoint: /stable/insider-trading/statistics?symbol=TICKER
    Returns quarterly buy/sell counts, ratios, and totals.
    Used as a supplementary signal in the value trap agent.
    Returns the most recent quarter (index 0), or {} on failure.
    """
    _note_uncovered("insider statistics", ticker)
    data = _fmp_get(
        f"{_STABLE}/insider-trading/statistics",
        {"symbol": ticker},
        api_key,
        uncap=True,
    )
    if not data or not isinstance(data, list):
        return {}
    return data[0] if data else {}


# ── 5. Economic Indicators ────────────────────────────────────────────────────

def get_economic_indicator(
    name: str,
    from_date: str,
    to_date: str,
    api_key: str = None,
) -> list[dict]:
    """
    Single economic indicator time series from FMP.
    Endpoint: /stable/economic-indicators?name=NAME&from=DATE&to=DATE
    Returns list of {name, date, value} dicts sorted most-recent-first.
    Max 90-day date range per request (matches the pipeline's 90-day window).

    Useful names:
      federalFunds, inflationRate, CPI, unemploymentRate, initialClaims,
      consumerSentiment, retailMoneyFunds, smoothedUSRecessionProbabilities,
      retailSales, durableGoods, totalNonfarmPayroll, tradeBalanceGoodsAndServices,
      industrialProductionTotalIndex, totalVehicleSales
    """
    data = _fmp_get(
        f"{_STABLE}/economic-indicators",
        {"name": name, "from": from_date, "to": to_date},
        api_key,
        uncap=True,   # no 'limit' param on this endpoint; uncap is a no-op but signals intent
    )
    if not data or not isinstance(data, list):
        return []
    return sorted(data, key=lambda x: x.get("date", ""), reverse=True)


# ── 6. Treasury Rates ─────────────────────────────────────────────────────────

def get_treasury_rates(
    from_date: str,
    to_date: str,
    api_key: str = None,
) -> list[dict]:
    """
    Treasury yield curve rates from FMP.
    Endpoint: /stable/treasury-rates?from=DATE&to=DATE
    Returns list of {date, month1, month2, month3, month6,
                      year1, year2, year3, year5, year7, year10, year20, year30}
    sorted most-recent-first. Max 90-day date range per request.

    Key signals:
      year2 vs year10 spread → yield curve inversion (< -0.25% = recession signal)
      month3               → short-end rate level (tracks Fed policy)
    """
    data = _fmp_get(
        f"{_STABLE}/treasury-rates",
        {"from": from_date, "to": to_date},
        api_key,
        uncap=True,
    )
    if not data or not isinstance(data, list):
        return []
    return sorted(data, key=lambda x: x.get("date", ""), reverse=True)


def _full_timestamp(raw: str | None) -> str | None:
    """"YYYY-MM-DD HH:MM:SS" from a provider timestamp, or None.

    Providers truncate to a date at the CompanyNews boundary because the
    sentiment agent compares `date` as "YYYY-MM-DD". A news feed needs the
    minute to order items published on the same day, so the full value is
    carried separately in `published_at`.
    """
    s = (raw or "").strip()
    if not s:
        return None
    from datetime import datetime as _dt
    for fmt in ("%Y-%m-%d %H:%M:%S", "%Y-%m-%dT%H:%M:%SZ", "%Y-%m-%dT%H:%M:%S",
                "%Y-%m-%d %H:%M"):
        try:
            return _dt.strptime(s, fmt).strftime("%Y-%m-%d %H:%M:%S")
        except ValueError:
            continue
    try:
        return (_dt.fromisoformat(s.replace("Z", "+00:00"))
                .strftime("%Y-%m-%d %H:%M:%S"))
    except ValueError:
        return None


# ── 7. Company News ───────────────────────────────────────────────────────────

def get_company_news(
    ticker: str,
    end_date: str,
    start_date: str | None = None,
    limit: int = 1000,
    api_key: str = None,
) -> list[CompanyNews]:
    """
    Ticker news from FMP stable/news/stock.
    NOTE: Requires FMP Starter plan ($22/mo). Returns empty on free tier.
    Macro regime falls back to LLM default when news is unavailable.
    """
    # ── HK routing ────────────────────────────────────────────────────────
    # NOT routed to FMP: /news/stock returns empty for HK and SG (verified
    # 2026-08-27). AKShare (HK) / yfinance (SG) remain the only news sources.
    if is_hk_ticker(ticker):
        from src.tools.hk import get_hk_company_news
        canonical = to_canonical(ticker)
        cache_key = f"hk_news_{canonical}_{start_date or 'none'}_{end_date}_{limit}"
        if cached := _cache.get_company_news(cache_key):
            return [CompanyNews(**n) for n in cached]
        result = get_hk_company_news(canonical, end_date, start_date, limit)
        if result:
            _cache.set_company_news(cache_key, [n.model_dump() for n in result])
        return result
    # ── SG routing ────────────────────────────────────────────────────────
    if is_sg_ticker(ticker):
        from src.tools.sg import get_sg_company_news
        canonical = _sg_canonical(ticker)
        raw = get_sg_company_news(canonical, start_date or "", end_date, limit)
        if not raw:
            return []
        result = []
        for n in raw:
            entry = {f: None for f in CompanyNews.model_fields}
            entry.update(n)
            try:
                result.append(CompanyNews(**entry))
            except Exception:
                pass
        return result
    # ── US / FMP path ─────────────────────────────────────────────────────
    cache_key = f"fmp_news_{ticker}_{start_date or 'none'}_{end_date}_{limit}"
    if cached := _cache.get_company_news(cache_key):
        return [CompanyNews(**n) for n in cached]

    all_news: list[CompanyNews] = []
    page = 0
    per_page = min(limit, 50)

    while len(all_news) < limit:
        params: dict = {
            "symbols": ticker,
            "limit": per_page,
            "page": page,
        }
        if end_date:
            params["publishedBefore"] = f"{end_date}T23:59:59"
        if start_date:
            params["publishedAfter"] = f"{start_date}T00:00:00"

        data = _fmp_get(f"{_STABLE}/news/stock", params, api_key)
        if not data or not isinstance(data, list):
            break

        for row in data:
            raw_date = row.get("publishedDate", "") or row.get("date", "") or ""
            date_str = raw_date[:10] if raw_date else end_date
            # Keep the minute too: `date` is date-only by contract (see
            # CompanyNews), but a feed cannot order a day's items without it.
            full_ts = _full_timestamp(raw_date)
            try:
                all_news.append(CompanyNews(
                    ticker=row.get("symbol", ticker),
                    title=row.get("title", ""),
                    author=row.get("author") or "",
                    source=row.get("site", "") or row.get("source", ""),
                    date=date_str,
                    url=row.get("url", ""),
                    sentiment=None,
                    published_at=full_ts,
                ))
            except Exception:
                continue

        if len(data) < per_page:
            break
        page += 1

    if all_news:
        _cache.set_company_news(cache_key, [n.model_dump() for n in all_news])
    return all_news[:limit]


def get_press_releases(
    ticker: str,
    end_date: str,
    start_date: str | None = None,
    limit: int = 20,
    api_key: str | None = None,
) -> list[CompanyNews]:
    """
    Press releases from FMP stable/news/press-releases.
    NOTE: Requires FMP Starter plan ($22/mo). Returns empty on free tier.
    Official company-authored releases carry higher signal weight in sentiment scoring.
    """
    # ── HK routing — use HKEXnews announcements as press releases ──────────
    if is_hk_ticker(ticker):
        try:
            from src.tools.hkex_news_api import search_hkex_announcements
            canonical = to_canonical(ticker)
            raw = search_hkex_announcements(
                canonical.replace(".HK", ""),
                max_results=limit,
            )
            return [
                CompanyNews(
                    ticker=canonical,
                    title=r.get("title", "")[:200],
                    author="",
                    source="HKEXnews",
                    date=r.get("date", "")[:10].replace("/", "-"),
                    url=r.get("url", ""),
                    sentiment=None,
                )
                for r in raw
            ]
        except Exception:
            return []
    # ── SG routing — SGX announcements handled by Qwen deep research web search
    # SGX API (api.sgx.com/announcements/v1.1/) requires auth token only
    # available from the SGX Angular SPA. Press releases for SG tickers are
    # discovered automatically by Qwen during deep research Phase 3.
    if is_sg_ticker(ticker):
        return []
    cache_key = f"fmp_press_{ticker}_{start_date or 'none'}_{end_date}_{limit}"
    if cached := _cache.get_company_news(cache_key):
        return [CompanyNews(**n) for n in cached]

    params: dict = {
        "symbols": ticker,
        "limit": min(limit, 250),
        "page": 0,
    }
    if end_date:
        params["publishedBefore"] = f"{end_date}T23:59:59"
    if start_date:
        params["publishedAfter"] = f"{start_date}T00:00:00"

    data = _fmp_get(f"{_STABLE}/news/press-releases", params, api_key)
    if not data or not isinstance(data, list):
        return []

    releases: list[CompanyNews] = []
    for row in data:
        raw_date = row.get("publishedDate", "") or row.get("date", "") or ""
        date_str = raw_date[:10] if raw_date else end_date
        full_ts = _full_timestamp(raw_date)
        # Skip if outside requested window
        if date_str > end_date:
            continue
        if start_date and date_str < start_date:
            continue
        try:
            releases.append(CompanyNews(
                ticker=row.get("symbol", ticker),
                title=row.get("title", ""),
                author=row.get("author") or row.get("publisher") or "",
                source=row.get("site", "") or row.get("source", ""),
                date=date_str,
                url=row.get("url", ""),
                sentiment=None,
                published_at=full_ts,
            ))
        except Exception:
            continue

    if releases:
        _cache.set_company_news(cache_key, [r.model_dump() for r in releases])
    return releases[:limit]


# ── 6. Market Cap ─────────────────────────────────────────────────────────────

def get_market_cap(
    ticker: str,
    end_date: str,
    api_key: str = None,
) -> float | None:
    """Current or historical market cap from FMP."""
    # ── HK routing ────────────────────────────────────────────────────────
    # market_cap is a bare float, so relabel is a no-op; a zero/None reading
    # is treated as "not served" and falls through to the legacy provider.
    if is_hk_ticker(ticker) and not fmp_forced():
        served = try_fmp("hk", ticker,
                         lambda s: get_market_cap(s, end_date, api_key),
                         validate=lambda v: bool(v), relabel=False,
                         what="market cap")
        if served is not None:
            return served
        from src.tools.hk import get_hk_market_cap
        return get_hk_market_cap(to_canonical(ticker), end_date)
    # ── SG routing ────────────────────────────────────────────────────────
    if is_sg_ticker(ticker) and not fmp_forced():
        served = try_fmp("sg", ticker,
                         lambda s: get_market_cap(s, end_date, api_key),
                         validate=lambda v: bool(v), relabel=False,
                         what="market cap")
        if served is not None:
            return served
        from src.tools.sg import get_sg_market_cap
        return get_sg_market_cap(_sg_canonical(ticker))
    # ── US / FMP path ─────────────────────────────────────────────────────
    today = datetime.datetime.now().strftime("%Y-%m-%d")

    if end_date >= today:
        data = _fmp_get(f"{_STABLE}/market-capitalization", {"symbol": ticker}, api_key)
        if data and isinstance(data, list) and data:
            return _safe_float(data[0].get("marketCap"))

    # Historical
    data = _fmp_get(
        f"{_STABLE}/historical-market-capitalization",
        {"symbol": ticker, "limit": 5, "to": end_date},
        api_key,
    )
    if data and isinstance(data, list):
        for row in data:
            if row.get("date", "") <= end_date:
                v = _safe_float(row.get("marketCap"))
                if v:
                    return v

    # Fallback: derive from financial metrics
    metrics = get_financial_metrics(ticker, end_date, api_key=api_key)
    if metrics and metrics[0].market_cap:
        return metrics[0].market_cap

    return None


# ── 8. Analyst Consensus Estimates ────────────────────────────────────────────

def get_analyst_estimates(
    ticker: str,
    end_date: str,
    period: str = "annual",
    limit: int = 3,
    api_key: str = None,
) -> list[AnalystEstimates]:
    """
    Forward analyst consensus estimates from FMP /stable/analyst-estimates.

    Returns fiscal-year estimates whose period_end is AFTER end_date — i.e.,
    genuinely forward-looking from the analysis date. For backtesting runs this
    means estimates for years that hadn't closed yet as of end_date, which is the
    correct interpretation (we can't see consensus that post-dates our end_date).

    FMP plan requirement: Basic ($29/mo) or higher.
    On free tier FMP returns 402/403 → _fmp_get returns None → this returns [].
    The DCF agent handles [] by falling back to historical-average growth rates.

    limit=3 returns the next 3 fiscal years of estimates (Y+1, Y+2, Y+3).
    Y+1 (nearest year) is the primary anchor for the DCF base-case growth rate.
    """
    # ── HK / SG routing ───────────────────────────────────────────────────
    # Global coverage added these (verified 2026-08-27: 0700.HK returns FY30
    # revenue estimates, D05.SI FY29). Empty response still falls through to
    # the historical [] rather than erroring.
    if is_hk_ticker(ticker) and not fmp_forced():
        served = try_fmp("hk", ticker,
                         lambda s: get_analyst_estimates(s, end_date, period, limit, api_key),
                         what="analyst estimates")
        return served if served is not None else []
    if is_sg_ticker(ticker) and not fmp_forced():
        served = try_fmp("sg", ticker,
                         lambda s: get_analyst_estimates(s, end_date, period, limit, api_key),
                         what="analyst estimates")
        return served if served is not None else []
    cache_key = f"fmp_estimates_{ticker}_{end_date}_{_fmp_period(period)}_{limit}"
    if cached := _cache.get_analyst_estimates(cache_key):
        return [AnalystEstimates(**e) for e in cached]

    data = _fmp_get(
        f"{_STABLE}/analyst-estimates",
        {"symbol": ticker, "period": _fmp_period(period), "limit": limit},
        api_key,
    )
    if not data or not isinstance(data, list):
        return []

    # FMP renamed fields in the /stable/analyst-estimates response at some point:
    # legacy  → "estimatedRevenueAvg", "numberAnalystEstimatedRevenue", etc.
    # current → "revenueAvg",          "numAnalystsRevenue",            etc.
    # Accept either by checking both keys per field. _pick() returns the first
    # non-None value.
    def _pick(row: dict, *keys):
        for k in keys:
            v = row.get(k)
            if v is not None:
                return v
        return None

    estimates: list[AnalystEstimates] = []
    for row in data:
        period_end = (row.get("date") or "")[:10]
        # Only include estimates for fiscal years that are forward of end_date
        if not period_end or period_end <= end_date:
            continue
        try:
            rev_count = _pick(row, "numAnalystsRevenue", "numberAnalystEstimatedRevenue")
            eps_count = _pick(row, "numAnalystsEps",     "numberAnalystsEstimatedEps")
            estimates.append(AnalystEstimates(
                ticker=row.get("symbol", ticker),
                period_end=period_end,
                # Revenue band
                revenue_avg  = _safe_float(_pick(row, "revenueAvg",  "estimatedRevenueAvg")),
                revenue_low  = _safe_float(_pick(row, "revenueLow",  "estimatedRevenueLow")),
                revenue_high = _safe_float(_pick(row, "revenueHigh", "estimatedRevenueHigh")),
                # EBITDA band
                ebitda_avg   = _safe_float(_pick(row, "ebitdaAvg",   "estimatedEbitdaAvg")),
                ebitda_low   = _safe_float(_pick(row, "ebitdaLow",   "estimatedEbitdaLow")),
                ebitda_high  = _safe_float(_pick(row, "ebitdaHigh",  "estimatedEbitdaHigh")),
                # EBIT band
                ebit_avg     = _safe_float(_pick(row, "ebitAvg",     "estimatedEbitAvg")),
                ebit_low     = _safe_float(_pick(row, "ebitLow",     "estimatedEbitLow")),
                ebit_high    = _safe_float(_pick(row, "ebitHigh",    "estimatedEbitHigh")),
                # Net income band
                net_income_avg  = _safe_float(_pick(row, "netIncomeAvg",  "estimatedNetIncomeAvg")),
                net_income_low  = _safe_float(_pick(row, "netIncomeLow",  "estimatedNetIncomeLow")),
                net_income_high = _safe_float(_pick(row, "netIncomeHigh", "estimatedNetIncomeHigh")),
                # EPS band
                eps_avg      = _safe_float(_pick(row, "epsAvg",  "estimatedEpsAvg")),
                eps_low      = _safe_float(_pick(row, "epsLow",  "estimatedEpsLow")),
                eps_high     = _safe_float(_pick(row, "epsHigh", "estimatedEpsHigh")),
                analyst_count_revenue=int(rev_count) if rev_count is not None else None,
                analyst_count_eps=int(eps_count) if eps_count is not None else None,
            ))
        except Exception:
            continue

    # Sort ascending by period_end so estimates[0] is always the nearest fiscal year
    estimates.sort(key=lambda e: e.period_end)

    if estimates:
        _cache.set_analyst_estimates(cache_key, [e.model_dump() for e in estimates])
    return estimates


# ── 8a. Price Target Consensus (analyst Wall Street consensus) ───────────────

def get_price_target_consensus(
    ticker: str,
    api_key: str = None,
) -> "dict | None":
    """
    Wall Street consensus 12-month price target from FMP /stable/price-target-consensus.

    Returns dict {"high": float, "low": float, "consensus": float, "median": float}
    or None on missing data / non-US ticker / API failure.

    Used by dcf_agent to surface a `vs_consensus_pct` field in dcf_range so the
    frontend can show "model PT $289 vs consensus $413 (-30%)" without LLM
    extraction from research text.

    FMP plan: free tier exposes consensus PT (verified 2026-04-25).
    HK/SG tickers: not available — returns None.
    """
    _note_uncovered("price-target consensus", ticker)
    # price-target-consensus is empty for HK and SG even on global coverage
    # (verified 2026-08-27) — grades-consensus exists for some HK names but
    # carries no price target, so there is nothing to return here.
    if is_hk_ticker(ticker) or is_sg_ticker(ticker):
        return None
    data = _fmp_get(
        f"{_STABLE}/price-target-consensus",
        {"symbol": ticker},
        api_key,
    )
    if not data or not isinstance(data, list) or not data:
        return None
    row = data[0]
    try:
        return {
            "high":      _safe_float(row.get("targetHigh")),
            "low":       _safe_float(row.get("targetLow")),
            "consensus": _safe_float(row.get("targetConsensus")),
            "median":    _safe_float(row.get("targetMedian")),
        }
    except Exception:
        return None


# ── 9. Revenue Segmentation (product + geographic) ───────────────────────────

def _fetch_revenue_segmentation(
    endpoint: str,
    ticker: str,
    end_date: str,
    period: str,
    api_key: str | None,
) -> list[dict]:
    """Shared core for FMP /stable/revenue-{product,geographic}-segmentation.

    Returns list of yearly-sorted (ascending) dicts:
        [{"period_end": "YYYY-MM-DD",
          "fiscal_year": int | None,
          "reported_currency": str | None,
          "segments": {segment_name: revenue, ...}}, ...]

    Only records with period_end ≤ ``end_date`` are kept (so backtests are
    point-in-time correct). Always returns [] on failure — caller must treat
    emptiness as "no segment data available".
    """
    # Still empty under global coverage: revenue-product-segmentation and
    # revenue-geographic-segmentation both return [] for HK and SG (verified
    # 2026-08-27). SOTP for these names relies on the extractor, not FMP.
    if is_hk_ticker(ticker):
        return []
    if is_sg_ticker(ticker):
        return []

    data = _fmp_get(
        f"{_STABLE}/{endpoint}",
        {"symbol": ticker, "period": _fmp_period(period)},
        api_key,
    )
    if not data or not isinstance(data, list):
        return []

    out: list[dict] = []
    for row in data:
        period_end = (row.get("date") or "")[:10]
        if not period_end or period_end > end_date:
            continue
        # FMP structure: segments live in a nested "data" dict
        seg_raw = row.get("data")
        if not isinstance(seg_raw, dict):
            # Fallback: treat any numeric top-level keys as segments
            reserved = {"symbol", "fiscalYear", "period", "reportedCurrency",
                        "date", "cik", "acceptedDate"}
            seg_raw = {k: v for k, v in row.items()
                       if k not in reserved and isinstance(v, (int, float))}
        # Coerce values to floats and drop None / non-numeric
        segments = {}
        for name, val in seg_raw.items():
            try:
                fv = float(val)
                if fv > 0:
                    segments[str(name)] = fv
            except (TypeError, ValueError):
                continue
        if not segments:
            continue
        out.append({
            "period_end":        period_end,
            "fiscal_year":       row.get("fiscalYear"),
            "reported_currency": row.get("reportedCurrency"),
            "segments":          segments,
        })

    out.sort(key=lambda r: r["period_end"])
    return out


def get_revenue_product_segmentation(
    ticker: str,
    end_date: str,
    period: str = "annual",
    api_key: str | None = None,
) -> list[dict]:
    """Fetch product-segment revenue breakdown from FMP.

    Endpoint: /stable/revenue-product-segmentation
    Paid-tier endpoint on FMP; returns [] on 402/403.
    """
    _note_uncovered("product segmentation", ticker)
    return _fetch_revenue_segmentation(
        "revenue-product-segmentation", ticker, end_date, period, api_key,
    )


def get_revenue_geographic_segments(
    ticker: str,
    end_date: str,
    period: str = "annual",
    api_key: str | None = None,
) -> list[dict]:
    """Fetch geographic-segment revenue breakdown from FMP.

    Endpoint: /stable/revenue-geographic-segmentation
    (FMP renamed /stable/revenue-geographic-segments → /stable/revenue-geographic-segmentation
    to match the product-segmentation naming convention.)
    Paid-tier endpoint on FMP; returns [] on 402/403.
    """
    _note_uncovered("geographic segmentation", ticker)
    return _fetch_revenue_segmentation(
        "revenue-geographic-segmentation", ticker, end_date, period, api_key,
    )


# ── Tavily Web Intelligence ───────────────────────────────────────────────────

def get_web_intelligence(
    ticker: str,
    sector: str,
    end_date: str,
    tavily_api_key: str | None = None,
) -> dict[str, str]:
    """
    Fetch real-time web intelligence for the Industry Specialist Agent (Phase 3).

    Makes 4 targeted Tavily searches and returns a dict with keys:
        company_news   — recent headlines and developments for this ticker
        ma_activity    — recent M&A deals and transaction multiples in the sector
        regulatory     — regulatory/policy developments affecting the sector
        competitive    — competitive landscape shifts and market share moves

    Returns {} on any failure (key not set, network error, quota exhausted).
    Results are cached per (ticker, sector, end_date) to avoid repeat calls.
    """
    api_key = tavily_api_key or os.environ.get("TAVILY_API_KEY")
    if not api_key:
        return {}

    _TAVILY_CACHE: dict = globals().setdefault("_TAVILY_CACHE", {})
    cache_key = f"{ticker}_{sector}_{end_date}"
    if cache_key in _TAVILY_CACHE:
        return _TAVILY_CACHE[cache_key]

    try:
        from tavily import TavilyClient
        client = TavilyClient(api_key=api_key)

        year = end_date[:4] if end_date else "2026"
        prev_year = str(int(year) - 1)

        queries = {
            "company_news": (
                f"{ticker} company earnings revenue guidance analyst upgrade downgrade "
                f"news {prev_year} {year}"
            ),
            "ma_activity": (
                f"{sector} industry M&A acquisitions mergers deals transaction multiples "
                f"EV EBITDA {prev_year} {year}"
            ),
            "regulatory": (
                f"{sector} industry regulatory policy legislation antitrust tariff "
                f"government risk {prev_year} {year}"
            ),
            "competitive": (
                f"{sector} industry competitive landscape market share leader disruption "
                f"pricing power {year}"
            ),
        }

        results: dict[str, str] = {}
        for key, query in queries.items():
            try:
                response = client.search(
                    query=query,
                    max_results=4,
                    search_depth="basic",
                )
                snippets = []
                for r in response.get("results", []):
                    title = r.get("title", "")
                    content = r.get("content", "")[:300]
                    url = r.get("url", "")
                    snippets.append(f"• {title}: {content} [{url}]")
                results[key] = "\n".join(snippets) if snippets else "No results found."
            except Exception:
                results[key] = "Search unavailable."

        _TAVILY_CACHE[cache_key] = results
        return results

    except ImportError:
        return {}
    except Exception:
        return {}


# ── 9. SEC EDGAR — Form 4 Insider Trades (free, no API key) ──────────────────
#
# Source: https://data.sec.gov/submissions/CIK##########.json
#   - Lists all recent filings (including Form 4) with accession numbers
# Source: https://www.sec.gov/Archives/edgar/data/{cik}/{accession}/{doc}
#   - Individual Form 4 XML files parsed for open-market buy/sell transactions
#
# Tier ordering in insider_activity_agent.py:
#   Tier 1: FMP /stable/insider-trading/search (Ultimate plan, $149/mo)
#   Tier 2: SEC EDGAR XML parsing (free, no auth)
#
# SEC rate-limit guideline: stay below 10 req/sec.  We sleep 0.12 s per request.
# User-Agent is mandatory per SEC policy.

import xml.etree.ElementTree as ET

_EDGAR_UA = "AI-Hedge-Fund-Research research@hedgefund.local"
_EDGAR_CIK_CACHE: dict[str, str] = {}   # ticker.upper() → CIK string (no leading zeros)
_EDGAR_SURPRISES_CACHE: dict[str, list] = {}  # cache key → earnings surprise rows


def _edgar_get(url: str) -> dict | list | None:
    """GET from SEC EDGAR with required User-Agent header.  No retries — EDGAR is reliable."""
    try:
        resp = requests.get(url, headers={"User-Agent": _EDGAR_UA}, timeout=15)
        if resp.status_code == 200:
            return resp.json()
        print(f"  [EDGAR] {resp.status_code} {url[:80]}")
        return None
    except Exception as exc:
        print(f"  [EDGAR] network error: {exc}")
        return None


def _get_cik(ticker: str) -> str | None:
    """
    Look up SEC CIK for a ticker symbol.
    Downloads the SEC company_tickers.json index (cached for the session).
    Returns the CIK as a plain string (no leading zeros), e.g. '320193' for AAPL.
    """
    ticker_up = ticker.upper()
    if ticker_up in _EDGAR_CIK_CACHE:
        return _EDGAR_CIK_CACHE[ticker_up]

    data = _edgar_get("https://www.sec.gov/files/company_tickers.json")
    if not isinstance(data, dict):
        return None

    # Populate the whole cache from this one call
    for entry in data.values():
        t = (entry.get("ticker") or "").upper()
        c = str(entry.get("cik_str", ""))
        if t and c:
            _EDGAR_CIK_CACHE[t] = c

    return _EDGAR_CIK_CACHE.get(ticker_up)


def _parse_form4_xml(xml_text: str, ticker: str, filing_date: str) -> list[InsiderTrade]:
    """
    Parse a single Form 4 XML file and return open-market buy (P) and sell (S)
    transactions as InsiderTrade objects.  Grants (A), tax withholding (F),
    gifts (G), and option exercises (M) are excluded.
    """
    try:
        root = ET.fromstring(xml_text)
    except ET.ParseError:
        return []

    owner_name  = (root.findtext(".//rptOwnerName")  or "").strip()
    owner_title = (root.findtext(".//officerTitle")   or "").strip()
    is_director = root.findtext(".//isDirector") == "1"

    trades: list[InsiderTrade] = []
    for txn in root.findall(".//nonDerivativeTransaction"):
        code = (txn.findtext(".//transactionCode") or "").strip()
        if code not in ("P", "S"):
            continue
        try:
            txn_date    = (txn.findtext(".//transactionDate/value") or filing_date)[:10]
            shares_raw  = txn.findtext(".//transactionShares/value")
            price_raw   = txn.findtext(".//transactionPricePerShare/value")
            post_raw    = txn.findtext(".//sharesOwnedFollowingTransaction/value")

            shares = float(shares_raw) if shares_raw else 0.0
            if shares == 0:
                continue
            price  = float(price_raw) if price_raw else None
            value  = shares * price   if price    else None
            post   = float(post_raw)  if post_raw else None

            # transaction_shares: positive = buy (P), negative = sell (S)
            # transaction_value:  always unsigned (abs), matching FMP adapter convention.
            # The insider_activity_agent reads is_buy from sign of shares and applies
            # its own sign to value — so value must always be positive here.
            signed_shares = shares if code == "P" else -shares

            trades.append(InsiderTrade(
                ticker=ticker,
                issuer=ticker,
                name=owner_name,
                title=owner_title or None,
                is_board_director=is_director,
                transaction_date=txn_date,
                transaction_shares=signed_shares,
                transaction_price_per_share=price,
                transaction_value=value,   # always positive — sign is in transaction_shares
                shares_owned_before_transaction=None,
                shares_owned_after_transaction=post,
                security_title="Common Stock",
                filing_date=filing_date,
            ))
        except (ValueError, TypeError):
            continue

    return trades


def get_insider_trades_edgar(
    ticker: str,
    start_date: str,
    end_date: str,
    max_filings: int = 40,
) -> list[InsiderTrade]:
    """
    Fetch Form 4 insider trades from SEC EDGAR at no cost (no API key required).

    Flow:
      1. Look up CIK via company_tickers.json
      2. GET submissions/CIK##########.json to retrieve recent Form 4 filing list
      3. For each Form 4 in the date range, fetch + parse the XML
      4. Return InsiderTrade objects (same schema as FMP adapter)

    Falls back to [] if CIK lookup fails or no filings are found in range.
    """
    cache_key = f"edgar_form4_{ticker}_{start_date}_{end_date}"
    if cached := _cache.get_insider_trades(cache_key):
        return [InsiderTrade(**t) for t in cached]

    cik = _get_cik(ticker)
    if not cik:
        print(f"  [EDGAR] CIK not found for {ticker}")
        return []

    cik_padded = cik.zfill(10)
    subs = _edgar_get(f"https://data.sec.gov/submissions/CIK{cik_padded}.json")
    if not isinstance(subs, dict):
        return []

    recent   = subs.get("filings", {}).get("recent", {})
    forms    = recent.get("form", [])
    dates    = recent.get("filingDate", [])
    accnums  = recent.get("accessionNumber", [])
    pri_docs = recent.get("primaryDocument", [])

    # Collect Form 4 filings within the requested date window
    form4 = [
        {
            "date":      dates[i],
            "accession": accnums[i].replace("-", ""),
            "doc":       pri_docs[i],
        }
        for i, f in enumerate(forms)
        if f == "4" and i < len(dates) and start_date <= dates[i] <= end_date
    ][:max_filings]

    if not form4:
        print(f"  [EDGAR] No Form 4 filings for {ticker} in {start_date}–{end_date}")
        return []

    print(f"  [EDGAR] Parsing {len(form4)} Form 4 filing(s) for {ticker}")
    trades: list[InsiderTrade] = []
    for filing in form4:
        url = (
            f"https://www.sec.gov/Archives/edgar/data/{cik}/"
            f"{filing['accession']}/{filing['doc']}"
        )
        try:
            time.sleep(0.12)   # Stay well under SEC's 10 req/sec guideline
            resp = requests.get(url, headers={"User-Agent": _EDGAR_UA}, timeout=15)
            if resp.status_code != 200:
                continue
            trades.extend(_parse_form4_xml(resp.text, ticker, filing["date"]))
        except Exception:
            continue

    print(f"  [EDGAR] {ticker} — {len(trades)} open-market transaction(s) parsed")
    if trades:
        _cache.set_insider_trades(cache_key, [t.model_dump() for t in trades])
    return trades


# ── 9b. EDGAR Annual Filing Reference ─────────────────────────────────────────

# US states of incorporation — companies incorporated here are domestic 10-K filers.
_US_STATES = {
    "DE", "CA", "NY", "NV", "MA", "TX", "FL", "WA", "OH", "PA",
    "MD", "IL", "MN", "WI", "CO", "OR", "NJ", "GA", "NC", "VA",
    "AZ", "IN", "CT", "UT", "MO", "TN", "MI", "WY", "SC", "LA",
}

_EDGAR_FILING_CACHE: dict[str, dict] = {}   # ticker.upper() → filing ref dict


def get_edgar_filing_refs(ticker: str) -> dict:
    """
    Fetch the most recent substantial SEC filing for a ticker from EDGAR.

    Resolution order (most authoritative → best-available):
      Pass 1 — Annual reports:        20-F, 20-F/A  (foreign)  /  10-K, 10-K/A  (domestic)
      Pass 2 — Cross-form annual:     try the other family (20-F if 10-K failed, vice-versa)
      Pass 3 — Recent IPO/prospectus: F-1, F-1/A, S-1, S-1/A  (company filed an IPO but no
                                       annual yet — common for tickers <1 year post-listing)
      Pass 4 — Periodic reports:      6-K, 6-K/A, 10-Q, 10-Q/A  (last-resort interim filing)
      Pass 5 — CIK stub:              No filing found but CIK is known — return minimal ref
                                       so citations can still say "SEC EDGAR CIK XXXXXXXXXX"

    Returns a dict with:
        cik, company_name, filing_type, is_foreign,
        accession_number  (e.g. "0001234567-24-012345")  — may be None for stub
        filing_date       (e.g. "2024-04-30")
        period_of_report  (e.g. "2023-12-31")
        filing_url        (direct EDGAR archives link)
        viewer_url        (EDGAR filing browser URL)
        fiscal_year       (4-digit string)
        is_ipo_prospectus (True when only F-1/S-1 was found — no annual yet)
        is_stub           (True when only CIK is available — no filing found)

    Returns {} only if CIK not in SEC company_tickers.json or EDGAR is unreachable.
    """
    ticker_up = ticker.upper()
    if ticker_up in _EDGAR_FILING_CACHE:
        return _EDGAR_FILING_CACHE[ticker_up]

    cik = _get_cik(ticker)
    if not cik:
        _EDGAR_FILING_CACHE[ticker_up] = {}
        return {}

    cik_padded = cik.zfill(10)
    subs = _edgar_get(f"https://data.sec.gov/submissions/CIK{cik_padded}.json")
    if not isinstance(subs, dict):
        _EDGAR_FILING_CACHE[ticker_up] = {}
        return {}

    company_name = subs.get("name", ticker_up)

    # Determine filing type: foreign issuers file 20-F, domestic file 10-K.
    # stateOfIncorporation is a 2-letter US state abbreviation for domestic corps,
    # or a foreign country code (e.g. "X2" for China, "I0" for Ireland, "V8" for Cayman).
    state_of_inc = (subs.get("stateOfIncorporation") or "").upper()
    is_foreign = state_of_inc not in _US_STATES and state_of_inc != ""

    filings      = subs.get("filings", {}).get("recent", {})
    forms        = filings.get("form",            [])
    accessions   = filings.get("accessionNumber", [])
    filing_dates = filings.get("filingDate",      [])
    periods      = filings.get("reportDate",      [])

    def _find(form_types: tuple) -> tuple:
        """Return (form, accession, filing_date, period) for the first match."""
        for form, acc, fdate, period in zip(forms, accessions, filing_dates, periods):
            if form in form_types:
                return form, acc, fdate, period
        return None, None, None, None

    # ── Pass 1: preferred annual form ────────────────────────────────────────
    preferred = ("20-F", "20-F/A") if is_foreign else ("10-K", "10-K/A")
    form, accession, filing_date, period = _find(preferred)

    # ── Pass 2: cross-family annual (handles mis-classified domestic/foreign) ─
    if not form:
        cross = ("10-K", "10-K/A") if is_foreign else ("20-F", "20-F/A")
        form, accession, filing_date, period = _find(cross)

    is_ipo_prospectus = False
    is_stub = False

    # ── Pass 3: recent IPO — prospectus only, no annual filed yet ────────────
    if not form:
        form, accession, filing_date, period = _find(("F-1", "F-1/A", "F-3", "F-3/A",
                                                        "S-1", "S-1/A", "S-11", "S-11/A"))
        if form:
            is_ipo_prospectus = True
            print(
                f"  [EDGAR] {ticker_up}: only IPO prospectus found ({form}) "
                f"— no annual report yet (recent IPO)"
            )

    # ── Pass 4: interim / current reports (last resort before stub) ──────────
    if not form:
        form, accession, filing_date, period = _find(("6-K", "6-K/A", "10-Q", "10-Q/A",
                                                        "20-F/A", "NT 20-F", "NT 10-K"))
        if form:
            print(f"  [EDGAR] {ticker_up}: using interim/periodic report ({form}) as fallback")

    # ── Pass 5: CIK stub — company exists in EDGAR but no useful filing ───────
    if not form:
        is_stub = True
        ref = {
            "cik":              cik,
            "cik_padded":       cik_padded,
            "company_name":     company_name,
            "filing_type":      "20-F" if is_foreign else "10-K",
            "is_foreign":       is_foreign,
            "accession_number": None,
            "filing_date":      None,
            "period_of_report": None,
            "fiscal_year":      None,
            "filing_url":       None,
            "viewer_url": (
                f"https://www.sec.gov/cgi-bin/browse-edgar?action=getcompany"
                f"&CIK={cik_padded}&type=&dateb=&owner=include&count=10"
            ),
            "is_ipo_prospectus": False,
            "is_stub":           True,
        }
        _EDGAR_FILING_CACHE[ticker_up] = ref
        print(
            f"  [EDGAR] {ticker_up}: CIK={cik} found but no annual/periodic filing "
            f"— returning CIK stub for citation attribution"
        )
        return ref

    filing_type   = "20-F" if "20-F" in form else ("10-K" if "10-K" in form else form)
    accession_url = accession.replace("-", "")
    fiscal_year   = (period or "")[:4] or (filing_date or "")[:4] or "unknown"

    ref = {
        "cik":              cik,
        "cik_padded":       cik_padded,
        "company_name":     company_name,
        "filing_type":      filing_type,
        "is_foreign":       is_foreign,
        "accession_number": accession,
        "filing_date":      filing_date,
        "period_of_report": period,
        "fiscal_year":      fiscal_year,
        "filing_url": (
            f"https://www.sec.gov/Archives/edgar/data/{int(cik)}/{accession_url}/"
        ),
        "viewer_url": (
            f"https://www.sec.gov/cgi-bin/browse-edgar?action=getcompany"
            f"&CIK={cik_padded}&type={filing_type}&dateb=&owner=include&count=5"
        ),
        "is_ipo_prospectus": is_ipo_prospectus,
        "is_stub":           False,
    }
    _EDGAR_FILING_CACHE[ticker_up] = ref
    print(
        f"  [EDGAR] {ticker_up}: {filing_type} | acc={accession} | "
        f"filed={filing_date} | period={period} | foreign={is_foreign}"
        + (" [IPO prospectus]" if is_ipo_prospectus else "")
    )
    return ref


# ── 10. Earnings Surprises (FMP free tier) ────────────────────────────────────

def get_earnings_surprises(
    ticker: str,
    end_date: str,
    limit: int = 8,
    api_key: str = None,
) -> list[dict]:
    """
    Earnings beat/miss history from FMP /stable/earnings.
    (FMP renamed /stable/earnings-surprises → /stable/earnings; new payload
    uses epsActual / epsEstimated field names and additionally returns
    revenueActual / revenueEstimated for revenue beats.)

    Returns a list of dicts (newest first):
        date, eps_actual, eps_estimated, surprise_pct, beat (bool)
    """
    # ── HK / SG routing ───────────────────────────────────────────────────
    # Global coverage added /earnings for both markets (verified 2026-08-27).
    if is_hk_ticker(ticker) and not fmp_forced():
        served = try_fmp("hk", ticker,
                         lambda s: get_earnings_surprises(s, end_date, limit, api_key),
                         relabel=False, what="earnings surprises")
        return served if served is not None else []
    if is_sg_ticker(ticker) and not fmp_forced():
        served = try_fmp("sg", ticker,
                         lambda s: get_earnings_surprises(s, end_date, limit, api_key),
                         relabel=False, what="earnings surprises")
        return served if served is not None else []
    cache_key = f"fmp_surprises_{ticker}_{end_date}_{limit}"
    if cache_key in _EDGAR_SURPRISES_CACHE:
        return _EDGAR_SURPRISES_CACHE[cache_key]

    data = _fmp_get(
        f"{_STABLE}/earnings",
        {"symbol": ticker, "limit": limit},
        api_key,
        uncap=True,
    )
    if not data or not isinstance(data, list):
        return []

    results = []
    for row in data:
        date = (row.get("date") or "")[:10]
        if date > end_date:
            continue
        eps_act = _safe_float(
            row.get("epsActual") or row.get("actualEarningResult") or row.get("actual")
        )
        eps_est = _safe_float(
            row.get("epsEstimated") or row.get("estimatedEarning") or row.get("estimated")
        )
        if eps_act is None or eps_est is None:
            continue
        surprise_pct = (
            (eps_act - eps_est) / abs(eps_est) * 100 if eps_est != 0 else 0.0
        )
        results.append({
            "date":          date,
            "eps_actual":    eps_act,
            "eps_estimated": eps_est,
            "surprise_pct":  round(surprise_pct, 2),
            "beat":          eps_act >= eps_est,
            # Kept since 2026-10-03: the estimate scorer tracks quarterly revenue, and the
            # assumption steward reads revenueActual (it had always been missing).
            "revenue_actual":    _safe_float(row.get("revenueActual")),
            "revenue_estimated": _safe_float(row.get("revenueEstimated")),
            "revenueActual":     _safe_float(row.get("revenueActual")),
        })

    results.sort(key=lambda x: x["date"], reverse=True)
    results = results[:limit]
    if results:
        _EDGAR_SURPRISES_CACHE[cache_key] = results
    return results


# ── Utility helpers (unchanged signatures) ────────────────────────────────────

def prices_to_df(prices: list[Price]) -> pd.DataFrame:
    df = pd.DataFrame([p.model_dump() for p in prices])
    df["Date"] = pd.to_datetime(df["time"])
    df.set_index("Date", inplace=True)
    for col in ["open", "close", "high", "low", "volume"]:
        df[col] = pd.to_numeric(df[col], errors="coerce")
    df.sort_index(inplace=True)
    return df


def get_short_interest(
    ticker: str,
    api_key: str = None,  # unused; kept for call-site compatibility
) -> list[dict]:
    """
    Short interest data via yfinance (FINRA bi-monthly settlement data, free).

    Returns up to 2 normalised dicts (newest first):
      [0] current settlement period
      [1] prior month (for trend calculation)

    Each dict keys: date, short_interest, short_percent (% of float),
      shares_float, days_to_cover, borrow_rate (always None), borrow_rate_is_bps, source.

    Returns empty list on error or if ticker has no short data.
    """
    # ── HK routing — FINRA short interest data is US-only ─────────────────
    if is_hk_ticker(ticker):
        return []
    # ── SG routing — FINRA short interest is US-only ──────────────────────
    if is_sg_ticker(ticker):
        return []
    cache_key = f"short_interest_yf_{ticker}"
    if cached := _cache.get_analyst_estimates(cache_key):
        return cached

    try:
        import yfinance as yf
        from datetime import date as _date

        info = yf.Ticker(ticker).info
        shares_short       = _safe_float(info.get("sharesShort"))
        shares_short_prior = _safe_float(info.get("sharesShortPriorMonth"))
        float_shares       = _safe_float(info.get("floatShares"))
        dtc                = _safe_float(info.get("shortRatio"))           # days-to-cover
        short_pct_raw      = _safe_float(info.get("shortPercentOfFloat"))  # 0–1 decimal

        # yfinance returns shortPercentOfFloat as a decimal (e.g. 0.16 = 16%)
        short_pct = short_pct_raw * 100.0 if short_pct_raw is not None else None

        # Derive from raw counts if the percentage field is missing
        if short_pct is None and shares_short and float_shares and float_shares > 0:
            short_pct = shares_short / float_shares * 100.0

        # Prior-month short % for trend
        short_pct_prior = None
        if shares_short_prior is not None and float_shares and float_shares > 0:
            short_pct_prior = shares_short_prior / float_shares * 100.0

        results: list[dict] = []

        if shares_short is not None or short_pct is not None:
            results.append({
                "date":               str(_date.today()),
                "short_interest":     shares_short,
                "short_percent":      round(short_pct, 4) if short_pct is not None else None,
                "shares_float":       float_shares,
                "days_to_cover":      dtc,
                "borrow_rate":        None,   # not available via yfinance
                "borrow_rate_is_bps": False,
                "source":             "yfinance",
            })

        if shares_short_prior is not None:
            results.append({
                "date":               str(info.get("sharesShortPreviousMonthDate", "")),
                "short_interest":     shares_short_prior,
                "short_percent":      round(short_pct_prior, 4) if short_pct_prior is not None else None,
                "shares_float":       float_shares,
                "days_to_cover":      None,   # prior DTC not provided by yfinance
                "borrow_rate":        None,
                "borrow_rate_is_bps": False,
                "source":             "yfinance",
            })

        if results:
            _cache.set_analyst_estimates(cache_key, results)
        return results

    except Exception as exc:
        print(f"  [api] get_short_interest error for {ticker}: {exc}")
        return []


def get_price_data(
    ticker: str,
    start_date: str,
    end_date: str,
    api_key: str = None,
) -> pd.DataFrame:
    return prices_to_df(get_prices(ticker, start_date, end_date, api_key=api_key))


# ── 6b. Financial Scores (Altman Z, Piotroski F) ──────────────────────────────

def get_financial_scores(ticker: str, api_key: str = None) -> dict | None:
    """
    Altman Z-score + Piotroski F-score via FMP /stable/financial-scores.

    Returns the raw FMP row (keys include `altmanZScore`, `piotroskiScore`)
    or None if the endpoint returns nothing for this ticker. US-only — FMP
    doesn't compute these for HK/SG names.

    Canonical source for both complacency and hundred_q screeners — don't
    re-implement this fetch elsewhere.
    """
    # Global coverage now computes these for HK/SG too (verified 2026-08-27:
    # 0700.HK Altman 3.76 / Piotroski 7, D05.SI Altman -0.41 / Piotroski 3 —
    # note Altman is not meaningful for banks, which was already true in US).
    if not fmp_forced():
        _mkt = "hk" if is_hk_ticker(ticker) else ("sg" if is_sg_ticker(ticker) else None)
        if _mkt:
            served = try_fmp(_mkt, ticker,
                             lambda s: get_financial_scores(s, api_key),
                             relabel=False, what="financial scores")
            return served if served is not None else None
    data = _fmp_get(
        f"{_STABLE}/financial-scores",
        {"symbol": ticker, "limit": 1},
        api_key,
        uncap=True,
    )
    if isinstance(data, list) and data:
        return data[0]
    return None


# ── 7. FX Rate ────────────────────────────────────────────────────────────────

# Fallback rates for common ADR / cross-listed reporting currencies → USD.
# Updated Jan 2026 (Damodaran / Bloomberg midpoints).
# Used only when the FMP forex endpoint is unavailable or returns no data.
_FX_FALLBACK_RATES: dict[str, float] = {
    "CNYUSD": 0.149909,   # China (mainland) RMB / offshore CNY  (FMP 2026-11-25; refreshed in the HK/SG audit -- the Mar 2026 cross
                        # CNYHKD 1.073 understated every CNY reporter in Hong Kong ~9% against 1.1755 live)
    "CNHUSD": 0.149909,   # offshore CNH ≈ CNY
    "HKDUSD": 0.127524,   # Hong Kong dollar
    "EURUSD": 1.09458,    # Euro
    "GBPUSD": 1.30922,    # British pound
    "JPYUSD": 0.00627786,  # Japanese yen
    "INRUSD": 0.0108038,  # Indian rupee
    "KRWUSD": 0.000744546, # South Korean won
    "TWDUSD": 0.0303159,   # Taiwan dollar
    "BRLUSD": 0.169411,    # Brazilian real
    "CADUSD": 0.700692,    # Canadian dollar
    "AUDUSD": 0.66074,    # Australian dollar
    "SGDUSD": 0.774875,    # Singapore dollar
    "CHFUSD": 1.19557,    # Swiss franc
    "SEKUSD": 0.093,    # Swedish krona
    "NOKUSD": 0.090,    # Norwegian krone
    "ILSUSD": 0.267,    # Israeli shekel (ILS)
    "MXNUSD": 0.0513777,    # Mexican peso
    # Added 2026-11-27 (FMP batch midpoints that day). Without them a THB/PHP/
    # MYR/IDR/VND/ZAR pair fell through to a silent 1.0 whenever the batch was
    # empty: Singtel's look-through took the AIS (THB) and Telkomsel (IDR)
    # stakes unconverted and its SOTP went from S$4.46 to S$22.85.
    "THBUSD": 0.0293858,   # Thai baht
    "PHPUSD": 0.0157023,   # Philippine peso
    "MYRUSD": 0.24307,     # Malaysian ringgit
    "IDRUSD": 0.00005424,  # Indonesian rupiah
    "VNDUSD": 0.000038675, # Vietnamese dong
    "ZARUSD": 0.0573326,   # South African rand
}


_FX_BATCH_CACHE: dict[str, dict] = {}
_FX_BATCH_TS: float = 0.0
_FX_BATCH_TTL_SEC: float = 300.0   # 5 min — FX moves slowly intraday


def _get_fx_batch(api_key: str | None) -> dict[str, dict]:
    """Process-wide cache of /stable/batch-forex-quotes keyed by symbol.

    FMP retired the single-pair /stable/fx-quote; the only live FX endpoint
    is the full ~1500-pair batch. Caching for 5 min keeps the cost at one
    request per process per 5 min regardless of how many ADRs are processed.
    """
    global _FX_BATCH_CACHE, _FX_BATCH_TS
    import time as _time
    if _FX_BATCH_CACHE and (_time.time() - _FX_BATCH_TS) < _FX_BATCH_TTL_SEC:
        return _FX_BATCH_CACHE
    try:
        rows = _fmp_get(f"{_STABLE}/batch-forex-quotes", {}, api_key)
        if isinstance(rows, list):
            _FX_BATCH_CACHE = {
                r["symbol"]: r
                for r in rows
                if isinstance(r, dict) and r.get("symbol")
            }
            _FX_BATCH_TS = _time.time()
    except Exception:
        pass
    return _FX_BATCH_CACHE


#: pair -> source of the most recent resolution ("live" / "fallback" / ...). Lets a caller that took
#: its rate through the patchable get_fx_rate say whether it was a fallback, with no second lookup.
_FX_LAST_SOURCE: dict[str, str] = {}


def fx_rate_source(from_currency: str, to_currency: str = "USD") -> str | None:
    """How the last get_fx_rate / get_fx_rate_detail for this pair was resolved, or None."""
    return _FX_LAST_SOURCE.get(f"{(from_currency or 'USD').upper().strip()}{(to_currency or 'USD').upper().strip()}")


def get_fx_rate(
    from_currency: str,
    to_currency: str = "USD",
    api_key: str = None,
) -> float | None:
    """Rate converting 1 unit of *from_currency* into *to_currency*, or None.

    None means the pair could not be resolved from the live batch or the
    fallback table. It is never 1.0 unless the two currencies are equal: a
    silent 1.0 valued Singtel's THB and IDR stakes as if they were SGD.
    Callers must treat None as "cannot convert" and drop the figure.
    Use get_fx_rate_detail() to learn whether the rate is live or fallback.
    """
    return get_fx_rate_detail(from_currency, to_currency, api_key)["rate"]


def get_fx_rate_detail(
    from_currency: str,
    to_currency: str = "USD",
    api_key: str = None,
) -> dict:
    """{"rate": float | None, "source": str, "pair": str, "fallback": bool}.

    source is one of "identity", "live", "fallback", "unavailable".
    `fallback` is True when the rate came from the static table (stale by
    construction) -- callers that publish a figure should say so.

    Priority:
        1. FMP /stable/batch-forex-quotes (live; full ~1500-pair batch cached
           process-wide for 5 min — single-pair /stable/fx-quote was retired).
           Direct pair first, then inverse pair (1/XXYY).
        2. _FX_FALLBACK_RATES hardcoded table (2026-11-25 midpoints): direct
           pair, then inverse of a table pair, then USD cross of two table
           pairs (e.g. CNYHKD = CNYUSD/HKDUSD).
        3. None (unknown pair -- caller must drop the figure, never use 1.0)

    Used by dcf_agent.py to normalise ADR financials reported in non-USD
    currencies (e.g. Alibaba/BABA reports in CNY, BIDU in CNY, etc.) before
    running the DCF engine, which assumes all monetary inputs are in USD.
    """
    from_currency = (from_currency or "USD").upper().strip()
    to_currency   = (to_currency   or "USD").upper().strip()

    pair = f"{from_currency}{to_currency}"

    def _res(rate, source):
        _FX_LAST_SOURCE[pair] = source
        return {"rate": rate, "source": source, "pair": pair,
                "fallback": source == "fallback"}

    if from_currency == to_currency:
        return _res(1.0, "identity")

    # ── 1. Try FMP live forex quote (direct pair via cached batch) ────────
    def _fetch_fx_quote(symbol: str) -> float | None:
        batch = _get_fx_batch(api_key)
        row = batch.get(symbol)
        if row:
            price = _safe_float(
                row.get("price") or row.get("bid") or row.get("ask") or row.get("last")
            )
            if price and price > 0:
                return price
        return None

    price = _fetch_fx_quote(pair)
    if price:
        print(f"  [FX] {pair} — live rate {price:.6f} (FMP batch direct)")
        return _res(price, "live")

    # ── 1b. Try inverse pair (e.g. USDCNY when CNYUSD not available) ─────
    # FMP offers many pairs only in one direction (e.g. USDCNY but not CNYUSD).
    inverse_pair = f"{to_currency}{from_currency}"
    inv_price = _fetch_fx_quote(inverse_pair)
    if inv_price and inv_price > 0:
        rate = 1.0 / inv_price
        print(f"  [FX] {pair} — live rate {rate:.6f} (FMP batch inverse of {inverse_pair}={inv_price:.4f})")
        return _res(rate, "live")

    # ── 1c. Live USD cross (e.g. PHPSGD = PHPUSD x USDSGD) ───────────────
    # FMP quotes many emerging currencies only against USD. Without the cross,
    # PHPSGD fell through to 1.0 while both USD legs were live -- a Globe
    # Telecom stake (PHP) would have entered Singtel's look-through 44x too big.
    if "USD" not in (from_currency, to_currency):
        def _to_usd(ccy: str) -> float | None:
            p = _fetch_fx_quote(f"{ccy}USD")
            if p:
                return p
            q = _fetch_fx_quote(f"USD{ccy}")
            return (1.0 / q) if q else None
        f_live, t_live = _to_usd(from_currency), _to_usd(to_currency)
        if f_live and t_live:
            rate = f_live / t_live
            print(f"  [FX] {pair} — live rate {rate:.6f} (FMP batch USD cross)")
            return _res(rate, "live")

    # ── 2. Hardcoded fallback ─────────────────────────────────────────────
    rate = _FX_FALLBACK_RATES.get(pair)
    if rate:
        print(f"  [FX] {pair} — fallback rate {rate:.6f} (FMP unavailable; static table midpoint)")
        return _res(rate, "fallback")

    # ── 2b. Inverse of a fallback pair (e.g. USDHKD = 1/HKDUSD) ──────────
    inv_rate = _FX_FALLBACK_RATES.get(inverse_pair)
    if inv_rate:
        rate = 1.0 / inv_rate
        print(f"  [FX] {pair} — fallback rate {rate:.6f} (inverse of {inverse_pair}={inv_rate:.4f})")
        return _res(rate, "fallback")

    # ── 2c. USD cross from two fallback pairs (e.g. CNYHKD = CNYUSD/HKDUSD) ──
    # Without this, non-USD crosses like CNYHKD fall through to 1.0 whenever
    # the FMP batch is throttled, leaving HK-listed CNY reporters unscaled.
    f_usd = _FX_FALLBACK_RATES.get(f"{from_currency}USD")
    t_usd = _FX_FALLBACK_RATES.get(f"{to_currency}USD")
    if f_usd and t_usd:
        rate = f_usd / t_usd
        print(f"  [FX] {pair} — fallback rate {rate:.6f} (USD cross: "
              f"{from_currency}USD={f_usd:.4f} / {to_currency}USD={t_usd:.4f})")
        return _res(rate, "fallback")

    # ── 3. Unknown pair ───────────────────────────────────────────────────
    print(f"  [FX] {pair} — unknown pair, no rate (caller must not convert at 1.0)")
    return _res(None, "unavailable")


# ── Company industry (for valuation-profile routing) ────────────────────────
_INDUSTRY_CACHE: dict[str, str | None] = {}


def get_company_industry(ticker: str, api_key: str | None = None) -> str | None:
    """FMP's industry label for a ticker, or None.

    Used to route a company to a valuation profile. The INDUSTRY is the signal
    the financial-characteristics classifier cannot see: it reads growth,
    margin and leverage within a sector, so a gold miner and a speciality
    chemical company look identical to it.

    Cached per process. Returns None rather than raising -- an unresolved
    industry must fall through to the existing classifier, not abort a run.
    """
    t = (ticker or "").strip().upper()
    if not t:
        return None
    if t in _INDUSTRY_CACHE:
        return _INDUSTRY_CACHE[t]
    industry = None
    try:
        from src.tools.fmp_transcripts import to_fmp_symbol
        rows = _fmp_get(f"{_STABLE}/profile", {"symbol": to_fmp_symbol(t)},
                        api_key or os.environ.get("FMP_API_KEY"))
        if isinstance(rows, list) and rows:
            industry = (rows[0] or {}).get("industry") or None
    except Exception:                                      # noqa: BLE001
        industry = None
    _INDUSTRY_CACHE[t] = industry
    return industry


# ── Listing currency (the currency a ticker actually TRADES in) ─────────────
_LISTING_CCY_CACHE: dict[str, str | None] = {}

#: Venue default -- correct for the large majority of lines on each venue.
_VENUE_CCY = {".HK": "HKD", ".SI": "SGD", ".JK": "IDR", ".SS": "CNY",
              ".SZ": "CNY", ".T": "JPY", ".L": "GBp", ".AX": "AUD",
              # 2026-11-27: IHH's 5225.KL was valued in USD against a MYR spot (see dcf_agent _target_ccy)
              ".KL": "MYR", ".BK": "THB", ".KS": "KRW", ".KQ": "KRW", ".TW": "TWD", ".NS": "INR", ".BO": "INR",
              ".PS": "PHP"}

#: SGX lists a material set of counters in USD, not SGD -- Jardine Matheson,
#: Hongkong Land, DFI Retail, HPH Trust and the US-asset REITs among them.
#: Assuming the venue currency values those names ~27% above the price they
#: are compared against. Held as a static table so the fallback is right even
#: when the profile lookup is unavailable; FMP is consulted first regardless.
_KNOWN_USD_QUOTED = {
    "NS8U.SI", "J36.SI", "J37.SI", "H78.SI", "D01.SI", "BTOU.SI", "OXMU.SI",
    "DCRU.SI", "CMOU.SI", "KODU.SI", "ODBU.SI", "TS0U.SI", "BN2.SI",
}


def get_listing_currency(ticker: str, api_key: str | None = None) -> str:
    """The currency ``ticker`` is QUOTED in -- not its reporting currency.

    Intrinsic value must be expressed in the same currency as the price it is
    compared with. Deriving that from the exchange suffix alone is wrong for
    every USD-quoted SGX counter, and the error is silent: the valuation and
    the spot price are both plausible numbers that simply are not comparable.

    Never raises. Falls back to the venue default, which is right for most
    lines and no worse than the assumption it replaces.
    """
    t = (ticker or "").strip().upper()
    if not t:
        return "USD"
    if t in _LISTING_CCY_CACHE:
        return _LISTING_CCY_CACHE[t] or "USD"

    default = "USD"
    for suf, ccy in _VENUE_CCY.items():
        if t.endswith(suf):
            default = ccy
            break
    if t in _KNOWN_USD_QUOTED:
        default = "USD"

    ccy = None
    try:
        from src.tools.fmp_transcripts import to_fmp_symbol
        rows = _fmp_get(f"{_STABLE}/profile", {"symbol": to_fmp_symbol(t)},
                        api_key or os.environ.get("FMP_API_KEY"))
        if isinstance(rows, list) and rows:
            raw = ((rows[0] or {}).get("currency") or "").strip().upper()
            if len(raw) == 3 and raw.isalpha():
                ccy = raw
    except Exception:                                      # noqa: BLE001
        ccy = None

    out = ccy or default
    _LISTING_CCY_CACHE[t] = out
    return out
