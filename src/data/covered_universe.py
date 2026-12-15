"""Covered universe loader (owner, 2026-12-03, P0-1).

The fixed list of names the system pre-runs (src/data/covered_universe.json) so any user opens a finished report
instead of waiting for a new run. The builder and the lookup API live in app/backend/services/covered_universe.py;
this module only reads the file, so the filing watcher and the steward can import it without the web stack.
"""
from __future__ import annotations

import json
import re
import threading
from datetime import date, datetime, timezone
from pathlib import Path
from typing import Optional

PATH = Path(__file__).resolve().parent / "covered_universe.json"
_LOCK = threading.Lock()
_CACHE: dict = {"v": None}


def _today() -> date:
    return datetime.now(timezone.utc).date()


def load(path: Optional[Path] = None, today: Optional[date] = None) -> list[dict]:
    """Every ACTIVE entry, in file order: {ticker, name, market, currency}. Tickers are upper-case and canonical.
    An entry with active_from later than today (UTC) is left out everywhere -- not built, listed or watched -- so a
    batch joins on its date (owner, 2026-12-10)."""
    if path is not None:
        rows = _read(path)
    else:
        with _LOCK:
            if _CACHE["v"] is None:
                _CACHE["v"] = _read(PATH)
            rows = _CACHE["v"]
    day = (today or _today()).isoformat()
    # Owner, 2026-12-15: a held entry is out everywhere until the hold is lifted, whatever its active_from says.
    return [{k: v for k, v in e.items() if k not in ("active_from", "held")} for e in rows
            if not e.get("held") and (e.get("active_from") or "") <= day]


def _read(path: Path) -> list[dict]:
    raw = json.loads(Path(path).read_text(encoding="utf-8"))
    out: list[dict] = []
    seen: set[str] = set()
    for e in raw.get("names") or []:
        t = str(e.get("ticker") or "").strip().upper()
        if not t or t in seen:
            continue
        seen.add(t)
        af = str(e.get("active_from") or "")
        out.append({"ticker": t, "name": str(e.get("name") or t), "market": str(e.get("market") or ""),
                    "currency": str(e.get("currency") or "USD").upper(),
                    "active_from": af if re.fullmatch(r"\d{4}-\d{2}-\d{2}", af) else "",
                    "held": e.get("held") is True})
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
