"""Three-statement forecast FY+1E..FY+5E on the valuation agent's estimates (owner, 2026-10-03), the
owner's flow (IS -> schedules -> CF -> BS) and the reconciliation suite that gates the output."""
import copy
import importlib.util
import io
from pathlib import Path

import pytest
from openpyxl import load_workbook

_wspec = importlib.util.spec_from_file_location("_wbt", Path(__file__).resolve().parent / "test_valuation_workbook.py")
_wbt = importlib.util.module_from_spec(_wspec)
_wspec.loader.exec_module(_wbt)

from src.agents.analysis import guidance_forecast as gf
from src.agents.analysis import three_statement as ts

_spec = importlib.util.spec_from_file_location("_gft", Path(__file__).resolve().parent / "test_guidance_forecast.py")
_gft = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(_gft)
_spec2 = importlib.util.spec_from_file_location("_eot", Path(__file__).resolve().parent / "test_estimate_overrides.py")
_eot = importlib.util.module_from_spec(_spec2)
_spec2.loader.exec_module(_eot)

RAW = {
    "FY2024": {"revenue": 38e9, "cost_of_revenue": 32e9, "gross_profit": 6e9, "operating_income": 1.9e9, "pretax_income": 1.79e9, "income_tax_expense": 0.49e9, "net_income": 1.3e9,
               "interest_expense": 110e6, "interest_income": 40e6, "depreciation_and_amortization": 190e6, "capital_expenditure": -140e6, "stock_based_compensation": 60e6,
               "dividends_and_distributions": 0.0, "share_buyback": -600e6, "shares_outstanding": 56e6, "cash_and_equivalents": 4.0e9, "short_term_investments": 0.5e9,
               "accounts_receivable": 2.9e9, "inventory": 0.0, "current_assets": 9.0e9, "property_plant_equipment": 1.2e9, "goodwill": 1.6e9, "intangible_assets": 0.3e9,
               "total_assets": 14.0e9, "accounts_payable": 1.0e9, "short_term_debt": 0.4e9, "current_liabilities": 7.0e9, "long_term_debt": 2.0e9, "total_liabilities": 9.6e9,
               "shareholders_equity": 4.3e9, "minority_interest": 0.1e9, "retained_earnings": 3.6e9},
    "FY2025": {"revenue": 42e9, "cost_of_revenue": 35.5e9, "gross_profit": 6.5e9, "operating_income": 1.2e9, "pretax_income": 1.08e9, "income_tax_expense": 0.33e9, "net_income": 0.75e9,
               "interest_expense": 120e6, "interest_income": 45e6, "depreciation_and_amortization": 200e6, "capital_expenditure": -150e6, "stock_based_compensation": 70e6,
               "dividends_and_distributions": 0.0, "share_buyback": -700e6, "shares_outstanding": 52e6, "cash_and_equivalents": 4.2e9, "short_term_investments": 0.5e9,
               "accounts_receivable": 3.1e9, "inventory": 0.0, "current_assets": 9.6e9, "property_plant_equipment": 1.15e9, "goodwill": 1.6e9, "intangible_assets": 0.25e9,
               "total_assets": 14.5e9, "accounts_payable": 1.1e9, "short_term_debt": 0.4e9, "current_liabilities": 7.4e9, "long_term_debt": 2.0e9, "total_liabilities": 10.0e9,
               "shareholders_equity": 4.4e9, "minority_interest": 0.1e9, "retained_earnings": 3.7e9},
}


def _fc():
    return gf.build_forecast(_gft._BLOCK, scenario="base", series=_gft._SERIES, profile_name="Managed Care", sector="Healthcare",
                             wacc=0.08, tgr=0.025, shares=52e6, net_debt=1e9, spot=190.0, peer_ev_ebitda=9.0, market_growth=0.04)


def test_the_opening_sheet_is_the_latest_audited_year_with_residual_other_lines():
    op = ts.opening_from_raw(RAW)
    assert op["fy_label"] == "FY2025" and op["fiscal_year"] == 2025 and op["cash"] == 4.2e9
    assert op["other_current_assets"] == pytest.approx(9.6e9 - 4.2e9 - 0.5e9 - 3.1e9)
    assert op["goodwill_intangibles"] == pytest.approx(1.85e9) and op["other_noncurrent_assets"] == pytest.approx(14.5e9 - 9.6e9 - 1.15e9 - 1.85e9)
    assert op["balance_gap_as_filed"] == pytest.approx(0.0)


def test_assumptions_come_from_history_with_their_source_named():
    a = ts.assumptions_from_history(RAW, spot=190.0)
    assert a["gross_margin"]["source"] == "history" and a["gross_margin"]["value"] == pytest.approx(((6e9 / 38e9) + (6.5e9 / 42e9)) / 2)
    assert a["interest_rate"]["value"] == pytest.approx((110e6 / 2.4e9 + 120e6 / 2.4e9) / 2) and a["payout_ratio"]["value"] == 0.0
    assert a["buyback_annual"]["value"] == pytest.approx(650e6) and a["receivable_days"]["value"] == pytest.approx(3.1e9 / 42e9 * 365)
    assert a["inventory_days"]["value"] == 0.0 and a["buyback_price"]["value"] == 190.0 and a["min_cash"]["value"] == 4.2e9
    cov = ts.coverage(_fc(), ts.opening_from_raw(RAW), a)
    assert all(c["status"] == "from the agent's forecast" for c in cov[:7]) and any(c["assumption"] == "opening balance sheet" for c in cov)


def test_the_statements_follow_the_flow_balance_and_pass_the_suite():
    fc = _fc()
    out = ts.build(fc, ts.opening_from_raw(RAW), ts.assumptions_from_history(RAW, spot=190.0))
    assert out["fy_labels"] == ["FY2026E", "FY2027E", "FY2028E", "FY2029E", "FY2030E"]
    assert out["flow"][0].startswith("Income statement") and out["flow"][-1].startswith("Balance sheet")
    IS, SCH, CF, BS = out["income"], out["schedules"], out["cashflow"], out["balance"]
    assert IS["revenue"][0] == pytest.approx(fc["rows"][0]["revenue"]) and IS["ebit"][1] == pytest.approx(fc["rows"][1]["ebit"])
    # schedules: PP&E rolls with capex and D&A; debt is held; interest is on opening debt
    assert SCH["ppe_close"][0] == pytest.approx(1.15e9 + fc["rows"][0]["capex"] - fc["rows"][0]["da"])
    assert SCH["debt_open"][0] == pytest.approx(2.4e9) and SCH["debt_interest"][0] == pytest.approx(2.4e9 * ts.assumptions_from_history(RAW)["interest_rate"]["value"])
    # cash flow: CFO = NI + D&A + SBC - working capital; FCF = CFO - capex
    assert CF["cfo"][0] == pytest.approx(CF["net_income"][0] + CF["da"][0] + CF["sbc"][0] + CF["change_nwc"][0] + CF["minority"][0])
    assert CF["fcf"][0] == pytest.approx(CF["cfo"][0] + CF["capex"][0])
    # balance sheet: balances every year; cash = opening + net change; retained earnings roll
    assert all(abs(g) < 0.01 for g in BS["balance_check"])
    assert BS["cash"][0] == pytest.approx(4.2e9 + CF["net_change_cash"][0]) and BS["cash"][1] == pytest.approx(BS["cash"][0] + CF["net_change_cash"][1])
    assert BS["retained_earnings"][0] == pytest.approx(3.7e9 + IS["net_income"][0] + CF["dividends"][0])
    assert BS["equity"][0] == pytest.approx(BS["retained_earnings"][0] + BS["other_equity"][0])
    rc = out["reconciliation"]
    assert rc["ok"] and len(rc["assertions"]) == 25 and {r["id"] for r in rc["assertions"]} == {1, 2, 3, 4, 5}
    # buybacks retire shares at the held price; the suite's NWC identity holds against the named and other lines
    assert IS["shares"][0] == pytest.approx(52e6 - (-CF["buybacks"][0]) / 190.0)
    assert len(out["checks"]) == 5


def test_a_filed_balance_gap_fails_assertion_one_and_withholds_the_statements():
    raw = copy.deepcopy(RAW)
    raw["FY2025"]["total_assets"] = 15.0e9                            # the filing does not balance by 0.5bn
    out = ts.build(_fc(), ts.opening_from_raw(raw), ts.assumptions_from_history(raw, spot=190.0))
    assert out["skipped"].startswith("RECONCILIATION FAILED") and out["fy_labels"] is None
    assert out["reconciliation"]["ok"] is False and all(f["id"] == 1 for f in out["reconciliation"]["failures"])
    assert "sign conventions" in out["skipped"]


def test_the_revolver_holds_the_minimum_cash_and_is_booked_as_short_term_debt():
    raw = copy.deepcopy(RAW)
    raw["FY2025"]["cash_and_equivalents"] = 0.3e9                     # thin cash, heavy buyback history
    raw["FY2025"]["current_assets"] = 5.7e9
    raw["FY2025"]["total_assets"] = 10.6e9
    raw["FY2025"]["shareholders_equity"] = 0.5e9
    raw["FY2025"]["retained_earnings"] = -0.2e9
    a = ts.assumptions_from_history(raw, spot=190.0)
    a["payout_ratio"]["value"] = 1.4                                   # pay out more than earned
    out = ts.build(_fc(), ts.opening_from_raw(raw), a)
    assert out["reconciliation"]["ok"]
    draws = [c["revolver_draw"] for c in out["checks"]]
    assert any(d > 0 for d in draws) and all(abs(c - 0.3e9) < 1.0 or c > 0.3e9 for c in out["balance"]["cash"])
    assert any("revolver" in n.lower() for n in out["notes"])


def _payload_with_statements():
    p = _eot._payload()
    dr = p["data"]["dcf_range"]["MOH"]
    ctx = dr["forecast_context"]
    ctx["opening_balance_sheet"] = ts.opening_from_raw(RAW)
    ctx["statement_assumptions"] = ts.assumptions_from_history(RAW, spot=190.0)
    ctx["statements_family_ok"] = True
    fc = _fc()
    th = ts.build(fc, ctx["opening_balance_sheet"], ctx["statement_assumptions"])
    th["coverage"] = ts.coverage(fc, ctx["opening_balance_sheet"], ctx["statement_assumptions"])
    dr["three_statements"] = th
    p["data"]["raw_financials"] = RAW
    return p


def test_the_dcf_agent_payload_helper_skips_banks_and_builds_for_operating_companies():
    from src.agents.analysis import dcf_agent as d
    ctx = {"opening_balance_sheet": ts.opening_from_raw(RAW), "statement_assumptions": ts.assumptions_from_history(RAW), "statements_family_ok": True}
    out = d._three_statements_payload(_fc(), ctx, "Managed Care", "Healthcare")
    assert out["fy_labels"] and out["reconciliation"]["ok"] and out["coverage"]
    bank = d._three_statements_payload(_fc(), {**ctx, "statements_family_ok": False}, "Money Center Bank (SG)", "Financials")
    assert "balance-sheet business" in bank["skipped"] and "earnings-and-capital model" in bank["skipped"]
    assert "no guidance-derived forecast" in d._three_statements_payload(None, ctx, "x", "y")["skipped"]
    assert d._three_statements_payload(_fc(), None, "x", "y") is None
    assert "the Money Center Bank (SG) profile is a balance-sheet business" in bank["skipped"]


def test_the_workbench_rebuilds_the_statements_on_assumption_overrides_and_applies_them_on_read():
    from app.backend.services import estimate_override_service as eo
    p = _payload_with_statements()
    res = eo.recompute(p, "MOH", {"shared": {"gross_margin": 0.20, "payout_ratio": 0.30}, "scenarios": {"base": {"revenue_growth_fy2": 0.15}}})
    th = res["scenarios"]["base"]["three_statements"]
    assert th["fy_labels"] and th["reconciliation"]["ok"]
    assert th["assumptions"]["gross_margin"] == {"value": 0.20, "source": "user override", "needed_for": "gross profit and the COGS line"}
    assert th["income"]["gross_margin"][0] == pytest.approx(0.20) and th["cashflow"]["dividends"][0] == pytest.approx(-0.30 * th["income"]["net_income"][0])
    assert th["income"]["revenue"][1] == pytest.approx(th["income"]["revenue"][0] * 1.15)
    out = eo.apply_to_payload(copy.deepcopy(p), "MOH", {"id": "o", "created_at": "2026-10-03T00:00:00", "note": "margin reset", "overrides": res["overrides"], "result": res})
    assert out["data"]["dcf_range"]["MOH"]["three_statements"]["override"]["note"] == "margin reset"
    assert out["data"]["dcf_range"]["MOH"]["three_statements"]["income"]["gross_margin"][0] == pytest.approx(0.20)
    with pytest.raises(ValueError, match="outside"):
        eo.normalize_overrides({"shared": {"payout_ratio": 2.0}})


def test_the_model_tab_and_the_pdf_print_the_four_blocks_and_the_suite():
    from src.utils.valuation_workbook import build_workbook
    p = _payload_with_statements()
    wb = load_workbook(io.BytesIO(build_workbook(p, "MOH", load_statements=_wbt._statements)))
    assert "Model" in wb.sheetnames
    ws = wb["Model"]
    col_a = [str(c.value) for c in ws["A"] if c.value is not None]
    for head in ("1. Income statement (revenue & EBIT)", "2. Supporting schedules", "3. Cash flow statement (net change in cash & free cash flow)",
                 "4. Balance sheet (assets = liabilities + equity)",
                 "5. Three-statement reconciliation (each line is a difference; must be 0 within 0.01 m)"):
        assert head in col_a
    assert ws["D4"].value == "FY2026E" and ws["H4"].value == "FY2030E" and str(ws["C4"].value) == "FY2025A"
    # the forecast columns are formulas; the opening column is a value; each reconciliation line is a live
    # difference (CFA review 2026-12: no typed OK anywhere)
    rev_row = next(c.row for c in ws["A"] if c.value == "Revenue")
    assert str(ws.cell(row=rev_row, column=4).value).startswith("=") and isinstance(ws.cell(row=rev_row, column=3).value, (int, float))   # openpyxl reads 42000.0 back as int
    for lab in ("1. Balance", "2a. Cash", "2b. Cash", "3a. Net income", "3b. Retained earnings", "4a. D&A", "4b. PP&E",
                "4d. Working capital", "5a. Debt", "5b. Financing", "5c. Equity", "5d. Shares", "6. Interest"):
        chk = next(c.row for c in ws["A"] if str(c.value).startswith(lab))
        assert all(str(ws.cell(row=chk, column=4 + i).value).startswith("=ROUND(") for i in range(5)), lab
    assert not any(str(c.value) in ("OK", "ALL OK") for row in ws.iter_rows() for c in row)
    assert any(v.startswith("Engine suite (Python build): no assertion fails") for v in col_a)
    # each per-year difference is registered on the Checks tab under Model integrity
    ck = wb["Checks"]
    descs = [str(ck.cell(row=r, column=4).value) for r in range(9, ck.max_row + 1) if ck.cell(row=r, column=1).value == "Integrity"]
    assert sum(1 for d in descs if "1. Balance" in d) == 5 and sum(1 for d in descs if "5d. Shares" in d) == 5
    # Owner, 2026-10-03 (Anta): FY+1E..FY+5E on the statements themselves, linked to the Model tab, which sits right after CFS
    assert wb.sheetnames.index("Model") == wb.sheetnames.index("CFS") + 1
    is_ws, bs_ws, cf_ws = wb["IS"], wb["BS"], wb["CFS"]
    def _first_fc(ws_):                                                                       # the first EDATE() header = FY+1E
        return next(c for c in range(3, 20) if str(ws_.cell(row=4, column=c).value).startswith("=EDATE("))
    for ws_, label in ((is_ws, "Revenue"), (is_ws, "Net income attributable (reported)"), (bs_ws, "Cash & equivalents"), (bs_ws, "Total assets"), (bs_ws, "Shareholders' equity"), (cf_ws, "Cash from operations"), (cf_ws, "Free cash flow (CFO + capex)")):
        rr = [c.row for c in ws_["A"] if c.value == label][0 if ws_.title == "IS" else -1]
        f0 = _first_fc(ws_)
        assert str(ws_.cell(row=rr, column=f0).value).startswith("='Model'!D"), (ws_.title, label, ws_.cell(row=rr, column=f0).value)
        assert str(ws_.cell(row=rr, column=f0 + 4).value).startswith("='Model'!H")
    rev_model = next(c.row for c in ws["A"] if c.value == "Revenue")
    rr = [c.row for c in is_ws["A"] if c.value == "Revenue"][0]
    assert is_ws.cell(row=rr, column=_first_fc(is_ws)).value == f"='Model'!D{rev_model}"
    # the derived lines extend the tab's own formulas across the forecast columns
    ebit_r = [c.row for c in is_ws["A"] if c.value == "EBIT margin (%)"][0]
    assert str(is_ws.cell(row=ebit_r, column=_first_fc(is_ws)).value).startswith("=IFERROR(")
    assert not any(str(c.value).startswith("Forecast — three-statement model") for c in is_ws["A"])
    assert not any("{" in str(c.value) for row in ws.iter_rows(min_col=4, max_col=8) for c in row if isinstance(c.value, str))   # every forward reference resolved
    from src.utils import pdf_report as pr
    from reportlab.lib.styles import getSampleStyleSheet
    flow = pr._three_statement_block_pdf(p["data"]["dcf_range"]["MOH"], getSampleStyleSheet(), 500.0)
    texts = " ".join(getattr(f, "text", "") for f in flow)
    assert "Three-statement forecast" in texts and "Flow: Income statement" in texts
    tables = [f for f in flow if f.__class__.__name__ == "Table"]
    assert len(tables) == 5                                                                      # IS, schedules, CF, BS, the suite
    # a failed suite prints the trace, not the statements, on both surfaces
    bad = copy.deepcopy(p)
    bad["data"]["dcf_range"]["MOH"]["three_statements"] = {"skipped": "RECONCILIATION FAILED: FY2026E #1 ...", "reconciliation": {"ok": False, "failures": [
        {"id": 1, "name": "Total assets = total liabilities + equity", "year": "FY2026E", "lhs": 1e9, "rhs": 0.9e9, "diff": 1e8, "ok": False}]}, "fy_labels": None}
    wb2 = load_workbook(io.BytesIO(build_workbook(bad, "MOH", load_statements=_wbt._statements)))
    a2 = [str(c.value) for c in wb2["Model"]["A"] if c.value is not None]
    assert not any(v.startswith("1. Income statement") for v in a2) and any(v == "FY2026E" for v in a2)
    # a withheld model leaves the statements' forecast columns with the reason, not blanks
    is2 = wb2["IS"]
    assert any(str(c.value).startswith("Forecast columns: RECONCILIATION FAILED") for row in is2.iter_rows(min_col=3, max_col=14) for c in row)
    assert not any(str(wb2["BS"].cell(row=4, column=c).value).startswith("=EDATE(") for c in range(3, 14))   # no forecast columns without a model
    flow2 = pr._three_statement_block_pdf(bad["data"]["dcf_range"]["MOH"], getSampleStyleSheet(), 500.0)
    assert "RECONCILIATION FAILED" in " ".join(getattr(f, "text", "") for f in flow2) and not [f for f in flow2 if f.__class__.__name__ == "Table"]


def test_the_pdf_statements_page_carries_the_forecast_years_and_the_suite_beneath():
    """Owner, 2026-10-03 (Anta PDF): FY+1E..FY+5E beside the actuals in the same Growth & Margins, IS, BS and CF
    tables, full width, the reconciliation suite under them; no standalone block for an operating company."""
    from src.utils import pdf_report as pr
    p = _payload_with_statements()
    dr = p["data"]["dcf_range"]["MOH"]
    periods = ["FY2023", "FY2024", "FY2025"]
    def row(key, label, vals, emphasis=False):
        return {"key": key, "label": label, "values": dict(zip(periods, vals)), "emphasis": emphasis}
    fs = {"layout": "standard", "currency": "USD", "periods": periods, "statements": {
        "income": {"title": "Income Statement", "rows": [row("revenue", "Revenue", [34e9, 38e9, 42e9], True), row("cost_of_revenue", "Cost of revenue", [28e9, 31.5e9, 35.5e9]),
                                                          row("gross_profit", "Gross profit", [6e9, 6.5e9, 6.5e9], True), row("operating_income", "Operating income", [1.6e9, 1.9e9, 1.2e9], True),
                                                          row("net_income", "Net income", [1.1e9, 1.3e9, 0.75e9], True), row("earnings_per_share", "Diluted EPS", [19.0, 23.2, 14.4]), row("ebitda", "EBITDA", [1.78e9, 2.09e9, 1.4e9])]},
        "balance": {"title": "Balance Sheet", "rows": [row("cash_and_equivalents", "Cash & equivalents", [3.5e9, 4.0e9, 4.2e9]), row("total_assets", "Total assets", [13e9, 14e9, 14.5e9], True),
                                                        row("shareholders_equity", "Shareholders' equity", [4.0e9, 4.3e9, 4.4e9], True), row("book_value_per_share", "Book value per share", [69.0, 76.8, 84.6])]},
        "cashflow": {"title": "Cash Flow Statement", "rows": [row("net_income", "Net income", [1.1e9, 1.3e9, 0.75e9]), row("operating_cash_flow", "Cash flow from operations", [1.5e9, 1.7e9, 1.2e9], True),
                                                              row("capital_expenditure", "Capital expenditure", [-0.12e9, -0.14e9, -0.15e9]), row("free_cash_flow", "Free cash flow", [1.38e9, 1.56e9, 1.05e9], True)]}}}
    styles = pr._build_styles()
    out = pr._financial_statements_page(fs, styles, 500.0, dr)
    tables = [f for f in out if f.__class__.__name__ == "Table"]
    assert len(tables) == 5                                                                         # ratios, IS, BS, CF, the suite
    for t_ in tables[:4]:
        hdr = [getattr(c, "text", "") for c in t_._cellvalues[0]]
        assert len(hdr) == 1 + 3 + 5 and "FY2026E" in hdr[4] and "FY2030E" in hdr[-1]
    is_t = tables[1]
    rev_row = next(r for r in is_t._cellvalues if getattr(r[0], "text", "").endswith("Revenue"))
    th = dr["three_statements"]
    assert getattr(rev_row[4], "text", "") == f"{th['income']['revenue'][0] / 1e6:,.1f}"               # FY2026E revenue from the model, in millions
    cogs_row = next(r for r in is_t._cellvalues if "Cost of revenue" in getattr(r[0], "text", ""))
    assert "(" not in getattr(cogs_row[4], "text", "")                                               # expenses positive, as the reported rows print them
    suite = tables[4]
    assert len(suite._cellvalues[0]) == 6 and getattr(suite._cellvalues[-1][0], "text", "") == "Suite result" and getattr(suite._cellvalues[-1][1], "text", "") == "ALL OK"
    texts = " ".join(getattr(f, "text", "") for f in out if f.__class__.__name__ == "Paragraph")
    assert "FY2026E–FY2030E are the valuation agent's three-statement forecast" in texts
    # the ratio rows extend too: a growth figure exists for the first forecast year
    rat = tables[0]
    g_row = next(r for r in rat._cellvalues if getattr(r[0], "text", "") == "Revenue growth")
    assert getattr(g_row[4], "text", "") not in ("–", "")
    # without a model the page keeps its two-column layout and four periods
    dr2 = {**dr, "three_statements": None}
    out2 = pr._financial_statements_page(fs, styles, 500.0, dr2)
    assert [f.__class__.__name__ for f in out2][0] == "Table" and len([f for f in out2 if f.__class__.__name__ == "Table"]) == 1
    # a withheld model says why under the two-column page
    dr3 = {**dr, "three_statements": {"skipped": "RECONCILIATION FAILED: x", "fy_labels": None}}
    out3 = pr._financial_statements_page(fs, styles, 500.0, dr3)
    assert any("Forecast columns withheld: RECONCILIATION FAILED" in getattr(f, "text", "") for f in out3)


def test_e1_amortisation_heavy_capex_follows_its_intensity_and_amortisation_runs_off_intangibles():
    # GILD / AMGN (2026-10-07): D&A carries acquired-intangible amortisation; capex = D&A charged it as cash every year.
    import copy as _cp
    series = _cp.deepcopy(_gft._SERIES)
    for r in series:
        r["depreciation_and_amortization"] = 0.10 * r["revenue"]      # D&A 10% of revenue
        r["capital_expenditure"] = -0.02 * r["revenue"]               # capex 2% (5x below D&A)
    # Cross-sector audit E3 (2026-10-10): the split needs the acquired intangibles it runs off -- ten years of
    # the excess D&A, so the implied remaining life matches the 10-year default these assertions use.
    series[-1]["intangible_assets"] = 10 * (series[-1]["depreciation_and_amortization"]
                                         - abs(series[-1]["capital_expenditure"]))
    fc = gf.build_forecast(_gft._BLOCK, scenario="base", series=series, profile_name="Managed Care", sector="Healthcare",
                           wacc=0.08, tgr=0.025, shares=52e6, net_debt=1e9, spot=190.0, peer_ev_ebitda=9.0, market_growth=0.04)
    rows = fc["rows"]
    assert rows[0]["capex"] == pytest.approx(0.02 * rows[0]["revenue"])                 # capex at its intensity
    assert rows[0]["amortisation"] > rows[4]["amortisation"] > 0                         # amortisation runs off
    assert rows[0]["ufcf"] > rows[0]["nopat"]                                            # the non-cash add-back is kept
    raw = _cp.deepcopy(RAW)
    raw["FY2025"]["goodwill"], raw["FY2025"]["intangible_assets"] = 6.0e9, 3.0e9
    raw["FY2025"]["total_assets"] = 14.5e9 + 7.15e9
    raw["FY2025"]["shareholders_equity"] = 4.4e9 + 7.15e9
    out = ts.build(fc, ts.opening_from_raw(raw), ts.assumptions_from_history(raw, spot=190.0))
    assert not out.get("skipped"), out.get("skipped")
    sch = out["schedules"]
    # 2026-11-25: amortisation stops at a zero balance (China Mobile ran its goodwill & intangibles negative), so a
    # year after the run-off carries none; the balance never goes below zero.
    assert sch["gi_amort"][0] < 0 and all(x <= 0 for x in sch["gi_amort"])
    assert min(out["balance"]["goodwill_intangibles"]) >= -1e-6
    assert all(rc["ok"] for rc in out["reconciliation"]["assertions"]) \
        if isinstance(out.get("reconciliation"), dict) and out["reconciliation"].get("assertions") else True
    gi = out["balance"]["goodwill_intangibles"]
    assert gi[1] < gi[0]                                                                  # intangibles amortise
    assert all(abs(x) < 1.0 for x in out["balance"]["balance_check"])


def test_fix2_a_research_margin_off_the_company_basis_moves_only_by_its_guided_change():
    # GILD (2026-10-08): research EBITDA ~39% against an actual ~46% cut EBIT from 36.8% to 29.6%.
    import copy as _cp
    series = _cp.deepcopy(_gft._SERIES)
    for r in series:
        r["ebit"] = 0.368 * r["revenue"]
        r["depreciation_and_amortization"] = 0.094 * r["revenue"]
        r["capital_expenditure"] = -0.02 * r["revenue"]
    blk = {"fiscal_year_1": "FY2026", "fiscal_year_2": "FY2027", "confidence": "MEDIUM",
           "estimates": {"base": {"revenue_growth_fy1": 0.06, "revenue_growth_fy2": 0.07, "ebitda_margin_fy1": 0.37, "ebitda_margin_fy2": 0.39}}}
    fc = gf.build_forecast(blk, scenario="base", series=series, profile_name="Large Cap Pharma", sector="Biopharma",
                           wacc=0.08, tgr=0.025, shares=52e6, net_debt=1e9, spot=190.0, peer_ev_ebitda=12.0, market_growth=0.04)
    assert fc["margin_target"] == pytest.approx(0.368 + 0.094 + 0.02 - 0.094, abs=2e-3)       # actual + guided change, as EBIT
    assert any("another basis or an error" in f for f in (fc.get("deconstruction") or {}).get("flags", []) + fc.get("flags", []))


def test_fix1_a_street_growth_path_extends_the_guided_years_before_the_fade():
    blk = {**_gft._BLOCK, "_street_growth_path": [0.05, 0.04]}
    blk = {k: v for k, v in blk.items() if k != "medium_term_target"}
    fc = gf.build_forecast(blk, scenario="base", series=_gft._SERIES, profile_name="Managed Care", sector="Healthcare",
                           wacc=0.08, tgr=0.025, shares=52e6, net_debt=1e9, spot=190.0, peer_ev_ebitda=9.0, market_growth=0.04)
    assert fc["street_years"] == 2
    assert fc["growth_schedule"][2] == pytest.approx(0.05) and fc["growth_schedule"][3] == pytest.approx(0.04)


def test_amortisation_mode_holds_the_ebitda_margin_so_ebit_rises_as_amortisation_runs_off():
    import copy as _cp
    series = _cp.deepcopy(_gft._SERIES)
    for r in series:
        r["ebit"] = 0.30 * r["revenue"]
        r["depreciation_and_amortization"] = 0.14 * r["revenue"]
        r["capital_expenditure"] = -0.04 * r["revenue"]
    blk = {"fiscal_year_1": "FY2026", "fiscal_year_2": "FY2027", "confidence": "MEDIUM",
           "estimates": {"base": {"revenue_growth_fy1": 0.03, "revenue_growth_fy2": 0.03}}}
    # Cross-sector audit E3 (2026-10-10): the split needs the acquired intangibles it runs off -- ten years of
    # the excess D&A, so the implied remaining life matches the 10-year default these assertions use.
    series[-1]["intangible_assets"] = 10 * (series[-1]["depreciation_and_amortization"]
                                         - abs(series[-1]["capital_expenditure"]))
    fc = gf.build_forecast(blk, scenario="base", series=series, profile_name="Large Cap Pharma", sector="Biopharma",
                           wacc=0.08, tgr=0.025, shares=52e6, net_debt=1e9, spot=190.0, peer_ev_ebitda=12.0, market_growth=0.04)
    rows = fc["rows"]
    ebitda = [(r["ebit"] + r["da"]) / r["revenue"] for r in rows]
    assert max(ebitda) - min(ebitda) < 1e-9                       # EBITDA margin held at 44%
    assert rows[8]["ebit_margin"] > rows[0]["ebit_margin"]          # EBIT rises as the amortisation runs off
    assert rows[0]["nopat"] == pytest.approx(rows[0]["ebit"] * (1 - fc["history"]["tax_rate"]))


def test_margin_reconciliation_rebases_a_3_to_5_point_gap_only_when_the_street_does_not_share_it():
    import copy as _cp
    series = _cp.deepcopy(_gft._SERIES)
    for r in series:
        r["ebit"] = 0.32 * r["revenue"]
        r["depreciation_and_amortization"] = 0.08 * r["revenue"]          # actual EBITDA 40%
        r["capital_expenditure"] = -0.05 * r["revenue"]
    def build(street_m1):
        blk = {"fiscal_year_1": "FY2026", "fiscal_year_2": "FY2027", "confidence": "MEDIUM",
               "estimates": {"base": {"revenue_growth_fy1": 0.04, "revenue_growth_fy2": 0.04, "ebitda_margin_fy1": 0.36, "ebitda_margin_fy2": 0.36}},
               "_street_ebitda_margin_fy1": street_m1}
        return gf.build_forecast(blk, scenario="base", series=series, profile_name="Large Cap Pharma", sector="Biopharma",
                                 wacc=0.08, tgr=0.025, shares=52e6, net_debt=1e9, spot=190.0, peer_ev_ebitda=12.0, market_growth=0.04)
    rebased = build(0.48)        # research -4pt, street +8pt: unexplained -> rebased to the actual
    kept = build(0.37)           # street also -3pt: a shared compression -> the guided margin stands
    assert rebased["margin_target"] == pytest.approx(0.40 - 0.08, abs=2e-3)
    assert kept["margin_target"] == pytest.approx(0.36 - 0.08, abs=2e-3)


def test_large_cap_pharma_discounts_at_capm_with_a_floor():
    import inspect
    from src.agents.analysis import dcf_agent as d_
    assert d_._PHARMA_CAPM_FLOOR == 0.075 and "Big Pharma (Consolidated DCF)" in d_._PHARMA_CAPM_PROFILES
    assert "max(float(_cr), _PHARMA_CAPM_FLOOR)" in inspect.getsource(d_)


def test_gross_profit_follows_the_forecast_ebit_so_ebit_never_exceeds_it():
    """Owner, 2026-11-25 (CFA audit, workbook invariant): MU's forecast EBIT (78%) sat above a fixed 31% gross margin.
    Opex ex-D&A holds its historical share of revenue and gross profit = EBIT + D&A + opex, capped at revenue."""
    from src.agents.analysis import three_statement as ts
    raw = {f"FY{2021 + i}": {"revenue": 100.0, "gross_profit": gp, "operating_income": e, "depreciation_and_amortization": 5.0}
           for i, (gp, e) in enumerate([(40.0, 10.0), (20.0, -10.0), (35.0, 5.0), (60.0, 30.0)])}
    a = ts.assumptions_from_history(raw, {})
    # 2026-12-07: opex as reported (gross profit - EBIT), D&A not taken out again; the latest year's share
    assert a["opex_ratio"]["value"] == pytest.approx(30.0 / 100.0)                 # 60 - 30 in FY2024
    assert a["opex_ratio"]["source"].startswith("latest year")


def _rd_raw(rd_pcts, gm=0.6, em=0.25):
    return {f"FY{2021 + i}": {"revenue": 100.0 * (1.1 ** i), "gross_profit": gm * 100.0 * (1.1 ** i),
                              "operating_income": em * 100.0 * (1.1 ** i), "depreciation_and_amortization": 8.0,
                              "research_and_development": p * 100.0 * (1.1 ** i)} for i, p in enumerate(rd_pcts)}


def test_opex_is_gross_profit_less_ebit_and_d_and_a_is_a_memo():
    """Model review 2026-12-07 (MSFT 13.6% vs 21.1% reported; MU negative): D&A sits mostly in COGS."""
    from src.agents.analysis import three_statement as ts
    a = ts.assumptions_from_history(_rd_raw([0.10] * 5), {})
    assert a["opex_ratio"]["value"] == pytest.approx(0.35)


def test_rnd_share_of_opex_starts_at_the_latest_year_and_fades_to_five_years():
    """Model review 2026-12-07: R&D runs on its share of operating expense (a share of revenue faded to history
    squeezed a fast grower's SG&A to nil)."""
    from src.agents.analysis import three_statement as ts
    pcts = [0.14, 0.13, 0.12, 0.10, 0.08]
    a = ts.assumptions_from_history(_rd_raw(pcts), {})
    rd = a["rnd_pct"]
    assert rd["value"] == pytest.approx(0.08)
    assert rd["share_of_opex"] == pytest.approx(0.08 / 0.35)
    assert rd["share_of_opex_target"] == pytest.approx(sum(pcts[i] * 1.1 ** i for i in range(5)) / (0.35 * sum(1.1 ** i for i in range(5))))
    assert rd["sga_band"] == pytest.approx([0.35 - 0.14, 0.35 - 0.08])


def test_rnd_and_sga_split_opex_without_moving_ebit():
    from src.agents.analysis import three_statement as ts
    raw = _rd_raw([0.10, 0.10, 0.10, 0.10, 0.14])
    a = ts.assumptions_from_history(raw, {})
    op = ts.opening_from_raw(raw)
    rev0 = 100.0 * 1.1 ** 4
    rows = [{"year": t + 1, "revenue": rev0 * 1.05 ** (t + 1), "ebit": 0.25 * rev0 * 1.05 ** (t + 1), "da": 8.0,
             "capex": 8.0, "delta_nwc": 0.0, "growth": 0.05} for t in range(5)]
    out = ts.build({"rows": rows, "history": {"tax_rate": 0.2}}, op, a)
    IS = out["income"]
    for t in range(5):
        assert IS["opex"][t] == pytest.approx(-(IS["gross_profit"][t] - IS["ebit"][t]))
        assert IS["rnd"][t] + IS["sga_other"][t] == pytest.approx(IS["opex"][t])
        assert IS["ebit"][t] == pytest.approx(rows[t]["ebit"])
        assert IS["sga_other"][t] < 0                                   # never squeezed to nil
    assert IS["rnd"][-1] / IS["opex"][-1] == pytest.approx(a["rnd_pct"]["share_of_opex_target"])
    assert IS["rnd"][0] / IS["opex"][0] > a["rnd_pct"]["share_of_opex_target"]
    assert any("of operating expense in the latest year" in n for n in out["notes"])


def test_no_rnd_line_leaves_opex_whole():
    from src.agents.analysis import three_statement as ts
    raw = {k: {kk: vv for kk, vv in v.items() if kk != "research_and_development"} for k, v in _rd_raw([0.1] * 5).items()}
    a = ts.assumptions_from_history(raw, {})
    assert a["rnd_pct"]["value"] is None


def test_a_stored_ex_d_and_a_ratio_still_builds():
    """A run stored before 2026-12-07 carries opex_ex_da_ratio: gross profit = EBIT + D&A + opex, as it was."""
    from src.agents.analysis import three_statement as ts
    raw = _rd_raw([0.1] * 5)
    op = ts.opening_from_raw(raw)
    a = {k: v for k, v in ts.assumptions_from_history(raw, {}).items() if k not in ("opex_ratio", "rnd_pct", "opex_cost")}
    a["opex_ex_da_ratio"] = {"value": 0.27, "source": "history"}
    rows = [{"year": 1, "revenue": 200.0, "ebit": 50.0, "da": 8.0, "capex": 8.0, "delta_nwc": 0.0, "growth": 0.05}]
    out = ts.build({"rows": rows, "history": {"tax_rate": 0.2}}, op, a, years=1)
    assert out["income"]["gross_profit"][0] == pytest.approx(50.0 + 8.0 + 54.0)


def test_an_eps_implied_margin_collapse_is_off_basis_too():
    """2026-11-25 (V prod): guided EPS implied a 1.8% EBIT margin against 62.9% trailing; the bound is two-sided."""
    from src.agents.analysis.guidance_forecast import _eps_margin_plausible
    hist = {"ebit_margin": 0.629}
    assert not _eps_margin_plausible(0.018 * 100.0, 100.0, hist)
    assert _eps_margin_plausible(0.55 * 100.0, 100.0, hist)
    assert not _eps_margin_plausible(1.40 * 100.0, 100.0, hist)
    thin = {"ebit_margin": 0.04}                                   # a thin-margin name may halve without being off-basis
    assert _eps_margin_plausible(0.015 * 100.0, 100.0, thin)


def test_an_eps_growth_rate_read_as_a_level_does_not_set_the_margin():
    """2026-11-25 (V prod): eps_fy2 0.105 (a growth rate) back-solved a 1.8% EBIT margin with no guided margin."""
    import importlib.util
    from pathlib import Path
    from src.agents.analysis import guidance_forecast as gf
    spec = importlib.util.spec_from_file_location("_gft", Path(__file__).resolve().parent / "test_guidance_forecast.py")
    gft = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(gft)
    blk = {"fiscal_year_1": "FY2026", "fiscal_year_2": "FY2027", "confidence": "MEDIUM",
           "estimates": {"base": {"revenue_growth_fy1": 0.05, "revenue_growth_fy2": 0.05, "eps_fy1": 0.115, "eps_fy2": 0.105}}}
    hist = gf.history_ratios(gft._SERIES, gf.load_cfg())
    hist = {**hist, "ebit_margin": 0.63, "ebit": 0.63 * hist["revenue"]}              # a V-like franchise margin
    fc = gf.build_forecast(blk, scenario="base", series=gft._SERIES, profile_name="Payment Networks", sector="Financials", wacc=0.08,
                           tgr=0.025, shares=52e6, net_debt=1e9, spot=190.0, peer_ev_ebitda=9.0, market_growth=0.04, hist=hist)
    assert fc["margin_target"] == pytest.approx(0.63) and any("not on the model's basis" in f for f in fc["flags"])


# ── past runs rebuilt on read (owner, 2026-12-07) ──────────────────────────────

def _legacy_run():
    from src.agents.analysis import three_statement as ts
    raw = _rd_raw([0.10, 0.10, 0.11, 0.12, 0.12])
    op = ts.opening_from_raw(raw)
    a = {k: v for k, v in ts.assumptions_from_history(raw, {}).items() if k not in ("opex_ratio", "rnd_pct", "opex_cost")}
    a["opex_ex_da_ratio"] = {"value": 0.27, "source": "history"}
    rev0 = 100.0 * 1.1 ** 4
    rows = [{"year": t + 1, "revenue": rev0 * 1.05 ** (t + 1), "ebit": 0.25 * rev0 * 1.05 ** (t + 1), "da": 8.0 + t,
             "capex": 9.0 + t, "delta_nwc": 1.0, "growth": 0.05} for t in range(5)]
    th = ts.build({"rows": rows, "history": {"tax_rate": 0.2}}, op, a)
    th["income"].pop("opex", None); th["income"].pop("rnd", None); th["income"].pop("sga_other", None)
    th["income"]["opex_ex_da"] = [0.0] * 5                         # the stored shape before 2026-12-07
    return raw, {"three_statements": th, "forecast_context": {"statement_assumptions": a, "history": {"tax_rate": 0.2}}}


def test_a_past_run_is_rebuilt_on_read_holding_every_valuation_figure():
    from src.agents.analysis import three_statement as ts
    raw, dr = _legacy_run()
    old = dr["three_statements"]
    old_ni, old_cash = list(old["income"]["net_income"]), list(old["cashflow"]["closing_cash"])
    assert ts.refresh_payload_on_read({"data": {"raw_financials": raw, "dcf_range": {"X": dr}}}) == 1
    new = dr["three_statements"]
    assert new["refreshed_basis"] == ts.REFRESH_BASIS and "opex_ratio" in dr["forecast_context"]["statement_assumptions"]
    assert new["income"]["net_income"] == pytest.approx(old_ni) and new["cashflow"]["closing_cash"] == pytest.approx(old_cash)
    assert new["income"]["ebit"] == pytest.approx(old["income"]["ebit"])
    for t in range(5):
        assert new["income"]["rnd"][t] + new["income"]["sga_other"][t] == pytest.approx(new["income"]["opex"][t])
    assert ts.refresh_payload_on_read({"data": {"raw_financials": raw, "dcf_range": {"X": dr}}}) == 0   # idempotent


def test_a_refresh_that_does_not_tie_keeps_the_stored_statements():
    from src.agents.analysis import three_statement as ts
    raw, dr = _legacy_run()
    dr["three_statements"]["income"]["net_income"] = [x + 50.0 for x in dr["three_statements"]["income"]["net_income"]]
    before = dr["three_statements"]
    assert ts.refresh_on_read(dr, raw) is False and dr["three_statements"] is before


def test_the_read_path_refreshes_before_the_overrides():
    import inspect
    from app.backend.services import analysis_service as svc
    src = inspect.getsource(svc.get_run_result)
    assert src.index("_refresh_statements(_payload)") < src.index("_eo.apply_saved(run_id, _payload)")
