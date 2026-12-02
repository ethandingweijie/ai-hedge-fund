"""EDINET segment provider for Tokyo listings (src/tools/edinet_segments.py) and its registry route.

Fixtures are built in-test in the exact shape EDINET API v2 serves: a type=5 zip holding a UTF-16, tab-separated
XBRL-to-CSV file, and a type=1 zip holding the filer's label linkbases. Figures are taken from the FY2026/3
有価証券報告書 of Sony (S100YE2C), Hitachi (S100YGBO), ITOCHU (S100YA6H), Mitsubishi Corp. (S100YB25), Toyota
(S100Y8NY) and Marubeni (S100YAY4), trimmed. No test touches the network.
"""
import io
import zipfile

import pytest

from src.tools import edinet_segments as es
from src.tools import segment_providers as sp

HEADER = ["要素ID", "項目名", "コンテキストID", "相対年度", "連結・個別", "期間・時点", "ユニットID", "単位", "値"]
CY = "CurrentYearDuration"
CI = "CurrentYearInstant"


def _ctx(base, member=None, code="E01777-000"):
    if member is None:
        return base
    if member.startswith("std:"):
        return f"{base}_{member[4:]}"
    return f"{base}_jpcrp030000-asr_{code}{member}"


def _row(el, ctx, value, unit="JPY"):
    return [el, "", ctx, "当期", "その他", "期間", unit, "円", str(value)]


def _csv_zip(rows, name="XBRL_TO_CSV/jpcrp030000-asr-001_E01777-000_2026-03-31_01_2026-06-18.csv"):
    text = "\n".join("\t".join(r) for r in [HEADER] + rows)
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as z:
        z.writestr("XBRL_TO_CSV/jpaud-aai-cc-001_E01777-000_2026-03-31_01_2026-06-18.csv",
                   "\t".join(HEADER).encode("utf-16"))
        z.writestr(name, text.encode("utf-16"))
    return buf.getvalue()


def _facts(rows):
    return es.facts_from_rows([HEADER] + rows)


def _sony_rows(code="E01777-000"):
    segs = {"GameAndNetworkServicesReportableSegmentMember": (4570053, 115598, 4685651, 463258),
            "MusicReportableSegmentMember": (2090534, 29576, 2120110, 446986),
            "ImagingAndSensingSolutionsReportableSegmentMember": (2059020, 92513, 2151533, 357318),
            "std:OtherReportableSegmentsMember": (74564, 14508, 89072, -74646)}
    rows = []
    for m, (ext, inter, tot, op) in segs.items():
        c = _ctx(CY, m, code)
        rows += [_row("jpigp_cor:SalesToExternalCustomersIFRS", c, ext * 10**6),
                 _row("jpigp_cor:IntersegmentSalesIFRS", c, inter * 10**6),
                 _row("jpigp_cor:NetSalesIFRS", c, tot * 10**6),
                 _row("jpigp_cor:OperatingProfitLossIFRS", c, op * 10**6)]
    rows += [_row("jpigp_cor:NetSalesIFRS", _ctx(CY, "std:ReconcilingItemsMember"), -252187 * 10**6),
             _row("jpigp_cor:OperatingProfitLossIFRS", _ctx(CY, "std:ReportableSegmentsMember"), 1267562 * 10**6),
             _row("jpigp_cor:NetSalesIFRS", CY, 8794179 * 10**6),
             # a multi-dimensional context must never be read as a segment
             _row("jpigp_cor:NetSalesIFRS", f"{CY}_NonConsolidatedMember_jpcrp030000-asr_{code}MusicReportableSegmentMember",
                  1),
             # nil
             _row("jpigp_cor:OperatingProfitLossIFRS", _ctx(CY, "std:ReconcilingItemsMember"), "－")]
    return rows


class TestParser:
    def test_operating_profit_map_from_the_note(self):
        out, why = es.build_segment_map(_facts(_sony_rows()))
        assert why == ""
        names = [s["name"] for s in out["segments"]]
        assert names == ["Game and Network Services", "Music", "Imaging and Sensing Solutions", "All other"]
        game = out["segments"][0]
        assert game["revenue"] == 4685651e6                  # the note's segment revenue, raw yen
        assert game["revenue_external"] == 4570053e6 and game["revenue_intersegment"] == 115598e6
        assert game["profit"] == 463258e6
        assert out["profit_is_operating_income"] is True and out["profit_label"] == "Operating profit"
        assert out["reported_currency"] == "JPY" and out["units_multiplier"] == 1.0
        assert out["consolidated_revenue"] == 8794179e6
        assert out["segment_axis"] == "business_line"
        assert out["segments"][-1]["is_other"] and out["segments"][-1]["name_ja"] == "その他"

    def test_filer_labels_name_the_segments(self):
        labels = {"MusicReportableSegmentMember": {"en": "Music", "ja": "音楽"},
                  "GameAndNetworkServicesReportableSegmentMember": {"en": "Game & Network Services", "ja": "G&NS"}}
        out, _ = es.build_segment_map(_facts(_sony_rows()), labels)
        assert out["segments"][0]["name"] == "Game & Network Services"
        assert out["segments"][1]["name_ja"] == "音楽"

    def test_currency_is_the_facts_unit_never_a_default(self):
        rows = [r[:6] + [""] + r[7:] for r in _sony_rows()]
        out, why = es.build_segment_map(_facts(rows))
        assert out is None and "currency" in why

    def test_external_revenue_reconciles_when_the_gross_sum_does_not(self):
        """Hitachi: segment revenue incl. inter-segment is 1.065x group revenue, the external sum 0.997x."""
        rows = []
        for m, (ext, inter, prof) in {"DigitalSystemsAndServicesReportableSegmentMember": (2756551, 183506, 450059),
                                      "EnergyReportableSegmentMember": (3200844, 19109, 416015),
                                      "std:OtherReportableSegmentsMember": (275252, 255837, 22966)}.items():
            c = _ctx(CY, m, "E01737-000")
            rows += [_row("jpigp_cor:RevenueFromExternalCustomersIFRS", c, ext * 10**6),
                     _row("jpigp_cor:IntersegmentRevenueIFRS", c, inter * 10**6),
                     _row("jpigp_cor:RevenueIFRS", c, (ext + inter) * 10**6),
                     _row("jpigp_cor:SegmentProfitLossIFRS", c, prof * 10**6)]
        rows.append(_row("jpigp_cor:RevenueIFRS", CY, 6250000 * 10**6))
        out, why = es.build_segment_map(_facts(rows))
        assert why == "", why
        assert out["sum_vs_consolidated"] > 1.05 and abs(out["external_sum_vs_consolidated"] - 1) < 0.05
        assert any("external revenue reconciles" in w for w in out["warnings"])
        assert out["profit_is_operating_income"] is False
        assert out["profit_basis"] == "segment_profit_as_defined"

    def test_a_map_that_does_not_reconcile_is_rejected(self):
        rows = _sony_rows()
        rows = [r for r in rows if not (r[0] == "jpigp_cor:NetSalesIFRS" and r[2] == CY)]
        rows.append(_row("jpigp_cor:NetSalesIFRS", CY, 20000000 * 10**6))
        out, why = es.build_segment_map(_facts(rows))
        assert out is None and "does not reconcile" in why

    def test_trading_house_net_income_basis(self):
        rows = []
        for m, (rev, gp, ni) in {"TextileReportableSegmentMember": (686379, 204277, 43302),
                                 "MachineryReportableSegmentMember": (1500582, 271200, 155616),
                                 "The8thReportableSegmentMember": (518084, 450531, 45010)}.items():
            c = _ctx(CY, m, "E02497-000")
            rows += [_row("jpigp_cor:Revenue2IFRS", c, rev * 10**6), _row("jpigp_cor:GrossProfitIFRS", c, gp * 10**6),
                     _row("jpigp_cor:ProfitLossAttributableToOwnersOfParentIFRS", c, ni * 10**6),
                     _row("jpigp_cor:AssetsIFRS", _ctx(CI, m, "E02497-000"), 1000 * 10**6)]
        rows += [_row("jpigp_cor:Revenue2IFRS", _ctx(CY, "std:ReconcilingItemsMember"), 24471 * 10**6),
                 _row("jpigp_cor:Revenue2IFRS", CY, 2729516 * 10**6)]
        out, why = es.build_segment_map(_facts(rows))
        assert why == "", why
        assert out["profit_basis"] == "net_income_attributable"
        assert out["profit_is_operating_income"] is False
        assert out["segments"][0]["gross_profit"] == 204277e6 and out["segments"][0]["assets"] == 1000e6
        assert out["segments"][2]["name"] == "The8th"
        assert out["reconciling_items"]["revenue"] == 24471e6

    def test_revenue_not_tagged_is_reported_missing(self):
        """Mitsubishi Corp. tags gross profit, equity-method income and net income per segment -- no revenue."""
        rows = []
        for m in ("MobilityReportableSegmentMember", "FoodIndustryReportableSegmentMember"):
            c = _ctx(CY, m, "E02529-000")
            rows += [_row("jpigp_cor:GrossProfitIFRS", c, 170999 * 10**6),
                     _row("jpigp_cor:ProfitLossAttributableToOwnersOfParentIFRS", c, 57609 * 10**6)]
        rows.append(_row("jpigp_cor:GrossProfitIFRS", _ctx(CY, "std:ReconcilingItemsMember"), -892 * 10**6))
        out, why = es.build_segment_map(_facts(rows))
        assert out is None
        assert "not tagged" in why and "reported missing" in why

    def test_reconciling_members_are_not_segments_but_corporate_development_is(self):
        rows = []
        for m, rev in {"AutomotiveReportableSegmentMember": 45417703, "FinancialServicesReportableSegmentMember": 4857115,
                       "NextGenerationCorporateDevelopmentReportableSegmentMember": 37921,
                       "CorporateExpensesAndEliminationMember": -1241278}.items():
            rows.append(_row("jpcrp030000-asr_E02144-000:SalesRevenuesIFRS", _ctx(CY, m, "E02144-000"), rev * 10**6))
        rows.append(_row("jpcrp030000-asr_E02144-000:SalesRevenuesIFRS", CY, 49071461 * 10**6))
        out, why = es.build_segment_map(_facts(rows))
        assert why == "", why
        names = [s["name"] for s in out["segments"]]
        assert "Next Generation Corporate Development" in names
        assert not any("Elimination" in n for n in names)
        assert out["reconciling_items"]["revenue"] == -1241278e6

    def test_single_segment_filer_is_declined(self):
        rows = [_row("jpigp_cor:RevenueIFRS", _ctx(CY, "OnlyReportableSegmentMember"), 100),
                _row("jpigp_cor:RevenueIFRS", _ctx(CY, "std:ReconcilingItemsMember"), 0),
                _row("jpigp_cor:RevenueIFRS", CY, 100)]
        out, why = es.build_segment_map(_facts(rows))
        assert out is None and "1 reportable segment" in why


class TestLabels:
    def _lab(self, label_id_style):
        lid = {"short": "label_MusicReportableSegmentMember",
               "long": "jpcrp030000-asr_E01777-000_MusicReportableSegmentMember_label"}[label_id_style]
        return f"""<link:linkbase><link:labelLink>
<link:loc xlink:type="locator" xlink:href="x.xsd#jpcrp030000-asr_E01777-000_MusicReportableSegmentMember" xlink:label="MusicReportableSegmentMember" />
<link:labelArc xlink:type="arc" xlink:from="MusicReportableSegmentMember" xlink:to="{lid}" />
<link:labelArc xlink:type="arc" xlink:from="MusicReportableSegmentMember" xlink:to="{lid}_2" />
<link:label xlink:type="resource" xlink:label="{lid}" xlink:role="http://www.xbrl.org/2003/role/label" xml:lang="en">Music</link:label>
<link:label xlink:type="resource" xlink:label="{lid}_2" xlink:role="http://www.xbrl.org/2003/role/verboseLabel" xml:lang="en">Music, Reportable segment [member]</link:label>
</link:labelLink></link:linkbase>"""

    @pytest.mark.parametrize("style", ["short", "long"])
    def test_labels_resolve_through_the_links_whatever_the_id_style(self, style):
        assert es.parse_label_linkbase(self._lab(style)) == {"MusicReportableSegmentMember": "Music"}

    def test_labels_from_the_xbrl_zip(self):
        buf = io.BytesIO()
        with zipfile.ZipFile(buf, "w") as z:
            z.writestr("XBRL/PublicDoc/x_lab-en.xml", self._lab("short"))
            z.writestr("XBRL/PublicDoc/x_lab.xml", self._lab("long").replace(">Music<", ">音楽<"))
        assert es.labels_from_xbrl_zip(buf.getvalue()) == {"MusicReportableSegmentMember": {"en": "Music", "ja": "音楽"}}


class TestProvider:
    REF = {"doc_id": "S100YE2C", "filing_date": "2026-06-18", "period_end": "2026-03-31",
           "period_start": "2025-04-01", "viewer_url": "https://disclosure2.edinet-fsa.go.jp/WZEK0040.aspx?S100YE2C",
           "edinet_code": "E01777", "filer": "ソニーグループ株式会社"}

    @pytest.fixture(autouse=True)
    def _on(self, monkeypatch):
        monkeypatch.setenv("EDINET_SEGMENTS", "on")
        monkeypatch.setattr(es, "_MEM", {})

    def _call(self, ticker="6758.T", end="2026-12-01", finder=None, docs=None):
        blob = _csv_zip(_sony_rows())
        return es.get_segment_footnote(
            ticker, end, api_key="k", fy_ends=["2026-03-31"],
            find_annual=finder or (lambda t, fy, k: dict(self.REF)),
            fetch_doc=lambda doc, kind, key: (docs or {}).get(kind, blob if kind == 5 else None))

    def test_end_to_end_contract(self):
        out = self._call()
        assert out["period_end"] == "2026-03-31" and out["doc_id"] == "S100YE2C"
        assert out["source_url"].endswith("S100YE2C") and "有価証券報告書" in out["form"]
        assert out["reported_currency"] == "JPY" and out["n_segments"] == 4
        assert any("member names" in w for w in out["warnings"])       # no type=1 labels in this fixture
        conformed = sp._conform(dict(out), "edinet")
        for k in sp._REQUIRED:
            assert conformed.get(k) is not None or k in ("assets_disclosed",), k

    def test_kill_switch_and_missing_key(self, monkeypatch):
        monkeypatch.setenv("EDINET_SEGMENTS", "off")
        assert self._call() is None and es.last_reason("6758.T") == "EDINET_SEGMENTS=off"
        monkeypatch.setenv("EDINET_SEGMENTS", "on")
        monkeypatch.delenv("EDINET_API_KEY", raising=False)
        assert es.get_segment_footnote("6758.T", "2026-12-01") is None
        assert "EDINET_API_KEY" in es.last_reason("6758.T")

    def test_a_report_not_yet_filed_is_not_seen(self):
        """Point in time: a fiscal year whose filing window has not opened by the end date is skipped."""
        seen = []
        out = es.get_segment_footnote("6758.T", "2026-04-30", api_key="k", fy_ends=["2026-03-31"],
                                      find_annual=lambda t, fy, k: seen.append(fy),
                                      fetch_doc=lambda *a: None)
        assert out is None and seen == []
        assert "on or before 2026-04-30" in es.last_reason("6758.T")

    def test_download_failure_returns_none_and_is_not_memoised(self):
        calls = []

        def fetch(doc, kind, key):
            calls.append(kind)
            return None
        for _ in range(2):
            assert es.get_segment_footnote("6758.T", "2026-12-01", api_key="k", fy_ends=["2026-03-31"],
                                           find_annual=lambda t, fy, k: dict(self.REF), fetch_doc=fetch) is None
        assert calls == [5, 5] and "not available" in es.last_reason("6758.T")

    def test_never_raises_into_a_run(self, monkeypatch):
        monkeypatch.setattr(sp, "_routes", lambda t: [("edinet", lambda *a: 1 / 0)])
        assert sp.get_segment_footnote("6758.T", "2026-12-01") is None
        assert "ZeroDivisionError" in sp.last_reason("6758.T")


class TestRouting:
    def test_tokyo_routes_to_edinet_then_a_same_basis_adr(self, monkeypatch):
        monkeypatch.setenv("EDINET_SEGMENTS", "on")
        assert [n for n, _ in sp._routes("7203.T")] == ["edinet", "sec_adr"]
        assert [n for n, _ in sp._routes("6501.T")] == ["edinet"]          # no ADR 20-F
        assert [n for n, _ in sp._routes("8306.T")] == ["edinet"]          # MUFG: US-GAAP 20-F vs J-GAAP
        assert [n for n, _ in sp._routes("AAPL")] == ["sec"]
        assert [n for n, _ in sp._routes("00700.HK")] == ["hkex"]

    def test_off_restores_the_old_route(self, monkeypatch):
        monkeypatch.setenv("EDINET_SEGMENTS", "off")
        assert [n for n, _ in sp._routes("7203.T")] == ["sec"]

    def test_registry_surfaces_the_edinet_reason(self, monkeypatch):
        monkeypatch.setenv("EDINET_SEGMENTS", "on")
        monkeypatch.setitem(es._LAST_REASON, "6501.T", "EDINET X: segment revenue is not tagged")
        monkeypatch.setattr(es, "get_segment_footnote", lambda *a, **k: None)
        assert sp.get_segment_footnote("6501.T", "2026-12-01") is None
        assert "not tagged" in sp.last_reason("6501.T")

    def test_net_income_segments_are_not_turned_into_operating_profit(self, monkeypatch):
        """Trading houses report segment profit attributable to owners; the registry must not spread
        'sum less group operating profit' over it."""
        monkeypatch.setattr(sp, "_group_operating_profit", lambda *a: 1.0)
        out = {"segments": [{"name": "A", "revenue": 10.0, "profit": 2.0}, {"name": "B", "revenue": 5.0, "profit": 1.0}],
               "profit_label": "Profit attributable to owners of the parent", "profit_is_operating_income": False,
               "profit_basis": "net_income_attributable"}
        got = sp._normalize_profit(sp._conform(out, "edinet"), "8001.T", "2026-12-01")
        assert got["segments"][0]["profit"] == 2.0 and got["profit_is_operating_income"] is False
        assert any("equity-level" in w for w in got["warnings"])


class TestSecAdrFallback:
    def _sec(self, **kw):
        base = {"segments": [
            {"name": "Automotive", "revenue": 45.4, "member": "ifrs-full_SegmentsAxis=tm_AutomotiveMember"},
            {"name": "Financial services", "revenue": 4.9, "member": "ifrs-full_SegmentsAxis=tm_FinancialMember"}],
            "reporting_currency": "JPY", "currency_from_units": True, "segment_axis": "business_line",
            "consolidated_revenue": 50.0, "segment_sum_revenue": 50.3}
        base.update(kw)
        return base

    def test_a_clean_20f_passes(self):
        assert es.validate_sec_map(self._sec()) is None
        out = es.sec_adr_fallback("7203.T", "2026-12-01", fetch=lambda a, e: self._sec())
        assert out["ticker"] == "7203.T" and any("20-F" in w for w in out["warnings"])

    def test_toyota_defaulted_usd_is_rejected(self):
        why = es.validate_sec_map(self._sec(reporting_currency="USD", currency_from_units=False))
        assert "currency" in why

    def test_revenue_flow_and_revenue_type_axes_are_rejected(self):
        """Toyota's 20-F parses to tm_RevenueFlowAxis; ORIX's to revenue types under ConsolidationItemsAxis."""
        for axis in ("tm_RevenueFlowAxis", "srt_ConsolidationItemsAxis", "srt_ProductOrServiceAxis",
                     "srt_MajorCustomersAxis"):
            segs = [{"name": "x", "revenue": 25.0, "member": f"{axis}=a"},
                    {"name": "y", "revenue": 25.0, "member": f"{axis}=b"}]
            assert "business-segment axis" in es.validate_sec_map(self._sec(segments=segs)), axis

    def test_revenue_sum_must_reconcile(self):
        assert "consolidated" in es.validate_sec_map(self._sec(segment_sum_revenue=144.3))
        # unless the eliminations the filer reports close the gap
        assert "consolidated" in es.validate_sec_map(self._sec(segment_sum_revenue=53.0))
        assert es.validate_sec_map(self._sec(segment_sum_revenue=53.0,
                                             eliminations={"revenue": -3.0})) is None

    def test_no_adr_or_different_basis_means_no_fallback(self):
        assert es.sec_adr_fallback("6501.T", "2026-12-01", fetch=lambda a, e: self._sec()) is None
        assert es.sec_adr_fallback("8306.T", "2026-12-01", fetch=lambda a, e: self._sec()) is None
        assert "same-basis" in es.last_adr_reason("8306.T")


def test_sotp_bridge_takes_only_the_mix_from_net_income_segments(monkeypatch):
    """The filing bridge writes segment profit into `ebit`, which the engine taxes and multiplies again; a trading
    house's profit attributable to owners must not travel that way."""
    from src.agents.analysis import sotp_filing_anchor as fa
    filing = {"segments": [{"name": "Machinery", "revenue": 600.0, "profit": 60.0, "margin": 0.10},
                           {"name": "Food", "revenue": 400.0, "profit": 20.0, "margin": 0.05}],
              "consolidated_revenue": 1000.0, "reporting_currency": "USD", "warnings": [],
              "profit_basis": "net_income_attributable", "period_end": "2026-03-31"}
    monkeypatch.setattr("src.tools.segment_providers.get_segment_footnote", lambda *a, **k: filing)
    a = fa.filing_segment_anchor("8001.T", "2026-12-01", None, fwd_est={"revenue_avg": 1100.0},
                                 group_revenue_usd=1000.0)
    assert a and all(s["profit_ttm"] is None and s["margin"] is None for s in a["segments"])
    assert all(not s.get("ebit_fwd") for s in a["segments"])


def test_edinet_scan_is_bounded_by_as_of():
    from datetime import date

    from src.markets import japan_filings as jf
    asked = []

    def fake(url, params):
        asked.append(params["date"])
        return {"results": []}
    assert jf.edinet_latest_annual("7203.T", "2025-03-31", api_key="k", fetch_json=fake,
                                   as_of=date(2025, 5, 25)) is None
    assert asked and max(asked) <= "2025-05-25"


def test_golden_replay_pins_edinet_off_and_redacts_the_key():
    from src.memory import golden_capture as gc
    assert gc.PINNED_ENV["EDINET_SEGMENTS"] == "off"
    assert "EDINET_API_KEY" in gc.SECRET_ENV_VARS
