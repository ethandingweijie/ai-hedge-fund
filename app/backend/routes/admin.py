"""
Admin dashboard — browse cloud database tables with HTML UI.
Protected by DB_UPLOAD_SECRET env var.
"""
import os
import sys
import sqlite3
import json
import logging
from fastapi import APIRouter, Depends, HTTPException, Query, Request
from fastapi.responses import HTMLResponse

logger = logging.getLogger(__name__)
router = APIRouter()

ADMIN_SECRET = os.environ.get("DB_UPLOAD_SECRET", "")

def _secret_ok(request: Request, secret: str) -> bool:
    """Accept the admin secret from the query param OR the X-Admin-Secret header.

    The header form matters when the secret value itself trips an edge WAF
    rule in a query string (Railway's Pingora edge 400s on certain patterns),
    and the header keeps the secret out of URL access logs either way.
    """
    import hmac
    from app.backend.auth_gate import presented_admin_secret
    presented = presented_admin_secret(request, secret)   # header; ?secret= only with ADMIN_QUERY_SECRET=on
    if not (ADMIN_SECRET and presented):
        return False
    # Compare as UTF-8 bytes: hmac.compare_digest raises TypeError on
    # non-ASCII str input, and a junk/garbled header must yield a clean
    # 403 — never an unhandled 500.
    return hmac.compare_digest(presented.encode("utf-8"),
                               ADMIN_SECRET.encode("utf-8"))


def _get_db_paths() -> dict[str, str]:
    return {
        "hedge_fund": os.environ.get("DATABASE_PATH", "hedge_fund.db"),
        "run_archive": os.environ.get("RUN_ARCHIVE_PATH", "run_archive.db"),
    }


@router.get("/admin/migrate-to-postgres")
@router.post("/admin/migrate-to-postgres")
async def migrate_to_postgres(request: Request, secret: str = "", dry_run: bool = False):
    """Copy the volume SQLite databases into PostgreSQL (one-shot, idempotent).

    Runs INSIDE the container, where both the mounted SQLite files and the
    Postgres instance are reachable. Safe to re-run: rows are inserted with
    ON CONFLICT DO NOTHING and PK sequences are bumped afterwards.

    Query params:
      secret   — DB_UPLOAD_SECRET (required)
      dry_run  — true = inventory only, no writes

    Example:
      curl 'https://BACKEND/admin/migrate-to-postgres?secret=***'
      curl 'https://BACKEND/admin/migrate-to-postgres?secret=***&dry_run=true'
    """
    if not _secret_ok(request, secret):
        raise HTTPException(status_code=403, detail="Invalid secret")
    if not os.environ.get("DATABASE_URL"):
        raise HTTPException(status_code=400, detail="DATABASE_URL not set — no Postgres target")

    paths = _get_db_paths()
    missing = [f"{name}: {path}" for name, path in paths.items() if not os.path.exists(path)]
    if missing:
        raise HTTPException(status_code=404, detail=f"SQLite source(s) not found — {missing}")

    from app.backend.services import sqlite_migration

    if sqlite_migration.is_busy():
        raise HTTPException(status_code=409, detail="Migration already running")

    import asyncio
    try:
        report = await asyncio.to_thread(sqlite_migration.run_migration, dry_run)
    except RuntimeError as exc:
        raise HTTPException(status_code=500, detail=str(exc))
    except Exception:
        # Admin-only route: surface the traceback so migration issues can be
        # diagnosed without shell access to the container.
        import traceback
        raise HTTPException(status_code=500, detail=traceback.format_exc()[-4000:])
    return report


@router.get("/admin/diag")
async def admin_diag(request: Request, secret: str = "", health: int = 0, canary: int = 0, costs: int = 0):
    """Read-only health probe for the storage stack (secret-gated).

    Reports, per layer, whether it works and the exception text when it does
    not: env presence (never values), SQLite volume opens/reads, Postgres
    connects/reads, and the ORM session. Built to diagnose 500s without
    shell access to the container.
    """
    if not _secret_ok(request, secret):
        raise HTTPException(status_code=403, detail="Invalid secret")

    import sqlite3 as _sqlite3
    import traceback as _tb

    out: dict = {"build_marker": "2026-08-16-diag-9"}

    # 1. Env presence (names only — values never leave the container)
    out["env"] = {
        k: bool(os.environ.get(k))
        for k in ("DATABASE_URL", "DATABASE_PATH", "RUN_ARCHIVE_PATH",
                  "JWT_SECRET_KEY", "DB_UPLOAD_SECRET", "REDIS_URL")
    }
    out["paths"] = {}
    for name, path in _get_db_paths().items():
        out["paths"][name] = {"path": path, "exists": os.path.exists(path)}

    # 2. SQLite open + read on each volume DB
    out["sqlite"] = {}
    for name, path in _get_db_paths().items():
        try:
            conn = _sqlite3.connect(path)
            try:
                n_tables = conn.execute(
                    "SELECT COUNT(*) FROM sqlite_master WHERE type='table'"
                ).fetchone()[0]
                out["sqlite"][name] = {"ok": True, "tables": n_tables}
            finally:
                conn.close()
        except Exception:
            out["sqlite"][name] = {"ok": False, "error": _tb.format_exc()[-800:]}

    # 3. Postgres connect + read (raw psycopg, same URL the app uses)
    try:
        import psycopg
        from urllib.parse import urlparse

        url = os.environ.get("DATABASE_URL", "")
        # normalise driver suffixes like _pg_url in sqlite_migration
        for pre in ("postgresql+psycopg://", "postgres+psycopg://"):
            if url.startswith(pre):
                url = "postgresql://" + url[len(pre):]
                break
        if url.startswith("postgres://"):
            url = "postgresql://" + url[len("postgres://"):]
        try:
            parsed = urlparse(url)
            out["pg"] = {"host": parsed.hostname, "port": parsed.port,
                         "dbname": (parsed.path or "").lstrip("/")}
        except Exception:
            out["pg"] = {"url_unparseable": True}
        conn = psycopg.connect(url, connect_timeout=10)
        try:
            with conn.cursor() as cur:
                cur.execute("SELECT COUNT(*) FROM information_schema.tables "
                            "WHERE table_schema='public'")
                out["pg"]["tables"] = cur.fetchone()[0]
                cur.execute("SELECT to_regclass('public.web_runs') IS NOT NULL")
                out["pg"]["web_runs_exists"] = bool(cur.fetchone()[0])
            out["pg"]["ok"] = True
        finally:
            conn.close()
    except Exception:
        out.setdefault("pg", {})["ok"] = False
        out["pg"]["error"] = _tb.format_exc()[-800:]

    # 4. ORM session (users table)
    try:
        from app.backend.database.connection import SessionLocal
        from sqlalchemy import text
        s = SessionLocal()
        try:
            n = s.execute(text("SELECT COUNT(*) FROM users")).scalar()
            out["orm"] = {"ok": True, "users": n}
        finally:
            s.close()
    except Exception:
        out["orm"] = {"ok": False, "error": _tb.format_exc()[-800:]}

    # 5. Research-jobs schema (Phase 3a user_id attribution column).
    # Read-only: column_exists never creates the table, so this stays
    # side-effect-free even if no job has run yet.
    try:
        from src.data import db as _run_db
        out["research_jobs"] = {
            "user_id_column": bool(
                _run_db.column_exists("complacency_jobs", "user_id")),
        }
    except Exception:
        out["research_jobs"] = {"ok": False, "error": _tb.format_exc()[-800:]}

    # 6. Users schema (Phase 3b role/is_active/limits columns). Verifies
    # the Alembic migration ran on predeploy and backfilled existing rows.
    try:
        from sqlalchemy import inspect as _sa_inspect
        from sqlalchemy import text as _text
        from app.backend.database.connection import engine as _orm_engine
        from app.backend.database.connection import SessionLocal as _SessionLocal
        _cols = {c["name"] for c in _sa_inspect(_orm_engine).get_columns("users")}
        _want = ("role", "is_active", "daily_pipeline_limit",
                 "concurrent_pipeline_limit")
        out["users_schema"] = {c: (c in _cols) for c in _want}
        if all(c in _cols for c in _want):
            _s = _SessionLocal()
            try:
                _null_rows = _s.execute(_text(
                    "SELECT COUNT(*) FROM users WHERE role IS NULL "
                    "OR is_active IS NULL OR daily_pipeline_limit IS NULL "
                    "OR concurrent_pipeline_limit IS NULL"
                )).scalar()
                out["users_schema"]["unbackfilled_rows"] = int(_null_rows or 0)
            finally:
                _s.close()
    except Exception:
        out["users_schema"] = {"ok": False, "error": _tb.format_exc()[-800:]}

    # 7. api_keys schema (Phase 3e per-user keys): user_id owner column
    # and the composite (user_id, provider) uniqueness that replaces the
    # old provider-only UNIQUE.
    try:
        from sqlalchemy import inspect as _sa_inspect
        from app.backend.database.connection import engine as _orm_engine
        _insp = _sa_inspect(_orm_engine)
        _ak_cols = {c["name"] for c in _insp.get_columns("api_keys")}
        _ak_uq = {tuple(uc["column_names"])
                  for uc in _insp.get_unique_constraints("api_keys")}
        out["api_keys_schema"] = {
            "user_id_column": "user_id" in _ak_cols,
            "composite_unique": ("user_id", "provider") in _ak_uq,
            "provider_only_unique": ("provider",) in _ak_uq,
        }
    except Exception:
        out["api_keys_schema"] = {"ok": False, "error": _tb.format_exc()[-800:]}

    # 8. Redis + arq queue visibility (Phase 2 ops). Answers, from the WEB
    # process's own Redis: are jobs sitting unclaimed, and is a live arq
    # worker attached to THIS Redis? The worker writes a health-check key
    # (arq:queue:health-check) every 60s with a 61s TTL — absent/expired
    # means no healthy worker is consuming this queue.
    try:
        from app.backend.services import redis_client as _rc
        _ready = await _rc.redis_ready(force=True)
        if not _ready:
            out["queue"] = {"redis_ready": False}
        else:
            _r = await _rc.get_redis()
            _hc = await _r.get("arq:queue:health-check")
            out["queue"] = {
                "redis_ready": True,
                "queued": await _r.zcard("arq:queue"),
                "worker_health": _hc,
                "worker_health_ttl_ms": await _r.pttl("arq:queue:health-check"),
            }
            _in_prog = []
            async for _k in _r.scan_iter(match="arq:in-progress:*", count=200):
                _in_prog.append(_k)
            out["queue"]["in_progress"] = _in_prog[:10]
            # Item 3 (owner, 2026-11-28): capacity at a glance -- the global run cap and queue, and the shared limiters.
            try:
                from app.backend.services import admission as _adm
                out["queue"]["admission"] = await _adm.snapshot(_r)
            except Exception as _ae:                       # noqa: BLE001
                out["queue"]["admission"] = {"error": str(_ae)[:200]}
            # Readiness item 5: the arq queue split customer / system, and the shed threshold in force.
            try:
                from app.backend.services import queue_client as _qcl
                out["queue"]["backlog"] = await _qcl.queue_backlog()
                out["queue"]["backlog"]["shed_at"] = _qcl.shed_threshold()
            except Exception as _be:                       # noqa: BLE001
                out["queue"]["backlog"] = {"error": str(_be)[:200]}
            try:
                import asyncio
                from src.llm import global_limiter as _glim
                out["queue"]["llm_limiter"] = await asyncio.to_thread(_glim.snapshot, "qwen3.8-flash")
                out["queue"]["fmp_limiter"] = await asyncio.to_thread(_glim.snapshot, "fmp")
            except Exception as _le:                       # noqa: BLE001
                out["queue"]["llm_limiter"] = {"error": str(_le)[:200]}
    except Exception:
        out["queue"] = {"ok": False, "error": _tb.format_exc()[-800:]}

    # 8a. Rate limiter mode (security review 2026-12-09, B6): "in_process_fallback" means Redis was down or erroring
    # on the last check and limits are enforced per process only (looser across replicas, reset on restart).
    try:
        from app.backend.services import rate_limiter as _rl
        out["rate_limiter"] = _rl.status()
    except Exception:
        out["rate_limiter"] = {"ok": False, "error": _tb.format_exc()[-800:]}

    # 8b. Roadmap #4: the production health report, on request (?health=1) -- it reads the day's run payloads.
    if health:
        try:
            import asyncio as _aio_h
            from src.monitoring import prod_health as _ph
            out["health"] = await _aio_h.to_thread(_ph.compute_health, out.get("queue"))
        except Exception:
            out["health"] = {"ok": False, "error": _tb.format_exc()[-800:]}

    # 8d. Measured LLM cost per run type vs the credit weights (pricing 2026-11-28): ?costs=<days>.
    if costs:
        try:
            import asyncio as _aio_k
            from src.llm import cost_meter as _cm
            await _aio_k.to_thread(_cm.flush_unattributed)
            out["costs"] = await _aio_k.to_thread(_cm.cost_report, int(costs) if int(costs) > 1 else 30)
        except Exception:
            import traceback as _tb
            out["costs"] = {"ok": False, "error": _tb.format_exc()[-800:]}

    # 8c. Roadmap #4 part 2: the valuation canary on demand (?canary=1 live drift only; ?canary=2 also replays the
    # golden fixtures on this container, ~1 min). Not recorded: the nightly job owns the canary_runs rows.
    if canary:
        try:
            import asyncio as _aio_c
            from src.monitoring import canary as _cn
            out["canary"] = await _aio_c.to_thread(_cn.run_canary, golden=canary >= 2)
        except Exception:
            out["canary"] = {"ok": False, "error": _tb.format_exc()[-800:]}

    # 9. Archive health (R2): abandoned checkpoint rows + final runs that
    # lost their archive link (save_run failed upstream). Both are the
    # durable traces of pipeline failures — normally invisible.
    try:
        import asyncio as _aio
        from datetime import datetime as _dt, timedelta as _td
        from app.backend.services import analysis_service as _asvc

        try:
            _ret = float(os.environ.get("CHECKPOINT_RETENTION_DAYS", "14"))
        except ValueError:
            _ret = 14.0

        def _archive_counts() -> dict:
            _asvc._ensure_web_runs_table()
            _fmt = "%Y-%m-%dT%H:%M:%S.%f"
            _stale_cut = (_dt.now() - _td(days=_ret)).strftime(_fmt)
            _7d_cut = (_dt.now() - _td(days=7)).strftime(_fmt)
            _total_cp = _asvc._fetch_one(
                "SELECT COUNT(*) AS n FROM web_runs WHERE is_checkpoint = 1")
            _stale_cp = _asvc._fetch_one(
                "SELECT COUNT(*) AS n FROM web_runs WHERE is_checkpoint = 1 "
                "AND run_at < ?", [_stale_cut])
            _missing = _asvc._fetch_one(
                "SELECT COUNT(*) AS n FROM web_runs WHERE is_checkpoint = 0 "
                "AND run_at >= ? AND (archive_run_id IS NULL OR archive_run_id = '')",
                [_7d_cut])
            return {
                "total_checkpoint_rows": int(_total_cp["n"]) if _total_cp else 0,
                "stale_checkpoint_rows": int(_stale_cp["n"]) if _stale_cp else 0,
                "stale_retention_days": _ret,
                "runs_missing_archive_7d": int(_missing["n"]) if _missing else 0,
            }

        out["archive"] = await _aio.to_thread(_archive_counts)
        out["archive"]["ok"] = True
    except Exception:
        out["archive"] = {"ok": False, "error": _tb.format_exc()[-800:]}

    # 10. M1 recency-loop memory: report recaps + agent lessons. Counts +
    # kill-switch states only — lesson content is browseable via
    # /admin/agent-lessons.
    try:
        import asyncio as _aio

        def _m1_counts() -> dict:
            from src.data import db as _db
            from src.memory import report_recap as _rc
            from src.memory import agent_lessons as _al
            _rc._ensure_table()
            _al._ensure_table()
            _recaps = _db.query_one("SELECT COUNT(*) AS n FROM report_recaps")
            _lessons_active = _db.query_one(
                "SELECT COUNT(*) AS n FROM agent_lessons WHERE active = 1")
            _lessons_total = _db.query_one(
                "SELECT COUNT(*) AS n FROM agent_lessons")
            return {
                "report_recaps": int(_recaps["n"]) if _recaps else 0,
                "lessons_active": int(_lessons_active["n"]) if _lessons_active else 0,
                "lessons_total": int(_lessons_total["n"]) if _lessons_total else 0,
                "recaps_enabled": _rc.recaps_enabled(),
                "lessons_enabled": _al.lessons_enabled(),
                "freshness_delta_enabled": os.environ.get(
                    "FRESHNESS_DELTA_SEARCH", "true").strip().lower()
                    not in ("0", "false", "no", "off", ""),
            }

        out["m1_memory"] = await _aio.to_thread(_m1_counts)
        out["m1_memory"]["ok"] = True
    except Exception:
        out["m1_memory"] = {"ok": False, "error": _tb.format_exc()[-800:]}

    # 11. A0 run timing: p50/p90 per phase over the last 50 completed runs,
    # split covered vs full research. Checkpoint rows are partial timings of
    # an unfinished run and would drag every percentile down, so they are
    # dropped here rather than in SQL (the column's type differs by backend).
    try:
        import asyncio as _aio

        def _timing() -> dict:
            from src.data import db as _db
            from app.backend.services import run_timing as _rt
            rows = _db.query(
                "SELECT phase_durations, is_checkpoint FROM web_runs "
                "WHERE phase_durations IS NOT NULL "
                "ORDER BY run_at DESC LIMIT 80")
            complete = [r["phase_durations"] for r in rows
                        if not r["is_checkpoint"]][:50]
            return _rt.summarize(complete)

        out["timing"] = await _aio.to_thread(_timing)
        out["timing"]["ok"] = True
    except Exception:
        out["timing"] = {"ok": False, "error": _tb.format_exc()[-800:]}

    # 12. B2 valuation outcome labels: how many per horizon, and the last sweep.
    try:
        import asyncio as _aio

        def _outcome_counts() -> dict:
            from src.data import db as _db
            from src.memory import valuation_outcomes as _vo
            _vo._ensure_tables()
            rows = _db.query("SELECT horizon, COUNT(*) AS n FROM valuation_outcomes "
                             "GROUP BY horizon")
            last = _db.query_one("SELECT sweep_date, finished_at FROM "
                                 "valuation_outcome_sweeps ORDER BY sweep_date DESC LIMIT 1")
            return {
                "labels": {r["horizon"]: int(r["n"]) for r in rows},
                "last_sweep": ({"sweep_date": last["sweep_date"],
                                "finished_at": last["finished_at"]} if last else None),
            }

        out["valuation_outcomes"] = await _aio.to_thread(_outcome_counts)
        out["valuation_outcomes"]["ok"] = True
    except Exception:
        out["valuation_outcomes"] = {"ok": False, "error": _tb.format_exc()[-800:]}

    # 13. Self-learning ledger: run_features rows and what the agent-only filter removes.
    try:
        import asyncio as _aio

        def _features_counts() -> dict:
            from src.memory import run_features as _rf
            return {**_rf.counts(), "enabled": _rf.enabled()}

        out["run_features"] = await _aio.to_thread(_features_counts)
        out["run_features"]["ok"] = True
    except Exception:
        out["run_features"] = {"ok": False, "error": _tb.format_exc()[-800:]}

    # 14. Self-learning loops: table counts, the last sweep's learning sub-report, switches.
    try:
        import asyncio as _aio

        def _learning() -> dict:
            from src.data import db as _db
            from src.memory import estimate_outcomes as _eo
            from src.memory import gate_outcomes as _go
            from src.memory import learning_review as _lr
            from src.memory import override_outcomes as _oo
            last = _db.query_one("SELECT sweep_date, report FROM valuation_outcome_sweeps "
                                 "ORDER BY sweep_date DESC LIMIT 1")
            learning = None
            if last and last["report"]:
                try:
                    learning = (json.loads(last["report"]) or {}).get("learning")
                except Exception:  # noqa: BLE001
                    learning = None
            return {"estimate_outcomes": _eo.counts(), "gate_outcomes": _go.counts(),
                    "override_outcomes": _oo.counts(),
                    "last_sweep": {"sweep_date": last["sweep_date"] if last else None, "learning": learning},
                    "families": _lr._families(), "kill_switches": _lr._switches()}

        out["learning"] = await _aio.to_thread(_learning)
        out["learning"]["ok"] = True
    except Exception:
        out["learning"] = {"ok": False, "error": _tb.format_exc()[-800:]}

    return out


# ── Self-learning ledger ────────────────────────────────────────────────────

@router.post("/admin/run-features/backfill")
async def run_features_backfill(request: Request, secret: str = "",
                                write: bool = False, force: bool = False):
    """Build the flat per-run ledger from the archive. write=false (default) reports
    what it WOULD write; idempotent, so write=true is safe to repeat. force=true rewrites
    rows written by an older extractor version."""
    if not _secret_ok(request, secret):
        raise HTTPException(status_code=403, detail="Invalid secret")
    import asyncio
    from src.memory import run_features as rf
    return await asyncio.to_thread(rf.backfill, write=write, force=force)


@router.post("/admin/learning/sweep")
async def learning_sweep(request: Request, secret: str = "", write: bool = False):
    """Run the daily learning sweep now (ledger backfill, estimate / gate / override
    scoring). write=false (default) reports what it WOULD write; idempotent otherwise."""
    if not _secret_ok(request, secret):
        raise HTTPException(status_code=403, detail="Invalid secret")
    import asyncio
    from src.memory import learning_sweep as ls
    return await asyncio.to_thread(ls.run_daily, write=write)


# ── B2: valuation outcome labels ────────────────────────────────────────────

@router.post("/admin/valuation-outcomes/score")
async def valuation_outcomes_score(request: Request, secret: str = "",
                                   write: bool = False):
    """Run the outcome sweep now. write=false (default) reports what it WOULD
    label; the sweep is idempotent, so write=true is safe to repeat."""
    if not _secret_ok(request, secret):
        raise HTTPException(status_code=403, detail="Invalid secret")
    import asyncio
    from src.memory import valuation_outcomes as vo
    return await asyncio.to_thread(vo.score_matured, write=write)


@router.get("/admin/valuation-outcomes/scorecard")
async def valuation_outcomes_scorecard(request: Request, secret: str = "",
                                       group_by: str = "market"):
    """Accuracy by group (market, sector, profile, routing_winner,
    param_version; comma-separated) and horizon, with the blended score."""
    if not _secret_ok(request, secret):
        raise HTTPException(status_code=403, detail="Invalid secret")
    import asyncio
    from src.memory import valuation_outcomes as vo
    groups = tuple(g.strip() for g in group_by.split(",") if g.strip())
    try:
        return await asyncio.to_thread(vo.scorecard, groups or ("market",))
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))


@router.get("/admin/valuation-outcomes/attribution")
async def valuation_outcomes_attribution(request: Request, secret: str = "",
                                         horizon: str = "consensus_0d",
                                         group_by: str = "market,profile",
                                         worst_n: int = 10):
    """B3: why each miss happened -- composite, weights, routing, shared
    method bias or method values -- per group, plus the worst runs."""
    if not _secret_ok(request, secret):
        raise HTTPException(status_code=403, detail="Invalid secret")
    import asyncio
    from src.memory import valuation_attribution as va
    groups = tuple(g.strip() for g in group_by.split(",") if g.strip())
    try:
        return await asyncio.to_thread(va.attribution_report, horizon,
                                       groups or ("market", "profile"),
                                       max(0, min(int(worst_n), 50)))
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))


@router.get("/admin/valuation-outcomes/walk-forward")
async def valuation_outcomes_walk_forward(request: Request, secret: str = "",
                                          horizon: str = "px_90d",
                                          n_folds: int = 4):
    """BT2: time-ordered backtest of the reference per-market bias correction
    over the outcome ledger -- the baseline any calibration proposal must beat.
    409 when a fold's training data reached past its cutoff."""
    if not _secret_ok(request, secret):
        raise HTTPException(status_code=403, detail="Invalid secret")
    import asyncio
    from src.memory import walk_forward as wf

    def _run() -> dict:
        rows = wf.load_rows(horizon)
        report = wf.walk_forward(rows, wf.market_bias_fit,
                                 n_folds=max(2, min(int(n_folds), 12)))
        report["n_rows"] = len(rows)
        return report

    try:
        return await asyncio.to_thread(_run)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))
    except wf.LeakageError as exc:
        raise HTTPException(status_code=409, detail=str(exc))


# ── B4/B5: calibration proposals and their shadow test ──────────────────────

@router.post("/admin/calibration/fit")
async def calibration_fit(request: Request, secret: str = "", write: bool = False,
                          horizon: str = ""):
    """Fit and backtest a proposal now. write=false (default) reports only.
    A passing proposal is stored in shadow; nothing is ever promoted here."""
    if not _secret_ok(request, secret):
        raise HTTPException(status_code=403, detail="Invalid secret")
    import asyncio
    from src.memory import calibration_fit as cf
    try:
        return await asyncio.to_thread(cf.fit_and_record, horizon=horizon or None,
                                       write=write)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))


@router.get("/admin/calibration/versions")
async def calibration_versions(request: Request, secret: str = ""):
    if not _secret_ok(request, secret):
        raise HTTPException(status_code=403, detail="Invalid secret")
    import asyncio
    from src.memory import calibration_fit as cf
    return await asyncio.to_thread(cf.list_versions)


@router.get("/admin/calibration/{version_id}/shadow")
async def calibration_shadow(version_id: str, request: Request, secret: str = ""):
    """B5: live vs the proposal on runs made after it was proposed, and
    whether it is eligible for promotion yet."""
    if not _secret_ok(request, secret):
        raise HTTPException(status_code=403, detail="Invalid secret")
    import asyncio
    from src.memory import calibration_fit as cf
    try:
        return await asyncio.to_thread(cf.shadow_report, version_id)
    except KeyError:
        raise HTTPException(status_code=404, detail=f"no calibration {version_id!r}")


# ── M1: report recap backfill + agent lesson browsing ───────────────────────

@router.post("/admin/recap-backfill")
async def recap_backfill(
    request: Request,
    secret: str = "",
    limit: int = 20,
    dry_run: bool = True,
    ticker: str = "",
):
    """Retro-fit report recaps for finalized web_runs that predate M1.

    Recaps are normally generated when a run completes (analysis_service);
    this backfill walks the most recent finalized runs that have no recap
    row yet and builds one from the stored payload. One fast-tier LLM pass
    per recap — keep `limit` modest.

    Query params:
      secret   — DB_UPLOAD_SECRET (required)
      limit    — max finalized runs to consider, newest first (default 20)
      dry_run  — default True; pass dry_run=false to actually write
      ticker   — optional single-ticker filter (e.g. 'CRWD')
    """
    if not _secret_ok(request, secret):
        raise HTTPException(status_code=403, detail="Invalid secret")

    import asyncio

    limit = max(1, min(int(limit or 20), 200))
    ticker_filter = ticker.strip().upper()

    def _do_backfill() -> dict:
        from app.backend.services import analysis_service as _asvc
        from src.memory import report_recap

        _asvc._ensure_web_runs_table()
        sql = (
            "SELECT run_id, ticker, run_at, full_result_json FROM web_runs "
            "WHERE full_result_json IS NOT NULL AND is_checkpoint = 0 "
        )
        params: list = []
        if ticker_filter:
            sql += "AND UPPER(ticker) = ? "
            params.append(ticker_filter)
        sql += "ORDER BY run_at DESC LIMIT ?"
        params.append(limit)
        rows = _asvc._fetch(sql, params)

        summary = {
            "dry_run": dry_run,
            "rows_considered": 0,
            "rows_skipped_existing": 0,
            "rows_skipped_unparseable": 0,
            "recaps_built": 0,
            "recaps_failed": 0,
            "details": [],
        }
        for row in rows:
            summary["rows_considered"] += 1
            run_id, t = row["run_id"], (row["ticker"] or "").upper()
            if report_recap.has_recap(t, run_id):
                summary["rows_skipped_existing"] += 1
                continue
            try:
                payload = json.loads(row["full_result_json"] or "{}")
            except (TypeError, ValueError):
                summary["rows_skipped_unparseable"] += 1
                continue
            if dry_run:
                summary["recaps_built"] += 1
                summary["details"].append({
                    "run_id": run_id, "ticker": t,
                    "run_at": row["run_at"], "status": "would_build",
                })
                continue
            saved = report_recap.build_and_save_recap(
                payload, t, run_id=run_id, run_at=row["run_at"])
            if saved:
                summary["recaps_built"] += 1
                summary["details"].append({
                    "run_id": run_id, "ticker": t,
                    "run_at": row["run_at"], "status": "built",
                })
            else:
                summary["recaps_failed"] += 1
                summary["details"].append({
                    "run_id": run_id, "ticker": t,
                    "run_at": row["run_at"], "status": "failed",
                })
        return summary

    return await asyncio.to_thread(_do_backfill)


@router.get("/admin/agent-lessons")
async def agent_lessons_list(
    request: Request,
    secret: str = "",
    agent_key: str = "",
    include_inactive: bool = False,
):
    """Browse the M1 agent-lesson store (secret-gated). Filter with
    agent_key=dcf_engine|sotp_extractor; include_inactive=true also shows
    deactivated/capped rows."""
    if not _secret_ok(request, secret):
        raise HTTPException(status_code=403, detail="Invalid secret")

    import asyncio

    def _list() -> dict:
        from src.memory import agent_lessons
        key = agent_key.strip().lower() or None
        if key and key not in agent_lessons.AGENT_KEYS:
            raise ValueError(f"agent_key must be one of {agent_lessons.AGENT_KEYS}")
        lessons = agent_lessons.list_lessons(
            agent_key=key, include_inactive=include_inactive)
        return {
            "count": len(lessons),
            "agent_key_filter": key,
            "include_inactive": include_inactive,
            "lessons_enabled": agent_lessons.lessons_enabled(),
            "lessons": lessons,
        }

    try:
        return await asyncio.to_thread(_list)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))


@router.post("/admin/agent-lessons/deactivate")
async def agent_lessons_deactivate(
    request: Request,
    secret: str = "",
    lesson_id: str = "",
):
    """Soft-delete one lesson (kept for audit; stops being injected into
    prompts immediately)."""
    if not _secret_ok(request, secret):
        raise HTTPException(status_code=403, detail="Invalid secret")
    if not lesson_id.strip():
        raise HTTPException(status_code=400, detail="lesson_id required")

    import asyncio
    from src.memory import agent_lessons

    ok = await asyncio.to_thread(
        agent_lessons.deactivate_lesson, lesson_id.strip())
    if not ok:
        raise HTTPException(status_code=500, detail="deactivation failed")
    return {"ok": True, "lesson_id": lesson_id.strip()}


@router.post("/admin/cleanup-stale-checkpoints")
async def admin_cleanup_stale_checkpoints(
    request: Request,
    secret: str = "",
    retention_days: float | None = None,
):
    """R2 — prune abandoned web_runs checkpoint rows NOW (secret-gated).

    The worker's daily maintenance task does this automatically at 03:10
    UTC; this endpoint exists to backfill-clean historical rows right after
    deploy without waiting. Only rows still carrying is_checkpoint=1 past
    the retention window are deleted — a successful run upserts its row to
    is_checkpoint=0, so final runs are never touched.

    Query params:
      secret         — DB_UPLOAD_SECRET (required)
      retention_days — override CHECKPOINT_RETENTION_DAYS (min 1)
    """
    if not _secret_ok(request, secret):
        raise HTTPException(status_code=403, detail="Invalid secret")
    if retention_days is not None and retention_days < 1:
        raise HTTPException(status_code=400, detail="retention_days must be >= 1")

    import asyncio
    from app.backend.services.analysis_service import cleanup_stale_checkpoints
    try:
        deleted = await asyncio.to_thread(cleanup_stale_checkpoints, retention_days)
    except Exception:
        import traceback
        raise HTTPException(status_code=500, detail=traceback.format_exc()[-800:])
    logger.info("[cleanup] admin-triggered stale-checkpoint prune deleted %d rows", deleted)
    return {"deleted": deleted}


# ── Phase 3d: user administration ────────────────────────────────────────────
# Gate: require_admin — JWT from a role='admin' user OR X-Admin-Secret.
# NOTE: /admin/* is on the auth middleware's public-prefix list, so this
# dependency is the ONLY auth layer these routes have — it must stay strict.

from typing import Optional as _Optional  # noqa: E402

from pydantic import BaseModel as _BaseModel  # noqa: E402
from sqlalchemy import func as _sa_func  # noqa: E402
from sqlalchemy.orm import Session as _Session  # noqa: E402

from app.backend.database import get_db as _get_db  # noqa: E402
from app.backend.database.models import (  # noqa: E402
    User as _UserModel,
    HedgeFundFlowRun as _FlowRunModel,
)
from app.backend.routes.deps import require_admin as _require_admin  # noqa: E402

_VALID_ROLES = ("admin", "member")


class _UserPatch(_BaseModel):
    role: _Optional[str] = None
    is_active: _Optional[bool] = None
    daily_pipeline_limit: _Optional[int] = None
    concurrent_pipeline_limit: _Optional[int] = None


def _user_to_dict(u: _UserModel) -> dict:
    return {
        "id": u.id,
        "email": u.email,
        "name": u.name,
        "provider": u.provider,
        "created_at": u.created_at.isoformat() if u.created_at else None,
        "role": u.role,
        "is_active": u.is_active,
        "daily_pipeline_limit": u.daily_pipeline_limit,
        "concurrent_pipeline_limit": u.concurrent_pipeline_limit,
    }


@router.get("/admin/users")
async def admin_list_users(_admin=Depends(_require_admin),
                           db: _Session = Depends(_get_db)):
    """List all users with their roles and pipeline limits."""
    users = db.query(_UserModel).order_by(_UserModel.id).all()
    return {"users": [_user_to_dict(u) for u in users]}


@router.patch("/admin/users/{user_id}")
async def admin_update_user(user_id: int, patch: _UserPatch,
                            admin=Depends(_require_admin),
                            db: _Session = Depends(_get_db)):
    """Update a user's role, is_active, and/or pipeline limits (partial)."""
    target = db.get(_UserModel, user_id)
    if target is None:
        raise HTTPException(status_code=404, detail="User not found")

    # Lockout guard: an admin acting via JWT cannot demote or deactivate
    # their own account (would strand the admin panel). The service-secret
    # path (admin=None) is exempt — that's the recovery path.
    if admin is not None and getattr(admin, "id", None) == user_id:
        if patch.is_active is False or (
                patch.role is not None and patch.role != "admin"):
            raise HTTPException(
                status_code=400,
                detail="Cannot demote or deactivate your own account — "
                       "use another admin or the service secret.")

    if patch.role is not None:
        if patch.role not in _VALID_ROLES:
            raise HTTPException(
                status_code=400,
                detail=f"role must be one of {list(_VALID_ROLES)}")
        target.role = patch.role
    if patch.is_active is not None:
        target.is_active = patch.is_active
    for field in ("daily_pipeline_limit", "concurrent_pipeline_limit"):
        value = getattr(patch, field)
        if value is not None:
            if value < 0:
                raise HTTPException(
                    status_code=400, detail=f"{field} must be >= 0")
            setattr(target, field, value)

    db.commit()
    db.refresh(target)
    return _user_to_dict(target)


@router.get("/admin/usage")
async def admin_usage(_admin=Depends(_require_admin),
                      db: _Session = Depends(_get_db)):
    """Per-user pipeline usage counts across the three run stores.

    Sources: web_runs (analysis pipelines) and complacency_jobs (research
    jobs) in the run-archive DB, plus hedge_fund_flow_runs in the ORM DB.
    Rows with NULL user_id (pre-auth / service-triggered) are aggregated
    under 'unowned'. Cost tracking needs a dedicated ledger — counts only
    for now.
    """
    import traceback as _tb
    from src.data import db as _run_db

    by_user: dict = {}
    unowned: dict = {"analysis_runs": 0, "research_jobs": 0, "flow_runs": 0}

    def _bump(user_id, field, n=1, last_run=None):
        bucket = by_user.setdefault(
            str(user_id),
            {"analysis_runs": 0, "research_jobs": 0, "flow_runs": 0})
        bucket[field] += n
        if last_run and (field == "analysis_runs"):
            if last_run > (bucket.get("last_analysis_run") or ""):
                bucket["last_analysis_run"] = last_run

    out: dict = {}
    try:
        rows = _run_db.query(
            "SELECT user_id, COUNT(*) AS n, MAX(run_at) AS last_run "
            "FROM web_runs GROUP BY user_id")
        for r in rows:
            if r["user_id"] is None:
                unowned["analysis_runs"] += r["n"]
            else:
                _bump(r["user_id"], "analysis_runs", r["n"], r["last_run"])
    except Exception:
        out["web_runs_error"] = _tb.format_exc()[-400:]

    try:
        rows = _run_db.query(
            "SELECT user_id, COUNT(*) AS n FROM complacency_jobs "
            "GROUP BY user_id")
        for r in rows:
            if r["user_id"] is None:
                unowned["research_jobs"] += r["n"]
            else:
                _bump(r["user_id"], "research_jobs", r["n"])
    except Exception:
        out["research_jobs_error"] = _tb.format_exc()[-400:]

    try:
        rows = (db.query(_FlowRunModel.user_id,
                         _sa_func.count(_FlowRunModel.id))
                .group_by(_FlowRunModel.user_id).all())
        for uid, n in rows:
            if uid is None:
                unowned["flow_runs"] += n
            else:
                _bump(uid, "flow_runs", n)
    except Exception:
        out["flow_runs_error"] = _tb.format_exc()[-400:]

    out["by_user"] = by_user
    out["unowned"] = unowned
    return out


@router.post("/admin/backfill-convergence-cap")
async def backfill_convergence_cap(request: Request, 
    secret: str = "",
    ticker: str = "",
    tickers: str = "",
    dry_run: bool = True,
):
    """Apply Convergence Velocity cap + bear floor to historical web_runs rows
    without re-running the full pipeline.

    Mirrors the live cap logic in src/agents/analysis/dcf_agent.py:
      - 12m_targets[scen] capped at spot + max_capture × (scen_iv − spot)
      - Bear floor: 12m_targets[bear] ≤ spot × 0.85 for high-SBC profiles
      - Updates dcf_range[ticker]['12m_targets'] AND
        scenario_analysis[ticker]['12m_targets_by_scenario'] AND
        re-blends scenario_analysis[ticker]['12m_price_target']
        (probability-weighted)

    Query params:
      secret    — DB_UPLOAD_SECRET (required)
      ticker    — single ticker filter (e.g. 'MDB')
      tickers   — CSV list (e.g. 'MDB,MNDY,NET') — overrides `ticker` if both given
      dry_run   — default True. When True, returns proposed changes without
                  writing. Pass dry_run=false to actually persist.
    """
    if not _secret_ok(request, secret):
        raise HTTPException(status_code=403, detail="Invalid secret")

    paths = _get_db_paths()
    db_path = paths.get("run_archive")
    if not db_path or not os.path.exists(db_path):
        raise HTTPException(status_code=404, detail="run_archive DB not found")

    fmp_key = (os.environ.get("FMP_API_KEY") or "").strip()
    if not fmp_key:
        raise HTTPException(status_code=400, detail="FMP_API_KEY not configured on server")

    # Mirror of _HIGH_SBC_PROFILES in src/agents/analysis/dcf_agent.py.
    # Kept inline to avoid heavy import path; update both if either changes.
    HIGH_SBC = {
        "Growth SaaS",
        "Hyper-Growth Platform",
        
        "Cybersecurity / Mission-Critical SaaS",
    }

    # Resolve filter set
    target_tickers: list[str] = []
    if tickers:
        target_tickers = [t.strip().upper() for t in tickers.split(",") if t.strip()]
    elif ticker:
        target_tickers = [ticker.strip().upper()]

    conn = sqlite3.connect(db_path)
    conn.row_factory = sqlite3.Row

    if target_tickers:
        placeholders = ",".join("?" * len(target_tickers))
        rows = conn.execute(
            f"SELECT run_id, run_at, ticker, full_result_json FROM web_runs "
            f"WHERE ticker IN ({placeholders}) "
            f"AND full_result_json IS NOT NULL "
            f"AND json_extract(full_result_json, '$.checkpoint') IS NULL "
            f"ORDER BY run_at DESC",
            target_tickers,
        ).fetchall()
    else:
        rows = conn.execute(
            "SELECT run_id, run_at, ticker, full_result_json FROM web_runs "
            "WHERE full_result_json IS NOT NULL "
            "AND json_extract(full_result_json, '$.checkpoint') IS NULL "
            "ORDER BY run_at DESC"
        ).fetchall()

    summary = {
        "dry_run": dry_run,
        "tickers_filter": target_tickers or "all",
        "rows_processed": 0,
        "rows_updated": 0,
        "rows_skipped_no_dcf": 0,
        "rows_skipped_spot_failed": 0,
        "rows_skipped_no_change": 0,
        "changes": [],
    }

    import requests
    # Cache spot prices per ticker so a single backfill run doesn't fan out
    # one FMP call per row when the same ticker has many runs.
    spot_cache: dict[str, float | None] = {}

    def _get_spot(t: str) -> float | None:
        if t in spot_cache:
            return spot_cache[t]
        try:
            r = requests.get(
                "https://financialmodelingprep.com/stable/quote",
                params={"symbol": t, "apikey": fmp_key},
                timeout=10,
            )
            if r.status_code != 200:
                spot_cache[t] = None
                return None
            data = r.json()
            if data and isinstance(data, list) and data:
                p = float(data[0].get("price") or 0)
                spot_cache[t] = p if p > 0 else None
                return spot_cache[t]
        except Exception:
            pass
        spot_cache[t] = None
        return None

    for row in rows:
        summary["rows_processed"] += 1
        run_id = row["run_id"]
        t = row["ticker"]

        try:
            full = json.loads(row["full_result_json"])
        except Exception:
            continue

        data = full.get("data", {}) or {}
        dcf_range_map = data.get("dcf_range", {}) or {}
        dcf_t = dcf_range_map.get(t) or {}
        if not dcf_t:
            summary["rows_skipped_no_dcf"] += 1
            continue

        bear_iv = (dcf_t.get("bear") or {}).get("intrinsic_value")
        base_iv = (dcf_t.get("base") or {}).get("intrinsic_value")
        bull_iv = (dcf_t.get("bull") or {}).get("intrinsic_value")
        twelve = dcf_t.get("12m_targets") or {}
        bear_pt = twelve.get("bear")
        base_pt = twelve.get("base")
        bull_pt = twelve.get("bull")

        if not all(isinstance(v, (int, float)) and v > 0 for v in
                   (bear_iv, base_iv, bull_iv, bear_pt, base_pt, bull_pt)):
            summary["rows_skipped_no_dcf"] += 1
            continue

        spot = _get_spot(t)
        if spot is None or spot <= 0:
            summary["rows_skipped_spot_failed"] += 1
            continue

        # Profile resolution waterfall:
        #   1. data.profile_names[ticker]   — per-ticker map
        #   2. data.profile_name            — singular, primary ticker
        #   3. TICKER_SECTOR_LOOKUP[ticker] — fallback for older runs that
        #      predate profile_name persistence (e.g. yesterday's MNDY run
        #      stored '' even though MNDY is configured as Growth SaaS)
        profile_name = (data.get("profile_names") or {}).get(t) or data.get("profile_name") or ""
        if not profile_name:
            try:
                from src.data.sector_profiles import TICKER_SECTOR_LOOKUP
                _entry = TICKER_SECTOR_LOOKUP.get(t.upper())
                if _entry and len(_entry) >= 2:
                    profile_name = _entry[1] or ""
            except Exception:
                pass
        is_high_sbc = profile_name in HIGH_SBC
        max_capture = 0.20 if is_high_sbc else 0.35

        new_targets: dict[str, float] = {}
        any_changed = False
        for scen, scen_iv, scen_pt in [
            ("bear", bear_iv, bear_pt),
            ("base", base_iv, base_pt),
            ("bull", bull_iv, bull_pt),
        ]:
            new_pt = float(scen_pt)
            # Convergence Velocity cap (only when IV is above spot — gap exists)
            if scen_iv > spot and scen_pt > spot:
                gap = scen_iv - spot
                cap = spot + max_capture * gap
                if scen_pt > cap:
                    new_pt = round(cap, 2)
            # Bear floor for high-SBC names
            if scen == "bear" and is_high_sbc:
                bear_floor = spot * 0.85
                if new_pt > bear_floor:
                    new_pt = round(bear_floor, 2)
            if new_pt != scen_pt:
                any_changed = True
            new_targets[scen] = new_pt

        if not any_changed:
            summary["rows_skipped_no_change"] += 1
            continue

        # Re-blend probability-weighted 12m PT (same formula as scenario_agent.py:243)
        scen_map = (data.get("scenario_analysis") or {}).get(t) or {}
        bull_p = (scen_map.get("bull") or {}).get("probability") or 0.25
        base_p = (scen_map.get("base") or {}).get("probability") or 0.50
        bear_p = (scen_map.get("bear") or {}).get("probability") or 0.25
        # Snapshot OLD blended BEFORE we overwrite scen_map (was showing identical
        # old/new in dry-run output otherwise)
        old_blended_pt = scen_map.get("12m_price_target")
        new_blended_pt = round(
            new_targets["bull"] * bull_p
            + new_targets["base"] * base_p
            + new_targets["bear"] * bear_p,
            2,
        )

        # Update structures in place
        dcf_t["12m_targets"] = new_targets
        dcf_range_map[t] = dcf_t
        data["dcf_range"] = dcf_range_map
        if scen_map:
            scen_map["12m_targets_by_scenario"] = new_targets
            scen_map["12m_price_target"] = new_blended_pt
            sa_map = data.get("scenario_analysis", {}) or {}
            sa_map[t] = scen_map
            data["scenario_analysis"] = sa_map
        full["data"] = data

        if not dry_run:
            conn.execute(
                "UPDATE web_runs SET full_result_json = ? WHERE run_id = ?",
                (json.dumps(full), run_id),
            )

        summary["rows_updated"] += 1
        summary["changes"].append({
            "run_id": run_id,
            "run_at": row["run_at"],
            "ticker": t,
            "spot": spot,
            "profile": profile_name,
            "high_sbc": is_high_sbc,
            "max_capture": max_capture,
            "12m_pt": {
                "bear": {"old": bear_pt, "new": new_targets["bear"]},
                "base": {"old": base_pt, "new": new_targets["base"]},
                "bull": {"old": bull_pt, "new": new_targets["bull"]},
                "blended_old": scen_map.get("12m_price_target") if scen_map else None,
                "blended_new": new_blended_pt,
            },
        })

    if not dry_run:
        conn.commit()
    conn.close()
    return summary


@router.post("/admin/backfill-dcf-range")
async def backfill_dcf_range(request: Request, 
    secret: str = "",
    ticker: str = "",
    tickers: str = "",
    dry_run: bool = True,
    force: bool = False,
):
    """Re-run the DCF engine for historical web_runs rows whose dcf_range came
    back empty (the 2026-04-25 is_hk_ticker/is_sg_ticker NameError, fixed in
    commit a6c72d8 — see reference doc v2.6.0 for the full root-cause writeup).

    Only re-runs run_dcf_agent (deterministic, no LLM) — reuses every other
    context already captured in the row (sector, macro_regime, management
    guidance, REIT/bank/SaaS metrics, etc.) so the backfill reflects "what the
    DCF engine would have produced at run time, had it not crashed", not a
    fresh classification. Financials/quote/analyst-estimate data is fetched
    live (FMP has no historical snapshot API), so results reflect current
    data, not necessarily the exact figures available on the original run date.

    Query params:
      secret    — DB_UPLOAD_SECRET (required)
      ticker    — single ticker filter (e.g. 'FLUT')
      tickers   — CSV list (e.g. 'FLUT,PYPL,MOH') — overrides `ticker` if both given
      dry_run   — default True. Pass dry_run=false to actually persist.
      force     — default False (skip rows that already have a non-empty
                  dcf_range). Pass force=true to recompute and overwrite those
                  too — e.g. after a downstream fix like the profile_name
                  NameError in _run_backward_gate (2026-07-27) that left an
                  already-backfilled row's calibration_note stale/wrong even
                  though dcf_range itself wasn't empty.
    """
    if not _secret_ok(request, secret):
        raise HTTPException(status_code=403, detail="Invalid secret")

    paths = _get_db_paths()
    db_path = paths.get("run_archive")
    if not db_path or not os.path.exists(db_path):
        raise HTTPException(status_code=404, detail="run_archive DB not found")

    target_tickers: list[str] = []
    if tickers:
        target_tickers = [t.strip().upper() for t in tickers.split(",") if t.strip()]
    elif ticker:
        target_tickers = [ticker.strip().upper()]
    if not target_tickers:
        raise HTTPException(status_code=400, detail="ticker or tickers required")

    conn = sqlite3.connect(db_path)
    conn.row_factory = sqlite3.Row

    placeholders = ",".join("?" * len(target_tickers))
    rows = conn.execute(
        f"SELECT run_id, run_at, ticker, full_result_json FROM web_runs "
        f"WHERE ticker IN ({placeholders}) "
        f"AND full_result_json IS NOT NULL "
        f"AND json_extract(full_result_json, '$.checkpoint') IS NULL "
        f"ORDER BY run_at DESC",
        target_tickers,
    ).fetchall()

    summary = {
        "dry_run": dry_run,
        "tickers_filter": target_tickers,
        "rows_processed": 0,
        "rows_updated": 0,
        "rows_skipped_already_filled": 0,
        "rows_crashed": 0,
        "changes": [],
    }

    from datetime import date
    from src.agents.analysis.dcf_agent import run_dcf_agent

    end_date = date.today().strftime("%Y-%m-%d")

    for row in rows:
        summary["rows_processed"] += 1
        run_id = row["run_id"]
        t = row["ticker"]

        try:
            full = json.loads(row["full_result_json"])
        except Exception:
            continue

        data = full.get("data", {}) or {}
        existing_dcf = (data.get("dcf_range") or {}).get(t) or {}
        if existing_dcf and not force:
            summary["rows_skipped_already_filled"] += 1
            continue

        sector = (data.get("sectors") or {}).get(t) or data.get("sector") or "Tech"
        state = {
            "data": {
                "tickers": [t],
                "end_date": end_date,
                "sectors": {t: sector},
                "sector": sector,
                "macro_regime": data.get("macro_regime") or {},
                "management_guidance": data.get("management_guidance") or {},
                "segment_scenarios": data.get("segment_scenarios") or {},
                "guidance_estimates": data.get("guidance_estimates") or {},
                "pipeline_assets": data.get("pipeline_assets") or {},
                "reit_metrics": data.get("reit_metrics") or {},
                "bank_metrics": data.get("bank_metrics") or {},
                "saas_metrics": data.get("saas_metrics") or {},
                "framework_metrics": data.get("framework_metrics_all") or {},
                "dcf_calibration_signals": data.get("dcf_calibration") or {},
                "sector_confidence": "HIGH",
            },
            "metadata": {},
        }

        try:
            state = run_dcf_agent(state)
        except Exception as exc:
            summary["rows_crashed"] += 1
            summary["changes"].append({
                "run_id": run_id, "run_at": row["run_at"], "ticker": t,
                "status": "crashed", "error": f"{type(exc).__name__}: {str(exc)[:200]}",
            })
            continue

        new_dcf = state["data"].get("dcf_range", {}).get(t) or {}
        new_skip_reasons = state["data"].get("dcf_skip_reasons", {}) or {}

        if not new_dcf:
            summary["changes"].append({
                "run_id": run_id, "run_at": row["run_at"], "ticker": t,
                "status": "still_empty",
                "skip_reason": new_skip_reasons.get(t, "<no reason recorded>"),
            })
            continue

        dcf_range_map = data.get("dcf_range") or {}
        dcf_range_map[t] = new_dcf
        data["dcf_range"] = dcf_range_map
        if new_skip_reasons.get(t):
            skip_map = data.get("dcf_skip_reasons") or {}
            skip_map[t] = new_skip_reasons[t]
            data["dcf_skip_reasons"] = skip_map
        full["data"] = data

        if not dry_run:
            conn.execute(
                "UPDATE web_runs SET full_result_json = ? WHERE run_id = ?",
                (json.dumps(full), run_id),
            )

        summary["rows_updated"] += 1
        summary["changes"].append({
            "run_id": run_id,
            "run_at": row["run_at"],
            "ticker": t,
            "status": "filled",
            "data_source": new_dcf.get("data_source"),
            "profile": new_dcf.get("profile"),
            "base_iv": (new_dcf.get("base") or {}).get("intrinsic_value"),
        })

    if not dry_run:
        conn.commit()
    conn.close()
    return summary


@router.delete("/admin/row")
async def delete_row(request: Request, secret: str = "", db: str = "run_archive", table: str = "", key_col: str = "", key_val: str = ""):
    """Delete a single row by primary key."""
    if not _secret_ok(request, secret):
        raise HTTPException(status_code=403, detail="Invalid secret")
    if not table or not key_col or not key_val:
        raise HTTPException(status_code=400, detail="table, key_col, key_val required")

    paths = _get_db_paths()
    db_path = paths.get(db)
    if not db_path or not os.path.exists(db_path):
        raise HTTPException(status_code=404, detail=f"Database '{db}' not found")

    # Whitelist allowed key columns to prevent SQL injection
    allowed_keys = ["run_id", "id", "rowid", "ticker", "email", "provider", "cache_key"]
    if key_col not in allowed_keys:
        raise HTTPException(status_code=400, detail=f"key_col must be one of: {allowed_keys}")

    # For web_runs, use delete_run: it removes the report and hides its archive run
    # from History but KEEPS runs / ticker_signals / agent_signals / run_features (the
    # outcome labels are scored from them); also cleans research_summary_cache
    if table == "web_runs" and key_col == "run_id":
        from app.backend.services.analysis_service import delete_run
        success = delete_run(key_val)
        # Also clean research_summary_cache in hedge_fund.db
        try:
            hf_path = _get_db_paths().get("hedge_fund")
            if hf_path and os.path.exists(hf_path):
                hf_conn = sqlite3.connect(hf_path)
                hf_conn.execute("DELETE FROM research_summary_cache WHERE run_id = ?", (key_val,))
                hf_conn.commit()
                hf_conn.close()
        except Exception:
            pass
        return {"deleted": 1 if success else 0, "table": table, "key": f"{key_col}={key_val}", "cascaded": True}

    # For other tables, simple row delete
    conn = sqlite3.connect(db_path)
    cur = conn.execute(f"DELETE FROM [{table}] WHERE [{key_col}] = ?", (key_val,))
    conn.commit()
    deleted = cur.rowcount
    conn.close()
    return {"deleted": deleted, "table": table, "key": f"{key_col}={key_val}"}


@router.get("/admin/dashboard", response_class=HTMLResponse)
async def admin_dashboard(request: Request, secret: str = "", db: str = "run_archive", table: str = "", limit: int = 50, offset: int = 0):
    """HTML admin dashboard — one link to see everything."""
    if not _secret_ok(request, secret):
        raise HTTPException(status_code=403, detail="Invalid secret")

    paths = _get_db_paths()
    db_path = paths.get(db)
    if not db_path or not os.path.exists(db_path):
        raise HTTPException(status_code=404, detail=f"Database '{db}' not found")

    conn = sqlite3.connect(db_path)
    conn.row_factory = sqlite3.Row

    # Get all tables
    tables_info = []
    all_tables = conn.execute("SELECT name FROM sqlite_master WHERE type='table' ORDER BY name").fetchall()
    for (name,) in all_tables:
        count = conn.execute(f"SELECT COUNT(*) FROM [{name}]").fetchone()[0]
        tables_info.append({"name": name, "count": count})

    # Default to web_runs if no table selected
    if not table:
        table = "web_runs"

    # Validate table
    table_names = [t["name"] for t in tables_info]
    if table not in table_names:
        table = table_names[0] if table_names else ""

    # Determine primary key column for delete button
    pk_col = "rowid"
    if table == "web_runs":
        pk_col = "run_id"
    elif table in ("watchlist", "users", "api_keys", "hedge_fund_flows", "hedge_fund_flow_runs"):
        pk_col = "id"

    # Query rows
    rows = []
    columns = []
    total = 0
    if table:
        cols_info = conn.execute(f"PRAGMA table_info([{table}])").fetchall()
        columns = [r["name"] for r in cols_info]

        # For web_runs, exclude full_result_json (too large)
        display_cols = [c for c in columns if c != "full_result_json"]
        # Include rowid explicitly for tables that use it as pk_col (not in PRAGMA columns)
        if pk_col == "rowid" and "rowid" not in display_cols:
            display_cols = ["rowid"] + display_cols
        col_list = ", ".join(display_cols)

        total = conn.execute(f"SELECT COUNT(*) FROM [{table}]").fetchone()[0]

        # Determine sort order
        order = "run_at DESC" if "run_at" in columns else "rowid DESC"
        if "added_at" in columns:
            order = "added_at DESC"
        if "cached_at" in columns:
            order = "cached_at DESC"

        raw_rows = conn.execute(
            f"SELECT {col_list} FROM [{table}] ORDER BY {order} LIMIT ? OFFSET ?",
            (limit, offset),
        ).fetchall()
        rows = [dict(r) for r in raw_rows]
        columns = display_cols

    conn.close()

    # Build HTML
    base_url = f"/admin/dashboard?secret={secret}"

    # DB selector tabs
    db_tabs = ""
    for db_name in ["run_archive", "hedge_fund"]:
        active = "background:#2563eb;color:white;" if db_name == db else "background:#334155;color:#94a3b8;"
        db_tabs += f'<a href="{base_url}&db={db_name}" style="padding:6px 16px;border-radius:6px;text-decoration:none;font-size:13px;font-weight:600;{active}">{db_name}</a> '

    # Table tabs
    table_tabs = ""
    for t in tables_info:
        tname = t["name"]
        tcount = t["count"]
        active = "background:#1e40af;color:white;" if tname == table else "background:#1e293b;color:#64748b;border:1px solid #334155;"
        table_tabs += f'<a href="{base_url}&db={db}&table={tname}" style="padding:4px 12px;border-radius:4px;text-decoration:none;font-size:11px;font-weight:500;{active}">{tname} ({tcount})</a> '

    # Table rows
    table_html = ""
    if rows:
        # Header
        table_html += "<tr>"
        table_html += '<th style="padding:8px 6px;border-bottom:2px solid #334155;font-size:11px;color:#94a3b8;width:30px;"></th>'
        for col in columns:
            table_html += f'<th style="padding:8px 12px;text-align:left;border-bottom:2px solid #334155;font-size:11px;color:#94a3b8;text-transform:uppercase;letter-spacing:0.05em;white-space:nowrap;">{col}</th>'
        table_html += "</tr>"

        # Rows
        for i, row in enumerate(rows):
            bg = "#0f172a" if i % 2 == 0 else "#1e293b"
            pk_val = row.get(pk_col, "")
            row_id = f"row-{i}"
            table_html += f'<tr id="{row_id}" style="background:{bg};">'

            # Delete button
            table_html += f'''<td style="padding:4px 6px;border-bottom:1px solid #1e293b;text-align:center;">
                <button onclick="deleteRow('{db}', '{table}', '{pk_col}', '{pk_val}', '{row_id}')"
                    style="background:none;border:1px solid #ef4444;color:#ef4444;border-radius:4px;padding:2px 6px;font-size:10px;cursor:pointer;opacity:0.6;"
                    onmouseover="this.style.opacity='1';this.style.background='#ef4444';this.style.color='white';"
                    onmouseout="this.style.opacity='0.6';this.style.background='none';this.style.color='#ef4444';"
                    title="Delete this row">&#x2715;</button>
            </td>'''

            for col in columns:
                val = row.get(col, "")
                display = str(val) if val is not None else ""
                if len(display) > 80:
                    display = display[:77] + "..."
                style = "padding:6px 12px;font-size:12px;color:#e2e8f0;border-bottom:1px solid #1e293b;white-space:nowrap;"
                if col == "ticker":
                    style += "font-weight:700;color:#60a5fa;"
                elif col == "final_action":
                    colors = {"BUY": "#34d399", "SELL": "#f87171", "HOLD": "#fbbf24", "SHORT": "#fb923c"}
                    style += f"font-weight:700;color:{colors.get(str(val), '#94a3b8')};"
                elif col == "user_id" and val:
                    style += "color:#a78bfa;"
                table_html += f'<td style="{style}">{display}</td>'
            table_html += "</tr>"

    # Pagination
    prev_offset = max(0, offset - limit)
    next_offset = offset + limit
    pagination = f"""
        <div style="display:flex;align-items:center;gap:12px;margin-top:12px;">
            <span style="font-size:11px;color:#64748b;">Showing {offset+1}-{min(offset+limit, total)} of {total}</span>
            {'<a href="' + base_url + '&db=' + db + '&table=' + table + '&offset=' + str(prev_offset) + '&limit=' + str(limit) + '" style="color:#60a5fa;font-size:12px;text-decoration:none;">&larr; Prev</a>' if offset > 0 else ''}
            {'<a href="' + base_url + '&db=' + db + '&table=' + table + '&offset=' + str(next_offset) + '&limit=' + str(limit) + '" style="color:#60a5fa;font-size:12px;text-decoration:none;">Next &rarr;</a>' if next_offset < total else ''}
        </div>
    """

    html = f"""<!DOCTYPE html>
<html><head>
<title>AI Hedge Fund — Admin Dashboard</title>
<meta name="viewport" content="width=device-width, initial-scale=1">
</head>
<body style="margin:0;padding:20px;background:#0f172a;color:#e2e8f0;font-family:-apple-system,BlinkMacSystemFont,'Segoe UI',sans-serif;">
    <h1 style="font-size:20px;margin:0 0 16px 0;color:white;">AI Hedge Fund — Database</h1>

    <div style="margin-bottom:12px;display:flex;gap:8px;">{db_tabs}</div>
    <div style="margin-bottom:16px;display:flex;flex-wrap:wrap;gap:6px;">{table_tabs}</div>

    <div style="overflow-x:auto;border-radius:8px;border:1px solid #334155;">
        <table style="border-collapse:collapse;width:100%;min-width:600px;">
            {table_html}
        </table>
    </div>
    {pagination}

    <div style="margin-top:20px;font-size:10px;color:#475569;">
        Cloud DB path: {paths.get(db, '?')} | Tables: {len(tables_info)}
    </div>

    <script>
    async function deleteRow(db, table, keyCol, keyVal, rowId) {{
        if (!confirm('Delete row ' + keyCol + '=' + keyVal + ' from ' + table + '?')) return;
        try {{
            const res = await fetch(
                '/admin/row?secret={secret}&db=' + db + '&table=' + table + '&key_col=' + keyCol + '&key_val=' + encodeURIComponent(keyVal),
                {{ method: 'DELETE' }}
            );
            const data = await res.json();
            if (data.deleted > 0) {{
                document.getElementById(rowId).style.display = 'none';
            }} else {{
                alert('Row not found');
            }}
        }} catch (e) {{
            alert('Delete failed: ' + e.message);
        }}
    }}
    </script>
</body></html>"""

    return HTMLResponse(content=html)


# ── REIT breakdown backfill ────────────────────────────────────────────────
# One-shot migration endpoint that re-derives dcf_range.reit_breakdown for
# archived REIT runs created before commit 2d4843b (which first emitted the
# field). Runs the same logic as scripts/backfill_reit_breakdown.py but
# inside the already-running backend process, so it automatically targets
# the correct database path (Railway persistent volume) and uses the env's
# FMP_API_KEY. Remove once the backfill is complete.

@router.post("/admin/backfill-reit-breakdown")
async def backfill_reit_breakdown(request: Request, 
    secret: str = "",
    ticker: str = "",
    dry_run: bool = True,
    force: bool = False,
):
    """
    Retroactively populate reit_breakdown on archived REIT ticker_signals rows.

    Query params:
      secret   — DB_UPLOAD_SECRET (required)
      ticker   — optional, limit to one ticker (e.g. DLR)
      dry_run  — true (default) shows what would change without writing
      force    — true re-derives even when reit_breakdown already exists

    Example:
      curl -X POST 'https://BACKEND/admin/backfill-reit-breakdown?secret=XXX&ticker=DLR&dry_run=true'
      curl -X POST 'https://BACKEND/admin/backfill-reit-breakdown?secret=XXX&ticker=DLR&dry_run=false'
      curl -X POST 'https://BACKEND/admin/backfill-reit-breakdown?secret=XXX&dry_run=false'   # all REITs
    """
    if not _secret_ok(request, secret):
        raise HTTPException(status_code=403, detail="Invalid secret")

    # Ensure repo root is on sys.path so `scripts.backfill_reit_breakdown` resolves.
    # When Railway runs the app with the repo root as WORKDIR this is a no-op;
    # when uvicorn is started from app/backend it needs to be added.
    _REPO_ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", "..", ".."))
    if _REPO_ROOT not in sys.path:
        sys.path.insert(0, _REPO_ROOT)

    try:
        from scripts.backfill_reit_breakdown import backfill
    except ImportError as exc:
        raise HTTPException(status_code=500, detail=f"Cannot import backfill module: {exc}")

    try:
        result = backfill(
            dry_run=dry_run,
            target_ticker=ticker.upper() if ticker else None,
            force=force,
        )
    except Exception as exc:
        logger.exception("backfill_reit_breakdown failed")
        raise HTTPException(status_code=500, detail=f"Backfill failed: {exc}")

    # Redact the DB path from response — it's an internal filesystem path
    result.pop("db_path", None)
    return result


# ── Bank breakdown backfill ────────────────────────────────────────────────
# Mirror of the REIT backfill endpoint, targeting bank_breakdown. Uses the
# same bank ticker whitelist (_BANK_PROFILE_CALIBRATION entries) as the
# scripts/backfill_bank_breakdown.py CLI.

@router.post("/admin/backfill-bank-breakdown")
async def backfill_bank_breakdown(request: Request, 
    secret: str = "",
    ticker: str = "",
    dry_run: bool = True,
    force: bool = False,
):
    """
    Retroactively populate bank_breakdown on archived bank runs.

    Query params (same as /admin/backfill-reit-breakdown):
      secret, ticker, dry_run, force

    Example:
      curl -X POST 'https://BACKEND/admin/backfill-bank-breakdown?secret=XXX&ticker=JPM&dry_run=true'
    """
    if not _secret_ok(request, secret):
        raise HTTPException(status_code=403, detail="Invalid secret")

    _REPO_ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", "..", ".."))
    if _REPO_ROOT not in sys.path:
        sys.path.insert(0, _REPO_ROOT)

    try:
        from scripts.backfill_bank_breakdown import backfill as _bank_backfill
    except ImportError as exc:
        raise HTTPException(status_code=500, detail=f"Cannot import bank backfill: {exc}")

    try:
        result = _bank_backfill(
            dry_run=dry_run,
            target_ticker=ticker.upper() if ticker else None,
            force=force,
        )
    except Exception as exc:
        logger.exception("backfill_bank_breakdown failed")
        raise HTTPException(status_code=500, detail=f"Backfill failed: {exc}")

    result.pop("db_path", None)
    return result


# ── Backfill profile_name (v2.0.2 sub-sector column) ─────────────────────────
# Populates the new profile_name column (and inner full_result_json.data.
# profile_name field) on historic web_runs rows. Runs before /admin/reextract-
# metrics so the sector-extractor gate can fire correctly on pre-v2.0 runs.

@router.post("/admin/backfill-profile-name")
async def backfill_profile_name(request: Request, 
    secret: str = "",
    ticker: str = "",
    dry_run: bool = True,
    force: bool = False,
):
    """
    Backfill profile_name column + inner full_result_json.data.profile_name
    on historic web_runs rows archived before the strategic_router profile
    pre-classification feature (v2.0) landed.

    Query params:
      secret   — DB_UPLOAD_SECRET (required)
      ticker   — optional: limit to one ticker
      dry_run  — true (default) shows what would change without writing
      force    — true re-derives even when profile_name is already set

    Resolution tree (first non-empty wins):
      1. state.data.profile_name
      2. state.data.profile_names[ticker]
      3. TICKER_SECTOR_LOOKUP[ticker] — canonical fallback

    Examples:
      POST /admin/backfill-profile-name?secret=X&dry_run=true
      POST /admin/backfill-profile-name?secret=X&ticker=DDOG&dry_run=false
      POST /admin/backfill-profile-name?secret=X&force=true&dry_run=false
    """
    if not _secret_ok(request, secret):
        raise HTTPException(status_code=403, detail="Invalid secret")

    _REPO_ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", "..", ".."))
    if _REPO_ROOT not in sys.path:
        sys.path.insert(0, _REPO_ROOT)

    try:
        from scripts.backfill_profile_name import backfill
    except ImportError as exc:
        raise HTTPException(status_code=500, detail=f"Cannot import backfill: {exc}")

    try:
        result = backfill(
            dry_run=dry_run,
            target_ticker=ticker.upper() if ticker else None,
            force=force,
        )
    except Exception as exc:
        logger.exception("backfill_profile_name failed")
        raise HTTPException(status_code=500, detail=f"Backfill failed: {exc}")

    # Strip per-row detail from the summary response when there are many
    # rows — keeps response payload reasonable. Caller can still see
    # aggregates (by_profile, by_source, updated count).
    if len(result.get("rows", [])) > 50:
        result["rows"] = result["rows"][:50]
        result["rows_truncated"] = True

    return result


# ── Re-extract metrics (v2.0.1 _parse_llm_json recovery) ──────────────────────
# Re-runs the LLM extractor chain against EXISTING stored deep research in
# web_runs.full_result_json without triggering a fresh pipeline run. Use
# case: the v2.0.1 parser fix (commit 60489d1) recovers Qwen preamble-
# wrapped extractor responses the old parser silently dropped — this
# endpoint retrofits historic runs so the frontend sees the new fields
# without re-running the expensive research pipeline.

@router.post("/admin/reextract-metrics")
async def reextract_metrics(request: Request, 
    secret: str = "",
    ticker: str = "",
    tickers: str = "",
    run_id: str = "",
    limit: int = 1,
    dry_run: bool = True,
    verbose: bool = False,
    provider: str = "auto",
):
    """
    Re-run LLM extractors against stored deep research for one or more runs.

    Query params:
      secret   — DB_UPLOAD_SECRET (required)
      run_id   — target a specific web_runs.run_id UUID
      ticker   — process last N runs for one ticker (e.g. DDOG)
      tickers  — comma-separated tickers (e.g. DDOG,SNOW)
      limit    — per-ticker run count when using ticker/tickers (default 1)
      dry_run  — true (default) shows diff without writing; false writes

    Exactly one of {run_id, ticker, tickers} must be provided.

    Examples:
      POST /admin/reextract-metrics?secret=XXX&ticker=DDOG&dry_run=true
      POST /admin/reextract-metrics?secret=XXX&tickers=DDOG,SNOW&dry_run=false
      POST /admin/reextract-metrics?secret=XXX&run_id=abc-123&dry_run=false
    """
    if not _secret_ok(request, secret):
        raise HTTPException(status_code=403, detail="Invalid secret")

    # Mutual exclusion
    specified = sum(1 for x in (run_id, ticker, tickers) if x)
    if specified != 1:
        raise HTTPException(
            status_code=400,
            detail="Exactly one of run_id, ticker, tickers must be provided",
        )

    _REPO_ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", "..", ".."))
    if _REPO_ROOT not in sys.path:
        sys.path.insert(0, _REPO_ROOT)

    try:
        from src.memory.reextract_metrics import (
            reextract_by_ticker,
            reextract_for_run,
        )
    except ImportError as exc:
        raise HTTPException(status_code=500, detail=f"Cannot import reextract module: {exc}")

    # Validate provider
    if provider not in {"auto", "qwen", "anthropic"}:
        raise HTTPException(
            status_code=400,
            detail=f"provider must be one of 'auto', 'qwen', 'anthropic' (got {provider!r})",
        )

    try:
        if run_id:
            results = [reextract_for_run(run_id, dry_run=dry_run, verbose=verbose, provider=provider)]
        elif ticker:
            results = reextract_by_ticker(ticker, dry_run=dry_run, limit=limit,
                                           verbose=verbose, provider=provider)
        else:
            # tickers: comma-separated
            _list = [t.strip().upper() for t in tickers.split(",") if t.strip()]
            results = []
            for t in _list:
                results.extend(reextract_by_ticker(
                    t, dry_run=dry_run, limit=limit,
                    verbose=verbose, provider=provider,
                ))
    except Exception as exc:
        logger.exception("reextract_metrics failed")
        raise HTTPException(status_code=500, detail=f"Re-extract failed: {exc}")

    # Summary
    ok       = sum(1 for r in results if r.get("ok"))
    updated  = sum(1 for r in results if r.get("updated"))
    would_up = sum(1 for r in results if r.get("would_update"))

    return {
        "dry_run": dry_run,
        "count": len(results),
        "succeeded": ok,
        "updated": updated,
        "would_update": would_up,
        "results": results,
    }



@router.post("/admin/vgpm-backfill")
async def vgpm_backfill(request: Request, 
    secret: str = "",
    since: str = "2026-04-25T00:00:00+00:00",
    dry_run: bool = True,
    sample_limit: int = 50,
):
    """Recompute VGPM for historical web_runs using the new sector-aware
    sub-score bands shipped in commit 74a0b26 (src/utils/vgpm_thresholds.py).

    The pre-fix VGPM scorer used cross-sector universal threshold bands, so
    every analysed ticker collapsed to B-band letter grades post-2026-04-25.
    The sector-aware fix produces realistic grade distributions, but only
    affects FRESH runs (anything analysed AFTER the deploy). This endpoint
    re-runs `_compute_vgpm()` against the inputs already saved in each
    historical web_runs row, using the new sector-aware bands, and writes
    the recomputed VGPM back in place.

    Idempotent: same inputs → same outputs. Re-running after the first apply
    is a no-op.

    Query params:
      secret       — DB_UPLOAD_SECRET (required)
      since        — ISO-8601 lower bound (default: 2026-04-25T00:00:00+00:00)
      dry_run      — default True. When True, computes diffs but does NOT
                     write. Pass dry_run=false to actually persist.
      sample_limit — cap on grade_changes detail in response (default 50)

    Returns: full summary dict with runs_examined / runs_updated /
    tickers_updated / sample grade_changes (pre→post per ticker per dim).
    """
    if not _secret_ok(request, secret):
        raise HTTPException(status_code=403, detail="Invalid secret")

    paths = _get_db_paths()
    db_path = paths.get("run_archive")
    if not db_path or not os.path.exists(db_path):
        raise HTTPException(status_code=404, detail="run_archive DB not found")

    from src.data.backfill_vgpm import backfill_vgpm_for_runs
    return backfill_vgpm_for_runs(
        db_path=db_path,
        since_iso=since,
        dry_run=dry_run,
        sample_limit=sample_limit,
    )


# ── Valuation steward (owner, 2026-12-02) ───────────────────────────────────

@router.get("/admin/steward")
async def steward_overview(request: Request, secret: str = "", issues: int = 1):
    """The latest digest, the proposals awaiting approval, and (issues=1) the open issues."""
    if not _secret_ok(request, secret):
        raise HTTPException(status_code=403, detail="Invalid secret")
    import asyncio
    from src.monitoring import steward
    out = {"digest": await asyncio.to_thread(steward.latest_digest),
           "pending": await asyncio.to_thread(steward.list_proposals, "pending"),
           "running": await asyncio.to_thread(steward.list_proposals, "running")}
    if issues:
        out["open_issues"] = await asyncio.to_thread(steward.open_issues)
    if out["digest"]:
        out["text"] = steward.format_text(out["digest"])
    return out


@router.post("/admin/steward/run")
async def steward_run(request: Request, secret: str = "", hygiene: bool = False):
    """Run a pass now. hygiene=false (default) only detects, records and proposes: the comps / TDnet refreshes can
    take minutes and belong to the nightly worker job."""
    if not _secret_ok(request, secret):
        raise HTTPException(status_code=403, detail="Invalid secret")
    import asyncio
    from src.monitoring import steward
    d = await asyncio.to_thread(steward.run_steward, hygiene=hygiene)
    return {"digest": d, "text": steward.format_text(d)}


@router.post("/admin/covered/build")
async def covered_build(request: Request, secret: str = "", tickers: str = "", max: _Optional[int] = None):
    """Covered universe (owner, 2026-12-03): run a builder pass now -- system runs for covered names with no report,
    a material filing since it, or (COVERED_REFRESH_DAYS) an old one. tickers (comma-separated, any spelling) limits
    the pass to those names and rebuilds them even when current; tickers=ALL rebuilds every covered name. max overrides
    COVERED_MAX_RUNS_PER_PASS (the initial build: tickers=ALL&max=35)."""
    if not _secret_ok(request, secret):
        raise HTTPException(status_code=403, detail="Invalid secret")
    from app.backend.services import covered_universe
    wanted = [t.strip() for t in (tickers or "").split(",") if t.strip()] or None
    if max is not None and not (0 <= max <= 100):
        raise HTTPException(status_code=422, detail="max must be between 0 and 100")
    return await covered_universe.build_pass(tickers=wanted, max_runs=max, trigger="admin")


@router.get("/admin/covered")
async def covered_status(request: Request, secret: str = ""):
    """Coverage status: every name's report state, the last pass and recent builds."""
    if not _secret_ok(request, secret):
        raise HTTPException(status_code=403, detail="Invalid secret")
    import asyncio
    from app.backend.services import covered_universe
    return {"names": await asyncio.to_thread(covered_universe.coverage_list, False),
            "last_pass": await asyncio.to_thread(covered_universe.last_pass),
            "builds": await asyncio.to_thread(covered_universe.recent_builds, 60)}


@router.post("/admin/steward/proposals/{pid}/approve")
async def steward_approve(request: Request, pid: str, secret: str = "", note: str = "", revalue: bool = False):
    """Approve a proposal. A template_update accepts its holdco template version and a captive_input_update its
    captive-finance input version (revalue=true also queues a re-valuation); a revalue proposal queues the re-run."""
    if not _secret_ok(request, secret):
        raise HTTPException(status_code=403, detail="Invalid secret")
    from app.backend.services import steward_actions as sa
    try:
        return await sa.approve(pid, by="owner", note=note or None, revalue=revalue)
    except sa.StewardActionError as exc:
        raise HTTPException(status_code=exc.status, detail=exc.detail)


@router.get("/admin/holdco/templates/{ticker}/versions")
async def holdco_template_versions(request: Request, ticker: str, secret: str = ""):
    if not _secret_ok(request, secret):
        raise HTTPException(status_code=403, detail="Invalid secret")
    import asyncio
    from src.data import holdco_template_store as store
    return {"ticker": ticker.upper(), "versions": await asyncio.to_thread(store.list_versions, ticker)}


@router.post("/admin/holdco/templates/{ticker}/rollback")
async def holdco_template_rollback(request: Request, ticker: str, secret: str = "", version: int = 0, note: str = ""):
    """Rollback: version=N re-accepts that version (the live one is superseded); version=0 reverts to the repo file."""
    if not _secret_ok(request, secret):
        raise HTTPException(status_code=403, detail="Invalid secret")
    if not note.strip():
        raise HTTPException(status_code=400, detail="a rollback needs a note (why, in a line)")
    import asyncio
    from src.data import holdco_template_store as store
    if version <= 0:
        n = await asyncio.to_thread(store.revert_to_baseline, ticker, "owner", note.strip())
        return {"ticker": ticker.upper(), "live": "repo", "superseded": n}
    if not await asyncio.to_thread(store.accept, ticker, version, "owner", f"rollback: {note.strip()}"):
        raise HTTPException(status_code=404, detail=f"no acceptable version {version} for {ticker.upper()}")
    return {"ticker": ticker.upper(), "live": version}


@router.get("/admin/captive/{ticker}/versions")
async def captive_input_versions(request: Request, ticker: str, secret: str = ""):
    if not _secret_ok(request, secret):
        raise HTTPException(status_code=403, detail="Invalid secret")
    import asyncio
    from src.data import captive_input_store as store
    return {"ticker": ticker.upper(), "versions": await asyncio.to_thread(store.list_versions, ticker)}


@router.post("/admin/captive/{ticker}/rollback")
async def captive_input_rollback(request: Request, ticker: str, secret: str = "", version: int = 0, note: str = ""):
    """Rollback: version=N re-accepts that captive input version; version=0 reverts to the repo input file."""
    if not _secret_ok(request, secret):
        raise HTTPException(status_code=403, detail="Invalid secret")
    if not note.strip():
        raise HTTPException(status_code=400, detail="a rollback needs a note (why, in a line)")
    import asyncio
    from src.data import captive_input_store as store
    if version <= 0:
        n = await asyncio.to_thread(store.revert_to_baseline, ticker, "owner", note.strip())
        return {"ticker": ticker.upper(), "live": "repo", "superseded": n}
    if not await asyncio.to_thread(store.accept, ticker, version, "owner", f"rollback: {note.strip()}"):
        raise HTTPException(status_code=404, detail=f"no acceptable version {version} for {ticker.upper()}")
    return {"ticker": ticker.upper(), "live": version}


@router.post("/admin/steward/proposals/{pid}/reject")
async def steward_reject(request: Request, pid: str, secret: str = "", note: str = ""):
    if not _secret_ok(request, secret):
        raise HTTPException(status_code=403, detail="Invalid secret")
    import asyncio
    from src.monitoring import steward
    if not await asyncio.to_thread(steward.reject, pid, note or "rejected"):
        raise HTTPException(status_code=409, detail=f"proposal {pid} is not pending")
    return {"id": pid, "status": "rejected"}


@router.post("/admin/steward/issues/{fingerprint}/settle")
async def steward_settle(request: Request, fingerprint: str, secret: str = "", note: str = ""):
    """The owner's decision: known and accepted; never raised again unless reopened."""
    if not _secret_ok(request, secret):
        raise HTTPException(status_code=403, detail="Invalid secret")
    if not note.strip():
        raise HTTPException(status_code=400, detail="a settle needs a note (the decision, in a line)")
    import asyncio
    from src.monitoring import steward
    if not await asyncio.to_thread(steward.settle, fingerprint, note.strip()):
        raise HTTPException(status_code=404, detail=f"no issue {fingerprint}")
    return {"fingerprint": fingerprint, "status": "settled"}


@router.post("/admin/steward/issues/{fingerprint}/reopen")
async def steward_reopen(request: Request, fingerprint: str, secret: str = ""):
    if not _secret_ok(request, secret):
        raise HTTPException(status_code=403, detail="Invalid secret")
    import asyncio
    from src.monitoring import steward
    if not await asyncio.to_thread(steward.reopen, fingerprint):
        raise HTTPException(status_code=404, detail=f"no issue {fingerprint}")
    return {"fingerprint": fingerprint, "status": "open"}


# ── Filing and event watcher (owner, 2026-12-02) ────────────────────────────

@router.get("/admin/filing-watch")
async def filing_watch_list(request: Request, secret: str = "", ticker: str = "", days: int = 7, material: int = 1):
    """Recent filings the watcher stored (material only by default), newest first."""
    if not _secret_ok(request, secret):
        raise HTTPException(status_code=403, detail="Invalid secret")
    import asyncio
    from datetime import datetime, timedelta, timezone
    from src.data import db as _db
    from app.backend.services import filing_watcher as fw

    def _q():
        fw.ensure_table()
        since = (datetime.now(timezone.utc) - timedelta(days=max(1, min(days, 180)))).replace(tzinfo=None).isoformat()
        sql = ("SELECT ticker, source, form, title, url, filed_at, signal, material, severity, direction, why, judged_by "
               "FROM filing_events WHERE filed_at > ?")
        params: list = [since]
        if ticker:
            sql += " AND ticker = ?"
            params.append(ticker.upper())
        if material:
            sql += " AND material = 1"
        rows = _db.query(sql + " ORDER BY filed_at DESC LIMIT 300", params) or []
        return [dict(r) for r in rows]
    return {"events": await asyncio.to_thread(_q)}


@router.post("/admin/filing-watch/poll")
async def filing_watch_poll(request: Request, secret: str = ""):
    """Run one watcher poll now (the hourly worker job's body)."""
    if not _secret_ok(request, secret):
        raise HTTPException(status_code=403, detail="Invalid secret")
    from app.backend.services import filing_watcher as fw
    res = await fw.run_poll()
    return {k: v for k, v in res.items() if k != "_new_events"}


# ── Material news events (owner, 2026-12-05) ────────────────────────────────

@router.get("/admin/news-events")
async def news_events_list(request: Request, secret: str = "", ticker: str = "", days: int = 7, material: int = 0):
    """Judged news events (all verdicts by default; material=1 for material only), newest first."""
    if not _secret_ok(request, secret):
        raise HTTPException(status_code=403, detail="Invalid secret")
    import asyncio
    from app.backend.services import news_event_watcher as nw
    return {"events": await asyncio.to_thread(nw.list_events, ticker or None, days, bool(material))}


@router.get("/admin/news-events/preview")
async def news_events_preview(request: Request, ticker: str, secret: str = ""):
    """Dry run for one ticker: the window's stories, which qualify and why. No model call, nothing written."""
    if not _secret_ok(request, secret):
        raise HTTPException(status_code=403, detail="Invalid secret")
    import asyncio
    from app.backend.services import news_event_watcher as nw
    return await asyncio.to_thread(nw.preview, ticker)


@router.post("/admin/news-events/poll")
async def news_events_poll(request: Request, secret: str = ""):
    """Run one news-event poll now (the hourly job runs it after the filing poll)."""
    if not _secret_ok(request, secret):
        raise HTTPException(status_code=403, detail="Invalid secret")
    from app.backend.services import news_event_watcher as nw
    res = await nw.run_poll()
    return {k: v for k, v in res.items() if k != "_new_events"}


# ── Owner review holds (owner, 2026-12-02) ──────────────────────────────────

@router.get("/admin/review-holds")
async def review_holds_list(request: Request, secret: str = ""):
    if not _secret_ok(request, secret):
        raise HTTPException(status_code=403, detail="Invalid secret")
    import asyncio
    from app.backend.services import review_holds as rh
    return {"active": await asyncio.to_thread(rh.list_active)}


@router.post("/admin/review-holds/{ticker}")
async def review_holds_place(request: Request, ticker: str, secret: str = "", reason: str = ""):
    """Put a ticker Under Review: its reports withhold the rating and target on read until the hold is lifted."""
    if not _secret_ok(request, secret):
        raise HTTPException(status_code=403, detail="Invalid secret")
    if len(reason.strip()) < 20:
        raise HTTPException(status_code=400, detail="a hold needs a customer-readable reason (20+ characters)")
    import asyncio
    from app.backend.services import review_holds as rh
    return await asyncio.to_thread(rh.place, ticker, reason)


@router.post("/admin/review-holds/{ticker}/lift")
async def review_holds_lift(request: Request, ticker: str, secret: str = "", note: str = ""):
    if not _secret_ok(request, secret):
        raise HTTPException(status_code=403, detail="Invalid secret")
    import asyncio
    from app.backend.services import review_holds as rh
    if not await asyncio.to_thread(rh.lift, ticker, note or "lifted"):
        raise HTTPException(status_code=404, detail=f"no active hold on {ticker}")
    return {"ticker": ticker.upper(), "active": False}
