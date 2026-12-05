"""CFA review 2026-12 (owner-approved rounds 1 and 2): the workbook reproduces the engine and shows its working.

* No numeric literal inside a formula on a calculation sheet (whitelist 0 / 1 / 12 / 100); every driver is a cell.
* No typed "OK" / "ALL OK" anywhere a check is read: every check is a formula that can fail.
* Three flags on Checks (D9): valuation tie-out (C4), model integrity (F5), memo rows (F6, never fail).
* Every engine value the workbook compares against sits on one "Engine reference values" tab; the cells that compare
  link there.
* Capture and carry are rebuilt by the engine's rule (I13); PW-IV = SUMPRODUCT(IV, p) with a Σp = 1 check (I15).
* The three statements reconcile with a live per-year difference for each link, registered under model integrity.
"""
import importlib.util
import io
import os
import re
import tempfile
from pathlib import Path

import pytest
from openpyxl import load_workbook

from src.utils.valuation_workbook import build_workbook

_HERE = Path(__file__).resolve().parent


def _load(name, path):
    spec = importlib.util.spec_from_file_location(name, path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


_wbt = _load("_wbt_r2", _HERE / "test_valuation_workbook.py")
_ts = _load("_ts_r2", _HERE / "test_three_statement.py")
_bm = _load("_bm_r2", _HERE / "test_bank_model.py")
_tie = _load("_tieout_r2", _HERE.parent / "scripts" / "workbook_tieout.py")

_CALC_SKIP = {"Cover", "Checks", "Engine reference values"}
_LINT_OK = {"0", "1", "12", "100"}


def _books():
    return {
        "standard": load_workbook(io.BytesIO(build_workbook(_wbt._run(), "TEST", load_statements=_wbt._statements))),
        "industrial model": load_workbook(io.BytesIO(build_workbook(_ts._payload_with_statements(), "MOH",
                                                                    load_statements=_wbt._statements))),
        "bank model": load_workbook(io.BytesIO(build_workbook(_bm._bank_payload(), "D05.SI",
                                                              load_statements=_wbt._statements))),
    }


@pytest.fixture(scope="module")
def books():
    return _books()


def _literals(formula: str) -> list[str]:
    body = re.sub(r"'[^']*'!\$?[A-Z]+\$?\d+(:\$?[A-Z]+\$?\d+)?|\$?[A-Z]{1,3}\$?\d+", "", formula)
    body = re.sub(r'"[^"]*"', "", body)
    body = re.sub(r"DATE\(\d+,\d+,\d+\)", "", body)
    return re.findall(r"(?<![A-Za-z_\d.])\d+(?:\.\d+)?(?:[eE][-+]?\d+)?", body)


def test_no_numeric_literal_sits_inside_a_formula_on_a_calculation_sheet(books):
    bad = []
    for kind, wb in books.items():
        for ws in wb.worksheets:
            if ws.title in _CALC_SKIP:
                continue
            for row in ws.iter_rows():
                for c in row:
                    if isinstance(c.value, str) and c.value.startswith("="):
                        lits = [n for n in _literals(c.value) if n not in _LINT_OK]
                        if lits:
                            bad.append((kind, ws.title, c.coordinate, c.value[:120], lits))
    assert not bad, bad[:10]


def test_no_check_is_a_typed_ok(books):
    for kind, wb in books.items():
        for ws in wb.worksheets:
            if ws.title in ("Cover",):
                continue
            typed = [c.coordinate for row in ws.iter_rows() for c in row if c.value in ("OK", "ALL OK", "FAIL")]
            assert not typed, (kind, ws.title, typed[:5])


def test_three_flags_and_memo_rows_never_fail(books):
    for kind, wb in books.items():
        ck = wb["Checks"]
        assert ck["C4"].value == '=IF(C5=0,"ALL OK","FAIL")'
        assert ck["F5"].value == '=IF(C6+C7=0,"ALL OK","FAIL")'
        assert str(ck["F6"].value).startswith('=COUNTIF(')
        info = [r for r in range(9, ck.max_row + 1) if ck.cell(row=r, column=1).value == "Information"]
        assert all(ck.cell(row=r, column=6).value == "info" for r in info)


def test_every_engine_reference_lives_on_one_tab_and_the_compared_cells_link_there(books):
    for kind, wb in books.items():
        assert "Engine reference values" in wb.sheetnames, kind
        ref = wb["Engine reference values"]
        assert wb.sheetnames[-1] == "Engine reference values"
        rows = [r for r in range(5, ref.max_row + 1) if ref.cell(row=r, column=2).value]
        assert len(rows) >= 5
        for r in rows:
            tab, coord = ref.cell(row=r, column=2).value, ref.cell(row=r, column=3).value
            assert ref.cell(row=r, column=5).font.color.rgb == "FF7030A0"
            assert wb[tab][coord].value == f"='Engine reference values'!$E${r}", (kind, tab, coord)
        # no purple constant is left anywhere else
        for ws in wb.worksheets:
            if ws.title in ("Engine reference values", "Cover", "Checks"):
                continue
            left = [c.coordinate for row in ws.iter_rows() for c in row
                    if isinstance(c.value, (int, float)) and not isinstance(c.value, bool)
                    and c.font and c.font.color and c.font.color.rgb == "FF7030A0"]
            assert not left, (kind, ws.title, left[:5])


def test_target_rebuilds_capture_carry_and_the_probability_weighted_iv(books):
    t = books["standard"]["Target"]
    labels = {str(t.cell(row=r, column=1).value): r for r in range(1, t.max_row + 1) if t.cell(row=r, column=1).value}
    assert any(str(t.cell(row=r_, column=3).value).startswith("=ROUND(SUMPRODUCT(B5:B7,F5:F7)") for r_ in range(8, 14))
    assert any(str(t.cell(row=r_, column=3).value).startswith("=ROUND(SUMPRODUCT(C5:C7,F5:F7)") for r_ in range(8, 14))
    r = next(v for k, v in labels.items() if k.startswith("Check: scenario probabilities sum to 1"))
    assert t.cell(row=r, column=3).value == "=SUM(F5:F7)-1"
    assert not any("/SUM(F5:F7)" in str(c.value) for row in t.iter_rows() for c in row)
    assert any(k.startswith("Check: capture rebuilt − engine") for k in labels)


def test_the_three_statements_reconcile_per_year_under_model_integrity(books):
    wb = books["industrial model"]
    ck = wb["Checks"]
    descs = [str(ck.cell(row=r, column=4).value) for r in range(9, ck.max_row + 1)
             if ck.cell(row=r, column=1).value == "Integrity"]
    for lab in ("1. Balance", "2a. Cash", "2b. Cash", "3a. Net income", "3b. Retained earnings", "4a. D&A", "4b. PP&E",
                "4c. Intangibles", "4d. Working capital", "5a. Debt", "5b. Financing", "5c. Equity", "5d. Shares",
                "6. Interest", "7. DCF tie"):
        n = sum(1 for d in descs if lab in d)
        assert n == 5 or (lab == "7. DCF tie" and "DCF" not in wb.sheetnames), (lab, n)
    # D10: SBC issues shares (SBC ÷ price) in the share roll
    m = wb["Model"]
    sr = next(c.row for c in m["A"] if str(c.value).startswith("Diluted shares (millions)"))
    assert "SBC ÷ price" in str(m.cell(row=sr, column=1).value)
    sbc = [c.row for c in m["A"] if str(c.value) == "Stock-based compensation"][-1]
    assert f"D{sbc}" in str(m.cell(row=sr, column=4).value)


def test_an_impossible_ebit_above_gross_profit_fails_the_model_integrity_flag():
    pytest.importorskip("formulas")
    p = _ts._payload_with_statements()
    blob = build_workbook(p, "MOH", load_statements=_wbt._statements)
    wb = load_workbook(io.BytesIO(blob))
    m = wb["Model"]
    gm = next(c.row for c in m["A"] if str(c.value).startswith("Gross margin (blank"))
    for col in range(4, 9):
        m.cell(row=gm, column=col).value = 0.01            # below any EBIT margin: gross profit < EBIT (the MU case)
    with tempfile.TemporaryDirectory() as td:
        path = os.path.join(td, "mu_like.xlsx")
        wb.save(path)
        rows = _tie._checks(path)
    flags = {c: v for s, c, v in rows if s == "Checks"}
    assert flags["F5"] == "FAIL" and flags["C6"] >= 1
