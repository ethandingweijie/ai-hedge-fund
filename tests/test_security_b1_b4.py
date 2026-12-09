"""Security review 2026-12-09, blockers B1-B4 (owner: "proceed b1-4").

B1  a signed-in user could delete the covered (system, user_id NULL) reports.
B2  a signed-in user could save an estimate override on a covered report, which every reader then saw.
B3  /analysis/research-summary summarised text the CLIENT sent and cached it under any run_id.
B4  operator jobs were open to every account while BILLING_ENFORCED was off; four more had no gate at all. Ad-hoc
    Complacency scoring and the Hundred-Q rescore stay open: they are plan features (test_billing) -- metering open.
"""
from __future__ import annotations

import asyncio
import json
import sqlite3
from types import SimpleNamespace

import pytest
from fastapi import HTTPException

from app.backend.routes import analysis as A
from app.backend.routes import deps, research, screener
from app.backend.services import analysis_service as svc

ADMIN = SimpleNamespace(id=1, role="admin")
ALICE = SimpleNamespace(id=7, role="member")
BOB = SimpleNamespace(id=8, role="member")


@pytest.fixture
def tmp_db(tmp_path, monkeypatch):
    db_path = tmp_path / "run_archive_test.db"
    monkeypatch.setenv("RUN_ARCHIVE_PATH", str(db_path))
    svc._ensure_web_runs_table()
    return db_path


def _web(db_path, run_id, user_id, data=None):
    conn = sqlite3.connect(db_path)
    conn.execute("INSERT INTO web_runs (run_id, run_at, ticker, model_name, full_result_json, user_id) "
                 "VALUES (?, '2026-12-01T00:00:00', 'AAPL', 'm', ?, ?)",
                 (run_id, json.dumps({"ticker": "AAPL", "data": data or {"tickers": ["AAPL"]}}), user_id))
    conn.commit()
    conn.close()


def _rows(db_path, run_id):
    conn = sqlite3.connect(db_path)
    try:
        return conn.execute("SELECT COUNT(*) FROM web_runs WHERE run_id = ?", (run_id,)).fetchone()[0]
    finally:
        conn.close()


def _as(monkeypatch, user):
    monkeypatch.setattr(A, "_get_user", lambda request, db: user)


# ── B1 ────────────────────────────────────────────────────────────────────────

def test_b1_a_user_cannot_delete_a_system_run(tmp_db):
    _web(tmp_db, "sys", None)
    assert svc.delete_run("sys", user_id=7) is False
    assert _rows(tmp_db, "sys") == 1


def test_b1_owner_deletes_own_run_and_privileged_path_deletes_system_run(tmp_db):
    _web(tmp_db, "mine", 7)
    _web(tmp_db, "sys", None)
    assert svc.delete_run("mine", user_id=7) is True
    assert svc.delete_run("sys") is True                       # admin route / admin user path


def test_b1_route_maps_admin_to_the_privileged_path(tmp_db, monkeypatch):
    _web(tmp_db, "sys", None)
    _as(monkeypatch, ALICE)
    with pytest.raises(HTTPException) as e:
        asyncio.run(A.delete_run("sys", request=None, db=None))
    assert e.value.status_code == 404 and _rows(tmp_db, "sys") == 1
    _as(monkeypatch, None)
    with pytest.raises(HTTPException) as e:
        asyncio.run(A.delete_run("sys", request=None, db=None))
    assert e.value.status_code == 401
    _as(monkeypatch, ADMIN)
    assert asyncio.run(A.delete_run("sys", request=None, db=None)) == {"deleted": "sys"}


# ── B2 ────────────────────────────────────────────────────────────────────────

def test_b2_only_the_owner_or_an_admin_may_change_a_runs_estimates(tmp_db, monkeypatch):
    _web(tmp_db, "sys", None)
    _web(tmp_db, "alice", 7)
    for user, run_id, code in ((None, "sys", 401), (ALICE, "sys", 403), (BOB, "alice", 403), (ALICE, "nope", 404)):
        _as(monkeypatch, user)
        with pytest.raises(HTTPException) as e:
            A._require_run_writer(run_id, None, None)
        assert e.value.status_code == code, (user, run_id)
    _as(monkeypatch, ALICE)
    assert A._require_run_writer("alice", None, None) is ALICE
    _as(monkeypatch, ADMIN)
    assert A._require_run_writer("sys", None, None) is ADMIN


def test_b2_every_write_route_checks_the_writer():
    import inspect
    for fn in (A.save_estimate_override, A.clear_estimate_override, A.regenerate_pm_text):
        assert "_require_run_writer" in inspect.getsource(fn), fn.__name__


# ── B3 ────────────────────────────────────────────────────────────────────────

def test_b3_summary_sources_come_from_the_stored_run(tmp_db):
    _web(tmp_db, "sys", None, {"tickers": ["AAPL"], "industry_brief": "AAPL brief", "deep_research": "AAPL research"})
    assert svc.get_research_sources("sys") == {"user_id": None, "ticker": "AAPL",
                                               "industry_brief": "AAPL brief", "deep_research": "AAPL research"}
    assert svc.get_research_sources("nope") is None


def test_b3_unknown_or_unreadable_runs_are_refused_before_any_cache_or_llm(tmp_db, monkeypatch):
    _web(tmp_db, "alice", 7, {"tickers": ["AAPL"], "industry_brief": "AAPL brief"})
    req = A._ResearchSummaryReq(run_id="nope", ticker="AAPL", industry_brief="AAPL attacker text")
    _as(monkeypatch, BOB)
    with pytest.raises(HTTPException) as e:
        asyncio.run(A.post_research_summary(req, request=None, db=None))
    assert e.value.status_code == 404
    req = A._ResearchSummaryReq(run_id="alice", ticker="AAPL")
    with pytest.raises(HTTPException) as e:
        asyncio.run(A.post_research_summary(req, request=None, db=None))
    assert e.value.status_code == 404


def test_b3_client_text_is_never_the_source():
    import inspect
    src = inspect.getsource(A.post_research_summary)
    assert "body.industry_brief" not in src and "body.deep_research" not in src


# ── B4 ────────────────────────────────────────────────────────────────────────

def test_b4_operator_gate_holds_with_billing_off(monkeypatch):
    monkeypatch.delenv("BILLING_ENFORCED", raising=False)
    monkeypatch.setenv("DB_UPLOAD_SECRET", "s3cret-for-tests")
    monkeypatch.setattr(deps, "get_user_from_token", lambda tok, db: {"m": ALICE, "a": ADMIN}.get(tok))
    for auth in (None, "Bearer m"):
        with pytest.raises(HTTPException) as e:
            deps.operator_gate(authorization=auth, x_admin_secret=None, db=None)
        assert e.value.status_code == 403
    assert deps.operator_gate(authorization="Bearer a", x_admin_secret=None, db=None) is None
    assert deps.operator_gate(authorization=None, x_admin_secret="s3cret-for-tests", db=None) is None


def _gated(router, method, path):
    for r in router.routes:
        if getattr(r, "path", "").endswith(path) and method in getattr(r, "methods", set()):
            return any(getattr(d, "call", None) is deps.operator_gate for d in r.dependant.dependencies)
    raise AssertionError(f"route not found: {method} {path}")


@pytest.mark.parametrize("method,path", [
    ("POST", "/ideas/idea-of-the-day/{idea_id}/chat"),
    ("POST", "/ideas/idea-of-the-day/{idea_id}/shortlist"),
    ("DELETE", "/ideas/idea-of-the-day/shortlist/{idea_id}"),
    ("POST", "/ideas/hk50/qual/{ticker}"),
    ("POST", "/ideas/hk50/refresh"),
])
def test_b4_shared_state_and_llm_jobs_are_operator_only(method, path):
    assert _gated(research.router, method, path)


def test_b4_universe_backfill_is_operator_only():
    assert _gated(screener.router, "POST", "/admin/backfill-universe")
