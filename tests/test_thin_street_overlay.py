"""LOW-confidence research with a thin street prices the model's own forecast (owner, 2026-12-23: Dawning)."""
import copy

import pytest

from src.agents.analysis import dcf_agent as d

GF = {"rows": [{"ebit": 100.0, "da": 50.0, "eps": 1.0, "revenue": 1000.0},
               {"ebit": 200.0, "da": 100.0, "eps": 2.0, "revenue": 2000.0}]}
FWD = {"eps": {"base": 3.0}, "ebitda": {"base": 570.0}, "revenue": {"base": 2100.0}, "ebit": {"base": 400.0},
       "analyst_count_eps": 2, "analyst_count_revenue": 3}


def _go(conf="LOW", fwd=None, gf=GF, e=0.5):
    return d._guidance_forward_overlay({"confidence": conf, "estimates": {}}, copy.deepcopy(fwd or FWD), "base", gf, 1000.0, ntm_e=e)


def test_low_confidence_and_thin_street_price_the_forecast_at_ntm():
    o = _go()
    assert o["ebitda"]["base"] == pytest.approx(225.0) and o["eps"]["base"] == pytest.approx(1.5)
    assert o["_consensus"]["ebitda"]["base"] == 570.0                      # kept beside the leg
    assert "only 3 analysts" in o["_source"]["ebitda"]["base"]
    assert _go(e=0.0)["ebitda"]["base"] == pytest.approx(150.0)            # no roll: year one


def test_a_covered_street_or_no_forecast_or_the_switch_leaves_consensus(monkeypatch):
    five = {**FWD, "analyst_count_revenue": 5}
    assert _go(fwd=five) == five                                           # the larger count decides
    assert _go(gf=None) == FWD and _go(gf={"rows": []}) == FWD
    monkeypatch.setenv("THIN_STREET_OWN_FORECAST", "off")
    assert _go() == FWD


def test_a_loss_making_forecast_does_not_replace_the_metric():
    o = _go(gf={"rows": [{"ebit": -500.0, "da": 50.0, "eps": -1.0, "revenue": 1000.0}] * 2})
    assert o["ebitda"]["base"] == 570.0 and o["eps"]["base"] == 3.0 and o["revenue"]["base"] == pytest.approx(1000.0)


def test_the_input_is_not_mutated():
    f = copy.deepcopy(FWD)
    d._thin_street_overlay(f, "base", GF, 0.5)
    assert f == FWD
