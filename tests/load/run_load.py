"""End-to-end LOCAL load test (readiness item 5). No real LLM, no real Redis, no production anything.

    .venv/Scripts/python.exe tests/load/run_load.py                         # 10, 50, 200 concurrent users
    .venv/Scripts/python.exe tests/load/run_load.py --levels 20 --batch 30   # 30 sweep jobs queued first

What runs (all on 127.0.0.1, ports picked free and never 8000-8004 / 8099):
  * fake Redis   -- fakeredis TcpFakeServer in its own process (Lua via lupa), shared by every process below;
  * mock LLM     -- tests/load/mock_llm.py: OpenAI-shaped, HIDDEN capacity (429 + Retry-After above it);
  * web          -- tests/load/stub_web.py: the real FastAPI app under uvicorn (AUTH_ENFORCED=false, throwaway
                    SQLite, queue mode on). fakeredis's TCP server never delivers pub/sub, so on fakeredis the web reads
                    progress by polling the run's Redis buffer (<= 0.25 s delay); --redis-url <local real Redis> runs
                    the production pub/sub path instead;
  * worker(s)    -- tests/load/stub_worker.py: the real arq worker task, admission, dedup, progress bus and shared
                    limiter, with only the pipeline body simulated (phases x LLM calls against the mock).
Each level: K simulated users POST /analysis/run at once (distinct tickers, so no dedup sharing) and read the SSE
stream to the end. Optional --batch N enqueues N system ("batch:") runs first, the way a sweep would.

Reported per level: completed / errors, p50 / p95 / max of queue wait (POST -> the worker's first phase) and of total
time (POST -> complete), batch jobs finished during the level, the mock's 429 rate and peak concurrency, and what the
limiter learned. A simulated analysis is ~seconds, not ~7 minutes: read the waits as multiples of a run's own time.

Safety: every child gets HTTP(S)_PROXY pointed at a dead local port (any stray outbound call fails fast), blanked
provider keys, no DATABASE_URL, and a REDIS_URL on 127.0.0.1 -- the stub worker refuses to start otherwise.
"""
from __future__ import annotations

import argparse
import asyncio
import json
import os
import secrets
import socket
import statistics
import subprocess
import sys
import tempfile
import time
import uuid
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))
PY = sys.executable
RESERVED_PORTS = set(range(8000, 8005)) | {8099}


def free_port() -> int:
    while True:
        s = socket.socket()
        s.bind(("127.0.0.1", 0))
        p = s.getsockname()[1]
        s.close()
        if p not in RESERVED_PORTS:
            return p


def wait_port(port: int, timeout: float = 120.0) -> None:
    end = time.time() + timeout
    while time.time() < end:
        try:
            with socket.create_connection(("127.0.0.1", port), timeout=1):
                return
        except OSError:
            time.sleep(0.3)
    raise RuntimeError(f"port {port} never opened")


def pct(xs, q):
    if not xs:
        return float("nan")
    xs = sorted(xs)
    return xs[min(len(xs) - 1, int(round(q * (len(xs) - 1))))]


def base_env(redis_port: int, llm_port: int, tmp: Path, a) -> dict:
    env = {k: v for k, v in os.environ.items()
           if not k.endswith("_API_KEY") and k not in ("DATABASE_URL", "REDIS_URL", "PYTEST_CURRENT_TEST")}
    env.update({
        "PYTHONUTF8": "1", "PYTHONUNBUFFERED": "1",
        "REDIS_URL": a.redis_url or f"redis://127.0.0.1:{redis_port}/0",
        "MOCK_LLM_URL": f"http://127.0.0.1:{llm_port}/v1/chat/completions",
        "AUTH_ENFORCED": "false", "JWT_SECRET_KEY": secrets.token_urlsafe(48),
        "DATABASE_PATH": str(tmp / "load.db"), "DISABLE_OLLAMA": "1",
        "HTTP_PROXY": "http://127.0.0.1:9", "HTTPS_PROXY": "http://127.0.0.1:9",
        "http_proxy": "http://127.0.0.1:9", "https_proxy": "http://127.0.0.1:9",
        "NO_PROXY": "127.0.0.1,localhost", "no_proxy": "127.0.0.1,localhost",
        "SIM_PHASES": str(a.phases), "SIM_CALLS_PER_PHASE": str(a.calls), "SIM_CPU_MS": str(a.cpu_ms),
        "WORKER_MAX_JOBS": str(a.max_jobs), "ANALYSIS_MAX_CONCURRENT": str(a.cap),
        "LLM_RATE_START": "2", "LLM_COOLDOWN_S": "1",
        "COVERED_UNIVERSE": "off",
        "LOAD_POLL_PROGRESS": "0" if a.redis_url else "1",
        "ANALYSIS_INPROCESS_FALLBACK": "off",              # a queue-path failure is an error here, never a web run
    })
    for k in ("ANTHROPIC_API_KEY", "DASHSCOPE_API_KEY", "OPENAI_API_KEY", "FMP_API_KEY", "TAVILY_API_KEY"):
        env[k] = ""
    env.update(dict(kv.split("=", 1) for kv in (a.env or [])))
    return env


async def one_user(client, base: str, ticker: str, t0: float, out: list) -> None:
    rec = {"ticker": ticker, "ok": False, "queue_wait": None, "total": None, "error": None, "queued_events": 0}
    start = time.monotonic()
    try:
        async with client.stream("POST", f"{base}/analysis/run", json={"ticker": ticker}) as resp:
            if resp.status_code != 200:
                body = (await resp.aread()).decode(errors="replace")[:160]
                rec["error"] = f"HTTP {resp.status_code}: {body}"
                out.append(rec)
                return
            ev = None
            async for line in resp.aiter_lines():
                if line.startswith("event:"):
                    ev = line[6:].strip()
                elif line.startswith("data:") and ev:
                    try:
                        data = json.loads(line[5:].strip() or "{}")
                    except ValueError:
                        data = {}
                    if ev == "progress":
                        ph = str(data.get("phase") or "")
                        if ph == "pipeline_queued":
                            rec["queued_events"] += 1
                        if ph.startswith("sim_phase") and rec["queue_wait"] is None:
                            rec["queue_wait"] = time.monotonic() - start
                    elif ev in ("complete", "cached"):
                        rec["ok"], rec["total"] = True, time.monotonic() - start
                        break
                    elif ev == "error":
                        rec["error"] = str(data.get("error"))[:160]
                        break
                    ev = None
            else:
                if not rec["ok"] and not rec["error"]:
                    rec["error"] = "stream ended with no terminal event"
    except Exception as exc:                                # noqa: BLE001
        rec["error"] = f"{type(exc).__name__}: {str(exc)[:120]}"
    out.append(rec)


async def enqueue_batch(redis_port: int, n: int, tag: str) -> list[str]:
    """N system runs at batch priority, enqueued straight onto the arq queue the way a sweep does."""
    os.environ["REDIS_URL"] = f"redis://127.0.0.1:{redis_port}/0"
    from arq import create_pool
    from arq.connections import RedisSettings
    pool = await create_pool(RedisSettings(host="127.0.0.1", port=redis_port))
    ids = []
    for i in range(n):
        rid = str(uuid.uuid4())
        await pool.enqueue_job("run_analysis_pipeline_task", ticker=f"B{tag}{i:03d}", model_name="qwen3.8-flash",
                               api_keys={}, user_id=None, run_id=rid, _job_id=f"batch:load:{rid}",
                               _queue_name="arq:queue", _expires=3600)
        ids.append(f"batch:load:{rid}")
    await pool.aclose()
    return ids


async def batch_done(redis_port: int, ids: list[str]) -> int:
    import redis.asyncio as aioredis
    r = aioredis.Redis(host="127.0.0.1", port=redis_port)
    n = 0
    for j in ids:
        if await r.exists(f"arq:result:{j}"):
            n += 1
    await r.aclose()
    return n


async def run_level(k: int, a, ports: dict, level_no: int) -> dict:
    import httpx
    base = f"http://127.0.0.1:{ports['web']}"
    async with httpx.AsyncClient(timeout=httpx.Timeout(None, connect=30), trust_env=False,
                                 limits=httpx.Limits(max_connections=None, max_keepalive_connections=None)) as c:
        await c.post(f"http://127.0.0.1:{ports['llm']}/reset")
        ids = await enqueue_batch(ports["redis"], a.batch, f"{level_no:02d}") if a.batch else []
        if ids:
            await asyncio.sleep(0.5)                       # let the batch claim worker slots first, as a sweep would
        out: list = []
        t0 = time.monotonic()
        await asyncio.gather(*(one_user(c, base, f"LD{level_no:02d}U{i:04d}", t0, out) for i in range(k)))
        wall = time.monotonic() - t0
        llm = (await c.get(f"http://127.0.0.1:{ports['llm']}/stats")).json()
    bdone = await batch_done(ports["redis"], ids) if ids else 0
    learned = None
    try:
        from src.llm import global_limiter as gl
        os.environ["REDIS_URL"] = f"redis://127.0.0.1:{ports['redis']}/0"
        gl._CLIENT.update({"c": None, "down_until": 0.0})
        learned = gl.snapshot("qwen3.8-flash").get("rate_rps")
    except Exception:                                       # noqa: BLE001
        pass
    ok = [r for r in out if r["ok"]]
    qw = [r["queue_wait"] for r in ok if r["queue_wait"] is not None]
    tt = [r["total"] for r in ok]
    errs: dict[str, int] = {}
    for r in out:
        if r["error"]:
            key = r["error"][:70]
            errs[key] = errs.get(key, 0) + 1
    return {"users": k, "completed": len(ok), "errors": sum(errs.values()), "error_kinds": errs,
            "queue_wait_p50": pct(qw, .5), "queue_wait_p95": pct(qw, .95), "queue_wait_max": max(qw) if qw else None,
            "total_p50": pct(tt, .5), "total_p95": pct(tt, .95), "total_max": max(tt) if tt else None,
            "saw_queue_position": sum(1 for r in out if r["queued_events"]),
            "batch_enqueued": len(ids), "batch_done_during_level": bdone, "wall_s": wall,
            "llm_429_rate": llm.get("rate_429"), "llm_ok": llm.get("ok"), "llm_peak_inflight": llm.get("peak_inflight"),
            "learned_rps": learned}


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--levels", type=int, nargs="*", default=[10, 50, 200])
    ap.add_argument("--workers", type=int, default=1, help="worker replicas (processes)")
    ap.add_argument("--max-jobs", type=int, default=10, help="WORKER_MAX_JOBS per replica (prod: 10)")
    ap.add_argument("--cap", type=int, default=25, help="ANALYSIS_MAX_CONCURRENT (prod default 25)")
    ap.add_argument("--capacity-rps", type=float, default=20.0, help="mock LLM hidden capacity, req/s")
    ap.add_argument("--latency", type=float, default=0.3, help="mock LLM seconds per call")
    ap.add_argument("--phases", type=int, default=3)
    ap.add_argument("--calls", type=int, default=4, help="LLM calls per phase")
    ap.add_argument("--cpu-ms", type=float, default=0.0, help="GIL-holding CPU per phase")
    ap.add_argument("--batch", type=int, default=0, help="system (batch:) runs enqueued before each level")
    ap.add_argument("--env", nargs="*", help="extra KEY=VALUE for web + workers (e.g. ANALYSIS_QUEUE_PRIORITY=off)")
    ap.add_argument("--json", default=None, help="write the results here")
    ap.add_argument("--redis-url", default=None,
                    help="a LOCAL real Redis (redis://127.0.0.1:PORT/DB, flushed per run!) instead of fakeredis")
    a = ap.parse_args(argv)

    if a.redis_url and not a.redis_url.startswith("redis://127.0.0.1:"):
        raise SystemExit("--redis-url must be a local Redis on 127.0.0.1")
    ports = {"redis": int(a.redis_url.split(":")[2].split("/")[0]) if a.redis_url else free_port(),
             "llm": free_port(), "web": free_port()}
    tmp = Path(tempfile.mkdtemp(prefix="loadtest_"))
    env = base_env(ports["redis"], ports["llm"], tmp, a)
    logs = {n: open(tmp / f"{n}.log", "w", encoding="utf-8") for n in ("redis", "llm", "web")}
    procs = []
    try:
        if not a.redis_url:
            procs.append(subprocess.Popen([PY, "-c", (
                "from fakeredis import TcpFakeServer; import sys; "
                f"s = TcpFakeServer(('127.0.0.1', {ports['redis']}), server_type='redis'); s.daemon_threads = True; "
                "s.serve_forever()")], env=env, cwd=str(ROOT), stdout=logs["redis"], stderr=subprocess.STDOUT))
        procs.append(subprocess.Popen([PY, str(ROOT / "tests/load/mock_llm.py"), "--port", str(ports["llm"]),
                                       "--capacity-rps", str(a.capacity_rps), "--latency", str(a.latency)],
                                      env=env, cwd=str(ROOT), stdout=logs["llm"], stderr=subprocess.STDOUT))
        wait_port(ports["redis"])
        wait_port(ports["llm"])
        if a.redis_url:
            import redis as _redis
            _redis.Redis.from_url(a.redis_url).flushdb()
        procs.append(subprocess.Popen([PY, str(ROOT / "tests/load/stub_web.py"), "--port", str(ports["web"])],
                                      env=env, cwd=str(ROOT), stdout=logs["web"], stderr=subprocess.STDOUT))
        for i in range(a.workers):
            wl = open(tmp / f"worker{i}.log", "w", encoding="utf-8")
            logs[f"worker{i}"] = wl
            procs.append(subprocess.Popen([PY, str(ROOT / "tests/load/stub_worker.py")], env=env, cwd=str(ROOT),
                                          stdout=wl, stderr=subprocess.STDOUT))
        wait_port(ports["web"], timeout=240)
        time.sleep(3.0)                                    # workers attach to the queue
        print(f"ports {ports}; logs in {tmp}", flush=True)
        print(f"sim: {a.phases} phases x {a.calls} calls x {a.latency}s; mock capacity {a.capacity_rps} req/s; "
              f"{a.workers} worker(s) x {a.max_jobs} jobs; cap {a.cap}; batch {a.batch}; env {a.env or []}\n",
              flush=True)
        hdr = (f"{'users':>5} {'done':>5} {'err':>4} {'qwait p50':>9} {'p95':>7} {'max':>7} {'total p50':>9} "
               f"{'p95':>7} {'max':>7} {'saw pos':>7} {'batch':>9} {'429%':>6} {'learned':>8} {'wall':>6}")
        print(hdr, flush=True)
        results = []
        for n, k in enumerate(a.levels, 1):
            r = asyncio.run(run_level(k, a, ports, n))
            results.append(r)
            f = lambda v: "-" if v is None or v != v else f"{v:.1f}s"          # noqa: E731
            print(f"{r['users']:>5} {r['completed']:>5} {r['errors']:>4} {f(r['queue_wait_p50']):>9} "
                  f"{f(r['queue_wait_p95']):>7} {f(r['queue_wait_max']):>7} {f(r['total_p50']):>9} "
                  f"{f(r['total_p95']):>7} {f(r['total_max']):>7} {r['saw_queue_position']:>7} "
                  f"{r['batch_done_during_level']:>4}/{r['batch_enqueued']:<4} {100 * (r['llm_429_rate'] or 0):>5.1f}% "
                  f"{str(r['learned_rps'] or '-')[:6]:>8} {r['wall_s']:>5.0f}s", flush=True)
            for kind, cnt in r["error_kinds"].items():
                print(f"        {cnt} x {kind}", flush=True)
            dead = [(Path(str(p.args[1])).name[:24], p.returncode) for p in procs if p.poll() is not None]
            if dead:
                print(f"        child process(es) exited: {dead} -- see the logs in {tmp}", flush=True)
                break
            time.sleep(2.0)
        if a.json:
            Path(a.json).write_text(json.dumps({"args": vars(a), "results": results}, indent=1, default=str),
                                    encoding="utf-8")
    finally:
        for p in reversed(procs):
            p.terminate()
        for p in procs:
            try:
                p.wait(timeout=15)
            except subprocess.TimeoutExpired:
                p.kill()
        for f in logs.values():
            f.close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
