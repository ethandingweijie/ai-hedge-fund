"""
Calibration check of the SW50 pipeline against the investor's published
anchor sets (src/research_ideas/data/sw50_anchors/<date>.json).

Default: the latest set (2026-12-03, 60 names). Runs the cohort WITHOUT
persisting (save=False — a calibration run must never overwrite the stored
snapshot, local or production) and prints ours vs published IV15, P/IV15,
tier and score, plus the inputs that usually explain a gap. No per-ticker
fitting happens here: the table reports residuals as they are.

Run with (FMP_API_KEY must be set in the shell env):
    .\\.venv\\Scripts\\python.exe -m src.research_ideas.sw46._calibrate_burry [--as-of 2026-12-03] [--json out.json] [TICKER ...]
"""
from __future__ import annotations

import argparse
import json
import logging
import math
import sys

from src.research_ideas.sw46.runner import run_sw46
from src.research_ideas.sw46.universe import load_anchor_set


def _fmt(v, nd=2, suffix=""):
    if v is None or (isinstance(v, float) and math.isnan(v)):
        return "—"
    return f"{v:.{nd}f}{suffix}"


def build_rows(cohort, anchors: dict) -> list[dict]:
    by = {r.ticker: r for r in cohort.results}
    rows = []
    for t, a in anchors.items():
        r = by.get(t)
        row = {"ticker": t, "pub_rank": a.get("rank"), "pub_tier": a.get("tier"),
               "pub_price": a.get("price"), "pub_iv15": a.get("iv15"), "pub_p_iv15": a.get("p_iv15"),
               "pub_score": a.get("score"), "currency": a.get("currency", "USD")}
        if r is None:
            row["status"] = "missing"
            rows.append(row)
            continue
        iv = r.iv15.iv15_per_share
        row.update({
            "status": "ok", "rank": r.rank, "tier": r.aict.tier, "price": r.price, "iv15": iv,
            "p_iv15": r.composite.p_iv15, "iv15_negative": r.composite.iv15_negative,
            "score": r.composite.total, "ta_tier": r.tragic_algebra.ta_tier,
            "pooled_de": r.tragic_algebra.pooled_delta_e, "roic": r.roic.roic,
            "g1_5": r.iv15.growth_year1_5, "fwd_rev": r.fwd_revenue_growth,
            "fwd_ni": r.iv15.forward_net_income, "base_oe": r.iv15.base_oe,
            "retention_source": r.iv15.retention_source,
            "filed_years": r.tragic_algebra.filed_omega_years,
            "proxy_years": r.tragic_algebra.proxy_omega_years, "flags": r.flags,
            "iv15_na": r.composite.iv15_na, "na_reason": r.iv15.na_reason,
            "positive_ni_years": r.tragic_algebra.window_years,
            "loss_years_excluded": r.tragic_algebra.loss_years_excluded,
            "forensic_dep_after_tax": (r.roic.other_expense_items or {}).get("forensic_depreciation"),
            "server_cap_charge": (r.roic.forensic or {}).get("server_cap_charge"),
            "cip_charge": (r.roic.forensic or {}).get("cip_charge"),
            "leases_not_commenced": (r.roic.other_capital_items or {}).get("leases_not_commenced"),
            "purchase_obligations": r.roic.purchase_obligations,
            "purchase_obligation_type": r.roic.purchase_obligation_type,
            "excluded_capital": r.roic.excluded_capital_items,
            "cycle_phase": r.capital_cycle.phase if r.capital_cycle else None,
            "capex_da": r.capital_cycle.intensity if r.capital_cycle else None,
            "cycle_fade": r.iv15.capital_cycle_fade,
            "published_tier": r.aict.published_tier,
        })
        pub_iv = a.get("iv15")
        if iv is not None and pub_iv:
            row["iv15_ratio"] = iv / pub_iv if (iv > 0 and pub_iv > 0) else None
        rows.append(row)
    return rows


def main() -> None:
    sys.stdout.reconfigure(encoding="utf-8")
    logging.basicConfig(level=logging.WARNING, format="%(message)s")
    ap = argparse.ArgumentParser()
    ap.add_argument("--as-of", default=None)
    ap.add_argument("--json", default=None, help="write the comparison rows to this path")
    ap.add_argument("--workers", type=int, default=4)
    ap.add_argument("tickers", nargs="*")
    args = ap.parse_args()

    aset = load_anchor_set(args.as_of)
    anchors = {r["ticker"]: r for r in aset.get("rows", [])}
    if args.tickers:
        anchors = {t: anchors[t] for t in args.tickers if t in anchors}
    cohort = run_sw46(history_years=10, max_workers=args.workers, save=False,
                      tickers=list(anchors.keys()))
    rows = build_rows(cohort, anchors)

    print()
    print("=" * 120)
    print(f"SW50 vs published {aset.get('as_of')}  run_id={cohort.run_id}  ok={len(cohort.results)}  failed={len(cohort.failed_tickers)}")
    print("=" * 120)
    hdr = (f"{'Pub#':>4} {'TKR':6} {'Tier':9}{'PubTier':9} {'Px':>9} {'IV15':>9} {'PubIV15':>9} {'ratio':>6} "
           f"{'P/IV':>7} {'PubP/IV':>7} {'Score':>6} {'PubSc':>6} {'TA':8} {'dE':>7} {'ROIC':>7} {'g1-5':>6}")
    print(hdr)
    print("-" * len(hdr))
    for row in sorted(rows, key=lambda x: x.get("pub_rank") or 999):
        if row["status"] != "ok":
            print(f"{row['pub_rank'] or 0:>4} {row['ticker']:6} (no result)")
            continue
        piv = "neg." if row.get("iv15_negative") else _fmt(row.get("p_iv15"))
        ppiv = "neg." if (row.get("pub_iv15") or 0) <= 0 else _fmt(row.get("pub_p_iv15"))
        print(f"{row['pub_rank']:>4} {row['ticker']:6} {row['tier']:9}{row['pub_tier']:9} "
              f"{_fmt(row.get('price')):>9} {_fmt(row.get('iv15')):>9} {_fmt(row.get('pub_iv15')):>9} "
              f"{_fmt(row.get('iv15_ratio')):>6} {piv:>7} {ppiv:>7} {_fmt(row.get('score'), 1):>6} "
              f"{_fmt(row.get('pub_score'), 1):>6} {row.get('ta_tier') or '':8} "
              f"{_fmt((row.get('pooled_de') or 0) * 100 if row.get('pooled_de') is not None else None, 1):>7} "
              f"{_fmt((row.get('roic') or 0) * 100 if row.get('roic') is not None else None, 1):>7} "
              f"{_fmt((row.get('g1_5') or 0) * 100 if row.get('g1_5') is not None else None, 1):>6}")
    if cohort.failed_tickers:
        print("\nFAILED:")
        for f in cohort.failed_tickers:
            print("  ", f)
    if args.json:
        with open(args.json, "w", encoding="utf-8") as fh:
            json.dump({"as_of": aset.get("as_of"), "run_id": cohort.run_id, "rows": rows,
                       "failed": cohort.failed_tickers}, fh, indent=1, default=str)


if __name__ == "__main__":
    main()
