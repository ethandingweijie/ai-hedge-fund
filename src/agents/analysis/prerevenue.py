"""Pre-revenue names (loss-maker gap 1, 2026-12-05; behind LOSSMAKER_VALUATION, default off).

A company with no revenue year (VKTX, PPTA, LAC) or one (GMTL) never reached a method: the engine skipped it with
`insufficient_history`, and nothing said why. With the flag on it gets an explicit state instead:

- a resource developer (Basic Materials / mining) is read on PROJECT NAV: each project's filed after-tax NPV, restated
  to the scenario's discount rate, risked by stage, times the company's interest, less corporate G&A, plus cash, less
  debt, diluted through the raise its funding gap and burn require;
- a biopharma is read on rNPV from its accepted pipeline input (the engine's own `_compute_rnpv`);
- anything else is "not valued: no method for a pre-revenue <sector> company".

The inputs come only through the review-gated industry_inputs path (kinds `project_nav` and `pipeline`): an entry the
owner has not accepted prices nothing. A pre-revenue name is Unrated under the owner's rule (2026-09-21,
valuation_constants.unrated_verdict `pre_revenue`); a figure computed on an accepted input is kept as the indicative
value for audit, never as an intrinsic value, target or rating.

Every constant below is PROPOSED (owner decision pending); docs/LOSSMAKER_VALUATION.md section 7 gives the derivations.
"""
from __future__ import annotations

import math
from typing import Any, Callable, Optional

#: PROPOSED. Share of a project's after-tax NPV the market pays by development stage: the probability-weighted value
#: of reaching production at the study's economics. Read as P/NAV by stage (sell-side convention for developers:
#: scoping studies trade near 0.2x NAV, pre-feasibility 0.3-0.4x, feasibility 0.5x, permitted 0.6-0.7x, financed /
#: in construction 0.8x; producers about 1x). Owner sets the table.
STAGE_RISK = {"PEA": 0.20, "PFS": 0.35, "FS": 0.50, "permitted": 0.65, "financed": 0.80, "construction": 0.80}
STAGE_RISK_STATUS = "PROPOSED"

#: PROPOSED. Project discount rate by scenario, inside the 8-12% band. Derivation (src/data/capm.py inputs): rf 4.94% +
#: Damodaran's unlevered beta x ERP 4.41% gives Metals & Mining (1.01) 9.4% and Precious Metals (0.83) 8.6%; FMP's
#: firm betas give GMTL (0.97) 9.2%, PPTA (0.69) 8.0%, LAC (3.47) 20.2% (an outlier on a collapsed share price). Base
#: 10% is the industry figure rounded up for single-asset development risk; bull 8% is the precious-metals figure and
#: the rate most filed base- and battery-metal studies use; bear 12% is the top of the band.
DISCOUNT_RATES = {"bear": 0.12, "base": 0.10, "bull": 0.08}
DISCOUNT_RATE_STATUS = "PROPOSED"

#: PROPOSED. Construction years assumed when a study states none, and the cap on the years corporate G&A is charged.
DEFAULT_BUILD_YEARS = 3
GA_YEARS_CAP = 25

#: The commodity deck is the study's own (PROPOSED): no feed the engine reads quotes tungsten APT, antimony or lithium
#: carbonate, and a deck set from one source would be a number nobody can check. The owner sets a deck per commodity.
DECK_STATUS = "PROPOSED: the filed study's own price deck (no market quote for this commodity in the engine's feeds)"

PROJECT_NAV = "Project NAV"
RNPV = "rNPV (Pipeline)"

_RESOURCE_WORDS = ("mining", "metal", "gold", "silver", "copper", "uranium", "lithium", "coal", "aluminum",
                   "steel", "precious", "industrial materials")


def _num(v: Any) -> Optional[float]:
    try:
        f = float(v)
    except (TypeError, ValueError):
        return None
    return f if math.isfinite(f) else None


def archetype(sector: Optional[str], industry: Optional[str], *, is_biopharma: bool = False) -> Optional[str]:
    """'resource_developer', 'biopharma' or None (no pre-revenue method for this business)."""
    if is_biopharma:
        return "biopharma"
    s, i = str(sector or "").lower(), str(industry or "").lower()
    if any(w in i for w in _RESOURCE_WORDS) or (s in ("basic materials", "materials") and bool(i)):
        return "resource_developer"
    return None


def stage_key(study_type: Optional[str], stage: Optional[str]) -> str:
    st = str(stage or "").lower()
    if st in ("permitted", "financed", "construction"):
        return st
    t = str(study_type or "").upper()
    return t if t in STAGE_RISK else "PEA"


def _annuity(r: float, n: float) -> float:
    if n <= 0:
        return 0.0
    return n if r == 0 else (1.0 - (1.0 + r) ** (-n)) / r


def restate_npv(npv: float, study_rate: float, rate: float, *, irr: Optional[float] = None,
                capex: Optional[float] = None, life: Optional[float] = None,
                build_years: Optional[float] = None) -> tuple[float, str]:
    """The study's NPV at `rate`. Model: capex K at t=0, then a level after-tax cash flow A for `life` years after
    `build_years`, with A set by the study's IRR (NPV(IRR) = 0). The printed NPV is scaled by model(rate) /
    model(study_rate), so the restatement moves only by the rate. Without IRR, capex and life the study NPV stands
    at its own rate and the basis says so."""
    if abs(rate - study_rate) < 1e-9:
        return npv, f"at the study's own rate ({study_rate:.0%})"
    k, g, n = _num(capex), _num(irr), _num(life)
    b = _num(build_years)
    b = DEFAULT_BUILD_YEARS if b is None or b < 0 else b
    if not (k and k > 0 and g and g > 0 and n and n > 0):
        return npv, (f"at the study's own rate ({study_rate:.0%}): the study states no IRR, capex and life to "
                     f"restate it to {rate:.0%}")
    a = k * (1.0 + g) ** b / _annuity(g, n)

    def model(r):
        return a * _annuity(r, n) / (1.0 + r) ** b - k
    m0 = model(study_rate)
    if m0 <= 0:
        return npv, f"at the study's own rate ({study_rate:.0%}): the restatement model does not fit the study"
    return npv * model(rate) / m0, (f"restated from {study_rate:.0%} to {rate:.0%} (level cash flow over {n:g} years "
                                    f"after {b:g} build years at the study's {g:.1%} IRR)")


def project_nav(inputs: dict, *, scenario: str, cash: float, debt: float, shares: float,
                ga_annual: Optional[float], spot: Optional[float] = None, burn: Optional[float] = None,
                issue_discount: float = 0.10, runway_months: float = 24.0) -> Optional[dict]:
    """Project NAV per share for one scenario, with the audit. None when no project carries a cited NPV."""
    rate = DISCOUNT_RATES[scenario]
    projects = (inputs or {}).get("projects") or []
    if not projects or not shares or shares <= 0:
        return None
    rows, risked_total, capex_need, longest = [], 0.0, 0.0, 0.0
    for p in projects:
        npv_r, basis = restate_npv(p["npv"], p["study_rate"], rate, irr=p.get("irr"), capex=p.get("capex"),
                                   life=p.get("life"), build_years=p.get("build_years"))
        sk = stage_key(p.get("study_type"), p.get("stage"))
        risk = STAGE_RISK[sk]
        own = float(p.get("ownership") or 1.0)
        risked = npv_r * risk * own
        risked_total += risked
        if sk not in ("financed", "construction") and _num(p.get("capex")):
            capex_need += float(p["capex"]) * own
        longest = max(longest, (_num(p.get("build_years")) or DEFAULT_BUILD_YEARS) + (_num(p.get("life")) or 0.0))
        rows.append({"project": p.get("project"), "commodity": p.get("commodity"), "study": p.get("study_type"),
                     "study_date": p.get("study_date"), "stage": sk, "stage_risk": risk, "ownership": own,
                     "npv_study": p["npv"], "study_rate": p["study_rate"], "npv_at_rate": npv_r, "rate": rate,
                     "rate_basis": basis, "risked_attributable": risked,
                     "price_assumption": p.get("price_assumption"), "source_url": p.get("source_url")})
    ga_years = min(longest or (DEFAULT_BUILD_YEARS + 15), GA_YEARS_CAP)
    ga_pv = (abs(float(ga_annual)) * _annuity(rate, ga_years)) if _num(ga_annual) else 0.0
    equity = risked_total - ga_pv + max(cash, 0.0) - max(debt, 0.0)
    nav_ps = equity / shares
    # The raise: the attributable capex of projects not yet financed plus the burn for the runway threshold, less
    # cash and committed funding, issued at spot less the discount (lossmaker.runway's terms).
    committed = _num((inputs or {}).get("committed_funding")) or 0.0
    need = capex_need + (abs(burn) * runway_months / 12.0 if _num(burn) and burn < 0 else 0.0)
    raise_amt = max(need - max(cash, 0.0) - committed, 0.0)
    dil = None
    value_ps = nav_ps
    if raise_amt > 0 and spot and spot > 0:
        px = spot * (1.0 - issue_discount)
        new = raise_amt / px
        dil = {"raise": raise_amt, "issue_price": round(px, 4), "new_shares": new, "shares": shares,
               "dilution": round(new / (shares + new), 6), "capex_need": capex_need, "committed_funding": committed,
               "applied": True}
        if nav_ps > 0:
            value_ps = (nav_ps * shares + raise_amt) / (shares + new)
    return {"scenario": scenario, "rate": rate, "projects": rows, "risked_npv": risked_total, "ga_annual": ga_annual,
            "ga_years": ga_years, "ga_pv": ga_pv, "cash": cash, "debt": debt, "equity": equity,
            "nav_per_share_undiluted": nav_ps, "dilution": dil, "value_per_share": value_ps}


def entry(*, ticker: str, sector: Optional[str], industry: Optional[str], is_biopharma: bool, row: dict,
          spot: Optional[float], currency: str, revenue: Optional[float], years_with_revenue: int,
          input_status: Callable[[str], dict], project_inputs: Optional[dict] = None,
          rnpv_fn: Optional[Callable[[str], tuple]] = None) -> dict:
    """The engine entry for a pre-revenue name: Unrated (pre_revenue), the method that applies, the input's status
    and, on an ACCEPTED input, the indicative value per scenario. `input_status(kind)` -> {status, ...};
    `rnpv_fn(scenario)` -> (value_per_share, audit) on the accepted pipeline input."""
    arch = archetype(sector, industry, is_biopharma=is_biopharma)
    kind = {"resource_developer": "project_nav", "biopharma": "pipeline"}.get(arch)
    method = {"resource_developer": PROJECT_NAV, "biopharma": RNPV}.get(arch)
    st = input_status(kind) if kind else {"status": None}
    cash = (_num(row.get("cash_and_equivalents")) or 0.0) + (_num(row.get("short_term_investments")) or 0.0)
    debt = _num(row.get("total_debt")) or 0.0
    shares = _num(row.get("shares_outstanding"))
    ocf, fcf = _num(row.get("operating_cash_flow")), _num(row.get("free_cash_flow"))
    # Burn is OPERATING cash flow (lossmaker.runway's rule: growth capex is not burn); project capex enters through the
    # funding need of an unfinanced project instead.
    burn = ocf if ocf is not None else fcf
    rev_txt = ("no revenue year" if not years_with_revenue
               else f"latest revenue {(revenue or 0) / 1e6:,.1f}m, {years_with_revenue} year(s) with any revenue")
    values: dict = {}
    audit: dict = {}
    if st.get("status") == "accepted" and arch == "resource_developer" and project_inputs and shares:
        for sc in ("bear", "base", "bull"):
            r = project_nav(project_inputs, scenario=sc, cash=cash, debt=debt, shares=shares,
                            ga_annual=project_inputs.get("corporate_ga") or row.get("operating_expense"),
                            spot=spot, burn=burn)
            if r:
                values[sc], audit[sc] = round(r["value_per_share"], 4), r
    elif st.get("status") == "accepted" and arch == "biopharma" and rnpv_fn:
        for sc in ("bear", "base", "bull"):
            v, a = rnpv_fn(sc)
            if isinstance(v, (int, float)) and math.isfinite(v):
                values[sc], audit[sc] = round(float(v), 4), a
    if not arch:
        why = f"no valuation method applies to a pre-revenue {sector or 'company'} ({industry or 'industry unknown'})"
    elif st.get("status") == "accepted" and values:
        why = (f"{method} on the owner-accepted {kind} input; the figure is indicative (pre-revenue names are "
               "Unrated under the owner's rule)")
    elif st.get("status") == "accepted":
        why = f"the owner-accepted {kind} input values nothing ({method} needs a cited figure)"
    elif st.get("status"):
        why = f"{method} needs an owner-accepted {kind} input: one is PROPOSED ({st['status']}), not accepted"
    else:
        why = f"{method} needs an owner-accepted {kind} input: none on file"
    reason = f"{rev_txt}; {why}"
    flag = f"Unrated — pre-revenue: {reason}. No intrinsic value, 12-month target or rating is published."
    scen = {sc: {"intrinsic_value": None, "forward_flags": [flag],
                 "method_iv_table": ({method: values.get(sc)} if method else {})}
            for sc in ("bear", "base", "bull")}
    rating = {"state": "unrated", "code": "pre_revenue", "label": "Unrated — pre-revenue", "reason": reason,
              "weight_surviving": 1.0 if values else 0.0, "methods_surviving": 1 if values else 0,
              "indicative_iv": {sc: values.get(sc) for sc in ("bear", "base", "bull")} if values else None,
              "indicative_12m_targets": None,
              "note": ("Indicative figures are what the surviving legs produced. They are kept for audit and are NOT "
                       "a valuation, a target or a rating.")}
    lm = {"kind": "pre_revenue", "archetype": arch, "method": method,
          "input": {"kind": kind, **st} if kind else None,
          "constants": ({"stage_risk": dict(STAGE_RISK), "discount_rates": dict(DISCOUNT_RATES),
                         "status": STAGE_RISK_STATUS, "deck": DECK_STATUS} if arch == "resource_developer" else None),
          "valuation": audit or None,
          "balance_sheet": {"cash": cash, "debt": debt, "shares": shares, "annual_burn": (-burn if burn and burn < 0 else 0.0),
                            "period": row.get("report_period")}}
    if burn is not None and burn < 0 and cash >= 0:
        lm["cash_runway_months"] = round(cash / -burn * 12.0, 1)
    # No profile for a resource developer: none in the taxonomy prices one (the method is named in `anchor_method`).
    return {**scen, "rating_state": rating, "profile": ("Pre-approval Biotech" if arch == "biopharma" else None),
            "anchor_method": method, "methods_unavailable": ([] if values or not method else [method]),
            "revenue_base": revenue or 0.0, "shares_outstanding": shares, "net_debt": debt - cash,
            "trading_currency": currency, "12m_targets": {"bear": None, "base": None, "bull": None},
            "12m_pt_method": "unrated: no target published", "pt_bridge": {"spot": spot} if spot else None,
            "lossmaker": lm}
