"""P1-6 quality against price (owner, 2026-12-03): builder, pairing, history, on-read attach, endpoint. No network."""
import asyncio
import copy
import inspect
import statistics
from datetime import date

import pytest

from src.data import quality_price as qp


def _members(vals: dict) -> list:
    return [{"symbol": s, "name": f"{s} Corp", "market_cap": 1e10, "value": v} for s, v in vals.items()]


PE = {"AAA": 10.0, "BBB": 15.0, "CCC": 20.0, "DDD": 25.0, "EEE": 30.0}
PB = {"AAA": 1.0, "BBB": 2.25, "CCC": 4.0, "DDD": 6.25}          # EEE has no P/B -> no ROE -> dropped


def _data(pe=PE, pb=PB, subject=None, profile="Mature SaaS", basis="industry"):
    fields = {
        "pe": {"value": statistics.median(pe.values()) if pe else 28.0, "basis": basis, "cohort": "all",
               "peer_count": len(pe), "key": "Software - Application", "exchange": "US",
               "members_used": _members(pe)},
        "pb": {"value": statistics.median(pb.values()) if pb else 6.0, "basis": basis, "cohort": "all",
               "peer_count": len(pb), "key": "Software - Application", "exchange": "US",
               "members_used": _members(pb)},
    }
    subj = subject or {"ticker": "SUBJ", "is_subject": True, "name": "Subject Inc", "pe_ratio": 24.0,
                       "pb_ratio": 7.2, "ev_ebitda": 15.0, "roic": 0.2}
    return {"tickers": ["SUBJ"],
            "dcf_range": {"SUBJ": {"profile": profile, "multiples_used": {"fields": fields, "comp_market": "US"}}},
            "peer_comparison": {"SUBJ": {"SUBJ": subj}}}


# ── axis pairing (one place) ────────────────────────────────────────────────

def test_axis_pairs_by_family_then_anchor():
    assert qp.axis_pair_for(None, family="Banks") == "pb_roe"
    assert qp.axis_pair_for(None, family="Insurance") == "pb_roe"
    assert qp.axis_pair_for(None, family="Industrials, materials and transport") == "ev_ebitda_roic"
    assert qp.axis_pair_for(None, family="Energy and resources") == "ev_ebitda_roic"
    # the family wins over the anchor
    assert qp.axis_pair_for(None, family="Banks", anchor_field="pe") == "pb_roe"
    assert qp.axis_pair_for(None, family="Consumer", anchor_field="ev_revenue") == "ev_revenue_growth"
    assert qp.axis_pair_for(None, family="Consumer", anchor_field="ev_ebitda") == "ev_ebitda_roic"
    assert qp.axis_pair_for(None, family="Consumer", anchor_field="pe") == "pe_roe"
    assert qp.axis_pair_for(None, family="Consumer", anchor_field=None) == "pe_roe"


def test_axis_pairs_on_real_profiles():
    assert qp.axis_pair_for("Money Center Bank (SG)") == "pb_roe"
    assert qp.axis_pair_for("Defense Primes") == "ev_ebitda_roic"
    assert qp.axis_pair_for("Mature SaaS") == "pe_roe"
    for key, pair in qp.AXIS_PAIRS.items():
        assert pair["multiple"] in qp.MULTIPLE_DEFS and pair["quality"] in qp.QUALITY_DEFS, key


# ── peer map ────────────────────────────────────────────────────────────────

def test_peer_map_uses_the_valuations_frozen_peers_and_names_dropped_points():
    pm = qp.build_peer_map(_data(), "SUBJ", run_at="2026-12-01T10:00:00")
    assert pm["status"] == "ok" and pm["pair"] == "pe_roe"
    peers = [p for p in pm["points"] if not p["is_subject"]]
    assert {p["ticker"] for p in peers} == {"AAA", "BBB", "CCC", "DDD"}
    assert pm["dropped_count"] == 1 and pm["dropped"][0]["ticker"] == "EEE"
    # ROE = P/B / P/E
    assert next(p for p in peers if p["ticker"] == "CCC")["quality"] == pytest.approx(0.2)
    subj = next(p for p in pm["points"] if p["is_subject"])
    assert subj["multiple"] == 24.0 and subj["quality"] == pytest.approx(0.3)
    # the peer median quoted is the engine's own median (all five peers), not the plotted subset's
    assert pm["peer_median"]["multiple"] == 20.0 == pm["y_axis"]["engine_median"]
    assert "20.0x" in pm["sentence"] and pm["as_of"] == "2026-12-01"
    assert pm["y_axis"]["peer_basket"]["peer_count"] == 5


def test_regression_residual_matches_least_squares():
    pm = qp.build_peer_map(_data(), "SUBJ")
    xs = [0.1, 0.15, 0.2, 0.25]
    ys = [10.0, 15.0, 20.0, 25.0]
    b = statistics.covariance(xs, ys) / statistics.variance(xs)
    a = statistics.fmean(ys) - b * statistics.fmean(xs)
    line = pm["line"]
    assert line["slope"] == pytest.approx(b, rel=1e-5) and line["intercept"] == pytest.approx(a, abs=1e-4)
    fitted = a + b * 0.3
    assert line["subject_fitted"] == pytest.approx(fitted, rel=1e-4)
    assert line["subject_residual_pct"] == pytest.approx(24.0 / fitted - 1.0, abs=1e-4)
    assert "below the peer line (cheap for its quality)" in pm["sentence"]


def test_fit_line_needs_three_points_and_spread():
    assert qp.fit_line([(0.1, 10), (0.2, 12)]) is None
    assert qp.fit_line([(0.1, 10), (0.1, 12), (0.1, 14)]) is None
    assert qp.fit_line([(0.1, 10), (0.2, 12), (0.3, 14)])["slope"] == pytest.approx(20.0)


def test_subject_listed_in_its_own_basket_is_never_a_peer():
    pe = {**PE, "SUBJ": 24.0}
    pm = qp.build_peer_map(_data(pe=pe), "SUBJ")
    assert sum(1 for p in pm["points"] if p["ticker"] == "SUBJ") == 1


def test_subject_without_a_comparable_value_is_not_placed():
    d = _data(subject={"ticker": "SUBJ", "is_subject": True, "pe_ratio": -5.0, "pb_ratio": 3.0})
    pm = qp.build_peer_map(d, "SUBJ")
    assert not any(p["is_subject"] for p in pm["points"])
    assert "P/E" in pm["subject"]["missing"] and "not placed" in pm["sentence"]


def test_static_multiples_say_there_is_no_peer_set():
    d = _data()
    for f in d["dcf_range"]["SUBJ"]["multiples_used"]["fields"].values():
        f.update(basis="static", key=None, exchange=None, members_used=[])
    pm = qp.build_peer_map(d, "SUBJ")
    assert pm["status"] == "static" and pm["points"] == []
    assert "static figure of 20.0x" in pm["sentence"]
    assert pm["subject"]["multiple"] == 24.0          # the history chart still has today's reading


def test_bank_pairs_pb_against_roe_and_no_basket_is_said():
    d = _data(profile="Money Center Bank (SG)")
    pm = qp.build_peer_map(d, "SUBJ")
    assert pm["pair"] == "pb_roe" and pm["y_axis"]["field"] == "pb"
    assert {p["ticker"] for p in pm["points"] if not p["is_subject"]} == {"AAA", "BBB", "CCC", "DDD"}
    d["dcf_range"]["SUBJ"]["multiples_used"] = {}
    pm2 = qp.build_peer_map(d, "SUBJ")
    assert pm2["status"] == "no_peer_basket"


def test_runs_before_the_freeze_read_the_baskets_latest_members_and_say_so():
    d = _data()
    for f in d["dcf_range"]["SUBJ"]["multiples_used"]["fields"].values():
        f["members_used"] = []
    calls = []

    def loader(exchange, level, key, cohort):
        calls.append((exchange, level, key, cohort))
        return [{"symbol": s, "name": s, "computed_at": "2026-10-07T15:00:00",
                 "metrics": {"pe": {"value": PE[s], "in_band": True},
                             "pb": {"value": PB.get(s), "in_band": PB.get(s) is not None}}} for s in PE] + [
            {"symbol": "SUBJ", "name": "Subject", "metrics": {"pe": {"value": 24.0, "in_band": True}}}]

    pm = qp.build_peer_map(d, "SUBJ", load_members=loader)
    assert calls == [("US", "industry", "Software - Application", "all")]
    assert "predates the member freeze" in pm["members_basis"] and pm["as_of"] == "2026-10-07"
    assert sum(1 for p in pm["points"] if p["ticker"] == "SUBJ") == 1 and pm["dropped_count"] == 1


def test_three_year_growth_matches_store_definition():
    raw = {"FY2022 (Ending 2022-12-31)": {"revenue": 100.0}, "FY2023 (Ending 2023-12-31)": {"revenue": 110.0},
           "FY2024 (Ending 2024-12-31)": {"revenue": 121.0}, "FY2025 (Ending 2025-12-31)": {"revenue": 133.1}}
    assert qp._three_year_growth(raw) == pytest.approx(0.10)
    assert qp._three_year_growth({"FY2025": {"revenue": 1.0}}) is None


# ── own history ─────────────────────────────────────────────────────────────

ROWS = [{"date": f"{y}-12-31", "fiscalYear": str(y), "priceToEarningsRatio": v}
        for y, v in ((2025, 22.0), (2024, 18.0), (2023, -40.0), (2022, 20.0), (2021, 24.0), (2020, 16.0))]


def test_history_drops_out_of_band_years_and_states_stats():
    h = qp.history_from_rows(ROWS, "pe")
    assert [p["fiscal_year"] for p in h["series"]] == ["2020", "2021", "2022", "2024", "2025"]
    assert h["excluded"][0]["fiscal_year"] == "2023"
    s = qp.history_stats(h["series"], 26.0, "pe")
    vals = [16.0, 24.0, 20.0, 18.0, 22.0]
    assert s["avg_5y"] == pytest.approx(20.0) and s["sd_5y"] == pytest.approx(statistics.stdev(vals), rel=1e-4)
    assert (s["min"], s["max"]) == (16.0, 24.0)
    assert s["z"] == pytest.approx(round(6.0 / statistics.stdev(vals), 2))
    assert "above its average" in s["sentence"]


def test_history_needs_three_points():
    s = qp.history_stats([{"value": 10.0}, {"value": 12.0}], 11.0, "pe")
    assert s["avg_5y"] is None and "Fewer than 3" in s["sentence"]


def test_history_fetch_is_cached_per_day_and_failures_are_not():
    qp._HISTORY_CACHE.clear()
    calls = []

    def fetch(endpoint, symbol):
        calls.append((endpoint, symbol))
        return ROWS

    a = qp.fetch_multiple_history("0700.HK", "pe", current=20.0, fetch=fetch, today=date(2026, 12, 3))
    b = qp.fetch_multiple_history("0700.HK", "pe", current=21.0, fetch=fetch, today=date(2026, 12, 3))
    assert calls == [("ratios", "0700.HK")] and a["avg_5y"] == b["avg_5y"] and b["current"] == 21.0
    qp.fetch_multiple_history("00700.HK", "ev_ebitda", fetch=fetch, today=date(2026, 12, 3))
    assert calls[-1] == ("key-metrics", "0700.HK")

    def boom(endpoint, symbol):
        raise RuntimeError("down")
    r = qp.fetch_multiple_history("MSFT", "pe", fetch=boom, today=date(2026, 12, 3))
    assert r["available"] is False and r["fetch_ok"] is False
    assert ("MSFT", "pe", "2026-12-03") not in qp._HISTORY_CACHE
    with pytest.raises(ValueError):
        qp.fetch_multiple_history("MSFT", "ev_sales")


# ── on-read attach + endpoint ───────────────────────────────────────────────

def test_attach_on_read_is_idempotent_and_does_not_touch_the_valuation():
    payload = {"ticker": "SUBJ", "run_at": "2026-12-01T00:00:00", "data": _data()}
    before = copy.deepcopy(payload["data"]["dcf_range"])
    qp.attach_to_payload(payload)
    first = copy.deepcopy(payload["data"]["quality_price"])
    qp.attach_to_payload(payload)
    assert payload["data"]["quality_price"] == first and "SUBJ" in first
    assert payload["data"]["dcf_range"] == before
    qp.attach_to_payload({"data": None})            # never raises


def test_get_run_result_attaches_quality_price():
    from app.backend.services import analysis_service as svc
    src = inspect.getsource(svc.get_run_result)
    assert "_attach_quality_price(_payload)" in src
    payload = {"ticker": "SUBJ", "data": _data()}
    svc._attach_quality_price(payload)
    assert payload["data"]["quality_price"]["SUBJ"]["status"] == "ok"


def test_multiple_history_endpoint(monkeypatch):
    from fastapi import HTTPException
    from app.backend.routes import analysis as routes
    qp._HISTORY_CACHE.clear()
    monkeypatch.setattr(qp, "_fmp_annual", lambda endpoint, symbol: ROWS)
    out = asyncio.run(routes.get_multiple_history("aapl", field="pe", current=26.0))
    assert out["ticker"] == "AAPL" and out["avg_5y"] == pytest.approx(20.0) and out["current"] == 26.0
    with pytest.raises(HTTPException) as e:
        asyncio.run(routes.get_multiple_history("AAPL", field="nope", current=None))
    assert e.value.status_code == 400
