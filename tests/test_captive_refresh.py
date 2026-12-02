"""Captive-finance input refresh (owner, 2026-12-02): detection, parse, validation, proposal idempotence, approval into
the overlay that captive_input() reads, staleness unpricing, kill switches. No network: every fetch is a fixture."""
from __future__ import annotations

import asyncio
import json
import os
from datetime import date
from pathlib import Path

import pytest

from src.agents.analysis import segment_earnings_sotp as ses
from src.data import captive_input_store as store
from src.data import db
from src.monitoring import captive_refresh as cr
from src.monitoring import steward as sw

FIX = Path(__file__).parent / "fixtures" / "captive"
TOYOTA_TXT = (FIX / "toyota_fy2026_fs_balance_sheet.txt").read_text(encoding="utf-8")
AHFC_FACTS = json.loads((FIX / "ahfc_companyfacts_snippet.json").read_text(encoding="utf-8"))
AHFC_SUBS = json.loads((FIX / "ahfc_submissions_snippet.json").read_text(encoding="utf-8"))
FILE = json.loads(ses._CAPTIVE_INPUTS_PATH.read_text(encoding="utf-8"))["entries"]
TODAY = date(2026, 12, 2)
HONDA_SEG_ASSETS = 17282581e6


@pytest.fixture()
def temp_db(monkeypatch, tmp_path):
    monkeypatch.delenv("DATABASE_URL", raising=False)
    monkeypatch.setenv("RUN_ARCHIVE_PATH", str(tmp_path / "run_archive.db"))
    for k in ("STEWARD", "STEWARD_HYGIENE", "STEWARD_PROPOSALS"):
        monkeypatch.delenv(k, raising=False)
    monkeypatch.setenv("STEWARD_CAPTIVE_REFRESH", "on")
    db.close_all_connections()
    store.invalidate()
    sw.ensure_tables()
    yield
    store.invalidate()
    db.close_all_connections()


def _prior(t: str, as_of: str = "2025-03-31") -> dict:
    """The shipped entry, aged one year (so the FY2026 documents are 'newer')."""
    return {**FILE[t], "as_of": as_of}


def _sources(**kw) -> cr.Sources:
    def sec_json(url):
        return AHFC_SUBS if "submissions" in url else AHFC_FACTS

    base = dict(sec_json=sec_json, pdf=lambda url: b"%PDF-1.7 fixture", pdf_text=lambda blob: [TOYOTA_TXT],
                usdjpy=lambda d: {"rate": 158.711, "date": d.isoformat(), "source": "fixture"},
                segment_assets=lambda t, d: {"assets": HONDA_SEG_ASSETS, "period_end": d.isoformat(),
                                             "doc_id": "S100YDD9"},
                segment_period_end=lambda t: None, results_events=lambda t, d: [])
    base.update(kw)
    return cr.Sources(**base)


# ── Toyota: parse + validate ───────────────────────────────────────────────

def test_toyota_table_parses_to_the_accepted_figures():
    p = cr.parse_toyota_fs(TOYOTA_TXT, date(2026, 3, 31))
    c = p["components"]
    acc = FILE["7203.T"]["components_millions"]
    for k in ("total_assets", "total_liabilities", "short_term_and_current_portion_of_long_term_debt",
              "long_term_debt", "cash_and_cash_equivalents", "receivables_related_to_financial_services_current",
              "receivables_related_to_financial_services_non_current"):
        assert c[k] == acc[k], k
    assert p["elimination"] == {"assets": -1614601.0, "liabilities": -1618136.0}
    assert "total_assets = current + non-current" in cr.validate_toyota(c)
    prev = cr.parse_toyota_fs(TOYOTA_TXT, date(2025, 3, 31))["components"]     # the other column
    assert prev["total_assets"] == 46770786


def test_toyota_candidate_reproduces_the_accepted_entry():
    cand = cr.toyota_candidate("7203.T", _prior("7203.T"), date(2026, 3, 31), _sources())
    assert cand["tangible_equity"] == FILE["7203.T"]["tangible_equity"] == 6644162 * 10**6
    assert cand["net_debt"] == FILE["7203.T"]["net_debt"] == 38173182 * 10**6
    assert cand["source_url"].endswith("/2026_4q_summary_en.pdf") and "March 31, 2026" in cand["where"]
    assert cand["status"].startswith("PROPOSED") and cand["previous"]["as_of"] == "2025-03-31"


def test_toyota_missing_column_or_line_is_a_parse_error():
    with pytest.raises(cr.RefreshError) as e:
        cr.parse_toyota_fs(TOYOTA_TXT, date(2027, 3, 31))
    assert e.value.stage == "parse" and "March 31, 2027" in str(e.value)
    with pytest.raises(cr.RefreshError) as e:
        cr.parse_toyota_fs(TOYOTA_TXT.replace("Long-term debt", "Long-dated borrowings"), date(2026, 3, 31))
    assert "long_term_debt" in str(e.value)
    with pytest.raises(cr.RefreshError):
        cr.parse_toyota_fs("an unrelated page", date(2026, 3, 31))


def test_toyota_validation_failures():
    c = dict(cr.parse_toyota_fs(TOYOTA_TXT, date(2026, 3, 31))["components"])
    with pytest.raises(cr.RefreshError) as e:
        cr.validate_toyota({**c, "long_term_debt": -1.0})
    assert e.value.stage == "validate"
    with pytest.raises(cr.RefreshError):
        cr.validate_toyota({**c, "total_liabilities": c["total_assets"] + 1})
    with pytest.raises(cr.RefreshError):
        cr.validate_toyota({**c, "total_current_assets": c["total_current_assets"] + 1000})
    with pytest.raises(cr.RefreshError):                   # equity shown in the block must tie
        cr.validate_toyota({**c, "total_equity": 1.0})
    assert cr.validate_toyota({**c, "total_equity": c["total_assets"] - c["total_liabilities"]})


def test_toyota_detection_clock_and_tdnet_event():
    src = _sources()
    assert cr.toyota_detect("7203.T", FILE["7203.T"], TODAY, src)[0] is None          # FY2027 not ended
    fy, why = cr.toyota_detect("7203.T", _prior("7203.T"), TODAY, src)
    assert fy == date(2026, 3, 31) and "days since the FY end" in why
    early = date(2026, 5, 10)                              # before the clock: only a TDnet results event triggers
    assert cr.toyota_detect("7203.T", _prior("7203.T"), early, src)[0] is None
    ev = _sources(results_events=lambda t, d: [{"title": "2026年3月期 決算短信〔IFRS〕（連結）",
                                                "filed_at": "2026-05-08T06:25:00"}])
    fy, why = cr.toyota_detect("7203.T", _prior("7203.T"), early, ev)
    assert fy == date(2026, 3, 31) and "決算短信" in why


# ── Honda: AHFC 10-K, gross-up ─────────────────────────────────────────────

def test_honda_detects_the_newer_10k_only():
    f = cr.newer_10k(AHFC_SUBS, date(2025, 3, 31))
    assert f["accession"] == "0000864270-26-000006" and f["report_date"] == date(2026, 3, 31)
    assert cr.newer_10k(AHFC_SUBS, date(2026, 3, 31)) is None                         # 10-Qs are not years


def test_honda_candidate_reproduces_the_accepted_entry():
    f = cr.newer_10k(AHFC_SUBS, date(2025, 3, 31))
    cand = cr.honda_candidate("7267.T", _prior("7267.T"), f, _sources())
    assert cand["tangible_equity"] == pytest.approx(FILE["7267.T"]["tangible_equity"], rel=5e-4)
    assert cand["net_debt"] == pytest.approx(FILE["7267.T"]["net_debt"], rel=5e-4)
    assert cand["coverage"] == pytest.approx(0.8376, abs=1e-4)
    assert cand["ahfc_components_usd_millions"]["total_debt"] == 64788
    assert cand["ahfc_components_usd_millions"]["noncontrolling_interest"] == 1144
    assert cand["ahfc_source_url"] == "https://www.sec.gov/Archives/edgar/data/864270/000086427026000006/ahfc-20260331.htm"
    assert any("not available" in c for c in cand["checks"])


def test_honda_validation_and_fetch_failures():
    f = cr.newer_10k(AHFC_SUBS, date(2025, 3, 31))
    with pytest.raises(cr.RefreshError) as e:              # coverage > 1: segment assets smaller than AHFC's
        cr.honda_candidate("7267.T", _prior("7267.T"), f,
                           _sources(segment_assets=lambda t, d: {"assets": 5e12}))
    assert e.value.stage == "validate" and "coverage" in str(e.value)
    with pytest.raises(cr.RefreshError) as e:              # gross liabilities inconsistent with the coverage
        cr.honda_candidate("7267.T", _prior("7267.T"), f, _sources(gross_finance_liabilities=lambda t, d: 20e12))
    assert e.value.stage == "validate"
    ok = cr.honda_candidate("7267.T", _prior("7267.T"), f,
                            _sources(gross_finance_liabilities=lambda t, d: 12252.7e9))
    assert any("gross finance-subsidiary" in c and "consistent" in c for c in ok["checks"])
    with pytest.raises(cr.RefreshError) as e:
        cr.honda_candidate("7267.T", _prior("7267.T"), f, _sources(segment_assets=lambda t, d: None))
    assert e.value.stage == "fetch" and "segment assets" in str(e.value)
    broken = json.loads(json.dumps(AHFC_FACTS))
    del broken["facts"]["us-gaap"]["DebtLongtermAndShorttermCombinedAmount"]
    with pytest.raises(cr.RefreshError) as e:
        cr.honda_candidate("7267.T", _prior("7267.T"), f, _sources(sec_json=lambda u: broken))
    assert e.value.stage == "parse" and "DebtLongtermAndShorttermCombinedAmount" in str(e.value)


# ── the pass: proposals, issues, idempotence ───────────────────────────────

def test_pass_proposes_each_newer_year_and_is_idempotent(temp_db):
    entries = {"7203.T": _prior("7203.T"), "7267.T": _prior("7267.T")}
    out = cr.run(today=TODAY, entries=entries, sources=_sources())
    assert sorted(p["ticker"] for p in out["proposals"]) == ["7203.T", "7267.T"] and not out["findings"]
    pend = {p["ticker"]: p for p in sw.list_proposals("pending")}
    assert set(pend) == {"7203.T", "7267.T"} and all(p["kind"] == cr.PROPOSAL_KIND for p in pend.values())
    cause = pend["7203.T"]["causes"][0]
    assert cause["captive"]["rows"][0]["label"] == "Tangible equity" and cause["captive"]["as_of_after"] == "2026-03-31"
    assert pend["7203.T"]["before"]["as_of"] == "2025-03-31"
    labels = [r["label"] for r in pend["7267.T"]["causes"][0]["captive"]["rows"]]
    assert "Coverage (AHFC / segment assets)" in labels and "USDJPY at FY end" in labels
    assert store.version_for_proposal(pend["7203.T"]["id"])["status"] == "proposed"
    # a second night: pending -> not re-read, no second proposal
    out2 = cr.run(today=TODAY, entries=entries, sources=_sources())
    assert not out2["proposals"] and out2["candidates"]["7203.T"]["status"] == "pending"
    assert len(sw.list_proposals("pending")) == 2
    # the owner rejects Toyota: the same candidate is never proposed again
    assert sw.reject(pend["7203.T"]["id"], "not this year")
    assert store.version_for_proposal(pend["7203.T"]["id"])["status"] == "rejected"
    out3 = cr.run(today=TODAY, entries=entries, sources=_sources())
    assert out3["candidates"]["7203.T"]["status"] == "known" and not out3["proposals"]


def test_failures_are_issues_never_proposals(temp_db):
    entries = {"7203.T": _prior("7203.T"), "7267.T": _prior("7267.T")}
    out = cr.run(today=TODAY, entries=entries,
                 sources=_sources(pdf=lambda url: None, segment_assets=lambda t, d: {"assets": 5e12}))
    kinds = {(f["ticker"], f["kind"], f["key"]) for f in out["findings"]}
    assert ("7203.T", cr.KIND_ERROR, "fetch") in kinds and ("7267.T", cr.KIND_ERROR, "validate") in kinds
    assert not out["proposals"] and sw.list_proposals("pending") == []
    t = next(f for f in out["findings"] if f["ticker"] == "7203.T")
    assert "2026_4q_summary_en.pdf" in t["title"] and "not guessed" in t["title"]


def test_current_entries_have_nothing_newer(temp_db):
    out = cr.run(today=TODAY, entries={t: dict(e) for t, e in FILE.items()}, sources=_sources())
    assert not out["proposals"] and not out["findings"]
    assert {c["status"] for c in out["candidates"].values()} == {"none"}


def test_dry_run_writes_nothing(temp_db):
    out = cr.run(today=TODAY, write=False, entries={"7203.T": _prior("7203.T")}, sources=_sources())
    assert out["proposals"][0]["dry_run"] is True and sw.list_proposals() == []
    assert store.list_versions("7203.T") == []


# ── approval -> overlay -> captive_input ───────────────────────────────────

def test_approve_accepts_the_version_and_captive_input_reads_it(temp_db, monkeypatch):
    from app.backend.services import steward_actions as sa
    monkeypatch.setenv("CAPTIVE_INPUT_OVERLAY", "on")
    store.invalidate()
    out =cr.run(today=date(2027, 6, 30), entries={"7203.T": FILE["7203.T"]},
                 sources=_sources(pdf_text=lambda b: [TOYOTA_TXT.replace("March 31, 2026", "March 31, 2027")]))
    pid = out["proposals"][0]["id"]
    assert ses.captive_input("7203.T")["as_of"] == "2026-03-31"                    # proposed is not live

    async def never(**kw):
        raise AssertionError("no re-run without revalue=True")

    res = asyncio.run(sa.approve(pid, by="owner:1", enqueue=never))
    assert res["status"] == "done" and res["accepted_version"] == 1
    assert sw.get_proposal(pid)["status"] == "done"
    live = ses.captive_input("7203.T")
    assert live["as_of"] == "2027-03-31" and live["status"] == "accepted" and live["_overlay_version"] == 1
    assert live["tangible_equity"] == 6644162 * 10**6                               # the (relabelled) fixture year
    # kill switch: the file only
    monkeypatch.setenv("CAPTIVE_INPUT_OVERLAY", "off")
    store.invalidate()
    assert ses.captive_input("7203.T")["as_of"] == "2026-03-31"
    # an explicit path always reads that file
    monkeypatch.setenv("CAPTIVE_INPUT_OVERLAY", "on")
    store.invalidate()
    assert ses.captive_input("7203.T", ses._CAPTIVE_INPUTS_PATH)["as_of"] == "2026-03-31"
    # rollback to the repo file
    assert store.revert_to_baseline("7203.T", "owner:1") == 1
    assert ses.captive_input("7203.T")["as_of"] == "2026-03-31"


def test_owner_routes_list_and_roll_back_captive_versions(temp_db, monkeypatch):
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
    pid = cr.run(today=TODAY, entries={"7203.T": _prior("7203.T")}, sources=_sources())["proposals"][0]["id"]
    r = c.post(f"/owner/steward/proposals/{pid}/approve", json={"note": "ok", "revalue": False})
    assert r.status_code == 200 and r.json()["accepted_version"] == 1
    assert c.get("/owner/captive/7203.T/versions").json()["versions"][0]["decided_by"] == "owner:7"
    assert c.post("/owner/captive/7203.T/rollback", json={"note": ""}).status_code == 400
    assert c.post("/owner/captive/7203.T/rollback", json={"note": "back to file"}).json()["live"] == "repo"
    assert store.get_version("7203.T", 1)["status"] == "superseded"


def test_unreadable_overlay_falls_back_to_the_file(monkeypatch):
    monkeypatch.setenv("CAPTIVE_INPUT_OVERLAY", "on")
    store.invalidate()
    monkeypatch.setattr(db, "query", lambda *a, **k: (_ for _ in ()).throw(RuntimeError("no table")))
    assert store.accepted_overlays() == {}
    assert ses.captive_input("7203.T")["as_of"] == FILE["7203.T"]["as_of"]
    store.invalidate()


# ── staleness ──────────────────────────────────────────────────────────────

BN = 1e9
TOYOTA_NOTE = {
    "segments": [
        {"name": "Automotive", "member": "edinet:OperatingSegmentsAxis=AutomotiveReportableSegmentMember",
         "revenue": 45000 * BN, "profit": 3000 * BN},
        {"name": "Financial Services", "member": "edinet:OperatingSegmentsAxis=FinancialServicesReportableSegmentMember",
         "revenue": 4000 * BN, "profit": 851.7 * BN},
    ],
    "profit_basis": "reported", "reconciling_items": {"profit": 0.0}, "period_end": "2027-03-31",
}


def _peer(basket, field, exclude):
    return {"value": 9.0, "peer_count": 5, "members_used": [{"symbol": "X", "value": 9.0}]}


def test_stale_input_leaves_the_captive_row_unpriced():
    old = {"tangible_equity": 5000 * BN, "net_debt": 25000 * BN, "source": "t", "as_of": "2026-03-31"}
    xc = ses.build(TOYOTA_NOTE, "7203.T", shares=13e9, net_debt=30000 * BN, peer=_peer, captive=lambda t: old,
                   cost_of_equity=0.09, growth=0.01)
    fs = next(r for r in xc["rows"] if r["name"] == "Financial Services")
    assert fs["stale"] is True and fs["value"] == 0.0 and not xc["complete"] and xc["per_share"] is None
    assert "2026-03-31" in fs["rationale"] and "2027-03-31" in fs["rationale"]
    assert any("unpriced: Financial Services" in f for f in xc["flags"])
    fresh = {**old, "as_of": "2027-03-31"}
    xc2 = ses.build(TOYOTA_NOTE, "7203.T", shares=13e9, net_debt=30000 * BN, peer=_peer, captive=lambda t: fresh,
                    cost_of_equity=0.09, growth=0.01)
    assert xc2["complete"] and not next(r for r in xc2["rows"] if r["name"] == "Financial Services").get("stale")


def test_stale_threshold():
    assert ses.captive_stale("2026-03-31", "2027-01-25") is None                   # 300 days: not stale
    assert "301 days" in ses.captive_stale("2026-03-31", "2027-01-26")
    assert ses.captive_stale(None, "2027-03-31") is None


def test_pass_raises_the_stale_issue(temp_db):
    out = cr.run(today=TODAY, entries={"7267.T": dict(FILE["7267.T"])},
                 sources=_sources(segment_period_end=lambda t: "2027-03-31",
                                  sec_json=lambda u: AHFC_SUBS if "submissions" in u else AHFC_FACTS))
    st = [f for f in out["findings"] if f["kind"] == cr.KIND_STALE]
    assert st and st[0]["ticker"] == "7267.T" and "2026-03-31" in st[0]["title"] and "2027-03-31" in st[0]["title"]
    assert out["stale_checked"] == ["7267.T"]


def test_steward_records_and_resolves_captive_issues(temp_db):
    f = sw.finding(cr.KIND_STALE, "7267.T stale", ticker="7267.T", key="stale")
    sw.run_steward(hygiene=False, captive=True, health={}, runs=[],
                   captive_fn=lambda **k: {"findings": [f], "checked": ["7267.T"], "stale_checked": ["7267.T"]})
    assert any(i["kind"] == cr.KIND_STALE for i in sw.open_issues())
    # the period end could not be read tonight: the stale issue is NOT resolved
    sw.run_steward(hygiene=False, captive=True, health={}, runs=[],
                   captive_fn=lambda **k: {"findings": [], "checked": ["7267.T"], "stale_checked": []})
    assert any(i["kind"] == cr.KIND_STALE for i in sw.open_issues())
    d = sw.run_steward(hygiene=False, captive=True, health={}, runs=[],
                       captive_fn=lambda **k: {"findings": [], "checked": ["7267.T"], "stale_checked": ["7267.T"]})
    assert not any(i["kind"] == cr.KIND_STALE for i in sw.open_issues())
    assert d["captive"]["checked"] == ["7267.T"]


# ── kill switches ──────────────────────────────────────────────────────────

def test_kill_switches_and_suite_pins(monkeypatch):
    assert os.environ.get("CAPTIVE_INPUT_OVERLAY") == "off" and os.environ.get("STEWARD_CAPTIVE_REFRESH") == "off"
    assert cr.run(today=TODAY, entries={"7203.T": _prior("7203.T")})["disabled"] is True
    from src.memory.golden_capture import PINNED_ENV
    assert PINNED_ENV.get("CAPTIVE_INPUT_OVERLAY") == "off"
    assert store.accepted_overlays() == {}


def test_slack_digest_names_a_new_captive_proposal_with_its_figures(monkeypatch):
    """Owner, 2026-12-02: the nightly Slack post says when a captive input update comes in, and where to accept it."""
    from src.monitoring import steward as sw
    diff = {"as_of_after": "2027-03-31", "rows": [
        {"label": "Tangible equity", "before": 6.644162e12, "after": 7.1e12, "change_pct": 0.0686, "unit": "money"},
        {"label": "Net debt", "before": 3.8173182e13, "after": 4.0e13, "change_pct": 0.0479, "unit": "money"},
        {"label": "Total assets", "before": 5.37e13, "after": 5.6e13, "change_pct": 0.04, "unit": "money"}]}
    d = {"status": "warn", "generated_at": "2027-05-20T23:45:00", "reports_read": 3,
         "captive": {"proposals": [{"id": "abc123", "ticker": "7203.T"}]},
         "proposals_pending": [{"id": "abc123", "ticker": "7203.T", "kind": "captive_input_update",
                                "causes": [{"code": "captive_refresh", "captive": diff, "why": "x"}], "before": {}},
                               {"id": "old1", "ticker": "7267.T", "kind": "captive_input_update",
                                "causes": [{"captive": {**diff, "as_of_after": "2027-03-31"}}], "before": {}}]}
    txt = sw.format_text(d)
    assert "Input updates awaiting your approval (2)" in txt and "Owner Console" in txt
    assert "NEW 7203.T captive finance figures, FY ended 2027-03-31" in txt
    assert "Tangible equity 6.64tn -> 7.10tn (+6.9%)" in txt and "Net debt 38.17tn -> 40.00tn" in txt
    assert "Total assets" not in txt and "NEW 7267.T" not in txt and "now IV" not in txt
    sent = {}

    class _R:
        status_code = 200

    monkeypatch.setenv("SLACK_WEBHOOK_URL", "https://hooks.slack.test/x")
    monkeypatch.setattr("requests.post", lambda url, json, timeout: sent.update(json) or _R())
    assert sw.post_to_slack(d) is True and "NEW 7203.T" in sent["text"]
