"""Valuation workbook export: institutional layout, colour code, live formulas.

Full numerical reconciliation (every Check = 0 after evaluating the formulas)
was verified on 14 golden fixtures and a live 09618.HK run with a formula
engine; these tests pin the structure that makes that reconciliation hold.
"""
import inspect
import io
import re

import pytest
from openpyxl import load_workbook

from src.agents.analysis import dcf_agent as d
from src.utils.valuation_workbook import build_workbook

BLUE, BLACK, GREEN = "FF0000FF", "FF000000", "FF008000"
ENGINE, GREY = "FF7030A0", "FF808080"   # audit 2026-11-25: engine output recorded in the run; reference value


def _dcf_trace(g=0.10, margin=0.20, wacc=0.09, tgr=0.03, nd=100.0, sh=10.0):
    sched = d._decayed_growth_schedule(g, "Hyper-Growth Platform")
    iv, pv_f, pv_t, rows = d._project_dcf(1_000.0, margin, g, 0.0, wacc, tgr, -0.05, nd, sh,
                                          growth_schedule=sched, margin_delta_absolute=0.0)
    # Owner, 2026-11-25: an engine that prices the value-driver terminal value records its inputs in the trace
    _vd = ({"terminal_nopat_ratio": None, "terminal_ronic_spread": 0.0}
           if "terminal_ronic_spread" in inspect.signature(d._project_dcf).parameters else {})
    return {"kind": "dcf", "value": iv, "revenue_base": 1_000.0, "fcf_margin_base": margin,
            "growth_base": g, "growth_schedule": sched, "margin_delta_absolute": 0.0, "wacc": wacc,
            "wacc_schedule": None, "tgr": tgr, "fcf_floor": -0.05, "net_debt": nd, "shares": sh,
            "pv_fcf_per_share": pv_f, "pv_tv_per_share": pv_t, "projection_rows": rows, **_vd}


def _run():
    legs = {
        "DCF": _dcf_trace(),
        "EV/EBITDA": {"kind": "ev_multiple", "metric": "EBITDA (TTM)", "metric_value": 200.0,
                      "multiple": 12.0, "multiple_parts": {"peer_multiple": 12.0, "scenario_band": 1.0,
                                                           "growth_premium": 1.0, "sbc_haircut": 1.0},
                      "ev": 2400.0, "net_debt": 100.0, "minority_interest": 0.0, "equity": 2300.0,
                      "shares": 10.0, "value": 230.0},
        "P/E": {"kind": "equity_multiple", "metric": "Net income (TTM)", "metric_value": 100.0,
                "shares": 10.0, "per_share_metric": 10.0, "multiple": 18.0,
                "multiple_parts": {"peer_multiple": 18.0, "scenario_band": 1.0, "growth_premium": 1.0,
                                   "sbc_pe_discount": 1.0}, "value": 180.0},
    }
    scen = {}
    for s in ("bear", "base", "bull"):
        dcf_v = legs["DCF"]["value"]
        iv = round(0.4 * dcf_v + 0.4 * 230.0 + 0.2 * 180.0, 2)
        scen[s] = {"intrinsic_value": iv, "leg_inputs": legs,
                   "method_iv_table": {"DCF": dcf_v, "EV/EBITDA": 230.0, "P/E": 180.0},
                   "effective_weights": [
                       {"method": "DCF", "value_key": "DCF", "bucket": "dcf", "weight": 0.4},
                       {"method": "EV/EBITDA", "value_key": "EV/EBITDA", "bucket": "multi", "weight": 0.4},
                       {"method": "P/E", "value_key": "P/E", "bucket": "multi", "weight": 0.2}],
                   "forward_flags": ["example flag"]}
    iv = scen["base"]["intrinsic_value"]
    dr = {**scen, "profile": "Test Profile", "anchor_method": "EV/EBITDA", "reported_currency": "USD",
          "wacc": 0.09,
          "wacc_build": {"wacc_base": 0.09, "wacc": 0.09, "insider_bps": 0.0, "research_risk_loading": 0.0,
                         "country_risk_premium": 0.0, "wacc_final": 0.09,
                         "base_breakdown": {"market": "US", "table": "US sector WACC (Damodaran)",
                                            "lookup": "Tech", "table_rate": 0.09, "crp_embedded": 0.0,
                                            "leverage": 0.2, "leverage_threshold": 1.5, "leverage_slope": 0.01,
                                            "leverage_premium_applies": True, "leverage_premium": 0.0,
                                            "leverage_cap": 0.04, "macro_regime": "neutral",
                                            "macro_overlay": 0.0, "cap_binding": False, "wacc": 0.09}},
          "pt_bridge": {"spot": 150.0, "capture": 0.35, "scenarios": {}, "cross_checks": {}},
          "12m_targets": {s: round(150.0 + 0.35 * (iv - 150.0), 2) for s in ("bear", "base", "bull")},
          "calibration_record": {"status": "passed"}, "multiples_used": {"fields": {}},
          "financials_used": {"currency": "USD", "rows": []}}
    return {"run_id": "r1", "run_at": "2026-09-19", "data": {
        "dcf_range": {"TEST": dr}, "end_date": "2026-09-19",
        "scenario_analysis": {"TEST": {"bear": {"probability": 0.25}, "base": {"probability": 0.5},
                                       "bull": {"probability": 0.25},
                                       "reconciliation": {"12m_price_target": 1.0}}}}}


def _statements(ticker, end_date):
    rows = []
    for y, rev in ((2022, 800.0), (2023, 900.0), (2024, 1000.0)):
        rows.append({"period": f"{y}-12-31", "revenue": rev * 1e6, "cost_of_revenue": rev * 0.4e6,
                     "operating_expense": rev * 0.3e6, "other_income_expense": -10e6,
                     "pretax_income": (rev * 0.3 - 10) * 1e6, "income_tax_expense": 20e6,
                     "net_income": (rev * 0.3 - 30) * 1e6, "shares_outstanding": 10e6,
                     "operating_cash_flow": 250e6, "capital_expenditure": -50e6})
    return {"rows": rows, "currency": "USD", "beta": 1.1,
            "estimates": [{"period_end": "2025-12-31", "revenue_avg": 1100e6, "ebitda_avg": 300e6,
                           "ebit_avg": 250e6, "net_income_avg": 200e6, "eps_avg": 20.0,
                           "analyst_count_revenue": 10}]}


def _engine(wb, v):
    """CFA review 2026-12 round 2: an engine figure lives on the Engine reference values tab; the cell that compares
    against it links there. Resolve the link to the recorded value."""
    m = re.match(r"^='Engine reference values'!\$([A-Z]+)\$(\d+)$", str(v)) if isinstance(v, str) else None
    return wb["Engine reference values"][f"{m.group(1)}{m.group(2)}"].value if m else v


@pytest.fixture(scope="module")
def wb():
    blob = build_workbook(_run(), "TEST", load_statements=_statements)
    return load_workbook(io.BytesIO(blob))


def test_tab_architecture(wb):
    assert wb.sheetnames[:7] == ["Cover", "Summary", "Checks", "Assumptions", "IS", "BS", "CFS"]
    for tab in ("WACC", "DCF", "Multiples", "Comps", "Blend", "Target", "Backtest", "Data Gaps"):
        assert tab in wb.sheetnames


def test_cover_has_a_linked_table_of_contents(wb):
    links = [c.hyperlink.location if c.hyperlink and c.hyperlink.location else (c.hyperlink.target if c.hyperlink else None)
             for row in wb["Cover"].iter_rows() for c in row if c.hyperlink]
    assert len(links) >= 10


def test_colour_code_follows_cell_content(wb):
    seen = {"input": 0, "formula": 0, "link": 0}
    for ws in wb.worksheets:
        for row in ws.iter_rows():
            for c in row:
                v, color = c.value, (c.font.color.rgb if c.font and c.font.color else None)
                if isinstance(v, str) and v.startswith("="):
                    want = GREEN if "!" in v else BLACK
                    assert color == want, (ws.title, c.coordinate, v, color)
                    seen["link" if want == GREEN else "formula"] += 1
                elif isinstance(v, (int, float)) and not isinstance(v, bool):
                    # a constant is an input (blue), an engine output recorded in the run (purple) or a reference
                    # value no formula reads (grey) -- never black
                    assert color in (BLUE, ENGINE, GREY), (ws.title, c.coordinate, v, color)
                    seen["input"] += color == BLUE
    assert all(n > 0 for n in seen.values()), seen


_ALLOWED_LITERALS = {"0", "1", "2", "4", "12"}   # structural: 1+g, EDATE months, ROUND digits


def test_formulas_carry_no_hardcoded_drivers(wb):
    for ws in wb.worksheets:
        for row in ws.iter_rows():
            for c in row:
                v = c.value
                if not (isinstance(v, str) and v.startswith("=")):
                    continue
                body = re.sub(r"'[^']*'!\$?[A-Z]+\$?\d+|\$?[A-Z]{1,3}\$?\d+", "", v)   # drop refs
                body = re.sub(r'"[^"]*"', "", body)                                      # drop strings
                body = re.sub(r"DATE\(\d+,\d+,\d+\)", "", body)                          # period headers
                nums = re.findall(r"(?<![A-Za-z_])\d+(?:\.\d+)?", body)
                bad = [n for n in nums if n not in _ALLOWED_LITERALS]
                assert not bad, (ws.title, c.coordinate, v, bad)


def test_divisions_are_error_trapped(wb):
    for ws in wb.worksheets:
        for row in ws.iter_rows():
            for c in row:
                v = c.value
                if isinstance(v, str) and v.startswith("=") and "/" in v:
                    assert "IFERROR" in v or v.count("/") == 0, (ws.title, c.coordinate, v)


def test_period_headers_are_date_formulas(wb):
    hdr = [c.value for c in wb["IS"][4] if c.value]
    assert any(isinstance(v, str) and v.startswith("=DATE(") for v in hdr)
    assert any(isinstance(v, str) and v.startswith("=EDATE(") for v in hdr)


def test_dcf_uses_the_engine_arithmetic_and_reconciles_to_its_value(wb):
    ws = wb["DCF"]
    labels = {ws.cell(row=r, column=1).value: r for r in range(1, ws.max_row + 1)}
    r = labels["Intrinsic value per share"]
    assert "IFERROR" in ws.cell(row=r, column=2).value
    assert _engine(wb, ws.cell(row=labels["Engine value"], column=2).value) == pytest.approx(
        _run()["data"]["dcf_range"]["TEST"]["base"]["leg_inputs"]["DCF"]["value"])


def test_blend_links_every_leg_to_the_tab_that_rebuilds_it(wb):
    ws = wb["Blend"]
    refs = [ws.cell(row=r, column=5).value for r in range(1, ws.max_row + 1)
            if isinstance(ws.cell(row=r, column=5).value, str)
            and ws.cell(row=r, column=5).value.startswith("='")]
    assert any("'DCF'!" in x for x in refs) and any("'Multiples'!" in x for x in refs)


def test_consensus_forecast_and_dcf_revenue_sit_side_by_side(wb):
    ws = wb["IS"]
    text = [ws.cell(row=r, column=1).value or "" for r in range(1, ws.max_row + 1)]
    assert any("FMP analyst consensus" in t for t in text)
    assert any("Revenue (DCF base" in t for t in text)
    assert any("Variance vs consensus" in t for t in text)


def test_data_gaps_lists_structural_and_detected_gaps(wb):
    ws = wb["Data Gaps"]
    rows = [ws.cell(row=r, column=2).value or "" for r in range(5, ws.max_row + 1)]
    assert any("balance-sheet or cash-flow forecast" in x for x in rows)
    assert any("missing" in x for x in rows)          # the synthetic statements omit lines


# ── DCF-family legs (DCF (FCF+), DCF (5-yr), DCF (LTG), Rev DCF, ...) ───────
# A production 02020.HK export carried DCF (FCF+) at 40%+ weight as a rounded
# hardcode, so Blend missed the engine IV by a cent and Data Gaps said nothing.

def _run_with(extra_legs, weights):
    run = _run()
    for s in ("bear", "base", "bull"):
        sc = run["data"]["dcf_range"]["TEST"][s]
        sc["leg_inputs"] = {**sc["leg_inputs"], **extra_legs}
        sc["method_iv_table"] = {**sc["method_iv_table"],
                                 **{k: round(v["value"], 2) for k, v in extra_legs.items()}}
        sc["effective_weights"] = weights
        sc["intrinsic_value"] = round(sum(w["weight"] * sc["leg_inputs"][w["value_key"]]["value"]
                                          for w in weights), 2)
    return run


def _blend_leg_formula(wb, key):
    ws = wb["Blend"]
    return next(ws.cell(row=r, column=5).value for r in range(1, ws.max_row + 1)
                if ws.cell(row=r, column=2).value == key)


def test_dcf_variant_with_the_core_projection_links_to_the_core_block():
    same = {**_dcf_trace(), "fcf_margin_base": round(0.20, 8)}      # 8 d.p. trace = same projection
    wts = [{"method": "DCF (FCF+)", "value_key": "DCF (FCF+)", "bucket": "dcf", "weight": 0.6},
           {"method": "P/E", "value_key": "P/E", "bucket": "multi", "weight": 0.4}]
    wb = load_workbook(io.BytesIO(build_workbook(_run_with({"DCF (FCF+)": same}, wts), "TEST")))
    f = _blend_leg_formula(wb, "DCF (FCF+)")
    assert isinstance(f, str) and f.startswith("='DCF'!")
    labels = [wb["DCF"].cell(row=r, column=1).value or "" for r in range(1, wb["DCF"].max_row + 1)]
    assert not any("DCF (FCF+)" in x for x in labels)               # no duplicate block


def test_dcf_variant_that_projects_differently_gets_its_own_block_and_drivers():
    five = _dcf_trace(g=0.05, wacc=0.10)
    five["projection_rows"] = five["projection_rows"][:5]
    wts = [{"method": "DCF (5-yr)", "value_key": "DCF (5-yr)", "bucket": "dcf", "weight": 0.6},
           {"method": "P/E", "value_key": "P/E", "bucket": "multi", "weight": 0.4}]
    wb = load_workbook(io.BytesIO(build_workbook(_run_with({"DCF (5-yr)": five}, wts), "TEST")))
    ws = wb["DCF"]
    labels = {ws.cell(row=r, column=1).value: r for r in range(1, ws.max_row + 1)}
    assert any("DCF (5-yr)" in (x or "") for x in labels)
    f = _blend_leg_formula(wb, "DCF (5-yr)")
    assert isinstance(f, str) and f.startswith("='DCF'!")
    a = [wb["Assumptions"].cell(row=r, column=1).value or "" for r in range(1, wb["Assumptions"].max_row + 1)]
    assert any("DCF-family leg: DCF (5-yr)" in x for x in a)


def test_leg_without_a_formula_carries_the_unrounded_engine_value_and_is_flagged():
    odd = {"kind": "rule_of_thumb", "value": 123.456789}
    wts = [{"method": "Odd", "value_key": "Odd", "bucket": "multi", "weight": 0.5},
           {"method": "P/E", "value_key": "P/E", "bucket": "multi", "weight": 0.5}]
    wb = load_workbook(io.BytesIO(build_workbook(_run_with({"Odd": odd}, wts), "TEST")))
    ref = _blend_leg_formula(wb, "Odd")                               # ='Multiples'!$P$n
    sheet, cell = ref[1:].split("!")
    assert _engine(wb, wb[sheet.strip("'")][cell.replace("$", "")].value) == pytest.approx(123.456789)
    gaps = [wb["Data Gaps"].cell(row=r, column=2).value or "" for r in range(5, wb["Data Gaps"].max_row + 1)]
    assert any("No metric x multiple form: Odd" in x for x in gaps)


def test_blend_leg_no_tab_carries_is_unrounded_and_flagged():
    run = _run()
    for s in ("bear", "base", "bull"):
        sc = run["data"]["dcf_range"]["TEST"][s]
        sc["effective_weights"] = sc["effective_weights"] + [
            {"method": "Ghost", "value_key": "Ghost", "bucket": "multi", "weight": 0.0}]
        sc["leg_inputs"] = {**sc["leg_inputs"], "Ghost": {"kind": "dcf", "value": 77.123456}}   # no projection rows
    wb = load_workbook(io.BytesIO(build_workbook(run, "TEST")))
    assert _engine(wb, _blend_leg_formula(wb, "Ghost")) == pytest.approx(77.123456)
    gaps = [wb["Data Gaps"].cell(row=r, column=2).value or "" for r in range(5, wb["Data Gaps"].max_row + 1)]
    assert any("Blend legs not rebuilt by any tab: Ghost" in x for x in gaps)
