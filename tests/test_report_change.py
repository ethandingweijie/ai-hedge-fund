"""Trust item 2 + 6 (owner 2026-12-16): since-last-report card, model stamp, public changelog."""
from __future__ import annotations

import json

import pytest

from src.memory import report_change as rc


def _feat(**kw):
    base = {"run_at": "2026-12-10T08:00:00", "market": "CN", "iv_base": 100.0, "pt_base": 90.0, "spot": 80.0,
            "capture": 0.5, "profile": "EM Bank", "param_version": "v1", "calibration_version": "c1",
            "agent_rg_fy1_base": 0.05, "agent_em_fy1_base": 0.30, "cons_rg_fy1": 0.06, "cons_eps_fy1": 2.0,
            "agent_eps_fy1_base": 2.0, "guid_rg_mid": None}
    base.update(kw)
    return base


def test_target_bridge_is_exact():
    prev = _feat()
    cur = _feat(run_at="2026-12-16T08:00:00", iv_base=120.0, spot=84.0, pt_base=102.0, capture=0.5)
    b = rc.target_bridge(prev, cur)
    assert b["change"] == pytest.approx(12.0)
    assert b["from_value"] == pytest.approx(10.0)          # 0.5 x (120 - 100)
    assert b["from_price"] == pytest.approx(2.0)           # 0.5 x (84 - 80)
    assert b["from_capture"] == pytest.approx(0.0)
    assert b["from_value"] + b["from_price"] + b["from_capture"] == pytest.approx(b["change"])


def test_bridge_none_when_a_figure_is_missing():
    assert rc.target_bridge(_feat(), _feat(capture=None)) is None


def test_model_change_is_told_apart_from_company_change():
    prev, cur = _feat(), _feat(run_at="2026-12-16T08:00:00", iv_base=110.0, pt_base=95.0)
    out = rc.build(prev, cur, prev_stamp={"build": "aaaaaaa", "constants": "v1"},
                   cur_stamp={"build": "bbbbbbb", "constants": "v2"}, changelog=[])
    kinds = [d["kind"] for d in out["drivers"]]
    assert kinds == ["model", "model"] and out["headline"] == "model"

    cur2 = _feat(run_at="2026-12-16T08:00:00", iv_base=110.0, pt_base=95.0, agent_rg_fy1_base=0.10)
    out2 = rc.build(prev, cur2, prev_stamp={"build": "aaaaaaa"}, cur_stamp={"build": "aaaaaaa"}, changelog=[])
    assert out2["headline"] == "company"
    assert out2["drivers"][0]["label"].startswith("Our FY+1 revenue growth estimate 5.0% → 10.0%")


def test_unchanged_and_unexplained():
    prev = _feat()
    same = rc.build(prev, _feat(run_at="2026-12-16T08:00:00"), prev_stamp={}, cur_stamp={}, changelog=[])
    assert same["headline"] == "unchanged" and same["drivers"] == []
    moved = rc.build(prev, _feat(run_at="2026-12-16T08:00:00", iv_base=130.0, pt_base=105.0),
                     prev_stamp={}, cur_stamp={}, changelog=[])
    assert moved["headline"] == "unexplained"


def test_market_drivers_price_and_comps():
    prev = _feat()
    cur = _feat(run_at="2026-12-16T08:00:00", spot=88.0, pt_base=94.0)
    out = rc.build(prev, cur, prev_stamp={}, cur_stamp={}, comps_refreshed_at="2026-12-12T09:00:00", changelog=[])
    labels = [d["label"] for d in out["drivers"]]
    assert labels == ["Share price +10.0%", "Peer multiples refreshed 2026-12-12"] and out["headline"] == "market"


def test_changelog_between_dates_and_market():
    entries = [{"id": "a", "date": "2026-12-15", "kind": "method", "markets": ["CN"], "title": "CN change"},
               {"id": "b", "date": "2026-12-12", "kind": "correction", "markets": ["all"], "title": "all"},
               {"id": "c", "date": "2026-12-12", "kind": "method", "markets": ["US"], "title": "US only"},
               {"id": "d", "date": "2026-12-01", "kind": "method", "markets": ["all"], "title": "too old"}]
    got = rc.changelog_between("2026-12-10T08:00", "2026-12-16T08:00", "CN", entries)
    assert [g["id"] for g in got] == ["a", "b"]
    one = [{"id": "e", "date": "2026-12-12", "kind": "correction", "markets": ["US"], "tickers": ["MOH"], "title": "x"}]
    assert rc.changelog_between("2026-12-10", "2026-12-16", "US", one, ticker="MU") == []
    assert [g["id"] for g in rc.changelog_between("2026-12-10", "2026-12-16", "US", one, ticker="moh")] == ["e"]


def test_public_changelog_file_is_well_formed():
    doc = json.loads(rc.CHANGELOG_FILE.read_text(encoding="utf-8"))
    ids = [e["id"] for e in doc["entries"]]
    assert len(ids) == len(set(ids))
    for e in doc["entries"]:
        assert e["kind"] in ("method", "correction"), e["id"]
        assert e["id"].startswith(e["date"]), e["id"]
        assert e.get("title") and e.get("summary"), e["id"]
        assert set(e.get("markets") or ["all"]) <= {"all", "US", "HK", "US-China", "CN", "JP", "KR", "SG", "EU"}
        if e["kind"] == "correction":
            assert e.get("fix"), e["id"]                 # a correction says what was done about it
    assert rc.load_changelog()[0]["date"] >= rc.load_changelog()[-1]["date"]


def test_attach_stamps_and_compares(monkeypatch):
    monkeypatch.setattr("src.memory.run_features.deployed_commit", lambda: "ccccccc")

    def payload(iv, pt, spot, stamp=None):
        dr = {"base": {"intrinsic_value": iv}, "12m_targets": {"base": pt}, "pt_bridge": {"capture": 0.5, "spot": spot},
              "profile": "EM Bank", "param_version": "v2"}
        if stamp:
            dr["model_stamp"] = stamp
        return {"data": {"dcf_range": {"601166.SS": dr}, "current_prices": {"601166.SS": spot}}}

    prev = payload(36.19, 30.0, 20.0, stamp={"build": "aaaaaaa", "constants": "v1"})
    cur = payload(41.26, 33.0, 21.0)
    ok = rc.attach("run2", "601166.SS", cur, {"run_id": "run1", "run_at": "2026-12-14T08:00:00",
                                               "full_result_json": json.dumps(prev)},
                   run_at="2026-12-16T08:00:00", comps_at=lambda m: None)
    assert ok
    dr = cur["data"]["dcf_range"]["601166.SS"]
    assert dr["model_stamp"]["build"] == "ccccccc" and dr["model_stamp"]["constants"] == "v2"
    s = dr["since_last_report"]
    assert s["prev_run_id"] == "run1" and s["headline"] == "model"
    assert s["iv_move"] == pytest.approx(41.26 / 36.19 - 1)
    assert s["target_bridge"]["from_value"] == pytest.approx(0.5 * (41.26 - 36.19))
    assert any(c["id"] == "2026-12-15-cn-jp-financials" for c in s["changelog"])


def test_attach_first_report_only_stamps(monkeypatch):
    monkeypatch.setattr("src.memory.run_features.deployed_commit", lambda: None)
    cur = {"data": {"dcf_range": {"AAPL": {"base": {"intrinsic_value": 100.0}}}}}
    assert rc.attach("r", "AAPL", cur, None)
    assert "model_stamp" in cur["data"]["dcf_range"]["AAPL"]
    assert "since_last_report" not in cur["data"]["dcf_range"]["AAPL"]


def test_kill_switch(monkeypatch):
    monkeypatch.setenv("REPORT_CHANGE", "off")
    cur = {"data": {"dcf_range": {"AAPL": {"base": {"intrinsic_value": 100.0}}}}}
    assert rc.attach("r", "AAPL", cur, None) is False
    assert "model_stamp" not in cur["data"]["dcf_range"]["AAPL"]


def test_changelog_endpoint_is_public():
    from app.backend.auth_gate import _is_public
    assert _is_public("/analysis/changelog")
