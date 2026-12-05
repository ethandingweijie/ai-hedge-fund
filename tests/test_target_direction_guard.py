"""CFA round 2, D1 (owner, 2026-12-05): the weighted 12-month target sits on the same side of spot as the weighted
intrinsic value, and the target is published split into its carry and capture parts.

MU (prod 2026-12-03): PW-IV 721 below a 748.44 spot, yet targets 767 / 827 / 893 and a weighted target +10.5%.
00700: base IV 335.5 below a 341.8 spot, target 372.9 (+9.1%).
"""
from __future__ import annotations

import pytest

from src.agents.analysis.target_guard import direction_guard

MU_IVS = {"bear": 557.0, "base": 735.0, "bull": 860.0}
P = {"bear": 0.20, "base": 0.55, "bull": 0.25}


def _pw(d, p):
    return sum(p[s] * d[s] for s in d)


def test_guard_binds_when_pw_iv_below_spot_and_carry_lifts_the_target_above_it():
    g = direction_guard(MU_IVS, P, spot=748.44, capture=0.35, carry=1.105)
    assert g["binds"]
    assert g["weighted"]["intrinsic_value"] < 748.44
    assert g["weighted"]["target_unguarded"] > 748.44                   # the defect
    assert g["weighted"]["target"] == pytest.approx(748.44, abs=1e-3)   # held at spot
    # the published target is still the probability-weighted sum of the scenario targets
    assert _pw({s: r["target"] for s, r in g["scenarios"].items()}, P) == pytest.approx(g["weighted"]["target"], abs=1e-3)
    assert 1.0 <= g["carry_effective"] < g["carry_nominal"]
    assert g["sentence"] and "held at spot" in g["sentence"]
    # scenario ordering survives
    t = {s: r["target"] for s, r in g["scenarios"].items()}
    assert t["bear"] < t["base"] < t["bull"]


def test_guard_is_symmetric_when_carry_below_one_pulls_an_upside_target_under_spot():
    # dividend yield above Ke: carry 0.97 on a small positive gap
    g = direction_guard({"bear": 98.0, "base": 102.0, "bull": 106.0}, {"bear": .25, "base": .5, "bull": .25},
                        spot=100.0, capture=0.35, carry=0.97)
    assert g["weighted"]["intrinsic_value"] > 100.0
    assert g["weighted"]["target_unguarded"] < 100.0
    assert g["binds"] and g["weighted"]["target"] == pytest.approx(100.0, abs=1e-6)
    assert g["carry_nominal"] < g["carry_effective"] <= 1.0


def test_no_bind_when_target_and_iv_agree():
    g = direction_guard({"bear": 90.0, "base": 130.0, "bull": 160.0}, {"bear": .2, "base": .55, "bull": .25},
                        spot=100.0, capture=0.35, carry=1.08)
    assert not g["binds"] and g["sentence"] is None
    assert g["carry_effective"] == pytest.approx(1.08)
    assert g["weighted"]["target"] == pytest.approx(g["weighted"]["target_unguarded"], abs=1e-3)


@pytest.mark.parametrize("carry", [1.105, 1.0, 0.96])
def test_the_split_adds_up_on_every_scenario_and_the_weighted_row(carry):
    g = direction_guard(MU_IVS, P, spot=748.44, capture=0.35, carry=carry)
    for row in list(g["scenarios"].values()) + [g["weighted"]]:
        assert 748.44 + row["carry_part"] + row["capture_part"] == pytest.approx(row["target"], abs=1e-3)


def test_kill_switch(monkeypatch):
    monkeypatch.setenv("TARGET_DIRECTION_GUARD", "off")
    g = direction_guard(MU_IVS, P, spot=748.44, capture=0.35, carry=1.105)
    assert not g["binds"] and g["weighted"]["target"] > 748.44
    assert g["weighted"]["carry_part"] > 0       # the split is still published


def test_scenario_agent_writes_the_guarded_targets_everywhere():
    from src.agents.analysis.scenario_agent import _apply_direction_guard
    spot, cap, carry = 748.44, 0.35, 1.105
    rows = {s: {"intrinsic_value": iv, "target": round((spot + cap * (iv - spot)) * carry, 2)} for s, iv in MU_IVS.items()}
    dcf = {"pt_bridge": {"spot": spot, "capture": cap, "carry": {"factor": carry}, "scenarios": rows},
           "12m_targets": {s: r["target"] for s, r in rows.items()}}
    sd = {"12m_price_target": round(_pw({s: r["target"] for s, r in rows.items()}, P), 2),
          "12m_targets_by_scenario": dict(dcf["12m_targets"])}
    g = _apply_direction_guard(sd, dcf, P)
    assert g["binds"]
    assert sd["12m_price_target"] == pytest.approx(spot, abs=0.01)
    assert sd["target_decomposition"]["binds"]
    for s in MU_IVS:
        assert dcf["pt_bridge"]["scenarios"][s]["target"] == sd["12m_targets_by_scenario"][s] == dcf["12m_targets"][s]
        assert dcf["pt_bridge"]["scenarios"][s]["target_unguarded"] > dcf["pt_bridge"]["scenarios"][s]["target"]
    assert dcf["pt_bridge"]["direction_guard"]["binds"]


def test_pdf_page_one_line_shows_the_split_and_the_guard_sentence():
    from src.utils.pdf_report import _target_split_text
    g = direction_guard(MU_IVS, P, spot=748.44, capture=0.35, carry=1.105)
    txt = _target_split_text({"target_decomposition": g})
    assert "carry" in txt and "capture" in txt and "held at spot" in txt
    g2 = direction_guard({"bear": 90.0, "base": 130.0, "bull": 160.0}, P, spot=100.0, capture=0.35, carry=1.08)
    txt2 = _target_split_text({"target_decomposition": g2})
    assert "carry" in txt2 and "held at spot" not in txt2
    assert _target_split_text({}) is None
