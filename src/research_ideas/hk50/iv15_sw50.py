"""
src/research_ideas/hk50/iv15_sw50.py
=====================================
HK50 IV15 on the SW50 engine (owner decision 8, 2026-12-05: "HK50 to mirror
methodology"). Replaces the Method-E path of scripts/hk50_iv15.py.

Per name, the SAME code as SW50:
  fetch (FMP, HK listing in HKD; RMB / USD reporters converted at the current
  FX rate — the bundle refuses to mix currencies)
  -> Tragic Algebra, issuance basis Omega = C + V, pooled dE over the
     positive-net-income years (fewer than 4 -> N/A -> IV15 N/A)
  -> fully adjusted ROIC with the capital-profile rules (banks: capital =
     equity; insurers: nothing subtracted)
  -> forensic capital layer (only where a sourced 10-K input exists)
  -> capital-cycle signal vs HK50 sector peers
  -> AICT where applicable (software / internet-platform names, the existing
     HK50 tier list); every other sector is neutral: no haircut, pure Gordon
  -> IV15 (negative allowed; N/A when dE is N/A).

HK filers have no 10-K and no SEC companyfacts, and the pipeline has no HKEX
annual-report parser for the equity-award notes, the PP&E note or the lease
note. So, flagged per name:
  omega_proxy            Omega = GAAP SBC x (P_t / P_(t-2)) (no filed vest value)
  cw_estimated           Cw = SBC x 0.37 (no filed withholding line)
  forensic_unavailable   no server-life / CIP / not-yet-commenced-lease inputs
  ce_fmp_issuance        Ce from FMP commonStockIssuance
  lt_securities_proxy    LT marketable securities = FMP longTermInvestments
  forward_ni_reported    no consensus: latest reported NI used as forward NI
"""
from __future__ import annotations

import json
from functools import lru_cache
from pathlib import Path
from typing import Optional

from src.research_ideas.hk50.schemas import IV15Detail
from src.research_ideas.sw46.aict import aict_for_tier, neutral_aict
from src.research_ideas.sw46.capital_cycle import compute_capital_cycle, latest_intensity
from src.research_ideas.sw46.data_fetch import TickerBundle, fetch_ticker_bundle
from src.research_ideas.sw46.iv15 import compute_iv
from src.research_ideas.sw46.roic import compute_roic
from src.research_ideas.sw46.tragic_algebra import compute_tragic_algebra

METHOD = "sw50-2026-12"
_DATA = Path(__file__).resolve().parents[1] / "data" / "hk50_method.json"


@lru_cache(maxsize=1)
def load_hk50_method() -> dict:
    doc = json.loads(_DATA.read_text(encoding="utf-8"))
    return {k: v for k, v in doc.items() if not k.startswith("_")}


def hk50_metadata(hk_ticker: str) -> dict:
    md = dict(load_hk50_method().get(hk_ticker) or {})
    md.setdefault("sector", None)
    md.setdefault("capital_profile", "standard")
    md.setdefault("tax_rate_normalized", 0.25)
    return md


def quote_currency(report_ticker: str) -> str:
    return "HKD" if report_ticker.upper().endswith(".HK") else "USD"


def fetch_hk50_bundle(hk_ticker: str, report_ticker: str, history_years: int = 10) -> Optional[TickerBundle]:
    return fetch_ticker_bundle(hk_ticker, history_years=history_years, fmp_symbol=report_ticker,
                               quote_currency=quote_currency(report_ticker))


def _piv_points(piv: Optional[float], negative: bool) -> Optional[int]:
    from scripts.hk50_iv15 import piv_score
    if negative:
        return piv_score(-1.0)
    if piv is None:
        return None
    return piv_score(piv)


def compute_hk50_iv15(
    hk_ticker: str,
    report_ticker: str,
    bundle: Optional[TickerBundle] = None,
    peers: Optional[dict[str, tuple[float, int]]] = None,
) -> IV15Detail:
    """IV15Detail on the SW50 engine. Never raises: errors land in na_reason."""
    from scripts.hk50_iv15 import AICT_TIER

    md = hk50_metadata(hk_ticker)
    if hk_ticker in AICT_TIER:
        aict = aict_for_tier(AICT_TIER[hk_ticker])
        label = aict.tier
    else:
        aict = neutral_aict()
        label = "—"
    detail = IV15Detail(
        aict=label, haircut=aict.growth_haircut,
        terminal_multiple=aict.terminal_multiple if aict.blend_buffett_weight > 0 else None,
        blend_weight_a=1.0 - aict.blend_buffett_weight, method=METHOD,
        capital_profile=md["capital_profile"], sector=md["sector"],
    )
    try:
        if bundle is None:
            bundle = fetch_hk50_bundle(hk_ticker, report_ticker)
    except Exception as exc:  # noqa: BLE001  (FX refusal lands here)
        detail.na_reason = f"{type(exc).__name__}: {exc}"
        detail.flags.append("fetch_failed")
        return detail
    if bundle is None or not bundle.years:
        detail.na_reason = "no financial statements"
        detail.flags.append("fetch_failed")
        return detail

    detail.currency = bundle.quote_currency
    detail.reported_currency = bundle.reported_currency
    detail.fx_rate_applied = bundle.fx_rate_applied
    detail.price = bundle.current_price

    sector = md["sector"]
    peer_med, peer_n = (peers or {}).get(sector or "", (None, 0))
    cycle = compute_capital_cycle(bundle, sector=sector, sector_median=peer_med, sector_peers=peer_n)
    ta = compute_tragic_algebra(bundle)
    roic = compute_roic(bundle, ta, md=md)
    iv = compute_iv(bundle, ta, roic, aict, required_return=0.15, cycle=cycle)

    detail.forward_net_income = iv.forward_net_income
    detail.base_oe = iv.base_oe
    detail.pooled_delta_e = ta.pooled_delta_e
    detail.oe_retention = ta.pooled_delta_e
    detail.ta_tier = ta.ta_tier
    detail.ta_window_years = ta.window_years
    detail.omega_filed_years = ta.filed_omega_years
    detail.omega_proxy_years = ta.proxy_omega_years
    detail.roic = roic.roic
    detail.other_expense_after_tax = iv.other_expense_after_tax
    detail.capital_cycle_phase = cycle.phase
    detail.capex_intensity = cycle.intensity
    detail.growth_path = list(iv.growth_path)
    detail.stage1_growth = iv.growth_year1_5
    detail.na_reason = iv.na_reason
    shares = bundle.shares_outstanding
    if iv.iv15_per_share is not None:
        detail.iv15 = iv.iv15_per_share
        if shares and shares > 0:
            detail.iv_gordon = (iv.iv15_ddm_total or 0.0) / shares
            detail.iv_buffett = (iv.iv15_buffett_total or 0.0) / shares
        if iv.base_oe is not None and shares:
            detail.base_eps = iv.base_oe / shares
        detail.iv15_negative = iv.iv15_per_share <= 0
        if bundle.current_price and iv.iv15_per_share > 0:
            detail.p_iv15 = bundle.current_price / iv.iv15_per_share
    detail.valuation_points = _piv_points(detail.p_iv15, detail.iv15_negative)

    flags = detail.flags
    if ta.proxy_omega_years:
        flags.append(f"omega_proxy_{ta.proxy_omega_years}y")
    if ta.estimated_c_years:
        flags.append(f"cw_estimated_{ta.estimated_c_years}y")
    if any(y.employee_cash_proceeds_source == "fmp_issuance" for y in ta.years):
        flags.append("ce_fmp_issuance")
    if not roic.forensic:
        flags.append("forensic_unavailable")
    lt_src = (roic.other_capital_sources or {}).get("lt_marketable_securities") or ""
    if lt_src.startswith("fmp:"):
        flags.append("lt_securities_proxy")
    if bundle.forward_net_income is None:
        flags.append("forward_ni_reported")
    if bundle.fx_rate_applied and bundle.fx_rate_applied != 1.0:
        flags.append(f"fx_{bundle.reported_currency}_{bundle.quote_currency}")
    if ta.loss_years_excluded:
        flags.append(f"loss_years_excluded_{ta.loss_years_excluded}")
    if cycle.phase == "heavy":
        flags.append("capital_cycle_heavy")
    if iv.iv15_per_share is None:
        flags.append("iv15_na")
    return detail


def hk50_peer_medians(bundles: dict[str, TickerBundle]) -> dict[str, tuple[float, int]]:
    from src.research_ideas.sw46.capital_cycle import sector_medians
    return sector_medians({t: (hk50_metadata(t)["sector"], latest_intensity(b)) for t, b in bundles.items()})
