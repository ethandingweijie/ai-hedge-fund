"""Owner console API (owner, 2026-12-02): admin only; the same steward actions the CLI takes."""
import pytest
from fastapi import FastAPI, HTTPException
from fastapi.testclient import TestClient

from src.data import db


@pytest.fixture()
def temp_db(monkeypatch, tmp_path):
    monkeypatch.delenv("DATABASE_URL", raising=False)
    monkeypatch.setenv("RUN_ARCHIVE_PATH", str(tmp_path / "run_archive.db"))
    db.close_all_connections()
    yield
    db.close_all_connections()


class _Admin:
    id = 1
    role = "admin"


def _client(admin: bool):
    from app.backend.routes import deps
    from app.backend.routes.owner import router
    app = FastAPI()
    app.include_router(router, prefix="/owner")

    def _dep():
        if not admin:
            raise HTTPException(status_code=403, detail="Admin access required")
        return _Admin()

    app.dependency_overrides[deps.require_admin] = _dep
    return TestClient(app)


def test_non_admins_are_refused(temp_db):
    c = _client(admin=False)
    assert c.get("/owner/steward").status_code == 403
    assert c.post("/owner/steward/proposals/x/approve", json={"note": ""}).status_code == 403
    assert c.post("/owner/holds", json={"ticker": "Z74.SI", "reason": "x" * 25}).status_code == 403


def test_admin_sees_the_queue_and_decisions_are_recorded_under_the_owner(temp_db):
    from src.monitoring import steward as sw
    sw.ensure_tables()
    v = sw.run_view("r1", "AAA", "2026-11-20T00:00:00", {"data": {"dcf_range": {"AAA": {
        "base": {"intrinsic_value": 10.0}, "pt_bridge": {"spot": 9.0}, "12m_targets": {"base": 11.0}}}}})
    pid = sw.upsert_proposals([v], {"AAA": [{"code": "macro_fallback", "why": "fallback regime"}]})[0]["id"]
    c = _client(admin=True)
    ov = c.get("/owner/steward").json()
    assert [p["id"] for p in ov["pending"]] == [pid] and ov["pending"][0]["before"]["target"] == 11.0
    assert c.post(f"/owner/steward/proposals/{pid}/reject", json={"note": ""}).status_code == 400   # a reason is required
    r = c.post(f"/owner/steward/proposals/{pid}/reject", json={"note": "fallback was harmless here"})
    assert r.status_code == 200
    p = sw.get_proposal(pid)
    assert p["status"] == "rejected" and p["decided_by"] == "owner:1"
    assert c.get("/owner/steward").json()["decided"][0]["id"] == pid


def test_holds_from_the_console(temp_db):
    c = _client(admin=True)
    assert c.post("/owner/holds", json={"ticker": "Z74.SI", "reason": "too short"}).status_code == 422
    assert c.post("/owner/holds", json={"ticker": "Z74.SI", "reason": "a valuation input is being corrected now"}).status_code == 200
    assert [h["ticker"] for h in c.get("/owner/steward").json()["holds"]] == ["Z74.SI"]
    assert c.post("/owner/holds/Z74.SI/lift", json={"note": "done"}).status_code == 200
    assert c.get("/owner/steward").json()["holds"] == []
