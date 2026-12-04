"""Valuation steward (owner, 2026-12-02): hygiene is automatic and value-neutral, the ledger remembers, and a
published value changes only through an approved re-valuation."""
from __future__ import annotations

import asyncio
import json
from datetime import timedelta

import pytest

from src.data import db
from src.monitoring import steward as sw
from src.monitoring.prod_health import _now


@pytest.fixture()
def temp_db(monkeypatch, tmp_path):
    monkeypatch.delenv("DATABASE_URL", raising=False)
    monkeypatch.setenv("RUN_ARCHIVE_PATH", str(tmp_path / "run_archive.db"))
    for k in ("STEWARD", "STEWARD_HYGIENE", "STEWARD_PROPOSALS"):
        monkeypatch.delenv(k, raising=False)
    db.close_all_connections()
    sw.ensure_tables()
    yield
    db.close_all_connections()


def _ago(days: float) -> str:
    return (_now() - timedelta(days=days)).replace(tzinfo=None).isoformat()


def _payload(ticker="AAA", iv=100.0, spot=90.0, target=105.0, *, static=(), no_peers=False, macro_fallback=False,
             unrated=None, dispersion=1.5, profile="Mature SaaS", flags=()):
    fields = {f: {"basis": "static"} for f in static}
    dr = {"base": {"intrinsic_value": iv, "leg_dispersion": {"ratio": dispersion}, "forward_flags": list(flags)},
          "pt_bridge": {"spot": spot, "scenarios": {"base": {"target": target}}},
          "12m_targets": {"base": target}, "profile": profile, "reported_currency": "USD",
          "multiples_used": {"fields": fields, "no_peer_multiples": no_peers},
          "rating_state": ({"state": "unrated", "code": unrated, "reason": "x"} if unrated else {"state": "rated"})}
    data = {"dcf_range": {ticker: dr},
            "macro_regime": {"regime_notes": "Default regime (LLM fallback — economic data unavailable)"
                             if macro_fallback else "risk-on"}}
    return {"data": data}


def _view(ticker="AAA", run_at=None, **kw):
    return sw.run_view("r-" + ticker, ticker, run_at or _ago(2), _payload(ticker, **kw))


# ── detectors ──────────────────────────────────────────────────────────────

def test_run_view_reads_what_the_customer_sees():
    v = _view(static=("ev_ebitda",), macro_fallback=True)
    assert v["valued"] and v["iv"] == 100.0 and v["target"] == 105.0 and v["spot"] == 90.0
    assert v["static_fields"] == ["ev_ebitda"] and v["macro_fallback"] is True
    assert _view(no_peers=True)["static_fields"] == ["all fields"]
    assert _view()["static_fields"] == []


def test_run_findings_cover_each_defect():
    kinds = {f["kind"] for f in sw.run_findings(_view(iv=400.0, static=("pe",), macro_fallback=True,
                                                     flags=("Filed-figure check (Shares): FMP 1 vs filed 2",)), 4.0)}
    assert kinds == {"outlier", "static_multiples", "macro_fallback", "filing_check"}
    # withheld is information, and a withheld name is neither an outlier nor a range
    w = {f["kind"] for f in sw.run_findings(_view(iv=400.0, unrated="currency_mismatch", dispersion=9.0), 4.0)}
    assert w == {"withheld"}
    assert {f["kind"] for f in sw.run_findings(_view(dispersion=6.0), 4.0)} == {"range_only"}
    nv = sw.run_findings(sw.run_view("r", "BBB", _ago(1), {"data": {}}), 4.0)
    assert [f["kind"] for f in nv] == ["no_valuation"]


def test_health_findings_split_drift_per_ticker_and_skip_what_reports_cover():
    rep = {"checks": [
        {"id": "comps_freshness", "status": "warn", "summary": "stale", "items": ["SES: 9.1 days -- WARN"]},
        {"id": "static_multiples", "status": "warn", "summary": "x"},
        {"id": "canary_live_drift", "status": "warn", "summary": "1 run",
         "items": ["MU: IV 100.00 -> 150.00 (+50%) 2026-11-30 -> 2026-12-01", "(explained) AAPL: IV 1 -> 2"]},
        {"id": "worker", "status": "ok", "summary": "fine"}]}
    fs = sw.health_findings(rep)
    assert {(f["kind"], f["ticker"]) for f in fs} == {("health:comps_freshness", None), ("unexplained_drift", "MU")}
    assert sw.health_findings(None)[0]["kind"] == "health_missing"


# ── the ledger: memory, regressions, settled ───────────────────────────────

def test_ledger_remembers_resolves_and_flags_a_regression(temp_db):
    f = sw.finding("outlier", "AAA: base IV +300%", ticker="AAA")
    everything = lambda issue: True                      # noqa: E731
    first = sw.reconcile_ledger([f], covered=everything, rules=[])
    assert [x["fingerprint"] for x in first["new"]] == [f["fingerprint"]]
    second = sw.reconcile_ledger([f], covered=everything, rules=[])
    assert not second["new"] and len(second["open"]) == 1          # seen before: not new
    gone = sw.reconcile_ledger([], covered=everything, rules=[])
    assert [x["fingerprint"] for x in gone["resolved"]] == [f["fingerprint"]]
    back = sw.reconcile_ledger([f], covered=everything, rules=[])
    assert [x["severity"] for x in back["regressions"]] == [sw.SEV_REGRESSION]
    row = db.query_one("SELECT regressions, seen_count, status FROM steward_issues WHERE fingerprint = ?", [f["fingerprint"]])
    assert (row["regressions"], row["seen_count"], row["status"]) == (1, 3, "open")


def test_a_ticker_with_no_run_this_pass_is_not_resolved(temp_db):
    f = sw.finding("outlier", "AAA", ticker="AAA")
    sw.reconcile_ledger([f], covered=lambda i: True, rules=[])
    res = sw.reconcile_ledger([], covered=lambda i: i.get("ticker") in {"BBB"}, rules=[])
    assert not res["resolved"]


def test_settled_issues_are_never_raised_again(temp_db):
    f = sw.finding("range_only", "SK hynix range", ticker="000660.KS")
    sw.reconcile_ledger([f], covered=lambda i: True, rules=[])
    assert sw.settle(f["fingerprint"], "through-cycle P/E is the fix; range accepted until it lands")
    again = sw.reconcile_ledger([f], covered=lambda i: True, rules=[])
    assert not again["new"] and not again["regressions"] and len(again["settled"]) == 1
    # a rule in steward_settled.json settles on first sight, in every environment
    g = sw.finding("outlier", "CRWD", ticker="CRWD")
    res = sw.reconcile_ledger([g], covered=lambda i: True,
                              rules=[{"match": {"kind": "outlier", "ticker": "crwd"}, "note": "owner 2026-09-19"}])
    assert not res["new"] and len(res["settled"]) == 1


def test_the_repo_rule_and_scope_files_parse():
    assert isinstance(sw.load_settled_rules(), list)
    scopes = sw.load_revalue_scopes()
    assert any(s["id"] == "memory_tc_pe_20261201" and s["requires"] == "xmkt_pe_tc" for s in scopes)


# ── tier 1: hygiene ────────────────────────────────────────────────────────

def test_comps_hygiene_refreshes_only_stale_markets_and_the_through_cycle_baskets(temp_db):
    from src.data import regional_comps as rc
    ages = {ex: 2.0 for ex in rc.EXCHANGES}
    ages["SES"] = 9.5
    calls = []
    acts = sw.hygiene_comps(refresh_market=lambda ex: calls.append(ex) or {"industries": 3},
                            refresh_xmkt=lambda: calls.append("XMKT") or 12, age_fn=ages.get,
                            xmkt_age_fn=lambda: 1.0, needs_tc=lambda: True, missing_fn=lambda: [], warn_days=8.0)
    assert calls == ["SES", "XMKT"]
    assert [a["detail"].get("why") for a in acts if a["action"] == "xmkt_refresh"] == ["through-cycle P/E missing"]
    calls.clear()
    sw.hygiene_comps(refresh_market=lambda ex: calls.append(ex) or {}, refresh_xmkt=lambda: calls.append("XMKT") or 1,
                     age_fn=lambda ex: 1.0, xmkt_age_fn=lambda: 1.0, needs_tc=lambda: False, missing_fn=lambda: [], warn_days=8.0)
    assert calls == []                                    # fresh everywhere: nothing runs


def test_a_basket_new_in_code_is_fetched_the_next_night(temp_db):
    """Owner, 2026-12-02 (Mitsui): the segment baskets were in code but not the store, so every row was unpriced."""
    calls = []
    acts = sw.hygiene_comps(refresh_market=lambda ex: {}, refresh_xmkt=lambda: calls.append("XMKT") or 40,
                            age_fn=lambda ex: 1.0, xmkt_age_fn=lambda: 1.0, needs_tc=lambda: False,
                            missing_fn=lambda: ["Segment: Metals & Mining"], warn_days=8.0)
    assert calls == ["XMKT"]
    assert "Segment: Metals & Mining" in [a for a in acts if a["action"] == "xmkt_refresh"][0]["detail"]["why"]


def test_missing_baskets_reads_the_store(temp_db):
    from src.data import regional_comps as rc
    missing = sw._xmkt_missing_baskets()                  # empty store: every basket with symbols is missing
    assert "Segment: Metals & Mining" in missing and len(missing) == sum(
        1 for spec in rc.CROSS_MARKET_BASKETS.values() if (spec or {}).get("symbols"))


def test_a_failed_hygiene_action_becomes_a_finding(temp_db):
    acts = sw.hygiene_comps(refresh_market=lambda ex: {"error": "FMP 500"}, refresh_xmkt=lambda: 1,
                            age_fn=lambda ex: None if ex == "US" else 1.0, xmkt_age_fn=lambda: 1.0,
                            needs_tc=lambda: False, missing_fn=lambda: [], warn_days=8.0)
    fs = sw.hygiene_findings({"comps": acts, "tdnet": {"failed": ["7203.T: Timeout"]}})
    assert {f["key"] for f in fs} == {"comps_refresh:US", "tdnet_capture"}


def test_tdnet_capture_counts_and_survives_a_bad_name(temp_db):
    def fc(t):
        if t == "6758.T":
            raise TimeoutError("tdnet")
        return {"fy_end": "2027-03-31", "filing_date": "2026-11-12"}
    res = sw.hygiene_tdnet(["7203.T", "6758.T"], forecast_fn=fc, facts_fn=lambda t: {"period_end": "2026-09-30", "cache": "miss"})
    assert res["forecasts"] == 1 and res["facts"] == 1 and len(res["failed"]) == 1
    row = db.query_one("SELECT action, outcome FROM steward_actions ORDER BY id DESC LIMIT 1")
    assert (row["action"], row["outcome"]) == ("tdnet_capture", "ok")


def test_hygiene_off_runs_nothing(temp_db, monkeypatch):
    monkeypatch.setenv("STEWARD_HYGIENE", "off")
    assert sw.run_hygiene(tdnet=lambda: 1 / 0, comps=lambda: 1 / 0) == {"enabled": False}


# ── tier 3: re-valuation proposals ─────────────────────────────────────────

def test_rerun_causes_need_the_defect_cleared():
    v = _view(static=("ev_ebitda",), run_at=_ago(10))
    fresh = sw.rerun_causes(v, comps_age=lambda ex: 2.0, scopes=[], ready={}, warn_days=8.0)
    assert [c["code"] for c in fresh] == ["static_multiples_cleared"]
    still_stale = sw.rerun_causes(v, comps_age=lambda ex: 11.0, scopes=[], ready={}, warn_days=8.0)
    assert still_stale == []
    # comps refreshed before the run: the run already had them; the static field is not a data-staleness defect
    older_refresh = sw.rerun_causes(_view(static=("pe",), run_at=_ago(1)), comps_age=lambda ex: 3.0, scopes=[],
                                    ready={}, warn_days=8.0)
    assert older_refresh == []
    assert [c["code"] for c in sw.rerun_causes(_view(macro_fallback=True), comps_age=lambda ex: 1.0, scopes=[],
                                               ready={}, warn_days=8.0)] == ["macro_fallback"]


def test_a_revalue_scope_waits_for_its_readiness_and_matches_profile_or_ticker():
    scope = {"id": "tc", "commit": "1d30bead", "shipped_at": _ago(1) + "+00:00", "reason": "through-cycle P/E",
             "profiles": ["Memory / DRAM-NAND"], "tickers": ["005930.KS"], "requires": "xmkt_pe_tc"}
    mem = _view("000660.KS", run_at=_ago(3), profile="Memory / DRAM-NAND")
    sam = _view("005930.KS", run_at=_ago(3), profile="Korean Tech Hardware")
    after = _view("MU", run_at=_ago(0.5), profile="Memory / DRAM-NAND")
    kw = dict(comps_age=lambda ex: 1.0, scopes=[scope], warn_days=8.0)
    assert sw.rerun_causes(mem, ready={"xmkt_pe_tc": False}, **kw) == []
    assert [c["code"] for c in sw.rerun_causes(mem, ready={"xmkt_pe_tc": True}, **kw)] == ["scope:tc"]
    assert [c["code"] for c in sw.rerun_causes(sam, ready={"xmkt_pe_tc": True}, **kw)] == ["scope:tc"]
    assert sw.rerun_causes(after, ready={"xmkt_pe_tc": True}, **kw) == []      # ran after the fix shipped


def _run_pass(runs, payloads, **kw):
    return sw.run_steward(hygiene=False, health={"checks": []}, runs=runs, payload_fn=lambda rid: payloads[rid],
                          comps_age=lambda ex: 2.0, ready={"xmkt_pe_tc": True}, **kw)


def test_a_pass_proposes_once_and_records_the_after(temp_db):
    runs = [{"run_id": "r1", "ticker": "AAA", "run_at": _ago(10)}]
    payloads = {"r1": _payload("AAA", static=("ev_ebitda",)),
                "r2": _payload("AAA", iv=140.0, target=150.0)}
    d1 = _run_pass(runs, payloads)
    assert [p["ticker"] for p in d1["proposals_created"]] == ["AAA"]
    assert d1["proposals_created"][0]["before"]["target"] == 105.0
    d2 = _run_pass(runs, payloads)
    assert d2["proposals_created"] == [] and len(d2["proposals_pending"]) == 1      # never duplicated
    pid = d2["proposals_pending"][0]["id"]
    assert sw.mark_approved(pid, "r2", "owner", None)
    views = {"r2": sw.run_view("r2", "AAA", _ago(0), payloads["r2"])}
    d3 = _run_pass([{"run_id": "r2", "ticker": "AAA", "run_at": _ago(0)}], payloads, view_for=views.get)
    done = d3["proposals_completed"][0]
    assert done["status"] == "done" and done["after"]["target"] == 150.0
    assert done["after"]["review"] is True and round(done["after"]["target_move"], 3) == round(150 / 105 - 1, 3)
    assert "REVIEW" in sw.format_text(d3)


def test_proposals_off_queues_nothing(temp_db, monkeypatch):
    monkeypatch.setenv("STEWARD_PROPOSALS", "off")
    d = _run_pass([{"run_id": "r1", "ticker": "AAA", "run_at": _ago(10)}], {"r1": _payload(static=("pe",))})
    assert d["proposals_created"] == [] and d["proposals_pending"] == []


def test_steward_off_does_nothing(monkeypatch):
    monkeypatch.setenv("STEWARD", "off")
    assert sw.run_steward()["status"] == "disabled"


def test_a_broken_payload_is_a_finding_not_a_crash(temp_db):
    def boom(rid):
        raise ValueError("bad json")
    d = sw.run_steward(hygiene=False, health={"checks": []}, runs=[{"run_id": "r", "ticker": "AAA", "run_at": _ago(1)}],
                       payload_fn=boom, comps_age=lambda ex: 1.0, ready={})
    assert any(f["kind"] == "steward_error" for f in d["new"])


# ── approval: the only path to a changed value ─────────────────────────────

def _pending(temp_ticker="AAA"):
    pid = sw.upsert_proposals([_view(temp_ticker, static=("pe",))],
                              {temp_ticker: [{"code": "static_multiples_cleared", "why": "x"}]})[0]["id"]
    return pid


def test_approve_enqueues_under_the_dedup_slot(temp_db):
    from app.backend.services import steward_actions as sa
    pid = _pending()
    seen = {}

    async def enqueue(**kw):
        seen.update(kw)

    async def claim(key, run_id):
        return True

    res = asyncio.run(sa.approve(pid, enqueue=enqueue, claim=claim, release=lambda k: None))
    assert res["status"] == "running" and seen["ticker"] == "AAA" and seen["user_id"] is None
    assert seen["run_id"] == res["run_id"] and sw.get_proposal(pid)["status"] == "running"
    with pytest.raises(sa.StewardActionError) as e:
        asyncio.run(sa.approve(pid, enqueue=enqueue, claim=claim, release=lambda k: None))
    assert e.value.status == 409                           # already decided


def test_approve_refuses_while_a_run_holds_the_slot_and_over_the_daily_cap(temp_db, monkeypatch):
    from app.backend.services import steward_actions as sa
    pid = _pending()

    async def busy(key, run_id):
        return False

    with pytest.raises(sa.StewardActionError) as e:
        asyncio.run(sa.approve(pid, enqueue=None, claim=busy, release=None))
    assert e.value.status == 409 and sw.get_proposal(pid)["status"] == "pending"
    monkeypatch.setattr(sw, "MAX_RERUNS_PER_DAY", 0)
    with pytest.raises(sa.StewardActionError) as e2:
        asyncio.run(sa.approve(pid))
    assert e2.value.status == 429


def test_a_failed_enqueue_releases_the_slot_and_leaves_it_pending(temp_db):
    from app.backend.services import steward_actions as sa
    pid = _pending()
    released = []

    async def enqueue(**kw):
        raise ConnectionError("redis down")

    async def claim(key, run_id):
        return True

    async def release(key):
        released.append(key)

    with pytest.raises(sa.StewardActionError) as e:
        asyncio.run(sa.approve(pid, enqueue=enqueue, claim=claim, release=release))
    assert e.value.status == 503 and released and sw.get_proposal(pid)["status"] == "pending"


def test_reject_is_final(temp_db):
    pid = _pending()
    assert sw.reject(pid, "the static field is the right basis here")
    assert not sw.reject(pid, "again")
    assert sw.get_proposal(pid)["status"] == "rejected"
    # the same report is not proposed again; a new run of the ticker can be
    assert sw.upsert_proposals([_view("AAA", static=("pe",))], {"AAA": [{"code": "c", "why": "x"}]}) == []
    v2 = sw.run_view("r-new", "AAA", _ago(1), _payload("AAA", static=("pe",)))
    assert len(sw.upsert_proposals([v2], {"AAA": [{"code": "c", "why": "x"}]})) == 1


def test_a_member_new_in_code_refetches_its_basket(temp_db):
    """Connector sweep 2026-12-04: a basket whose membership changed in code is missing until its new members are
    stored -- otherwise it sits under its floor and the leg falls back silently until the weekly refresh."""
    from src.data import regional_comps as rc
    key = "Consumer Technology Ecosystem: Hardware"
    syms = rc.CROSS_MARKET_BASKETS[key]["symbols"]
    rows = [{"level": "profile", "key": key, "cohort": "all", "symbol": s.upper(), "name": s, "market_cap": None,
             "metrics": {"pe_ntm": {"value": 20.0, "in_band": True}}} for s in syms[:-1]]
    rc.save_members(rc.CROSS_MARKET_EXCHANGE, rows, "2026-12-04T00:00:00+00:00")
    assert key in sw._xmkt_missing_baskets()
    rows.append({**rows[0], "symbol": syms[-1].upper()})
    rc.save_members(rc.CROSS_MARKET_EXCHANGE, rows, "2026-12-04T00:00:00+00:00")
    assert key not in sw._xmkt_missing_baskets()
