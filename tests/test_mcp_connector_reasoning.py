"""MCP connector: the reasoning behind a call and the financial model (owner, 2026-12-07, items A, F, G, B, C).

Stored-payload fixtures modelled on tests/test_mcp_connector.py: a temp sqlite archive, no network."""
from __future__ import annotations

import copy

from app.backend.services import mcp_server
from tests.test_mcp_connector import (_call, _insert_payload, _payload, _token, _unrated_payload,  # noqa: F401
                                      client, env)


# ── fixtures ───────────────────────────────────────────────────────────────

def _capped_payload(ticker="B58.SI"):
    """Modelled on prod B58.SI / MSFT (2026-12-07): TSR +143% (tactical Overweight), capped at Neutral by unreconciled
    legs, while the stored key_risks still said "stays Neutral while the target sits between X and Y"."""
    p = _payload(ticker, rating="Neutral", target=24.3, price=10.0, iv=40.0)
    p["data"]["dcf_range"][ticker]["trading_currency"] = "SGD"
    dec = p["decisions"][ticker]
    dec["risks_to_rating"] = [
        "Downside risk: in our bear case intrinsic value is about S$9.5 and the 12-month target would be S$9.8.",
        "The rating stays Neutral while the 12-month target sits between about S$10.4 and S$11.4 at today's price.",
        "Dividend (RED): FY2025 FCF payout ratio is 86%.",
    ]
    rv = dec["research_view"]
    rv.update({
        "research_rating": "NEUTRAL", "rating_label": "Neutral", "trade_action": "HOLD",
        "tactical_rating": "OVERWEIGHT", "structural_rating": "OVERWEIGHT", "tsr_12m": 1.43, "excess_return_bps": 13400,
        "dividend_yield": 0.0, "price": 10.0, "target_12m": 24.3,
        "benchmark": {"name": "Straits Times Index", "expected_return": 0.09},
        "valuation_unreconciled": {"hi_leg": "DDM", "hi": 60.0, "lo_leg": "P/B", "lo": 12.0, "ratio": 5.0},
        "compliance": {"status": "valuation_unreconciled", "notes": [
            "Rating capped at Neutral (tactical Overweight): valuation unreconciled -- DDM 60.00 is 5.0x P/B 12.00; "
            "the blend averages values on different premises, so it carries no conviction until the outlier leg is "
            "resolved."]},
        "callout": "Rating is based on 12-month total shareholder return: capital +143.0% + dividend yield +0.0% = "
                   "+143.0% TSR, against Straits Times Index expected 9.0% (+13400 bps).",
    })
    return p


# ── A. rating logic ────────────────────────────────────────────────────────

def test_rating_logic_states_the_cap_and_replaces_the_contradicting_band_sentence(client):
    _insert_payload("B58.SI", _capped_payload())
    r = _call(client, _token(), "get_report", {"ticker": "B58.SI"})["structuredContent"]
    lg = r["rating_logic"]
    assert lg["published_rating"] == "Neutral" and lg["tsr_rating"] == "Overweight"
    assert lg["tactical_rating"] == "Overweight" and lg["structural_rating"] == "Overweight"
    assert lg["cap_applied"] is True and "capped at Neutral" in lg["cap_reason"]
    band = lg["neutral_band"]
    assert band["low"] == 10.4 and band["high"] == 11.4 and band["target_position"] == "above"
    assert lg["tsr_12m_pct"] == 143.0 and lg["excess_return_bps"] == 13400
    # the contradicting sentence is gone, replaced once by one that names the cap and the band
    assert not any("stays Neutral while" in s for s in r["key_risks"])
    rep = next(s for s in r["key_risks"] if "cap applies" in s)
    assert "would be Overweight" in rep and "SGD 24.30 sits above it" in rep
    assert r["key_risks_note"] and len(r["key_risks"]) == 3
    assert r["key_risks"][0].startswith("Downside risk") and r["key_risks"][2].startswith("Dividend")


def test_rating_logic_keeps_a_band_sentence_that_holds(client):
    p = _payload("NEU", rating="Neutral", target=104.0, price=100.0)
    rv = p["decisions"]["NEU"]["research_view"]
    rv.update({"research_rating": "NEUTRAL", "tactical_rating": "NEUTRAL", "structural_rating": "OVERWEIGHT",
               "benchmark": {"name": "S&P 500", "expected_return": 0.09}, "dividend_yield": 0.0,
               "compliance": {"status": "explained_divergence", "notes": ["Structural view Overweight vs tactical "
                                                                           "12-month Neutral: methodology gap."]}})
    p["decisions"]["NEU"]["risks_to_rating"] = [
        "The rating stays Neutral while the 12-month target sits between about US$104 and US$114 at today's price."]
    _insert_payload("NEU", p)
    r = _call(client, _token(), "get_report", {"ticker": "NEU"})["structuredContent"]
    lg = r["rating_logic"]
    assert lg["cap_applied"] is False and "cap_reason" not in lg
    assert lg["neutral_band"]["target_position"] == "inside"
    assert lg["compliance_notes"][0].startswith("Structural view Overweight")
    assert r["key_risks"][0].startswith("The rating stays Neutral") and "key_risks_note" not in r


def test_rating_logic_hides_values_for_unrated_and_under_review(client):
    _insert_payload("JKS", _unrated_payload("JKS"))
    tok = _token()
    lg = _call(client, tok, "get_report", {"ticker": "JKS"})["structuredContent"]["rating_logic"]
    assert lg["published_rating"] == "Withheld" and set(lg) == {"published_rating", "note"}
    p = _capped_payload("HLD")
    p["decisions"]["HLD"]["research_view"]["under_review"] = True
    _insert_payload("HLD", p)
    r = _call(client, tok, "get_report", {"ticker": "HLD"})["structuredContent"]
    assert r["rating_logic"] == {"published_rating": "Under Review", "note": r["rating_logic"]["note"]}
    assert "tsr_rating" not in r["rating_logic"]


def test_text_never_cuts_mid_word():
    s = "Alpha beta gamma. " * 40
    out = mcp_server._text(s, 100)
    assert len(out) <= 102 and out.endswith("…") and out[:-2].endswith("gamma.")
    out2 = mcp_server._text("word " * 100, 53)
    assert out2.endswith("word…") and "wor…" not in out2


# ── F. thesis: full text, redaction, consistency notes, claims with sources ──

_THESIS = ("We rate AAPL Overweight: a 12-month total shareholder return of +20% trails the S&P 500 by about 11 "
           "percentage points. Our DCF of US$180 supports the view, with growth of 9.0% and a 12-month target of "
           "US$120.\nIntrinsic value is about US$140 and the street consensus target sits at US$118. Our fair value "
           "of US$333 is not explained. Revenue reached US$400bn and services grew 14% in the year. " + "Filler. " * 150)


def _thesis_payload(ticker="AAPL", thesis=_THESIS):
    p = _payload(ticker)
    dec = p["decisions"][ticker]
    dec["rationale"] = thesis
    dec["research_view"].update({"research_rating": "OVERWEIGHT", "tactical_rating": "OVERWEIGHT",
                                 "structural_rating": "OVERWEIGHT", "tsr_12m": 0.2, "excess_return_bps": 1060,
                                 "benchmark": {"name": "S&P 500", "expected_return": 0.094}, "dividend_yield": 0.0})
    return p


def test_full_thesis_and_scenario_text_are_returned_uncut(client):
    p = _thesis_payload()
    long_case = "Growth beats on services. " * 30
    p["data"]["scenario_analysis"]["AAPL"]["bull"]["assumptions"] = long_case
    _insert_payload("AAPL", p)
    r = _call(client, _token(), "get_report", {"ticker": "AAPL"})["structuredContent"]
    assert r["thesis"].startswith("We rate AAPL") and r["thesis"].endswith("Filler.") and "\n" in r["thesis"]
    assert len(r["thesis"]) > 1000 and "…" not in r["thesis"]
    assert r["scenarios"]["bull"]["assumptions"] == long_case.strip()


def test_consistency_notes_report_mislabels_unmatched_figures_and_benchmark_direction(client):
    _insert_payload("AAPL", _thesis_payload())
    r = _call(client, _token(), "get_report", {"ticker": "AAPL"})["structuredContent"]
    notes = r["consistency_notes"]
    # scenario value called DCF (prod MSFT) -- it matches the bull intrinsic value, the DCF leg is 150
    assert any("'US$180' is called DCF" in n and "scenarios.bull.intrinsic_value" in n and "150.00" in n
               for n in notes)
    # WACC called growth (prod AAPL)
    assert any("'9.0%' is called growth" in n and "dcf.wacc_pct" in n for n in notes)
    # a figure that matches nothing
    assert any("'US$333'" in n and "matches no published value" in n for n in notes)
    # "trails" while the rating view is 1060 bps ahead (prod U11.SI)
    assert any("behind the benchmark" in n and "1,060 bps ahead" in n for n in notes)
    # aggregates and business statistics are not checked
    assert not any("US$400bn" in n or "'14%'" in n for n in notes)
    claims = {c["text"]: c for c in r["thesis_claims"]}
    assert claims["US$120"]["matched_field"] == "target_12m" and claims["US$120"]["source"] == "model estimate"
    assert claims["US$140"]["matched_field"] == "intrinsic_value"
    assert claims["US$333"]["unsupported"] is True and claims["US$333"]["matched_field"] is None
    # the thesis text itself is not rewritten
    assert "Our DCF of US$180" in r["thesis"]


def test_numbered_sources_and_per_figure_sources(client):
    _insert_payload("AAPL", _thesis_payload())
    r = _call(client, _token(), "get_report", {"ticker": "AAPL"})["structuredContent"]
    src = r["sources"]
    assert [s["n"] for s in src] == list(range(1, len(src) + 1)) and len(src) >= 2
    assert all("title" in s and "type" in s for s in src) and r["source_types"]
    by_title = {s["title"]: s["n"] for s in src}
    cons_n = r["figure_sources"]["consensus_target"]["sources"]
    assert cons_n and all(isinstance(n, int) and 1 <= n <= len(src) for n in cons_n)
    assert any("consensus" in t.lower() and n in cons_n for t, n in by_title.items())
    assert r["figure_sources"]["target_12m"]["source"] == "model estimate"
    assert r["figure_sources"]["price_at_report"]["source"].startswith("market price")
    # a thesis figure that quotes the consensus target inherits its [n]
    assert {c["text"]: c for c in r["thesis_claims"]}["US$118"]["sources"] == cons_n
    assert all("source" in m or "sources" in m for m in r["valuation_methods"])
    v = _call(client, _token(), "get_valuation", {"ticker": "AAPL"})["structuredContent"]
    assert all(l["source"] == "model estimate" for l in v["legs"])
    assert v["figure_sources"]["consensus_target"]["sources"] == cons_n


def test_sources_fall_back_to_citation_registry_without_a_registry():
    data = {"citation_registry": [{"ref_id": 1, "source_name": "Q3 release", "url": "https://ir.example.test/q3",
                                   "source_type": "web_search"}]}
    assert mcp_server._sources(data, "AAPL") == [{"id": 1, "title": "Q3 release", "url": "https://ir.example.test/q3",
                                                   "type": "web_search"}]


def test_unrated_thesis_has_currency_values_and_multiples_redacted(client):
    p = _unrated_payload("09626.HK", "Unrated — too little of the method set could be computed")
    dec = p["decisions"]["09626.HK"]
    dec["rationale"] = ("Bilibili is unrated. The market prices it at HK$92.73 on 9.87x EV/Revenue, against "
                        "RMB 1,234.5 of book and 12 times sales. Users grew 8%.")
    dec["headline"] = "Unrated at HK$92.73"
    p["data"]["scenario_analysis"]["09626.HK"]["bull"]["assumptions"] = "Bull: value HK$140 on 12x EBITDA."
    _insert_payload("09626.HK", p)
    r = _call(client, _token(), "get_report", {"ticker": "09626.HK"})["structuredContent"]
    for text in (r["thesis"], r["headline"], r["scenarios"]["bull"]["assumptions"]):
        assert "92.73" not in text and "9.87x" not in text and "HK$140" not in text and "12x" not in text
    assert r["thesis"].count(mcp_server.REDACTED) == 4 and "Users grew 8%" in r["thesis"]
    assert r["values_redacted_note"].startswith("5 currency value")
    assert "thesis_claims" not in r and "consistency_notes" not in r
    v = _call(client, _token(), "get_valuation", {"ticker": "09626.HK"})["structuredContent"]
    assert "HK$140" not in v["scenarios"]["bull"]["assumptions"]


def test_what_would_change_the_view_and_catalysts(client, monkeypatch):
    _insert_payload("B58.SI", _capped_payload("B58.SI"))
    monkeypatch.setattr(mcp_server, "_recap_catalysts", lambda run_id: ["Q4 results on 2027-02-20."])
    r = _call(client, _token(), "get_report", {"ticker": "B58.SI"})["structuredContent"]
    assert r["catalysts"] == ["Q4 results on 2027-02-20."]
    w = r["what_would_change_the_view"]
    assert w[0].startswith("Downside risk") and any("cap applies" in s for s in w)
    assert not any(s.startswith("Dividend") for s in w)


# ── G. one method list for unrated names; plausibility flags ───────────────

def test_unrated_method_list_is_the_same_in_both_tools(client):
    p = _unrated_payload("XPEV", "Unrated — too little of the method set could be computed")
    base = p["data"]["dcf_range"]["XPEV"]["base"]
    base["profile_weights"] = [{"name": "EV/Revenue", "weight": 0.6}, {"name": "P/BV", "weight": 0.4},
                               {"name": "DCF", "weight": 0.0}]
    base["effective_weights"] = [{"method": "P/BV", "value_key": "P/BV", "weight": 1.0}]
    base["method_iv_table"] = {"P/BV": 9.0}
    _insert_payload("XPEV", p)
    tok = _token()
    r = _call(client, tok, "get_report", {"ticker": "XPEV"})["structuredContent"]
    v = _call(client, tok, "get_valuation", {"ticker": "XPEV"})["structuredContent"]
    want = [{"method": "EV/Revenue", "weight": 0.6, "computed": False}, {"method": "P/BV", "weight": 0.4}]
    assert r["valuation_methods"] == want and v["intended_methods"] == want


def test_plausibility_flag_on_legs_and_cross_checks(client):
    p = _payload("MRVL", price=100.0)
    base = p["data"]["dcf_range"]["MRVL"]["base"]
    base["method_iv_table"].update({"DCF (2-stage)": 9.18, "EPV": 600.0})
    _insert_payload("MRVL", p)
    tok = _token()
    v = _call(client, tok, "get_valuation", {"ticker": "MRVL"})["structuredContent"]
    dcf = v["legs"][0]
    assert dcf["method"] == "DCF (2-stage)" and dcf["plausibility_flag"]["ratio_to_price"] == 0.092
    assert "LEG_PLAUSIBILITY_SPOT_RATIO = 5" in dcf["plausibility_flag"]["bound"]
    assert "plausibility_flag" not in v["legs"][1]                         # P/E 125 on 100: fine
    epv = v["cross_checks"][0]
    assert epv["method"] == "EPV" and epv["plausibility_flag"]["ratio_to_price"] == 6.0
    assert "DCF (2-stage)" in v["plausibility_note"] and "EPV" in v["plausibility_note"]
    r = _call(client, tok, "get_report", {"ticker": "MRVL"})["structuredContent"]
    assert r["valuation_methods"][0]["plausibility_flag"]["ratio_to_price"] == 0.092


def test_owner_multiple_band_is_used_and_cited(client):
    p = _payload("KO", price=100.0)
    e = p["data"]["dcf_range"]["KO"]
    e["profile"] = "Food & Beverage"
    e["multiples_used"] = {"comp_market": "US"}
    e["base"]["leg_inputs"]["Forward P/E"]["metric"] = "EPS (NTM)"     # owner band for US F&B pe: 21-23x
    _insert_payload("KO", p)
    v = _call(client, _token(), "get_valuation", {"ticker": "KO"})["structuredContent"]
    pe = v["legs"][1]
    assert pe["multiple_band_flag"]["field"] == "pe" and pe["multiple_band_flag"]["band"] == [21.0, 23.0]
    assert pe["multiple_band_flag"]["side"] == "above" and "valuation_constants.json" in pe["multiple_band_flag"]["bound"]


# ── B. get_model ───────────────────────────────────────────────────────────

def _statements(scale=1.0):
    s = scale
    return {
        "fy_labels": ["FY2026E", "FY2027E"],
        "opening": {"fy_label": "FY2025", "fiscal_year": 2025},
        "assumptions": {"opex_cost": {"value": 0.1, "fixed": 2.0e9, "source": "regression of operating expense on "
                                      "revenue over 5 filed years", "needed_for": "operating expense"}},
        "income": {"revenue": [1.0e10 * s, 1.1e10 * s], "gross_profit": [5.0e9 * s, 5.5e9 * s],
                   "rnd": [-1.0e9 * s, -1.1e9 * s], "sga_other": [-1.0e9 * s, -1.1e9 * s],
                   "opex": [-2.0e9 * s, -2.2e9 * s], "ebitda": [3.5e9 * s, 3.8e9 * s], "da": [-5.0e8 * s, -5.0e8 * s],
                   "ebit": [3.0e9 * s, 3.3e9 * s], "interest_expense": [-1.0e8, -1.0e8], "tax": [-6.0e8, -6.6e8],
                   "net_income": [2.3e9 * s, 2.54e9 * s], "shares": [1.0e9, 1.0e9], "eps": [2.3 * s, 2.54 * s]},
        "cashflow": {"capex": [-6.0e8, -6.5e8], "change_nwc": [-1.0e8, -1.0e8], "fcf": [2.0e9, 2.2e9]},
        "balance": {"cash": [3.0e9, 4.0e9], "short_term_debt": [1.0e8, 1.0e8], "long_term_debt": [9.0e8, 9.0e8],
                    "equity": [2.0e10, 2.2e10]},
        "reconciliation": {"ok": True, "failures": [], "suite": ["ABS(Total_Assets - Total_Liabilities_And_Equity) < 0.01"],
                           "assertions": [{"id": 1, "name": "Total assets = total liabilities + equity", "year": y,
                                           "lhs": 1.0, "rhs": 1.0, "diff": 0.0, "ok": True}
                                          for y in ("FY2026E", "FY2027E")]},
        "notes": ["Operating expenses are gross profit less EBIT, as reported."],
        "currency": "statement", "fx_to_valuation": 1.1,
    }


def _model_payload(ticker="00700.HK"):
    p = _payload(ticker)
    e = p["data"]["dcf_range"][ticker]
    e.update({"trading_currency": "HKD", "statement_currency": "CNY", "three_statements": _statements(),
              "three_statements_scenarios": {"bull": _statements(1.2)}})
    e["guidance_forecast"] = {
        "archetype": "B", "archetype_name": "Platform", "archetype_reason": "China internet platforms route to B",
        "horizon_years": 1, "fade_years": 4, "street_years": 0,
        "rows": [{"year": 1, "growth": 0.1, "ebit_margin": 0.3, "fcf_margin": 0.22, "ufcf": 2.42e9, "phase": "guided"},
                 {"year": 2, "growth": 0.08, "ebit_margin": 0.3, "fcf_margin": 0.22, "ufcf": 2.64e9, "phase": "fade"}],
        "steps": [{"n": 4, "title": "Lay the revenue path", "detail": "Guided years: Y1 10.0%."},
                  {"n": 7, "title": "Fade and terminal", "detail": "After year 1 growth fades to 2.5% over 4 years."}],
        "invariants": [{"id": 1, "name": "Operating jaws", "ok": True, "detail": "no year expands margin"}],
        "terminal": {"tgr": 0.025, "wacc": 0.1, "roic_terminal": 0.1, "reinvestment_rate": 0.25}}
    e["forecast_context"] = {"history": {"fy0": 2025}, "inputs": {"valuation_currency": "HKD"},
                             "fx_to_valuation": 1.1,
                             "statement_assumptions": {
                                 "gross_margin": {"value": 0.5, "source": "history", "needed_for": "gross profit"},
                                 "buyback_price": {"value": 400.0, "source": "spot price (held)",
                                                   "needed_for": "shares retired"},
                                 "opex_cost": {"value": 0.1, "fixed": 2.0e9, "source": "regression of operating "
                                               "expense on revenue over 5 filed years", "needed_for": "opex"}}}
    e["guidance_estimates"] = {"as_of": "2026-11-12"}
    p["data"]["raw_financials"] = {
        "FY2024": {"revenue": 9.0e9, "research_and_development": 9.0e8, "capital_expenditure": -5.0e8,
                   "change_in_working_capital": 2.0e8, "short_term_debt": 1.0e8, "long_term_debt": 8.0e8,
                   "shares_outstanding": 1.0e9, "operating_income": 2.7e9},
        "FY2025": {"revenue": 9.5e9, "research_and_development": 9.5e8, "capital_expenditure": -5.5e8,
                   "change_in_working_capital": -1.0e8, "short_term_debt": 1.0e8, "long_term_debt": 9.0e8,
                   "shares_outstanding": 1.0e9, "operating_income": 2.85e9}}
    return p


def test_get_model_returns_labelled_statements_history_and_forecast(client):
    _insert_payload("00700.HK", _model_payload())
    m = _call(client, _token(), "get_model", {"ticker": "00700.HK"})["structuredContent"]
    c = m["currency"]
    assert c["statement_currency"] == "CNY" and c["price_currency"] == "HKD" and c["statement_to_valuation_fx"] == 1.1
    assert "CNY" in c["note"] and "HKD" in c["note"]
    assert m["fiscal_years"] == {"last_filed": "FY2025", "history": ["FY2024", "FY2025"],
                                 "forecast": ["FY2026E", "FY2027E"]}
    b = m["base"]
    assert b["columns"] == ["FY2024", "FY2025", "FY2026E", "FY2027E"] and b["history_columns"] == 2
    L = b["lines"]
    assert L["revenue"] == [9000.0, 9500.0, 10000.0, 11000.0]
    assert L["rnd"] == [900.0, 950.0, 1000.0, 1100.0]                        # expenses positive, history and forecast
    assert L["capex"] == [500.0, 550.0, 600.0, 650.0]
    assert L["delta_nwc"] == [-200.0, 100.0, 100.0, 100.0]                  # an increase in NWC is positive
    assert L["debt"] == [900.0, 1000.0, 1000.0, 1000.0]
    assert L["ebit"][:2] == [2700.0, 2850.0]
    # FCFF: the forecast rows' UFCF (valuation currency HKD) divided back into CNY at the stored rate
    assert L["fcff"] == [None, None, 2200.0, 2400.0]
    for line in ("gross_profit", "sga", "opex", "ebitda", "da", "interest_expense", "tax", "net_income", "cash",
                 "equity", "shares", "eps", "fcf_cfo_less_capex"):
        assert line in L, line
    assert m["scenarios"]["bull"]["lines"]["revenue"] == [12000.0, 13200.0]
    assert m["tie_out"]["ok"] is True and m["tie_out"]["assertions"][0]["checked"] == 2
    assert m["scenarios"]["bull"]["tie_out"]["ok"] is True


def test_get_model_assumptions_carry_source_and_vintage_and_steps_say_why(client):
    _insert_payload("00700.HK", _model_payload())
    m = _call(client, _token(), "get_model", {"ticker": "00700.HK"})["structuredContent"]
    a = {x["line"]: x for x in m["statement_assumptions"]}
    assert a["gross_margin"]["vintage"] == "filed years to FY2025"
    assert a["buyback_price"]["vintage"].startswith("price as of")
    assert a["opex_cost"]["detail"]["fixed"] == 2000.0
    gf = m["guidance_forecast"]
    y1, y2 = gf["years"]
    assert y1["fiscal_year"] == "FY2026E" and y1["basis"] == "guidance" and y1["why_steps"] == [1, 4, 5]
    assert y2["fiscal_year"] == "FY2027E" and y2["basis"] == "archetype fade" and y2["source"] == "model estimate"
    assert {s["n"] for s in gf["steps"]} == {4, 7} and gf["archetype"] == "B"
    assert gf["terminal"]["reinvestment_rate"] == 25.0


def test_get_model_reads_the_refreshed_payload(client, monkeypatch):
    """The model is the one get_run_result returns after the on-read statement refresh."""
    from src.agents.analysis import three_statement

    def _refresh(payload):
        for dr in payload["data"]["dcf_range"].values():
            dr["three_statements"]["refreshed_basis"] = "test basis"
            dr["three_statements"]["income"]["rnd"] = [-1.5e9, -1.6e9]
        return 1
    monkeypatch.setattr(three_statement, "refresh_payload_on_read", _refresh)
    _insert_payload("00700.HK", _model_payload())
    m = _call(client, _token(), "get_model", {"ticker": "00700.HK"})["structuredContent"]
    assert m["refreshed_basis"] == "test basis" and m["base"]["lines"]["rnd"][2:] == [1500.0, 1600.0]


def test_get_model_failed_tie_out_and_withheld_names(client):
    p = _model_payload("NVDA")
    p["data"]["dcf_range"]["NVDA"]["three_statements"] = {
        "skipped": "RECONCILIATION FAILED: FY2027E #1 Total assets = total liabilities + equity (diff 1.00).",
        "reconciliation": {"ok": False, "failures": [{"id": 1, "name": "Total assets = total liabilities + equity",
                                                      "year": "FY2027E", "diff": 1.0}], "assertions": []}}
    _insert_payload("NVDA", p)
    tok = _token()
    m = _call(client, tok, "get_model", {"ticker": "NVDA"})["structuredContent"]
    assert m["model_withheld"].startswith("RECONCILIATION FAILED") and m["tie_out"]["failures"][0]["year"] == "FY2027E"
    _insert_payload("JKS", _unrated_payload("JKS"))
    u = _call(client, tok, "get_model", {"ticker": "JKS"})["structuredContent"]
    assert u["rating"] == "Unrated" and "base" not in u
    res = _call(client, tok, "get_model", {"ticker": "ZZZZ"})
    assert res["isError"] is True


# ── C. DCF rows, terminal inputs and the equity bridge ─────────────────────

def test_dcf_rows_carry_fiscal_year_timing_discounting_terminal_and_bridge(client):
    p = _payload("APP")
    d = p["data"]["dcf_range"]["APP"]["base"]["leg_inputs"]["DCF (2-stage)"]
    d.update({"timing": {"fy0_end": "2025-12-31", "balance_sheet_date": "2026-09-30", "valuation_date": "2026-11-28",
                         "flow_fractions": [0.252, 1.0], "roll_forward_years": 0.1615, "tv_mid_year": True,
                         "convention": "mid-year; flows after the balance-sheet date"},
              "terminal_ronic_spread": 0.02, "minority_interest": 5.0e8, "preferred_equity": 0.0,
              "non_operating_assets": 0.0})
    d["projection_rows"] = [{"year_label": "Yr 1", "revenue": 6.0e9, "growth_pct": 0.2, "fcf_margin": 0.21,
                             "fcf": 1.26e9, "flow_fraction": 0.252, "wacc": 0.09, "discount_factor": 0.989,
                             "pv_fcf": 3.14e8},
                            {"year_label": "Yr 2", "revenue": 6.9e9, "growth_pct": 0.15, "fcf_margin": 0.21,
                             "fcf": 1.45e9, "flow_fraction": 1.0, "wacc": 0.095, "discount_factor": 0.92,
                             "pv_fcf": 1.33e9}]
    _insert_payload("APP", p)
    dcf = _call(client, _token(), "get_valuation", {"ticker": "APP"})["structuredContent"]["dcf"]
    r1, r2 = dcf["projection"]
    assert r1["fiscal_year"] == "FY2026E" and r2["fiscal_year"] == "FY2027E"
    assert r1["flow_fraction"] == 0.252 and r1["wacc_pct"] == 9.0 and r1["discount_factor"] == 0.989
    assert r1["pv_fcf"] == 3.14e8 and r2["wacc_pct"] == 9.5
    assert dcf["timing"]["fy0_end"] == "2025-12-31" and dcf["timing"]["roll_forward_years"] == 0.1615
    term = dcf["terminal"]
    assert term["terminal_wacc_pct"] == 9.5 and term["terminal_growth_pct"] == 3.0
    assert term["ronic_pct"] == 11.5 and term["reinvestment_rate_pct"] == round(0.03 / 0.115 * 100, 2)
    br = dcf["equity_bridge"]
    # (60 + 90) x 1e8 = 15bn EV; net debt -1bn adds, minority 0.5bn deducts
    assert br["enterprise_value"] == 1.5e10 and br["equity_value"] == 1.55e10 and br["value_per_share"] == 155.0
    assert br["minority_interest"] == 5.0e8


def test_recap_catalysts_read_from_the_runs_recap_row(env):
    import json as _json
    from src.data import db
    db.execute("CREATE TABLE IF NOT EXISTS report_recaps (ticker TEXT, run_id TEXT, run_at TEXT, recap_json TEXT, "
               "created_at TEXT)")
    db.execute("INSERT INTO report_recaps (ticker, run_id, run_at, recap_json, created_at) VALUES (?, ?, ?, ?, ?)",
               ["AAPL", "r-1", "2026-12-01", _json.dumps({"catalysts": ["WWDC  in June.", ""]}), "2026-12-01"])
    assert mcp_server._recap_catalysts("r-1") == ["WWDC in June."]
    assert mcp_server._recap_catalysts("r-2") == []
