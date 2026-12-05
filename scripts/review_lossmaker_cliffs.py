"""Review (2026-12-05): threshold cliffs, monotonicity and robustness of LOSSMAKER_VALUATION on synthetic inputs.

    python scripts/review_lossmaker_cliffs.py [--only NAME] [--json OUT]

Every case is a full run_dcf_agent with every data seam patched (the scripts/lossmaker_before_after.py method), so
the IV jump measured at each threshold is the engine's, not the helper's. The line items are SYNTHETIC. Peer basket:
the frozen US "Mature SaaS" profile basket recorded in tests/fixtures/golden/MELI/comps.json (6 members), edited per
case where the case is about the basket. No network, no database writes.
"""
from __future__ import annotations

import copy
import json
import os
import sys
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
os.environ.setdefault("PYTHONUTF8", "1")

from scripts.lossmaker_before_after import _FIELDS, _frozen_basket, summarise  # noqa: E402

END_DATE = "2026-06-30"


def rows(revs, *, years_from=2021, **fields):
    out = []
    for i, r in enumerate(revs):
        kw = {f: None for f in _FIELDS}
        kw.update({"report_period": f"{years_from + i}-12-31", "currency": "USD", "revenue": r})
        for f, v in fields.items():
            kw[f] = v[i] if isinstance(v, (list, tuple)) else v
        out.append(SimpleNamespace(**kw))
    return list(reversed(out))


def saas(*, g=0.22, fcf=0.20, sbc=0.24, ni=-0.02, ebit=-0.04, ebitda=0.06, gm=0.75, cash=4.0e9, debt=7.5e8,
         shares=2.5e8, rev_last=4.81e9, n=5, fcf_series=None, sbc_series=None, ebit_series=None, ni_series=None,
         ebitda_series=None, ocf=None, capex=-0.06, da=None, equity=3.0e9, extra=None):
    revs = [rev_last / (1 + g) ** (n - 1 - i) for i in range(n)]

    def ser(x, s):
        return [r * m for r, m in zip(revs, s)] if s is not None else [r * x for r in revs]
    f = dict(free_cash_flow=ser(fcf, fcf_series), stock_based_compensation=ser(sbc, sbc_series),
             net_income=ser(ni, ni_series), ebit=ser(ebit, ebit_series), ebitda=ser(ebitda, ebitda_series),
             capital_expenditure=ser(capex, None), gross_profit=ser(gm, None),
             shares_outstanding=shares, cash_and_equivalents=cash, total_debt=debt, net_debt=debt - cash,
             total_equity=equity, total_assets=8.0e9, invested_capital=2.0e9,
             book_value_per_share=(equity / shares) if shares else None, debt_to_equity=debt / equity if equity else None,
             interest_expense=2.5e7, dividends_per_share=0.0)
    if ocf is not None:
        f["operating_cash_flow"] = ser(ocf, None)
    if da is not None:
        f["depreciation_and_amortization"] = ser(da, None)
    f.update(extra or {})
    return rows(revs, years_from=2026 - n, **f)


def basket(edit=None):
    b = copy.deepcopy(_frozen_basket("mature_saas"))
    if edit:
        edit(b)
    return b


def run(rows_, *, price=100.0, shares=2.5e8, profile="Cybersecurity / Mission-Critical SaaS", sector="Tech",
        basket_cells=None, flag="on", quarters=None, t="SYN_X", peer_extra=None, fwd=None):
    from src.agents.analysis import dcf_agent
    from src.tools import api as _api
    from src.memory import golden_capture as gc
    b = basket() if basket_cells is None else basket_cells
    real_peer = dcf_agent.get_sector_peer_multiples

    def peer(*a, **k):
        p = dict(real_peer(*a, **k) or {})
        cb = dict(p.get("_comp_basis") or {})
        for f, cell in b.items():
            if isinstance(cell, dict) and isinstance(cell.get("value"), (int, float)):
                p[f] = float(cell["value"])
                cb[f] = cell
        p["_comp_basis"] = cb
        p["_comp_market"] = "US"
        p.update(peer_extra or {})
        return p

    def fmp_get(path, params, api_key, **_k):
        if (params or {}).get("symbol") != t:
            return None
        return [{"symbol": t, "price": price, "yearHigh": price * 1.2, "yearLow": price * 0.8, "priceAvg50": price,
                 "priceAvg200": price * 0.9, "marketCap": price * shares}]

    def sli(*a, **k):
        if k.get("period") == "quarterly":
            return quarters or []
        return rows_

    state = {"data": {"tickers": [t], "end_date": END_DATE, "sector": sector, "profile_names": {t: profile},
                      "macro_regime": {"risk_appetite": "neutral", "rate_direction": "neutral",
                                       "volatility_regime": "medium"}}, "metadata": {}}
    with gc.pinned_env(), \
            mock.patch.dict(os.environ, {"LOSSMAKER_VALUATION": flag, "CONSENSUS_SBC_RESTATE": "on"}), \
            mock.patch.object(dcf_agent, "search_line_items", sli), \
            mock.patch.object(dcf_agent, "get_prices", lambda *a, **k: [SimpleNamespace(close=price)]), \
            mock.patch.object(dcf_agent, "get_analyst_estimates", lambda *a, **k: fwd or []), \
            mock.patch.object(dcf_agent, "get_fx_rate", lambda *a, **k: 1.0), \
            mock.patch.object(dcf_agent, "get_revenue_product_segmentation", lambda *a, **k: []), \
            mock.patch.object(dcf_agent, "get_price_target_consensus", lambda *a, **k: None), \
            mock.patch.object(dcf_agent, "get_sector_peer_multiples", peer), \
            mock.patch.object(_api, "_fmp_get", fmp_get):
        try:
            out = dcf_agent.run_dcf_agent(state)
        except Exception as exc:                                    # noqa: BLE001
            return {"crash": f"{type(exc).__name__}: {exc}"}
    e = (out["data"].get("dcf_range") or {}).get(t)
    if not e:
        return {"skip": (out["data"].get("dcf_skip_reasons") or {}).get(t)}
    s = summarise(e)
    s["scen"] = {sc: {"iv": (e.get(sc) or {}).get("intrinsic_value"), "mv": (e.get(sc) or {}).get("method_values"),
                      "mw": (e.get(sc) or {}).get("method_weights"), "wdcf": (e.get(sc) or {}).get("weight_dcf")}
                 for sc in ("bear", "base", "bull")}
    s["pt_bridge"] = e.get("pt_bridge")
    return s


def brief(s):
    if "iv" not in s:
        return s
    lm = s.get("lossmaker") or {}
    st = lm.get("state") or {}
    p = lm.get("path") or {}
    rw = lm.get("runway") or {}
    return {"iv": s["iv"], "rating": s.get("rating_state"), "ind": s.get("indicative_iv"), "kind": st.get("kind"),
            "growth": round(st["growth"], 5) if isinstance(st.get("growth"), float) else st.get("growth"),
            "oe_mean": round(st["mean_oe_margin"], 5) if isinstance(st.get("mean_oe_margin"), float) else None,
            "path": p.get("applied"), "withdrawn": p.get("withdrawn"), "ramp": p.get("scenario_ramps"),
            "tgt": ((p.get("target") or {}).get("fcf_margin")), "runway": rw.get("runway_months"),
            "dil": rw.get("dilution"), "w_dcf": s.get("weight_dcf"),
            "legs": {k: (v["weight"], v["value"]) for k, v in (s.get("legs") or {}).items()},
            "na": [(r.get("method"), r.get("moved_to")) for r in lm.get("not_applicable") or []],
            "ttm": (s.get("ttm_base") or {}).get("ratio")}
