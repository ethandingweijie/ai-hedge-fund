"""Covered universe loader (owner, 2026-12-03, P0-1).

The fixed list of names the system pre-runs (src/data/covered_universe.json) so any user opens a finished report
instead of waiting for a new run. The builder and the lookup API live in app/backend/services/covered_universe.py;
this module only reads the file, so the filing watcher and the steward can import it without the web stack.
"""
from __future__ import annotations

import json
import threading
from pathlib import Path
from typing import Optional

PATH = Path(__file__).resolve().parent / "covered_universe.json"
_LOCK = threading.Lock()
_CACHE: dict = {"v": None}


def load(path: Optional[Path] = None) -> list[dict]:
    """Every entry, in file order: {ticker, name, market, currency}. Tickers are upper-case and canonical."""
    if path is not None:
        return _read(path)
    with _LOCK:
        if _CACHE["v"] is None:
            _CACHE["v"] = _read(PATH)
        return [dict(e) for e in _CACHE["v"]]


def _read(path: Path) -> list[dict]:
    raw = json.loads(Path(path).read_text(encoding="utf-8"))
    out: list[dict] = []
    seen: set[str] = set()
    for e in raw.get("names") or []:
        t = str(e.get("ticker") or "").strip().upper()
        if not t or t in seen:
            continue
        seen.add(t)
        out.append({"ticker": t, "name": str(e.get("name") or t), "market": str(e.get("market") or ""),
                    "currency": str(e.get("currency") or "USD").upper()})
    return out


def tickers() -> list[str]:
    return [e["ticker"] for e in load()]


def entry(ticker: Optional[str]) -> Optional[dict]:
    """The universe entry for any spelling of the ticker ("9988", "9988.HK", "09988.HK"), or None."""
    t = str(ticker or "").strip().upper()
    if not t:
        return None
    by = {e["ticker"]: e for e in load()}
    if t in by:
        return by[t]
    try:
        from src.tools.ticker_canonical import canonical_ticker
        c = (canonical_ticker(t) or t).upper()
    except Exception:                                      # noqa: BLE001
        c = t
    return by.get(c)


def is_covered(ticker: Optional[str]) -> bool:
    return entry(ticker) is not None
