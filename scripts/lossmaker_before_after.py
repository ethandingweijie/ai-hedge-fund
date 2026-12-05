"""Before / after for the loss-maker valuation path (LOSSMAKER_VALUATION), fully offline.

    python scripts/lossmaker_before_after.py [--json OUT.json]

Two parts:

  A. Synthetic loss-makers through `run_dcf_agent` with every data seam patched (the tests/test_dcf_fixtures.py
     method): SBC-heavy SaaS, a near-breakeven SaaS with one positive owner-earnings year, a cash-burning EV maker,
     a cyclical chemical at a trough, and a pre-approval biotech (control: must not move). The line items are
     SYNTHETIC (shaped on public loss-makers, not any company's filings). The two SaaS cases price on the REAL
     frozen US "Mature SaaS" basket recorded in tests/fixtures/golden/MELI/comps.json (CRM, ADBE, NOW, INTU, WDAY,
     ADSK, captured 2026-09-16) -- injected as the peer basket so the target margin has a real market derivation.
  B. The 14 golden fixtures (recorded production inputs) replayed with the flag off and on: none of them is a
     loss-maker, so none may move. Run separately with `--golden` (one subprocess per fixture per mode).
  C. Real loss-makers (tests/fixtures/lossmaker_real, re-recorded 2026-12-05) replayed off and on: `--real`. A
     fixture with a production run replays with that run's archived guidance block re-injected
     (`archived_state_patch`), as production saw it.

No network, no database writes, no API keys.
"""
from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
os.environ.setdefault("PYTHONUTF8", "1")

END_DATE = "2026-06-30"
_FIELDS = ("report_period", "currency", "revenue", "free_cash_flow", "shares_outstanding", "debt_to_equity",
           "net_debt", "total_debt", "ebitda", "net_income", "total_assets", "total_equity", "dividends_per_share",
           "book_value_per_share", "capital_expenditure", "ebit", "interest_expense", "invested_capital",
           "research_and_development", "stock_based_compensation", "depreciation_and_amortization",
           "operating_cash_flow", "cash_and_equivalents", "interest_income", "provision_for_loan_losses",
           "goodwill", "intangible_assets", "tangible_book_value_per_share", "total_liabilities",
           "operating_expense", "operating_income", "loans_receivable", "loans_held_for_investment",
           "total_deposits", "share_buyback", "common_stock_repurchased", "gross_profit", "cost_of_revenue")


def _rows(first_year: int, revs: list[float], **fields) -> list[SimpleNamespace]:
    out = []
    for i, r in enumerate(revs):
        kw = {f: None for f in _FIELDS}
        kw.update({"report_period": f"{first_year + i}-12-31", "currency": "USD", "revenue": r})
        for f, v in fields.items():
            kw[f] = v[i] if isinstance(v, (list, tuple)) else v
        out.append(SimpleNamespace(**kw))
    return list(reversed(out))


def _by(revs, ms):
    return [r * m for r, m in zip(revs, ms)]


def cases() -> list[dict]:
    out = []
    # A. SBC-heavy SaaS: cash-generative before SBC, owner earnings negative every year, GAAP loss, EBITDA positive.
    revs = [1.45e9, 2.24e9, 3.06e9, 3.95e9, 4.81e9]
    out.append(dict(
        ticker="SYN_SAAS", label="SBC-heavy SaaS (CRWD-shaped)", sector="Tech",
        profile="Cybersecurity / Mission-Critical SaaS", basket="mature_saas", price=100.0, shares=2.5e8,
        rows=_rows(2021, revs, free_cash_flow=_by(revs, [0.20] * 5),
                   stock_based_compensation=_by(revs, [0.24, 0.25, 0.26, 0.25, 0.24]),
                   net_income=_by(revs, [-0.05, -0.06, -0.04, -0.03, -0.02]),
                   ebit=_by(revs, [-0.07, -0.08, -0.06, -0.05, -0.04]),
                   ebitda=_by(revs, [0.03, 0.02, 0.04, 0.05, 0.06]),
                   capital_expenditure=_by(revs, [-0.06] * 5), gross_profit=_by(revs, [0.75] * 5),
                   shares_outstanding=2.5e8, cash_and_equivalents=4.0e9, total_debt=7.5e8, net_debt=-3.25e9,
                   total_equity=3.0e9, total_assets=8.0e9, invested_capital=2.0e9, book_value_per_share=12.0,
                   debt_to_equity=0.25, interest_expense=2.5e7, dividends_per_share=0.0)))
    # B. Near-breakeven SaaS: owner earnings turned positive in the latest year only (today: median-positive cascade).
    out.append(dict(
        ticker="SYN_NEARBE", label="Near-breakeven SaaS (one positive OE year)", sector="Tech",
        profile="Cybersecurity / Mission-Critical SaaS", basket="mature_saas", price=100.0, shares=2.5e8,
        rows=_rows(2021, revs, free_cash_flow=_by(revs, [0.20] * 5),
                   stock_based_compensation=_by(revs, [0.29, 0.28, 0.26, 0.24, 0.17]),
                   net_income=_by(revs, [-0.06, -0.05, -0.03, -0.01, 0.01]),
                   ebit=_by(revs, [-0.08, -0.07, -0.05, -0.03, -0.01]),
                   ebitda=_by(revs, [0.02, 0.03, 0.05, 0.07, 0.09]),
                   capital_expenditure=_by(revs, [-0.06] * 5), gross_profit=_by(revs, [0.75] * 5),
                   shares_outstanding=2.5e8, cash_and_equivalents=4.0e9, total_debt=7.5e8, net_debt=-3.25e9,
                   total_equity=3.0e9, total_assets=8.0e9, invested_capital=2.0e9, book_value_per_share=12.0,
                   debt_to_equity=0.25, interest_expense=2.5e7, dividends_per_share=0.0)))
    # C. Cash-burning EV maker: every earnings line negative, 17 months of cash at the latest burn.
    revs_c = [0.2e9, 0.5e9, 1.1e9, 1.7e9, 2.4e9]
    out.append(dict(
        ticker="SYN_EV", label="Pre-profit EV maker (cash burn)", sector="Consumer", profile="Automotive & EV",
        basket=None, price=8.0, shares=1.0e9,
        rows=_rows(2021, revs_c, free_cash_flow=_by(revs_c, [-2.0, -1.2, -0.7, -0.45, -0.30]),
                   stock_based_compensation=_by(revs_c, [0.08] * 5),
                   net_income=_by(revs_c, [-2.2, -1.4, -0.85, -0.55, -0.40]),
                   ebit=_by(revs_c, [-2.0, -1.25, -0.75, -0.50, -0.33]),
                   ebitda=_by(revs_c, [-1.9, -1.15, -0.65, -0.40, -0.25]),
                   capital_expenditure=_by(revs_c, [-0.6, -0.4, -0.3, -0.25, -0.2]),
                   gross_profit=_by(revs_c, [-0.3, -0.1, 0.0, 0.05, 0.08]),
                   shares_outstanding=1.0e9, cash_and_equivalents=1.0e9, total_debt=5.0e8, net_debt=-5.0e8,
                   total_equity=3.0e9, total_assets=5.0e9, invested_capital=3.5e9, book_value_per_share=3.0,
                   debt_to_equity=0.17, interest_expense=3.0e7, dividends_per_share=0.0)))
    # D. Cyclical at a trough: commodity chemical, seven-year history, latest year a loss.
    revs_d = [8.0e9, 7.0e9, 9.0e9, 12.0e9, 11.0e9, 9.0e9, 8.0e9]
    em = [0.10, 0.02, 0.12, 0.18, 0.08, 0.03, -0.02]
    out.append(dict(
        ticker="SYN_CHEM", label="Commodity chemical at a cycle trough", sector="Materials",
        profile="Commodity Chemicals & Ag Inputs", basket=None, price=40.0, shares=3.0e8,
        rows=_rows(2019, revs_d, ebit=_by(revs_d, em), ebitda=_by(revs_d, [m + 0.06 for m in em]),
                   net_income=_by(revs_d, [m * 0.7 - 0.01 for m in em]),
                   free_cash_flow=_by(revs_d, [m + 0.06 - 0.07 for m in em]),
                   stock_based_compensation=_by(revs_d, [0.005] * 7),
                   capital_expenditure=_by(revs_d, [-0.07] * 7), gross_profit=_by(revs_d, [m + 0.15 for m in em]),
                   shares_outstanding=3.0e8, cash_and_equivalents=1.5e9, total_debt=4.0e9, net_debt=2.5e9,
                   total_equity=9.0e9, total_assets=18.0e9, invested_capital=13.0e9, book_value_per_share=30.0,
                   debt_to_equity=0.44, interest_expense=2.0e8, dividends_per_share=1.0)))
    # E. Control: pre-approval biotech (rNPV path), must not move.
    revs_e = [3.0e7, 4.0e7, 5.0e7, 6.0e7]
    out.append(dict(
        ticker="SYN_BIO", label="Pre-approval biotech (control, rNPV)", sector="Biopharma",
        profile="Pre-approval Biotech", basket=None, price=12.0, shares=1.0e8,
        rows=_rows(2022, revs_e, free_cash_flow=[-3.0e7] * 4, net_income=[-1.2e8] * 4, ebitda=[-1.0e8] * 4,
                   ebit=[-1.1e8] * 4, research_and_development=[1.5e8] * 4, shares_outstanding=1.0e8,
                   net_debt=-5.0e8, cash_and_equivalents=[5.0e8] * 4, total_debt=0.0, total_equity=[5.5e8] * 4,
                   total_assets=[7.0e8] * 4, book_value_per_share=5.5, debt_to_equity=0.0),
        extra={"pipeline_assets": {"SYN_BIO": [
            {"name": "asset-a", "phase": "Phase 3", "indication": "oncology", "peak_sales_usd": 2.0e9,
             "launch_year": 2028},
            {"name": "asset-b", "phase": "Phase 2", "indication": "immunology", "peak_sales_usd": 8.0e8}]}}))
    return out


def _frozen_basket(name: str) -> dict:
    """{field: cell} of a basket recorded in a golden fixture's comps.json."""
    if name != "mature_saas":
        return {}
    comps = json.loads((ROOT / "tests/fixtures/golden/MELI/comps.json").read_text(encoding="utf-8"))
    for k, v in comps["store_calls"].items():
        if k.startswith("profile_basket_multiples") and '"Mature SaaS"' in k:
            return v
    return {}


def run_case(case: dict, flag: str) -> dict:
    from src.agents.analysis import dcf_agent
    from src.tools import api as _api
    from src.memory import golden_capture as gc

    basket = _frozen_basket(case.get("basket") or "")
    real_peer = dcf_agent.get_sector_peer_multiples

    def peer(*a, **k):
        p = dict(real_peer(*a, **k) or {})
        if basket:
            cb = dict(p.get("_comp_basis") or {})
            for f, cell in basket.items():
                if isinstance(cell, dict) and isinstance(cell.get("value"), (int, float)):
                    p[f] = float(cell["value"])
                    cb[f] = cell
            p["_comp_basis"] = cb
            p["_comp_market"] = "US"
        return p

    px, sh, t = case["price"], case["shares"], case["ticker"]

    def fmp_get(path, params, api_key, **_k):
        if (params or {}).get("symbol") != t:
            return None
        return [{"symbol": t, "price": px, "yearHigh": px * 1.2, "yearLow": px * 0.8, "priceAvg50": px,
                 "priceAvg200": px * 0.9, "marketCap": px * sh}]

    state = {"data": {"tickers": [t], "end_date": END_DATE, "sector": case["sector"],
                      "profile_names": {t: case["profile"]},
                      "macro_regime": {"risk_appetite": "neutral", "rate_direction": "neutral",
                                       "volatility_regime": "medium"}, **(case.get("extra") or {})},
             "metadata": {}}
    with gc.pinned_env(), \
            mock.patch.dict(os.environ, {"LOSSMAKER_VALUATION": flag, "CONSENSUS_SBC_RESTATE": "on"}), \
            mock.patch.object(dcf_agent, "search_line_items", lambda *a, **k: case["rows"]), \
            mock.patch.object(dcf_agent, "get_prices", lambda *a, **k: [SimpleNamespace(close=px)]), \
            mock.patch.object(dcf_agent, "get_analyst_estimates", lambda *a, **k: []), \
            mock.patch.object(dcf_agent, "get_fx_rate", lambda *a, **k: 1.0), \
            mock.patch.object(dcf_agent, "get_revenue_product_segmentation", lambda *a, **k: []), \
            mock.patch.object(dcf_agent, "get_price_target_consensus", lambda *a, **k: None), \
            mock.patch.object(dcf_agent, "get_sector_peer_multiples", peer), \
            mock.patch.object(_api, "_fmp_get", fmp_get):
        out = dcf_agent.run_dcf_agent(state)
    e = (out["data"].get("dcf_range") or {}).get(t)
    if not e:
        return {"error": (out["data"].get("dcf_skip_reasons") or {}).get(t)}
    return summarise(e)


def summarise(e: dict) -> dict:
    b = e.get("base") or {}
    legs = {}
    for w in b.get("effective_weights") or []:
        k = w.get("value_key") or w.get("method")
        legs[k] = {"weight": round(float(w.get("weight") or 0), 4),
                   "value": (b.get("method_iv_table") or {}).get(k)}
    return {
        "profile": e.get("profile"),
        "iv": {s: (e.get(s) or {}).get("intrinsic_value") for s in ("bear", "base", "bull")},
        "target_12m": e.get("12m_targets"),
        "rating_state": (e.get("rating_state") or {}).get("state"),
        "rating_reason": (e.get("rating_state") or {}).get("reason"),
        "indicative_iv": (e.get("rating_state") or {}).get("indicative_iv"),
        "indicative_12m": (e.get("rating_state") or {}).get("indicative_12m_targets"),
        "weight_dcf": b.get("weight_dcf"), "iv_dcf": b.get("iv_dcf"), "iv_multi": b.get("iv_multi"),
        "fcf_margin_start": b.get("fcf_margin_start"),
        "legs": legs, "methods_unavailable": e.get("methods_unavailable"),
        "methods_not_applicable": [r.get("method") for r in e.get("methods_not_applicable") or []],
        "lossmaker": e.get("lossmaker"), "ttm_base": e.get("ttm_base"),
        "flags": [f for f in (b.get("forward_flags") or []) if any(
            s in f for s in ("OE≤0", "Loss-maker", "Path to profitability", "Not applicable", "Cash runway",
                             "FCF margin below", "Non-positive leg", "Stale fiscal-year"))],
    }


#: Real loss-makers recorded 2026-12-04 (live FMP + the production comps store, LLM inputs from the latest production
#: run where one exists). Kept apart from tests/fixtures/golden so no golden baseline moves; peer `members_used` is
#: kept in comps.json because the path's market target is derived from the members.
REAL_ROOT = ROOT / "tests" / "fixtures" / "lossmaker_real"


def archived_state_patch(fixture_dir: Path) -> dict:
    """LLM inputs the archived production row carries but `golden_state.build_state` does not rebuild.

    The 2G guidance extractor's block (`guidance_estimates`) is archived only inside the run's own
    dcf_range[ticker], never at the top of state.data, so a plain replay runs without it. Without it the guidance
    forecast never runs and the OE<=0 cascade's fade takes over the DCF margin: XPeng (09868.HK) replayed at a 6.2%
    median-of-positive margin and DCF 17.80, against production's guidance-forecast margin of -1.0% held, DCF -0.40,
    Unrated (2026-12-03). Re-injected here for the loss-maker harness only (the 14 goldens are untouched)."""
    p = fixture_dir / "web_run.json"
    if not p.exists():
        return {}
    web = json.loads(p.read_text(encoding="utf-8"))
    meta = json.loads((fixture_dir / "meta.json").read_text(encoding="utf-8"))
    t = meta.get("ticker")
    ge = (((web.get("data") or {}).get("dcf_range") or {}).get(t) or {}).get("guidance_estimates")
    return {"guidance_estimates": {t: ge}} if isinstance(ge, dict) and ge else {}


def golden(flag: str, root: Path | None = None) -> dict:
    """Replay each golden fixture in a fresh subprocess with the flag forced (the replay pins it off by default).
    `root` replays another fixture directory (`--real`: tests/fixtures/lossmaker_real) and returns the full summary."""
    from src.memory import golden_capture as gc
    res = {}
    names = (sorted(p.name for p in root.iterdir() if (p / "raw" / "calls.json").exists()) if root
             else gc.available_tickers())
    for name in names:
        if root:
            code = ("import sys,json; sys.path.insert(0, r'%s'); from pathlib import Path;"
                    "from src.memory import golden_capture as gc; gc.GOLDEN_ROOT=Path(r'%s');"
                    "gc.PINNED_ENV['LOSSMAKER_VALUATION']='%s'; gc.PINNED_ENV['CONSENSUS_SBC_RESTATE']='on';"
                    "from scripts.lossmaker_before_after import summarise;"
                    "from scripts.lossmaker_before_after import archived_state_patch;"
                    "from src.memory.golden_replay import replay_fixture;"
                    "r=replay_fixture('%s', state_patch=archived_state_patch(gc.GOLDEN_ROOT / '%s')); e=r.get('entry');"
                    "s=summarise(e) if e else {'skip': r.get('skip_reason')}; s['spot']=((e or {}).get('pt_bridge') or {}).get('spot');"
                    "s['replay_misses']=len(r['diagnostics']['misses']); print(json.dumps(s, default=str))"
                    ) % (ROOT, root, flag, name, name)
        else:
            code = ("import sys,json; sys.path.insert(0, r'%s');"
                "from src.memory import golden_capture as gc; gc.PINNED_ENV['LOSSMAKER_VALUATION']='%s'; gc.PINNED_ENV['CONSENSUS_SBC_RESTATE']='on';"
                "from src.memory.golden_replay import replay_fixture; r=replay_fixture('%s');"
                "e=r.get('entry') or {}; print(json.dumps({'base_iv': r.get('base_iv'), 'profile': e.get('profile'),"
                "'bear': (e.get('bear') or {}).get('intrinsic_value'), 'bull': (e.get('bull') or {}).get('intrinsic_value'),"
                "'lossmaker': (e.get('lossmaker') or {}).get('state')}, default=str))") % (ROOT, flag, name)
        p = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, cwd=str(ROOT),
                           env={**os.environ, "PYTHONUTF8": "1"}, timeout=600)
        line = (p.stdout.strip().splitlines() or ["{}"])[-1]
        try:
            res[name] = json.loads(line)
        except ValueError:
            res[name] = {"error": (p.stderr or "")[-400:]}
    return res


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--json")
    ap.add_argument("--golden", action="store_true")
    ap.add_argument("--real", action="store_true", help="replay the real loss-makers in tests/fixtures/lossmaker_real")
    a = ap.parse_args()
    out: dict = {}
    if a.real:
        out["real"] = {"off": golden("off", REAL_ROOT), "on": golden("on", REAL_ROOT)}
    elif a.golden:
        out["golden"] = {"off": golden("off"), "on": golden("on")}
    else:
        out["synthetic"] = {c["ticker"]: {"label": c["label"], "before": run_case(c, "off"), "after": run_case(c, "on")}
                            for c in cases()}
    txt = json.dumps(out, indent=1, default=str)
    if a.json:
        Path(a.json).write_text(txt, encoding="utf-8")
    print(txt)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
