"""Owner, 2026-12-09: the per-user analysis concurrency slot is RELEASED when the run ends -- success, failure,
cancel, never-started queue expiry -- exactly once, with a safety TTL for a crashed run; the B6 in-process fallback
behaves the same. Runs on fakeredis (+ lupa for the Lua scripts); no network.
"""
import asyncio
import json

import pytest

fakeredis = pytest.importorskip("fakeredis")
pytest.importorskip("lupa")
from fakeredis import aioredis
from fastapi import HTTPException

from app.backend.routes import analysis as A
from app.backend.services import progress_bus, queue_client, redis_client
from app.backend.services import rate_limiter as RL


class _User:
    def __init__(self, uid=7, role="member"):
        self.id = uid
        self.role = role
        self.daily_pipeline_limit = None


@pytest.fixture()
def fr(monkeypatch):
    r = aioredis.FakeRedis(server=fakeredis.FakeServer(), decode_responses=True)

    async def ready(force=False):
        return True

    async def get():
        return r
    monkeypatch.setattr(redis_client, "redis_ready", ready)
    monkeypatch.setattr(redis_client, "get_redis", get)
    monkeypatch.setattr(queue_client, "get_redis", get)
    RL._LOCAL.reset()
    yield r
    RL._LOCAL.reset()


@pytest.fixture()
def redis_down(monkeypatch):
    async def ready(force=False):
        return False
    monkeypatch.setattr(redis_client, "redis_ready", ready)
    RL._LOCAL.reset()
    yield
    RL._LOCAL.reset()


def _take(user=None, limit=1, ttl=5700):
    return RL.check_limits(user=user or _User(), scope="analysis", daily_limit=None, concurrent_limit=limit,
                           slot_ttl_seconds=ttl, retry_after_s=60)


# ── rate_limiter: leases ──────────────────────────────────────────────────────

def test_redis_lease_released_by_run_exactly_once(fr):
    async def go():
        lease = await _take()
        assert lease is not None and lease.backend == "redis"
        with pytest.raises(HTTPException) as ei:
            await _take()                                         # cap 1: second start refused...
        assert ei.value.headers["Retry-After"] == "60"            # ...told to retry soon, not in 95 min
        await RL.bind_run("run-1", lease)
        assert await fr.get("ratelimit:lease:run-1")
        assert await RL.release_run("run-1") is True              # first terminal path frees it
        assert await RL.release_run("run-1") is False             # every later one is a no-op
        assert await fr.zcard(lease.key) == 0
        assert await _take() is not None                          # the user can start again at once
    asyncio.run(go())


def test_local_fallback_lease_behaves_the_same(redis_down):
    async def go():
        lease = await _take()
        assert lease is not None and lease.backend == "local"
        with pytest.raises(HTTPException):
            await _take()
        await RL.bind_run("run-2", lease)
        assert await RL.release_run("run-2") is True
        assert await RL.release_run("run-2") is False
        assert await _take() is not None
    asyncio.run(go())


def test_direct_release_and_unknown_run(fr):
    async def go():
        lease = await _take()
        assert await RL.release(lease) is True
        assert await RL.release(lease) is False
        assert await RL.release(None) is False
        assert await RL.release_run("never-bound") is False
        assert await RL.release_run(None) is False
    asyncio.run(go())


def test_safety_ttl_frees_a_crashed_runs_slot(fr, monkeypatch):
    clock = {"now": 1_000_000.0}

    class _T:
        @staticmethod
        def time():
            return clock["now"]
    monkeypatch.setattr(RL, "time", _T)

    async def go():
        await _take(ttl=600)                                      # never released (worker crashed)
        clock["now"] += 599
        with pytest.raises(HTTPException):
            await _take(ttl=600)
        clock["now"] += 2
        assert await _take(ttl=600) is not None                   # aged out by the safety TTL
    asyncio.run(go())


def test_scopes_that_ignore_the_lease_keep_the_rolling_window(fr):
    async def go():
        lease = await RL.check_limits(user=_User(), scope="research", daily_limit=None, concurrent_limit=1,
                                      slot_ttl_seconds=900)
        assert lease is not None                                  # returned, but nobody has to use it
        with pytest.raises(HTTPException) as ei:
            await RL.check_limits(user=_User(), scope="research", daily_limit=None, concurrent_limit=1,
                                  slot_ttl_seconds=900)
        assert ei.value.headers["Retry-After"] == "900"           # unchanged for those scopes
    asyncio.run(go())


def test_lease_json_roundtrip():
    lease = RL.SlotLease("analysis", 3, "tok", "redis", 5700)
    assert RL.SlotLease.from_json(lease.to_json()) == lease
    assert RL.SlotLease.from_json("not json") is None


def test_analysis_slot_ttl_env(monkeypatch):
    monkeypatch.delenv("ANALYSIS_SLOT_SAFETY_TTL_S", raising=False)
    assert A._analysis_slot_ttl() == 5700
    monkeypatch.setenv("ANALYSIS_SLOT_SAFETY_TTL_S", "60")
    assert A._analysis_slot_ttl() == 300                          # floor
    monkeypatch.setenv("ANALYSIS_SLOT_SAFETY_TTL_S", "x")
    assert A._analysis_slot_ttl() == 5700


# ── route: every path that does not hand the slot to a run frees it ───────────

def _route_with(monkeypatch, behaviour):
    """Drive the real run_analysis wrapper around a stand-in _run_analysis that takes a real slot first."""
    async def fake_impl(body, request, db, box):
        box["lease"] = await _take()
        return await behaviour(box)
    monkeypatch.setattr(A, "_run_analysis", fake_impl)
    return A.run_analysis({"ticker": "AAPL"}, request=None, db=None)


@pytest.mark.parametrize("kind", ["return", "http", "error"])
def test_wrapper_frees_unowned_slot(fr, monkeypatch, kind):
    async def behaviour(box):
        if kind == "http":
            raise HTTPException(status_code=409, detail="busy")
        if kind == "error":
            raise RuntimeError("api key load failed")
        return "cached replay"

    async def go():
        if kind == "return":
            assert await _route_with(monkeypatch, behaviour) == "cached replay"
        else:
            with pytest.raises((HTTPException, RuntimeError)):
                await _route_with(monkeypatch, behaviour)
        assert await _take() is not None                          # slot came back
    asyncio.run(go())


def test_wrapper_leaves_an_owned_slot_to_the_run(fr, monkeypatch):
    async def behaviour(box):
        await RL.bind_run("run-owned", box["lease"])
        box["owned"] = True
        return "streaming"

    async def go():
        await _route_with(monkeypatch, behaviour)
        with pytest.raises(HTTPException):
            await _take()                                         # still held by the running analysis
        assert await RL.release_run("run-owned") is True
    asyncio.run(go())


# ── queue path: runner, waiter, never-started ─────────────────────────────────

def _events(evts):
    def gen(run_id):
        async def g():
            for e in evts:
                yield e
        return g()
    return gen


def test_queue_runner_slot_freed_by_terminal_event_then_worker_is_noop(fr, monkeypatch):
    enq = []

    async def fake_enqueue(**kw):
        enq.append(kw)
    monkeypatch.setattr(queue_client, "enqueue_analysis", fake_enqueue)

    async def go():
        box = {"lease": await _take()}
        resp = await A._start_queue_run("MSFT", "m", 7, {}, lease_box=box)
        assert box.get("owned") is True and enq
        run_id = enq[0]["run_id"]
        assert await fr.get(f"ratelimit:lease:{run_id}")          # parked for whichever process ends the run
        monkeypatch.setattr(progress_bus, "iter_events", _events([
            {"phase": "x", "status": "running", "summary": "s"},
            {"phase": "pipeline_complete", "status": "done", "completed": True, "run_id": run_id}]))
        chunks = [c async for c in resp.body_iterator]
        assert "event: complete" in chunks[-1]
        assert await RL.release_run(run_id) is False              # the worker's finally finds nothing left
        assert await _take() is not None
    asyncio.run(go())


def test_queue_runner_error_event_frees_slot(fr, monkeypatch):
    enq = []

    async def fake_enqueue(**kw):
        enq.append(kw)
    monkeypatch.setattr(queue_client, "enqueue_analysis", fake_enqueue)

    async def go():
        box = {"lease": await _take()}
        resp = await A._start_queue_run("NVDA", "m", 7, {}, lease_box=box)
        run_id = enq[0]["run_id"]
        monkeypatch.setattr(progress_bus, "iter_events", _events([
            {"phase": "pipeline_error", "status": "error", "completed": True, "summary": "boom"}]))
        chunks = [c async for c in resp.body_iterator]
        assert "event: error" in chunks[-1]
        assert await _take() is not None
        assert await RL.release_run(run_id) is False
    asyncio.run(go())


def test_queue_enqueue_failure_leaves_slot_with_caller(fr, monkeypatch):
    async def fail(**kw):
        raise RuntimeError("redis blip")
    monkeypatch.setattr(queue_client, "enqueue_analysis", fail)

    async def go():
        box = {"lease": await _take()}
        assert await A._start_queue_run("AMD", "m", 7, {}, lease_box=box) is None
        assert not box.get("owned")                               # the in-process path / wrapper owns it next
    asyncio.run(go())


def test_queue_waiter_slot_freed_when_its_stream_ends(fr, monkeypatch):
    async def go():
        await fr.set(queue_client.DEDUP_PREFIX + "TSLA", "runner-run")   # someone else's run holds the ticker
        box = {"lease": await _take()}
        monkeypatch.setattr(progress_bus, "iter_events", _events([
            {"phase": "pipeline_complete", "status": "done", "completed": True}]))

        async def no_cache(*a, **k):
            return None
        monkeypatch.setattr(A, "_scoped_cached_run", no_cache)
        monkeypatch.setattr(A.analysis_service, "get_run_meta", lambda rid: None)
        resp = await A._start_queue_run("TSLA", "m", 7, {}, lease_box=box)
        assert box.get("owned") is True
        with pytest.raises(HTTPException):
            await _take()                                         # held while waiting
        [c async for c in resp.body_iterator]
        assert await _take() is not None                          # freed when the wait ended
    asyncio.run(go())


def test_never_started_job_frees_slot_at_deadline(fr, monkeypatch):
    def silent(run_id):
        async def g():
            await asyncio.sleep(3600)
            yield {}
        return g()
    monkeypatch.setattr(progress_bus, "iter_events", silent)
    monkeypatch.setattr(A, "_QUEUE_POSITION_POLL_S", 0.02)
    monkeypatch.setattr(A, "_QUEUE_STREAM_DEADLINE", 0.1)

    async def go():
        lease = await _take()
        await RL.bind_run("r-exp", lease)
        await fr.zadd("arq:queue", {"analysis:r-exp": 1})
        await fr.set(queue_client.DEDUP_PREFIX + "META", "r-exp")
        out = [c async for c in A._queue_stream_generator("r-exp", "META", "m", waiter=False, user_id=7)]
        assert "did not start" in out[-1]
        assert await _take() is not None
    asyncio.run(go())


def test_stream_deadline_on_a_running_job_keeps_the_slot(fr, monkeypatch):
    """The job started (events flowed) but the client stream hit its 30-min cap: the run is still going, so its
    slot stays until the worker ends it."""
    def started_then_silent(run_id):
        async def g():
            yield {"phase": "x", "status": "running", "summary": "s"}
            await asyncio.sleep(3600)
        return g()
    monkeypatch.setattr(progress_bus, "iter_events", started_then_silent)
    monkeypatch.setattr(A, "_QUEUE_STREAM_DEADLINE", 0.0)

    real_wait = asyncio.wait

    async def fast_wait(fs, timeout=None):
        return await real_wait(fs, timeout=min(timeout or 0.05, 0.05))
    monkeypatch.setattr(A.asyncio, "wait", fast_wait)

    async def go():
        lease = await _take()
        await RL.bind_run("r-long", lease)
        out = [c async for c in A._queue_stream_generator("r-long", "ORCL", "m", waiter=False, user_id=7)]
        assert "Timed out waiting for the analysis worker" in out[-1]
        with pytest.raises(HTTPException):
            await _take()
        assert await RL.release_run("r-long") is True             # the worker's finally, later
    asyncio.run(go())


# ── worker: success, failure and cancel all free the slot ─────────────────────

def _patch_bus(monkeypatch):
    from app.backend import worker

    async def noop(*a, **k):
        return None
    monkeypatch.setattr(worker.progress_bus, "publish_event", noop)
    monkeypatch.setattr(worker.progress_bus, "set_phase_event", noop)
    monkeypatch.setattr(worker.progress_bus, "clear_ticker", noop)


@pytest.mark.parametrize("outcome", ["ok", "error", "cancelled"])
def test_worker_frees_slot_on_every_outcome(fr, monkeypatch, outcome):
    from app.backend import worker
    _patch_bus(monkeypatch)

    async def pipeline(ticker, model_name, api_keys, on_phase, user_id=None, run_id=None):
        if outcome == "error":
            raise RuntimeError("kaboom")
        if outcome == "cancelled":
            raise RuntimeError("Analysis cancelled by user")      # how a cancel surfaces from the pipeline
        return run_id, {}
    monkeypatch.setattr("app.backend.services.analysis_service.run_analysis_pipeline", pipeline)

    async def go():
        lease = await _take()
        await RL.bind_run("w-1", lease)
        try:
            await worker.run_analysis_pipeline_task({}, ticker="ibm", model_name="m", api_keys={}, run_id="w-1",
                                                    user_id=7)
        except RuntimeError:
            assert outcome != "ok"
        assert await fr.get("ratelimit:lease:w-1") is None
        assert await _take() is not None
    asyncio.run(go())


# ── in-process path (no queue) ────────────────────────────────────────────────

def test_inprocess_run_frees_slot_when_pipeline_ends(redis_down, monkeypatch):
    """Redis down: the B6 local limiter takes the slot, the in-process pipeline's finally frees it."""
    import types
    user = _User()
    monkeypatch.setattr(A, "_get_user", lambda request, db: user)

    async def no_cache(*a, **k):
        return None
    monkeypatch.setattr(A, "_scoped_cached_run", no_cache)

    async def queue_off():
        return False
    monkeypatch.setattr(queue_client, "queue_mode_enabled", queue_off)
    from app.backend.services import billing
    monkeypatch.setattr(billing, "reserve_run", lambda *a, **k: None)
    monkeypatch.setattr(billing, "concurrent_limit", lambda u: 1)

    class _Keys:
        def __init__(self, db):
            pass

        def get_api_keys_dict(self, uid):
            return {}
    monkeypatch.setattr(A, "ApiKeyService", _Keys)

    async def pipeline(ticker, model_name, api_keys, on_phase, user_id=None, run_id=None):
        return run_id, {}
    monkeypatch.setattr(A.analysis_service, "run_analysis_pipeline", pipeline)

    async def go():
        resp = await A.run_analysis({"ticker": "INTC"}, request=types.SimpleNamespace(headers={}), db=None)
        with pytest.raises(HTTPException):
            await _take(user=user)                                # held while the run is going
        chunks = [c async for c in resp.body_iterator]
        assert "event: complete" in chunks[-1]
        assert await _take(user=user) is not None                 # freed by the pipeline's finally
    asyncio.run(go())
