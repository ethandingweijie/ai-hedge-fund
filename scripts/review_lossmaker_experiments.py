"""Review (2026-12-05): the cliff / monotonicity / robustness experiments on scripts/review_lossmaker_cliffs.py.

    python scripts/review_lossmaker_experiments.py [--only a,b] [--json OUT]
"""
from __future__ import annotations

import contextlib
import copy
import io
import json
import statistics
import sys
from datetime import date, timedelta
from pathlib import Path
from types import SimpleNamespace

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from scripts.lossmaker_before_after import _FIELDS  # noqa: E402
from scripts.review_lossmaker_cliffs import basket, brief, run, saas  # noqa: E402


def _q(rev_q, *, start="2026-03-31", n=4, ni=-0.05, ebit=-0.06, fcf=0.1, sbc=0.2, gm=0.75):
    """Quarters newest-first, 91 days apart, after FY2025."""
    d0 = date.fromisoformat(start)
    out = []
    for i in range(n):
        kw = {f: None for f in _FIELDS}
        kw.update({"report_period": str(d0 - timedelta(days=91 * i)), "currency": "USD",
                   "revenue": rev_q, "net_income": rev_q * ni, "ebit": rev_q * ebit, "ebitda": rev_q * (ebit + 0.1),
                   "free_cash_flow": rev_q * fcf, "stock_based_compensation": rev_q * sbc,
                   "gross_profit": rev_q * gm, "capital_expenditure": -rev_q * 0.06, "shares_outstanding": 2.5e8,
                   "cash_and_equivalents": 4.0e9, "total_debt": 7.5e8, "net_debt": -3.25e9, "total_equity": 3.0e9,
                   "total_assets": 8.0e9, "book_value_per_share": 12.0})
        out.append(SimpleNamespace(**kw))
    return out


def exp_growth():
    """GROWTH_MIN 10%: scan g; the kind flips pre_profit_growth <-> other."""
    return {f"g={g:.4f}": brief(run(saas(g=g))) for g in (0.095, 0.099, 0.0995, 0.1, 0.1005, 0.101, 0.105)}


def exp_oe_sign():
    """Owner-earnings window mean around 0 (FCF 20%, SBC around 20%). EBIT/NI negative throughout, EBITDA +6%."""
    return {f"sbc={s}": brief(run(saas(sbc=s))) for s in (0.205, 0.201, 0.2001, 0.1999, 0.199, 0.195)}


def exp_runway():
    """Runway 23.9 vs 24.1 months: burn via FCF -10% of revenue (no OCF); cash sets the months."""
    out = {}
    for m in (12.0, 23.5, 23.9, 24.0, 24.1, 30.0):
        burn = 0.10 * 4.81e9
        out[f"months={m}"] = brief(run(saas(fcf=-0.10, sbc=0.05, cash=burn * m / 12.0, debt=0.0)))
    return out


def exp_cash_monotonic():
    """More cash -> IV must not fall."""
    return {f"cash={c/1e9:.2f}bn": brief(run(saas(fcf=-0.10, sbc=0.05, cash=c, debt=0.0)))
            for c in (0.1e9, 0.4e9, 0.8e9, 0.95e9, 1.2e9, 3.0e9)}


def exp_burn_monotonic():
    """Higher burn -> IV must not rise (cash fixed at 0.5bn)."""
    return {f"fcf={f}": brief(run(saas(fcf=f, sbc=0.05, cash=0.5e9, debt=0.0)))
            for f in (-0.02, -0.05, -0.10, -0.20, -0.40, -0.80)}


def exp_basket_members():
    """MIN_TARGET_PEERS: 6 / 5 / 4 members carrying EV/EBIT (cell values unchanged)."""
    out = {}
    for keep in (6, 5, 4):
        def ed(b, keep=keep):
            c = b["ev_ebit"]
            c["members_used"] = c["members_used"][:keep]
            c["peer_count"] = keep
        out[f"ebit_members={keep}"] = brief(run(saas(), basket_cells=basket(ed)))
    return out


def exp_profitable_history():
    """PROFIT_HISTORY_YEARS 2: EBIT > 0 (0.1%) in 0 / 1 / 2 window years, everything else equal."""
    out = {}
    for k in (0, 1, 2):
        e = [-0.07, -0.08, -0.06, -0.05, -0.04]
        for i in range(k):
            e[i] = 0.001
        out[f"ebit_pos_years={k}"] = brief(run(saas(ebit_series=e)))
    return out


def exp_ttm_gap():
    """STALE_BASE_GAP 50%: FY2025 revenue 4.81bn; TTM x1.49 / x1.51 and x0.51 / x0.49."""
    return {f"ttm={r}": brief(run(saas(), quarters=_q(4.81e9 * r / 4))) for r in (1.49, 1.51, 0.51, 0.49)}


def _evgp(vals):
    def ed(b):
        er = b["ev_revenue"]
        b["ev_gross_profit"] = {**{k: v for k, v in er.items() if k != "members_used"},
                                "value": statistics.median(vals), "peer_count": len(vals),
                                "members_used": [{"symbol": f"M{i}", "value": v} for i, v in enumerate(vals)]}
    return ed


def exp_gross_margin():
    """LOW_GROSS_MARGIN 25%: gross margin 24.9 vs 25.1 (EBITDA negative so EV/EBITDA is n/a), EV/GP basket 16.7x."""
    vals = [m["value"] / 0.3 for m in basket()["ev_revenue"]["members_used"]]
    return {f"gm={gm}": brief(run(saas(gm=gm, ebitda=-0.02), basket_cells=basket(_evgp(vals)))) for gm in (0.249, 0.251)}


def exp_evgp_loo():
    """EVGP_LOO_MAX 1.75: a 5-member EV/GP basket whose leave-one-out ratio is just under / over."""
    out = {}
    for x in (1.74, 1.76):
        vals = [1.0, 2.0, 2.0, 2.0 * (2 * x - 1), 20.0]
        meds = [statistics.median(vals[:i] + vals[i + 1:]) for i in range(len(vals))]
        r = brief(run(saas(gm=0.15, ebitda=-0.02), basket_cells=basket(_evgp(vals))))
        r["loo_ratio"] = round(max(meds) / min(meds), 4)
        out[f"loo={x}"] = r
    return out


def _mod(rs, i, **kw):
    for k, v in kw.items():
        setattr(rs[i], k, v)
    return rs


def _all(rs, **kw):
    for r in rs:
        for k, v in kw.items():
            setattr(r, k, v)
    return rs


def exp_burn_cliff():
    """Monotonicity in burn across the path-withdrawal boundary (cash 0.5bn, SBC 5%)."""
    return {f"fcf={f}": brief(run(saas(fcf=f, sbc=0.05, cash=0.5e9, debt=0.0))) for f in (-0.5, -0.6, -0.65, -0.7, -0.75)}


def exp_robust():
    """Missing / zero / NaN / extreme inputs, flag off and on. Expect: no crash, no fabricated value, a stated reason."""
    import numpy as np
    nan = float("nan")
    cases = {
        "shares0": (lambda: saas(shares=0.0), {}),
        "rev0_latest": (lambda: _mod(saas(), 0, revenue=0.0), {}),
        "nan_ebit_latest": (lambda: _mod(saas(), 0, ebit=nan), {}),
        "nan_fcf_latest": (lambda: _mod(saas(), 0, free_cash_flow=nan), {}),
        "nan_ni_all": (lambda: _all(saas(), net_income=nan), {}),
        "nan_sbc_all": (lambda: _all(saas(), stock_based_compensation=nan), {}),
        "none_sbc_gp": (lambda: _all(saas(), stock_based_compensation=None, gross_profit=None), {}),
        "none_cash_burner": (lambda: _mod(saas(fcf=-0.1, sbc=0.05), 0, cash_and_equivalents=None), {}),
        "np_types_burner": (lambda: [_mod([r], 0, revenue=np.float64(r.revenue), free_cash_flow=np.float64(r.free_cash_flow),
                                          shares_outstanding=np.int64(250_000_000))[0]
                                     for r in saas(fcf=-0.1, sbc=0.05, cash=0.3e9, debt=0.0)], {}),
        "neg_equity": (lambda: saas(equity=-2.0e9), {}),
        "netcash_gt_mcap": (lambda: saas(cash=40e9, debt=0.0), {}),
        "extreme_rev": (lambda: saas(rev_last=4.81e15), {}),
        "tiny_rev_12m": (lambda: saas(rev_last=1.2e7), {}),
        "two_years": (lambda: saas(n=2), {}),
        "price0": (lambda: saas(), {"price": 0.0}),
        "inf_ebitda": (lambda: _mod(saas(), 0, ebitda=float("inf")), {}),
    }
    out = {}
    for n, (mk, kw) in cases.items():
        for flag in ("off", "on"):
            s = run(mk(), flag=flag, **kw)
            out[f"{n}/{flag}"] = brief(s) if "iv" in s else s
    return out


EXPERIMENTS = {n[4:]: f for n, f in list(globals().items()) if n.startswith("exp_") and callable(f)}


def main() -> int:
    only = sys.argv[sys.argv.index("--only") + 1].split(",") if "--only" in sys.argv else list(EXPERIMENTS)
    res = {}
    for n in only:
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            res[n] = EXPERIMENTS[n]()
        print("##", n, flush=True)
        for k, r in res[n].items():
            keys = ("iv", "rating", "ind", "kind", "growth", "oe_mean", "path", "withdrawn", "ramp", "tgt", "runway",
                    "dil", "w_dcf", "legs", "na", "ttm", "loo_ratio")
            print(" ", k, json.dumps({x: r.get(x) for x in keys if x in r} if "iv" in r else r, default=str), flush=True)
    if "--json" in sys.argv:
        Path(sys.argv[sys.argv.index("--json") + 1]).write_text(json.dumps(res, indent=1, default=str), encoding="utf-8")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
