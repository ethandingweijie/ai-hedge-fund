"""Privacy (owner, 2026-12-09): a member's History / Recent list shows only their own runs.

Before the fix the list also carried every system run (web_runs.user_id NULL -- the covered universe), unowned
legacy rows and the whole CLI archive, so one account's research showed up in everyone's Recent list.
"""
from __future__ import annotations

import inspect
import sqlite3

import pytest

from app.backend.services import analysis_service as svc


@pytest.fixture
def tmp_db(tmp_path, monkeypatch):
    db_path = tmp_path / "run_archive_test.db"
    monkeypatch.setenv("RUN_ARCHIVE_PATH", str(db_path))
    svc._ensure_web_runs_table()
    conn = sqlite3.connect(db_path)
    rows = [("u1a", "AAPL", 1), ("u1b", "TSLA", 1), ("u2a", "CRWD", 2), ("sys", "NVDA", None)]
    for i, (rid, t, uid) in enumerate(rows):
        conn.execute("INSERT INTO web_runs (run_id, run_at, ticker, model_name, full_result_json, user_id) "
                     "VALUES (?, ?, ?, 'm', '{}', ?)", (rid, f"2026-12-0{i + 1}T00:00:00", t, uid))
    conn.execute("INSERT INTO runs (run_id, run_at, model_name, sector) VALUES ('cli1', '2026-11-01T00:00:00', 'm', 'Tech')")
    conn.execute("INSERT INTO ticker_signals (run_id, ticker, final_action) VALUES ('cli1', 'MSFT', 'BUY')")
    conn.commit()
    conn.close()
    return db_path


def _ids(**kw):
    return {r["run_id"] for r in svc.get_history(**kw)["items"]}


def test_a_member_sees_only_their_own_runs(tmp_db):
    assert _ids(user_id=2, own_only=True) == {"u2a"}
    assert _ids(user_id=1, own_only=True) == {"u1a", "u1b"}
    assert svc.get_history(user_id=2, own_only=True)["total"] == 1


def test_no_user_with_own_only_sees_nothing(tmp_db):
    assert _ids(user_id=None, own_only=True) == set()


def test_admin_view_keeps_system_and_archive_runs(tmp_db):
    assert _ids(user_id=1) == {"u1a", "u1b", "sys", "cli1"}


def test_route_scopes_members_and_signed_out_callers_to_their_own_runs():
    from app.backend.routes import analysis as a
    src = inspect.getsource(a.get_runs)
    assert "own_only = (not _is_admin_user(_user)) and (_user is not None or auth_enforced())" in src
    assert "own_only=own_only" in src
