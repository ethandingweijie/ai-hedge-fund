"""Bank fixes (owner, 2026-12-15): A-share declared dividends, one market cost of equity per CN / JP financial,
Residual Income on the GGM's sustainable return, an A-share bank's own 3-year median RoTE, East Money on the A-share
broker cohort."""
import pytest

from src.agents.analysis import dcf_agent as d


def test_cn_and_jp_financials_take_their_market_cost_of_equity(monkeypatch):
    monkeypatch.setenv("BANK_MARKET_COE", "beta1")
    cn = d._bank_market_coe("601398.SS")
    assert cn["market"] == "CN" and cn["beta"] == 1.0 and cn["coe"] == pytest.approx(cn["rf"] + cn["erp"])
    assert d._bank_market_coe("8306.T")["market"] == "JP"
    assert d._bank_market_coe("JPM") is None and d._bank_market_coe("D05.SI") is None
    monkeypatch.setenv("BANK_MARKET_COE", "off")
    assert d._bank_market_coe("601398.SS") is None


def _bank_row(**kw):
    base = {"net_income": 9.0, "total_equity": 100.0, "goodwill": 0.0, "intangible_assets": 0.0,
            "book_value_per_share": 10.0, "dividends_per_share": 0.3, "earnings_per_share": 0.9}
    return {**base, **kw}


def test_one_cost_of_equity_research_and_broker_do_not_replace_it(monkeypatch):
    monkeypatch.setenv("BANK_MARKET_COE", "beta1")
    mr = _bank_row(_bank_coe_research=0.10)
    a = d._bank_ggm_assumptions("601398.SS", "EM Bank", mr)
    assert a["coe"] == pytest.approx(d._bank_market_coe("601398.SS")["coe"])
    assert any("research CoE 10.0% not used" in p for p in a["provenance"])


def test_a_share_bank_sustainable_return_is_its_own_three_year_median(monkeypatch):
    monkeypatch.setenv("BANK_MARKET_COE", "beta1")
    rows = [_bank_row(net_income=n) for n in (7.0, 6.5, 6.0)]
    own = d._rote_median(rows)
    assert own["value"] == pytest.approx(0.065)
    mr = _bank_row(net_income=6.0, _rote_3y_median=own)
    a = d._bank_ggm_assumptions("600000.SS", "EM Bank", mr)
    assert a["roe"] == pytest.approx(0.065) and "own 3-year median RoTE" in a["provenance"][0]
    # outside A-shares the old midpoint stands
    b = d._bank_ggm_assumptions("00939.HK", "EM Bank", _bank_row(net_income=6.0, _rote_3y_median=own))
    assert "midpoint" in b["provenance"][0]
    assert d._rote_median(rows[:1]) is None


def test_residual_income_shares_the_ggm_cost_of_equity_and_return(monkeypatch):
    monkeypatch.setenv("BANK_MARKET_COE", "beta1")
    traces = []
    monkeypatch.setattr(d, "_leg_trace", lambda **kw: traces.append(kw))
    own = {"value": 0.065, "values": [0.07, 0.065, 0.06]}
    mr = _bank_row(net_income=6.0, _rote_3y_median=own)
    v = d._compute_residual_income_2stage(mr, shares=10.0, profile_name="EM Bank", ticker="600000.SS")
    t = traces[-1]
    assert t["cost_of_equity"] == pytest.approx(d._bank_market_coe("600000.SS")["coe"])
    assert t["target_roe"] == pytest.approx(0.065)
    # earning below... the fade target is the bank's own record, not the profile's 10.5%
    assert t["target_roe"] < d._BANK_PROFILE_CALIBRATION["EM Bank"]["target_roe"]
    assert v is not None


def test_declared_dividends_in_the_twelve_months_to_the_valuation_date(monkeypatch):
    import src.data.regional_comps as rc
    rows = [{"date": "2026-07-16", "dividend": 0.42}, {"date": "2025-07-16", "dividend": 0.41},
            {"date": "2024-07-18", "dividend": 0.321}]
    monkeypatch.setattr(rc, "_fmp_get", lambda url, params, api_key=None: rows)
    got = d._declared_dps_ttm("600000.SS", "2026-12-14")
    assert got["dps"] == pytest.approx(0.42) and got["n"] == 1
    assert d._declared_dps_ttm("600000.SS", "2026-07-15")["dps"] == pytest.approx(0.41)
    monkeypatch.setattr(rc, "_fmp_get", lambda url, params, api_key=None: None)
    assert d._declared_dps_ttm("600000.SS", "2026-12-14") is None


def test_east_money_on_the_a_share_broker_cohort():
    tok = d._CALIBRATION_MARKET.set("CN")
    try:
        cfg = d._bank_profile_calibration("Brokerage")
    finally:
        d._CALIBRATION_MARKET.reset(tok)
    assert (cfg["p_tbv"], cfg["pe"]) == (0.91, 12.6)
    assert d._bank_profile_calibration("Brokerage")["pe"] == 18.0          # US brokers unchanged
