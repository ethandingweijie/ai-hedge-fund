"""Three-statement forecast FY+1E .. FY+5E from the valuation agent's estimates (owner, 2026-10-03).

A professional analyst's model carries an income statement, a balance sheet and a cash-flow
statement that tie: net income flows to equity, D&A and capex roll PP&E, working capital moves with
revenue, cash closes the balance sheet. The guidance-to-forecast engine already decides the
operating lines (revenue, EBIT margin, D&A, capex, working-capital absorption, tax, interest). This
module adds the assumptions a full model needs beyond those, takes each from the audited history
with its source named, and builds the three statements so they balance by construction:

    opening balance sheet (latest audited FY, from the run's raw financials)
      + the forecast's operating lines per year
      + the statement assumptions (gross margin, SBC, interest rates, payout, buybacks, debt policy)
      → IS → CF → BS, with a balance check and a minimum-cash revolver

`coverage()` is the check the owner asked for: which assumptions the agent has, which come from
history, which are defaults, and which are missing. Every value is overridable in the estimate
workbench (estimate_override_service) and the same builder re-runs on the user's numbers.
"""
from __future__ import annotations

import re
from statistics import median
from typing import Optional

YEARS = 5
# An as-filed A = L + E gap at or below this share of total assets is the filing's rounding, absorbed at the opening.
OPENING_ROUNDING_TOLERANCE = 1e-6


# Owner, 2026-12-07 ("remove all artificial caps that are not justifiable"): a statement assumption is the company's
# own filed figure. Only identities bound it -- a rate, a share of revenue or a number of days is never negative, and a
# gross margin never exceeds 100% (cost of goods >= 0). The former 0.5-15% interest, 0-6% interest-income, 0-25% SBC,
# 0-98% gross-margin, 0-365 days and 0-90% opex bounds had no stated basis and are gone. None of them reaches the
# valuation: the DCF reads EBIT, D&A, capex, the forecast's working-capital change and associates' income.
DEFAULTS = {
    "interest_rate_bounds": (0.0, None),
    "interest_income_rate_bounds": (0.0, None),
    # Owner, 2026-11-24 (BX): a forecast pays at most what it earns. BX's 150% (distributable earnings above GAAP
    # net income, the partners' share unmodelled) drew ~$14bn of revolver over five years to fund dividends.
    "payout_bounds": (0.0, 1.0),
    "sbc_pct_bounds": (0.0, None),
    "gross_margin_bounds": (None, 1.0),
    "days_bounds": (0.0, None),
    "revolver_rate_spread": 0.0,           # a draw costs the debt rate; the Excel Model tab reproduces this exactly
}

_OPENING_FIELDS = {
    "cash": "cash_and_equivalents", "sti": "short_term_investments", "receivables": "accounts_receivable", "inventory": "inventory",
    "current_assets": "current_assets", "ppe": "property_plant_equipment", "goodwill": "goodwill", "intangibles": "intangible_assets",
    "total_assets": "total_assets", "payables": "accounts_payable", "short_term_debt": "short_term_debt", "current_liabilities": "current_liabilities",
    "long_term_debt": "long_term_debt", "total_debt": "total_debt", "total_liabilities": "total_liabilities", "equity": "shareholders_equity",
    "minority_interest": "minority_interest", "retained_earnings": "retained_earnings", "shares": "shares_outstanding",
    "revenue": "revenue", "cost_of_revenue": "cost_of_revenue", "gross_profit": "gross_profit", "net_income": "net_income",
    "interest_expense": "interest_expense", "interest_income": "interest_income", "dividends": "dividends_and_distributions",
    "buybacks": "share_buyback", "sbc": "stock_based_compensation", "da": "depreciation_and_amortization", "capex": "capital_expenditure",
    "ebit": "operating_income", "income_tax": "income_tax_expense", "pretax": "pretax_income",
}


def _f(v) -> Optional[float]:
    if isinstance(v, bool) or v is None:
        return None
    try:
        x = float(v)
    except (TypeError, ValueError):
        return None
    return x if x == x else None


def _fy(label: str) -> Optional[int]:
    m = re.search(r"(19|20)\d{2}", str(label or ""))
    return int(m.group(0)) if m else None


def _bounded_median(vals, lo, hi, default):
    """The median of the filed values, held only to the identity bounds (None = unbounded on that side)."""
    vals = [v for v in vals if v is not None and v == v]
    if not vals:
        return default, "default"
    m = median(vals)
    if lo is not None:
        m = max(lo, m)
    if hi is not None:
        m = min(hi, m)
    return m, "history"


def opex_fixed_variable_enabled() -> bool:
    """OPEX_FIXED_VARIABLE=off restores operating expense at the latest year's share of revenue (clipped at 90%)."""
    import os
    return os.environ.get("OPEX_FIXED_VARIABLE", "on").strip().lower() not in ("0", "off", "false", "no")


def opex_cost_model(raw_financials: Optional[dict]) -> Optional[dict]:
    """Operating expense as a fixed cost plus a variable share of revenue, from the company's own filed years
    (owner, 2026-12-07; MU, MRNA).

    Operating expense as reported (gross profit - EBIT) is regressed on revenue across the filed years (up to five):
    the slope is the variable cost per revenue dollar. The line is anchored on the latest filed year, so the first
    forecast year starts from the filed cost base:

        opex_t = opex_0 + v x (revenue_t - revenue_0),   fixed F = opex_0 - v x revenue_0

    v is bounded by the identity it must respect, nothing else: 0 <= v (a cost that FALLS as revenue rises is not a
    variable cost -- MRNA spent more on R&D as revenue fell; the cost base is then fixed) and v <= opex_0 / revenue_0
    (F >= 0: the fixed cost cannot be negative; at the bound every cost is variable, the latest ratio as before).
    A latest share of revenue held flat put MU's peak-year 6.1% on the forecast: R&D doubled with the price cycle and
    then fell below FY2025's level; MRNA's 213% was clipped at 90% and cost of revenue exceeded revenue."""
    pts = []
    for _, r in raw_rows(raw_financials)[-5:]:
        gp_, e_, rv_ = _f(r.get("gross_profit")), _f(r.get("operating_income")), _f(r.get("revenue"))
        if gp_ is not None and e_ is not None and rv_ and rv_ > 0:
            pts.append((rv_, gp_ - e_))
    if not pts:
        return None
    rev0, opex0 = pts[-1]
    if opex0 <= 0 or rev0 <= 0:
        return None
    v_raw = None
    if len(pts) >= 3:
        mx = sum(x for x, _ in pts) / len(pts)
        my = sum(y for _, y in pts) / len(pts)
        sxx = sum((x - mx) ** 2 for x, _ in pts)
        if sxx > 0:
            v_raw = sum((x - mx) * (y - my) for x, y in pts) / sxx
    v = opex0 / rev0 if v_raw is None else min(max(v_raw, 0.0), opex0 / rev0)
    basis = ("latest year's share of revenue (fewer than three filed years: all variable)" if v_raw is None else
             f"regression of operating expense on revenue over {len(pts)} filed years (slope {v_raw:.3f}"
             + ("; bounded at 0: no variable relation in the history, the cost base is fixed" if v_raw < 0 else
                "; bounded at the latest ratio: no negative fixed cost" if v_raw > opex0 / rev0 else "") + ")")
    # The fit's own evidence (owner, 2026-12-07): the residual standard error of the cost line actually used over the
    # filed years, and what a 95% prediction interval needs (Student t on n - 2 degrees of freedom). build() checks the
    # gross margin the fit implies against the filed range with it, instead of a cut-off at a filed extreme.
    fixed = opex0 - v * rev0
    stats = None
    if len(pts) >= 3:
        n = len(pts)
        mx = sum(x for x, _ in pts) / n
        sxx = sum((x - mx) ** 2 for x, _ in pts)
        sse = sum((y - (fixed + v * x)) ** 2 for x, y in pts)
        stats = {"n": n, "mean_revenue": mx, "sxx": sxx, "resid_se": (sse / (n - 2)) ** 0.5,
                 "t95": _T95.get(n - 2, 1.96)}
    return {"value": v, "fixed": fixed, "variable": v, "opex0": opex0, "revenue0": rev0, "years": len(pts),
            "fit": stats, "slope_raw": v_raw, "source": basis,
            "needed_for": "operating expense = fixed + variable x revenue, anchored on the latest filed year"}


#: Stamp on statements built on the current basis; a run built before it (the gross-margin floor, 2026-12-07) is
#: rebuilt on read like any older run.
STATEMENT_BASIS = "2026-12-07c: no filed-extreme caps; opex fit inside its prediction interval"

#: Student t, two-sided 95%, by degrees of freedom (the opex fit has at most five filed years: 1-3 dof).
_T95 = {1: 12.706, 2: 4.303, 3: 3.182, 4: 2.776, 5: 2.571, 6: 2.447, 7: 2.365, 8: 2.306}


def opex_fit_outside_evidence(oc: Optional[dict], gm_min, gm_max, rows: list[dict]) -> Optional[str]:
    """Whether the fixed + variable cost fit implies, in some forecast year, a gross margin outside the company's filed
    range by more than the fit's own 95% prediction interval -- the fit extrapolating past its evidence (09988.HK,
    8031.T). Returns the reason, or None when the fit holds. No statistics (fewer than three filed years), no test."""
    fit = (oc or {}).get("fit") if isinstance(oc, dict) else None
    if not fit or not isinstance(gm_min, (int, float)) or not isinstance(gm_max, (int, float)):
        return None
    for i, r in enumerate(rows):
        rev, ebit = float(r.get("revenue") or 0.0), float(r.get("ebit") or 0.0)
        if rev <= 0:
            continue
        gp = min(rev, ebit + float(oc["fixed"]) + float(oc["variable"]) * rev)
        half = fit["t95"] * fit["resid_se"] * (1.0 + 1.0 / fit["n"] + ((rev - fit["mean_revenue"]) ** 2 / fit["sxx"] if fit["sxx"] > 0 else 0.0)) ** 0.5
        gap = max(float(gm_min) * rev - gp, gp - float(gm_max) * rev, 0.0)
        if gap > half:
            return (f"year {i + 1}: the fit implies a gross margin of {gp / rev:.1%} against a filed {float(gm_min):.1%}-"
                    f"{float(gm_max):.1%}, {gap / 1e6:,.0f}m outside the range against a 95% prediction interval of "
                    f"+/-{half / 1e6:,.0f}m")
    return None


def raw_rows(raw_financials: Optional[dict]) -> list[tuple[str, dict]]:
    """[(FY label, row)] oldest first, from the run's raw_financials (keyed FY2021, FY2022, ...)."""
    if not isinstance(raw_financials, dict):
        return []
    rows = [(k, v) for k, v in raw_financials.items() if isinstance(v, dict) and _fy(k) and _f(v.get("revenue"))]
    rows.sort(key=lambda kv: _fy(kv[0]))
    return rows


def opening_from_raw(raw_financials: Optional[dict]) -> Optional[dict]:
    """The latest audited year's balances and flows, normalised to the names the builder uses."""
    rows = raw_rows(raw_financials)
    if not rows:
        return None
    label, row = rows[-1]
    out = {"fy_label": label, "fiscal_year": _fy(label)}
    for k, src in _OPENING_FIELDS.items():
        out[k] = _f(row.get(src))
    # residual "other" lines make the opening sheet balance exactly as filed
    ca = out.get("current_assets")
    out["other_current_assets"] = (ca - sum(out.get(k) or 0.0 for k in ("cash", "sti", "receivables", "inventory"))) if ca is not None else 0.0
    gi = (out.get("goodwill") or 0.0) + (out.get("intangibles") or 0.0)
    out["goodwill_intangibles"] = gi
    ta = out.get("total_assets")
    out["other_noncurrent_assets"] = (ta - (ca or 0.0) - (out.get("ppe") or 0.0) - gi) if ta is not None else 0.0
    cl = out.get("current_liabilities")
    out["other_current_liabilities"] = (cl - (out.get("payables") or 0.0) - (out.get("short_term_debt") or 0.0)) if cl is not None else 0.0
    tl = out.get("total_liabilities")
    out["other_noncurrent_liabilities"] = (tl - (cl or 0.0) - (out.get("long_term_debt") or 0.0)) if tl is not None else 0.0
    out["balance_gap_as_filed"] = ((ta or 0.0) - (tl or 0.0) - (out.get("equity") or 0.0) - (out.get("minority_interest") or 0.0)) if ta is not None else None
    # 2026-11-12 (00177.HK): a filing that misses A = L + E by its own rounding (HKD 1,000 on 96bn) carried the gap
    # into every forecast year and failed assertion #1, withholding the statements. An immaterial gap is a rounding
    # residual like the other "other" lines; a material one stays and fails the suite, as it should.
    gap = out["balance_gap_as_filed"]
    if gap and ta and abs(gap) <= OPENING_ROUNDING_TOLERANCE * abs(ta):
        out["other_noncurrent_liabilities"] += gap
        out["balance_gap_absorbed"] = gap
    return out


def assumptions_from_history(raw_financials: Optional[dict], hist: Optional[dict] = None, spot: Optional[float] = None) -> dict:
    """The statement assumptions beyond the forecast's operating lines, each with its source."""
    rows = [r for _, r in raw_rows(raw_financials)][-4:]
    cfg = DEFAULTS
    a: dict = {}

    def put(name, value, source, needed_for):
        a[name] = {"value": value, "source": source, "needed_for": needed_for}

    gm, src = _bounded_median([(_f(r.get("gross_profit")) or 0.0) / _f(r["revenue"]) for r in rows if _f(r.get("gross_profit")) is not None], *cfg["gross_margin_bounds"], None)
    put("gross_margin", gm, src if gm is not None else "missing (no gross profit in the filings)", "gross profit and the COGS line")
    _gms = [(_f(r.get("gross_profit")) or 0.0) / _f(r["revenue"]) for r in rows if _f(r.get("gross_profit")) is not None]
    if _gms:
        a["gross_margin"]["max"] = max(_gms)          # the ceiling the EBIT path is checked against (2026-12-07)
    # Owner, 2026-11-25 (CFA audit, workbook invariant): the forecast's EBIT is the driver, so gross profit follows it --
    # operating expense ex-D&A holds its historical share of revenue and gross profit = EBIT + D&A + opex. A fixed
    # historical gross margin under a cyclical EBIT path put MU's forecast EBIT (78%) above its gross profit (31%).
    def _opex_ratio(r):
        gp_, e_, da_, rv_ = _f(r.get("gross_profit")), _f(r.get("operating_income")), _f(r.get("depreciation_and_amortization")), _f(r.get("revenue"))
        if gp_ is None or e_ is None or not rv_:
            return None
        return (gp_ - e_ - abs(da_ or 0.0)) / rv_
    # Owner, 2026-12-07 (model review): operating expense is gross profit - EBIT, as reported. Most D&A sits inside
    # cost of goods, so taking ALL of it out of opex as well understated the line (MSFT 13.6% of revenue against 21.1%
    # reported) or drove it negative (MU: the ratio failed, the fixed gross margin put forecast EBIT at 72.9% on a
    # 31.1% gross margin). D&A is a memo line: the filings do not say how much of it sits in each cost line.
    def _opex_rep(r):
        gp_, e_, rv_ = _f(r.get("gross_profit")), _f(r.get("operating_income")), _f(r.get("revenue"))
        if gp_ is None or e_ is None or not rv_:
            return None
        return (gp_ - e_) / rv_
    oxr, src = _bounded_median([_opex_rep(r) for r in rows], 0.0, None, None)
    # The latest year, like R&D (owner, 2026-12-07): a four-year median started NVDA's SG&A at 3.5x its last filed level.
    _ox_last = _opex_rep(rows[-1]) if rows else None
    if _ox_last is not None and _ox_last > 0.0:
        src = f"latest year ({len(rows)}-year median {oxr:.1%})" if oxr is not None else "latest year"
        oxr = _ox_last
    put("opex_ratio", oxr if (oxr is not None and oxr > 0) else None,
        src if (oxr is not None and oxr > 0) else "missing (gross profit or operating income not in the filings)",
        "operating expenses as reported (gross profit - EBIT); gross profit = EBIT + opex")
    if _gms:
        a["gross_margin"]["min"] = min(_gms)          # the floor the cost structure is held to (2026-12-07)
    _oc = opex_cost_model(raw_financials)
    if _oc:
        a["opex_cost"] = _oc
    # R&D (owner, 2026-12-07): its share of operating expense, the latest year's fading over the forecast to the
    # five-year share (R&D / opex summed over the years). A share of REVENUE faded to history squeezed SG&A to nil on a
    # fast grower whose R&D share of revenue falls as it scales (NVDA 8.6% now, 11.4% over five years); a trailing
    # median lags the same way. R&D sits inside opex, so the EBIT path is unchanged: SG&A and other is the rest.
    rows5 = [r for _, r in raw_rows(raw_financials)][-5:]
    rd5 = [(abs(_f(r.get("research_and_development"))), _f(r["revenue"]), _opex_rep(r)) for r in rows5
           if _f(r.get("research_and_development")) is not None and _f(r.get("revenue"))]
    if rd5 and sum(x for x, _, _ in rd5) > 0:
        last = rd5[-1][0] / rd5[-1][1]
        _sh = [(x, o * y) for x, y, o in rd5 if o is not None and o * y >= x > 0]      # years opex holds its R&D
        put("rnd_pct", last, "latest year's share of revenue (the forecast runs on R&D's share of operating expense)",
            "research & development; SG&A and other = opex - R&D")
        if _sh:
            s0 = (_sh[-1][0] / _sh[-1][1]) if rd5[-1][2] and rd5[-1][2] * rd5[-1][1] >= rd5[-1][0] > 0 else None
            sT = sum(x for x, _ in _sh) / sum(o for _, o in _sh)
            a["rnd_pct"]["share_of_opex"] = s0 if s0 is not None else sT
            a["rnd_pct"]["share_of_opex_target"] = sT
        sga_h = [x for x in ((_opex_rep(r) - abs(_f(r.get("research_and_development")) or 0.0) / _f(r["revenue"]))
                             for r in rows5 if _opex_rep(r) is not None) if x >= 0.0]   # gains inside EBIT: not a band year
        if sga_h:
            a["rnd_pct"]["sga_band"] = [min(sga_h), max(sga_h)]
    else:
        put("rnd_pct", None, "none filed (no R&D line): operating expense is one line", "research & development")
    sbc, src = _bounded_median([abs(_f(r.get("stock_based_compensation")) or 0.0) / _f(r["revenue"]) for r in rows if _f(r.get("stock_based_compensation")) is not None], *cfg["sbc_pct_bounds"], 0.0)
    put("sbc_pct", sbc, src, "SBC add-back in operating cash flow and the equity roll")
    def _debt(r):
        td = _f(r.get("total_debt"))
        if td is None and (_f(r.get("short_term_debt")) is not None or _f(r.get("long_term_debt")) is not None):
            td = (_f(r.get("short_term_debt")) or 0.0) + (_f(r.get("long_term_debt")) or 0.0)
        return td
    ir, src = _bounded_median([abs(_f(r.get("interest_expense")) or 0.0) / _debt(r) for r in rows if _debt(r) and _debt(r) > 0 and _f(r.get("interest_expense")) is not None],
                              *cfg["interest_rate_bounds"], 0.05)
    put("interest_rate", ir, src, "interest expense on opening debt")
    iir, src = _bounded_median([(_f(r.get("interest_income")) or 0.0) / ((_f(r.get("cash_and_equivalents")) or 0.0) + (_f(r.get("short_term_investments")) or 0.0))
                                for r in rows if ((_f(r.get("cash_and_equivalents")) or 0.0) + (_f(r.get("short_term_investments")) or 0.0)) > 0 and _f(r.get("interest_income")) is not None],
                               *cfg["interest_income_rate_bounds"], 0.0)
    put("interest_income_rate", iir, src, "interest income on opening cash and investments")
    po_hist = [abs(_f(r.get("dividends_and_distributions")) or 0.0) / _f(r["net_income"]) for r in rows if _f(r.get("net_income")) and _f(r["net_income"]) > 0 and _f(r.get("dividends_and_distributions")) is not None]
    po, src = _bounded_median(po_hist, *cfg["payout_bounds"], 0.0)
    if po_hist and median(po_hist) > cfg["payout_bounds"][1]:
        src = f"history {median(po_hist):.0%} of net income, capped at {cfg['payout_bounds'][1]:.0%}"
    put("payout_ratio", po, src, "dividends in financing cash flow and the equity roll")
    bb_vals = [abs(_f(r.get("share_buyback")) or 0.0) for r in rows if _f(r.get("share_buyback")) is not None]
    bb = median(bb_vals) if bb_vals else ((hist or {}).get("buyback_median") or 0.0)
    put("buyback_annual", bb, "history" if bb_vals else ("engine history" if (hist or {}).get("buyback_median") else "default"), "share repurchases and the share count")
    last = rows[-1] if rows else {}
    rev0, cogs0 = _f(last.get("revenue")), abs(_f(last.get("cost_of_revenue")) or 0.0) if last else None
    for name, key, base, label in (("receivable_days", "accounts_receivable", rev0, "receivables"), ("inventory_days", "inventory", cogs0, "inventory"),
                                   ("payable_days", "accounts_payable", cogs0, "payables")):
        v = _f(last.get(key)) if last else None
        days = (v / base * 365.0) if (v is not None and base) else None
        put(name, (max(0.0, days) if days is not None else None), "history (latest year)" if days is not None else "missing (line not filed); the engine's working-capital intensity carries the change", f"{label} on the balance sheet")
    put("debt_policy", "hold", "assumption", "gross debt held flat; a revolver draw only when cash would fall below the minimum")
    put("min_cash", _f(last.get("cash_and_equivalents")) if last else None, "history (latest year)" if last else "missing", "the revolver trigger")
    put("minority_share_of_ni", 0.0, "default (the filings give no minority P&L line)", "net income to common")
    put("acquisitions", 0.0, "assumption", "investing cash flow: no M&A modelled")
    put("buyback_price", spot, "spot price (held)" if spot else "missing (no spot): shares held flat", "shares retired by the buyback")
    return a


def coverage(fc: Optional[dict], opening: Optional[dict], a: dict) -> list[dict]:
    """The check: what a three-statement model needs, and where each piece comes from."""
    rows = []
    has_fc = bool(fc and fc.get("rows"))
    for name, needed in (("revenue path", "forecast (guided years, bridge, fade)"), ("EBIT margin path", "forecast (archetype curve to the guided margin)"),
                         ("D&A", "forecast (rolled forward over the useful life)"), ("capex", "forecast (D&A + alpha × new revenue)"),
                         ("working-capital change", "forecast (history intensity × new revenue)"), ("tax rate", "forecast (history median)"),
                         ("interest expense (base year)", "forecast (history)")):
        rows.append({"assumption": name, "status": "from the agent's forecast" if has_fc else "MISSING: no guidance-derived forecast on this run", "source": needed if has_fc else "enter estimates in the workbench"})
    for name, rec in a.items():
        v = rec.get("value")
        status = ("missing" if v is None else ("default" if str(rec.get("source", "")).startswith("default") else "from history/assumption"))
        rows.append({"assumption": name, "status": status, "source": rec.get("source"), "value": v, "needed_for": rec.get("needed_for")})
    rows.append({"assumption": "opening balance sheet", "status": "from the latest audited year" if opening else "MISSING: no raw financials on this run",
                 "source": (opening or {}).get("fy_label")})
    return rows


def build(fc: dict, opening: dict, a: dict, *, years: int = YEARS, fy1: Optional[int] = None, interest_base: Optional[float] = None,
          fx: float = 1.0) -> Optional[dict]:
    """IS, CF and BS for FY+1 .. FY+years from the forecast rows, the opening sheet and the assumptions.

    `fx` is the statement-to-valuation rate the forecast rows were converted at (owner, 2026-10-04,
    plan 1B.1). The opening sheet is the filing, in statement currency; the forecast rows are in the
    valuation currency, so they -- and the spot price the buyback uses -- are divided back by it. Without
    this BIRK's FY26E revenue was the USD figure in a EUR sheet: +24.6% "growth" against 10.7% guided."""
    fx = float(fx) if isinstance(fx, (int, float)) and fx > 0 else 1.0
    rows = [{**r, **{k: (float(r[k]) / fx if isinstance(r.get(k), (int, float)) else r.get(k))
                     # CFA round 2, D2 (2026-12-05): associates' income and amortisation are flow lines too -- left in
                     # the valuation currency they overstated a HK name's FCFF by the CNY/HKD rate (00700 +118bp).
                     for k in ("revenue", "ebit", "da", "capex", "delta_nwc", "net_income", "ufcf", "nopat",
                               "non_operating_income", "amortisation")}}
            for r in ((fc or {}).get("rows") or [])]
    if not rows or not opening:
        return None
    v = lambda k, d=0.0: (a.get(k, {}).get("value") if isinstance(a.get(k), dict) else a.get(k))  # noqa: E731
    val = lambda k, d=0.0: (v(k) if v(k) is not None else d)                                           # noqa: E731
    fy0 = opening.get("fiscal_year") or ((fy1 - 1) if fy1 else None)
    labels = [f"FY{(fy0 or 0) + i + 1}E" if fy0 else f"FY+{i + 1}E" for i in range(years)]
    gm, sbc_pct, ir, iir, po = v("gross_margin"), val("sbc_pct"), val("interest_rate", 0.05), val("interest_income_rate"), val("payout_ratio")
    bb_target, price = val("buyback_annual"), v("buyback_price")
    if price is not None:
        price = float(price) / fx                                 # the spot is quoted in the valuation currency
    ar_d, inv_d, ap_d = v("receivable_days"), v("inventory_days"), v("payable_days")
    min_cash = val("min_cash", opening.get("cash") or 0.0)
    o = {k: (opening.get(k) or 0.0) for k in ("cash", "sti", "receivables", "inventory", "other_current_assets", "ppe", "goodwill_intangibles", "other_noncurrent_assets",
                                               "payables", "short_term_debt", "other_current_liabilities", "long_term_debt", "other_noncurrent_liabilities", "equity", "minority_interest")}
    o["retained_earnings"] = float(opening.get("retained_earnings") or 0.0) if opening.get("retained_earnings") is not None else o["equity"]
    o["other_equity"] = o["equity"] - o["retained_earnings"]                 # APIC, treasury, reserves: takes buybacks and SBC
    recon: list[dict] = []
    shares = float(opening.get("shares") or (fc.get("inputs") or {}).get("shares") or 0.0)
    rev_prev = opening.get("revenue") or (rows[0]["revenue"] / (1.0 + rows[0]["growth"]) if rows[0].get("growth") not in (None, -1.0) else rows[0]["revenue"])
    IS, CF, BS, SCH, checks, notes = {}, {}, {}, {}, [], []
    L = lambda d, k, x: d.setdefault(k, []).append(x)                                                   # noqa: E731
    revolver = 0.0
    issued_total = 0.0
    rd_capped: list[str] = []
    sga_out: list[tuple] = []
    gm_ceiling: list[tuple] = []          # implied gross margin above the highest filed: disclosed, never capped
    gm_floor: list[tuple] = []
    _gm_max = (a.get("gross_margin") or {}).get("max") if isinstance(a.get("gross_margin"), dict) else None
    _gm_min = (a.get("gross_margin") or {}).get("min") if isinstance(a.get("gross_margin"), dict) else None
    _oc = a.get("opex_cost") if isinstance(a.get("opex_cost"), dict) else None
    if (_oc is None or not opex_fixed_variable_enabled() or (a.get("gross_margin") or {}).get("source") == "user override"
            or not all(isinstance(_oc.get(k), (int, float)) for k in ("fixed", "variable"))
            or (a.get("opex_ex_da_ratio") is not None and a.get("opex_ratio") is None)):   # a stored ex-D&A run builds as it was
        _oc = None
    # A fit bounded to all-variable at the latest filed ratio IS the filed ratio: nothing to fall back to, and a gross
    # margin outside the filed range then comes from the EBIT path (disclosed below), not from operating expense.
    _oc_same = (_oc is not None and v("opex_ratio") is not None and abs(float(_oc["fixed"])) <= 1e-9 * abs(float(_oc.get("opex0") or 1.0))
                and abs(float(_oc["variable"]) - float(v("opex_ratio"))) <= 1e-9)
    _oc_rejected = opex_fit_outside_evidence(_oc, _gm_min, _gm_max, rows[:years]) if (_oc is not None and not _oc_same) else None
    if _oc_rejected and v("opex_ratio") is not None:
        _oc = None                      # the filed operating-expense ratio carries the run (note below)
    for i in range(min(years, len(rows))):
        r = rows[i]
        rev, ebit, da, capex, dnwc = float(r["revenue"]), float(r["ebit"]), float(r.get("da") or 0.0), float(r.get("capex") or 0.0), float(r.get("delta_nwc") or 0.0)
        # Plan E1 (owner, 2026-10-07): acquired-intangible amortisation runs off goodwill & intangibles, not PP&E.
        # HK/SG workbook audit (2026-11-25): never amortise below a zero balance -- China Mobile's 33.0bn a year ran an
        # 88.7bn goodwill-and-intangibles line negative by FY+4; what is left of D&A runs off PP&E.
        amort = max(0.0, min(float(r.get("amortisation") or 0.0), da, max(float(o["goodwill_intangibles"]), 0.0)))
        dep = da - amort
        # a user's gross-margin override wins; otherwise gross profit follows the forecast's EBIT
        _user_gm = (a.get("gross_margin") or {}).get("source") == "user override"
        _oxr = v("opex_ratio") if not _user_gm else None
        _oxr_legacy = v("opex_ex_da_ratio") if (not _user_gm and _oxr is None) else None   # a run stored before 2026-12-07
        if _oc is not None:
            # Owner, 2026-12-07 (MU, MRNA): operating expense is a fixed cost plus a variable share of revenue, from the
            # company's own filed years (`opex_cost_model`); gross profit = EBIT + opex, the identity (cost of goods is
            # never negative). No floor or ceiling at a filed extreme (owner, 2026-12-07): a fit that leaves the filed
            # range by more than its own prediction interval is not used at all (above); inside it the margin stands.
            opex = float(_oc["fixed"]) + float(_oc["variable"]) * rev
            gp = min(rev, ebit + opex)
            opex = gp - ebit
            cogs = rev - gp
        elif _oxr is not None:
            # gross profit follows the forecast's EBIT (owner, 2026-11-25); opex as reported (2026-12-07); capped at revenue
            gp = min(rev, ebit + rev * float(_oxr))
            opex = gp - ebit
            cogs = rev - gp
        elif _oxr_legacy is not None:
            gp = min(rev, ebit + da + rev * float(_oxr_legacy))
            opex = gp - ebit
            cogs = rev - gp
        else:
            cogs = rev * (1.0 - gm) if gm is not None else None
            gp = rev - cogs if cogs is not None else None
            opex = (gp - ebit) if gp is not None else None
        # Owner, 2026-12-07: with gross profit = EBIT + opex, "EBIT <= gross profit" holds by construction. A gross
        # margin above the highest filed is disclosed, never capped (owner, 2026-12-07: a company whose margin is still
        # rising exceeds its history -- 00700.HK, CHA, LLY; no cut-off at a filed extreme).
        if ((_oxr is not None or _oc is not None) and isinstance(_gm_max, (int, float)) and gp is not None and rev
                and gp / rev > float(_gm_max) + 1e-9):
            gm_ceiling.append((labels[i], gp / rev))
        if ((_oxr is not None or _oc is not None) and isinstance(_gm_min, (int, float)) and gp is not None and rev
                and gp / rev < float(_gm_min) - 1e-9):
            gm_floor.append((labels[i], gp / rev))
        # R&D: latest share fading linearly to the five-year share by the last forecast year; SG&A is the residual
        rnd = sga = None
        _rd = a.get("rnd_pct") if isinstance(a.get("rnd_pct"), dict) else {}
        if isinstance(_rd.get("value"), (int, float)):
            _s0, _sT = _rd.get("share_of_opex"), _rd.get("share_of_opex_target")
            if opex is not None and isinstance(_s0, (int, float)) and isinstance(_sT, (int, float)):
                _s = float(_s0) + (float(_sT) - float(_s0)) * (i + 1) / float(years)
                rnd = max(opex, 0.0) * min(max(_s, 0.0), 1.0)
            else:                                           # no opex share (no COGS line): the latest share of revenue
                _cap = max(opex if opex is not None else rev - ebit, 0.0)
                rnd = min(rev * float(_rd["value"]), _cap)
                if rev * float(_rd["value"]) > _cap + 0.5:
                    rd_capped.append(labels[i])
            sga = (opex - rnd) if opex is not None else None
            _band = _rd.get("sga_band")
            if sga is not None and isinstance(_band, list) and len(_band) == 2 and rev:
                _sr = sga / rev
                if _sr < float(_band[0]) - 0.05 or _sr > float(_band[1]) + 0.05:
                    sga_out.append((labels[i], _sr))
        sbc = rev * sbc_pct
        debt_open = o["short_term_debt"] + o["long_term_debt"]
        int_exp = debt_open * ir + revolver * (ir + DEFAULTS["revolver_rate_spread"])
        int_inc = (o["cash"] + o["sti"]) * iir
        pretax = ebit - int_exp + int_inc
        tax_rate = float((fc.get("history") or {}).get("tax_rate") or 0.21)
        tax = max(pretax, 0.0) * tax_rate
        # recurring income below EBIT carried by the forecast (associates' share, reported after tax): owner 2026-11-25
        noi = float(r.get("non_operating_income") or 0.0)
        ni_total = pretax - tax + noi
        mi_share = ni_total * val("minority_share_of_ni")
        ni = ni_total - mi_share
        # cash flow
        cfo = ni + da + sbc - dnwc + mi_share
        cfi = -capex - val("acquisitions")
        div = max(ni, 0.0) * po
        cash_pre = o["cash"] + cfo + cfi - div
        bb = max(0.0, min(bb_target, cash_pre - min_cash)) if bb_target else 0.0
        cash_post = cash_pre - bb
        shortfall = max(0.0, min_cash - cash_post)
        # Owner, 2026-10-06 (plan E34; NTLA / Zai reviews): a LOSS-MAKING year funds its shortfall with new
        # equity at the spot price -- a biotech burning cash sells shares, it does not draw a 0.5% revolver
        # until equity turns negative. A profitable year keeps the revolver.
        if ni < 0:
            issue, draw = shortfall, 0.0
        else:
            issue, draw = 0.0, shortfall                           # revolver keeps cash at the minimum
        revolver += draw
        issued_total += issue
        cff = -div - bb + draw + issue
        cash = o["cash"] + cfo + cfi + cff
        # balance sheet
        ar = (rev * ar_d / 365.0) if ar_d is not None else o["receivables"]
        inv = ((cogs if cogs is not None else rev) * inv_d / 365.0) if inv_d is not None else o["inventory"]
        ap = ((cogs if cogs is not None else rev) * ap_d / 365.0) if ap_d is not None else o["payables"]
        named_dnwc = (ar - o["receivables"]) + (inv - o["inventory"]) - (ap - o["payables"])
        oca = o["other_current_assets"] + (dnwc - named_dnwc)   # the forecast's working-capital change beyond the named lines
        ppe = o["ppe"] + capex - dep
        gi, onca = o["goodwill_intangibles"] - amort, o["other_noncurrent_assets"]
        std, ltd, ocl, oncl, mi = o["short_term_debt"] + draw, o["long_term_debt"], o["other_current_liabilities"], o["other_noncurrent_liabilities"], o["minority_interest"] + mi_share
        re_ = o["retained_earnings"] + ni - div                   # assertion 3: RE_end = RE_prior + NI - common dividends
        oeq = o["other_equity"] - bb + sbc + issue
        eq = re_ + oeq
        ta = cash + o["sti"] + ar + inv + oca + ppe + gi + onca
        tl = ap + std + ocl + ltd + oncl
        tle = tl + eq + mi
        if bb and price:
            shares = max(shares - bb / price, 1.0)
        if issue and price:
            shares = shares + issue / price
        for k, x in (("revenue", rev), ("growth", rev / rev_prev - 1.0 if rev_prev else None), ("cogs", -cogs if cogs is not None else None), ("gross_profit", gp),
                     ("gross_margin", (gp / rev) if gp is not None and rev else None),
                     ("opex", -opex if opex is not None else None), ("rnd", -rnd if rnd is not None else None),
                     ("sga_other", -sga if sga is not None else None), ("ebitda", ebit + da), ("da", -da), ("ebit", ebit),
                     ("ebit_margin", ebit / rev if rev else None), ("interest_expense", -int_exp), ("interest_income", int_inc), ("pretax", pretax), ("tax", -tax), ("associates_income", noi),
                     ("tax_rate", tax_rate), ("minority", -mi_share), ("net_income", ni), ("net_margin", ni / rev if rev else None), ("shares", shares), ("eps", ni / shares if shares else None),
                     ("dividends_per_share", div / shares if shares else None), ("sbc_memo", sbc)):
            L(IS, k, x)
        for k, x in (("net_income", ni), ("da", da), ("sbc", sbc), ("change_nwc", -dnwc), ("minority", mi_share), ("cfo", cfo), ("capex", -capex), ("acquisitions", -val("acquisitions")), ("cfi", cfi),
                     ("dividends", -div), ("buybacks", -bb), ("debt_change", draw), ("equity_issued", issue), ("cff", cff), ("net_change_cash", cfo + cfi + cff), ("opening_cash", o["cash"]), ("closing_cash", cash),
                     ("fcf", cfo - capex), ("fcf_after_sbc", cfo - capex - sbc)):
            L(CF, k, x)
        for k, x in (("cash", cash), ("sti", o["sti"]), ("receivables", ar), ("inventory", inv), ("other_current_assets", oca), ("current_assets", cash + o["sti"] + ar + inv + oca),
                     ("ppe", ppe), ("goodwill_intangibles", gi), ("other_noncurrent_assets", onca), ("total_assets", ta),
                     ("payables", ap), ("short_term_debt", std), ("other_current_liabilities", ocl), ("current_liabilities", ap + std + ocl), ("long_term_debt", ltd),
                     ("other_noncurrent_liabilities", oncl), ("total_liabilities", tl), ("retained_earnings", re_), ("other_equity", oeq), ("equity", eq), ("minority_interest", mi), ("total_liabilities_equity", tle),
                     ("net_debt", std + ltd - cash - o["sti"]), ("balance_check", ta - tle)):
            L(BS, k, x)
        for k, x in (("wc_receivables", ar), ("wc_inventory", inv), ("wc_payables", ap), ("wc_other", oca), ("wc_net", ar + inv + oca - ap),
                     ("wc_change", dnwc), ("wc_named_change", named_dnwc),
                     ("ppe_open", o["ppe"]), ("ppe_capex", capex), ("ppe_da", -dep), ("ppe_close", ppe), ("gi_amort", -amort),
                     ("debt_open", debt_open), ("debt_draw", draw), ("debt_close", debt_open + draw), ("debt_interest", int_exp), ("debt_rate", ir),
                     ("cash_open", o["cash"]), ("cash_interest_income", int_inc)):
            L(SCH, k, x)
        # ── the reconciliation suite (owner's execution mandate) ──
        d_ca_ex_cash = (o["sti"] + ar + inv + oca) - (o["sti"] + o["receivables"] + o["inventory"] + o["other_current_assets"])
        d_cl_ex_std = (ap + ocl) - (o["payables"] + o["other_current_liabilities"])
        for aid, name, lhs, rhs in (
                (1, "Total assets = total liabilities + equity", ta, tle),
                (2, "Cash ending = cash beginning + net change in cash (CFS)", cash, o["cash"] + (cfo + cfi + cff)),
                (3, "Retained earnings ending = prior + net income - common dividends", re_, o["retained_earnings"] + ni - div),
                (4, "Net PP&E = prior + capex (CFS) - depreciation (IS)", ppe, o["ppe"] + capex - dep),
                (5, "NWC change (CFS) = -(delta current assets ex cash - delta current liabilities ex short debt)", -dnwc, -(d_ca_ex_cash - d_cl_ex_std))):
            recon.append({"id": aid, "name": name, "year": labels[i], "lhs": lhs, "rhs": rhs, "diff": lhs - rhs, "ok": abs(lhs - rhs) < 0.01})
        checks.append({"year": labels[i], "balance_gap": ta - tle, "cash_at_minimum": draw > 0, "revolver_draw": draw,
                       "net_debt_to_ebitda": ((std + ltd - cash - o["sti"]) / (ebit + da)) if (ebit + da) else None,
                       "interest_cover": (ebit / int_exp) if int_exp else None})
        o.update({"cash": cash, "receivables": ar, "inventory": inv, "other_current_assets": oca, "ppe": ppe, "goodwill_intangibles": gi,
                  "payables": ap, "short_term_debt": std,
                  "equity": eq, "retained_earnings": re_, "other_equity": oeq, "minority_interest": mi})
        rev_prev = rev
    if gm is None and v("opex_ratio") is None:
        notes.append("No gross profit in the filings: the income statement runs from revenue to EBIT without a COGS line.")
    notes.append("Operating expenses are gross profit less EBIT, as reported; D&A is a memo line, since the filings do not "
                 "say how much of it sits in cost of goods and how much in operating expenses.")
    if _oc is not None:
        notes.append(f"Operating expense is a fixed cost of {float(_oc['fixed']) / 1e6:,.0f}m plus {float(_oc['variable']):.1%} "
                     f"of revenue ({_oc.get('source')}), anchored on the latest filed year's "
                     f"{float(_oc['opex0']) / 1e6:,.0f}m; gross profit = EBIT + operating expense.")
    # where a margin outside the filed range comes from: the valuation's EBIT margin against the latest filed one
    _ebit_path_note = ""
    _orev, _oebit = (opening or {}).get("revenue"), (opening or {}).get("ebit")
    _em = [float(r["ebit"]) / float(r["revenue"]) for r in rows[:years] if float(r.get("revenue") or 0.0)]
    if (gm_floor or gm_ceiling) and isinstance(_orev, (int, float)) and _orev and isinstance(_oebit, (int, float)) and _em:
        _ebit_path_note = (f" The valuation's EBIT margin is {min(_em):.1%}-{max(_em):.1%} against {_oebit / _orev:.1%} filed in "
                           f"{(opening or {}).get('fy_label') or 'the latest year'}; gross profit is that EBIT plus operating "
                           "expense, so the gap follows the EBIT path.")
    if _oc_rejected and _oc is None and v("opex_ratio") is not None:
        notes.append("The fixed + variable operating-expense fit is not used: " + _oc_rejected + ". Operating expense "
                     f"is the filed share of revenue ({float(v('opex_ratio')):.1%}) instead.")
    if gm_floor:
        notes.append(f"The modelled gross margin is below the lowest the company has filed ({float(_gm_min):.1%}) in "
                     + ", ".join(f"{y} ({x:.1%})" for y, x in gm_floor) + ": shown as modelled, not floored." + _ebit_path_note)
    _rd = a.get("rnd_pct") if isinstance(a.get("rnd_pct"), dict) else {}
    if isinstance(_rd.get("value"), (int, float)):
        if isinstance(_rd.get("share_of_opex"), (int, float)):
            notes.append(f"R&D is {float(_rd['share_of_opex']):.0%} of operating expense in the latest year, moving to the "
                         f"five-year {float(_rd['share_of_opex_target']):.0%} by the last forecast year "
                         f"({_rd['value']:.1%} of revenue in the latest year); SG&A and other is the rest. Operating "
                         "expense is split, not moved: the split does not change EBIT.")
        else:
            notes.append(f"R&D holds the latest year's {_rd['value']:.1%} of revenue; the filings carry no gross profit "
                         "to split operating expense from cost of goods.")
    if gm_ceiling:
        notes.append(f"The modelled gross margin is above the highest the company has filed ({float(_gm_max):.1%}) in "
                     + ", ".join(f"{y} ({x:.1%})" for y, x in gm_ceiling)
                     + ": shown as modelled (EBIT plus operating expense), not capped." + _ebit_path_note)
    if rd_capped:
        notes.append("R&D at its share of revenue would exceed all operating expense in " + ", ".join(rd_capped)
                     + "; it is held at operating expense there and SG&A and other is nil.")
    if sga_out:
        _b = _rd.get("sga_band") or [0.0, 0.0]
        notes.append("SG&A and other, the residual of the EBIT path, falls outside its own history ("
                     f"{float(_b[0]):.1%}-{float(_b[1]):.1%} of revenue) in "
                     + ", ".join(f"{y} ({x:.1%})" for y, x in sga_out)
                     + ": the EBIT margin path asks more of overheads than the company has shown.")
    if issued_total > 0:
        notes.append(f"Loss-making years are funded by new equity at the spot price ({issued_total / 1e6:,.0f}m in all"
                     + ("; the share count rises with it" if price else "; no spot price, so the share count is held") + ").")
    if any(c["revolver_draw"] > 0 for c in checks):
        notes.append("Cash would fall below the opening level in " + ", ".join(c["year"] for c in checks if c["revolver_draw"] > 0) + "; a revolver draw keeps it there (shown in short-term debt).")
    if price is None and bb_target:
        notes.append("No spot price for the buyback: cash is spent, the share count is held.")
    if opening.get("balance_gap_absorbed"):
        notes.append(f"The filing's own balance sheet misses A = L + E by {opening['balance_gap_absorbed']:,.0f} (rounding); "
                     "the gap is carried in other non-current liabilities so the opening year ties.")
    notes.append("Minority interest and 'other' balance-sheet lines are held at the opening year; acquired-intangible "
                 "amortisation runs off goodwill and intangibles, the rest of D&A off PP&E.")
    failures = [r for r in recon if not r["ok"]]
    reconciliation = {"ok": not failures, "assertions": recon, "failures": failures,
                      "suite": ["ABS(Total_Assets - Total_Liabilities_And_Equity) < 0.01", "Cash_Ending_BS == Cash_Beginning_BS + Net_Change_In_Cash_CFS",
                                "Retained_Earnings_Ending == Retained_Earnings_Prior + Net_Income - Common_Dividends",
                                "Net_PPE_BS == Net_PPE_Prior + Capex_CFS - Depreciation_IS",
                                "Net_Working_Capital_Delta_CFS == -1 * (Delta_Current_Assets_ex_Cash - Delta_Current_Liabilities_ex_ShortDebt)"]}
    if failures:
        # The mandate: a failed assertion withholds the statements; the trace is what prints.
        return {"skipped": "RECONCILIATION FAILED: " + "; ".join(f"{f['year']} #{f['id']} {f['name']} (diff {f['diff']:,.2f})" for f in failures[:6])
                           + ". Trace the discrepancy to sign conventions, unlinked cash balances or missing equity deductions.",
                "reconciliation": reconciliation, "fy_labels": None, "opening": opening, "assumptions": a}
    return {"fy_labels": labels[:len(IS.get("revenue", []))], "opening": opening, "assumptions": a, "income": IS,
            "gross_margin_ceiling_breaches": [{"year": y, "gross_margin": x, "max_filed": _gm_max} for y, x in gm_ceiling],
            "statement_basis": STATEMENT_BASIS,
            "gross_margin_floor_breaches": [{"year": y, "implied_gross_margin": x, "min_filed": _gm_min} for y, x in gm_floor], "schedules": SCH, "cashflow": CF, "balance": BS,
            "checks": checks, "notes": notes, "currency": "statement", "fx_to_valuation": fx, "reconciliation": reconciliation,
            "flow": ["Income statement (revenue & EBIT)", "Supporting schedules (working capital, capex & D&A, debt)",
                     "Cash flow statement (net change in cash & free cash flow)", "Balance sheet (cash, PP&E, debt, retained earnings: A = L + E)"]}


# ── Past runs, on read (owner, 2026-12-07: "rework all past financial modelling with the fixes") ──────────────────

#: Stamp on a run whose statements were rebuilt on read on the reported-opex / R&D basis.
REFRESH_BASIS = ("2026-12-07 opex fixed + variable from the filings (used only inside its own 95% prediction interval), "
                 "no cap or floor at a filed extreme, R&D and SG&A split")


def _rows_from_statements(th: dict, fx: float) -> list[dict]:
    """The forecast rows the stored statements were built on (EBIT, D&A, capex, working capital, amortisation,
    associates' income), back in the valuation currency `build` divides by `fx`."""
    IS, CF, SCH = th.get("income") or {}, th.get("cashflow") or {}, th.get("schedules") or {}
    n = len(IS.get("revenue") or [])
    g = lambda d, k, i, s=1.0: (s * float(d[k][i])) if (d.get(k) and i < len(d[k]) and isinstance(d[k][i], (int, float))) else 0.0  # noqa: E731
    rows = []
    for i in range(n):
        rows.append({"year": i + 1, "revenue": g(IS, "revenue", i) * fx, "ebit": g(IS, "ebit", i) * fx,
                     "da": g(IS, "da", i, -1.0) * fx, "capex": g(CF, "capex", i, -1.0) * fx,
                     "delta_nwc": g(CF, "change_nwc", i, -1.0) * fx, "amortisation": g(SCH, "gi_amort", i, -1.0) * fx,
                     "non_operating_income": g(IS, "associates_income", i) * fx, "growth": (IS.get("growth") or [None] * n)[i]})
    return rows


def _associates_fx_corrected(dr: dict, th: dict, fc: dict, opening: dict, a: dict, fx: float, out: dict) -> Optional[dict]:
    """Statements stored before 0d0ca6e2 (2026-12-05) carried associates' income in the VALUATION currency on a
    statement-currency sheet: x1.1756 on a CNY reporter listed in HKD (00700.HK 7b9dde02: 7.89% of revenue against
    the forecast's 6.71%; the Model's FCFF ran 118bp above the DCF and Excel check 7 failed on it), /6.65 on PDD.
    The DCF priced the forecast's own non-operating income, so the error was the statements' alone. Detected only
    when every year's stored associates' income is exactly the forecast's recorded ratio x revenue x fx; rebuilt in
    the statement currency, every other line held. Kept when revenue, EBIT, capex and D&A are unchanged, year 1's
    net income moves by exactly the correction after minorities, and the five assertions pass; else None."""
    try:
        if abs(fx - 1.0) < 1e-9:
            return None
        IS0 = th.get("income") or {}
        nu = _f(((dr.get("guidance_forecast") or {}).get("history") or {}).get("non_operating_ratio_used"))
        assoc, rev = IS0.get("associates_income") or [], IS0.get("revenue") or []
        if not nu or not assoc or len(assoc) != len(rev) or not any(assoc):
            return None
        if not all(isinstance(x, (int, float)) and r and abs(x / r - nu * fx) <= 1e-6 * abs(nu * fx) for x, r in zip(assoc, rev)):
            return None
        rows = [{**r, "non_operating_income": float(r.get("non_operating_income") or 0.0) / fx} for r in fc["rows"]]
        out2 = build({**fc, "rows": rows}, opening, a, years=len(rows), fx=fx)
        if not out2 or out2.get("skipped") or not (out2.get("reconciliation") or {}).get("ok"):
            return None
        same = lambda x, y: all(abs(float(p) - float(q)) <= max(1.0, 1e-9 * abs(float(q))) for p, q in zip(x or [], y or []))  # noqa: E731
        for d, k in (("income", "revenue"), ("income", "ebit"), ("cashflow", "capex"), ("cashflow", "da")):
            if not same(out2[d].get(k), out[d].get(k)):
                return None
        mi = _f((a.get("minority_share_of_ni") or {}).get("value") if isinstance(a.get("minority_share_of_ni"), dict)
                else a.get("minority_share_of_ni")) or 0.0
        d_assoc = float(out2["income"]["associates_income"][0]) - float(out["income"]["associates_income"][0])
        d_ni = float(out2["income"]["net_income"][0]) - float(out["income"]["net_income"][0])
        if abs(d_ni - d_assoc * (1.0 - mi)) > max(1.0, 1e-6 * abs(d_assoc)):
            return None
        out2.setdefault("notes", [])
        out2["associates_fx_corrected"] = (f"associates' income restated to the statement currency on read (stored x{fx:.4f}, "
                                           "the valuation-currency figure; fixed for new runs 2026-12-05); the valuation "
                                           "priced the forecast's own non-operating income and does not move")
        if isinstance(out2["notes"], list):
            out2["notes"].append(out2["associates_fx_corrected"])
        return out2
    except Exception:                                      # noqa: BLE001
        return None


def refresh_on_read(dr: dict, raw_financials: Optional[dict]) -> bool:
    """Rebuild a stored run's statements on the current opex / R&D basis without moving a figure the valuation
    reads. The run's own EBIT, D&A, capex, working capital, tax rate and other assumptions are held; only operating
    expense (gross profit - EBIT), R&D and SG&A and the cost-of-goods split are rebuilt. Kept only when net income
    and closing cash tie to the stored statements; otherwise the stored statements stand. A run whose stored
    associates' income was in the valuation currency (before 2026-12-05) is then restated to the statement currency
    (_associates_fx_corrected; statements only, the valuation never read them). Never raises; returns
    whether the run was refreshed. The stored run is never rewritten."""
    try:
        th = dr.get("three_statements") if isinstance(dr, dict) else None
        ctx = dr.get("forecast_context") or {}
        if not (isinstance(th, dict) and th.get("income") and not th.get("skipped") and th.get("kind") not in ("bank", "insurer")):
            return False
        a_old = th.get("assumptions") or ctx.get("statement_assumptions") or {}
        # Owner, 2026-12-07 (second pass): a run on the reported-opex basis but before the fixed + variable cost model
        # (no opex_cost) is rebuilt too; with OPEX_FIXED_VARIABLE=off the earlier basis is the current one.
        _cur = (("opex_cost" in a_old and th.get("statement_basis") == STATEMENT_BASIS) if opex_fixed_variable_enabled()
                else ("opex_ratio" in a_old or "opex" in (th.get("income") or {})))
        if _cur or th.get("refreshed_basis") == REFRESH_BASIS:
            return False                                   # already on the current basis
        if not raw_rows(raw_financials):
            return False
        hist = ctx.get("history") or {}
        a_new = assumptions_from_history(raw_financials, hist, spot=(ctx.get("inputs") or {}).get("spot"))
        a = {k: v for k, v in a_old.items() if k != "opex_ex_da_ratio"}
        for k in ("opex_ratio", "rnd_pct", "opex_cost"):
            if a_new.get(k) is not None or k != "opex_cost":
                a[k] = a_new.get(k)
        if (a.get("gross_margin") or {}).get("source") != "user override" and isinstance(a_new.get("gross_margin"), dict):
            a["gross_margin"] = a_new["gross_margin"]
        fx = float(th.get("fx_to_valuation") or ctx.get("fx_to_valuation") or 1.0) or 1.0
        rows = _rows_from_statements(th, fx)
        IS0 = th["income"]
        tr = next((float(x) for x in (IS0.get("tax_rate") or []) if isinstance(x, (int, float))), None)
        fc = {"rows": rows, "history": {**hist, **({"tax_rate": tr} if tr is not None else {})}}
        opening = th.get("opening") or ctx.get("opening_balance_sheet")
        out = build(fc, opening, a, years=len(rows), fx=fx)
        if not out or out.get("skipped"):
            return False
        tie = lambda x, y: abs(float(x) - float(y)) <= max(1.0, 1e-6 * abs(float(y)))   # noqa: E731
        for k, d_new, d_old in (("net_income", out["income"], IS0), ("closing_cash", out["cashflow"], th.get("cashflow") or {})):
            if not all(tie(x, y) for x, y in zip(d_new.get(k) or [], d_old.get(k) or [])) or not d_old.get(k):
                return False
        out = _associates_fx_corrected(dr, th, fc, opening, a, fx, out) or out
        if "flag" in th:
            out["flag"] = th["flag"]
        if "coverage" in th:
            # rebuilt on the refreshed assumptions (sanity 2026-12-07): the stored list still named the retired
            # opex_ex_da_ratio row ("missing ... gross profit not in the filings" on MU, whose filings carry it)
            try:
                out["coverage"] = coverage(fc, opening, {k: r for k, r in a.items() if isinstance(r, dict)})
            except Exception:                              # noqa: BLE001
                out["coverage"] = [c for c in th["coverage"] if not (isinstance(c, dict) and c.get("assumption") == "opex_ex_da_ratio")]
        out["refreshed_basis"] = REFRESH_BASIS
        dr["three_statements"] = out
        if isinstance(dr.get("forecast_context"), dict):
            dr["forecast_context"]["statement_assumptions"] = a
        return True
    except Exception:                                      # noqa: BLE001 -- a refresh never sinks a read
        return False


def label_bank_years_on_read(dr: dict, raw_financials: Optional[dict]) -> bool:
    """A bank / insurer model stored with relative labels (FY+1E..FY+5E: its opening carried no fiscal year) gets the
    run's own fiscal years on read (owner, 2026-12-07 backfill). The opening year is the raw-financials year whose
    balance sheet IS the opening -- matched on currency-free ratios (assets / equity and net income / assets), since
    the opening may be in the valuation currency -- and the labels follow it: FY{opening + k}E, as a run built today
    prints. Labels only; no figure moves. No unique match, no change. Never raises."""
    try:
        th = dr.get("three_statements") if isinstance(dr, dict) else None
        if not (isinstance(th, dict) and th.get("kind") in ("bank", "insurer")):
            return False
        labels = th.get("fy_labels") or []
        op = th.get("opening") if isinstance(th.get("opening"), dict) else {}
        if labels and all(re.fullmatch(r"FY\d{4}E", str(x)) for x in labels):
            # absolute labels already; an opening stored without its year takes the one before FY+1 (sanity 2026-12-07:
            # the Excel / PDF opening column printed a bare "A")
            if not op.get("fy_label"):
                fy0 = int(str(labels[0])[2:6]) - 1
                op["fy_label"], op["fiscal_year"] = f"FY{fy0}", op.get("fiscal_year") or fy0
                th["opening"] = op
                return True
            return False
        if not labels or not all(re.fullmatch(r"FY\+\d+E", str(x)) for x in labels):
            return False
        ta, eq, ni = _f(op.get("total_assets")), _f(op.get("equity")), _f(op.get("net_income"))
        if not (ta and eq and ni is not None) or not isinstance(raw_financials, dict):
            return False
        close = lambda x, y: abs(x - y) <= 1e-4 * max(abs(y), 1e-12)   # noqa: E731
        hits = set()
        for k, r in raw_financials.items():
            if not (isinstance(r, dict) and _fy(k)):
                continue
            rta, req, rni = _f(r.get("total_assets")), _f(r.get("total_equity") or r.get("shareholders_equity")), _f(r.get("net_income"))
            # a latest row without equity (U11.SI "FY2025 (Latest)") is matched on net income / assets alone
            if rta and rni is not None and close(rni / rta, ni / ta) and (not req or close(rta / req, ta / eq)):
                hits.add(_fy(k))
        if len(hits) != 1:
            return False
        fy0 = hits.pop()
        ks = [int(str(x)[3:-1]) for x in labels]                    # "FY+3E" -> 3
        th["fy_labels"] = [f"FY{fy0 + k}E" for k in ks]
        th["fy_labels_basis"] = f"opening year FY{fy0} matched in the run's raw financials (labelled on read)"
        if not op.get("fy_label"):
            op["fy_label"], op["fiscal_year"] = f"FY{fy0}", op.get("fiscal_year") or fy0
            th["opening"] = op
        return True
    except Exception:                                      # noqa: BLE001 -- a label never sinks a read
        return False


def refresh_payload_on_read(payload: dict) -> int:
    """Every ticker of a stored run (see refresh_on_read); raw financials are flat (one ticker) or keyed by ticker.
    Bank / insurer models stored with relative year labels are labelled on read (label_bank_years_on_read)."""
    try:
        data = payload.get("data") if isinstance(payload.get("data"), dict) else payload
        raw = data.get("raw_financials") or {}
        n = 0
        for t, dr in (data.get("dcf_range") or {}).items():
            rt = raw.get(t) if isinstance(raw.get(t), dict) and not _fy(t) else raw
            n += bool(refresh_on_read(dr, rt))
            label_bank_years_on_read(dr, rt)
        return n
    except Exception:                                      # noqa: BLE001
        return 0
