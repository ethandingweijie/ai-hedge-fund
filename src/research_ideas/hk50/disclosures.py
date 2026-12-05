"""
src/research_ideas/hk50/disclosures.py
=======================================
HKEX annual-report disclosures for HK50 (owner, 2026-12-05: "make HK50
trustworthy, not just mirrored"). Reads src/research_ideas/data/
hk50_disclosures.json (built by scripts/hk50_disclosure_extract.py, every
value cited to the filing page) and replaces proxies:

  Tragic Algebra, per fiscal year covered by the report (current + prior):
    Omega (filed basis)  = fair value of awards vested (stated, else vested
                           shares x that year's average share price)
                           + option intrinsic value (options exercised x
                           (average price - weighted-average exercise price))
    Cw                   = tax withheld on vesting + cash paid to buy shares
                           for the award schemes
    Ce                   = cash received from option exercises
  Forensic capital (server life, CIP, leases not commenced, capital
  commitments) is read by forensic_capital.load_forensic_inputs from the same
  file. Insurers: embedded value / VNB; banks: CET1 ratio (financials.py).

Money in the file is in the report's currency; it is used only when that is
the bundle's reporting currency (then converted at the bundle's FX rate) or
its listing currency. Anything else is skipped and flagged.
"""
from __future__ import annotations

import json
from functools import lru_cache
from pathlib import Path
from typing import Optional

from src.research_ideas.sw46.data_fetch import TickerBundle

_FILE = Path(__file__).resolve().parents[1] / "data" / "hk50_disclosures.json"
_CCY_ALIAS = {"RMB": "CNY", "HK$": "HKD", "US$": "USD"}


@lru_cache(maxsize=1)
def load_disclosures() -> dict:
    try:
        doc = json.loads(_FILE.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return {}
    return {k: v for k, v in doc.items() if not k.startswith("_")}


def record(hk_ticker: str) -> dict:
    rec = load_disclosures().get(hk_ticker) or {}
    return rec if rec.get("available") else {}


def _money(item: Optional[dict], bundle: TickerBundle) -> Optional[float]:
    """Value converted to the listing currency, or None if the currency is
    neither the reporting nor the listing currency."""
    if not item:
        return None
    ccy = _CCY_ALIAS.get(str(item.get("currency") or "").upper(), str(item.get("currency") or "").upper())
    v = float(item["value"])
    if not ccy or ccy == (bundle.reported_currency or "").upper():
        return v * (bundle.fx_rate_applied or 1.0)
    if ccy == (bundle.quote_currency or "").upper():
        return v
    return None


def _fy_year(rec: dict, bundle: TickerBundle) -> Optional[int]:
    fye = str(rec.get("fiscal_year_end") or "")
    if fye[:4].isdigit():
        return int(fye[:4])
    return bundle.years[-1].fiscal_year if bundle.years else None


def apply_award_disclosures(bundle: TickerBundle, rec: dict) -> list[str]:
    """Write filed Omega / Cw / Ce into the bundle years the report covers.
    Returns notes (also used as flags)."""
    vals = (rec or {}).get("values") or {}
    fy = _fy_year(rec, bundle)
    if not vals or fy is None:
        return []
    notes: list[str] = []
    unit = float(rec.get("award_unit_shares") or 1.0)   # ordinary shares per award unit (ADS-unit RSUs)
    by_fy = {y.fiscal_year: y for y in bundle.years}
    for suffix, year in (("", fy), ("_prior", fy - 1)):
        y = by_fy.get(year)
        if y is None:
            continue
        g = lambda k: vals.get(k + suffix)  # noqa: E731
        price = y.avg_share_price
        vest = _money(g("awards_vested_fair_value"), bundle)
        basis = "stated vest value"
        if vest is None and g("awards_vested_shares") and price:
            vest = float(g("awards_vested_shares")["value"]) * unit * price
            basis = "vested shares x average price" + (f" ({unit:g} shares per unit)" if unit != 1.0 else "")
        opt = None
        if g("options_exercised_shares") and g("options_exercised_waep") and price:
            waep_item = g("options_exercised_waep")
            waep = _money({**waep_item, "value": waep_item["value"]}, bundle)
            if waep is not None:
                opt = float(g("options_exercised_shares")["value"]) * max(0.0, price - waep)
        if vest is None and opt is not None and rec.get("options_only"):
            vest, basis = 0.0, "options only (no share awards)"
        if vest is not None:
            y.vest_value_filed = vest
            y.option_intrinsic_filed = opt
            notes.append(f"FY{year} omega filed ({basis})")
        cw_parts = [_money(g(k), bundle) for k in ("withholding_tax_paid", "award_shares_purchased_cash")]
        if any(p is not None for p in cw_parts):
            y.rsu_tax_withholding = sum(p for p in cw_parts if p is not None)
            y.rsu_tax_withholding_estimated = False
            notes.append(f"FY{year} Cw filed")
        ce = _money(g("option_exercise_proceeds"), bundle)
        if ce is not None:
            y.employee_cash_proceeds = ce
            y.employee_cash_proceeds_source = "filed"
            notes.append(f"FY{year} Ce filed")
    return notes
