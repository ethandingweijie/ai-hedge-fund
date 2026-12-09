"""Readiness item 5 (2026-12-09): customers ahead of system work, queue visibility, abandoned-job cleanup, shedding.

Runs without Redis or network: fakeredis (+ lupa for the Lua scripts) stands in for Redis.
"""
import asyncio
import json
import time

import pytest

fakeredis = pytest.importorskip("fakeredis")
pytest.importorskip("lupa")
from fakeredis import aioredis
from fastapi import HTTPException

from app.backend.routes import analysis as A
from app.backend.services import admission as adm
from app.backend.services import progress_bus, queue_client


@pytest.fixture
def r(monkeypatch):
    monkeypatch.setenv("ANALYSIS_MAX_CONCURRENT", "2")
    monkeypatch.setenv("ANALYSIS_ADMISSION", "on")
    for k in ("ANALYSIS_BATCH_PRIORITY", "ANALYSIS_BATCH_RESERVE", "ANALYSIS_BATCH_MAX_CONCURRENT"):
        monkeypatch.delenv(k, raising=False)
    return aioredis.FakeRedis(server=fakeredis.FakeServer())


# ── admission: batch behind customers ─────────────────────────────────────────

def test_batch_waiter_yields_to_later_customer(r):
    async def go():
        assert await adm.acquire("a", redis_client=r, poll_s=0.01)
        assert await adm.acquire("b", redis_client=r, poll_s=0.01)
        batch = asyncio.create_task(adm.acquire("sweep1", redis_client=r, poll_s=0.01, priority="batch"))
        await asyncio.sleep(0.05)
        cust = asyncio.create_task(adm.acquire("cust", redis_client=r, poll_s=0.01))   # arrives AFTER the batch run
        await asyncio.sleep(0.05)
        snap = await adm.snapshot(r)
        assert snap["waiting_interactive"] == 1 and snap["waiting_batch"] == 1
        await adm.release("a", redis_client=r)
        assert await asyncio.wait_for(cust, 1)                    # the customer takes the freed slot
        await asyncio.sleep(0.05)
        assert not batch.done()
        await adm.release("b", redis_client=r)
        assert await asyncio.wait_for(batch, 1)
        snap = await adm.snapshot(r)
        assert snap["active"] == 2 and snap["active_batch"] == 1
        await adm.release("sweep1", redis_client=r)
        assert (await adm.snapshot(r))["active_batch"] == 0
    asyncio.run(go())


def test_batch_priority_off_is_first_come(r, monkeypatch):
    monkeypatch.setenv("ANALYSIS_BATCH_PRIORITY", "off")

    async def go():
        assert await adm.acquire("a", redis_client=r, poll_s=0.01)
        assert await adm.acquire("b", redis_client=r, poll_s=0.01)
        batch = asyncio.create_task(adm.acquire("sweep1", redis_client=r, poll_s=0.01, priority="batch"))
        await asyncio.sleep(0.05)
        cust = asyncio.create_task(adm.acquire("cust", redis_client=r, poll_s=0.01))
        await asyncio.sleep(0.05)
        await adm.release("a", redis_client=r)
        assert await asyncio.wait_for(batch, 1)                   # old behaviour: arrival order
        assert not cust.done()
        cust.cancel()
    asyncio.run(go())


def test_batch_reserve_and_batch_cap(r, monkeypatch):
    monkeypatch.setenv("ANALYSIS_MAX_CONCURRENT", "3")
    monkeypatch.setenv("ANALYSIS_BATCH_RESERVE", "1")

    async def go():
        assert await adm.acquire("s1", redis_client=r, poll_s=0.01, priority="batch")
        assert await adm.acquire("s2", redis_client=r, poll_s=0.01, priority="batch")
        assert await adm.acquire("s3", redis_client=r, poll_s=0.01, priority="batch",
                                 max_wait_s=0.05) is False        # the last slot is the customers'
        assert await adm.acquire("cust", redis_client=r, poll_s=0.01)
        await adm.release("s1", redis_client=r)
        await adm.release("s2", redis_client=r)
        await adm.release("cust", redis_client=r)
        monkeypatch.setenv("ANALYSIS_BATCH_RESERVE", "0")
        monkeypatch.setenv("ANALYSIS_BATCH_MAX_CONCURRENT", "1")
        assert await adm.acquire("s4", redis_client=r, poll_s=0.01, priority="batch")
        assert await adm.acquire("s5", redis_client=r, poll_s=0.01, priority="batch", max_wait_s=0.05) is False
        assert await adm.acquire("cust2", redis_client=r, poll_s=0.01)
    asyncio.run(go())


def test_batch_reserve_never_starves_batch_entirely(monkeypatch):
    monkeypatch.setenv("ANALYSIS_MAX_CONCURRENT", "2")
    monkeypatch.setenv("ANALYSIS_BATCH_RESERVE", "99")
    assert adm.batch_reserve() == 1


# ── arq queue: customers first ────────────────────────────────────────────────

def test_interactive_jobs_are_scored_ahead(monkeypatch):
    monkeypatch.delenv("ANALYSIS_QUEUE_PRIORITY", raising=False)
    monkeypatch.delenv("QUEUE_INTERACTIVE_BOOST_S", raising=False)
    kw = queue_client._interactive_score_kwargs("analysis:abc")
    assert time.time() - kw["_defer_until"].timestamp() == pytest.approx(21600, abs=5)
    assert queue_client._interactive_score_kwargs("batch:covered:abc") == {}
    assert queue_client._interactive_score_kwargs("sched:x") == {}
    monkeypatch.setenv("ANALYSIS_QUEUE_PRIORITY", "off")
    assert queue_client._interactive_score_kwargs("analysis:abc") == {}


def test_enqueue_analysis_passes_score(monkeypatch):
    monkeypatch.delenv("ANALYSIS_QUEUE_PRIORITY", raising=False)
    calls = []

    class Pool:
        async def enqueue_job(self, fn, **kw):
            calls.append(kw)

    async def pool():
        return Pool()
    monkeypatch.setattr(queue_client, "get_arq_pool", pool)

    async def go():
        await queue_client.enqueue_analysis("AAPL", "m", {}, 1, "r1")
        await queue_client.enqueue_analysis("AAPL", "m", {}, None, "r2", job_prefix="batch:covered", defer_s=60)
        await queue_client.enqueue_analysis("AAPL", "m", {}, None, "r3", job_prefix="batch:sweep")
    asyncio.run(go())
    assert calls[0]["_job_id"] == "analysis:r1" and "_defer_until" in calls[0]
    assert calls[1]["_defer_by"] == 60 and "_defer_until" not in calls[1]
    assert "_defer_until" not in calls[2] and "_defer_by" not in calls[2]


def _patch_redis(monkeypatch):
    fr = aioredis.FakeRedis(server=fakeredis.FakeServer(), decode_responses=True)

    async def get():
        return fr
    monkeypatch.setattr(queue_client, "get_redis", get)
    return fr


def test_position_backlog_and_abandon(monkeypatch):
    fr = _patch_redis(monkeypatch)

    async def go():
        now = time.time() * 1000
        await fr.zadd("arq:queue", {"analysis:old": now - 21600_000 - 5, "analysis:new": now - 21600_000,
                                    "batch:sweep:1": now - 1000, "batch:covered:2": now + 600_000})
        await fr.set("arq:job:analysis:new", "x")
        await fr.set(queue_client.DEDUP_PREFIX + "MSFT", "new")
        assert await queue_client.job_position("analysis:new") == 1
        assert await queue_client.job_position("analysis:gone") is None
        b = await queue_client.queue_backlog()
        assert (b["due_customer"], b["due_system"], b["deferred"]) == (2, 1, 1)
        assert await queue_client.abandon_unstarted("analysis:new", "MSFT", "new") is True
        assert await fr.zscore("arq:queue", "analysis:new") is None
        assert await fr.get("arq:job:analysis:new") is None
        assert await fr.get(queue_client.DEDUP_PREFIX + "MSFT") is None
        # someone else's slot is left alone
        await fr.set(queue_client.DEDUP_PREFIX + "MSFT", "other")
        assert await queue_client.abandon_unstarted("analysis:old", "MSFT", "mine") is True
        assert await fr.get(queue_client.DEDUP_PREFIX + "MSFT") == "other"
    asyncio.run(go())


# ── SSE: queue position, abandon at the deadline ──────────────────────────────

def _parse(chunk):
    lines = chunk.strip().split("\n")
    return lines[0].split(":", 1)[1].strip(), json.loads(lines[1].split(":", 1)[1].strip())


def test_stream_shows_queue_position_then_abandons(monkeypatch):
    fr = _patch_redis(monkeypatch)

    def silent(run_id):
        async def gen():
            await asyncio.sleep(3600)
            yield {}
        return gen()
    monkeypatch.setattr(progress_bus, "iter_events", silent)
    monkeypatch.setattr(A, "_QUEUE_POSITION_POLL_S", 0.02)
    monkeypatch.setattr(A, "_QUEUE_STREAM_DEADLINE", 0.15)

    async def go():
        await fr.zadd("arq:queue", {"analysis:other": 1, "analysis:r9": 2})
        await fr.set(queue_client.DEDUP_PREFIX + "NVDA", "r9")
        out = [c async for c in A._queue_stream_generator("r9", "NVDA", "m", waiter=False, user_id=1)]
        state = (await fr.zscore("arq:queue", "analysis:r9"), await fr.get(queue_client.DEDUP_PREFIX + "NVDA"))
        return out, state
    chunks, state = asyncio.run(go())
    assert state == (None, None)                                  # job removed, ticker slot freed
    evs = [_parse(c) for c in chunks]
    queued = [d for n, d in evs if n == "progress" and d.get("phase") == "pipeline_queued"]
    assert queued and queued[0]["queue_position"] == 1
    assert len(queued) == 1                                       # repeated only when the place changes
    assert evs[-1][0] == "error" and "did not start" in evs[-1][1]["error"]


def test_stream_survives_silence_longer_than_the_poll(monkeypatch):
    """Regression: a timed-out read used to close the event iterator, ending the SSE with no terminal event."""
    _patch_redis(monkeypatch)

    def slow(run_id):
        async def gen():
            await asyncio.sleep(0.12)
            yield {"phase": "x", "status": "running", "summary": "s"}
            await asyncio.sleep(0.12)
            yield {"phase": "pipeline_complete", "status": "done", "completed": True, "run_id": run_id}
        return gen()
    monkeypatch.setattr(progress_bus, "iter_events", slow)
    monkeypatch.setattr(A, "_QUEUE_POSITION_POLL_S", 0.02)

    async def go():
        return [c async for c in A._queue_stream_generator("r1", "AAPL", "m", waiter=False, user_id=1)]
    evs = [_parse(c) for c in asyncio.run(go())]
    assert evs[-1][0] == "complete" and evs[-1][1]["run_id"] == "r1"
    assert any(n == "progress" and d.get("phase") == "x" for n, d in evs)


# ── load shedding ─────────────────────────────────────────────────────────────

def test_shed_off_by_default_and_on_when_saturated(monkeypatch):
    monkeypatch.delenv("ANALYSIS_QUEUE_SHED_AT", raising=False)

    async def boom():
        raise AssertionError("must not read the queue when shedding is off")
    monkeypatch.setattr(queue_client, "queue_backlog", boom)
    asyncio.run(A._shed_if_saturated())

    monkeypatch.setenv("ANALYSIS_QUEUE_SHED_AT", "3")

    async def ready():
        return True
    monkeypatch.setattr(queue_client, "queue_mode_enabled", ready)

    def backlog(n):
        async def f():
            return {"due_customer": n}
        return f
    monkeypatch.setattr(queue_client, "queue_backlog", backlog(2))
    asyncio.run(A._shed_if_saturated())
    monkeypatch.setattr(queue_client, "queue_backlog", backlog(3))
    with pytest.raises(HTTPException) as ei:
        asyncio.run(A._shed_if_saturated())
    assert ei.value.status_code == 503 and ei.value.headers["Retry-After"] == "300"


def test_inprocess_fallback_flag(monkeypatch):
    monkeypatch.delenv("ANALYSIS_INPROCESS_FALLBACK", raising=False)
    assert A._inprocess_fallback_enabled() is True                # default: unchanged behaviour
    monkeypatch.setenv("ANALYSIS_INPROCESS_FALLBACK", "off")
    assert A._inprocess_fallback_enabled() is False


# ── worker size ───────────────────────────────────────────────────────────────

def test_worker_max_jobs_env(monkeypatch):
    from app.backend import worker as W
    monkeypatch.delenv("WORKER_MAX_JOBS", raising=False)
    assert W._worker_max_jobs() == 10
    monkeypatch.setenv("WORKER_MAX_JOBS", "4")
    assert W._worker_max_jobs() == 4
    for bad in ("0", "-2", "x"):
        monkeypatch.setenv("WORKER_MAX_JOBS", bad)
        assert W._worker_max_jobs() == 10
