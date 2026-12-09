"""Pre-launch sweep on the BATCH queue (readiness item 5): full LLM-backed system runs for the top ~500 US / 100 HK /
50 SG names, trickled in so customers always go first. SPENDS REAL LLM MONEY -- owner-run only.

Runbook: docs/prelaunch/BATCH_SWEEP_RUNBOOK.md. Order of work:
  1. scripts/prelaunch_sweep.py          engine only, no LLM: withheld / range / pin / outlier lists -- free.
  2. this script, `plan`                  dry run: the names, the cost estimate and the duration. Spends nothing.
  3. this script, `run --execute`         enqueues, at most --max-inflight at a time, only while no customer waits.

    python scripts/prelaunch_batch_sweep.py plan --us 500 --hk 100 --sg 50
    python scripts/prelaunch_batch_sweep.py plan --tickers-file names.txt --cost-from-db --days 30
    python scripts/prelaunch_batch_sweep.py run --execute --confirm-usd 180 --tickers-file names.txt

How a run is enqueued: exactly like the covered-universe builder -- claim the ticker's dedup slot (skip it while a
customer's run of it is in flight), enqueue run_analysis_pipeline_task with user_id None on the server's pinned model,
job id "batch:sweep:<run_id>". "batch:" makes the worker run it at BATCH priority on the shared LLM limiter (keeps
LLM_BATCH_RESERVE of the bucket for customers) and behind every customer in the admission line. On top of that this
script only enqueues while (a) no customer job is due in the arq queue, (b) no customer waits for an admission slot,
and (c) fewer than --max-inflight sweep runs are queued or running.

Cost estimate: per-run USD from the cost meter's measured run_costs (`--cost-from-db`: cost_meter.cost_report over the
last --days, by run type, median and p90), else the pricing-review planning figures below. Range = every name a
"covered" run (low, median) .. every name a "new" run (high, p90). `run` refuses unless --confirm-usd >= the high end,
and stops enqueuing once the estimate of what it has enqueued reaches --max-usd.

Every enqueue is appended to docs/prelaunch/batch_sweep_<date>.jsonl (ticker, run_id, job_id, at); `--resume` skips
names already in that file.
"""
from __future__ import annotations

import argparse
import asyncio
import json
import math
import os
import sys
import time
import uuid
from datetime import date, datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

#: Planning figures, USD per run (billing.py pricing review 2026-11-28: covered ~$0.03-0.10, new ~$0.10-0.30 on Qwen).
DEFAULT_COST = {"covered": {"median": 0.07, "p90": 0.10}, "new": {"median": 0.20, "p90": 0.30}}
JOB_PREFIX = "batch:sweep"
AVG_RUN_MIN = 7.5


def load_names(a) -> list[str]:
    names: list[str] = []
    if a.tickers:
        names += a.tickers
    if a.tickers_file:
        names += [ln.strip() for ln in Path(a.tickers_file).read_text(encoding="utf-8").splitlines()
                  if ln.strip() and not ln.strip().startswith("#")]
    if not names:
        sys.path.insert(0, str(ROOT / "scripts"))
        import prelaunch_sweep
        names = prelaunch_sweep.universe(a.us, a.hk, a.sg)          # FMP constituents + screener, by market cap
    from src.tools.ticker_canonical import canonical_ticker
    out: list[str] = []
    for n in names:
        t = canonical_ticker(n) or n.upper()
        if t not in out:
            out.append(t)
    return out


def cost_table(a) -> tuple[dict, str]:
    if not a.cost_from_db:
        return DEFAULT_COST, "planning figures (billing.py pricing review); pass --cost-from-db for measured costs"
    from src.llm import cost_meter
    rep = cost_meter.cost_report(days=a.days)
    types = rep.get("by_run_type") or {}
    t = {k: dict(v) for k, v in DEFAULT_COST.items()}
    src = []
    for kind in ("covered", "new"):
        m = types.get(kind) or {}
        if m.get("runs"):
            t[kind] = {"median": float(m["median_usd"]), "p90": float(m["p90_usd"])}
            src.append(f"{kind}: {m['runs']} measured runs")
        else:
            src.append(f"{kind}: no measured runs, planning figure")
    return t, f"cost meter, last {a.days} days ({'; '.join(src)})"


def estimate(n: int, table: dict, max_inflight: int) -> dict:
    return {"names": n, "low_usd": round(n * table["covered"]["median"], 2),
            "high_usd": round(n * table["new"]["p90"], 2),
            "per_run_high_usd": table["new"]["p90"],
            "hours_at_max_inflight": round(n * AVG_RUN_MIN / max(1, max_inflight) / 60.0, 1)}


def manifest_path(a) -> Path:
    return Path(a.manifest or ROOT / "docs" / "prelaunch" / f"batch_sweep_{date.today().strftime('%Y%m%d')}.jsonl")


def already_done(path: Path) -> set[str]:
    if not path.exists():
        return set()
    out = set()
    for ln in path.read_text(encoding="utf-8").splitlines():
        try:
            out.add(json.loads(ln)["ticker"])
        except (ValueError, KeyError):
            pass
    return out


async def _state(r, jobs: list[str]) -> dict:
    """What gates the next enqueue: customers due in the arq queue, customers waiting for admission, sweep in flight."""
    from app.backend.services import admission, queue_client
    from app.backend.worker import QUEUE_NAME
    now_ms = time.time() * 1000.0
    due = await r.zrangebyscore(QUEUE_NAME, "-inf", now_ms)
    due_customer = sum(1 for j in due if not str(j).startswith(queue_client.SYSTEM_JOB_PREFIXES))
    adm = await admission.snapshot(r)
    inflight = 0
    for j in jobs:
        if await r.exists(queue_client.ARQ_JOB_KEY_PREFIX + j) or await r.exists("arq:in-progress:" + j):
            inflight += 1
    return {"due_customer": due_customer, "waiting_customer": int(adm.get("waiting_interactive") or 0),
            "inflight": inflight}


async def run(a, names: list[str], table: dict) -> int:
    from app.backend.routes.analysis import _run_model
    from app.backend.services import queue_client
    from app.backend.services.redis_client import get_redis, redis_ready
    if not await redis_ready(force=True):
        print("Redis (REDIS_URL) is not reachable -- nothing enqueued.")
        return 2
    r = await get_redis()
    model = _run_model()
    path = manifest_path(a)
    path.parent.mkdir(parents=True, exist_ok=True)
    todo = [t for t in names if t not in (already_done(path) if a.resume else set())]
    jobs: list[str] = []
    spent = 0.0
    deferred: dict[str, int] = {}
    print(f"sweep: {len(todo)} names, model {model}, max in flight {a.max_inflight}, manifest {path}", flush=True)
    try:
        while todo:
            st = await _state(r, jobs)
            if st["due_customer"] or st["waiting_customer"] or st["inflight"] >= a.max_inflight:
                await asyncio.sleep(a.poll_s)
                continue
            if a.max_usd and spent + table["new"]["p90"] > a.max_usd:
                print(f"stopping: the estimate of what is enqueued (${spent:.2f}) would pass --max-usd {a.max_usd}")
                break
            t = todo.pop(0)
            key = queue_client.build_dedup_key(t)
            run_id = str(uuid.uuid4())
            if not await queue_client.claim_run(key, run_id):
                deferred[t] = deferred.get(t, 0) + 1
                if deferred[t] <= 3:
                    todo.append(t)                         # a customer's run of it is in flight: try again later
                continue
            try:
                await queue_client.enqueue_analysis(ticker=t, model_name=model, api_keys={}, user_id=None,
                                                    run_id=run_id, job_prefix=JOB_PREFIX)
            except Exception as exc:                       # noqa: BLE001
                await queue_client.release_run(key)
                print(f"  {t}: enqueue failed: {exc}", flush=True)
                continue
            job = f"{JOB_PREFIX}:{run_id}"
            jobs.append(job)
            spent += table["new"]["p90"]
            with path.open("a", encoding="utf-8", newline="\n") as f:
                f.write(json.dumps({"ticker": t, "run_id": run_id, "job_id": job,
                                    "at": datetime.now(timezone.utc).isoformat()}) + "\n")
            print(f"  enqueued {t} ({len(jobs)}; {len(todo)} left; est. <= ${spent:.2f})", flush=True)
    except KeyboardInterrupt:
        print("interrupted: no more enqueues; runs already queued will finish")
    return 0


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("mode", choices=("plan", "run"))
    ap.add_argument("--us", type=int, default=500)
    ap.add_argument("--hk", type=int, default=100)
    ap.add_argument("--sg", type=int, default=50)
    ap.add_argument("--tickers", nargs="*")
    ap.add_argument("--tickers-file")
    ap.add_argument("--cost-from-db", action="store_true", help="measured per-run cost (needs the app database)")
    ap.add_argument("--days", type=int, default=30)
    ap.add_argument("--max-inflight", type=int, default=2, help="sweep runs queued or running at once")
    ap.add_argument("--poll-s", type=float, default=10.0)
    ap.add_argument("--max-usd", type=float, default=0.0, help="stop enqueuing at this estimated spend (0 = none)")
    ap.add_argument("--confirm-usd", type=float, default=0.0, help="must be >= the high estimate to run")
    ap.add_argument("--execute", action="store_true", help="actually enqueue (run mode)")
    ap.add_argument("--resume", action="store_true", help="skip names already in the manifest")
    ap.add_argument("--manifest")
    a = ap.parse_args(argv)

    names = load_names(a)
    table, source = cost_table(a)
    est = estimate(len(names), table, a.max_inflight)
    print(f"{est['names']} names. Estimated LLM spend ${est['low_usd']:.2f} - ${est['high_usd']:.2f} "
          f"(cost source: {source}). About {est['hours_at_max_inflight']} h at {a.max_inflight} in flight "
          f"({AVG_RUN_MIN} min per run), longer while customers are active.")
    if a.mode == "plan":
        print("plan only: nothing enqueued. Names:", " ".join(names[:40]) + (" ..." if len(names) > 40 else ""))
        return 0
    if not a.execute:
        print("run without --execute: nothing enqueued.")
        return 1
    budget = a.max_usd or est["high_usd"]
    if a.confirm_usd < min(budget, est["high_usd"]):
        print(f"refusing: --confirm-usd {a.confirm_usd} is below the high estimate "
              f"${min(budget, est['high_usd']):.2f}. Nothing enqueued.")
        return 1
    if not os.environ.get("REDIS_URL"):
        print("REDIS_URL is not set: point it at the deployment's Redis to enqueue. Nothing enqueued.")
        return 2
    return asyncio.run(run(a, names, table))


if __name__ == "__main__":
    raise SystemExit(main())
