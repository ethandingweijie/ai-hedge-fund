"""
app/backend/services/analysis_service.py
=========================================
Wraps run_advanced_pipeline() from src/pipeline.py for web use.

Key design:
- New SQLite table `web_runs` in run_archive.db (same DB as src/memory/run_archive.py)
- run_advanced_pipeline() is synchronous — run in threading.Thread, communicate
  progress via asyncio.Queue using loop.call_soon_threadsafe
- Before running pipeline, set API keys from dict as os.environ variables
- After pipeline completes, call _compute_vgpm() from src/utils/pdf_report.py
- Store full result JSON in web_runs table
- Attempt to call save_run() from src/memory/run_archive.py for backwards compat
"""

import asyncio
import time
import json
import logging
import math
import os
import sqlite3
import sys
import threading
import uuid
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Callable, Optional

from src.utils import run_config
from src.data import db
from src.tools.ticker_canonical import ticker_match_forms

logger = logging.getLogger(__name__)

# Work that must outlive the request that started it (the report recap).
# Held here until done: the event loop keeps only a weak reference to a task,
# and an unreferenced one can be garbage-collected mid-flight.
_BACKGROUND_TASKS: set = set()


def _spawn_background(coro) -> "asyncio.Future":
    task = asyncio.ensure_future(coro)
    _BACKGROUND_TASKS.add(task)
    task.add_done_callback(_BACKGROUND_TASKS.discard)
    return task


# ── .env.local (process-wide, load once) ──────────────────────────────────────

_env_local_loaded = False
_env_local_lock = threading.Lock()


def _load_env_local_once() -> None:
    """Load .env.local into os.environ the first time only.

    Deployment config (base URLs, fallback keys) is identical for every run, so
    it belongs in os.environ. Per-run, caller-supplied values do NOT — those go
    through run_config's ContextVar overlay instead.

    No-op under pytest. tests/conftest.py deliberately strips the API keys so
    the suite cannot reach a live provider, and this loads .env.local with
    override=True — so any test that merely imports this module handed the
    keys back and re-armed live calls for everything that ran after it. That
    took the suite from 213s to 3h22m the once it happened.
    """
    if os.environ.get("PYTEST_CURRENT_TEST") or "pytest" in sys.modules:
        return
    global _env_local_loaded
    if _env_local_loaded:
        return
    with _env_local_lock:
        if _env_local_loaded:
            return
        env_local = Path(__file__).parent.parent.parent.parent / ".env.local"
        if env_local.exists():
            try:
                from dotenv import load_dotenv

                load_dotenv(env_local, override=True)
            except ImportError:
                # dotenv not installed — parse manually
                for line in env_local.read_text(encoding="utf-8").splitlines():
                    line = line.strip()
                    if line and not line.startswith("#") and "=" in line:
                        k, _, v = line.partition("=")
                        if k.strip():
                            os.environ[k.strip()] = v.strip().strip('"').strip("'")
        _env_local_loaded = True


# ── Float sanitizer ───────────────────────────────────────────────────────────

def _sanitize_floats(obj: Any) -> Any:
    """
    Recursively replace NaN / Inf / -Inf floats with None so that the result
    is compliant with RFC 7159 JSON (FastAPI's strict serializer rejects them).
    Python's json module writes bare ``NaN`` / ``Infinity`` literals by default,
    which are NOT valid JSON — this cleaner is applied both before DB writes and
    before returning to the HTTP layer.
    """
    if isinstance(obj, float):
        return None if (math.isnan(obj) or math.isinf(obj)) else obj
    if isinstance(obj, dict):
        return {k: _sanitize_floats(v) for k, v in obj.items()}
    if isinstance(obj, list):
        return [_sanitize_floats(v) for v in obj]
    return obj

# ── DB path ───────────────────────────────────────────────────────────────────

def _get_db_path() -> str:
    """Same DB as run_archive.py — run_archive.db in src/data/.
    Configurable via RUN_ARCHIVE_PATH env var for cloud deployment."""
    import os
    env_path = os.environ.get("RUN_ARCHIVE_PATH")
    if env_path:
        return env_path
    this_file = Path(__file__)
    project_root = this_file.parent.parent.parent.parent
    return str(project_root / "src" / "data" / "run_archive.db")


def _connect(path: str | None = None, **kwargs) -> sqlite3.Connection:
    """Open run_archive.db with WAL mode, NORMAL sync, and a 5-second busy timeout.

    SQLite path only. Kept importable for modules that still read their own
    SQLite tables through this connection factory.
    Production Postgres traffic goes through src.data.db — see _fetch/_exec.
    """
    conn = sqlite3.connect(path or _get_db_path(), **kwargs)
    conn.execute("PRAGMA journal_mode=WAL")
    conn.execute("PRAGMA synchronous=NORMAL")
    conn.execute("PRAGMA busy_timeout=5000")
    return conn


# ── Dual-mode execution helpers (SQLite local / Postgres production) ─────────

def _fetch(sql: str, params: list | None = None) -> list:
    """SELECT on the active backend; rows support name-based access."""
    if db.is_postgres():
        return db.query(sql, params or [])
    conn = _connect()
    conn.row_factory = sqlite3.Row
    try:
        return conn.execute(sql, params or []).fetchall()
    finally:
        conn.close()


def _fetch_one(sql: str, params: list | None = None):
    """SELECT on the active backend; first row or None."""
    rows = _fetch(sql, params)
    return rows[0] if rows else None


def _exec(sql: str, params: list | None = None) -> int:
    """Run a write statement on the active backend; returns rowcount."""
    if db.is_postgres():
        return db.execute(sql, params or [])
    conn = _connect()
    try:
        cur = conn.execute(sql, params or [])
        conn.commit()
        return cur.rowcount
    finally:
        conn.close()


def _json_field(path: str, col: str = "full_result_json") -> str:
    """Extract a JSON scalar from a TEXT column in the active dialect.

    SQLite: json_extract(col, '$.a.b')
    Postgres: col::jsonb #>> '{a,b}'
    Both return NULL when any segment of the path is absent.
    """
    if db.is_postgres():
        pg_path = "{" + ",".join(path.split(".")) + "}"
        # NULLIF guards against empty-string cells: ''::jsonb raises in PG,
        # while SQLite's json_extract('') just returns NULL.
        return f"NULLIF({col}, '')::jsonb #>> '{pg_path}'"
    return f"json_extract({col}, '$.{path}')"


def _web_runs_upsert_sql(columns: list[str]) -> str:
    """INSERT keyed on run_id that overwrites the row on conflict.

    SQLite: INSERT OR REPLACE. Postgres: ON CONFLICT (run_id) DO UPDATE.
    (DO UPDATE is strictly safer than OR REPLACE here: it only touches the
    listed columns instead of resetting every unlisted column to NULL.)
    """
    cols = ", ".join(columns)
    phs = ", ".join("?" * len(columns))
    if db.is_postgres():
        updates = ", ".join(f"{c} = EXCLUDED.{c}" for c in columns if c != "run_id")
        return (f"INSERT INTO web_runs ({cols}) VALUES ({phs}) "
                f"ON CONFLICT (run_id) DO UPDATE SET {updates}")
    return f"INSERT OR REPLACE INTO web_runs ({cols}) VALUES ({phs})"


# ── web_runs DDL ──────────────────────────────────────────────────────────────

_WEB_RUNS_DDL = """
CREATE TABLE IF NOT EXISTS web_runs (
    run_id           TEXT PRIMARY KEY,
    run_at           TEXT NOT NULL,
    ticker           TEXT NOT NULL,
    model_name       TEXT,
    archive_run_id   TEXT,
    full_result_json TEXT,
    -- summary columns (added in migration; NULL for legacy rows until backfilled)
    final_action     TEXT,
    regime           TEXT,
    sector           TEXT,
    profile_name     TEXT,
    is_checkpoint    INTEGER DEFAULT 0,
    -- Workstream A: per-phase pipeline timing JSON; NULL for legacy rows.
    phase_durations  TEXT
)
"""

_WEB_RUNS_INDEXES = [
    "CREATE INDEX IF NOT EXISTS idx_web_runs_ticker_time ON web_runs(ticker, run_at DESC)",
    "CREATE INDEX IF NOT EXISTS idx_web_runs_archive_id ON web_runs(archive_run_id)",
    "CREATE INDEX IF NOT EXISTS idx_web_runs_run_at ON web_runs(run_at DESC)",
    "CREATE INDEX IF NOT EXISTS idx_web_runs_action ON web_runs(final_action)",
    "CREATE INDEX IF NOT EXISTS idx_web_runs_sector ON web_runs(sector)",
    # Composite index supports "all Growth SaaS runs" / "all Mature SaaS"
    # queries without a table scan. Ordered (sector, profile_name) so a
    # sector-only filter can also use it (left-prefix match).
    "CREATE INDEX IF NOT EXISTS idx_web_runs_sector_profile ON web_runs(sector, profile_name)",
    "CREATE INDEX IF NOT EXISTS idx_web_runs_user_id ON web_runs(user_id)",
]

# Archive tables DDL — created by CLI pipeline but needed on cloud too
_ARCHIVE_DDL = [
    """CREATE TABLE IF NOT EXISTS runs (
        run_id TEXT PRIMARY KEY, run_at TEXT, model_name TEXT,
        regime_risk_appetite TEXT, sector TEXT
    )""",
    """CREATE TABLE IF NOT EXISTS ticker_signals (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        run_id TEXT, ticker TEXT, final_action TEXT,
        position_size_pct REAL, price_target REAL, stop_loss REAL,
        dcf_base_iv REAL, ev_upside_pct REAL, power_law_score REAL,
        value_trap_verdict TEXT, outcome TEXT, pct_change REAL
    )""",
    """CREATE TABLE IF NOT EXISTS agent_signals (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        run_id TEXT, ticker TEXT, agent_name TEXT, signal TEXT, confidence REAL
    )""",
]

# Archive runs kept for the learning layer but hidden from History. Purging a
# web report leaves its archive row behind (the 90/180-day scorers read
# runs + ticker_signals), and History would then list that row as a CLI run.
_HISTORY_HIDDEN_DDL = (
    "CREATE TABLE IF NOT EXISTS history_hidden_runs ("
    "run_id TEXT PRIMARY KEY, hidden_at TEXT)"
)

# Archive table indexes (runs + ticker_signals live in run_archive.db too)
_ARCHIVE_INDEXES = [
    "CREATE INDEX IF NOT EXISTS idx_runs_run_at ON runs(run_at DESC)",
    "CREATE INDEX IF NOT EXISTS idx_ts_run_id ON ticker_signals(run_id)",
    "CREATE INDEX IF NOT EXISTS idx_ts_ticker ON ticker_signals(ticker)",
]


def _migrate_web_runs_columns(conn: sqlite3.Connection) -> None:
    """Add summary columns to web_runs if they don't exist yet (idempotent)."""
    existing = {row[1] for row in conn.execute("PRAGMA table_info(web_runs)").fetchall()}
    migrations = [
        ("final_action",  "ALTER TABLE web_runs ADD COLUMN final_action  TEXT"),
        ("regime",        "ALTER TABLE web_runs ADD COLUMN regime         TEXT"),
        ("sector",        "ALTER TABLE web_runs ADD COLUMN sector         TEXT"),
        # v2.0.2 — profile_name as first-class column enables admin queries
        # like "all Growth SaaS runs" without a table scan over
        # full_result_json and gives the admin UI a visible sub-sector column.
        ("profile_name",  "ALTER TABLE web_runs ADD COLUMN profile_name  TEXT"),
        ("is_checkpoint", "ALTER TABLE web_runs ADD COLUMN is_checkpoint  INTEGER DEFAULT 0"),
        ("user_id",       "ALTER TABLE web_runs ADD COLUMN user_id        INTEGER"),
        # Workstream A — per-phase pipeline timing JSON. Dedicated column so
        # timing queries (avg deep-research duration, slowest phase) don't
        # have to parse the full_result_json blob. Additive-only migration.
        ("phase_durations", "ALTER TABLE web_runs ADD COLUMN phase_durations TEXT"),
    ]
    for col, sql in migrations:
        if col not in existing:
            conn.execute(sql)


def _ensure_web_runs_table():
    if db.is_postgres():
        # web_runs was created by the SQLite->Postgres data migration with the
        # full column set; backfill anything that may still be missing, then
        # make sure the indexes exist too.
        for col, definition in [
            ("final_action",    "TEXT"),
            ("regime",          "TEXT"),
            ("sector",          "TEXT"),
            ("profile_name",    "TEXT"),
            ("is_checkpoint",   "INTEGER DEFAULT 0"),
            ("user_id",         "INTEGER"),
            ("phase_durations", "TEXT"),
        ]:
            db.add_column_if_missing("web_runs", col, definition)
        for idx_sql in _WEB_RUNS_INDEXES:
            db.execute(idx_sql)
        # The CLI archive tables (runs / ticker_signals / agent_signals /
        # rotation_events / ticker_routing_cache) are owned by
        # src/memory/run_archive.py — delegate to its full-schema ensure.
        from src.memory import run_archive
        run_archive.ensure_schema()
        for idx_sql in _ARCHIVE_INDEXES:
            try:
                db.execute(idx_sql)
            except Exception:
                pass
        db.execute(_HISTORY_HIDDEN_DDL)
        return

    db_path = _get_db_path()
    os.makedirs(os.path.dirname(db_path), exist_ok=True)
    conn = _connect(db_path)
    try:
        conn.execute(_WEB_RUNS_DDL)
        _migrate_web_runs_columns(conn)
        for idx_sql in _WEB_RUNS_INDEXES:
            conn.execute(idx_sql)
        # Ensure archive tables exist (created by CLI pipeline locally,
        # but need to be bootstrapped on fresh cloud databases)
        for ddl in _ARCHIVE_DDL:
            conn.execute(ddl)
        for idx_sql in _ARCHIVE_INDEXES:
            try:
                conn.execute(idx_sql)
            except Exception:
                pass
        conn.execute(_HISTORY_HIDDEN_DDL)
        conn.commit()
    finally:
        conn.close()


def _extract_web_run_summary(result: dict, ticker: str) -> tuple[str, str, str, str]:
    """Extract (final_action, regime, sector, profile_name) from a pipeline result.

    profile_name resolution tree (first non-empty wins):
      1. state.data.profile_name                        — primary ticker
      2. state.data.profile_names[<primary_ticker>]     — multi-ticker map
      3. state.data.profile_names[<ticker>]             — argument ticker
      4. TICKER_SECTOR_LOOKUP[ticker] → second element  — deterministic fallback
    Returns "" when nothing resolves (ticker not in lookup AND state has no
    profile — rare, only for unknown foreign tickers).
    """
    try:
        data = result.get("data", {})
        tickers_list = data.get("tickers", [ticker])
        t = tickers_list[0] if tickers_list else ticker

        macro = data.get("macro_regime", {})
        regime = (
            macro.get("regime", {}).get("risk_appetite", "")
            if isinstance(macro.get("regime"), dict)
            else macro.get("risk_appetite", "")
        )

        sector = data.get("sector", "") or ""

        decisions = result.get("decisions", {})
        final_action = ""
        if isinstance(decisions, dict):
            td = decisions.get(t, {})
            final_action = td.get("action", "") or ""

        # profile_name resolution with TICKER_SECTOR_LOOKUP fallback
        profile_name = (data.get("profile_name") or "").strip()
        if not profile_name:
            profile_names_map = data.get("profile_names") or {}
            if isinstance(profile_names_map, dict):
                profile_name = (profile_names_map.get(t) or profile_names_map.get(ticker) or "").strip()
        if not profile_name:
            # Final fallback — canonical ticker lookup. Covers historic runs
            # archived before the strategic_router pre-classification feature
            # (v2.0) landed. Matches the same lookup logic needs_extractor()
            # uses for extractor gating.
            try:
                from src.data.sector_profiles import TICKER_SECTOR_LOOKUP
                entry = TICKER_SECTOR_LOOKUP.get((ticker or t).upper())
                if entry and len(entry) >= 2:
                    profile_name = (entry[1] or "").strip()
            except Exception:
                pass

        return final_action, regime, sector, profile_name
    except Exception:
        return "", "", "", ""


# ── Chain-of-thought log ──────────────────────────────────────────────────────
# The live timeline (frontend: components/report/ChainOfThought.tsx) is built
# from the progress stream. Keeping a trimmed copy here lets a completed report
# show the same trail, which is otherwise lost when the SSE connection closes.
#
# Bounded on both axes: a run emits ~177 events, and web_runs rows are read back
# whole, so the log is capped and repeated intra-phase chatter is dropped.
_PROGRESS_LOG: dict[str, list[dict]] = {}
_PROGRESS_LOG_CAP = 400


def _append_progress_log(run_id: str, event: dict) -> None:
    """Record one progress event against a run, cheaply and without raising."""
    if not run_id:
        return
    try:
        log = _PROGRESS_LOG.setdefault(run_id, [])
        if len(log) >= _PROGRESS_LOG_CAP:
            return
        # `summary` carries the descriptive text; `status` is normalised to
        # "Done" for terminal rows, so dedupe on the pair that is displayed.
        prev = log[-1] if log else None
        if prev and prev.get("phase") == event.get("phase") \
                and prev.get("summary") == event.get("summary"):
            return
        log.append({
            "phase":     event.get("phase"),
            "status":    event.get("status"),
            "summary":   event.get("summary"),
            "ticker":    event.get("ticker"),
            "timestamp": event.get("timestamp"),
            # Only the two structured payloads the timeline renders as
            # grandchildren; the rest are large result blobs already stored.
            "partial_data": {
                k: v for k, v in (event.get("partial_data") or {}).items()
                if k in ("live_search_query", "live_search_sources")
            } or None,
        })
    except Exception:  # never let telemetry break a run
        pass


def _pop_progress_log(run_id: str) -> list[dict]:
    """Read and release a run's log."""
    return _PROGRESS_LOG.pop(run_id, [])


def _peek_progress_log(run_id: str) -> list[dict]:
    return list(_PROGRESS_LOG.get(run_id, []))


def _save_partial_web_run(
    run_id: str,
    ticker: str,
    model_name: str,
    checkpoint_name: str,
    state: dict,
    user_id: Optional[int] = None,
):
    """
    Upsert a partial pipeline result into web_runs for a named checkpoint.
    The JSON carries a top-level ``"checkpoint"`` key so get_cached_run() can
    exclude these rows from the cache-hit logic.
    Uses INSERT OR REPLACE so subsequent checkpoints (and the final save) all
    land in the same row, keyed on run_id.
    """
    _ensure_web_runs_table()
    data = state.get("data", {})
    partial_result = {
        "run_id":       run_id,
        "ticker":       ticker,
        "model_name":   model_name,
        "run_at":       datetime.now(timezone.utc).isoformat(),
        "checkpoint":   checkpoint_name,   # sentinel — marks this as a partial save
        "data": {
            # ── always present ───────────────────────────────────────────
            "tickers":                     data.get("tickers", [ticker]),
            # In-progress phase timings (Workstream A) — a crashed/stuck run's
            # checkpoint row shows exactly which phases finished before failure.
            "phase_durations":             data.get("phase_durations"),
            "macro_regime":                data.get("macro_regime"),
            "raw_financials":              data.get("raw_financials"),
            "financial_statements":        data.get("financial_statements"),
            "routing_decision":            data.get("routing_decision"),
            "research_tier":               data.get("research_tier"),
            # Sector classification fields — set by strategic_router BEFORE any
            # checkpoint fires. Missing them from the subset caused the frontend
            # to render blank sector panels for runs that were still mid-pipeline
            # (checkpoint rows live in the same table as final saves and get
            # returned when users click a run before _save_web_run() replaces
            # the row with full JSON). CRM / SNOW observed without these.
            "sector":                      data.get("sector"),
            "sectors":                     data.get("sectors"),
            "profile_name":                data.get("profile_name"),
            "profile_names":               data.get("profile_names"),
            # ── checkpoint: deep_research ────────────────────────────────
            "deep_research":               data.get("deep_research"),
            "deep_research_annotated":     data.get("deep_research_annotated"),
            "deep_research_sections":      data.get("deep_research_sections"),
            "citation_registry":           data.get("citation_registry", []),
            # Sector-specific extractor outputs — populated by deep_research.py's
            # parallel extractor fan-out. Omitting these from the subset caused
            # saas_metrics / pipeline_assets / bank_metrics / reit_metrics panels
            # to render empty on any run observed pre-final-save.
            "saas_metrics":                data.get("saas_metrics"),
            "pipeline_assets":             data.get("pipeline_assets"),
            "bank_metrics":                data.get("bank_metrics"),
            "reit_metrics":                data.get("reit_metrics"),
            "dcf_calibration":             data.get("dcf_calibration"),
            "segment_scenarios":           data.get("segment_scenarios"),
            "guidance_estimates":          data.get("guidance_estimates"),   # owner, 2026-10-03
            # ── checkpoint: industry_brief ───────────────────────────────
            "industry_brief":              data.get("industry_brief"),
            # ── checkpoint: analyst signals (system agents only — the
            #    investor committee was decommissioned in M2 Track D/E) ─────
            "analyst_signals":             data.get("analyst_signals"),
            "dcf_range":                   data.get("dcf_range"),
            "peer_comparison":             data.get("peer_comparison"),
            "price_history":               data.get("price_history"),
            # ── checkpoint: final_calculation ────────────────────────────
            "scenario_analysis":           data.get("scenario_analysis"),
            "power_law_analysis":          data.get("power_law_analysis"),
            "value_trap_analysis":         data.get("value_trap_analysis"),
            "vgpm":                        data.get("vgpm"),
            "decisions":                   data.get("decisions"),
            # ── sector_card (Option B render) ───────────────────────────
            # Included in partial save so the SSE progressive UI shows the
            # card mid-run as soon as DCF + framework metrics are ready.
            # See src/data/sector_kpi_framework.render_card_payloads_for_run.
            "sector_card":                 data.get("sector_card"),
            # Chain-of-thought trail (see _PROGRESS_LOG). Written on every
            # checkpoint so a run abandoned mid-flight still keeps its trail.
            "progress_log":                _peek_progress_log(run_id),
        },
    }
    try:
        _exec(
            _web_runs_upsert_sql(
                ["run_id", "run_at", "ticker", "model_name", "archive_run_id",
                 "full_result_json", "is_checkpoint", "user_id"]
            ),
            [
                run_id,
                datetime.now().strftime("%Y-%m-%dT%H:%M:%S.%f"),
                ticker,
                model_name,
                None,
                json.dumps(_sanitize_floats(partial_result), default=str),
                1,
                user_id,
            ],
        )
        print(f"  [checkpoint] '{checkpoint_name}' saved to web_runs ({run_id[:8]})")
    except Exception as e:
        print(f"  [checkpoint] DB write failed ({checkpoint_name}): {e}")


# ── R2: checkpoint resume + cleanup ───────────────────────────────────────────

#: A checkpoint row newer than this is not resumable — it may belong to a run
#: that is STILL EXECUTING. Dedup is per-ticker since M2 Track E, so a
#: borrowed row this young can only be the live run's own checkpoint (or a
#: worker retry of it); only an abandoned row old enough to borrow from is
#: past this threshold.
_RESUME_MIN_AGE_S = 20 * 60



def _resolve_run_models(model_name: str) -> tuple[str, str]:
    """(pipeline model, provider) for a run started with `model_name`.

    qwen* -> PIPELINE_MODEL (registry model; default qwen3.8-flash) on Alibaba.
    Anything else -> the run model itself on Anthropic."""
    if not str(model_name or "").lower().startswith("qwen"):
        return model_name, "Anthropic"
    from src.llm.models import find_model_by_name
    _pm = os.environ.get("PIPELINE_MODEL", "").strip() or "qwen3.8-flash"
    _info = find_model_by_name(_pm)
    if _info is None:
        print(f"  [model-config] PIPELINE_MODEL '{_pm}' not in the registry -- qwen3.8-flash")
        _pm, _info = "qwen3.8-flash", find_model_by_name("qwen3.8-flash")
    return _pm, _info.provider.value

def _build_resume_bundle(
    ticker: str,
    model_name: str,
    current_run_id: str,
) -> Optional[dict]:
    """
    Find a recent crashed-run checkpoint row for `ticker` and shape it into a
    resume bundle the pipeline can seed its skip gates from.

    A web_runs row keeps is_checkpoint=1 only while its run is incomplete —
    the successful final save upserts the SAME row to is_checkpoint=0 — so an
    is_checkpoint=1 row inside the window is by definition an abandoned /
    crashed run whose expensive Phase 3/4 output we can reuse. The decision
    phases (risk, PM) always rerun fresh.

    Returns:
        {"checkpoint", "run_id", "run_at", "age_days", "data"} where `data`
        is the checkpoint's partial state subset (deep_research,
        industry_brief, dcf_range, ...), or None when resume is disabled or
        no qualifying row exists.

    Env knobs: RESUME_FROM_CHECKPOINT=false (kill switch),
               RESUME_WINDOW_H (default 6).
    """
    if os.environ.get("RESUME_FROM_CHECKPOINT", "true").lower() == "false":
        return None
    try:
        window_h = float(os.environ.get("RESUME_WINDOW_H", "6"))
    except ValueError:
        window_h = 6.0
    if window_h <= 0:
        return None

    try:
        _ensure_web_runs_table()
        row = _fetch_one(
            "SELECT run_id, run_at, model_name, full_result_json "
            "FROM web_runs WHERE ticker = ? AND is_checkpoint = 1 "
            "ORDER BY run_at DESC LIMIT 1",
            [ticker.upper()],
        )
    except Exception:
        return None
    if not row or not row["full_result_json"]:
        return None
    if row["run_id"] == current_run_id:
        return None  # our own in-flight row, not a crashed predecessor
    if (row["model_name"] or "") != (model_name or ""):
        return None  # outputs are model-specific; don't cross models

    # Age window [min age, window]. The run_at column is a naive local-time
    # ISO string (written with datetime.now()), so compare against the same
    # clock — production containers run UTC, where local == UTC.
    try:
        ran_at = datetime.fromisoformat(row["run_at"])
        age_s = (datetime.now().replace(tzinfo=None) - ran_at.replace(tzinfo=None)).total_seconds()
    except Exception:
        return None
    if age_s < _RESUME_MIN_AGE_S or age_s > window_h * 3600:
        return None

    try:
        payload = json.loads(row["full_result_json"])
    except Exception:
        return None
    data = payload.get("data") or {}
    tickers = data.get("tickers") or [ticker]
    if len(tickers) != 1:
        return None  # v1 resumes single-ticker runs only
    if not data.get("deep_research") and not data.get("industry_brief"):
        return None  # predates Phase 3 — nothing expensive to reuse

    return {
        "checkpoint": payload.get("checkpoint"),
        "run_id": row["run_id"],
        "run_at": row["run_at"],
        "age_days": round(age_s / 86400.0, 4),
        "data": data,
    }


# ── Run cancellation ──────────────────────────────────────────────────────────
# Pressing Cancel used to be a purely client-side reset: the browser stopped
# reading the SSE stream and forgot the run, while the server carried on to
# completion. The run then sat in web_runs at is_checkpoint=1 forever -- a
# "stale run" the user could see but never finish or clear.
#
# Cancellation is cooperative. The pipeline runs in a worker thread and cannot
# be killed safely from outside, so a cancel request sets a flag that the
# checkpoint callback checks; the run unwinds at the next boundary instead of
# being torn down mid-write.
_CANCELLED_RUNS: set[str] = set()


class RunCancelled(Exception):
    """Raised inside the pipeline thread when a cancel has been requested."""


# Cancellation is keyed by run id ONLY. It used to accept a ticker too, and
# that was unsafe both ways: a new run of the ticker had to clear the ticker
# flag at start (or every later run stopped at its first checkpoint), so a
# cancel followed by an immediate resubmit let run B wipe run A's flag and
# BOTH runs completed. The route resolves the ticker to the in-flight run id
# (it mints the id before the run starts), so a ticker is never needed here.

def request_cancel(run_id: Optional[str] = None) -> None:
    """Mark one run as cancelled; it stops at its next checkpoint."""
    if run_id:
        _CANCELLED_RUNS.add(run_id)


def is_cancelled(run_id: Optional[str] = None) -> bool:
    return bool(run_id) and run_id in _CANCELLED_RUNS


def clear_cancel(run_id: Optional[str] = None) -> None:
    """Drop the flag once a run has actually stopped."""
    if run_id:
        _CANCELLED_RUNS.discard(run_id)


def purge_run_rows(ticker: str, run_id: Optional[str] = None,
                   user_id: Optional[int] = None,
                   all_users: bool = False) -> int:
    """Delete abandoned checkpoint rows (never final rows).

    Guarded on is_checkpoint = 1 so a completed run is never removed: a
    successful run upserts its row to is_checkpoint = 0.

    With *run_id* only that run's row goes. Without it the purge is limited to
    the caller's own rows for *ticker* (``user_id`` match, plus legacy NULL
    rows); ``all_users=True`` (unauthenticated local dev) restores the old
    ticker-wide purge. A cancel used to delete every user's checkpoint rows
    for the ticker.
    """
    _ensure_web_runs_table()
    try:
        if run_id:
            return _exec(
                "DELETE FROM web_runs WHERE is_checkpoint = 1 AND run_id = ?",
                [run_id],
            )
        if all_users:
            return _exec(
                "DELETE FROM web_runs WHERE is_checkpoint = 1 AND UPPER(ticker) = UPPER(?)",
                [ticker],
            )
        if user_id is None:
            return _exec(
                "DELETE FROM web_runs WHERE is_checkpoint = 1 AND UPPER(ticker) = UPPER(?) "
                "AND user_id IS NULL",
                [ticker],
            )
        return _exec(
            "DELETE FROM web_runs WHERE is_checkpoint = 1 AND UPPER(ticker) = UPPER(?) "
            "AND (user_id = ? OR user_id IS NULL)",
            [ticker, user_id],
        )
    except Exception as exc:
        logger.warning("[cancel] purge_run_rows failed for %s: %s", ticker, exc)
        return 0


def cleanup_stale_checkpoints(retention_days: Optional[float] = None) -> int:
    """
    Delete abandoned checkpoint rows older than the retention window.

    A successful run upserts its web_runs row to is_checkpoint=0, so a row
    still carrying is_checkpoint=1 after the window is a crashed / abandoned
    run whose partial JSON nobody can resume from anymore. Final rows
    (is_checkpoint=0) are never touched. Returns the number of rows deleted.

    Env knob: CHECKPOINT_RETENTION_DAYS (default 14).
    """
    if retention_days is None:
        try:
            retention_days = float(os.environ.get("CHECKPOINT_RETENTION_DAYS", "14"))
        except ValueError:
            retention_days = 14.0
    _ensure_web_runs_table()
    # Same naive-local ISO format as the writer → lexicographic string
    # comparison is chronological on both SQLite and Postgres.
    cutoff = (datetime.now().replace(tzinfo=None) - timedelta(days=retention_days)).strftime(
        "%Y-%m-%dT%H:%M:%S.%f")
    try:
        return _exec("DELETE FROM web_runs WHERE is_checkpoint = 1 AND run_at < ?", [cutoff])
    except Exception as e:
        logger.warning("[cleanup] stale-checkpoint prune failed: %s", e)
        return 0


def _build_pt_history(ticker: str, limit: int = 12) -> list[dict]:
    """Past-run price-target track record (GS-style accountability strip).

    Per past finalized run: base IV, 12m base PT, price-at-run, decision PT
    and final action. Called BEFORE _save_web_run upserts the current run,
    so the query naturally excludes it. Returns oldest-first for left→right
    charting.
    """
    rows = _fetch(
        "SELECT run_at, full_result_json FROM web_runs "
        "WHERE UPPER(ticker) = UPPER(?) AND full_result_json IS NOT NULL "
        f"AND (is_checkpoint = 0 OR (is_checkpoint IS NULL AND "
        f"{_json_field('checkpoint')} IS NULL)) "
        "ORDER BY run_at DESC LIMIT ?",
        [ticker, limit],
    )
    out: list[dict] = []
    for row in rows:
        try:
            payload = json.loads(row["full_result_json"] or "{}")
        except (TypeError, ValueError):
            continue
        data = payload.get("data") or {}
        dr = (data.get("dcf_range") or {}).get(ticker.upper()) or {}
        base = dr.get("base") or {}
        t12 = dr.get("12m_targets") or {}
        dec = (payload.get("decisions") or {}).get(ticker.upper()) or {}
        out.append({
            "run_at": row["run_at"],
            "intrinsic_value": base.get("intrinsic_value"),
            "price_target": t12.get("base") or dec.get("price_target"),
            "decision_pt": dec.get("price_target"),
            "price_at_run": (data.get("current_prices") or {}).get(ticker.upper()),
            "action": dec.get("action"),
        })
    out.reverse()  # newest-first from SQL → oldest-first for charting
    return out


def _enrich_sotp_report_extras(run_id: str, ticker: str, result: dict) -> None:
    """Save-time report enrichment (Tier 1.2 revisions + Tier 2.6 PT history).

    Runs immediately before _save_web_run so the enrichment rides into
    ``full_result_json``. Strictly additive and exception-safe — enrichment
    must never block the save itself.
    """
    data = result.get("data") or {}
    t = ticker.upper()

    # Tier 2.6 — past-run PT track record (every ticker, SOTP or not).
    try:
        hist = _build_pt_history(t)
        if hist:
            data.setdefault("price_target_history", {})[t] = hist
    except Exception as e:
        logger.warning("[report-extras] %s: PT history build failed: %s", t, e)

    # Trust item 2 (owner, 2026-12-16): model version stamp + "since the last report" (what moved: value, price,
    # capture; model vs company vs market drivers; changelog entries in between). Never blocks the save.
    try:
        from src.memory import report_change
        if report_change.enabled():
            _prev = _fetch_one(
                "SELECT run_id, run_at, full_result_json FROM web_runs "
                "WHERE UPPER(ticker) = UPPER(?) AND run_id != ? "
                "AND full_result_json IS NOT NULL "
                f"AND (is_checkpoint = 0 OR (is_checkpoint IS NULL AND "
                f"{_json_field('checkpoint')} IS NULL)) "
                "ORDER BY run_at DESC LIMIT 1",
                [t, run_id],
            )
            from src.monitoring.canary import _comps_refreshed
            report_change.attach(run_id, t, result, dict(_prev) if _prev else None, comps_at=_comps_refreshed)
    except Exception as e:
        logger.warning("[report-extras] %s: since-last-report failed: %s", t, e)

    # Tier 1.2 — SOTP New-vs-Old assumption revisions vs the previous run.
    breakdown = ((data.get("dcf_range") or {}).get(t) or {}).get("sotp_breakdown")
    curr_snap = (breakdown or {}).get("snapshot")
    if not breakdown or not curr_snap:
        return
    try:
        from src.agents.analysis.sotp_report_extras import diff_sotp_snapshots
        prev_row = _fetch_one(
            "SELECT full_result_json FROM web_runs "
            "WHERE UPPER(ticker) = UPPER(?) AND run_id != ? "
            "AND full_result_json IS NOT NULL "
            f"AND (is_checkpoint = 0 OR (is_checkpoint IS NULL AND "
            f"{_json_field('checkpoint')} IS NULL)) "
            "ORDER BY run_at DESC LIMIT 1",
            [t, run_id],
        )
        if not prev_row:
            return
        prev_payload = json.loads(prev_row["full_result_json"] or "{}")
        prev_snap = (((prev_payload.get("data") or {}).get("dcf_range") or {})
                     .get(t) or {}).get("sotp_breakdown", {}).get("snapshot")
        revisions = diff_sotp_snapshots(prev_snap, curr_snap)
        if revisions:
            breakdown["revisions"] = revisions
            prev_run_at = prev_payload.get("run_at")
            if prev_run_at:
                breakdown["revisions_prev_run_at"] = prev_run_at
    except Exception as e:
        logger.warning("[report-extras] %s: SOTP revision diff failed: %s", t, e)


def _save_web_run(
    run_id: str,
    ticker: str,
    model_name: str,
    result: dict,
    archive_run_id: Optional[str] = None,
    user_id: Optional[int] = None,
):
    _ensure_web_runs_table()
    if not archive_run_id:
        # R2 failure surfacing: the final save reached but save_run() failed
        # upstream (it prints + returns ""), so this run has no archive link.
        logger.warning(
            "[archive] run %s (%s) saved WITHOUT archive link — save_run failed upstream",
            run_id, ticker,
        )
    final_action, regime, sector, profile_name = _extract_web_run_summary(result, ticker)
    # Workstream A — persist per-phase timing JSON in a dedicated column (it
    # also lives inside full_result_json). NULL when absent (legacy/CLI runs).
    _pd = (result.get("data") or {}).get("phase_durations") or None
    _pd_json = json.dumps(_sanitize_floats(_pd), default=str) if _pd else None
    _exec(
        _web_runs_upsert_sql(
            ["run_id", "run_at", "ticker", "model_name", "archive_run_id",
             "full_result_json", "final_action", "regime", "sector",
             "profile_name", "phase_durations", "is_checkpoint", "user_id"]
        ),
        [
            run_id,
            # Store as plain ISO without tz suffix so string sort is consistent
            # with CLI archive timestamps (both naive local-time strings).
            datetime.now().strftime("%Y-%m-%dT%H:%M:%S.%f"),
            ticker,
            model_name,
            archive_run_id,
            json.dumps(_sanitize_floats(result), default=str),
            final_action or None,
            regime or None,
            sector or None,
            profile_name or None,
            _pd_json,
            0,
            user_id,
        ],
    )

    # Invalidate screener caches so the new pipeline VGPM is reflected immediately
    try:
        from app.backend.services.screener_service import invalidate_for_ticker
        invalidate_for_ticker(ticker)
    except Exception:
        pass

    # If this ticker is on the watchlist, push the authoritative pipeline VGPM
    # straight into the watchlist table so it's visible on next page load.
    try:
        from app.backend.services.watchlist_service import is_in_watchlist, refresh_ticker_vgpm
        if is_in_watchlist(ticker):
            refresh_ticker_vgpm(ticker)
    except Exception:
        pass


# ── Cache helper ──────────────────────────────────────────────────────────────

def provider_family(model_name: Optional[str]) -> str:
    """'qwen' for Qwen runs, 'claude' for everything else.

    Mirrors _resolve_run_models: a model id starting with "qwen" runs on
    Alibaba, anything else on Anthropic. The landing-page provider toggle
    picks between the two, so the run cache must never hand one family's
    run to a request for the other.
    """
    return "qwen" if str(model_name or "").strip().lower().startswith("qwen") else "claude"


def get_cached_run(
    ticker: str,
    within_minutes: int = 30,
    user_id: Optional[int] = None,
    model_name: Optional[str] = None,
) -> Optional[dict]:
    """
    Return the most recent completed web run for *ticker* if it was created
    within *within_minutes* minutes ago, otherwise None.

    Scoped to the caller: only runs owned by *user_id* (``user_id IS NULL``
    rows for an anonymous caller) and of the same provider family as
    *model_name* (see provider_family). Unscoped, a second user was handed
    another user's run id -- which get_run_result then 404s on ownership --
    and could not start their own run for 30 minutes; and flipping the
    Qwen/Anthropic toggle silently served the other provider's run.

    Selects only the identifying columns: callers need run_id/run_at, and
    parsing the full result blob here cost a multi-MB json.loads per request.
    """
    _ensure_web_runs_table()
    cutoff = (datetime.now() - timedelta(minutes=within_minutes)).strftime(
        "%Y-%m-%dT%H:%M:%S.%f"
    )
    where = [
        "ticker = ?",
        "run_at >= ?",
        "full_result_json IS NOT NULL",
        f"{_json_field('checkpoint')} IS NULL",
    ]
    params: list = [ticker.upper(), cutoff]
    if user_id is None:
        where.append("user_id IS NULL")
    else:
        where.append("user_id = ?")
        params.append(user_id)
    # LIKE pattern goes in as a parameter: a literal % in the SQL text breaks
    # psycopg's placeholder parsing.
    if provider_family(model_name) == "qwen":
        where.append("LOWER(COALESCE(model_name, '')) LIKE ?")
    else:
        where.append("LOWER(COALESCE(model_name, '')) NOT LIKE ?")
    params.append("qwen%")
    row = _fetch_one(
        "SELECT run_id, run_at, ticker FROM web_runs WHERE "
        + " AND ".join(where)
        + " ORDER BY run_at DESC LIMIT 1",
        params,
    )
    if row is None:
        return None

    return {
        "run_id": row["run_id"],
        "run_at": row["run_at"],
        "ticker": row["ticker"],
    }


def get_research_sources(run_id: str) -> Optional[dict]:
    """{user_id, ticker, industry_brief, deep_research} of a stored web run, or None. The research summary is built
    from these, never from text the client sends (security review 2026-12-09, B3)."""
    _ensure_web_runs_table()
    row = _fetch_one("SELECT user_id, full_result_json FROM web_runs WHERE run_id = ?", [run_id])
    if row is None or not row["full_result_json"]:
        return None
    try:
        payload = json.loads(row["full_result_json"])
    except Exception:
        return None
    data = payload.get("data") or {}
    tickers = data.get("tickers") or ([payload["ticker"]] if payload.get("ticker") else [])
    return {"user_id": row["user_id"], "ticker": (tickers[0] if tickers else None),
            "industry_brief": data.get("industry_brief") or "", "deep_research": data.get("deep_research") or ""}


def get_run_meta(run_id: str) -> Optional[dict]:
    """{user_id, model_name} of a web_runs row (checkpoint or final), or None."""
    _ensure_web_runs_table()
    row = _fetch_one(
        "SELECT user_id, model_name FROM web_runs WHERE run_id = ?", [run_id]
    )
    if row is None:
        return None
    return {"user_id": row["user_id"], "model_name": row["model_name"]}


# ── Delete helper ─────────────────────────────────────────────────────────────

def _hide_from_history(run_id: str) -> bool:
    """Add an archive run id to history_hidden_runs. False when it was already hidden."""
    if _fetch_one("SELECT run_id FROM history_hidden_runs WHERE run_id = ?", [run_id]):
        return False
    _exec("INSERT INTO history_hidden_runs (run_id, hidden_at) VALUES (?, ?)",
          [run_id, datetime.now(timezone.utc).isoformat(timespec="seconds")])
    return True


def delete_run(run_id: str, user_id: int = None) -> bool:
    """
    Delete a run from the user's History -- a SOFT delete for the learning layer.

    With a user_id, only that user's own runs can be deleted; system runs (user_id IS NULL: the covered
    universe) cannot (security review 2026-12-09, B1 -- any account could delete the covered reports).
    user_id=None is the privileged path (admin route, admin users, tests).

    What goes: the web_runs row (the report the user asked to remove).
    What stays: the archive rows (runs, ticker_signals, agent_signals) and the
    run_features ledger. They are the prediction the outcome sweep labels at
    30/90/180/365 days; a hard delete here is how production lost every
    Sep-Oct 2026 archive row before its first long-horizon label. The archive
    run id is added to history_hidden_runs so History does not list it as a CLI
    run in place of the deleted report.

    Returns True if the run was removed from History, False if run_id was not
    found, not owned, or already hidden.
    """
    _ensure_web_runs_table()

    # ── 1. Web run ───────────────────────────────────────────────────────
    row = _fetch_one(
        "SELECT archive_run_id, user_id FROM web_runs WHERE run_id = ?", [run_id]
    )

    if row is not None:
        # Ownership check: a user deletes only their own run; NULL-owner (system) rows only on the privileged path
        run_user_id = row["user_id"]
        if user_id is not None and run_user_id != user_id:
            return False  # Not the owner — deny deletion

        archive_id = row["archive_run_id"]
        _exec("DELETE FROM web_runs WHERE run_id = ?", [run_id])
        if archive_id:
            _hide_from_history(archive_id)
        return True

    # ── 2. CLI-only run (no web_runs entry): hide, never delete ──────────
    if _fetch_one("SELECT run_id FROM runs WHERE run_id = ?", [run_id]) is None:
        return False
    return _hide_from_history(run_id)


# ── Public read helpers ───────────────────────────────────────────────────────

def _attach_risk_metrics(payload: dict) -> None:
    """Owner, 2026-11-27: runs saved before data.risk_metrics existed get the Balance sheet & risk
    card on read, assembled from the values the stored payload already holds (no network). A run
    that carries the block is left as saved. The stored value-trap verdict is never rewritten on
    read: the decision was made on it. Idempotent; never raises."""
    try:
        data = payload.get("data")
        if not isinstance(data, dict):
            return
        from src.agents.analysis.risk_metrics import assemble_risk_metrics
        rm = data.get("risk_metrics")
        rm = dict(rm) if isinstance(rm, dict) else {}
        tickers = list(data.get("tickers") or []) or ([payload["ticker"]] if payload.get("ticker") else [])
        from src.agents.analysis.risk_metrics import fix_adv_symbol
        for t in tickers:
            if not rm.get(t):
                rm[t] = {**assemble_risk_metrics(data, t, as_of=payload.get("run_at")), "assembled_on_read": True}
            else:
                fix_adv_symbol(rm[t], ((data.get("dcf_range") or {}).get(t) or {}))
        if rm:
            data["risk_metrics"] = rm
    except Exception as exc:                               # noqa: BLE001
        logger.warning("risk metrics on read skipped: %s", exc)


def _attach_quality_price(payload: dict) -> None:
    """Owner, 2026-12-03 (P1-6): the Valuation tab's quality-vs-price scatter, built on read from the peers the
    valuation froze into the run (dcf_range.multiples_used members) -- no network, the stored run is never
    rewritten. Runs older than the member freeze read the basket's latest members, and say so. Never raises."""
    try:
        from src.data import quality_price as _qp
        from src.data.regional_comps import load_members as _lm
        _qp.attach_to_payload(payload, load_members=_lm)
    except Exception as exc:                               # noqa: BLE001
        logger.warning("quality vs price on read skipped: %s", exc)


def _attach_statement_forecast(payload: dict) -> None:
    """Owner, 2026-10-04: the Financials tab prints FY+1E..FY+5E beside the reported years on
    web and mobile. The forecast is the run's own three-statement model (dcf_range[ticker]
    .three_statements), mapped onto the reported rows by the same function the PDF uses.
    Runs AFTER an estimate override is applied on read, so the columns follow the user's
    estimates exactly as the PDF and the workbook do. Idempotent; never raises."""
    try:
        data = payload.get("data")
        if not isinstance(data, dict):
            return
        fs = data.get("financial_statements")
        if not isinstance(fs, dict) or not fs.get("statements"):
            return
        dr = data.get("dcf_range") if isinstance(data.get("dcf_range"), dict) else {}
        tickers = data.get("tickers") or []
        cand = [t for t in ([payload.get("ticker")] + list(tickers)) if t]
        entry = next((dr[t] for t in cand if isinstance(dr.get(t), dict)), None)
        if entry is None:
            real = [v for k, v in dr.items() if isinstance(v, dict) and (v.get("base") or v.get("three_statements"))]
            entry = real[0] if len(real) == 1 else {}
        from src.tools.financial_statements import attach_forecast, relayout_statements, repair_statements
        # The layout follows the valuation's final profile through report_families, the PDF's routing
        # (2026-11-27: Visa and SGX were stored on the bank layout); bank total income on one derivation.
        tk = next((t for t in cand if isinstance(dr.get(t), dict)), cand[0] if cand else None)
        profile = ((entry or {}).get("profile")
                   or ((data.get("profile_names") or {}).get(tk) if tk else None)
                   or data.get("profile_name") or "")
        sector = ((data.get("sectors") or {}).get(tk) if tk else None) or data.get("sector") or ""
        fs = relayout_statements(fs, data.get("raw_financials"), sector=sector, profile=profile)
        # Archived runs predate the period-key and comparability fixes (2026-11-27) and replay as stored.
        fs = repair_statements(fs)
        data["financial_statements"] = attach_forecast(
            fs, entry.get("three_statements"), override=entry.get("estimate_override"))
    except Exception as exc:                               # noqa: BLE001
        logger.debug("[statements] forecast columns skipped: %s", exc)


def _hydrate_financial_statements(run_id: str, payload: dict) -> None:
    """Fill in the three-statement view for runs whose stored blob predates it.

    `full_result_json` is returned verbatim, and it is built from an explicit
    allowlist in src/pipeline.py that did not list `financial_statements`
    until it was fixed. Those runs still persisted the statements to
    `ticker_signals.financial_statements_json`, so the data exists — it just
    is not in the blob the API hands back.

    Reads only when the blob lacks the key, so a current run costs nothing.
    Mutates `payload` in place; failures are swallowed because a missing
    display card must never take down the report.
    """
    try:
        data = payload.get("data")
        if not isinstance(data, dict) or data.get("financial_statements"):
            return
        archive_id = data.get("_archive_run_id")
        if not archive_id:
            row = _fetch_one(
                "SELECT archive_run_id FROM web_runs WHERE run_id = ?", [run_id]
            )
            archive_id = row["archive_run_id"] if row else None
        if not archive_id:
            return
        ts = _fetch_one(
            "SELECT financial_statements_json FROM ticker_signals "
            "WHERE run_id = ? AND financial_statements_json IS NOT NULL",
            [archive_id],
        )
        if ts and ts["financial_statements_json"]:
            data["financial_statements"] = json.loads(
                ts["financial_statements_json"]
            )
    except Exception:
        pass


def get_run_result(run_id: str, user_id: int = None, apply_overrides: bool = True) -> Optional[dict]:
    """
    Return full result dict for a run.
    Checks web_runs first (full JSON stored); falls back to reconstructing
    from the CLI archive tables (runs + ticker_signals + agent_signals).
    Ownership: user can only access their own runs (legacy runs visible to all).
    """
    _ensure_web_runs_table()

    # ── 1. Try web_runs (full JSON) ───────────────────────────────────────
    row = _fetch_one(
        "SELECT full_result_json, user_id, run_at FROM web_runs WHERE run_id = ?",
        [run_id],
    )
    if row and row["full_result_json"]:
        # Ownership check: only owner can access (legacy runs have NULL user_id)
        run_user_id = row["user_id"]
        if run_user_id is not None and user_id is not None and run_user_id != user_id:
            return None  # Not the owner — deny access
        _payload = json.loads(row["full_result_json"])
        _hydrate_financial_statements(run_id, _payload)
        # Owner, 2026-12-07: past runs' three-statement models are rebuilt on read on the current basis (opex as
        # reported, R&D and SG&A split), holding every figure the valuation reads; before the overrides, so a
        # saved override rebuilds on the same basis. The stored run is never rewritten.
        try:
            from src.agents.analysis.three_statement import refresh_payload_on_read as _refresh_statements
            _refresh_statements(_payload)
        except Exception as _ts_exc:  # noqa: BLE001
            logger.info("statement refresh on read failed for %s: %s", run_id, _ts_exc)
        # Owner, 2026-12-07: trace step 9 of a run stored before the LOE fix printed the un-eroded growth; it is
        # re-rendered from the forecast's own recorded schedules (the path the DCF ran), never recomputed.
        from src.agents.analysis.guidance_forecast import trace_on_read as _trace_on_read
        _trace_on_read(_payload)
        # Owner, 2026-10-03 (interactive agent): a user's accepted estimate override is applied on
        # read, never written into the stored run, so web, PDF and Excel agree and a revert is a delete.
        if apply_overrides:
            from app.backend.services import estimate_override_service as _eo
            _eo.apply_saved(run_id, _payload)
        _attach_statement_forecast(_payload)
        _attach_risk_metrics(_payload)
        _attach_quality_price(_payload)
        # Owner, 2026-12-04: corrected research figures, method notes and unrated echoes are not data limitations,
        # and the biopharma routing is not a misclassification; runs published before the rule are tidied on read.
        from src.utils.report_disclosures import tidy_on_read as _tidy_disclosures
        _tidy_disclosures(_payload)
        # Owner, 2026-12-02 (filing watcher): material filings made after this report, attached on read so web, mobile
        # and PDF all say what the numbers do not reflect yet. The stored run is never rewritten.
        try:
            from app.backend.services import filing_watcher as _fw
            _fw.attach_to_payload(_payload, row["run_at"])
        except Exception as _fw_exc:  # noqa: BLE001
            logger.info("filing watch attach failed for %s: %s", run_id, _fw_exc)
        # P1-4 (owner, 2026-12-03): guidance track record -- past guides for this ticker matched to what was then
        # reported, attached on read (data.guidance_track, read by web, mobile and PDF); cached per ticker per day.
        try:
            from src.memory import guidance_track as _gt
            _gt.attach_to_payload(_payload, row["run_at"])
        except Exception as _gt_exc:  # noqa: BLE001
            logger.info("guidance track attach failed for %s: %s", run_id, _gt_exc)
        # Owner, 2026-12-02: an owner review hold withdraws the rating and target on read (protective; never a number).
        try:
            from app.backend.services import review_holds as _rh
            _rh.attach(_payload)
        except Exception as _rh_exc:  # noqa: BLE001
            logger.warning("review hold attach failed for %s: %s", run_id, _rh_exc)
        # Owner, 2026-12-03 (P0-2): every key number and research claim traced to its source, built on read from what
        # the stored run already carries (after the filing watch, whose filings are sources too). Never a network call.
        from src.utils.source_registry import attach_sources as _attach_sources
        _attach_sources(_payload)
        return _sanitize_floats(_payload)

    # ── 2. Try reconstructing from CLI archive tables ─────────────────────
    run_row = _fetch_one(
        "SELECT * FROM runs WHERE run_id = ?", [run_id]
    )
    if not run_row:
        return None

    tickers: list[str] = json.loads(run_row["tickers"] or "[]")
    ticker = tickers[0] if tickers else ""

    # Ticker signals
    ts = _fetch_one(
        "SELECT * FROM ticker_signals WHERE run_id = ? AND ticker = ?",
        [run_id, ticker],
    )

    # Agent signals
    agent_rows = _fetch(
        "SELECT * FROM agent_signals WHERE run_id = ? AND ticker = ?",
        [run_id, ticker],
    )

    # Reconstruct analyst_signals dict (system agents — the investor
    # committee was decommissioned in M2 Track D/E; historical rows may
    # still carry investor keys)
    analyst_signals: dict = {}
    for ag in agent_rows:
        analyst_signals[ag["agent_key"]] = {
            ticker: {
                "signal":         ag["signal"],
                "conviction":     ag["conviction"],
                "price_target":   ag["price_target"],
                "time_horizon":   ag["time_horizon"],
                "thesis_summary": ag["thesis_summary"],
                "key_risks":      json.loads(ag["key_risks"] or "[]"),
            }
        }

    # Reconstruct decisions dict
    decisions: dict = {}
    if ts:
        decisions[ticker] = {
            "action":            ts["final_action"],
            "position_size_pct": ts["position_size_pct"],
            "price_target":      ts["price_target"],
            "stop_loss":         ts["stop_loss"],
            "entry_range":       [ts["entry_range_low"], ts["entry_range_high"]],
            "time_horizon":      ts["time_horizon"],
            "rationale":         ts["pm_rationale"],
        }

    # ── v3 JSON blobs (use rich data if stored, fall back to scalar stubs) ─
    def _load_json_col(col_name: str) -> Optional[dict]:
        val = ts[col_name] if ts else None
        if val:
            try:
                return json.loads(val)
            except Exception:
                pass
        return None

    # Scenario analysis
    scenario_full = _load_json_col("scenario_json")
    if scenario_full:
        scenario_analysis: dict = {ticker: scenario_full}
    elif ts and ts["ev_upside_pct"] is not None:
        scenario_analysis = {
            ticker: {
                "upside_pct":    ts["ev_upside_pct"],
                "expected_value": None,
                "current_price": ts["price_at_run"],
                "bull": {"fair_value": None, "probability": 0.25, "assumptions": ""},
                "base": {"fair_value": None, "probability": 0.50, "assumptions": ""},
                "bear": {"fair_value": None, "probability": 0.25, "assumptions": ""},
            }
        }
    else:
        scenario_analysis = {}

    # Power law analysis
    pl_full = _load_json_col("power_law_json")
    if pl_full:
        power_law_analysis: dict = {ticker: pl_full}
    elif ts and ts["power_law_score"] is not None:
        power_law_analysis = {
            ticker: {"total_score": ts["power_law_score"], "score": ts["power_law_score"]}
        }
    else:
        power_law_analysis = {}

    # Raw financials
    raw_financials: dict = _load_json_col("raw_financials_json") or {}

    # Three statements with derived growth, profile-aware layout.
    financial_statements: dict = _load_json_col("financial_statements_json") or {}

    # Citation audit
    ca_full = _load_json_col("citation_audit_json")
    citation_audit: dict = {ticker: ca_full} if ca_full else {}

    # VGPM
    vgpm_full = _load_json_col("vgpm_json")
    vgpm: dict = {ticker: vgpm_full} if vgpm_full else {}

    # DCF range — all three scenario intrinsic values (bear/bull added in v3)
    dcf_range: dict = {}
    if ts and ts["dcf_base_iv"]:
        dcf_range[ticker] = {
            "wacc": ts["dcf_wacc"],
            "base": {"intrinsic_value": ts["dcf_base_iv"]},
            "bear": {"intrinsic_value": ts["dcf_bear_iv"] if "dcf_bear_iv" in ts.keys() else None},
            "bull": {"intrinsic_value": ts["dcf_bull_iv"] if "dcf_bull_iv" in ts.keys() else None},
        }

    # Intelligence stubs from scalar columns
    intel: dict = {}
    if ts:
        intel["insider_activity_agent"] = {
            ticker: {"signal": ts["insider_signal"], "summary": ts["insider_signal"] or ""}
        }
        intel["analyst_revision_agent"] = {
            ticker: {"revision_direction": ts["revision_direction"]}
        }
        intel["news_sentiment_agent"] = {
            ticker: {"signal": ts["news_signal"]}
        }
        intel["earnings_quality_agent"] = {
            ticker: {
                "quality_verdict":       ts["eq_quality_verdict"],
                "overall_quality_score": ts["eq_quality_score"],
            }
        }
        intel["short_interest_agent"] = {
            ticker: {
                "signal":          ts["si_signal"],
                "short_float_pct": ts["si_short_float_pct"],
                "squeeze_risk":    bool(ts["si_squeeze_risk"]),
                "crowded_trade":   bool(ts["si_crowded_trade"]),
            }
        }

    # Value trap
    value_trap_analysis: dict = {}
    if ts and ts["value_trap_verdict"]:
        value_trap_analysis[ticker] = {"overall_verdict": ts["value_trap_verdict"]}

    # Sector card (Option B render — v3.3). When the column is missing
    # (very old runs predating the v3.3 migration) sqlite3.Row raises
    # IndexError on string lookup, hence the .keys() guard.
    sector_card: dict = {}
    if ts and "sector_card_json" in ts.keys():
        sc_full = _load_json_col("sector_card_json")
        if sc_full:
            sector_card[ticker] = sc_full

    # Macro regime
    macro_regime: dict = {
        "risk_appetite":     run_row["regime_risk_appetite"],
        "rate_direction":    run_row["regime_rate_direction"],
        "volatility_regime": run_row["regime_volatility"],
        "dollar_trend":      run_row["regime_dollar"],
        "recession_risk":    run_row["regime_recession_risk"],
    }

    result = {
        "run_id":     run_id,
        "ticker":     ticker,
        "model_name": run_row["model_name"],
        "run_at":     run_row["run_at"],
        "source":     "cli_archive",
        "data": {
            "tickers":            tickers,
            "sector":             run_row["sector"],
            "macro_regime":       macro_regime,
            "analyst_signals":    {**analyst_signals, **intel},
            "scenario_analysis":  scenario_analysis,
            "dcf_range":          dcf_range,
            "value_trap_analysis":value_trap_analysis,
            "power_law_analysis": power_law_analysis,
            "raw_financials":     raw_financials,
            "financial_statements": financial_statements,
            "citation_audit":     citation_audit,
            "industry_brief":          run_row["industry_brief_text"] or "",
            "deep_research":           run_row["deep_research_text"] or "",
            "deep_research_annotated": run_row["deep_research_text"] or "",
            "deep_research_sections":  {},
            # v3.3 — sector valuation card (Option B render).
            "sector_card":             sector_card,
        },
        "decisions": decisions,
        "vgpm":      vgpm,
    }
    from src.utils.source_registry import attach_sources as _attach_sources
    _attach_sources(result)                                # P0-2: the sources this reconstruction still carries
    return result


def get_history(
    ticker: Optional[str] = None,
    sector: Optional[str] = None,
    regime: Optional[str] = None,
    action: Optional[str] = None,
    outcome: Optional[str] = None,
    date_from: Optional[str] = None,
    date_to: Optional[str] = None,
    page: int = 1,
    page_size: int = 20,
    user_id: Optional[int] = None,
    own_only: bool = False,
) -> dict:
    """
    Return a unified paginated history from both sources:
      - web_runs   : runs triggered via the web UI (full_result_json available)
      - runs / ticker_signals : CLI pipeline runs already in the archive
    Web runs that were also saved to the archive (archive_run_id set) are only
    shown once (from web_runs) to avoid duplicates.

    Fast path: summary columns (final_action, regime, sector, is_checkpoint) on
    web_runs allow SQL-level filtering and COUNT(*) without loading full_result_json.
    Only the page slice fetches the JSON blob for VGPM grade extraction.
    Legacy rows (NULL summary cols) fall back to json_extract so nothing is lost.
    """
    _ensure_web_runs_table()
    offset = (page - 1) * page_size

    # ── 1. Web runs — filter without loading full_result_json ─────────────
    web_where: list[str] = [
        # Exclude checkpoint rows: prefer the fast column; fall back to a JSON
        # field extraction for legacy rows where is_checkpoint is NULL.
        f"(w.is_checkpoint = 0 OR (w.is_checkpoint IS NULL AND "
        f"{_json_field('checkpoint', col='w.full_result_json')} IS NULL))",
        # Historical DD exclusion: the auto-DD feature was removed on
        # 2026-08-17, but legacy DD-triggered rows remain in web_runs.
        # This filter keeps them out of the user-facing report list.
        "(w.model_name IS NULL OR "
        "(w.model_name NOT LIKE ? AND w.model_name != 'synthetic-dd-trigger'))",
    ]
    # NB: 'dd_%' is passed as a PARAM — a literal % in the SQL text would be
    # parsed as a placeholder prefix by psycopg and raise ProgrammingError.
    web_params: list[Any] = ["dd_%"]

    if ticker:
        # Match every form the row might hold. Runs are stored canonicalised
        # ("2888" -> "02888.HK"), so filtering on the raw form alone returned
        # zero rows — which the frontend's completion check reads as "still
        # running", leaving an ongoing card next to the run's own finished
        # report. Rows written before ingest canonicalisation can still hold
        # the raw form, so both are matched.
        _t_forms = ticker_match_forms(ticker)
        web_where.append(
            "UPPER(w.ticker) IN (" + ", ".join(["UPPER(?)"] * len(_t_forms)) + ")"
        )
        web_params.extend(_t_forms)
    if date_from:
        web_where.append("w.run_at >= ?")
        web_params.append(date_from)
    if date_to:
        web_where.append("w.run_at <= ?")
        web_params.append(date_to + "T23:59:59")
    if action:
        # Use summary column when populated; fall back to JSON field for legacy rows
        web_where.append(
            "(UPPER(w.final_action) = UPPER(?) OR "
            "(w.final_action IS NULL AND "
            f"UPPER({_json_field('decisions', col='w.full_result_json')}) LIKE UPPER(?)))"
        )
        web_params.extend([action, f"%{action}%"])
    if regime:
        web_where.append(
            "(UPPER(w.regime) = UPPER(?) OR "
            "(w.regime IS NULL AND "
            f"UPPER({_json_field('data.macro_regime.risk_appetite', col='w.full_result_json')}) = UPPER(?)))"
        )
        web_params.extend([regime, regime])
    if own_only:
        # Privacy fix (owner, 2026-12-09): a member's history is THEIR runs only -- never system runs (user_id NULL:
        # the covered universe), unowned legacy rows, or the CLI archive. No user -> nothing.
        if user_id is None:
            web_where.append("1 = 0")
        else:
            web_where.append("w.user_id = ?")
            web_params.append(user_id)
    elif user_id is not None:
        # Admin view: this user's runs plus system / legacy runs with no owner
        web_where.append("(w.user_id = ? OR w.user_id IS NULL)")
        web_params.append(user_id)

    if sector:
        web_where.append(
            "(UPPER(w.sector) = UPPER(?) OR "
            "(w.sector IS NULL AND "
            f"UPPER({_json_field('data.sector', col='w.full_result_json')}) = UPPER(?)))"
        )
        web_params.extend([sector, sector])

    web_where_sql = "WHERE " + " AND ".join(web_where)

    # COUNT without JSON load — instant with idx_web_runs_run_at
    _cnt = _fetch_one(
        f"SELECT COUNT(*) AS n FROM web_runs w {web_where_sql}", web_params
    )
    web_total: int = _cnt["n"] if _cnt else 0

    # Fetch metadata only (no full_result_json) for all matching rows → used for total
    web_meta_rows = _fetch(
        f"SELECT w.run_id, w.run_at, w.ticker, w.model_name, "
        f"w.final_action, w.regime, w.sector "
        f"FROM web_runs w {web_where_sql} ORDER BY w.run_at DESC",
        web_params,
    )

    # ── 2. CLI archive runs (exclude any already imported via web) ────────
    imported_archive_ids = set(
        r["archive_run_id"]
        for r in _fetch(
            "SELECT archive_run_id FROM web_runs WHERE archive_run_id IS NOT NULL"
        )
    )

    cli_where: list[str] = ["r.run_id NOT IN ({})".format(
        ",".join("?" * len(imported_archive_ids)) if imported_archive_ids else "'__none__'"
    )]
    cli_params: list[Any] = list(imported_archive_ids)
    cli_where.append("r.run_id NOT IN (SELECT run_id FROM history_hidden_runs)")
    if own_only:
        cli_where.append("1 = 0")                  # the CLI archive belongs to no member

    if ticker:
        # Same tolerant match as the web_runs filter above — CLI archive rows
        # are keyed by the same canonical ticker.
        _t_forms_cli = ticker_match_forms(ticker)
        cli_where.append(
            "UPPER(ts.ticker) IN (" + ", ".join(["UPPER(?)"] * len(_t_forms_cli)) + ")"
        )
        cli_params.extend(_t_forms_cli)
    if date_from:
        cli_where.append("r.run_at >= ?")
        cli_params.append(date_from)
    if date_to:
        cli_where.append("r.run_at <= ?")
        cli_params.append(date_to + "T23:59:59")
    if regime:
        cli_where.append("UPPER(r.regime_risk_appetite) = UPPER(?)")
        cli_params.append(regime)
    if action:
        cli_where.append("UPPER(ts.final_action) = UPPER(?)")
        cli_params.append(action)
    if outcome:
        cli_where.append("UPPER(ts.outcome) = UPPER(?)")
        cli_params.append(outcome)
    if sector:
        cli_where.append("UPPER(r.sector) = UPPER(?)")
        cli_params.append(sector)

    cli_where_sql = "WHERE " + " AND ".join(cli_where)

    _cli_select = f"""
        SELECT
            r.run_id, r.run_at, ts.ticker, r.model_name,
            r.regime_risk_appetite  AS regime,
            r.sector                AS sector,
            r.research_as_of,
            ts.final_action, ts.position_size_pct, ts.price_target, ts.stop_loss,
            ts.dcf_base_iv, ts.ev_upside_pct, ts.power_law_score,
            ts.value_trap_verdict,  ts.outcome, ts.pct_change,
            'cli' AS source
        FROM ticker_signals ts
        JOIN runs r ON r.run_id = ts.run_id
        {cli_where_sql}
        ORDER BY r.run_at DESC
    """
    try:
        cli_rows = _fetch(_cli_select, cli_params)
        _cli_has_research_as_of = True
    except Exception:
        # Pre-M2-A2 schema without runs.research_as_of — retry without the
        # column rather than failing the whole history endpoint.
        cli_rows = _fetch(_cli_select.replace("r.research_as_of,\n            ", ""),
                          cli_params)
        _cli_has_research_as_of = False

    # ── 3. Merge metadata (no JSON) + sort → determine page slice ─────────
    web_light: list[dict] = [
        {
            "run_id":     r["run_id"],
            "run_at":     r["run_at"],
            "ticker":     r["ticker"],
            "model_name": r["model_name"],
            "source":     "web",
            # summary cols present on new rows; None on legacy rows
            "_final_action": r["final_action"],
            "_regime":       r["regime"],
            "_sector":       r["sector"],
        }
        for r in web_meta_rows
    ]

    cli_light: list[dict] = [
        {
            "run_id":           row["run_id"],
            "run_at":           row["run_at"],
            "ticker":           row["ticker"],
            "model_name":       row["model_name"],
            "source":           "cli",
            "regime":           row["regime"] or "",
            "sector":           row["sector"] or "",
            "final_action":     row["final_action"] or "",
            "position_size_pct": row["position_size_pct"],
            "price_target":     row["price_target"],
            "stop_loss":        row["stop_loss"],
            "dcf_base_iv":      row["dcf_base_iv"],
            "ev_upside_pct":    row["ev_upside_pct"],
            "power_law_score":  row["power_law_score"],
            "value_trap_verdict": row["value_trap_verdict"],
            "outcome":          row["outcome"] or "PENDING",
            "pct_change":       row["pct_change"],
            "vgpm_grades":      {},
            # M2 Track A2 content age (NULL → frontend falls back to run_at)
            "research_as_of":   (row["research_as_of"]
                                 if _cli_has_research_as_of else None),
        }
        for row in cli_rows
    ]

    all_light = web_light + cli_light

    # ISO timestamp sort — strip tz suffix so naive and aware strings compare equal
    all_light.sort(key=lambda x: x["run_at"][:26], reverse=True)

    total = len(all_light)
    page_slice = all_light[offset: offset + page_size]

    # ── 4. Enrich only the page slice — fetch JSON just for those run_ids ──
    web_page_ids = [
        item["run_id"] for item in page_slice if item["source"] == "web"
    ]
    json_by_id: dict[str, str] = {}
    if web_page_ids:
        placeholders = ",".join("?" * len(web_page_ids))
        for row in _fetch(
            f"SELECT run_id, full_result_json FROM web_runs WHERE run_id IN ({placeholders})",
            web_page_ids,
        ):
            json_by_id[row["run_id"]] = row["full_result_json"]

    page_items: list[dict] = []
    for item in page_slice:
        if item["source"] != "web":
            page_items.append(item)
            continue

        enriched: dict = {
            "run_id":     item["run_id"],
            "run_at":     item["run_at"],
            "ticker":     item["ticker"],
            "model_name": item["model_name"],
            "source":     "web",
            "final_action": item["_final_action"] or "",
            "regime":       item["_regime"] or "",
            "sector":       item["_sector"] or "",
            # M2 Track A2 content age — deep_research writes it into
            # state["data"]; absent on legacy runs (NULL → run_at fallback)
            "research_as_of": None,
        }

        raw_json = json_by_id.get(item["run_id"])
        if raw_json:
            try:
                result = _sanitize_floats(json.loads(raw_json))
                data = result.get("data", {})
                tickers_list = data.get("tickers", [item["ticker"]])
                t = tickers_list[0] if tickers_list else item["ticker"]

                enriched["research_as_of"] = data.get("research_as_of")

                # Fill summary fields from JSON if summary cols were NULL (legacy row)
                if not enriched["regime"]:
                    macro = data.get("macro_regime", {})
                    enriched["regime"] = (
                        macro.get("regime", {}).get("risk_appetite", "")
                        if isinstance(macro.get("regime"), dict)
                        else macro.get("risk_appetite", "")
                    )
                if not enriched["sector"]:
                    enriched["sector"] = data.get("sector", "") or ""

                decisions = result.get("decisions", {})
                if isinstance(decisions, dict):
                    td = decisions.get(t, {})
                    if not enriched["final_action"]:
                        enriched["final_action"] = td.get("action", "") or ""
                    enriched["position_size_pct"] = td.get("position_size_pct")
                    enriched["price_target"] = td.get("price_target")
                    enriched["stop_loss"] = td.get("stop_loss")

                dcf_range = data.get("dcf_range", {})
                dcf_ticker_data = dcf_range.get(t, {})
                if dcf_ticker_data and dcf_ticker_data.get("base"):
                    enriched["dcf_base_iv"] = dcf_ticker_data["base"].get("intrinsic_value")

                scenario = data.get("scenario_analysis", {}).get(t, {})
                enriched["ev_upside_pct"] = scenario.get("upside_pct")

                power_law = data.get("power_law_analysis", {}).get(t, {})
                enriched["power_law_score"] = (
                    power_law.get("total_score") or power_law.get("score")
                )

                value_trap = data.get("value_trap_analysis", {}).get(t, {})
                enriched["value_trap_verdict"] = (
                    value_trap.get("overall_verdict") or value_trap.get("verdict")
                )

                vgpm = result.get("vgpm", {}).get(t, {})
                enriched["vgpm_grades"] = (
                    {k: v.get("grade") for k, v in vgpm.items()} if vgpm else {}
                )
            except Exception:
                pass

        page_items.append(enriched)

    return {
        "items": page_items,
        "total": total,
        "page": page,
        "page_size": page_size,
    }


def get_archive_summary() -> dict:
    """Counts from both web_runs and the CLI archive."""
    _ensure_web_runs_table()

    # Total: web runs + CLI runs not imported via web
    imported_ids = set(
        r["archive_run_id"]
        for r in _fetch(
            "SELECT archive_run_id FROM web_runs WHERE archive_run_id IS NOT NULL"
        )
    )
    _web_cnt = _fetch_one("SELECT COUNT(*) AS n FROM web_runs")
    web_count = _web_cnt["n"] if _web_cnt else 0
    if imported_ids:
        _cli_cnt = _fetch_one(
            f"SELECT COUNT(DISTINCT r.run_id) AS n FROM runs r "
            f"WHERE r.run_id NOT IN ({','.join('?' * len(imported_ids))})",
            list(imported_ids),
        )
    else:
        _cli_cnt = _fetch_one("SELECT COUNT(DISTINCT run_id) AS n FROM runs")
    cli_count = _cli_cnt["n"] if _cli_cnt else 0

    total = web_count + cli_count

    # Sector breakdown from CLI archive
    sector_breakdown: dict[str, int] = {}
    action_breakdown: dict[str, int] = {}
    outcome_breakdown: dict[str, int] = {}

    cli_rows = _fetch(
        "SELECT r.sector, ts.final_action, ts.outcome FROM ticker_signals ts "
        "JOIN runs r ON r.run_id = ts.run_id"
    )
    for row in cli_rows:
        sec = row["sector"] or "Unknown"
        act = row["final_action"] or "UNKNOWN"
        out = row["outcome"] or "PENDING"
        sector_breakdown[sec] = sector_breakdown.get(sec, 0) + 1
        action_breakdown[act] = action_breakdown.get(act, 0) + 1
        outcome_breakdown[out] = outcome_breakdown.get(out, 0) + 1

    # Augment with web-only runs (those without archive_run_id)
    web_only_rows = _fetch(
        "SELECT full_result_json FROM web_runs "
        "WHERE archive_run_id IS NULL AND full_result_json IS NOT NULL "
        f"AND {_json_field('checkpoint')} IS NULL"
    )
    for row in web_only_rows:
        # Name-based access on purpose: PG dict rows iterate KEYS, not values,
        # so the old `for (full_json,) in rows:` tuple-unpack would break there.
        full_json = row["full_result_json"]
        try:
            result = json.loads(full_json)
            data = result.get("data", {})
            tickers_list = data.get("tickers", [])
            t = tickers_list[0] if tickers_list else None
            if not t:
                continue
            routing = data.get("routing_decision", {})
            sec = routing.get(t, {}).get("sector", "Unknown") if isinstance(routing, dict) else "Unknown"
            decisions = result.get("decisions", {})
            act = decisions.get(t, {}).get("action", "UNKNOWN") if isinstance(decisions, dict) else "UNKNOWN"
            sector_breakdown[sec] = sector_breakdown.get(sec, 0) + 1
            action_breakdown[act] = action_breakdown.get(act, 0) + 1
            outcome_breakdown["PENDING"] = outcome_breakdown.get("PENDING", 0) + 1
        except Exception:
            pass

    return {
        "total_runs": total,
        "sector_breakdown": sector_breakdown,
        "action_breakdown": action_breakdown,
        "outcome_breakdown": outcome_breakdown,
    }


def _resolve_provider(model_name: str) -> str:
    """Infer provider from model name so the pipeline calls the correct API."""
    m = model_name.lower()
    if "qwen" in m:
        return "Alibaba"
    if "gpt" in m or "o1" in m or "o3" in m or "o4" in m:
        return "OpenAI"
    if "gemini" in m:
        return "Google"
    if "grok" in m:
        return "xAI"
    if "deepseek" in m:
        return "DeepSeek"
    if "groq" in m or "llama" in m or "mixtral" in m:
        return "Groq"
    # Default to Anthropic (Claude models)
    return "Anthropic"


# ── Pipeline runner ───────────────────────────────────────────────────────────

async def run_analysis_pipeline(
    ticker: str,
    model_name: str,
    api_keys: dict,
    on_phase: Callable[..., None],  # (phase, status, summary, reasoning, ticker, timestamp, partial_data)
    user_id: Optional[int] = None,
    run_id: Optional[str] = None,
) -> tuple[str, dict]:
    """
    Run the advanced pipeline for a ticker.
    Streams progress via on_phase callback.
    Returns (run_id, result_dict).

    run_id may be supplied by the caller (queue/enqueue path) so SSE clients
    can subscribe to progress:{run_id} before the job starts executing.
    """
    run_id = run_id or str(uuid.uuid4())
    # Cancellation is per run id (see request_cancel): a cancel aimed at an
    # earlier run of this ticker can neither stop this run nor be cleared by
    # it.
    loop = asyncio.get_event_loop()
    progress_queue: asyncio.Queue = asyncio.Queue()
    result_container: dict = {}
    error_container: dict = {}

    # ── Load .env.local once, process-wide ───────────────────────────────────
    # This is deployment-level config (same for every run), so os.environ is the
    # right home for it — and _load_env_local_once() makes it idempotent instead
    # of re-parsing the file on every request.
    _load_env_local_once()

    # ── Per-run settings overlay ─────────────────────────────────────────────
    # These are caller-supplied and therefore differ between concurrent runs.
    # They MUST NOT go into os.environ: that is process-global, so with two
    # users running at once the second run's keys clobbered the first's
    # mid-flight and User A's pipeline could execute against User B's key.
    # run_config keeps them in a ContextVar scoped to this run; every key read
    # downstream (src/llm/models.py, src/tools/api.py, deep_research.py) goes
    # through run_config.getenv() and falls back to os.environ when no run
    # context is active (CLI, schedulers).
    provider_to_env = {
        "anthropic": "ANTHROPIC_API_KEY",
        "openai": "OPENAI_API_KEY",
        "financial_datasets": "FINANCIAL_DATASETS_API_KEY",
        "fmp": "FMP_API_KEY",
        "ANTHROPIC_API_KEY": "ANTHROPIC_API_KEY",
        "OPENAI_API_KEY": "OPENAI_API_KEY",
        "FINANCIAL_DATASETS_API_KEY": "FINANCIAL_DATASETS_API_KEY",
        "FMP_API_KEY": "FMP_API_KEY",
    }
    _run_settings: dict[str, str] = {}
    for provider, key_value in api_keys.items():
        if key_value:
            _run_settings[provider_to_env.get(provider, provider)] = key_value

    # ── Register progress handler ─────────────────────────────────────────────
    from src.utils.progress import progress

    def _progress_handler(agent_name, ticker_sym, status, analysis, timestamp, partial_data=None, event_run_id=None):
        # Drop events that belong to a different concurrent run.
        # event_run_id is None for CLI / legacy callers — always pass those through.
        if event_run_id is not None and event_run_id != run_id:
            return
        # Normalise all terminal status strings to "Done" so the frontend
        # progress bar counts every completed phase uniformly.
        # The original descriptive string is preserved in `summary` for display.
        _sl = status.lower()
        _terminal = (
            _sl == "done"
            or status.startswith("✓")           # pipeline "✓ <msg>" completions
            or status.startswith("[cache]")      # power_law / value_trap cache hits
            or status.startswith("Cache HIT")    # deep_research pure cache hit
            or status.startswith(("EDGAR", "HKEX", "TSE OK", "TSE:"))  # edgar_hkex_resolver: "EDGAR OK:", "HKEX OK:", "TSE OK:"
            or _sl == "data routing complete"    # data_router final status
            or status.startswith("Score:")       # power_law live: "Score: 8/10 — ..."
            or _sl.startswith("trap risk")       # value_trap live: "TRAP RISK LOW/MEDIUM/HIGH"
        )
        normalized_status = "Done" if _terminal else status
        _event = {
            "phase": agent_name,
            "status": normalized_status,
            "summary": status,
            "reasoning": (analysis or ""),
            "ticker": ticker_sym,
            "timestamp": timestamp,
            "partial_data": partial_data,
        }
        # Keep a trimmed copy so the finished report can replay the trail.
        _append_progress_log(run_id, _event)

        def _enqueue():
            progress_queue.put_nowait(_event)

        loop.call_soon_threadsafe(_enqueue)

    # register_handler returns the handler itself as the ID
    progress.register_handler(_progress_handler)

    # ── Checkpoint callback (runs inside the pipeline thread) ────────────────
    def _on_checkpoint(state: dict, checkpoint_name: str) -> None:
        """Save partial pipeline state to web_runs so the run is visible early.

        Also the cancellation boundary: the pipeline runs in a worker thread
        that cannot be killed safely from outside, so a cancel request raises
        here and the run unwinds at a clean point rather than mid-write.
        """
        if is_cancelled(run_id):
            logger.info("[cancel] %s (%s): stopping at checkpoint %s",
                        ticker, run_id, checkpoint_name)
            raise RunCancelled(f"{ticker} cancelled by user")
        try:
            _save_partial_web_run(run_id, ticker.upper(), model_name, checkpoint_name, state,
                                  user_id=user_id)
        except Exception as _ck_e:
            print(f"  [checkpoint] _on_checkpoint failed ({checkpoint_name}): {_ck_e}")

    # ── Pipeline thread ───────────────────────────────────────────────────────
    def _run_pipeline():
        # Install this run's settings + run_id inside the thread's own context.
        # run_config.spawn() copies the caller's context, so these two calls
        # apply to this run only and are inherited by every ThreadPoolExecutor
        # worker the pipeline fans out to (submits go through run_config.submit).
        from src.utils.progress import progress as _prog
        run_config.set_run_settings(_run_settings)
        _prog.set_run_id(run_id)
        try:
            from src.pipeline import run_advanced_pipeline

            end_date = date.today().strftime("%Y-%m-%d")

            # Default minimal portfolio for web runs
            portfolio = {
                "cash": 100_000.0,
                "margin_requirement": 0.0,
                "positions": {},
                "realized_gains": {},
            }

            # Provider toggle (owner, 2026-11-26: the landing page picks
            # Qwen -- default -- or Anthropic, and the choice runs the WHOLE
            # pipeline): a qwen* run researches on that model (Responses API
            # web_search) and runs the structured phases on PIPELINE_MODEL
            # (default qwen3.8-flash, thinking off); a claude* run does both on
            # Claude, research included (Anthropic web_search server tool).
            _pipeline_model, _provider = _resolve_run_models(model_name)
            run_config.update_run_settings({"DEEP_RESEARCH_MODEL": model_name})

            # R2: resume from a recent crashed run's checkpoint when eligible.
            # Compares against the user-facing model_name — that is what
            # _on_checkpoint stores in web_runs.model_name.
            resume_bundle = _build_resume_bundle(ticker.upper(), model_name, run_id)
            # Owner, 2026-11-28: a verified market development bound to this run (POST /analysis/ask). The server's
            # stored copy -- never the request body. {} for an ordinary run.
            from app.backend.services import market_ask as _market_ask
            _developments = _market_ask.development_for_run(run_id) or None
            # Owner, 2026-12-02 (filing watcher): material filings made since the ticker's last report ride in as a
            # development, so the research is amended from the filer's own words and the valuation repriced.
            try:
                from app.backend.services import filing_watcher as _fw
                _prev = _fetch_one("SELECT run_at FROM web_runs WHERE ticker = ? AND is_checkpoint = 0 AND run_id <> ? "
                                   "ORDER BY run_at DESC LIMIT 1", [ticker.upper(), run_id])
                # Owner, 2026-12-05: material news events (news_event_watcher) ride in beside the filings, as a
                # development of their own (kind "news_event").
                for _fdev in _fw.developments_for(ticker.upper(), _prev["run_at"] if _prev else None):
                    _developments = dict(_developments or {})
                    _prior_dev = _developments.get(ticker.upper())
                    _developments[ticker.upper()] = (
                        (_prior_dev if isinstance(_prior_dev, list) else [_prior_dev]) + [_fdev] if _prior_dev else _fdev)
                    print(f"  [{'filing-watch' if _fdev.get('kind') == 'filing' else 'news-event'}] "
                          f"{ticker.upper()}: {_fdev['headline'][:120]}")
            except Exception as _fw_exc:  # noqa: BLE001 -- the watcher never fails a run
                logger.warning("filing watch development failed for %s: %s", ticker, _fw_exc)
            if resume_bundle:
                print(
                    f"  [resume] checkpoint '{resume_bundle['checkpoint']}' from run "
                    f"{resume_bundle['run_id'][:8]} ({resume_bundle['age_days'] * 24:.1f}h old)"
                    " — seeding phase caches, decision phases rerun fresh"
                )

            # Measured cost of this run (pricing 2026-11-28): every LLM / search call made in this thread and
            # in the threads it spawns through run_config is attributed to run_id and saved to run_costs.
            # run_type is the billing classification (covered | new | premium), taken before research runs.
            from src.llm import cost_meter as _cost_meter
            try:
                from app.backend.services.billing import run_type as _billing_run_type
                _run_type = _billing_run_type(ticker.upper(), model_name)
            except Exception:  # noqa: BLE001
                _run_type = None
            with _cost_meter.metered_run(run_id, user_id=user_id, ticker=ticker.upper(),
                                         model_name=model_name, run_type=_run_type):
                state = run_advanced_pipeline(
                    tickers=[ticker.upper()],
                    start_date="2020-01-01",
                    end_date=end_date,
                    portfolio=portfolio,
                    model_name=_pipeline_model,
                    model_provider=_provider,
                    show_reasoning=True,
                    enable_post_trade_review=False,
                    on_checkpoint=_on_checkpoint,
                    resume_bundle=resume_bundle,
                    developments=_developments,
                )
            result_container["state"] = state
        except Exception as e:
            error_container["error"] = str(e)
            import traceback

            error_container["traceback"] = traceback.format_exc()
        finally:
            loop.call_soon_threadsafe(
                lambda: progress_queue.put_nowait(
                    {"phase": "__done__", "status": "done", "summary": ""}
                )
            )

    # run_config.spawn (not threading.Thread) so the pipeline thread starts from
    # a copy of this context — without it the ContextVars set inside
    # _run_pipeline would not propagate to the pipeline's own worker pools.
    thread = run_config.spawn(_run_pipeline, daemon=True)
    thread.start()

    # ── Drain progress queue until __done__ ───────────────────────────────────
    # Wrapped in try/finally so the handler is ALWAYS unregistered even when the
    # client disconnects mid-run (asyncio.CancelledError escapes the await).
    # Without this, orphaned handlers from earlier runs accumulate in the progress
    # singleton and fire on subsequent runs, leaking partial_data (analyst_signals,
    # etc.) across unrelated runs.
    try:
        while True:
            try:
                event = await asyncio.wait_for(progress_queue.get(), timeout=2.0)
            except asyncio.TimeoutError:
                continue
            if event.get("phase") == "__done__":
                break
            on_phase(
                event.get("phase", ""),
                event.get("status", ""),
                event.get("summary", ""),
                event.get("reasoning", ""),
                event.get("ticker"),
                event.get("timestamp"),
                event.get("partial_data"),
            )
    finally:
        progress.unregister_handler(_progress_handler)
        thread.join(timeout=5)
        # The run has stopped, so its cancel flag (if any) has done its job.
        # Left set while the thread is still alive so a cancel still lands.
        if not thread.is_alive():
            clear_cancel(run_id)

    if error_container:
        raise RuntimeError(
            f"Pipeline error: {error_container.get('error')}\n"
            f"{error_container.get('traceback', '')}"
        )

    # run_advanced_pipeline() returns a flat dict — all pipeline outputs sit
    # at the top level (deep_research, scenario_analysis, dcf_range, …).
    # There is no nested "data" key.  Use the flat dict directly as data.
    pipeline_result = result_container.get("state", {})
    decisions = pipeline_result.get("decisions", {})
    data = pipeline_result          # flat dict IS the data payload

    # ── Build result dict ─────────────────────────────────────────────────────
    result: dict = {
        "run_id": run_id,
        "ticker": ticker.upper(),
        "model_name": model_name,
        "run_at": datetime.now(timezone.utc).isoformat(),
        "data": data,
        "decisions": decisions,
    }

    # ── VGPM — computed inside pipeline after Phase 7; reuse directly ───────────
    # pipeline.py computes _compute_vgpm right after scenario_analysis is set and
    # emits it as partial_data. We just carry the result through here.
    t = ticker.upper()
    pipeline_vgpm = pipeline_result.get("vgpm", {})
    result["vgpm"] = pipeline_vgpm if pipeline_vgpm else {}

    # ── Persist to web_runs ───────────────────────────────────────────────────
    # The pipeline already called save_run() internally and returned its archive_run_id.
    # We link to that existing row rather than calling save_run() again (which would
    # create a duplicate CLI-archive row that shows up as a second history entry).
    archive_run_id = pipeline_result.get("_archive_run_id")
    # Tier 1.2 / 2.6 save-time enrichment (SOTP New-vs-Old revisions + PT
    # history strip) — runs before the save so it rides into full_result_json;
    # internally exception-safe, and doubly guarded here so the save itself
    # can never be blocked by enrichment.
    _post_durations = (result.get("data") or {}).get("phase_durations")

    def _post_timed(phase_name: str, t0: float, started_at: str,
                    persist: bool = True) -> None:
        # A0: the pipeline's timer stops at 11_save_archive, and these steps
        # run after it. Steps before the save ride into
        # web_runs.phase_durations; the save and the recap can only log.
        _dur = time.perf_counter() - t0
        print(f"  [timing] {phase_name}: {_dur:.1f}s")
        if persist and isinstance(_post_durations, list):
            _post_durations.append({
                "phase":       phase_name,
                "started_at":  started_at,
                "finished_at": datetime.now().isoformat(timespec="seconds"),
                "duration_s":  round(_dur, 2),
            })

    _t0, _t0_at = time.perf_counter(), datetime.now().isoformat(timespec="seconds")
    # Off the event loop: it loads and parses the previous run's full JSON,
    # and the loop is shared with every other job's progress forwarding.
    try:
        await asyncio.to_thread(_enrich_sotp_report_extras, run_id, t, result)
    except Exception as _enr_err:
        logger.warning("[report-extras] %s: enrichment failed: %s", t, _enr_err)
    _post_timed("12_post_enrich_extras", _t0, _t0_at)
    # Fold the chain-of-thought trail into the final payload and release the
    # in-memory copy, so a completed report can replay how it was researched.
    try:
        result.setdefault("data", {})["progress_log"] = _pop_progress_log(run_id)
    except Exception as _pl_err:
        logger.warning("[progress-log] %s: could not attach trail: %s", t, _pl_err)
    # The live page reads this result as it completes: give its Financials tab the forecast
    # columns now (the read path recomputes them, so a later override still flows through).
    _attach_statement_forecast(result)
    _t0, _t0_at = time.perf_counter(), datetime.now().isoformat(timespec="seconds")
    await asyncio.to_thread(_save_web_run, run_id, t, model_name, result,
                            archive_run_id=archive_run_id, user_id=user_id)
    _post_timed("12_save_web_run", _t0, _t0_at, persist=False)

    # D3 (owner, 2026-11-28): a run that publishes no single valuation (withheld, unrated, or range-only because the
    # methods disagree) does not use the user's credit. Best-effort: a refund failure never fails the run.
    try:
        from app.backend.services import billing as _billing
        _ns = _billing.not_sellable_reason(result, t)
        if _ns and user_id is not None:
            _since = datetime.now(timezone.utc) - timedelta(minutes=75)   # this run only (runs finish < 45 min)
            _n = await asyncio.to_thread(_billing.refund_run, user_id, t, _since, _ns)
            if _n:
                logger.info("[billing] %s: credit returned to user %s (%s)", t, user_id, _ns)
    except Exception as _rf_err:                            # noqa: BLE001
        logger.warning("[billing] %s: credit return failed: %s", t, _rf_err)

    # ── M1: recap of the just-finished report ─────────────────────────────
    # Feeds the recency loop — the NEXT run on this ticker loads this recap
    # (pipeline phases 2.8/2.9) so reports become a continuous thread instead
    # of isolated snapshots. Runs in a worker thread (blocking LLM + DB),
    # fire-and-log: a recap failure must never fail the run itself.
    #
    # A1: the recap serves the NEXT run and the report is already saved, so it
    # no longer holds "complete" back from the user -- it finishes afterwards.
    async def _recap_in_background() -> None:
        try:
            from src.memory import report_recap
            if not report_recap.recaps_enabled():
                return
            _r0, _r0_at = time.perf_counter(), datetime.now().isoformat(timespec="seconds")
            await asyncio.to_thread(
                report_recap.build_and_save_recap,
                result, t, run_id, result.get("run_at"),
            )
            _post_timed("12_recap", _r0, _r0_at, persist=False)
        except Exception as _recap_err:
            logger.warning("[recap] %s: recap generation failed: %s", t, _recap_err)

    _spawn_background(_recap_in_background())

    return run_id, result
