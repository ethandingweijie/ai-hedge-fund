"""P1-4 guidance track record (src/memory/guidance_track.py): fixtures only, no network, no database."""
from __future__ import annotations

import json
from datetime import date
from types import SimpleNamespace

import pytest

from src.memory import guidance_track as gt

TODAY = date(2026, 12, 3)


def _block(fy, as_of, guidance, **extra):
    return {"fiscal_year_1": fy, "as_of": as_of, "guidance": guidance, **extra}


def _arch(run_id, run_at, block):
    return {"run_id": run_id, "run_at": run_at, "dcf_range": {"guidance_estimates": block}}


def _raw(rows):
    """{"FY2024": (period_end, revenue, operating_income, eps), ...} -> raw_financials."""
    return {k: {"period_end": pe, "revenue": rev, "operating_income": oi, "net_income": (oi or 0) * 0.8,
                "earnings_per_share": eps, "ebitda": (oi or 0) * 1.2} for k, (pe, rev, oi, eps) in rows.items()}


def _data(ticker="ZZCO", raw=None, block=None, ccy="USD", **extra):
    return {"tickers": [ticker], "raw_financials": raw or {}, "financial_statements": {"currency": ccy, "layout": "standard"},
            "dcf_range": {ticker: ({"guidance_estimates": block} if block else {})}, **extra}


RAW = _raw({"FY2023": ("2023-12-31", 80e9, 16e9, 2.0), "FY2024": ("2024-12-31", 100e9, 20e9, 2.5),
            "FY2025": ("2025-12-31", 112e9, 23e9, 3.1)})


def _no_network(*a, **k):
    raise AssertionError("a report read made an FMP call")


@pytest.fixture(autouse=True)
def _reads_never_fetch(monkeypatch):
    monkeypatch.setattr(gt, "_default_annuals", _no_network)
    monkeypatch.setattr("src.tools.api.search_line_items", _no_network)


def _build(archive=(), tdnet=(), filed=(), data=None, stored=(), **kw):
    return gt.build_guidance_track("ZZCO", data=data if data is not None else _data(raw=RAW), today=TODAY,
                                   archive_rows_fn=lambda t: list(archive), tdnet_rows_fn=lambda t: list(tdnet),
                                   filed_records_fn=lambda t: list(filed), stored_actuals_fn=lambda t: list(stored), **kw)


def test_range_midpoint_currency_scale_and_track_line():
    arch = [_arch("r1", "2025-03-01T10:00:00", _block("FY2025", "2025-02-10", {
        "revenue": {"low": 105, "high": 115, "currency": "USD", "scale": "bn"},
        "revenue_growth": {"low": 0.05, "mid": 0.10, "high": 0.15}, "source": "Q4 call, 2025-02-10"})),
            _arch("r0", "2024-03-01T10:00:00", _block("FY2024", "2024-02-01", {
                "revenue": {"low": 101, "mid": 102, "high": 103, "currency": "USD", "scale": "bn"}, "source": "call"}))]
    out = _build(arch)
    assert [p["period"] for p in out["periods"]] == ["FY2025", "FY2024"]
    p25 = out["periods"][0]
    rev = next(r for r in p25["rows"] if r["metric"] == "revenue")
    assert rev["guided"] == {"low": 105e9, "mid": 110e9, "high": 115e9}      # scale applied, range kept, midpoint
    assert rev["actual"] == 112e9 and rev["vs_guide"] == pytest.approx(112 / 110 - 1)
    assert rev["met"] is True and rev["currency"] == "USD" and rev["vs_unit"] == "pct"
    assert rev["guide_source_kind"] == "research" and rev["actual_source"] == "FMP statements (report)"
    g = next(r for r in p25["rows"] if r["metric"] == "revenue_growth")
    assert g["actual"] == pytest.approx(0.12) and g["vs_guide"] == pytest.approx(0.02) and g["vs_unit"] == "pts"
    assert p25["primary_metric"] == "revenue" and p25["met"] is True
    p24 = out["periods"][1]
    assert p24["met"] is False and p24["primary_vs_guide_pct"] == pytest.approx(100 / 102 - 1)
    assert out["tracked_periods"] == 2 and out["met_periods"] == 1
    avg = ((112 / 110 - 1) + (100 / 102 - 1)) / 2
    assert out["avg_vs_guide_pct"] == pytest.approx(avg)
    assert out["summary"] == f"Results at or above guidance in 1 of 2 tracked years; on average {avg * 100:+.1f}% against the guided midpoint."


def test_revisions_use_the_last_guide_before_results():
    rev = lambda lo, hi: {"revenue": {"low": lo, "high": hi, "currency": "USD", "scale": "bn"}, "source": "s"}
    arch = [_arch("a", "2025-02-15", _block("FY2025", "2025-02-10", rev(95, 105))),
            _arch("b", "2025-08-20", _block("FY2025", "2025-08-01", rev(108, 112))),        # raised: the one used
            _arch("c", "2026-03-01", _block("FY2025", "2026-02-25", rev(111, 113)))]        # after results: never used
    out = _build(arch)
    row = next(r for r in out["periods"][0]["rows"] if r["metric"] == "revenue")
    assert row["given"] == "2025-08-01" and row["guided"]["mid"] == 110e9
    assert row["revised"] is True and row["guides_recorded"] == 2
    assert out["omitted"].get("guide given after the results") == 1


def test_a_guide_first_recorded_after_the_results_is_a_look_back_not_a_record():
    # a run made in Nov 2026 that quotes guidance dated Feb 2025 for FY2025: not history kept at the time
    arch = [_arch("late", "2026-11-26", _block("FY2025", "2025-02-10", {
        "revenue": {"low": 105, "high": 115, "currency": "USD", "scale": "bn"}}))]
    out = _build(arch)
    assert out["tracked_periods"] == 0 and out["summary"] == "No guidance track record yet."
    assert out["omitted"] == {"guide first recorded after the results": 1}
    # the same guide recorded once BEFORE the results survives the duplicate recorded later
    arch.append(_arch("early", "2025-03-01", _block("FY2025", "2025-02-10", {
        "revenue": {"low": 105, "high": 115, "currency": "USD", "scale": "bn"}})))
    assert _build(arch)["tracked_periods"] == 1


def test_missing_periods_are_omitted_and_future_years_await_results():
    arch = [_arch("x", "2022-03-01", _block("FY2022", "2022-02-01", {"revenue": {"mid": 70, "currency": "USD", "scale": "bn"}})),
            _arch("y", "2026-03-01", _block("FY2026", "2026-02-01", {"revenue": {"mid": 125, "currency": "USD", "scale": "bn"}}))]
    out = _build(arch)
    assert out["periods"] == [] and out["awaiting_results"] == [2026]
    assert out["omitted"] == {"no reported figure": 1}


def test_currency_scale_and_adjusted_eps_are_never_compared():
    arch = [_arch("r", "2025-03-01", _block("FY2025", "2025-02-10", {
        "revenue": {"mid": 800, "currency": "CNY", "scale": "bn"},             # another currency
        "eps": {"low": 3.5, "high": 3.7, "currency": "USD", "eps_basis": "adjusted"},
        "operating_income": {"mid": 6, "currency": "USD", "scale": "bn"},      # a quarter read as the year
    }))]
    out = _build(arch)
    assert out["periods"] == []
    assert out["omitted"] == {"currency differs from the reported figures": 1,
                              "adjusted EPS guided (reported EPS is GAAP)": 1, "scale or period mismatch": 1}
    arch2 = [_arch("r", "2025-03-01", _block("FY2025", "2025-02-10", {"eps": {"low": 3.0, "high": 3.2, "eps_basis": "GAAP"}}))]
    row = _build(arch2)["periods"][0]["rows"][0]
    assert row["metric"] == "eps" and row["met"] is True and row["vs_guide"] == pytest.approx(3.1 / 3.1 - 1)


def test_filed_tdnet_forecasts_with_revision_matched_to_filed_actuals():
    tdnet = [  # full-year forecasts for the year ending 2026-03-31, in yen (full units); the November revision wins
        {"fy_end": "2026-03-31", "filing_date": "2025-05-12", "revenue": {"low": 46e12, "mid": 46e12, "high": 46e12},
         "operating_income": {"low": 3.0e12, "mid": 3.0e12, "high": 3.0e12}, "eps": {"low": 200, "mid": 200, "high": 200},
         "currency": "JPY", "source": "決算短信 forecast (TDnet), 2025-05-12"},
        {"fy_end": "2026-03-31", "filing_date": "2025-11-05", "revenue": {"low": 48e12, "mid": 48e12, "high": 48e12},
         "operating_income": {"low": 3.4e12, "mid": 3.4e12, "high": 3.4e12}, "currency": "JPY", "revised": True,
         "source": "決算短信 forecast (TDnet), 2025-11-05"},
        {"fy_end": "2027-03-31", "filing_date": "2026-05-08", "revenue": {"low": 50e12, "mid": 50e12, "high": 50e12},
         "currency": "JPY", "source": "決算短信 forecast (TDnet), 2026-05-08"},           # this year: awaiting
    ]
    filed = [{"source": "tdnet_summary", "currency": "JPY", "filed": "2026-05-08", "form": "決算短信 (full year)",
              "facts": {"revenue": [{"value": 49.0e12, "period_end": "2026-03-31", "months": 12}],
                        "operating_income": [{"value": 3.2e12, "period_end": "2026-03-31", "months": 12}],
                        "eps": [{"value": 190.0, "period_end": "2026-03-31", "months": 12},
                                {"value": 95.0, "period_end": "2025-09-30", "months": 6}]}}]
    data = _data("ZZCO", raw={}, ccy="JPY")
    out = _build(tdnet=tdnet, filed=filed, data=data)
    assert len(out["periods"]) == 1 and out["awaiting_results"] == [2027]
    p = out["periods"][0]
    assert p["period"] == "FY2026" and p["results_date"] == "2026-05-08" and p["results_date_estimated"] is False
    rows = {r["metric"]: r for r in p["rows"]}
    assert rows["revenue"]["guided"]["mid"] == 48e12 and rows["revenue"]["given"] == "2025-11-05"
    assert rows["revenue"]["revised"] is True and rows["revenue"]["guide_source_kind"] == "filed"
    assert rows["revenue"]["currency"] == "JPY" and rows["revenue"]["actual_source"].startswith("TDnet filing")
    assert rows["operating_income"]["met"] is False
    assert rows["eps"]["guided"]["mid"] == 200 and rows["eps"]["actual"] == 190.0   # only the May guide had EPS
    assert p["primary_metric"] == "revenue" and p["met"] is True


def test_filed_actuals_win_over_the_statements():
    arch = [_arch("r", "2025-03-01", _block("FY2025", "2025-02-10", {"revenue": {"mid": 110, "currency": "USD", "scale": "bn"}}))]
    filed = [{"source": "sec_companyfacts", "currency": "USD", "form": "10-K",
              "facts": {"revenue": [{"value": 111e9, "period_end": "2025-12-31", "months": 12, "filed": "2026-02-03", "form": "10-K"}]}}]
    p = _build(arch, filed=filed)["periods"][0]
    row = p["rows"][0]
    assert row["actual"] == 111e9 and row["actual_source"] == "SEC filing 10-K" and p["results_date"] == "2026-02-03"


def test_banks_keep_only_eps_and_net_income():
    arch = [_arch("r", "2025-03-01", _block("FY2025", "2025-02-10", {
        "revenue": {"mid": 110, "currency": "USD", "scale": "bn"}, "eps": {"mid": 3.0, "currency": "USD", "eps_basis": "reported"}}))]
    data = _data(raw=RAW)
    data["financial_statements"]["layout"] = "bank"
    out = _build(arch, data=data)
    assert out["family"] == "bank" and [r["metric"] for r in out["periods"][0]["rows"]] == ["eps"]
    out2 = _build([_arch("r", "2025-03-01", _block("FY2025", "2025-02-10", {"revenue": {"mid": 110, "scale": "bn"}}))], data=data)
    assert out2["summary"] == "No guidance track record yet." and out2["guides_recorded"] == 0


def test_the_reports_own_guide_counts_and_dated_raw_keys_are_read():
    raw = {"FY2025 (ending 2026-01-25)": {"revenue": 112e9, "earnings_per_share": 3.1},
           "FY2024 (ending 2025-01-26)": {"revenue": 100e9}}
    block = _block("FY2025", "2025-03-01", {"revenue": {"mid": 110, "currency": "USD", "scale": "bn"}})
    data = _data(raw=raw, block=block)
    out = gt.build_guidance_track("ZZCO", data=data, run_at="2025-03-05T09:00:00", today=TODAY,
                                  archive_rows_fn=lambda t: [], tdnet_rows_fn=lambda t: [], filed_records_fn=lambda t: [],
                                  stored_actuals_fn=lambda t: [])
    assert out["periods"][0]["period_end"] == "2026-01-25" and out["periods"][0]["rows"][0]["vs_guide"] == pytest.approx(112 / 110 - 1)


def test_stored_actuals_fill_a_year_the_report_predates_without_a_fetch():
    arch = [_arch("r", "2025-03-01", _block("FY2025", "2025-02-10", {"revenue": {"mid": 110, "currency": "USD", "scale": "bn"}}))]
    old_raw = _raw({"FY2024": ("2024-12-31", 100e9, 20e9, 2.5)})
    stored = [{"label_year": None, "period_end": date(2025, 12, 31), "values": {"revenue": 108e9}, "source": "FMP statements",
               "currency": "USD", "filed_at": None}]
    row = _build(arch, data=_data(raw=old_raw), stored=stored)["periods"][0]["rows"][0]
    assert row["actual"] == 108e9 and row["actual_source"] == "FMP statements"
    # nothing stored yet: omitted, and still no fetch on the read path (the autouse fixture raises on any call)
    assert _build(arch, data=_data(raw=old_raw))["omitted"] == {"no reported figure": 1}


def _sqlite(monkeypatch, tmp_path):
    from src.data import db
    monkeypatch.setenv("RUN_ARCHIVE_PATH", str(tmp_path / "gt.db"))
    monkeypatch.setattr(db, "is_postgres", lambda: False)
    monkeypatch.setattr(gt, "_act_ready_key", None)


def test_nightly_pass_fills_the_table_honours_the_cap_and_reads_use_it(monkeypatch, tmp_path):
    _sqlite(monkeypatch, tmp_path)
    monkeypatch.setenv("GUIDANCE_TRACK", "on")
    used = {"financials_used": {"rows": [{"period": "2024-12-31", "revenue": 100e9}]}}
    arch = {t: [{"run_id": "r", "run_at": "2025-03-01", "dcf_range": {**used, "guidance_estimates": _block(
        "FY2025", "2025-02-10", {"revenue": {"mid": 110, "currency": "USD", "scale": "bn"}})}}] for t in ("AAA", "BBB", "CCC")}
    arch["DDD"] = [{"run_id": "d", "run_at": "2026-11-01", "dcf_range": {**used, "guidance_estimates": _block(
        "FY2026", "2026-02-10", {"revenue": {"mid": 130, "currency": "USD", "scale": "bn"}})}}]   # year not ended
    calls = []

    def annuals(t, end):
        calls.append(t)
        return [{"period_end": date(2025, 12, 31), "values": {"revenue": 111e9, "eps": 3.0}, "currency": "USD",
                 "source": "FMP statements"},
                {"period_end": date(2024, 12, 31), "values": {"revenue": 100e9}, "currency": "USD", "source": "FMP statements"}]
    kw = dict(today=TODAY, tickers_fn=lambda: ["AAA", "BBB", "CCC", "DDD"], archive_rows_fn=lambda t: arch[t],
              tdnet_rows_fn=lambda t: [], filed_records_fn=lambda t: [], annuals_fn=annuals)
    rep1 = gt.fill_pending_actuals(max_tickers=2, **kw)
    assert calls == ["AAA", "BBB"] and rep1["pending"] == 3 and rep1["fetched"] == 2 and rep1["capped"] == 1
    assert rep1["rows_written"] == 6
    got = gt.stored_actual_rows("AAA")
    assert {r["period_end"]: r["values"] for r in got}[date(2025, 12, 31)] == {"revenue": 111e9, "eps": 3.0}
    # the next pass: AAA and BBB are filled (no longer pending), CCC is fetched; DDD's year has not ended
    rep2 = gt.fill_pending_actuals(max_tickers=2, **kw)
    assert calls == ["AAA", "BBB", "CCC"] and rep2["pending"] == 1 and rep2["capped"] == 0
    # a report on AAA that predates FY2025 now reads the stored figure, no fetch
    out = gt.build_guidance_track("AAA", data=_data("AAA", raw=_raw({"FY2024": ("2024-12-31", 100e9, 20e9, 2.5)})),
                                  today=TODAY, archive_rows_fn=lambda t: arch[t], tdnet_rows_fn=lambda t: [],
                                  filed_records_fn=lambda t: [])
    row = out["periods"][0]["rows"][0]
    assert row["actual"] == 111e9 and row["guided"]["mid"] == 110e9
    # dry run writes nothing; off does nothing
    assert gt.fill_pending_actuals(write=False, max_tickers=5, **{**kw, "tickers_fn": lambda: ["DDD"]})["rows_written"] == 0
    monkeypatch.setenv("GUIDANCE_TRACK", "off")
    assert gt.fill_pending_actuals(**kw)["disabled"] is True


def test_the_learning_sweep_runs_the_pass():
    import inspect
    from src.memory import learning_sweep
    assert "gt.fill_pending_actuals" in inspect.getsource(learning_sweep.run_daily)


def test_attach_on_read(monkeypatch):
    monkeypatch.setenv("GUIDANCE_TRACK", "on")
    monkeypatch.setattr(gt, "_default_archive_rows", lambda t: [_arch("r", "2025-03-01", _block("FY2025", "2025-02-10", {
        "revenue": {"mid": 110, "currency": "USD", "scale": "bn"}}))])
    monkeypatch.setattr(gt, "_default_tdnet_rows", lambda t: [])
    monkeypatch.setattr(gt, "_default_filed_records", lambda t: [])
    monkeypatch.setattr(gt, "stored_actual_rows", lambda t: [])
    payload = {"ticker": "ZZCO", "run_at": "2026-12-01T00:00:00", "data": _data(raw=RAW)}
    gt.attach_to_payload(payload, "2026-12-01T00:00:00", today=TODAY)
    tr = payload["data"]["guidance_track"]["ZZCO"]
    assert tr["tracked_periods"] == 1 and tr["periods"][0]["period"] == "FY2025"
    # cached per ticker per day: a second read does not query again
    monkeypatch.setattr(gt, "_default_archive_rows", lambda t: (_ for _ in ()).throw(AssertionError("re-queried")))
    gt.attach_to_payload(payload, "2026-12-01T00:00:00", today=TODAY)
    assert payload["data"]["guidance_track"]["ZZCO"]["tracked_periods"] == 1
    # off: left as stored; a broken payload never raises
    monkeypatch.setenv("GUIDANCE_TRACK", "off")
    p2 = {"data": _data(raw=RAW)}
    assert "guidance_track" not in gt.attach_to_payload(p2)["data"]
    monkeypatch.setenv("GUIDANCE_TRACK", "on")
    assert gt.attach_to_payload({"data": "nope"}) == {"data": "nope"}


def test_get_run_result_attaches_the_track(monkeypatch):
    from app.backend.services import analysis_service as svc
    monkeypatch.setenv("GUIDANCE_TRACK", "on")
    monkeypatch.setattr(gt, "_default_archive_rows", lambda t: [_arch("r", "2025-03-01", _block("FY2025", "2025-02-10", {
        "revenue": {"mid": 110, "currency": "USD", "scale": "bn"}}))])
    monkeypatch.setattr(gt, "_default_tdnet_rows", lambda t: [])
    monkeypatch.setattr(gt, "_default_filed_records", lambda t: [])
    monkeypatch.setattr(gt, "stored_actual_rows", lambda t: [])
    stored = {"ticker": "ZZCO", "data": _data(raw=RAW)}
    monkeypatch.setattr(svc, "_ensure_web_runs_table", lambda: None)
    monkeypatch.setattr(svc, "_fetch_one", lambda sql, params=None: {"full_result_json": json.dumps(stored), "user_id": None,
                                                                     "run_at": "2026-12-01T00:00:00"})
    monkeypatch.setattr(svc, "_hydrate_financial_statements", lambda run_id, payload: None)
    from app.backend.services import estimate_override_service as eo
    monkeypatch.setattr(eo, "apply_saved", lambda run_id, payload: payload)
    out = svc.get_run_result("run-1")
    tr = out["data"]["guidance_track"]["ZZCO"]
    assert tr["tracked_periods"] == 1 and tr["summary"].startswith("Results at or above guidance in 1 of 1 tracked year")


def test_pdf_block_renders_the_latest_periods_and_skips_an_empty_track():
    from reportlab.lib.styles import ParagraphStyle, getSampleStyleSheet
    from src.utils import pdf_report
    styles = getSampleStyleSheet()
    styles.add(ParagraphStyle("RptSubsection", parent=styles["Normal"]))
    arch = [_arch("r", "2025-03-01", _block("FY2025", "2025-02-10", {
        "revenue": {"low": 105, "high": 115, "currency": "USD", "scale": "bn"}}))]
    flow = pdf_report._guidance_track_block_pdf(_build(arch), styles, 500.0)
    assert len(flow) == 4 and "Results at or above guidance in 1 of 1 tracked year" in flow[3].text
    assert pdf_report._guidance_track_block_pdf(_build([]), styles, 500.0) == []
    assert pdf_report._guidance_track_block_pdf(None, styles, 500.0) == []
