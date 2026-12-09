"""TSLA segment SOTP on peer-derived multiples (owner, 2026-12-09, option (a)).

Tesla's anchor slot is a segment SOTP whose multiples are the current NTM EV/Revenue medians of the comps-store
baskets each segment resembles (sector_profiles.SEGMENT_PEER_BASKETS) -- named members, valued company excluded,
derivation on the leg -- replacing the hard-coded 2.0 / 1.8 / 6.0x tier table. No literal multiple, no cap.
"""
from __future__ import annotations

import pytest

from src.agents.analysis import dcf_agent as da
from src.data import regional_comps as rc
from src.data.sector_profiles import SEGMENT_PEER_BASKETS, TICKER_METHOD_OVERRIDES

SEGS = {"Automotive": 69_526e6, "Energy Generation And Storage Segment": 12_771e6, "Services And Other": 12_530e6}
MULTS = {"Auto - Manufacturers": 1.02, "Electrical Equipment & Parts": 4.25, "Auto - Dealerships": 0.78}


def _fake_basket(calls):
    def f(exchange, label, cohort, field, *, exclude=None, max_age_days=None):
        calls.append((exchange, label, cohort, field, exclude))
        return {"value": MULTS[label], "peer_count": 7, "members_used": [{"symbol": "X", "value": MULTS[label]}],
                "members_as_of": "2026-11-28T00:00:00", "label": label, "cohort": cohort, "field": field}
    return f


def _run(monkeypatch, fc, scenario="base", basket=None):
    calls: list = []
    monkeypatch.setattr(rc, "label_cohort_multiple", basket or _fake_basket(calls))
    traces: list = []
    monkeypatch.setattr(da, "_leg_trace", lambda **kw: traces.append(kw))
    mr: dict = {}
    v = da._peer_segment_sotp("TSLA", SEGS, SEGMENT_PEER_BASKETS["TSLA"], fc, scenario, 4.0e9, -37e9, mr,
                              "Automotive & EV")
    return v, calls, traces, mr


def test_each_segment_priced_on_its_own_basket_at_ntm_revenue(monkeypatch):
    fc = {"revenue": {"base": 120e9}, "analyst_count_revenue": 32}
    v, calls, traces, _ = _run(monkeypatch, fc)
    assert {c[1] for c in calls} == {"Auto - Manufacturers", "Electrical Equipment & Parts", "Auto - Dealerships"}
    assert all(c[2] == "large" and c[3] == "ev_revenue_ntm" and c[4] == "TSLA" for c in calls)
    total = sum(SEGS.values())
    ev = sum(r * 120e9 / total * MULTS[lab] for r, lab in zip(
        SEGS.values(), ("Auto - Manufacturers", "Electrical Equipment & Parts", "Auto - Dealerships")))
    assert v == pytest.approx((ev + 37e9) / 4.0e9, rel=1e-6)
    parts = next(t["segments"] for t in traces if "segments" in t)
    assert sum(p["revenue"] for p in parts) == pytest.approx(120e9)
    assert all(p["peer_basket"]["members_used"] and "median ev_revenue_ntm" in p["multiple_source"] for p in parts)


def test_without_consensus_the_trailing_field_prices_filed_revenue(monkeypatch):
    v, calls, traces, _ = _run(monkeypatch, {"revenue": {"base": 120e9}, "analyst_count_revenue": 1})
    assert {c[3] for c in calls} == {"ev_revenue"}
    assert sum(p["revenue"] for p in next(t["segments"] for t in traces if "segments" in t)) == pytest.approx(sum(SEGS.values()))


def test_short_basket_leaves_segment_unpriced_and_leg_declines_below_85pct(monkeypatch):
    def short(exchange, label, cohort, field, *, exclude=None, max_age_days=None):
        if label == "Auto - Manufacturers":
            return {"short": 3, "floor": 5, "label": label}
        return {"value": MULTS[label], "peer_count": 7, "members_used": []}
    v, _, _, mr = _run(monkeypatch, {"revenue": {"base": 120e9}, "analyst_count_revenue": 32}, basket=short)
    assert v is None                                         # auto is 73% of revenue: below the 85% bar
    parts = mr["_sotp_refusals"]["Automotive & EV"]["parts"]
    assert next(p for p in parts if p["type"] == "auto")["multiple"] is None


def test_tsla_method_table_replaces_the_gated_anchor_only_under_its_profile(monkeypatch):
    prof = {"methods": [{"name": "EV/Revenue", "weight": 0.35, "anchor": True}, {"name": "DCF", "weight": 0.30},
                        {"name": "P/BV", "weight": 0.20}, {"name": "EV/EBITDA", "weight": 0.15}]}
    out, rec = da._ticker_method_override("TSLA", "Automotive & EV", prof)
    assert [m["name"] for m in out["methods"]] == ["SOTP (segments)", "DCF", "P/BV", "EV/EBITDA"]
    assert out["methods"][0]["anchor"] and out["methods"][0]["weight"] == 0.35
    assert sum(m["weight"] for m in out["methods"]) == pytest.approx(1.0)
    assert rec["replaced"][0]["name"] == "EV/Revenue"
    assert prof["methods"][0]["name"] == "EV/Revenue"          # copy-on-write
    assert da._ticker_method_override("TSLA", "Automotive (OEM)", prof) == (prof, None)
    assert da._ticker_method_override("RIVN", "Automotive & EV", prof) == (prof, None)
    monkeypatch.setenv("SEGMENT_PEER_SOTP", "off")
    assert da._ticker_method_override("TSLA", "Automotive & EV", prof) == (prof, None)
    assert da._segment_peer_basket_cfg("TSLA") is None


def test_label_cohort_multiple_excludes_subject_and_names_members(monkeypatch):
    def cell(v):
        return {"ev_revenue_ntm": {"value": v, "in_band": True}}
    mem = [{"symbol": s, "name": s, "market_cap": mc, "metrics": cell(v), "computed_at": "2026-11-28T02:00:00"}
           for s, mc, v in (("TSLA", 1.4e12, 12.6), ("TM", 2e11, 1.25), ("GM", 7e10, 0.96), ("F", 5e10, 1.02),
                            ("HMC", 4e10, 0.64), ("RIVN", 1.7e10, 1.77))]
    monkeypatch.setattr(rc, "load_comps", lambda *a, **k: {"ev_revenue_ntm": {"value": 1.007, "peer_count": 7,
                                                                                "computed_at": "2026-11-28"}})
    monkeypatch.setattr(rc, "load_members", lambda *a, **k: mem)
    d = rc.label_cohort_multiple("US", "Auto - Manufacturers", "large", "ev_revenue_ntm", exclude="TSLA")
    assert d["subject_excluded"] and d["peer_count"] == 5
    assert d["value"] == pytest.approx(1.02)
    assert "TSLA" not in {m["symbol"] for m in d["members_used"]}
    assert d["label_median"] == pytest.approx(1.007)
    # below the floor: no value, the count is said
    monkeypatch.setattr(rc, "load_members", lambda *a, **k: mem[:4])
    d2 = rc.label_cohort_multiple("US", "Auto - Manufacturers", "large", "ev_revenue_ntm", exclude="TSLA")
    assert "value" not in d2 and d2["short"] == 3


def test_override_profile_exists_and_is_tsla_only():
    assert set(TICKER_METHOD_OVERRIDES) == {"TSLA"} and set(SEGMENT_PEER_BASKETS) == {"TSLA"}
    from src.data.sector_profiles import INDUSTRY_VALUATION_PROFILES
    assert "Automotive & EV" in INDUSTRY_VALUATION_PROFILES["Consumer"]
