"""Versioned database overlay for valuation ROUTING (owner, 2026-12-15: routing learning loop).

A name a user values that has no code pin (TICKER_SECTOR_LOOKUP, CN_PROFILE_PINS) routes on the FMP industry map or
the classifier. When the routing review (src/monitoring/routing_review.py) finds one of the routing lessons firing on
its report, it proposes a route -- (sector, profile, optional sub-cohort) -- as a row in ``routing_overlay_versions``
and a ``routing_update`` proposal in the Owner Console. Accepted, ``sector_profiles.get_wacc_profile_for_ticker`` and
the sub-cohort lookup read it for that ticker; code pins always win. Same lifecycle as the holdco templates:

    status      proposed  -> accepted  (the owner, through the routing_update proposal)
                accepted  -> superseded (a later version was accepted, or a rollback)
                proposed  -> superseded (a newer proposal for the same ticker replaced it before a decision)
                proposed  -> rejected

An accepted row keeps the description tokens it was decided on (``tokens``): the next unpinned name like it is
suggested from that decision (``exemplars``). Accepted rows older than PROMOTE_AFTER_DAYS are listed in the steward
digest for promotion into code, so the repo stays the record.

Reads are cached per process for OVERLAY_TTL_S seconds. Kill switch: ROUTING_OVERLAY=off (pinned off in golden replay
and in the test suite) makes routing read code only.
"""
from __future__ import annotations

import json
import logging
import os
import time
from datetime import datetime, timezone
from typing import Optional

logger = logging.getLogger(__name__)

ENV = "ROUTING_OVERLAY"
OVERLAY_TTL_S = 300.0
_MEM: dict = {}

_DDL = ("CREATE TABLE IF NOT EXISTS routing_overlay_versions (ticker TEXT NOT NULL, version INTEGER NOT NULL, "
        "entry_json TEXT NOT NULL, status TEXT NOT NULL, created_at TEXT NOT NULL, source TEXT, diff_json TEXT, "
        "proposal_id TEXT, candidate_key TEXT, decided_at TEXT, decided_by TEXT, note TEXT, "
        "PRIMARY KEY (ticker, version))")


def enabled() -> bool:
    return os.environ.get(ENV, "on").strip().lower() not in ("0", "off", "false", "no")


def _iso() -> str:
    return datetime.now(timezone.utc).replace(tzinfo=None).isoformat(timespec="seconds")


def _row(r, key, idx):
    try:
        return r[key]
    except Exception:                                      # noqa: BLE001
        return r[idx]


def ensure_table() -> None:
    from src.data import db
    db.ensure_table(_DDL)


def invalidate() -> None:
    _MEM.clear()


def candidate_key(entry: dict) -> str:
    """sector | profile | sub-cohort: the same suggested route for a ticker is one candidate, whatever run raised it."""
    return f"{entry.get('sector') or ''}|{entry.get('profile') or ''}|{entry.get('subcohort') or ''}"


# ── reads ──────────────────────────────────────────────────────────────────

def accepted_overlays() -> dict[str, dict]:
    """{ticker: entry} of the latest ACCEPTED version per ticker (status forced to 'accepted', `_overlay_version`
    set); {} when off, empty or unreadable."""
    if not enabled():
        return {}
    hit = _MEM.get("accepted")
    if hit is not None and time.time() - hit[0] < OVERLAY_TTL_S:
        return hit[1]
    out: dict[str, dict] = {}
    try:
        from src.data import db
        rows = db.query("SELECT ticker, version, entry_json FROM routing_overlay_versions WHERE status = 'accepted' "
                        "ORDER BY ticker, version") or []
        for r in rows:
            try:
                e = json.loads(_row(r, "entry_json", 2) or "null")
            except (TypeError, ValueError):
                continue
            if isinstance(e, dict):
                out[str(_row(r, "ticker", 0)).upper()] = {**e, "status": "accepted",
                                                          "_overlay_version": int(_row(r, "version", 1))}
    except Exception as exc:                               # noqa: BLE001  (no table yet, no database)
        logger.debug("routing overlay read failed: %s", exc)
        out = {}
    _MEM["accepted"] = (time.time(), out)
    return out


_COLS = ("ticker, version, entry_json, status, created_at, source, diff_json, proposal_id, candidate_key, decided_at, "
         "decided_by, note")


def _version_row(r) -> dict:
    cols = [c.strip() for c in _COLS.split(",")]
    d = {c: _row(r, c, i) for i, c in enumerate(cols)}
    for k in ("entry_json", "diff_json"):
        try:
            d[k[:-5]] = json.loads(d.pop(k) or "null")
        except (TypeError, ValueError):
            d[k[:-5]] = None
    return d


def list_versions(ticker: str) -> list[dict]:
    from src.data import db
    ensure_table()
    rows = db.query(f"SELECT {_COLS} FROM routing_overlay_versions WHERE ticker = ? ORDER BY version DESC",
                    [ticker.upper()]) or []
    return [_version_row(r) for r in rows]


def get_version(ticker: str, version: int) -> Optional[dict]:
    from src.data import db
    ensure_table()
    r = db.query_one(f"SELECT {_COLS} FROM routing_overlay_versions WHERE ticker = ? AND version = ?",
                     [ticker.upper(), int(version)])
    return _version_row(r) if r else None


def version_for_proposal(proposal_id: str) -> Optional[dict]:
    from src.data import db
    ensure_table()
    r = db.query_one(f"SELECT {_COLS} FROM routing_overlay_versions WHERE proposal_id = ? ORDER BY version DESC LIMIT 1",
                     [proposal_id])
    return _version_row(r) if r else None


def decided_candidate(ticker: str, key: str) -> Optional[dict]:
    """The version that already carries this candidate (proposed, accepted or rejected), or None."""
    from src.data import db
    ensure_table()
    r = db.query_one(f"SELECT {_COLS} FROM routing_overlay_versions WHERE ticker = ? AND candidate_key = ? "
                     "AND status IN ('proposed', 'accepted', 'rejected') ORDER BY version DESC LIMIT 1",
                     [ticker.upper(), key])
    return _version_row(r) if r else None


# ── writes ─────────────────────────────────────────────────────────────────

def propose(ticker: str, entry: dict, *, source: str, diff: Optional[dict] = None,
            proposal_id: Optional[str] = None) -> int:
    """Record a proposed version; an older still-proposed version for the ticker is superseded. Returns the version."""
    from src.data import db
    ensure_table()
    t = ticker.upper()
    row = db.query_one("SELECT MAX(version) AS v FROM routing_overlay_versions WHERE ticker = ?", [t])
    v = int(_row(row, "v", 0) or 0) + 1 if row else 1
    db.execute("UPDATE routing_overlay_versions SET status = 'superseded', note = ? WHERE ticker = ? AND status = 'proposed'",
               [f"replaced by proposed v{v}", t])
    e = {k: val for k, val in entry.items() if k != "_overlay_version"}
    db.execute("INSERT INTO routing_overlay_versions (ticker, version, entry_json, status, created_at, source, diff_json, "
               "proposal_id, candidate_key) VALUES (?, ?, ?, 'proposed', ?, ?, ?, ?, ?)",
               [t, v, json.dumps(e, ensure_ascii=False, default=str), _iso(), source,
                json.dumps(diff or {}, ensure_ascii=False, default=str), proposal_id, candidate_key(e)])
    return v


def accept(ticker: str, version: int, by: str, note: Optional[str] = None) -> bool:
    """Make `version` the live route: every other accepted version of the ticker is superseded. Also the rollback
    path. False when the version does not exist or was rejected."""
    from src.data import db
    ensure_table()
    t = ticker.upper()
    r = db.query_one("SELECT status FROM routing_overlay_versions WHERE ticker = ? AND version = ?", [t, int(version)])
    if not r or _row(r, "status", 0) == "rejected":
        return False
    db.execute("UPDATE routing_overlay_versions SET status = 'superseded', note = ? WHERE ticker = ? AND status = 'accepted' "
               "AND version <> ?", [f"superseded by v{int(version)} ({by})", t, int(version)])
    db.execute("UPDATE routing_overlay_versions SET status = 'accepted', decided_at = ?, decided_by = ?, note = ? "
               "WHERE ticker = ? AND version = ?", [_iso(), by, note, t, int(version)])
    invalidate()
    return True


def revert_to_baseline(ticker: str, by: str, note: Optional[str] = None) -> int:
    """Rollback to the code route: every accepted version of the ticker is superseded. Returns how many."""
    from src.data import db
    ensure_table()
    n = db.execute("UPDATE routing_overlay_versions SET status = 'superseded', decided_at = ?, decided_by = ?, note = ? "
                   "WHERE ticker = ? AND status = 'accepted'", [_iso(), by, note or "reverted to the code route",
                                                                ticker.upper()])
    invalidate()
    return int(n or 0)


def reject(ticker: str, version: int, by: str, note: Optional[str] = None) -> bool:
    from src.data import db
    ensure_table()
    n = db.execute("UPDATE routing_overlay_versions SET status = 'rejected', decided_at = ?, decided_by = ?, note = ? "
                   "WHERE ticker = ? AND version = ? AND status = 'proposed'", [_iso(), by, note, ticker.upper(),
                                                                                int(version)])
    return bool(n)


# ── engine reads ───────────────────────────────────────────────────────────

def route_for(ticker: str) -> Optional[tuple[str, str]]:
    """(sector, profile) of the ticker's accepted overlay, else None. The profile must still resolve, so a profile
    renamed in code after the acceptance falls back to the normal routing instead of an empty row."""
    e = accepted_overlays().get(str(ticker or "").upper())
    if not e:
        return None
    try:
        from src.data.sector_profiles import INDUSTRY_VALUATION_PROFILES
        if not INDUSTRY_VALUATION_PROFILES.get(e.get("sector") or "", {}).get(e.get("profile") or ""):
            return None
    except Exception:                                      # noqa: BLE001
        return None
    return e["sector"], e["profile"]


def subcohort_for(ticker: str) -> Optional[str]:
    """The accepted overlay's sub-cohort (a SUBCOHORT_BASKETS key), else None."""
    e = accepted_overlays().get(str(ticker or "").upper()) or {}
    sc = e.get("subcohort")
    try:
        from src.data.sector_profiles import SUBCOHORT_BASKETS
        return sc if sc in SUBCOHORT_BASKETS else None
    except Exception:                                      # noqa: BLE001
        return None


def rejections(limit: int = 40) -> list[dict]:
    """Rejected candidates with the owner's note, newest first: counter-examples for the semantic suggester."""
    from src.data import db
    try:
        rows = db.query("SELECT ticker, entry_json, note FROM routing_overlay_versions WHERE status = 'rejected' "
                        "ORDER BY decided_at DESC LIMIT ?", [int(limit)]) or []
    except Exception:                                      # noqa: BLE001
        return []
    out = []
    for r in rows:
        try:
            e = json.loads(_row(r, "entry_json", 1) or "{}")
        except (TypeError, ValueError):
            e = {}
        out.append({"ticker": _row(r, "ticker", 0), "note": _row(r, "note", 2),
                    **{k: e.get(k) for k in ("sector", "profile", "subcohort", "label", "description")}})
    return out


def exemplars() -> list[dict]:
    """Every accepted route with the description tokens it was decided on: the owner's own decisions, which the
    routing review matches the next unpinned name against."""
    return [{"ticker": t, **{k: e.get(k) for k in ("sector", "profile", "subcohort", "label", "market", "tokens",
                                                   "description")}}
            for t, e in accepted_overlays().items() if e.get("tokens")]
