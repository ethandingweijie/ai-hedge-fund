"""
src/research_ideas/hundred_q/universe.py
==========================================
Load the 100-Question screener universe.

JSON source: src/research_ideas/data/hundred_q_universe.json

US pilot (30 curated names) plus China, Singapore, Japan and Korea (owner,
2026-12-07): about 20 names per market, the largest by market cap with at most
four per sector. China is mainland companies whether listed in Hong Kong or in
Shanghai/Shenzhen. A row's `market` is its own field when given, else read off
the exchange suffix.
"""
from __future__ import annotations

import json
import re
from functools import lru_cache
from pathlib import Path
from typing import Any


_DATA_DIR = Path(__file__).resolve().parent.parent / "data"

#: Markets in screen order, with the label the page shows.
MARKETS = {"US": "US", "CN": "China", "SG": "Singapore", "JP": "Japan", "KR": "Korea", "HK": "Hong Kong"}


@lru_cache(maxsize=1)
def load_universe() -> list[dict[str, Any]]:
    path = _DATA_DIR / "hundred_q_universe.json"
    with path.open("r", encoding="utf-8") as fh:
        return json.load(fh)


def list_tickers() -> list[str]:
    return [row["ticker"] for row in load_universe()]


def market_from_suffix(ticker: str) -> str:
    t = (ticker or "").upper()
    if t.endswith((".SS", ".SZ")):
        return "CN"
    if t.endswith(".HK"):
        return "HK"
    if t.endswith(".SI"):
        return "SG"
    if t.endswith(".T"):
        return "JP"
    if t.endswith((".KS", ".KQ")):
        return "KR"
    return "US"


def market_of(ticker: str) -> str:
    """The screen's market for a ticker: the universe row's own `market` (a Hong Kong listing of a mainland
    company is CN), else the exchange suffix."""
    t = (ticker or "").upper()
    for row in load_universe():
        if row["ticker"] == t:
            return row.get("market") or market_from_suffix(t)
    return market_from_suffix(t)


def is_us(ticker: str) -> bool:
    return market_from_suffix(ticker) == "US"


_SUFFIXES = re.compile(
    r"(?:,\s*|\s+)(?:co\.,?\s*ltd\.?|company\s+limited|corporation|corp\.?|holdings?|group|limited|ltd\.?|inc\.?|plc|"
    r"co\.?|\(group\)|n\.v\.)$", re.I)


def search_name(ticker: str) -> str:
    """The company name as a news search would write it: a Hong Kong, Tokyo or Seoul code finds nothing in a
    web search, the name does. Legal suffixes are dropped ("Toyota Motor Corp." -> "Toyota Motor")."""
    meta = get_ticker_metadata(ticker)
    name = str(meta.get("name") or ticker).strip()
    for _ in range(3):
        trimmed = _SUFFIXES.sub("", name).strip(" ,.")
        if trimmed == name or not trimmed:
            break
        name = trimmed
    return name or ticker


def get_ticker_metadata(ticker: str) -> dict[str, Any]:
    ticker = ticker.upper()
    for row in load_universe():
        if row["ticker"] == ticker:
            return {**row, "market": row.get("market") or market_from_suffix(ticker)}
    return {"ticker": ticker, "name": ticker, "sector": None, "industry": None, "market": market_from_suffix(ticker)}
