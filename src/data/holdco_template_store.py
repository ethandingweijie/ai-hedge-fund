"""Versioned database overlay for the holdco look-through templates (owner, 2026-12-02).

src/data/holdco_sotp_templates.json is the repo BASELINE. A change the steward proposes (a Korean rebuild from DART, a
re-measured holdco discount) is a row in ``holdco_template_versions``, never an edit to that file; the owner accepts
it in the Owner Console, and from then on ``holdco_sotp.template_for()`` returns the latest ACCEPTED version for the
ticker instead of the file's entry.

    status      proposed  -> accepted  (the owner, through the template_update proposal)
                accepted  -> superseded (a later version was accepted, or a rollback re-accepted an earlier one)
                proposed  -> superseded (a newer proposal for the same ticker replaced it before a decision)
                proposed  -> rejected

Rollback = accept an earlier version again (``accept(ticker, version)``); the one it replaces is superseded. Deleting
nothing keeps the history auditable.

Reads are cached per process for OVERLAY_TTL_S seconds (one query loads every accepted version). Kill switch:
HOLDCO_TEMPLATE_OVERLAY=off (pinned off in golden replay and in the test suite) makes template_for() read the file only.
"""
from __future__ import annotations

import json
import logging
import os
import time
from datetime import datetime, timezone
from typing import Optional

logger = logging.getLogger(__name__)

ENV = "HOLDCO_TEMPLATE_OVERLAY"
OVERLAY_TTL_S = 300.0
_MEM: dict = {}

_DDL = ("CREATE TABLE IF NOT EXISTS holdco_template_versions (ticker TEXT NOT NULL, version INTEGER NOT NULL, "
        "template_json TEXT NOT NULL, status TEXT NOT NULL, created_at TEXT NOT NULL, source TEXT, diff_json TEXT, "
        "proposal_id TEXT, decided_at TEXT, decided_by TEXT, note TEXT, PRIMARY KEY (ticker, version))")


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


# ── reads ──────────────────────────────────────────────────────────────────

def accepted_overlays() -> dict[str, dict]:
    """{ticker: template} of the latest ACCEPTED version per ticker; {} when off, empty or unreadable."""
    if not enabled():
        return {}
    hit = _MEM.get("accepted")
    if hit is not None and time.time() - hit[0] < OVERLAY_TTL_S:
        return hit[1]
    out: dict[str, dict] = {}
    try:
        from src.data import db
        rows = db.query("SELECT ticker, version, template_json FROM holdco_template_versions WHERE status = 'accepted' "
                        "ORDER BY ticker, version") or []
        for r in rows:
            try:
                tpl = json.loads(_row(r, "template_json", 2) or "null")
            except (TypeError, ValueError):
                continue
            if isinstance(tpl, dict):
                out[str(_row(r, "ticker", 0)).upper()] = {**tpl, "_overlay_version": int(_row(r, "version", 1))}
    except Exception as exc:                               # noqa: BLE001  (no table yet, no database)
        logger.debug("holdco overlay read failed: %s", exc)
        out = {}
    _MEM["accepted"] = (time.time(), out)
    return out


def _version_row(r) -> dict:
    cols = ("ticker", "version", "template_json", "status", "created_at", "source", "diff_json", "proposal_id",
            "decided_at", "decided_by", "note")
    d = {c: _row(r, c, i) for i, c in enumerate(cols)}
    for k in ("template_json", "diff_json"):
        try:
            d[k[:-5]] = json.loads(d.pop(k) or "null")
        except (TypeError, ValueError):
            d[k[:-5]] = None
    return d


_COLS = "ticker, version, template_json, status, created_at, source, diff_json, proposal_id, decided_at, decided_by, note"


def list_versions(ticker: str) -> list[dict]:
    from src.data import db
    ensure_table()
    rows = db.query(f"SELECT {_COLS} FROM holdco_template_versions WHERE ticker = ? ORDER BY version DESC",
                    [ticker.upper()]) or []
    return [_version_row(r) for r in rows]


def get_version(ticker: str, version: int) -> Optional[dict]:
    from src.data import db
    ensure_table()
    r = db.query_one(f"SELECT {_COLS} FROM holdco_template_versions WHERE ticker = ? AND version = ?",
                     [ticker.upper(), int(version)])
    return _version_row(r) if r else None


def version_for_proposal(proposal_id: str) -> Optional[dict]:
    from src.data import db
    ensure_table()
    r = db.query_one(f"SELECT {_COLS} FROM holdco_template_versions WHERE proposal_id = ? ORDER BY version DESC LIMIT 1",
                     [proposal_id])
    return _version_row(r) if r else None


# ── writes ─────────────────────────────────────────────────────────────────

def propose(ticker: str, template: dict, *, source: str, diff: Optional[dict] = None,
            proposal_id: Optional[str] = None) -> int:
    """Record a proposed version; an older still-proposed version for the ticker is superseded. Returns the version."""
    from src.data import db
    ensure_table()
    t = ticker.upper()
    row = db.query_one("SELECT MAX(version) AS v FROM holdco_template_versions WHERE ticker = ?", [t])
    v = int(_row(row, "v", 0) or 0) + 1 if row else 1
    db.execute("UPDATE holdco_template_versions SET status = 'superseded', note = ? WHERE ticker = ? AND status = 'proposed'",
               [f"replaced by proposed v{v}", t])
    tpl = {k: val for k, val in template.items() if k != "_overlay_version"}
    db.execute("INSERT INTO holdco_template_versions (ticker, version, template_json, status, created_at, source, "
               "diff_json, proposal_id) VALUES (?, ?, ?, 'proposed', ?, ?, ?, ?)",
               [t, v, json.dumps(tpl, ensure_ascii=False, default=str), _iso(), source,
                json.dumps(diff or {}, ensure_ascii=False, default=str), proposal_id])
    return v


def attach_proposal(ticker: str, version: int, proposal_id: str) -> None:
    from src.data import db
    db.execute("UPDATE holdco_template_versions SET proposal_id = ? WHERE ticker = ? AND version = ?",
               [proposal_id, ticker.upper(), int(version)])


def accept(ticker: str, version: int, by: str, note: Optional[str] = None) -> bool:
    """Make `version` the live template: every other accepted version of the ticker is superseded. Also the rollback
    path (accept an earlier, superseded version). False when the version does not exist or was rejected."""
    from src.data import db
    ensure_table()
    t = ticker.upper()
    r = db.query_one("SELECT status FROM holdco_template_versions WHERE ticker = ? AND version = ?", [t, int(version)])
    if not r or _row(r, "status", 0) == "rejected":
        return False
    db.execute("UPDATE holdco_template_versions SET status = 'superseded', note = ? WHERE ticker = ? AND status = 'accepted' "
               "AND version <> ?", [f"superseded by v{int(version)} ({by})", t, int(version)])
    db.execute("UPDATE holdco_template_versions SET status = 'accepted', decided_at = ?, decided_by = ?, note = ? "
               "WHERE ticker = ? AND version = ?", [_iso(), by, note, t, int(version)])
    invalidate()
    return True


def revert_to_baseline(ticker: str, by: str, note: Optional[str] = None) -> int:
    """Rollback to the repo file: every accepted version of the ticker is superseded. Returns how many."""
    from src.data import db
    ensure_table()
    n = db.execute("UPDATE holdco_template_versions SET status = 'superseded', decided_at = ?, decided_by = ?, note = ? "
                   "WHERE ticker = ? AND status = 'accepted'", [_iso(), by, note or "reverted to the repo template",
                                                                ticker.upper()])
    invalidate()
    return int(n or 0)


def reject(ticker: str, version: int, by: str, note: Optional[str] = None) -> bool:
    from src.data import db
    ensure_table()
    n = db.execute("UPDATE holdco_template_versions SET status = 'rejected', decided_at = ?, decided_by = ?, note = ? "
                   "WHERE ticker = ? AND version = ? AND status = 'proposed'", [_iso(), by, note, ticker.upper(), int(version)])
    return bool(n)
