"""Filing value plan P0 (2026-12-01): filed facts (SEC companyfacts, TDnet summary XBRL), the facts cache, the
reconciliation against FMP, and citation honesty (owner D1). Every HTTP call is mocked; the TDnet documents are
synthetic, built in the shape probed on Toyota (IFRS), Nintendo (J-GAAP) and MUFG (J-GAAP bank)."""
from __future__ import annotations

import io
import json
import zipfile

import pytest


@pytest.fixture(autouse=True)
def _d3_flag_only(monkeypatch):
    """These tests pin the D3 flag-only behaviour (2026-12-01), which RECONCILE_OVERRIDE=off still gives exactly.
    The filing-is-default rule (owner, 2026-12-04) is pinned in tests/test_filing_default.py."""
    monkeypatch.setenv("RECONCILE_OVERRIDE", "off")

# ── synthetic TDnet summary iXBRL ───────────────────────────────────────────


def _nf(name, ctx, val, scale="6", sign="", unit="JPY"):
    s = f' sign="{sign}"' if sign else ""
    return (f'<ix:nonFraction contextRef="{ctx}" decimals="-6" scale="{scale}"{s} format="ixt:numdotdecimal" '
            f'name="tse-ed-t:{name}" unitRef="{unit}">{val}</ix:nonFraction>')


def _nn(name, ctx, val):
    return f'<ix:nonNumeric contextRef="{ctx}" name="tse-ed-t:{name}">{val}</ix:nonNumeric>'


CUR_D = "CurrentAccumulatedQ2Duration_ConsolidatedMember_ResultMember"
CUR_I = "CurrentAccumulatedQ2Instant_ConsolidatedMember_ResultMember"
PRI_I = "PriorYearInstant_ConsolidatedMember_ResultMember"
FC = "CurrentYearDuration_ConsolidatedMember_ForecastMember"
SH_I = "CurrentAccumulatedQ2Instant_NonConsolidatedMember_ResultMember"


def _zip(facts: list[str], kind="scedifsy", code="72030") -> bytes:
    body = "<html><body>" + "".join(facts) + "</body></html>"
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as z:
        z.writestr(f"XBRLData/Summary/tse-{kind}-{code}-20261105372030-ixbrl.htm", body)
        z.writestr("XBRLData/Attachment/qualitative.htm", "<html>narrative</html>")
    return buf.getvalue()


def _toyota_like(with_fye=True) -> bytes:
    f = [_nn("FilingDate", "CurrentAccumulatedQ2Instant", "2026年11月5日"),
         _nf("OperatingRevenuesIFRS", CUR_D, "26,962,462"),
         _nf("OperatingIncomeIFRS", CUR_D, "2,191,124"),
         _nf("ProfitAttributableToOwnersOfParentIFRS", CUR_D, "2,236,446"),
         _nf("ProfitIFRS", CUR_D, "2,305,496"),
         _nf("EquityAttributableToOwnersOfParentIFRS", CUR_I, "37,447,031"),
         _nf("EquityAttributableToOwnersOfParentIFRS", PRI_I, "39,918,854"),
         _nf("ChangeInOperatingIncomeIFRS", CUR_D, "18.6", scale="-2", sign="-", unit="Pure"),
         _nf("OperatingRevenuesIFRS", FC, "53,500,000"),
         _nf("ProfitAttributableToOwnersOfParentIFRS", FC, "3,570,000"),
         _nf("BasicEarningsPerShareIFRS", FC, "299.95", scale="0", unit="JPYPerShares"),
         _nn("CorrectionOfConsolidatedFinancialForecastInThisQuarter", FC, "有"),
         _nf("DividendPerShare", "CurrentYearDuration_AnnualMember_NonConsolidatedMember_ForecastMember", "100.00",
             scale="0", unit="JPYPerShares"),
         _nf("NumberOfIssuedAndOutstandingSharesAtTheEndOfFiscalYearIncludingTreasuryStock", SH_I,
             "14,594,987,460", scale="0", unit="Shares"),
         _nf("NumberOfTreasuryStockAtTheEndOfFiscalYear", SH_I, "2,816,740,147", scale="0", unit="Shares"),
         _nf("AverageNumberOfShares", "CurrentAccumulatedQ2Duration_NonConsolidatedMember_ResultMember",
             "12,025,798,623", scale="0", unit="Shares"),
         _nf("QuarterlyPeriod", "CurrentAccumulatedQ2Instant", "2", scale="0", unit="Pure")]
    if with_fye:
        f.append(_nn("FiscalYearEnd", "CurrentYearInstant", "2027-03-31"))
    return _zip(f)


def _nintendo_like() -> bytes:
    """J-GAAP: no suffix, OwnersEquity is the parent's equity, NetAssets includes minorities; a forecast range."""
    lo = "CurrentYearDuration_ConsolidatedMember_LowerMember"
    hi = "CurrentYearDuration_ConsolidatedMember_UpperMember"
    return _zip([
        _nf("NetSales", CUR_D, "966,041"), _nf("OperatingIncome", CUR_D, "216,500"),
        _nf("OrdinaryIncome", CUR_D, "300,676"), _nf("ProfitAttributableToOwnersOfParent", CUR_D, "220,917"),
        _nf("NetAssets", CUR_I, "2,983,541"), _nf("OwnersEquity", CUR_I, "2,982,312"),
        _nf("NetSales", lo, "1,900,000"), _nf("NetSales", hi, "2,100,000"),
        _nf("OperatingIncome", FC, "370,000"),
        _nf("NumberOfIssuedAndOutstandingSharesAtTheEndOfFiscalYearIncludingTreasuryStock", SH_I,
            "1,287,260,000", scale="0", unit="Shares"),
        _nf("NumberOfTreasuryStockAtTheEndOfFiscalYear", SH_I, "134,341,050", scale="0", unit="Shares"),
        _nn("FiscalYearEnd", "CurrentYearInstant", "2027-03-31"),
        _nf("QuarterlyPeriod", "CurrentAccumulatedQ2Instant", "2", scale="0", unit="Pure"),
    ], kind="scedjpsy", code="79740")


def test_tdnet_ifrs_actuals_shares_forecast():
    from src.filings.tdnet_xbrl import parse_tdnet_summary_xbrl
    d = parse_tdnet_summary_xbrl(_toyota_like())
    assert d["basis"] == "IFRS" and d["currency"] == "JPY" and d["quarter"] == 2
    assert d["fiscal_year_end"] == "2027-03-31" and d["period_end"] == "2026-09-30" and d["period_months"] == 6
    assert d["filing_date"] == "2026-11-05"
    a = d["actuals"]
    assert a["revenue"]["value"] == 26_962_462e6 and a["revenue"]["months"] == 6
    assert a["net_income"]["value"] == 2_236_446e6          # to owners of the parent, not ProfitIFRS
    assert a["equity"]["value"] == 37_447_031e6 and a["equity"]["months"] is None
    assert d["prior"]["equity"] == {"value": 39_918_854e6, "period_end": "2026-03-31", "months": None,
                                    "consolidated": True}
    sh = d["shares"]
    assert sh["outstanding"] == 14_594_987_460 - 2_816_740_147 == 11_778_247_313
    assert sh["as_of"] == "2026-09-30" and sh["average_months"] == 6
    fc = d["forecast"]
    assert fc["revenue"]["value"] == 53_500_000e6 and fc["revenue"]["period_end"] == "2027-03-31"
    assert fc["eps"]["value"] == 299.95
    assert d["forecast_revised"] is True and d["dividend_forecast"] == {"annual": 100.0}
    neg = [f for f in d["facts"] if f["element"] == "ChangeInOperatingIncomeIFRS"]
    assert not neg                                           # change ratios are not facts we map


def test_tdnet_jgaap_owners_equity_and_forecast_range():
    from src.filings.tdnet_xbrl import parse_tdnet_summary_xbrl
    d = parse_tdnet_summary_xbrl(_nintendo_like())
    assert d["basis"] == "J-GAAP"
    assert d["actuals"]["revenue"]["value"] == 966_041e6
    assert d["actuals"]["equity"]["value"] == 2_982_312e6      # OwnersEquity, not NetAssets
    assert d["actuals"]["total_equity"]["value"] == 2_983_541e6
    assert d["actuals"]["ordinary_income"]["value"] == 300_676e6
    r = d["forecast"]["revenue"]
    assert r["low"] == 1_900_000e6 and r["high"] == 2_100_000e6 and r["value"] == 2_000_000e6
    assert d["forecast"]["operating_income"]["value"] == 370_000e6
    assert d["shares"]["outstanding"] == 1_287_260_000 - 134_341_050


def test_tdnet_bank_ordinary_revenues_kept_apart_and_fy_hint():
    from src.filings.tdnet_xbrl import parse_tdnet_summary_xbrl
    blob = _zip([_nf("OrdinaryRevenuesBK", CUR_D, "7,995,095"),
                 _nf("ProfitAttributableToOwnersOfParent", CUR_D, "1,630,897"),
                 _nf("QuarterlyPeriod", "CurrentAccumulatedQ2Instant", "2", scale="0", unit="Pure")],
                kind="scedjpsm", code="83060")
    d = parse_tdnet_summary_xbrl(blob)
    assert "revenue" not in d["actuals"] and d["actuals"]["ordinary_revenues"]["value"] == 7_995_095e6
    assert d["period_end"] is None                          # no FiscalYearEnd and no hint: no dates invented
    d2 = parse_tdnet_summary_xbrl(blob, fy_end_hint="2027-03")
    assert d2["period_end"] == "2026-09-30" and d2["actuals"]["net_income"]["period_end"] == "2026-09-30"


def test_tdnet_negative_and_bad_zip():
    from src.filings.tdnet_xbrl import parse_tdnet_summary_xbrl
    d = parse_tdnet_summary_xbrl(_zip([_nf("ProfitAttributableToOwnersOfParentIFRS", CUR_D, "1,200", sign="-"),
                                       _nn("FiscalYearEnd", "CurrentYearInstant", "2027-03-31"),
                                       _nf("QuarterlyPeriod", "CurrentAccumulatedQ2Instant", "2", scale="0")]))
    assert d["actuals"]["net_income"]["value"] == -1_200e6
    assert "error" in parse_tdnet_summary_xbrl(b"not a zip")
    assert "error" in parse_tdnet_summary_xbrl(_zip_without_summary())


def _zip_without_summary() -> bytes:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as z:
        z.writestr("XBRLData/Attachment/qualitative.htm", "x")
    return buf.getvalue()


def test_tdnet_record_and_fetch_mocked():
    from src.filings.tdnet_facts import doc_id_from_url, fetch_tdnet_facts, tdnet_ref_for
    url = "https://www.release.tdnet.info/inbs/081220261030561115.zip"
    assert doc_id_from_url(url) == "081220261030561115"
    ref = {"source": "TDnet", "xbrl_url": url, "filing_url": "https://x/a.pdf", "filing_date": "2026-11-05",
           "period_of_report": "2027-03", "quarter": 2, "title": "t"}
    tref = tdnet_ref_for("7203.T", ref, tanshin_lookup=lambda t: pytest.fail("ref already has the zip"))
    rec = fetch_tdnet_facts("7203.T", tref, fetch_bytes=lambda u: _toyota_like(with_fye=False))
    assert rec["doc_id"] == "081220261030561115" and rec["source"] == "tdnet_summary"
    assert rec["period_end"] == "2026-09-30"                 # FY end from the title hint
    assert rec["facts"]["equity"][0]["period_end"] == "2026-09-30"
    assert {r["period_end"] for r in rec["facts"]["equity"]} == {"2026-09-30", "2026-03-31"}
    assert rec["shares"]["outstanding"] == 11_778_247_313 and rec["url"] == "https://x/a.pdf"
    assert rec["forecast"]["revenue"]["value"] == 53_500_000e6
    # an ADR ref: the tanshin is looked up on TDnet
    tref2 = tdnet_ref_for("7203.T", {"exchange_listing": "TSE", "adr": "TM"},
                          tanshin_lookup=lambda t: {"xbrl_url": url, "pdf_url": "p", "date": "d", "fy_end": "2027-03"})
    assert tref2["xbrl_url"] == url
    assert fetch_tdnet_facts("7203.T", tref, fetch_bytes=lambda u: None) is None


# ── SEC companyfacts ────────────────────────────────────────────────────────

def _cf(shares_rows=None, extra=None):
    usd = lambda rows: {"units": {"USD": rows}}             # noqa: E731
    k = lambda end, start, val, accn="0000000001-26-000010", form="10-K", filed="2026-11-03": {  # noqa: E731
        "end": end, **({"start": start} if start else {}), "val": val, "accn": accn, "form": form, "fy": 2026,
        "fp": "FY", "filed": filed}
    facts = {
        "us-gaap": {
            "RevenueFromContractWithCustomerExcludingAssessedTax": usd([
                k("2025-09-27", "2024-09-29", 416_161e6, accn="0000000001-25-000079", filed="2025-10-31"),
                k("2026-06-27", "2026-03-29", 90e9),            # a quarter inside the 10-K: not annual
                k("2026-09-26", "2025-09-28", 478_834e6)]),
            "Revenues": usd([k("2018-09-29", "2017-10-01", 265_595e6, accn="0000000001-18-000145")]),
            "NetIncomeLoss": usd([k("2026-09-26", "2025-09-28", 132_175e6)]),
            "StockholdersEquity": usd([k("2026-09-26", None, 112_093e6)]),
            "LongTermDebt": usd([k("2026-09-26", None, 78_114e6)]),
            **(extra or {}),
        },
        "dei": {"EntityCommonStockSharesOutstanding": {"units": {"shares": shares_rows if shares_rows is not None else [
            {"end": "2026-10-23", "val": 14_532_182_000, "accn": "0000000001-26-000010", "form": "10-K",
             "filed": "2026-11-03"}]}}},
    }
    return {"cik": 1, "entityName": "Example Inc.", "facts": facts}


def test_sec_parse_concepts_periods_shares():
    from datetime import date
    from src.filings.sec_facts import parse_companyfacts
    rec = parse_companyfacts(_cf(), today=date(2026, 12, 1))
    assert rec["doc_id"] == "0000000001-26-000010" and rec["form"] == "10-K" and rec["currency"] == "USD"
    rev = rec["facts"]["revenue"]
    assert rev[0]["value"] == 478_834e6 and rev[0]["period_end"] == "2026-09-26" and rev[0]["months"] == 12
    assert all(r["value"] != 90e9 for r in rev)              # the quarter was dropped
    assert rev[0]["concept"].endswith("ExcludingAssessedTax")   # newest concept wins over the 2018 one
    assert rec["facts"]["equity"][0]["value"] == 112_093e6
    assert rec["facts"]["total_debt"][0]["value"] == 78_114e6
    assert rec["shares"]["outstanding"] == 14_532_182_000 and rec["shares"]["classes"] == 1
    assert rec["url"] == "https://www.sec.gov/Archives/edgar/data/1/000000000126000010/"


def test_sec_multiclass_summed_and_stale_cover_not_used():
    from datetime import date
    from src.filings.sec_facts import parse_companyfacts
    rows = [{"end": "2026-10-20", "val": v, "accn": "a-1", "form": "10-Q", "filed": "2026-10-28"}
            for v in (5_800_000_000, 860_000_000, 5_400_000_000)]
    rec = parse_companyfacts(_cf(rows), today=date(2026, 12, 1))
    assert rec["shares"]["outstanding"] == 12_060_000_000 and rec["shares"]["classes"] == 3
    old = [{"end": "2010-01-27", "val": 469_280_842, "accn": "x", "form": "10-Q", "filed": "2010-02-03"}]
    rec2 = parse_companyfacts(_cf(old), today=date(2026, 12, 1))
    assert rec2["shares"]["stale"] is True and "outstanding" not in rec2["shares"]


def test_sec_fetch_mocked_and_soft_fail():
    from src.filings.sec_facts import fetch_sec_facts
    seen = []
    rec = fetch_sec_facts("EXM", fetch_json=lambda u: seen.append(u) or _cf(), cik="0000000001")
    assert seen == ["https://data.sec.gov/api/xbrl/companyfacts/CIK0000000001.json"] and rec["ticker"] == "EXM"
    assert fetch_sec_facts("EXM", fetch_json=lambda u: None, cik="1") is None
    assert fetch_sec_facts("EXM", fetch_json=lambda u: {"facts": "garbage"}, cik="1") is None


# ── store + phase ───────────────────────────────────────────────────────────

@pytest.fixture
def tmp_db(tmp_path, monkeypatch):
    monkeypatch.delenv("DATABASE_URL", raising=False)
    monkeypatch.setenv("RUN_ARCHIVE_PATH", str(tmp_path / "archive.db"))
    yield tmp_path


def test_store_roundtrip(tmp_db):
    from src.filings import store
    rec = {"source": "sec_companyfacts", "doc_id": "acc-1", "ticker": "EXM", "period_end": "2026-09-26",
           "filed": "2026-11-03", "facts": {"revenue": [{"value": 1.0}]}}
    assert store.save(rec)
    assert store.get("sec_companyfacts", "acc-1")["facts"]["revenue"][0]["value"] == 1.0
    assert store.save({**rec, "doc_id": "acc-2", "period_end": "2027-09-25"})
    assert store.latest_for("EXM", "sec_companyfacts")["doc_id"] == "acc-2"
    assert store.latest_for("NOPE", "sec_companyfacts") is None
    assert store.save({"source": "x"}) is False


def test_store_postgres_path_with_a_fake_cursor(monkeypatch):
    """No Postgres server here: the PG branch of src.data.db runs against a recording cursor. Checks the DDL splits
    into its two statements, placeholders become %s, no literal % reaches the SQL (psycopg), and a dict row reads."""
    import contextlib
    from src.data import db
    from src.filings import store
    sent: list = []

    class Cur:
        rowcount = 1

        def execute(self, sql, params=None):
            sent.append((sql, params))

        def fetchall(self):
            return [{"payload_json": json.dumps({"doc_id": "acc-1", "source": "sec_companyfacts"}),
                     "fetched_at": "2026-12-01T00:00:00Z"}]

    @contextlib.contextmanager
    def fake_cursor():
        yield None, Cur()

    monkeypatch.setattr(db, "is_postgres", lambda: True)
    monkeypatch.setattr(db, "_pg_cursor", fake_cursor)
    monkeypatch.setattr(store, "_ensured_for", None)
    assert store.save({"source": "sec_companyfacts", "doc_id": "acc-1", "ticker": "EXM", "note": "100% filed"})
    ddl = [s for s, _ in sent if s.startswith("CREATE")]
    assert len(ddl) == 2 and ddl[0].startswith("CREATE TABLE IF NOT EXISTS filing_facts")
    ins = next((s, p) for s, p in sent if s.startswith("INSERT"))
    assert "?" not in ins[0] and ins[0].count("%s") == 7 and "%" not in ins[0].replace("%s", "")
    assert "100% filed" in ins[1][-1]                       # a literal % travels as a parameter only
    assert store.latest_for("EXM", "sec_companyfacts")["doc_id"] == "acc-1"
    sel = [s for s, _ in sent if s.startswith("SELECT")][-1]
    assert "%s" in sel and "?" not in sel
    monkeypatch.setattr(store, "_ensured_for", None)


def test_store_failure_is_soft(monkeypatch, tmp_db):
    from src.data import db
    from src.filings import store
    monkeypatch.setattr(db, "execute", lambda *a, **k: (_ for _ in ()).throw(RuntimeError("db down")))
    monkeypatch.setattr(db, "query", lambda *a, **k: (_ for _ in ()).throw(RuntimeError("db down")))
    assert store.save({"source": "s", "doc_id": "d", "ticker": "T"}) is False
    assert store.latest_for("T", "s") is None and store.get("s", "d") is None


def test_market_of():
    from src.filings.phase import market_of
    assert market_of("AAPL") == "US" and market_of("BRK.B") == "US" and market_of("BRK-B") == "US"
    assert market_of("7203.T") == "JP" and market_of("285A.T") == "JP"
    assert market_of("0700.HK") is None and market_of("005930.KS") is None and market_of("D05.SI") is None


def test_phase_off_switch(monkeypatch):
    from src.filings import phase
    monkeypatch.setenv("FILING_FACTS", "off")
    monkeypatch.setattr(phase, "facts_for_us", lambda t: pytest.fail("phase must not run when off"))
    st = phase.run_filing_facts({"data": {"tickers": ["AAPL"]}})
    assert st["data"]["filing_facts"] == {}


def test_phase_us_cache_miss_hit_stale(monkeypatch, tmp_db):
    from src.filings import phase, sec_facts
    monkeypatch.setenv("FILING_FACTS", "on")
    monkeypatch.setattr(sec_facts, "resolve_cik", lambda t: "0000000001")
    calls = []
    monkeypatch.setattr(sec_facts, "_default_fetch_json", lambda u: calls.append(u) or _cf())
    st = phase.run_filing_facts({"data": {"tickers": ["EXM"]}})
    assert st["data"]["filing_facts"]["EXM"]["cache"] == "miss" and len(calls) == 1
    st = phase.run_filing_facts({"data": {"tickers": ["EXM"]}})
    assert st["data"]["filing_facts"]["EXM"]["cache"] == "hit" and len(calls) == 1
    # an aged cache row and a failed fetch: the stale row is used
    monkeypatch.setattr(phase, "SEC_CACHE_TTL_S", -1.0)
    monkeypatch.setattr(sec_facts, "_default_fetch_json", lambda u: None)
    st = phase.run_filing_facts({"data": {"tickers": ["EXM"]}})
    assert st["data"]["filing_facts"]["EXM"]["cache"] == "stale"


def test_phase_jp_doc_cache_and_fallback(monkeypatch, tmp_db):
    from src.filings import phase, tdnet_facts
    monkeypatch.setenv("FILING_FACTS", "on")
    url = "https://www.release.tdnet.info/inbs/081220261030561115.zip"
    ref = {"source": "TDnet", "xbrl_url": url, "filing_url": "p.pdf", "period_of_report": "2027-03"}
    calls = []
    monkeypatch.setattr(tdnet_facts, "_default_fetch_bytes", lambda u: calls.append(u) or _toyota_like())
    st = {"data": {"tickers": ["7203.T"], "edgar_filing_refs": {"7203.T": ref}}}
    assert phase.run_filing_facts(st)["data"]["filing_facts"]["7203.T"]["cache"] == "miss"
    st = {"data": {"tickers": ["7203.T"], "edgar_filing_refs": {"7203.T": ref}}}
    assert phase.run_filing_facts(st)["data"]["filing_facts"]["7203.T"]["cache"] == "hit" and len(calls) == 1
    # past TDnet's window (no ref, no tanshin): the newest cached record
    import src.markets.japan_filings as jf
    monkeypatch.setattr(jf, "latest_tanshin", lambda t: None)
    st = {"data": {"tickers": ["7203.T"], "edgar_filing_refs": {}}}
    rec = phase.run_filing_facts(st)["data"]["filing_facts"]["7203.T"]
    assert rec["cache"] == "stale" and rec["shares"]["outstanding"] == 11_778_247_313


def test_phase_exception_is_soft(monkeypatch):
    from src.filings import phase
    monkeypatch.setenv("FILING_FACTS", "on")
    monkeypatch.setattr(phase, "facts_for_us", lambda t: (_ for _ in ()).throw(RuntimeError("boom")))
    st = phase.run_filing_facts({"data": {"tickers": ["AAPL"]}})
    assert st["data"]["filing_facts"] == {}


def test_pipeline_merge_carries_filing_facts():
    from src.pipeline import _merge_front_block
    base = lambda: {"data": {}}                                 # noqa: E731
    edgar = {"data": {"edgar_filing_refs": {"A": {}}, "filing_facts": {"A": {"doc_id": "x"}}}}
    merged = _merge_front_block(base(), base(), base(), edgar, [])
    assert merged["data"]["filing_facts"] == {"A": {"doc_id": "x"}}


# ── reconcile ───────────────────────────────────────────────────────────────

def _filed_us(shares=14_532_182_000, classes=1, form="10-K", currency="USD"):
    return {"source": "sec_companyfacts", "doc_id": "acc", "form": form, "currency": currency, "filed": "2026-11-03",
            "url": "u", "facts": {
                "revenue": [{"value": 478_834e6, "period_end": "2026-09-26", "months": 12}],
                "net_income": [{"value": 132_175e6, "period_end": "2026-09-26", "months": 12}],
                "equity": [{"value": 112_093e6, "period_end": "2026-09-26", "months": None}]},
            "shares": {"outstanding": shares, "as_of": "2026-10-23", "classes": classes}}


ROW = {"period": "2026-09-26", "revenue": 478_834e6, "net_income": 132_175e6, "shareholders_equity": 112_093e6}


def test_reconcile_all_ok():
    from src.filings.reconcile import reconcile
    r = reconcile(ROW, _filed_us(), ticker="AAPL", reported_currency="USD", shares=14_532_200_000,
                  shares_source="quote_current_basic")
    assert r["status"] == "ok" and not r["flags"] and r["withhold"] is None
    assert {k: v["status"] for k, v in r["fields"].items()} == {
        "revenue": "ok", "net_income": "ok", "equity": "ok", "shares": "ok"}


def test_reconcile_flags_unit_defect_sign_flip():
    from src.filings.reconcile import reconcile
    row = {**ROW, "revenue": 478_834e6 * 1.01, "net_income": -132_175e6, "shareholders_equity": 112_093e3}
    r = reconcile(row, _filed_us(), ticker="AAPL", reported_currency="USD", shares=14_532_200_000,
                  shares_source="quote_current_basic")
    f = r["fields"]
    assert f["revenue"]["status"] == "flag" and f["revenue"]["override_candidate"] is False
    assert f["net_income"]["status"] == "flag" and "sign" in f["net_income"]["note"]
    assert f["equity"]["status"] == "unit_defect" and f["equity"]["unit"] == "/1,000"
    assert r["status"] == "unit_defect" and len(r["flags"]) == 3 and r["withhold"] is None
    assert r["overrides"] == {}                              # flag-only by default (D3)


def test_reconcile_not_comparable_period_and_currency():
    from src.filings.reconcile import reconcile
    r = reconcile({**ROW, "period": "2026-03-31"}, _filed_us(), ticker="X", reported_currency="USD")
    assert r["fields"]["revenue"]["status"] == "not_comparable" and "2026-03-31" in r["fields"]["revenue"]["note"]
    r2 = reconcile(ROW, _filed_us(), ticker="X", reported_currency="CNY")
    assert r2["fields"]["revenue"]["status"] == "not_comparable"
    assert reconcile(ROW, None, ticker="X", reported_currency="USD")["status"] == "not_run"


def test_reconcile_shares_withhold_and_explanations(monkeypatch):
    from src.filings.reconcile import reconcile
    kw = dict(ticker="EXM", reported_currency="USD")
    r = reconcile(ROW, _filed_us(), shares=14_532_182_000 * 1.20, shares_source="line_items", **kw)
    assert r["fields"]["shares"]["status"] == "withhold" and r["status"] == "withhold"
    assert r["withhold"]["code"] == "filing_reconciliation_failed" and "20.0%" in r["withhold"]["reason"]
    for src in ("common_plus_preferred", "owner_as_converted"):
        r = reconcile(ROW, _filed_us(), shares=14_532_182_000 * 1.20, shares_source=src, **kw)
        assert r["fields"]["shares"]["status"] == "flag" and r["withhold"] is None
    from src.markets.china import AH_SHARES_SOURCE
    r = reconcile(ROW, _filed_us(), shares=14_532_182_000 * 1.5, shares_source=AH_SHARES_SOURCE, **kw)
    assert r["withhold"] is None and "A+H" in r["fields"]["shares"]["note"]
    r = reconcile(ROW, _filed_us(classes=3), shares=14_532_182_000 * 0.5, shares_source="line_items", **kw)
    assert r["withhold"] is None and "multi-class" in r["fields"]["shares"]["note"]
    # a unit error in the divisor withholds too
    r = reconcile(ROW, _filed_us(), shares=14_532_182, shares_source="line_items", **kw)
    assert r["fields"]["shares"]["status"] == "unit_defect" and r["withhold"] is not None
    # 5%: a flag, not a withhold; diluted divisor compared on basic
    r = reconcile(ROW, _filed_us(), shares=14_532_182_000 * 1.05, shares_source="line_items", **kw)
    assert r["fields"]["shares"]["status"] == "flag" and r["withhold"] is None
    r = reconcile(ROW, _filed_us(), shares=14_532_182_000 * 1.02, shares_source="quote_current_diluted",
                  shares_dilution=1.02, **kw)
    assert r["fields"]["shares"]["status"] == "ok"


def test_reconcile_adr_ratio(monkeypatch):
    import src.data.dual_listings as dl
    from src.filings.reconcile import reconcile
    monkeypatch.setattr(dl, "ads_ratio", lambda t: 8 if t == "BABA" else None)
    f = _filed_us(shares=19_000_000_000, form="20-F", currency="CNY")
    r = reconcile({}, f, ticker="BABA", reported_currency="CNY", shares=2_375_000_000, shares_source="line_items")
    assert r["fields"]["shares"]["status"] == "ok" and "ADR ratio 8" in r["fields"]["shares"]["note"]
    r = reconcile({}, f, ticker="OTHER", reported_currency="CNY", shares=2_375_000_000, shares_source="line_items")
    assert r["fields"]["shares"]["status"] == "not_comparable" and r["withhold"] is None


def test_reconcile_override_switch(monkeypatch):
    from src.filings.reconcile import reconcile
    monkeypatch.setenv("RECONCILE_OVERRIDE", "on")
    row = {**ROW, "revenue": 478_834e6 * 1.05, "shareholders_equity": 112_093e3}
    r = reconcile(row, _filed_us(), ticker="X", reported_currency="USD", shares=14_532_182_000,
                  shares_source="quote_current_basic")
    assert r["fields"]["revenue"]["status"] == "override" and r["overrides"]["revenue"] == 478_834e6
    assert r["overrides"]["equity"] == 112_093e6
    # owner, 2026-12-04: with overrides on, an unexplained share gap up to 15% takes the filed count
    r = reconcile(ROW, _filed_us(), ticker="X", reported_currency="USD", shares=14_532_182_000 * 1.1,
                  shares_source="line_items")
    assert r["withhold"] is None and r["overrides"]["shares"] == 14_532_182_000
    # ...past 15% with no explanation and no split ratio, neither count is safe to divide by
    r = reconcile(ROW, _filed_us(), ticker="X", reported_currency="USD", shares=14_532_182_000 * 1.3,
                  shares_source="line_items")
    assert r["withhold"] is not None and "shares" not in r["overrides"]


def test_reconcile_jp_shares_only_when_periods_differ():
    """A Q2 tanshin vs FMP's March annual row: flows are not comparable, equity matches the prior year end."""
    from src.filings.reconcile import reconcile
    from src.filings.tdnet_facts import record_from_summary
    from src.filings.tdnet_xbrl import parse_tdnet_summary_xbrl
    rec = record_from_summary(parse_tdnet_summary_xbrl(_toyota_like()), {"xbrl_url": "https://h/inbs/1.zip"})
    row = {"period": "2026-03-31", "revenue": 48e12, "net_income": 4.7e12, "shareholders_equity": 39_918_854e6}
    r = reconcile(row, rec, ticker="7203.T", reported_currency="JPY", shares=11_778_259_853,
                  shares_source="quote_current_basic")
    f = r["fields"]
    assert f["revenue"]["status"] == "not_comparable" and f["net_income"]["status"] == "not_comparable"
    assert f["equity"]["status"] == "ok" and f["shares"]["status"] == "ok"
    # the FY weighted average as divisor (13,033m) is a flag, not a withhold (10.7%)
    r = reconcile(row, rec, ticker="7203.T", reported_currency="JPY", shares=13_033_161_110,
                  shares_source="line_items")
    assert r["fields"]["shares"]["status"] == "flag" and r["withhold"] is None


def test_input_checks_carry_filed_comparisons():
    from src.data.input_reconciliation import check_filed_figures, reconcile as irc
    from src.filings.reconcile import reconcile
    fr = reconcile({**ROW, "revenue": 478_834e6 * 1.01}, _filed_us(), ticker="X", reported_currency="USD",
                   shares=14_532_182_000, shares_source="quote_current_basic")
    checks = check_filed_figures(fr)
    by = {c["field"]: c["status"] for c in checks}
    assert by == {"revenue": "fail", "net_income": "pass", "equity": "pass", "shares": "pass"}
    out = irc({}, shares=None, filing_reconciliation=fr)
    assert any("revenue matches the company's filing" in f for f in out["flags"])
    assert check_filed_figures(None) == [] and check_filed_figures({"fields": {"revenue": {"status": "not_run"}}}) == []


# ── citation honesty (D1) ───────────────────────────────────────────────────

AAPL_FACTS = {"source": "sec_companyfacts", "doc_id": "0000320193-26-000026", "form": "10-K", "currency": "USD",
              "url": "https://www.sec.gov/Archives/edgar/data/320193/000032019326000026/", "entity": "Apple Inc.",
              "facts": {"revenue": [{"value": 478_834e6, "period_end": "2026-09-26", "months": 12, "fy": 2026,
                                     "concept": "us-gaap:Revenue"}],
                        "net_income": [{"value": 132_175e6, "period_end": "2026-09-26", "months": 12, "fy": 2026}]},
              "shares": {"outstanding": 14_532_182_000, "as_of": "2026-10-23"}}


@pytest.mark.parametrize("claim,date,ok", [
    ("FY2026 revenue $478.8B", "", True),
    ("Revenue of $478.83 billion in fiscal 2026", "", True),
    ("Net income $132.2bn", "FY2026", True),
    ("FY2026 revenue $470B", "", False),                    # 1.8% off
    ("FY2025 revenue $478.8B", "", False),                  # another year
    ("Revenue $478.8B", "", False),                         # no period, no match
    ("FY2026 revenue ¥478.8B", "", False),                  # another currency
    ("FY2026 gross margin 46.2%", "", False),               # no metric family the filing states
    ("Shares outstanding 14.53bn as of October 2026", "", True),
])
def test_match_claim(claim, date, ok):
    from src.filings.verify import match_claim
    assert bool(match_claim({"claim": claim, "date": date}, AAPL_FACTS)) is ok


def test_match_claim_japanese_scale_words():
    from src.filings.verify import match_claim
    facts = {"currency": "JPY", "facts": {"revenue": [{"value": 26_962_462e6, "period_end": "2026-09-30",
                                                        "months": 6}]}}
    assert match_claim({"claim": "売上 26.96兆円 2026年9月中間期"}, facts)
    assert match_claim({"claim": "Revenue ¥26,962,462 million H1 FY2026"}, facts)   # March FY: FY2026 = 2026-27


def test_apply_verification_demotes_label_based_and_keeps_server_citations():
    from src.filings.verify import apply_verification
    reg = [
        {"claim": "FY2026 revenue $478.8B", "verified": True, "source_type": "10-K"},
        {"claim": "Services margin 75%", "verified": True, "source_type": "10-K", "source_name": "Apple 10-K"},
        {"claim": "Apple's strategy", "verified": True, "source_type": "10-K"},
        {"claim": "snippet", "verified": True, "verification": "matched_server_citation", "url": "https://n"},
    ]
    counts = apply_verification(reg, AAPL_FACTS)
    assert [e["verified"] for e in reg] == [True, False, False, True]
    assert [e["verification"] for e in reg] == ["matched_filing", "unmatched", "not_numeric",
                                                "matched_server_citation"]
    assert reg[0]["url"] == AAPL_FACTS["url"] and "SEC EDGAR" in reg[0]["source_document"]
    assert counts == {"matched_filing": 1, "unmatched": 1, "not_numeric": 1, "matched_server_citation": 1}
    reg2 = [{"claim": "FY2026 revenue $478.8B", "verified": True}]
    apply_verification(reg2, None)                           # no filed facts: nothing is verified
    assert reg2[0]["verified"] is False


def test_apply_to_state_covers_registry_map_and_footnotes():
    from src.filings.verify import apply_to_state
    reg = [{"claim": "FY2026 revenue $478.8B", "verified": True}]
    other = [{"claim": "Revenue $1B FY2026", "verified": True}]
    fn = [{"ref_id": 1, "claim": "", "verified": True, "url": "x"}]
    st = {"data": {"tickers": ["AAPL", "MSFT"], "primary_ticker": "AAPL", "citation_registry": reg,
                   "deep_research_map": {"AAPL": {"citation_registry": reg}, "MSFT": {"citation_registry": other}},
                   "industry_footnotes": fn, "filing_facts": {"AAPL": AAPL_FACTS}}}
    out = apply_to_state(st)
    assert reg[0]["verified"] is True and other[0]["verified"] is False and fn[0]["verified"] is False
    assert out["AAPL"] == {"matched_filing": 1} and out["MSFT"] == {"unmatched": 1}


def test_citation_auditor_has_no_keyword_upgrade(monkeypatch):
    import src.agents.analysis.citation_auditor as ca
    from src.data.models import CitationAuditOutput
    seen = {}

    def fake_llm(prompt, **kw):
        seen["prompt"] = str(prompt)
        return CitationAuditOutput(hallucination_flags=[], primary_source_gaps=[], audit_score=7)
    monkeypatch.setattr(ca, "call_llm", fake_llm)
    reg = [{"ref_id": 1, "claim": "FY2026 revenue grew strongly", "source_type": "web_search", "verified": False},
           {"ref_id": 2, "claim": "FY2026 revenue $478.8B", "source_type": "knowledge_base", "verified": False}]
    st = {"data": {"tickers": ["AAPL"], "citation_registry": reg, "filing_facts": {"AAPL": AAPL_FACTS},
                   "edgar_filing_refs": {"AAPL": {"accession_number": "a", "filing_type": "10-K",
                                                  "filing_url": "https://f"}}}}
    ca.run_citation_auditor(st)
    assert reg[0]["verified"] is False                       # a keyword is no longer a verification
    assert reg[1]["verified"] is True and reg[1]["verification"] == "matched_filing"
    assert "VERIFIED-FILED" in seen["prompt"]


def test_deep_research_prompt_never_asks_for_verified_true():
    import inspect
    import src.agents.industry.deep_research as dr
    src = inspect.getsource(dr._extract_citation_registry) + dr._REGISTRY_EXTRACTION_PROMPT
    assert "verified=true" not in src and "verified: true ONLY" not in src
    body = inspect.getsource(dr)
    assert "[PRIMARY SOURCE: {_co_name}" not in body


# ── the DCF: reconciliation on the payload, the share withhold through the unrated path ──

@pytest.fixture
def _live_clock_after():
    yield
    from src.memory.golden_replay import unfreeze_clock
    unfreeze_clock()


@pytest.mark.slow
@pytest.mark.usefixtures("_live_clock_after")
def test_dcf_reconciles_against_filed_facts_and_withholds_on_an_unexplained_share_gap():
    from src.memory.golden_replay import replay_fixture
    base = replay_fixture("AAPL")
    assert base["ok"]
    e0 = base["entry"]
    assert e0["input_reconciliation"]["status"] == "not_run"          # no filed facts in the fixture
    assert e0["rating_state"]["state"] == "rated"
    # the filed count = the divisor (a diluted divisor is compared on basic, which stays within 15% of it)
    sh = float(e0["shares_outstanding"])
    filed = {"source": "sec_companyfacts", "doc_id": "acc", "form": "10-K", "currency": "USD", "filed": "2026-11-03",
             "url": "u", "facts": {}, "shares": {"outstanding": sh, "as_of": "2026-10-23", "classes": 1}}
    ok = replay_fixture("AAPL", state_patch={"filing_facts": {"AAPL": filed}})
    e1 = ok["entry"]
    assert e1["input_reconciliation"]["fields"]["shares"]["status"] in ("ok", "flag")   # within 15% either way
    assert e1["input_reconciliation"]["withhold"] is None
    assert e1["rating_state"]["state"] == "rated"
    assert e1["base"]["intrinsic_value"] == e0["base"]["intrinsic_value"]   # flag-only: nothing moved
    bad = {**filed, "shares": {**filed["shares"], "outstanding": sh * 0.6}}
    wh = replay_fixture("AAPL", state_patch={"filing_facts": {"AAPL": bad}})
    e2 = wh["entry"]
    assert e2["input_reconciliation"]["withhold"]["code"] == "filing_reconciliation_failed"
    assert e2["rating_state"]["state"] == "unrated" and e2["rating_state"]["code"] == "filing_reconciliation_failed"
    assert e2["base"]["intrinsic_value"] is None
    assert any(c.get("field") == "shares" and c["status"] == "fail" for c in e2["input_checks"]["checks"])


# ── surfaces: workbook Data Gaps / Checks, report disclosures ──

def _recon_flagged():
    from src.filings.reconcile import reconcile
    return reconcile({**ROW, "revenue": 478_834e6 * 1.01}, _filed_us(), ticker="TEST", reported_currency="USD",
                     shares=14_532_182_000, shares_source="quote_current_basic")


def test_workbook_lists_filed_figure_checks():
    from openpyxl import load_workbook
    from src.utils.valuation_workbook import build_workbook
    from tests.test_valuation_workbook import _run, _statements
    run = _run()
    run["data"]["dcf_range"]["TEST"]["input_reconciliation"] = _recon_flagged()
    wb = load_workbook(io.BytesIO(build_workbook(run, "TEST", load_statements=_statements)))
    gaps = [str(c.value) for row in wb["Data Gaps"].iter_rows() for c in row if c.value]
    assert any("Filed-figure check, Revenue" in g for g in gaps)
    checks = [[c.value for c in row] for row in wb["Checks"].iter_rows()]
    info = [r for r in checks if r[0] == "Information" and str(r[1]) == "Filed figures"]
    assert {str(r[4]) for r in info} >= {"flag", "ok"} and all(r[5] == "info" for r in info)


def test_disclosures_name_the_filing_and_list_the_failed_check():
    from src.data.input_reconciliation import reconcile as irc
    from src.utils.report_disclosures import build_report_disclosures, data_limitations
    fr = _recon_flagged()
    dcf = {"input_reconciliation": fr, "input_checks": irc({}, shares=None, filing_reconciliation=fr)}
    data = {"decisions": {"TEST": {}}, "dcf_range": {"TEST": dcf},
            "filing_facts": {"TEST": {"source": "sec_companyfacts", "form": "10-K", "filed": "2026-11-03",
                                      "url": "https://www.sec.gov/x"}}}
    d = build_report_disclosures(data, "TEST")
    assert any(s.startswith("SEC EDGAR (XBRL company facts): 10-K filed 2026-11-03") for s in d["data_sources"])
    assert any("revenue matches the company's filing" in x for x in data_limitations(data, "TEST"))
