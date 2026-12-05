"""In-app notification centre + web push delivery (owner, 2026-12-02).

Who is told what:
  a MATERIAL filing (src/filings/events.py, judged by the filing watcher) on a ticker a user follows -- in their
  watchlist, in their holdings, or with a report they ran -- becomes one notification in that user's centre (the bell).
  It is also pushed to the user's subscribed devices when push is on and the filing meets the user's threshold
  (default: high impact only; medium goes to the bell only).

Each notification links to the user's own latest report on the ticker (reports are private to the account that ran
them), where the "New since this report" line explains it, else to the News page.

Tables (created lazily, no ALTER on existing tables): user_notifications, push_subscriptions, notification_prefs.
Kill switch NOTIFICATIONS=off stops creating notifications; WEB_PUSH=off (or no VAPID keys) stops push only.
"""
from __future__ import annotations

import json
import logging
import os
import uuid
from datetime import datetime, timezone
from typing import Iterable, Optional

logger = logging.getLogger(__name__)

SEV_RANK = {"low": 0, "medium": 1, "high": 2}
PAGE = 50
#: a device that fails this many sends in a row (other than 404/410, which delete it at once) is dropped.
MAX_FAILURES = 5


def enabled() -> bool:
    return os.environ.get("NOTIFICATIONS", "on").strip().lower() not in ("0", "off", "false", "no")


def _now() -> str:
    return datetime.now(timezone.utc).replace(tzinfo=None).isoformat(timespec="seconds")


def _row(r, key, idx):
    try:
        return r[key]
    except Exception:                                      # noqa: BLE001
        return r[idx]


_DDL = [
    "CREATE TABLE IF NOT EXISTS user_notifications (id TEXT PRIMARY KEY, user_id INTEGER NOT NULL, kind TEXT NOT NULL, "
    "ticker TEXT, title TEXT NOT NULL, body TEXT, url TEXT, severity TEXT, dedupe_key TEXT NOT NULL, created_at TEXT NOT NULL, "
    "read_at TEXT, pushed INTEGER NOT NULL DEFAULT 0)",
    "CREATE UNIQUE INDEX IF NOT EXISTS ux_user_notifications_dedupe ON user_notifications(user_id, dedupe_key)",
    "CREATE INDEX IF NOT EXISTS ix_user_notifications_user ON user_notifications(user_id, created_at)",
    "CREATE TABLE IF NOT EXISTS push_subscriptions (endpoint TEXT PRIMARY KEY, user_id INTEGER NOT NULL, p256dh TEXT NOT NULL, "
    "auth TEXT NOT NULL, user_agent TEXT, created_at TEXT NOT NULL, last_ok_at TEXT, failures INTEGER NOT NULL DEFAULT 0)",
    "CREATE INDEX IF NOT EXISTS ix_push_subscriptions_user ON push_subscriptions(user_id)",
    "CREATE TABLE IF NOT EXISTS notification_prefs (user_id INTEGER PRIMARY KEY, push_enabled INTEGER NOT NULL DEFAULT 1, "
    "push_min_severity TEXT NOT NULL DEFAULT 'high', muted_json TEXT NOT NULL DEFAULT '[]', updated_at TEXT)",
]


def ensure_tables() -> None:
    from src.data import db
    for d in _DDL:
        db.ensure_table(d)


# ── the bell ───────────────────────────────────────────────────────────────

_COLS = ("id", "kind", "ticker", "title", "body", "url", "severity", "created_at", "read_at")


def list_for(user_id: int, limit: int = PAGE) -> dict:
    from src.data import db
    ensure_tables()
    rows = db.query(f"SELECT {', '.join(_COLS)} FROM user_notifications WHERE user_id = ? ORDER BY created_at DESC LIMIT ?",
                    [user_id, max(1, min(limit, 200))]) or []
    return {"items": [{c: _row(r, c, i) for i, c in enumerate(_COLS)} for r in rows], "unread": unread_count(user_id)}


def unread_count(user_id: int) -> int:
    from src.data import db
    ensure_tables()
    r = db.query_one("SELECT COUNT(*) AS n FROM user_notifications WHERE user_id = ? AND read_at IS NULL", [user_id])
    return int(_row(r, "n", 0) or 0) if r else 0


def mark_read(user_id: int, ids: Optional[list[str]] = None) -> int:
    from src.data import db
    ensure_tables()
    if ids:
        ids = [str(i) for i in ids][:200]
        return db.execute(f"UPDATE user_notifications SET read_at = ? WHERE user_id = ? AND read_at IS NULL AND id IN "
                          f"({', '.join('?' * len(ids))})", [_now(), user_id, *ids])
    return db.execute("UPDATE user_notifications SET read_at = ? WHERE user_id = ? AND read_at IS NULL", [_now(), user_id])


# ── preferences ────────────────────────────────────────────────────────────

def get_prefs(user_id: int) -> dict:
    from src.data import db
    ensure_tables()
    r = db.query_one("SELECT push_enabled, push_min_severity, muted_json FROM notification_prefs WHERE user_id = ?", [user_id])
    if not r:
        return {"push_enabled": True, "push_min_severity": "high", "muted": []}
    try:
        muted = json.loads(_row(r, "muted_json", 2) or "[]")
    except (TypeError, ValueError):
        muted = []
    return {"push_enabled": bool(_row(r, "push_enabled", 0)), "push_min_severity": _row(r, "push_min_severity", 1) or "high",
            "muted": [str(t).upper() for t in muted][:500]}


def set_prefs(user_id: int, push_enabled: Optional[bool] = None, push_min_severity: Optional[str] = None,
              muted: Optional[Iterable[str]] = None) -> dict:
    from src.data import db
    cur = get_prefs(user_id)
    if push_enabled is not None:
        cur["push_enabled"] = bool(push_enabled)
    if push_min_severity in ("high", "medium"):
        cur["push_min_severity"] = push_min_severity
    if muted is not None:
        cur["muted"] = sorted({str(t).strip().upper() for t in muted if str(t).strip()})[:500]
    db.execute("INSERT INTO notification_prefs (user_id, push_enabled, push_min_severity, muted_json, updated_at) "
               "VALUES (?, ?, ?, ?, ?) ON CONFLICT (user_id) DO UPDATE SET push_enabled = excluded.push_enabled, "
               "push_min_severity = excluded.push_min_severity, muted_json = excluded.muted_json, updated_at = excluded.updated_at",
               [user_id, 1 if cur["push_enabled"] else 0, cur["push_min_severity"], json.dumps(cur["muted"]), _now()])
    return cur


# ── devices ────────────────────────────────────────────────────────────────

def subscribe(user_id: int, endpoint: str, p256dh: str, auth: str, user_agent: Optional[str] = None) -> bool:
    from app.backend.services import web_push
    from src.data import db
    if not (endpoint and p256dh and auth) or not web_push.endpoint_allowed(endpoint):
        return False
    try:
        if len(web_push.b64u_dec(p256dh)) != 65 or len(web_push.b64u_dec(auth)) != 16:
            return False
    except Exception:                                      # noqa: BLE001
        return False
    ensure_tables()
    # An endpoint belongs to one browser profile: a re-subscribe (or another account signing in on it) takes it over.
    db.execute("INSERT INTO push_subscriptions (endpoint, user_id, p256dh, auth, user_agent, created_at, failures) "
               "VALUES (?, ?, ?, ?, ?, ?, 0) ON CONFLICT (endpoint) DO UPDATE SET user_id = excluded.user_id, "
               "p256dh = excluded.p256dh, auth = excluded.auth, user_agent = excluded.user_agent, failures = 0",
               [endpoint, user_id, p256dh, auth, (user_agent or "")[:300], _now()])
    return True


def unsubscribe(user_id: int, endpoint: str) -> int:
    from src.data import db
    ensure_tables()
    return db.execute("DELETE FROM push_subscriptions WHERE user_id = ? AND endpoint = ?", [user_id, endpoint])


def devices(user_id: int) -> list[dict]:
    from src.data import db
    ensure_tables()
    rows = db.query("SELECT endpoint, p256dh, auth, user_agent, created_at, last_ok_at, failures FROM push_subscriptions "
                    "WHERE user_id = ?", [user_id]) or []
    cols = ("endpoint", "p256dh", "auth", "user_agent", "created_at", "last_ok_at", "failures")
    return [{c: _row(r, c, i) for i, c in enumerate(cols)} for r in rows]


def push_to_user(user_id: int, message: dict, urgency: str = "normal", send=None) -> int:
    """Send to every device of the user; prune gone (404/410) and repeatedly failing devices. Returns deliveries."""
    from app.backend.services import web_push
    from src.data import db
    send = send or web_push.send
    ok = 0
    for d in devices(user_id):
        delivered, code = send(d, message, urgency=urgency)
        if delivered:
            ok += 1
            db.execute("UPDATE push_subscriptions SET last_ok_at = ?, failures = 0 WHERE endpoint = ?", [_now(), d["endpoint"]])
        elif code in (404, 410) or (int(d.get("failures") or 0) + 1) >= MAX_FAILURES:
            db.execute("DELETE FROM push_subscriptions WHERE endpoint = ?", [d["endpoint"]])
        elif code is not None:
            db.execute("UPDATE push_subscriptions SET failures = failures + 1 WHERE endpoint = ?", [d["endpoint"]])
    return ok


# ── recipients and fan-out ─────────────────────────────────────────────────

def _canon(t) -> str:
    try:
        from src.tools.ticker_canonical import canonical_ticker
        return (canonical_ticker(str(t)) or str(t)).upper()
    except Exception:                                      # noqa: BLE001
        return str(t or "").upper()


def recipients_for(ticker: str) -> dict[int, dict]:
    """{user_id: {"why": watchlist|holding|report, "run_id": the user's latest own report on the ticker or None}}."""
    from src.data import db
    t = _canon(ticker)
    out: dict[int, dict] = {}
    for why, sql in (("watchlist", "SELECT user_id, ticker FROM watchlist WHERE user_id IS NOT NULL"),
                     ("holding", "SELECT user_id, ticker FROM user_holdings WHERE user_id IS NOT NULL")):
        try:
            for r in db.query(sql) or []:
                if _canon(_row(r, "ticker", 1)) == t:
                    out.setdefault(int(_row(r, "user_id", 0)), {"why": why, "run_id": None})
        except Exception:                                  # noqa: BLE001 -- a missing table is not an error here
            continue
    try:
        rows = db.query("SELECT user_id, run_id, ticker, run_at FROM web_runs WHERE is_checkpoint = 0 AND user_id IS NOT NULL "
                        "AND (ticker = ? OR ticker = ?) ORDER BY run_at DESC", [t, ticker.upper()]) or []
        for r in rows:
            uid = int(_row(r, "user_id", 0))
            rec = out.setdefault(uid, {"why": "report", "run_id": None})
            if rec["run_id"] is None:
                rec["run_id"] = _row(r, "run_id", 1)
    except Exception:                                      # noqa: BLE001
        pass
    return out


def _create(user_id: int, kind: str, ticker: Optional[str], title: str, body: str, url: str, severity: Optional[str],
            dedupe_key: str) -> Optional[str]:
    from src.data import db
    nid = uuid.uuid4().hex
    n = db.execute("INSERT INTO user_notifications (id, user_id, kind, ticker, title, body, url, severity, dedupe_key, created_at) "
                   "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?) ON CONFLICT (user_id, dedupe_key) DO NOTHING",
                   [nid, user_id, kind, ticker, title[:200], (body or "")[:600], url, severity, dedupe_key[:300], _now()])
    return nid if n else None


def filing_title(e: dict) -> str:
    if e.get("kind") == "news":
        # Owner, 2026-12-05: a press-reported event is labelled as one, never as a filing.
        return f"{e['ticker']}: material event (news)" + (" (high impact)" if e.get("severity") == "high" else "")
    form = f" {e.get('form')}" if e.get("form") and len(str(e.get("form"))) <= 12 else ""
    return f"{e['ticker']}: new {e.get('source')}{form} filing" + (" (high impact)" if e.get("severity") == "high" else "")


def fanout_filings(events: list[dict], *, send=None, recipients=recipients_for) -> dict:
    """One notification per (user, material filing); push it when the user's threshold allows."""
    if not enabled():
        return {"enabled": False}
    from app.backend.services import web_push
    ensure_tables()
    created = pushed = 0
    for e in events:
        if not e.get("material"):
            continue
        t = _canon(e.get("ticker"))
        sev = e.get("severity") or "medium"
        for uid, rec in recipients(t).items():
            prefs = get_prefs(uid)
            if t in prefs["muted"]:
                continue
            url = f"/#/report/{rec['run_id']}" if rec.get("run_id") else "/#/news"
            title = filing_title({**e, "ticker": t})
            body = e.get("why") or e.get("title") or ""
            news = e.get("kind") == "news"
            # a news event's id is stable across re-judgements, so a story that grows is announced once per user
            nid = _create(uid, "news_event" if news else "filing", t, title, body, url, sev,
                          f"{'news' if news else 'filing'}:{e.get('event_id')}")
            if not nid:
                continue
            created += 1
            if (web_push.enabled() and prefs["push_enabled"]
                    and SEV_RANK.get(sev, 1) >= SEV_RANK.get(prefs["push_min_severity"], 2)):
                msg = {"title": title, "body": body[:240], "url": url, "tag": f"{'news' if news else 'filing'}-{t}", "id": nid,
                       "note": "Research notice: general information, not personal advice."}
                if push_to_user(uid, msg, urgency="high" if sev == "high" else "normal", send=send):
                    pushed += 1
                    from src.data import db
                    db.execute("UPDATE user_notifications SET pushed = 1 WHERE id = ?", [nid])
    return {"enabled": True, "created": created, "pushed": pushed}


def send_test(user_id: int, send=None) -> dict:
    """A test notification for the caller (bell + their devices)."""
    ensure_tables()
    nid = _create(user_id, "test", None, "Notifications are on", "This is how a new material filing on a company you "
                  "follow will reach you.", "/#/notifications", "low", f"test:{uuid.uuid4().hex}")
    n = push_to_user(user_id, {"title": "Notifications are on", "body": "This is how a new material filing on a company "
                               "you follow will reach you.", "url": "/#/notifications", "tag": "test", "id": nid},
                     send=send) if devices(user_id) else 0
    return {"created": bool(nid), "devices": len(devices(user_id)), "delivered": n}
