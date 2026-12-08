"""Owner, 2026-12-08 (CSCO review): plan E28 on the EPS-only branch. An adjusted (non-GAAP) EPS cannot set a GAAP
margin -- CSCO's $6.00 adjusted EPS back-solved a 34.9% EBIT margin against 24.3% filed GAAP (base IV 89.47 -> 87.09;
09888.HK, also adjusted, 101.65 -> 93.63)."""
from __future__ import annotations

from src.agents.analysis import guidance_forecast as gfm

_HIST = {"tax_rate": 0.18, "interest": 1_000.0, "revenue": 56_000.0, "ebit_margin": 0.243, "da_pct_revenue": 0.04,
         "non_operating_ratio": 0.0, "non_operating_ratio_used": 0.0}


def _targets(**kw):
    t = {"T": 1, "g1": 0.05, "g2": None, "target": None, "m1": None, "m2": None, "eps1": 3.0, "eps2": None}
    t.update(kw)
    return t


def _dec(**kw):
    return gfm.deconstruct(_targets(**kw), dict(_HIST), 4_000.0, gfm.load_cfg(), 0.05)


def test_adjusted_eps_does_not_back_solve_the_margin():
    out = _dec(eps_adjusted=True)
    assert out.get("margin_T_implied") is None
    assert any("adjusted (non-GAAP) basis" in f for f in out["flags"])


def test_gaap_eps_still_back_solves_the_margin():
    out = _dec()
    assert out.get("margin_T_implied") is not None


def test_a_measured_basis_ratio_keeps_the_back_solve():
    out = _dec(eps_adjusted=True, eps_basis_ratio=0.8)
    assert out.get("margin_T_implied") is not None
