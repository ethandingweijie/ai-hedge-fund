"""The filing_facts table: filed figures cached by document (owner D6, 2026-12-01).

Railway's disk is wiped on every deploy, so the cache lives in Postgres (sqlite locally, through src.data.db).
A filing never changes -- a correction (訂正, 10-K/A) is a new document with its own key -- so a row never
expires; the phase decides how fresh the newest row for a ticker must be before it fetches again.

New table, created with CREATE TABLE IF NOT EXISTS (no ALTER on an existing table, so no schema_guard entry).
Every read and write is wrapped: a database failure returns None / False and never breaks a run.
"""
from __future__ import annotations

import json
import logging
import threading
from datetime import datetime, timezone
from typing import Optional

logger = logging.getLogger(__name__)

_DDL = """
CREATE TABLE IF NOT EXISTS filing_facts (
    source TEXT NOT NULL,
    doc_id TEXT NOT NULL,
    ticker TEXT NOT NULL,
    period_end TEXT,
    filed_at TEXT,
    fetched_at TEXT NOT NULL,
    payload_json TEXT NOT NULL,
    PRIMARY KEY (source, doc_id)
);
CREATE INDEX IF NOT EXISTS idx_filing_facts_ticker ON filing_facts (ticker, source, fetched_at)
"""

_lock = threading.Lock()
_ensured_for: Optional[str] = None


def _target() -> str:
    from src.data import db
    return "postgres" if db.is_postgres() else db.get_db_path()


def _ensure() -> None:
    """CREATE TABLE IF NOT EXISTS once per database (the sqlite path can change between tests)."""
    global _ensured_for
    tgt = _target()
    if _ensured_for == tgt:
        return
    with _lock:
        if _ensured_for == tgt:
            return
        from src.data import db
        db.execute_script(_DDL)
        _ensured_for = tgt


def save(rec: dict) -> bool:
    """Upsert one record (keyed by source + doc_id). False on any failure or an unkeyed record."""
    try:
        source, doc_id, ticker = rec.get("source"), rec.get("doc_id"), rec.get("ticker")
        if not (source and doc_id and ticker):
            return False
        _ensure()
        from src.data import db
        payload = json.dumps(rec, ensure_ascii=False, default=str)
        now = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
        db.execute(
            "INSERT INTO filing_facts (source, doc_id, ticker, period_end, filed_at, fetched_at, payload_json) "
            "VALUES (?, ?, ?, ?, ?, ?, ?) "
            "ON CONFLICT (source, doc_id) DO UPDATE SET ticker = excluded.ticker, period_end = excluded.period_end, "
            "filed_at = excluded.filed_at, fetched_at = excluded.fetched_at, payload_json = excluded.payload_json",
            [source, str(doc_id), ticker, rec.get("period_end"), rec.get("filed"), now, payload])
        return True
    except Exception as exc:                               # noqa: BLE001
        logger.warning("filing_facts store: save failed: %s", exc)
        return False


def _row_payload(row) -> Optional[dict]:
    try:
        rec = json.loads(row["payload_json"])
        rec["_cached_fetched_at"] = row["fetched_at"]
        return rec
    except Exception:                                      # noqa: BLE001
        return None


def get(source: str, doc_id: str) -> Optional[dict]:
    try:
        _ensure()
        from src.data import db
        row = db.query_one("SELECT payload_json, fetched_at FROM filing_facts WHERE source = ? AND doc_id = ?",
                           [source, str(doc_id)])
        return _row_payload(row) if row else None
    except Exception as exc:                               # noqa: BLE001
        logger.warning("filing_facts store: get failed: %s", exc)
        return None


def latest_for(ticker: str, source: str) -> Optional[dict]:
    """The newest record for a ticker from one source (by period end, then fetch time), or None."""
    try:
        _ensure()
        from src.data import db
        row = db.query_one(
            "SELECT payload_json, fetched_at FROM filing_facts WHERE ticker = ? AND source = ? "
            "ORDER BY period_end DESC, fetched_at DESC LIMIT 1", [ticker, source])
        return _row_payload(row) if row else None
    except Exception as exc:                               # noqa: BLE001
        logger.warning("filing_facts store: latest_for failed: %s", exc)
        return None
