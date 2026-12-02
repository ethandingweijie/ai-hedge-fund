"""Holdco template refresh (owner, 2026-12-02): review-due detection, discount re-measurement, Korean rebuild diffs,
the versioned overlay, and approval of template_update proposals. No network: every fetch is stubbed."""
from __future__ import annotations

import asyncio
import json
from datetime import date

import pytest

from src.data import db
from src.data import holdco_template_store as store
from src.monitoring import holdco_refresh as hr
from src.monitoring import steward as sw

TODAY = date(2026, 12, 2)


@pytest.fixture()
def temp_db(monkeypatch, tmp_path):
    monkeypatch.delenv("DATABASE_URL", raising=False)
    monkeypatch.setenv("RUN_ARCHIVE_PATH", str(tmp_path / "run_archive.db"))
    for k in ("STEWARD", "STEWARD_HYGIENE", "STEWARD_PROPOSALS"):
        monkeypatch.delenv(k, raising=False)
    monkeypatch.setenv("STEWARD_HOLDCO_REFRESH", "on")
    db.close_all_connections()
    store.invalidate()
    sw.ensure_tables()
    yield
    store.invalidate()
    db.close_all_connections()


def _kr(**kw):
    t = {"name": "KR holdco", "currency": "KRW", "built_as_of": "2026-12-01", "holdco_discount": [0.4, 0.4],
         "net_debt_override": {"value": 1000.0, "currency": "KRW", "as_of": "2026-09-30"},
         "divisions": [{"name": "A", "basis": "market_stake", "listed": "000001.KS", "stake_pct": 0.30,
                        "shares_held": 100.0},
                       {"name": "B", "basis": "market_stake", "listed": "000002.KS", "stake_pct": 0.20,
                        "shares_held": 50.0}]}
    t.update(kw)
    return t


# ── the overlay store ──────────────────────────────────────────────────────

def test_overlay_versions_accept_supersede_and_rollback(temp_db, monkeypatch):
    monkeypatch.setenv("HOLDCO_TEMPLATE_OVERLAY", "on")
    from src.agents.analysis import holdco_sotp as hs
    base = hs.template_for("028260.KS")
    assert base and "_overlay_version" not in base
    v1 = store.propose("028260.KS", {**base, "holdco_discount": [0.5, 0.5]}, source="test")
    assert hs.template_for("028260.KS")["holdco_discount"] == base["holdco_discount"]     # proposed is not live
    assert store.accept("028260.KS", v1, "owner:1")
    live = hs.template_for("028260.KS")
    assert live["holdco_discount"] == [0.5, 0.5] and live["_overlay_version"] == v1
    v2 = store.propose("028260.KS", {**base, "holdco_discount": [0.6, 0.6]}, source="test")
    v3 = store.propose("028260.KS", {**base, "holdco_discount": [0.7, 0.7]}, source="test")
    assert store.get_version("028260.KS", v2)["status"] == "superseded"                    # replaced before a decision
    assert store.accept("028260.KS", v3, "owner:1")
    assert store.get_version("028260.KS", v1)["status"] == "superseded"
    assert hs.template_for("028260.KS")["holdco_discount"] == [0.7, 0.7]
    assert store.accept("028260.KS", v1, "owner:1", "rollback")                           # rollback = re-accept v1
    assert hs.template_for("028260.KS")["holdco_discount"] == [0.5, 0.5]
    assert store.revert_to_baseline("028260.KS", "owner:1") == 1
    assert hs.template_for("028260.KS")["holdco_discount"] == base["holdco_discount"]
    v4 = store.propose("028260.KS", base, source="test")
    assert store.reject("028260.KS", v4, "owner:1") and not store.accept("028260.KS", v4, "owner:1")


def test_overlay_off_reads_the_file_only(temp_db, monkeypatch):
    monkeypatch.setenv("HOLDCO_TEMPLATE_OVERLAY", "on")
    from src.agents.analysis import holdco_sotp as hs
    v = store.propose("003550.KS", {**hs.template_for("003550.KS"), "holdco_discount": [0.1, 0.1]}, source="t")
    store.accept("003550.KS", v, "owner")
    assert hs.template_for("003550.KS")["holdco_discount"] == [0.1, 0.1]
    monkeypatch.setenv("HOLDCO_TEMPLATE_OVERLAY", "off")
    store.invalidate()
    assert hs.template_for("003550.KS")["holdco_discount"] != [0.1, 0.1]


def test_overlay_unreadable_database_falls_back_to_the_file(monkeypatch):
    monkeypatch.setenv("HOLDCO_TEMPLATE_OVERLAY", "on")
    store.invalidate()
    monkeypatch.setattr(db, "query", lambda *a, **k: (_ for _ in ()).throw(RuntimeError("no table")))
    assert store.accepted_overlays() == {}


def test_golden_replay_pins_the_overlay_off():
    from src.memory.golden_capture import PINNED_ENV
    assert PINNED_ENV.get("HOLDCO_TEMPLATE_OVERLAY") == "off"


def test_every_repo_template_is_dated():
    from src.agents.analysis import holdco_sotp as hs
    for t, tpl in (hs._load().get("templates") or {}).items():
        assert hr.built_as_of(tpl), t
        if t[-3:] != ".KS":
            assert "inferred" in tpl.get("built_as_of_inferred", ""), t


# ── 1. review due ──────────────────────────────────────────────────────────

@pytest.mark.parametrize("source,form,title,ok", [
    ("SEC", "10-K", "Annual report", True), ("SEC", "20-F", "", True), ("SEC", "8-K", "Results", False),
    ("SEC", "6-K", "Third Quarter 2026 Results", True), ("SEC", "6-K", "Notice of AGM", False),
    ("DART", "", "반기보고서 (2026.06)", True), ("DART", "", "분기보고서 (2026.09)", True),
    ("DART", "", "임원ㆍ주요주주특정증권등소유상황보고서", False),
    ("HKEX", "", "INTERIM RESULTS ANNOUNCEMENT FOR THE SIX MONTHS", True), ("HKEX", "", "Monthly Return", False),
    ("TDNET", "", "2027年3月期 第2四半期決算短信〔IFRS〕(連結)", True), ("CNINFO", "", "2026年半年度报告", True),
])
def test_is_periodic(source, form, title, ok):
    assert hr.is_periodic(source, form, title) is ok


def test_review_findings_age_and_filings():
    tpls = {"OLD.HK": {"built_as_of": "2026-05-01"}, "NEW.HK": {"built_as_of": "2026-11-01"},
            "FILED.KS": {"built_as_of": "2026-11-01"}, "UNDATED.SI": {}}
    filed = {"FILED.KS": [{"source": "DART", "title": "분기보고서 (2026.09)", "filed_at": "2026-11-16T00:00:00"}]}
    fs = {f["ticker"]: f for f in hr.review_findings(tpls, TODAY, lambda t, s: filed.get(t, []))}
    assert set(fs) == {"OLD.HK", "FILED.KS", "UNDATED.SI"}
    assert fs["OLD.HK"]["severity"] == sw.SEV_INFO and "215 days" in fs["OLD.HK"]["title"]
    assert fs["FILED.KS"]["severity"] == sw.SEV_WARN and "분기보고서" in fs["FILED.KS"]["title"]
    assert fs["FILED.KS"]["kind"] == hr.KIND_REVIEW


# ── 2. discount re-measurement ─────────────────────────────────────────────

def _lt(gross_by_part, debt, stake_disc=None):
    stake_disc = stake_disc or {}

    def lt(ticker, end, ebitda_by_division=None, net_debt=None, discount=None, template=None, **k):
        parts = [{"division": n, "gross_value": g, "value": g * (1 - stake_disc.get(n, 0.0))} for n, g in gross_by_part.items()]
        val = sum(p["value"] for p in parts)
        d = (template or {}).get("holdco_discount") or [0, 0]
        disc = discount if discount is not None else (d[0] + d[1]) / 2
        return {"parts": parts, "complete": True, "parent_net_debt": net_debt or 0.0,
                "net_asset_value": (val - (net_debt or 0.0)) * (1 - disc)}
    return lt


def test_measure_single_value_band_and_drift(monkeypatch):
    from src.agents.analysis import holdco_sotp as hs
    monkeypatch.setattr(hs, "_fx", lambda a, b: 1.0)
    tpl = _kr()
    inputs = {"currency": "KRW", "market_cap": 5000.0}
    m = hr.measure("X.KS", tpl, "2026-12-01", inputs=inputs, lt_fn=_lt({"A": 8000.0, "B": 3000.0}, 1000.0))
    assert m["status"] == "ok" and m["nav_gross"] == 10000.0 and m["measured"] == pytest.approx(0.5)
    assert m["template_effective"] == pytest.approx(0.4) and m["band"] == pytest.approx([0.3, 0.5])
    assert not hr.drifted(m)
    m2 = hr.measure("X.KS", tpl, "2026-12-01", inputs={**inputs, "market_cap": 3000.0},
                    lt_fn=_lt({"A": 8000.0, "B": 3000.0}, 1000.0))
    assert hr.drifted(m2) and m2["measured"] == pytest.approx(0.7)
    assert hr.group_discount_for(m2, 0.7) == pytest.approx(0.7)


def test_stake_level_discounts_compare_like_for_like(monkeypatch):
    """Anta-style: group discount 0, 15% on the stake. The template's effective discount includes the stake discount."""
    from src.agents.analysis import holdco_sotp as hs
    monkeypatch.setattr(hs, "_fx", lambda a, b: 1.0)
    tpl = {"currency": "HKD", "holdco_discount": [0.0, 0.0],
           "divisions": [{"name": "Amer", "basis": "market_stake", "listed": "AS", "stake_pct": 0.4},
                         {"name": "Core", "basis": "ev_ebitda_range"}]}
    monkeypatch.setattr(hs, "parent_net_debt", lambda *a, **k: 0.0)
    m = hr.measure("02020.HK", tpl, "2026-12-01", inputs={"currency": "HKD", "market_cap": 900.0},
                   lt_fn=_lt({"Amer": 400.0, "Core": 600.0}, 0.0, {"Amer": 0.15}))
    assert m["template_effective"] == pytest.approx(0.06)          # 15% of a 40% part
    g = hr.group_discount_for(m, 0.10)
    assert (1 - g) * 940.0 == pytest.approx(900.0, rel=1e-3)        # reproduces a 10% total discount


def test_an_implausible_measurement_is_reported_not_proposed(temp_db, monkeypatch):
    from src.agents.analysis import holdco_sotp as hs
    monkeypatch.setattr(hs, "_fx", lambda a, b: 1.0)
    out = hr.run(today=TODAY, templates={"00941.HK": _kr()}, filings_fn=lambda t, s: [],
                 inputs_fn=lambda t, tpl, end: {"currency": "KRW", "market_cap": 120000.0},
                 lt_fn=_lt({"A": 8000.0, "B": 3000.0}, 1000.0))
    assert out["measurements"]["00941.HK"]["status"] == "implausible" and not out["proposals"]
    assert out["findings"][0]["severity"] == sw.SEV_INFO and "implausible" in out["findings"][0]["title"]


def test_unmeasurable_when_parent_debt_cannot_be_verified(monkeypatch):
    from src.agents.analysis import holdco_sotp as hs
    monkeypatch.setattr(hs, "parent_net_debt", lambda *a, **k: None)
    tpl = {"currency": "HKD", "holdco_discount": [0.2, 0.3], "divisions": [{"name": "Ops", "basis": "ev_ebitda_range"}]}
    m = hr.measure("00001.HK", tpl, "2026-12-01", inputs={"currency": "HKD", "market_cap": 1.0}, lt_fn=_lt({}, 0))
    assert m["status"] == "unmeasurable" and "parent net debt" in m["why"]


# ── 3. diffs and Korean rebuilds ───────────────────────────────────────────

def test_template_diff_flags_material_changes_only():
    old = _kr()
    same = _kr(holdco_discount=[0.41, 0.41])
    d0 = hr.template_diff(old, same)
    assert not d0["material"] and not d0["stakes_changed"]
    new = _kr(holdco_discount=[0.45, 0.45], net_debt_override={"value": 1200.0, "currency": "KRW", "as_of": "2026-12-31"})
    new["divisions"] = [{**old["divisions"][0], "shares_held": 120.0, "stake_pct": 0.33},
                        {"name": "C", "basis": "market_stake", "listed": "000003.KS", "stake_pct": 0.1, "shares_held": 5.0}]
    d = hr.template_diff(old, new, value_before=100.0, value_after=110.0, currency="KRW")
    assert d["material"] and [s["listed"] for s in d["stakes_changed"]] == ["000001.KS"]
    assert [a["listed"] for a in d["added"]] == ["000003.KS"] and [r["listed"] for r in d["removed"]] == ["000002.KS"]
    assert d["net_debt"]["material"] and d["net_debt"]["change_pct"] == pytest.approx(0.2)
    assert d["discount"]["material"] and d["value"]["change_pct"] == pytest.approx(0.1)


def test_kr_rebuild_reason():
    tpl = _kr(built_as_of="2026-11-20")
    dart = [{"source": "DART", "title": "분기보고서 (2026.09)", "filed_at": "2026-11-25T00:00:00"}]
    assert "DART" in hr.kr_rebuild_reason("028260.KS", tpl, TODAY, lambda t, s: dart)
    assert hr.kr_rebuild_reason("028260.KS", tpl, TODAY, lambda t, s: []) is None
    assert "quarterly" in hr.kr_rebuild_reason("028260.KS", _kr(built_as_of="2026-08-01"), TODAY, lambda t, s: [])
    assert hr.kr_rebuild_reason("00001.HK", tpl, TODAY, lambda t, s: dart) is None     # HK: no structured stakes


def test_rebuild_keeps_the_owners_staging_and_window():
    cur = _kr(stage="staging", discount_measurement={"owner_window": {"window_months": 24, "median": 0.49}})
    out = hr.carry_owner_fields(cur, _kr(discount_measurement={"median": 0.5}), TODAY, "quarterly clock")
    assert out["stage"] == "staging" and out["discount_measurement"]["owner_window"]["window_months"] == 24
    assert out["status"].startswith("PROPOSED (steward rebuild 2026-12-02")


# ── the pass ───────────────────────────────────────────────────────────────

def _stubs(monkeypatch, rebuilt=None, mcap=5000.0):
    from src.agents.analysis import holdco_sotp as hs
    monkeypatch.setattr(hs, "_fx", lambda a, b: 1.0)
    inputs = lambda t, tpl, end: {"currency": "KRW", "market_cap": mcap, "shares": 10.0}   # noqa: E731
    lt = _lt({"A": 8000.0, "B": 3000.0}, 1000.0)
    rebuild = lambda t, today, cur: {"template": rebuilt, "price": 400.0} if rebuilt else {"error": "x"}  # noqa: E731
    return dict(inputs_fn=inputs, lt_fn=lt, rebuild_fn=rebuild)


def test_pass_rebuild_change_becomes_a_template_proposal(temp_db, monkeypatch):
    new = _kr(built_as_of="2026-12-02", holdco_discount=[0.45, 0.45])
    new["divisions"] = [{**_kr()["divisions"][0], "shares_held": 130.0, "stake_pct": 0.35}, _kr()["divisions"][1]]
    dart = [{"source": "DART", "title": "분기보고서 (2026.09)", "filed_at": "2026-11-16T00:00:00"}]
    out = hr.run(today=TODAY, templates={"028260.KS": _kr(built_as_of="2026-11-01")},
                 filings_fn=lambda t, s: dart, **_stubs(monkeypatch, rebuilt=new))
    assert out["rebuilds"]["028260.KS"]["status"] == "changed" and not out["errors"]
    pid = out["proposals"][0]["id"]
    p = sw.get_proposal(pid)
    assert p["kind"] == "template_update" and p["status"] == "pending"
    diff = p["causes"][0]["diff"]
    assert diff["stakes_changed"][0]["shares_after"] == 130.0 and p["causes"][0]["template_version"] == 1
    v = store.version_for_proposal(pid)
    assert v["status"] == "proposed" and v["template"]["holdco_discount"] == [0.45, 0.45]
    # A second pass refreshes the same proposal (the older version is superseded), never queues a second one.
    out2 = hr.run(today=TODAY, templates={"028260.KS": _kr(built_as_of="2026-11-01")},
                  filings_fn=lambda t, s: dart, **_stubs(monkeypatch, rebuilt=new))
    assert out2["proposals"][0]["id"] == pid and out2["proposals"][0]["refreshed"]
    assert store.get_version("028260.KS", 1)["status"] == "superseded"
    assert len([x for x in sw.list_proposals("pending") if x["kind"] == "template_update"]) == 1


def test_pass_unchanged_rebuild_is_only_hygiene(temp_db, monkeypatch):
    out = hr.run(today=TODAY, templates={"028260.KS": _kr(built_as_of="2026-08-01")}, filings_fn=lambda t, s: [],
                 **_stubs(monkeypatch, rebuilt=_kr()))
    assert out["rebuilds"]["028260.KS"]["status"] == "unchanged" and not out["proposals"]
    assert any("unchanged" in h for h in out["hygiene"])


def test_pass_discount_drift_proposes_the_median_and_records_the_check(temp_db, monkeypatch):
    out = hr.run(today=TODAY, templates={"00019.HK": _kr(currency="KRW")}, filings_fn=lambda t, s: [],
                 **_stubs(monkeypatch, mcap=3000.0))
    assert out["checked"] == ["00019.HK"] and hr.drifted(out["measurements"]["00019.HK"])
    p = sw.get_proposal(out["proposals"][0]["id"])
    assert p["causes"][0]["code"] == "discount_drift" and "ONE observation" in p["causes"][0]["why"]
    assert store.version_for_proposal(p["id"])["template"]["holdco_discount"] == [0.7, 0.7]
    assert [f["kind"] for f in out["findings"]] == [hr.KIND_DRIFT]
    # monthly: the next pass the same day does not re-measure
    out2 = hr.run(today=TODAY, templates={"00019.HK": _kr()}, filings_fn=lambda t, s: [],
                  **_stubs(monkeypatch, mcap=3000.0))
    assert out2["checked"] == []


def test_dry_run_writes_nothing(temp_db, monkeypatch):
    out = hr.run(today=TODAY, write=False, templates={"00019.HK": _kr()}, filings_fn=lambda t, s: [],
                 **_stubs(monkeypatch, mcap=3000.0))
    assert out["proposals"] and out["proposals"][0]["dry_run"]
    assert sw.list_proposals() == [] and hr.recorded_measurements("00019.HK") == []


def test_kill_switch(monkeypatch):
    monkeypatch.setenv("STEWARD_HOLDCO_REFRESH", "off")
    assert hr.run(today=TODAY, templates={"X": _kr()})["disabled"] is True


def test_rebuild_cap(temp_db, monkeypatch):
    monkeypatch.setenv("STEWARD_HOLDCO_MAX_REBUILDS", "0")
    out = hr.run(today=TODAY, templates={"028260.KS": _kr(built_as_of="2026-08-01")}, filings_fn=lambda t, s: [],
                 **_stubs(monkeypatch, rebuilt=_kr()))
    assert out["rebuilds"]["028260.KS"]["status"] == "deferred"


# ── steward integration and approval ───────────────────────────────────────

def test_steward_pass_records_holdco_findings_and_keeps_unchecked_drift_open(temp_db):
    f = sw.finding(hr.KIND_DRIFT, "X.HK drift", ticker="X.HK", key="drift")
    d = sw.run_steward(hygiene=False, holdco=True, health={}, runs=[],
                       holdco_fn=lambda **k: {"findings": [f], "checked": ["X.HK"], "proposals": [], "rebuilds": {}})
    assert d["holdco"]["checked"] == ["X.HK"] and any(i["kind"] == hr.KIND_DRIFT for i in sw.open_issues())
    # next night: not re-measured (monthly), so the open drift issue is NOT resolved
    sw.run_steward(hygiene=False, holdco=True, health={}, runs=[],
                   holdco_fn=lambda **k: {"findings": [], "checked": [], "proposals": [], "rebuilds": {}})
    assert any(i["kind"] == hr.KIND_DRIFT for i in sw.open_issues())
    # re-measured and back inside the band: resolved
    sw.run_steward(hygiene=False, holdco=True, health={}, runs=[],
                   holdco_fn=lambda **k: {"findings": [], "checked": ["X.HK"], "proposals": [], "rebuilds": {}})
    assert not any(i["kind"] == hr.KIND_DRIFT for i in sw.open_issues())


def test_a_template_proposal_does_not_absorb_a_revalue_proposal(temp_db):
    pid_t = hr.upsert_template_proposal("AAA", _kr(), diff={}, causes=[{"code": "discount_drift", "why": "x"}],
                                        before={}, source="t")["id"]
    v = sw.run_view("r1", "AAA", "2026-11-20T00:00:00", {"data": {"dcf_range": {"AAA": {
        "base": {"intrinsic_value": 10.0}, "pt_bridge": {"spot": 9.0}, "12m_targets": {"base": 11.0}}}}})
    created = sw.upsert_proposals([v], {"AAA": [{"code": "macro_fallback", "why": "fallback"}]})
    assert created and created[0]["id"] != pid_t
    assert sw.get_proposal(pid_t)["causes"][0]["code"] == "discount_drift"


def _template_pending():
    return hr.upsert_template_proposal("028260.KS", {**_kr(), "holdco_discount": [0.5, 0.5]}, diff={"material": True},
                                       causes=[{"code": "kr_rebuild", "why": "rebuilt"}], before={}, source="t")


def test_approve_dispatches_on_kind_and_accepts_the_version(temp_db, monkeypatch):
    from app.backend.services import steward_actions as sa
    monkeypatch.setenv("HOLDCO_TEMPLATE_OVERLAY", "on")
    pid = _template_pending()["id"]

    async def never(**kw):
        raise AssertionError("no re-run without revalue=True")

    res = asyncio.run(sa.approve(pid, by="owner:1", enqueue=never, claim=None, release=None))
    assert res["status"] == "done" and res["accepted_version"] == 1
    assert sw.get_proposal(pid)["status"] == "done" and sw.get_proposal(pid)["after"]["accepted_version"] == 1
    from src.agents.analysis import holdco_sotp as hs
    assert hs.template_for("028260.KS")["holdco_discount"] == [0.5, 0.5]
    with pytest.raises(sa.StewardActionError):
        asyncio.run(sa.approve(pid))


def test_approve_template_with_revalue_queues_a_run(temp_db):
    from app.backend.services import steward_actions as sa
    pid = _template_pending()["id"]
    seen = {}

    async def enqueue(**kw):
        seen.update(kw)

    async def claim(key, run_id):
        return True

    res = asyncio.run(sa.approve(pid, by="owner:1", revalue=True, enqueue=enqueue, claim=claim, release=lambda k: None))
    assert res["status"] == "running" and seen["ticker"] == "028260.KS" and res["run_id"] == seen["run_id"]
    assert store.get_version("028260.KS", 1)["status"] == "accepted"


def test_reject_template_proposal_rejects_the_version(temp_db):
    pid = _template_pending()["id"]
    assert sw.reject(pid, "not now")
    assert store.get_version("028260.KS", 1)["status"] == "rejected"


def test_owner_routes_accept_and_rollback(temp_db, monkeypatch):
    from fastapi import FastAPI
    from fastapi.testclient import TestClient
    from app.backend.routes import deps
    from app.backend.routes.owner import router

    class _Admin:
        id = 7
        role = "admin"

    app = FastAPI()
    app.include_router(router, prefix="/owner")
    app.dependency_overrides[deps.require_admin] = lambda: _Admin()
    c = TestClient(app)
    pid = _template_pending()["id"]
    r = c.post(f"/owner/steward/proposals/{pid}/approve", json={"note": "ok", "revalue": False})
    assert r.status_code == 200 and r.json()["accepted_version"] == 1
    assert c.get("/owner/holdco/028260.KS/versions").json()["versions"][0]["decided_by"] == "owner:7"
    assert c.post("/owner/holdco/028260.KS/rollback", json={"note": ""}).status_code == 400
    r2 = c.post("/owner/holdco/028260.KS/rollback", json={"note": "back to the file"})
    assert r2.json()["live"] == "repo" and store.get_version("028260.KS", 1)["status"] == "superseded"
    assert c.post("/owner/holdco/028260.KS/rollback", json={"note": "v1 again", "version": 1}).json()["live"] == 1
