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


def test_detect_gaap_loss_with_positive_owner_earnings_phases_in_on_the_gap():
    """Review F2 (owner, 2026-12-05): the owner-earnings sign is no longer the gate (it was a cliff). A GAAP loss with
    positive owner earnings is pre-profit growth; the path's weight is the gap to the target over 10pp, so a margin at
    or above the target gets none and today's DCF stands."""
    st = _detect(latest_oe_margin=0.06, mean_oe_margin=0.05)
    assert st["is_lossmaker"] and not st["oe_negative"] and st["kind"] == "pre_profit_growth"
    assert lm.phase_in(growth=0.25, start=0.06, target=0.05)["weight"] == 0.0
    assert lm.phase_in(growth=0.25, start=0.06, target=0.11)["weight"] == pytest.approx(0.5)


def test_detect_cyclical_from_the_cycle_measure():
    assert _detect(cycle={"cyclical": True, "position": "trough"})["kind"] == "cyclical"
    assert _detect(cycle={"cyclical": False, "data_cyclical": True})["kind"] == "cyclical"


def test_detect_structural_decline_is_never_reverted():
    assert _detect(cycle={"structural_decline": True})["kind"] == "structural_decline"
    assert _detect(cycle={"loss_making_mid_cycle": True})["kind"] == "structural_decline"


def test_detect_biopharma_left_to_rnpv():
    assert _detect(biopharma=True)["kind"] == "biopharma"


# ── 2. target margin and the path ───────────────────────────────────────────

def _basis(members_rev, members_ebit, basis="profile", key="Mature SaaS", exchange="US", key_ebit=None):
    return {"ev_revenue": {"basis": basis, "key": key, "exchange": exchange,
                           "members_used": [{"symbol": s, "value": v} for s, v in members_rev]},
            "ev_ebit": {"basis": basis, "key": key_ebit or key, "exchange": exchange,
                        "members_used": [{"symbol": s, "name": s, "value": v} for s, v in members_ebit]}}


_REV6 = [("A", 5.0), ("B", 4.0), ("C", 6.0), ("D", 3.0), ("E", 2.0), ("F", 3.0)]
_EBIT6 = [("A", 20.0), ("B", 10.0), ("C", 60.0), ("E", 10.0), ("F", 12.0)]   # D has no EV/EBIT: a loss-maker


def test_peer_target_margin_is_the_median_member_ebit_margin_after_tax():
    t = lm.peer_target_margin(_basis(_REV6, _EBIT6), tax_rate=0.20, tax_source="US statutory rate", market="US")
    assert [m["symbol"] for m in t["members"]] == ["A", "B", "C", "E", "F", "D"]
    # D7 (owner, 2026-12-05): the full basket -- D (no EV/EBIT: a loss-maker) counts at the break-even floor.
    assert t["ebit_margin"] == pytest.approx(0.225)                # 0.25, 0.40, 0.10, 0.20, 0.25, 0 -> 0.225
    assert t["fcf_margin"] == pytest.approx(0.225 * 0.80)
    assert t["source"] == "peer basket" and t["status"] == "ACCEPTED"          # owner, 2026-12-05
    c = t["cohort"]
    assert (c["members"], c["profitable"], c["loss_making"]) == (6, 5, 1) and c["loss_making_members"] == ["D"]
    assert c["profitable_median"] == pytest.approx(0.25) and c["full_median"] == pytest.approx(0.225)
    assert "full Mature SaaS (US) basket: 6 members, 5 profitable" in t["basis"]
    assert "profitable members alone give 25.0%" in t["basis"]


def test_survivor_cohort_kill_switch(monkeypatch):
    monkeypatch.setenv("LOSSMAKER_FULL_COHORT", "off")
    t = lm.peer_target_margin(_basis(_REV6, _EBIT6), tax_rate=0.20, market="US")
    assert t["ebit_margin"] == pytest.approx(0.25) and [m["symbol"] for m in t["members"]] == ["A", "B", "C", "E", "F"]
    assert "survivorship" in t["basis"]


def test_a_basket_mostly_of_loss_makers_gives_no_target():
    rev = _REV6 + [(f"L{i}", 3.0) for i in range(6)]
    why = []
    assert lm.peer_target_margin(_basis(rev, _EBIT6), tax_rate=0.2, why=why) is None
    assert "7 of 12 members are not profitable" in why[0]


def test_sales_to_capital_is_marginal_over_the_window():
    rows = [{"period": str(2020 + i), "revenue": 100.0 * 1.2 ** i, "capital_expenditure": -10.0,
             "depreciation_and_amortization": 4.0, "change_in_working_capital": -1.0} for i in range(5)]
    r = lm.sales_to_capital(rows)
    assert r["years"] == 4 and r["net_reinvestment"] == pytest.approx(4 * 7.0)
    assert r["value"] == pytest.approx((100 * 1.2 ** 4 - 100) / 28.0)
    assert lm.sales_to_capital(rows[:1])["value"] is None
    shrink = [dict(r_, revenue=100.0 - i) for i, r_ in enumerate(rows)]
    assert "did not grow" in lm.sales_to_capital(shrink)["reason"]


def test_ramp_reinvestment_makes_fcf_less_than_nopat_while_growing():
    path = lm.margin_path(-0.10, 0.20, ramp_years=5, years=10)
    g = [0.30, 0.25, 0.20, 0.15, 0.10, 0.08, 0.06, 0.05, 0.04, 0.03]
    out, rec = lm.ramp_reinvestment(path, g, ramp_years=5, s2c_ratio=2.0, nopat_margin=0.20, ronic=0.10)
    assert rec["applied"] and rec["sales_to_capital"] == 2.0 and rec["value_neutral"] == pytest.approx(0.5)
    assert all(o < p for o, p in zip(out, path))
    # year 1 carries 1/5 of its deduction (today's margin is already net of today's reinvestment); year 5 all of it
    assert path[0] - out[0] == pytest.approx(0.30 / (1.30 * 2.0) / 5)
    assert path[4] - out[4] == pytest.approx(0.10 / (1.10 * 2.0))
    # a measured ratio below the value-neutral one (growth would destroy value) is floored at it
    _o, r2 = lm.ramp_reinvestment(path, g, ramp_years=5, s2c_ratio=0.2, nopat_margin=0.20, ronic=0.10)
    assert r2["sales_to_capital"] == pytest.approx(0.5) and "value-neutral floor" in r2["source"]
    # unmeasured -> the value-neutral ratio
    _o, r3 = lm.ramp_reinvestment(path, g, ramp_years=5, s2c_ratio=None, nopat_margin=0.20, ronic=0.10)
    assert r3["sales_to_capital"] == pytest.approx(0.5) and "not measurable" in r3["source"]
    # a shrinking year deducts nothing
    out4, _r = lm.ramp_reinvestment(path, [-0.1] * 10, ramp_years=5, s2c_ratio=2.0, nopat_margin=0.2, ronic=0.1)
    assert out4 == path


def test_peer_target_margin_needs_five_profitable_members_of_one_own_basket():
    why = []
    assert lm.peer_target_margin(_basis(_REV6[:4], _EBIT6[:3]), tax_rate=0.2, why=why) is None
    assert "fewer than 5" in why[0]
    # a static table is not a market derivation
    assert lm.peer_target_margin(_basis(_REV6, _EBIT6, basis="static"), tax_rate=0.2) is None
    assert lm.peer_target_margin(None, tax_rate=0.2) is None
    # RIVN 2026-12-04: a SECTOR basket pooled Toyota, Ferrari and GM -- never a target
    why = []
    assert lm.peer_target_margin(_basis(_REV6, _EBIT6, basis="sector"), tax_rate=0.2, why=why) is None
    assert "sector basket" in why[0]
    # EV/Revenue on the industry basket, EV/EBIT on another: no member margin off one EV
    why = []
    assert lm.peer_target_margin(_basis(_REV6, _EBIT6, basis="industry", key="Auto", key_ebit="Auto - Parts"),
                                 tax_rate=0.2, why=why) is None
    assert "different baskets" in why[0]
    # another market's basket is borrowed
    why = []
    assert lm.peer_target_margin(_basis(_REV6, _EBIT6, exchange="US"), tax_rate=0.2, market="HKSE", why=why) is None
    assert "not the subject's own market" in why[0]


def test_a_ladder_picked_profile_basket_is_not_the_subjects_own():
    """GRAB (2026-12-04): no assigned profile, the classifier ladder put it on Mature SaaS and the path converged a
    ride-hailing / delivery business to a 28% SaaS EBIT margin."""
    why = []
    assert lm.peer_target_margin(_basis(_REV6, _EBIT6), tax_rate=0.17, profile_is_own=False, why=why) is None
    assert "fallback ladder" in why[0]
    assert lm.peer_target_margin(_basis(_REV6, _EBIT6, basis="industry"), tax_rate=0.17, profile_is_own=False)


def test_peer_target_margin_drops_out_of_band_members():
    cb = _basis(_REV6 + [("G", 9.0)], _EBIT6 + [("G", 10.0)])        # G: 90% EBIT margin, an artefact
    t = lm.peer_target_margin(cb, tax_rate=0.2)
    assert "G" not in [m["symbol"] for m in t["members"]]


def test_owner_set_target_wins():
    cb = _basis(_REV6, _EBIT6)
    t = lm.peer_target_margin(cb, tax_rate=0.2, owner={"ebit_margin": 0.18, "tax_rate": 0.25, "source": "profile",
                                                      "ramp_years": 5})
    assert t["source"] == "owner-set" and t["ebit_margin"] == 0.18 and t["fcf_margin"] == pytest.approx(0.135)
    assert t["ramp_years"] == 5                                    # the owner's ramp, not the proposed default


def test_margin_path_converges_then_holds():
    p = lm.margin_path(-0.10, 0.20, ramp_years=5, years=10)
    assert p[0] == pytest.approx(-0.04) and p[4] == pytest.approx(0.20) and p[-1] == pytest.approx(0.20)
    assert all(b >= a for a, b in zip(p, p[1:]))


def test_margin_path_fades_down_to_a_lower_target():
    """Owner, 2026-12-05: XPeng's +6.2% latest margin fades to the 3.1% target; it is no longer cut to it at once."""
    p = lm.margin_path(0.062, 0.031, ramp_years=3, years=5)
    assert p[0] == pytest.approx(0.062 - 0.031 / 3) and p[2] == pytest.approx(0.031) and p[-1] == pytest.approx(0.031)
    assert all(b <= a for a, b in zip(p, p[1:]))


def test_ramp_scales_with_the_gap_and_is_bounded():
    assert lm.ramp_years(-0.133, 0.222) == 8                     # 35.5pp / 5pp -> 7.1 -> 8
    assert lm.ramp_years(0.05, 0.20) == 3                         # 15pp -> 3
    assert lm.ramp_years(0.10, 0.12) == lm.RAMP_MIN_YEARS          # a small gap still takes the floor
    assert lm.ramp_years(-0.93, 0.22) == lm.RAMP_MAX_YEARS         # a deep burn is held to the ceiling


def test_scenarios_vary_the_ramp_not_the_target():
    # Review F10: the bear may run past the horizon (up to 15 years on a 10-year projection), so a base ramp at the
    # 10-year cap no longer leaves bear == base.
    assert lm.scenario_ramps(8, horizon=10) == {"bear": 12, "base": 8, "bull": 6}
    assert lm.scenario_ramps(10, horizon=10) == {"bear": 15, "base": 10, "bull": 8}
    assert lm.scenario_ramps(3, horizon=10) == {"bear": 4, "base": 3, "bull": 3}   # the bull never below the floor


# ── 2b. stale base, domicile, gross-profit routing ──────────────────────────

def _li(period, **kw):
    from types import SimpleNamespace
    base = {f: None for f in lm.TTM_FLOW_FIELDS}
    base.update({"report_period": period, "cash_and_equivalents": None})
    base.update(kw)
    return SimpleNamespace(**base)


def test_ttm_base_rolls_a_stale_fiscal_year():
    """ANT (2026-12-04): FY2025 revenue 4.6bn against TTM 35.3bn; the annual base made the IV a sixth of spot."""
    fy = _li("2025-12-31", revenue=4.585e9, ebit=-8.06e9, gross_profit=-2.7e9)
    qs = [_li("2026-09-30", revenue=16.956e9, ebit=-0.567e9, gross_profit=5.0e9),
          _li("2026-06-30", revenue=11.555e9, ebit=0.974e9, gross_profit=4.0e9),
          _li("2026-03-31", revenue=4.731e9, ebit=-1.667e9, gross_profit=1.0e9),
          _li("2025-12-31", revenue=2.040e9, ebit=-2.836e9, gross_profit=None)]
    tb = lm.ttm_base([fy], qs)
    assert tb["row"]["revenue"] == pytest.approx(35.282e9)
    assert tb["row"]["ebit"] == pytest.approx(-0.567e9 + 0.974e9 - 1.667e9 - 2.836e9)
    assert tb["row"]["gross_profit"] == -2.7e9 and tb["record"]["kept_annual"] == ["gross_profit"]
    assert tb["record"]["quarters"] == ["2025-12-31", "2026-03-31", "2026-06-30", "2026-09-30"]
    assert tb["record"]["ratio"] == pytest.approx(35.282 / 4.585, abs=1e-3)


def test_ttm_base_leaves_an_ordinary_year_alone():
    fy = _li("2025-12-31", revenue=10.0e9, ebit=-1.0e9)
    qs = [_li(d, revenue=3.0e9) for d in ("2026-09-30", "2026-06-30", "2026-03-31", "2025-12-31")]
    # Review F5 (owner, 2026-12-05): a loss-making fiscal year with four newer quarters always rolls (no 50% gap).
    assert lm.ttm_base([fy], qs)["record"]["ratio"] == pytest.approx(1.2)
    # a profitable fiscal year is never rolled (golden MU, a memory cyclical into its peak: 181 -> 498 if it were)
    big = [_li(d, revenue=6.0e9) for d in ("2026-09-30", "2026-06-30", "2026-03-31", "2025-12-31")]
    assert lm.ttm_base([_li("2025-12-31", revenue=10.0e9, ebit=2.0e9, net_income=1.5e9)], big) is None
    assert lm.ttm_base([fy], big) is not None
    # a half-yearly reporter's rows are not four quarters
    hy = [_li(d, revenue=9.0e9) for d in ("2026-06-30", "2025-12-31", "2025-06-30", "2024-12-31")]
    assert lm.ttm_base([_li("2024-12-31", revenue=10.0e9, ebit=-1.0)], hy) is None
    # a quarter no newer than the fiscal year end
    assert lm.ttm_base([_li("2026-09-30", revenue=1.0e9, ebit=-1.0)], qs) is None


def test_domicile_sets_the_statutory_tax_market():
    assert lm.domicile_tax_market("SG") == "SG" and lm.domicile_tax_market("us") == "US"
    assert lm.domicile_tax_market("KY") is None and lm.domicile_tax_market(None) is None


def test_low_gross_margin_reads_the_companys_own_margin():
    assert lm.use_gross_profit_leg(1.0e9, 10.0e9) is True             # 10%: an automaker
    assert lm.use_gross_profit_leg(-1.0e9, 10.0e9) is True            # negative: still low-margin (no leg prices it)
    assert lm.use_gross_profit_leg(4.3e9, 10.0e9) is False            # 43%: a platform
    assert lm.use_gross_profit_leg(None, 10.0e9) is False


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
                   "per_share": False, "reason": "not_applicable", "moved_to": "EV/Revenue"}]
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


def test_no_qualifying_basket_keeps_todays_treatment():
    """Owner, 2026-12-05: no industry / profile basket of >= 5 own-market members -> the weight is not moved; the leg
    stays, drops on its own and is renormalised as today, and the record says why."""
    rows, na = lm.not_applicable_legs(_CYBER, {"net_income": -5.0}, revenue_block="the basket has 3 members")
    assert [r["name"] for r in rows] == [r["name"] for r in _CYBER]      # P/E still in the method set
    assert {r["name"]: r["weight"] for r in rows}["EV/Revenue"] == 0.20   # nothing moved onto the revenue leg
    assert na[0]["moved_to"] is None and na[0]["kept_reason"] == "the basket has 3 members"
    line = next(x for x in lm.describe({"not_applicable": na}) if x.startswith("Not applicable"))
    assert "renormalised over the other legs as before, because the basket has 3 members" in line


def test_low_gross_margin_weight_moves_to_ev_gross_profit():
    auto = [{"name": "EV/Revenue", "weight": 0.50}, {"name": "P/BV", "weight": 0.30}, {"name": "EV/EBITDA", "weight": 0.20}]
    rows, na = lm.not_applicable_legs(auto, {"ebitda": -1.0, "gross_profit": 2.0}, gross_profit=True)
    w = {r["name"]: r["weight"] for r in rows}
    assert w[lm.GROSS_PROFIT_LEG] == 0.20 and w["EV/Revenue"] == 0.50 and na[0]["moved_to"] == lm.GROSS_PROFIT_LEG
    # gross profit not positive: EV/Gross profit is itself not applicable, so the revenue legs take it
    rows, na = lm.not_applicable_legs(auto, {"ebitda": -1.0, "gross_profit": -2.0}, gross_profit=True)
    assert lm.GROSS_PROFIT_LEG not in {r["name"] for r in rows}


def test_per_share_denominators_print_with_decimals():
    rows, na = lm.not_applicable_legs([{"name": "Forward P/E", "weight": 0.5}, {"name": "EV/NTM Revenue", "weight": 0.5}],
                                      {"ntm_eps": -0.36})
    line = next(x for x in lm.describe({"not_applicable": na}) if x.startswith("Not applicable"))
    assert "-0.36 <= 0" in line                                   # XPeng printed "-1" on a :,.0f format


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


def test_undrawn_committed_credit_counts_as_liquidity():
    r = lm.runway(cash=1.0e9, free_cash_flow=-0.72e9, shares=1.0e9, spot=8.0, undrawn_credit=0.5e9,
                  undrawn_source="us-gaap:LineOfCreditFacilityRemainingBorrowingCapacity, 10-K 2025-12-31")
    assert r["runway_months"] == pytest.approx(25.0) and r["applied"] is False
    assert r["cash_only_runway_months"] == pytest.approx(16.7, abs=0.05)
    assert "undrawn committed credit" in lm.describe({"runway": r})[0]
    r2 = lm.runway(cash=1.0e9, free_cash_flow=-1.0e9, shares=1.0e9, spot=8.0, undrawn_credit=0.5e9)
    assert r2["raise"] == pytest.approx(2.0e9 - 1.5e9)                 # 24 months of burn less cash AND the facility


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
    # Gap 13 (2026-12-05, general): EBITDA +6% on EBIT -4% does not cover D&A, so the basket's EV/EBITDA (a basket that
    # converts EBITDA to EBIT) prices nothing, so the leg is unavailable (tests/test_lossmaker_gaps.py checks the flag).
    assert out["methods_unavailable"] == ["EV/EBITDA"]
    assert not any(f.startswith("OE≤0") for f in out["flags"])     # the superseded cascade line is gone
    # The multiples are untouched by the path: no growth premium is read off an assumed margin.
    before = h.run_case(case, "off")
    assert out["legs"]["EV/Revenue"]["value"] == before["legs"]["EV/Revenue"]["value"]
    assert out["rating_state"] == "rated"


# ── 2026-12-05 owner decisions: classification, filed liquidity, the gross-profit field ───────────

def test_a_loss_after_a_profitable_history_is_not_pre_profit():
    """Meituan (2026-12-05): EBIT positive in 2023 and 2024, a loss in 2025 on the delivery subsidy war. A window mean
    of owner earnings that dips to zero must not put it on the path to a peer margin."""
    st = _detect(mean_oe_margin=-0.001, profitable_years=2)
    assert st["kind"] == "profitable_history" and st["profitable_years"] == 2
    assert _detect(profitable_years=1)["kind"] == "pre_profit_growth"
    # the cycle and decline readings still come first
    assert _detect(profitable_years=3, cycle={"cyclical": True})["kind"] == "cyclical"


def test_sec_facts_reads_undrawn_committed_credit():
    from datetime import date
    from src.filings.sec_facts import parse_companyfacts
    from tests.test_filings_p0 import _cf
    lc = {"LineOfCreditFacilityRemainingBorrowingCapacity": {"units": {"USD": [
        {"end": "2026-09-26", "val": 1.75e9, "accn": "0000000001-26-000010", "form": "10-K", "fy": 2026, "fp": "FY",
         "filed": "2026-11-03"}]}}}
    rec = parse_companyfacts(_cf(extra=lc), today=date(2026, 12, 1))
    u = rec["liquidity"]["undrawn_credit"]
    assert u["value"] == 1.75e9 and u["concept"] == "us-gaap:LineOfCreditFacilityRemainingBorrowingCapacity"
    assert "liquidity" not in parse_companyfacts(_cf(), today=date(2026, 12, 1))   # absent when not filed


def test_member_ev_gross_profit_is_ev_revenue_over_gross_margin():
    from src.data.regional_comps import FIELDS, ev_gross_profit_from_ttm
    assert "ev_gross_profit" in FIELDS
    ok = {"grossProfitMarginTTM": 0.20, "operatingProfitMarginTTM": 0.05}
    assert ev_gross_profit_from_ttm(0.8, ok) == {"gross_margin": 0.20, "operating_margin": 0.05,
                                                 "ev_gross_profit": pytest.approx(4.0)}
    assert ev_gross_profit_from_ttm(0.8, {"grossProfitMarginTTM": -0.05}) == {"gross_margin": -0.05}
    assert ev_gross_profit_from_ttm(None, {}) == {}
    # Guard (owner, 2026-12-05): a member losing money at the operating line does not price gross profit.
    loss = {"grossProfitMarginTTM": 0.18, "operatingProfitMarginTTM": -0.04}
    assert "ev_gross_profit" not in ev_gross_profit_from_ttm(0.8, loss)
    assert "ev_gross_profit" not in ev_gross_profit_from_ttm(0.8, {"grossProfitMarginTTM": 0.18})


def test_flag_off_never_shows_the_gross_profit_multiple(monkeypatch):
    """Off, the stored EV / gross profit never reaches the peer dict (no multiple that nothing prices is shown)."""
    from src.data import regional_comps as rc, sector_profiles as sp
    cell = {"value": 3.3, "basis": "industry", "cohort": "all", "peer_count": 8, "key": "Auto - Manufacturers",
            "exchange": "HKSE"}
    monkeypatch.setattr(sp, "_regional_peer_multiples",
                        lambda *a, **k: {"ev_gross_profit": dict(cell), "ev_revenue": {**cell, "value": 0.3}})
    monkeypatch.setattr(rc, "profile_basket_multiples", lambda *a, **k: {})
    monkeypatch.setattr(rc, "get_fmp_classification", lambda *a, **k: {})
    monkeypatch.setattr(rc, "latest_refresh_age_days", lambda *a, **k: 1.0)
    monkeypatch.setenv(lm.FLAG, "off")
    off = sp.get_sector_peer_multiples("Consumer", exchange="HKSE")
    assert "ev_gross_profit" not in off and "ev_gross_profit" not in off["_comp_basis"] and off["ev_revenue"] == 0.3
    monkeypatch.setenv(lm.FLAG, "on")
    assert sp.get_sector_peer_multiples("Consumer", exchange="HKSE")["ev_gross_profit"] == 3.3


# ── Owner decisions of 2026-12-05 (second round): guard, burn, profitable history, owner ramp, turnaround ────────

def test_evgp_leave_one_out_guard_refuses_a_median_one_member_decides():
    """XPeng's pre-guard HK basket: leaving one member out moved the median 1.14x..2.79x (2.44x)."""
    cell = {"key": "Auto - Manufacturers", "members_used": [{"symbol": s_, "value": v_} for s_, v_ in (
        ("1211", 3.85), ("0175", 0.49), ("2333", 5.10), ("9927", 0.56), ("9866", 0.27), ("1585", 1.73), ("2451", 6.29))]}
    st = lm.evgp_stability(cell)
    assert st["ratio"] == pytest.approx(2.79 / 1.145, rel=1e-3)
    assert "unstable" in lm.evgp_stability_problem(cell)
    us = {"key": "Auto - Manufacturers", "members_used": [{"symbol": str(i), "value": v_} for i, v_ in enumerate(
        (5.88, 17.22, 9.96, 7.59, 3.53, 1.93, 4.14, 4.80, 5.46))]}
    assert lm.evgp_stability_problem(us) is None


def test_runway_burn_is_operating_cash_flow_less_maintenance_capex():
    """CRWV: free cash flow -20.4bn is growth capex; burn is OCF less maintenance capex (D&A capped at capex)."""
    assert lm.runway(cash=5.6e9, free_cash_flow=-20.4e9, shares=5.6e8, spot=48.0, operating_cash_flow=4.0e9,
                     maintenance_capex=3.0e9, maintenance_source="D&A") is None
    r = lm.runway(cash=1.0e9, free_cash_flow=-9.0e9, shares=1e8, spot=10.0, operating_cash_flow=-1.0e9,
                  maintenance_capex=0.5e9, maintenance_source="D&A")
    assert r["annual_burn"] == pytest.approx(1.5e9) and r["burn_basis"].startswith("operating cash flow")
    r2 = lm.runway(cash=1.0e9, free_cash_flow=-2.0e9, shares=1e8, spot=10.0)
    assert r2["annual_burn"] == pytest.approx(2.0e9) and r2["burn_basis"] == "free cash flow"


def test_profitable_history_weight_goes_to_normalised_legs_never_revenue():
    methods = [{"name": "P/E", "weight": 0.25}, {"name": "FCF Yield", "weight": 0.10}, {"name": "EV/Revenue", "weight": 0.15},
               {"name": "EV/EBITDA", "weight": 0.50}]
    den = {"net_income": -0.27e9, "fcf": -4.9e9, "normalized_net_income": 2.0e9, "ebitda": 9e9}
    rows, na = lm.not_applicable_legs(methods, den, kind="profitable_history")
    by = {r["name"]: r for r in rows}
    assert by["P/E (norm)"]["weight"] == pytest.approx(0.25)
    assert by["EV/Revenue"]["weight"] == pytest.approx(0.15)                 # untouched
    fy = next(r for r in na if r["method"] == "FCF Yield")
    assert fy["moved_to"] is None and "never a revenue multiple" in fy["kept_reason"]


def test_owner_set_ramp_still_varies_by_scenario():
    assert lm.scenario_ramps(5, horizon=10) == {"bear": 8, "base": 5, "bull": 4}


def test_structural_decline_with_an_owner_through_cycle_margin_is_a_turnaround():
    cyc = {"loss_making_mid_cycle": True}
    base = dict(latest_oe_margin=0.0005, mean_oe_margin=-0.03, net_income=2e9, ebit=5e9, ebitda=7e9, growth=0.08,
                cycle=cyc, profitable_years=2)
    assert lm.detect(**base)["kind"] == "structural_decline"
    assert lm.detect(**base, turnaround_margin={"ebit_margin": 0.078})["kind"] == lm.TURNAROUND


def test_turnaround_margin_record_reads_like_target_margins():
    from src.data import valuation_constants as vc
    doc = {"turnaround_margins": {"profiles": {}, "tickers": {"BA": {"ebit_margin": 0.078, "status": "PROPOSED",
                                                                       "basis": "own 2009-2018 median"}}}}
    t = vc.turnaround_margin("ba", "Commercial Aerospace & Engines", doc=doc)
    assert t["ebit_margin"] == 0.078 and t["status"] == "PROPOSED" and t["source"] == "ticker"
    assert vc.turnaround_margin("GE", "Commercial Aerospace & Engines", doc=doc) is None


def test_sales_to_capital_never_credits_a_working_capital_release():
    """ANT / SNOW (2026-12-05): deferred revenue released more cash than capex used, so net reinvestment was negative;
    the ladder drops the release (then D&A) rather than falling to an unmeasured ratio."""
    rows = [{"period": str(2020 + i), "revenue": 100.0 * 1.5 ** i, "capital_expenditure": -6.0,
             "depreciation_and_amortization": 2.0, "change_in_working_capital": 9.0} for i in range(5)]
    r = lm.sales_to_capital(rows)
    assert r["value"] == pytest.approx((100 * 1.5 ** 4 - 100) / 16.0) and "not credited" in r["basis"]
    rows2 = [dict(r_, depreciation_and_amortization=8.0) for r_ in rows]
    r2 = lm.sales_to_capital(rows2)
    assert r2["value"] == pytest.approx((100 * 1.5 ** 4 - 100) / 24.0) and "gross capex" in r2["basis"]


def test_a_member_without_ev_ebit_is_a_loss_maker_only_on_the_baskets_own_evidence():
    """MU (P/E 8.6x, ROIC 50%) and PDD (P/E 8.8x) carry no EV/EBIT reading and are profitable: their margin is
    unreadable and they leave the cohort, named. SNAP (ROIC -2%) is a loss-maker; so is a member with no ROIC and no
    positive EV/EBITDA or P/E."""
    cb = _basis(_REV6 + [("MU", 5.2), ("SNAP", 1.5), ("ZZ", 2.0)], _EBIT6)
    same = {"basis": "profile", "key": "Mature SaaS", "exchange": "US"}
    cb["roic"] = {**same, "members_used": [{"symbol": "MU", "value": 0.5}, {"symbol": "SNAP", "value": -0.02}]}
    cb["pe"] = {**same, "members_used": [{"symbol": "MU", "value": 8.6}]}
    t = lm.peer_target_margin(cb, tax_rate=0.2)
    c = t["cohort"]
    assert c["margin_unreadable"] == ["MU"] and sorted(c["loss_making_members"]) == ["D", "SNAP", "ZZ"]
    assert "MU" in t["basis"] and c["members"] == 8
    # a ROIC cell from ANOTHER basket is not evidence
    cb["roic"]["key"] = "Other"
    assert "MU" in lm.peer_target_margin(cb, tax_rate=0.2)["cohort"]["margin_unreadable"]
