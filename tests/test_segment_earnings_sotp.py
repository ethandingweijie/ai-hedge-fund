"""Japan recommendations 1-3 (owner, 2026-12-02): the profit-based segment SOTP cross-check, the segment classifier's
keyword order and the revenue-less (profit-only) segment map. The trading-house profile (recommendation 4) is tested in
tests/test_trading_house_profile.py. No network."""
import json
from pathlib import Path

import pytest

from src.agents.analysis import dcf_agent
from src.agents.analysis import segment_earnings_sotp as ses
from src.tools import edinet_segments as es
from src.tools import segment_providers as sp

BN = 1e9


def _cell(v, n=6, basket="X"):
    return {"value": v, "peer_count": n, "members_used": [{"symbol": f"P{i}", "name": f"Peer {i}", "value": v}
                                                         for i in range(n)]}


def _peer_table(values):
    calls = []

    def peer(basket, field, exclude):
        calls.append((basket, field, exclude))
        v = values.get(basket)
        return _cell(v) if v is not None else None
    peer.calls = calls
    return peer


def _seg(local, name, profit, revenue=None):
    return {"name": name, "member": f"edinet:OperatingSegmentsAxis={local}", "profit": profit, "revenue": revenue}


SONY = {
    "segments": [
        _seg("GameAndNetworkServicesReportableSegmentMember", "Game and Network Services", 463.258 * BN, 4685.7 * BN),
        _seg("MusicReportableSegmentMember", "Music", 446.986 * BN, 2120.1 * BN),
        _seg("PicturesReportableSegmentMember", "Pictures", 104.872 * BN, 1499.3 * BN),
        _seg("EntertainmentTechnologyAndServicesReportableSegmentMember", "ET&S", 158.584 * BN, 2260.5 * BN),
        _seg("ImagingAndSensingSolutionsReportableSegmentMember", "I&SS", 357.318 * BN, 2151.5 * BN),
        _seg("OtherReportableSegmentsMember", "All other", -74.646 * BN, 89.1 * BN),
    ],
    "profit_basis": "reported", "reconciling_items": {"profit": -8.865 * BN}, "form": "有価証券報告書",
    "period_end": "2026-03-31", "doc_id": "S100YE2C",
}
SONY_MULTS = {"Segment: Video Games": 15.0, "Segment: Recorded Music": 20.0, "Segment: Film & TV Content": 12.0,
              "Segment: Consumer Electronics": 8.0, "Segment: Image Sensors & Semiconductors": 14.0}


class TestOperatingProfitSotp:
    def _build(self, **kw):
        args = dict(shares=6.0e9, net_debt=1000 * BN, minority_interest=50 * BN, currency="JPY",
                    intrinsic_value=4000.0, peer=_peer_table(SONY_MULTS))
        args.update(kw)
        return ses.build(SONY, "6758.T", **args)

    def test_each_segment_on_its_own_profit_and_basket_median(self):
        xc = self._build()
        rows = {r["name"]: r for r in xc["rows"]}
        assert rows["Music"]["multiple"] == 20.0
        assert rows["Music"]["value"] == pytest.approx(446.986 * BN * 20.0)
        assert "median of 6 [Segment: Recorded Music]" in rows["Music"]["rationale"]
        assert rows["All other"]["value"] == 0.0 and "loss-making" in rows["All other"]["rationale"]
        assert xc["cross_check"] is True and xc["weight"] == 0.0
        assert {d["basket"] for d in xc["derivation"]} == set(SONY_MULTS)

    def test_bridge_corporate_line_net_debt_minorities(self):
        xc = self._build()
        priced = [r for r in xc["rows"] if r["value"] > 0]
        blended = sum(r["value"] for r in priced) / sum(r["ebit"] for r in priced)
        corporate = -8.865 * BN * blended
        assert xc["adjustments"][0]["amount"] == pytest.approx(corporate)
        expected = xc["segment_value"] + corporate - 1000 * BN - 50 * BN
        assert xc["final"] == pytest.approx(expected)
        assert xc["per_share"] == pytest.approx(expected / 6.0e9)
        assert xc["vs_intrinsic_value"] == pytest.approx(xc["per_share"] / 4000.0 - 1)
        assert "not in the valuation" in xc["sentence"]

    def test_the_valued_company_is_excluded_from_every_basket(self):
        peer = _peer_table(SONY_MULTS)
        self._build(peer=peer)
        assert peer.calls and all(c[2] == "6758.T" for c in peer.calls)

    def test_a_basket_below_its_floor_leaves_the_row_unpriced_and_no_total(self):
        xc = self._build(peer=_peer_table({k: v for k, v in SONY_MULTS.items() if "Music" not in k}))
        music = next(r for r in xc["rows"] if r["name"] == "Music")
        assert music["multiple"] is None and "unpriced" in music["rationale"]
        assert xc["final"] is None and xc["per_share"] is None and not xc["complete"]
        assert any("unpriced: Music" in f for f in xc["flags"])

    def test_a_ticker_outside_the_table_gets_nothing(self):
        assert ses.build(SONY, "AAPL", shares=1.0, net_debt=0.0, peer=_peer_table(SONY_MULTS)) is None

    def test_a_spread_central_cost_is_not_counted_again(self):
        """Hitachi's segment profit was put on an operating basis by spreading the central cost."""
        fn = dict(SONY, profit_basis="derived_from_reported_less_central")
        xc = ses.build(fn, "6758.T", shares=6.0e9, net_debt=0.0, peer=_peer_table(SONY_MULTS))
        assert not [a for a in xc["adjustments"] if a["label"].startswith("Corporate")]


TOYOTA = {
    "segments": [
        _seg("AutomotiveReportableSegmentMember", "Automotive", 2777.0 * BN, 45417.7 * BN),
        _seg("FinancialServicesReportableSegmentMember", "Financial Services", 851.7 * BN, 4857.1 * BN),
        _seg("OtherReportableSegmentsMember", "All other", 132.1 * BN, 1651.4 * BN),
    ],
    "profit_basis": "reported", "reconciling_items": {"profit": 5.366 * BN},
    "equity_method_investments": 5342.5 * BN, "period_end": "2026-03-31",
}


class TestCaptiveFinance:
    def test_without_an_accepted_input_the_captive_is_unpriced_and_no_total(self):
        xc = ses.build(TOYOTA, "7203.T", shares=13.0e9, net_debt=30000 * BN, currency="JPY",
                       peer=_peer_table({"Segment: Automakers": 9.0}), captive=lambda t: None,
                       cost_of_equity=0.09, growth=0.01)
        fs = next(r for r in xc["rows"] if r["name"] == "Financial Services")
        assert fs["multiple"] is None and "owner-accepted input" in fs["rationale"]
        assert xc["final"] is None
        assert any("NOT added" in f for f in xc["flags"])          # equity-method stakes, D2

    def test_justified_ptbv_on_the_accepted_book_and_the_industrial_net_debt(self):
        inp = {"tangible_equity": 5000 * BN, "net_debt": 25000 * BN, "source": "test", "as_of": "2026-03-31"}
        xc = ses.build(TOYOTA, "7203.T", shares=13.0e9, net_debt=30000 * BN, currency="JPY",
                       peer=_peer_table({"Segment: Automakers": 9.0}), captive=lambda t: inp,
                       cost_of_equity=0.09, growth=0.01)
        rote = 851.7 * BN * (1 - 0.2974) / (5000 * BN)
        ptbv = (rote - 0.01) / (0.09 - 0.01)
        fs = next(r for r in xc["rows"] if r["name"] == "Financial Services")
        assert fs["multiple"] == pytest.approx(round(ptbv, 2))
        assert fs["value"] == pytest.approx(ptbv * 5000 * BN)
        industrial = xc["segment_value"] + sum(a["amount"] for a in xc["adjustments"]
                                               if a["label"].startswith("Corporate"))
        assert xc["final"] == pytest.approx(industrial - (30000 - 25000) * BN + ptbv * 5000 * BN)

    def test_captive_input_reads_only_accepted_entries(self, tmp_path):
        p = tmp_path / "c.json"
        p.write_text(json.dumps({"entries": {
            "7203.T": {"status": "missing", "tangible_equity": 1.0, "net_debt": 1.0},
            "7267.T": {"status": "accepted", "tangible_equity": 2.0, "net_debt": 1.0}}}), encoding="utf-8")
        assert ses.captive_input("7203.T", p) is None
        assert ses.captive_input("7267.T", p)["tangible_equity"] == 2.0

    def test_the_shipped_input_file_both_accepted_and_sourced(self):
        doc = json.loads(ses._CAPTIVE_INPUTS_PATH.read_text(encoding="utf-8"))
        assert set(doc["entries"]) == {"7203.T", "7267.T"}
        # Toyota (owner accepted 2026-12-02): the FY2026 Financial Summary's financial-services balance sheet
        ty = doc["entries"]["7203.T"]
        assert ty["status"] == "accepted" and ty["source_url"].startswith("https://") and ty["where"]
        c = ty["components_millions"]
        assert ty["tangible_equity"] == (c["total_assets"] - c["total_liabilities"]) * 10**6
        assert ty["net_debt"] == (c["short_term_and_current_portion_of_long_term_debt"] + c["long_term_debt"]
                                  - c["cash_and_cash_equivalents"]) * 10**6
        assert ses.captive_input("7203.T")["tangible_equity"] == ty["tangible_equity"]
        # Honda (owner accepted 2026-12-02): AHFC 10-K grossed up to the segment by asset share
        hm = doc["entries"]["7267.T"]
        assert hm["status"] == "accepted" and hm["ahfc_source_url"].startswith("https://www.sec.gov/")
        a, fx = hm["ahfc_components_usd_millions"], hm["fx_usdjpy_2026_03_31"]
        cov = a["total_assets"] * 10**6 * fx / (hm["segment_assets_millions"] * 10**6)
        assert hm["tangible_equity"] == pytest.approx(a["stockholders_equity_attributable"] * 10**6 * fx / cov, rel=1e-3)
        assert hm["net_debt"] == pytest.approx((a["total_debt"] - a["cash_and_cash_equivalents"]) * 10**6 * fx / cov,
                                               rel=1e-3)
        assert ses.captive_input("7267.T")["net_debt"] == hm["net_debt"]

    def test_the_arm_is_discounted_at_the_parents_cost_of_equity(self):
        inp = {"tangible_equity": 5000 * BN, "net_debt": 25000 * BN, "source": "test", "as_of": "2026-03-31"}
        xc = ses.build(TOYOTA, "7203.T", shares=13.0e9, net_debt=30000 * BN, currency="JPY",
                       peer=_peer_table({"Segment: Automakers": 9.0}), captive=lambda t: inp,
                       cost_of_equity=0.0812, growth=0.01)
        fs = next(r for r in xc["rows"] if r["name"] == "Financial Services")
        d = next(x for x in xc["derivation"] if x["field"] == ses.P_TBV)
        assert d["coe"] == 0.0812 and "parent" in d["coe_basis"]
        assert "the parent's firm CAPM cost of equity" in fs["rationale"]

    def test_the_engine_passes_the_parents_firm_cost_of_equity(self):
        src = Path(dcf_agent.__file__).read_text(encoding="utf-8")
        call = src[src.index("_seg_xc = _ses.build("):]
        call = call[:call.index("intrinsic_value=")]
        assert 'cost_of_equity=most_recent.get("_firm_cost_of_equity")' in call


ITOCHU = {
    "segments": [
        _seg("FoodReportableSegmentMember", "Food", 92.083 * BN, 5134.2 * BN),
        _seg("MachineryReportableSegmentMember", "Machinery", 155.616 * BN, 1500.6 * BN),
        _seg("The8thReportableSegmentMember", "The 8th", 45.010 * BN, 518.1 * BN),
    ],
    "profit_basis": "net_income_attributable", "reconciling_items": {"profit": 197.615 * BN},
}


HONDA = {
    "segments": [
        _seg("MotorcycleBusinessReportableSegmentMember", "Motorcycle Business", 731.926 * BN, 4018.837 * BN),
        _seg("AutomobileBusinessReportableSegmentMember", "Automobile Business", -1411.140 * BN, 13863.362 * BN),
        _seg("FinancialServicesBusinessReportableSegmentMember", "Financial Services Business", 275.532 * BN,
             3529.484 * BN),
        _seg("PowerProductAndOtherBusinessesReportableSegmentMember", "Power Products and Other Businesses",
             -10.664 * BN, 384.927 * BN),
    ],
    "profit_basis": "reported", "reconciling_items": {"profit": 0.0}, "period_end": "2026-03-31",
}


def test_loss_making_segments_are_carried_at_zero_never_negative():
    """Honda FY2026/3 (決算短信 p.12): Automobile business an operating loss of 1,411,140m -- a zero row."""
    inp = {"tangible_equity": 3000 * BN, "net_debt": 12000 * BN, "source": "test", "as_of": "2026-03-31"}
    peer = _peer_table({"Segment: Motorcycles & Power Products": 15.0, "Segment: Automakers": 6.0})
    xc = ses.build(HONDA, "7267.T", shares=4.6e9, net_debt=9000 * BN, currency="JPY", peer=peer,
                   captive=lambda t: inp, cost_of_equity=0.09, growth=0.01)
    rows = {r["name"]: r for r in xc["rows"]}
    auto = rows["Automobile Business"]
    assert auto["value"] == 0.0 and auto["multiple"] is None and "loss-making" in auto["rationale"]
    assert rows["Power Products and Other Businesses"]["value"] == 0.0
    assert all(r["value"] >= 0.0 for r in xc["rows"])
    assert xc["segment_value"] == pytest.approx(731.926 * BN * 15.0)      # the loss is not deducted
    assert ("Segment: Automakers", ses.EV_EBIT, "7267.T") not in peer.calls  # a loss row never asks for a multiple
    assert xc["complete"] and xc["final"] == pytest.approx(
        731.926 * BN * 15.0 - (9000 - 12000) * BN + rows["Financial Services Business"]["value"])


def test_segment_baskets_trim_the_extreme_constituent(monkeypatch):
    """Recorded Music on Sony's EV basis (2026-12-02): HYBE 109.2x and Avex 1.3x around a 16.1x median. The plain
    MAD fence (3 scaled MADs = 21x) kept both; inside a segment basket the fence is capped at 3x the median."""
    from src.data import regional_comps as rc
    music = {"UMG.AS": 16.1, "WMG": 17.6, "352820.KS": 109.2, "035900.KQ": 7.5, "041510.KQ": 17.8,
             "122870.KQ": 8.1, "7860.T": 1.3}
    kept, trimmed = rc.robust_trim("ev_ebit", list(music.items()))
    assert trimmed == []                                                # the shared screen alone keeps HYBE
    kept, trimmed = rc.robust_trim("ev_ebit", list(music.items()), max_ratio=rc.SEGMENT_TRIM_MAX_RATIO)
    assert sorted(s for s, _ in trimmed) == ["352820.KS", "7860.T"]
    rows = [{"symbol": s, "name": s, "market_cap": 1e12, "computed_at": None,
             "metrics_json": json.dumps({"ev_ebit": {"value": v, "in_band": True}})} for s, v in music.items()]
    monkeypatch.setattr(rc, "_ensure_table", lambda: None)
    monkeypatch.setattr(rc._db, "query", lambda sql, params=None: rows)
    cell = rc.basket_multiples(rc.CROSS_MARKET_EXCHANGE, rc.SEGMENT_BASKETS["Segment: Recorded Music"],
                               "Segment: Recorded Music")["ev_ebit"]
    assert {m["symbol"] for m in cell["members_used"]} == {"UMG.AS", "WMG", "035900.KQ", "041510.KQ", "122870.KQ"}
    assert {m["symbol"] for m in cell["members_trimmed"]} == {"352820.KS", "7860.T"}
    assert cell["value"] == pytest.approx(16.1)
    # a basket outside the segment set keeps the plain screen (no value moves elsewhere)
    other = rc.basket_multiples(rc.CROSS_MARKET_EXCHANGE, tuple(music), "Some Other Basket")["ev_ebit"]
    assert "members_trimmed" not in other and other["peer_count"] == 7


def test_the_trim_cap_never_cuts_inside_the_2x_floor():
    from src.data import regional_comps as rc
    pairs = [("A", 10.0), ("B", 11.0), ("C", 9.0), ("D", 19.0), ("E", 5.2), ("F", 10.5)]
    assert rc.robust_trim("pe", pairs, max_ratio=1.5)[1] == []


def test_trading_house_pe_basis_has_no_net_debt_bridge():
    xc = ses.build(ITOCHU, "8001.T", shares=1.5e9, net_debt=3000 * BN, minority_interest=100 * BN,
                   peer=_peer_table({"Segment: Food & Agri": 15.0, "Segment: Machinery & Mobility": 11.0,
                                     "Segment: Consumer & Retail": 18.0}))
    seg_value = 92.083 * BN * 15 + 155.616 * BN * 11 + 45.010 * BN * 18
    blended = seg_value / ((92.083 + 155.616 + 45.010) * BN)
    assert xc["segment_value"] == pytest.approx(seg_value)
    assert xc["final"] == pytest.approx(seg_value + 197.615 * BN * blended)      # no net debt, no minorities
    assert xc["earnings_label"] == "Net income" and xc["net_cash"] == 0.0
    assert all(r["method"] == "P/E" for r in xc["rows"])


def test_every_segment_basket_is_a_named_cross_market_basket():
    from src.data import regional_comps as rc
    for t, table in ses.SEGMENT_BASKETS.items():
        for local, (basket, basis) in table.items():
            if basis in (ses.EV_EBIT, ses.P_E):
                spec = rc.CROSS_MARKET_BASKETS[basket]
                assert spec["markets"] == () and len(spec["symbols"]) >= 6, basket
                assert rc.BASKET_FLOORS[basket] == 4


def test_flag_line_names_every_multiple():
    xc = ses.build(SONY, "6758.T", shares=6.0e9, net_debt=0.0, currency="JPY", intrinsic_value=4000.0,
                   peer=_peer_table(SONY_MULTS))
    line = ses.flag_line(xc)
    assert "not in the blend" in line and "Music EV/EBIT 20.0x" in line and "vs IV" in line


# ── 2. segment classifier keyword order ─────────────────────────────────────

@pytest.mark.parametrize("name,expected", [
    ("Financial Services", "financial"), ("Financial services business", "financial"),
    ("Finance, Leasing and Real Estate Business", "financial"),
    ("Game and Network Services", "services"), ("FinTech and Business Services", "services"),
    ("Automotive", "auto"), ("Insurance", "financial"),
])
def test_financial_wins_over_services(name, expected):
    assert dcf_agent._classify_segment(name)[0] == expected


def test_toyota_financial_services_is_no_longer_priced_as_services():
    parts = dcf_agent._sotp_parts({"Automotive": 45417.7e9, "Financial Services": 4857.1e9, "All other": 1651.4e9})
    fs = next(p for p in parts if p["segment"] == "Financial Services")
    assert fs["type"] == "financial" and fs["multiple"] == 3.0       # default tier, was 6.0 (services)


# ── 3. revenue-less map (Mitsubishi Corp.) ──────────────────────────────────

HEADER = ["要素ID", "項目名", "コンテキストID", "相対年度", "連結・個別", "期間・時点", "ユニットID", "単位", "値"]


def _row(el, ctx, value, unit="JPY"):
    return [el, "", ctx, "当期", "その他", "期間", unit, "円", str(value)]


def _mitsubishi_rows(cons_ni=800460):
    rows = []
    for m, (gp, ni) in {"MobilityReportableSegmentMember": (170999, 57609),
                        "FoodIndustryReportableSegmentMember": (297344, 83257),
                        "MineralResourcesReportableSegmentMember": (175226, 204523)}.items():
        c = f"CurrentYearDuration_jpcrp030000-asr_E02529-000{m}"
        rows += [_row("jpigp_cor:GrossProfitIFRS", c, gp * 10**6),
                 _row("jpigp_cor:ProfitLossAttributableToOwnersOfParentIFRS", c, ni * 10**6)]
    rows += [_row("jpigp_cor:ProfitLossAttributableToOwnersOfParentIFRS",
                  "CurrentYearDuration_ReconcilingItemsMember", -3454 * 10**6),
             _row("jpigp_cor:ProfitLossAttributableToOwnersOfParentIFRS", "CurrentYearDuration", cons_ni * 10**6 * 345389 // 800460)]
    return rows


def _facts(rows):
    return es.facts_from_rows([HEADER] + rows)


class TestProfitOnlyMap:
    def test_rejected_for_revenue_consumers(self):
        out, why = es.build_segment_map(_facts(_mitsubishi_rows()))
        assert out is None and "reported missing" in why

    def test_accepted_for_the_pe_sotp_with_a_profit_reconciliation(self):
        out, why = es.build_segment_map(_facts(_mitsubishi_rows()), profit_only_ok=True)
        assert why == "", why
        assert out["revenue_disclosed"] is False and out["consolidated_revenue"] is None
        assert abs(out["profit_sum_vs_consolidated"] - 1) <= 0.05
        assert out["reconciling_items"]["profit"] == -3454e6
        assert all(s["revenue"] is None for s in out["segments"])

    def test_profit_that_does_not_reconcile_is_rejected(self):
        out, why = es.build_segment_map(_facts(_mitsubishi_rows(cons_ni=600000)), profit_only_ok=True)
        assert out is None and "does not reconcile" in why

    def test_a_partial_revenue_note_stays_rejected(self):
        pre = "CurrentYearDuration_jpcrp030000-asr_E02529-000"
        rows = _mitsubishi_rows() + [
            _row("jpigp_cor:Revenue2IFRS", pre + "MobilityReportableSegmentMember", 1000 * 10**6),
            _row("jpigp_cor:Revenue2IFRS", pre + "FoodIndustryReportableSegmentMember", 1000 * 10**6),
            _row("jpigp_cor:Revenue2IFRS", "CurrentYearDuration_ReconcilingItemsMember", 0)]
        out, why = es.build_segment_map(_facts(rows), profit_only_ok=True)
        assert out is None and "1 of 3 segments" in why and "reported missing" in why

    def test_the_registry_passes_the_flag_to_edinet_only(self, monkeypatch):
        monkeypatch.setenv("EDINET_SEGMENTS", "on")
        seen = {}

        def fake(ticker, end_date, **kw):
            seen.update(kw)
            return None
        monkeypatch.setattr(es, "get_segment_footnote", fake)
        sp.get_segment_footnote("8058.T", "2026-12-01", profit_only_ok=True)
        assert seen == {"profit_only_ok": True}
        seen.clear()
        sp.get_segment_footnote("8058.T", "2026-12-01")
        assert seen == {"profit_only_ok": False}


def test_golden_replay_pins_the_cross_check_off():
    from src.memory import golden_capture as gc
    assert gc.PINNED_ENV["SEGMENT_EARNINGS_SOTP"] == "off"


def test_the_cross_check_renders_in_the_pdf_even_without_a_total():
    from reportlab.lib.styles import ParagraphStyle, getSampleStyleSheet
    from src.utils import pdf_report as pr
    s = getSampleStyleSheet()
    s.add(ParagraphStyle("RptLabel", parent=s["Normal"], fontSize=8))
    s.add(ParagraphStyle("RptBody", parent=s["Normal"], fontSize=8))
    xc = ses.build(TOYOTA, "7203.T", shares=13.0e9, net_debt=0.0, currency="JPY",
                   peer=_peer_table({"Segment: Automakers": 9.0}), captive=lambda t: None)
    flow = pr._analyst_sotp_block_pdf({"sotp_crosscheck": xc}, s, 400.0, cross_check=True)
    assert flow and "cross-check, not in the valuation" in flow[0].text
    assert pr._analyst_sotp_block_pdf({}, s, 400.0, cross_check=True) == []
