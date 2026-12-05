"""Independent review of LOSSMAKER_VALUATION (2026-12-05, branch review/lossmaker).

Each `xfail(strict=True)` test pins a defect found in review: it fails today and will XPASS (and so fail the suite)
once the defect is fixed, so whoever fixes it must also flip the test. The plain tests pin behaviour the review found
correct. Synthetic cases run the full run_dcf_agent with every seam patched (scripts/review_lossmaker_cliffs.py);
real cases replay tests/fixtures/lossmaker_review (recorded 2026-12-05 from live FMP and a read-only copy of the
production comps store) in a fresh interpreter, offline.
"""
from __future__ import annotations

import contextlib
import functools
import io
import math

import pytest

from scripts.review_lossmaker_cliffs import run, saas
from src.memory import golden_capture as gc

REVIEW = gc.PROJECT_ROOT / "tests" / "fixtures" / "lossmaker_review"


def _iv(**kw):
    rows = kw.pop("rows")
    with contextlib.redirect_stdout(io.StringIO()):
        s = run(rows, **kw)
    return s


def _base(s):
    return (s.get("iv") or {}).get("base")


def _rel(a, b):
    return abs(a - b) / max(abs(a), abs(b))


# ── Cliffs (scenario 1) ─────────────────────────────────────────────────────

@pytest.mark.xfail(strict=True, reason="REVIEW F2: the window-mean owner-earnings sign is a cliff: +0.016% -> DCF "
                                       "13.07 held at the mean, -0.004% -> path to the 22% peer margin, DCF 103.47 "
                                       "(base IV 48.83 -> 98.55, +102%)")
def test_owner_earnings_sign_is_not_a_cliff():
    a, b = _iv(rows=saas(sbc=0.2062)), _iv(rows=saas(sbc=0.2064))
    assert _rel(_base(a), _base(b)) < 0.10


@pytest.mark.xfail(strict=True, reason="REVIEW F5: GROWTH_MIN is a cliff: growth 9.95% -> kind other, DCF off, base "
                                       "92.54; 10.0% -> path, base 76.70 (-17%)")
def test_growth_threshold_is_not_a_cliff():
    a, b = _iv(rows=saas(g=0.0995)), _iv(rows=saas(g=0.10))
    assert _rel(_base(a), _base(b)) < 0.10


@pytest.mark.xfail(strict=True, reason="REVIEW F5: STALE_BASE_GAP is a cliff: TTM x1.49 -> base 95.82, x1.51 -> 128.66")
def test_ttm_gap_threshold_is_not_a_cliff():
    from scripts.review_lossmaker_experiments import _q
    a = _iv(rows=saas(), quarters=_q(4.81e9 * 1.49 / 4))
    b = _iv(rows=saas(), quarters=_q(4.81e9 * 1.51 / 4))
    assert _rel(_base(a), _base(b)) < 0.10


def test_runway_threshold_is_continuous():
    """Reviewed and correct: the raise is burn x 24/12 - liquidity, so it is zero at the threshold."""
    burn = 0.10 * 4.81e9
    a = _iv(rows=saas(fcf=-0.10, sbc=0.05, cash=burn * 23.9 / 12, debt=0.0))
    b = _iv(rows=saas(fcf=-0.10, sbc=0.05, cash=burn * 24.1 / 12, debt=0.0))
    assert _rel(_base(a), _base(b)) < 0.01


# ── Monotonicity (scenario 2) ───────────────────────────────────────────────

def test_more_cash_never_lowers_iv():
    ivs = [_base(_iv(rows=saas(fcf=-0.10, sbc=0.05, cash=c, debt=0.0))) for c in (0.1e9, 0.8e9, 1.2e9, 3.0e9)]
    assert ivs == sorted(ivs)


@pytest.mark.xfail(strict=True, reason="REVIEW F1: more burn raises IV across the withdrawal boundary: FCF -65% -> "
                                       "base 47.77 (path DCF 18.73 carries 0.55), -70% -> 83.38 (path withdrawn, DCF "
                                       "dropped, EV/Revenue carries 0.78)")
def test_more_burn_never_raises_iv():
    a = _iv(rows=saas(fcf=-0.65, sbc=0.05, cash=0.5e9, debt=0.0))
    b = _iv(rows=saas(fcf=-0.70, sbc=0.05, cash=0.5e9, debt=0.0))
    assert _base(b) <= _base(a)


# ── Scope (scenario 4) ──────────────────────────────────────────────────────

@pytest.mark.xfail(strict=True, reason="REVIEW F4: a cyclical's loss-making trough year is rolled to a recovering TTM "
                                       "(x1.51) and the normalisation reads it: base 28.72 -> 51.46 (+79%)")
def test_cyclical_trough_is_not_rolled_to_ttm():
    from scripts.lossmaker_before_after import cases
    from scripts.review_lossmaker_experiments import _q
    c = next(x for x in cases() if x["ticker"] == "SYN_CHEM")
    q = _q(c["rows"][0].revenue * 1.51 / 4, ni=0.10, ebit=0.14, fcf=0.10, sbc=0.005, gm=0.3)
    for r in q:
        r.cash_and_equivalents, r.total_debt, r.net_debt, r.total_equity = 1.5e9, 4e9, 2.5e9, 9e9
        r.total_assets, r.book_value_per_share, r.shares_outstanding = 18e9, 30.0, 3e8
    kw = dict(price=40.0, shares=3e8, profile=c["profile"], sector=c["sector"], basket_cells={}, quarters=q,
              t="SYN_CHEM")
    assert _base(_iv(rows=c["rows"], flag="on", **kw)) == _base(_iv(rows=c["rows"], flag="off", **kw))


@pytest.mark.xfail(strict=True, reason="REVIEW F6: the not-applicable test reads trailing EBITDA while the EV/EBITDA "
                                       "leg prices NTM consensus EBITDA (plan E23): a valid leg is called not "
                                       "applicable and its weight moved")
def test_not_applicable_reads_the_denominator_the_leg_prices():
    from src.data.models import AnalystEstimates
    r = 4.81e9
    fwd = [AnalystEstimates(ticker="SYN_X", period_end="2026-12-31", revenue_avg=r * 1.2, revenue_low=r * 1.15,
                            revenue_high=r * 1.25, ebitda_avg=r * 0.12, ebitda_low=r * 0.096, ebitda_high=r * 0.144,
                            ebit_avg=r * 0.024, ebit_low=0.0, ebit_high=r * 0.048, eps_avg=-0.1, eps_low=-0.3,
                            eps_high=0.1, analyst_count_eps=12, analyst_count_revenue=12),
           AnalystEstimates(ticker="SYN_X", period_end="2027-12-31", revenue_avg=r * 1.44, revenue_low=r * 1.35,
                            revenue_high=r * 1.5, ebitda_avg=r * 0.2, ebitda_low=r * 0.17, ebitda_high=r * 0.23,
                            ebit_avg=r * 0.086, ebit_low=r * 0.02, ebit_high=r * 0.1, eps_avg=0.5, eps_low=0.2,
                            eps_high=0.8, analyst_count_eps=12, analyst_count_revenue=12)]
    s = _iv(rows=saas(ebitda=-0.02), fwd=fwd)
    assert "EV/EBITDA" not in (s.get("methods_not_applicable") or [])


# ── Robustness (scenario 5) ─────────────────────────────────────────────────

# REVIEW F9 (xfail removed on cherry-pick, 2026-12-05): this already passes on feat/lossmaker-gaps -- gap 13 prices
# EV/EBITDA on the basket's operating basis and refuses the infinite leg. The isfinite guards land with the fixes.
def test_an_infinite_input_is_never_a_rated_value():
    rows = saas()
    rows[0].ebitda = float("inf")
    s = _iv(rows=rows)
    assert s.get("rating_state") != "rated" or math.isfinite(_base(s))


def test_zero_shares_is_a_stated_skip():
    s = _iv(rows=saas(shares=0.0))
    assert "no_shares_data" in str(s.get("skip"))


# ── Real names (scenarios 3, 4, 7) ──────────────────────────────────────────

@functools.lru_cache(maxsize=None)
def _real(name: str, flag: str) -> dict:
    from scripts.review_lossmaker_replay import replay
    r = replay(name, flag, REVIEW)
    assert r.get("replay_misses") in (0, None), r.get("miss_keys")
    return r


needs_fixtures = pytest.mark.skipif(not REVIEW.exists(), reason="lossmaker_review fixtures absent")


@needs_fixtures
@pytest.mark.xfail(strict=True, reason="REVIEW F3: LMND (insurer, Insurance (P&C)) is detected pre_profit_growth; P/E "
                                       "(ops) weight moves to a NEW EV/NTM Revenue row: base 13.50 -> 24.18 (+79%)")
def test_insurer_never_moves_weight_to_a_revenue_multiple():
    on = _real("LMND", "on")
    assert "EV/NTM Revenue" not in (on.get("legs") or {})


@needs_fixtures
@pytest.mark.xfail(strict=True, reason="REVIEW F3: SOFI (bank holding company) gets an equity-raise runway on "
                                       "operating cash flow that carries loan originations (23.5 months, 0.9% dilution)")
def test_lender_gets_no_equity_runway():
    assert not (((_real("SOFI", "on").get("lossmaker") or {}).get("runway") or {}).get("applied"))


@needs_fixtures
@pytest.mark.xfail(strict=True, reason="REVIEW F6: CVNA's EV/EBITDA and SOFI's P/E (norm) are published as 'not "
                                       "applicable ... renormalised' while each still carries its full weight in the "
                                       "blend (no display-only figures)")
def test_a_not_applicable_leg_carries_no_weight():
    for name in ("CVNA", "SOFI"):
        on = _real(name, "on")
        legs = on.get("legs") or {}
        for m in on.get("methods_not_applicable") or []:
            assert float((legs.get(m) or {}).get("weight") or 0) == 0, (name, m)


@needs_fixtures
@pytest.mark.xfail(strict=True, reason="REVIEW F7: Horizon Robotics (09660.HK) has 0% of its profile computable flag "
                                       "off; flag on, 70% of the weight moves to an added EV/NTM Revenue row and the "
                                       "name is RATED on that one leg at 100%")
def test_moved_weight_alone_never_rates_a_name():
    on = _real("09660_HK", "on")
    legs = on.get("legs") or {}
    assert not (on.get("rating_state") == "rated" and set(legs) == {"EV/NTM Revenue"})


@needs_fixtures
@pytest.mark.xfail(strict=True, reason="REVIEW F8: the same company gets the path on one listing and not the other: "
                                       "Kingsoft Cloud 3896.HK path applied (HKSE industry basket) and rated; KC (ADR) "
                                       "refused (ladder-picked profile basket) and unrated")
def test_one_company_one_path_decision_across_listings():
    hk = bool((((_real("03896_HK", "on").get("lossmaker") or {}).get("path")) or {}).get("applied"))
    adr = bool((((_real("KC", "on").get("lossmaker") or {}).get("path")) or {}).get("applied"))
    assert hk == adr
