"""Five local runs on 2026-12-07 (MRNA, CRWV, 00700.HK, 600276.SS, MU): forecast, three-statement, Excel and PDF
defects. Every fix is formula- or filing-based; each test pins the identity the fix rests on."""
import copy
import importlib.util
import io
from pathlib import Path

import pytest

from src.agents.analysis import dcf_agent as d
from src.agents.analysis import guidance_forecast as gf
from src.agents.analysis import three_statement as ts

_HERE = Path(__file__).resolve().parent


def _load(name, path):
    spec = importlib.util.spec_from_file_location(name, path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


# ── item 3: a CJK source URL no longer fails the PDF (600276.SS) ─────────────────────────────────────────────

def test_cjk_markup_wraps_visible_text_only_never_a_tag_attribute():
    from src.utils.cjk_font import cjk_markup
    s = '<link href="https://www.hengrui.com/新闻/1.html">恒瑞医药 news</link>'
    out = cjk_markup(s)
    assert '<link href="https://www.hengrui.com/新闻/1.html">' in out          # the attribute is untouched
    assert out.endswith("</link>") and "news" in out
    assert cjk_markup("plain <b>text</b>") == "plain <b>text</b>"


def test_the_sources_section_percent_encodes_a_cjk_href_and_builds():
    from reportlab.platypus import SimpleDocTemplate
    from src.utils import pdf_report as pr
    regs = {"600276.SS": {"items": [{"n": 1, "type_label": "Company", "title": "Annual report",
                                     "url": "https://www.hengrui.com/新闻/年报.html"}]}}
    out = pr._sources_section(regs, pr._build_styles(), 500.0)
    texts = " ".join(str(getattr(c, "text", "")) for f in out if f.__class__.__name__ == "Table"
                     for row in f._cellvalues for c in row)
    assert "%E6%96%B0%E9%97%BB" in texts                                      # href percent-encoded
    buf = io.BytesIO()
    SimpleDocTemplate(buf).build(list(out))                                    # ReportLab parses it (it 500'd before)
    assert buf.getvalue()[:4] == b"%PDF"


# ── item 6: the model's cost-line labels and the D&A memo print on the PDF statements page ───────────────────

def test_the_pdf_statements_page_labels_the_model_cost_lines_and_prints_the_d_and_a_memo():
    from src.utils import pdf_report as pr
    _ts = _load("_ts_1207", _HERE / "test_three_statement.py")
    p = _ts._payload_with_statements()
    dr = p["data"]["dcf_range"]["MOH"]
    assert "opex" in dr["three_statements"]["income"]
    periods = ["FY2023", "FY2024", "FY2025"]
    row = lambda k, lab, v: {"key": k, "label": lab, "values": dict(zip(periods, v))}   # noqa: E731
    fs = {"layout": "standard", "currency": "USD", "periods": periods, "statements": {
        "income": {"title": "Income Statement", "rows": [
            row("revenue", "Revenue", [34e9, 38e9, 42e9]), row("gross_profit", "Gross profit", [6e9, 6.5e9, 6.5e9]),
            row("operating_expense", "Operating expenses", [4.4e9, 4.6e9, 5.3e9]),
            row("research_and_development", "R&D", [0.4e9, 0.5e9, 0.5e9]),
            row("selling_general_admin", "SG&A", [4.0e9, 4.1e9, 4.8e9]),
            row("operating_income", "Operating income", [1.6e9, 1.9e9, 1.2e9]), row("net_income", "Net income", [1.1e9, 1.3e9, 0.75e9])]},
        "balance": {"title": "Balance Sheet", "rows": [row("total_assets", "Total assets", [13e9, 14e9, 14.5e9])]},
        "cashflow": {"title": "Cash Flow Statement", "rows": [
            row("depreciation_and_amortization", "D&A", [180e6, 190e6, 200e6]), row("net_income", "Net income", [1.1e9, 1.3e9, 0.75e9])]}}}
    out = pr._financial_statements_page(fs, pr._build_styles(), 500.0, dr)
    is_t = [f for f in out if f.__class__.__name__ == "Table"][1]
    labels = [getattr(r[0], "text", "") for r in is_t._cellvalues]
    assert any("Operating expenses (gross profit − EBIT)" in x for x in labels)
    assert any("SG&amp;A and other" in x or "SG&A and other" in x for x in labels)
    da = [r for r in is_t._cellvalues if "D&amp;A (memo)" in getattr(r[0], "text", "") or "D&A (memo)" in getattr(r[0], "text", "")]
    assert da, labels
    i_ebit = next(i for i, x in enumerate(labels) if "Operating income" in x)
    assert "memo" in labels[i_ebit + 1]                                          # beneath EBIT
    th = dr["three_statements"]
    assert getattr(da[0][1], "text", "") == "180.0" and getattr(da[0][4], "text", "") == f"{abs(th['income']['da'][0]) / 1e6:,.1f}"


# ── item 7: step 9 prints the growth the DCF runs after the LOE overlay (600276.SS) ──────────────────────────

def test_step_nine_is_re_rendered_after_the_loe_overlay():
    g = {"rows": [{"year": t, "revenue": 100.0 * t} for t in (1, 2)], "growth_schedule": [0.212, 0.15],
         "fcf_margin_schedule": [0.2, 0.21], "inputs": {"fcf_margin_base": 0.19},
         "steps": [{"n": 9, "detail": gf.hand_to_dcf_detail([0.212, 0.15], [0.2, 0.21], 0.19)
                    + " The DCF reads the three-statement model's FCFF (D2)."}]}
    d._loe_scale_forecast(g, {"index": [1.0, 0.9], "growth_schedule": [0.158, 0.003]})
    det = g["steps"][0]["detail"]
    assert det.startswith("Growth 15.8%, 0.3%") and "21.2%" not in det
    assert "loss-of-exclusivity overlay (revenue index 1.00, 0.90" in det and det.endswith("(D2).")


# ── item 5: the D2 record names the floor-binding years; the flag no longer claims a path the DCF did not run ─

def test_the_projection_record_applies_the_floor_and_cap_like_project_dcf():
    # a stored run's recorded floor; no cap since 2026-12-08 (owner, cap audit), so 0.70 passes through
    rec = d._dcf_projection_record([-0.40, -0.10, 0.02, 0.70, 0.05], -0.20, years=5)
    assert rec["margins"] == [pytest.approx(x) for x in (-0.20, -0.10, 0.02, 0.70, 0.05)]
    assert rec["floor_binding_years"] == [1] and rec["cap_binding_years"] == []
    assert "binds in year(s) 1" in rec["note"] and "-40.0%" in rec["note"]
    for t, m in enumerate([-0.40, -0.10, 0.02, 0.70, 0.05], 1):                 # the same rule the DCF projects
        assert rec["margins"][t - 1] == pytest.approx(d._capped_fcf_margin(d._floored_fcf_margin(m, -0.20, terminal=(t == 5))))
    assert d._dcf_projection_record([-0.40, 0.70], None, years=2)["margins"] == [-0.40, 0.70]   # a new run: no limits
    pos = d._dcf_projection_record([0.01, 0.01, 0.01], 0.05, years=3)        # a positive floor binds the terminal year only
    assert pos["floor_binding_years"] == [3] and pos["margins"][:2] == [0.01, 0.01]
    assert d._dcf_projection_record([0.1, 0.1], -0.2, years=2)["note"] is None


def test_the_d2_flag_cites_the_projection_record():
    import inspect
    src = inspect.getsource(d)
    assert '_gf["dcf_from_model"]["dcf_projection"] = _dproj' in src
    assert "the DCF projects the model's FCFF unchanged (no floor or cap binds)" in src


# ── item 1 / 8a: operating expense = fixed + variable x revenue from the filings; GM held in the filed range ──

def _raw(revs, gps, ebits):
    return {f"FY{2021 + i}": {"revenue": r, "gross_profit": g, "operating_income": e, "depreciation_and_amortization": 5.0}
            for i, (r, g, e) in enumerate(zip(revs, gps, ebits))}


def test_opex_cost_model_is_the_regression_slope_anchored_on_the_latest_year():
    revs = [100.0, 120.0, 140.0, 160.0, 180.0]
    opex = [30.0 + 0.1 * r for r in revs]                                       # F = 30, v = 0.10 exactly
    raw = _raw(revs, [0.6 * r for r in revs], [0.6 * r - o for r, o in zip(revs, opex)])
    oc = ts.opex_cost_model(raw)
    assert oc["variable"] == pytest.approx(0.10) and oc["fixed"] == pytest.approx(30.0)
    assert oc["fixed"] + oc["variable"] * oc["revenue0"] == pytest.approx(oc["opex0"])    # anchored on the latest year


def test_opex_slope_is_bounded_by_its_identities():
    revs = [100.0, 120.0, 140.0, 160.0, 180.0]
    falling = _raw(revs, [0.6 * r for r in revs], [0.6 * r - (80.0 - 0.2 * r) for r in revs])   # cost falls as revenue rises
    oc = ts.opex_cost_model(falling)
    assert oc["slope_raw"] < 0 and oc["variable"] == 0.0 and oc["fixed"] == pytest.approx(oc["opex0"])
    steep = _raw(revs, [0.6 * r for r in revs], [0.6 * r - (0.5 * r - 40.0) for r in revs])    # F < 0 at the raw slope
    oc2 = ts.opex_cost_model(steep)
    assert oc2["slope_raw"] == pytest.approx(0.5) and oc2["variable"] == pytest.approx(oc2["opex0"] / oc2["revenue0"])
    assert oc2["fixed"] == pytest.approx(0.0, abs=1e-9)
    two = ts.opex_cost_model(_raw(revs[:2], [60.0, 72.0], [20.0, 25.0]))      # < 3 years: all variable, latest ratio
    assert two["slope_raw"] is None and two["variable"] == pytest.approx(47.0 / 120.0)


def _build(raw, ebit_margins, rev_path):
    op = ts.opening_from_raw(raw)
    a = ts.assumptions_from_history(raw, {})
    rows = [{"year": t + 1, "revenue": r, "ebit": m * r, "da": 5.0, "capex": 5.0, "delta_nwc": 0.0, "growth": 0.0}
            for t, (r, m) in enumerate(zip(rev_path, ebit_margins))]
    return a, ts.build({"rows": rows, "history": {"tax_rate": 0.2}}, op, a, years=len(rows))


def test_gross_profit_is_ebit_plus_fixed_and_variable_opex_and_is_never_floored_at_the_lowest_filed_margin(monkeypatch):
    # owner, 2026-12-07: no cap or floor at a filed extreme. The fit is used while the margin it implies stays inside
    # its own 95% prediction interval of the filed range; outside, the filed opex ratio is used and a margin below the
    # lowest filed is shown as modelled and disclosed.
    revs = [100.0, 120.0, 140.0, 160.0, 180.0]
    gms = [0.40, 0.45, 0.50, 0.55, 0.60]
    opex = [30.0 + 0.1 * r for r in revs]
    raw = _raw(revs, [g * r for g, r in zip(gms, revs)], [g * r - o for g, r, o in zip(gms, revs, opex)])
    # inside the evidence: GP = EBIT + F + v x revenue
    a, ok = _build(raw, [0.20, 0.25], [200.0, 210.0])
    assert ok["income"]["gross_profit"][0] == pytest.approx(0.20 * 200.0 + 30.0 + 0.1 * 200.0)
    assert ok["income"]["gross_profit"][1] == pytest.approx(0.25 * 210.0 + 30.0 + 0.1 * 210.0)
    assert not any("not used" in n for n in ok["notes"])
    # year 2 at -50% EBIT: the fit implies -10% gross margin, far outside its interval -> filed ratio, not a floor
    a, out = _build(raw, [0.20, -0.50], [200.0, 100.0])
    IS, r0 = out["income"], a["opex_ratio"]["value"]
    assert IS["gross_profit"][0] == pytest.approx(0.20 * 200.0 + r0 * 200.0)
    assert IS["gross_profit"][1] == pytest.approx(-50.0 + r0 * 100.0)                 # below 45%: shown, not held
    assert IS["gross_profit"][1] / 100.0 < a["gross_margin"]["min"]
    assert all(g + o == pytest.approx(e) for g, o, e in zip(IS["gross_profit"], IS["opex"], IS["ebit"]))
    assert [b["year"] for b in out["gross_margin_floor_breaches"]] == [out["fy_labels"][1]]
    assert any("not used" in n for n in out["notes"]) and any("not floored" in n for n in out["notes"])
    # the kill switch restores the latest ratio of revenue
    monkeypatch.setenv("OPEX_FIXED_VARIABLE", "off")
    _, off = _build(raw, [0.20, -0.50], [200.0, 100.0])
    assert off["income"]["gross_profit"][0] == pytest.approx(min(200.0, 0.20 * 200.0 + r0 * 200.0))


def test_opex_fit_outside_evidence_uses_the_fits_own_prediction_interval():
    oc = {"fixed": 30.0, "variable": 0.1, "fit": {"n": 5, "mean_revenue": 140.0, "sxx": 4000.0, "resid_se": 2.0, "t95": 3.182}}
    near = [{"revenue": 200.0, "ebit": 0.20 * 200.0 - 0.5}]          # GP 89.5 = 44.75%: inside the filed range
    assert ts.opex_fit_outside_evidence(oc, 0.40, 0.45, near) is None
    far = [{"revenue": 200.0, "ebit": 0.40 * 200.0}]                  # GP 130 vs max 90: gap 40 >> half-width
    assert ts.opex_fit_outside_evidence(oc, 0.40, 0.45, far)
    assert ts.opex_fit_outside_evidence({"fixed": 30.0, "variable": 0.1}, 0.40, 0.45, far) is None   # no fit stats


# ── item 4 / 8b: D&A split as filed -- depreciation on net PP&E, amortisation on intangibles ex-goodwill; a guided
#    EBITDA year's EBIT is that EBITDA less both (owner, 2026-12-07, second pass) ─────────────────────────────────

_PPE = [{**r, "property_plant_equipment": p, "intangible_assets": ia, "period": pe} for r, p, ia, pe in zip(
    [{"revenue": 34e9, "ebit": 1.6e9, "net_income": 1.1e9, "interest_expense": 110e6, "depreciation_and_amortization": 600e6,
      "capital_expenditure": -900e6, "change_in_working_capital": -200e6, "shares_outstanding": 58e6, "invested_capital": 7e9},
     {"revenue": 38e9, "ebit": 1.9e9, "net_income": 1.3e9, "interest_expense": 110e6, "depreciation_and_amortization": 700e6,
      "capital_expenditure": -1100e6, "change_in_working_capital": -250e6, "shares_outstanding": 56e6, "invested_capital": 7.5e9},
     {"revenue": 42e9, "ebit": 1.2e9, "net_income": 0.75e9, "interest_expense": 120e6, "depreciation_and_amortization": 800e6,
      "capital_expenditure": -1300e6, "change_in_working_capital": -100e6, "shares_outstanding": 52e6, "invested_capital": 8e9}],
    [3.0e9, 3.5e9, 4.5e9], [1.2e9, 1.0e9, 0.8e9], ["2023-12-31", "2024-12-31", "2025-12-31"])]
#: the filing's split (SEC companyfacts shape): FY2025 depreciation 650m + amortisation 150m = D&A 800m
_FILED = {"source": "sec_companyfacts", "facts": {
    "depreciation": [{"value": 650e6, "period_end": "2025-12-31"}, {"value": 570e6, "period_end": "2024-12-31"}],
    "amortization_of_intangibles": [{"value": 150e6, "period_end": "2025-12-31"}, {"value": 130e6, "period_end": "2024-12-31"}],
    "intangibles_ex_goodwill": [{"value": 0.8e9, "period_end": "2025-12-31"}, {"value": 1.0e9, "period_end": "2024-12-31"}]}}
_EB = {"fiscal_year_1": "FY2026", "fiscal_year_2": "FY2027", "confidence": "MEDIUM",
       "estimates": {"base": {"revenue_growth_fy1": 0.10, "revenue_growth_fy2": 0.08, "ebitda_margin_fy1": 0.08, "ebitda_margin_fy2": 0.09}}}


def _series(split=True):
    s = copy.deepcopy(_PPE)
    if split:
        assert gf.attach_filed_da_split(s, _FILED) == 2
    return s


def _ebfc(series):
    return gf.build_forecast(_EB, scenario="base", series=series, profile_name="Capital Goods", sector="Industrials",
                             wacc=0.08, tgr=0.025, shares=52e6, net_debt=1e9, spot=100.0, peer_ev_ebitda=9.0, market_growth=0.04)


def test_the_filed_split_gives_each_part_its_own_rate():
    h = gf.history_ratios(_series(), gf.load_cfg())
    assert h["dep"] == pytest.approx(650e6) and h["amort"] == pytest.approx(150e6)
    assert h["dep_rate_avg_ppe"] == pytest.approx(650e6 / ((4.5e9 + 3.5e9) / 2))
    assert h["amort_rate_avg_intangibles"] == pytest.approx(150e6 / ((0.8e9 + 1.0e9) / 2))
    assert h["intangibles_ex_goodwill"] == pytest.approx(0.8e9) and "filed" in h["da_split_source"]
    # one filed line and the D&A total: the other is the identity D&A - it
    s = copy.deepcopy(_PPE)
    s[-1]["depreciation"] = 650e6
    h2 = gf.history_ratios(s, gf.load_cfg())
    assert h2["amort"] == pytest.approx(800e6 - 650e6)


def test_depreciation_rolls_ppe_amortisation_runs_off_intangibles_and_ebitda_is_the_guided_ebitda(monkeypatch):
    monkeypatch.setenv("DA_PPE_ROLLFORWARD", "on")
    fc = _ebfc(_series())
    h, sch = fc["history"], fc["da_schedule"]
    assert sch["mode"] == "filed split" and sch["ebitda_basis"] is True
    rd, ra = h["dep_rate_avg_ppe"], h["amort_rate_avg_intangibles"]
    ppe, intg = 4.5e9, 0.8e9
    for t, r in enumerate(fc["rows"]):
        g = r["capex_growth"]
        dep = rd * (ppe + g / 2)                                              # depreciation_t = r_dep x average PP&E
        am = min(ra * intg, intg)                                             # amortisation_t = r_amort x opening intangibles
        assert sch["depreciation"][t] == pytest.approx(dep) and sch["amortisation"][t] == pytest.approx(am)
        assert r["da"] == pytest.approx(dep + am) and r["amortisation"] == pytest.approx(am)
        assert r["capex"] == pytest.approx(dep + g) and r["capex_maintenance"] == pytest.approx(dep)
        ppe += r["capex"] - dep                                               # PP&E_t = PP&E_t-1 + capex - depreciation
        intg -= am                                                            # no additions assumed
    assert sch["ppe_end"] == pytest.approx(ppe) and sch["intangibles_end"] == pytest.approx(intg)
    for t, m in ((1, 0.08), (2, 0.09)):
        r = fc["rows"][t - 1]
        assert (r["ebit"] + r["da"]) / r["revenue"] == pytest.approx(m)       # EBIT = guided EBITDA - (dep + amort)
    T = fc["horizon_years"]
    mT = fc["rows"][T - 1]["ebit"] / fc["rows"][T - 1]["revenue"]
    assert fc["rows"][T]["ebit"] / fc["rows"][T]["revenue"] == pytest.approx(mT, abs=0.05)


def test_no_filed_split_keeps_the_earlier_roll_and_says_why(monkeypatch):
    monkeypatch.setenv("DA_PPE_ROLLFORWARD", "on")
    fc = _ebfc(_series(split=False))
    sch = fc["da_schedule"]
    assert sch["mode"] == "rolled from last year's D&A over a default life"
    assert "do not split D&A" in sch["reason"]
    r1 = fc["rows"][0]
    assert r1["ebit"] / r1["revenue"] == pytest.approx(0.08 - 800e6 / 42e9)  # the earlier D&A-share conversion
    assert r1["da"] == pytest.approx(800e6)                                   # last year's D&A, rolled
    assert any("do not split D&A" in s.get("detail", "") for s in fc["steps"])
    # no ratio decides it: a D&A far above PP&E (the case the first pass cut off at a rate of 1) is simply unsplit
    s = _series(split=False)
    for r in s:
        r["property_plant_equipment"] = 0.5e9
    assert gf.history_ratios(s, gf.load_cfg())["dep_rate_avg_ppe"] is None


def test_the_d_and_a_kill_switch_restores_the_earlier_roll_even_with_a_split(monkeypatch):
    monkeypatch.setenv("DA_PPE_ROLLFORWARD", "off")
    fc = _ebfc(_series())
    assert fc["da_schedule"]["mode"] != "filed split" and "switched off" in fc["da_schedule"]["reason"]
    r1 = fc["rows"][0]
    assert r1["ebit"] / r1["revenue"] == pytest.approx(0.08 - 800e6 / 42e9)


def test_the_filed_split_lands_on_the_row_of_its_fiscal_year():
    s = copy.deepcopy(_PPE)
    s[-1]["period"] = "2025-12-28"                                           # a 52/53-week year end
    assert gf.attach_filed_da_split(s, _FILED) == 2
    assert s[-1]["depreciation"] == 650e6 and s[0].get("depreciation") is None
    assert gf.attach_filed_da_split(copy.deepcopy(_PPE), None) == 0


def test_sec_companyfacts_carries_the_d_and_a_split():
    from src.filings import sec_facts as sf
    def fact(v, end, start="2025-01-01"):
        return {"val": v, "end": end, "start": start, "form": "10-K", "fy": 2025, "accn": "0001-25-000001", "filed": "2026-02-20"}
    usd = lambda *xs: {"units": {"USD": list(xs)}}                            # noqa: E731
    doc = {"cik": 1, "entityName": "X", "facts": {"us-gaap": {
        "Revenues": usd(fact(42e9, "2025-12-31")), "NetIncomeLoss": usd(fact(1e9, "2025-12-31")),
        "Depreciation": usd(fact(650e6, "2025-12-31")), "AmortizationOfIntangibleAssets": usd(fact(150e6, "2025-12-31")),
        "IntangibleAssetsNetExcludingGoodwill": usd({**fact(0.8e9, "2025-12-31"), "start": None})}}}
    rec = sf.parse_companyfacts(doc)
    f = rec["facts"]
    assert f["depreciation"][0]["value"] == 650e6 and f["amortization_of_intangibles"][0]["value"] == 150e6
    assert f["intangibles_ex_goodwill"][0]["value"] == 0.8e9

# ── item 2: check 7 compares like for like -- the Model's FCFF (gate, floor, cap) against the DCF's FCF ──────

def test_check_seven_builds_model_fcff_and_the_integrity_flag_reads_all_ok():
    pytest.importorskip("formulas")
    import os
    import tempfile
    from openpyxl import load_workbook
    from src.utils.valuation_workbook import build_workbook
    _ts = _load("_ts_1207b", _HERE / "test_three_statement.py")
    _wbt = _load("_wbt_1207b", _HERE / "test_valuation_workbook.py")
    _tie = _load("_tie_1207b", _HERE.parent / "scripts" / "workbook_tieout.py")
    blob = build_workbook(_ts._payload_with_statements(), "MOH", load_statements=_wbt._statements)
    wb = load_workbook(io.BytesIO(blob))
    m = wb["Model"]
    fcff = next(c.row for c in m["A"] if str(c.value).startswith("Model FCFF = EBIT"))
    assert "*(1-" in str(m.cell(row=fcff, column=4).value)                      # EBIT x (1 - tax) + D&A - capex - NWC
    if "DCF" in wb.sheetnames:
        chk = next(c.row for c in m["A"] if str(c.value).startswith("7. DCF tie"))
        assert "0.0000005" not in str(m.cell(row=chk, column=4).value)          # the tolerance is a named constant
    with tempfile.TemporaryDirectory() as td:
        path = os.path.join(td, "moh.xlsx")
        with open(path, "wb") as fh:
            fh.write(blob)
        rows = _tie._checks(path)
    flags = {c: v for s, c, v in rows if s == "Checks"}
    assert flags["F5"] == "ALL OK", flags
