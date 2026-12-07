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
