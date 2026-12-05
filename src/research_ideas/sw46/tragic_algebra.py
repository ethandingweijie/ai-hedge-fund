"""
src/research_ideas/sw46/tragic_algebra.py
==========================================
Cassandra Unchained "Tragic Algebra" — the true cost of SBC, issuance basis
(published method, 2026-12-03).

  Omega = C + V                total SBC cost to shareholders
  C     = Cw - Ce              Cash Wage Cost (owner's definition, 2026-12-05):
                               "C is Cash Wage Cost — wages paid in cash, net
                               of cash received from options and ESPP
                               proceeds." Cw = the cash the company pays on
                               equity awards in place of issuing shares (the
                               tax withheld on net share settlement); Ce =
                               option-exercise + ESPP proceeds. Total payroll
                               is NOT added: it is already inside N.
  V     = I x P                shares issued to employees x fair value at issuance
  OE    = N + G - Omega        N = GAAP net income, G = GAAP SBC expense
  dE    = OE / N               retention ratio
  pooled dE = sum(OE) / sum(N) earnings-weighted, over the POSITIVE-net-income
                               years of the last 11 fiscal years (owner
                               decision 2, 2026-12-05); fewer than 4 such
                               years -> N/A, and IV15 is then N/A too.

Data (two bases, chosen per year, recorded in `omega_basis`):

  filed  Under net share settlement Cw + I_rsu x P is the fair value at vesting
         of the awards that vested; for options I_opt x P - Ce is the intrinsic
         value at exercise; for ESPP it is the purchase discount. So
             Omega = vest-date FV of awards vested + option intrinsic value
                     + ESPP intrinsic value,
         all disclosed in the 10-K equity-award notes (data_fetch reads them).
         V is then backed out as Omega - C, and I = V / P with P the fiscal-year
         average price (the issuance-price proxy).
  proxy  No filed vest value (20-F / IFRS filers, older years, issuers that do
         not tag it): Omega = G x (P_t / P_(t-2)), the GAAP grant-date expense
         re-priced from the average grant date (~2 years before vesting for a
         4-year ratable schedule) to the vesting year. Stated proxy, flagged.

Cw falls back to SBC x 0.37 when no withholding line is filed (unchanged); in
both bases Omega does not depend on Cw or Ce — they only split Omega into C and
V for display.
"""
from __future__ import annotations

import statistics
from typing import Optional

from src.research_ideas.sw46.data_fetch import TickerBundle, YearlyStatement
from src.research_ideas.sw46.schemas import (
    TATier,
    TragicAlgebraResult,
    TragicAlgebraYear,
)


# Withholding rate for the Cw estimate when no filed line exists.
_DEFAULT_WITHHOLDING_RATE = 0.37

# Pooled-window bounds from the published method.
MIN_WINDOW_YEARS = 4
MAX_WINDOW_YEARS = 11

# Grant-to-vest price drift proxy: lag in years and clamp.
_DRIFT_LAG_YEARS = 2
_DRIFT_MIN, _DRIFT_MAX = 0.40, 2.50

# TT classification cut-offs on pooled dE. The published material names the
# classes (TT / NEAR-TT / NOT-TT) but not the numeric cut-offs; these are ours.
NOT_TT_MIN = 0.85
NEAR_TT_MIN = 0.60


def _estimate_C(year: YearlyStatement) -> Optional[float]:
    """Cw estimate when no filed line exists: SBC x 0.37."""
    if year.sbc_expense is None:
        return None
    return abs(year.sbc_expense) * _DEFAULT_WITHHOLDING_RATE


def classify_ta(
    pooled_delta_e: Optional[float],
    sum_net_income: Optional[float] = None,
    window_years: Optional[int] = None,
) -> tuple[TATier, Optional[str]]:
    """(tier, reason). TT / NEAR-TT / NOT-TT, or N/A when dE is undefined."""
    if window_years is not None and window_years < MIN_WINDOW_YEARS:
        return "N/A", (f"only {window_years} positive-net-income fiscal years "
                       f"(pooled dE needs {MIN_WINDOW_YEARS}-{MAX_WINDOW_YEARS})")
    if sum_net_income is not None and sum_net_income <= 0:
        return "N/A", "sum of GAAP net income over the window is not positive"
    if pooled_delta_e is None:
        return "N/A", "pooled dE undefined"
    if pooled_delta_e >= NOT_TT_MIN:
        return "NOT-TT", None
    if pooled_delta_e >= NEAR_TT_MIN:
        return "NEAR-TT", None
    return "TT", None


def _ta_tier_from_delta(
    pooled_delta_e: Optional[float],
    sum_net_income: Optional[float] = None,
) -> TATier:
    """Back-compat wrapper."""
    return classify_ta(pooled_delta_e, sum_net_income)[0]


def _sbc_trend_slope(years: list[YearlyStatement]) -> Optional[float]:
    """
    Signed slope of (SBC / Revenue) over the window. Positive = SBC growing
    faster than revenue (worse for shareholders), negative = improving.
    """
    ratios = []
    for y in years:
        if y.sbc_expense is not None and y.revenue and y.revenue > 0:
            ratios.append((y.fiscal_year, y.sbc_expense / y.revenue))
    if len(ratios) < 3:
        return None
    n = len(ratios)
    mean_x = sum(r[0] for r in ratios) / n
    mean_y = sum(r[1] for r in ratios) / n
    num = sum((r[0] - mean_x) * (r[1] - mean_y) for r in ratios)
    den = sum((r[0] - mean_x) ** 2 for r in ratios)
    if den == 0:
        return None
    return num / den


def _price_lookup(bundle: TickerBundle) -> dict[int, float]:
    prices: dict[int, float] = {}
    for k, v in (bundle.pre_window_avg_prices or {}).items():
        if v:
            prices[int(k)] = float(v)
    for y in bundle.years:
        if y.avg_share_price:
            prices[y.fiscal_year] = y.avg_share_price
    return prices


def compute_omega(
    y: YearlyStatement,
    prices: dict[int, float],
) -> tuple[Optional[float], str, dict[str, float], Optional[float]]:
    """(Omega, basis, components, drift) for one fiscal year."""
    if y.vest_value_filed is not None and y.vest_value_filed > 0:
        comps = {"vest_value": float(y.vest_value_filed)}
        if y.option_intrinsic_filed:
            comps["option_intrinsic"] = float(y.option_intrinsic_filed)
        if y.espp_intrinsic_filed:
            comps["espp_intrinsic"] = float(y.espp_intrinsic_filed)
        return sum(comps.values()), "filed", comps, None
    if y.sbc_expense is None:
        return None, "none", {}, None
    g = abs(y.sbc_expense)
    p_now = prices.get(y.fiscal_year)
    p_grant = prices.get(y.fiscal_year - _DRIFT_LAG_YEARS)
    drift = 1.0
    if p_now and p_grant and p_grant > 0:
        drift = min(max(p_now / p_grant, _DRIFT_MIN), _DRIFT_MAX)
    return g * drift, "proxy", {"sbc_expense": g, "drift": drift}, drift


def compute_tragic_algebra(bundle: TickerBundle) -> TragicAlgebraResult:
    if not bundle.years:
        return TragicAlgebraResult()

    years_in = list(bundle.years)[-MAX_WINDOW_YEARS:]
    prices = _price_lookup(bundle)

    out_years: list[TragicAlgebraYear] = []
    sum_oe = 0.0
    sum_n = 0.0
    window = 0
    loss_years = 0
    estimated_c_years = 0
    filed_years = 0
    proxy_years = 0

    prev_shares: Optional[float] = None
    for y in years_in:
        share_change: Optional[float] = None
        if prev_shares is not None and y.diluted_shares is not None:
            share_change = y.diluted_shares - prev_shares
        prev_shares = y.diluted_shares if y.diluted_shares is not None else prev_shares

        # Cw — filed line, else SBC x 0.37 estimate.
        cw = y.rsu_tax_withholding
        cw_estimated = False
        if cw is None:
            cw = _estimate_C(y)
            cw_estimated = cw is not None
        if cw_estimated:
            estimated_c_years += 1
        ce = y.employee_cash_proceeds if y.employee_cash_proceeds is not None else 0.0

        omega, basis, comps, drift = compute_omega(y, prices)
        if basis == "filed":
            filed_years += 1
        elif basis == "proxy":
            proxy_years += 1

        c_net: Optional[float] = None
        v: Optional[float] = None
        i_shares: Optional[float] = None
        if omega is not None:
            c_net = (cw or 0.0) - ce
            v = omega - c_net
            if y.avg_share_price and y.avg_share_price > 0:
                i_shares = v / y.avg_share_price

        oe: Optional[float] = None
        if y.net_income is not None and y.sbc_expense is not None and omega is not None:
            oe = y.net_income + abs(y.sbc_expense) - omega

        de: Optional[float] = None
        if oe is not None and y.net_income:
            de = oe / y.net_income

        in_pool = False
        if oe is not None and y.net_income is not None:
            if y.net_income > 0:
                sum_oe += oe
                sum_n += y.net_income
                window += 1
                in_pool = True
            else:
                loss_years += 1

        b_val = abs(y.common_stock_repurchased) if y.common_stock_repurchased is not None else None

        out_years.append(
            TragicAlgebraYear(
                fiscal_year=y.fiscal_year,
                net_income=y.net_income,
                sbc_expense=y.sbc_expense,
                cash_tax_withholding=cw,
                cash_tax_withholding_estimated=cw_estimated,
                employee_cash_proceeds=y.employee_cash_proceeds,
                employee_cash_proceeds_source=y.employee_cash_proceeds_source,
                cash_cost=c_net,
                issuance_value=v,
                shares_issued_to_employees=i_shares,
                issuance_price=y.avg_share_price,
                omega_basis=basis,  # type: ignore[arg-type]
                omega_components=comps,
                vest_price_drift=drift,
                buybacks=b_val,
                share_change=share_change,
                avg_share_price=y.avg_share_price,
                omega=omega,
                owner_earnings=oe,
                delta_e=de,
                in_pool=in_pool,
            )
        )

    pooled = (sum_oe / sum_n) if (window > 0 and sum_n > 0) else None
    if window < MIN_WINDOW_YEARS:
        pooled = None
    # Stability guard: the ratio explodes when ΣN is a tiny positive.
    if pooled is not None and abs(pooled) > 3.0:
        pooled = None
    oe_rows = [y.owner_earnings for y in out_years if y.owner_earnings is not None]
    avg_oe = (sum(oe_rows) / len(oe_rows)) if oe_rows else None
    latest_oe = next(
        (y.owner_earnings for y in reversed(out_years) if y.owner_earnings is not None),
        None,
    )
    positive_oes = [v for v in oe_rows if v > 0]
    median_oe = statistics.median(positive_oes) if positive_oes else None
    sum_n_value = sum_n if window > 0 else None
    tier, reason = classify_ta(pooled, sum_n_value, window)

    return TragicAlgebraResult(
        years=out_years,
        pooled_delta_e=pooled,
        window_years=window,
        loss_years_excluded=loss_years,
        avg_owner_earnings=avg_oe,
        latest_owner_earnings=latest_oe,
        median_owner_earnings=median_oe,
        positive_oe_years=len(positive_oes),
        sum_net_income=sum_n_value,
        sbc_trend=_sbc_trend_slope(years_in),
        ta_tier=tier,
        ta_tier_reason=reason,
        estimated_c_years=estimated_c_years,
        filed_omega_years=filed_years,
        proxy_omega_years=proxy_years,
    )


def pooled_delta_e_across_cohort(per_ticker: list[TragicAlgebraResult]) -> Optional[float]:
    """sum(OE_y_t) / sum(N_y_t) across every ticker and every year.

    NOTE: sums raw money across tickers, so with non-USD names in the cohort
    (TPW in AUD, LVMH in EUR) it is a mixed-currency aggregate; callers should
    pass USD-denominated results only."""
    num = 0.0
    den = 0.0
    any_row = False
    for r in per_ticker:
        for y in r.years:
            if y.owner_earnings is None or y.net_income is None or y.net_income <= 0:
                continue  # positive-NI years only, as in the per-name pool
            num += y.owner_earnings
            den += y.net_income
            any_row = True
    if not any_row or den == 0:
        return None
    return num / den
