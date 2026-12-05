"""Loss-maker valuation path (2026-12-04, behind LOSSMAKER_VALUATION, default OFF).

Money-losing companies (negative owner-earnings FCF, net income, EBIT or EBITDA) are valued badly by a DCF that
projects today's margin and by multiples whose denominator is negative. This module is the pure, testable half of
the fix; `run_dcf_agent` wires it in under the flag. Nothing here does I/O.

The path, in owner-rule terms (two-tier valuation: IV = DCF + peer multiples, no overlays):

  1. Detection, from the data: which of the four earnings lines are <= 0, and what KIND of loss-maker it is --
     biopharma (left to the rNPV path), cyclical (left on the normalised / through-cycle legs that already exist),
     structural decline / loss-making mid-cycle (left as today: never mean-reverted to a peer margin), or
     pre-profit growth (the only kind that gets the path-to-profitability DCF).
  2. Path-to-profitability DCF (pre-profit growth only): revenue on the engine's own growth schedule (archetype
     curve and fade, unchanged); the FCF margin converges linearly from the latest year's margin to a steady-state
     margin over RAMP_YEARS and holds. The steady state is derived from the market: the median EBIT margin of the
     PROFITABLE members of the same market+profile peer basket (each member's EV/Revenue over its EV/EBIT), after
     tax -- unless the owner has recorded a target margin for the ticker or profile (valuation_constants), which
     wins. The derivation (members, margins, tax, ramp) is published. GAAP EBIT carries SBC as a cost, so the
     target keeps full SBC (CFA decision). No target -> no path (today's behaviour, said so).
  3. Not-applicable legs: a multiple whose denominator is <= 0 (P/E on a loss, EV/EBITDA on negative EBITDA ...)
     is not computed and not displayed; it is named as not applicable with its denominator, and its weight moves to
     a revenue multiple from the same basket (a cyclical's to its normalised leg when normalised earnings are
     positive -- the existing through-cycle machinery, not a copy of it).
  4. Runway and dilution: cash / annual cash burn (reported FCF, which is cash). Under RUNWAY_THRESHOLD_MONTHS the
     company is assumed to raise enough to restore that runway at spot less ISSUE_DISCOUNT; every leg's per-share
     value becomes (v x N + raise) / (N + new shares) -- an affine map, so the blend moves by exactly the same map.

Method constants ACCEPTED by the owner 2026-12-05 (ramp, scenario ramp, growth and gap phase-in, profitable-year
rule, TTM roll, D7 full cohort and ramp reinvestment; then runway threshold, issue discount, deep-tech and GPU-cloud
routing, the net-cash floor on a path DCF and the fiscal-year base for financials); the rest stay PROPOSED and are
marked so; the owner sets them.
"""
from __future__ import annotations

import math
import os
import statistics
from typing import Any, Iterable, Optional

FLAG = "LOSSMAKER_VALUATION"

#: Owner, 2026-12-05: the ramp scales with the gap between the latest (TTM) margin and the target -- one year per
#: RAMP_PP_PER_YEAR of gap, rounded up, bounded to [RAMP_MIN_YEARS, RAMP_MAX_YEARS]. ACCEPTED (owner, 2026-12-05).
RAMP_PP_PER_YEAR = 0.05
RAMP_MIN_YEARS = 3
RAMP_MAX_YEARS = 10
#: Kept for an owner-set record without its own ramp and for callers that pass no gap (the old fixed 7 years).
RAMP_YEARS = 7
#: Owner, 2026-12-05: bear / bull vary the RAMP (the time to reach the target), not the target. ACCEPTED (owner, 2026-12-05): multipliers
#: on the base ramp, bounded to [RAMP_MIN_YEARS, horizon]: the bear takes half as long again, the bull a quarter less.
SCENARIO_RAMP = {"bear": 1.5, "base": 1.0, "bull": 0.75}
#: Owner, 2026-12-05 (review F5): no growth threshold. The path's weight phases in linearly with revenue growth, from
#: zero at GROWTH_PHASE_LO to full at GROWTH_PHASE_HI (ACCEPTED (owner, 2026-12-05): 5% is about nominal GDP, below which a loss-maker is
#: not growing into a margin; 15% is where the old 10% cut-off sat plus one band of the 5pp ramp step). The 10% cliff
#: moved base IV -17% between 9.95% and 10.0% growth.
GROWTH_PHASE_LO = 0.05
GROWTH_PHASE_HI = 0.15
#: Kept for callers that read it: the growth at which the phase-in is half way (no longer a cut-off).
GROWTH_MIN = 0.10
#: Owner, 2026-12-05 (review F2): eligibility also phases in with the gap between the current owner-earnings margin and
#: the target, from zero at no gap to full at GAP_PHASE_FULL (ACCEPTED (owner, 2026-12-05): 10pp = two years of the 5pp-a-year ramp; a
#: name within two ramp years of the target barely moves on the path). The old gate, the window-mean owner-earnings
#: sign, was a cliff: +0.016% held the DCF at the mean (13.07), -0.004% put it on the path (103.47).
GAP_PHASE_FULL = 0.10
#: ACCEPTED (owner, 2026-12-05): years of operating profit (EBIT > 0) in the window that make a loss a reversal of a
#: profitable business, not a pre-profit one (Meituan: EBIT positive in 2023 and 2024, a loss in 2025 on the delivery
#: subsidy war). Such a name never gets the path to a peer margin; it keeps today's DCF treatment.
PROFIT_HISTORY_YEARS = 2
#: Review F10, ACCEPTED (owner, 2026-12-05): a year counts as profitable only at an EBIT margin of at least 3%. Below it, a
#: one-off (a disposal gain, a reserve release) flips a break-even year's sign: a +0.1% EBIT year is not a profitable
#: business to revert to. Meituan's two profitable years (roughly 5% and 11% operating margins) still clear it.
PROFIT_HISTORY_MARGIN = 0.03
#: ACCEPTED (owner, 2026-12-05): runway (months of cash at the latest year's burn) under which dilution is priced in.
#: Dilution is priced whether IV is above or below the issue price: the raise happens either way (owner, 2026-12-05).
RUNWAY_THRESHOLD_MONTHS = 24
#: ACCEPTED (owner, 2026-12-05): discount to spot at which the assumed raise is placed.
ISSUE_DISCOUNT = 0.10
#: Owner, 2026-12-05: a market-derived target margin, and the revenue-multiple fallback, need an industry or profile
#: basket of at least this many members from the subject's own market (no sector rung, no other market's basket).
MIN_TARGET_PEERS = 5
MIN_BASKET_MEMBERS = 5
#: Bases that describe the subject's own business. "sector" pools a whole sector (RIVN: Toyota, Ferrari, GM).
OWN_BASKET_BASES = ("industry", "profile")
#: Owner, 2026-12-05 (review F5): a loss-making fiscal year with four newer qualifying quarters ALWAYS rolls to TTM
#: (no gap test). The old 50% gap was a cliff: TTM x1.49 -> base 95.82, x1.51 -> 128.66.
STALE_BASE_GAP = 0.0
#: The engine's pre-revenue floor (dcf_agent `is_pre_revenue`, revenue < 10m in the statement currency). A fiscal year
#: under it is never rolled to TTM (owner, 2026-12-05: CRSP), nor is a biopharma (lumpy milestone revenue).
PRE_REVENUE_FLOOR = 10_000_000
#: PROPOSED (2026-12-05): a loss-maker whose own gross margin is below this is a low-gross-margin business
#: (automakers, hardware); its not-applicable weight moves to EV/Gross profit instead of EV/Revenue.
LOW_GROSS_MARGIN = 0.25
GROSS_PROFIT_LEG = "EV/Gross Profit"
#: ACCEPTED by the owner 2026-12-05: the EV/Gross profit median must be stable to one member. Leaving out
#: each member in turn, the highest leave-one-out median over the lowest may not exceed this ratio. The basket itself
#: is already screened at refresh to members with a positive TTM operating margin (`ev_gross_profit_from_ttm`), which
#: is what made the HK auto median 1.73x for XPeng and 3.85x for NIO from one basket (NIO 0.27x and XPeng 4.15x were
#: each other's members). Derivation in docs/LOSSMAKER_VALUATION.md section 3C.
EVGP_LOO_MAX = 1.75
#: Owner, 2026-12-05: a structural decline with an owner-set through-cycle margin record (valuation_constants
#: `turnaround_margins`) is a turnaround, valued on that margin (BA).
TURNAROUND = "turnaround"
#: A member EBIT margin outside this band is a data artefact, not a steady state.
TARGET_MARGIN_BAND = (0.0, 0.60)

#: CFA round 2, D7 (ACCEPTED (owner, 2026-12-05)). The target cohort is the FULL basket, not its profitable survivors:
#: a LOSS-MAKING member of the basket counts at LOSS_MEMBER_MARGIN, the break-even floor (the comps store keeps no
#: negative multiple, so its true margin cannot be read; 0% is the lenient side of it). Dropping it (the old rule)
#: assumed every peer that starts the ramp finishes it. A member with no EV/EBIT reading is loss-making only on the
#: evidence of the same basket's other cells: ROIC at or below zero, or -- with no ROIC reading -- no positive EV/EBITDA
#: or P/E either. MU (P/E 8.6x, ROIC 50%) and PDD (P/E 8.8x) lack an EV/EBIT reading and are profitable: such a member's
#: margin is unreadable and it leaves the cohort, named. LOSSMAKER_FULL_COHORT=off restores the survivor median.
LOSS_MEMBER_MARGIN = 0.0
#: D7: the ramp's reinvestment is read off the company's own MARGINAL sales-to-capital over its last
#: REINVEST_HISTORY_YEARS years -- revenue added / (capex - D&A + working capital absorbed) -- and never below the
#: value-neutral ratio RONIC / target NOPAT margin (growth that earns exactly its cost of capital, the same RONIC the
#: value-driver terminal value uses). Unmeasurable -> the value-neutral ratio. LOSSMAKER_RAMP_REINVEST=off rolls back.
REINVEST_HISTORY_YEARS = 4


def _on(name: str) -> bool:
    return os.getenv(name, "on").strip().lower() not in ("0", "false", "no", "off")


def full_cohort_on() -> bool:
    return _on("LOSSMAKER_FULL_COHORT")


def ramp_reinvest_on() -> bool:
    return _on("LOSSMAKER_RAMP_REINVEST")

#: Gap 7 (ACCEPTED by the owner 2026-12-05): a deep-tech name -- revenue under DEEP_TECH_REVENUE_MULT x the pre-revenue floor, or a
#: window-mean owner-earnings margin below DEEP_TECH_OE_MEAN -- is not the business its FMP industry label describes
#: (JOBY is not an airline; IONQ is not a mature platform). Its profile comes from DEEP_TECH_ROUTES, and only its own
#: profile basket may price a revenue leg or set a path target (never the label's industry basket).
DEEP_TECH_REVENUE_MULT = 10
DEEP_TECH_OE_MEAN = -1.0
#: The OE-mean test applies only under this revenue (US$): a business with billions of revenue and a deep burn history
#: is a grower or a turnaround (ANT: TTM revenue 35.3bn), not a pre-revenue developer.
DEEP_TECH_OE_MAX_REVENUE = 1_000_000_000
#: (FMP industries, sector, profile). First match wins. A deep-tech name under any other label keeps its profile and
#: today's treatment (a software grower or a chipmaker with a deep burn history is not a pre-revenue developer: ANT,
#: WOLF in the 2026-12-05 replay).
DEEP_TECH_ROUTES: tuple = (
    (frozenset({"Airlines, Airports & Air Services", "Aerospace & Defense"}),
     "Industrials", "Pre-revenue Aerospace / eVTOL"),
    (frozenset({"Computer Hardware"}),
     "Tech", "Quantum Computing / Pre-revenue Hardware"),
)
DEEP_TECH_INDUSTRIES = frozenset(i for inds, _s, _p in DEEP_TECH_ROUTES for i in inds)
DEEP_TECH_PROFILES = frozenset(p for _i, _s, p in DEEP_TECH_ROUTES)
#: Gap 7 (ACCEPTED by the owner 2026-12-05): a GPU cloud / AI-hosting business read off its statements -- capex at least
#: GPU_CLOUD_CAPEX_TO_REVENUE of revenue and D&A at least GPU_CLOUD_DA_TO_REVENUE -- under a software, IT-services,
#: hardware or capital-markets label (FMP files the bitcoin-miners-turned-AI-hosts under Financial - Capital Markets).
GPU_CLOUD_PROFILE = ("Tech", "AI Infrastructure / Neocloud")
GPU_CLOUD_CAPEX_TO_REVENUE = 1.0
GPU_CLOUD_DA_TO_REVENUE = 0.20
GPU_CLOUD_INDUSTRIES = frozenset({"Software - Infrastructure", "Software - Application", "Software - Services",
                                  "Information Technology Services", "Computer Hardware",
                                  "Financial - Capital Markets"})
#: Router layers whose profile is a company fact; deep-tech routing never overrides them.
_CURATED_LAYERS = frozenset({"ticker_override", "biopharma_method"})

#: Leg -> the denominator it divides by. Keys of the `denominators` dict `not_applicable_legs` reads.
LEG_DENOMINATOR: dict[str, str] = {
    "P/E": "net_income", "P/E (ops)": "net_income", "P/E (Ops)": "net_income", "P/E (Premium)": "net_income",
    "Forward P/E": "ntm_eps", "PEG": "ntm_eps",
    "EV/EBITDA": "ebitda", "Backlog-Gated EV/EBITDA": "ebitda",
    "Forward EV/EBITDA": "ntm_ebitda",
    "EV/EBIT": "ebit", "EV/EBIT (Pre-bonus)": "ebit", "Forward EV/EBIT": "ntm_ebit",
    "P/E (norm)": "normalized_net_income",
    "EV/EBITDA (norm)": "normalized_ebitda", "EV/EBITDA (Norm)": "normalized_ebitda",
    "FCF Yield": "fcf",
    GROSS_PROFIT_LEG: "gross_profit",
}
#: The normalised spelling a cyclical's not-applicable trailing leg moves to (same map as the cycle-peak swap).
NORMALISED_LEG: dict[str, str] = {
    "P/E": "P/E (norm)", "P/E (ops)": "P/E (norm)", "P/E (Ops)": "P/E (norm)", "P/E (Premium)": "P/E (norm)",
    "Forward P/E": "P/E (norm)", "EV/EBITDA": "EV/EBITDA (norm)", "Forward EV/EBITDA": "EV/EBITDA (norm)",
}
#: Revenue legs a not-applicable weight may roll into, in preference order (the first present on the profile wins;
#: with none present, REVENUE_LEG is added).
REVENUE_LEGS = ("EV/NTM Revenue", "EV/NTM Rev", "EV/Fwd Rev", "EV/Revenue")
REVENUE_LEG = "EV/NTM Revenue"
_DENOM_LABEL = {
    "net_income": "net income (TTM)", "ntm_eps": "NTM EPS (consensus, base)", "ebitda": "EBITDA (TTM)",
    "ntm_ebitda": "NTM EBITDA (consensus, base)", "ebit": "EBIT (TTM)", "ntm_ebit": "NTM EBIT (consensus, base)",
    "normalized_net_income": "normalised net income", "normalized_ebitda": "normalised EBITDA",
    "fcf": "free cash flow (TTM)", "gross_profit": "gross profit (TTM)",
}
#: Denominators stated per share (printed to two decimals, not as a whole number).
_PER_SHARE_DENOMS = frozenset({"ntm_eps"})


def enabled() -> bool:
    """LOSSMAKER_VALUATION=on turns the path on. Default OFF until the owner signs off the before/after."""
    return os.getenv(FLAG, "off").strip().lower() in ("1", "true", "yes", "on")


def _num(v: Any) -> Optional[float]:
    """A finite number, else None (review F9, 2026-12-05: an infinite or NaN input is never a signal or a leg)."""
    if isinstance(v, (int, float)) and not isinstance(v, bool) and math.isfinite(float(v)):
        return float(v)
    return None


# ── 0a. One path decision per issuer (review F8, 2026-12-05) ────────────────

#: HK lines of US-primary issuers the shared table (src/data/dual_listings.py) does not carry, for the loss-maker path
#: only (adding them there would move flag-off segment / consensus resolution). Kingsoft Cloud and Zhihu listed in the
#: US first (2020, 2021); their HK lines followed in 2022.
LOSSMAKER_DUAL_LISTINGS: dict[str, str] = {"03896.HK": "KC", "02390.HK": "ZH"}


def primary_listing(ticker: str) -> Optional[str]:
    """The primary (US) listing when `ticker` is the secondary HK line of a dual-listed issuer, else None."""
    t = str(ticker or "").strip().upper()
    if t in LOSSMAKER_DUAL_LISTINGS:
        return LOSSMAKER_DUAL_LISTINGS[t]
    try:
        from src.data.dual_listings import adr_for
        return adr_for(t)
    except Exception:                                  # noqa: BLE001
        return None


def secondary_listing_problem(ticker: str, basket_market: Optional[str]) -> Optional[str]:
    """Review F8: the path is decided once per issuer, on the primary listing's market basket. A secondary line whose
    target basket comes from its own market (Kingsoft Cloud 3896.HK priced its path on an HKSE application-software
    basket while the KC ADR was refused) is refused with the reason; None when the decision may stand."""
    prim = primary_listing(ticker)
    if not prim:
        return None
    if basket_market and str(basket_market).upper() == "US":
        return None
    return (f"one path decision per issuer: {ticker} is a secondary line of {prim}, so the path is decided on "
            f"{prim}'s US basket, not on a {basket_market or 'local'} basket")


# ── 0. Scope: financials are not on this path (review F3, 2026-12-05) ────────

#: Profiles whose earnings are a balance sheet's spread or an underwriting result: a bank, insurer, lender / consumer
#: finance or managed-care name is never put on the path, never has a leg's weight moved to a revenue or gross-profit
#: multiple, and never gets an equity-raise runway (its operating cash flow carries loan originations and float).
#: LMND (P&C insurer) moved P/E weight to a new EV/NTM Revenue row (+79%); SOFI got a 23.5-month runway.
FINANCIAL_PROFILE_MARKERS = ("Bank", "Insurance", "Lender", "Consumer Finance", "Managed Care", "Mortgage",
                             "Brokerage", "Card Issuer")
#: FMP industries with the same economics, for a profile picked by the classifier ladder.
FINANCIAL_INDUSTRY_MARKERS = ("Bank", "Insurance", "Credit Services", "Mortgage", "Healthcare Plans",
                              "Financial - Credit", "Financial - Mortgages", "Reinsurance")


def financial_reason(profile: Optional[str], industry: Optional[str]) -> Optional[str]:
    """Why a name is a financial outside the loss-maker path (None when it is not). Profile first, then industry."""
    p, i = str(profile or ""), str(industry or "")
    hit = next((m for m in FINANCIAL_PROFILE_MARKERS if m in p), None)
    if hit:
        return f"the {p} profile (a bank, insurer, lender or managed-care business)"
    hit = next((m for m in FINANCIAL_INDUSTRY_MARKERS if m in i), None)
    if hit:
        return f"its industry, {i} (a bank, insurer, lender or managed-care business)"
    return None


# ── 1. Detection ─────────────────────────────────────────────────────────────

def detect(*, latest_oe_margin: Optional[float], mean_oe_margin: Optional[float],
           net_income: Optional[float], ebit: Optional[float], ebitda: Optional[float],
           growth: Optional[float], cycle: Optional[dict] = None, biopharma: bool = False,
           profitable_years: Optional[int] = None, turnaround_margin: Optional[dict] = None,
           financial: Optional[str] = None) -> dict:
    """The loss-maker state, read off the numbers.

    `signals` names every earnings line at or below zero. `is_lossmaker` is any of them. `oe_negative` (the
    window-mean owner-earnings margin <= 0) is what makes the DCF itself unprojectable. `kind`:
      biopharma           -- left to the rNPV path
      financial           -- a bank, insurer, lender or managed-care name (`financial`, review F3): out of scope; no
                             path, no moved weight, no runway
      cyclical            -- profile- or data-cyclical: stays on normalised / through-cycle earnings
      structural_decline  -- a one-way margin slide, or a loss-making mid-cycle: never reverted to a peer margin
      profitable_history  -- at least PROFIT_HISTORY_YEARS years of operating profit in the window (`profitable_years`):
                             a loss after a profitable history (competitive spending, a downturn) is not pre-profit
                             and is never put on the path to a peer margin; today's DCF treatment
      turnaround          -- a structural decline with an owner-set through-cycle margin (`turnaround_margin`, owner
                             2026-12-05: BA): normalised earnings at that margin, never a peer margin
      pre_profit_growth   -- growth >= GROWTH_MIN with the owner-earnings margin <= 0: path-to-profitability DCF
      other               -- a loss-maker none of the above describes: today's DCF treatment
    """
    # The owner-earnings signal reads the window MEAN, the basis the DCF projects (and the OE<=0 cascade's trigger).
    # A latest year alone below zero is a capex-cycle trough (BABA / 9988.HK FY26) that GATE_CAPEX_CYCLE_FADE
    # already handles; it is not a loss-maker. The latest year is where the path STARTS, not what triggers it.
    # Review F9: a non-finite input is no signal (an infinite EBITDA read as a loss, or a NaN as neither).
    latest_oe_margin, mean_oe_margin = _num(latest_oe_margin), _num(mean_oe_margin)
    net_income, ebit, ebitda, growth = _num(net_income), _num(ebit), _num(ebitda), _num(growth)
    sig = {
        "owner_earnings_margin_le0": bool(mean_oe_margin is not None and mean_oe_margin <= 0),
        "net_income_le0": bool(net_income is not None and net_income <= 0),
        "ebit_le0": bool(ebit is not None and ebit <= 0),
        "ebitda_le0": bool(ebitda is not None and ebitda <= 0),
    }
    is_lm = any(sig.values())
    c = cycle or {}
    if not is_lm:
        kind = None
    elif biopharma:
        kind = "biopharma"
    elif financial:
        kind = "financial"
    elif c.get("cyclical") or c.get("data_cyclical"):
        kind = "cyclical"
    elif c.get("structural_decline") or c.get("loss_making_mid_cycle"):
        kind = TURNAROUND if turnaround_margin else "structural_decline"
    elif profitable_years is not None and profitable_years >= PROFIT_HISTORY_YEARS:
        kind = "profitable_history"
    elif growth is not None and growth > GROWTH_PHASE_LO:
        # Review F2 / F5 (owner, 2026-12-05): eligibility is no longer a sign or a threshold; `phase_in` weights the
        # path by growth and by the margin gap to the target, continuously.
        kind = "pre_profit_growth"
    else:
        kind = "other"
    return {"is_lossmaker": is_lm, "signals": sig, "kind": kind, "oe_negative": sig["owner_earnings_margin_le0"],
            "latest_oe_margin": latest_oe_margin, "mean_oe_margin": mean_oe_margin,
            "growth": growth, "cycle_position": c.get("position"), "profitable_years": profitable_years,
            **({"financial": financial} if financial else {})}


# ── 1c. Deep-tech routing and pre-revenue years (gap 7) ─────────────────────

def sub_floor_periods(rows: Iterable[dict]) -> list[str]:
    """Fiscal years (YYYY) whose revenue is reported and under PRE_REVENUE_FLOOR: no margin worth averaging."""
    return [str(r.get("period") or "")[:4] for r in rows or []
            if isinstance(r, dict) and _num(r.get("revenue")) is not None and 0 <= float(r["revenue"]) < PRE_REVENUE_FLOOR]


def drop_sub_floor_revenue(rows: list[dict]) -> list[dict]:
    """The rows with revenue blanked on sub-floor years (the year stays in the window and carries no margin)."""
    return [({**r, "revenue": None} if (_num(r.get("revenue")) is not None and 0 <= float(r["revenue"]) < PRE_REVENUE_FLOOR)
             else r) for r in rows]


def deep_tech_reason(*, revenue_usd: Optional[float], mean_oe_margin: Optional[float]) -> Optional[str]:
    """Why the name is deep tech (gap 7), or None."""
    rv, oe = _num(revenue_usd), _num(mean_oe_margin)
    floor = DEEP_TECH_REVENUE_MULT * PRE_REVENUE_FLOOR
    if rv is not None and rv < floor:
        return f"revenue {rv / 1e6:,.1f}m is under {floor / 1e6:,.0f}m ({DEEP_TECH_REVENUE_MULT}x the pre-revenue floor)"
    if oe is not None and oe < DEEP_TECH_OE_MEAN and rv is not None and rv < DEEP_TECH_OE_MAX_REVENUE:
        return (f"the window-mean owner-earnings margin is {oe:.0%}, below {DEEP_TECH_OE_MEAN:.0%}, on revenue of "
                f"{rv / 1e6:,.0f}m (under {DEEP_TECH_OE_MAX_REVENUE / 1e9:,.0f}bn)")
    return None


def gpu_cloud_reason(*, industry: Optional[str], revenue: Optional[float], capex: Optional[float],
                     da: Optional[float]) -> Optional[str]:
    """Why the statements read as a GPU cloud / AI-hosting build-out (gap 7), or None."""
    rv, cx, d = _num(revenue), _num(capex), _num(da)
    if industry not in GPU_CLOUD_INDUSTRIES or not rv or rv <= 0 or cx is None or d is None:
        return None
    ci, di = abs(cx) / rv, abs(d) / rv
    if ci >= GPU_CLOUD_CAPEX_TO_REVENUE and di >= GPU_CLOUD_DA_TO_REVENUE:
        return (f"capex is {ci:.0%} of revenue and D&A {di:.0%} (at least {GPU_CLOUD_CAPEX_TO_REVENUE:.0%} and "
                f"{GPU_CLOUD_DA_TO_REVENUE:.0%}) under the {industry} label: a GPU cloud / AI-hosting build-out")
    return None


def deep_tech_route(*, winner: Optional[str], profile: Optional[str], industry: Optional[str],
                    revenue_usd: Optional[float], mean_oe_margin: Optional[float], revenue: Optional[float] = None,
                    capex: Optional[float] = None, da: Optional[float] = None) -> Optional[dict]:
    """The profile a deep-tech or GPU-cloud name routes to (gap 7), or None to keep the assigned one.

    {sector, profile, reason, deep_tech (bool)}. Only a label in DEEP_TECH_ROUTES is read for deep tech; `revenue_usd`
    may be a callable (evaluated only then, so a name under any other label costs no FX lookup). A curated profile
    (ticker override, biopharma method) is a company fact and is never moved."""
    if winner in _CURATED_LAYERS:
        return None
    if industry in DEEP_TECH_INDUSTRIES:
        rv = revenue_usd() if callable(revenue_usd) else revenue_usd
        dt = deep_tech_reason(revenue_usd=rv, mean_oe_margin=mean_oe_margin)
        if dt:
            for inds, sec, prof in DEEP_TECH_ROUTES:
                if industry in inds:
                    return {"sector": sec, "profile": prof, "deep_tech": True,
                            "reason": f"deep tech ({dt}); the {industry} label routes to {prof}"}
    gc = gpu_cloud_reason(industry=industry, revenue=revenue, capex=capex, da=da)
    if gc and profile != GPU_CLOUD_PROFILE[1]:
        return {"sector": GPU_CLOUD_PROFILE[0], "profile": GPU_CLOUD_PROFILE[1], "deep_tech": False, "reason": gc}
    return None


def _home_market(cell: dict) -> Optional[str]:
    """The listing market of a cross-market basket held under XMKT for one market's names (`home`), else None."""
    try:
        from src.data.regional_comps import CROSS_MARKET_BASKETS, CROSS_MARKET_EXCHANGE
    except Exception:                                      # noqa: BLE001
        return None
    if str(cell.get("exchange") or "") != CROSS_MARKET_EXCHANGE:
        return None
    return (CROSS_MARKET_BASKETS.get(str(cell.get("key") or "")) or {}).get("home")


# ── 2. Steady-state target margin and the path ──────────────────────────────

def basket_problem(cell: Optional[dict], *, market: Optional[str] = None, min_members: int = MIN_BASKET_MEMBERS,
                   profile_is_own: bool = True, own_profile_only: Any = False) -> Optional[str]:
    """Why a peer-basket cell may NOT carry a loss-maker's target or its moved weight, or None when it may.

    Owner rule (2026-12-05): an industry or profile basket of at least `min_members` members from the subject's own
    market. A sector basket pools businesses the subject is not (RIVN's sector basket held Toyota, Ferrari and GM); a
    static table is not a market reading; a profile the classifier ladder picked from financial shape alone is not the
    subject's own business (GRAB, no assigned profile, landed on Mature SaaS); another market's basket is borrowed.
    `own_profile_only` (gap 7): True, or the basket keys that are the subject's own -- only such a profile basket
    qualifies."""
    c = cell or {}
    b = c.get("basis")
    if b not in OWN_BASKET_BASES:
        return (f"the basket is a {b} basket ({c.get('key') or 'no key'}), not an industry or profile basket"
                if b else "no live peer basket")
    if b == "profile" and not profile_is_own:
        return (f"the {c.get('key')} profile basket comes from the classifier's fallback ladder, not an assigned "
                f"profile, so it does not describe this business")
    if own_profile_only:
        # Gap 7 (2026-12-05): a deep-tech or GPU-cloud name is not the business its FMP label pools (JOBY's airlines,
        # CRWV's software houses), nor another profile's basket (IONQ's Mature Platform); only its own describes it.
        _keys = None if own_profile_only is True else {str(k) for k in own_profile_only if k}
        if b != "profile" or (_keys is not None and str(c.get("key")) not in _keys):
            return (f"the {c.get('key')} basket is not this deep-tech / GPU-cloud name's own profile basket"
                    + (f" ({', '.join(sorted(_keys))})" if _keys else ""))
    if market and c.get("exchange") and str(c.get("exchange")) != str(market) and _home_market(c) != str(market):
        return f"the basket is from {c.get('exchange')}, not the subject's own market ({market})"
    n = len([m for m in (c.get("members_used") or []) if isinstance(m, dict)]) or int(c.get("peer_count") or 0)
    if n < min_members:
        return f"the {c.get('key')} basket has {n} member(s), fewer than {min_members}"
    return None


def evgp_stability_problem(cell: Optional[dict], *, max_ratio: float = EVGP_LOO_MAX) -> Optional[str]:
    """Why an EV/Gross profit basket's median is not stable enough to price a leg, or None.

    Leave each member out in turn and take the median of the rest: when the highest of those medians exceeds the
    lowest by more than `max_ratio`, one member decides the multiple (PROPOSED guard, owner 2026-12-05). The record
    carries the leave-one-out range either way via `evgp_stability`."""
    st = evgp_stability(cell)
    if st is None:
        return None
    if st["ratio"] > max_ratio:
        return (f"the {(cell or {}).get('key')} EV/Gross profit median is unstable: leaving one member out moves it "
                f"between {st['low']:.2f}x and {st['high']:.2f}x ({st['ratio']:.2f}x, limit {max_ratio:.2f}x)")
    return None


def evgp_stability(cell: Optional[dict]) -> Optional[dict]:
    """{low, high, ratio, n} of the leave-one-out medians of a basket cell's member values, or None (< 3 members)."""
    vals = sorted(float(m["value"]) for m in ((cell or {}).get("members_used") or [])
                  if isinstance(m, dict) and isinstance(m.get("value"), (int, float)) and m["value"] > 0)
    if len(vals) < 3:
        return None
    meds = [statistics.median(vals[:i] + vals[i + 1:]) for i in range(len(vals))]
    lo, hi = min(meds), max(meds)
    return {"low": lo, "high": hi, "ratio": (hi / lo) if lo > 0 else float("inf"), "n": len(vals)}


def peer_target_margin(comp_basis: Optional[dict], *, tax_rate: float, tax_source: str = "",
                       owner: Optional[dict] = None, market: Optional[str] = None, profile_is_own: bool = True,
                       why: Optional[list] = None, own_profile_only: Any = False) -> Optional[dict]:
    """The steady-state margin the path converges to, with its derivation.

    Owner-set first (`owner` = valuation_constants.target_margin(ticker, profile): an EBIT margin the owner
    recorded). Else the market: per member of the subject's own peer basket, EBIT margin = EV/Revenue / EV/EBIT
    (one EV, so the ratio is EBIT / revenue). EV/EBIT exists only for members with a positive EBIT margin, so the
    set is the basket's PROFITABLE members. Both readings must come from ONE industry or profile basket of the
    subject's own market (`basket_problem`), and at least MIN_TARGET_PEERS members must carry both. None when
    neither exists; `why` (a list) receives the reason.
    The FCF-margin target is the EBIT margin after tax (NOPAT margin), the basis `Rev DCF (Target Margin)` uses.
    """
    tax = min(max(float(tax_rate), 0.0), 0.5)
    if owner and isinstance(owner.get("ebit_margin"), (int, float)):
        m = float(owner["ebit_margin"])
        t_ = float(owner.get("tax_rate", tax)) if isinstance(owner.get("tax_rate"), (int, float)) else tax
        return {"ebit_margin": m, "tax_rate": t_, "fcf_margin": m * (1.0 - t_), "source": "owner-set",
                "basis": f"owner-recorded target EBIT margin ({owner.get('source') or 'valuation_constants'})"
                         + (f": {owner['basis']}" if owner.get("basis") else ""),
                "members": [], "status": "accepted",
                **({"ramp_years": int(owner["ramp_years"])} if isinstance(owner.get("ramp_years"), int) else {})}
    cb = comp_basis or {}
    a, b = cb.get("ev_revenue") or {}, cb.get("ev_ebit") or {}

    def _no(reason: str) -> None:
        if why is not None:
            why.append(reason)
        return None

    for lbl, cell in (("EV/Revenue", a), ("EV/EBIT", b)):
        prob = basket_problem(cell, market=market, min_members=MIN_TARGET_PEERS, profile_is_own=profile_is_own,
                              own_profile_only=own_profile_only)
        if prob:
            return _no(f"{lbl}: {prob}")
    if (a.get("basis"), a.get("key"), a.get("exchange")) != (b.get("basis"), b.get("key"), b.get("exchange")):
        return _no(f"EV/Revenue ({a.get('key')}) and EV/EBIT ({b.get('key')}) come from different baskets, so no "
                   f"member margin can be read off one EV")
    ma = {m.get("symbol"): _num(m.get("value")) for m in (a.get("members_used") or []) if isinstance(m, dict)}
    rows = []
    for m in (b.get("members_used") or []):
        if not isinstance(m, dict):
            continue
        s, eb = m.get("symbol"), _num(m.get("value"))
        er = ma.get(s)
        if er and eb and eb > 0:
            mg = er / eb
            if TARGET_MARGIN_BAND[0] < mg < TARGET_MARGIN_BAND[1]:
                rows.append({"symbol": s, "name": m.get("name") or s, "ev_revenue": round(er, 4),
                             "ev_ebit": round(eb, 4), "ebit_margin": round(mg, 4)})
    if len(rows) < MIN_TARGET_PEERS:
        return _no(f"{len(rows)} profitable member(s) of {b.get('key')} carry both EV/Revenue and EV/EBIT, fewer "
                   f"than {MIN_TARGET_PEERS}")
    m_surv = statistics.median(r["ebit_margin"] for r in rows)
    # D7: the loss-making members of the same basket (an EV/Revenue reading, no positive EV/EBIT one). A member whose
    # positive EV/EBIT gives a margin outside the band is a data artefact and leaves the cohort altogether.
    eb_pos = {m.get("symbol") for m in (b.get("members_used") or [])
              if isinstance(m, dict) and (_num(m.get("value")) or 0.0) > 0}
    same = (b.get("basis"), b.get("key"), b.get("exchange"))

    def _cell(name: str) -> dict:
        c_ = cb.get(name) or {}
        if (c_.get("basis"), c_.get("key"), c_.get("exchange")) != same:
            return {}
        return {m.get("symbol"): _num(m.get("value")) for m in (c_.get("members_used") or []) if isinstance(m, dict)}
    roic, ebitda_m, pe_m = _cell("roic"), _cell("ev_ebitda"), _cell("pe")

    def _is_loss(s_: str) -> bool:
        r_ = roic.get(s_)
        if r_ is not None:
            return r_ <= 0
        return not ((ebitda_m.get(s_) or 0.0) > 0 or (pe_m.get(s_) or 0.0) > 0)
    no_ebit = [s_ for s_, er_ in ma.items() if er_ and er_ > 0 and s_ not in eb_pos]
    unreadable = [s_ for s_ in no_ebit if not _is_loss(s_)]
    loss = [{"symbol": s_, "name": next((m.get("name") for m in (a.get("members_used") or [])
                                          if isinstance(m, dict) and m.get("symbol") == s_), None) or s_,
             "ev_revenue": round(ma[s_], 4), "ebit_margin": LOSS_MEMBER_MARGIN, "loss_making": True,
             "evidence": (f"ROIC {roic[s_]:.1%}" if roic.get(s_) is not None else "no positive EV/EBIT, EV/EBITDA or P/E")}
            for s_ in no_ebit if _is_loss(s_)]
    full = full_cohort_on()
    m = statistics.median([r["ebit_margin"] for r in rows] + ([LOSS_MEMBER_MARGIN] * len(loss) if full else []))
    key_ = b.get('key') or 'the peer basket'
    cohort = {"rule": ("full basket: loss-making members at the break-even floor" if full
                       else "profitable members only (LOSSMAKER_FULL_COHORT=off)"),
              "members": len(rows) + len(loss), "profitable": len(rows), "loss_making": len(loss),
              "loss_making_members": [r_["symbol"] for r_ in loss], "loss_member_margin": LOSS_MEMBER_MARGIN,
              "margin_unreadable": unreadable,
              "profitable_median": round(m_surv, 6), "full_median": round(statistics.median(
                  [r["ebit_margin"] for r in rows] + [LOSS_MEMBER_MARGIN] * len(loss)), 6), "status": "ACCEPTED"}
    if m <= 0:
        return _no(f"the median EBIT margin of the full {key_} basket is {m:.1%}: {len(loss)} of "
                   f"{len(rows) + len(loss)} members are not profitable (profitable members alone {m_surv:.1%})")
    where = f"{key_} ({b.get('exchange') or 'subject market'})"
    basis = (f"median EBIT margin of the full {where} basket: {len(rows) + len(loss)} members, {len(rows)} profitable "
             f"(each EV/Revenue / EV/EBIT) and {len(loss)} not profitable, counted at {LOSS_MEMBER_MARGIN:.0%}; the "
             f"profitable members alone give {m_surv:.1%}"
             + (f"; {len(unreadable)} profitable on ROIC / P/E but with no EV/EBIT reading left out "
                f"({', '.join(unreadable[:4])})" if unreadable else "") if full else
             f"median EBIT margin of the {len(rows)} profitable members of {where}, each EV/Revenue / EV/EBIT "
             f"({len(loss)} loss-making member(s) left out: survivorship)")
    return {"ebit_margin": round(m, 6), "tax_rate": tax, "fcf_margin": round(m * (1.0 - tax), 6),
            "source": "peer basket",
            "basis": f"{basis}; after tax at {tax:.1%}{(' (' + tax_source + ')') if tax_source else ''}",
            "key": b.get("key"), "exchange": b.get("exchange"), "members": rows + (loss if full else []),
            "cohort": cohort, "status": "ACCEPTED"}


def sales_to_capital(series: Iterable[dict], *, years: int = REINVEST_HISTORY_YEARS) -> dict:
    """D7: the company's MARGINAL sales-to-capital -- revenue added over the window / net reinvestment in it (capex
    less D&A, plus working capital absorbed: the cash-flow statement's change in working capital, negative when cash
    is absorbed). A record with `value` None and a `reason` when the window does not measure it (revenue did not
    grow, net reinvestment was not positive, or capex / D&A are missing)."""
    rows = [r for r in (series or []) if isinstance(r, dict)][-(int(years) + 1):]
    if len(rows) < 2:
        return {"value": None, "reason": "fewer than two fiscal years on file"}
    r0, r1 = _num(rows[0].get("revenue")), _num(rows[-1].get("revenue"))
    reinv, capex_net, capex_gross, wc_missing = 0.0, 0.0, 0.0, 0
    for r in rows[1:]:
        cx, da = _num(r.get("capital_expenditure")), _num(r.get("depreciation_and_amortization"))
        if cx is None or da is None:
            return {"value": None, "reason": f"capex or D&A missing for {r.get('period') or 'a year'} in the window"}
        cwc = _num(r.get("change_in_working_capital"))
        wc_missing += cwc is None
        reinv += abs(cx) - da - (cwc or 0.0)
        capex_net += abs(cx) - da
        capex_gross += abs(cx)
    rec = {"years": len(rows) - 1, "from": rows[0].get("period"), "to": rows[-1].get("period"),
           "delta_revenue": None if (r0 is None or r1 is None) else r1 - r0, "net_reinvestment": reinv,
           "working_capital_missing_years": wc_missing}
    if r0 is None or r1 is None or r1 <= r0:
        return {**rec, "value": None, "reason": "revenue did not grow over the window"}
    # A growing company whose working capital RELEASED cash (deferred revenue, payables) still needs the capital its
    # growth uses: the ladder drops the release first, then D&A, and reads gross capex last -- each a larger charge.
    for amt, basis in ((reinv, "revenue added / (capex - D&A + working capital absorbed)"),
                       (capex_net, "revenue added / (capex - D&A); working capital released cash and is not credited"),
                       (capex_gross, "revenue added / gross capex; capex did not exceed D&A and working capital "
                                     "released cash, so neither is credited")):
        if amt > 0:
            return {**rec, "value": (r1 - r0) / amt, "basis": basis, "reason": None}
    return {**rec, "value": None, "reason": "no capex on file in the window"}


def ramp_reinvestment(path: list, growth: list, *, ramp_years: int, s2c_ratio: Optional[float],
                      nopat_margin: float, ronic: float) -> tuple[list, dict]:
    """D7: the path's FCF margin net of the reinvestment its growth needs. Year t's FCF target is the NOPAT target less
    g_t / ((1 + g_t) x S/C) of revenue; the path reaches that target as it reaches the margin (the start margin is
    already net of today's reinvestment, so the deduction phases in with the ramp: x min(t, n) / n). S/C is the measured
    marginal ratio, never below the value-neutral RONIC / NOPAT margin; the value-neutral ratio when unmeasured.
    A shrinking year releases nothing here (growth below zero deducts zero)."""
    neutral = (float(ronic) / float(nopat_margin)) if (nopat_margin and nopat_margin > 0 and ronic and ronic > 0) else None
    sc = _num(s2c_ratio)
    if sc is not None and sc > 0:
        used, src = ((sc, "measured marginal sales-to-capital") if (neutral is None or sc >= neutral) else
                     (neutral, f"value-neutral floor (measured {sc:.2f} would have growth destroy value)"))
    elif neutral is not None:
        used, src = neutral, "value-neutral RONIC / NOPAT margin (sales-to-capital not measurable)"
    else:
        return list(path), {"applied": False, "reason": "no positive target NOPAT margin or RONIC"}
    n = max(int(ramp_years), 1)
    ded = []
    for t, (m_, g_) in enumerate(zip(path, list(growth) + [growth[-1] if growth else 0.0] * len(path)), start=1):
        g = max(float(g_ or 0.0), 0.0)
        ded.append(g / ((1.0 + g) * used) * min(t, n) / n)
    out = [m_ - d_ for m_, d_ in zip(path, ded)]
    return out, {"applied": True, "sales_to_capital": round(used, 4), "source": src,
                 "value_neutral": None if neutral is None else round(neutral, 4), "ronic": round(float(ronic), 4),
                 "deduction": [round(d_, 6) for d_ in ded], "status": "ACCEPTED"}


def ramp_years(start: float, target: float, *, per_year: float = RAMP_PP_PER_YEAR,
               lo: int = RAMP_MIN_YEARS, hi: int = RAMP_MAX_YEARS) -> int:
    """Owner, 2026-12-05: years to the target scale with the gap -- one year per `per_year` of margin, rounded up,
    within [lo, hi]. A -13pp start against a 22% target (35pp) takes 7 years; a -93% start is held to `hi`."""
    gap = abs(float(target) - float(start))
    return int(min(max(math.ceil(round(gap / per_year, 9)), lo), hi))


def scenario_ramps(base_ramp: int, *, horizon: int) -> dict:
    """Bear / base / bull ramp lengths (owner, 2026-12-05: scenarios vary the time to the target, not the target).
    Each is the base ramp times SCENARIO_RAMP, rounded, within [RAMP_MIN_YEARS, horizon].

    Review F10 (2026-12-05): a slower-than-base ramp (the bear) may run PAST the horizon, up to horizon x its
    multiplier: a base ramp at the 10-year cap left bear == base (one path, one value). A ramp longer than the horizon
    ends the last projected year short of the target, and the terminal year carries that margin."""
    return {sc: int(min(max(round(base_ramp * k), RAMP_MIN_YEARS),
                        int(math.ceil(horizon * k)) if k > 1 else horizon))
            for sc, k in SCENARIO_RAMP.items()}


def margin_path(start: float, target: float, *, ramp_years: int = RAMP_YEARS, years: int = 10) -> list[float]:
    """FCF margin per projection year: linear from `start` to `target` over `ramp_years`, then held. A start above
    the target fades DOWN to it (owner, 2026-12-05: XPeng's +6.2% latest margin is no longer cut to the 3.1% target
    in year 0). Year 1 already moves one step: the latest audited (or TTM) year is year 0."""
    s = float(start)
    n = max(int(ramp_years), 1)
    return [s + (float(target) - s) * min(t, n) / n for t in range(1, years + 1)]


def phase_in(*, growth: Optional[float], start: Optional[float], target: Optional[float],
             lo: float = GROWTH_PHASE_LO, hi: float = GROWTH_PHASE_HI, gap_full: float = GAP_PHASE_FULL) -> dict:
    """The path's weight in [0, 1] (owner, 2026-12-05, review F2 / F5): growth phases in linearly from `lo` to `hi`,
    and the gap between the start margin and the target from 0 to `gap_full`; the weight is the product. The DCF runs
    on today's margin schedule plus `weight` x (the path's schedule - today's), so the value moves continuously from
    today's treatment (weight 0) to the full path (weight 1); where today's treatment has no DCF, the DCF legs carry
    `weight` of their profile weight."""
    g, a, t = _num(growth), _num(start), _num(target)
    fg = 0.0 if g is None else min(max((g - lo) / (hi - lo), 0.0), 1.0)
    fm = 0.0 if (a is None or t is None) else min(max((t - a) / gap_full, 0.0), 1.0)
    return {"weight": round(fg * fm, 6), "growth_factor": round(fg, 6), "gap_factor": round(fm, 6),
            "growth": g, "gap": (round(t - a, 6) if (a is not None and t is not None) else None),
            "growth_band": [lo, hi], "gap_full": gap_full, "status": "ACCEPTED"}


# ── 2b. A stale annual base and the subject's own market ────────────────────

#: Flow lines that roll to the trailing four quarters when the latest fiscal year is stale (balance-sheet lines take
#: the newest quarter). Per-share dividends are a flow too.
TTM_FLOW_FIELDS = ("revenue", "free_cash_flow", "ebitda", "net_income", "pretax_income", "income_tax_expense",
                   "dividends_and_distributions", "dividends_per_share", "capital_expenditure", "ebit",
                   "operating_income", "interest_expense", "research_and_development", "stock_based_compensation",
                   "depreciation_and_amortization", "operating_cash_flow", "change_in_working_capital",
                   "interest_income", "provision_for_loan_losses", "other_operating_expenses", "operating_expense",
                   "gross_profit", "cost_of_revenue", "share_buyback")


def ttm_base(annual: list, quarters: list, *, gap: float = STALE_BASE_GAP) -> Optional[dict]:
    """Whether the latest fiscal year is a stale valuation base, and the trailing-twelve-month row that replaces it.

    `annual` and `quarters` are provider line items, newest first. Applies only when the four newest quarters are
    newer than the fiscal year end, consecutive (75-105 days apart: a half-yearly reporter's rows are not quarters)
    and all carry positive revenue, and TTM revenue differs from the fiscal year's by at least `gap`. The row is the
    newest quarter (its balance sheet) with each flow summed over the four quarters; a flow missing in any quarter
    keeps the fiscal-year figure and is named. Returns {"row": {field: value}, "record": {...}} or None."""
    from datetime import date as _date

    def _d(x):
        try:
            return _date.fromisoformat(str(getattr(x, "report_period", "") or "")[:10])
        except ValueError:
            return None
    if not annual or len(quarters or []) < 4:
        return None
    fy = annual[0]
    fy_d = _d(fy)
    q4 = sorted([q for q in quarters if _d(q)], key=_d, reverse=True)[:4]
    if fy_d is None or len(q4) < 4 or _d(q4[0]) <= fy_d:
        return None
    ds = [_d(q) for q in q4]
    if not all(75 <= (a - b).days <= 105 for a, b in zip(ds, ds[1:])):
        return None
    # Scope (2026-12-05): a loss-making fiscal year only (net income or EBIT <= 0). Rolled for every name, the
    # golden MU (a memory cyclical into its peak) went from 181 to 498: a profitable cyclical's TTM is the cycle
    # machinery's question, not a stale base. Extending the roll beyond loss-makers is an owner decision.
    ni, eb = _num(getattr(fy, "net_income", None)), _num(getattr(fy, "ebit", None))
    if not ((ni is not None and ni <= 0) or (eb is not None and eb <= 0)):
        return None
    revs = [_num(getattr(q, "revenue", None)) for q in q4]
    fy_rev = _num(getattr(fy, "revenue", None))
    if any(r is None or r <= 0 for r in revs) or not fy_rev or fy_rev <= 0:
        return None
    ttm_rev = sum(revs)
    if abs(ttm_rev / fy_rev - 1.0) < gap:
        return None
    row: dict = {}
    kept_annual = []
    for f in TTM_FLOW_FIELDS:
        vals = [_num(getattr(q, f, None)) for q in q4]
        if all(v is not None for v in vals):
            row[f] = sum(vals)
        else:
            fv = _num(getattr(fy, f, None))
            if fv is not None:
                row[f] = fv
                kept_annual.append(f)
    # Review F5 (owner, 2026-12-05): growth on the same basis as the base -- the trailing four quarters over the four
    # before them when eight consecutive quarters are on file, else TTM over the fiscal year annualised over the span.
    growth_ttm, growth_basis = None, None
    q8 = sorted([q for q in quarters if _d(q)], key=_d, reverse=True)[:8]
    d8 = [_d(q) for q in q8]
    r8 = [_num(getattr(q, "revenue", None)) for q in q8]
    if (len(q8) == 8 and all(75 <= (a - b).days <= 105 for a, b in zip(d8, d8[1:]))
            and all(r is not None and r > 0 for r in r8)):
        growth_ttm, growth_basis = sum(r8[:4]) / sum(r8[4:]) - 1.0, "TTM over the prior twelve months"
    else:
        span = (ds[0] - fy_d).days
        if span >= 75:
            growth_ttm = (ttm_rev / fy_rev) ** (365.0 / span) - 1.0
            growth_basis = f"TTM over the fiscal year, annualised over {span} days"
    return {"row": row, "record": {
        "applied": True, "fiscal_year_end": str(fy_d), "fiscal_year_revenue": fy_rev,
        "growth": (round(growth_ttm, 6) if growth_ttm is not None else None), "growth_basis": growth_basis,
        "quarters": [str(d) for d in reversed(ds)], "ttm_revenue": ttm_rev,
        "ratio": round(ttm_rev / fy_rev, 4), "threshold": gap, "kept_annual": kept_annual, "status": "ACCEPTED"}}


#: Domicile country (FMP profile `country`) -> the statutory-tax market key the engine's table uses.
_DOMICILE_TAX_MARKET = {"US": "US", "HK": "HK", "SG": "SG", "CN": "CN", "JP": "JP"}


def domicile_tax_market(country: Optional[str]) -> Optional[str]:
    """The market whose statutory rate a company with no filed rate pays: its domicile (GRAB, Singapore: 17%, not the
    US 21% of its NASDAQ listing). None when the domicile is unknown or has no statutory rate on file."""
    return _DOMICILE_TAX_MARKET.get(str(country or "").strip().upper()) or None


def use_gross_profit_leg(gross_profit: Optional[float], revenue: Optional[float]) -> bool:
    """Owner, 2026-12-05: a low-gross-margin loss-maker (automakers, hardware) moves its not-applicable weight to
    EV/Gross profit. Read from the company's own gross margin, never a ticker list."""
    gp, rv = _num(gross_profit), _num(revenue)
    return bool(rv and rv > 0 and gp is not None and gp / rv < LOW_GROSS_MARGIN)


# ── 3. Not-applicable legs ───────────────────────────────────────────────────

def denominators(most_recent: dict, forward_consensus: Optional[dict]) -> dict:
    """The denominators `not_applicable_legs` reads, off the engine's latest row and its base-case consensus."""
    mr, fc = most_recent or {}, forward_consensus or {}
    out = {k: mr.get(f) for k, f in (("net_income", "net_income"), ("ebitda", "ebitda"), ("ebit", "ebit"),
                                     ("fcf", "free_cash_flow"), ("gross_profit", "gross_profit"))}
    out.update({k: (fc.get(f) or {}).get("base") for k, f in (("ntm_eps", "eps"), ("ntm_ebitda", "ebitda"),
                                                             ("ntm_ebit", "ebit"))})
    for k in ("normalized_net_income", "normalized_ebitda"):
        out[k] = mr.get(k)
    return out


def not_applicable_legs(methods: Iterable[dict], denominators: dict, *, kind: Optional[str] = None,
                        revenue_leg: str = REVENUE_LEG, revenue_block: Optional[str] = None,
                        gross_profit: bool = False) -> tuple[list[dict], list[dict]]:
    """(new method rows, not-applicable records).

    A row whose leg divides by a denominator that is known and <= 0 is not applicable. Its weight (and anchor) moves:
      * for a cyclical or a profitable history (owner, 2026-12-05: INTC, CRWD), to the normalised leg when that
        leg's own denominator is positive (it is added if absent); a profitable history with no positive normalised
        leg keeps today's treatment (renormalised), never a revenue multiple;
      * with `gross_profit` (a low-gross-margin loss-maker), to GROSS_PROFIT_LEG (added if absent);
      * otherwise to the profile's revenue legs pro rata (REVENUE_LEGS), or to a new `revenue_leg` row.
    `revenue_block` (the reason no qualifying revenue / gross-profit basket exists) keeps today's treatment for
    the legs that would have moved there: the row stays, prices nothing (its own None-return or a dropped
    non-positive value) and its weight is renormalised over the survivors as today; the record says why.
    An unknown denominator (None) is left alone: that leg's own None-return already handles a missing input.
    Returns NEW dicts; the profile registry is never mutated.
    """
    rows = [dict(m) for m in (methods or []) if isinstance(m, dict)]
    out_na: list[dict] = []
    keep: list[dict] = []
    moved: list[tuple[str, float, bool]] = []          # (target leg, weight, anchor)
    for m in rows:
        name = m.get("name")
        den_key = LEG_DENOMINATOR.get(name)
        if den_key is None and not m.get("implementable", True):
            den_key = LEG_DENOMINATOR.get(m.get("proxy"))
        den = _num(denominators.get(den_key)) if den_key else None
        if den is None or den > 0:
            keep.append(m)
            continue
        w = float(m.get("weight") or 0.0)
        dest = None
        if kind in ("cyclical", "profitable_history", TURNAROUND) and name in NORMALISED_LEG:
            nk = LEG_DENOMINATOR.get(NORMALISED_LEG[name])
            nd = _num(denominators.get(nk))
            if nd is not None and nd > 0:
                dest = NORMALISED_LEG[name]
        rec = {"method": name, "weight": round(w, 6), "denominator": _DENOM_LABEL.get(den_key, den_key),
               "denominator_value": den, "per_share": den_key in _PER_SHARE_DENOMS, "reason": "not_applicable",
               "moved_to": dest or "revenue multiple"}
        _block = revenue_block
        if not dest and kind in ("profitable_history", TURNAROUND):
            _block = (f"a {kind.replace('_', ' ')} is valued on its normalised earnings, never a revenue multiple, and no "
                      "positive normalised leg prices this one")
        if not dest and _block:
            # Today's treatment: the row stays and drops on its own; its weight is renormalised, not moved.
            rec.update({"moved_to": None, "kept_reason": _block})
            keep.append(m)
            out_na.append(rec)
            continue
        out_na.append(rec)
        moved.append((dest or "", w, bool(m.get("anchor"))))
    if not moved:
        return keep, out_na
    by_name = {m.get("name"): m for m in keep}
    gp_den = _num(denominators.get("gross_profit"))
    if gross_profit and gp_den is not None and gp_den > 0:
        rev_present = [GROSS_PROFIT_LEG] if GROSS_PROFIT_LEG in by_name else []
        revenue_leg = GROSS_PROFIT_LEG
    else:
        rev_present = [n for n in REVENUE_LEGS if n in by_name]
    for dest, w, anchor in moved:
        if dest:
            if dest in by_name:
                by_name[dest]["weight"] = round(float(by_name[dest].get("weight") or 0.0) + w, 6)
                by_name[dest]["anchor"] = bool(by_name[dest].get("anchor")) or anchor
            else:
                row = {"name": dest, "weight": round(w, 6), "implementable": True, "anchor": anchor}
                keep.append(row)
                by_name[dest] = row
            continue
        if rev_present:
            tw = sum(float(by_name[n].get("weight") or 0.0) for n in rev_present)
            for n in rev_present:
                share = (w * float(by_name[n].get("weight") or 0.0) / tw) if tw > 0 else w / len(rev_present)
                by_name[n]["weight"] = round(float(by_name[n].get("weight") or 0.0) + share, 6)
            if anchor:
                by_name[rev_present[0]]["anchor"] = True
        else:
            row = {"name": revenue_leg, "weight": round(w, 6), "implementable": True, "anchor": anchor}
            keep.append(row)
            by_name[revenue_leg] = row
            rev_present = [revenue_leg]
    for r in out_na:
        if r["moved_to"] == "revenue multiple":
            r["moved_to"] = ", ".join(rev_present)
    return keep, out_na


#: Leg -> the peer-dict fields it prices on (any one from the subject's own profile basket qualifies).
LEG_PEER_FIELDS: dict[str, tuple[str, ...]] = {
    "EV/Revenue": ("ev_revenue",), "EV/NTM Revenue": ("ev_revenue_ntm",), "EV/NTM Rev": ("ev_revenue_ntm",),
    "EV/Fwd Rev": ("ev_revenue_ntm",), GROSS_PROFIT_LEG: ("ev_gross_profit",),
    "EV/EBITDA": ("ev_ebitda",), "Forward EV/EBITDA": ("ev_ebitda_ntm",), "EV/EBIT": ("ev_ebit",),
    "P/E": ("pe",), "Forward P/E": ("pe_ntm", "pe"), "P/BV": ("pb",), "FCF Yield": ("fcf_yield",),
}


def foreign_basket_legs(methods: Iterable[dict], comp_basis: Optional[dict], *, basket: Optional[str] = None,
                        market: Optional[str] = None, own_keys: Any = True) -> tuple[list[dict], list[dict]]:
    """(rows kept, refused records) for a deep-tech / GPU-cloud profile (gap 7): a peer leg whose multiple does not
    come from the subject's own profile basket (`own_keys`) is dropped (its weight renormalises over the survivors)
    instead of pricing on the label's industry basket, another profile's basket or the static table. Legs with no
    peer field (DCF, add-ons) stay."""
    cb = comp_basis or {}
    keep, refused = [], []
    for m in (dict(x) for x in (methods or []) if isinstance(x, dict)):
        fields = LEG_PEER_FIELDS.get(m.get("name"))
        if not fields:
            keep.append(m)
            continue
        cells = [cb.get(f) or {} for f in fields]
        own = [c for c in cells if not basket_problem(c, market=market, min_members=1, own_profile_only=own_keys)]
        if own:
            keep.append(m)
            continue
        c0 = cells[0]
        refused.append({"method": m.get("name"), "weight": round(float(m.get("weight") or 0.0), 6),
                        "reason": "no_own_basket",
                        "detail": (f"{c0.get('basis') or 'no'} reading ({c0.get('key') or 'static table'}) refused: "
                                   f"{basket or 'the profile basket'} has no live {fields[0]} median for this market")})
    return keep, refused


#: Gap 8 (2026-12-05, WOLF): the legs that price revenue (or gross profit) and so price negative unit economics.
REVENUE_PRICED_LEGS = frozenset(REVENUE_LEGS) | {"EV/Revenue", "EV/Rev", "P/S", GROSS_PROFIT_LEG}
#: PROPOSED, not built: a gross-margin inflection path (unit-economics bridge) that would value a negative-gross-margin
#: business on the gross margin it reaches and when, instead of leaving it to the legs that survive.
UNIT_ECONOMICS_BRIDGE_STATUS = "PROPOSED (not built)"


def negative_gross_margin_legs(methods: Iterable[dict], *, gross_profit: Optional[float],
                               revenue: Optional[float]) -> tuple[list[dict], list[dict]]:
    """(rows kept, not-applicable records) when TTM gross profit is <= 0 (gap 8: WOLF -21.9%): every revenue or
    gross-profit multiple prices each sale at a value while each sale loses money before operating costs, so none
    applies. The rows are dropped and their weight renormalises over the survivors (the LCID rule, extended from the
    moved weight to the profile's own revenue legs)."""
    gp, rv = _num(gross_profit), _num(revenue)
    rows = [dict(m) for m in (methods or []) if isinstance(m, dict)]
    if gp is None or gp > 0 or not rv or rv <= 0:
        return rows, []
    gm = gp / rv
    keep, na = [], []
    for m in rows:
        if m.get("name") in REVENUE_PRICED_LEGS:
            na.append({"method": m.get("name"), "weight": round(float(m.get("weight") or 0.0), 6),
                       "denominator": "gross profit (TTM)", "denominator_value": gp, "per_share": False,
                       "reason": "not_applicable", "moved_to": None,
                       "kept_reason": (f"gross margin {gm:.1%} is at or below zero: a revenue multiple would price sales "
                                       f"that lose money before operating costs (unit-economics bridge "
                                       f"{UNIT_ECONOMICS_BRIDGE_STATUS})")})
        else:
            keep.append(m)
    return keep, na


# ── 4. Runway and dilution ───────────────────────────────────────────────────

def runway(*, cash: Optional[float], free_cash_flow: Optional[float], shares: Optional[float],
           spot: Optional[float], threshold_months: float = RUNWAY_THRESHOLD_MONTHS,
           issue_discount: float = ISSUE_DISCOUNT, undrawn_credit: Optional[float] = None,
           undrawn_source: Optional[str] = None, operating_cash_flow: Optional[float] = None,
           maintenance_capex: Optional[float] = None, maintenance_source: Optional[str] = None) -> Optional[dict]:
    """Months of liquidity at the latest year's burn, and the raise priced in when it is short.

    Burn (owner, 2026-12-05: CRWV) is operating cash flow less MAINTENANCE capex when negative: growth capex is a
    choice a company funds with debt or defers, not burn that forces an equity raise (CRWV's 20.4bn of free-cash
    outflow was GPU capex). `maintenance_capex` is the caller's measure (the engine's accepted maintenance capex,
    else D&A capped at total capex), named by `maintenance_source`. Without operating cash flow the latest year's
    reported free cash flow stands in. SBC is non-cash either way. With no burn there is no runway question (None). Liquidity is cash plus short-term investments plus, where the filing
    states it (owner, 2026-12-05), the undrawn capacity of committed credit facilities (`undrawn_credit`, named by
    `undrawn_source`). Under the threshold the company raises enough to restore it:
        raise      = burn x threshold / 12 - liquidity
        new_shares = raise / (spot x (1 - issue_discount))
    and each per-share value v becomes (v x N + raise) / (N + new_shares) -- see `apply_dilution`.
    """
    f, c, n, p = _num(free_cash_flow), _num(cash), _num(shares), _num(spot)
    ocf, mx = _num(operating_cash_flow), _num(maintenance_capex)
    basis = "free cash flow"
    if ocf is not None and mx is not None:
        f = ocf - abs(mx)
        basis = f"operating cash flow less maintenance capex ({maintenance_source or 'maintenance capex'})"
    if f is None or f >= 0 or not n or n <= 0:
        return None
    if c is None:
        # Review F9 (2026-12-05): a burner with no cash balance on file is not silently runway-free.
        return {"assessed": False, "applied": False, "annual_burn": -f, "burn_basis": basis,
                "threshold_months": threshold_months,
                "reason": "no cash balance on file, so the runway is not assessed and no raise is priced"}
    u = _num(undrawn_credit)
    u = u if (u is not None and u > 0) else 0.0
    burn = -f
    liquidity = max(c, 0.0) + u
    months = liquidity / burn * 12.0
    rec = {"cash": c, "annual_burn": burn, "burn_basis": basis, "runway_months": round(months, 1),
           "threshold_months": threshold_months, "short": months < threshold_months,
           "raise": 0.0, "new_shares": 0.0, "issue_price": None, "dilution": 0.0, "applied": False}
    if u > 0:
        rec.update({"undrawn_credit": u, "undrawn_source": undrawn_source or "filed",
                    "cash_only_runway_months": round(max(c, 0.0) / burn * 12.0, 1)})
    if months < threshold_months and p and p > 0:
        raise_amt = burn * threshold_months / 12.0 - liquidity
        px = p * (1.0 - issue_discount)
        new = raise_amt / px
        rec.update({"raise": raise_amt, "new_shares": new, "issue_price": round(px, 4),
                    "issue_discount": issue_discount, "shares": n,
                    "dilution": round(new / (n + new), 6), "applied": True})
    return rec


def apply_dilution(value: Optional[float], rec: Optional[dict]) -> Optional[float]:
    """A leg's per-share value after the priced-in raise: (v x N + raise) / (N + new shares).

    A leg at or below zero is returned unchanged, so the blend still drops it. Mapping it would publish the raise's
    own cash per share as the leg's value: an IV set by the assumed issue price, which is spot less the discount.
    LCID (2026-12-04, real-name before/after): EV/Revenue at 0.00 became 2.21 against a 2.74 spot, and a name that
    is Unrated today became rated on the raise alone.
    """
    if value is None or not rec or not rec.get("applied"):
        return value
    if float(value) <= 0:
        return value
    n = float(rec["shares"])
    return (float(value) * n + float(rec["raise"])) / (n + float(rec["new_shares"]))


def _den(r: dict) -> str:
    v = r.get("denominator_value")
    if not isinstance(v, (int, float)):
        return str(v)
    if r.get("per_share"):
        return f"{v:,.2f}"
    return f"{v / 1e9:,.2f}bn" if abs(v) >= 1e8 else f"{v / 1e6:,.1f}m"


def describe(rec: dict) -> list[str]:
    """Forward-flag lines for a run (one per element that acted). Owner rule (no display-only figures): a line
    carries a valuation figure only when that figure is a weighted leg; a path whose DCF carries no weight is
    described without its margins (the caller withdraws it, `path.applied` False, before this is read)."""
    out = []
    st = rec.get("state") or {}
    if st.get("is_lossmaker"):
        on = [k.replace("_le0", "").replace("_", " ") for k, v in (st.get("signals") or {}).items() if v]
        out.append(f"Loss-maker ({st.get('kind')}): {', '.join(on)} at or below zero (LOSSMAKER_VALUATION)")
    tb = rec.get("ttm_base")
    if tb and tb.get("applied"):
        out.append(f"Stale fiscal-year base: trailing-twelve-month revenue ({tb['quarters'][0]} to {tb['quarters'][-1]}) "
                   f"is {tb['ratio']:.2f}x the fiscal year to {tb['fiscal_year_end']}, so the valuation's flows are the "
                   f"trailing four quarters (threshold {tb['threshold']:.0%}, accepted)"
                   + (f"; kept at the fiscal year (a quarter is missing): {', '.join(tb['kept_annual'])}"
                      if tb.get("kept_annual") else ""))
    p = rec.get("path")
    if p and p.get("applied"):
        t = p["target"]
        sr = p.get("scenario_ramps") or {}
        out.append(f"Path to profitability: FCF margin {p['start']:+.1%} -> {t['fcf_margin']:.1%} over {p['ramp_years']} years "
                   f"(one year per {RAMP_PP_PER_YEAR:.0%} of gap, {RAMP_MIN_YEARS}-{RAMP_MAX_YEARS}; bear "
                   f"{sr.get('bear', p['ramp_years'])} / bull {sr.get('bull', p['ramp_years'])} years, the same target) "
                   f"(EBIT margin {t['ebit_margin']:.1%} after tax; {t['basis']}; {t['status']}); the FCF floor is lifted "
                   f"so the burn years are projected as they are")
    elif p and p.get("reason"):
        out.append(f"Path to profitability not applied: {p['reason']}")
    ta = rec.get("turnaround")
    if ta:
        out.append(f"Turnaround: normalised EBIT at the owner-set through-cycle margin {ta['ebit_margin']:.1%} of revenue "
                   f"({ta['normalized_ebit'] / 1e9:,.2f}bn on {ta['revenue'] / 1e9:,.2f}bn; {ta.get('basis')}; "
                   f"{ta.get('status') or 'owner-set'}) prices the normalised earnings legs")
    for r in rec.get("not_applicable") or []:
        if r.get("moved_to"):
            out.append(f"Not applicable: {r['method']} ({r['denominator']} {_den(r)} <= 0); its weight "
                       f"(w={r['weight']:.2f}) moves to {r['moved_to']}")
        else:
            out.append(f"Not applicable: {r['method']} ({r['denominator']} {_den(r)} <= 0); its weight "
                       f"(w={r['weight']:.2f}) is renormalised over the other legs as before, because "
                       f"{r.get('kept_reason')}")
    rw = rec.get("runway")
    if rw and rw.get("assessed") is False:
        out.append(f"Cash runway not assessed: {rw.get('reason')} (annual burn {rw['annual_burn'] / 1e6:,.0f}m)")
        rw = None
    if rw:
        _u = (f" (cash and short-term investments plus {rw['undrawn_credit'] / 1e6:,.0f}m undrawn committed credit, "
              f"{rw.get('undrawn_source')}; cash alone {rw.get('cash_only_runway_months', 0):.0f} months)"
              if rw.get("undrawn_credit") else "")
        _u = _u + (f"; burn is {rw['burn_basis']}" if str(rw.get("burn_basis") or "").startswith("operating") else "")
        if rw.get("applied"):
            out.append(f"Cash runway {rw['runway_months']:.0f} months{_u} (< {rw['threshold_months']:.0f}): a raise of "
                       f"{rw['raise'] / 1e6:,.0f}m at {rw['issue_price']:,.2f} ({rw['dilution']:.1%} dilution) is priced "
                       f"into every leg")
        else:
            out.append(f"Cash runway {rw['runway_months']:.0f} months{_u} at the latest burn (threshold "
                       f"{rw['threshold_months']:.0f}): no dilution priced")
    return out
