"""Sanity-agent fixes of 2026-12-07 (after the backfill): display and labelling only -- no published value moves.
1 a bank model stored in the valuation currency is labelled in it (00005.HK: HKD model, USD filings);
2 check 7's tolerance follows the recorded 6-d.p. rounding of margin and compounded growth (09988.HK, SPCX);
3 a bank opening stored without its year prints the year before FY+1, never a bare "A";
4 no ceiling at the highest filed gross margin: disclosed, never capped (owner, 2026-12-07);
5 the refreshed run's assumption list is rebuilt (no retired opex_ex_da_ratio row);
8 the connector returns a cut-short source address as text, never as url;
11 an Unrated workbook shows N/A on the Summary and INDICATIVE on the audit tabs."""
import copy
import importlib.util
import io
from pathlib import Path

import pytest
from openpyxl import load_workbook

_HERE = Path(__file__).resolve().parent


def _load(name, path):
    spec = importlib.util.spec_from_file_location(name, path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


_ts = _load("_ts_sf1207", _HERE / "test_three_statement.py")


# ── 4: no ceiling at the highest filed gross margin (owner, 2026-12-07) ────────

def test_a_gross_margin_above_the_highest_filed_is_disclosed_never_capped():
    from src.agents.analysis import three_statement as ts
    raw = _ts._rd_raw([0.10] * 5, gm=0.30, em=0.25)            # filed gross margin 30%; the cost model implies more
    a = ts.assumptions_from_history(raw, {})
    op = ts.opening_from_raw(raw)
    rev0 = 100.0 * 1.1 ** 4
    rows = [{"year": t + 1, "revenue": rev0 * 1.05 ** (t + 1), "ebit": 0.27 * rev0 * 1.05 ** (t + 1), "da": 8.0,
             "capex": 9.0, "delta_nwc": 1.0, "growth": 0.05} for t in range(5)]
    th = ts.build({"rows": rows, "history": {"tax_rate": 0.2}}, op, a)
    gmax, inc = a["gross_margin"]["max"], th["income"]
    above = [t for t in range(5) if inc["gross_profit"][t] / inc["revenue"][t] > gmax + 1e-9]
    assert above, "the fixture must imply a margin above the filed high"
    for t in range(5):
        assert inc["ebit"][t] == pytest.approx(rows[t]["ebit"])
        assert inc["gross_profit"][t] + inc["opex"][t] == pytest.approx(inc["ebit"][t])     # opex stored as a cost (negative)
    assert len(th["gross_margin_ceiling_breaches"]) == len(above)
    assert any("not capped" in n for n in th["notes"]) and not hasattr(ts, "_gm_hold_ceiling")


# ── 3: bank opening year ───────────────────────────────────────────────────────

def test_a_bank_opening_without_its_year_takes_the_year_before_fy1():
    from src.agents.analysis import three_statement as ts
    dr = {"three_statements": {"kind": "bank", "fy_labels": ["FY2026E", "FY2027E"], "opening": {"fy_label": ""}}}
    assert ts.label_bank_years_on_read(dr, None) is True
    assert dr["three_statements"]["opening"]["fy_label"] == "FY2025"


# ── 8: cut-short source addresses ──────────────────────────────────────────────

def test_the_connector_returns_a_cut_short_address_as_text_not_as_url():
    from app.backend.services import mcp_server as m
    assert m._url_fields("https://x.com/press-release/2026/...") == {
        "url_cut_short": "https://x.com/press-release/2026/...",
        "url_note": "address cut short in the research notes; not a working link"}
    assert m._url_fields("https://x.com/a…/")["url_cut_short"].endswith("…/")
    assert m._url_fields("https://x.com/a/b") == {"url": "https://x.com/a/b"}
    assert m._url_fields(None) == {}
    items = m._registry_items({"items": [{"n": 1, "title": "t", "url": "https://x.com/r/..."},
                                         {"n": 2, "title": "u", "url": "https://x.com/ok"}]})
    assert "url" not in items[0] and items[0]["url_cut_short"] and items[1]["url"] == "https://x.com/ok"


# ── 5: the refreshed run's assumption list is rebuilt ───────────────────────────

def test_a_refreshed_run_rebuilds_its_assumption_list_without_the_retired_row():
    from src.agents.analysis import three_statement as ts
    raw, dr = _ts._legacy_run()
    dr["three_statements"]["coverage"] = [{"assumption": "opex_ex_da_ratio", "status": "missing",
                                           "source": "missing (gross profit, operating income or D&A not in the filings)"}]
    assert ts.refresh_payload_on_read({"data": {"raw_financials": raw, "dcf_range": {"X": dr}}}) == 1
    names = [c.get("assumption") for c in dr["three_statements"]["coverage"]]
    assert "opex_ex_da_ratio" not in names and "opex_ratio" in names and "opening balance sheet" in names
