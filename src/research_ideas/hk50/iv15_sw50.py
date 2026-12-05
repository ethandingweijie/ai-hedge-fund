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

Trust layer (owner, 2026-12-05): where the latest HKEX annual report has been
read (hk50_disclosures.json, every value cited to its page) it replaces the
proxies below — filed Omega / Cw / Ce for the years it covers, forensic
capital for the capex-heavy names, CET1 (banks) and embedded value
(insurers). Banks and insurers grow at return x retention (financials.py)
instead of industrial ROIC. Each name lists what is sourced and what is still
a proxy (`sourced`, `proxies`, `proxy_basis`). Remaining proxies, flagged:
  omega_proxy            Omega = GAAP SBC x (P_t / P_(t-2)) (no filed vest value)
  cw_estimated           Cw = SBC x 0.37 (no filed withholding line)
  forensic_unavailable   no server-life / CIP / not-yet-commenced-lease inputs
  ce_fmp_issuance        Ce from FMP commonStockIssuance
  lt_securities_proxy    LT marketable securities = FMP longTermInvestments
  forward_ni_reported    no consensus: latest reported NI used as forward NI
"""
from __future__ import annotations

import copy
import json
from functools import lru_cache
from pathlib import Path
from typing import Optional

from src.research_ideas.hk50.disclosures import apply_award_disclosures
from src.research_ideas.hk50.disclosures import record as disclosure_record
from src.research_ideas.hk50.financials import financials_profile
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

    # Annual-report disclosures replace proxies (filed Omega / Cw / Ce on a
    # copy of the bundle; forensic items via forensic_capital).
    rec = disclosure_record(hk_ticker)
    bundle = copy.deepcopy(bundle)
    award_notes = apply_award_disclosures(bundle, rec) if rec else []
    if rec:
        detail.disclosure_filing = rec.get("filing")

    sector = md["sector"]
    peer_med, peer_n = (peers or {}).get(sector or "", (None, 0))
    cycle = compute_capital_cycle(bundle, sector=sector, sector_median=peer_med, sector_peers=peer_n)
    ta = compute_tragic_algebra(bundle)
    roic = compute_roic(bundle, ta, md=md)
    roic_for_growth = roic
    fin: dict = {}
    if md["capital_profile"] in ("bank", "insurer"):
        fin = financials_profile(bundle, md["capital_profile"], rec)
        roic_for_growth = roic.model_copy(update={"roic": fin.get("growth_cap")})
        detail.return_basis = fin.get("return_basis")
        detail.growth_cap = fin.get("growth_cap")
        detail.payout = fin.get("payout")
        detail.cet1_ratio = fin.get("cet1_ratio")
        detail.embedded_value = fin.get("embedded_value")
        detail.value_of_new_business = fin.get("value_of_new_business")
        # A bank's / insurer's consensus "revenue" (net operating income,
        # IFRS 17 insurance revenue) is not FMP's statement revenue (gross
        # interest income, premiums), so revenue growth read across the two is
        # noise (HSBC, ICBC, AIA all read -5%). Stage-1 growth anchors on
        # consensus net income vs the last reported net income instead.
        last_ni = bundle.years[-1].net_income if bundle.years else None
        if bundle.forward_net_income and last_ni and last_ni > 0 and bundle.forward_net_income > 0:
            bundle.forward_revenue_growth = bundle.forward_net_income / last_ni - 1.0
            fin.setdefault("flags", []).append("fwd_growth_from_net_income")
    else:
        detail.return_basis = "ROIC"
    iv = compute_iv(bundle, ta, roic_for_growth, aict, required_return=0.15, cycle=cycle)

    detail.forward_net_income = iv.forward_net_income
    detail.base_oe = iv.base_oe
    detail.pooled_delta_e = ta.pooled_delta_e
    detail.oe_retention = ta.pooled_delta_e
    detail.ta_tier = ta.ta_tier
    detail.ta_window_years = ta.window_years
    detail.omega_filed_years = ta.filed_omega_years
    detail.omega_proxy_years = ta.proxy_omega_years
    detail.roic = fin.get("return_on_capital") if fin else roic.roic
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
    est_ccy = getattr(bundle, "estimates_currency", "n/a")
    if est_ccy not in ("reporting", "n/a"):
        flags.append(f"estimates_currency: {est_ccy}")
    if bundle.fx_rate_applied and bundle.fx_rate_applied != 1.0:
        flags.append(f"fx_{bundle.reported_currency}_{bundle.quote_currency}")
    if ta.loss_years_excluded:
        flags.append(f"loss_years_excluded_{ta.loss_years_excluded}")
    if cycle.phase == "heavy":
        flags.append("capital_cycle_heavy")
    if iv.iv15_per_share is None:
        flags.append("iv15_na")
    flags.extend(fin.get("flags") or [])
    detail.estimates_currency = getattr(bundle, "estimates_currency", None)
    _trust_summary(detail, ta, roic, rec, award_notes, fin, bundle)
    return detail


def _trust_summary(detail: IV15Detail, ta, roic, rec: dict, award_notes: list[str], fin: dict,
                   bundle: TickerBundle) -> None:
    """Plain-words lists of what is sourced and what is still a proxy; any
    proxy left -> proxy_basis (the page labels the name)."""
    sourced: list[str] = []
    proxies: list[str] = []
    window = [y for y in ta.years if y.in_pool] if ta.years else []
    filed = sum(1 for y in window if y.omega_basis == "filed")
    if filed:
        sourced.append(f"SBC cost (Omega) filed for {filed} of {len(window)} pooled years (HKEX annual report)")
    if ta.proxy_omega_years:
        proxies.append(f"SBC cost (Omega) price-drift proxy for {ta.proxy_omega_years} year(s)")
    if any(n.endswith("Cw filed") for n in award_notes):
        sourced.append("cash paid on awards (withholding / share purchases)")
    if ta.estimated_c_years:
        proxies.append(f"cash wage cost Cw estimated (SBC x 0.37) for {ta.estimated_c_years} year(s)")
    if any(y.employee_cash_proceeds_source == "fmp_issuance" for y in ta.years):
        proxies.append("option proceeds Ce from the FMP share-issuance line")
    f = roic.forensic or {}
    if f.get("available") and (f.get("server_life") or f.get("cip") or f.get("purchase_commitments")):
        sourced.append("forensic capital (PP&E lives, CIP, commitments) from the annual report")
    elif detail.capital_profile == "standard":
        proxies.append("no forensic capital inputs (server life / CIP / commitments)")
    lt_src = (roic.other_capital_sources or {}).get("lt_marketable_securities") or ""
    if detail.capital_profile == "standard" and lt_src.startswith("fmp:"):
        proxies.append("LT marketable securities = FMP long-term investments")
    if fin:
        if detail.capital_profile == "bank":
            sourced.append("RoTE from statements" + ("; CET1 ratio from the annual report" if fin.get("cet1_ratio") else ""))
            proxies.append("CET1 ratio held constant (reinvestment = RoTE x retention)")
        elif fin.get("return_basis") == "RoEV":
            sourced.append("embedded value / EV operating profit from the annual report")
        elif fin.get("return_basis"):
            proxies.append("insurer growth on RoE (no embedded-value disclosure sourced)")
    est = getattr(bundle, "estimates_currency", "n/a")
    if est not in ("reporting", "n/a"):
        proxies.append(f"consensus currency detected as {est}")
    detail.sourced = sourced
    detail.proxies = proxies
    detail.proxy_basis = bool(proxies)


def hk50_peer_medians(bundles: dict[str, TickerBundle]) -> dict[str, tuple[float, int]]:
    from src.research_ideas.sw46.capital_cycle import sector_medians
    return sector_medians({t: (hk50_metadata(t)["sector"], latest_intensity(b)) for t, b in bundles.items()})
