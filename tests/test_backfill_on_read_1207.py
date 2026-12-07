"""Backfill of 2026-12-07's fixes to past production runs (owner, 2026-12-07: "backfill all past production runs
with the new changes"). Stored runs are never rewritten: the read path and the exports carry the fixes, and a field
an old run never recorded is either read from what the run did store or said to be not recorded -- never a false
PASS, never a FAIL caused by the missing field, and never a recomputed value."""
import copy
import importlib.util
import io
from pathlib import Path

from openpyxl import load_workbook

from src.agents.analysis import guidance_forecast as gfm
from src.utils.valuation_workbook import build_workbook

_HERE = Path(__file__).resolve().parent


def _load(name, path):
    spec = importlib.util.spec_from_file_location(name, path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


_wbt = _load("_wbt_bf1207", _HERE / "test_valuation_workbook.py")
_ts = _load("_ts_bf1207", _HERE / "test_three_statement.py")


# ── trace step 9 after the LOE overlay ─────────────────────────────────────────

def _loe_gf():
    """A forecast stored before the step-9 fix (LLY cee36530's shape): the overlay replaced growth_schedule and
    recorded loe_index, but step 9 still prints the un-eroded path."""
    return {"growth_schedule": [0.15, 0.16, 0.012, 0.038], "fcf_margin_schedule": [0.315, 0.322, 0.34, 0.348],
            "loe_index": [1.0, 1.0, 0.945317, 0.926428], "inputs": {"fcf_margin_base": 0.114},
            "steps": [{"n": 8, "title": "x", "detail": "y"},
                      {"n": 9, "title": "Hand to the DCF", "detail": "Growth 15.0%, 16.0%, 7.1%, 5.9%; FCF margin 31.5%, "
                                                                     "32.2%, 34.0%, 34.8%. The DCF reads the Model's FCFF."}],
            "invariants": [{"id": 2, "name": "Cash-conversion bounds", "ok": True, "detail": "steady-state 0.9x"}]}


def test_step_9_of_an_old_loe_run_prints_the_stored_schedule_the_dcf_ran_and_keeps_the_d2_sentence():
    gf = _loe_gf()
    assert gfm.step9_after_loe(gf) is True
    s9 = gf["steps"][1]["detail"]
    assert s9.startswith("Growth 15.0%, 16.0%, 1.2%, 3.8%; FCF margin 31.5%, 32.2%, 34.0%, 34.8%.")
    assert gfm.LOE_STEP9_MARK in s9 and "0.95, 0.93" in s9
    assert s9.endswith(" The DCF reads the Model's FCFF.")                       # the D2 sentence stays
    assert "before the LOE overlay" in gf["invariants"][0]["detail"]
    assert gf["growth_schedule"] == [0.15, 0.16, 0.012, 0.038]                    # stored values, never recomputed
    # idempotent: a second read changes nothing
    snap = copy.deepcopy(gf)
    assert gfm.step9_after_loe(gf) is False and gf == snap


def test_a_run_without_an_loe_overlay_is_left_alone_and_trace_on_read_covers_scenarios():
    plain = _loe_gf()
    plain.pop("loe_index")
    snap = copy.deepcopy(plain)
    assert gfm.step9_after_loe(plain) is False and plain == snap
    payload = {"data": {"dcf_range": {"LLY": {"guidance_forecast": _loe_gf(),
                                              "guidance_forecast_scenarios": {"bear": _loe_gf(), "bull": _loe_gf()}},
                                      "X": {"guidance_forecast": snap}}}}
    assert gfm.trace_on_read(payload) == 3
    assert gfm.trace_on_read({"data": None}) == 0                                 # never raises


def test_the_agent_still_re_renders_step_9_after_a_new_overlay():
    gf = _loe_gf()
    gfm.step9_after_loe(gf)
    gf["growth_schedule"] = [0.15, 0.16, 0.0, 0.01]
    assert gfm.step9_after_loe(gf) is False                                       # on read: marked, left as stored
    assert gfm.step9_after_loe(gf, force=True) is True                            # the agent: the new path prints
    assert "0.0%, 1.0%" in gf["steps"][1]["detail"]
    assert gf["steps"][1]["detail"].count(gfm.LOE_STEP9_MARK) == 1


# ── Excel check 7 on runs stored before gate_adjustments ───────────────────────

def _check7(p):
    wb = load_workbook(io.BytesIO(build_workbook(p, "MOH", load_statements=_wbt._statements)))
    ck = wb["Checks"]
    rows = [(ck.cell(row=r, column=1).value, str(ck.cell(row=r, column=4).value)) for r in range(9, ck.max_row + 1)]
    c7 = [(k, d) for k, d in rows if "7. DCF tie" in d]
    labels = [str(c.value) for c in wb["Model"]["A"] if c.value is not None]
    return c7, str(ck["F5"].value), labels


def _with_gf(dfm, acted):
    p = _ts._payload_with_statements()
    gf = p["data"]["dcf_range"]["MOH"].setdefault("guidance_forecast", {})
    gf["invariants"] = [{"id": 2, "name": "Cash-conversion bounds", "ok": not acted,
                         "detail": "steady-state UFCF / net income 1.38x" + ("; ACTED: UFCF held to 1.20x" if acted else ""),
                         **({"acted": True} if acted else {})}]
    if dfm is not None:
        gf["dcf_from_model"] = dfm
    else:
        gf.pop("dcf_from_model", None)
    return p


def test_check_7_without_a_recorded_gate_reads_zero_from_the_run_s_own_invariant_when_no_gate_acted():
    c7, flag, labels = _check7(_with_gf({"used": True, "model_years": 5}, acted=False))
    assert c7
    assert all(k == "Integrity" for k, _ in c7)
    assert flag == '=IF(C6+C7=0,"ALL OK","FAIL")'
    assert any("0 in every year per the run's invariant 2 record" in x for x in labels)


def test_check_7_is_not_recorded_when_the_gate_acted_and_its_size_was_never_stored():
    for dfm in ({"used": True, "model_years": 5}, None):           # the D2 vintage and the pre-D2 vintage
        c7, flag, labels = _check7(_with_gf(dfm, acted=True))
        assert c7
        assert all(k == "Information" for k, _ in c7), c7          # shown, never a FAIL from the missing field
        assert all("not recorded for this run" in d for _, d in c7)
        assert "not recorded for this run" in flag and '"ALL OK"' not in flag   # never a plain PASS over it
        assert any(x.startswith("7. DCF tie") and "not recorded for this run" in x for x in labels)


def test_a_recorded_gate_and_a_recorded_d2_not_used_keep_the_check():
    c7, flag, _ = _check7(_with_gf({"used": True, "gate_adjustments": [0.0] * 5}, acted=True))
    assert c7
    assert all(k == "Integrity" for k, _ in c7) and flag == '=IF(C6+C7=0,"ALL OK","FAIL")'
    c7, flag, _ = _check7(_with_gf({"used": False, "reason": "model invariants failed"}, acted=True))
    assert c7
    assert all(k == "Integrity" for k, _ in c7) and flag == '=IF(C6+C7=0,"ALL OK","FAIL")'


# ── associates' income stored in the valuation currency (before 2026-12-05) ─────

def _fx_legacy_run(fx=1.1756, nu=0.0671, bug=True):
    """00700.HK 7b9dde02's shape: CNY statements, HKD valuation; the stored associates' line is nu x revenue x fx."""
    from src.agents.analysis import three_statement as ts
    raw = _ts._rd_raw([0.10, 0.10, 0.11, 0.12, 0.12])
    op = ts.opening_from_raw(raw)
    a = {k: v for k, v in ts.assumptions_from_history(raw, {}).items() if k not in ("opex_ratio", "rnd_pct", "opex_cost")}
    a["opex_ex_da_ratio"] = {"value": 0.27, "source": "history"}
    rev0 = 100.0 * 1.1 ** 4 * fx                                          # valuation currency
    rows = []
    for t in range(5):
        rv = rev0 * 1.05 ** (t + 1)
        rows.append({"year": t + 1, "revenue": rv, "ebit": 0.25 * rv, "da": (8.0 + t) * fx, "capex": (9.0 + t) * fx,
                     "delta_nwc": 1.0 * fx, "growth": 0.05, "non_operating_income": nu * rv * (fx if bug else 1.0)})
    th = ts.build({"rows": rows, "history": {"tax_rate": 0.2}}, op, a, fx=fx)
    th["income"].pop("opex", None); th["income"].pop("rnd", None); th["income"].pop("sga_other", None)
    th["income"]["opex_ex_da"] = [0.0] * 5
    return raw, {"three_statements": th, "forecast_context": {"statement_assumptions": a, "history": {"tax_rate": 0.2}},
                 "guidance_forecast": {"history": {"non_operating_ratio_used": nu}}}


def test_associates_stored_in_the_valuation_currency_are_restated_to_the_statement_currency_on_read():
    import pytest
    from src.agents.analysis import three_statement as ts
    raw, dr = _fx_legacy_run()
    old = copy.deepcopy(dr["three_statements"])
    r_old = [x / r for x, r in zip(old["income"]["associates_income"], old["income"]["revenue"])]
    assert r_old[0] == pytest.approx(0.0671 * 1.1756)                     # the defect as stored
    assert ts.refresh_on_read(dr, raw) is True
    new = dr["three_statements"]
    assert [x / r for x, r in zip(new["income"]["associates_income"], new["income"]["revenue"])] == pytest.approx([0.0671] * 5)
    assert "associates_fx_corrected" in new and new["reconciliation"]["ok"]
    for d, k in (("income", "revenue"), ("income", "ebit"), ("cashflow", "capex"), ("cashflow", "da")):
        assert new[d][k] == pytest.approx(old[d][k])                       # every line the DCF read is held
    assert new["income"]["net_income"][0] < old["income"]["net_income"][0]


def test_a_run_whose_associates_are_already_in_the_statement_currency_is_not_restated():
    from src.agents.analysis import three_statement as ts
    raw, dr = _fx_legacy_run(bug=False)
    old_ni = list(dr["three_statements"]["income"]["net_income"])
    assert ts.refresh_on_read(dr, raw) is True
    assert "associates_fx_corrected" not in dr["three_statements"]
    assert dr["three_statements"]["income"]["net_income"] == old_ni or all(
        abs(x - y) <= 1.0 for x, y in zip(dr["three_statements"]["income"]["net_income"], old_ni))
    raw, dr = _fx_legacy_run(fx=1.0)                                       # no FX: nothing to restate
    assert ts.refresh_on_read(dr, raw) is True and "associates_fx_corrected" not in dr["three_statements"]


# ── bank / insurer year labels ─────────────────────────────────────────────────

def _bank_dr(labels=None, opening_scale=1.0):
    """U11.SI c813b541's shape: a bank model whose opening carried no fiscal year, so it printed FY+1E..FY+5E."""
    s = opening_scale                                       # the opening may be in the valuation currency
    return {"three_statements": {"kind": "bank", "fy_labels": labels or [f"FY+{k}E" for k in range(1, 6)],
                                 "opening": {"fy_label": "", "fiscal_year": None, "total_assets": 572.061e9 * s,
                                             "equity": 48.5e9 * s, "net_income": 4.682e9 * s},
                                 "rows": {"net_income": [5e9] * 5}}}


_BANK_RAW = {"FY2025 (Latest)": {"total_assets": 572.061e9, "net_income": 4.682e9},            # no equity on the latest row
             "FY2024": {"total_assets": 537.664e9, "shareholders_equity": 49.733e9, "net_income": 6.045e9}}


def test_a_bank_model_stored_with_relative_labels_gets_the_run_s_own_fiscal_years_on_read():
    from src.agents.analysis import three_statement as ts
    for scale in (1.0, 7.84):                                                     # SGD as filed; HKD-converted
        dr = _bank_dr(opening_scale=scale)
        rows = copy.deepcopy(dr["three_statements"]["rows"])
        assert ts.label_bank_years_on_read(dr, _BANK_RAW) is True
        th = dr["three_statements"]
        assert th["fy_labels"] == ["FY2026E", "FY2027E", "FY2028E", "FY2029E", "FY2030E"]
        assert "FY2025" in th["fy_labels_basis"] and th["rows"] == rows           # labels only
        assert ts.label_bank_years_on_read(dr, _BANK_RAW) is False                # idempotent


def test_bank_labels_stay_relative_without_a_unique_match_and_concrete_labels_are_never_touched():
    from src.agents.analysis import three_statement as ts
    dr = _bank_dr()
    assert ts.label_bank_years_on_read(dr, {"FY2024": _BANK_RAW["FY2024"]}) is False
    assert dr["three_statements"]["fy_labels"][0] == "FY+1E"
    dup = {**_BANK_RAW, "FY2023": dict(_BANK_RAW["FY2025 (Latest)"])}           # two years match: no guess
    assert ts.label_bank_years_on_read(_bank_dr(), dup) is False
    dr = _bank_dr(labels=["FY2026E", "FY2027E"])
    # concrete labels are never touched; an opening stored without its year takes the one before FY+1 (sanity 2026-12-07)
    assert ts.label_bank_years_on_read(dr, _BANK_RAW) is True
    assert dr["three_statements"]["fy_labels"] == ["FY2026E", "FY2027E"]
    assert dr["three_statements"]["opening"]["fy_label"] == "FY2025" and dr["three_statements"]["opening"]["fiscal_year"] == 2025
    assert ts.label_bank_years_on_read(dr, _BANK_RAW) is False                    # idempotent
    wc = {"three_statements": {"fy_labels": ["FY+1E"], "income": {}}}
    assert ts.label_bank_years_on_read(wc, _BANK_RAW) is False and wc["three_statements"]["fy_labels"] == ["FY+1E"]
    assert ts.label_bank_years_on_read(None, _BANK_RAW) is False


# ── PDF sources: brief markers with no footnote, cut-short URLs ────────────────

def test_a_brief_marker_with_no_footnote_prints_as_unresolved_never_as_another_source_s_number():
    from src.utils import pdf_report as pr
    reg = {"brief_refs": {"9": "sA", "62": None}, "items": [{"id": "sA", "n": 1}]}
    out = pr._unresolved_brief_markers("a [9] b [62] c [85] d [x](http://e.com) [2B.3]", reg)
    assert out == "a [9] b [62] c [?] d [x](http://e.com) [2B.3]"                # 9 and 62 left to the renumbering
    assert pr._unresolved_brief_markers("fallback [12] text", None) == "fallback [?] text"
    from src.utils.source_registry import replace_brief_markers
    assert replace_brief_markers(out, reg).startswith("a [1] b [?] c [?]")


def test_a_cut_short_source_url_prints_as_text_not_as_a_link():
    from reportlab.lib.styles import ParagraphStyle, getSampleStyleSheet
    from src.utils import pdf_report as pr
    styles = getSampleStyleSheet()
    styles.add(ParagraphStyle("RptSource", parent=styles["Normal"]))
    styles.add(ParagraphStyle("RptSubsection", parent=styles["Normal"]))
    reg = {"items": [{"n": 1, "id": "a", "title": "Micron press release", "type_label": "Company results releases",
                      "url": "https://investors.micron.com/news/press-release/2026/..."},
                     {"n": 2, "id": "b", "title": "10-K", "type_label": "Company filings",
                      "url": "https://www.sec.gov/Archives/edgar/data/723125/"}]}
    flow = pr._sources_section({"MU": reg}, styles, 500.0)
    texts = []
    for f in flow:
        for row in getattr(f, "_cellvalues", []) or []:
            texts += [getattr(c, "text", "") for c in row]
    cut = next(t for t in texts if "micron.com" in t)
    ok = next(t for t in texts if "sec.gov" in t)
    assert "<link" not in cut and "cut short" in cut
    assert '<link href="https://www.sec.gov/Archives/edgar/data/723125/"' in ok


# ── the read path ──────────────────────────────────────────────────────────────

def test_get_run_result_re_renders_step_9_on_read_and_never_moves_a_published_figure(monkeypatch):
    import json
    from app.backend.services import analysis_service as svc
    from app.backend.services import estimate_override_service as eo
    stored = {"ticker": "LLY", "decisions": {"LLY": {"action": "SELL"}},
              "data": {"tickers": ["LLY"], "dcf_range": {"LLY": {"base": {"iv": 512.3}, "12m_targets": {"base": 600.0},
                                                                 "guidance_forecast": _loe_gf()}}}}
    monkeypatch.setattr(svc, "_ensure_web_runs_table", lambda: None)
    monkeypatch.setattr(svc, "_fetch_one", lambda sql, params=None: {"full_result_json": json.dumps(stored), "user_id": None,
                                                                     "run_at": "2026-12-03T15:58:00"})
    monkeypatch.setattr(svc, "_hydrate_financial_statements", lambda run_id, payload: None)
    monkeypatch.setattr(eo, "apply_saved", lambda run_id, payload: payload)
    out = svc.get_run_result("run-lly")
    dr = out["data"]["dcf_range"]["LLY"]
    assert gfm.LOE_STEP9_MARK in dr["guidance_forecast"]["steps"][1]["detail"]
    assert dr["base"] == {"iv": 512.3} and dr["12m_targets"] == {"base": 600.0}
    assert out["decisions"]["LLY"]["action"] == "SELL"
