"""Covered universe (owner, 2026-12-03, P0-1): a fixed list of names the system keeps a finished report on, built by
system runs (no user, no credit, batch priority), looked up without loading payloads, and readable before sign-in."""
from __future__ import annotations

import asyncio
import json
from datetime import datetime, timedelta

import pytest
from fastapi import FastAPI, HTTPException
from fastapi.testclient import TestClient

from src.data import db

NOW = datetime(2026, 12, 3, 20, 0, 0)


@pytest.fixture(autouse=True)
def _before_a_share_batches(monkeypatch):
    """The counts below are the 44 names live before the A-share batches (active_from 2026-12-10..15) join."""
    from datetime import date
    from src.data import covered_universe as cu_file
    monkeypatch.setattr(cu_file, "_today", lambda: date(2026, 12, 9))


@pytest.fixture()
def temp_db(monkeypatch, tmp_path):
    from app.backend.services import covered_universe as cu
    monkeypatch.delenv("DATABASE_URL", raising=False)
    for k in ("COVERED_UNIVERSE", "COVERED_REFRESH_DAYS", "COVERED_MAX_RUNS_PER_PASS", "COVERED_STAGGER_S", "FILING_WATCH"):
        monkeypatch.delenv(k, raising=False)
    monkeypatch.setenv("RUN_ARCHIVE_PATH", str(tmp_path / "run_archive.db"))
    db.close_all_connections()
    cu._READY["key"] = None
    cu._LIST_CACHE.update({"at": 0.0, "v": None})
    cu.ensure_tables()
    yield cu
    cu._LIST_CACHE.update({"at": 0.0, "v": None})
    db.close_all_connections()


def _ts(dt: datetime) -> str:
    return dt.strftime("%Y-%m-%dT%H:%M:%S.%f")


def _payload(ticker, *, rating="Overweight", code="OVERWEIGHT", target=120.0, price=100.0):
    return {"ticker": ticker, "decisions": {ticker: {"action": "BUY", "price_target": target - 1,
                                                     "research_view": {"rating_label": rating, "research_rating": code,
                                                                       "target_12m": target, "price": price}}},
            "data": {"sector": "Technology", "scenario_analysis": {ticker: {"current_price": price - 1}}}}


def _web_run(run_id, ticker, run_at, *, user_id=None, checkpoint=0, payload=None, model="qwen3.8-flash"):
    db.execute("INSERT INTO web_runs (run_id, run_at, ticker, model_name, full_result_json, is_checkpoint, user_id) "
               "VALUES (?, ?, ?, ?, ?, ?, ?)",
               [run_id, run_at, ticker, model, json.dumps(payload or _payload(ticker)), checkpoint, user_id])


# ── the universe file ──────────────────────────────────────────────────────

def test_universe_has_the_44_owner_names_in_canonical_form():
    from src.data.covered_universe import load
    from src.tools.ticker_canonical import canonical_ticker
    uni = load()
    assert len(uni) == 44                                   # 35 + 6 + 3 for ETF look-through (owner 2026-12-09)
    by_market = {}
    for e in uni:
        assert canonical_ticker(e["ticker"]) == e["ticker"], e
        assert e["name"] and e["currency"] in ("USD", "HKD")
        by_market.setdefault(e["market"], []).append(e["ticker"])
    assert len(by_market["US"]) == 21 and len(by_market["HK"]) == 19 and len(by_market["US-China"]) == 4
    assert {"09988.HK", "00700.HK", "02026.HK", "ANT", "SPCX", "LKNCY"} <= {e["ticker"] for e in uni}
    assert all(e["currency"] == ("HKD" if e["market"] == "HK" else "USD") for e in uni)


def test_entry_accepts_any_spelling():
    from src.data.covered_universe import entry, is_covered
    assert entry("9988")["ticker"] == "09988.HK"
    assert entry("700.hk")["ticker"] == "00700.HK"
    assert entry("nvda")["name"] == "NVIDIA"
    assert not is_covered("ZTS") and not is_covered("")


def test_covered_names_are_watched_by_the_filing_watcher(monkeypatch):
    from app.backend.services import filing_watcher as fw, news_ingest
    monkeypatch.setattr(news_ingest, "watched_tickers", lambda recent_days, limit: ["9988.HK", "ZTS"])
    monkeypatch.setattr(fw, "holdco_template_tickers", lambda: [])
    cov = fw.covered_tickers()
    assert cov[:2] == ["09988.HK", "ZTS"] and len(cov) == len(set(cov)) == 45
    assert {"NVDA", "02026.HK", "LKNCY"} <= set(cov)


# ── selection ──────────────────────────────────────────────────────────────

def _select(names, latest, pending=None, *, filings=None, days=None, cap=12, force=None):
    from app.backend.services.covered_universe import select_builds
    filings = filings or {}
    return select_builds(names, latest, pending or {}, filing_fn=lambda t, at: filings.get(t), refresh_after_days=days,
                         now=NOW, cap=cap, force=force)


def test_missing_reports_are_built_and_current_ones_are_not():
    picks, skipped = _select(["AAA", "BBB"], {"BBB": {"run_id": "r", "run_at": _ts(NOW - timedelta(days=40))}})
    assert [(p["ticker"], p["reason"]) for p in picks] == [("AAA", "missing")]
    assert skipped == [{"ticker": "BBB", "why": "report current"}]   # no COVERED_REFRESH_DAYS: never by age


def test_a_material_filing_since_the_report_rebuilds_it():
    latest = {"AAA": {"run_id": "r", "run_at": _ts(NOW - timedelta(days=2))}}
    ev = {"source": "SEC EDGAR", "filed_at": "2026-12-02T13:00:00", "title": "8-K Results"}
    picks, _ = _select(["AAA"], latest, filings={"AAA": ev})
    assert picks[0]["reason"] == "filing" and "8-K Results" in picks[0]["detail"]


def test_age_refresh_only_when_the_owner_sets_it():
    latest = {"OLD": {"run_id": "a", "run_at": _ts(NOW - timedelta(days=10))},
              "OLDER": {"run_id": "b", "run_at": _ts(NOW - timedelta(days=20))},
              "NEW": {"run_id": "c", "run_at": _ts(NOW - timedelta(days=1))}}
    assert _select(["OLD", "OLDER", "NEW"], latest)[0] == []
    picks, skipped = _select(["OLD", "OLDER", "NEW"], latest, days=7)
    assert [(p["ticker"], p["reason"]) for p in picks] == [("OLDER", "age"), ("OLD", "age")]   # oldest first
    assert skipped == [{"ticker": "NEW", "why": "report current"}]


def test_cap_keeps_missing_then_filings_then_age():
    latest = {"F": {"run_id": "f", "run_at": _ts(NOW - timedelta(days=1))},
              "A": {"run_id": "a", "run_at": _ts(NOW - timedelta(days=30))}}
    picks, skipped = _select(["A", "F", "M1", "M2"], latest, filings={"F": {"title": "x"}}, days=7, cap=3)
    assert [(p["ticker"], p["reason"]) for p in picks] == [("M1", "missing"), ("M2", "missing"), ("F", "filing")]
    assert skipped == [{"ticker": "A", "why": "over the per-pass cap (3)", "reason": "age"}]


def test_a_build_in_flight_is_never_doubled():
    picks, skipped = _select(["AAA"], {}, pending={"AAA": {"run_id": "q1"}})
    assert picks == [] and skipped == [{"ticker": "AAA", "why": "build in flight", "run_id": "q1"}]


def test_owner_force_rebuilds_a_current_report():
    latest = {"AAA": {"run_id": "r", "run_at": _ts(NOW - timedelta(days=1))}}
    assert [p["reason"] for p in _select(["AAA"], latest, force=["AAA"])[0]] == ["owner"]


def test_knobs(monkeypatch):
    from app.backend.services import covered_universe as cu
    assert cu.enabled() and cu.refresh_days() is None and cu.max_per_pass() == 12
    for v in ("", "abc", "0", "-3"):
        monkeypatch.setenv("COVERED_REFRESH_DAYS", v)
        assert cu.refresh_days() is None
    monkeypatch.setenv("COVERED_REFRESH_DAYS", "14")
    assert cu.refresh_days() == 14.0
    monkeypatch.setenv("COVERED_MAX_RUNS_PER_PASS", "5")
    assert cu.max_per_pass() == 5
    monkeypatch.setenv("COVERED_UNIVERSE", "off")
    assert not cu.enabled()


# ── a pass ─────────────────────────────────────────────────────────────────

class _Queue:
    def __init__(self, busy=(), fail=()):
        self.busy, self.fail = set(busy), set(fail)
        self.claimed, self.released, self.jobs = {}, [], []

    async def ready(self):
        return True

    async def claim(self, key, run_id):
        if key in self.busy or key in self.claimed:
            return False
        self.claimed[key] = run_id
        return True

    async def release(self, key):
        self.released.append(key)
        self.claimed.pop(key, None)

    async def enqueue(self, **kw):
        if kw["ticker"] in self.fail:
            raise RuntimeError("redis down")
        self.jobs.append(kw)


def _pass(cu, q, **kw):
    kw.setdefault("filing_fn", lambda t, at: None)
    kw.setdefault("stagger", 60)
    return asyncio.run(cu.build_pass(enqueue=q.enqueue, claim=q.claim, release=q.release, queue_ready=q.ready, **kw))


def test_a_pass_enqueues_system_runs_at_batch_priority_and_records_them(temp_db, monkeypatch):
    cu = temp_db
    monkeypatch.setattr(cu, "universe", lambda: [{"ticker": t, "name": t, "market": "US", "currency": "USD"}
                                                 for t in ("AAA", "BBB", "CCC")])
    _web_run("old-b", "BBB", _ts(datetime.now() - timedelta(days=1)))
    q = _Queue(busy={"CCC"})                                # a customer's run of CCC holds its dedup slot
    res = _pass(cu, q)
    assert [e["ticker"] for e in res["enqueued"]] == ["AAA"]
    job = q.jobs[0]
    assert job["user_id"] is None and job["api_keys"] == {} and job["job_prefix"].startswith("batch:")
    assert job["model_name"] == "qwen3.8-flash" and job["defer_s"] == 0
    assert {"ticker": "CCC", "why": "an analysis of it is running now", "reason": "missing"} in res["skipped"]
    assert {"ticker": "BBB", "why": "report current"} in res["skipped"]
    b = cu.recent_builds()
    assert [(x["ticker"], x["reason"], x["status"], x["trigger"]) for x in b] == [("AAA", "missing", "queued", "nightly")]
    assert cu.last_pass()["enqueued"][0]["run_id"] == job["run_id"]
    # the next pass does not double it while it is in flight
    res2 = _pass(cu, _Queue())
    assert res2["enqueued"] == [] or all(e["ticker"] != "AAA" for e in res2["enqueued"])
    assert {"ticker": "AAA", "why": "build in flight", "run_id": job["run_id"]} in res2["skipped"]


def test_builds_settle_done_or_expired(temp_db):
    cu = temp_db
    cu._record_build("q-done", "AAA", "missing", None, "nightly")
    cu._record_build("q-lost", "BBB", "missing", None, "nightly")
    _web_run("q-done", "AAA", _ts(datetime.now()))
    res = cu.reconcile_builds(now=datetime.now() + timedelta(hours=3))
    assert res == {"done": 1, "expired": 1}
    st = {b["run_id"]: b["status"] for b in cu.recent_builds()}
    assert st == {"q-done": "done", "q-lost": "expired"}


def test_stagger_cap_and_enqueue_failure_release_the_slot(temp_db, monkeypatch):
    cu = temp_db
    monkeypatch.setattr(cu, "universe", lambda: [{"ticker": t, "name": t, "market": "US", "currency": "USD"}
                                                 for t in ("AAA", "BBB", "CCC", "DDD")])
    q = _Queue(fail={"BBB"})
    res = _pass(cu, q, max_runs=3)
    assert [e["ticker"] for e in res["enqueued"]] == ["AAA", "CCC"]
    assert [j["defer_s"] for j in q.jobs] == [0, 60]
    assert q.released == ["BBB"] and res["errors"][0].startswith("BBB: enqueue failed")
    assert {"ticker": "DDD", "why": "over the per-pass cap (3)", "reason": "missing"} in res["skipped"]


def test_kill_switch_and_owner_ticker_list(temp_db, monkeypatch):
    cu = temp_db
    monkeypatch.setenv("COVERED_UNIVERSE", "off")
    q = _Queue()
    res = _pass(cu, q)
    assert res["enabled"] is False and q.jobs == []
    monkeypatch.delenv("COVERED_UNIVERSE")
    _web_run("cur", "09988.HK", _ts(datetime.now()))
    res = _pass(cu, q, tickers=["9988", "ZZZZ"], trigger="admin")
    assert [(e["ticker"], e["reason"]) for e in res["enqueued"]] == [("09988.HK", "owner")]
    assert {"ticker": "ZZZZ", "why": "not in the covered universe"} in res["skipped"]


def test_no_queue_no_builds(temp_db):
    cu = temp_db

    async def down():
        return False
    q = _Queue()
    res = asyncio.run(cu.build_pass(enqueue=q.enqueue, claim=q.claim, release=q.release, queue_ready=down))
    assert "unavailable" in res["error"] and q.jobs == []


# ── lookups ────────────────────────────────────────────────────────────────

def test_summary_reads_the_published_view_with_report_fallbacks():
    from app.backend.services.covered_universe import summarise
    s = summarise("AAA", _payload("AAA"))
    assert (s["rating"], s["rating_code"], s["target"], s["spot"]) == ("Overweight", "OVERWEIGHT", 120.0, 100.0)
    bare = {"decisions": {"AAA": {"action": "HOLD", "price_target": 50.0}},
            "data": {"scenario_analysis": {"AAA": {"current_price": 40.0, "12m_price_target": 55.0}}}}
    s = summarise("AAA", bare)
    assert (s["rating"], s["target"], s["spot"]) == ("Hold", 55.0, 40.0)
    assert summarise("AAA", {})["target"] is None


def test_list_takes_the_newest_system_run_only(temp_db):
    cu = temp_db
    t0 = datetime.now() - timedelta(days=3)
    _web_run("sys-old", "NVDA", _ts(t0), payload=_payload("NVDA", target=90.0))
    _web_run("sys-new", "NVDA", _ts(t0 + timedelta(days=1)), payload=_payload("NVDA", target=130.0, price=100.0))
    _web_run("user-newer", "NVDA", _ts(t0 + timedelta(days=2)), user_id=7)          # a customer's run: not covered
    _web_run("ckpt", "NVDA", _ts(t0 + timedelta(days=2)), checkpoint=1)             # unfinished: not a report
    _web_run("hk-raw", "9988.HK", _ts(t0), payload=_payload("9988.HK"))              # pre-canonical spelling
    cu._record_build("q1", "AMD", "missing", None, "nightly")
    rows = {r["ticker"]: r for r in cu.coverage_list(use_cache=False)}
    assert len(rows) == 44
    n = rows["NVDA"]
    assert (n["status"], n["run_id"], n["target"], n["spot"], n["upside_pct"]) == ("ready", "sys-new", 130.0, 100.0, 30.0)
    assert n["name"] == "NVIDIA" and n["currency"] == "USD" and n["rating"] == "Overweight"
    assert rows["09988.HK"]["run_id"] == "hk-raw" and rows["09988.HK"]["currency"] == "HKD"
    assert rows["AMD"]["status"] == "queued" and rows["MU"]["status"] == "missing"
    # the summary is cached, so the list never re-reads the payload
    assert db.query_one("SELECT COUNT(*) AS n FROM covered_summaries")["n"] == 2
    assert cu.covered_report("nvda")["run_id"] == "sys-new"
    assert cu.covered_report("MU") is None and cu.covered_report("ZTS") is None


def test_review_hold_withdraws_rating_and_target(temp_db):
    cu = temp_db
    from app.backend.services import review_holds
    _web_run("sys", "TSLA", _ts(datetime.now()))
    review_holds.place("TSLA", "a valuation input is being corrected now")
    r = cu.covered_report("TSLA")
    assert r["under_review"] and r["target"] is None and r["upside_pct"] is None and r["rating"] == "Under review"


def test_status_counts_and_digest_line(temp_db):
    cu = temp_db
    _web_run("sys", "TSLA", _ts(datetime.now()))
    cu._record_build("q1", "AMD", "missing", None, "nightly")
    c = cu.status_counts()
    assert (c["names"], c["ready"], c["queued"], c["missing"], c["queued_24h"]) == (44, 1, 1, 42, 1)
    assert cu.format_line(c) == "Coverage: 44 names, 1 ready, 1 queued tonight (42 missing)"
    from src.monitoring import steward as sw
    assert "Coverage: 44 names, 1 ready, 1 queued tonight" in sw.format_text(
        {"status": "ok", "generated_at": "x", "coverage": c})


# ── routes ─────────────────────────────────────────────────────────────────

def _analysis_client():
    from app.backend.routes.analysis import router
    app = FastAPI()
    app.include_router(router)
    return TestClient(app)


def test_lookup_endpoints(temp_db):
    _web_run("sys", "00700.HK", _ts(datetime.now()), payload=_payload("00700.HK", target=600.0, price=500.0))
    c = _analysis_client()
    rows = c.get("/analysis/covered").json()
    assert len(rows) == 44 and next(r for r in rows if r["ticker"] == "00700.HK")["status"] == "ready"
    r = c.get("/analysis/covered/700.HK")
    assert r.status_code == 200 and r.json()["run_id"] == "sys" and r.json()["upside_pct"] == 20.0
    assert c.get("/analysis/covered/MU").status_code == 404
    assert c.get("/analysis/covered/ZTS").status_code == 404


def test_lookup_is_public_but_nothing_else_is():
    from app.backend import auth_gate
    assert auth_gate._is_public("/analysis/covered") and auth_gate._is_public("/analysis/covered/NVDA")
    assert not auth_gate._is_public("/analysis/runs/x") and not auth_gate._is_public("/analysis/coveredx")


def test_admin_trigger_needs_the_secret(temp_db, monkeypatch):
    from app.backend.routes import admin as adm
    from app.backend.services import covered_universe as cu
    monkeypatch.setattr(adm, "ADMIN_SECRET", "s3cret")
    seen = {}

    async def fake_pass(**kw):
        seen.update(kw)
        return {"enabled": True, "enqueued": []}
    monkeypatch.setattr(cu, "build_pass", fake_pass)
    app = FastAPI()
    app.include_router(adm.router)
    c = TestClient(app)
    assert c.post("/admin/covered/build").status_code == 403
    assert c.post("/admin/covered/build", headers={"X-Admin-Secret": "wrong"}).status_code == 403
    assert c.get("/admin/covered").status_code == 403
    r = c.post("/admin/covered/build?tickers=NVDA,%209988&max=35", headers={"X-Admin-Secret": "s3cret"})
    assert r.status_code == 200 and seen == {"tickers": ["NVDA", "9988"], "max_runs": 35, "trigger": "admin"}
    assert c.post("/admin/covered/build?max=500", headers={"X-Admin-Secret": "s3cret"}).status_code == 422
    assert c.get("/admin/covered", headers={"X-Admin-Secret": "s3cret"}).status_code == 200


def test_owner_console_routes_are_admin_only(temp_db, monkeypatch):
    from app.backend.routes import deps
    from app.backend.routes.owner import router
    from app.backend.services import covered_universe as cu
    seen = {}

    async def fake_pass(**kw):
        seen.update(kw)
        return {"enabled": True, "enqueued": []}
    monkeypatch.setattr(cu, "build_pass", fake_pass)

    def client(admin):
        app = FastAPI()
        app.include_router(router, prefix="/owner")

        class _A:
            id, role = 1, "admin"

        def dep():
            if not admin:
                raise HTTPException(status_code=403, detail="Admin access required")
            return _A()
        app.dependency_overrides[deps.require_admin] = dep
        return TestClient(app)
    assert client(False).post("/owner/covered/build", json={}).status_code == 403
    assert client(False).get("/owner/covered").status_code == 403
    c = client(True)
    assert c.post("/owner/covered/build", json={"tickers": ["NVDA"], "max": 35}).status_code == 200
    assert seen == {"tickers": ["NVDA"], "max_runs": 35, "trigger": "owner:1"}
    ov = c.get("/owner/covered").json()
    assert len(ov["names"]) == 44 and ov["enabled"] is True and ov["refresh_days"] is None


def test_batch_job_prefix_sets_batch_priority():
    from app.backend import worker
    from src.llm.global_limiter import PRIORITY

    async def go(jid):
        PRIORITY.set("interactive")
        await worker._on_job_start({"job_id": jid})
        return PRIORITY.get()
    assert asyncio.run(go("batch:covered:abc")) == "batch"
    assert asyncio.run(go("analysis:abc")) == "interactive"


def test_owner_all_rebuilds_every_name_current_or_not(temp_db):
    cu = temp_db
    _web_run("cur", "NVDA", _ts(datetime.now()))
    q = _Queue()
    res = _pass(cu, q, tickers=["all"], max_runs=44, stagger=0)
    assert len(res["enqueued"]) == 44 and len(q.jobs) == 44
    reasons = {e["ticker"]: e["reason"] for e in res["enqueued"]}
    assert reasons["NVDA"] == "owner" and reasons["MU"] == "missing"


# ── A-share batches (owner, 2026-12-10) ─────────────────────────────────────

def test_a_shares_join_ten_a_night_from_the_eleventh():
    from datetime import date
    from src.data.covered_universe import load, entry
    from src.tools.ticker_canonical import canonical_ticker
    counts = [len([e for e in load(today=date(2026, 12, d)) if e["market"] == "CN"]) for d in range(10, 18)]
    assert counts == [0, 10, 20, 30, 40, 50, 60, 60]
    full = load(today=date(2026, 12, 16))
    cn = [e for e in full if e["market"] == "CN"]
    assert all(e["currency"] == "CNY" and canonical_ticker(e["ticker"]) == e["ticker"] for e in cn)
    assert [e["ticker"] for e in cn[:2]] == ["600519.SS", "601318.SS"]     # heaviest CSI 300 weights first
    assert "active_from" not in cn[0]
    assert entry("600519.SS") is None                                      # not yet live before the 11th (fixture: the 9th)


def test_a_share_batch_is_built_by_the_nightly_pass_on_its_date(monkeypatch):
    from datetime import date
    from src.data import covered_universe as cu_file
    monkeypatch.setattr(cu_file, "_today", lambda: date(2026, 12, 11))
    names = cu_file.tickers()
    assert len(names) == 54 and "600519.SS" in names and "601166.SS" not in names


def test_topix_names_queue_after_the_a_shares():
    from datetime import date
    from src.data.covered_universe import load
    from src.tools.ticker_canonical import canonical_ticker
    import json
    from src.data import covered_universe as cu
    # Owner, 2026-12-15: TOPIX is held -- no Japanese name is built, listed or watched on any date.
    jp = lambda d: [e for e in load(today=date(2026, 12, d)) if e["market"] == "JP"]
    assert [len(jp(d)) for d in (16, 17, 18, 24, 25)] == [0, 0, 0, 0, 0]
    raw = [e for e in json.loads(cu.PATH.read_text(encoding="utf-8"))["names"] if e.get("market") == "JP"]
    assert len(raw) == 80 and all(e.get("held") is True for e in raw)
    # With the hold lifted, the batches resume on their dates.
    unheld = [{**e, "held": False} for e in cu._read(cu.PATH)]
    days = lambda d: [e for e in unheld if e["market"] == "JP" and e["active_from"] <= f"2026-12-{d:02d}"]
    assert [len(days(d)) for d in (16, 17, 18, 24, 25)] == [0, 10, 20, 80, 80]
    assert all(e["currency"] == "JPY" and canonical_ticker(e["ticker"]) == e["ticker"] for e in days(24))
    assert [e["ticker"] for e in days(17)[:2]] == ["8306.T", "7203.T"]


def test_held_entry_is_out_everywhere(tmp_path):
    import json
    from datetime import date
    from src.data.covered_universe import load
    p = tmp_path / "u.json"
    p.write_text(json.dumps({"names": [
        {"ticker": "AAPL", "name": "Apple", "market": "US", "currency": "USD"},
        {"ticker": "7203.T", "name": "Toyota", "market": "JP", "currency": "JPY", "held": True},
        {"ticker": "8306.T", "name": "MUFG", "market": "JP", "currency": "JPY", "held": True, "active_from": "2026-12-01"},
    ]}), encoding="utf-8")
    rows = load(path=p, today=date(2027, 1, 1))
    assert [e["ticker"] for e in rows] == ["AAPL"] and "held" not in rows[0]
