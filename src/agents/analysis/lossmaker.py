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

All constants are PROPOSED; the owner sets them.
"""
from __future__ import annotations

import os
import statistics
from typing import Any, Iterable, Optional

FLAG = "LOSSMAKER_VALUATION"

#: PROPOSED: years over which a pre-profit margin converges to the steady-state target, then holds.
RAMP_YEARS = 7
#: PROPOSED: revenue growth (the engine's base growth, else the historical CAGR) at or above which a loss-maker with
#: no cycle and no structural decline is "pre-profit growth" and gets the path-to-profitability DCF.
GROWTH_MIN = 0.10
#: PROPOSED: runway (months of cash at the latest year's burn) under which dilution is priced in.
RUNWAY_THRESHOLD_MONTHS = 24
#: PROPOSED: discount to spot at which the assumed raise is placed.
ISSUE_DISCOUNT = 0.10
#: Peer members needed for a market-derived target margin.
MIN_TARGET_PEERS = 3
#: A member EBIT margin outside this band is a data artefact, not a steady state.
TARGET_MARGIN_BAND = (0.0, 0.60)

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
    "fcf": "free cash flow (TTM)",
}


def enabled() -> bool:
    """LOSSMAKER_VALUATION=on turns the path on. Default OFF until the owner signs off the before/after."""
    return os.getenv(FLAG, "off").strip().lower() in ("1", "true", "yes", "on")


def _num(v: Any) -> Optional[float]:
    return float(v) if isinstance(v, (int, float)) and not isinstance(v, bool) else None


# ── 1. Detection ─────────────────────────────────────────────────────────────

def detect(*, latest_oe_margin: Optional[float], mean_oe_margin: Optional[float],
           net_income: Optional[float], ebit: Optional[float], ebitda: Optional[float],
           growth: Optional[float], cycle: Optional[dict] = None, biopharma: bool = False) -> dict:
    """The loss-maker state, read off the numbers.

    `signals` names every earnings line at or below zero. `is_lossmaker` is any of them. `oe_negative` (the
    window-mean owner-earnings margin <= 0) is what makes the DCF itself unprojectable. `kind`:
      biopharma           -- left to the rNPV path
      cyclical            -- profile- or data-cyclical: stays on normalised / through-cycle earnings
      structural_decline  -- a one-way margin slide, or a loss-making mid-cycle: never reverted to a peer margin
      pre_profit_growth   -- growth >= GROWTH_MIN with the owner-earnings margin <= 0: path-to-profitability DCF
      other               -- a loss-maker none of the above describes: today's DCF treatment
    """
    # The owner-earnings signal reads the window MEAN, the basis the DCF projects (and the OE<=0 cascade's trigger).
    # A latest year alone below zero is a capex-cycle trough (BABA / 9988.HK FY26) that GATE_CAPEX_CYCLE_FADE
    # already handles; it is not a loss-maker. The latest year is where the path STARTS, not what triggers it.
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
    elif c.get("cyclical") or c.get("data_cyclical"):
        kind = "cyclical"
    elif c.get("structural_decline") or c.get("loss_making_mid_cycle"):
        kind = "structural_decline"
    elif sig["owner_earnings_margin_le0"] and growth is not None and growth >= GROWTH_MIN:
        kind = "pre_profit_growth"
    else:
        kind = "other"
    return {"is_lossmaker": is_lm, "signals": sig, "kind": kind, "oe_negative": sig["owner_earnings_margin_le0"],
            "latest_oe_margin": latest_oe_margin, "mean_oe_margin": mean_oe_margin,
            "growth": growth, "cycle_position": c.get("position")}


# ── 2. Steady-state target margin and the path ──────────────────────────────

def peer_target_margin(comp_basis: Optional[dict], *, tax_rate: float, tax_source: str = "",
                       owner: Optional[dict] = None) -> Optional[dict]:
    """The steady-state margin the path converges to, with its derivation.

    Owner-set first (`owner` = valuation_constants.target_margin(ticker, profile): an EBIT margin the owner
    recorded). Else the market: per member of the subject's own peer basket, EBIT margin = EV/Revenue / EV/EBIT
    (one EV, so the ratio is EBIT / revenue). EV/EBIT exists only for members with a positive EBIT margin, so the
    set is the basket's PROFITABLE members. Median over at least MIN_TARGET_PEERS. None when neither exists.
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
    live = ("industry", "profile", "sector")
    if a.get("basis") not in live or b.get("basis") not in live:
        return None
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
        return None
    m = statistics.median(r["ebit_margin"] for r in rows)
    return {"ebit_margin": round(m, 6), "tax_rate": tax, "fcf_margin": round(m * (1.0 - tax), 6),
            "source": "peer basket",
            "basis": (f"median EBIT margin of the {len(rows)} profitable members of {b.get('key') or 'the peer basket'} "
                      f"({b.get('exchange') or 'subject market'}), each EV/Revenue / EV/EBIT; after tax at "
                      f"{tax:.1%}{(' (' + tax_source + ')') if tax_source else ''}"),
            "key": b.get("key"), "exchange": b.get("exchange"), "members": rows, "status": "PROPOSED"}


def margin_path(start: float, target: float, *, ramp_years: int = RAMP_YEARS, years: int = 10) -> list[float]:
    """FCF margin per projection year: linear from `start` (capped at the target) to `target` over `ramp_years`,
    then held. Year 1 already moves one step: the latest audited year is year 0."""
    s = min(float(start), float(target))
    n = max(int(ramp_years), 1)
    return [s + (float(target) - s) * min(t, n) / n for t in range(1, years + 1)]


# ── 3. Not-applicable legs ───────────────────────────────────────────────────

def denominators(most_recent: dict, forward_consensus: Optional[dict]) -> dict:
    """The denominators `not_applicable_legs` reads, off the engine's latest row and its base-case consensus."""
    mr, fc = most_recent or {}, forward_consensus or {}
    out = {k: mr.get(f) for k, f in (("net_income", "net_income"), ("ebitda", "ebitda"), ("ebit", "ebit"),
                                     ("fcf", "free_cash_flow"))}
    out.update({k: (fc.get(f) or {}).get("base") for k, f in (("ntm_eps", "eps"), ("ntm_ebitda", "ebitda"),
                                                             ("ntm_ebit", "ebit"))})
    for k in ("normalized_net_income", "normalized_ebitda"):
        out[k] = mr.get(k)
    return out


def not_applicable_legs(methods: Iterable[dict], denominators: dict, *, kind: Optional[str] = None,
                        revenue_leg: str = REVENUE_LEG) -> tuple[list[dict], list[dict]]:
    """(new method rows, not-applicable records).

    A row whose leg divides by a denominator that is known and <= 0 is removed. Its weight (and anchor) moves:
      * for a cyclical, to the normalised leg when that leg's own denominator is positive (it is added if absent);
      * otherwise to the profile's revenue legs pro rata (REVENUE_LEGS), or to a new `revenue_leg` row.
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
        if kind == "cyclical" and name in NORMALISED_LEG:
            nk = LEG_DENOMINATOR.get(NORMALISED_LEG[name])
            nd = _num(denominators.get(nk))
            if nd is not None and nd > 0:
                dest = NORMALISED_LEG[name]
        out_na.append({"method": name, "weight": round(w, 6), "denominator": _DENOM_LABEL.get(den_key, den_key),
                       "denominator_value": den, "reason": "not_applicable",
                       "moved_to": dest or "revenue multiple"})
        moved.append((dest or "", w, bool(m.get("anchor"))))
    if not out_na:
        return rows, []
    by_name = {m.get("name"): m for m in keep}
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


# ── 4. Runway and dilution ───────────────────────────────────────────────────

def runway(*, cash: Optional[float], free_cash_flow: Optional[float], shares: Optional[float],
           spot: Optional[float], threshold_months: float = RUNWAY_THRESHOLD_MONTHS,
           issue_discount: float = ISSUE_DISCOUNT) -> Optional[dict]:
    """Months of cash at the latest year's burn, and the raise priced in when it is short.

    Burn is the latest year's REPORTED free cash flow when negative (cash out the door; SBC is non-cash). With no
    burn there is no runway question (None). Under the threshold the company raises enough to restore it:
        raise      = burn x threshold / 12 - cash
        new_shares = raise / (spot x (1 - issue_discount))
    and each per-share value v becomes (v x N + raise) / (N + new_shares) -- see `apply_dilution`.
    """
    f, c, n, p = _num(free_cash_flow), _num(cash), _num(shares), _num(spot)
    if f is None or f >= 0 or c is None or not n or n <= 0:
        return None
    burn = -f
    months = max(c, 0.0) / burn * 12.0
    rec = {"cash": c, "annual_burn": burn, "runway_months": round(months, 1),
           "threshold_months": threshold_months, "short": months < threshold_months,
           "raise": 0.0, "new_shares": 0.0, "issue_price": None, "dilution": 0.0, "applied": False}
    if months < threshold_months and p and p > 0:
        raise_amt = burn * threshold_months / 12.0 - max(c, 0.0)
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


def describe(rec: dict) -> list[str]:
    """Forward-flag lines for a run (one per element that acted)."""
    out = []
    st = rec.get("state") or {}
    if st.get("is_lossmaker"):
        on = [k.replace("_le0", "").replace("_", " ") for k, v in (st.get("signals") or {}).items() if v]
        out.append(f"Loss-maker ({st.get('kind')}): {', '.join(on)} at or below zero (LOSSMAKER_VALUATION)")
    p = rec.get("path")
    if p and p.get("applied"):
        t = p["target"]
        out.append(f"Path to profitability: FCF margin {p['start']:+.1%} -> {t['fcf_margin']:.1%} over {p['ramp_years']} years "
                   f"(EBIT margin {t['ebit_margin']:.1%} after tax; {t['basis']}; {t['status']}); the FCF floor is lifted "
                   f"so the burn years are projected as they are")
    elif p and p.get("reason"):
        out.append(f"Path to profitability not applied: {p['reason']}")
    for r in rec.get("not_applicable") or []:
        out.append(f"Not applicable: {r['method']} ({r['denominator']} {r['denominator_value']:,.0f} <= 0); its weight "
                   f"(w={r['weight']:.2f}) moves to {r['moved_to']}")
    rw = rec.get("runway")
    if rw:
        if rw.get("applied"):
            out.append(f"Cash runway {rw['runway_months']:.0f} months (< {rw['threshold_months']:.0f}): a raise of "
                       f"{rw['raise'] / 1e6:,.0f}m at {rw['issue_price']:,.2f} ({rw['dilution']:.1%} dilution) is priced "
                       f"into every leg")
        else:
            out.append(f"Cash runway {rw['runway_months']:.0f} months at the latest burn (threshold "
                       f"{rw['threshold_months']:.0f}): no dilution priced")
    return out
