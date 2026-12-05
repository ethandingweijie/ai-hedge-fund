"""Real loss-makers through the recorded fixtures (tests/fixtures/lossmaker_real, re-recorded 2026-12-05).

Each fixture is replayed offline (no network, no database) with the LOSSMAKER_VALUATION flag forced off or on; a
fixture with a production run gets that run's archived guidance block back (`archived_state_patch`). These pin the
four defects of the 2026-12-04 run and the owner's 2026-12-05 decisions on real data, not synthetic rows.
"""
from __future__ import annotations

import functools
import json
import os
import subprocess
import sys

import pytest

from src.agents.analysis import lossmaker as lm_mod

from src.memory import golden_capture as gc

pytestmark = pytest.mark.skipif(not (gc.PROJECT_ROOT / "tests" / "fixtures" / "lossmaker_real").exists(),
                                reason="lossmaker_real fixtures absent")


_CHILD = """
import json, sys
from pathlib import Path
sys.path.insert(0, {root!r})
from src.memory import golden_capture as gc
from scripts.lossmaker_before_after import REAL_ROOT, archived_state_patch
from src.memory.golden_replay import replay_fixture
gc.GOLDEN_ROOT = REAL_ROOT
gc.PINNED_ENV["LOSSMAKER_VALUATION"] = {flag!r}
gc.PINNED_ENV["CONSENSUS_SBC_RESTATE"] = "on"   # loss-maker replays assume gap 9 has shipped (it flips first)
r = replay_fixture({name!r}, state_patch=archived_state_patch(REAL_ROOT / {name!r}))
e = r.get("entry") or {{}}
keep = {{k: e.get(k) for k in ("rating_state", "ttm_base", "revenue_base", "lossmaker", "methods_not_applicable",
                              "methods_unavailable")
         if k in e}}
for sc in ("bear", "base", "bull"):
    s = e.get(sc) or {{}}
    keep[sc] = {{"forward_flags": s.get("forward_flags") or [], "weight_dcf": s.get("weight_dcf"),
                "intrinsic_value": s.get("intrinsic_value"), "method_values": s.get("method_values"),
                "method_weights": s.get("method_weights")}}
print("@@" + json.dumps({{"entry": keep if e else {{}}, "skip": r.get("skip_reason"),
                         "misses": r["diagnostics"]["misses"][:3]}}, default=str))
"""


@functools.lru_cache(maxsize=None)
def _replay(name: str, flag: str) -> dict:
    """One fresh interpreter per fixture and flag: the valuation path keeps process-lifetime caches, so an in-process
    replay after another ticker is not the recorded run (see golden_replay's module docstring)."""
    code = _CHILD.format(root=str(gc.PROJECT_ROOT), flag=flag, name=name)
    p = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, cwd=str(gc.PROJECT_ROOT),
                       env={**os.environ, "PYTHONUTF8": "1"}, timeout=600)
    lines = [ln for ln in p.stdout.splitlines() if ln.startswith("@@")]
    assert lines, (p.stderr or "")[-2000:]
    r = json.loads(lines[-1][2:])
    # BA's live run asked FRED for the BBB spread and its replay asks for the high-yield series (the synthetic rating
    # differs between live and replayed inputs). BA carries no DCF weight, so the answer is the live run's.
    allowed = {'["src.tools.fred.get_fred_spread", ["BAMLH0A2HYB"]]'} if name == "BA" else set()
    assert not [m for m in r["misses"] if m not in allowed], r["misses"]
    return r


def _lm(name: str) -> dict:
    return _replay(name, "on")["entry"].get("lossmaker") or {}


def test_xpeng_flag_off_reproduces_production_with_its_guidance_block(monkeypatch):
    """Defect 4: production (2026-12-03) has XPeng Unrated -- its guidance forecast holds the margin at history and the
    DCF is negative. The replay rated it on the cascade's 6.2% median only because the guidance block was missing.
    Production predates CFA round 2 D4 (terminal value on mid-year timing): with it the TV's +(1+WACC)^0.5 lifts
    XPeng's DCF just above zero and the run is rated (base IV 14.69), so the reproduction runs with D4 off."""
    monkeypatch.setenv("TV_MID_YEAR", "off")
    e = _replay("09868_HK", "off")["entry"]
    assert (e.get("rating_state") or {}).get("state") == "unrated"


def test_ant_values_on_trailing_twelve_months_not_the_stale_fiscal_year():
    """Defect 1: FY2025 revenue 4.6bn against TTM 35.3bn."""
    e = _replay("ANT", "on")["entry"]
    tb = e.get("ttm_base") or {}
    assert tb.get("applied") and tb["ratio"] > 5
    assert e["revenue_base"] == pytest.approx(tb["ttm_revenue"], rel=1e-6)
    assert "ttm_base" not in _replay("ANT", "off")["entry"]


def test_grab_gets_no_path_from_a_ladder_picked_saas_basket():
    """Defect 2: GRAB (no assigned profile) landed on Mature SaaS and a 28% SaaS margin at the US 21% tax rate."""
    p = _lm("GRAB").get("path") or {}
    assert not p.get("applied")
    if p.get("reason"):                                           # pre-profit kind: the path is refused, said why
        assert "ladder" in p["reason"]


def test_rivn_target_never_comes_from_a_sector_basket():
    """Defect 2: RIVN's 3-member sector basket held Ferrari."""
    p = _lm("RIVN").get("path") or {}
    assert not p.get("applied") or (p.get("target") or {}).get("source") == "owner-set"
    assert "Ferrari" not in str(p)


def test_no_path_line_describes_a_dcf_that_carries_no_weight():
    """Defect 3 (owner rule: no display-only figures)."""
    for name in ("ANT", "RIVN", "SNOW", "GRAB", "09866_HK", "09868_HK"):
        e = _replay(name, "on")["entry"]
        lm_ = e.get("lossmaker") or {}
        flags = [f for sc in ("bear", "base", "bull") for f in ((e.get(sc) or {}).get("forward_flags") or [])]
        has_line = any(str(f).startswith("Path to profitability: FCF margin") for f in flags)
        carries = any(float((e.get(sc) or {}).get("weight_dcf") or 0) > 0 for sc in ("bear", "base", "bull"))
        if has_line:
            assert carries, name
        assert not any(str(f).startswith("Non-positive leg dropped") and " = " in str(f) for f in flags), name


def test_meituan_is_a_profitable_history_loss_not_pre_profit():
    st = _lm("03690_HK").get("state") or {}
    assert st.get("kind") in ("profitable_history", "cyclical", "structural_decline", "other")
    assert st.get("kind") != "pre_profit_growth"
    assert not ((_lm("03690_HK").get("path") or {}).get("applied"))


def test_pre_revenue_miner_is_not_valued_and_says_why():
    """GMTL (pre-revenue tungsten developer): nothing to divide by -- no fabricated value. Flag off: the stated skip.
    Flag on (gap 1, 2026-12-05): an explicit Unrated state naming Project NAV and its pending input."""
    r = _replay("GMTL", "off")
    assert not r["entry"] and "insufficient_history" in str(r["skip"])
    rs = (_replay("GMTL", "on")["entry"] or {}).get("rating_state") or {}
    assert rs.get("code") == "pre_revenue" and "Project NAV" in rs.get("reason", "") and not rs.get("indicative_iv")


def test_xpeng_margin_above_the_target_fades_down_over_a_gap_scaled_ramp():
    """Owner 2026-12-05: a latest margin above the peer target fades down to it (no longer cut in year 0), and the
    ramp is one year per 5pp of gap, bounded 3-10, with bear 1.5x / bull 0.75x."""
    # Review F8 (2026-12-05): 9868.HK is XPeng's secondary line; the path is decided once per issuer, on XPEV's US
    # basket, so the HK line no longer takes it on the HKSE auto basket (Yadea and Luyuan, two-wheeler makers, sat in
    # it). The fade-down mechanics stay pinned on the pure function.
    p = _lm("09868_HK").get("path") or {}
    assert p.get("applied") is False and "one path decision per issuer" in str(p.get("reason"))
    path = lm_mod.margin_path(0.062, 0.031, ramp_years=3, years=10)
    assert path[0] > path[-1] == pytest.approx(0.031, abs=1e-9)
    assert lm_mod.scenario_ramps(lm_mod.ramp_years(0.062, 0.031), horizon=10) == {"bear": 4, "base": 3, "bull": 3}


def test_low_gross_margin_automaker_moves_the_weight_to_ev_gross_profit():
    """Owner 2026-12-05 (Q7): RIVN's not-applicable EV/EBITDA weight goes to EV/Gross Profit from its own US auto
    industry basket; LCID (gross profit not positive) keeps today's renormalisation and says why."""
    na = {r["method"]: r for r in _lm("RIVN").get("not_applicable") or []}
    assert na["EV/EBITDA"]["moved_to"] == "EV/Gross Profit"
    lc = {r["method"]: r for r in _lm("LCID").get("not_applicable") or []}
    assert lc["EV/EBITDA"]["moved_to"] is None and "gross profit is not positive" in lc["EV/EBITDA"]["kept_reason"]


# ── Owner decisions of 2026-12-05, second round ──────────────────────────────────────────────────────────────

def _flags(e: dict) -> list:
    return [str(f) for sc in ("bear", "base", "bull") for f in ((e.get(sc) or {}).get("forward_flags") or [])]


def test_withdrawn_path_restores_the_flag_off_dcf_state():
    """IONQ: the path DCF was negative everywhere; withdrawn, the name is valued again without it, so no negative
    figure becomes the unrated name's indicative value (it was "the only figure ... is not positive (-7.52)")."""
    e = _replay("IONQ", "on")["entry"]
    p = (e.get("lossmaker") or {}).get("path") or {}
    # Gap 7 (2026-12-05): IONQ now routes to Quantum Computing / Pre-revenue Hardware, whose own basket is under its
    # floor, so no target is derived at all (it was Mature Platform's META/SPOT margins) and nothing is withdrawn.
    assert (p.get("withdrawn") and p.get("restored")) or (
        p.get("applied") is False and "own profile basket" in str(p.get("reason")))
    rs = e.get("rating_state") or {}
    assert "not positive" not in str(rs)
    ind = rs.get("indicative_iv") or {}
    assert all(v is None or v > 0 for v in (ind.values() if isinstance(ind, dict) else []))
    assert not any(f.startswith("Path to profitability: FCF margin") for f in _flags(e))


def test_biotech_collaboration_revenue_is_not_rolled_to_ttm():
    """CRSP: FY 3.5m -> TTM 25.2m crossed the 10m pre-revenue floor; biopharma and sub-floor years never roll."""
    assert "ttm_base" not in _replay("CRSP", "on")["entry"]


def test_profitable_history_never_moves_weight_to_a_revenue_multiple():
    """INTC (+50% on EV/Revenue before) and CRWD: weight goes to a positive normalised leg, else renormalised."""
    for name in ("INTC", "CRWD"):
        for r in (_lm(name).get("not_applicable") or []):
            assert r.get("moved_to") in (None, "P/E (norm)", "EV/EBITDA (norm)"), (name, r)


def test_rklb_owner_ramp_varies_by_scenario():
    """Owner 2026-12-05: the owner record keeps its 5-year base ramp; bear 8 / bull 4 years."""
    e = _replay("RKLB", "on")["entry"]
    p = (e.get("lossmaker") or {}).get("path") or {}
    assert p["target"]["source"] == "owner-set" and p["scenario_ramps"] == {"bear": 8, "base": 5, "bull": 4}
    iv = {sc: (e.get(sc) or {}).get("intrinsic_value") for sc in ("bear", "base", "bull")}
    assert iv["bear"] < iv["base"] < iv["bull"]


def test_ba_is_a_turnaround_on_the_owner_set_through_cycle_margin():
    e = _replay("BA", "on")["entry"]
    lm_ = e.get("lossmaker") or {}
    assert lm_["state"]["kind"] == "turnaround"
    ta = lm_["turnaround"]
    assert ta["ebit_margin"] == pytest.approx(0.078) and ta["status"] == "ACCEPTED"
    assert ta["normalized_ebit"] == pytest.approx(0.078 * ta["revenue"])
    assert "EV/EBIT (norm)" not in (e.get("methods_unavailable") or [])
