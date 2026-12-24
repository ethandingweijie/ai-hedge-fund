"""Guidance-to-forecast engine (owner's five principles, 2026-10-03).

Takes the research's guidance block (FY+1, FY+2 and a medium-term target), the audited
history and the valuation profile, and builds the intermediate years a flat rate would
miss:

  1. Target deconstruction -- the guided endpoints are back-solved into implied EBIT, net
     income, tax and non-operating lines, and checked against each other; the guided
     top-line CAGR is compared with the market's and a spread over 500bp is flagged as
     share capture, capacity or M&A that must be named.
  2. Archetype routing -- the profile selects one of four trajectory curves for the margin
     path (regulatory lag S-curve, operating-leverage J-curve, retail rollout with pre-opening
     drag, platform bifurcation) instead of a straight line.
  3. Three-statement engine -- working-capital absorption from the history's intensity,
     capex as maintenance (D&A) plus growth (capital intensity x new revenue), D&A rolled
     forward, tax and interest from the history, net income, EPS and unlevered FCF per year.
  4. Horizon -- after the target year growth decays linearly to the engine's terminal rate
     over a fade window; terminal ROIC consistency (reinvestment = g / ROIC) and the implied
     exit multiple are reported beside the engine's own terminal.
  5. Invariants -- operating jaws, cash-conversion bounds, share-count integrity, terminal
     multiple against the mid-cycle peer median; the fifth (no engine residue) is the PM
     prompt's rule and is recorded as such.

The output feeds the DCF leg as its growth and FCF-margin schedules (one projection, no
display-only value) and is published for the report, the PDF and the workbook. Every
constant is PROPOSED in valuation_constants.json["guidance_forecast"]; the code defaults
below are the same numbers so a missing block changes nothing.
"""
from __future__ import annotations

import math
import os
from statistics import median
from typing import Optional

PROJECTION_YEARS = 10

DEFAULTS: dict = {
    "fade_years": 4,
    "max_horizon_years": 6,
    "organic_spread_flag": 0.05,
    "cash_conversion_bounds": [0.60, 1.20],
    "capex_alpha_bounds": [0.0, 1.5],
    # Owner, 2026-10-04 (Visa review), PROPOSED: 0.50 let a non-operating working-capital line (Visa's
    # litigation escrow and settlement flows) set half of every new revenue dollar as absorbed.
    "nwc_intensity_bounds": [-0.10, 0.30],
    "da_useful_life_years": 10,
    # Owner, 2026-10-07 (GILD / AMGN reviews, plan E1): D&A this far above capex is acquired-intangible amortisation
    # (Horizon, Immunomedics, Kite), not PP&E wearing out -- capex then follows its own intensity and the
    # amortisation runs off as a non-cash charge.
    "amortisation_heavy_ratio": 2.0,
    "amortisation_runoff_years": 10,
    # Owner, 2026-10-10 (cross-sector audit E3): the split runs whenever the HISTORICAL MEDIAN D&A / capex exceeds this
    # (single-year noise ignored) and the balance sheet carries the acquired intangibles that amortise; content and
    # operating intangibles (film / series libraries: a cash cost inside operating cash flow) never split. The run-off
    # is the filed remaining useful life when it can be read (net intangibles / annual amortisation), else 10 years.
    "amortisation_split_ratio": 1.0,
    "amortisation_rul_bounds": [3.0, 25.0],
    "content_amortisation_profiles": ["Media & Streaming"],
    "tax_rate_default": 0.21,
    "tax_rate_bounds": [0.10, 0.35],
    "jaws_margin_step": 0.005,
    "terminal_roic_floor_over_wacc": 0.02,
    "curves": {
        "I":   {"shape": "s_curve", "steepness": 1.6, "year1_lag": 0.15},
        "II":  {"shape": "convex", "power": 2.0},
        "III": {"shape": "linear_drag", "preopen_drag": 0.25},
        "IV":  {"shape": "linear"},
        "G":   {"shape": "linear"},
    },
}

ARCHETYPES = {
    "I":   "Regulatory & contract lag",
    "II":  "Fixed-asset operating leverage",
    "III": "Retail & unit rollout",
    "IV":  "Platform & network scale",
    "G":   "Generic (linear path)",
}

# Explicit profile routing first; then the report family; then the sector.
_PROFILE_ARCHETYPE: dict[str, str] = {
    "Managed Care": "I", "Regulated Utility": "I", "IPP": "I", "Merchant Power": "I", "Defense Primes": "I",
    "Insurance": "I", "Insurance (P&C)": "I", "Regulated Gas": "I", "City Gas Distribution (HK / China)": "I",
    "Capital Goods": "II", "Steel / Metals": "II", "Semi IDM/Foundry": "II", "Semi IDM / Foundry": "II",
    "Automotive (OEM)": "II", "Automotive & EV": "II", "Airlines": "II", "Offshore Marine & Resources (SG)": "II",
    "Engineering & Construction": "II", "EPC Contractor": "II", "Rail / Logistics": "II", "Mining (Major)": "II",
    "Refining & Marketing": "II", "Oilfield Services & Drilling": "II", "Cruise Lines": "II", "Casinos & Integrated Resorts": "II",
    "Traditional Retail": "III", "Specialty Retail": "III", "Restaurants": "III", "Luxury Goods": "III",
    "Apparel & Footwear": "III", "Lodging (Asset-Light)": "III", "Household / Personal": "III",
    "Hyperscaler / Tech Conglomerate": "IV", "Consumer Technology Ecosystem": "IV", "China Internet Platform": "IV", "Hyper-Growth Platform": "IV",
    "Mature Platform": "IV", "Mature SaaS": "IV", "Growth SaaS": "IV", "Cybersecurity": "IV", "Online Travel": "IV",
    "Payment Network": "IV", "Payment Networks": "IV",
}
_FAMILY_ARCHETYPE: dict[str, str] = {
    "Banks": "I", "Insurance": "I", "Fee financials": "IV", "Property, REITs and holdcos": "I",
    "Energy and resources": "II", "Consumer": "III", "Health care": "G", "Healthcare services and devices": "G",
    "Industrials, materials and transport": "II", "Technology, telecom and media": "IV", "Operating company": "G",
}
_SECTOR_ARCHETYPE: dict[str, str] = {"Tech": "IV", "Consumer": "III", "Industrials": "II", "Energy": "I",
                                     "Financials": "I", "RealEstate": "I", "Resources": "II"}


def load_cfg() -> dict:
    cfg = {k: (dict(v) if isinstance(v, dict) else (list(v) if isinstance(v, list) else v)) for k, v in DEFAULTS.items()}
    cfg["curves"] = {k: dict(v) for k, v in DEFAULTS["curves"].items()}
    try:
        from src.data import valuation_constants as _vc
        blk = (_vc.load().get("guidance_forecast") or {})
        for k, v in blk.items():
            if k in cfg and k != "curves" and isinstance(v, type(cfg[k])):
                cfg[k] = v
        for code, cv in (blk.get("curves") or {}).items():
            if code in cfg["curves"] and isinstance(cv, dict):
                cfg["curves"][code].update(cv)
    except Exception:  # noqa: BLE001
        pass
    # Self-learning loop 1: the ACTIVE est calibration's per-archetype adjustment to years 1-2
    # revenue growth ({} until the owner promotes one; the forecast is then bit-identical).
    cfg["archetype_growth_adj"] = {}
    try:
        from src.memory import calibration as _cal
        cfg["archetype_growth_adj"] = dict(_cal.archetype_adj_map() or {})
    except Exception:  # noqa: BLE001
        pass
    return cfg


def archetype_route(profile_name: Optional[str], sector: Optional[str] = None) -> tuple[str, str, str]:
    """(code, name, reason): the archetype and the routing step that chose it, for the trace."""
    p = (profile_name or "").strip()
    if p in _PROFILE_ARCHETYPE:
        code = _PROFILE_ARCHETYPE[p]
        reason = f"the {p} profile is routed to archetype {code} explicitly"
    else:
        code = None
        reason = ""
        try:
            from src.data.report_families import report_family_for
            fam = report_family_for(p)
            if fam != "Operating company" or not sector:
                code = _FAMILY_ARCHETYPE.get(fam)
                reason = f"no explicit route for the {p or 'unnamed'} profile; its report family ({fam}) routes to archetype {code}"
        except Exception:  # noqa: BLE001
            code = None
        if code in (None, "G") and sector:
            code = _SECTOR_ARCHETYPE.get(sector, code or "G")
            reason = f"no explicit route for the {p or 'unnamed'} profile; the {sector} sector routes to archetype {code}"
        code = code or "G"
        reason = reason or "no profile, family or sector route: the generic linear path"
    return code, ARCHETYPES[code], reason


def archetype_for(profile_name: Optional[str], sector: Optional[str] = None) -> tuple[str, str]:
    code, name, _ = archetype_route(profile_name, sector)
    return code, name


# ── curves: the fraction of the margin gap closed by year t of T ──────────────

def margin_curve(code: str, T: int, cfg: Optional[dict] = None) -> list[float]:
    """w(1..T) in [0, 1] with w(T) = 1. The shape is the archetype's."""
    cfg = cfg or load_cfg()
    cv = (cfg.get("curves") or {}).get(code) or {"shape": "linear"}
    T = max(int(T), 1)
    if T == 1:
        return [1.0]
    shape = cv.get("shape", "linear")
    out: list[float] = []
    if shape == "s_curve":
        k = float(cv.get("steepness", 1.6))
        lo, hi = 1.0 / (1.0 + math.exp(k * (T / 2.0))), 1.0 / (1.0 + math.exp(-k * (T / 2.0)))
        for t in range(1, T + 1):
            w = (1.0 / (1.0 + math.exp(-k * (t - T / 2.0))) - lo) / (hi - lo)
            out.append(w)
        lag = float(cv.get("year1_lag", 0.0))
        out[0] = min(out[0], lag)                         # year 1 absorbs the lag: cost trend outruns rates
    elif shape == "convex":
        p = float(cv.get("power", 2.0))
        out = [(t / T) ** p for t in range(1, T + 1)]
    elif shape == "linear_drag":
        drag = float(cv.get("preopen_drag", 0.25))
        out = [t / T for t in range(1, T + 1)]
        out[0] = out[0] - drag / T                        # pre-opening expense depresses year 1
    else:
        out = [t / T for t in range(1, T + 1)]
    out[-1] = 1.0
    return [round(w, 6) for w in out]


# ── history ───────────────────────────────────────────────────────────────────

def _f(v) -> Optional[float]:
    return float(v) if isinstance(v, (int, float)) and not isinstance(v, bool) and v == v else None


def _median(vals: list[float], lo: float, hi: float, default: float) -> float:
    vals = [v for v in vals if v is not None and v == v]
    if not vals:
        return default
    return max(lo, min(hi, median(vals)))


def _non_operating_ratio(rows: list[dict]) -> float:
    """Median of (pretax - (EBIT - interest)) / revenue over the filed years, bounded to +/-50%; 0 without data."""
    vals = []
    for r in rows or []:
        # operating income first: in some years FMP's `ebit` is pretax + interest, which carries the associates' share
        # inside it and reads the gap as zero (Singtel: -0.2% on that basis, ~19% on operating income)
        pt, e, it, rv = _f(r.get("pretax_income")), _f(r.get("operating_income")) or _f(r.get("ebit")), abs(_f(r.get("interest_expense")) or 0.0), _f(r.get("revenue"))
        if pt is not None and e is not None and rv and rv > 0:
            vals.append((pt - (e - it)) / rv)
    return max(-0.5, min(0.5, median(vals))) if vals else 0.0


def da_ppe_rollforward_enabled() -> bool:
    """DA_PPE_ROLLFORWARD=off restores D&A rolled from last year's absolute D&A over the default life, and guided EBITDA
    margins converted to EBIT at last year's D&A share of revenue (owner, 2026-12-07)."""
    import os
    return os.environ.get("DA_PPE_ROLLFORWARD", "on").strip().lower() not in ("0", "off", "false", "no")


def bridge_consolidated_basis_enabled() -> bool:
    """Owner, 2026-12-02 (Singtel): BRIDGE_CONSOLIDATED_BASIS=off restores reading EPS net of only the CARRIED
    non-operating income (the pre-fix double count when the stakes are in the equity bridge)."""
    import os
    return os.environ.get("BRIDGE_CONSOLIDATED_BASIS", "on").strip().lower() not in ("0", "off", "false", "no")


def nonop_ratio_in_eps(hist: dict) -> float:
    """The recurring income below EBIT that reported / guided EPS CONTAINS (associates' share of profit, investment
    income) -- stripped whenever EPS is turned back into an operating margin. Owner, 2026-12-02 (Singtel): this is
    not the same as what the forecast CARRIES (`non_operating_ratio_used`, 0 when the stakes are in the equity
    bridge): reading EPS net of only the carried income put the associates' profits inside the EBIT margin (7.9% ->
    25.1%) while the bridge added the stakes again at market."""
    if not bridge_consolidated_basis_enabled():
        return float(hist.get("non_operating_ratio_used") or 0.0)
    nor = float(hist.get("non_operating_ratio") or 0.0)
    return nor if nor > 0 else float(hist.get("non_operating_ratio_used") or 0.0)


def income_valued_elsewhere_ratio(hist: dict) -> float:
    """Non-operating income per unit of revenue that EPS contains but the forecast does NOT carry because the holdings
    that earn it are valued elsewhere (equity bridge / net debt). 0 when nothing is valued elsewhere."""
    if not bridge_consolidated_basis_enabled():
        return 0.0
    return max(nonop_ratio_in_eps(hist) - float(hist.get("non_operating_ratio_used") or 0.0), 0.0)


def with_non_operating_decision(hist: dict, holdings_netted: bool) -> dict:
    """hist plus `non_operating_ratio_used`: the recurring income below EBIT the forecast carries (0 when the
    holdings that earn it are already cash in net debt, or when it is a loss)."""
    out = dict(hist or {})
    nor = float(out.get("non_operating_ratio") or 0.0)
    out["non_operating_ratio_used"] = nor if (nor > 0 and not holdings_netted) else 0.0
    return out


#: the series keys the filed D&A split is attached under (attach_filed_da_split)
_DEP_KEY, _AMORT_KEY, _INTANG_KEY = "depreciation", "amortization_of_intangibles", "intangibles_ex_goodwill_filed"


def da_split_history(rows: list[dict]) -> dict:
    """The filed split of D&A into depreciation of PP&E and amortisation of intangibles, and the two rates the
    forecast rolls them on (owner, 2026-12-07, second pass; CRWV, MU, 00700.HK).

    The first pass rolled TOTAL D&A on net PP&E. Where D&A carries intangible amortisation that is not PP&E
    depreciation (Tencent: 66bn of D&A on 177bn of PP&E), the rate read the amortisation as depreciation, and a
    (0, 1] cut-off decided which names it applied to. The cause is the missing split, so the split is read from the
    filings, and nothing is excluded by a threshold:

        r_dep   = filed depreciation / average net PP&E (FY-1, FY0)
        r_amort = filed amortisation of intangibles / average intangibles ex-goodwill (FY-1, FY0)

    Each rate is on the average balance because the charge accrues through the year. When the filing gives
    one of the two lines and the D&A total, the other is the total less it (the same filing's identity). When the
    filing gives no split -- FMP's statements carry D&A only, and only the SEC companyfacts of US filers tag
    Depreciation / AmortizationOfIntangibleAssets -- `split` is None with the reason, and the forecast keeps the
    earlier roll (last year's D&A over the default life)."""
    last = rows[-1] if rows else {}
    prev = rows[-2] if len(rows) >= 2 else {}
    out = {"ppe": None, "dep": None, "amort": None, "dep_rate_avg_ppe": None, "amort_rate_avg_intangibles": None,
           "intangibles_ex_goodwill": None, "da_split_source": None, "da_split_reason": None}
    _p0, _pm1 = _f(last.get("property_plant_equipment")), _f(prev.get("property_plant_equipment"))
    out["ppe"] = _p0 if (_p0 and _p0 > 0) else None
    da0 = _f(last.get("depreciation_and_amortization"))
    dep, am = _f(last.get(_DEP_KEY)), _f(last.get(_AMORT_KEY))
    if dep is None and am is None:
        out["da_split_reason"] = ("the filings do not split D&A into depreciation and amortisation (the vendor "
                                  "statements carry D&A only; no filed split for this listing)")
        return out
    if dep is None and da0 is not None and am is not None:
        dep = abs(da0) - abs(am)                           # the same filing's identity: D&A = depreciation + amortisation
    if am is None and da0 is not None and dep is not None:
        am = abs(da0) - abs(dep)
    if dep is None or am is None or dep <= 0 or am < 0:
        out["da_split_reason"] = "the filed depreciation / amortisation lines do not add up to the filed D&A"
        return out
    if not (_p0 and _p0 > 0 and _pm1 and _pm1 > 0):
        out["da_split_reason"] = "no net PP&E for the latest two filed years to roll depreciation on"
        return out
    dep, am = abs(dep), abs(am)
    i0 = _f(last.get(_INTANG_KEY)) if _f(last.get(_INTANG_KEY)) is not None else _f(last.get("intangible_assets"))
    im1 = _f(prev.get(_INTANG_KEY)) if _f(prev.get(_INTANG_KEY)) is not None else _f(prev.get("intangible_assets"))
    if am > 0:
        _ib = [x for x in (i0, im1) if x is not None and x > 0]
        if not _ib:
            out["da_split_reason"] = "amortisation is filed but no intangibles balance (ex-goodwill) to run it off"
            return out
        out["amort_rate_avg_intangibles"] = am / (sum(_ib) / len(_ib))
    else:
        out["amort_rate_avg_intangibles"] = 0.0
    out.update(dep=dep, amort=am, dep_rate_avg_ppe=dep / ((_p0 + _pm1) / 2.0),
               intangibles_ex_goodwill=max(float(i0 or 0.0), 0.0),
               da_split_source=str(last.get("da_split_source") or "filed depreciation and amortisation"))
    return out


def attach_filed_da_split(series: list[dict], filed: Optional[dict]) -> int:
    """Put the filed depreciation / amortisation of intangibles / intangibles ex-goodwill (SEC companyfacts,
    src/filings/sec_facts.py) on the annual series rows whose fiscal period they belong to. A row and a fact belong
    together when the fact's period end is the row's period end or within the same 52/53-week fiscal year end
    (a week either side). Returns the number of rows that received a split. Never raises."""
    try:
        facts = (filed or {}).get("facts") or {}
        src = (filed or {}).get("source") or "filed facts"
        pick = {"depreciation": _DEP_KEY, "amortization_of_intangibles": _AMORT_KEY,
                "intangibles_ex_goodwill": _INTANG_KEY, "depreciation_and_amortization": "_filed_da"}
        from datetime import date as _date
        def _dt(s):
            try:
                return _date.fromisoformat(str(s)[:10])
            except (TypeError, ValueError):
                return None
        n = 0
        for row in series or []:
            pe = _dt(row.get("period"))
            if pe is None:
                continue
            got = False
            for fk, rk in pick.items():
                for fct in facts.get(fk) or []:
                    fe = _dt(fct.get("period_end"))
                    if fe is not None and abs((fe - pe).days) <= 7 and isinstance(fct.get("value"), (int, float)):
                        row[rk] = float(fct["value"])
                        got = got or rk in (_DEP_KEY, _AMORT_KEY)
                        break
            if got:
                # the vendor's D&A total is the identity's other side; a filed total is used when the vendor has none
                if row.get("depreciation_and_amortization") is None and row.get("_filed_da") is not None:
                    row["depreciation_and_amortization"] = row["_filed_da"]
                row["da_split_source"] = f"filed depreciation and amortisation ({src})"
                n += 1
        return n
    except Exception:                                      # noqa: BLE001 -- a filed read never sinks a valuation
        return 0


def history_ratios(series: list[dict], cfg: dict) -> dict:
    """Activity and intensity ratios from the audited years (medians), with their sources."""
    rows = [r for r in (series or []) if isinstance(r, dict) and _f(r.get("revenue"))]
    last = rows[-1] if rows else {}
    rev0 = _f(last.get("revenue")) or 0.0
    ebit0 = _f(last.get("ebit")) or _f(last.get("operating_income"))
    da0 = _f(last.get("depreciation_and_amortization")) or 0.0
    capex0 = abs(_f(last.get("capital_expenditure")) or 0.0)
    ni0 = _f(last.get("net_income"))
    int0 = abs(_f(last.get("interest_expense")) or 0.0)
    shares0 = _f(last.get("shares_outstanding"))
    taxes, alphas, nwcs, buybacks, roics, cx_int, da_cx = [], [], [], [], [], [], []
    for i, r in enumerate(rows):
        e, n, it = _f(r.get("ebit")) or _f(r.get("operating_income")), _f(r.get("net_income")), abs(_f(r.get("interest_expense")) or 0.0)
        # The filed effective rate (tax / pretax) first: 1 - NI / (EBIT - interest) reads any gap between FMP's EBIT
        # and pretax (associates, investment income) as tax -- China Mobile came out at 4-8% and clamped to the 10%
        # floor against a filed 21.8% (audit 2026-11-25 HK/SG). The identity is the fallback.
        _tx, _pt = _f(r.get("income_tax_expense")), _f(r.get("pretax_income"))
        if _tx is not None and _pt and _pt > 0:
            taxes.append(_tx / _pt)
        elif e is not None and n is not None and (e - it) > 0:
            taxes.append(1.0 - n / (e - it))
        ic = _f(r.get("invested_capital"))
        if e is not None and ic and ic > 0:
            roics.append(e * (1.0 - cfg["tax_rate_default"]) / ic)
        _rv, _cx = _f(r.get("revenue")), _f(r.get("capital_expenditure"))
        if _rv and _rv > 0 and _cx is not None:
            cx_int.append(abs(_cx) / _rv)
        _da_r = _f(r.get("depreciation_and_amortization"))
        if _cx and abs(_cx) > 0 and _da_r is not None:
            da_cx.append(abs(_da_r) / abs(_cx))
        bb = _f(r.get("share_buyback")) or _f(r.get("common_stock_repurchased"))
        if bb is not None:
            buybacks.append(abs(bb))
        if i > 0:
            drev = (_f(r.get("revenue")) or 0.0) - (_f(rows[i - 1].get("revenue")) or 0.0)
            if drev > 0:
                cx, da = abs(_f(r.get("capital_expenditure")) or 0.0), _f(r.get("depreciation_and_amortization")) or 0.0
                alphas.append((cx - da) / drev)
                cwc = _f(r.get("change_in_working_capital"))
                # A year whose working-capital swing exceeds 10% of revenue is a non-operating flow
                # (escrow, settlements, customer float), not the working capital growth needs.
                if cwc is not None and abs(cwc) <= 0.10 * (_f(r.get("revenue")) or 0.0):
                    nwcs.append(-cwc / drev)             # cash-flow sign: a negative change absorbs cash
    tb = cfg["tax_rate_bounds"]
    return {
        **da_split_history(rows),
        "revenue": rev0, "ebit": ebit0, "ebit_margin": (ebit0 / rev0) if (ebit0 is not None and rev0) else None,
        "da": da0, "da_pct_revenue": (da0 / rev0) if rev0 else 0.0, "capex": capex0, "net_income": ni0,
        "capex_intensity": _median(cx_int, 0.0, 1.0, (capex0 / rev0) if rev0 else 0.0) if cx_int else ((capex0 / rev0) if rev0 else 0.0),
        "interest": int0, "shares": shares0,
        # HK/SG workbook audit (2026-11-25): what sits between EBIT and pretax every year (associates' share of
        # profit, investment income), as a share of revenue -- recorded for disclosure; see the back-solve note.
        "non_operating_ratio": _non_operating_ratio(rows),
        # audit E3: the ratio the amortisation split keys on (median, not the last year), the acquired intangibles it
        # runs off, and any content-amortisation line the filings carry
        "da_capex_ratio_median": (_median(da_cx, 0.0, float("inf"), 0.0) if da_cx else None),
        "intangible_assets": _f(last.get("intangible_assets")), "goodwill": _f(last.get("goodwill")),
        "content_amortisation": next((_f(r.get(k)) for r in rows[::-1] for k in ("content_amortization", "content_amortisation",
                                                                                 "film_amortization") if _f(r.get(k))), None),
        "tax_rate": _median(taxes, tb[0], tb[1], cfg["tax_rate_default"]), "tax_rate_source": "history" if taxes else "default",
        "capex_alpha": _median(alphas, cfg["capex_alpha_bounds"][0], cfg["capex_alpha_bounds"][1], 0.0), "capex_alpha_n": len(alphas),
        "nwc_intensity": _median(nwcs, cfg["nwc_intensity_bounds"][0], cfg["nwc_intensity_bounds"][1], 0.0), "nwc_n": len(nwcs),
        "buyback_median": _median(buybacks, 0.0, float("inf"), 0.0), "roic_median": (_median(roics, -1.0, 2.0, float("nan")) if roics else None),
        "years": len(rows),
        # Owner, 2026-10-04 (plan 1B.4): the last audited fiscal year, so the research's FY+1 can be
        # placed on the right projection year.
        "fy0": _year(str(last.get("period") or "")),
    }


def _capex_rule(hist: dict, cfg: dict, profile_name: str = "") -> dict:
    """How the forecast charges capex against D&A (cross-sector audit E3, owner 2026-10-10).

    "amortisation split": the historical median D&A / capex exceeds `amortisation_split_ratio` (1.0) and the excess is
    covered by acquired intangibles -- capex follows its intensity and the excess D&A runs off as amortisation over
    the remaining useful life (net intangibles / that amortisation, bounded), else the default 10 years.
    "capex = D&A + growth": otherwise, including content companies (film and series amortisation is a cash cost that
    sits in operating cash flow) and a company with no acquired intangibles to amortise (Apple: D&A ~ capex)."""
    cx, da = float(hist.get("capex") or 0.0), float(hist.get("da") or 0.0)
    ratio = hist.get("da_capex_ratio_median")
    if ratio is None:
        ratio = (da / cx) if cx > 0 else None
    out = {"mode": "capex = D&A + growth", "da_capex_ratio_median": ratio}
    thr = float(cfg.get("amortisation_split_ratio", 1.0))
    if (profile_name or "") in set(cfg.get("content_amortisation_profiles") or ()) or hist.get("content_amortisation"):
        out["reason"] = "content / operating intangibles: amortisation is a cash cost (no split)"
        return out
    if not (cx > 0 and ratio is not None and ratio > thr):
        out["reason"] = f"median D&A / capex {ratio:.2f}x at or below {thr:g}x" if ratio is not None else "no capex history"
        return out
    if da <= cx:
        out["reason"] = (f"median D&A / capex {ratio:.2f}x is above {thr:g}x but the last year's D&A ({da / 1e9:,.2f}bn) does not "
                         f"exceed its capex ({cx / 1e9:,.2f}bn): nothing to run off")
        return out
    excess = da - min(da, cx)
    intang = float(hist.get("intangible_assets") or 0.0)
    if intang < excess:
        out["reason"] = (f"D&A runs {ratio:.2f}x capex but net acquired intangibles ({intang / 1e9:,.2f}bn) do not cover one year "
                         f"of the excess ({excess / 1e9:,.2f}bn): no amortisation to run off")
        return out
    lo, hi = (cfg.get("amortisation_rul_bounds") or [3.0, 25.0])[:2]
    rul = intang / excess if excess > 0 else None
    years = float(cfg.get("amortisation_runoff_years", 10))
    rul_used = rul is not None and lo <= rul <= hi
    out.update(mode="amortisation split", runoff_years=(rul if rul_used else years),
               runoff_basis=("remaining useful life: net intangibles / annual amortisation" if rul_used
                             else f"default {years:g} years (implied life {rul:.1f}y outside {lo:g}-{hi:g})" if rul else f"default {years:g} years"),
               reason=f"median D&A / capex {ratio:.2f}x above {thr:g}x, covered by {intang / 1e9:,.2f}bn of acquired intangibles")
    return out


# ── the targets ───────────────────────────────────────────────────────────────

def _num(v) -> Optional[float]:
    return float(v) if isinstance(v, (int, float)) and not isinstance(v, bool) else None


def targets_for(block: dict, scenario: str, hist: dict) -> dict:
    """The endpoints the guidance gives this scenario: FY+1, FY+2 and the medium-term target."""
    est = ((block or {}).get("estimates") or {}).get(scenario) or {}
    mt = (block or {}).get("medium_term_target") or {}
    g1, g2 = _num(est.get("revenue_growth_fy1")), _num(est.get("revenue_growth_fy2"))
    m1, m2 = _num(est.get("ebitda_margin_fy1")), _num(est.get("ebitda_margin_fy2"))
    e1, e2 = _num(est.get("eps_fy1")), _num(est.get("eps_fy2"))
    out = {"g1": g1, "g2": g2, "m1": m1, "m2": m2, "eps1": e1, "eps2": e2, "T": 2 if g2 is not None else (1 if g1 is not None else 0),
           "target": None}
    if mt and mt.get("metric") and mt.get("target_year"):
        pick = {"bear": "low", "base": "mid", "bull": "high"}[scenario]
        val = _num(mt.get(pick))
        if scenario not in ((block or {}).get("_target_scenarios") or (scenario,)):
            # Owner, 2026-12-24 (Azoom): an ambition the owner reads as the high case only
            out["target_dropped"] = (f"The company's {mt.get('target_year')} {mt.get('metric')} target is used in the "
                                     "high case only: this case runs on the guided years, then growth fades")
            return out
        if val is None:
            val = _num(mt.get("mid"))
        fy1 = str((block or {}).get("fiscal_year_1") or "")
        y1 = _year(fy1)
        yT = _year(str(mt.get("target_year")))
        if val is not None and y1 and yT and yT > y1:
            out["target"] = {"metric": str(mt["metric"]), "year_index": yT - y1 + 1, "target_year": str(mt["target_year"]),
                             "value": val, "unit": mt.get("unit"), "basis": mt.get("basis"), "source": mt.get("source")}
            why = _segment_scoped_target(mt, val, hist)
            if why:
                out["target"] = None
                out["target_dropped"] = why
    return out


_MARGIN_TARGETS = ("ebitda_margin", "operating_margin", "ebit_margin")

#: A level target's stated magnitude (owner, 2026-12-07, MRVL: "revenue 80 USD bn" was used as $80 -- the forecast
#: back-solved a -97.5% CAGR and the DCF projected margins in the millions of percent behind the 60% cap).
_UNIT_SCALE = (("trillion", 1e12), ("tn", 1e12), ("billion", 1e9), ("bn", 1e9), ("bln", 1e9), ("million", 1e6),
               ("mn", 1e6), ("mln", 1e6), ("m", 1e6), ("thousand", 1e3), ("k", 1e3), ("crore", 1e7), ("lakh", 1e5),
               # CJK: compound magnitudes first, longest match wins (2026-12-10 review: 百万円 read as 万 = 1e4, 100x
               # too small; 万亿 read as 亿; 千元 unscaled)
               ("万亿", 1e12), ("萬億", 1e12), ("千亿", 1e11), ("百亿", 1e10), ("十亿", 1e9), ("千万", 1e7), ("千萬", 1e7),
               ("百万", 1e6), ("百萬", 1e6), ("十万", 1e5), ("亿", 1e8), ("億", 1e8), ("兆", 1e12), ("万", 1e4),
               ("萬", 1e4), ("千", 1e3))
#: "CNY 100m", "RMB 100 million", "hundred million": the Chinese 亿 written in English (2026-12-10 review).
_HUNDRED_MILLION_RE = __import__("re").compile(
    r"(?<![\d.])(?:100\s*(?:million|mn|mln|m)|hundred\s+million)(?![a-z])", __import__("re").I)
_CCY_RE = __import__("re").compile(r"(?<![A-Za-z])(USD|HKD|CNY|RMB|SGD|JPY|KRW|EUR|GBP|TWD|INR|AUD|CAD|CHF)(?![A-Za-z])", __import__("re").I)


def target_unit_scale(unit: Optional[str]) -> tuple[Optional[float], Optional[str]]:
    """(magnitude, currency) stated in a level target's unit, e.g. "USD bn" -> (1e9, "USD"); (None, ccy) when the
    unit names no magnitude (the value is then taken as stated)."""
    import re
    u = re.sub(r"(?i)^(USD|HKD|CNY|RMB|SGD|JPY|KRW|EUR|GBP|TWD|INR|AUD|CAD|CHF)(?=[a-z])", lambda g: g.group(1) + " ",
               str(unit or "").strip())                                                        # "USDbn" -> "USD bn"
    m = _CCY_RE.search(u)
    ccy = ("CNY" if m.group(1).upper() == "RMB" else m.group(1).upper()) if m else None
    rest = _CCY_RE.sub(" ", u).lower()
    if _HUNDRED_MILLION_RE.search(rest):
        return 1e8, ccy
    for word, mult in _UNIT_SCALE:
        if (re.search(r"(?<![a-z])" + re.escape(word) + r"(?![a-z])", rest) if word.isascii() else word in rest):
            return mult, ccy
    return None, ccy


def _segment_scoped_target(mt: dict, val: float, hist: dict) -> Optional[str]:
    """Why a medium-term target is not the company's own, or None. 2026-11-12 (09988.HK): the extractor took a
    segment's commitment ("operating break-even for Quick Commerce" by FY2029) as the group's operating-margin
    target; the forecast drove the group from a 13.6% margin to zero, FCF negative, and the DCF leg fell out."""
    scope = str(mt.get("scope") or "").strip().lower()
    label = f"{mt.get('metric')} {val:.1%} by {mt.get('target_year')}" if str(mt.get("metric")) in _MARGIN_TARGETS else f"{mt.get('metric')} {val:g} by {mt.get('target_year')}"
    if scope and scope not in ("company", "group", "consolidated"):
        return f"Medium-term target dropped ({label}): scoped to {scope} ({str(mt.get('basis') or '')[:80]}), not the company"
    trailing = hist.get("ebit_margin")
    if (str(mt.get("metric")) in _MARGIN_TARGETS and val <= 0.0
            and isinstance(trailing, (int, float)) and trailing > 0.0):
        return (f"Medium-term target dropped ({label}): a break-even or loss margin for a company earning "
                f"{trailing:.1%} is a segment's target, not the group's ({str(mt.get('basis') or '')[:80]})")
    return None


def _year(s: str) -> Optional[int]:
    import re
    m = re.search(r"(19|20)\d{2}", s or "")
    return int(m.group(0)) if m else None


def eps_year_match_enabled() -> bool:
    """Owner, 2026-12-24 (Azoom): on, a guided EPS is tested against the sales of ITS OWN year. EPS_YEAR_MATCH=off
    restores the old test against the medium-term target year."""
    return os.environ.get("EPS_YEAR_MATCH", "on").strip().lower() not in ("off", "0", "false", "no")


def deconstruct(targets: dict, hist: dict, shares: float, cfg: dict, market_growth: Optional[float]) -> dict:
    """Principle 1: back-solve the unstated lines of the target year and test their compatibility."""
    tax = hist["tax_rate"]
    interest = hist["interest"]
    rev0 = hist["revenue"] or 0.0
    out: dict = {"flags": []}
    tgt = targets.get("target")
    T = targets["T"]
    rev_path = [rev0]
    for g in (targets["g1"], targets["g2"]):
        if g is not None:
            rev_path.append(rev_path[-1] * (1.0 + g))
    revT = rev_path[-1]
    horizon = T
    out["bridge_growth"] = []
    if tgt and tgt["year_index"] > T:
        horizon = min(int(tgt["year_index"]), int(cfg["max_horizon_years"]))
        if tgt["metric"] in ("revenue",):
            revT = float(tgt["value"])
        elif tgt["metric"] == "revenue_growth":
            revT = rev_path[-1] * (1.0 + float(tgt["value"])) ** (horizon - T)
        else:
            # An EPS or margin target says nothing about revenue: the last guided growth rate
            # steps linearly toward the market's (else holds) over the bridge years, instead of
            # flat-lining at zero (the first build's quirk, seen on the Molina trace).
            g_last = targets["g2"] if targets["g2"] is not None else (targets["g1"] or 0.0)
            g_end = market_growth if market_growth is not None else g_last
            n = horizon - T
            for i in range(1, n + 1):
                g_i = g_last + (g_end - g_last) * i / float(n + 1)
                out["bridge_growth"].append(g_i)
                revT *= (1.0 + g_i)
    out["horizon_years"] = horizon
    out["revenue_T"] = revT
    cagr = (revT / rev0) ** (1.0 / horizon) - 1.0 if (rev0 > 0 and horizon > 0 and revT > 0) else None
    out["guided_cagr"] = cagr
    out["market_cagr"] = market_growth
    if cagr is not None and market_growth is not None and cagr - market_growth > float(cfg["organic_spread_flag"]):
        out["flags"].append(f"Guided revenue CAGR {cagr:.1%} runs {(cagr - market_growth) * 1e4:,.0f}bp above the market's {market_growth:.1%}: "
                            "assign the excess to share capture, capacity additions or M&A")
    # the target-year margin and earnings
    mT = targets["m2"] if targets["m2"] is not None else targets["m1"]
    epsT = targets["eps2"] if targets["eps2"] is not None else targets["eps1"]
    if tgt and tgt["year_index"] > T:
        if tgt["metric"] == "eps":
            epsT = float(tgt["value"])
        elif tgt["metric"] in ("ebitda_margin", "operating_margin", "ebit_margin"):
            mT = float(tgt["value"])
    # Owner, 2026-10-04 (plan 1E.4): the estimate fields and an EBITDA-margin target are EBITDA
    # margins; the path below is an EBIT margin (`ebit = revenue × margin`). The EBITDA endpoint
    # used to be applied as EBIT, overstating EBIT by D&A / revenue every year. Converted at the
    # history's D&A intensity; an operating/EBIT-margin target is already on the right basis.
    _ebitda_basis = not (tgt and tgt["year_index"] > T and tgt["metric"] in ("operating_margin", "ebit_margin"))
    # Owner, 2026-10-08 (GILD / AMGN reviews, fix 2): a research FY+1 EBITDA margin more than 5 points from the
    # company's own last EBITDA margin (EBIT + D&A) is on another basis or wrong -- GILD's ~39% against an actual 46%
    # cut EBIT from 36.8% to 29.6% as guidance rose. Only the research's guided CHANGE is taken, from the actual.
    _m1 = targets.get("m1")
    _h_ebitda = ((hist.get("ebit_margin") or 0.0) + float(hist.get("da_pct_revenue") or 0.0)) if hist.get("ebit_margin") is not None else None
    # Owner, 2026-10-08 (reconciliation rule): a gap over 3 points is also rebased unless the street's FY+1 EBITDA
    # margin moves the same way by at least half the gap -- a guided compression the street shares stands (launch
    # costs, IRA), an unexplained one (AMGN: research ~41% vs actual 46% while the street sits higher) does not.
    _gap = (float(_m1) - _h_ebitda) if (isinstance(_m1, (int, float)) and _h_ebitda is not None) else None
    _st = targets.get("street_m1")
    _supported = (_gap is not None and isinstance(_st, (int, float)) and (_st - _h_ebitda) * _gap > 0
                  and abs(_st - _h_ebitda) >= 0.5 * abs(_gap))
    # Owner, 2026-12-01 (Kioxia 285A.T): a gap over 5 points was rebased even when the street (or the research's own
    # EPS) said the same thing -- a memory boom's 75% EBITDA margin ran as 37% EBIT while the street sat at 75%. A big
    # gap now stands when the street's FY+1 margin moves the same way by at least half of it, or when the FY+1 EPS
    # implies an EBITDA margin within 5 points of it (same basis, shown by the company's own earnings).
    _eps_m1 = _eps_implied_ebitda_margin(targets, hist, shares, rev0)
    _eps_supports = (isinstance(_m1, (int, float)) and _eps_m1 is not None and abs(_eps_m1 - float(_m1)) <= 0.05
                     and not targets.get("eps_adjusted"))
    out["margin_support"] = {"history_ebitda": _h_ebitda, "research_m1": _m1, "street_m1": _st, "eps_implied_m1": _eps_m1,
                             "street_supports": bool(_supported), "eps_supports": bool(_eps_supports)}
    _off_basis = _gap is not None and not (_supported or _eps_supports) and (
        abs(_gap) > 0.05 or (abs(_gap) > 0.03 and isinstance(_st, (int, float))))
    # Owner, 2026-12-02 (Singtel): when the holdings that earn the income below EBIT are valued elsewhere (equity
    # bridge), a research margin far ABOVE the consolidated history is on a proportionate basis; the street's and the
    # EPS's "support" is on that same basis (both include the associates), so it is rebased all the same.
    if (_gap is not None and _gap > 0.05 and income_valued_elsewhere_ratio(hist) > 0
            and (_supported or _eps_supports)):
        _off_basis = True
        out["margin_support"]["proportionate_basis"] = True
    if _gap is not None and not (_MARGIN_BOUNDS[0] <= float(_m1) <= _MARGIN_BOUNDS[1]):
        _off_basis = True                                  # sanity bound: no support carries an impossible margin
    if (mT is not None and _ebitda_basis and _off_basis
            and not (tgt and tgt["year_index"] > T and tgt["metric"] in ("ebitda_margin",))):
        _delta = float(mT) - float(_m1)
        out["flags"].append(f"Research EBITDA margin {float(_m1):.1%} (FY+1) is {float(_m1) - _h_ebitda:+.1%} from the company's own "
                            f"{_h_ebitda:.1%}: another basis or an error -- the forecast takes only the guided change "
                            f"({_delta:+.1%}) from the actual margin")
        out["margin_basis_rebased"] = {"research_m1": float(_m1), "history_ebitda": _h_ebitda, "delta": _delta}
        mT = _h_ebitda + _delta
    if mT is not None and _ebitda_basis:
        out["margin_T_ebitda"] = mT
        mT = mT - float(hist.get("da_pct_revenue") or 0.0)
    out["margin_T_basis"] = "EBIT (EBITDA endpoint less D&A / revenue)" if (_ebitda_basis and "margin_T_ebitda" in out) else "EBIT"
    out["margin_T_guided"] = mT
    out["eps_T_guided"] = epsT
    # Owner, 2026-12-24 (Azoom): beyond the guided years the target year is the medium-term one, while the EPS is still
    # FY+2's (or FY+1's). Setting an FY2028 EPS against FY2030 sales read a 61% tax take and cut an 18% margin to 9.8%.
    # The test runs on the EPS's own year; a medium-term MARGIN target is tested at that year's own margin and stands.
    revE, mE = revT, mT
    _eps_off_year = bool(tgt and tgt["year_index"] > T and tgt["metric"] != "eps" and T > 0 and epsT is not None
                         and eps_year_match_enabled())
    _margin_target = bool(_eps_off_year and tgt["metric"] in ("ebitda_margin", "operating_margin", "ebit_margin"))
    out["eps_year_index"] = T if _eps_off_year else horizon
    if _eps_off_year:
        revE = rev_path[-1]
        if _margin_target:
            _near = targets["m2"] if targets["m2"] is not None else targets["m1"]
            if _near is not None and "margin_basis_rebased" in out:
                _near = _h_ebitda + float(_near) - float(_m1)
            mE = (float(_near) - float(hist.get("da_pct_revenue") or 0.0)) if _near is not None else None
    ebit_T = revE * mE if mE is not None else None
    ni_T_from_eps = epsT * shares if (epsT is not None and shares) else None
    ni_T_from_ebit = (ebit_T - interest) * (1.0 - tax) if ebit_T is not None else None
    out["ebit_T_implied"] = revT * mT if mT is not None else None
    out["net_income_T_from_eps"] = ni_T_from_eps
    out["net_income_T_from_margin"] = ni_T_from_ebit
    _rT, revT, _mT0, mT = revT, revE, mT, mE            # the test below runs on the EPS's own year
    # Owner, 2026-11-25: guided EPS carries the recurring income below EBIT (associates, investment income), which
    # the forecast now carries as its own line, so the EBIT that EPS implies excludes it: NI = (EBIT - i)(1-t) + NOI.
    _nonop_T = nonop_ratio_in_eps(hist) * float(revT or 0.0)
    if ni_T_from_eps is not None and ebit_T is not None and ebit_T - interest > 0:
        implied_tax = 1.0 - (ni_T_from_eps - _nonop_T) / (ebit_T - interest)
        out["implied_tax_rate"] = implied_tax
        if not (0.0 <= implied_tax <= 0.45) and targets.get("eps_adjusted"):
            # Owner, 2026-10-06 (plan E28, PFE / LLY): adjusted (non-GAAP) EPS excludes amortisation, deal and
            # one-off costs, so it cannot set a GAAP margin -- the guided / history margin stands.
            out["flags"].append(f"Guided EPS is on an adjusted (non-GAAP) basis: it implies a {implied_tax:.0%} tax-and-"
                                f"non-operating take against a GAAP margin, so it does not set the margin ({mT:.1%} stands)")
        elif not (0.0 <= implied_tax <= 0.45) and not _eps_margin_plausible((ni_T_from_eps - _nonop_T) / (1.0 - tax) + interest, revT, hist):
            # 2026-11-12 (09988.HK): research EPS per ADS (8 shares) over ordinary shares implied a 109.6% EBIT margin;
            # taking it made the share-count check pass by construction (EPS x shares = net income) and sent the DCF
            # to 646 against a 92 spot. An implausible implied margin means the EPS is off the model's share basis:
            # the margin stands, and the share-count check fails and acts on the EPS.
            out["eps_margin_implausible"] = ((ni_T_from_eps - _nonop_T) / (1.0 - tax) + interest) / revT if revT else None
            out["flags"].append(f"Guided EPS implies an EBIT margin of {out['eps_margin_implausible']:.1%} against "
                                f"{float(hist.get('ebit_margin') or 0.0):.1%} trailing: not on the model's share basis (ADS, units or "
                                f"currency), so it does not set the margin ({mT:.1%} stands)")
        elif not (0.0 <= implied_tax <= 0.45) and income_valued_elsewhere_ratio(hist) > 0:
            # Owner, 2026-12-02 (Singtel): a holding company's EPS is mostly the income of stakes the bridge values at
            # market (associates); it cannot set the CONSOLIDATED operating margin -- taking it put 20.2% against 7.9%
            # and valued the associates twice. The margin stands.
            out["eps_margin_holdings"] = True
            out["flags"].append(f"Guided EPS includes the income of holdings valued in the equity bridge (implied "
                                f"tax-and-non-operating take {implied_tax:.0%}): it does not set the consolidated "
                                f"margin ({mT:.1%} stands)")
        elif not (0.0 <= implied_tax <= 0.45):
            # Owner, 2026-10-04 (plan EN3): flagged AND resolved. Guided EPS is the endpoint management and
            # the street both state, and it carries the share count; the margin that delivers it at the
            # history's tax and interest replaces the incompatible margin (Molina: the margin path put
            # FY27 EBIT at 2.7x consensus while guided EPS supported a third of it).
            out["margin_T_conflicting"] = mT
            _ebit_e = (ni_T_from_eps - _nonop_T) / (1.0 - tax) + interest
            out["margin_T_guided"] = _mT0 if _margin_target else (_ebit_e / revT if revT else mT)
            out["ebit_T_implied"] = out["margin_T_guided"] * _rT
            out["margin_T_basis"] = "EBIT implied by guided EPS (the guided margin conflicted with it)"
            out["flags"].append(f"Guided EPS and guided margin are not compatible: they imply a {implied_tax:.0%} tax-and-non-operating take "
                                f"(history {tax:.0%}); the forecast takes the EBIT margin guided EPS implies "
                                f"({out['margin_T_guided']:.1%}, not {mT:.1%})")
    if (ni_T_from_eps is not None and ebit_T is None and targets.get("eps_adjusted")
            and not targets.get("eps_basis_ratio")):
        # Owner, 2026-10-06 (plan E28) applied to the EPS-only branch too (2026-12-08, CSCO review): an adjusted
        # (non-GAAP) EPS excludes amortisation, SBC and one-offs, so it cannot set a GAAP margin -- CSCO's $6.00 adjusted
        # EPS back-solved a 34.9% EBIT margin against 24.3% filed GAAP. It stays for the forward P/E; the margin follows
        # the company's own history. (A block carrying a measured adjusted / reported ratio has already converted.)
        out["flags"].append(f"Guided EPS {epsT:,.2f} is on an adjusted (non-GAAP) basis: it does not set the GAAP "
                            "margin, which follows the company's own history")
    elif ni_T_from_eps is not None and ebit_T is None and income_valued_elsewhere_ratio(hist) <= 0:
        # back-solve the EBIT the EPS needs at the history's tax and interest (not for a holdco whose EPS is mostly
        # the income of stakes valued in the bridge -- owner, 2026-12-02, Singtel)
        _ebit_eps = (ni_T_from_eps - _nonop_T) / (1.0 - tax) + interest
        if _eps_margin_plausible(_ebit_eps, revT, hist):
            out["margin_T_implied"] = _ebit_eps / revT if revT else None
            out["ebit_T_implied"] = out["margin_T_implied"] * _rT if out["margin_T_implied"] is not None else _ebit_eps
            if _mT0 is not None:
                out.pop("margin_T_implied", None); out["ebit_T_implied"] = _rT * _mT0    # a stated target margin stands
        else:
            # 2026-11-25 (V prod): EPS growth (11.5%) read as an EPS level ($0.115) implied a 1.8% EBIT margin against
            # 62.9% trailing and priced the DCF at 6.6. Off the model's basis: the margin holds history.
            out["eps_margin_implausible"] = (_ebit_eps / revT) if revT else None
            out["flags"].append(f"Guided EPS {epsT:,.3f} implies an EBIT margin of {out['eps_margin_implausible']:.1%} against "
                                f"{float(hist.get('ebit_margin') or 0.0):.1%} trailing: not on the model's basis (a growth rate "
                                "read as a level, units, ADS or currency), so it does not set the margin")
    return out


#: Sanity bounds on a carried EBITDA margin (owner, 2026-12-01): outside them a research margin is never carried.
_MARGIN_BOUNDS = (-0.50, 0.95)
#: ... and on a carried year's EBIT margin (after D&A).
_EBIT_MARGIN_BOUNDS = (-0.60, 0.90)


def _eps_implied_ebit_margin(eps: Optional[float], rev: Optional[float], hist: dict, shares: Optional[float]) -> Optional[float]:
    """The EBIT margin an EPS implies on `rev` at the history's tax, interest and recurring non-operating income."""
    tax = hist.get("tax_rate")
    if eps is None or eps <= 0 or not rev or rev <= 0 or not shares or not isinstance(tax, (int, float)) or tax >= 1.0:
        return None
    nonop = nonop_ratio_in_eps(hist) * float(rev)
    ebit = (float(eps) * float(shares) - nonop) / (1.0 - float(tax)) + float(hist.get("interest") or 0.0)
    return ebit / float(rev)


def _eps_implied_ebitda_margin(targets: dict, hist: dict, shares: Optional[float], rev0: Optional[float]) -> Optional[float]:
    """The FY+1 EBITDA margin the FY+1 EPS implies (EBIT margin + the history's D&A / revenue), or None."""
    g1 = targets.get("g1")
    if g1 is None or not rev0:
        return None
    m = _eps_implied_ebit_margin(targets.get("eps1"), float(rev0) * (1.0 + float(g1)), hist, shares)
    return (m + float(hist.get("da_pct_revenue") or 0.0)) if m is not None else None


def _eps_margin_plausible(ebit_implied: float, rev: float, hist: dict) -> bool:
    """Whether the EBIT margin a guided EPS implies is one the company could earn: at most double its trailing EBIT
    margin or 20 points above it, whichever is higher. No trailing margin, no bound (EN3 applies as before)."""
    h = hist.get("ebit_margin")
    if not rev or not isinstance(h, (int, float)):
        return True
    m = ebit_implied / rev
    # 2026-11-25 (V): the bound is two-sided -- a guided EPS on the wrong basis can imply a collapse as easily as a
    # boom (V: 1.8% against 62.9% trailing priced the DCF at 6.6). Below half the trailing margin AND more than 20
    # points under it is off the model's basis too.
    if h > 0 and m < min(0.5 * h, h - 0.20):
        return False
    return m <= max(2.0 * h, h + 0.20)


def _explicit_margin_pins(tg: dict, dec: dict, hist: dict, shares: Optional[float], rev_all: list[float], lead_n: int,
                          T: int, margin_source: str) -> tuple[dict, dict]:
    """({year: EBIT margin}, record): the estimate's FY+1 / FY+2 margin as DCF years lead+1 / lead+2 (owner,
    2026-12-01). EBITDA margins convert to EBIT at the history's D&A / revenue (the endpoint's own conversion), shifted
    by the rebase when the research margin sat on another basis. With no margin but an EPS, the EBIT margin that EPS
    implies at the history's tax and interest (when plausible). The record says what was carried, or why not."""
    da = float(hist.get("da_pct_revenue") or 0.0)
    pins: dict[int, float] = {}
    years: list[dict] = []
    not_carried: list[str] = []
    rebased = dec.get("margin_basis_rebased")
    shift = (float(rebased["history_ebitda"]) - float(rebased["research_m1"])) if rebased else 0.0
    margins = ((1, tg.get("m1")), (2, tg.get("m2")))
    has_margin = any(m is not None for _, m in margins)
    if dec.get("margin_T_conflicting") is not None:
        not_carried.append("guided EPS and the guided margin conflict: the margin path runs to the EBIT margin the EPS "
                           "implies, the research margin is not carried year by year")
    elif has_margin:
        for k, m in margins:
            t = lead_n + k
            if m is None or t > T:
                continue
            ebit = float(m) + shift - da
            if not (_EBIT_MARGIN_BOUNDS[0] <= ebit <= _EBIT_MARGIN_BOUNDS[1]):
                not_carried.append(f"FY+{k} EBITDA margin {float(m):.1%} gives an EBIT margin of {ebit:.1%}, outside the "
                                   f"sanity bounds {_EBIT_MARGIN_BOUNDS[0]:.0%} to {_EBIT_MARGIN_BOUNDS[1]:.0%}")
                continue
            pins[t] = ebit
            years.append({"year": t, "fy": f"FY+{k}", "basis": "EBITDA margin", "estimate": float(m),
                          "rebase_shift": round(shift, 6) if rebased else None, "da_pct": round(da, 6), "ebit_margin": ebit})
        if rebased:
            not_carried.append(f"the research EBITDA margin {float(rebased['research_m1']):.1%} is "
                               f"{float(rebased['research_m1']) - float(rebased['history_ebitda']):+.1%} from the company's "
                               f"own {float(rebased['history_ebitda']):.1%} with no street or EPS support: another basis or an "
                               "error, so only its guided change is carried from the actual")
    elif tg.get("eps_adjusted"):
        not_carried.append("no margin estimate, and the EPS is on an adjusted (non-GAAP) basis: it cannot set a GAAP "
                           "margin, so the margin holds history")
    elif dec.get("eps_margin_implausible") is not None:
        not_carried.append(f"no margin estimate, and the EPS implies an EBIT margin of {float(dec['eps_margin_implausible']):.1%}: "
                           "off the model's basis, so the margin holds history")
    else:
        for k, e in ((1, tg.get("eps1")), (2, tg.get("eps2"))):
            t = lead_n + k
            if e is None or t > T or t >= len(rev_all):
                continue
            m = _eps_implied_ebit_margin(e, rev_all[t], hist, shares)
            if m is None or not _eps_margin_plausible(m * rev_all[t], rev_all[t], hist) or not (
                    _EBIT_MARGIN_BOUNDS[0] <= m <= _EBIT_MARGIN_BOUNDS[1]):
                not_carried.append(f"FY+{k} EPS {float(e):,.2f} implies an implausible EBIT margin"
                                   + (f" ({m:.1%})" if m is not None else "") + ": not carried")
                continue
            pins[t] = m
            years.append({"year": t, "fy": f"FY+{k}", "basis": "EBIT margin implied by EPS", "estimate": float(e),
                          "ebit_margin": m})
    rec = {"carried": bool(pins), "years": years, "margin_source": margin_source,
           "reason": ("; ".join(not_carried) if not_carried else (None if pins else "the estimate gives no margin or EPS for "
                                                                                     "the guided years: the margin holds history"))}
    return pins, rec


# ── the forecast ──────────────────────────────────────────────────────────────

def build_forecast(block: dict, *, scenario: str, series: list[dict], profile_name: str, sector: str,
                   wacc: float, tgr: float, shares: float, net_debt: float, spot: Optional[float] = None,
                   peer_ev_ebitda: Optional[float] = None, market_growth: Optional[float] = None,
                   engine_growth_path: Optional[list[float]] = None, fcf_margin_base: Optional[float] = None,
                   cfg: Optional[dict] = None, hist: Optional[dict] = None, overrides: Optional[dict] = None,
                   fx_to_valuation: float = 1.0, valuation_currency: Optional[str] = None,
                   holdings_netted: bool = False) -> Optional[dict]:
    """The intermediate years from today to the guided endpoints, by the owner's five principles.

    Returns the per-year table, the schedules the DCF leg runs on (growth and FCF margin for
    PROJECTION_YEARS years), the deconstruction, the terminal diagnostics and the invariants;
    None when the block carries no FY+1 revenue growth for this scenario.

    `hist` is a precomputed `history_ratios` result (the interactive recompute passes the one the
    run stored, so no statements are re-read); `overrides` are the user's: `fade_years` on the
    config, `tax_rate`, `capex_alpha`, `nwc_intensity` on the history. The estimate overrides
    (growth, margins, EPS, the medium-term target) are applied to `block` by the caller."""
    cfg = dict(cfg or load_cfg())
    ov = dict(overrides or {})
    if not block or not shares or shares <= 0:
        return None
    if _num(ov.get("fade_years")) is not None:
        cfg["fade_years"] = int(max(1, min(8, round(float(ov["fade_years"])))))
    hist = dict(hist) if hist else history_ratios(series, cfg)
    # Owner, 2026-11-25: income below EBIT that recurs (associates' share of profit, investment income) is its own
    # forecast line, valued in the cash flow -- unless the holdings that earn it are already counted as cash in net
    # debt (then it would be valued twice). Losses there are not projected as recurring.
    if "non_operating_ratio_used" not in hist:          # a recompute passes the engine's decision back in
        _nor = float(hist.get("non_operating_ratio") or 0.0)
        hist["non_operating_ratio_used"] = _nor if (_nor > 0 and not holdings_netted) else 0.0
    applied: dict = {}
    for k in ("tax_rate", "capex_alpha", "nwc_intensity"):
        if _num(ov.get(k)) is not None:
            hist[k] = float(ov[k])
            applied[k] = float(ov[k])
            if k == "tax_rate":
                hist["tax_rate_source"] = "user override"
    if _num(ov.get("fade_years")) is not None:
        applied["fade_years"] = cfg["fade_years"]
    roic_user = _num(ov.get("terminal_roic"))
    if roic_user is not None:
        applied["terminal_roic"] = float(roic_user)
    if not hist.get("revenue"):
        return None
    tg = targets_for(block, scenario, hist)
    tg["eps_adjusted"] = bool((block or {}).get("_eps_adjusted"))     # plan E28
    tg["street_m1"] = _num((block or {}).get("_street_ebitda_margin_fy1"))
    tg["mid_cycle"] = _num((block or {}).get("_mid_cycle_ebit_margin"))           # owner, 2026-11-12 (cycle.py)
    tg["cycle_reversion_years"] = _num((block or {}).get("_cycle_reversion_years"))
    tg["trend_rev0"] = _num((block or {}).get("_trend_revenue0"))                # owner, 2026-11-24 (cycle peak)
    tg["trend_growth"] = _num((block or {}).get("_trend_revenue_growth"))
    if tg["g1"] is None:
        return None
    # Owner, 2026-10-04 (plan 1B.1): guided EPS is in the filing's currency; net income here is in
    # the valuation currency. BIRK's EUR EPS against USD net income implied 279m shares for 184m.
    _eps_ccy = str((((block or {}).get("guidance") or {}).get("eps") or {}).get("currency") or "").upper()
    _fxe = float(fx_to_valuation) if isinstance(fx_to_valuation, (int, float)) and fx_to_valuation > 0 else 1.0
    if (_eps_ccy and valuation_currency and _eps_ccy == str(valuation_currency).upper()) or (block or {}).get("_eps_in_valuation_ccy"):
        _fxe = 1.0                                         # 2026-12-01: the street fallback's EPS is FX'd already
    if _fxe != 1.0:
        for _k in ("eps1", "eps2"):
            if tg.get(_k) is not None:
                tg[_k] = tg[_k] * _fxe
        if tg.get("target") and tg["target"].get("metric") == "eps":
            tg["target"]["value"] = float(tg["target"]["value"]) * _fxe
    # Owner, 2026-12-07 (MRVL): a revenue target is a level -- its stated magnitude applies ("80 USD bn" is 80e9), and
    # a figure in the filing's currency is converted to the valuation currency the history is in (as EPS is above).
    if tg.get("target") and tg["target"].get("metric") == "revenue":
        _mult, _tccy = target_unit_scale(tg["target"].get("unit"))
        _fxr = float(fx_to_valuation) if isinstance(fx_to_valuation, (int, float)) and fx_to_valuation > 0 else 1.0
        if _tccy and valuation_currency and _tccy == str(valuation_currency).upper():
            _fxr = 1.0
        tg["target"]["value_as_stated"] = float(tg["target"]["value"])
        tg["target"]["value"] = float(tg["target"]["value"]) * (_mult or 1.0) * _fxr
    # Owner, 2026-10-07 (share-count intervention): a block rebuilt on STREET EPS carries the street's adjusted
    # figures for the forward legs (the peers' P/E basis) and the company's adjusted / reported ratio; the margin
    # and the share-count check run on the REPORTED equivalent, the basis of the model's net income.
    _r_basis = _num((block or {}).get("_eps_basis_ratio"))
    if _r_basis and _r_basis > 0 and abs(_r_basis - 1.0) > 1e-9:
        for _k in ("eps1", "eps2"):
            if tg.get(_k) is not None:
                tg[_k] = tg[_k] / _r_basis
        tg["eps_basis_ratio"] = _r_basis
    # Owner, 2026-10-04 (plan 1B.4): place the research's FY+1 on the right projection year. Year 1
    # is the fiscal year after the last audited one; research that labels a LATER year as its FY+1
    # (09618.HK: FY2027 against an FY2025 last actual) had its growth applied a year early. The
    # skipped years run on the engine's own path; research whose FY+1 is already reported drops it.
    _fy0, _y1 = hist.get("fy0"), _year(str(block.get("fiscal_year_1") or ""))
    lead: list[float] = []
    _lead_src: list[str] = []
    if _fy0 and _y1:
        _off = _y1 - (_fy0 + 1)
        if _off > 0:
            _eng = list(engine_growth_path or [])
            # Owner, 2026-12-07 (model review, NVDA): a skipped year the street covers (3+ analysts) runs on
            # consensus growth, not the engine's own path. NVDA's FY2027 was 86% elapsed with consensus at +96%;
            # the engine's +15% put DCF revenue 41% under consensus in FY2027 and 22% under by FY2031.
            _sl = (block or {}).get("_street_lead_growth") or {}
            # The street path chains from the last actual: its first year must be FY0+1. AVGO (2026-12): FY2026 had
            # ended unreported, so the street's first year was FY2027 and its growth ran over two years.
            try:
                if not isinstance(_sl, dict) or min(int(k) for k in _sl) != _fy0 + 1:
                    _sl = {}
            except (TypeError, ValueError):
                _sl = {}
            lead, _lead_src = [], []
            for i in range(min(_off, 3)):
                _sg = _sl.get(str(_fy0 + 1 + i)) if isinstance(_sl, dict) else None
                if isinstance(_sg, (int, float)):
                    lead.append(float(_sg)); _lead_src.append("street")
                else:
                    lead.append(_eng[i] if i < len(_eng) and _eng[i] is not None else tg["g1"]); _lead_src.append("engine")
        elif _off < 0:
            if tg["g2"] is None:
                return None
            tg.update(g1=tg["g2"], g2=None, m1=tg["m2"] if tg["m2"] is not None else tg["m1"], m2=None,
                      eps1=tg["eps2"], eps2=None, T=1)
            if tg.get("target"):
                tg["target"]["year_index"] -= 1
    code, arche, arche_reason = archetype_route(profile_name, sector)
    _adj_map = cfg.get("archetype_growth_adj") if isinstance(cfg.get("archetype_growth_adj"), dict) else {}
    _adj = _num(_adj_map.get(code))
    calibration_applied = None
    if _adj:
        tg["g1"] = tg["g1"] + _adj
        if tg["g2"] is not None:
            tg["g2"] = tg["g2"] + _adj
        calibration_applied = {"archetype_growth_adj": round(_adj, 6), "archetype": code,
                               "version_id": _adj_map.get("_version_id")}
    _lead_rev = hist["revenue"]
    for _l in lead:
        _lead_rev *= (1.0 + _l)
    dec = deconstruct(tg, {**hist, "revenue": _lead_rev}, shares, cfg, market_growth)
    if tg.get("target_dropped"):
        dec["flags"].append(tg["target_dropped"])
    if lead:
        dec["lead_years"] = [round(x, 6) for x in lead]
        _src = "street consensus" if all(x == "street" for x in _lead_src) else (
            "the engine path" if all(x == "engine" for x in _lead_src) else "street consensus, then the engine path")
        dec["lead_years_source"] = list(_lead_src)
        dec["flags"].append(f"Research FY+1 is {block.get('fiscal_year_1')} against a last actual of FY{_fy0}: "
                            f"{len(lead)} year(s) before it run on {_src} ({', '.join(f'{x:+.1%}' for x in lead)})")
    T = min(int(dec["horizon_years"]) + len(lead), PROJECTION_YEARS)
    rev0, m0 = hist["revenue"], hist["ebit_margin"] if hist["ebit_margin"] is not None else 0.0
    tax, interest = hist["tax_rate"], hist["interest"]
    mT = dec.get("margin_T_guided") if dec.get("margin_T_guided") is not None else dec.get("margin_T_implied")
    if mT is None:
        mT = m0                                             # no margin endpoint: hold the margin, growth only
        margin_source = "held at history (no guided margin)"
    else:
        margin_source = "guided" if dec.get("margin_T_guided") is not None else "implied by guided EPS"
    curve = margin_curve(code, T, cfg)
    # revenue path: the guided years, then a constant CAGR to the target revenue
    revs = [rev0]
    for g in list(lead) + [tg["g1"], tg["g2"]]:
        if g is not None and len(revs) <= T:
            revs.append(revs[-1] * (1.0 + g))
    if len(revs) - 1 < T:
        rem = T - (len(revs) - 1)
        bridge = dec.get("bridge_growth") or []
        if len(bridge) == rem:
            for g_i in bridge:
                revs.append(revs[-1] * (1.0 + g_i))
        else:
            step = (dec["revenue_T"] / revs[-1]) ** (1.0 / rem) if revs[-1] > 0 and dec["revenue_T"] > 0 else 1.0
            for _ in range(rem):
                revs.append(revs[-1] * step)
    # Owner, 2026-10-08 (GILD / AMGN reviews, fix 1): where the street covers later years (3+ analysts), revenue follows
    # its year-on-year growth past the guided years before the fade -- set on blocks with an accepted LOE input, where
    # the generic fade plus the LOE overlay shrank AMGN 2% a year against a growing consensus.
    T_rev = T
    for _sg in (block or {}).get("_street_growth_path") or []:
        if T_rev < PROJECTION_YEARS and isinstance(_sg, (int, float)):
            revs.append(revs[-1] * (1.0 + float(_sg)))
            T_rev += 1
    # fade: growth decays linearly to tgr over fade_years, then tgr to year 10
    gT = revs[-1] / revs[-2] - 1.0 if len(revs) > 1 and revs[-2] > 0 else tg["g1"]
    F = int(cfg["fade_years"])
    growth_sched: list[float] = []
    for t in range(1, PROJECTION_YEARS + 1):
        if t <= T_rev:
            growth_sched.append(revs[t] / revs[t - 1] - 1.0)
        elif t <= T_rev + F:
            growth_sched.append(gT + (float(tgr) - gT) * (t - T_rev) / float(F + 1))
        else:
            growth_sched.append(float(tgr))
    # Owner, 2026-11-24: at a cycle peak whose revenue is price-inflated, the top line converges to its ten-year
    # trend path over the reversion years after the guided years (MU: $133bn against a $48bn trend), then fades
    # from the trend growth to the terminal rate. Peak pricing is not compounded into the terminal value.
    _trc = None
    _tr0, _trg = tg.get("trend_rev0"), tg.get("trend_growth")
    if _tr0 and _tr0 > 0 and _trg is not None:
        _Rr = max(1, int(tg.get("cycle_reversion_years") or 3))
        _rev_T = rev0
        for _g in growth_sched[:T_rev]:
            _rev_T *= (1.0 + _g)
        _end = T_rev + _Rr
        _tgt = float(_tr0) * (1.0 + float(_trg)) ** _end
        if _end <= PROJECTION_YEARS and _rev_T > _tgt > 0:
            _step = (_tgt / _rev_T) ** (1.0 / _Rr) - 1.0
            for _t in range(T_rev + 1, _end + 1):
                growth_sched[_t - 1] = _step
            for _t in range(_end + 1, PROJECTION_YEARS + 1):
                _k = _t - _end
                growth_sched[_t - 1] = (float(_trg) + (float(tgr) - float(_trg)) * _k / float(F + 1)) if _k <= F else float(tgr)
            _trc = {"revenue_at_guided_end": _rev_T, "trend_revenue_at_target": _tgt, "years": _Rr, "after_year": T_rev,
                    "annual_change": _step, "trend_growth": float(_trg)}
            dec["flags"].append(f"Cycle peak: revenue converges to its ten-year trend path over {_Rr} years after year "
                                f"{T_rev} ({_step:+.1%} a year), then fades from the trend growth {float(_trg):.1%} to the "
                                f"terminal rate -- peak pricing is not compounded")
    # extend revenue to year 10 on the faded growth
    rev_all = [rev0]
    for t in range(1, PROJECTION_YEARS + 1):
        rev_all.append(rev_all[-1] * (1.0 + growth_sched[t - 1]))
    # margin path: the archetype curve to the target margin, held after T (steady state)
    # Owner, 2026-11-12: a cyclical does not hold the margin it is guided to -- after the guided years it returns to
    # its own mid-cycle EBIT margin over the reversion years (a peak fades, a trough recovers), and the terminal
    # value capitalises mid-cycle.
    _mid = tg.get("mid_cycle")
    _R = max(1, int(tg.get("cycle_reversion_years") or 3))
    # Owner, 2026-12-01 (Kioxia 285A.T): the estimate's own FY+1 / FY+2 margin is the margin of DCF years 1-2. Before,
    # year 1 sat on the archetype curve between the actual and the FY+2 endpoint, so the FY+1 margin (and the EPS it
    # carries) never reached the DCF. Pinned years take the estimate; the years between follow the curve.
    pins, margin_carry = _explicit_margin_pins(tg, dec, hist, shares, rev_all, len(lead), T, margin_source)
    _anchors = sorted([(0, m0)] + list(pins.items()) + ([(T, mT)] if T not in pins else []))
    _c = lambda x: 0.0 if x <= 0 else curve[x - 1]          # noqa: E731
    margins = []
    for t in range(1, PROJECTION_YEARS + 1):
        if t in pins:
            m_t = pins[t]
        elif t == T:
            m_t = mT
        elif t < T:
            p_t, p_m = max(a for a in _anchors if a[0] < t)
            n_t, n_m = min(a for a in _anchors if a[0] > t)
            _den = _c(n_t) - _c(p_t)
            w = ((_c(t) - _c(p_t)) / _den) if abs(_den) > 1e-12 else (t - p_t) / float(n_t - p_t)
            m_t = p_m + (n_m - p_m) * w
        else:
            m_t = mT
        if _mid is not None and t > T:
            m_t = mT + (float(_mid) - mT) * min(1.0, (t - T) / float(_R))
        margins.append(m_t)
    _mcr = None
    if _mid is not None:
        dec["flags"].append(f"Cyclical: the EBIT margin returns from the guided {mT:.1%} to its mid-cycle {float(_mid):.1%} "
                            f"over {_R} years after year {T}; the terminal value capitalises mid-cycle")
        _mcr = {"from": mT, "to": float(_mid), "years": _R, "after_year": T}
    # three statements
    da_prev, life = hist["da"], float(cfg["da_useful_life_years"])
    alpha, nwc_i = hist["capex_alpha"], hist["nwc_intensity"]
    # Plan E1 (owner, 2026-10-07; GILD / AMGN): when D&A runs well above capex the gap is acquired-intangible
    # amortisation. Setting capex = D&A then charged that non-cash amortisation as cash every year (AMGN capex 13.4% of
    # revenue vs 5.1% actual, ~$3bn a year; GILD FCF margin 34% -> 21-23%). In that case capex follows its historical
    # intensity, depreciation rolls with it, and amortisation runs off over amortisation_runoff_years.
    _cx0, _da0 = float(hist.get("capex") or 0.0), float(hist.get("da") or 0.0)
    capex_rule = _capex_rule(hist, cfg, profile_name)
    amort_mode = capex_rule["mode"] == "amortisation split"
    dep_prev = min(_da0, _cx0) if amort_mode else None
    amort0 = (_da0 - dep_prev) if amort_mode else 0.0
    cx_int = float(hist.get("capex_intensity") or 0.0)
    amort_n = float(capex_rule.get("runoff_years") or cfg.get("amortisation_runoff_years", 10))
    shares_path = [float(shares)]
    epsT = dec.get("eps_T_guided")
    # Owner, 2026-12-07 (CRWV): ONE D&A schedule. Street / research EBITDA margins were turned into EBIT at the last
    # year's D&A share of revenue (CRWV 47.8%) while the D&A line rolled from last year's absolute D&A (18.8% of year-1
    # revenue): model EBITDA -3.3% against the street's +25.7%, ~3.8bn short in year 1, and D2 put it into the DCF.
    # Second pass (owner, same day): D&A is split as filed (`da_split_history`), and each part rolls on its own base --
    #   depreciation_t = r_dep x (PP&E_t-1 + G_t / 2)          G_t = growth capex = capex_alpha x new revenue
    #   PP&E_t = PP&E_t-1 + capex_t - depreciation_t,   capex_t = depreciation_t + G_t  => PP&E_t = PP&E_t-1 + G_t
    #   amortisation_t = min(r_amort x intangibles_t-1, intangibles_t-1),  intangibles_t = intangibles_t-1 - amortisation_t
    #   (no acquisitions or other additions are assumed: none is filed or guided)
    #   D&A_t = depreciation_t + amortisation_t; a guided EBITDA year's EBIT = guided EBITDA - D&A_t.
    # alpha = median (capex - D&A) / new revenue in the filed growth years (the company's own marginal capex). After
    # the guided years the EBIT margin the model reached is held (or reverts to mid-cycle from it). A name whose
    # filings give no split keeps the earlier roll, with the reason on da_schedule. DA_PPE_ROLLFORWARD=off restores
    # the earlier roll for every name.
    _ppe0, _rdep = _num(hist.get("ppe")), _num(hist.get("dep_rate_avg_ppe"))
    _ramort, _int0 = _num(hist.get("amort_rate_avg_intangibles")), _num(hist.get("intangibles_ex_goodwill"))
    _roll = (da_ppe_rollforward_enabled() and not amort_mode and _ppe0 is not None and _ppe0 > 0
             and _rdep is not None and _ramort is not None)
    _ebitda_path = bool(_roll and margin_source == "guided" and "margin_T_ebitda" in dec
                        and dec.get("margin_T_conflicting") is None
                        and all(y.get("basis") == "EBITDA margin" for y in (margin_carry.get("years") or [])))
    _da_pct_h = float(hist.get("da_pct_revenue") or 0.0)
    _ppe = _ppe0 or 0.0
    _intg = max(float(_int0 or 0.0), 0.0)
    _dep_path, _am_path = [], []
    _mT_model = None
    rows: list[dict] = []
    for t in range(1, PROJECTION_YEARS + 1):
        rev, rev_prev = rev_all[t], rev_all[t - 1]
        ebit = rev * margins[t - 1]
        # Owner, 2026-10-08 (AMGN): in amortisation mode the guided path is an EBITDA margin (EBIT margin + the
        # history's D&A intensity, which carries the acquired-intangible amortisation). As the amortisation runs off,
        # EBIT rises -- holding the EBIT margin silently shrank EBITDA by the run-off (AMGN ~5pt of margin by year 5).
        _ebitda_m = margins[t - 1] + float(hist.get("da_pct_revenue") or 0.0) if amort_mode else None
        if amort_mode:
            capex = cx_int * rev
            dep = dep_prev
            amort = amort0 * max(0.0, 1.0 - t / amort_n)
            da = dep + amort
            ebit = rev * _ebitda_m - da
        elif _roll:
            _g = alpha * max(rev - rev_prev, 0.0)
            _dep = _rdep * (_ppe + 0.5 * _g)
            amort = min(_ramort * _intg, _intg)            # cannot amortise more than the balance
            _intg -= amort
            da = _dep + amort
            capex = _dep + _g                              # capex replaces depreciated PP&E; amortisation is not capex
            _ppe += _g
            _dep_path.append(_dep)
            _am_path.append(amort)
            if _ebitda_path:
                if t <= T:
                    ebit = rev * (margins[t - 1] + _da_pct_h) - da
                    if t == T:
                        _mT_model = ebit / rev if rev else 0.0
                elif _mT_model is not None:
                    _m = _mT_model
                    if _mid is not None:
                        _m = _mT_model + (float(_mid) - _mT_model) * min(1.0, (t - T) / float(_R))
                    ebit = rev * _m
        else:
            da = da_prev
            capex = da + alpha * max(rev - rev_prev, 0.0)
            amort = 0.0
        nopat = ebit * (1.0 - tax)
        dnwc = nwc_i * (rev - rev_prev)
        # recurring income below EBIT (associates' share is reported after tax): its own line, in cash flow and NI
        noi = float(hist.get("non_operating_ratio_used") or 0.0) * rev
        ufcf = nopat + da - capex - dnwc + noi
        ni = (ebit - interest) * (1.0 - tax) + noi
        sh = shares_path[-1]
        rows.append({"year": t, "revenue": rev, "growth": growth_sched[t - 1],
                     "ebit_margin": (ebit / rev if ((amort_mode or _ebitda_path) and rev) else margins[t - 1]), "ebit": ebit,
                     "tax": (ebit - interest) * tax if ebit > interest else 0.0, "nopat": nopat, "da": da, "capex": capex,
                     "capex_maintenance": (min(capex, da - amort) if (amort_mode or _roll) else da),
                     "capex_growth": (capex - min(capex, da - amort)) if (amort_mode or _roll) else capex - da,
                     "amortisation": amort, "delta_nwc": dnwc, "ufcf": ufcf, "non_operating_income": noi,
                     "net_income": ni, "shares": sh, "eps": (ni / sh) if sh else None, "fcf_margin": (ufcf / rev) if rev else 0.0,
                     "phase": (("street consensus" if _lead_src[t - 1] == "street" else "engine path") if t <= len(lead) else "guided") if t <= T else ("fade" if t <= T + F else "steady")})
        if amort_mode:
            dep_prev = dep + (capex - dep) / life
        else:
            da_prev = da + (capex - da) / life
        shares_path.append(sh)
    da_schedule = ({"mode": "filed split", "dep_rate_on_average_net_ppe": _rdep,
                    "amort_rate_on_average_intangibles": _ramort, "ppe0": _ppe0, "ppe_end": _ppe,
                    "intangibles0": _int0, "intangibles_end": _intg, "depreciation": _dep_path, "amortisation": _am_path,
                    "source": hist.get("da_split_source"), "ebitda_basis": _ebitda_path, "ebit_margin_T_model": _mT_model,
                    "basis": ("depreciation = r_dep x average net PP&E; amortisation = r_amort x opening intangibles ex-goodwill "
                              f"(no additions); capex = depreciation + {alpha:.2f} x new revenue"
                              + ("; guided EBITDA years: EBIT = EBITDA - (depreciation + amortisation)" if _ebitda_path else ""))}
                   if _roll else {"mode": "amortisation split" if amort_mode else "rolled from last year's D&A over a default life",
                                  "reason": (None if amort_mode else "switched off (DA_PPE_ROLLFORWARD=off)" if not da_ppe_rollforward_enabled()
                                             else (hist.get("da_split_reason") or "no filed depreciation / amortisation split"))})
    # share-count integrity: the EPS endpoint implies a share count; the buyback that gets there
    inv: list[dict] = []
    _Th, T = T, max(1, min(T, int(dec.get("eps_year_index") or T) + len(lead))) if eps_year_match_enabled() else T   # the EPS's own year
    if epsT is not None and rows[T - 1]["net_income"] and epsT > 0:
        # Owner, 2026-12-02 (Singtel): guided EPS contains the income of holdings the model values elsewhere (equity
        # bridge); compare like with like, or the gap reads as a buyback the company never planned.
        _ni_eps_basis = rows[T - 1]["net_income"] + income_valued_elsewhere_ratio(hist) * rows[T - 1]["revenue"]
        implied_shares = _ni_eps_basis / epsT
        d_sh = float(shares) - implied_shares
        price = spot if (spot and spot > 0) else None
        need = d_sh * price if (price and d_sh > 0) else None
        ok = None
        detail = (f"guided EPS implies {implied_shares / 1e6:,.0f}m shares in the target year vs {shares / 1e6:,.0f}m today"
                  + (f"; {d_sh / 1e6:,.0f}m to retire needs about {need / 1e9:,.1f}bn of buybacks over {T} years "
                     f"against a {hist['buyback_median'] / 1e9:,.1f}bn a year history" if need is not None else ""))
        if need is not None and hist["buyback_median"] >= 0:
            ok = need <= hist["buyback_median"] * T * 1.5 + 1e-9
        elif d_sh <= 0:
            # Owner, 2026-10-04 (plan EN3): implied shares ABOVE today's are not a pass -- beyond 15% they
            # are an endpoint conflict (Molina: 141m implied against 52m read PASS).
            ok = implied_shares <= float(shares) * 1.15
        if block.get("_eps_adjusted"):
            # Plan E28 (LLY): a non-GAAP EPS endpoint against GAAP net income implies a share count that is a
            # basis artefact, not a buyback plan -- reported, neither failed nor used to re-base EPS.
            ok = None
            detail = ("n/a: guided EPS is on an adjusted (non-GAAP) basis, the model's net income on GAAP; " + detail)
        elif block.get("_eps_filed") and ok is False:
            # Owner, 2026-12-01 (TDnet, 7203.T): the company's filed EPS is on its own share count by definition. A gap
            # is the model's net income missing lines the filing carries (equity-method income Toyota earns on holdings
            # the model values in net debt), not a buyback the EPS assumes -- reported, neither failed nor acted on.
            ok = None
            detail = ("n/a: the EPS is the company's filed forecast, on its own share count; the model's net income "
                      "differs by the non-operating lines it values elsewhere (e.g. investments in net debt); " + detail)
        inv.append({"id": 3, "name": "Share-count integrity", "ok": ok, "detail": detail})
        if ok is not False and not block.get("_eps_adjusted") and not block.get("_eps_filed"):   # a failed check does not re-base EPS on an implausible count
            for r in rows:
                r["eps"] = (r["net_income"] / implied_shares) if (r["year"] >= T and implied_shares > 0) else r["eps"]
    T = _Th
    # operating jaws
    jaws = []
    for t in range(2, T + 1):
        r, p = rows[t - 1], rows[t - 2]
        if r["growth"] < p["growth"] and r["ebit_margin"] > p["ebit_margin"] + float(cfg["jaws_margin_step"]):
            jaws.append(t)
    catalyst = (margin_source == "guided") or code in ("I", "II")
    inv.insert(0, {"id": 1, "name": "Operating jaws", "ok": (True if not jaws else (None if catalyst else False)),
                   "detail": ("no year expands margin into decelerating growth" if not jaws else
                              f"years {jaws} expand margin while growth slows; catalyst: "
                              + ("guided margin" if margin_source == "guided" else
                                 "the archetype's catch-up (rate resets / fixed-cost absorption)" if code in ("I", "II") else "NONE NAMED"))})
    # cash conversion in the steady state
    lo, hi = cfg["cash_conversion_bounds"]
    steady = [r for r in rows if r["phase"] not in ("guided", "engine path", "street consensus") and r["net_income"] > 0]
    conv = [r["ufcf"] / r["net_income"] for r in steady] if steady else []
    conv_med = median(conv) if conv else None
    inv.insert(1, {"id": 2, "name": "Cash-conversion bounds", "ok": (lo <= conv_med <= hi) if conv_med is not None else None,
                   "detail": (f"steady-state UFCF / net income {conv_med:.2f}x (bounds {lo:.2f}-{hi:.2f}); capex alpha {alpha:.2f}, "
                              f"NWC intensity {nwc_i:.2f} of new revenue" if conv_med is not None else "no positive steady-state net income")})
    # Owner, 2026-10-04 (plan 1F.2): a failed check ACTS. Cash conversion above the upper bound is a
    # forecast projecting cash the earnings do not support (Boeing: 1.50x net income on a working-
    # capital release the history cannot repeat, year-1 FCF 2-3x management's $1-3bn guide). Every
    # year's UFCF is held to the bound x that year's net income; the check stays FAILED and says so.
    if conv_med is not None and conv_med > hi:
        _capped = 0
        for r in rows:
            if r["net_income"] > 0 and r["ufcf"] > hi * r["net_income"]:
                r["ufcf"] = hi * r["net_income"]
                r["fcf_margin"] = (r["ufcf"] / r["revenue"]) if r["revenue"] else 0.0
                _capped += 1
        inv[1]["acted"] = True
        inv[1]["detail"] += f"; ACTED: UFCF held to {hi:.2f}x net income in {_capped} year(s)"
    # Owner, 2026-10-10 (cross-sector audit E20, selective gate): conversion BELOW the lower bound fades onto it -- the
    # steady-state years move linearly from the forecast's own conversion to the bound, reaching it in the last year.
    elif conv_med is not None and conv_med < lo:
        _st = [r for r in rows if r["phase"] not in ("guided", "engine path", "street consensus") and r["net_income"] > 0]
        _n = len(_st)
        for i, r in enumerate(_st, start=1):
            _own = r["ufcf"] / r["net_income"]
            _tgt = _own + (lo - _own) * (i / _n)
            if _tgt > _own:
                r["ufcf"] = _tgt * r["net_income"]
                r["fcf_margin"] = (r["ufcf"] / r["revenue"]) if r["revenue"] else 0.0
        inv[1]["acted"] = True
        inv[1]["detail"] += f"; ACTED: steady-state UFCF faded onto {lo:.2f}x net income over {_n} year(s)"
    # terminal: ROIC consistency and the implied exit multiple against the mid-cycle peer median
    last = rows[-1]
    roic_T = hist["roic_median"] if (hist["roic_median"] is not None and hist["roic_median"] == hist["roic_median"]) else None
    # Owner, 2026-11-25: RONIC = WACC by default (growth earns its cost of capital); the user's terminal ROIC overrides.
    roic_terminal = float(wacc) + float(_num((block or {}).get("_terminal_ronic_spread")) or 0.0)   # owner moat rule
    if roic_user is not None:
        roic_terminal = float(roic_user)                  # the user's terminal ROIC, as entered
    reinvest = float(tgr) / roic_terminal if roic_terminal > 0 else None
    # the value-driver terminal value the DCF prices: NOPAT(T+1) x (1 - g/RONIC) / (WACC - g)
    tv = (last["nopat"] * (1.0 + float(tgr)) * (1.0 - (reinvest or 0.0)) / (float(wacc) - float(tgr))
          if float(wacc) > float(tgr) else None)
    _nopat_to_ufcf = (last["nopat"] / last["ufcf"]) if (last.get("ufcf") and last["ufcf"] > 0 and last.get("nopat") is not None
                                                         and last["nopat"] > 0) else None
    ebitda_T = last["ebit"] + last["da"]
    exit_mult = (tv / ebitda_T) if (tv and ebitda_T > 0) else None
    # Owner, 2026-10-04 (Visa review, plan EV7): the check is two-sided and value-driver aware. The
    # ceiling is the higher of the peer median and the multiple the terminal ROIC itself justifies
    # ((1 - g/ROIC) x NOPAT/EBITDA x (1+g) / (WACC - g), +10%) -- Visa's 11.8x against a weak 8.8x peer
    # median was conservative at a 40% ROIC, not a failure. The floor is half the peer median: an exit
    # that low prices the business as if it were in run-off.
    _just = None
    if roic_terminal and roic_terminal > 0 and ebitda_T > 0 and float(wacc) > float(tgr):
        _just = ((1.0 - float(tgr) / roic_terminal) * (last["ebit"] * (1.0 - float(tax)) / ebitda_T)
                 * (1.0 + float(tgr)) / (float(wacc) - float(tgr)))
    _ceil = max(peer_ev_ebitda or 0.0, (_just or 0.0) * 1.10) or None
    _floor = (0.5 * peer_ev_ebitda) if peer_ev_ebitda else None
    _ok = None
    if exit_mult is not None and _ceil:
        _ok = (exit_mult <= _ceil) and (_floor is None or exit_mult >= _floor)
    _detail = "no peer median or no positive terminal EBITDA"
    if exit_mult is not None and peer_ev_ebitda:
        _detail = (f"implied exit EV/EBITDA {exit_mult:.1f}x vs mid-cycle peer median {peer_ev_ebitda:.1f}x"
                   + (f", ROIC-justified {_just:.1f}x" if _just else "")
                   + f"; band {_floor:.1f}x-{_ceil:.1f}x")
        if _ok is False:
            _detail += " -- BELOW the floor (run-off pricing)" if exit_mult < _floor else " -- ABOVE the ceiling"
    # Owner, 2026-11-25: the band is a disclosed cross-check -- never a clamp (E20's terminal_clamp retired).
    _clamp = None
    if _ok is False and exit_mult:
        _detail += "; disclosed, not applied: the value-driver terminal value stands"
    inv.append({"id": 4, "name": "Terminal multiple bounds", "ok": _ok, "detail": _detail,
                "justified_ev_ebitda": _just, "floor": _floor, "ceiling": _ceil,
                **({"acted": True, "terminal_clamp": _clamp} if _clamp else {})})
    inv.append({"id": 5, "name": "No engine residue", "ok": None, "detail": "held by the PM rationale prompt's voice and rounding rules"})
    fcf_sched = [r["fcf_margin"] for r in rows]
    steps = _trace_steps(scenario=scenario, block=block, tg=tg, code=code, arche=arche, arche_reason=arche_reason, dec=dec, T=T, F=F,
                         tax=tax, rows=rows, rev0=rev0, rev_all=rev_all, growth_sched=growth_sched, m0=m0, mT=(_mT_model if _mT_model is not None else mT), margin_source=margin_source,
                         curve=curve, hist=hist, interest=interest, alpha=alpha, nwc_i=nwc_i, life=life, gT=gT, tgr=tgr, wacc=wacc, da_schedule=da_schedule,
                         roic_terminal=roic_terminal, reinvest=reinvest, exit_mult=exit_mult, peer_ev_ebitda=peer_ev_ebitda, inv=inv,
                         fcf_sched=fcf_sched, fcf_margin_base=fcf_margin_base, cfg=cfg, applied=applied,
                         margin_carry=margin_carry)
    if calibration_applied:
        dec["flags"].append(f"Calibration {calibration_applied['version_id']}: archetype {code} year 1-2 growth adjusted by {calibration_applied['archetype_growth_adj']:+.2%}.")
    # Owner, 2026-12-01: what each carried year ran on, and the estimate's EPS beside the model's (net income / shares).
    for _y in margin_carry["years"]:
        _r = rows[_y["year"] - 1]
        _y["model_ebit_margin"] = _r.get("ebit_margin")
    _eps_cmp = []
    for _k, _e in ((1, tg.get("eps1")), (2, tg.get("eps2"))):
        _t = len(lead) + _k
        if _e is not None and _t <= len(rows) and isinstance(rows[_t - 1].get("eps"), (int, float)):
            _m_eps = float(rows[_t - 1]["eps"])
            _eps_cmp.append({"year": _t, "fy": f"FY+{_k}", "estimate": float(_e), "model": _m_eps,
                             "gap": (_m_eps / float(_e) - 1.0) if _e else None,
                             "basis": "adjusted (non-GAAP) estimate vs GAAP model" if tg.get("eps_adjusted") else None})
    margin_carry["eps"] = _eps_cmp

    return {
        "margin_carry": margin_carry,
        "calibration_applied": calibration_applied,
        "scenario": scenario, "archetype": code, "archetype_name": arche, "archetype_reason": arche_reason, "horizon_years": T, "fade_years": F,
        "street_years": T_rev - T,
        "mid_cycle_reversion": _mcr,
        "trend_revenue_convergence": _trc,
        "capex_rule": capex_rule,
        "margin_source": margin_source, "margin_start": m0, "margin_target": mT, "curve": curve,
        "deconstruction": {k: v for k, v in dec.items() if k != "flags"}, "flags": dec["flags"],
        "history": {k: hist.get(k) for k in ("non_operating_ratio", "non_operating_ratio_used",
                                              "revenue", "ebit", "ebit_margin", "da", "da_pct_revenue", "capex", "net_income", "interest", "shares",
                                              "tax_rate", "tax_rate_source", "capex_alpha", "capex_alpha_n", "nwc_intensity", "nwc_n",
                                              "buyback_median", "roic_median", "years", "fy0", "ppe", "dep", "amort", "dep_rate_avg_ppe",
                                              "amort_rate_avg_intangibles", "intangibles_ex_goodwill", "da_split_source",
                                              "da_split_reason")},
        "da_schedule": da_schedule,
        "inputs": {"wacc": float(wacc), "tgr": float(tgr), "shares": float(shares), "net_debt": float(net_debt or 0.0), "spot": spot,
                   "peer_ev_ebitda": peer_ev_ebitda, "market_growth": market_growth, "profile_name": profile_name, "sector": sector,
                   "fcf_margin_base": fcf_margin_base, "engine_growth_path": engine_growth_path},
        "overrides_applied": applied or None,
        "steps": steps,
        "rows": rows, "growth_schedule": [round(g, 6) for g in growth_sched], "fcf_margin_schedule": [round(m, 6) for m in fcf_sched],
        "terminal": {"tgr": float(tgr), "wacc": float(wacc), "roic_terminal": roic_terminal, "reinvestment_rate": reinvest,
                     "implied_exit_ev_ebitda": exit_mult, "peer_ev_ebitda_median": peer_ev_ebitda, "terminal_clamp": _clamp,
                     "nopat_to_ufcf": _nopat_to_ufcf},
        "invariants": inv,
        "target": tg.get("target"),
    }


def _pc(v) -> str:
    return f"{float(v):.1%}" if _num(v) is not None else "n/a"


def _bn(v) -> str:
    return f"{float(v) / 1e9:,.2f}bn" if _num(v) is not None else "n/a"


def hand_to_dcf_detail(growth: list, fcf_margins: list, fcf_margin_base=None) -> str:
    """Step 9's text: the growth and FCF-margin schedules handed to the DCF. Owner, 2026-12-07 (600276.SS): re-rendered
    whenever a later overlay replaces a schedule (the LOE erosion), so the trace prints the path the DCF runs."""
    hand = "Growth " + ", ".join(_pc(g) for g in growth) + "; FCF margin " + ", ".join(_pc(m) for m in fcf_margins)
    hand += f". The engine's own year-1 FCF margin was {_pc(fcf_margin_base)}." if fcf_margin_base is not None else "."
    return hand


#: Marks a step 9 that prints the growth after the LOE overlay (written at run time, or re-rendered on read).
LOE_STEP9_MARK = "Growth is after the loss-of-exclusivity overlay"


def step9_after_loe(gf: Optional[dict], force: bool = False) -> bool:
    """Step 9 re-rendered from the forecast's OWN recorded schedules once the LOE overlay has replaced the growth
    path (gf["loe_index"] present): the schedule the DCF ran, never a recomputed one. Used by the agent at run time
    and on read for runs stored before 2026-12-07, whose step 9 still printed the un-eroded path (LLY cee36530:
    years 7-10 printed 7.1%..3.6% while the DCF ran 1.2%..3.3%). Idempotent; `force` re-renders a step 9 already marked (the agent, after
    a new overlay). Returns whether step 9 changed."""
    if not isinstance(gf, dict) or not gf.get("loe_index") or not gf.get("growth_schedule"):
        return False
    changed = False
    for st in gf.get("steps") or []:
        if not (isinstance(st, dict) and st.get("n") == 9) or (LOE_STEP9_MARK in str(st.get("detail") or "") and not force):
            continue
        old = str(st.get("detail") or "")
        tail = old[old.find(" The DCF "):] if " The DCF " in old else ""          # the D2 sentence stays
        st["detail"] = (hand_to_dcf_detail(gf["growth_schedule"], gf.get("fcf_margin_schedule") or [],
                                           (gf.get("inputs") or {}).get("fcf_margin_base"))
                        + f" {LOE_STEP9_MARK} (revenue index " + ", ".join(f"{float(x):.2f}" for x in gf["loe_index"])
                        + " of the un-eroded path)." + tail)
        changed = True
    for inv in gf.get("invariants") or []:
        if isinstance(inv, dict) and "before the LOE overlay" not in str(inv.get("detail")):
            inv["detail"] = f"{inv.get('detail')} (measured before the LOE overlay scaled the rows)"
    return changed


def trace_on_read(payload: dict) -> int:
    """Every forecast of a stored run (base and scenarios, every ticker) through `step9_after_loe`. Never raises."""
    n = 0
    try:
        data = payload.get("data") if isinstance(payload.get("data"), dict) else payload
        for dr in (data.get("dcf_range") or {}).values():
            if not isinstance(dr, dict):
                continue
            gfs = [dr.get("guidance_forecast")] + list((dr.get("guidance_forecast_scenarios") or {}).values())
            n += sum(bool(step9_after_loe(g)) for g in gfs if isinstance(g, dict))
    except Exception:                                      # noqa: BLE001 -- a trace never sinks a read
        pass
    return n


def _trace_steps(**k) -> list[dict]:
    """The thinking shown on the page and in the exports: one step per principle, with the numbers
    the build actually used (owner, 2026-10-03: the user sees the agent work the valuation out)."""
    tg, dec, rows, T, F = k["tg"], k["dec"], k["rows"], k["T"], k["F"]
    tgt = tg.get("target")
    rT = rows[T - 1]
    gs, fs, curve, inv = k["growth_sched"], k["fcf_sched"], k["curve"], k["inv"]
    read = f"{k['scenario']} case: FY+1 revenue growth {_pc(tg['g1'])}"
    if tg["g2"] is not None:
        read += f", FY+2 {_pc(tg['g2'])}"
    if tg["m1"] is not None:
        read += f"; margin FY+1 {_pc(tg['m1'])}"
    if tg["m2"] is not None:
        read += f", FY+2 {_pc(tg['m2'])}"
    if tg["eps1"] is not None:
        read += f"; EPS FY+1 {tg['eps1']:,.2f}"
    if tg["eps2"] is not None:
        read += f", FY+2 {tg['eps2']:,.2f}"
    if tgt:
        read += f"; medium-term target: {tgt['metric']} {tgt['value']:,.2f} in {tgt['target_year']}" + (f" ({tgt['source']})" if tgt.get("source") else "")
    else:
        read += "; no medium-term target"
    read += f". Confidence {k['block'].get('confidence') or 'n/a'}."
    back = f"Horizon {T} years; target-year revenue {_bn(dec.get('revenue_T'))}"
    if dec.get("ebit_T_implied") is not None:
        back += f", implied EBIT {_bn(dec.get('ebit_T_implied'))}"
    if dec.get("implied_tax_rate") is not None:
        back += f", implied tax-and-non-operating take {_pc(dec.get('implied_tax_rate'))} (history {_pc(k['tax'])})"
    if dec.get("guided_cagr") is not None and dec.get("market_cagr") is not None:
        back += f"; guided CAGR {_pc(dec.get('guided_cagr'))} vs market {_pc(dec.get('market_cagr'))}"
    back += (". " + " ".join(dec["flags"])) if dec.get("flags") else ". Endpoints are compatible."
    _ds = k.get("da_schedule") or {}
    _split = _ds.get("mode") == "filed split"
    three = (f"Tax {_pc(k['tax'])} ({k['hist'].get('tax_rate_source')}), interest {_bn(k['interest'])} a year, "
             + (f"capex = depreciation + {k['alpha']:.2f} x new revenue, " if _split else f"capex = D&A + {k['alpha']:.2f} x new revenue, ")
             + f"working capital absorbs {k['nwc_i']:.2f} of new revenue, "
             + ((f"D&A split as filed: depreciation = {_ds.get('dep_rate_on_average_net_ppe'):.1%} of average net PP&E, PP&E rolled "
                 f"forward by capex less depreciation; amortisation = {_ds.get('amort_rate_on_average_intangibles'):.1%} of the "
                 "opening intangibles (ex-goodwill), no additions assumed"
                 + ("; each guided EBITDA year's EBIT is that EBITDA less depreciation and amortisation" if _ds.get("ebitda_basis") else ""))
                if _split else f"D&A rolls forward over {k['life']:.0f} years"
                + (f" ({_ds.get('reason')})" if _ds.get("reason") else ""))
             + f". Year {T}: net income {_bn(rT['net_income'])}"
             + (f", EPS {rT['eps']:,.2f}" if _num(rT.get("eps")) is not None else "") + f", UFCF {_bn(rT['ufcf'])} ({_pc(rT['fcf_margin'])} of revenue).")
    term = (f"After year {T} growth fades linearly from {_pc(k['gT'])} to the terminal {_pc(k['tgr'])} over {F} years, margin held at {_pc(k['mT'])}. "
            f"Terminal ROIC {_pc(k['roic_terminal'])} (at least WACC {_pc(k['wacc'])} + {_pc(k['cfg']['terminal_roic_floor_over_wacc'])}), reinvestment g/ROIC {_pc(k['reinvest'])}")
    if k["exit_mult"] is not None and k["peer_ev_ebitda"]:
        term += f"; implied exit EV/EBITDA {k['exit_mult']:.1f}x vs peer median {k['peer_ev_ebitda']:.1f}x"
    term += "."
    hand = hand_to_dcf_detail(gs, fs, k["fcf_margin_base"])
    steps = [
        {"n": 1, "title": "Read the guidance", "detail": read},
        {"n": 2, "title": "Route the archetype", "detail": f"{k['arche']} (archetype {k['code']}): {k['arche_reason']}. The margin path takes this archetype's curve shape."},
        {"n": 3, "title": "Back-solve the target year", "detail": back},
        {"n": 4, "title": "Lay the revenue path",
         "detail": "Guided years: " + ", ".join(f"Y{i + 1} {_pc(gs[i])}" for i in range(T)) + f"; revenue {_bn(k['rev0'])} to {_bn(k['rev_all'][T])} by year {T}."},
        {"n": 5, "title": "Shape the margin path",
         "detail": f"EBIT margin {_pc(k['m0'])} to {_pc(k['mT'])} ({k['margin_source']}); the gap closes " + ", ".join(f"{w:.0%}" for w in curve) + f" of the way over years 1-{T}."
                   + ("".join(f" Year {y['year']} carries the {y['fy']} estimate: {y['basis']} {(_pc(y['estimate']) if y['basis'] == 'EBITDA margin' else format(y['estimate'], ',.2f'))} -> EBIT {_pc(y['ebit_margin'])}."
                              for y in ((k.get('margin_carry') or {}).get('years') or []))
                      + (f" Not carried: {(k.get('margin_carry') or {}).get('reason')}." if (k.get('margin_carry') or {}).get('reason') else ""))},
        {"n": 6, "title": "Build the three statements", "detail": three},
        {"n": 7, "title": "Fade and terminal", "detail": term},
        {"n": 8, "title": "Run the invariants",
         "detail": "; ".join(f"{i['name']}: " + ("PASS" if i["ok"] is True else "FAIL" if i["ok"] is False else "n/a") for i in inv) + "."},
        {"n": 9, "title": "Hand the schedules to the DCF", "detail": hand},
    ]
    if k["applied"]:
        steps.insert(0, {"n": 0, "title": "User overrides in force", "detail": ", ".join(f"{a} = {b}" for a, b in k["applied"].items()) + "."})
    return steps


def summary(fc: Optional[dict]) -> Optional[dict]:
    """The report block: everything but the per-year rows' internals that only the workbook needs."""
    if not fc:
        return None
    keep = ("year", "revenue", "growth", "ebit_margin", "ebit", "net_income", "eps", "ufcf", "fcf_margin", "capex", "capex_growth", "delta_nwc", "phase")
    return {**{k: v for k, v in fc.items() if k not in ("rows", "curve")},
            "rows": [{k: r.get(k) for k in keep} for r in fc["rows"]]}
