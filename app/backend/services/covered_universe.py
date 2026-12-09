"""Covered universe: pre-run reports any user opens instantly (owner, 2026-12-03, P0-1).

A fixed list of names (src/data/covered_universe.json) is kept researched by the system, so opening one of them shows
a finished report instead of a ~7-minute run -- the way every company page on a research site is already there.

The reports are ordinary SYSTEM runs: the standard pipeline, enqueued with user_id None (readable by every user,
never charged: billing skips user_id None), on the server's pinned model, under the same per-ticker dedup slot a
customer's run claims (so a build never runs beside one).

Builder (`build_pass`): the nightly scheduler job (scheduler_service `covered_build`, 20:00 UTC, off-peak) and the
owner's trigger (POST /admin/covered/build, POST /owner/covered/build). Each pass enqueues a system run for a name
that has

  * missing  no system report yet;
  * filing   a material filing (filing_watcher, filing_events) since its last system report;
  * age      a report older than COVERED_REFRESH_DAYS -- unset (the default) means no age-based refresh; the owner
             sets it.

At most COVERED_MAX_RUNS_PER_PASS (default 12) per pass, missing first, then filings, then the oldest. A name with a
covered build still in flight is skipped, and so is a name whose dedup slot is held (a customer's run in flight).
Builds draw on the shared LLM limiter at BATCH priority (job id prefix "batch:", worker._on_job_start), so customers'
runs go first, and are staggered COVERED_STAGGER_S apart (default 60 s) so a pass never lands as one burst.
Every enqueue is recorded in `covered_builds` (run, ticker, reason, trigger, status) and every pass in
`covered_passes`; the steward's nightly digest carries a coverage line (status_counts).

Lookup (`coverage_list`, `covered_report`): the newest system run per name, read from web_runs (user_id IS NULL,
is_checkpoint = 0) without loading the payload; rating / target / spot come from a per-run summary cached in
`covered_summaries` the first time a run is listed. An owner review hold withdraws the rating and target on read.

Kill switch COVERED_UNIVERSE=off stops every build (nightly and owner); existing reports stay readable.
"""
from __future__ import annotations

import asyncio
import json
import logging
import os
import threading
import time
import uuid
from datetime import datetime, timedelta
from typing import Callable, Optional

logger = logging.getLogger(__name__)

DEFAULT_MAX_PER_PASS = 12
DEFAULT_STAGGER_S = 60.0
#: a queued build with no finished report after this is marked expired (job timeout 60 min + queue + stagger).
PENDING_WINDOW_H = 2.0
#: arq job-id prefix: worker._on_job_start runs "batch:" jobs at batch priority on the LLM limiter.
JOB_PREFIX = "batch:covered"
LIST_TTL_S = 60.0

REASON_MISSING = "missing"
REASON_FILING = "filing"
REASON_AGE = "age"
REASON_OWNER = "owner"
_REASON_ORDER = {REASON_MISSING: 0, REASON_FILING: 1, REASON_AGE: 2, REASON_OWNER: 3}


# ── knobs ──────────────────────────────────────────────────────────────────

def enabled() -> bool:
    return os.environ.get("COVERED_UNIVERSE", "on").strip().lower() not in ("0", "off", "false", "no")


def refresh_days() -> Optional[float]:
    """COVERED_REFRESH_DAYS: rebuild a report older than this. Unset / empty / invalid / <= 0 = no age refresh."""
    raw = (os.environ.get("COVERED_REFRESH_DAYS") or "").strip()
    if not raw:
        return None
    try:
        v = float(raw)
    except ValueError:
        logger.warning("covered: COVERED_REFRESH_DAYS=%r is not a number -- no age refresh", raw)
        return None
    return v if v > 0 else None


def max_per_pass() -> int:
    try:
        return max(0, int(os.environ.get("COVERED_MAX_RUNS_PER_PASS", str(DEFAULT_MAX_PER_PASS))))
    except (TypeError, ValueError):
        return DEFAULT_MAX_PER_PASS


def stagger_s() -> float:
    try:
        return max(0.0, float(os.environ.get("COVERED_STAGGER_S", str(DEFAULT_STAGGER_S))))
    except (TypeError, ValueError):
        return DEFAULT_STAGGER_S


def _now() -> datetime:
    # web_runs.run_at is a naive server-local timestamp (UTC on prod); every comparison here uses the same clock.
    return datetime.now()


def _iso(dt: Optional[datetime] = None) -> str:
    return (dt or _now()).strftime("%Y-%m-%dT%H:%M:%S.%f")


def _parse(ts) -> Optional[datetime]:
    if not ts:
        return None
    s = str(ts).replace("Z", "")[:26]
    try:
        d = datetime.fromisoformat(s)
    except ValueError:
        return None
    return d.replace(tzinfo=None)


def _g(row, key: str, idx: int):
    try:
        return row[key]
    except Exception:                                      # noqa: BLE001
        return row[idx]


# ── tables ─────────────────────────────────────────────────────────────────

def _ddl() -> list[str]:
    from src.data import db
    pk = "BIGSERIAL PRIMARY KEY" if db.is_postgres() else "INTEGER PRIMARY KEY AUTOINCREMENT"
    return [
        "CREATE TABLE IF NOT EXISTS covered_builds (run_id TEXT PRIMARY KEY, ticker TEXT NOT NULL, reason TEXT NOT NULL, "
        "detail TEXT, trigger TEXT NOT NULL, status TEXT NOT NULL, enqueued_at TEXT NOT NULL, finished_at TEXT)",
        "CREATE INDEX IF NOT EXISTS idx_covered_builds_ticker ON covered_builds(ticker, enqueued_at)",
        "CREATE TABLE IF NOT EXISTS covered_summaries (run_id TEXT PRIMARY KEY, ticker TEXT NOT NULL, run_at TEXT, "
        "summary_json TEXT NOT NULL, created_at TEXT NOT NULL)",
        f"CREATE TABLE IF NOT EXISTS covered_passes (id {pk}, at TEXT NOT NULL, trigger TEXT NOT NULL, "
        "enqueued INTEGER NOT NULL, result_json TEXT NOT NULL)",
    ]


_READY: dict = {"key": None}


def ensure_tables() -> None:
    """Lazily create the covered tables (and web_runs, for a fresh local DB) once per database per process: the
    public lookup is hot, and the web_runs ensure runs several ALTER / index checks on Postgres."""
    from src.data import db
    key = (db.is_postgres(), os.environ.get("DATABASE_URL", "") and "pg" or db.get_db_path())
    if _READY["key"] == key:
        return
    from app.backend.services.analysis_service import _ensure_web_runs_table
    _ensure_web_runs_table()
    for ddl in _ddl():
        db.ensure_table(ddl)
    _READY["key"] = key


# ── universe + latest system runs ──────────────────────────────────────────

def universe() -> list[dict]:
    from src.data.covered_universe import load
    return load()


def _legacy_hk_forms(ticker: str) -> list[str]:
    """Spellings a pre-canonicalisation row may hold for a canonical HK ticker: 09988.HK -> 9988.HK, 9988;
    00700.HK -> 0700.HK, 700.HK, 700."""
    t = ticker.upper()
    if not (len(t) == 8 and t.endswith(".HK") and t[:5].isdigit()):
        return []
    n = str(int(t[:5]))
    return sorted({f"{n}.HK", n, f"{n.zfill(4)}.HK"} - {t})


def latest_system_runs(tickers: list[str]) -> dict[str, dict]:
    """{canonical ticker: {run_id, run_at}} -- the newest finished system run (user_id IS NULL) per ticker. Columns
    only: the payload is never loaded here. Rows stored under a pre-canonical spelling ("9988.HK") are matched too."""
    from src.data import db
    from src.tools.ticker_canonical import ticker_match_forms
    form_to_canon: dict[str, str] = {}
    for t in tickers:
        for f in (ticker_match_forms(t) or [t]) + _legacy_hk_forms(t):
            form_to_canon[f.upper()] = t.upper()
    if not form_to_canon:
        return {}
    forms = list(form_to_canon)
    rows = db.query(
        "SELECT run_id, ticker, run_at FROM web_runs WHERE user_id IS NULL AND is_checkpoint = 0 "
        "AND full_result_json IS NOT NULL AND (model_name IS NULL OR model_name NOT LIKE ?) "
        f"AND UPPER(ticker) IN ({', '.join(['?'] * len(forms))}) ORDER BY run_at DESC",
        ["dd_%", *forms]) or []
    out: dict[str, dict] = {}
    for r in rows:
        canon = form_to_canon.get(str(_g(r, "ticker", 1) or "").upper())
        if canon and canon not in out:
            out[canon] = {"run_id": str(_g(r, "run_id", 0)), "run_at": str(_g(r, "run_at", 2))}
    return out


# ── build records ──────────────────────────────────────────────────────────

def _record_build(run_id: str, ticker: str, reason: str, detail: Optional[str], trigger: str,
                  status: str = "queued") -> None:
    from src.data import db
    db.execute("INSERT INTO covered_builds (run_id, ticker, reason, detail, trigger, status, enqueued_at, finished_at) "
               "VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
               [run_id, ticker, reason, (detail or "")[:500] or None, trigger, status, _iso(),
                _iso() if status != "queued" else None])


def reconcile_builds(now: Optional[datetime] = None) -> dict:
    """Settle queued builds: done when the run's finished report exists, expired once PENDING_WINDOW_H has passed."""
    from src.data import db
    now = now or _now()
    rows = db.query("SELECT run_id, ticker, enqueued_at FROM covered_builds WHERE status = 'queued'") or []
    done = expired = 0
    for r in rows:
        rid = str(_g(r, "run_id", 0))
        fin = db.query_one("SELECT run_at FROM web_runs WHERE run_id = ? AND is_checkpoint = 0 "
                           "AND full_result_json IS NOT NULL", [rid])
        if fin:
            db.execute("UPDATE covered_builds SET status = 'done', finished_at = ? WHERE run_id = ? AND status = 'queued'",
                       [str(_g(fin, "run_at", 0)), rid])
            done += 1
            continue
        at = _parse(_g(r, "enqueued_at", 2))
        if at is None or now - at > timedelta(hours=PENDING_WINDOW_H):
            db.execute("UPDATE covered_builds SET status = 'expired', finished_at = ? WHERE run_id = ? AND status = 'queued'",
                       [_iso(now), rid])
            expired += 1
    return {"done": done, "expired": expired}


def pending_builds() -> dict[str, dict]:
    """{ticker: build} for builds still queued (call reconcile_builds first)."""
    from src.data import db
    rows = db.query("SELECT run_id, ticker, reason, enqueued_at FROM covered_builds WHERE status = 'queued' "
                    "ORDER BY enqueued_at DESC") or []
    out: dict[str, dict] = {}
    for r in rows:
        t = str(_g(r, "ticker", 1)).upper()
        out.setdefault(t, {"run_id": str(_g(r, "run_id", 0)), "reason": _g(r, "reason", 2),
                           "enqueued_at": str(_g(r, "enqueued_at", 3))})
    return out


def recent_builds(limit: int = 100) -> list[dict]:
    from src.data import db
    ensure_tables()
    rows = db.query("SELECT run_id, ticker, reason, detail, trigger, status, enqueued_at, finished_at FROM covered_builds "
                    "ORDER BY enqueued_at DESC LIMIT ?", [limit]) or []
    cols = ("run_id", "ticker", "reason", "detail", "trigger", "status", "enqueued_at", "finished_at")
    return [{c: _g(r, c, i) for i, c in enumerate(cols)} for r in rows]


# ── selection (pure) ───────────────────────────────────────────────────────

def _material_filing(ticker: str, run_at: Optional[str]) -> Optional[dict]:
    from app.backend.services import filing_watcher
    evs = filing_watcher.material_since(ticker, run_at, limit=1)
    return evs[0] if evs else None


def select_builds(names: list[str], latest: dict[str, dict], pending: dict[str, dict], *,
                  filing_fn: Callable[[str, Optional[str]], Optional[dict]],
                  refresh_after_days: Optional[float], now: datetime, cap: int,
                  force: Optional[list[str]] = None) -> tuple[list[dict], list[dict]]:
    """Which names to build this pass, and why; and which were passed over (with why).

    force: tickers the owner asked for -- built even when their report is current (reason "owner"), still subject to
    the in-flight skip and the cap."""
    force_set = {t.upper() for t in (force or [])}
    picks: list[dict] = []
    skipped: list[dict] = []
    for t in names:
        if t in pending:
            skipped.append({"ticker": t, "why": "build in flight", "run_id": pending[t].get("run_id")})
            continue
        last = latest.get(t)
        if not last:
            picks.append({"ticker": t, "reason": REASON_MISSING, "detail": "no system report yet", "_age": None})
            continue
        run_at = last.get("run_at")
        ev = None
        try:
            ev = filing_fn(t, run_at)
        except Exception as exc:                           # noqa: BLE001
            logger.info("covered: filing lookup for %s failed: %s", t, exc)
        if ev:
            picks.append({"ticker": t, "reason": REASON_FILING,
                          "detail": f"{ev.get('source') or 'filing'} {str(ev.get('filed_at') or '')[:10]}: "
                                    f"{str(ev.get('title') or '')[:200]}", "_age": None})
            continue
        at = _parse(run_at)
        age_d = (now - at).total_seconds() / 86400 if at else None
        if refresh_after_days is not None and (age_d is None or age_d > refresh_after_days):
            picks.append({"ticker": t, "reason": REASON_AGE,
                          "detail": f"report {age_d:.1f} days old" if age_d is not None else "report date unreadable",
                          "_age": age_d if age_d is not None else 1e9})
            continue
        if t in force_set:
            picks.append({"ticker": t, "reason": REASON_OWNER, "detail": "owner requested a rebuild", "_age": None})
            continue
        skipped.append({"ticker": t, "why": "report current"})
    order = {t: i for i, t in enumerate(names)}
    picks.sort(key=lambda p: (_REASON_ORDER[p["reason"]], -(p["_age"] or 0), order[p["ticker"]]))
    out = []
    for p in picks:
        p.pop("_age", None)
        if len(out) < cap:
            out.append(p)
        else:
            skipped.append({"ticker": p["ticker"], "why": f"over the per-pass cap ({cap})", "reason": p["reason"]})
    return out, skipped


# ── one pass ───────────────────────────────────────────────────────────────

async def build_pass(tickers: Optional[list[str]] = None, max_runs: Optional[int] = None, trigger: str = "nightly", *,
                     enqueue=None, claim=None, release=None, queue_ready=None,
                     filing_fn: Optional[Callable] = None, now: Optional[datetime] = None,
                     stagger: Optional[float] = None) -> dict:
    """Enqueue this pass's system runs. tickers limits the pass to those names (owner trigger: also rebuilds them when
    current); max_runs overrides the per-pass cap. Never raises for one ticker's failure."""
    from app.backend.services import queue_client

    started = _iso()
    if not enabled():
        return {"enabled": False, "at": started, "trigger": trigger, "enqueued": [], "skipped": [],
                "detail": "COVERED_UNIVERSE=off"}
    queue_ready = queue_ready or queue_client.queue_mode_enabled
    if not await queue_ready():
        return {"enabled": True, "at": started, "trigger": trigger, "enqueued": [], "skipped": [],
                "error": "the analysis queue (Redis) is unavailable"}
    await asyncio.to_thread(ensure_tables)
    uni = universe()
    names = [e["ticker"] for e in uni]
    unknown: list[str] = []
    force: list[str] = []
    if tickers and [str(t).strip().upper() for t in tickers] == ["ALL"]:
        force = list(names)                                # owner: rebuild every covered name (initial build)
    elif tickers:
        from src.data.covered_universe import entry
        wanted = []
        for t in tickers:
            e = entry(t)
            if e is None:
                unknown.append(str(t).upper())
            elif e["ticker"] not in wanted:
                wanted.append(e["ticker"])
        names = [t for t in names if t in wanted]
        force = names
    cap = max_per_pass() if max_runs is None else max(0, int(max_runs))
    await asyncio.to_thread(reconcile_builds)
    latest = await asyncio.to_thread(latest_system_runs, names)
    pending = await asyncio.to_thread(pending_builds)
    picks, skipped = await asyncio.to_thread(
        lambda: select_builds(names, latest, pending, filing_fn=filing_fn or _material_filing,
                              refresh_after_days=refresh_days(), now=now or _now(), cap=cap, force=force))
    skipped += [{"ticker": t, "why": "not in the covered universe"} for t in unknown]

    enqueue = enqueue or queue_client.enqueue_analysis
    claim = claim or queue_client.claim_run
    release = release or queue_client.release_run
    gap = stagger_s() if stagger is None else stagger
    from app.backend.routes.analysis import _run_model
    model = _run_model()
    enqueued: list[dict] = []
    errors: list[str] = []
    for p in picks:
        t = p["ticker"]
        key = queue_client.build_dedup_key(t)
        run_id = str(uuid.uuid4())
        try:
            got = await claim(key, run_id)
        except Exception as exc:                           # noqa: BLE001
            errors.append(f"{t}: claim failed: {exc}")
            continue
        if not got:
            skipped.append({"ticker": t, "why": "an analysis of it is running now", "reason": p["reason"]})
            continue
        defer = gap * len(enqueued)
        try:
            await enqueue(ticker=t, model_name=model, api_keys={}, user_id=None, run_id=run_id,
                          job_prefix=JOB_PREFIX, defer_s=defer)
        except Exception as exc:                           # noqa: BLE001
            await release(key)
            errors.append(f"{t}: enqueue failed: {type(exc).__name__}: {exc}")
            continue
        try:
            await asyncio.to_thread(_record_build, run_id, t, p["reason"], p.get("detail"), trigger)
        except Exception as exc:                           # noqa: BLE001
            errors.append(f"{t}: build record failed: {exc}")
        enqueued.append({"ticker": t, "reason": p["reason"], "detail": p.get("detail"), "run_id": run_id,
                         "starts_in_s": round(defer)})
    res = {"enabled": True, "at": started, "trigger": trigger, "names": len(names), "cap": cap,
           "refresh_days": refresh_days(), "enqueued": enqueued, "skipped": skipped, "errors": errors[:20]}
    try:
        from src.data import db
        await asyncio.to_thread(db.execute, "INSERT INTO covered_passes (at, trigger, enqueued, result_json) VALUES (?, ?, ?, ?)",
                                [started, trigger, len(enqueued), json.dumps(res, default=str)])
    except Exception as exc:                               # noqa: BLE001
        logger.warning("covered: pass record failed: %s", exc)
    _LIST_CACHE["at"] = 0.0
    logger.info("[covered] %s pass: %d enqueued (%s), %d skipped, %d errors", trigger, len(enqueued),
                ", ".join(f"{e['ticker']}:{e['reason']}" for e in enqueued) or "none", len(skipped), len(errors))
    return res


def last_pass() -> Optional[dict]:
    from src.data import db
    ensure_tables()
    row = db.query_one("SELECT result_json FROM covered_passes ORDER BY id DESC LIMIT 1")
    try:
        return json.loads(_g(row, "result_json", 0)) if row else None
    except (TypeError, ValueError):
        return None


# ── report summary (rating / target / spot) ────────────────────────────────

def _num(v) -> Optional[float]:
    try:
        f = float(v)
    except (TypeError, ValueError):
        return None
    return f if f == f and f not in (float("inf"), float("-inf")) else None


def summarise(ticker: str, payload: dict) -> dict:
    """The figures the report's header shows: the published rating (research_view), the 12-month target and the
    spot the run priced against, with the same fallbacks the report panels use."""
    payload = payload if isinstance(payload, dict) else {}
    data = payload.get("data") if isinstance(payload.get("data"), dict) else {}
    decisions = payload.get("decisions") or data.get("decisions") or {}
    dec = decisions.get(ticker) if isinstance(decisions, dict) else None
    if not isinstance(dec, dict) and isinstance(decisions, dict) and len(decisions) == 1:
        dec = next(iter(decisions.values()))
    dec = dec if isinstance(dec, dict) else {}
    rv = dec.get("research_view") if isinstance(dec.get("research_view"), dict) else {}
    sa = ((data.get("scenario_analysis") or {}).get(ticker) or {}) if isinstance(data.get("scenario_analysis"), dict) else {}
    dr = ((data.get("dcf_range") or {}).get(ticker) or {}) if isinstance(data.get("dcf_range"), dict) else {}
    target = _num(rv.get("target_12m")) if rv else None
    if target is None and not rv.get("under_review"):
        target = _num(sa.get("12m_price_target")) or _num(dec.get("price_target"))
    spot = _num(rv.get("price")) or _num(sa.get("current_price")) or _num((dr.get("pt_bridge") or {}).get("spot"))
    action = str(dec.get("action") or "").upper() or None
    # Base intrinsic value: the published IV, else the DCF range's base case -- in the listing currency, like spot.
    # None when the report publishes no valuation (unrated / withheld / under review), the rule the MCP connector
    # applies. Read by the ETF look-through (etf_lookthrough.py), which needs IV and spot from the same report.
    unrated = ((dr.get("rating_state") or {}).get("state") == "unrated"
               or str(rv.get("research_rating") or "").upper() == "UNRATED"
               or str(rv.get("rating_label") or "").lower().startswith(("unrated", "valuation withheld")))
    base = dr.get("base") if isinstance(dr.get("base"), dict) else {}
    iv = _num(rv.get("intrinsic_value")) if rv.get("intrinsic_value") is not None else _num(base.get("intrinsic_value"))
    if unrated or rv.get("under_review"):
        iv = None
    return {
        "rating": rv.get("rating_label") or (action.title() if action else None),
        "rating_code": rv.get("research_rating") or action,
        "action": action,
        "target": target,
        "spot": spot,
        "iv": iv,
        "sector": data.get("sector") or None,
    }


def _summary_for(run_id: str, ticker: str, run_at: str) -> dict:
    from src.data import db
    row = db.query_one("SELECT summary_json FROM covered_summaries WHERE run_id = ?", [run_id])
    stale = False
    if row:
        try:
            cached = json.loads(_g(row, "summary_json", 0))
            if "iv" in cached:
                return cached
            stale = True                       # cached before the summary carried "iv" (2026-12-09): rebuild once
        except (TypeError, ValueError):
            pass
    prow = db.query_one("SELECT full_result_json FROM web_runs WHERE run_id = ?", [run_id])
    try:
        payload = json.loads(_g(prow, "full_result_json", 0) or "{}") if prow else {}
    except (TypeError, ValueError):
        payload = {}
    s = summarise(ticker, payload)
    try:
        if stale:
            db.execute("UPDATE covered_summaries SET summary_json = ? WHERE run_id = ?", [json.dumps(s), run_id])
            return s
        db.execute("INSERT INTO covered_summaries (run_id, ticker, run_at, summary_json, created_at) VALUES (?, ?, ?, ?, ?) "
                   "ON CONFLICT (run_id) DO NOTHING", [run_id, ticker, run_at, json.dumps(s), _iso()])
    except Exception as exc:                               # noqa: BLE001
        logger.info("covered: summary cache write for %s failed: %s", run_id, exc)
    return s


# ── lookups (API) ──────────────────────────────────────────────────────────

_LIST_LOCK = threading.Lock()
_LIST_CACHE: dict = {"at": 0.0, "v": None}


def _held() -> dict[str, dict]:
    try:
        from app.backend.services import review_holds
        return {h["ticker"].upper(): h for h in review_holds.list_active()}
    except Exception as exc:                               # noqa: BLE001
        logger.info("covered: review holds unreadable: %s", exc)
        return {}


def _row(e: dict, last: Optional[dict], pending: Optional[dict], held: Optional[dict]) -> dict:
    out = {"ticker": e["ticker"], "name": e["name"], "market": e["market"], "currency": e["currency"],
           "run_id": None, "run_at": None, "rating": None, "rating_code": None, "target": None, "spot": None,
           "iv": None, "upside_pct": None, "under_review": False,
           "status": "ready" if last else ("queued" if pending else "missing"),
           "refreshing": bool(last and pending)}
    if last:
        s = _summary_for(last["run_id"], e["ticker"], last["run_at"])
        out.update({"run_id": last["run_id"], "run_at": last["run_at"], "rating": s.get("rating"),
                    "rating_code": s.get("rating_code"), "target": s.get("target"), "spot": s.get("spot"),
                    "iv": s.get("iv")})
        if held:
            out.update({"rating": "Under review", "rating_code": "UNRATED", "target": None, "iv": None,
                        "under_review": True})
        if out["target"] is not None and out["spot"]:
            out["upside_pct"] = round((out["target"] / out["spot"] - 1) * 100, 1)
    return out


def coverage_list(use_cache: bool = True) -> list[dict]:
    """Every covered name with its newest system report (or its status when there is none), in file order."""
    with _LIST_LOCK:
        if use_cache and _LIST_CACHE["v"] is not None and time.monotonic() - _LIST_CACHE["at"] < LIST_TTL_S:
            return [dict(r) for r in _LIST_CACHE["v"]]
    ensure_tables()
    reconcile_builds()
    uni = universe()
    latest = latest_system_runs([e["ticker"] for e in uni])
    pending = pending_builds()
    held = _held()
    rows = [_row(e, latest.get(e["ticker"]), pending.get(e["ticker"]), held.get(e["ticker"])) for e in uni]
    with _LIST_LOCK:
        _LIST_CACHE.update({"at": time.monotonic(), "v": rows})
    return [dict(r) for r in rows]


def covered_report(ticker: str) -> Optional[dict]:
    """The newest system report for a covered name, or None (not covered, or no system report yet)."""
    from src.data.covered_universe import entry
    e = entry(ticker)
    if e is None:
        return None
    ensure_tables()
    last = latest_system_runs([e["ticker"]]).get(e["ticker"])
    if not last:
        return None
    return _row(e, last, None, _held().get(e["ticker"]))


def status_counts() -> dict:
    """For the steward digest: names / ready / queued (in flight) / missing, what the last 24 h enqueued and lost."""
    from src.data import db
    rows = coverage_list(use_cache=False)
    since = _iso(_now() - timedelta(hours=24))
    recent = db.query("SELECT status, COUNT(*) AS n FROM covered_builds WHERE enqueued_at >= ? GROUP BY status",
                      [since]) or []
    by = {str(_g(r, "status", 0)): int(_g(r, "n", 1) or 0) for r in recent}
    lp = last_pass()
    return {
        "enabled": enabled(),
        "names": len(rows),
        "ready": sum(1 for r in rows if r["status"] == "ready"),
        "queued": sum(1 for r in rows if r["status"] == "queued" or r["refreshing"]),
        "missing": sum(1 for r in rows if r["status"] == "missing"),
        "queued_24h": sum(by.values()),
        "expired_24h": by.get("expired", 0),
        "last_pass": ({k: lp.get(k) for k in ("at", "trigger")} | {"enqueued": len(lp.get("enqueued") or [])})
        if lp else None,
    }


def format_line(c: Optional[dict]) -> Optional[str]:
    """"Coverage: 35 names, 31 ready, 4 queued tonight" for the steward digest / Slack."""
    if not c:
        return None
    if not c.get("enabled", True):
        return f"Coverage: {c.get('names', 0)} names, {c.get('ready', 0)} ready -- builds off (COVERED_UNIVERSE=off)"
    s = f"Coverage: {c.get('names', 0)} names, {c.get('ready', 0)} ready, {c.get('queued_24h', 0)} queued tonight"
    extra = []
    if c.get("missing"):
        extra.append(f"{c['missing']} missing")
    if c.get("expired_24h"):
        extra.append(f"{c['expired_24h']} build(s) expired without a report")
    return s + (f" ({'; '.join(extra)})" if extra else "")
