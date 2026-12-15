"""A-share PDF review fixes (2026-12-15): range title, engine scenario values, fresh upside, DCF gating,
foreign IR sources, LaTeX residue, statement number width, ADV currency."""
from src.utils import pdf_report as pr
from src.utils import report_disclosures as rd
from src.utils import source_registry as sr
from src.agents.analysis import risk_metrics as rm


def test_range_publication_needs_both_ends():
    dec = {"research_view": {"publication": {"mode": "range", "low": 94.4, "high": 104.57}}}
    assert pr._range_publication(dec)["low"] == 94.4
    assert pr._range_publication({"research_view": {"publication": {"mode": "range", "low": 1}}}) is None
    assert pr._range_publication({"research_view": {"publication": {"mode": "point"}}}) is None


def test_scenario_values_are_the_engines_not_the_llms():
    scen = {"bear": {"fair_value": 24.0, "probability": 0.2},
            "target_decomposition": {"scenarios": {"bear": {"intrinsic_value": 22.05, "probability": 0.21}}}}
    assert pr._engine_scenario(scen, {}, "bear") == (22.05, 0.21)
    # no decomposition: the DCF range's scenario IV, never the LLM fair value
    assert pr._engine_scenario({"bear": {"fair_value": 24.0, "probability": 0.2}},
                               {"bear": {"intrinsic_value": 22.0}}, "bear") == (22.0, 0.2)


def test_upside_is_computed_against_the_runs_price():
    scen = {"current_price": 180.0, "expected_value": 721.22, "upside_pct": 334.77,
            "reconciliation": {"blended_iv": 721.21}}
    assert round(pr._iv_upside_pct(scen), 1) == 300.7


def test_reverse_dcf_only_with_a_weighted_dcf_leg():
    bank = {"base": {"effective_weights": [{"value_key": "GGM (P/B)", "weight": 1.0}]}}
    dcf = {"base": {"effective_weights": [{"value_key": "DCF", "weight": 0.3}, {"value_key": "P/E", "weight": 0.7}]}}
    assert rd.has_dcf_leg(bank) is False and rd.has_dcf_leg(dcf) is True and rd.has_dcf_leg({}) is True


def test_tidy_on_read_drops_reverse_dcf_and_fixes_grammar():
    payload = {"data": {"dcf_range": {"X": {"base": {"effective_weights": [{"value_key": "P/TBV", "weight": 1}]}}},
                        "report_disclosures": {"X": {"method_notes": [],
                                                     "priced_in": {"applies": True, "text": "At RMB 9 ..."},
                                                     "target_methodology": {"text": "x; the share is 35% because the standard rule."}}}}}
    rd.tidy_on_read(payload)
    d = payload["data"]["report_disclosures"]["X"]
    assert d["priced_in"]["applies"] is False and d["priced_in"]["text"] is None
    assert d["target_methodology"]["text"] == "x; the share is 35%: the standard rule."


def test_another_companys_ir_site_is_not_company_ir():
    issuer = sr._Issuer("002594.SZ", ["BYD Company"])
    it = {"url": "https://ir.beyondmeat.com/news", "type": "company_ir"}
    assert sr._foreign_ir(it, issuer) is True
    assert sr._foreign_ir({"url": "https://ir.byd.com/x", "type": "company_ir"}, issuer) is False
    assert sr._foreign_ir(it, None) is False


def test_latex_residue_is_stripped_but_dollar_amounts_stay():
    s = pr._strip_latex(r"$310.34 / 7.71 = 40.25$ and $11.37\% - 8.5\% = 2.87\%$; revenue $5.2bn")
    assert s == "310.34 / 7.71 = 40.25 and 11.37% - 8.5% = 2.87%; revenue $5.2bn"


def test_large_statement_numbers_drop_the_decimal():
    assert pr._fs_num(-1_471_468e6, False) == "(1,471,468)" and pr._fs_num(12_345.6e6, False) == "12,345.6"


def test_adv_is_in_the_trading_currency():
    m = {"metrics": [{"key": "liquidity", "display": "0.1 days; ADV $3.8B"}]}
    rm.fix_adv_symbol(m, {"trading_currency": "CNY"})
    assert m["metrics"][0]["display"] == "0.1 days; ADV RMB 3.8B"
    m2 = {"metrics": [{"key": "liquidity", "display": "ADV $3.8B"}]}
    rm.fix_adv_symbol(m2, {"trading_currency": "USD"})
    assert m2["metrics"][0]["display"] == "ADV $3.8B"


def test_profile_description_reads_current_text():
    assert "9.75%" in pr._current_profile_rationale("EM Bank") and pr._current_profile_rationale("nope") is None
