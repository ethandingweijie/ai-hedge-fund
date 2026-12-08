"""Owner, 2026-12-08 (cap audit): no FCF-margin cap, no sector floor; a NEGATIVE terminal margin gets NO terminal value.

The first rule (decline the DCF) removed the most pessimistic leg and raised IVs in the guidance-inclusive A/B (CRWD
+134%, 09868.HK +29.5%), so the owner chose to keep the leg and drop only the perpetuity of the burn.

The A/B on 43 names (same inputs, limits on vs off) showed the cap bound on one name (V bull, +1.6%) and the floors
hid two defects: ANT's bear value fell back onto the DCF the engine had disabled (-11.98 floored, -468.26 unfloored),
and 09866.HK's floored terminal margin manufactured a +14.6% Year-10 ROIC (-152% as modelled) that the growth-premium
gate read as quality and turned into a discount on its multiples.
"""
from __future__ import annotations

import inspect

import pytest

from src.agents.analysis import dcf_agent as d


def _run(margin: float, floor=None, **kw):
    return d._project_dcf(revenue_base=1_000.0, fcf_margin_base=margin, growth_rate=0.0, margin_delta_per_year=0.0,
                          wacc=0.08, tgr=0.02, fcf_floor=floor, net_debt=0.0, shares=1.0, **kw)


def test_no_cap_and_no_floor_on_a_new_run():
    assert d._FCF_MARGIN_CAP is None
    _, _, _, hi = _run(0.75)
    assert all(r["fcf_margin"] == pytest.approx(0.75) for r in hi)
    _, _, _, lo = _run(-0.40)
    assert all(r["fcf_margin"] == pytest.approx(-0.40) for r in lo)


def test_engine_records_no_floor_and_no_cap():
    src = inspect.getsource(d.run_dcf_agent)
    assert "fcf_floor: Optional[float] = None" in src
    assert '"fcf_margin_cap": _FCF_MARGIN_CAP' in src


def test_a_negative_terminal_gets_no_terminal_value():
    # owner, 2026-12-08: the explicit years are valued as projected; past them no perpetual burn is priced
    iv, pv_fcf, pv_tv, rows = _run(-0.05)
    assert pv_tv == 0.0 and rows[-1]["terminal_value_zeroed"] is True
    assert iv == pytest.approx(pv_fcf) and iv < 0                    # the burn years still count
    # the loss-maker path keeps its own value (F1): its terminal value is priced as projected
    _, _, pv_tv_lm, rows_lm = _run(-0.05, zero_negative_terminal=False)
    assert pv_tv_lm < 0 and rows_lm[-1]["terminal_value_zeroed"] is False


def test_zero_and_positive_terminals_keep_their_terminal_value():
    _, _, pv_tv0, rows0 = _run(0.0)                                  # D8 zero bear: TV of a zero cash flow, kept
    assert pv_tv0 == 0.0 and rows0[-1]["terminal_value_zeroed"] is False
    _, _, _, dust = _run(-1e-15)                                     # float dust is zero
    assert dust[-1]["terminal_value_zeroed"] is False
    _, _, pv_tv, rows = _run(0.10)
    assert pv_tv > 0 and rows[-1]["terminal_value_zeroed"] is False
    # burn years with a positive end keep the terminal value
    _, _, pv_tv_s, rows_s = _run(0.0, margin_schedule=[-0.30] * 9 + [0.02])
    assert pv_tv_s > 0 and rows_s[-1]["terminal_value_zeroed"] is False


def test_the_dcf_stays_in_the_blend_on_a_negative_terminal():
    src = inspect.getsource(d.run_dcf_agent)
    assert '"DCF": None if _dcf_family_disabled else iv_dcf' in src
    assert "zero_negative_terminal=not _lm_path_scn" in src
    cm = inspect.getsource(d._compute_method_value)
    assert 'declined="terminal FCF margin below zero"' not in cm
    assert cm.count('zero_negative_terminal=_pj.get("zero_negative_terminal", True)') == 2


def test_no_leg_never_falls_back_onto_the_refused_dcf():
    src = inspect.getsource(d.run_dcf_agent)
    assert "final_iv = blended_iv if blended_iv is not None else iv_dcf" not in src
    assert "final_iv = blended_iv if blended_iv is not None else 0.0" in src


def test_depleting_asset_leg_has_no_floor():
    cm = inspect.getsource(d._compute_method_value)
    assert "max(float(fcf_margin_base), float(fcf_floor))" not in cm


def test_stored_run_still_reprices_at_its_recorded_floor():
    # estimate overrides re-price a stored run: a recorded floor binds as it did, a None is not a 0% floor
    _, _, _, rows = _run(-0.40, -0.05)
    assert all(r["fcf_margin"] == pytest.approx(-0.05) for r in rows)
    from pathlib import Path
    svc = (Path(__file__).resolve().parents[1] / "app" / "backend" / "services" / "estimate_override_service.py").read_text(encoding="utf-8")
    assert 'float(leg.get("fcf_floor") or 0.0)' not in svc


def test_workbook_cap_follows_the_run():
    from src.utils import valuation_workbook as vw

    class _B:
        margin_cap = vw._WorkbookBuilder.margin_cap if hasattr(vw, "_WorkbookBuilder") else None

    builder = next(c for c in vars(vw).values() if isinstance(c, type) and hasattr(c, "margin_cap") and hasattr(c, "dcf_present"))

    def cap_for(leg):
        obj = builder.__new__(builder)
        obj.scen = lambda s: {"leg_inputs": {"DCF": leg}}
        return builder.margin_cap(obj)

    assert cap_for({"fcf_margin_cap": None}) is None                  # a run priced after 2026-12-08
    assert cap_for({}) == pytest.approx(0.60)                         # a run recorded before the key existed
    assert cap_for({"fcf_margin_cap": 0.6}) == pytest.approx(0.60)
