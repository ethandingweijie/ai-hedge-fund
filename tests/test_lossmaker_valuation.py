"""Loss-maker valuation path (src/agents/analysis/lossmaker.py; LOSSMAKER_VALUATION, default OFF).

Unit tests for the four pure pieces -- detection, the market-derived target margin and the margin path, the
not-applicable legs, the runway / dilution check -- and two engine tests through the offline seams of
scripts/lossmaker_before_after.py: off is today's engine, on values an SBC-heavy SaaS loss-maker on the
path-to-profitability DCF with the P/E leg named not applicable.
"""
from __future__ import annotations

import pytest

from src.agents.analysis import lossmaker as lm


# ── flag ────────────────────────────────────────────────────────────────────

def test_flag_defaults_off(monkeypatch):
    monkeypatch.delenv(lm.FLAG, raising=False)
    assert lm.enabled() is False
    monkeypatch.setenv(lm.FLAG, "on")
    assert lm.enabled() is True
    monkeypatch.setenv(lm.FLAG, "off")
    assert lm.enabled() is False


def test_golden_replay_pins_the_flag_off():
    from src.memory.golden_capture import PINNED_ENV
    assert PINNED_ENV.get("LOSSMAKER_VALUATION") == "off"


# ── 1. detection ────────────────────────────────────────────────────────────

def _detect(**kw):
    base = dict(latest_oe_margin=-0.05, mean_oe_margin=-0.04, net_income=-1.0, ebit=-1.0, ebitda=1.0,
                growth=0.25, cycle=None, biopharma=False)
    base.update(kw)
    return lm.detect(**base)


def test_detect_profitable_is_not_a_lossmaker():
    st = _detect(latest_oe_margin=0.1, mean_oe_margin=0.1, net_income=5.0, ebit=6.0, ebitda=8.0)
    assert st["is_lossmaker"] is False and st["kind"] is None


def test_detect_pre_profit_growth():
    st = _detect()
    assert st["is_lossmaker"] and st["kind"] == "pre_profit_growth" and st["oe_negative"]
    assert st["signals"] == {"owner_earnings_margin_le0": True, "net_income_le0": True, "ebit_le0": True,
                             "ebitda_le0": False}


def test_detect_a_capex_trough_year_alone_is_not_a_lossmaker():
    """BABA / 9988.HK FY26: latest FCF below zero on an AI capex build, window mean positive, every earnings line
    positive. GATE_CAPEX_CYCLE_FADE owns that; it is not a loss-maker (golden replay: neither may move)."""
    st = _detect(latest_oe_margin=-0.12, mean_oe_margin=0.09, net_income=5.0, ebit=6.0, ebitda=9.0)
    assert st["is_lossmaker"] is False


def test_detect_slow_grower_is_other():
    assert _detect(growth=0.04)["kind"] == "other"


def test_detect_gaap_loss_with_positive_owner_earnings_is_other():
    """A GAAP loss with positive owner earnings has a projectable DCF: no path, only the leg rules."""
    st = _detect(latest_oe_margin=0.06, mean_oe_margin=0.05)
    assert st["is_lossmaker"] and not st["oe_negative"] and st["kind"] == "other"


def test_detect_cyclical_from_the_cycle_measure():
    assert _detect(cycle={"cyclical": True, "position": "trough"})["kind"] == "cyclical"
    assert _detect(cycle={"cyclical": False, "data_cyclical": True})["kind"] == "cyclical"


def test_detect_structural_decline_is_never_reverted():
    assert _detect(cycle={"structural_decline": True})["kind"] == "structural_decline"
    assert _detect(cycle={"loss_making_mid_cycle": True})["kind"] == "structural_decline"


def test_detect_biopharma_left_to_rnpv():
    assert _detect(biopharma=True)["kind"] == "biopharma"


# ── 2. target margin and the path ───────────────────────────────────────────

def _basis(members_rev, members_ebit, basis="profile"):
    return {"ev_revenue": {"basis": basis, "key": "Mature SaaS", "exchange": "US",
                           "members_used": [{"symbol": s, "value": v} for s, v in members_rev]},
            "ev_ebit": {"basis": basis, "key": "Mature SaaS", "exchange": "US",
                        "members_used": [{"symbol": s, "name": s, "value": v} for s, v in members_ebit]}}


def test_peer_target_margin_is_the_median_member_ebit_margin_after_tax():
    cb = _basis([("A", 5.0), ("B", 4.0), ("C", 6.0), ("D", 3.0)],
                [("A", 20.0), ("B", 10.0), ("C", 60.0)])          # D has no EV/EBIT: a loss-maker, left out
    t = lm.peer_target_margin(cb, tax_rate=0.20, tax_source="US statutory rate")
    assert [m["symbol"] for m in t["members"]] == ["A", "B", "C"]
    assert t["ebit_margin"] == pytest.approx(0.25)                 # margins 0.25, 0.40, 0.10 -> median 0.25
    assert t["fcf_margin"] == pytest.approx(0.25 * 0.80)
    assert t["source"] == "peer basket" and t["status"] == "PROPOSED"
    assert "3 profitable members of Mature SaaS (US)" in t["basis"]


def test_peer_target_margin_needs_three_live_members():
    cb = _basis([("A", 5.0), ("B", 4.0)], [("A", 20.0), ("B", 10.0)])
    assert lm.peer_target_margin(cb, tax_rate=0.2) is None
    static = _basis([("A", 5.0), ("B", 4.0), ("C", 6.0)], [("A", 20.0), ("B", 10.0), ("C", 30.0)], basis="static")
    assert lm.peer_target_margin(static, tax_rate=0.2) is None      # a static table is not a market derivation
    assert lm.peer_target_margin(None, tax_rate=0.2) is None


def test_peer_target_margin_drops_out_of_band_members():
    cb = _basis([("A", 5.0), ("B", 4.0), ("C", 6.0), ("E", 9.0)],
                [("A", 20.0), ("B", 10.0), ("C", 30.0), ("E", 10.0)])   # E: 90% EBIT margin, an artefact
    t = lm.peer_target_margin(cb, tax_rate=0.2)
    assert "E" not in [m["symbol"] for m in t["members"]]


def test_owner_set_target_wins():
    cb = _basis([("A", 5.0), ("B", 4.0), ("C", 6.0)], [("A", 20.0), ("B", 10.0), ("C", 30.0)])
    t = lm.peer_target_margin(cb, tax_rate=0.2, owner={"ebit_margin": 0.18, "tax_rate": 0.25, "source": "profile",
                                                      "ramp_years": 5})
    assert t["source"] == "owner-set" and t["ebit_margin"] == 0.18 and t["fcf_margin"] == pytest.approx(0.135)
    assert t["ramp_years"] == 5                                    # the owner's ramp, not the proposed default


def test_margin_path_converges_then_holds():
    p = lm.margin_path(-0.10, 0.20, ramp_years=5, years=10)
    assert p[0] == pytest.approx(-0.04) and p[4] == pytest.approx(0.20) and p[-1] == pytest.approx(0.20)
    assert all(b >= a for a, b in zip(p, p[1:]))


def test_margin_path_never_starts_above_target():
    assert lm.margin_path(0.35, 0.20, ramp_years=5, years=3) == [pytest.approx(0.20)] * 3


# ── 3. not-applicable legs ──────────────────────────────────────────────────

_CYBER = [{"name": "DCF (FCF+)", "weight": 0.30, "anchor": True}, {"name": "NRR-adj DCF", "weight": 0.25},
          {"name": "EV/Revenue", "weight": 0.20}, {"name": "P/E", "weight": 0.15}, {"name": "EV/EBITDA", "weight": 0.10}]


def test_negative_denominator_legs_move_to_the_revenue_leg():
    rows, na = lm.not_applicable_legs(_CYBER, {"net_income": -5.0, "ebitda": 3.0})
    names = {r["name"]: r["weight"] for r in rows}
    assert "P/E" not in names and names["EV/EBITDA"] == 0.10
    assert names["EV/Revenue"] == pytest.approx(0.35)
    assert sum(names.values()) == pytest.approx(1.0)
    assert na == [{"method": "P/E", "weight": 0.15, "denominator": "net income (TTM)", "denominator_value": -5.0,
                   "reason": "not_applicable", "moved_to": "EV/Revenue"}]
    assert _CYBER[3]["name"] == "P/E" and len(_CYBER) == 5      # the registry rows are never mutated


def test_unknown_denominator_is_left_alone():
    rows, na = lm.not_applicable_legs(_CYBER, {"net_income": None})
    assert na == [] and [r["name"] for r in rows] == [r["name"] for r in _CYBER]


def test_no_revenue_leg_adds_one_and_carries_the_anchor():
    rows, na = lm.not_applicable_legs([{"name": "P/E", "weight": 0.6, "anchor": True},
                                       {"name": "P/BV", "weight": 0.4}], {"net_income": -1.0})
    rev = next(r for r in rows if r["name"] == lm.REVENUE_LEG)
    assert rev["weight"] == 0.6 and rev["anchor"] is True and na[0]["moved_to"] == lm.REVENUE_LEG


def test_cyclical_moves_to_the_normalised_leg_when_it_is_positive():
    rows, na = lm.not_applicable_legs([{"name": "EV/EBITDA", "weight": 0.4}, {"name": "P/E", "weight": 0.3},
                                       {"name": "P/BV", "weight": 0.3}],
                                      {"ebitda": -1.0, "net_income": -2.0, "normalized_ebitda": 5.0,
                                       "normalized_net_income": -0.5}, kind="cyclical")
    w = {r["name"]: r["weight"] for r in rows}
    assert w["EV/EBITDA (norm)"] == 0.4                       # normalised EBITDA positive -> through-cycle leg
    assert w[lm.REVENUE_LEG] == 0.3                           # normalised NI negative -> revenue multiple
    assert {r["method"]: r["moved_to"] for r in na} == {"EV/EBITDA": "EV/EBITDA (norm)", "P/E": lm.REVENUE_LEG}


def test_forward_legs_read_consensus():
    rows, na = lm.not_applicable_legs([{"name": "Forward P/E", "weight": 0.5}, {"name": "EV/NTM Revenue", "weight": 0.5}],
                                      {"ntm_eps": -0.3})
    assert [r["name"] for r in rows] == ["EV/NTM Revenue"] and rows[0]["weight"] == 1.0
    assert na[0]["denominator"].startswith("NTM EPS")


# ── 4. runway and dilution ─────────────────────────────────────────────────

def test_no_burn_no_runway_question():
    assert lm.runway(cash=1e9, free_cash_flow=2e8, shares=1e8, spot=10.0) is None


def test_long_runway_prices_nothing():
    r = lm.runway(cash=3e9, free_cash_flow=-1e9, shares=1e8, spot=10.0)
    assert r["runway_months"] == 36.0 and r["applied"] is False
    assert lm.apply_dilution(12.0, r) == 12.0


def test_short_runway_prices_the_raise():
    r = lm.runway(cash=1.0e9, free_cash_flow=-0.72e9, shares=1.0e9, spot=8.0)
    assert r["runway_months"] == pytest.approx(16.7, abs=0.05) and r["applied"]
    assert r["raise"] == pytest.approx(0.72e9 * 2 - 1.0e9)           # 24 months of burn less cash in hand
    assert r["issue_price"] == pytest.approx(7.2)
    assert r["new_shares"] == pytest.approx(0.44e9 / 7.2)
    # (v N + raise) / (N + new): dilutive above the issue price, accretive below it
    assert lm.apply_dilution(12.0, r) == pytest.approx((12.0e9 + 0.44e9) / (1.0e9 + 0.44e9 / 7.2))
    assert lm.apply_dilution(12.0, r) < 12.0 and lm.apply_dilution(5.0, r) > 5.0
    assert lm.apply_dilution(None, r) is None


def test_dilution_never_turns_a_non_positive_leg_positive():
    # LCID, 2026-12-04: a leg at 0.00 (equity below zero on EV/Revenue) became the raise's cash per share (2.21
    # on a 2.74 spot) and the Unrated name was rated on the assumed issue price alone.
    r = lm.runway(cash=0.94e9, free_cash_flow=-3.83e9, shares=0.318e9, spot=2.74)
    assert r["applied"]
    assert lm.apply_dilution(0.0, r) == 0.0
    assert lm.apply_dilution(-1.5, r) == -1.5
    assert 0 < lm.apply_dilution(3.07, r) < 3.07


# ── engine, through the offline seams ───────────────────────────────────────

def _saas_case():
    from scripts import lossmaker_before_after as h
    return h, next(c for c in h.cases() if c["ticker"] == "SYN_SAAS")


def test_engine_flag_off_is_todays_cascade():
    h, case = _saas_case()
    out = h.run_case(case, "off")
    assert out["lossmaker"] is None and out["methods_not_applicable"] == []
    assert out["weight_dcf"] == 0.0                                    # OE<=0, no positive year: DCF disabled
    assert "DCF (FCF+)" in out["methods_unavailable"] and "P/E" in out["methods_unavailable"]


def test_engine_flag_on_values_the_path_to_profitability():
    h, case = _saas_case()
    out = h.run_case(case, "on")
    lmk = out["lossmaker"]
    assert lmk["state"]["kind"] == "pre_profit_growth"
    path = lmk["path"]
    assert path["applied"] and path["target"]["source"] == "peer basket" and len(path["target"]["members"]) >= 3
    assert out["fcf_margin_start"] == pytest.approx(path["target"]["fcf_margin"], abs=1e-4)
    assert out["weight_dcf"] > 0 and "DCF (FCF+)" in out["legs"]
    assert "P/E" not in out["legs"] and out["methods_not_applicable"] == ["P/E"]
    assert out["methods_unavailable"] == []
    assert not any(f.startswith("OE≤0") for f in out["flags"])     # the superseded cascade line is gone
    # The multiples are untouched by the path: no growth premium is read off an assumed margin.
    before = h.run_case(case, "off")
    assert out["legs"]["EV/Revenue"]["value"] == before["legs"]["EV/Revenue"]["value"]
    assert out["rating_state"] == "rated"
