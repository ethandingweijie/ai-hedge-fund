"""Owner review holds (owner, 2026-12-02): the steward's protective tier, first case Singtel.

When a published valuation is found to rest on a defect, the owner can put the ticker Under Review. The hold is
applied on READ (get_run_result), so web, mobile, PDF and Excel agree and no stored run is rewritten: the report
reuses the engine's own withheld state -- no recommendation, "12M target: not published", the hold's reason as the
callout, trade HOLD. It never publishes a number; it only withdraws one.

A hold covers runs made up to its lift: lifting it (after the fixed re-run lands, or when the owner decides) restores
every run as stored. Table `review_holds` (one active row per ticker), created lazily.
"""
from __future__ import annotations

import logging
from datetime import datetime, timezone
from typing import Optional

logger = logging.getLogger(__name__)

_DDL = ("CREATE TABLE IF NOT EXISTS review_holds (ticker TEXT PRIMARY KEY, reason TEXT NOT NULL, created_at TEXT NOT NULL, "
        "created_by TEXT, lifted_at TEXT, lift_note TEXT)")
CODE = "owner_review_hold"


def _now() -> str:
    return datetime.now(timezone.utc).replace(tzinfo=None).isoformat(timespec="seconds")


def _canon(t: str) -> str:
    try:
        from src.tools.ticker_canonical import canonical_ticker
        return (canonical_ticker(t) or t).upper()
    except Exception:                                      # noqa: BLE001
        return (t or "").upper()


def ensure_table() -> None:
    from src.data import db
    db.ensure_table(_DDL)


def place(ticker: str, reason: str, by: str = "owner") -> dict:
    from src.data import db
    ensure_table()
    t = _canon(ticker)
    db.execute("INSERT INTO review_holds (ticker, reason, created_at, created_by, lifted_at, lift_note) VALUES (?, ?, ?, ?, NULL, NULL) "
               "ON CONFLICT (ticker) DO UPDATE SET reason = excluded.reason, created_at = excluded.created_at, "
               "created_by = excluded.created_by, lifted_at = NULL, lift_note = NULL", [t, reason.strip()[:600], _now(), by])
    return {"ticker": t, "reason": reason.strip()[:600], "active": True}


def lift(ticker: str, note: str = "", by: str = "owner") -> bool:
    from src.data import db
    ensure_table()
    return bool(db.execute("UPDATE review_holds SET lifted_at = ?, lift_note = ? WHERE ticker = ? AND lifted_at IS NULL",
                           [_now(), f"{by}: {note}"[:600], _canon(ticker)]))


def active(ticker: str) -> Optional[dict]:
    from src.data import db
    try:
        ensure_table()
        r = db.query_one("SELECT ticker, reason, created_at FROM review_holds WHERE ticker = ? AND lifted_at IS NULL", [_canon(ticker)])
    except Exception as exc:                               # noqa: BLE001
        logger.info("review_holds: read failed: %s", exc)
        return None
    if not r:
        return None
    try:
        return {"ticker": r["ticker"], "reason": r["reason"], "created_at": r["created_at"]}
    except Exception:                                      # noqa: BLE001
        return {"ticker": r[0], "reason": r[1], "created_at": r[2]}


def list_active() -> list[dict]:
    from src.data import db
    ensure_table()
    rows = db.query("SELECT ticker, reason, created_at FROM review_holds WHERE lifted_at IS NULL ORDER BY created_at DESC") or []
    out = []
    for r in rows:
        try:
            out.append({"ticker": r["ticker"], "reason": r["reason"], "created_at": r["created_at"]})
        except Exception:                                  # noqa: BLE001
            out.append({"ticker": r[0], "reason": r[1], "created_at": r[2]})
    return out


def _withhold_view(rv: dict, hold: dict) -> None:
    note = (f"Rating Under Review: {hold['reason']} The 12-month target and rating are withheld until the corrected "
            f"analysis is published.")
    rv.update({"research_rating": "UNRATED", "rating_label": "Under Review", "under_review": True, "trade_action": "HOLD",
               "target_12m": None, "capital_gain_12m": None, "tsr_12m": None, "excess_return_bps": None,
               "intrinsic_value": None, "publication": None, "callout": note, "review_hold": dict(hold)})
    comp = rv.get("compliance") if isinstance(rv.get("compliance"), dict) else {}
    notes = [n for n in (comp.get("notes") or []) if n != note]
    rv["compliance"] = {**comp, "status": "under_review", "notes": [note] + notes}


def attach(payload: dict, hold_for=active) -> dict:
    """Apply any active hold to every ticker's decision and valuation in the payload (both copies the surfaces read)."""
    if not isinstance(payload, dict):
        return payload
    data = payload.get("data") if isinstance(payload.get("data"), dict) else {}
    tickers = set((payload.get("decisions") or {}).keys()) | set((data.get("decisions") or {}).keys()) | set((data.get("dcf_range") or {}).keys())
    for t in tickers:
        hold = hold_for(t)
        if not hold:
            continue
        for decisions in (payload.get("decisions"), data.get("decisions")):
            dec = (decisions or {}).get(t)
            if isinstance(dec, dict):
                if isinstance(dec.get("research_view"), dict):
                    _withhold_view(dec["research_view"], hold)
                dec["action"] = "HOLD"
                dec["price_target"] = None
        dr = (data.get("dcf_range") or {}).get(t)
        if isinstance(dr, dict):
            dr["rating_state"] = {"state": "unrated", "code": CODE, "label": "Under review", "reason": hold["reason"]}
    return payload
