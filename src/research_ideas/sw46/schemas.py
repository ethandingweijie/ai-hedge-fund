"""
src/research_ideas/sw46/schemas.py
===================================
Pydantic models for SW50 outputs (module keeps its historical sw46 name).
Everything stored / served downstream to the frontend goes through one of
these shapes.

Method version "2026-12": the Cassandra Unchained / Scion material published
2026-12-03 (issuance-basis SBC cost, pooled dE with TT / NEAR-TT / NOT-TT,
fully adjusted ROIC with the freely-deployable-cash rule, AICT ladder with the
owned-vs-borrowed AI rule, IV15 that may be negative).
"""
from __future__ import annotations

from typing import Any, Literal, Optional

from pydantic import BaseModel, Field


METHOD_VERSION = "2026-12"

AICTTier = Literal["Fortress", "Castle", "Chapel", "Stone", "Wood"]
# Published labels (2026-12). Runs persisted before then used
# "Not-TT" / "Near-TT" / "TT*"; the frontend normalises both.
TATier = Literal["NOT-TT", "NEAR-TT", "TT", "N/A"]
OmegaBasis = Literal["filed", "proxy", "none"]


class TragicAlgebraYear(BaseModel):
    """One-year row in the Tragic Algebra buildup (issuance basis).

      Omega = C + V           total SBC cost to shareholders
      C     = Cw - Ce         cash withheld for employee taxes on net share
                              settlement, net of cash received from employee
                              option exercises and ESPP purchases
      V     = I x P           shares issued to employees x fair value at issuance
      OE    = N + G - Omega   owner earnings
      dE    = OE / N
    """
    fiscal_year: int
    net_income: Optional[float] = None       # N
    sbc_expense: Optional[float] = None      # G (GAAP SBC expense)
    cash_tax_withholding: Optional[float] = None  # Cw
    cash_tax_withholding_estimated: bool = False
    employee_cash_proceeds: Optional[float] = None  # Ce
    employee_cash_proceeds_source: str = "none"
    cash_cost: Optional[float] = None        # C = Cw - Ce
    issuance_value: Optional[float] = None   # V = I x P
    shares_issued_to_employees: Optional[float] = None  # I (implied = V / P)
    issuance_price: Optional[float] = None   # P (avg price of the fiscal year)
    omega_basis: OmegaBasis = "none"
    omega_components: dict[str, float] = Field(default_factory=dict)
    vest_price_drift: Optional[float] = None  # proxy only: P_t / P_(t-2)
    buybacks: Optional[float] = None         # B — informational
    share_change: Optional[float] = None     # dS (end - start) — informational
    avg_share_price: Optional[float] = None  # informational
    # Legacy (Method E, pre-2026-12) fields — kept so old runs still render.
    unfunded_comp: Optional[float] = None
    genuine_buyback_return: Optional[float] = None
    is_net_diluter: Optional[bool] = None
    omega: Optional[float] = None            # Omega = C + V
    owner_earnings: Optional[float] = None   # OE = N + G - Omega
    delta_e: Optional[float] = None          # dE = OE / N
    in_pool: bool = False                    # counted in pooled dE (positive-NI year)


class TragicAlgebraResult(BaseModel):
    years: list[TragicAlgebraYear] = Field(default_factory=list)
    pooled_delta_e: Optional[float] = None   # sum(OE) / sum(N) over positive-NI years
    window_years: int = 0                    # positive-NI years pooled (4..11 needed)
    loss_years_excluded: int = 0             # years with N <= 0 left out of the pool
    avg_owner_earnings: Optional[float] = None
    latest_owner_earnings: Optional[float] = None
    median_owner_earnings: Optional[float] = None    # median of POSITIVE-OE years
    positive_oe_years: int = 0
    sum_net_income: Optional[float] = None           # ΣN — guards ΔE math when ≤ 0
    sbc_trend: Optional[float] = None        # SBC growth slope vs revenue (signed)
    ta_tier: TATier = "N/A"
    ta_tier_reason: Optional[str] = None
    estimated_c_years: int = 0
    filed_omega_years: int = 0
    proxy_omega_years: int = 0


class ROICResult(BaseModel):
    owner_earnings: Optional[float] = None
    interest_income: Optional[float] = None
    capital_lease_payments: Optional[float] = None
    other_expense_adjustments: float = 0.0
    other_expense_items: dict[str, float] = Field(default_factory=dict)
    numerator: Optional[float] = None
    total_capital: Optional[float] = None
    lt_operating_leases: Optional[float] = None
    net_cash: Optional[float] = None
    net_cash_items: dict[str, float] = Field(default_factory=dict)
    capital_profile: str = "standard"
    cash_rule: Optional[str] = None          # which freely-deployable rule applied
    purchase_obligations: float = 0.0
    other_capital: float = 0.0
    other_capital_items: dict[str, float] = Field(default_factory=dict)
    other_capital_sources: dict[str, Optional[str]] = Field(default_factory=dict)
    denominator: Optional[float] = None
    roic: Optional[float] = None             # numerator / denominator
    # Forensic capital layer (owner decision 3, 2026-12-05)
    finance_lease_liabilities: Optional[float] = None   # in capital (debt-like, inside total debt)
    lt_operating_leases_source: Optional[str] = None
    excluded_capital_items: dict[str, float] = Field(default_factory=dict)  # shown, not in the base
    purchase_obligation_type: Optional[str] = None      # capacity | inventory | mixed | unspecified
    forensic: dict[str, Any] = Field(default_factory=dict)  # server cap / CIP build-up + citations


class CapitalCycleResult(BaseModel):
    """Capital-cycle signal (Heretic's Guide). phase "heavy" fades ROIC and
    growth toward the cost of capital in IV15."""
    phase: Literal["heavy", "elevated", "normal", "harvest", "n/a"] = "n/a"
    fade: bool = False
    intensity: Optional[float] = None              # capex / D&A, latest FY
    own_median_intensity: Optional[float] = None   # median of up to 5 prior FYs
    ppe_growth: Optional[float] = None             # net PP&E growth, latest FY
    sector: Optional[str] = None
    sector_median_intensity: Optional[float] = None
    sector_peers: int = 0
    cost_of_capital: Optional[float] = None        # fade target (PROPOSED constant)
    notes: list[str] = Field(default_factory=list)


class AICTResult(BaseModel):
    tier: str = "Stone"                      # AICTTier, or "—" when not applicable (HK50)
    growth_haircut: float = 0.0
    terminal_multiple: float = 10.0
    blend_buffett_weight: float = 0.5        # weight on terminal-multiple valuation in IV15 blend
    ai_ownership: Optional[str] = None       # owned | borrowed | not_required
    ai_threat: Optional[str] = None          # acute | meaningful | low | none
    rationale: Optional[str] = None
    rule_check: Optional[str] = None         # special-rule violation, if any
    read_confidence: Optional[str] = None    # tier-read confidence
    rule_note: Optional[str] = None
    # Owner decision 6 (2026-12-05): tiers follow the written definitions; the
    # investor's chart tier is kept alongside when it differs.
    published_tier: Optional[str] = None
    differs_from_published: bool = False
    applicable: bool = True                  # False = AICT not applied (HK50 non-software)


class IV15Result(BaseModel):
    iv15_total: Optional[float] = None       # blended IV (may be negative)
    iv15_per_share: Optional[float] = None   # may be negative ("neg.")
    iv15_ddm_total: Optional[float] = None
    iv15_buffett_total: Optional[float] = None
    base_oe: Optional[float] = None
    base_oe_source: Literal[
        "pooled_de_forward", "latest", "median", "forward_ni", "forward_margin", "none"
    ] = "none"
    forward_net_income: Optional[float] = None
    retention_used: Optional[float] = None   # the dE applied to forward GAAP NI
    retention_source: Optional[str] = None   # "pooled_de" (dE N/A -> IV15 N/A)
    other_expense_after_tax: float = 0.0     # recurring adjustments deducted
    na_reason: Optional[str] = None          # why IV15 is N/A
    capital_cycle_fade: bool = False         # heavy phase: ROIC/growth faded
    growth_path: list[float] = Field(default_factory=list)  # year 1..15 growth used
    required_return_used: float = 0.15
    growth_year1_5: Optional[float] = None
    growth_year6_10: Optional[float] = None
    growth_year11_15: Optional[float] = None
    terminal_multiple_used: Optional[float] = None
    shares_outstanding: Optional[float] = None


class CompositeScore(BaseModel):
    shareholder_bucket: float = 0.0          # cap 30
    quality_bucket: float = 0.0              # cap 35
    valuation_bucket: float = 0.0            # cap 35 (can go negative)
    total: float = 0.0                       # sum, no further cap
    # sub-component visibility
    pts_ta_tier: float = 0.0
    pts_delta_e: float = 0.0
    pts_sbc_trend: float = 0.0
    pts_aict_tier: float = 0.0
    pts_roic: float = 0.0
    pts_growth: float = 0.0
    pts_p_iv15: float = 0.0
    p_iv15: Optional[float] = None           # None when IV15 <= 0
    iv15_negative: bool = False
    iv15_na: bool = False                    # IV15 N/A: no valuation points, not a penalty


class PublishedAnchor(BaseModel):
    """The investor's own published row for this name (dated). Display and
    calibration only — never an input to our calculation."""
    as_of: str
    rank: Optional[int] = None
    tier: Optional[str] = None
    price: Optional[float] = None
    iv15: Optional[float] = None
    p_iv15: Optional[float] = None
    score: Optional[float] = None
    currency: str = "USD"
    tier_read_confidence: Optional[str] = None
    # Since the 2026-12-12 set (owner Excel ranking sheet): his rank in the previous edition, his IV at an 8%
    # required return, and the long-run return implied at the price ('n.m.' / '<3.5%' kept as a note).
    rank_prev: Optional[int] = None
    iv8: Optional[float] = None
    implied_return: Optional[float] = None
    implied_return_note: Optional[str] = None


class SW46TickerResult(BaseModel):
    ticker: str
    name: str
    aict: AICTResult
    tragic_algebra: TragicAlgebraResult
    roic: ROICResult
    iv15: IV15Result
    iv12: Optional[IV15Result] = None    # 12% required-return sensitivity
    iv18: Optional[IV15Result] = None    # 18% required-return sensitivity
    ivb_pct: Optional[float] = None      # implied LT return at current price (solved)
    p_iv12: Optional[float] = None
    p_iv18: Optional[float] = None
    composite: CompositeScore
    price: Optional[float] = None
    market_cap: Optional[float] = None
    fwd_revenue_growth: Optional[float] = None
    rank: Optional[int] = None           # 1..N rank within the cohort run, by composite total
    justification: Optional[str] = None  # one-line narrative per Cassandra-style framework
    error: Optional[str] = None              # set if calc failed
    # 2026-12 additions
    quote_symbol: Optional[str] = None   # data symbol (TPW.AX, MC.PA)
    currency: str = "USD"                # listing currency of price / IV15
    reported_currency: Optional[str] = None
    fx_rate_applied: Optional[float] = None
    general: bool = False                # one of "the Generals" (large caps)
    on_map: bool = False                 # General also shown on the main map
    published: Optional[PublishedAnchor] = None
    flags: list[str] = Field(default_factory=list)
    sector: Optional[str] = None
    capital_cycle: Optional[CapitalCycleResult] = None


class SW46CohortResult(BaseModel):
    run_id: str
    created_at: str
    pooled_delta_e: Optional[float] = None
    ticker_count: int = 0
    failed_tickers: list[dict] = Field(default_factory=list)  # [{ticker, reason}]
    results: list[SW46TickerResult] = Field(default_factory=list)
    method_version: str = METHOD_VERSION
    anchor_as_of: Optional[str] = None
    anchor_footnotes: list[str] = Field(default_factory=list)
    meta: dict[str, Any] = Field(default_factory=dict)
