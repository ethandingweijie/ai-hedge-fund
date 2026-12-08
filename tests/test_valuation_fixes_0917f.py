"""Item 3b: the audit fields that decided two gates are now persisted (2026-09-17).

Before this change the golden baseline could see `growth_premium` and `tgr` — the
two OUTPUTS — but not `forward_roic`, `roic_source` or `_sector_g_avg`, the three
INPUTS that produce them. The cost was paid in full during the Gate B audit: to
find out which fixtures had terminal growth zeroed and why, the ROIC had to be
regex-ed back out of a sentence,

    "Gate B (bear): Forward ROIC (-7.3% [Y10 projected]) < threshold (5.9%)"

across 49 archived production rows (`scratchpad/census_gateB_prod.py`) and then
again across four live ones (`scratchpad/verify_gateB_prod.py`). A value that
decides whether terminal growth survives is a field, not a substring. The owner's
item 3 asked for exactly this, "to eliminate the need for offline blind-fitting in
future audits", and the reason it matters is that blind-fitting is what let the
`× 10` survive: with the ROIC in the payload, `tgr == 0` and `forward_roic > wacc`
in the same document is a contradiction a diff can see.

Four things are now persisted, and each immediately paid for itself:

`forward_roic` / `roic_source` (per scenario)
    Agrees with the Gate B prose to display precision on all 8 fixtures where the
    gate still fires, and `roic_source` agrees with the prose's bracket on all 8.
    It also settles a question the audit could only answer by inference: **D05_SI
    is the one fixture with no ROIC at all** — `None` with `roic_source = "n/a"` in
    all three scenarios — which is why Gate B never reached it. Pre-3b, "the gate
    did not fire" and "the gate had nothing to judge" were the same absence of a
    flag.

`sector_g_avg` / `sector_g_avg_basis` (per scenario)
    The basis carries the COHORT, and the cohort is the whole of item 3a. Read off
    the baseline: every US fixture resolves `static`/`US`, so the `market_cap`
    divergence at the `_peer_for_gp` call site cannot bite them; all five HK/SG
    fixtures that resolve at all resolve the **`all`** cohort — not one gets
    `large`, while the three legs inside `_compute_method_value` pass a real
    `market_cap` and do. And U96_SI resolves nothing: no `_comp_basis` at all, so
    `_sector_g_avg` falls back to the hardcoded 0.08 — a fabricated sector average
    with no provenance, sitting beside BN4_SI, which has the SAME profile and
    measures 0.0643 from 22 peers.

`composite_bridge` (top level, one per run)
    The composite published its multiple via `composite_applied` and nothing else.
    Now the Q/R/C decomposition, the weights, the sub-score notes, the cap and the
    `bank_clamp` are all in the baseline. Three findings fell out: MELI is the only
    capped fixture (raw 2.174 against `cap_high` 1.85); `final_multiplier` is the
    PRE-clamp value, so the two money-center banks publish 1.278 and 1.453 there
    while `composite_applied` carries the clamped 1.100 — Decision 1's narrowing is
    now checkable, and so is its negative case (SCHW, profile `Brokerage`, has no
    `bank_clamp` leaf at all); and **five fixtures run the composite on zero
    extracted KPIs** (AAPL, C38U_SI, FCX, SCHW, V), landing on `composite_score`
    50 and a multiplier of exactly 1.0 labelled "in-band". Three of those five are
    names the owner asked about for persistent undervaluation: their composite
    contributes nothing not because they are average but because nothing was
    measured.

`normalized_net_income` (top level)
    Read by several legs, recorded by none. Equals the value in the
    "Normalized NI: TTM … → 5y-cycle …" prose on all six fixtures that carry that
    flag, and is in the same currency as `revenue_base` — which the two Alibaba
    lines prove, since their scale differs 7.8× while their net margin is identical
    to four decimals (0.0857).

    Both figures in that sentence were 4 and 0.0947 when this module was written.
    They moved on the LATER relative-floor re-baseline, not on the additive change
    described below: excluding FY2025 took both Alibaba margins down 9.47% and
    pushed both past the flag's 15% delta threshold, so the flag fires on two more
    fixtures. See `_NORM_NI_RE`, which could not match an RMB prefix and had been
    reporting a green pass on a list of four while six fired.

The change is ADDITIVE, verified before the baseline was regenerated: all 14
fixtures replayed with zero removed leaves, zero changed leaves and bit-identical
`base_iv` (`scratchpad/drive_delta_additive.py`). Nothing here moves a valuation.
That is a statement about THIS change and about the baseline as it stood then; it
is not a claim about the current baseline, which the relative-floor edit did move
on one fixture. The `market_cap` alignment that WILL is item 3a, deliberately left
for its own named golden update — bundling it would make the resulting delta
unattributable.
"""
from __future__ import annotations

import pytest

# Owner, 2026-11-25 (CFA audit): Gate B no longer acts or prints its ROIC verdict -- the value-driver terminal value
# prices growth at RONIC = WACC. These tests pinned Gate B's persisted ROIC and prose; kept as the record of that fix.
_superseded = pytest.mark.skip(reason="superseded 2026-11-25: Gate B no longer zeroes terminal growth (value-driver TV)")

import inspect
import json
import os
import re

import pytest

from src.agents.analysis import dcf_agent
from src.data.regional_comps import MIN_INDUSTRY_PEERS

_REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
_SNAPSHOTS = os.path.join(_REPO, "tests", "golden", "snapshots.json")
_SCENARIOS = ("bear", "base", "bull")

with open(_SNAPSHOTS, encoding="utf-8") as _fh:
    _SNAP = json.load(_fh)


def _fixtures() -> dict:
    """The 14 fixture entries, without the `_meta` sibling that has no projection."""
    return {k: v for k, v in _SNAP.items() if k != "_meta"}


def _proj(name: str) -> dict:
    return _fixtures()[name]["projection"]


_ALL = sorted(_fixtures())

#: The seven US filings. They resolve their peer multiples from the static table,
#: which is why the `market_cap` divergence documented at the `_peer_for_gp` call
#: site cannot reach them.
_US = ("AAPL", "BABA", "COST", "FCX", "MELI", "MU", "SCHW", "V")

#: The HK/SG fixtures that DO resolve a live cohort. Two are size-matched and
#: three are not, and the split is not arbitrary: `get_regional_multiples` only
#: accepts a "large" rung the store actually has, with enough peers in it.
#: HKSE Banks - Diversified (02888_HK), the SES REIT/Real Estate industry
#: (C38U_SI) and SES Financial Services (D05_SI) store no large rung at all, so
#: no `market_cap` can ever reach one — measured by
#: `scratchpad/probe_3a_rungs.py` against the local comps store.
_LIVE_COHORT = {
    #            basis      level     cohort   peers
    "02888_HK": ("industry", "all",   7),
    "09988_HK": ("profile",  "all",   7),     # 8 until Phase 1 (2026-10-04, plan 1F.3: the company is not its own peer); (industry, large, 9) until the China internet basket (owner, 2026-09-28)
    "BN4_SI":   ("sector",   "large", 10),   # 11 until the Wave 9 re-record (2026-09-27) on the 2026-09-22 SES store
    "C38U_SI":  ("industry", "all",   5),
    "D05_SI":   ("sector",   "all",   9),
}

#: The two whose cohort the item-3a alignment actually changed, with the average
#: it changed from and to. Pinned so a future comps refresh that moves either
#: number is a named golden move rather than a quiet one.
_SIZE_MATCHED_BY_3A = {
    #            from     to      peers before -> after
    "09988_HK": (0.0625, 0.1359, 18),
    "BN4_SI":   (0.0643, 0.0793, 22),
}

#: The one fixture with no peer set at all, so `_sector_g_avg` is the default.
_DEFAULT_G_AVG = 0.08

#: Wave 9 (2026-09-27): BN4.SI re-recorded on the 2026-09-22 SES store; its size-matched sector/large
#: average is 0.0763 on 10 peers. The item-3a move (0.0643 -> 0.0793) stays in the table as history.
_WAVE9_G_AVG = {"BN4_SI": 0.0763}

#: Gate B still fires on these eight, so each carries the flag prose to compare
#: the persisted field against.
_STILL_FIRES = ("09988_HK", "BABA", "BN4_SI", "C38U_SI", "FCX", "MU", "SCHW",
                "U96_SI",
                # Owner, 2026-11-27 (MELI 4A): the cash-conversion cap now applies to a customer-fund holder, so
                # MELI's bear margin starts from the repeatable 15.9% and its bear ROIC (7.4%) sits below WACC.
                "MELI")

#: Gate B deactivated on these five when the `× 10` was dropped: their corrected
#: bear ROIC clears WACC, so terminal growth survives.
_DEACTIVATED = ("02888_HK", "AAPL", "COST", "V")     # MELI moved to _STILL_FIRES on 2026-11-27

_GATE_B_RE = re.compile(
    r"^Gate B \(bear\): Forward ROIC \((-?[\d.]+)%(?:\s*\[([^\]]+)\])?\)")
#: Currency-agnostic on purpose. The earlier form was
#: `5y-cycle [S$]*\$?([\d.]+)B`, which handled `S$` and `$` and NOTHING else — so
#: it silently failed to match the two RMB-denominated fixtures. The test that
#: uses this then passed while under-counting by two, which is the worst shape a
#: guard can have: green, and wrong. `[^\d]*` skips whatever currency token the
#: engine printed and captures the number after it.
_NORM_NI_RE = re.compile(r"Normalized NI: TTM .*? 5y-cycle[^\d]*([\d.]+)B")


def _basis(name: str, scenario: str) -> dict | None:
    """The peer provenance for one scenario.

    `_flatten` expands a dict into dotted leaves, so a resolved basis arrives as
    three sibling keys and an unresolved one as a single key holding `None`. Both
    shapes are real and the difference is the finding, so neither may be papered
    over by a `.get` chain that returns `None` for both.
    """
    p = _proj(name)
    root = f"scenarios.{scenario}.sector_g_avg_basis"
    if root in p:
        assert p[root] is None, f"{name}: {root} is a scalar but not None"
        return None
    sub = {k[len(root) + 1:]: v for k, v in p.items() if k.startswith(root + ".")}
    assert sub, f"{name}: {root} is neither a leaf nor a parent"
    return sub


def _gate_b_bear(name: str) -> tuple[float, str | None] | None:
    """`(roic_pct, source)` from the bear flag prose, or None if it did not fire."""
    for flag in _proj(name).get("scenarios.bear.forward_flags") or []:
        m = _GATE_B_RE.match(flag)
        if m:
            return float(m.group(1)), m.group(2)
    return None


# ══════════════════════════════════════════════════════════════════════════════
# A. The change was additive: nothing was lost, nothing moved
# ══════════════════════════════════════════════════════════════════════════════


def test_every_fixture_carries_the_new_scenario_leaves():
    for name in _ALL:
        p = _proj(name)
        for s in _SCENARIOS:
            assert f"scenarios.{s}.forward_roic" in p, (name, s)
            assert f"scenarios.{s}.roic_source" in p, (name, s)
            assert f"scenarios.{s}.sector_g_avg" in p, (name, s)


def test_every_fixture_carries_the_new_top_level_leaves():
    for name in _ALL:
        p = _proj(name)
        assert "normalized_net_income" in p, name
        # The composite bridge was retired with the composite (2026-09-19).
        assert not any(k.startswith("composite_bridge.") for k in p), name


def test_roic_source_only_ever_takes_one_of_the_three_chain_values():
    """The assignment is an exhaustive if/elif/else, so the field is total. A
    fourth value would mean a new branch was added without deciding what it
    publishes."""
    allowed = {"Y10 projected", "trailing (fallback)", "n/a"}
    for name in _ALL:
        for s in _SCENARIOS:
            v = _proj(name)[f"scenarios.{s}.roic_source"]
            assert v in allowed, (name, s, v)


# ══════════════════════════════════════════════════════════════════════════════
# B. The persisted ROIC is the ROIC the gate acted on
# ══════════════════════════════════════════════════════════════════════════════


@_superseded
@pytest.mark.parametrize("name", _STILL_FIRES)
def test_the_persisted_bear_roic_is_the_one_gate_b_printed(name):
    """The whole point of persisting it. Tolerance is half a display digit, not
    zero, because the field is rounded to 4dp and the prose to 0.1pp — a double
    rounding that can disagree in the last place. It is still a strong test: the
    `× 10` defect moved this value by a factor of −0.80 (tens of percentage
    points) and a sign flip moves it by twice the value."""
    prose = _gate_b_bear(name)
    assert prose is not None, f"{name}: expected Gate B to fire in bear"
    field = _proj(name)["scenarios.bear.forward_roic"]
    assert field is not None
    assert abs(prose[0] - round(field * 100, 1)) <= 0.05, (name, prose, field)


@_superseded
@pytest.mark.parametrize("name", _STILL_FIRES)
def test_the_persisted_provenance_is_the_one_gate_b_printed(name):
    prose = _gate_b_bear(name)
    assert prose is not None and prose[1] is not None, f"{name}: no source bracket"
    assert _proj(name)["scenarios.bear.roic_source"] == prose[1]


@_superseded
def test_the_field_and_the_prose_never_disagree_about_whether_the_gate_fired():
    """A Gate B flag exists exactly where the persisted ROIC is at or below WACC,
    and nowhere else. This is the contradiction that would have caught the `× 10`
    from the payload alone."""
    for name in _ALL:
        p = _proj(name)
        roic, wacc = p["scenarios.bear.forward_roic"], p["wacc"]
        fired = _gate_b_bear(name) is not None
        if roic is None:
            assert not fired, f"{name}: gate fired with no ROIC to judge"
        else:
            assert fired == (roic <= wacc), (name, roic, wacc, fired)


@_superseded
def test_terminal_growth_survives_bear_exactly_where_the_roic_clears_wacc():
    """`tgr` is the gate's output; `forward_roic` and `wacc` are its inputs. All
    three are now in the same document, so the relationship is checkable rather
    than something an auditor has to re-derive from a log line."""
    for name in _ALL:
        p = _proj(name)
        roic, wacc, tgr = (p["scenarios.bear.forward_roic"], p["wacc"],
                           p["scenarios.bear.tgr"])
        if roic is None:
            assert tgr > 0.0, f"{name}: no ROIC, so the gate could not zero tgr"
        elif roic <= wacc:
            assert tgr == 0.0, (name, roic, wacc, tgr)
        else:
            assert tgr > 0.0, (name, roic, wacc, tgr)


_QUANT = 5e-5   # every one of these leaves is published rounded to 4 decimals


#: The cap the golden snapshots were recorded under: none since the owner removed the cap and the sector floors on
#: 2026-12-08 (cap audit; snapshots re-recorded that day, `fcf_floor` None). The clamp below is then the identity.
_RECORDED_CAP = None


def _clamp(x: float, floor: float) -> float:
    """The margin clamp BOTH `_project_dcf` and the Y10 Gate B estimate apply.

    `min(max(margin, fcf_floor), _FCF_MARGIN_CAP)`. The floor is per-sector and
    read off the payload (`fcf_floor` is projected), the cap is the module
    constant — neither is restated here, because a test that hardcodes the number
    it is checking cannot see the number change.

    This is what the item-3 synchronisation bought. Before it, `_y10_fcf_margin`
    was the bare sum and `_project_dcf` clamped, so Gate B judged a terminal
    margin the cash-flow engine never used. The identity below is stated against
    the CLAMPED margin on both sides, which makes it a test of the parity rather
    than of the raw proportionality: if either side stops clamping, or clamps to
    a different number, the ratio breaks.
    """
    x = max(x, floor) if floor is not None else x
    return x if _RECORDED_CAP is None else min(x, _RECORDED_CAP)


def _binds(name: str, s: str) -> str | None:
    """Which half of the clamp binds for one (fixture, scenario), or None.

    Derived, not tabulated: a future comps or profile change that pushes another
    fixture into the clamp shows up here as a new name, and
    `test_the_clamp_binds_on_exactly_three_scenario_margins` fails with it.
    """
    p = _proj(name)
    fmb, floor = p["fcf_margin_base"], p["fcf_floor"]
    raw = fmb + p[f"scenarios.{s}.margin_delta_absolute"]
    if floor is not None and raw < floor:
        return "floor"
    if _RECORDED_CAP is not None and raw > _RECORDED_CAP:
        return "cap"
    return None


def _ratio_tol(ro_s: float, ro_base: float, n: float, d: float) -> float:
    """How far `ro_s / ro_base` may sit from the clamped-margin ratio.

    Both sides are built from 4dp-rounded leaves, so neither is exact and a flat
    tolerance would either fail on rounding or be too loose to mean anything. This
    is the first-order propagation of ±5e-5 through all four inputs, `n` and
    `d` being the CLAMPED margins:

        ratio side   q * (1/|ro_base| + |ro_s| / ro_base**2)
        margin side  q * (1/|d| + |n| / d**2 + |d - n| / d**2)

    The margin side dominates wherever the margins are small, because the ratio is
    then a quotient of two small numbers: COST has `fcf_margin_base` 0.0232 and
    `margin_delta_absolute` -0.0046, where -0.0046 is itself -0.00464 rounded —
    that single rounding moves the expected ratio by 1.8e-3, which is the whole of
    the observed gap. COST is also the fixture where the FLOOR binds — the
    Consumer +0.02 against a bear margin of 0.0186 — so its clamped `n` is a
    clean 0.02 and its tolerance is set by `d` alone.

    The headroom is the point: the `× 10` defect moved the bear ratio from 0.80 to
    -1.00, a 225% error, against a tolerance under 1%.
    """
    left = _QUANT * (1.0 / abs(ro_base) + abs(ro_s) / (ro_base * ro_base))
    right = _QUANT * (1.0 / abs(d) + abs(n) / (d * d)
                      + abs(d - n) / (d * d))
    return left + right + 1e-4


def test_the_three_scenario_roics_are_the_base_one_scaled_by_the_margin_delta():
    """The invariant that would have caught the `× 10` from the payload alone, with
    no prose and no regex — which is the property item 3b was asked to buy.

    The Y10 ROIC is linear in the Y10 FCF margin (`_y10_ic` and `_y10_fcf` carry
    the same revenue multiplier, so it cancels), and the Y10 margin is
    `fcf_margin_base + margin_delta_absolute` put through the same floor and cap
    `_project_dcf` puts every projected year through. All three terms are
    persisted, so the three scenarios must satisfy

        roic[s] / roic[base] == clamp(fmb + md[s]) / clamp(fmb + md[base])

    Stated against the CLAMPED margin deliberately. Before the item-3
    synchronisation the Gate B estimate was the bare sum while the cash-flow
    engine clamped, and this identity still passed — it was comparing the
    estimate against itself, not against the cash flows the valuation is built
    from. Now a one-sided clamp breaks it, which is the property that was
    missing.

    Under the defect the bear margin was `fmb * (10m - 9)` instead of `fmb * m`,
    which makes the left side -1.00 where the right side says 0.80 — a
    factor-of-ten error in an input, now visible as a broken ratio between two
    persisted numbers in the same document.

    Stated against the persisted margins rather than against the multiplier
    constants, so it still holds on a run where `guidance_margin_adj` moves the
    BASE margin off zero. All 14 fixtures currently have `md[base] == 0` (pinned by
    0917e), and `test_that_ratio_reduces_to_the_scenario_margin_multipliers` is the
    same identity with that term cancelled out — a tighter check that does not
    depend on two rounded inputs.
    """
    checked = 0
    for name in _ALL:
        p = _proj(name)
        fmb, floor = p["fcf_margin_base"], p["fcf_floor"]
        ro = {s: p[f"scenarios.{s}.forward_roic"] for s in _SCENARIOS}
        md = {s: p[f"scenarios.{s}.margin_delta_absolute"] for s in _SCENARIOS}
        if any(v is None for v in ro.values()):
            continue                      # D05_SI: no ROIC in any scenario
        m = {s: _clamp(fmb + md[s], floor) for s in _SCENARIOS}
        assert m["base"] != 0.0, (name, fmb, md, floor)
        for s in ("bear", "bull"):
            checked += 1
            ratio = ro[s] / ro["base"]
            expected = m[s] / m["base"]
            assert ratio == pytest.approx(
                expected,
                abs=_ratio_tol(ro[s], ro["base"], m[s], m["base"])), \
                (name, s, ro, md, fmb, floor, ratio, expected)
    assert checked == 2 * (len(_ALL) - 1), checked


def test_that_ratio_reduces_to_the_scenario_margin_multipliers():
    """The reduction of the identity above, stated in the constants' own terms so a
    change to `_MARGIN_DELTA_MULT` shows up as a golden move with a name attached.
    `md = fmb * (m - 1)` makes `fmb` cancel, so this compares two ROICs against a
    constant and inherits rounding from the ROICs only. Bear/base is 0.80 and
    bull/base is 1.20 for standard profiles, 0.65 and 1.15 for the high-SBC one —
    and MELI is the only fixture in the second group.

    The cancellation needs an unclamped margin, so the three (fixture, scenario)
    pairs where a clamp binds cannot be checked through the OUTPUT ratio — and
    named, by `test_the_clamp_binds_on_exactly_three_scenario_margins`, so a
    fourth cannot appear quietly. Those three are checked through the INPUT
    instead, which the clamp cannot blind, and the reason that matters is
    measured rather than theoretical: a mutation reverting COST's bear
    `margin_delta_absolute` to the pre-7ba9aa8 per-year form (-0.0046 -> -0.046)
    survives every output test in this module, because -0.0228 and +0.0186 both
    clamp to the Consumer floor of +0.02 and so produce the SAME `forward_roic`.
    The clamp makes the output map non-injective below the floor. It is not an
    equivalent mutation — `margin_delta_absolute` also drives all ten projected
    years inside `_project_dcf`, so the IV moves — but no ROIC can see it. Pinning
    `md = fmb * (m - 1)` directly closes the hole at the input. Between the two
    forms all 26 pairs are covered."""
    from src.agents.analysis.dcf_agent import _MARGIN_DELTA_MULT, \
        _MARGIN_DELTA_MULT_HIGH_SBC
    checked = clamped = sigma = 0
    for name in _ALL:
        p = _proj(name)
        base = p["scenarios.base.forward_roic"]
        if base is None:
            continue
        mults = (_MARGIN_DELTA_MULT_HIGH_SBC if name == "MELI"
                 else _MARGIN_DELTA_MULT)
        fmb = p["fcf_margin_base"]
        for s in ("bear", "bull"):
            # Owner, 2026-10-04 (decision D8): where one sigma of the name's own margins (bounded by
            # its own best and worst years) is wider than the multiplier move, the sigma move is used
            # and the ratio is no longer the multiplier. Pinned on the input: wider, same sign.
            _md = p[f"scenarios.{s}.margin_delta_absolute"]
            _rule = round(fmb * (mults[s] - 1.0), 4)
            if abs(_md) > abs(_rule) + 5e-5:
                assert (_md < 0) == (s == "bear") and abs(_md) >= abs(_rule), (name, s, _md, _rule)
                sigma += 1
                continue
            if _binds(name, s):
                # The output ratio is the clamped pair, which the identity above
                # already pins; asserting the multiplier through it would assert
                # a number the engine does not use. Assert it on the input,
                # where a clamp cannot flatten a 10x error onto a 1x one.
                # `guidance_margin_adj` rides on base and bull and not on bear,
                # and is ~0 on all fourteen fixtures, so the tolerance is the
                # persisted quantisation plus room for a small adjustment.
                clamped += 1
                md_s = p[f"scenarios.{s}.margin_delta_absolute"]
                want = fmb * (mults[s] - 1.0)
                assert md_s == pytest.approx(want, abs=5e-4 + 0.01 * abs(want)), \
                    (name, s, md_s, want, fmb, mults[s],
                     "a clamped scenario's margin delta is only pinned here")
                continue
            checked += 1
            ro_s = p[f"scenarios.{s}.forward_roic"]
            ratio = ro_s / base
            assert ratio == pytest.approx(
                mults[s], abs=_QUANT * (1.0 / abs(base)
                                        + abs(ratio) / abs(base)) + 1e-4), \
                (name, s, ratio, mults[s])
    assert checked + clamped + sigma == 2 * (len(_ALL) - 1), (checked, clamped, sigma)
    assert sigma == 12, sigma          # Phase 1 D8: 09988_HK, BABA, COST, FCX, MELI, MU, both sides
    assert clamped <= 3, (
        "the input-side branch is load-bearing only while exactly three pairs "
        "clamp; if that set changed, recheck what covers the rest", clamped)
    assert _MARGIN_DELTA_MULT["bear"] == 0.80
    assert _MARGIN_DELTA_MULT["bull"] == 1.20
    assert _MARGIN_DELTA_MULT_HIGH_SBC["bear"] == 0.65
    assert _MARGIN_DELTA_MULT_HIGH_SBC["bull"] == 1.15
    # MELI is the only high-SBC fixture in the set.
    for name in _ALL:
        assert (_proj(name)["profile"] in dcf_agent._HIGH_SBC_PROFILES) \
            == (name == "MELI"), name


# ── Item 3: the Y10 estimate and the cash-flow engine clamp identically ──────
#
# `_project_dcf` has always run `min(max(fcf_margin_base + margin_delta_absolute,
# fcf_floor), 0.60)` on every projected year. `_y10_fcf_margin` — the terminal
# state Gate B judges, and the input to the persisted `forward_roic` — ran the
# bare sum. So the gate decided whether terminal growth survives by comparing a
# ROIC computed off a margin the valuation never uses against the WACC. MSTR is
# the case that surfaced it: `fcf_margin_base = -21.0605` makes `md_abs` POSITIVE,
# the unfloored Y10 margin is -16.85% and the projected ROIC -11.1%, while the
# engine runs at the -5.0% Tech floor.

#: The three (fixture, scenario) pairs where a clamp binds, the half that binds,
#: the ROIC before the synchronisation and after. Measured across all 14 fixtures
#: one subprocess each BEFORE the baseline was regenerated
#: (`scratchpad/delta_items23.log`): these three leaves and nothing else moved,
#: and `base_iv` is bit-identical on all 14 — each of the three stays on the same
#: side of its gate, so no valuation could move.
_CLAMP_BINDS = {
    #                    half     clamped (to 2026-12-07)   unclamped (since 2026-12-08)
    # Owner, 2026-12-08 (cap audit): the cap and the sector floors are gone, so the three leaves the clamp moved are
    # back on the margin the model forecasts. `after` is the re-recorded value; `before` the last clamped one.
    ("COST", "bear"):    ("floor", 0.2364, 0.2001),
    ("C38U_SI", "bull"): ("cap",   0.0296, 0.0334),
    ("V", "bull"):       ("cap",   0.4417, 0.5013),
}


def test_the_clamp_binds_on_exactly_three_scenario_margins():
    """Derived by `_binds`, not read off the table, so a fourth pair appearing is
    a failure with a name attached rather than a silent skip in the multiplier
    test above.

    COST is the one that falsified the expectation. The reasoning that predicted
    an inert floor was "every fixture `fmb` is positive, so a bear margin at
    0.80 × `fmb` stays above a floor of -0.05" — which is true of the DEFAULT and
    false of the table. `FCF_MARGIN_FLOOR` is positive for most sectors:
    Consumer +0.02, Industrials +0.02, Materials +0.01, Telco/REIT/
    ProfessionalServices +0.05. COST's bear margin is 0.0232 - 0.0046 = 0.0186,
    under its Consumer floor of +0.02, so the engine has been projecting 0.02
    while Gate B judged 0.0186. The move is 0.1603 × (0.02 / 0.0186) = 0.17237,
    which is the published 0.1724 — the floor, to four decimals.
    """
    found = {}
    for name in _ALL:
        for s in _SCENARIOS:
            b = _binds(name, s)
            if b:
                found[(name, s)] = b
    # Owner, 2026-12-08: no clamp exists, so none binds (the table below records the three it used to).
    assert found == {}, found
    # No BASE margin is clamped on any fixture, which is what makes the base the
    # denominator both ratio tests divide by.
    assert not any(s == "base" for _, s in found), found


def test_the_three_clamped_margins_moved_to_the_numbers_measured():
    """The named golden move, pinned to the four decimals the payload publishes.

    All three are `forward_roic` and nothing else moved — no `growth_premium`,
    no leg multiple, no IV, no `tgr`, no 12m target. That is not luck: each stays
    on the same side of the gate that reads it. COST's bear ROIC rises to 0.1724
    against a 0.0725 WACC, still ≥ 2× so `_quality` stays saturated at 1.0; V's
    bull ROIC falls to 0.4417 against the same WACC, still 6.1× and saturated;
    C38U_SI's bull ROIC falls to 0.0296 against 0.0573, still below, so `_gp_raw`
    stays forced to 1.0. The leaf moves and the valuation cannot.
    """
    for (name, s), (_half, before, after) in _CLAMP_BINDS.items():
        got = _proj(name)[f"scenarios.{s}.forward_roic"]
        assert got == pytest.approx(after, abs=_QUANT), (name, s, got, after)
        assert abs(got - before) > 10 * _QUANT, (
            f"{name}/{s}: the clamp no longer moves this leaf, so the golden "
            f"delta it was named for has gone quiet — {got} against {before}")


def test_the_y10_estimate_and_the_engine_read_the_same_clamp():
    """Source-shape parity between the two places that build a projected margin.

    A value guard cannot carry this one alone: on 11 of the 14 fixtures neither
    clamp binds, so deleting the clamp from `_y10_fcf_margin` again moves three
    leaves and no valuation, and a name whose margin sits outside both is exactly
    the name an audit is run on. MSTR is not in the fixture set at all. So the
    guard is on the shape — both sites must name the same floor variable and the
    same module constant.

    The engine side is asserted as an ORDERED sequence rather than one literal,
    because it is no longer one expression. The reinvestment work split
    `min(max(base + delta, floor), cap)` into a subtraction and then the two
    clamps, so the previous single-string assert went red on a change that
    preserved the parity it exists to protect. Ordering is the stronger form
    anyway: it pins floor-then-cap, which is what makes the pair idempotent on a
    margin outside both, and it pins that the deduction lands BEFORE the floor —
    after it, a charge larger than the margin would be silently absorbed and the
    gate record would describe a deduction the projection never took.
    """
    assert dcf_agent._FCF_MARGIN_CAP is None           # owner, 2026-12-08: no cap (the helper is still the one site)
    eng = inspect.getsource(dcf_agent._project_dcf)
    seq = [
        "margin_t = fcf_margin_base + margin_delta_absolute",
        "margin_t = fcf_margin_base + margin_delta_per_year * t",
        "reinvest_t = _reinvestment_margin_deduction(g_t, _s_to_c)",
        "margin_t -= reinvest_t",
        # D3 (owner, 2026-11-27): the floor goes through the one helper, terminal year only when positive.
        "margin_t = _floored_fcf_margin(margin_t, fcf_floor, terminal=(t == years))",
        "margin_t = _capped_fcf_margin(margin_t)",
    ]
    at = [eng.index(s) for s in seq]        # ValueError names the missing one
    assert at == sorted(at), list(zip(seq, at))
    # Both branches of the delta resolve to the same variable, so the clamps
    # below cannot be reached by one and missed by the other.
    assert "fcf_margin_base + margin_delta_absolute" in eng
    run = inspect.getsource(dcf_agent.run_dcf_agent)
    assert "_y10_fcf_margin = _capped_fcf_margin(" in run
    assert "_floored_fcf_margin(fcf_margin_base + md_abs, fcf_floor, terminal=True))" in run
    # The pre-fix form, so a revert is a named failure rather than a delta.
    assert "_y10_fcf_margin = fcf_margin_base + md_abs" not in run
    # The parity this test is named for, stated as the thing that would break
    # it: the Y10 estimate must NOT deduct while the projection does not either.
    # The charge ships observation-only, so parity currently means "neither
    # charges". Whoever wires it live has to move BOTH, and this assert turns
    # that from a note in a comment into a red test.
    y10 = run[run.index("_y10_fcf_margin = _capped_fcf_margin("):]
    y10 = y10[:y10.index("terminal=True))") + len("terminal=True))")]
    assert "_reinvestment_margin_deduction" not in y10, y10
    assert not [ln for ln in inspect.getsource(dcf_agent).splitlines()
                if "sales_to_capital=" in ln and not ln.lstrip().startswith("#")
                and "`" not in ln], "a call site charges the projection"
    # There was a third copy: the PDF sensitivity grid recomputed the DCF. The
    # grids were removed from the report on 2026-09-19, so the engine's clamp
    # now has no second implementation to drift from.
    with open(os.path.join(_REPO, "src", "utils", "pdf_report.py"),
              encoding="utf-8") as fh:
        pdf = fh.read()
    assert "margin + margin_delta" not in pdf


@pytest.mark.parametrize("name", _DEACTIVATED)
def test_the_five_deactivations_are_five_roics_above_wacc(name):
    p = _proj(name)
    assert p["scenarios.bear.forward_roic"] > p["wacc"], name
    assert p["scenarios.bear.tgr"] > 0.0, name
    assert _gate_b_bear(name) is None, f"{name}: Gate B should not fire any more"


@pytest.mark.parametrize("name", _STILL_FIRES)
def test_the_eight_survivors_are_eight_positive_roics_below_wacc(name):
    """Positive, because the `× 10` had forced all eight negative and a negative
    ROIC is below any positive WACC by construction — the gate was firing on an
    arithmetic error rather than on economics. They still fire now, correctly."""
    p = _proj(name)
    roic = p["scenarios.bear.forward_roic"]
    # Phase 1 (2026-10-04, decision D8): the bear margin is one sigma of the name's own margins down to
    # its worst year; for these three that is a zero FCF margin, so the ROIC Gate B judges is 0.0.
    if name in ("09988_HK", "BABA", "MU"):
        assert roic is not None and roic >= 0.0, (name, roic)
    else:
        assert roic is not None and roic > 0.0, (name, roic)
    assert roic <= p["wacc"], (name, roic, p["wacc"])


def test_schw_fires_by_six_percent_of_wacc_which_is_why_its_bear_column_is_flat():
    """SCHW was one of the three names in the undervaluation investigation. Its
    bear ROIC is 0.939× WACC — close enough that the gate's decision is a rounding
    question in any direction, and the reason its bear IV is the multiples blend
    with no terminal value at all."""
    p = _proj("SCHW")
    ratio = p["scenarios.bear.forward_roic"] / p["wacc"]
    assert 0.90 < ratio < 1.00, ratio
    assert p["scenarios.base.forward_roic"] > p["wacc"], "base must not fire"


def test_d05_is_the_one_fixture_gate_b_had_nothing_to_judge():
    """`forward_roic` is None with `roic_source` "n/a" in all three scenarios —
    the exhaustive chain's else branch, meaning neither the Y10 projection nor the
    trailing fallback produced a value. Pre-3b this was indistinguishable from a
    gate that ran and did not fire, and the only way to tell was to notice a flag
    was missing."""
    p = _proj("D05_SI")
    for s in _SCENARIOS:
        assert p[f"scenarios.{s}.forward_roic"] is None, s
        assert p[f"scenarios.{s}.roic_source"] == "n/a", s
    assert _gate_b_bear("D05_SI") is None
    assert p["scenarios.bear.tgr"] > 0.0, "no ROIC means no zeroing"


@pytest.mark.parametrize("name", [n for n in _ALL if n != "D05_SI"])
def test_the_projected_roic_rises_monotonically_across_the_scenarios(name):
    """bear < base < bull for all 13 fixtures that compute one. The `× 10` broke
    this in bear for every one of them, and nothing in the payload could show it."""
    p = _proj(name)
    r = [p[f"scenarios.{s}.forward_roic"] for s in _SCENARIOS]
    assert all(v is not None for v in r), r
    assert r[0] < r[1] < r[2], (name, r)


@_superseded
def test_the_quality_gate_saturates_in_bear_for_the_four_names_above_twice_wacc():
    """`_quality = min(1.0, (forward_roic - wacc) / wacc)` is pinned at 1.0 for any
    ROIC >= 2× WACC. These four are already saturated in the BEAR scenario — AAPL
    at 4.53×, V at 4.60×, MELI at 2.71×, COST at 2.21× — so their `growth_premium`
    is the raw growth term with no quality haircut, which is why the bear
    deactivations moved their premiums all the way to `_gp_raw_growth`.

    The fifth deactivation is NOT here, and the exclusion is the interesting part:
    02888_HK's bear ROIC clears WACC by only 1.106×, so `_quality` is 0.106 and its
    premium lands at 0.969 rather than on the raw growth term. It is also the one
    fixture of the five whose bear IV FELL, and the two facts are the same fact."""
    saturated = sorted(n for n in _ALL
                       if _proj(n)["scenarios.bear.forward_roic"] is not None
                       and _proj(n)["scenarios.bear.forward_roic"]
                       >= 2 * _proj(n)["wacc"])
    assert saturated == ["AAPL", "COST", "MELI", "V"]
    # 1.106x until 2026-09-26; the bridge's preferred-equity deduction lifts the
    # bear ROIC term to 1.380x WACC, still short of the 2x saturation line.
    assert _proj("02888_HK")["scenarios.bear.forward_roic"] / _proj("02888_HK")["wacc"] \
        == pytest.approx(1.380, abs=5e-4)
    assert _proj("02888_HK")["scenarios.bear.growth_premium"] == pytest.approx(
        0.85, abs=5e-4)    # 0.969 until the 2026-09-26 bridge; 0.889 until Wave 7's 0.85 floor (2026-09-27)


# ══════════════════════════════════════════════════════════════════════════════
# C. normalized_net_income agrees with its own prose and with revenue_base
# ══════════════════════════════════════════════════════════════════════════════


def test_the_persisted_net_income_is_the_one_the_flag_announced():
    """Six fixtures carry "Normalized NI: TTM … → 5y-cycle $X.XXB — P/E (norm)
    will use normalized figure". The persisted field is that figure, which is the
    same field-vs-prose check that makes `forward_roic` trustworthy.

    It was four. The two additions, 09988_HK and BABA, are RMB-denominated and
    were made to fire by the relative-floor re-baseline, which dropped both
    normalized figures 9.47% and so pushed both past the flag's 15% delta
    threshold. The old `_NORM_NI_RE` could not match an `RMB` prefix, so this
    test kept passing on a list of four while six fixtures fired — a guard that
    was green and wrong. The count below is now the thing that catches a
    re-narrowed regex: drop either name and the assertion fails.

    Note what this test does NOT establish. The flag promises "P/E (norm) will use
    normalized figure" and on both new fixtures `methods_used` is plain trailing
    `P/E` — 75 of the 99 profiles have no normalized leg at all, and neither
    Alibaba profile is one of the 28 that do. The disclosure is false today.
    Pinned as a defect in test_consumer_discretionary_gates.py, not fixed here.
    """
    seen = []
    for name in _ALL:
        p = _proj(name)
        for flag in p.get("scenarios.base.forward_flags") or []:
            m = _NORM_NI_RE.search(flag)
            if not m:
                continue
            seen.append(name)
            billions = float(m.group(1))
            # Plan EN2 (2026-10-04): when the recovery discount then moved the figure, the persisted
            # field is the one ITS flag announces ("... -> X.XXbn"), the last word on the number.
            _rd = next((f for f in p.get("scenarios.base.forward_flags") or []
                        if f.startswith("Recovery-discounted normalisation (net income)")), None)
            if _rd:
                billions = float(re.search(r"-> ([\d.,]+)bn", _rd).group(1).replace(",", ""))
            assert abs(p["normalized_net_income"] / 1e9 - billions) < 0.005, (
                name, billions, p["normalized_net_income"])
    # BABA left the list on Phase 1 (2026-10-04): its normalised net income, each year at today's
    # interest burden and on core earnings, now sits within the flag's 15% of trailing.
    assert sorted(seen) == ["09988_HK", "D05_SI", "FCX", "MU", "U96_SI"], seen


def test_the_two_alibaba_lines_agree_on_the_currency_invariant_margin():
    """09988_HK and BABA are the same company captured at two scales — revenue and
    net income both differ by exactly 7.818× — yet their net margins are identical
    to four decimals. That is the proof the new leaf is the same quantity in both
    fixtures rather than a mis-scaled one, and it needs no FX assumption because a
    ratio of two same-currency figures is currency-free.

    The absolute constant moved, 0.0947 → 0.0857, and nothing else in this test
    did. That is the strongest possible evidence the change was a legitimate
    re-baseline and not a scaling error: the relative-floor edit excluded FY2025
    from both series, and because the two fixtures share one net-income margin
    series the exclusion hit both by the identical −9.47%. Had it hit one and not
    the other, `ma == mb` — the actual thesis — would have failed instead.
    """
    a, b = _proj("09988_HK"), _proj("BABA")
    scale = a["revenue_base"] / b["revenue_base"]
    # Phase 1 (2026-10-04, plan 1E.1): normalised net income is now taken on CORE earnings, which
    # read each feed's operating-income line -- and the HK and US feeds for the same company do not
    # report the same one, so the two lines no longer agree (7.89% vs 9.02% of revenue). Recorded as
    # a data-feed difference the rule exposes; revenue still converts at the one rate.
    assert scale == pytest.approx(7.856, abs=0.001)
    assert a["normalized_net_income"] / a["revenue_base"] == pytest.approx(0.07885, abs=5e-5)
    assert b["normalized_net_income"] / b["revenue_base"] == pytest.approx(0.09017, abs=5e-5)
    # History: until Phase 1 both lines read 0.0857, -9.47% off the all-five-years 0.094710 when the
    # relative floor excluded FY2025 from both series identically.


def test_the_persisted_net_income_is_in_revenue_bases_currency():
    """The margin every fixture implies is a plausible net margin, which it would
    not be if the numerator and denominator were in different units. Note this
    makes the leaf currency-relative, NOT USD-normalised — its sibling
    `revenue_base_usd` repeats `revenue_base` verbatim on all 14 fixtures
    including three whose `reported_currency` is HKD or CNY, so nothing in this
    payload is safe to compare across fixtures without reading the currency
    fields. Recorded as a separate finding, not pinned here as intended."""
    for name in _ALL:
        p = _proj(name)
        margin = p["normalized_net_income"] / p["revenue_base"]
        assert 0.0 < margin < 0.75, (name, margin)


def test_the_net_income_is_positive_for_every_fixture():
    """All 14 are profitable on the normalized figure, so no leg that reads it is
    being handed a negative denominator. Worth pinning because `P/E (norm)` divides
    by it and a sign flip would invert the leg rather than fail it."""
    for name in _ALL:
        assert _proj(name)["normalized_net_income"] > 0.0, name


# ══════════════════════════════════════════════════════════════════════════════
# D. sector_g_avg and its cohort — item 3a, measured from the baseline
# ══════════════════════════════════════════════════════════════════════════════


@pytest.mark.parametrize("name", _US)
def test_every_us_fixture_resolves_its_sector_growth_from_the_static_table(name):
    """`_stamp` fills `{basis: static, cohort: <market>, peer_count: None}` for any
    field not resolved live, and `growth_avg` is one of those for all eight US
    fixtures. Consequence for item 3a: `_peer_for_gp` omitting `market_cap` cannot
    change a US name's cohort, because there is no live cohort to change."""
    b = _basis(name, "bear")
    if name == "BABA":
        # Re-recorded 2026-09-26 with a fresh US comps store: BABA resolved a live
        # `Specialty Retail` large cohort (10 peers). Owner, 2026-09-28: Alibaba is not
        # specialty retail -- it now reads the curated China internet basket (6 names).
        assert b["basis"] == "profile" and b["key"] == "China Internet Platform" and b["peer_count"] == 5, (name, b)   # 6 less itself (Phase 1, plan 1F.3)
        return
    if name == "COST":
        # Re-recorded 2026-09-26 on the Wave 4 pin: a live `Discount Stores` cohort.
        assert b["basis"] == "industry" and b["key"] == "Discount Stores" and b["peer_count"] == 9, (name, b)
        return
    if name == "AAPL":
        # Wave 7 (2026-09-27, decision 2 alternative): the Hyperscaler profile carries a curated
        # six-name basket (regional_comps.PROFILE_PEER_BASKETS), and a basket resolves growth_avg
        # like every other field. The static fill is gone for this one name because a live cohort
        # now exists, which is the opposite of the condition this test was written under.
        # 2026-10-10 (owner): AAPL is not a hyperscaler -- the Consumer Technology Ecosystem cross-market basket.
        assert b["basis"] == "profile" and b["key"] == "Consumer Technology Ecosystem", (name, b)
        return
    if name == "FCX":
        # Wave 9 (2026-09-27): FCX re-routed to Base Metals and resolves the live US Copper cohort (seven
        # names); the static fill was the condition before a live copper cohort was read.
        assert b["basis"] == "industry" and b["key"] == "Copper" and b["peer_count"] == 7, (name, b)
        return
    if name == "V":
        # Owner, 2026-10-04 (Visa review): Payment Networks carry the curated toll-road basket
        # (MA, AXP, SPGI, MCO, ICE, CME, MSCI; V itself excluded), so growth_avg resolves live.
        assert b["basis"] == "profile" and b["key"] == "Payment Networks" and b["peer_count"] == 7, (name, b)
        return
    assert b == {"basis": "static", "cohort": "US", "peer_count": None}, (name, b)


@pytest.mark.parametrize("name,expected", sorted(_LIVE_COHORT.items()))
def test_every_hk_and_sg_fixture_resolves_a_live_cohort(name, expected):
    """Level, cohort and peer count for all five, read off the baseline. Two are
    the size-matched `large` rung and three are the whole-grouping `all` one, and
    the split is a property of the comps store rather than of the call site: the
    three that stay on `all` have no `large` row stored for their grouping, so
    `_peer_for_gp` passing a real `market_cap` cannot reach one."""
    level, cohort, peers = expected
    b = _basis(name, "bear")
    assert b is not None, f"{name}: expected a live cohort"
    assert b["cohort"] == cohort, (name, b)
    assert b["peer_count"] == peers, (name, b)
    assert b["basis"] != "static", (name, b)


def test_the_cohort_is_size_matched_exactly_where_a_large_rung_is_stored():
    """Item 3a aligned `_peer_for_gp` with the three `_compute_method_value` legs,
    which have always passed `(_market_cap or revenue_base * 10)`. The alignment
    moved two of the five live cohorts to `large` and left three on `all`.

    That the three did not move is the more interesting half. The rung ladder in
    `get_regional_multiples` is industry/large, industry/all, sector/large,
    sector/all, resolved per field and first-come — so a thin WHOLE-INDUSTRY
    median pre-empts a size-matched SECTOR one. 02888_HK is the case in point:
    HKSE Banks - Diversified stores 7 peers at `all` and no `large` row, while
    HKSE Financial Services stores 20 at `large`. The ladder takes the 7."""
    size_matched = sorted(n for n in _LIVE_COHORT
                          if _basis(n, "bear")["cohort"] == "large")
    # 09988.HK left the size-matched industry rung for the China internet basket (owner, 2026-09-28).
    assert size_matched == sorted(set(_SIZE_MATCHED_BY_3A) - {"09988_HK"})
    assert sorted(n for n in _LIVE_COHORT
                  if _basis(n, "bear")["cohort"] == "all") \
        == ["02888_HK", "09988_HK", "C38U_SI", "D05_SI"]   # 09988.HK: the China internet basket's `all` cohort (owner, 2026-09-28)


@pytest.mark.parametrize("name,expected", sorted(_SIZE_MATCHED_BY_3A.items()))
def test_the_two_cohorts_item_3a_moved_moved_to_the_numbers_measured(name, expected):
    """The complete valuation effect of item 3a on the golden baseline: eighteen
    leaves, these two fixtures, `sector_g_avg` and its basis, nothing else. No
    `growth_premium`, no leg multiple, no IV and no 12m target moved, and
    `base_iv` is bit-identical on all fourteen fixtures."""
    _, to, peers_before = expected
    to = _WAVE9_G_AVG.get(name, to)
    if name == "09988_HK":
        # Owner, 2026-09-28: the China internet basket replaced the size-matched Specialty Retail rung;
        # item 3a's move (0.0625 -> 0.1359 on 9 large-cohort peers) stays as history.
        p = _proj(name)
        for s in _SCENARIOS:
            # 2026-11-25 (CFA audit): the peers' growth is read forward (NTM revenue growth), 0.0875; trailing it was 0.107
            assert p[f"scenarios.{s}.sector_g_avg"] == pytest.approx(0.0875, abs=5e-5), s
            assert _basis(name, s)["basis"] == "profile" and _basis(name, s)["key"] == "China Internet Platform", s
        return
    p = _proj(name)
    for s in _SCENARIOS:
        assert p[f"scenarios.{s}.sector_g_avg"] == pytest.approx(to, abs=5e-5), s
        assert _basis(name, s)["cohort"] == "large", s
        assert _basis(name, s)["peer_count"] < peers_before, s


def test_c38u_sits_exactly_on_the_minimum_industry_peer_count():
    """Five peers, and `MIN_INDUSTRY_PEERS` is five. One fewer constituent and
    C38U_SI silently drops to the static table — the same silent-fallback shape
    that let the 2026-09-13 comps outage run 17 days undetected. Now the baseline
    shows the margin, so a drop is a visible change rather than a quiet one."""
    assert _basis("C38U_SI", "bear")["peer_count"] == MIN_INDUSTRY_PEERS


def test_u96_is_the_one_fixture_with_no_peer_set_so_it_takes_the_default():
    """No `_comp_basis` at all, therefore `sector_g_avg` is the hardcoded 0.08.
    A fabricated sector average with no provenance is now visible as one, which is
    the entire argument for persisting the basis alongside the number."""
    p = _proj("U96_SI")
    for s in _SCENARIOS:
        assert _basis("U96_SI", s) is None, s
        assert p[f"scenarios.{s}.sector_g_avg"] == _DEFAULT_G_AVG, s


def test_u96_and_bn4_share_a_profile_but_not_a_sector_growth_average():
    """The same-profile A/B that proves 0.08 is a default and not a property of
    `Conglomerate / Industrial (SG)`: BN4_SI measures its average from live peers
    and U96_SI fabricates one.

    Item 3a moved BN4_SI from 0.0643 (sector/all, 22 peers) to 0.0793
    (sector/large, 11 peers), which collapsed the gap to U96_SI's hardcoded 0.08
    from 28% to under 1%. That agreement is a COINCIDENCE and this test is written
    so it cannot be read as corroboration: the two numbers arrive by unrelated
    routes, one measured from a size-matched peer set and one a constant that no
    input can move, and the assertion is that they still differ."""
    u, b = _proj("U96_SI"), _proj("BN4_SI")
    # Wave 9 (2026-09-27): BN4.SI left `Conglomerate / Industrial (SG)` for Asian Holding Company
    # (Look-Through), so the shared-profile half of the A/B is history. The half that matters holds:
    # one average is measured from live peers, the other is the constant no input can move.
    assert u["profile"] == "Conglomerate / Industrial (SG)"
    assert b["profile"] == "Asian Holding Company (Look-Through)"
    assert b["scenarios.bear.sector_g_avg"] == pytest.approx(_WAVE9_G_AVG["BN4_SI"], abs=5e-5)
    assert u["scenarios.bear.sector_g_avg"] == _DEFAULT_G_AVG
    assert b["scenarios.bear.sector_g_avg"] != _DEFAULT_G_AVG
    assert _basis("BN4_SI", "bear") is not None
    assert _basis("U96_SI", "bear") is None


def test_the_alignment_changed_no_valuation_because_both_movers_are_gated():
    """Why eighteen leaves moved and not one number anyone would notice.

    `_gp_raw` is forced to exactly 1.0 whenever `forward_roic <= wacc`, and both
    fixtures the alignment reached are below WACC in all three scenarios —
    09988_HK at 5.4/6.7/8.1% against a 14.4% WACC, BN4_SI at 1.8/2.3/2.8% against
    10.2%. So their `sector_g_avg` is an input to a term that is never used, and
    their `growth_premium` is 1.0 on both sides of the change.

    The corollary is the reason this is still worth shipping: the average DOES
    reach the premium for any name whose ROIC clears WACC, and 02888_HK is that
    name in this set — its premium of 0.891 is computed, not forced. It is also
    the one fixture the alignment cannot touch, because its industry stores no
    `large` rung."""
    for name in _SIZE_MATCHED_BY_3A:
        p = _proj(name)
        for s in _SCENARIOS:
            if name == "09988_HK" and s == "bull":
                continue   # Phase 1 (2026-10-04, D8): the bull margin (own sigma, to its best year) clears WACC
            roic, wacc = p[f"scenarios.{s}.forward_roic"], p["wacc"]
            assert roic is not None and roic <= wacc, (name, s, roic, wacc)
            assert p[f"scenarios.{s}.growth_premium"] == pytest.approx(1.0), (name, s)
    gated = _proj("02888_HK")
    assert gated["scenarios.base.forward_roic"] > gated["wacc"]
    assert gated["scenarios.base.growth_premium"] < 1.0


def test_the_basis_is_scenario_invariant():
    """The peer set does not depend on the scenario, so the three copies must be
    identical. If they ever diverge it means the cohort is being chosen per
    scenario, which would be a new and undocumented behaviour."""
    for name in _ALL:
        bs = [json.dumps(_basis(name, s), sort_keys=True, default=str)
              for s in _SCENARIOS]
        assert len(set(bs)) == 1, (name, bs)


def test_the_sector_growth_average_is_scenario_invariant_too():
    for name in _ALL:
        p = _proj(name)
        vals = {p[f"scenarios.{s}.sector_g_avg"] for s in _SCENARIOS}
        assert len(vals) == 1, (name, vals)


def test_02888_carries_a_forty_six_percent_bank_sector_growth_average():
    """A whole-industry HKSE Banks - Diversified average of +45.9% from 7 peers is
    not a growth rate a bank can be measured against; it is what `all` returns
    when the grouping is thin. Feeding it to
    `_gp_raw_growth = 1 + 0.30*(g - avg)/avg` is what pulls 02888_HK's base
    premium down to 0.891 — and it is the only fixture in the set whose premium is
    computed rather than gated, so it is the only one where this average is
    load-bearing.

    Item 3a was expected to reach it and does not. HKSE Banks - Diversified stores
    no `large` row, so the ladder resolves industry/all at 7 peers and stops; the
    size-matched HKSE Financial Services rung, which does store 20 large peers,
    sits behind it and is never consulted for `growth_avg`. The exposure this test
    pins is therefore untouched by the alignment, and closing it means changing the
    rung precedence — a valuation policy decision, not a `market_cap` argument."""
    p = _proj("02888_HK")
    assert p["scenarios.bear.sector_g_avg"] == pytest.approx(0.4592, abs=5e-5)
    assert _basis("02888_HK", "bear")["basis"] == "industry"
    assert _basis("02888_HK", "bear")["cohort"] == "all"
    # Wave 7 (2026-09-27): the premium is 1 + 2.5 x (g - avg) floored at 0.85; against a +45.9%
    # average the raw term is deeply negative and the floor binds, so the thin average is still
    # the one input deciding this fixture's premium.
    assert p["scenarios.base.growth_premium"] == pytest.approx(0.85, abs=5e-4)    # 0.793 until Wave 7's floor


# ══════════════════════════════════════════════════════════════════════════════
# F. The engine still computes these, it does not merely publish them
# ══════════════════════════════════════════════════════════════════════════════


def test_the_roic_chain_is_still_exhaustive_in_the_engine():
    """Publishing a field must not become the reason it is computed. The chain that
    binds `forward_roic` is if/elif/else over the Y10 projection, the trailing
    fallback and None, and the three `roic_source` strings are its only outputs."""
    src = inspect.getsource(dcf_agent.run_dcf_agent)
    for lit in ('"Y10 projected"', '"trailing (fallback)"', '"n/a"'):
        assert lit in src, lit
    assert "forward_roic = _forward_roic_proj" in src


def test_the_quality_gate_still_reads_the_variable_it_publishes():
    """Gate B's block overwrites `forward_roic` and the growth-premium quality gate
    reads the same name. That coupling is the reason a defect in the projection
    arithmetic reached the multiples blend, and it is unchanged by persisting the
    value — pinned so the coupling stays deliberate."""
    src = inspect.getsource(dcf_agent.run_dcf_agent)
    # Wave 8c (owner verdict A, 2026-09-27): the gate reads `_roic_for_gate`, which IS `forward_roic` on every
    # profile but a REIT (FFO over invested capital there); the published variable is still what the gate reads.
    assert "_roic_for_gate = forward_roic" in src
    assert "_quality = min(1.0, (_roic_for_gate - wacc) / wacc)" in src
    assert "if _roic_for_gate <= wacc:" in src          # Wave 8c verdict A: the gate variable
