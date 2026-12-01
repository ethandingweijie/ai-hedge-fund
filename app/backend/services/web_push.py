"""Web Push sender (owner, 2026-12-02): RFC 8291 message encryption (aes128gcm) + RFC 8292 VAPID, on the
`cryptography` and `pyjwt` packages already in the lock -- no new dependency.

Keys (Railway, both services): VAPID_PUBLIC_KEY / VAPID_PRIVATE_KEY as base64url (uncompressed P-256 point / raw
32-byte scalar, the format every web-push library prints; scripts/gen_vapid_keys.py makes a pair) and
VAPID_SUBJECT (an https URL or mailto:; defaults to the app's own URL). Without the keys push is off and
`enabled()` says so; the in-app notification centre works regardless.

The server POSTs to the endpoint a browser hands it, so the endpoint host is checked against the known push
services before anything is sent (no request to an arbitrary URL).
"""
from __future__ import annotations

import base64
import json
import logging
import os
import time
from typing import Optional
from urllib.parse import urlparse

logger = logging.getLogger(__name__)

#: Push services the browsers use. Anything else is refused at subscribe time and at send time.
PUSH_HOST_SUFFIXES = ("fcm.googleapis.com", "android.googleapis.com", "updates.push.services.mozilla.com",
                      "push.services.mozilla.com", ".push.apple.com", ".notify.windows.com")
DEFAULT_SUBJECT = "https://ai-hedge-fund-production-7131.up.railway.app"
RECORD_SIZE = 4096


def b64u(b: bytes) -> str:
    return base64.urlsafe_b64encode(b).rstrip(b"=").decode("ascii")


def b64u_dec(s: str) -> bytes:
    s = (s or "").strip()
    return base64.urlsafe_b64decode(s + "=" * (-len(s) % 4))


def keys() -> tuple[Optional[str], Optional[str]]:
    return (os.environ.get("VAPID_PUBLIC_KEY") or "").strip() or None, (os.environ.get("VAPID_PRIVATE_KEY") or "").strip() or None


def enabled() -> bool:
    pub, priv = keys()
    return bool(pub and priv) and os.environ.get("WEB_PUSH", "on").strip().lower() not in ("0", "off", "false", "no")


def endpoint_allowed(endpoint: str) -> bool:
    try:
        u = urlparse(endpoint or "")
    except ValueError:
        return False
    host = (u.hostname or "").lower()
    if u.scheme != "https" or not host:
        return False
    return any(host == s.lstrip(".") or host.endswith("." + s.lstrip(".")) for s in PUSH_HOST_SUFFIXES)


def generate_keys() -> tuple[str, str]:
    """(public, private) base64url -- for scripts/gen_vapid_keys.py and tests."""
    from cryptography.hazmat.primitives.asymmetric import ec
    from cryptography.hazmat.primitives.serialization import Encoding, PublicFormat
    k = ec.generate_private_key(ec.SECP256R1())
    pub = k.public_key().public_bytes(Encoding.X962, PublicFormat.UncompressedPoint)
    priv = k.private_numbers().private_value.to_bytes(32, "big")
    return b64u(pub), b64u(priv)


def encrypt(payload: bytes, p256dh: str, auth: str, *, _as_key=None, _salt: Optional[bytes] = None) -> bytes:
    """RFC 8291 aes128gcm body: salt(16) | rs(4) | idlen(1) | keyid(65, the server's ephemeral public key) | ciphertext."""
    from cryptography.hazmat.primitives import hashes
    from cryptography.hazmat.primitives.asymmetric import ec
    from cryptography.hazmat.primitives.ciphers.aead import AESGCM
    from cryptography.hazmat.primitives.kdf.hkdf import HKDF
    from cryptography.hazmat.primitives.serialization import Encoding, PublicFormat

    ua_pub = b64u_dec(p256dh)
    auth_secret = b64u_dec(auth)
    as_key = _as_key or ec.generate_private_key(ec.SECP256R1())
    as_pub = as_key.public_key().public_bytes(Encoding.X962, PublicFormat.UncompressedPoint)
    shared = as_key.exchange(ec.ECDH(), ec.EllipticCurvePublicKey.from_encoded_point(ec.SECP256R1(), ua_pub))
    ikm = HKDF(hashes.SHA256(), 32, salt=auth_secret, info=b"WebPush: info\x00" + ua_pub + as_pub).derive(shared)
    salt = _salt or os.urandom(16)
    cek = HKDF(hashes.SHA256(), 16, salt=salt, info=b"Content-Encoding: aes128gcm\x00").derive(ikm)
    nonce = HKDF(hashes.SHA256(), 12, salt=salt, info=b"Content-Encoding: nonce\x00").derive(ikm)
    if len(payload) > RECORD_SIZE - 17 - 86:
        raise ValueError("push payload too large")
    ct = AESGCM(cek).encrypt(nonce, payload + b"\x02", None)          # 0x02: last (only) record, no padding
    return salt + RECORD_SIZE.to_bytes(4, "big") + bytes([len(as_pub)]) + as_pub + ct


def vapid_header(endpoint: str, now: Optional[float] = None) -> str:
    """`vapid t=<ES256 JWT>, k=<public key>` for the endpoint's origin, valid 12 hours."""
    import jwt
    from cryptography.hazmat.primitives.asymmetric import ec
    pub, priv = keys()
    d = int.from_bytes(b64u_dec(priv), "big")
    key = ec.derive_private_key(d, ec.SECP256R1())
    u = urlparse(endpoint)
    claims = {"aud": f"{u.scheme}://{u.netloc}", "exp": int((now or time.time()) + 12 * 3600),
              "sub": os.environ.get("VAPID_SUBJECT") or DEFAULT_SUBJECT}
    token = jwt.encode(claims, key, algorithm="ES256")
    return f"vapid t={token}, k={pub}"


def send(sub: dict, message: dict, *, urgency: str = "normal", ttl: int = 86400, post=None) -> tuple[bool, Optional[int]]:
    """(delivered, http status). status 404/410 means the subscription is gone and should be deleted."""
    if not enabled():
        return False, None
    endpoint = sub.get("endpoint") or ""
    if not endpoint_allowed(endpoint):
        logger.warning("web_push: refused endpoint host %s", urlparse(endpoint).hostname)
        return False, None
    try:
        body = encrypt(json.dumps(message, ensure_ascii=False).encode("utf-8"), sub["p256dh"], sub["auth"])
        headers = {"TTL": str(ttl), "Content-Encoding": "aes128gcm", "Content-Type": "application/octet-stream",
                   "Urgency": urgency, "Authorization": vapid_header(endpoint)}
        if post is None:
            import requests
            post = lambda url, data, headers: requests.post(url, data=data, headers=headers, timeout=15)  # noqa: E731
        r = post(endpoint, body, headers)
        code = getattr(r, "status_code", None)
        return bool(code and 200 <= code < 300), code
    except Exception as exc:                               # noqa: BLE001
        logger.info("web_push: send failed: %s", exc)
        return False, None
