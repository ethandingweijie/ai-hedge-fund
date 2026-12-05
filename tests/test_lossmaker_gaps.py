"""Loss-maker gaps round (owner "go with recommendation", 2026-12-05): docs/LOSSMAKER_VALUATION.md section 7.

Pure-function tests run in process; the real-name checks replay tests/fixtures/lossmaker_real in a fresh interpreter
(the same helper as tests/test_lossmaker_real.py).
"""
from __future__ import annotations

import pytest

from src.agents.analysis import dcf_agent as da
from tests.test_lossmaker_real import _replay


def _flags(e: dict) -> list:
    return [str(f) for sc in ("bear", "base", "bull") for f in ((e.get(sc) or {}).get("forward_flags") or [])]


# ── Item 1 (gap 13): EV/EBITDA on the basket's operating basis ───────────────────────────────────────────────

def _peer(ev_ebitda: dict, ev_ebit: dict, key="Software - Infrastructure") -> dict:
    cell = lambda vals: {"basis": "industry", "key": key, "exchange": "US",               # noqa: E731
                         "members_used": [{"symbol": s, "value": v} for s, v in vals.items()]}
    return {"_comp_basis": {"ev_ebitda": cell(ev_ebitda), "ev_ebit": cell(ev_ebit)}}


SOFTWARE = _peer({"A": 16.0, "B": 12.0, "C": 24.0, "D": 30.0}, {"A": 20.0, "B": 15.0, "C": 30.0, "D": 37.5})  # 0.8 each


def test_basket_conversion_is_ev_ebitda_over_ev_ebit_per_member():
    bc = da._basket_ebit_conversion(SOFTWARE)
    assert bc["conversion"] == pytest.approx(0.8) and len(bc["members"]) == 4


def test_ebitda_that_does_not_cover_depreciation_is_not_priced_on_a_capital_light_basket():
    v, rec = da._ebitda_on_basket_basis(SOFTWARE, 8.24e9, -0.52e9, "NTM consensus")
    assert v is None and rec["subject_conversion"] < 0 and rec["basket_conversion"] == pytest.approx(0.8)


def test_low_conversion_ebitda_is_restated_to_ebit_on_the_basket_basis():
    v, rec = da._ebitda_on_basket_basis(SOFTWARE, 2.468e9, 0.20e9, "trailing")
    assert v == pytest.approx(0.20e9 / 0.8) and rec["restated_ebitda"] == pytest.approx(v)


def test_ebitda_on_the_basket_basis_is_untouched():
    assert da._ebitda_on_basket_basis(SOFTWARE, 1.0e9, 0.45e9, "trailing") == (1.0e9, None)   # 0.45 >= 0.5 x 0.8


def test_no_measure_when_the_two_multiples_come_from_different_baskets():
    p = SOFTWARE["_comp_basis"]
    mixed = {"_comp_basis": {"ev_ebitda": p["ev_ebitda"], "ev_ebit": {**p["ev_ebit"], "key": "Other"}}}
    assert da._ebitda_on_basket_basis(mixed, 8.0e9, -1.0e9, "trailing") == (8.0e9, None)


@pytest.mark.parametrize("flag", ["off", "on"])
def test_crwv_ev_ebitda_no_longer_prices_gpu_depreciation_as_profit(flag):
    """CRWV's EV/EBITDA read 463.10 per share (9.7x spot) on the software basket's forward multiple."""
    e = _replay("CRWV", flag)["entry"]
    mv = (e.get("base") or {}).get("method_values") or {}
    assert not (mv.get("EV/EBITDA") or 0) > 100
    assert any("converts" in f and "EBITDA" in f for f in _flags(e))


# ── Item 2 (gap 11): a delisted listing is refused, with the reason stated ──────────────────────────────────

WBA_LAST_TRADE = 1756411200          # FMP quote timestamp for WBA, 2025-08-28 (taken private)


def test_listing_refused_when_the_provider_says_it_no_longer_trades():
    r = da._listing_inactive("2026-12-04", WBA_LAST_TRADE, [], False)
    assert r and "no longer actively trading" in r and "2025-08-28" in r


def test_listing_refused_on_a_stale_last_trade_alone():
    r = da._listing_inactive("2026-12-04", WBA_LAST_TRADE, None, None)
    assert r and "463 days" in r


def test_a_close_in_the_week_wins_over_every_other_field():
    assert da._listing_inactive("2026-12-04", WBA_LAST_TRADE, [object()], False) is None


def test_a_recent_trade_is_a_listing():
    assert da._listing_inactive("2026-12-04", 1796418001, [], True) is None
    assert da._listing_inactive("2026-12-04", None, [], None) is None


def test_delisted_name_is_not_valued_and_the_report_says_why():
    """WBA-shaped synthetic run: statements and a last quote are served, there is no price history."""
    from unittest import mock
    from scripts import lossmaker_before_after as lba
    from src.memory import golden_capture as gc
    from src.tools import api as _api
    from src.utils.report_disclosures import data_limitations

    case = next(c for c in lba.cases() if c["ticker"] == "SYN_SAAS")
    t, px = "SYN_WBA", 11.98

    def fmp_get(path, params, api_key, **_k):
        if (params or {}).get("symbol") != t:
            return None
        return [{"symbol": t, "price": px, "marketCap": px * case["shares"], "timestamp": WBA_LAST_TRADE}]

    state = {"data": {"tickers": [t], "end_date": "2026-12-04", "sector": case["sector"],
                      "profile_names": {t: case["profile"]},
                      "macro_regime": {"risk_appetite": "neutral", "rate_direction": "neutral",
                                       "volatility_regime": "medium"}}, "metadata": {}}
    with gc.pinned_env(), \
            mock.patch.object(da, "search_line_items", lambda *a, **k: case["rows"]), \
            mock.patch.object(da, "get_prices", lambda *a, **k: []), \
            mock.patch.object(da, "get_analyst_estimates", lambda *a, **k: []), \
            mock.patch.object(da, "get_fx_rate", lambda *a, **k: 1.0), \
            mock.patch.object(da, "get_revenue_product_segmentation", lambda *a, **k: []), \
            mock.patch.object(da, "get_price_target_consensus", lambda *a, **k: None), \
            mock.patch("src.data.regional_comps.get_fmp_classification",
                       lambda *_a, **_k: {"is_actively_trading": False, "country": "US"}), \
            mock.patch.object(_api, "_fmp_get", fmp_get):
        out = da.run_dcf_agent(state)
    skip = (out["data"].get("dcf_skip_reasons") or {}).get(t)
    assert str(skip).startswith("not_listed:") and "2025-08-28" in skip
    assert not (out["data"].get("dcf_range") or {}).get(t)
    assert any("not actively trading" in ln for ln in data_limitations(out["data"], t))
