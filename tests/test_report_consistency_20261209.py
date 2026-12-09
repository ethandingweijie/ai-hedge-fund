"""Professional-analyst review 2026-12-09: report-consistency defects.

1. the rating and the target band disagreed (INTC: "stays Neutral while the 12-month target sits between US$65 and
   US$71" beside a US$61.10 target; the decision card's "long-run view" ran on a second rule);
2. narrative unit errors (a per-share value called a multiple) passed the number guard, which matched values only;
3. more than one figure called "WACC" in one report (the industry brief's sector-table rate, the broker's rate);
4. AAPL's profile basket (LVMH / Hermes) -- owner-curated, reported as a proposal, not changed here.
"""
import inspect

from src.agents import portfolio_manager as pm
from src.agents.industry import specialist as sp
from src.agents.pm import industry_pm as ip
from src.agents.pm import reader_text as rt
from src.decisions import ratings as rr


# ── 1. rating vs target band: one rule ───────────────────────────────────────

def _view(**kw):
    v = {"dividend_yield": 0.0, "benchmark": {"name": "S&P 500", "expected_return": 0.0935}}
    v.update(kw)
    return v


def test_a_capped_neutral_names_the_band_its_target_sits_in():
    # INTC golden-shaped: tactical Underweight, published Neutral (unreconciled valuation cap).
    view = _view(rating_label="Neutral", research_rating="NEUTRAL", tactical_rating="UNDERWEIGHT",
                 valuation_unreconciled={"hi_leg": "DCF", "lo_leg": "P/B", "ratio": 3.1})
    r = rr_out = rt.build_risks_to_rating(rating_label="Neutral", spot=62.265, target=61.10, view=view,
                                          pt_bridge={}, scenario={}, trap={}, sym="US$")
    s = next(x for x in rr_out if "total return alone" in x)
    assert "rate the stock Underweight" in s and "below about US$65" in s
    assert "published rating is Neutral because the valuation is unreconciled" in s
    assert not any("stays Neutral while" in x for x in r)


def test_the_band_sentence_always_agrees_with_the_canonical_rule():
    """Whatever the target, the band the sentence places it in is the one ratings.rate gives."""
    spot, exp = 100.0, 0.0935
    for target in (80.0, 95.0, 104.0, 110.0, 116.0, 130.0):
        tac = rr.rate(target / spot - 1.0, exp)
        view = _view(rating_label=rr.RATING_LABELS[tac], research_rating=tac.value, tactical_rating=tac.value)
        out = " ".join(rt.build_risks_to_rating(rating_label=rr.RATING_LABELS[tac], spot=spot, target=target,
                                                view=view, pt_bridge={}, scenario={}, trap={}))
        lo, hi = spot * (1 + exp - 0.05), spot * (1 + exp + 0.05)
        if tac == rr.ResearchRating.NEUTRAL:
            assert "stays Neutral" in out and lo <= target <= hi
        elif tac == rr.ResearchRating.OVERWEIGHT:
            assert "falls to Neutral" in out and target >= hi
        else:
            assert "rises to Neutral" in out and target <= lo


def test_an_uncapped_view_keeps_the_old_sentences():
    view = _view(rating_label="Overweight", research_rating="OVERWEIGHT", tactical_rating="OVERWEIGHT")
    r = rt.build_risks_to_rating(rating_label="Overweight", spot=594.51, target=846.13, view=view,
                                 pt_bridge={}, scenario={}, trap={}, sym="US$")
    assert any("falls to Neutral if the 12-month target drops below" in x for x in r)
    assert not any("total return alone" in x for x in r)


def test_the_decision_card_band_is_the_structural_rating_when_a_rating_is_published():
    src = inspect.getsource(pm.run_advanced_portfolio_manager)
    assert '"band_action": _band_shown' in src and '"iv_ladder_action": _band' in src
    assert '_to_action(research_view["structural_rating"])' in src
    assert rr.to_action("UNDERWEIGHT").value == "SELL" and rr.to_action("OVERWEIGHT").value == "BUY"


# ── 2. narrative units ───────────────────────────────────────────────────────

INPUTS = ("Weighted legs, base case (values per share; multiples marked x): SOTP (Hardware + Services) (40% weight): "
          "$202.39 per share (a value per share, not a multiple); P/E (25% weight): $145.78 per share, from a 19.71x "
          "multiple on EPS (NTM); DCF (35% weight): $158.04 per share, discounted at the WACC of 8.9%")


def test_a_per_share_value_written_as_a_multiple_is_caught():
    v = ip.number_guard("2. Our SOTP applies a 202.39x multiple to the hardware business.", INPUTS)
    assert not v["ok"] and 202.39 in v["offending_numbers"]
    assert v["unit_errors"][0]["unit_written"] == "multiple"
    assert "never a multiple" in ip.retry_instruction(v)


def test_a_multiple_written_as_money_and_a_money_multiple_are_caught():
    assert not ip.number_guard("3. Hardware is priced at $19.71 on forward earnings.", INPUTS)["ok"]
    assert not ip.number_guard("3. The SOTP prices it at $202.39x.", INPUTS)["ok"]


def test_correct_units_still_pass():
    ok = ("1. SOTP $202.39 per share carries 40% of the value; the P/E leg is $145.78 on a 19.71x multiple. "
          "2. The DCF gives $158.04 at an 8.9% WACC.")
    assert ip.number_guard(ok, INPUTS)["ok"]
    # an untagged value in the inputs admits any unit (no false positives on bare figures)
    assert ip.number_guard("Trades at 24x.", "24.1 fwd P/E")["ok"]


def test_the_checklist_states_every_weighted_leg_with_its_units():
    dr = {"wacc": 0.089, "anchor_method": "SOTP (Hardware + Services)",
          "base": {"intrinsic_value": 168.0, "methods_used": ["SOTP (Hardware + Services)", "P/E", "DCF"],
                   "method_iv_table": {"SOTP (Hardware + Services)": 202.39, "P/E": 145.78, "DCF": 158.04},
                   "effective_weights": [{"method": "SOTP (Hardware + Services)", "weight": 0.4},
                                         {"method": "P/E", "weight": 0.25}, {"method": "DCF", "weight": 0.35}],
                   "leg_inputs": {"P/E": {"kind": "equity_multiple", "multiple": 19.71, "metric": "EPS (NTM)"},
                                  "DCF": {"kind": "dcf", "wacc": 0.089}}}}
    lines = ip.family_checklist("Technology, telecom and media", dr, {}, {}, "$")
    legs = next(l for l in lines if l.startswith("Weighted legs"))
    assert "SOTP (Hardware + Services) (40% weight): $202.39 per share (a value per share, not a multiple)" in legs
    assert "P/E (25% weight): $145.78 per share, from a 19.71x multiple on EPS (NTM)" in legs
    assert "DCF (35% weight): $158.04 per share, discounted at the WACC of 8.9%" in legs
    assert "Unit rule" in pm._PM_RATIONALE_SYSTEM_PROMPT


# ── 3. one WACC per report ───────────────────────────────────────────────────

def test_the_industry_brief_does_not_call_the_sector_table_rate_wacc():
    src = inspect.getsource(sp)
    assert "sector reference cost of capital" in src and "WACC ANCHOR (mandatory)" not in src
    assert 'f"ROIC {_fmt_num(roic, pct=True)} vs WACC' not in src


def test_the_broker_wacc_is_labelled_as_the_brokers():
    src = inspect.getsource(pm._quant_block_text)
    assert "the broker's WACC (not ours)" in src and "the only WACC to cite as ours" in src
