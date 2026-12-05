"""
src/research_ideas/sw46/capital_cycle.py
=========================================
Capital-cycle signal (owner decision 3e, 2026-12-05: "the Heretic's Guide
theses on the capital cycle").

The thesis (Marathon, "Capital Returns" / "The Heretic's Guide to Global
Investing"): returns mean-revert through supply. When an industry pours capital
in — capex well above depreciation, fast asset growth — capacity arrives,
competition intensifies and returns on capital fall toward the cost of capital.
High current ROIC in a heavy-investment phase is therefore the least durable
kind.

Deterministic signal per name, all from reported cash-flow and balance-sheet
lines (no estimates):

  intensity      = capex / D&A, latest fiscal year
  own history    = median intensity of up to 5 prior fiscal years
  asset growth   = net PP&E growth in the latest fiscal year
  sector peers   = median latest intensity across the cohort's names in the
                   same sector (passed in by the runner)

Phases (constants in sw50_constants.json, ACCEPTED by the owner 2026-12-05):

  heavy     intensity >= capex_intensity_heavy AND (intensity >=
            capex_vs_own_history_heavy x own median OR asset growth >=
            asset_growth_heavy) AND capex >= capex_revenue_floor_heavy x
            revenue (materiality; owner 2026-12-05 after KO)
            -> IV15 fades ROIC and growth (iv15.py)
  elevated  intensity >= 1.25 and either a step-up on own history or a sector
            in the heavy phase (context only, no fade)
  harvest   intensity < 0.8 (under-investing: supply shrinking — the cycle's
            favourable side; context only)
  normal    otherwise
  n/a       capex or D&A not reported
"""
from __future__ import annotations

import statistics
from typing import Optional

from src.research_ideas.sw46.data_fetch import TickerBundle
from src.research_ideas.sw46.forensic_capital import constant
from src.research_ideas.sw46.schemas import CapitalCycleResult


def _intensity(capex: Optional[float], da: Optional[float]) -> Optional[float]:
    if capex is None or not da or da <= 0:
        return None
    return abs(capex) / da


def latest_intensity(bundle: TickerBundle) -> Optional[float]:
    if not bundle.years:
        return None
    y = bundle.years[-1]
    return _intensity(y.capex, y.dep_amort)


def compute_capital_cycle(
    bundle: TickerBundle,
    sector: Optional[str] = None,
    sector_median: Optional[float] = None,
    sector_peers: int = 0,
) -> CapitalCycleResult:
    years = list(bundle.years or [])
    if not years:
        return CapitalCycleResult(phase="n/a", sector=sector)
    latest = years[-1]
    inten = _intensity(latest.capex, latest.dep_amort)
    hist_vals = [v for v in (_intensity(y.capex, y.dep_amort) for y in years[-6:-1]) if v is not None]
    hist = statistics.median(hist_vals) if hist_vals else None
    growth = None
    if len(years) >= 2 and latest.ppe_net and years[-2].ppe_net and years[-2].ppe_net > 0:
        growth = latest.ppe_net / years[-2].ppe_net - 1.0

    heavy_lvl = constant("capex_intensity_heavy", 1.75)
    step = constant("capex_vs_own_history_heavy", 1.30)
    g_heavy = constant("asset_growth_heavy", 0.25)
    peer_heavy = constant("peer_heavy_sector_median", 1.75)

    notes: list[str] = []
    if inten is None:
        return CapitalCycleResult(phase="n/a", sector=sector, own_median_intensity=hist,
                                  ppe_growth=growth, sector_median_intensity=sector_median,
                                  sector_peers=sector_peers, notes=["capex or D&A not reported"])
    stepped_up = (hist is not None and hist > 0 and inten >= step * hist)
    fast_assets = growth is not None and growth >= g_heavy
    sector_heavy = sector_median is not None and sector_peers >= 3 and sector_median >= peer_heavy
    rev = latest.revenue
    capex_rev = abs(latest.capex) / rev if (latest.capex is not None and rev and rev > 0) else None
    floor = constant("capex_revenue_floor_heavy", 0.08)
    material = capex_rev is None or capex_rev >= floor

    if inten >= heavy_lvl and (stepped_up or fast_assets) and not material:
        phase = "elevated"
        notes.append(f"capex/D&A {inten:.2f}x but capex only {capex_rev:.1%} of revenue "
                     f"(heavy needs >= {floor:.0%}): not faded")
    elif inten >= heavy_lvl and (stepped_up or fast_assets):
        phase = "heavy"
        notes.append(f"capex/D&A {inten:.2f}x" + (f" vs own {hist:.2f}x" if hist else "")
                     + (f", PP&E +{growth:.0%}" if growth is not None else ""))
    elif inten >= 1.25 and (stepped_up or sector_heavy):
        phase = "elevated"
    elif inten < 0.8:
        phase = "harvest"
    else:
        phase = "normal"
    if sector_heavy:
        notes.append(f"sector peers in the investment phase (median {sector_median:.2f}x, n={sector_peers})")
    return CapitalCycleResult(
        phase=phase, fade=(phase == "heavy"), intensity=inten, own_median_intensity=hist,
        ppe_growth=growth, sector=sector, sector_median_intensity=sector_median,
        sector_peers=sector_peers, cost_of_capital=constant("capital_cycle_cost_of_capital", 0.10),
        notes=notes,
    )


def sector_medians(intensities: dict[str, tuple[Optional[str], Optional[float]]]) -> dict[str, tuple[float, int]]:
    """{sector: (median latest intensity, n)} from {ticker: (sector, intensity)}."""
    by: dict[str, list[float]] = {}
    for _t, (sec, v) in intensities.items():
        if sec and v is not None:
            by.setdefault(sec, []).append(v)
    return {s: (statistics.median(v), len(v)) for s, v in by.items() if v}
