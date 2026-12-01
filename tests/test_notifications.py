"""Notification centre + web push (owner, 2026-12-02)."""
from __future__ import annotations

import json

import pytest

from src.data import db


@pytest.fixture()
def temp_db(monkeypatch, tmp_path):
    monkeypatch.delenv("DATABASE_URL", raising=False)
    monkeypatch.delenv("NOTIFICATIONS", raising=False)
    monkeypatch.setenv("RUN_ARCHIVE_PATH", str(tmp_path / "run_archive.db"))
    db.close_all_connections()
    yield
    db.close_all_connections()


@pytest.fixture()
def vapid(monkeypatch):
    from app.backend.services import web_push
    pub, priv = web_push.generate_keys()
    monkeypatch.setenv("VAPID_PUBLIC_KEY", pub)
    monkeypatch.setenv("VAPID_PRIVATE_KEY", priv)
    monkeypatch.delenv("WEB_PUSH", raising=False)
    return pub, priv


def _browser_keys():
    """A browser's subscription keys: (private key, p256dh b64u, auth b64u)."""
    import os
    from cryptography.hazmat.primitives.asymmetric import ec
    from cryptography.hazmat.primitives.serialization import Encoding, PublicFormat
    from app.backend.services.web_push import b64u
    k = ec.generate_private_key(ec.SECP256R1())
    return k, b64u(k.public_key().public_bytes(Encoding.X962, PublicFormat.UncompressedPoint)), b64u(os.urandom(16))


def _decrypt(body: bytes, ua_key, auth_b64: str) -> bytes:
    """The browser side of RFC 8291, written independently of the sender."""
    from cryptography.hazmat.primitives import hashes
    from cryptography.hazmat.primitives.asymmetric import ec
    from cryptography.hazmat.primitives.ciphers.aead import AESGCM
    from cryptography.hazmat.primitives.kdf.hkdf import HKDF
    from cryptography.hazmat.primitives.serialization import Encoding, PublicFormat
    from app.backend.services.web_push import b64u_dec
    salt, rs, idlen = body[:16], int.from_bytes(body[16:20], "big"), body[20]
    as_pub = body[21:21 + idlen]
    ct = body[21 + idlen:]
    assert rs == 4096 and idlen == 65
    ua_pub = ua_key.public_key().public_bytes(Encoding.X962, PublicFormat.UncompressedPoint)
    shared = ua_key.exchange(ec.ECDH(), ec.EllipticCurvePublicKey.from_encoded_point(ec.SECP256R1(), as_pub))
    ikm = HKDF(hashes.SHA256(), 32, salt=b64u_dec(auth_b64), info=b"WebPush: info\x00" + ua_pub + as_pub).derive(shared)
    cek = HKDF(hashes.SHA256(), 16, salt=salt, info=b"Content-Encoding: aes128gcm\x00").derive(ikm)
    nonce = HKDF(hashes.SHA256(), 12, salt=salt, info=b"Content-Encoding: nonce\x00").derive(ikm)
    pt = AESGCM(cek).decrypt(nonce, ct, None)
    assert pt.endswith(b"\x02")
    return pt[:-1]


# ── web push ───────────────────────────────────────────────────────────────

def test_encryption_round_trips_through_the_browser_side():
    from app.backend.services import web_push
    k, p256dh, auth = _browser_keys()
    msg = json.dumps({"title": "AAPL: new SEC EDGAR 8-K filing", "body": "Q3 beat"}).encode()
    assert _decrypt(web_push.encrypt(msg, p256dh, auth), k, auth) == msg


def test_vapid_token_verifies_against_the_public_key(vapid):
    import jwt
    from cryptography.hazmat.primitives.asymmetric import ec
    from app.backend.services import web_push
    hdr = web_push.vapid_header("https://fcm.googleapis.com/fcm/send/abc", now=1_800_000_000)
    token = hdr.split("t=")[1].split(",")[0]
    assert hdr.endswith(f"k={vapid[0]}")
    pub = ec.EllipticCurvePublicKey.from_encoded_point(ec.SECP256R1(), web_push.b64u_dec(vapid[0]))
    claims = jwt.decode(token, pub, algorithms=["ES256"], audience="https://fcm.googleapis.com",
                        options={"verify_exp": False})
    assert claims["aud"] == "https://fcm.googleapis.com" and claims["sub"].startswith(("https://", "mailto:"))


@pytest.mark.parametrize("endpoint,ok", [
    ("https://fcm.googleapis.com/fcm/send/x", True), ("https://updates.push.services.mozilla.com/wpush/v2/x", True),
    ("https://web.push.apple.com/QX", True), ("https://wns2-par02p.notify.windows.com/w/?token=x", True),
    ("http://fcm.googleapis.com/x", False), ("https://evil.example.com/x", False), ("https://evilfcm.googleapis.com/x", False),
    ("https://fcm.googleapis.com.evil.com/x", False), ("https://169.254.169.254/latest", False),
])
def test_only_known_push_services_are_contacted(endpoint, ok):
    from app.backend.services import web_push
    assert web_push.endpoint_allowed(endpoint) is ok


def test_send_posts_an_encrypted_body_with_vapid(vapid):
    from app.backend.services import web_push
    k, p256dh, auth = _browser_keys()
    seen = {}

    class R:
        status_code = 201

    def post(url, data, headers):
        seen.update(url=url, data=data, headers=headers)
        return R()

    ok, code = web_push.send({"endpoint": "https://fcm.googleapis.com/fcm/send/abc", "p256dh": p256dh, "auth": auth},
                             {"title": "t"}, post=post, urgency="high")
    assert ok and code == 201 and seen["headers"]["Content-Encoding"] == "aes128gcm" and seen["headers"]["Urgency"] == "high"
    assert json.loads(_decrypt(seen["data"], k, auth)) == {"title": "t"}
    ok2, _ = web_push.send({"endpoint": "https://evil.example.com/x", "p256dh": p256dh, "auth": auth}, {"title": "t"}, post=post)
    assert ok2 is False


def test_push_is_off_without_keys(monkeypatch):
    from app.backend.services import web_push
    monkeypatch.delenv("VAPID_PUBLIC_KEY", raising=False)
    monkeypatch.delenv("VAPID_PRIVATE_KEY", raising=False)
    assert web_push.enabled() is False
    assert web_push.send({"endpoint": "https://fcm.googleapis.com/x", "p256dh": "a", "auth": "b"}, {}) == (False, None)


# ── the centre ─────────────────────────────────────────────────────────────

def _follow(user_ids_watch=(), holds=(), runs=()):
    db.execute("CREATE TABLE IF NOT EXISTS watchlist (id INTEGER, ticker TEXT NOT NULL, added_at TEXT, user_id INTEGER)")
    db.execute("CREATE TABLE IF NOT EXISTS user_holdings (id INTEGER, user_id INTEGER, ticker TEXT)")
    db.execute("CREATE TABLE IF NOT EXISTS web_runs (run_id TEXT, ticker TEXT, run_at TEXT, user_id INTEGER, is_checkpoint INTEGER)")
    for uid, t in user_ids_watch:
        db.execute("INSERT INTO watchlist (ticker, added_at, user_id) VALUES (?, '2026-12-01', ?)", [t, uid])
    for uid, t in holds:
        db.execute("INSERT INTO user_holdings (user_id, ticker) VALUES (?, ?)", [uid, t])
    for uid, t, rid, at in runs:
        db.execute("INSERT INTO web_runs (run_id, ticker, run_at, user_id, is_checkpoint) VALUES (?, ?, ?, ?, 0)", [rid, t, at, uid])


def _event(sev="high", eid="SEC EDGAR:1", ticker="09988.HK", material=True):
    return {"event_id": eid, "ticker": ticker, "source": "HKEXnews", "form": "Inside Information", "title": "PROFIT WARNING",
            "material": material, "severity": sev, "why": "Net profit expected to fall about 40%."}


def test_recipients_cover_watchlist_holdings_and_reports_across_ticker_spellings(temp_db):
    from app.backend.services import notifications as nt
    _follow(user_ids_watch=[(1, "9988.HK")], holds=[(2, "09988.HK")],
            runs=[(3, "09988.HK", "r-old", "2026-11-01T00:00:00"), (3, "09988.HK", "r-new", "2026-11-20T00:00:00"),
                  (4, "AAPL", "r-x", "2026-11-20T00:00:00")])
    rec = nt.recipients_for("9988.HK")
    assert set(rec) == {1, 2, 3} and rec[3]["run_id"] == "r-new" and rec[1]["why"] == "watchlist"


def test_fanout_creates_once_respects_threshold_mute_and_prunes_dead_devices(temp_db, vapid):
    from app.backend.services import notifications as nt
    _follow(user_ids_watch=[(1, "09988.HK"), (2, "09988.HK"), (3, "09988.HK")], runs=[(1, "09988.HK", "r1", "2026-11-20T00:00:00")])
    _k, p256dh, auth = _browser_keys()
    nt.subscribe(1, "https://fcm.googleapis.com/fcm/send/u1", p256dh, auth)
    nt.subscribe(2, "https://fcm.googleapis.com/fcm/send/u2-gone", p256dh, auth)
    nt.set_prefs(3, muted=["09988.HK"])
    sent = []

    def send(d, msg, urgency="normal"):
        sent.append((d["endpoint"], msg, urgency))
        return (False, 410) if d["endpoint"].endswith("gone") else (True, 201)

    r = nt.fanout_filings([_event()], send=send)
    assert r == {"enabled": True, "created": 2, "pushed": 1}        # user 3 muted; user 2's device is gone
    u1 = nt.list_for(1)
    assert u1["unread"] == 1 and u1["items"][0]["url"] == "/#/report/r1" and "high impact" in u1["items"][0]["title"]
    assert nt.list_for(2)["items"][0]["url"] == "/#/news"
    assert nt.devices(2) == []                                       # 410 pruned
    assert sent[0][2] == "high" and "not personal advice" in sent[0][1]["note"]
    assert nt.fanout_filings([_event()], send=send)["created"] == 0  # once per user per filing
    # medium impact: bell only under the default threshold, pushed once the user opts into medium
    sent.clear()
    nt.fanout_filings([_event("medium", "SEC EDGAR:2")], send=send)
    assert sent == [] and nt.unread_count(1) == 2
    nt.set_prefs(1, push_min_severity="medium")
    nt.fanout_filings([_event("medium", "SEC EDGAR:3")], send=send)
    assert len(sent) == 1
    assert nt.fanout_filings([_event(material=False, eid="SEC EDGAR:4")], send=send)["created"] == 0


def test_mark_read_and_kill_switch(temp_db, monkeypatch):
    from app.backend.services import notifications as nt
    _follow(user_ids_watch=[(1, "AAPL")])
    nt.fanout_filings([_event(ticker="AAPL"), _event(eid="x2", ticker="AAPL")], send=lambda *a, **k: (False, None))
    ids = [i["id"] for i in nt.list_for(1)["items"]]
    assert nt.mark_read(1, ids[:1]) == 1 and nt.unread_count(1) == 1
    assert nt.mark_read(2) == 0                                       # another user's read touches nothing
    assert nt.mark_read(1) == 1 and nt.unread_count(1) == 0
    monkeypatch.setenv("NOTIFICATIONS", "off")
    assert nt.fanout_filings([_event(eid="x3", ticker="AAPL")]) == {"enabled": False}


def test_subscribe_rejects_bad_keys_and_foreign_endpoints(temp_db):
    from app.backend.services import notifications as nt
    _k, p256dh, auth = _browser_keys()
    assert nt.subscribe(1, "https://evil.example.com/x", p256dh, auth) is False
    assert nt.subscribe(1, "https://fcm.googleapis.com/x", "AAAA", auth) is False
    assert nt.subscribe(1, "https://fcm.googleapis.com/x", p256dh, auth) is True
    assert nt.subscribe(2, "https://fcm.googleapis.com/x", p256dh, auth) is True    # the browser moved to another account
    assert nt.devices(1) == [] and len(nt.devices(2)) == 1


def test_routes_need_a_signed_in_user():
    from fastapi import FastAPI
    from fastapi.testclient import TestClient
    from app.backend.database.connection import get_db
    from app.backend.routes.notifications import router
    app = FastAPI()
    app.include_router(router, prefix="/notifications")
    app.dependency_overrides[get_db] = lambda: None
    c = TestClient(app)
    for method, path in (("get", "/notifications"), ("get", "/notifications/unread-count"), ("post", "/notifications/push/test")):
        assert getattr(c, method)(path).status_code == 401
