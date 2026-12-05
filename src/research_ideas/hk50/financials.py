"""
src/research_ideas/hk50/financials.py
======================================
Capital profile for HK50 banks and insurers (owner, 2026-12-05): industrial
ROIC is the wrong yardstick for a balance-sheet business, so the growth cap
is the rate at which retained earnings let the business grow its capital:

  bank     RoTE = net income / (equity - goodwill & intangibles), latest FY.
           Reinvestment holding the CET1 ratio constant: risk-weighted
           assets (and so earnings) can grow at the rate retained earnings
           grow CET1 capital,  g_cap = RoTE x (1 - dividend payout).
           The CET1 ratio itself is shown when the annual report states it;
           the constant-ratio assumption is flagged.
  insurer  RoEV = EV operating profit / opening embedded value (annual-report
           EV disclosure); g_cap = RoEV x (1 - payout). Where no EV is
           disclosed: RoE x (1 - payout), flagged as a proxy.

Payout = common dividends paid / net income (cash-flow statement), clamped
to [0, 1]; buybacks are treated as capital returned at about book, so they
do not change per-share growth and are left out.
"""
from __future__ import annotations

from typing import Optional

from src.research_ideas.sw46.data_fetch import TickerBundle


def _payout(bundle: TickerBundle) -> tuple[Optional[float], str]:
    y = bundle.years[-1]
    if y.dividends_paid is not None and y.net_income and y.net_income > 0:
        return min(max(y.dividends_paid / y.net_income, 0.0), 1.0), "dividends paid / net income"
    return None, "payout n/a"


def financials_profile(bundle: TickerBundle, profile: str, rec: Optional[dict] = None) -> dict:
    """{return_basis, return_on_capital, payout, growth_cap, cet1_ratio,
    embedded_value, value_of_new_business, flags}. growth_cap None when the
    inputs are missing (the IV15 growth guard then holds growth at terminal)."""
    out: dict = {"return_basis": None, "return_on_capital": None, "payout": None, "growth_cap": None,
                 "cet1_ratio": None, "embedded_value": None, "value_of_new_business": None, "flags": []}
    if not bundle.years:
        return out
    y = bundle.years[-1]
    vals = (rec or {}).get("values") or {}
    payout, _src = _payout(bundle)
    out["payout"] = payout
    if payout is None:
        out["flags"].append("payout_na")
    retain = 1.0 - (payout or 0.0)
    ni = y.net_income
    eq = y.shareholders_equity

    if profile == "bank":
        tangible = (eq or 0.0) - (y.goodwill_intangibles or 0.0)
        if ni is not None and tangible > 0:
            out["return_basis"] = "RoTE"
            out["return_on_capital"] = ni / tangible
            out["growth_cap"] = out["return_on_capital"] * retain
        if y.goodwill_intangibles is None:
            out["flags"].append("rote_goodwill_na")
        cet1 = vals.get("cet1_ratio")
        if cet1:
            v = float(cet1["value"])
            out["cet1_ratio"] = v / 100.0 if v > 1 else v
        else:
            out["flags"].append("cet1_not_sourced")
        out["flags"].append("cet1_constant_assumed")
        return out

    if profile == "insurer":
        ev_c = vals.get("embedded_value")
        ev_o = vals.get("embedded_value_opening")
        evop = vals.get("ev_operating_profit")
        vnb = vals.get("value_of_new_business")
        if ev_c:
            out["embedded_value"] = float(ev_c["value"])
        if vnb:
            out["value_of_new_business"] = float(vnb["value"])
        base = float(ev_o["value"]) if ev_o else (float(ev_c["value"]) if ev_c else None)
        if evop and base and base > 0:
            out["return_basis"] = "RoEV"
            out["return_on_capital"] = float(evop["value"]) / base
            out["growth_cap"] = out["return_on_capital"] * retain
            if not ev_o:
                out["flags"].append("roev_on_closing_ev")
        elif ni is not None and eq and eq > 0:
            out["return_basis"] = "RoE (proxy: no EV disclosure sourced)"
            out["return_on_capital"] = ni / eq
            out["growth_cap"] = out["return_on_capital"] * retain
            out["flags"].append("insurer_roe_proxy")
        return out
    return out
