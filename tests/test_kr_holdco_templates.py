"""Korean chaebol holdco look-through templates (2026-12-02): the DART builder, the generated templates, the
shares_held pricing in holdco_sotp, and the look-through-only wiring. No network: every fetch is stubbed."""
from __future__ import annotations

import importlib.util
import inspect
import json
from datetime import date
from pathlib import Path

import pytest

from src.agents.analysis import holdco_sotp as h
from src.markets import korea

ROOT = Path(__file__).resolve().parents[1]
KR = ("028260.KS", "034730.KS", "003550.KS", "402340.KS")


from src.markets import korea_holdco_builder as B   # noqa: E402  (importable since 2026-12-02; the script is a CLI)


def test_the_cli_script_still_exposes_the_builder():
    spec = importlib.util.spec_from_file_location("build_kr_holdco_templates",
                                                  ROOT / "scripts" / "build_kr_holdco_templates.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    assert mod.build_one is B.build_one and callable(mod.main)


# ── builder: pure helpers ───────────────────────────────────────────────────
def test_num():
    assert B.num("1,234,567") == 1234567.0 and B.num("-") is None and B.num("") is None and B.num(None) is None
    assert B.num("51.70") == 51.7 and B.num(3) == 3.0


@pytest.mark.parametrize("raw,norm", [
    ("삼성전자㈜", "삼성전자"), ("(주)엘지화학", "LG화학"), (" SK이노베이션㈜  ", "SK이노베이션"),
    ("엘에스일렉트릭(주)(*1)", "엘에스일렉트릭"), ("삼성E&A(구 삼성엔지니어링)", "삼성E&A"),
    ("에스케이하이닉스㈜", "SK하이닉스"), ("㈜엠엑스로보틱스 (舊, ㈜에스엠코어)", "엠엑스로보틱스"),
])
def test_norm_name(raw, norm):
    assert B.norm_name(raw) == norm.upper()


def test_match_investee_registry_alias_and_miss():
    idx = B.listed_index({"005930": {"corp_name": "삼성전자"}, "066570": {"corp_name": "LG전자"},
                          "000660": {"corp_name": "SK하이닉스"}})
    assert B.match_investee("삼성전자㈜", idx) == ("005930", "registry name")
    assert B.match_investee("엘지전자(주)", idx) == ("066570", "registry name")
    assert B.match_investee(" 에스케이하이닉스㈜ ", idx) == ("000660", "registry name")
    assert B.match_investee("삼성생명보험㈜", idx) == ("032830", "alias")
    assert B.match_investee("에스케이위탁관리부동산투자회사", idx) == ("395400", "alias")
    code, why = B.match_investee("SK실트론(주)", idx)
    assert code is None and "registry" in why


def test_listed_index_drops_colliding_names():
    idx = B.listed_index({"111110": {"corp_name": "동명"}, "222220": {"corp_name": "동명㈜"}})
    assert "동명" not in idx


_INV = [
    {"rcept_no": "R1", "inv_prm": "SK이노베이션㈜", "invstmnt_purps": "경영참가", "trmend_blce_qy": "88,052,777",
     "trmend_blce_qota_rt": "51.70", "trmend_blce_acntbk_amount": "6,711,550,000,000", "stlm_dt": "2026-06-30"},
    {"rcept_no": "R1", "inv_prm": "SK실트론(주)", "invstmnt_purps": "경영참가", "trmend_blce_qy": "34,181,910",
     "trmend_blce_qota_rt": "51.00", "trmend_blce_acntbk_amount": "622,606,000,000", "stlm_dt": "2026-06-30"},
    {"rcept_no": "R1", "inv_prm": "VEPF VIII Co-Invest", "invstmnt_purps": "단순투자", "trmend_blce_qy": "-",
     "trmend_blce_qota_rt": "24", "trmend_blce_acntbk_amount": "101,000,000,000", "stlm_dt": "2026-06-30"},
    {"rcept_no": "R1", "inv_prm": "합계", "invstmnt_purps": "-", "trmend_blce_qy": "-", "trmend_blce_qota_rt": "-",
     "trmend_blce_acntbk_amount": "22,305,000,000,000", "stlm_dt": "2026-06-30"},
]


def test_parse_investments_drops_total_and_reads_share_counts():
    rows = B.parse_investments(_INV)
    assert [r["name"] for r in rows] == ["SK이노베이션㈜", "SK실트론(주)", "VEPF VIII Co-Invest"]
    assert rows[0]["shares"] == 88052777 and abs(rows[0]["pct"] - 0.517) < 1e-12 and rows[2]["shares"] is None


_BS = [  # SK Inc separate balance sheet, Q3 2026 (DART rcept_no 20261116001074), abridged
    {"rcept_no": "20261116001074", "sj_div": "BS", "account_id": "ifrs-full_CashAndCashEquivalents",
     "account_nm": "현금및현금성자산", "thstrm_amount": "40031000000"},
    {"rcept_no": "20261116001074", "sj_div": "BS", "account_id": "ifrs-full_ShorttermDepositsNotClassifiedAsCashEquivalents",
     "account_nm": "단기금융상품", "thstrm_amount": "241829000000"},
    {"rcept_no": "20261116001074", "sj_div": "BS", "account_id": "dart_CurrentLoansReceived",
     "account_nm": "단기차입금", "thstrm_amount": "1585000000000"},
    {"rcept_no": "20261116001074", "sj_div": "BS", "account_id": "ifrs-full_CurrentPortionOfLongtermBorrowings",
     "account_nm": "유동성장기부채", "thstrm_amount": "1697616000000"},
    {"rcept_no": "20261116001074", "sj_div": "BS", "account_id": "ifrs-full_LongtermBorrowings",
     "account_nm": "사채및장기차입금", "thstrm_amount": "5698711000000"},
    {"rcept_no": "20261116001074", "sj_div": "BS", "account_id": "ifrs-full_NoncurrentDerivativeFinancialLiabilities",
     "account_nm": "파생금융부채", "thstrm_amount": "163115000000"},
    {"rcept_no": "20261116001074", "sj_div": "BS", "account_id": "ifrs-full_Equity",
     "account_nm": "자본총계", "thstrm_amount": "17217182000000"},
    {"rcept_no": "20261116001074", "sj_div": "IS", "account_id": "x", "account_nm": "단기차입금", "thstrm_amount": "9"},
]


def test_net_debt_from_separate_bs():
    nd = B.net_debt_from_bs(_BS)
    assert nd["debt_total"] == 1585000000000 + 1697616000000 + 5698711000000
    assert nd["cash_total"] == 40031000000 + 241829000000
    assert nd["net_debt"] == 8699467000000 and nd["rcept_no"] == "20261116001074"
    assert not any("파생" in k for k in nd["debt"])                 # derivatives are not borrowings


def test_current_fvtpl_is_liquidity_noncurrent_is_not():
    rows = _BS + [
        {"rcept_no": "x", "sj_div": "BS", "account_nm": "당기손익-공정가치 측정 금융자산", "thstrm_amount": "201726847123",
         "account_id": "ifrs-full_CurrentFinancialAssetsAtFairValueThroughProfitOrLossMandatorilyMeasuredAtFairValue"},
        {"rcept_no": "x", "sj_div": "BS", "account_nm": "비유동 당기손익-공정가치 측정 금융자산", "thstrm_amount": "468654654813",
         "account_id": "ifrs-full_NoncurrentFinancialAssetsAtFairValueThroughProfitOrLoss"}]
    assert B.net_debt_from_bs(rows)["cash_total"] == 40031000000 + 241829000000 + 201726847123


def test_net_debt_refuses_a_statement_without_cash():
    assert B.net_debt_from_bs([r for r in _BS if "현금" not in r["account_nm"] and "금융상품" not in r["account_nm"]]) is None


def test_shares_outstanding_reads_the_total_row():
    rows = [{"se": "의결권있는 주식", "distb_stock_co": "54,541,888"}, {"se": "의결권없는 주식", "distb_stock_co": "564,348"},
            {"se": "합계", "distb_stock_co": "55,106,236"}]
    assert B.shares_outstanding(rows) == 55106236


def test_month_ends_and_close_lookup():
    me = B.month_ends(date(2026, 12, 1), 3)
    assert me == [date(2026, 9, 30), date(2026, 10, 31), date(2026, 11, 30)]
    s = {"2026-11-27": 100.0, "2026-11-30": 0.0}
    assert B.close_on_or_before(s, date(2026, 11, 30)) == 100.0          # zero is not a close
    assert B.close_on_or_before(s, date(2026, 12, 20)) is None            # beyond the lookback


def test_latest_on_or_before():
    assert B.latest_on_or_before({"2025-12-31": 1, "2026-06-30": 2}, date(2026, 5, 31)) == ("2025-12-31", 1)
    assert B.latest_on_or_before({"2026-06-30": 2}, date(2026, 5, 31)) == (None, None)


def test_nav_at_reports_unpriced_stakes():
    stakes = [{"listed": "A.KS", "shares": 10.0}, {"listed": "B.KS", "shares": 5.0}]
    nav, rows, missing = B.nav_at(stakes, lambda s: 100.0 if s == "A.KS" else None, net_debt=200.0)
    assert nav == 800.0 and missing == ["B.KS"] and len(rows) == 1


def test_discount_stats_needs_a_year_of_samples():
    assert B.discount_stats([{"discount": 0.5}] * 11) is None
    st = B.discount_stats([{"discount": d / 100} for d in range(30, 54)])
    assert st["n"] == 24 and abs(st["median"] - 0.415) < 1e-9 and st["min"] == 0.30 and st["max"] == 0.53


def test_scope_filter_excludes_a_different_nav_scope():
    shares = {"2023-12-31": 0.54, "2024-12-31": 0.39, "2026-06-30": 0.35}
    assert B.comparable_periods(shares, "2026-06-30") == {"2024-12-31", "2026-06-30"}
    assert abs(B.unlisted_book_share([{"book": 75.0}], [{"carrying_value": 25.0}]) - 0.25) < 1e-12


def test_summarise_unmarked():
    out = B.summarise_unmarked([{"name": "a", "carrying_value": 50e9}, {"name": "b", "carrying_value": 1e9},
                                {"name": "c", "carrying_value": 2e9}])
    assert out[0]["name"] == "a" and out[-1]["name"] == "2 other investees" and out[-1]["carrying_value"] == 3e9


def _built():
    stakes = [{"label": "SK Innovation (096770.KS)", "listed": "096770.KS", "shares": 88052777.0, "pct": 0.517,
               "dart_name": "SK이노베이션㈜", "how": "registry name"}]
    samples = [{"date": f"2026-{m:02d}-28", "discount": 0.40 + m / 100} for m in range(1, 13)]
    return B.build_template(
        ticker="034730.KS", name="SK Inc", as_of=date(2026, 12, 1),
        report={"rcept_no": "R1", "name": "half-year report", "period_end": "2026-06-30"},
        stakes=stakes, unmarked=[{"name": "SK실트론(주)", "stake_pct": 0.51, "carrying_value": 6.2e11, "reason": "unlisted"}],
        bs=B.net_debt_from_bs(_BS), bs_report={"name": "Q3 report", "period_end": "2026-09-30"},
        stats=B.discount_stats(samples), current={"date": "2026-12-01", "discount": 0.32}, samples=samples)


def test_build_template_shape():
    t = _built()
    assert t["status"] == "PROPOSED (owner to accept)" and t["currency"] == "KRW"
    assert t["holdco_discount"][0] == t["holdco_discount"][1] == round(t["discount_measurement"]["median"], 4)
    assert t["net_debt_override"]["value"] == 8699467000000 and t["net_debt_override"]["as_of"] == "2026-09-30"
    assert "20261116001074" in t["net_debt_override"]["source"]
    d = t["divisions"][0]
    assert d["basis"] == "market_stake" and d["shares_held"] == 88052777.0 and "R1" in d["source"]
    assert "bridge_equity_accounted_stakes" not in t                # owner rule (f): pure look-through
    assert t["unmarked"][0]["reason"] == "unlisted"


def test_write_templates_keeps_lf_and_layout(tmp_path):
    p = tmp_path / "t.json"
    p.write_bytes((json.dumps({"_doc": ["x"], "version": 11, "templates": {"A": {"name": "a"}}}, indent=2) + "\n").encode())
    B.write_templates([{"ticker": "034730.KS", "template": _built()}], p)
    raw = p.read_bytes()
    assert b"\r\n" not in raw and raw.endswith(b"}\n")
    doc = json.loads(raw)
    assert doc["version"] == 12 and set(doc["templates"]) == {"A", "034730.KS"}
    B.write_templates([{"ticker": "034730.KS", "template": _built()}], p)   # idempotent: the note is added once
    assert sum(1 for x in json.loads(p.read_bytes())["_doc"] if str(x).startswith("v12")) == 1


# ── the generated templates ─────────────────────────────────────────────────
#: Owner, 2026-12-02: Samsung C&T and LG Corp accepted; SK Inc and SK Square held in staging (discount window).
_ACCEPTED = {"028260.KS", "003550.KS"}


@pytest.mark.parametrize("t", KR)
def test_generated_template_is_sourced_and_proposed(t):
    tpl = h.template_for(t)
    want = "ACCEPTED (owner, 2026-12-02)" if t in _ACCEPTED else "PROPOSED (owner held 2026-12-02: discount window under review)"
    assert tpl and tpl["status"] == want and tpl["currency"] == "KRW"
    assert (tpl.get("stage") == "staging") is (t not in _ACCEPTED)            # held templates never price live
    assert not tpl.get("bridge_equity_accounted_stakes")
    m = tpl["discount_measurement"]
    _med = (m.get("owner_window") or {}).get("median", round(m["median"], 4))   # SK Square: owner 24-month window
    assert tpl["holdco_discount"] == [_med] * 2 and m["n"] >= 12
    assert 0.0 < m["median"] < 0.8 and m["p25"] <= m["median"] <= m["p75"]
    nd = tpl["net_debt_override"]
    assert isinstance(nd["value"], (int, float)) and nd["currency"] == "KRW" and nd["as_of"] and "rcept_no" in nd["source"]
    assert tpl["divisions"]
    for d in tpl["divisions"]:
        assert d["basis"] == "market_stake" and d["shares_held"] > 0 and d["listed"]
        assert "rcept_no" in d["source"] and d["status"] == ("ACCEPTED (owner, 2026-12-02)" if t in _ACCEPTED
                                                              else "PROPOSED (owner to accept)")
        assert all(b not in d for b in ("pe_range", "multiple_range"))   # no static multiples (owner rule e)
    assert isinstance(tpl["unmarked"], list) and tpl["unmarked_note"]


def test_sk_square_is_402340_and_holds_sk_hynix():
    tpl = h.template_for("402340.KS")
    assert tpl["name"] == "SK Square"
    assert any(d["listed"] == "000660.KS" for d in tpl["divisions"])


# ── holdco_sotp: shares_held pricing ────────────────────────────────────────
def _kr_tpl():
    return {"name": "KR holdco", "currency": "KRW", "holdco_discount": [0.4, 0.4],
            "net_debt_override": {"value": 100.0, "currency": "KRW"},
            "divisions": [{"name": "Sub", "basis": "market_stake", "listed": "000001.KS", "stake_pct": 0.5,
                           "shares_held": 10.0},
                          {"name": "US", "basis": "market_stake", "listed": "IONQ", "stake_pct": 0.004,
                           "shares_held": 2.0}]}


def _stub_prices(monkeypatch, prices):
    monkeypatch.setattr(h, "template_for", lambda t: _kr_tpl())
    monkeypatch.setattr(h, "_share_price", lambda listed, end: prices.get(listed))
    monkeypatch.setattr(h, "_market_value", lambda listed, end: pytest.fail("market cap must not be read"))
    monkeypatch.setattr(h, "_fx", lambda a, b: 1.0 if a == b else (1300.0 if (a, b) == ("USD", "KRW") else None))


def test_shares_held_is_priced_as_shares_times_close(monkeypatch):
    _stub_prices(monkeypatch, {"000001.KS": 1000.0, "IONQ": 30.0})
    res = h.look_through_value("X.KS", "2026-12-01", net_debt=100.0)
    assert res["complete"]
    by = {p["division"]: p for p in res["parts"]}
    assert by["Sub"]["gross_value"] == 10_000.0 and by["Sub"]["shares_held"] == 10.0 and by["Sub"]["share_price"] == 1000.0
    assert by["US"]["gross_value"] == 2 * 30.0 * 1300.0
    assert res["net_asset_value"] == pytest.approx((10_000.0 + 78_000.0 - 100.0) * 0.6)


def test_a_missing_price_declines_the_look_through(monkeypatch):
    _stub_prices(monkeypatch, {"000001.KS": 1000.0})
    res = h.look_through_value("X.KS", "2026-12-01")
    assert not res["complete"] and "no share price for IONQ" in res["skipped"][0]["reason"]
    assert h.value_per_share("X.KS", "2026-12-01", 10.0, to_currency="KRW") is None


def test_shares_pricing_kill_switch(monkeypatch):
    monkeypatch.setenv(h.SHARES_PRICING_ENV, "off")
    assert h.shares_pricing_enabled() is False and h._share_price("005930.KS", "2026-12-01") is None
    monkeypatch.setenv(h.SHARES_PRICING_ENV, "on")
    assert h.shares_pricing_enabled() is True


def test_golden_replay_pins_the_price_read_off():
    from src.memory.golden_capture import PINNED_ENV
    assert PINNED_ENV.get("HOLDCO_SHARES_HELD_PRICING") == "off"


def test_parent_net_debt_takes_the_dated_override(monkeypatch):
    monkeypatch.setattr(h, "template_for", lambda t: _kr_tpl())
    monkeypatch.setattr(h, "_net_debt_of", lambda *a: pytest.fail("override must win"))
    assert h.parent_net_debt("X.KS", "2026-12-01", 9e12, "KRW") == 100.0


def test_minority_claim_uses_the_filed_share_basis(monkeypatch):
    _stub_prices(monkeypatch, {"000001.KS": 1000.0, "IONQ": 30.0})
    import src.data.valuation_constants as vc
    monkeypatch.setattr(vc, "load", lambda: {})
    mi = h.listed_minority_at_market("X.KS", "2026-12-01", "KRW")
    # 50% held: the subsidiary is worth 10 x 1000 / 0.5 = 20,000, the outside half 10,000.
    assert mi["value"] == pytest.approx(10_000.0)


# ── wiring ──────────────────────────────────────────────────────────────────
def test_lookthrough_only_methods():
    for t in KR:
        assert korea.lookthrough_only_methods(t) == [
            {"name": "SOTP / NAV", "weight": 1.0, "anchor": True, "implementable": True}]
    assert korea.lookthrough_only_methods("005930.KS") is None


def test_lookthrough_priced_reads_the_leg_trace():
    lt = {"effective_weights": [{"method": "SOTP / NAV", "weight": 1.0}],
          "leg_inputs": {"SOTP / NAV": {"source": "look-through template"}}}
    proxy = {"effective_weights": [{"method": "SOTP / NAV", "weight": 1.0}], "leg_inputs": {"SOTP / NAV": {}}}
    unweighted = {"effective_weights": [{"method": "SOTP / NAV", "weight": 0.0}],
                  "leg_inputs": {"SOTP / NAV": {"source": "look-through template"}}}
    assert korea.lookthrough_priced(lt) and not korea.lookthrough_priced(proxy)
    assert not korea.lookthrough_priced(unweighted) and not korea.lookthrough_priced(None)


def test_dcf_agent_wiring_is_present():
    from src.agents.analysis import dcf_agent as da
    src = inspect.getsource(da)
    assert "_kr_holdco_verdict(ticker, _base_sr)" in src
    assert "lookthrough_only_methods as _kr_lt_only" in src
    assert 'isinstance(_tpl.get("net_debt_override"), dict)' in src


def test_holdcos_route_to_the_lookthrough_profile_with_routing_off():
    from src.data.industry_profile_map import _load, ticker_overrides
    scope = set(_load().get("routing_scope_tickers") or [])
    live = ticker_overrides()
    for t in KR:
        assert t in scope and live[t] == ("Financials", "Asian Holding Company (Look-Through)")


def test_sk_square_uses_the_owner_24_month_window():
    tpl = h.template_for("402340.KS")
    w = tpl["discount_measurement"]["owner_window"]
    assert w["window_months"] == 24 and tpl["holdco_discount"] == [w["median"]] * 2 and w["p25"] <= w["median"] <= w["p75"]


def test_held_templates_never_price_live(monkeypatch):
    monkeypatch.setenv(h.TICKERS_ENV, "034730.KS,402340.KS,028260.KS")
    monkeypatch.setenv(h.FLAG, "on")
    assert not h.enabled_for("034730.KS") and not h.enabled_for("402340.KS") and h.enabled_for("028260.KS")
