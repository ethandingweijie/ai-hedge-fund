"""arq worker for the local load test (readiness item 5): the REAL worker task, admission, dedup release, progress
bus and shared LLM limiter -- with only the analysis pipeline body replaced by a simulation that calls the mock LLM.

Started by tests/load/run_load.py; reads its knobs from the environment:
  REDIS_URL             the harness's fake Redis (never a real deployment)
  MOCK_LLM_URL          http://127.0.0.1:<port>/v1/chat/completions (tests/load/mock_llm.py)
  SIM_PHASES            phases per simulated analysis (default 6)
  SIM_CALLS_PER_PHASE   LLM calls per phase, made two at a time like the pipeline's parallel legs (default 4)
  SIM_CPU_MS            pure-Python CPU per phase, holding the GIL like the valuation engine (default 0)
  WORKER_MAX_JOBS       concurrent jobs in this worker (app/backend/worker.py; default 10)
"""
from __future__ import annotations

import asyncio
import os
import sys
import threading
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))

MODEL = "qwen3.8-flash"            # the limiter's TPM budget applies, as in production


def _guard_env() -> None:
    url = os.environ.get("REDIS_URL", "")
    if not url.startswith("redis://127.0.0.1:"):
        raise SystemExit(f"stub_worker: REDIS_URL must be the harness's local fake Redis, got {url[:30]!r}")
    if not os.environ.get("MOCK_LLM_URL", "").startswith("http://127.0.0.1:"):
        raise SystemExit("stub_worker: MOCK_LLM_URL must point at the local mock")


def _llm_call(session, url: str) -> bool:
    """One mock LLM call through the shared limiter, retrying on 429 exactly as the pipeline's callers do."""
    from src.llm import global_limiter as gl
    from src.research_ideas.complacency import qwen_throttle
    for _ in range(30):
        qwen_throttle.acquire(weight=1.0, model=MODEL)
        resp = session.post(url, json={"model": MODEL, "messages": [{"role": "user", "content": "json"}]}, timeout=60)
        if resp.status_code == 429:
            ra = float(resp.headers.get("Retry-After") or 1)
            gl.feedback(MODEL, 429, 0, retry_after_s=ra)
            qwen_throttle.report_429(ra)                   # the local fallback bucket learns too
            continue
        resp.raise_for_status()
        gl.feedback(MODEL, 200, float((resp.json().get("usage") or {}).get("total_tokens") or 0))
        return True
    return False


def _phase_work(url: str, calls: int, cpu_ms: float) -> int:
    import requests
    failed = []
    with requests.Session() as s:
        s.trust_env = False                                 # straight to 127.0.0.1, never via a proxy

        def leg(n):
            for _ in range(n):
                if not _llm_call(s, url):
                    failed.append(1)
        legs = [threading.Thread(target=leg, args=(calls // 2 + (calls % 2),)),
                threading.Thread(target=leg, args=(calls // 2,))]
        for t in legs:
            t.start()
        if cpu_ms > 0:
            end = time.perf_counter() + cpu_ms / 1000.0
            x = 0
            while time.perf_counter() < end:
                x += 1
        for t in legs:
            t.join()
    return len(failed)


async def simulated_pipeline(ticker, model_name, api_keys, on_phase, user_id=None, run_id=None):
    url = os.environ["MOCK_LLM_URL"]
    phases = int(os.environ.get("SIM_PHASES", "6"))
    calls = int(os.environ.get("SIM_CALLS_PER_PHASE", "4"))
    cpu_ms = float(os.environ.get("SIM_CPU_MS", "0"))
    for i in range(phases):
        name = f"sim_phase_{i + 1}"
        on_phase(name, "running", f"simulated phase {i + 1}/{phases}")
        failed = await asyncio.to_thread(_phase_work, url, calls, cpu_ms)
        if failed:
            raise RuntimeError(f"{failed} simulated LLM calls failed after retries")
        on_phase(name, "done", f"simulated phase {i + 1} done")
    return run_id, {"ticker": ticker, "simulated": True}


def main() -> None:
    _guard_env()
    import logging
    logging.basicConfig(level=logging.WARNING)
    from app.backend.services import analysis_service
    analysis_service.run_analysis_pipeline = simulated_pipeline
    import arq.worker as _aw
    from arq.worker import run_worker

    async def _no_info(*_a, **_k):                          # fakeredis has no INFO; arq only logs it at startup
        return None
    _aw.log_redis_info = _no_info
    from app.backend.worker import WorkerSettings
    from src.llm import cost_meter
    cost_meter.install = lambda: None                       # nothing to meter; keep the worker's startup cheap
    run_worker(WorkerSettings)


if __name__ == "__main__":
    main()
