"""P0-2 clickable source citations (owner, 2026-12-03): the per-ticker source registry.

Pins: dedup (by URL, by name+date), the field -> source map for the key numbers, never inventing a link,
the brief's [n] mapping (unresolved stays unresolved), attach-on-read idempotence, and the PDF's numbered
SOURCES list with markers in the text. No network.
"""
import copy

import pytest

from src.utils import source_registry as sr

T = "APP"
FILING_URL = "https://www.sec.gov/Archives/edgar/data/1751008/000175100826000068/exhibit991-3q26earningspre.htm"
IR_URL = "https://investors.applovin.com/news/news-details/2026/AppLovin-Announces-Third-Quarter-2026-Financial-Results/default.aspx"


def _data() -> dict:
    return {
        "tickers": [T],
        "citation_registry": [
            # seed web-search result (no name) and the same URL again with a name and a tracking param: one source
            {"ref_id": 1, "source_type": "web_search", "url": IR_URL, "claim": "", "verified": True},
            {"ref_id": 2, "source_name": "AppLovin Q3 2026 press release", "source_type": "press_release",
             "url": IR_URL + "?utm_source=x", "claim": "Q3 revenue $2.18B", "quote": "Revenue of $2.18 billion",
             "date": "2026-11-04", "verified": True},
            {"ref_id": 3, "source_name": "AppLovin Form 10-K FY2025", "source_type": "10-K", "url": FILING_URL,
             "claim": "Revenue CAGR", "date": "2026-02-19", "verified": True},
            # name-only third-party entry, twice (same name + date): one source, no link
            {"ref_id": 4, "source_name": "GNG Research consensus", "source_type": "third_party_research",
             "date": "Nov 2026", "claim": "33 analysts", "verified": False},
            {"ref_id": 5, "source_name": "GNG Research consensus", "source_type": "third_party_research",
             "date": "Nov 2026", "claim": "EPS $16.26", "verified": False},
            # not a URL: never becomes a link
            {"ref_id": 6, "source_name": "Company call", "source_type": "earnings_transcript",
             "url": "URL unavailable", "date": "Aug 2026"},
            {"ref_id": 7, "source_type": "web_search", "url": "", "claim": ""},     # nothing to cite: dropped
        ],
        "industry_footnotes": [
            {"ref_id": 3, "source_name": "AppLovin Form 10-K FY2025", "date": "", "url": None, "source_type": "web"},
            {"ref_id": 9, "source_name": "source not resolved from the research notes", "url": None,
             "source_type": "unresolved"},
        ],
        "industry_brief": "## Brief\nRevenue grew 55% [3], margins held [9]. A list item [12].",
        "dcf_range": {T: {
            "guidance_estimates": {
                "as_of": "2026-11-04", "fiscal_year_1": "FY2026",
                "guidance": {"source": "AppLovin Q3 2026 press release", "quote": "more than 50%", "status": "new"},
                "consensus": {"source": "GNG Research consensus", "as_of": "2026-11"},
                "medium_term_target": {"source": "AppLovin Q3 2026 earnings call", "target_year": "FY2028"},
                "citations": ["AppLovin Q3 2026 press release", "Moomoo / MarketBeat consensus, Nov 2026"],
                "source_tiers": [{"source": "AppLovin Q3 2026 press release", "tier": "primary"}],
            },
            "street_consensus": {"source": "FMP analyst estimates", "analyst_count_eps": 20, "fy1_period": "2026-12-31"},
            "consensus_pt": {"consensus": 486.05},
            "consensus_at_run": {"source": "fmp", "target": 486.05, "median": 475.0, "low": 325.0, "high": 775.0,
                                 "fetched_at": "2026-11-28T07:58:50+00:00"},
            "financials_used": {"source": "FMP annual statements", "balance_sheet_period": "2026-09-30"},
            "base": {"leg_inputs": {"DCF": {"backlog_bound": {"period": "FY2025", "source_url": "https://example.com/backlog.pdf",
                                                              "quote": "backlog of $1.2bn"}}}},
            "bull": {"leg_inputs": {"DCF": {"backlog_bound": {"period": "FY2025", "source_url": "https://example.com/backlog.pdf"}}}},
        }},
        "filing_facts": {T: {"source": "sec_companyfacts", "doc_id": "0001751008-26-000010", "entity": "AppLovin Corp",
                             "form": "10-K", "filed": "2026-02-19", "period_end": "2025-12-31",
                             "url": "https://www.sec.gov/Archives/edgar/data/1751008/000175100826000010/",
                             "facts": {"revenue": [{"value": 5.5e9}], "net_income": [{"value": 1.6e9}]},
                             "shares": {"outstanding": 338.8e6}}},
    }


@pytest.fixture()
def reg():
    return sr.build_sources(_data(), T, holdco=dict, captive=dict, industry=dict)


def _by_title(reg, needle):
    return [it for it in reg["items"] if needle.lower() in it["title"].lower()]


def test_dedup_by_url_and_by_name(reg):
    ir = [it for it in reg["items"] if it["url"] and "investors.applovin.com" in it["url"]]
    assert len(ir) == 1                                     # seed + named + tracking param -> one source
    assert ir[0]["title"] == "AppLovin Q3 2026 press release"   # the named entry's title wins over the URL slug
    assert ir[0]["type"] == "release" and ir[0]["snippet"] == "Revenue of $2.18 billion"
    gng = _by_title(reg, "GNG Research consensus")
    assert len(gng) == 1 and gng[0]["url"] is None
    # the guidance block names the same source with another date ("2026-11"): still one entry
    assert gng[0]["cited_for"] == ["33 analysts", "EPS $16.26", "consensus estimates"]
    assert sr.items_for_field(reg, "guidance.consensus") == gng
    # ids unique, numbers 1..N in display order, grouped by type order
    ns = [it["n"] for it in reg["items"]]
    assert ns == list(range(1, len(ns) + 1))
    order = [sr.TYPE_ORDER.index(it["type"]) for it in reg["items"]]
    assert order == sorted(order)


def test_never_invents_a_link(reg):
    call = _by_title(reg, "Company call")
    assert call and call[0]["url"] is None and call[0]["type"] == "transcript"
    for it in reg["items"]:
        assert it["url"] is None or it["url"].startswith(("http://", "https://"))
    # the FMP feeds are named, never linked
    for f in ("street_consensus", "consensus_pt", "financials"):
        assert all(it["url"] is None and it["type"] == "data_api" for it in sr.items_for_field(reg, f))
    # a name-only guidance source is linked only by an exact name match with a research entry carrying a URL
    g = sr.items_for_field(reg, "guidance")
    assert len(g) == 1 and g[0]["url"] and "investors.applovin.com" in g[0]["url"]
    moomoo = _by_title(reg, "Moomoo")
    assert moomoo and moomoo[0]["url"] is None


def test_field_map_covers_the_key_numbers(reg):
    f = reg["fields"]
    for key in ("guidance", "guidance.consensus", "guidance.medium_term_target", "guidance.citations",
                "street_consensus", "consensus_pt", "financials", "filed_facts", "filed.revenue",
                "filed.net_income", "filed.shares", "research"):
        assert f.get(key), key
    assert "filed.equity" not in f                          # no filed figure -> no marker
    filed = sr.items_for_field(reg, "filed_facts")[0]
    assert filed["type"] == "filing" and filed["url"].startswith("https://www.sec.gov/")
    assert "period ended 2025-12-31" in filed["where"]
    # a model input with its own source URL, once despite appearing in two scenarios
    inp = sr.items_for_field(reg, "input.backlog_bound")
    assert len(inp) == 1 and inp[0]["url"] == "https://example.com/backlog.pdf" and inp[0]["snippet"] == "backlog of $1.2bn"
    assert sr.marker(reg, "nonexistent") == ""
    assert sr.marker(reg, "guidance").startswith("[")


def test_brief_refs_map_and_unresolved_stay_unresolved(reg):
    refs = reg["brief_refs"]
    assert refs["9"] is None                               # cited, never resolved
    tenk = next(it for it in reg["items"] if it["id"] == refs["3"])
    assert tenk["url"] == FILING_URL                       # linked through the research entry with that exact name
    out = sr.replace_brief_markers("a [3] b [9] c [12] d [3](x)", reg)
    assert out == f"a [{tenk['n']}] b [?] c [12] d [3](x)"
    assert set(reg["research_refs"]) == {"1", "2", "3", "4", "5", "6"}


def test_name_only_source_linked_by_a_quoted_document_id():
    url = "https://www.sec.gov/Archives/edgar/data/1751008/000175100826000059/app-20260630.htm"
    data = {"tickers": [T],
            "citation_registry": [{"ref_id": 1, "source_type": "web_search", "url": url}],
            "industry_footnotes": [
                {"ref_id": 4, "source_name": "AppLovin 10-Q Q2 2026, SEC EDGAR, acc: 0001751008-26-000059", "source_type": "web"},
                {"ref_id": 5, "source_name": "Form 10-Q (app-20260630.htm)", "source_type": "web"},
                {"ref_id": 6, "source_name": "Some other filing acc: 0001751008-26-000077", "source_type": "web"}]}
    reg = sr.build_sources(data, T, holdco=dict, captive=dict, industry=dict)
    by_id = {it["id"]: it for it in reg["items"]}
    assert by_id[reg["brief_refs"]["4"]]["url"] == url
    assert reg["brief_refs"]["4"] == reg["brief_refs"]["5"]        # one document, one source
    assert by_id[reg["brief_refs"]["6"]]["url"] is None             # no URL carries that accession: no link


def test_holdco_template_and_captive_input():
    data = {"tickers": ["Z74.SI"], "dcf_range": {"Z74.SI": {
        "sotp_breakdown": {"sources": {"all": "holdco_template"}},
        "sotp_crosscheck": {"sources": {"segments": "EDINET S100ABCD", "multiples": "comps store (XMKT)"},
                            "derivation": [{"segment": "Financial Services", "tangible_equity": 6.6e12,
                                            "source": "Toyota FY2026 Financial Summary"}]}}}}
    holdco = {"Z74.SI": {"name": "Singtel", "built_as_of": "2026-11-27", "discount_source": "10-20% band"}}
    captive = {"Z74.SI": {"source": "Toyota FY2026 Financial Summary", "as_of": "2026-03-31",
                          "source_url": "https://global.toyota/pages/summary.pdf", "where": "pages 15-16"}}
    reg = sr.build_sources(data, "Z74.SI", holdco=lambda: holdco, captive=lambda: captive, industry=dict)
    tpl = sr.items_for_field(reg, "sotp")
    assert tpl and tpl[0]["type"] == "input" and tpl[0]["url"] is None and tpl[0]["snippet"] == "10-20% band"
    assert sr.items_for_field(reg, "sotp.discount") == tpl
    cap = sr.items_for_field(reg, "captive")
    assert cap[0]["url"] == "https://global.toyota/pages/summary.pdf" and cap[0]["where"] == "pages 15-16"
    xc = {it["title"] for it in sr.items_for_field(reg, "sotp_crosscheck")}
    assert any("EDINET S100ABCD" in t for t in xc) and any("comps store" in t.lower() for t in xc)


def test_captive_source_mismatch_gets_no_link():
    data = {"dcf_range": {"7203.T": {"sotp_crosscheck": {"derivation": [
        {"segment": "FS", "tangible_equity": 1.0, "source": "An older summary"}]}}}}
    captive = {"7203.T": {"source": "Toyota FY2026 Financial Summary", "source_url": "https://global.toyota/x.pdf"}}
    reg = sr.build_sources(data, "7203.T", holdco=dict, captive=lambda: captive, industry=dict)
    assert sr.items_for_field(reg, "captive")[0]["url"] is None


def test_accepted_industry_input_matched_by_url_prefix():
    url = "https://www1.hkexnews.hk/listedco/listconews/sehk/2026/0324/2026032400392.pdf"
    data = {"dcf_range": {"00002.HK": {"input_checks": {"checks": [
        {"check": "accepted rate_base input is sourced and current", "status": "pass", "detail": f"FY2025, {url[:80]}"}]}}}}
    ii = {"00002.HK": {"rate_base": {"company": "CLP Holdings", "data": {"value": {
        "period": "FY2025", "quote": "Fixed assets 147,397", "source_url": url}}}}}
    reg = sr.build_sources(data, "00002.HK", holdco=dict, captive=dict, industry=lambda: ii)
    it = sr.items_for_field(reg, "input.rate_base")
    assert it and it[0]["url"] == url and it[0]["snippet"] == "Fixed assets 147,397" and it[0]["date"] == "FY2025"
    # the file moved on to another document since the run: not the input the run priced
    data["dcf_range"]["00002.HK"]["input_checks"]["checks"][0]["detail"] = "FY2025, https://other.example/doc.pdf"
    reg2 = sr.build_sources(data, "00002.HK", holdco=dict, captive=dict, industry=lambda: ii)
    assert not sr.items_for_field(reg2, "input.rate_base")


def test_filed_forecast_links_the_filing():
    data = {"dcf_range": {"7203.T": {"guidance_estimates": {
        "guidance": {"source": "TDnet 決算短信", "status": "filed", "url": "https://www.release.tdnet.info/x.zip",
                     "pdf_url": "https://www.release.tdnet.info/x.pdf"},
        "filed_forecast": {"filing_date": "2026-11-05", "url": "https://www.release.tdnet.info/x.zip"}}}}}
    reg = sr.build_sources(data, "7203.T", holdco=dict, captive=dict, industry=dict)
    it = sr.items_for_field(reg, "filed_forecast")
    assert it == sr.items_for_field(reg, "guidance")
    assert it[0]["type"] == "filing" and it[0]["url"].endswith(".pdf") and it[0]["alt_url"].endswith(".zip")
    assert it[0]["date"] == "2026-11-05"


def test_filing_watch_events_are_sources():
    payload = {"ticker": T, "decisions": {T: {"research_view": {"filing_watch": {"events": [
        {"source": "EDGAR", "form": "8-K", "title": "Results", "url": "https://www.sec.gov/a.htm",
         "filed_at": "2026-12-01T10:00:00", "why": "new quarter"}]}}}}, "data": {"tickers": [T]}}
    sr.attach_sources(payload, holdco=dict, captive=dict, industry=dict)
    it = sr.items_for_field(payload["data"]["sources"][T], "filing_watch")
    assert it and it[0]["url"] == "https://www.sec.gov/a.htm" and it[0]["date"] == "2026-12-01"


def test_attach_is_idempotent_and_never_raises():
    payload = {"ticker": T, "data": _data()}
    sr.attach_sources(payload, holdco=dict, captive=dict, industry=dict)
    first = copy.deepcopy(payload["data"]["sources"])
    sr.attach_sources(payload, holdco=dict, captive=dict, industry=dict)
    assert payload["data"]["sources"] == first
    assert set(first) == {T}
    # garbage in: no exception, no registry
    for bad in (None, {}, {"data": None}, {"data": {"dcf_range": {"X": "oops"}, "citation_registry": "x"}}):
        sr.attach_sources(bad)


def test_ids_are_stable_across_reads():
    a = sr.build_sources(_data(), T, holdco=dict, captive=dict, industry=dict)
    b = sr.build_sources(_data(), T, holdco=dict, captive=dict, industry=dict)
    assert [i["id"] for i in a["items"]] == [i["id"] for i in b["items"]]


def test_classify_and_titles():
    assert sr.classify("third_party_research", None, "analysis of FY2026 10-K") == "research"   # stated type first
    assert sr.classify(None, "https://www.sec.gov/Archives/x.htm") == "filing"
    assert sr.classify(None, None, "Microsoft Q4 FY2026 earnings call") == "transcript"
    assert sr.classify(None, "https://investor.nvidia.com") == "company_ir"
    assert sr.classify(None, "https://www.reuters.com/a") == "news"
    assert sr.title_from_url(IR_URL) == "AppLovin Announces Third Quarter 2026 Financial Results"
    assert sr.title_from_url("https://www.sec.gov/Archives/edgar/data/1/2/app-20260930.htm") == \
        "SEC EDGAR document app-20260930.htm"
    assert sr.valid_url("javascript:alert(1)") is None and sr.valid_url("ftp://x.com/a") is None


# ── PDF ──────────────────────────────────────────────────────────────────────

def test_pdf_prints_numbered_sources_and_markers(tmp_path):
    fitz = pytest.importorskip("fitz")
    from src.utils import pdf_report
    from tests.test_pdf_report_structure import T as PT, _result

    res = _result()
    d = _data()
    res["citation_registry"] = d["citation_registry"]
    res["industry_footnotes"] = d["industry_footnotes"]
    res["industry_brief"] = d["industry_brief"]
    res["tickers"] = [PT]
    res["dcf_range"][PT].update({k: v for k, v in d["dcf_range"][T].items()})
    res["dcf_range"][PT]["guidance_estimates"]["estimates"] = {
        "base": {"revenue_growth_fy1": 0.5}, "bear": {"revenue_growth_fy1": 0.4}, "bull": {"revenue_growth_fy1": 0.6}}
    reg = sr.build_sources(res, PT, holdco=dict, captive=dict, industry=dict)
    res["sources"] = {PT: reg}
    orig = pdf_report._fetch_company_name
    pdf_report._fetch_company_name = lambda t: t
    try:
        path = str(tmp_path / "r.pdf")
        pdf_report.generate_pdf_report(res, path, open_after=False)
    finally:
        pdf_report._fetch_company_name = orig
    doc = fitz.open(path)
    text = "\n".join(p.get_text() for p in doc)
    assert "SOURCES" in text and "REFERENCES" not in text
    tail = text[text.index("SOURCES"):]
    for it in reg["items"]:
        assert f"[{it['n']}]" in tail
    assert FILING_URL in tail.replace("\n", "")
    links = {l.get("uri") for p in doc for l in p.get_links() if l.get("uri")}
    assert FILING_URL in links and IR_URL in links
    # the brief's [3] is renumbered to the registry, the unresolved [9] shows [?]
    tenk = next(it for it in reg["items"] if it["id"] == reg["brief_refs"]["3"])
    body = text[:text.index("SOURCES")]
    assert f"[{tenk['n']}]" in body and "[?]" in body
    # guidance carries its markers
    assert "Guidance sources: [" in body and "Consensus: GNG Research consensus [" in body


def test_pdf_without_sources_keeps_the_references_page(tmp_path):
    fitz = pytest.importorskip("fitz")
    from src.utils import pdf_report
    from tests.test_pdf_report_structure import _result
    orig = pdf_report._fetch_company_name
    pdf_report._fetch_company_name = lambda t: t
    try:
        path = str(tmp_path / "r.pdf")
        pdf_report.generate_pdf_report(_result(), path, open_after=False)
    finally:
        pdf_report._fetch_company_name = orig
    text = "\n".join(p.get_text() for p in fitz.open(path))
    assert "SOURCES" not in text


# ── source quality: wrong-company exclusion and tier (owner, 2026-12-07; registry v2) ───────────────────────────

MITSUI = "8031.T"
# the linked web-search sources of the prod 8031.T report of 2026-12-02 (get_report), verbatim
MITSUI_URLS = [
    "https://www.iea.org/reports/global-critical-minerals-outlook-2026/outlook",
    "https://www.goldmansachs.com/pdfs/insights/goldman-sachs-research/2026-outlooks/CommoditiesOutlook2026.pdf",
    "https://www.woodmac.com/news/opinion/metals-and-mining-outlook-2026-half-time-report/",
    "https://blogs.worldbank.org/en/developmenttalk/the-commodity-markets-outlook-in-eight-charts4",
    "https://www.nagashima.com/en/publications/publication20260805-2/",
    "https://www.mitsui.com/jp/en/sustainability/sustainabilityreport/2026/pdf/en_sustainability_2026.pdf",
    "https://jp.mitsuichemicals.com/content/dam/mitsuichemicals/sites/mci/documents/release/2026/260424e.pdf",
    "https://one.oecd.org/document/DAF/COMP/WP3/WD(2026)3/en/pdf",
    "https://finance.biggo.com/news/2409f8d9-3e54-4647-9534-bb512d1cf02e",
    "https://global.morningstar.com/en-ea/stocks/japanese-trading-houses-offer-upside",
    "https://intrinsicvaluepershare.com/sogo-shosha/",
]
CHEM = MITSUI_URLS[6]


def _mitsui(extra_cits=(), **dcf) -> dict:
    cits = [{"ref_id": 31 + i, "source_type": "web_search", "url": u, "claim": ""} for i, u in enumerate(MITSUI_URLS)]
    return {"tickers": [MITSUI], "citation_registry": cits + list(extra_cits),
            "peer_comparison": {MITSUI: {MITSUI: {"name": "Mitsui & Co., Ltd."}}},
            "dcf_range": {MITSUI: dict(dcf)}}


def _build(data, t=MITSUI, **kw):
    kw = {"holdco": dict, "captive": dict, "industry": dict, "covered": list, **kw}
    return sr.build_sources(data, t, **kw)


def test_mitsui_chemicals_release_is_excluded_from_mitsui_and_co():
    reg = _build(_mitsui())
    assert [x["url"] for x in reg["excluded"]] == [CHEM]
    x = reg["excluded"][0]
    assert "Mitsui Chemicals" in x["reason"] and "8031.T" in x["reason"] and set(x) >= {"title", "url", "reason"}
    assert CHEM not in {it["url"] for it in reg["items"]}
    assert len(reg["items"]) == len(MITSUI_URLS) - 1
    assert [it["n"] for it in reg["items"]] == list(range(1, len(reg["items"]) + 1))   # numbered over the kept items
    assert x["id"] not in reg["fields"]["research"] and x["id"] not in reg["research_refs"].values()
    assert "37" not in reg["research_refs"] and "36" in reg["research_refs"]
    own = next(it for it in reg["items"] if "mitsui.com" in it["url"])
    assert own["tier"] == "primary"                                  # Mitsui & Co.'s own site: kept, primary


def test_generic_and_own_name_articles_are_kept():
    extra = [{"ref_id": 90, "source_name": "Mitsui reports record profit, raises dividend", "source_type": "news",
              "url": "https://www.reuters.com/a"},
             {"ref_id": 91, "source_name": "Mitsui financial results FY3/26 and securities analysis", "source_type": "news"},
             {"ref_id": 92, "source_name": "Mitsui & Co. and Mitsui Chemicals sign LNG supply pact", "source_type": "news"},
             {"ref_id": 93, "source_name": "Commodity outlook: copper and LNG", "source_type": "news"}]
    reg = _build(_mitsui(extra))
    kept = {it["title"] for it in reg["items"]}
    for e in extra:
        assert e["source_name"] in kept, e["source_name"]
    assert len(reg["excluded"]) == 1
    d = _mitsui()
    d.pop("peer_comparison")                                        # no known issuer name: nothing is excluded
    assert _build(d)["excluded"] == []


def test_filings_and_ticker_fetched_sources_are_never_excluded():
    d = _mitsui([{"ref_id": 95, "source_name": "Mitsui Chemicals 決算短信 FY2026", "source_type": "regulatory_filing",
                  "url": "https://www.release.tdnet.info/inbs/140120260424.pdf"}])
    payload = {"ticker": MITSUI, "data": d, "decisions": {MITSUI: {"research_view": {"filing_watch": {"events": [
        {"source": "TDnet", "form": "決算短信", "title": "Mitsui Chemicals results", "url": "https://www.release.tdnet.info/x.pdf",
         "filed_at": "2026-12-01T10:00:00"}]}}}}}
    sr.attach_sources(payload, holdco=dict, captive=dict, industry=dict, covered=list)
    reg = payload["data"]["sources"][MITSUI]
    titles = {it["title"] for it in reg["items"]}
    assert "Mitsui Chemicals 決算短信 FY2026" in titles
    assert any("Mitsui Chemicals results" in t for t in titles)
    assert [x["url"] for x in reg["excluded"]] == [CHEM]


def test_field_and_brief_markers_disappear_with_the_excluded_source():
    d = _mitsui(guidance_estimates={"citations": ["Mitsui Chemicals FY2026 press release"]})
    d["industry_footnotes"] = [{"ref_id": 4, "source_name": "Mitsui Chemicals FY2026 press release", "source_type": "web"},
                               {"ref_id": 5, "source_name": "source not resolved", "source_type": "unresolved"}]
    reg = _build(d)
    assert "guidance.citations" not in reg["fields"] and sr.marker(reg, "guidance.citations") == ""
    gone = {x["id"] for x in reg["excluded"]}
    assert reg["brief_refs"]["4"] in gone                          # the brief still cites it by id ...
    assert sr.replace_brief_markers("a [4] b [5] c", reg) == "a  b [?] c"   # ... and its marker renders nothing


def test_holdings_and_dual_listings_are_not_another_company():
    t = "028260.KS"
    holdco = {t: {"name": "Samsung C&T", "divisions": [{"name": "SAMSUNG ELECTRONICS CO,.LTD (005930.KS)"}]}}
    d = {"tickers": [t], "citation_registry": [
        {"ref_id": 1, "source_name": "Samsung Electronics Q3 2026 earnings", "source_type": "news"},
        {"ref_id": 2, "source_name": "Samsung Biologics expands capacity", "source_type": "news"}]}
    reg = _build(d, t, holdco=lambda: holdco)
    assert [it["title"] for it in reg["items"]] == ["Samsung Electronics Q3 2026 earnings"]   # a holding: kept
    assert [x["title"] for x in reg["excluded"]] == ["Samsung Biologics expands capacity"]    # not in the template
    # Hengrui's own H-share (1276.HK) is the same company on another exchange; another .SS code is not
    h = "600276.SS"
    d = {"tickers": [h], "peer_comparison": {h: {h: {"name": "Jiangsu Hengrui Medicine Co., Ltd."}}},
         "citation_registry": [{"ref_id": 1, "source_name": "Yahoo Finance (1276.HK), 2026-11-30", "source_type": "web"},
                               {"ref_id": 2, "source_name": "Fosun Pharma (600196.SS) licensing deal", "source_type": "news"}]}
    reg = _build(d, h)
    assert [x["title"] for x in reg["excluded"]] == ["Fosun Pharma (600196.SS) licensing deal"]


def test_tier_from_host_and_type():
    d = {"tickers": [T], "peer_comparison": {T: {T: {"name": "AppLovin Corporation"}}},
         "citation_registry": [
             {"ref_id": 1, "source_type": "web_search", "url": "https://www.youtube.com/watch?v=abc"},
             {"ref_id": 2, "source_type": "web_search", "url": "https://www.facebook.com/applovin/posts/1"},
             {"ref_id": 3, "source_type": "web_search", "url": "https://www.perplexity.ai/search/applovin-q3"},
             {"ref_id": 4, "source_type": "web_search", "url": "https://some-stock-blog.net/applovin-moat-2026"},
             {"ref_id": 5, "source_type": "web_search", "url": "https://www.reuters.com/technology/applovin-q3"},
             {"ref_id": 6, "source_type": "10-K", "url": FILING_URL},
             {"ref_id": 7, "source_type": "web_search", "url": "https://www.applovin.com/press/q3-2026"},
             {"ref_id": 8, "source_name": "AppLovin Q3 call (YouTube)", "source_type": "earnings_transcript"}],
         "dcf_range": {T: {"street_consensus": {"source": "FMP analyst estimates"},
                           "guidance_estimates": {"guidance": {"source": "Moomoo / MarketBeat consensus"},
                                                  "source_tiers": [{"source": "Moomoo / MarketBeat consensus",
                                                                    "tier": "secondary (aggregator / market research)"}]}}}}
    reg = _build(d, T)
    tier = {sr.host_of(it["url"]) or it["title"]: it["tier"] for it in reg["items"]}
    assert tier["youtube.com"] == tier["facebook.com"] == tier["perplexity.ai"] == "low"
    assert tier["some-stock-blog.net"] == "low"                     # an unrecognised host
    assert tier["reuters.com"] == "established" and tier["sec.gov"] == "primary"
    assert tier["applovin.com"] == "primary"                        # the company's own site
    assert tier["FMP analyst estimates"] == "established"
    assert tier["AppLovin Q3 call (YouTube)"] == "low"
    mb = next(it for it in reg["items"] if it["title"].startswith("Moomoo"))
    assert mb["tier_note"].startswith("secondary") and mb["tier"] in ("established", "low")
    assert all(it["tier"] in ("primary", "established", "low") for it in reg["items"])
    assert len(reg["items"]) == 10 and reg["excluded"] == []        # nothing dropped for tier
    for typ in {it["type"] for it in reg["items"]}:                 # low items last within their type group
        lows = [it["tier"] == "low" for it in reg["items"] if it["type"] == typ]
        assert lows == sorted(lows), typ


def test_old_version_registries_are_rebuilt():
    old = {"version": 1, "items": [{"id": "sX", "n": 1, "title": "stale", "type": "news", "url": CHEM}],
           "fields": {}, "research_refs": {}, "brief_refs": {}, "counts": {"news": 1}}
    data = _mitsui()
    data["sources"] = {MITSUI: copy.deepcopy(old)}
    reg = sr.sources_for(data, MITSUI)
    assert reg["version"] == sr.VERSION == 2 and reg["excluded"] and all(it.get("tier") for it in reg["items"])
    payload = {"ticker": MITSUI, "data": _mitsui()}
    payload["data"]["sources"] = {MITSUI: copy.deepcopy(old)}
    sr.attach_sources(payload, holdco=dict, captive=dict, industry=dict, covered=list)
    assert payload["data"]["sources"][MITSUI]["version"] == 2
    cur = _build(_mitsui())
    assert sr.sources_for({"sources": {MITSUI: cur}}, MITSUI) is cur   # a current registry is used as attached


def test_attach_never_raises_on_odd_identity_data():
    for odd in ({"peer_comparison": {MITSUI: "x"}}, {"peer_comparison": {MITSUI: {MITSUI: {"name": None}}}},
                {"filing_facts": {MITSUI: {"entity": 5}}}, {"progress_log": "x"}, {"progress_log": [None, 3]},
                {"peer_comparison": {MITSUI: {MITSUI: {"name": "&&& ..."}}}}):
        payload = {"ticker": MITSUI, "data": {**_mitsui(), **odd}}
        sr.attach_sources(payload, holdco=dict, captive=dict, industry=dict, covered=list)
        assert payload["data"]["sources"][MITSUI]["version"] == 2


def test_pdf_marks_low_tier_and_counts_excluded():
    pytest.importorskip("reportlab")
    from reportlab.lib.styles import ParagraphStyle
    from src.utils import pdf_report
    reg = _build(_mitsui([{"ref_id": 80, "source_type": "web_search", "url": "https://www.youtube.com/watch?v=x"}]))
    styles = {"RptSource": ParagraphStyle("s"), "RptSubsection": ParagraphStyle("h")}
    flow = pdf_report._sources_section({MITSUI: reg}, styles, 500)
    texts = [p.text for p in flow if hasattr(p, "text")]
    for f in flow:
        for row in getattr(f, "_cellvalues", []):
            texts += [c.text for c in row if hasattr(c, "text")]
    blob = " ".join(texts)
    assert "low-tier" in blob
    assert "1 source about a different company was excluded" in blob
