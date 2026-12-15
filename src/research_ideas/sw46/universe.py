"""
src/research_ideas/sw46/universe.py
====================================
Load and cache the SW50 universe (67 names since the 2026-12-12 anchor set; 60 from 2026-12-03),
the AICT tier table, per-ticker overrides, sourced method inputs and the
dated calibration anchors. JSON sources live in src/research_ideas/data/.

Universe rows carry the display ticker (what the published table shows), the
FMP data symbol (TPW -> TPW.AX, LVMH -> MC.PA), the listing currency of the
price, the "General" flag and the capital profile used by the ROIC
freely-deployable-cash rule.
"""
from __future__ import annotations

import json
from functools import lru_cache
from pathlib import Path
from typing import Any, Optional


_DATA_DIR = Path(__file__).resolve().parent.parent / "data"
_ANCHOR_DIR = _DATA_DIR / "sw50_anchors"


@lru_cache(maxsize=1)
def load_universe() -> list[dict[str, Any]]:
    path = _DATA_DIR / "sw46_universe.json"
    with path.open("r", encoding="utf-8") as fh:
        rows = json.load(fh)
    return rows


@lru_cache(maxsize=1)
def load_aict_table() -> dict[str, dict[str, Any]]:
    """ticker -> {tier, ai_ownership, ai_threat, rationale, ...}.

    Accepts the legacy flat form ("MSFT": "Fortress") as well."""
    path = _DATA_DIR / "sw46_aict_tiers.json"
    with path.open("r", encoding="utf-8") as fh:
        data = json.load(fh)
    out: dict[str, dict[str, Any]] = {}
    for k, v in data.items():
        if k.startswith("_"):
            continue
        out[k] = {"tier": v} if isinstance(v, str) else dict(v)
    return out


def load_aict_tiers() -> dict[str, str]:
    """Back-compat: ticker -> tier name."""
    return {k: v.get("tier", "Stone") for k, v in load_aict_table().items()}


@lru_cache(maxsize=1)
def load_overrides() -> dict[str, dict]:
    path = _DATA_DIR / "sw46_overrides.json"
    with path.open("r", encoding="utf-8") as fh:
        data = json.load(fh)
    return {k: v for k, v in data.items() if not k.startswith("_")}


@lru_cache(maxsize=1)
def load_purchase_obligations() -> dict[str, float]:
    """Hand-entered purchase obligations (USD). Used only when SEC
    companyfacts has no filed figure for the ticker."""
    path = _DATA_DIR / "sw46_purchase_obligations.json"
    with path.open("r", encoding="utf-8") as fh:
        data = json.load(fh)
    return {k: float(v) for k, v in data.items() if not k.startswith("_")}


@lru_cache(maxsize=1)
def load_other_expense_inputs() -> dict[str, dict]:
    """Sourced per-ticker inputs for the 'other expense' leg (forensic
    depreciation on undisclosed construction in progress, etc.)."""
    path = _DATA_DIR / "sw50_other_expense.json"
    if not path.exists():
        return {}
    with path.open("r", encoding="utf-8") as fh:
        data = json.load(fh)
    return {k: v for k, v in data.items() if not k.startswith("_")}


def list_anchor_dates() -> list[str]:
    if not _ANCHOR_DIR.exists():
        return []
    return sorted(p.stem for p in _ANCHOR_DIR.glob("*.json"))


@lru_cache(maxsize=8)
def load_anchor_set(as_of: Optional[str] = None) -> dict[str, Any]:
    """The dated published anchor set (latest when as_of is None)."""
    dates = list_anchor_dates()
    if not dates:
        return {"as_of": None, "rows": []}
    key = as_of or dates[-1]
    with (_ANCHOR_DIR / f"{key}.json").open("r", encoding="utf-8") as fh:
        return json.load(fh)


def load_anchors(as_of: Optional[str] = None) -> dict[str, dict[str, Any]]:
    """ticker -> anchor row of the dated set."""
    return {r["ticker"]: r for r in load_anchor_set(as_of).get("rows", [])}


def get_ticker_metadata(ticker: str) -> dict[str, Any]:
    for row in load_universe():
        if row["ticker"] == ticker:
            md = dict(row)
            md.setdefault("fmp_symbol", ticker)
            md.setdefault("currency", "USD")
            md.setdefault("general", False)
            md.setdefault("on_map", False)
            md.setdefault("capital_profile", "standard")
            override = load_overrides().get(ticker, {})
            md.update(override)
            return md
    return {"ticker": ticker, "name": ticker, "fmp_symbol": ticker, "currency": "USD",
            "general": False, "on_map": False, "capital_profile": "standard",
            "tax_rate_normalized": 0.21, "notes": ""}


def list_tickers() -> list[str]:
    return [row["ticker"] for row in load_universe()]
