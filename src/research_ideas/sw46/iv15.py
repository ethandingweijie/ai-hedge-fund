"""
src/research_ideas/sw46/iv15.py
================================
IV15 — hybrid discounted cash flow / Buffett value: the price that returns a
15% CAGR over 15 years (Cassandra Unchained / Scion, 2026-12-03). Also the
IV12 / IV18 sensitivities and the implied-LT-return solver (IVB).

Inputs, per the published division of labour:
  * Tragic Algebra drives owners' earnings: pooled dE (earnings-weighted
    sum(OE)/sum(N) over the positive-net-income years of the last 4-11) is
    applied to forward GAAP net income,
        base OE = forward NI x pooled dE - recurring other expense (after tax)
    and the "recurring economic owners' earnings" adjustment removes the
    forensic items (server-life cap, construction in progress — see
    forensic_capital.py / roic.py).
  * AICT drives the valuation factors: growth haircut, terminal multiple and
    the DCF / Buffett blend weight.
  * ROIC is the base for long-term growth: stage-1 growth is the lower of
    consensus revenue growth and fully adjusted ROIC.
  * Capital cycle (Heretic's Guide): in the heavy-investment phase the growth
    path fades linearly from the stage-1 rate to terminal growth by year
    `capital_cycle_growth_fade_years`, and ROIC — the growth cap — fades
    linearly to the cost of capital over the 15 years (constants PROPOSED,
    sw50_constants.json).
  * Growth guard: no usable ROIC cap (<= 0, n/a, or > 200%) -> stage-1
    growth held at the terminal rate (lower if consensus is lower).
  TA and AICT do not influence each other.

Method (one common engine):
  A. Multi-stage DCF of owners' earnings (years 1-5, 6-10, 11-15) + Gordon
     terminal at year 15.
  B. Same OE projection, terminal = Year-15 OE x AICT-tier multiple.
  Blend per AICT tier (`blend_buffett_weight`).

Negative IV15: when base OE is negative IV15 is NEGATIVE and is shown as such
("neg."), not dropped. Losses are not compounded: a negative base is projected
flat (zero growth, zero terminal growth).

IV15 N/A (owner decision 2, 2026-12-05): when pooled dE is undefined (fewer
than 4 positive-net-income years) there is no IV15 — no default retention, no
invented value. The score gives it no valuation points and labels it.
"""
from __future__ import annotations

from typing import Optional

from src.research_ideas.sw46.data_fetch import TickerBundle
from src.research_ideas.sw46.forensic_capital import constant
from src.research_ideas.sw46.schemas import (
    AICTResult,
    CapitalCycleResult,
    IV15Result,
    ROICResult,
    TragicAlgebraResult,
)


_DEFAULT_REQUIRED_RETURN = 0.15
_TERMINAL_G_BASE = 0.03
_MAX_GROWTH_Y1_5 = 0.30
_MIN_GROWTH_Y1_5 = -0.05

# Other-expense items that are recurring and so reduce the IV15 earnings base.
# normalised_tax is excluded: forward consensus NI is already at a forward tax rate.
_RECURRING_OTHER_EXPENSE = ("forensic_depreciation", "forensic_amortisation", "cyclical_adjustment")


def _owner_retention(ta: TragicAlgebraResult, aict: AICTResult) -> tuple[Optional[float], str]:
    """(retention, source). Pooled dE as published; None when dE is N/A."""
    if ta.pooled_delta_e is not None and ta.ta_tier != "N/A":
        return ta.pooled_delta_e, "pooled_de"
    return None, "na"


def _recurring_other_expense(roic: ROICResult) -> float:
    items = roic.other_expense_items or {}
    return float(sum(items.get(k, 0.0) for k in _RECURRING_OTHER_EXPENSE))


def _resolve_base_oe(
    bundle: TickerBundle,
    ta: TragicAlgebraResult,
    aict: AICTResult,
    roic: Optional[ROICResult] = None,
) -> tuple[Optional[float], str, dict]:
    """(base_oe, source, detail). Base OE = forward GAAP NI x pooled dE -
    recurring other expense. Forward NI is consensus Y+1; the latest reported
    GAAP NI is used when no consensus exists. None when dE is N/A."""
    retention, ret_src = _owner_retention(ta, aict)
    fwd_ni, ni_src = _forward_net_income(bundle)
    if fwd_ni is None:
        fwd_ni = next((y.net_income for y in reversed(bundle.years) if y.net_income is not None), None)
        ni_src = "latest_reported"
    other = _recurring_other_expense(roic) if roic is not None else 0.0
    detail = {"forward_net_income": fwd_ni, "ni_source": ni_src, "retention": retention,
              "retention_source": ret_src, "other_expense_after_tax": other}
    if retention is None:
        detail["na_reason"] = f"pooled dE N/A ({ta.ta_tier_reason or 'undefined'})"
        return None, "none", detail
    if fwd_ni is None:
        detail["na_reason"] = "no forward or reported net income"
        return None, "none", detail
    base = fwd_ni * retention - other
    # Negative NI x negative dE would read as a positive base; a loss-maker's
    # SBC cost cannot turn its losses into owners' earnings.
    if fwd_ni < 0 and retention < 0:
        base = fwd_ni * abs(retention) - other
    return base, "pooled_de_forward", detail


def _forward_growth(bundle: TickerBundle) -> Optional[float]:
    """Consensus revenue growth for stage 1. `forward_growth_years` = 1: FY+1 over the last reported year (the
    original rule). N > 1 (owner-accepted 2026-12-15, N = 3): the compound annual growth to FY+N (the furthest available up to N),
    so one dip year (Xiaomi FY+1 below FY0, then +16%/yr) does not set five years of growth."""
    n = int(constant("forward_growth_years", 1))
    path = [r for r in (bundle.forward_path or []) if r[1]]
    last = bundle.years[-1].revenue if bundle.years else None
    if n > 1 and len(path) >= 2 and last and last > 0:
        k = min(n, len(path))
        end = path[k - 1][1]
        if end and end > 0:
            return (end / last) ** (1.0 / k) - 1.0
    return bundle.forward_revenue_growth


def _forward_net_income(bundle: TickerBundle) -> tuple[Optional[float], str]:
    """Forward NI for the base. FY+1 consensus; with `forward_trough_ratio` > 0 (owner-accepted 2026-12-15, 0.5) a FY+1 below
    that share of FY+2 is a trough year (Meituan FY26 0.55bn vs FY27 21.6bn) and the base is FY+2 discounted one year
    at the required return."""
    fwd = bundle.forward_net_income
    tr = float(constant("forward_trough_ratio", 0.0))
    path = bundle.forward_path or []
    if tr > 0 and fwd is not None and len(path) >= 2 and path[1][2] and path[1][2] > 0 and fwd < tr * path[1][2]:
        return path[1][2] / (1.0 + _DEFAULT_REQUIRED_RETURN), "consensus FY+2 (FY+1 trough), discounted one year"
    return fwd, "consensus"


def _stage_growth(
    bundle: TickerBundle,
    roic: ROICResult,
    aict: AICTResult,
    ta: Optional[TragicAlgebraResult] = None,
) -> tuple[float, float, float]:
    """Return (g1_5, g6_10, g11_15) after the AICT haircut. ROIC caps growth.

    Growth guard (owner, 2026-12-05): when ROIC cannot act as the cap — it is
    <= 0, not computable, or implausible (above `roic_implausible_max`, a
    near-zero or negative capital base) — stage-1 growth is held at the
    terminal rate instead of running on consensus revenue growth alone."""
    fwd = _forward_growth(bundle)
    r = roic.roic
    if r is None or r <= 0 or r > constant("roic_implausible_max", 2.0):
        g1_5 = _TERMINAL_G_BASE
        if fwd is not None:
            g1_5 = max(min(fwd, _TERMINAL_G_BASE), _MIN_GROWTH_Y1_5)
        g1_5 = max(g1_5 * (1.0 - aict.growth_haircut), _MIN_GROWTH_Y1_5)
        return g1_5, _TERMINAL_G_BASE + 0.40 * (g1_5 - _TERMINAL_G_BASE), _TERMINAL_G_BASE
    roic_growth = r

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


def growth_path(
    g1_5: float, g6_10: float, g11_15: float,
    roic: Optional[float] = None,
    cycle: Optional[CapitalCycleResult] = None,
) -> list[float]:
    """Year 1..15 growth. Normal: 5/5/5 steps. Heavy capital-cycle phase:
    linear fade from g1 to terminal by year N, each year capped at ROIC
    fading linearly to the cost of capital over 15 years."""
    if not (cycle and cycle.fade):
        return [g1_5] * 5 + [g6_10] * 5 + [g11_15] * 5
    n = max(2, int(constant("capital_cycle_growth_fade_years", 10)))
    coc = cycle.cost_of_capital if cycle.cost_of_capital is not None else constant(
        "capital_cycle_cost_of_capital", 0.10)
    path = []
    for t in range(1, 16):
        g = g1_5 + (g11_15 - g1_5) * min(t - 1, n - 1) / (n - 1)
        if roic is not None and roic > 0:
            roic_t = roic + (coc - roic) * t / 15.0
            g = min(g, roic_t)
        path.append(g)
    return path


def compute_iv(
    bundle: TickerBundle,
    ta: TragicAlgebraResult,
    roic: ROICResult,
    aict: AICTResult,
    required_return: float = _DEFAULT_REQUIRED_RETURN,
    cycle: Optional[CapitalCycleResult] = None,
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
        na_reason=detail.get("na_reason"),
    )
    if base_oe is None:
        return IV15Result(**common)

    fade = False
    if base_oe > 0:
        g1_5, g6_10, g11_15 = _stage_growth(bundle, roic, aict, ta)
        g_T = _TERMINAL_G_BASE
        path = growth_path(g1_5, g6_10, g11_15, roic.roic, cycle)
        fade = bool(cycle and cycle.fade)
    else:
        g1_5 = g6_10 = g11_15 = 0.0
        g_T = 0.0
        path = [0.0] * 15

    oe_series: list[float] = []
    cur = base_oe
    for g in path:
        cur *= 1.0 + g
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
        terminal_multiple_used=aict.terminal_multiple if w_b > 0 else None,
        capital_cycle_fade=fade,
        growth_path=path,
        **common,
    )


def compute_iv15(
    bundle: TickerBundle,
    ta: TragicAlgebraResult,
    roic: ROICResult,
    aict: AICTResult,
    cycle: Optional[CapitalCycleResult] = None,
) -> IV15Result:
    """Back-compat: defaults to 15% required return."""
    return compute_iv(bundle, ta, roic, aict, required_return=_DEFAULT_REQUIRED_RETURN, cycle=cycle)


def solve_ivb(
    bundle: TickerBundle,
    ta: TragicAlgebraResult,
    roic: ROICResult,
    aict: AICTResult,
    lo: float = 0.001,
    hi: float = 0.30,
    tol: float = 1e-3,
    max_iter: int = 50,
    cycle: Optional[CapitalCycleResult] = None,
) -> Optional[float]:
    """
    Solve for the required return r such that IV_total(r) == current market cap.

    Returns the implied LT annualised return at current price.
      - lo (0.1%)  if IV at lo is still below price (incl. negative IV)
      - hi (30%)   if IV at hi is still above price
      - None       if shares / price missing, or IV15 is N/A
    """
    if not bundle.current_price or not bundle.shares_outstanding:
        return None
    target = bundle.current_price * bundle.shares_outstanding

    def iv_total(rr: float) -> Optional[float]:
        res = compute_iv(bundle, ta, roic, aict, required_return=rr, cycle=cycle)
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
