"""The workbook's bank model rebuild fades unguided loan growth exactly as bank_model.build_bank does (2026-12-24)."""
import importlib.util
import io
from pathlib import Path

import pytest
from openpyxl import load_workbook

from src.agents.analysis import bank_model as bmod
from src.utils.valuation_workbook import build_workbook

_spec = importlib.util.spec_from_file_location("_bm_fade", Path(__file__).resolve().parent / "test_bank_model.py")
_bm = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(_bm)


def _payload(terminal=0.0229):
    p = _bm._bank_payload()
    dr = p["data"]["dcf_range"]["D05.SI"]
    a = dr["three_statements"]["assumptions"]
    if terminal is not None:
        a["asset_growth_terminal"] = {"value": terminal, "source": "GGM leg: terminal growth", "needed_for": "x"}
    m = bmod.build_bank(dr["three_statements"]["opening"], a, scenario="base")
    m["coverage"] = bmod.coverage(m)
    dr["three_statements"] = m
    return p, m


def _growth(terminal):
    """The Asset growth row evaluated by hand from its cells: start, terminal and the COLUMNS() fraction."""
    p, m = _payload(terminal)
    ws = load_workbook(io.BytesIO(build_workbook(p, "D05.SI", load_statements=_bm._wbt._statements)))["Model"]
    row = [c.row for c in ws["A"] if c.value == "Asset growth"][0]
    return [str(ws.cell(row=row, column=4 + i).value) for i in range(5)], m, ws


def test_the_fade_is_in_the_growth_formula_only_when_the_model_fades():
    f, _, _ = _growth(0.0229)
    assert "COLUMNS(" not in f[0] and all("COLUMNS(" in x for x in f[1:])
    f, _, _ = _growth(None)
    assert not any("COLUMNS(" in x for x in f)


@pytest.mark.parametrize("terminal", [0.0229, None])
def test_the_rebuild_equals_the_engine(terminal, tmp_path):
    formulas = pytest.importorskip("formulas")
    p, m = _payload(terminal)
    path = tmp_path / "b.xlsx"
    path.write_bytes(build_workbook(p, "D05.SI", load_statements=_bm._wbt._statements))
    ws = load_workbook(path)["Model"]
    rows = {str(c.value): c.row for c in ws["A"] if c.value is not None}
    sol = formulas.ExcelModel().loads(str(path)).finish().calculate()
    cells = {k.upper(): v for k, v in sol.items() if isinstance(k, str)}

    def val(label, i):
        ref = f"'[{path.name.upper()}]MODEL'!{'DEFGH'[i]}{rows[label]}"
        return float(cells[ref].value[0, 0])
    for i in range(5):
        assert val("Asset growth", i) == pytest.approx(m["rows"]["asset_growth"][i], abs=1e-9)
        assert val("Net income", i) * 1e6 == pytest.approx(m["rows"]["net_income"][i], rel=1e-6)
