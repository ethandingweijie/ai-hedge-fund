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


def test_recap_catalysts_read_from_the_runs_recap_row(env):
    import json as _json
    from src.data import db
    db.execute("CREATE TABLE IF NOT EXISTS report_recaps (ticker TEXT, run_id TEXT, run_at TEXT, recap_json TEXT, "
               "created_at TEXT)")
    db.execute("INSERT INTO report_recaps (ticker, run_id, run_at, recap_json, created_at) VALUES (?, ?, ?, ?, ?)",
               ["AAPL", "r-1", "2026-12-01", _json.dumps({"catalysts": ["WWDC  in June.", ""]}), "2026-12-01"])
    assert mcp_server._recap_catalysts("r-1") == ["WWDC in June."]
    assert mcp_server._recap_catalysts("r-2") == []
