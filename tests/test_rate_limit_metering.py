"""Go-to-market item 2 — cost and abuse protection (security review 2026-12-09).

B6  the rate limiter failed OPEN: with Redis down or erroring every request was allowed. It now degrades to an
    in-process limiter with the same keys and semantics, surfaces the degraded mode (status() -> /admin/diag), and
    never fails closed.
Metering  ad-hoc Complacency scoring and the Hundred-Q rescore stay open to every plan (test_billing) but each call
    spends LLM money, so each carries a per-user daily cap of its own (env-configurable). Admins / service exempt.
"""
from __future__ import annotations

import asyncio
from types import SimpleNamespace

import pytest
from fastapi import HTTPException

from app.backend.services import rate_limiter as RL
from app.backend.services import redis_client

ALICE = SimpleNamespace(id=7, role="member")
BOB = SimpleNamespace(id=8, role="member")
ADMIN = SimpleNamespace(id=1, role="admin")


@pytest.fixture(autouse=True)
def _clean(monkeypatch):
    RL._LOCAL.reset()
    RL._DEGRADED.update(active=False, since=None, last_at=None, reason=None, fallback_checks=0)
    monkeypatch.setattr(RL, "_FAIL_OPEN_WARNED_AT", 0.0)
    for spec in RL.FEATURE_LIMITS.values():
        monkeypatch.delenv(spec["env"], raising=False)
    yield
    RL._LOCAL.reset()


@pytest.fixture()
def redis_down(monkeypatch):
    async def _ready(force=False):
        return False
    monkeypatch.setattr(redis_client, "redis_ready", _ready)


class _FakeRedis:
    def __init__(self):
        self.counters, self.zsets, self.fail = {}, {}, False

    async def eval(self, script, numkeys, *args):
        if self.fail:
            raise ConnectionError("redis gone")
        key = args[0]
        if "ZADD" in script:
            cutoff, limit, now, token, _ttl = args[1:]
            m = {k: v for k, v in self.zsets.get(key, {}).items() if v > float(cutoff)}
            ok = len(m) < int(limit)
            if ok:
                m[token] = float(now)
            self.zsets[key] = m
            return int(ok)
        self.counters[key] = self.counters.get(key, 0) + 1
        return self.counters[key]


@pytest.fixture()
def fake_redis(monkeypatch):
    fake = _FakeRedis()

    async def _ready(force=False):
        return True

    async def _get():
        return fake
    monkeypatch.setattr(redis_client, "redis_ready", _ready)
    monkeypatch.setattr(redis_client, "get_redis", _get)
    return fake


def _check(user=ALICE, **kw):
    args = dict(user=user, scope="analysis", daily_limit=None, concurrent_limit=None, slot_ttl_seconds=100)
    args.update(kw)
    return asyncio.run(RL.check_limits(**args))


# ---------------------------------------------------------------------------
# (a) B6 — Redis down degrades to the in-process limiter
# ---------------------------------------------------------------------------

def test_redis_down_enforces_daily_cap_in_process(redis_down):
    for _ in range(3):
        _check(daily_limit=3)
    with pytest.raises(HTTPException) as e:
        _check(daily_limit=3)
    assert e.value.status_code == 429 and "Daily" in e.value.detail
    _check(user=BOB, daily_limit=3)                       # keyed per user


def test_redis_down_enforces_concurrency_and_window_rolls(redis_down, monkeypatch):
    clock = {"t": 1_000_000.0}
    monkeypatch.setattr(RL, "time", SimpleNamespace(time=lambda: clock["t"], monotonic=lambda: clock["t"]))
    _check(concurrent_limit=1)
    with pytest.raises(HTTPException) as e:
        _check(concurrent_limit=1)
    assert "concurrent" in e.value.detail
    clock["t"] += 101                                     # slot window (100s) elapsed
    _check(concurrent_limit=1)


def test_local_scopes_are_independent(redis_down):
    _check(scope="complacency_score", daily_limit=1)
    _check(scope="hundred_q_rescore", daily_limit=1)      # different scope, own counter
    with pytest.raises(HTTPException):
        _check(scope="complacency_score", daily_limit=1)


def test_local_daily_counter_resets_on_new_utc_day(redis_down, monkeypatch):
    from datetime import datetime, timezone

    class _DT(datetime):
        fixed = datetime(2026, 12, 9, 23, 59, tzinfo=timezone.utc)

        @classmethod
        def now(cls, tz=None):
            return cls.fixed
    monkeypatch.setattr(RL, "datetime", _DT)
    _check(daily_limit=1)
    with pytest.raises(HTTPException):
        _check(daily_limit=1)
    _DT.fixed = datetime(2026, 12, 10, 0, 1, tzinfo=timezone.utc)
    _check(daily_limit=1)
    assert all(k.endswith(":20261210") for k in RL._LOCAL._counters)   # yesterday's keys pruned


def test_redis_error_mid_check_falls_back_not_open(fake_redis):
    fake_redis.fail = True
    _check(daily_limit=1)
    with pytest.raises(HTTPException):
        _check(daily_limit=1)


def test_redis_ready_raising_falls_back(monkeypatch):
    async def _boom(force=False):
        raise OSError("dns")
    monkeypatch.setattr(redis_client, "redis_ready", _boom)
    _check(daily_limit=1)
    with pytest.raises(HTTPException):
        _check(daily_limit=1)
    assert RL.status()["reason"] == "error: OSError"


def test_exemptions_hold_while_degraded(redis_down):
    for _ in range(5):
        _check(user=ADMIN, daily_limit=0, concurrent_limit=0)
        _check(user=None, daily_limit=0, concurrent_limit=0)   # X-Admin-Secret / scheduler
    assert RL._DEGRADED["fallback_checks"] == 0


def test_never_fails_closed_if_fallback_itself_breaks(redis_down, monkeypatch):
    def _broken(*a, **k):
        raise RuntimeError("bug")
    monkeypatch.setattr(RL._LOCAL, "incr_daily", _broken)
    _check(daily_limit=0)                                  # allowed, logged


def test_degraded_mode_surfaced_and_logged_once(redis_down, caplog):
    assert RL.status()["degraded"] is False
    with caplog.at_level("WARNING", logger=RL.logger.name):
        for _ in range(5):
            _check(daily_limit=100)
    s = RL.status()
    assert s["degraded"] is True and s["mode"] == "in_process_fallback"
    assert s["reason"] == "unavailable" and s["fallback_checks"] == 5 and s["degraded_since"]
    assert sum("in-process fallback" in r.getMessage() for r in caplog.records) == 1


def test_recovery_clears_degraded(monkeypatch):
    state = {"up": False}
    fake = _FakeRedis()

    async def _ready(force=False):
        return state["up"]

    async def _get():
        return fake
    monkeypatch.setattr(redis_client, "redis_ready", _ready)
    monkeypatch.setattr(redis_client, "get_redis", _get)
    _check(daily_limit=10)
    assert RL.status()["degraded"] is True
    state["up"] = True
    _check(daily_limit=10)
    assert RL.status()["degraded"] is False and RL.status()["mode"] == "redis"
    assert fake.counters                                   # Redis path used again


def test_admin_diag_reports_rate_limiter(monkeypatch):
    import inspect
    from app.backend.routes import admin
    assert "rate_limiter" in inspect.getsource(admin.admin_diag)
    assert set(RL.status()) >= {"mode", "degraded", "reason", "feature_daily_limits"}


# ---------------------------------------------------------------------------
# (b) Metering — per-user daily cap per feature
# ---------------------------------------------------------------------------

def test_feature_defaults_and_env_override(monkeypatch):
    assert RL.feature_daily_limit("complacency_score") == 10
    assert RL.feature_daily_limit("hundred_q_rescore") == 10
    monkeypatch.setenv("COMPLACENCY_SCORE_DAILY_LIMIT", "3")
    assert RL.feature_daily_limit("complacency_score") == 3
    monkeypatch.setenv("COMPLACENCY_SCORE_DAILY_LIMIT", "off")
    assert RL.feature_daily_limit("complacency_score") is None
    monkeypatch.setenv("COMPLACENCY_SCORE_DAILY_LIMIT", "-1")
    assert RL.feature_daily_limit("complacency_score") is None
    monkeypatch.setenv("COMPLACENCY_SCORE_DAILY_LIMIT", "0")
    assert RL.feature_daily_limit("complacency_score") == 0
    monkeypatch.setenv("COMPLACENCY_SCORE_DAILY_LIMIT", "lots")
    assert RL.feature_daily_limit("complacency_score") == 10


def test_check_feature_daily_cap(fake_redis, monkeypatch):
    monkeypatch.setenv("HUNDRED_Q_RESCORE_DAILY_LIMIT", "2")
    monkeypatch.setitem(RL.FEATURE_LIMITS["hundred_q_rescore"], "concurrent", None)
    for _ in range(2):
        asyncio.run(RL.check_feature(ALICE, "hundred_q_rescore"))
    with pytest.raises(HTTPException) as e:
        asyncio.run(RL.check_feature(ALICE, "hundred_q_rescore"))
    assert e.value.status_code == 429 and "hundred_q_rescore" in e.value.detail
    assert any(k.startswith("ratelimit:hundred_q_rescore:daily:7:") for k in fake_redis.counters)
    asyncio.run(RL.check_feature(ADMIN, "hundred_q_rescore"))
    asyncio.run(RL.check_feature(None, "hundred_q_rescore"))


def test_hundred_q_rescore_route_is_metered(fake_redis, monkeypatch):
    import sys
    from app.backend.routes import research as R
    calls = []

    class _Res:
        def model_dump(self):
            return {"ok": True}
    fake_runner = SimpleNamespace(score_ticker_full=lambda t, fq: calls.append((t, fq)) or _Res())
    monkeypatch.setitem(sys.modules, "src.research_ideas.hundred_q.runner", fake_runner)
    monkeypatch.setenv("HUNDRED_Q_RESCORE_DAILY_LIMIT", "1")
    assert asyncio.run(R.rescore_hundred_q_ticker("AAPL", False, actor=ALICE)) == {"ok": True}
    with pytest.raises(HTTPException) as e:
        asyncio.run(R.rescore_hundred_q_ticker("AAPL", False, actor=ALICE))
    assert e.value.status_code == 429
    assert len(calls) == 1                                 # the refused call spent nothing
    asyncio.run(R.rescore_hundred_q_ticker("AAPL", True, actor=None))      # service exempt
    asyncio.run(R.rescore_hundred_q_ticker("AAPL", True, actor=ADMIN))     # admin exempt
    assert len(calls) == 3


def test_rescore_route_requires_identity():
    import inspect
    from app.backend.routes import research as R
    from app.backend.routes.deps import require_user_or_service
    sig = inspect.signature(R.rescore_hundred_q_ticker)
    assert sig.parameters["actor"].default.dependency is require_user_or_service


def test_complacency_score_route_is_metered(fake_redis, monkeypatch, tmp_path):
    from src.data import db
    from app.backend.routes import research as R
    from app.backend.services import queue_client
    monkeypatch.delenv("DATABASE_URL", raising=False)
    monkeypatch.setenv("RUN_ARCHIVE_PATH", str(tmp_path / "meter.db"))
    db.close_all_connections()

    async def _off():
        return False
    monkeypatch.setattr(queue_client, "queue_mode_enabled", _off)
    spawned = []
    monkeypatch.setattr(R, "_spawn_background", lambda coro: (spawned.append(1), coro.close()))
    monkeypatch.setenv("COMPLACENCY_SCORE_DAILY_LIMIT", "2")
    try:
        for t in ("AAPL", "MSFT"):
            assert asyncio.run(R.score_complacency_adhoc(t, False, actor=ALICE))["deduped"] is False
        with pytest.raises(HTTPException) as e:
            asyncio.run(R.score_complacency_adhoc("NVDA", False, actor=ALICE))
        assert e.value.status_code == 429 and "complacency_score" in e.value.detail
        assert len(spawned) == 2
        # re-attaching to an in-flight job is free (dedupe precedes metering)
        assert asyncio.run(R.score_complacency_adhoc("AAPL", False, actor=ALICE))["deduped"] is True
        # its own scope: the shared "research" counter is untouched
        assert not any(":research:" in k for k in fake_redis.counters)
    finally:
        db.close_all_connections()


def test_metered_routes_stay_open_to_every_plan():
    """Metering is a daily cap, not a plan gate: neither route carries operator_gate (test_billing invariant)."""
    from app.backend.routes import api_router
    from app.backend.routes.deps import operator_gate
    for r in api_router.routes:
        if r.path in ("/research/ideas/complacency/score/{ticker}", "/research/ideas/hundred-q/{ticker}/rescore"):
            assert not any(getattr(d, "call", None) is operator_gate for d in r.dependant.dependencies)
