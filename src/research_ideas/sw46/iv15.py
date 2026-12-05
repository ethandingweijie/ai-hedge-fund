"""
src/research_ideas/sw46/iv15.py
================================
IV15 — hybrid discounted cash flow / Buffett value: the price that returns a
15% CAGR over 15 years (Cassandra Unchained / Scion, 2026-12-03). Also the
IV12 / IV18 sensitivities and the implied-LT-return solver (IVB).

Inputs, per the published division of labour:
  * Tragic Algebra drives owners' earnings: pooled dE (earnings-weighted
    sum(OE)/sum(N) over 4-11 years) is applied to forward GAAP net income,
        base OE = forward NI x pooled dE - recurring other expense (after tax)
    and the "recurring economic owners' earnings" adjustment removes the
    sourced other-expense items (forensic depreciation etc., see roic.py).
  * AICT drives the valuation factors: growth haircut, terminal multiple and
    the DCF / Buffett blend weight.
  * ROIC is the base for long-term growth: stage-1 growth is the lower of
    consensus revenue growth and fully adjusted ROIC.
  TA and AICT do not influence each other (the old TA-tier growth haircut is
  gone: TA reaches IV15 only through owners' earnings).

Method (one common engine):
  A. Multi-stage DCF of owners' earnings (years 1-5, 6-10, 11-15) + Gordon
     terminal at year 15.
  B. Same OE projection, terminal = Year-15 OE x AICT-tier multiple.
  Blend per AICT tier (`blend_buffett_weight`).

Negative IV15: when base OE is negative (negative pooled dE — SBC cost larger
than earnings — or negative recurring earnings) IV15 is NEGATIVE and is shown
as such ("neg."), not dropped. Losses are not compounded: a negative base is
projected flat (zero growth, zero terminal growth).

Retention fallback: when pooled dE is undefined (fewer than 4 years, or the
window's summed net income is not positive) the AICT-tier default retention is
used and flagged (`retention_source = "aict_default"`).
"""
from __future__ import annotations

from typing import Optional

from src.research_ideas.sw46.data_fetch import TickerBundle
from src.research_ideas.sw46.schemas import (
    AICTResult,
    IV15Result,
    ROICResult,
    TragicAlgebraResult,
)


_DEFAULT_REQUIRED_RETURN = 0.15
_TERMINAL_G_BASE = 0.03
_MAX_GROWTH_Y1_5 = 0.30
_MIN_GROWTH_Y1_5 = -0.05

# Retention used only when pooled dE is undefined (N/A). Ours, not published.
_DEFAULT_RETENTION = {
    "Fortress": 0.85, "Castle": 0.70, "Chapel": 0.55, "Stone": 0.40, "Wood": 0.20,
}

# Other-expense items that are recurring and so reduce the IV15 earnings base.
# normalised_tax is excluded: forward consensus NI is already at a forward tax rate.
_RECURRING_OTHER_EXPENSE = ("forensic_depreciation", "forensic_amortisation", "cyclical_adjustment")


def _owner_retention(ta: TragicAlgebraResult, aict: AICTResult) -> tuple[float, str]:
    """(retention, source). Pooled dE as published; AICT default when N/A."""
    if ta.pooled_delta_e is not None and ta.ta_tier != "N/A":
        return ta.pooled_delta_e, "pooled_de"
    return _DEFAULT_RETENTION.get(aict.tier, 0.55), "aict_default"


def _recurring_other_expense(roic: ROICResult) -> float:
    items = roic.other_expense_items or {}
    return float(sum(items.get(k, 0.0) for k in _RECURRING_OTHER_EXPENSE))


def _resolve_base_oe(
    bundle: TickerBundle,
    ta: TragicAlgebraResult,
    aict: AICTResult,
    roic: Optional[ROICResult] = None,
) -> tuple[Optional[float], str, dict]:
    """(base_oe, source, detail). Base OE = forward GAAP NI x retention - recurring
    other expense. Forward NI is consensus Y+1; the latest reported GAAP NI is
    used when no consensus exists."""
    retention, ret_src = _owner_retention(ta, aict)
    fwd_ni = bundle.forward_net_income
    ni_src = "consensus"
    if fwd_ni is None:
        fwd_ni = next((y.net_income for y in reversed(bundle.years) if y.net_income is not None), None)
        ni_src = "latest_reported"
    other = _recurring_other_expense(roic) if roic is not None else 0.0
    detail = {"forward_net_income": fwd_ni, "ni_source": ni_src, "retention": retention,
              "retention_source": ret_src, "other_expense_after_tax": other}
    if fwd_ni is None:
        return None, "none", detail
    base = fwd_ni * retention - other
    # Negative NI x negative dE would read as a positive base; a loss-maker's
    # SBC cost cannot turn its losses into owners' earnings.
    if fwd_ni < 0 and retention < 0:
        base = fwd_ni * abs(retention) - other
    return base, "pooled_de_forward", detail


def _stage_growth(
    bundle: TickerBundle,
    roic: ROICResult,
    aict: AICTResult,
    ta: Optional[TragicAlgebraResult] = None,
) -> tuple[float, float, float]:
    """Return (g1_5, g6_10, g11_15) after the AICT haircut. ROIC caps growth."""
    fwd = bundle.forward_revenue_growth
    roic_growth = roic.roic if roic.roic and roic.roic > 0 else None

    if fwd is None and roic_growth is None:
        g1_5_raw = 0.05
    elif fwd is None:
        g1_5_raw = min(roic_growth or 0.05, _MAX_GROWTH_Y1_5)
    elif roic_growth is None:
        g1_5_raw = min(max(fwd, _MIN_GROWTH_Y1_5), _MAX_GROWTH_Y1_5)
    else:
        g1_5_raw = min(min(fwd, roic_growth), _MAX_GROWTH_Y1_5)

    g1_5 = max(g1_5_raw * (1.0 - aict.growth_haircut), _MIN_GROWTH_Y1_5)
    g6_10 = _TERMINAL_G_BASE + 0.40 * (g1_5 - _TERMINAL_G_BASE)
    g11_15 = _TERMINAL_G_BASE
    return g1_5, g6_10, g11_15


def compute_iv(
    bundle: TickerBundle,
    ta: TragicAlgebraResult,
    roic: ROICResult,
    aict: AICTResult,
    required_return: float = _DEFAULT_REQUIRED_RETURN,
) -> IV15Result:
    """Intrinsic value at the requested annualised required return (may be negative)."""
    base_oe, src, detail = _resolve_base_oe(bundle, ta, aict, roic)
    common = dict(
        base_oe=base_oe,
        base_oe_source=src,
        forward_net_income=detail.get("forward_net_income"),
        retention_used=detail.get("retention"),
        retention_source=detail.get("retention_source"),
        other_expense_after_tax=detail.get("other_expense_after_tax") or 0.0,
        required_return_used=required_return,
        shares_outstanding=bundle.shares_outstanding,
    )
    if base_oe is None:
        return IV15Result(**common)

    if base_oe > 0:
        g1_5, g6_10, g11_15 = _stage_growth(bundle, roic, aict, ta)
        g_T = _TERMINAL_G_BASE
    else:
        g1_5 = g6_10 = g11_15 = 0.0
        g_T = 0.0

    oe_series: list[float] = []
    cur = base_oe
    for yr in range(1, 16):
        if yr <= 5:
            cur *= 1.0 + g1_5
        elif yr <= 10:
            cur *= 1.0 + g6_10
        else:
            cur *= 1.0 + g11_15
        oe_series.append(cur)

    r = required_return
    discount = [(1.0 + r) ** yr for yr in range(1, 16)]
    pv_oe = sum(oe / d for oe, d in zip(oe_series, discount))

    oe_15 = oe_series[-1]
    if r - g_T <= 0:
        tv_gordon = oe_15 * 25.0
    else:
        tv_gordon = oe_15 * (1.0 + g_T) / (r - g_T)
    iv_ddm = pv_oe + tv_gordon / discount[-1]

    iv_buffett = pv_oe + (oe_15 * aict.terminal_multiple) / discount[-1]

    w_b = aict.blend_buffett_weight
    iv_total = (1.0 - w_b) * iv_ddm + w_b * iv_buffett

    shares = bundle.shares_outstanding
    iv_per_share = (iv_total / shares) if (shares and shares > 0) else None

    return IV15Result(
        iv15_total=iv_total,
        iv15_per_share=iv_per_share,
        iv15_ddm_total=iv_ddm,
        iv15_buffett_total=iv_buffett,
        growth_year1_5=g1_5,
        growth_year6_10=g6_10,
        growth_year11_15=g11_15,
        terminal_multiple_used=aict.terminal_multiple,
        **common,
    )


def compute_iv15(
    bundle: TickerBundle,
    ta: TragicAlgebraResult,
    roic: ROICResult,
    aict: AICTResult,
) -> IV15Result:
    """Back-compat: defaults to 15% required return."""
    return compute_iv(bundle, ta, roic, aict, required_return=_DEFAULT_REQUIRED_RETURN)


def solve_ivb(
    bundle: TickerBundle,
    ta: TragicAlgebraResult,
    roic: ROICResult,
    aict: AICTResult,
    lo: float = 0.001,
    hi: float = 0.30,
    tol: float = 1e-3,
    max_iter: int = 50,
) -> Optional[float]:
    """
    Solve for the required return r such that IV_total(r) == current market cap.

    Returns the implied LT annualised return at current price.
      - lo (0.1%)  if IV at lo is still below price (incl. negative IV)
      - hi (30%)   if IV at hi is still above price
      - None       if shares / price missing, or base_oe is None
    """
    if not bundle.current_price or not bundle.shares_outstanding:
        return None
    target = bundle.current_price * bundle.shares_outstanding

    def iv_total(rr: float) -> Optional[float]:
        res = compute_iv(bundle, ta, roic, aict, required_return=rr)
        return res.iv15_total

    iv_at_lo = iv_total(lo)
    iv_at_hi = iv_total(hi)
    if iv_at_lo is None or iv_at_hi is None:
        return None
    if iv_at_lo < target:
        return lo
    if iv_at_hi > target:
        return hi

    for _ in range(max_iter):
        mid = (lo + hi) / 2.0
        iv_mid = iv_total(mid)
        if iv_mid is None:
            return None
        if abs(iv_mid - target) / target < tol:
            return mid
        if iv_mid > target:
            lo = mid
        else:
            hi = mid
    return (lo + hi) / 2.0
