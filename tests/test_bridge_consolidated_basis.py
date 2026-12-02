"""Owner, 2026-12-02 (Singtel): with the equity-accounted stakes in the equity bridge, every leg prices CONSOLIDATED
earnings -- the associates are counted once, in the bridge."""
import pytest

from src.agents.analysis import dcf_agent as d
from src.agents.analysis import guidance_forecast as gf


@pytest.fixture(autouse=True)
def _on(monkeypatch):
    monkeypatch.delenv("BRIDGE_CONSOLIDATED_BASIS", raising=False)


def test_eps_is_read_net_of_all_the_income_it_contains_but_only_carried_income_is_carried():
    hist = {"non_operating_ratio": 0.15, "non_operating_ratio_used": 0.0}          # stakes bridged: nothing carried
    assert gf.nonop_ratio_in_eps(hist) == 0.15
    assert gf.income_valued_elsewhere_ratio(hist) == 0.15
    unbridged = {"non_operating_ratio": 0.15, "non_operating_ratio_used": 0.15}
    assert gf.income_valued_elsewhere_ratio(unbridged) == 0.0


def test_kill_switch_restores_the_old_reading(monkeypatch):
    monkeypatch.setenv("BRIDGE_CONSOLIDATED_BASIS", "off")
    hist = {"non_operating_ratio": 0.15, "non_operating_ratio_used": 0.0}
    assert gf.nonop_ratio_in_eps(hist) == 0.0 and gf.income_valued_elsewhere_ratio(hist) == 0.0


def test_eps_implied_margin_strips_associates_income():
    hist = {"non_operating_ratio": 0.15, "non_operating_ratio_used": 0.0, "tax_rate": 0.2, "interest": 0.0}
    m = gf._eps_implied_ebit_margin(0.20, 15e9, hist, 16e9)                          # NI 3.2bn, of which 2.25bn associates
    assert round(m, 4) == round((3.2e9 - 2.25e9) / 0.8 / 15e9, 4)


def _fwd(ebitda_cur=5.6e9, ebitda_cons=6.66e9):
    return {"ebitda": {"base": ebitda_cur, "bear": ebitda_cur, "bull": ebitda_cur},
            "_source": {"ebitda": {"base": "guidance-derived FY+1 revenue x margin", "bear": "g", "bull": "g"}},
            "_consensus": {"ebitda": {"base": ebitda_cons, "bear": ebitda_cons, "bull": ebitda_cons}}}


def test_street_ebitda_far_above_consolidated_is_proportionate_when_stakes_are_bridged():
    t1 = d._BRIDGE_NON_OPERATING_ASSETS.set(56.3e9)
    t2 = d._CONSOLIDATED_FWD.set({"ebitda": 3.75e9, "ebit": 1.17e9})
    try:
        out, decided, flag = d._street_basis_guard(_fwd(), "base", None, 14, "ebitda")
        assert decided == "consolidated" and out["ebitda"]["base"] == 3.75e9 and "proportionate" in flag
        out_b, _, _ = d._street_basis_guard(_fwd(), "bear", decided, 14, "ebitda")
        assert out_b["ebitda"]["bear"] == 3.75e9                                      # every scenario, one basis
    finally:
        d._CONSOLIDATED_FWD.reset(t2)
        d._BRIDGE_NON_OPERATING_ASSETS.reset(t1)


def test_without_the_bridge_the_street_basis_rule_is_unchanged():
    t2 = d._CONSOLIDATED_FWD.set({"ebitda": 3.75e9})
    try:
        out, decided, flag = d._street_basis_guard(_fwd(), "base", None, 14, "ebitda")
        assert decided is True and out["ebitda"]["base"] == 6.66e9                      # reverts to consensus, as before
    finally:
        d._CONSOLIDATED_FWD.reset(t2)


def test_street_close_to_consolidated_is_left_alone():
    t1 = d._BRIDGE_NON_OPERATING_ASSETS.set(116.6e9)
    t2 = d._CONSOLIDATED_FWD.set({"ebitda": 330e9})
    try:
        out, decided, _ = d._street_basis_guard(_fwd(340e9, 345e9), "base", None, 20, "ebitda")
        assert decided is False and out["ebitda"]["base"] == 340e9                      # China Mobile: same basis
    finally:
        d._CONSOLIDATED_FWD.reset(t2)
        d._BRIDGE_NON_OPERATING_ASSETS.reset(t1)
