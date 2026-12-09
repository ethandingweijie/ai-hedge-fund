# Pre-launch batch sweep: runbook (readiness item 5)

**Owner-run only. Step 3 spends real LLM money on production.** Nothing here has been run.

The sweep pre-builds full reports for the top ~500 US / 100 HK / 50 SG names, so the first customers open finished
reports, and gives the owner a profile-pin review list. It runs as system runs (`user_id` NULL) at batch priority:
customers always go first.

## Step 1: engine-only audit (free, local)

```
python scripts/prelaunch_sweep.py --us 500 --hk 100 --sg 50
```

No LLM calls; FMP only. Refresh local `regional_comps` from production first, or the sweep values on stale peers.
Writes `docs/prelaunch/sweep_<date>.json` / `.md` with the WITHHELD / RANGE / PIN / OUTLIER lists. Settle the PIN list
(owner pins a profile, or accepts the fallback) **before** step 3, so the LLM reports are built on the final routing.

## Step 2: plan and cost estimate (free)

```
python scripts/prelaunch_batch_sweep.py plan --us 500 --hk 100 --sg 50 --cost-from-db --days 30
```

Run with the production `DATABASE_URL` for `--cost-from-db`, or without it to use the planning figures.

How the cost is estimated:

- Per-run USD comes from the cost meter's measured `run_costs` (`cost_meter.cost_report`: median and p90 by run type,
  last `--days`). With no measured runs of a type, the pricing-review planning figures apply: covered $0.07 median
  and $0.10 p90; new $0.20 median and $0.30 p90.
- Low estimate: every name a "covered" run at the median. High estimate: every name a "new" run at p90. For 650
  names with the planning figures that is **about $46 to $195**. Most of these names have no research memory yet, so
  expect the upper half.
- Duration: names × 7.5 min ÷ `--max-inflight`. At the default of 2 that is about 41 h for 650 names. The sweep also
  pauses whenever customers are waiting.

## Step 3: enqueue (spends money)

```
REDIS_URL=<production Redis> DATABASE_URL=<production PG> \
python scripts/prelaunch_batch_sweep.py run --execute --confirm-usd <high estimate> \
    --us 500 --hk 100 --sg 50 --max-inflight 2 --max-usd <budget> --resume
```

Safeguards:

- The script refuses unless `--execute` is given and `--confirm-usd` is at least the high estimate (or `--max-usd`,
  whichever is lower).
- It stops enqueuing once the p90 estimate of what it has enqueued reaches `--max-usd`.
- It enqueues only while no customer job is due in the arq queue, no customer is waiting for an admission slot, and
  fewer than `--max-inflight` sweep runs are queued or running.
- Each run claims the ticker's dedup slot first. If a customer's run of that ticker is in flight, the name is retried
  later (at most 3 times).
- Job ids are `batch:sweep:<run_id>`. The worker runs them at BATCH priority on the shared LLM limiter
  (`LLM_BATCH_RESERVE`), and admission puts them behind every customer (`ANALYSIS_BATCH_PRIORITY`).
- Every enqueue is appended to `docs/prelaunch/batch_sweep_<date>.jsonl`. Use `--resume` after a stop or Ctrl-C.
  Ctrl-C stops new enqueues, and runs already queued finish.

Recommended production settings while it runs (all optional):

- `ANALYSIS_BATCH_MAX_CONCURRENT=2`: a hard cap on batch runs, enforced by the worker as well as by this script.
- `ANALYSIS_BATCH_RESERVE=5`: admission slots that only customers may take.

Watch `/admin/diag` (`queue.admission`, `queue.backlog`, `queue.llm_limiter`), and the steward digest's cost line.

## Step 4: review

- Cost: `cost_meter.cost_report(days=…)` for the measured spend, and per-run figures for the manifest's run ids.
- Reports: the runs are ordinary system runs. Rerun the engine-only sweep (step 1) to confirm the PIN, WITHHELD and
  OUTLIER lists, and spot-check reports for the names on them.

## Owner decisions before step 3

1. **Budget.** Pick `--max-usd`, and whether to sweep all 650 or only the names off the covered list.
2. **Visibility.** System runs (`user_id` NULL) of names outside `src/data/covered_universe.json` are stored like
   covered builds. Should they be readable by every user, or should the sweep be limited to the covered list
   (add the names to it first)?
3. **Timing.** Run it off-peak (the covered builder uses 20:00 UTC). It throttles itself either way, but a 40 h
   sweep crosses peak hours.
