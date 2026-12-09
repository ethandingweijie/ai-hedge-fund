# Scalability: what exists, what breaks first, the knobs (readiness item 5, 2026-12-09)

Scope: LAUNCH_TODO Engineering items 3 (shared Qwen limiter, global admission and fair queue, batch priority,
diagnostics, load test) and 5 (pre-launch sweep on the batch queue). The investor-workers cap stays at 6
(`PIPELINE_INVESTOR_MAX_WORKERS`; 10 caused 429 storms). It is not touched here.

## Already built (item 3, 2026-11-28 to 12-03)

| Piece | Where |
|---|---|
| Shared, self-tuning Qwen limiter in Redis (AIMD rate, TPM budget, 429 cooldown for every process), with a local-bucket fallback | `src/llm/global_limiter.py`; entry point `qwen_throttle.acquire` |
| Batch reserve on the limiter (`LLM_BATCH_RESERVE` 0.3): `sched:`, `cron:` and `batch:` jobs | `worker._on_job_start` |
| Global admission cap on running analyses (`ANALYSIS_MAX_CONCURRENT` 25, leases, queue position shown) | `app/backend/services/admission.py` |
| Per-user concurrency by plan (1 / 2 / 3) | `billing.CONCURRENT_BY_PLAN`, `rate_limiter.check_limits` |
| Shared FMP budget | `global_limiter.try_acquire_fixed("fmp")` |
| Diagnostics | `/admin/diag` `queue.admission`, `queue.llm_limiter`, `queue.fmp_limiter` |
| In-process capacity simulation (limiter and admission only, no HTTP) | `scripts/load_test_sim.py` |
| Engine-only pre-launch sweep (no LLM) | `scripts/prelaunch_sweep.py` |

## Gaps found, and what breaks first

With one worker replica, the real cap is `WorkerSettings.max_jobs = 10`, not admission's 25: a job only reaches
admission after a worker slot takes it. At ~7.5 min per new run that is about 80 runs/hour.

| Users at once | What happens (before this change) |
|---|---|
| 10 | Fine. All start at once, about 400k TPM of the 2.5M quota. |
| 50 | 40 wait in the **arq queue**, where nothing showed their position (admission only reports once a worker holds the job). The SSE stream **ended with no terminal event after 60 s of silence** (bug 1), so every queued customer lost their progress stream after a minute. |
| 200 | Jobs more than ~40 deep wait over 30 min and expire unclaimed (`ENQUEUE_EXPIRES` 1800). Their dedup slot stayed held for 65 min (bug 2), so anyone else asking for that ticker waited on a run that never starts. |
| any + sweep | arq runs due jobs in score order (enqueue time), so a sweep's jobs ran **before** customers who arrived later. Admission was one first-come line, so batch runs also took slots ahead of customers. |
| launch burst | The learned limiter rate starts at 2 req/s and climbs +0.25 per 20 successes (2 → 8 req/s takes ~480 calls). The state expires after 1 h idle, so a cold burst is throttled far below provider capacity. See the load-test numbers below. |

Bug 1 (`routes/analysis.py`, `_queue_stream_generator`): `asyncio.wait_for(stream.__anext__(), 60)` cancels the read
on timeout. That closes the async generator, so the next read raised `StopAsyncIteration` and the loop broke out
without a `complete` or `error` event. Fixed with one persistent pending read; regression test
`test_stream_survives_silence_longer_than_the_poll`.

Bug 2: a job that expires unclaimed never reaches the worker's `finally` that releases the dedup slot. Fixed: at the
stream's 30-min deadline, a job that never started is removed from the queue, and its slot is freed if this run
still holds it.

Still open:

- **DONE (owner 2026-12-09): the per-user concurrent cap now releases when the run ends.** `check_limits` returns
  a `SlotLease`; the route binds it to the run id (`ratelimit:lease:<run_id>` in Redis, or in-process when the B6
  fallback took the slot), and every terminal path calls `rate_limiter.release_run(run_id)`: worker finally
  (success/failure/cancel), the queue stream's terminal event, never-started queue expiry, the in-process
  pipeline's finally. GETDEL/pop makes it exactly-once. Paths that never start a run (cached, 409, 503, errors)
  free it in the `run_analysis` wrapper; waiters free it when their stream ends. Safety TTL
  `ANALYSIS_SLOT_SAFETY_TTL_S` (default 5700 s) frees a crashed run's slot; 429 now says `Retry-After: 60`.
- **One worker replica = 10 runs.** Beyond ~10 concurrent new runs, waits grow linearly. `WORKER_MAX_JOBS` and more
  replicas are the lever, bounded by Qwen TPM: 25 runs × ~40k TPM ≈ 1M of 2.5M.
- Each SSE stream holds one Redis pub/sub connection (`progress_bus._iter_redis`). Watch the Redis plan's
  connection limit at 200+ streams.
- PG pool is 20 + 10 overflow per process (`database/connection.py`). This was not load-tested here (SQLite locally).
- **Queue-path failure runs the pipeline in the web process.** If anything on the queue path raises with queue mode
  on, the route logs "in-process fallback" and runs the full pipeline inside the web process. That bypasses
  admission, the worker cap and batch priority, and is capped only by a per-process `Semaphore(5)`. Under load,
  every transient error becomes a web-side pipeline. The first harness run showed exactly this. The trigger there
  was local-only (next item), but the fallback is the same in production. Recommend `ANALYSIS_INPROCESS_FALLBACK=off`
  in production once Redis is the norm.
- Local only: the SQLite engine's `SingletonThreadPool` (5 connections) breaks when more than 5 threads hit it.
  `ApiKeyService.get_api_keys_dict` runs under `asyncio.to_thread` on the request session; a 20-user burst raised
  "can't checkout a detached connection fairy" and then killed the web process. Production is PG with a QueuePool,
  but the same `Session` crossing into a worker thread there deserves a look. The harness sizes the SQLite pool.

## Built in this change

| Flag | Default | Effect |
|---|---|---|
| `ANALYSIS_BATCH_PRIORITY` | on | Batch runs wait behind every customer in the admission line (off = one first-come line). |
| `ANALYSIS_BATCH_RESERVE` | 0 | Admission slots batch runs may never take. |
| `ANALYSIS_BATCH_MAX_CONCURRENT` | 0 (none) | Most batch runs holding a slot at once. |
| `ANALYSIS_QUEUE_PRIORITY` | on | Customer jobs (analysis, research, hedge-fund) are scored `QUEUE_INTERACTIVE_BOOST_S` in the past in arq, so they run before system jobs that fell due earlier. |
| `QUEUE_INTERACTIVE_BOOST_S` | 21600 | Size of that boost. |
| `ANALYSIS_QUEUE_SHED_AT` | 0 (off) | A new run gets 503 + Retry-After (before any credit is reserved) while this many customer jobs are due and unclaimed. |
| `ANALYSIS_INPROCESS_FALLBACK` | on | With queue mode on, if starting the queued run fails, `off` answers 503 instead of running the full pipeline inside the web process. |
| `WORKER_MAX_JOBS` | 10 | Concurrent jobs per worker process. |
| `LLM_RATE_GROWTH` | 0 (off) | The limiter's step becomes max(`LLM_RATE_STEP`, rate × growth); still halved on a 429. |
| `LLM_STATE_TTL_S` | 3600 | How long the learned limiter state survives idle. |

Not behind flags (fixes): the SSE silence bug, the queue-position event while waiting for a worker, the abandoned-job
cleanup, and the admission Lua returning "granted" for a blocked batch run.

Diagnostics: `/admin/diag` `queue.admission` now splits customer and batch (`active_batch`, `waiting_interactive`,
`waiting_batch`, `head_wait_s`), and `queue.backlog` has `due_customer`, `due_system`, `deferred` and `shed_at`.

## Local load test

```
.venv/Scripts/python.exe tests/load/run_load.py --levels 10 50 200
.venv/Scripts/python.exe tests/load/run_load.py --levels 20 --batch 30 --env ANALYSIS_QUEUE_PRIORITY=off
```

The test runs the real FastAPI route, arq worker task, admission, dedup and shared limiter. Only the pipeline body
is simulated: N phases × M calls to a mock LLM with a hidden capacity (429 + Retry-After). It uses fakeredis, so no
real LLM, Redis or production. fakeredis's TCP server never delivers pub/sub, so the web reads progress by polling the
run's Redis buffer (≤ 0.25 s delay). `--redis-url redis://127.0.0.1:PORT/0` runs the production pub/sub path against
a local real Redis.

### Results, 2026-12-09 (Windows laptop, after the fixes above)

Setup: 1 worker × 10 jobs, admission cap 25. Each simulated analysis is 3 phases × 4 mock calls × 0.3 s, against a
hidden 20 req/s capacity. "qwait" is POST → the worker's first phase; "total" is POST → `complete`.

| Scenario | Users | Done / err | qwait p50 / p95 | total p50 / p95 | Saw queue position | 429 rate | Learned rate |
|---|---|---|---|---|---|---|---|
| A: defaults | 10 | 10 / 0 | 0.6 / 0.6 s | 35.8 / 45.4 s | 0 | 0.0% | 3.5 req/s |
| A: defaults | 50 | 50 / 0 | 48.5 / 85.1 s | 64.2 / 91.4 s | 40 | 0.0% | 11 |
| A: defaults | 200 | 200 / 0 | 103.1 / 180.7 s | 111.8 / 188.9 s | 185 | 0.1% | 15.75 |
| B: `LLM_RATE_GROWTH=0.25` | 10 | 10 / 0 | 0.6 / 0.6 s | 32.3 / 35.6 s | 0 | 0.0% | 7.6 |
| B | 50 | 50 / 0 | 30.9 / 54.0 s | 41.9 / 63.5 s | 39 | 1.2% | 15.3 |
| B | 200 | 200 / 0 | 108.0 / 203.9 s | 118.0 / 213.5 s | 185 | 1.3% | 19.1 |
| C1: 30 sweep jobs first, customers-first on | 20 | 20 / 0 | 41.5 / 50.0 s | 51.5 / 60.3 s | 20 | 0.9% | 7.8 |
| C2: same, `ANALYSIS_QUEUE_PRIORITY=off` | 20 | 20 / 0 | 63.7 / 70.8 s | 75.8 / 79.8 s | 20 | 1.0% | 9.8 |
| D: hidden 6 req/s, growth on | 50 | 50 / 0 | 99.3 / 178.7 s | 139.3 / 203.5 s | 40 | 1.3% | 4.0 |

Batch progress during the level: C1 finished 12 of 30 sweep jobs; C2 finished all 30 before the customers.

Reading it:

- **No errors at any level** once the fixes were in. Every customer beyond the 10 worker slots saw their place in
  line. Before the stream fix, those customers' streams would have ended silently after 60 s.
- **Worker slots bind first.** Waits grow linearly past 10 users. A simulated run here takes seconds; a real new
  run takes ~7.5 min. At 50 real users the p95 wait is ~4 run-lengths (~30 min, the expiry edge). At 200 it is ~20
  run-lengths (~150 min), well past `ENQUEUE_EXPIRES`. Those customers now get a clean "busy, try again" at 30 min
  instead of a hung stream and a 65-min ticker lock. Real headroom needs more worker replicas or `WORKER_MAX_JOBS`,
  bounded by Qwen TPM (25 runs ≈ 1M of 2.5M), and `ANALYSIS_QUEUE_SHED_AT` to refuse early.
- **The cold limiter is the second bottleneck at 10 to 50 users.** It starts at 2 req/s against a provider that
  allows 20. `LLM_RATE_GROWTH=0.25` cut the 50-user p95 total by 31% (91 s → 64 s) for 1.2% 429s. It gives no gain
  at 200, where worker slots bind.
- **Customers first works.** With 30 sweep jobs queued ahead, customers' p50 wait fell 35% (64 s → 42 s), and the
  sweep yielded (12 of 30 done vs 30 of 30). The remaining wait in C1 is the 10 sweep jobs that already held worker
  slots. That is why the sweep script also caps in-flight batch runs (`--max-inflight`, `ANALYSIS_BATCH_MAX_CONCURRENT`).
- **A tight provider is handled.** With a hidden 6 req/s, the limiter settled at 4.0 req/s with 1.3% 429s and no
  failures.

Older in-process simulation (limiter and admission only): `scripts/load_test_sim.py`.
