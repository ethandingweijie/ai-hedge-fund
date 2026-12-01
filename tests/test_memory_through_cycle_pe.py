"""Owner decision D-new-5 (approved 2026-12-01): the memory `P/E (norm)` leg prices the subject's own cycle-average EPS
on the basket's THROUGH-CYCLE P/E (price / ten-year average EPS per peer, median, subject excluded) -- one basis on
both sides. Before, a peak trailing P/E (4-9x) multiplied a mid-cycle EPS. MEMORY_TC_PE=off restores the old leg.
"""
from __future__ import annotations

from datetime import datetime, timedelta, timezone

import pytest

from src.agents.analysis import dcf_agent
from src.data import regional_comps as rc
from src.data import through_cycle_pe as tc

MEM = "Memory / DRAM-NAND"
KTH = "Korean Tech Hardware"


def _rows(eps_by_year: dict, ccy: str = "KRW", shares: float = 1e9) -> list[dict]:
    return [{"fiscal_year": str(y), "period": f"{y}-12-31", "eps": e, "eps_diluted": e,
             "shares_diluted": (shares if e is not None else 0), "reported_currency": ccy}
            for y, e in sorted(eps_by_year.items())]


# ── the definition ──────────────────────────────────────────────────────────

def test_window_and_minimum_are_the_recommended_ones():
    assert tc.WINDOW_YEARS == 10 and tc.MIN_YEARS == 8
    assert tc.PROFILES == {"Memory / DRAM-NAND", "Memory-led Tech Conglomerate (SOTP)"}
    assert set(tc.BASKETS) == {MEM, KTH}


def test_cycle_average_is_the_mean_of_the_last_ten_reported_eps():
    rows = _rows({y: float(y - 2010) for y in range(2011, 2026)})       # 15 years: 1..15
    c = tc.cycle_average_eps(rows, listing_ccy="KRW")
    assert c["ok"] and c["n"] == 10 and (c["fy_first"], c["fy_last"]) == ("2016", "2025")
    assert c["eps"] == pytest.approx(sum(range(6, 16)) / 10)            # 10.5


def test_loss_years_stay_in_the_average():
    eps = {2016: 4.0, 2017: 15.0, 2018: 22.0, 2019: 3.0, 2020: 7.0, 2021: 14.0, 2022: 3.0, 2023: -13.0,
           2024: 28.0, 2025: 60.0}
    c = tc.cycle_average_eps(_rows(eps), listing_ccy="KRW")
    assert c["eps"] == pytest.approx(sum(eps.values()) / 10)


def test_years_without_a_share_count_carry_no_eps_and_can_exclude_a_short_history():
    """Kioxia: FMP's FY2016, FY2017 and FY2020 rows (Toshiba Memory carve-out, LBO years) carry no diluted share
    count, so seven of the ten years have a per-share figure -- under the eight-year minimum."""
    eps = {2016: None, 2017: None, 2018: 7.18, 2019: -103.07, 2020: None, 2021: 65.5, 2022: -85.42,
           2023: -150.71, 2024: 173.32, 2025: 336.38}
    c = tc.cycle_average_eps(_rows(eps, "JPY"), listing_ccy="JPY")
    assert not c["ok"] and c["n"] == 7 and "minimum 8" in c["reason"]


def test_non_positive_average_is_excluded():
    eps = {y: (-5.0 if y % 2 else 2.0) for y in range(2016, 2026)}
    c = tc.cycle_average_eps(_rows(eps), listing_ccy="KRW")
    assert not c["ok"] and "not positive" in c["reason"]


def test_eps_is_restated_in_the_listing_currency():
    rows = _rows({y: 2.0 for y in range(2016, 2026)}, "USD")
    c = tc.cycle_average_eps(rows, listing_ccy="HKD", fx_lookup=lambda a, b: 7.8 if (a, b) == ("USD", "HKD") else None)
    assert c["ok"] and c["eps"] == pytest.approx(15.6) and c["fx"] == pytest.approx(7.8)
    assert c["eps_currency"] == "USD" and c["currency"] == "HKD"
    # the engine's own rate wins for the subject
    assert tc.cycle_average_eps(rows, listing_ccy="HKD", fx=7.0)["eps"] == pytest.approx(14.0)
    # no rate: no figure, never a silent 1.0
    nofx = tc.cycle_average_eps(rows, listing_ccy="HKD", fx_lookup=lambda a, b: None)
    assert not nofx["ok"] and "rate" in nofx["reason"]


def test_peer_reading_is_price_over_cycle_eps_with_its_inputs():
    rows = _rows({y: 10.0 for y in range(2016, 2026)}, "USD")
    cell = tc.peer_reading("MU", rows, 600.0, as_of="2026-12-01T00:00:00+00:00")
    assert cell["value"] == pytest.approx(60.0) and cell["in_band"] is True
    assert (cell["price"], cell["eps"], cell["currency"], cell["n"]) == (600.0, 10.0, "USD", 10)
    assert cell["years"][0] == ["2016", 10.0] and cell["as_of"].startswith("2026-12-01")
    short = tc.peer_reading("285A.T", rows[-5:], 9480.0)
    assert short["value"] is None and short["in_band"] is False and "minimum" in short["excluded"]


def test_kill_switch(monkeypatch):
    assert tc.enabled()
    for v in ("off", "0", "false", "no", "OFF"):
        monkeypatch.setenv("MEMORY_TC_PE", v)
        assert not tc.enabled()
    monkeypatch.setenv("MEMORY_TC_PE", "on")
    assert tc.enabled()


# ── the stored basket ───────────────────────────────────────────────────────

#: the derivation of 2026-12-01 (price / ten-year mean diluted EPS)
TC = {"MU": (690.46, 11.396), "2408.TW": (369.0, 5.071), "000660.KS": (1260000.0, 14417.26),
      "005930.KS": (193200.0, 5025.12), "066570.KS": (152700.0, 5250.4), "011070.KS": (310000.0, 16874.9),
      "009150.KS": (941000.0, 7488.8), "000990.KS": (75700.0, 5088.6)}


def _cell(sym):
    p, e = TC[sym]
    return {"value": round(p / e, 6), "in_band": True, "price": p, "eps": e, "currency": "X", "n": 10,
            "fy_first": "2016", "fy_last": "2025", "years": [], "as_of": "2026-12-01T00:00:00+00:00"}


@pytest.fixture
def store(tmp_path, monkeypatch):
    monkeypatch.delenv("DATABASE_URL", raising=False)
    monkeypatch.setenv("RUN_ARCHIVE_PATH", str(tmp_path / "t.db"))
    from src.data import db as _db
    monkeypatch.setattr(_db, "get_db_path", lambda: str(tmp_path / "t.db"))
    _db.close_all_connections()
    monkeypatch.setattr(rc, "_tables_ready_key", None, raising=False)
    rows = []
    for sym in rc.CROSS_MARKET_BASKETS[MEM]["symbols"]:
        cell = _cell(sym) if sym in TC else {"value": None, "in_band": False, "n": 7,
                                             "excluded": "7 of the last 10 fiscal years carry a reported EPS (minimum 8)"}
        rows.append({"level": "profile", "key": MEM, "cohort": "all", "symbol": sym, "name": sym, "market_cap": 1e12,
                     "metrics": {"pe": {"value": 5.0, "in_band": True}, "pe_tc": cell}})
    for sym in rc.CROSS_MARKET_BASKETS[KTH]["symbols"]:
        cell = _cell(sym) if sym in TC else {"value": None, "in_band": False, "n": 10,
                                             "excluded": "cycle-average EPS is not positive"}
        rows.append({"level": "profile", "key": KTH, "cohort": "all", "symbol": sym, "name": sym, "market_cap": 1e12,
                     "metrics": {"pe": {"value": 12.0, "in_band": True}, "pe_tc": cell}})
    rc.save_members(rc.CROSS_MARKET_EXCHANGE, rows, datetime.now(timezone.utc).isoformat())
    yield
    _db.close_all_connections()


def _pe(sym):
    p, e = TC[sym]
    return p / e


def test_sk_hynix_prices_on_the_median_without_itself_and_kioxia_is_named(store):
    b = rc.through_cycle_pe_basket(MEM, exclude="000660.KS")
    used = [m["symbol"] for m in b["members_used"]]
    assert set(used) == {"MU", "2408.TW", "005930.KS"} and b["subject_excluded"] is True
    assert b["value"] == pytest.approx(sorted(_pe(s) for s in used)[1], abs=1e-4)          # MU, ~60.6x
    assert [x["symbol"] for x in b["excluded"]] == ["285A.T"] and "minimum 8" in b["excluded"][0]["reason"]
    m = next(x for x in b["members_used"] if x["symbol"] == "MU")
    assert (m["price"], m["eps"]) == TC["MU"] and (b["window"], b["min_years"]) == (10, 8)


def test_kioxia_as_subject_takes_the_four_makers(store):
    b = rc.through_cycle_pe_basket(MEM, exclude="285A.T")
    assert b["peer_count"] == 4
    vals = sorted(_pe(s) for s in ("MU", "2408.TW", "000660.KS", "005930.KS"))
    assert b["value"] == pytest.approx((vals[1] + vals[2]) / 2, abs=1e-4)


def test_us_memory_names_read_the_same_basket(store):
    """The US label has no through-cycle P/E on this basis, so MU and the storage pins take this one leg here."""
    assert rc.through_cycle_pe_basket(MEM, exclude="WDC")["peer_count"] == 4
    assert "MU" not in [m["symbol"] for m in rc.through_cycle_pe_basket(MEM, exclude="MU")["members_used"]]


def test_samsung_blends_the_two_through_cycle_medians_and_the_preferred_excludes_its_common(store):
    for t in ("005930.KS", "005935.KS"):
        b = rc.through_cycle_pe_basket("Memory-led Tech Conglomerate (SOTP)", exclude=t)
        mem = sorted(_pe(s) for s in ("MU", "2408.TW", "000660.KS"))[1]
        kth = sorted(_pe(s) for s in ("066570.KS", "011070.KS", "009150.KS", "000990.KS"))
        kth_med = (kth[1] + kth[2]) / 2
        assert b["value"] == pytest.approx(0.68 * mem + 0.32 * kth_med, abs=2e-4)
        assert "005930.KS" not in [m["symbol"] for m in b["members_used"]]
        assert [p["part"] for p in b["blend"]] == [MEM, KTH]
        assert {x["symbol"] for x in b["excluded"]} == {"285A.T", "034220.KS"}            # Kioxia, LG Display
        assert all(m.get("part") in (MEM, KTH) for m in b["members_used"])


def test_below_the_floor_or_stale_is_no_basket(store, monkeypatch):
    monkeypatch.setitem(rc.BASKET_FLOORS, MEM, 4)
    assert rc.through_cycle_pe_basket(MEM, exclude="000660.KS") == {}          # three left against a floor of four
    monkeypatch.setitem(rc.BASKET_FLOORS, MEM, 3)
    old = (datetime.now(timezone.utc) - timedelta(days=30)).isoformat()
    from src.data import db as _db
    _db.execute("UPDATE regional_comps_members SET computed_at = ? WHERE exchange = ?", [old, rc.CROSS_MARKET_EXCHANGE])
    assert rc.through_cycle_pe_basket(MEM, exclude="000660.KS") == {}


def test_refresh_stores_the_reading_on_basket_members_only(tmp_path, monkeypatch):
    monkeypatch.delenv("DATABASE_URL", raising=False)
    monkeypatch.setenv("RUN_ARCHIVE_PATH", str(tmp_path / "r.db"))
    from src.data import db as _db
    monkeypatch.setattr(_db, "get_db_path", lambda: str(tmp_path / "r.db"))
    _db.close_all_connections()
    monkeypatch.setattr(rc, "get_fmp_classification", lambda s: {})
    asked = []

    def tc_fetch(sym, as_of):
        asked.append(sym)
        return {"value": 42.0, "in_band": True, "as_of": as_of}
    rc.refresh_cross_market_baskets(fetch=lambda s: {"pe": 10.0}, tc_fetch=tc_fetch)
    want = {s.upper() for b in tc.BASKETS for s in rc.CROSS_MARKET_BASKETS[b]["symbols"]}
    assert set(asked) == want and len(asked) == len(want)                         # once per name
    import json
    for r in _db.query("SELECT key, symbol, metrics_json FROM regional_comps_members WHERE exchange = ?",
                       [rc.CROSS_MARKET_EXCHANGE]):
        r = dict(r)
        m = json.loads(r["metrics_json"])
        assert ("pe_tc" in m) == (r["symbol"] in want), r
    # an injected multiples fetch never reaches FMP for the through-cycle reading
    asked.clear()
    monkeypatch.setattr(tc, "fetch_peer_reading", lambda *a, **k: asked.append(a) or {})
    rc.refresh_cross_market_baskets(fetch=lambda s: {"pe": 10.0})
    assert asked == []
    _db.close_all_connections()


def test_golden_replay_serves_the_reader_from_the_fixture():
    from src.memory import golden_capture as gc
    assert "through_cycle_pe_basket" in gc._STORE_READERS


# ── the leg ─────────────────────────────────────────────────────────────────

_ROW = {"revenue": 20e9, "ebitda": 4e9, "ebit": 2.5e9, "net_income": 2e9, "normalized_net_income": 1.5e9,
        "normalized_ebitda": 3e9, "cash": 1e9, "total_debt": 2e9, "net_debt": 1e9, "shares_outstanding": 200e6}
_BASKET = {"value": 60.0, "members_used": [{"symbol": "MU", "price": 600.0, "eps": 10.0, "pe": 60.0, "currency": "USD"},
                                           {"symbol": "2408.TW", "price": 360.0, "eps": 5.0, "pe": 72.0},
                                           {"symbol": "005930.KS", "price": 190000.0, "eps": 5000.0, "pe": 38.0}],
           "excluded": [{"symbol": "285A.T", "reason": "7 of the last 10 fiscal years carry a reported EPS (minimum 8)"}]}
_SUBJ = {"ok": True, "eps": 12.5, "n": 10, "fy_first": "2016", "fy_last": "2025"}


def _leg(row, *, scenario="base", profile="Memory / DRAM-NAND"):
    monkey_peer = {"pe": 5.0, "ev_ebitda": 4.0}
    orig = dcf_agent.get_sector_peer_multiples
    dcf_agent.get_sector_peer_multiples = lambda *a, **k: dict(monkey_peer)
    try:
        return dcf_agent._traced_method_value(
            method_name="P/E (norm)", most_recent=row, revenue_base=row["revenue"], shares=200e6,
            net_debt=row["net_debt"], market_cap=10e9, wacc=0.09, growth_base=0.03, fcf_margin_base=0.10, tgr=0.025,
            fcf_floor=0.0, sector="Semiconductor", scenario=scenario, reported_currency="USD", is_hk=False,
            growth_premium=1.0, sbc_pe_discount=1.0, profile_name=profile, ticker="", end_date="2026-12-01")
    finally:
        dcf_agent.get_sector_peer_multiples = orig


def test_the_leg_is_cycle_eps_times_through_cycle_pe_and_says_so():
    note = tc.leg_note(_BASKET, _SUBJ)
    assert note == ("through-cycle P/E 60.0x (median of MU, 2408.TW, 005930.KS, cycle-average EPS FY2016–FY2025)")
    row = {**_ROW, "_memory_tc": {"basket": _BASKET, "subject": _SUBJ, "note": note}}
    value, trace = _leg(row)
    assert value == pytest.approx(12.5 * 60.0)
    assert trace["per_share_metric"] == pytest.approx(12.5) and trace["multiple_parts"]["peer_multiple"] == 60.0
    assert trace["leg_note"] == note and trace["multiple_parts"]["peer_source"] == note
    assert trace["multiple_parts"]["members_missing"] == ["285A.T"]
    assert "cycle average FY2016-FY2025" in trace["metric"]


def test_without_the_reading_the_leg_is_todays():
    value, trace = _leg(dict(_ROW))
    assert value == pytest.approx(1.5e9 / 200e6 * 5.0)
    assert "leg_note" not in trace


def _methods():
    return [{"name": "P/E (norm)", "weight": 0.45, "anchor": True, "implementable": True},
            {"name": "EV/EBITDA (norm)", "weight": 0.30, "anchor": False, "implementable": True},
            {"name": "DCF", "weight": 0.25, "anchor": False, "implementable": True}]


def _hist(n_years, eps=10.0):
    return _rows({y: eps for y in range(2026 - n_years, 2026)}, "KRW")


def test_setup_prices_the_leg_when_both_sides_exist(monkeypatch):
    monkeypatch.setattr(rc, "through_cycle_pe_basket", lambda p, exclude=None: dict(_BASKET))
    methods, flag, mtc = dcf_agent._memory_through_cycle_setup(MEM, _methods(), [], "000660.KS", _hist(10), "KRW")
    assert methods == _methods() and mtc["subject"]["eps"] == pytest.approx(10.0)
    assert mtc["note"].startswith("through-cycle P/E 60.0x") and "285A.T" in flag


def test_setup_moves_the_weight_to_ev_ebitda_norm_on_a_short_history(monkeypatch):
    monkeypatch.setattr(rc, "through_cycle_pe_basket", lambda p, exclude=None: dict(_BASKET))
    methods, flag, mtc = dcf_agent._memory_through_cycle_setup(MEM, _methods(), [], "285A.T", _hist(7), "JPY")
    assert mtc is None and "EV/EBITDA (norm)" in flag
    assert [m["name"] for m in methods] == ["EV/EBITDA (norm)", "DCF"]
    assert methods[0]["weight"] == pytest.approx(0.75) and methods[0]["anchor"] is True


def test_setup_without_a_basket_keeps_the_trailing_leg_and_flags_it(monkeypatch):
    monkeypatch.setattr(rc, "through_cycle_pe_basket", lambda p, exclude=None: {})
    methods, flag, mtc = dcf_agent._memory_through_cycle_setup(MEM, _methods(), [], "000660.KS", _hist(10), "KRW")
    assert methods == _methods() and mtc is None and "trailing peer P/E" in flag


def test_setup_is_inert_off_profile_and_under_the_kill_switch(monkeypatch):
    called = []
    monkeypatch.setattr(rc, "through_cycle_pe_basket", lambda *a, **k: called.append(a) or dict(_BASKET))
    assert dcf_agent._memory_through_cycle_setup("IDM / Foundry", _methods(), [], "INTC", _hist(10), "USD") == \
        (_methods(), "", None)
    monkeypatch.setenv("MEMORY_TC_PE", "off")
    assert dcf_agent._memory_through_cycle_setup(MEM, _methods(), [], "000660.KS", _hist(10), "KRW") == \
        (_methods(), "", None)
    assert called == []


def test_windfall_is_not_added_to_a_through_cycle_leg():
    import inspect
    src = inspect.getsource(dcf_agent)
    i = src.index("_w_legs = [k for k in _CYCLE_NORM_LEGS")
    assert 'not (k == "P/E (norm)" and most_recent.get("_memory_tc"))' in src[i:i + 300]


def test_the_note_reaches_the_payload_and_every_surface():
    import inspect
    from pathlib import Path
    assert '"leg_notes":' in inspect.getsource(dcf_agent)
    root = Path(__file__).resolve().parents[1]
    assert "leg_notes" in (root / "src/utils/pdf_report.py").read_text(encoding="utf-8")
    assert "leg_notes" in (root / "app/frontend/src/components/report/DcfMethodologyPanel.tsx").read_text(encoding="utf-8")


# ── Excel: the Comps tab rebuilds the through-cycle P/E from the recorded members ─

def _wb_run(blend: bool):
    import copy
    import importlib.util
    from pathlib import Path
    here = Path(__file__).resolve().parent
    spec = importlib.util.spec_from_file_location("_wbt_tc", here / "test_valuation_workbook.py")
    wbt = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(wbt)
    run = wbt._run()
    dr = run["data"]["dcf_range"]["TEST"]
    if blend:
        mem = [{"symbol": "M1", "price": 600.0, "eps": 10.0, "pe": 60.0, "currency": "USD", "part": MEM, "part_weight": 0.68},
               {"symbol": "M2", "price": 720.0, "eps": 10.0, "pe": 72.0, "currency": "USD", "part": MEM, "part_weight": 0.68},
               {"symbol": "M3", "price": 870.0, "eps": 10.0, "pe": 87.0, "currency": "USD", "part": MEM, "part_weight": 0.68},
               {"symbol": "K1", "price": 200.0, "eps": 10.0, "pe": 20.0, "currency": "KRW", "part": KTH, "part_weight": 0.32},
               {"symbol": "K2", "price": 300.0, "eps": 10.0, "pe": 30.0, "currency": "KRW", "part": KTH, "part_weight": 0.32}]
        pe = round(0.68 * 72.0 + 0.32 * 25.0, 4)
    else:
        mem = [{"symbol": s, "price": p, "eps": 10.0, "pe": p / 10.0, "currency": "USD"}
               for s, p in (("M1", 600.0), ("M2", 720.0), ("M3", 870.0))]
        pe = 72.0
    note = f"through-cycle P/E {pe:.1f}x (median of M1, M2, M3, cycle-average EPS FY2016–FY2025)"
    for s_ in ("bear", "base", "bull"):
        legs = copy.deepcopy(dr[s_]["leg_inputs"])
        legs["P/E"].update(metric="EPS (cycle average FY2016-FY2025, 10 fiscal years, per share)",
                           per_share_metric=2.5, multiple=pe, value=2.5 * pe, leg_note=note)
        legs["P/E"]["multiple_parts"] = {"peer_multiple": pe, "peer_source": note, "scenario_band": 1.0,
                                         "growth_premium": 1.0, "sbc_pe_discount": 1.0, "members_used": mem,
                                         "members_missing": ["285A.T"]}
        dr[s_]["leg_inputs"] = legs
        dr[s_]["method_iv_table"] = {**dr[s_]["method_iv_table"], "P/E": 2.5 * pe}
    return run


@pytest.mark.parametrize("blend", [False, True])
def test_excel_rebuilds_the_through_cycle_pe_and_its_check_ties(blend):
    import io
    import os
    import re
    import tempfile
    from pathlib import Path
    from openpyxl import load_workbook
    from src.utils.valuation_workbook import build_workbook
    blob = build_workbook(_wb_run(blend), "TEST")
    c = load_workbook(io.BytesIO(blob))["Comps"]
    col_a = " ".join(str(x.value) for x in c["A"] if x.value is not None)
    assert "Through-cycle P/E -- P/E" in col_a and "285A.T" in col_a
    labels = [str(x.value) for x in c["E"] if x.value is not None]
    if blend:
        assert "Weighted blend" in labels and f"Median, {KTH} (32%)" in labels
    notes = " ".join(str(x.value) for row in load_workbook(io.BytesIO(blob))["Multiples"].iter_rows()
                     for x in row if x.value and "through-cycle P/E" in str(x.value))
    assert "peer multiple: through-cycle P/E" in notes                  # the Multiples row says what it priced on
    formulas = pytest.importorskip("formulas")
    with tempfile.TemporaryDirectory() as td:
        p = os.path.join(td, "tc.xlsx")
        Path(p).write_bytes(blob)
        sol = {k.upper(): v for k, v in formulas.ExcelModel().loads(p).finish().calculate().items()}
    checks = [r for r in range(1, c.max_row + 1) if c.cell(row=r, column=5).value == "Check"]
    assert checks
    for r in checks:
        v = next(v for k, v in sol.items() if re.search(rf"COMPS'!F{r}$", k))
        v = getattr(v, "value", v)
        try:
            v = v[0][0]
        except Exception:                                    # noqa: BLE001
            pass
        assert abs(float(v)) < 1e-9, (r, v)
