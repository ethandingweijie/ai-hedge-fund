"""Security review B5 (2026-12-09/10): sign-in refuses when the provider's client id is not configured (no skipped
audience check), and only a provider-verified email may sign in to the account that email finds."""
from __future__ import annotations

import asyncio
import time

import pytest
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import rsa
from jose import jwk, jwt

from app.backend.services import auth_service as a

_KEY = rsa.generate_private_key(public_exponent=65537, key_size=2048)
_PEM = _KEY.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8, serialization.NoEncryption())
_PUB = jwk.construct(_KEY.public_key().public_bytes(serialization.Encoding.PEM,
                                                     serialization.PublicFormat.SubjectPublicKeyInfo), "RS256").to_dict()
_PUB.update({"kid": "k1", "use": "sig", "alg": "RS256"})
_PUB = {k: (v.decode() if isinstance(v, bytes) else v) for k, v in _PUB.items()}


def _tok(**claims):
    base = {"iss": "https://accounts.google.com", "aud": "ours", "sub": "1", "email": "a@x.test",
            "email_verified": True, "exp": int(time.time()) + 600}
    base.update(claims)
    return jwt.encode(base, _PEM, algorithm="RS256", headers={"kid": "k1"})


@pytest.fixture()
def keys(monkeypatch):
    async def _certs():
        return {"keys": [_PUB]}
    monkeypatch.setattr(a, "_get_google_certs", _certs)
    monkeypatch.setattr(a, "_get_apple_keys", _certs)


def _run(coro):
    return asyncio.new_event_loop().run_until_complete(coro)


def test_unset_client_ids_refuse_sign_in(monkeypatch, keys):
    monkeypatch.delenv("GOOGLE_CLIENT_ID", raising=False)
    monkeypatch.delenv("APPLE_CLIENT_ID", raising=False)
    with pytest.raises(ValueError, match="not configured"):
        _run(a.verify_google_token(_tok()))
    with pytest.raises(ValueError, match="not configured"):
        _run(a.verify_apple_token(_tok(iss="https://appleid.apple.com")))


def test_google_checks_audience_and_verified_email(monkeypatch, keys):
    monkeypatch.setenv("GOOGLE_CLIENT_ID", "ours")
    assert _run(a.verify_google_token(_tok()))["email"] == "a@x.test"
    with pytest.raises(Exception):
        _run(a.verify_google_token(_tok(aud="another-site")))
    with pytest.raises(ValueError, match="not verified"):
        _run(a.verify_google_token(_tok(email_verified=False)))


def test_apple_checks_audience_and_verified_email(monkeypatch, keys):
    monkeypatch.setenv("APPLE_CLIENT_ID", "ours")
    apple = dict(iss="https://appleid.apple.com")
    assert _run(a.verify_apple_token(_tok(email_verified="true", **apple)))["sub"] == "1"
    with pytest.raises(Exception):
        _run(a.verify_apple_token(_tok(aud="another-app", **apple)))
    with pytest.raises(ValueError, match="not verified"):
        _run(a.verify_apple_token(_tok(email_verified="false", **apple)))
