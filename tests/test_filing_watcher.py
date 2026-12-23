"""Filing and event watcher (owner, 2026-12-02): every primary source maps to one event shape, routine filings never
reach the model, the judge's verdict is stored once, and a material filing shows on the report, rides into the next
run, and reaches the steward."""
from __future__ import annotations

from datetime import date, datetime, timedelta, timezone

import pytest

from src.data import db
from src.filings import events as ev


@pytest.fixture()
def temp_db(monkeypatch, tmp_path):
    monkeypatch.delenv("DATABASE_URL", raising=False)
    monkeypatch.delenv("FILING_WATCH", raising=False)
    monkeypatch.setenv("RUN_ARCHIVE_PATH", str(tmp_path / "run_archive.db"))
    db.close_all_connections()
    yield
    db.close_all_connections()


SINCE = date(2026, 11, 28)


# ── classification ─────────────────────────────────────────────────────────

def test_sec_items_and_forms_grade_by_their_strongest_item():
    assert ev.classify_sec("8-K", ["2.02", "9.01"]) == ("high", "results")
    assert ev.classify_sec("8-K", ["5.07"]) == ("routine", "governance")
    assert ev.classify_sec("8-K", ["4.02"]) == ("high", "restatement")
    assert ev.classify_sec("4", []) == ("routine", "routine")
    assert ev.classify_sec("SC 13G/A", []) == ("routine", "routine")
    assert ev.classify_sec("NT 10-K", []) == ("high", "late_filing")
    assert ev.classify_sec("10-Q", []) == ("medium", "periodic")


@pytest.mark.parametrize("rules,title,want", [
    (ev._HK_RULES, "PROFIT WARNING", ("high", "guidance")),
    (ev._HK_RULES, "Next Day Disclosure Return", ("routine", "routine")),
    (ev._HK_RULES, "ANNOUNCEMENT OF INTERIM RESULTS FOR THE SIX MONTHS", ("high", "results")),
    (ev._HK_RULES, "內幕消息", ("high", "guidance")),
    (ev._HK_RULES, "Financial Statements/ESG Information - [Interim/Half-Year Report] FISCAL YEAR 2027 INTERIM REPORT",
     ("routine", "periodic_report")),
    (ev._JP_RULES, "2027年3月期 業績予想の修正に関するお知らせ", ("high", "guidance")),
    (ev._JP_RULES, "（訂正）2027年3月期 第2四半期決算短信", ("routine", "routine")),
    (ev._JP_RULES, "自己株式の取得状況に関するお知らせ", ("routine", "routine")),
    (ev._JP_RULES, "自己株式の取得に係る事項の決定に関するお知らせ", ("medium", "capital")),
    (ev._HK_RULES, "Announcements and Notices - [Overseas Regulatory Announcement - Other] Transaction in own shares",
     ("routine", "routine")),
    (ev._KR_RULES, "연결재무제표기준영업(잠정)실적(공정공시)", ("high", "results")),
    (ev._KR_RULES, "임원ㆍ주요주주특정증권등소유상황보고서", ("routine", "routine")),
    (ev._KR_RULES, "기업가치제고계획(자율공시)", ("high", "guidance")),
    (ev._CN_RULES, "2026年度业绩预告", ("high", "guidance")),
    (ev._CN_RULES, "关于收到中国证监会立案告知书的公告", ("high", "distress")),
    (ev._CN_RULES, "独立董事关于第八届董事会的独立意见", ("routine", "routine")),
])
def test_title_rules(rules, title, want):
    assert ev.classify(rules, title) == want


def test_market_routing():
    assert [ev.market_of(t) for t in ("AAPL", "00005.HK", "7203.T", "005930.KS", "600519.SS", "D05.SI", "BRK.B")] == \
        ["US", "HK", "JP", "KR", "CN", "SG", "US"]


# ── adapters ───────────────────────────────────────────────────────────────

def test_sec_submissions_become_events():
    doc = {"filings": {"recent": {
        "form": ["8-K", "4", "10-Q", "8-K"], "filingDate": ["2026-12-01", "2026-11-30", "2026-11-29", "2026-11-01"],
        "accessionNumber": ["0000320193-26-000101", "0000320193-26-000100", "0000320193-26-000099", "x"],
        "primaryDocument": ["a8k.htm", "form4.xml", "q.htm", "old.htm"],
        "acceptanceDateTime": ["2026-12-01T21:05:11.000Z", "2026-11-30T22:00:00.000Z", "2026-11-29T12:00:00.000Z", ""],
        "items": ["2.02,9.01", "", "", "8.01"], "primaryDocDescription": ["8-K", "", "10-Q", ""]}}}
    out = ev.sec_events("AAPL", SINCE, fetch_json=lambda u: doc, cik="0000320193")
    assert [(e["form"], e["signal"]) for e in out] == [("8-K", "high"), ("4", "routine"), ("10-Q", "medium")]
    e = out[0]
    assert e["event_id"] == "SEC EDGAR:0000320193-26-000101" and e["items"] == ["2.02", "9.01"]
    assert e["url"] == "https://www.sec.gov/Archives/edgar/data/320193/000032019326000101/a8k.htm"
    assert e["filed_at"] == "2026-12-01T21:05:11"


def test_hkex_rows_convert_hkt_to_utc_and_drop_old():
    rows = [{"date": "01/12/2026 16:45", "title": "PROFIT WARNING", "url": "https://www1.hkexnews.hk/x/2026120100123.pdf",
             "category": "Announcements and Notices - [Inside Information]"},
            {"date": "20/11/2026 12:00", "title": "Monthly Return", "url": "https://h/old.pdf"}]
    out = ev.hk_events("00005.HK", SINCE, search=lambda code, category, max_results: rows)
    assert len(out) == 1 and out[0]["filed_at"] == "2026-12-01T08:45:00" and out[0]["signal"] == "high"


def test_tdnet_one_day_page_serves_every_covered_name():
    def day(d):
        return [{"code5": "72030", "time": "15:00", "title": "業績予想の修正に関するお知らせ", "pdf_url": f"https://t/{d}a.pdf"},
                {"code5": "99990", "time": "15:00", "title": "決算短信", "pdf_url": f"https://t/{d}b.pdf"}]
    out = ev.jp_events(["7203.T"], date(2026, 12, 1), today=date(2026, 12, 2), day_rows=day)
    assert [e["ticker"] for e in out] == ["7203.T", "7203.T"]
    assert out[0]["filed_at"] == "2026-12-01T06:00:00" and out[0]["signal"] == "high"


def test_dart_list_rows():
    class R:
        status_code = 200

        def json(self):
            return {"status": "000", "list": [
                {"report_nm": "연결재무제표기준영업(잠정)실적(공정공시)", "rcept_no": "20261201000123", "rcept_dt": "20261201"},
                {"report_nm": "임원ㆍ주요주주특정증권등소유상황보고서", "rcept_no": "20261130000999", "rcept_dt": "20261130"}]}

    out = ev.kr_events("005930.KS", SINCE, get=lambda path, params: R(),
                       corp_codes=lambda: {"005930": {"corp_code": "00126380"}})
    assert [(e["signal"], e["category"]) for e in out] == [("high", "results"), ("routine", "routine")]
    assert out[0]["url"].endswith("rcpNo=20261201000123")


def test_cninfo_announcements():
    ms = datetime(2026, 12, 1, 10, 0, tzinfo=timezone.utc).timestamp() * 1000
    res = {"announcements": [{"announcementTitle": "贵州茅台<em>2026年度业绩预告</em>", "announcementTime": ms,
                              "adjunctUrl": "finalpage/2026-12-01/1.PDF", "announcementId": "1222"}]}
    out = ev.cn_events("600519.SS", SINCE, post=lambda p, d: res, org={"code": "600519", "org_id": "gssh0600519"})
    assert out[0]["title"] == "贵州茅台2026年度业绩预告" and out[0]["signal"] == "high"
    assert out[0]["filed_at"] == "2026-12-01T10:00:00"


def test_a_failing_source_returns_nothing():
    def boom(*a, **k):
        raise ConnectionError("down")
    assert ev.sec_events("AAPL", SINCE, fetch_json=boom, cik="1") == []
    assert ev.hk_events("00005.HK", SINCE, search=boom) == []


# ── the judge ──────────────────────────────────────────────────────────────

def _e(i, signal="high", ticker="AAPL"):
    return ev._event(ticker, "SEC EDGAR", "8-K", f"filing {i}", None, f"2026-12-01T0{i}:00:00", doc_id=str(i), signal=signal,
                     category="results")


def test_routine_never_reaches_the_model_and_the_verdict_maps_back():
    seen = {}

    def llm(system, human):
        seen["human"] = human
        return {"judgements": [{"index": 0, "material": True, "severity": "high", "drivers": ["revenue", "bogus"],
                                "why": "Q3 beat; FY guide raised.", "direction": "positive"}]}

    out = ev.judge("AAPL", {"run_at": "2026-11-01", "target": 250}, [_e(1), _e(2, "routine")], llm=llm)
    assert "filing 2" not in seen["human"] and "Respond in JSON" in ev.judge_prompt("AAPL", None, [_e(1)])[0]
    assert out[0]["material"] and out[0]["drivers"] == ["revenue"] and out[0]["severity"] == "high"
    assert out[1]["material"] is False


def test_a_failed_judge_falls_back_to_the_filing_type():
    out = ev.judge("AAPL", None, [_e(1), _e(2, "medium")], llm=lambda s, h: (_ for _ in ()).throw(TimeoutError()))
    assert out[0]["material"] is True and out[0]["fallback"] and "classified by filing type" in out[0]["why"]
    assert out[1]["material"] is False


# ── the service: poll, report, next run, steward ───────────────────────────

def _fake_sources(events):
    return {"US": lambda t, since: [e for e in events if e["ticker"] == t], "HK": lambda t, s: [], "KR": lambda t, s: [],
            "CN": lambda t, s: [], "JP": lambda ts, s: []}


def _judge_material(ticker, prior, events):
    return [{**e, "material": e["signal"] == "high", "severity": "high", "why": f"why {e['title']}", "drivers": ["revenue"],
             "direction": "positive"} if e["signal"] != "routine" else {**e, "material": False} for e in events]


def test_poll_stores_once_and_feeds_the_report_the_next_run_and_the_steward(temp_db):
    from app.backend.services import filing_watcher as fw
    from src.memory import user_development as ud
    from src.monitoring import steward
    evs = [_e(1), _e(2, "routine"), _e(3, "medium")]
    r1 = fw.poll(tickers=["AAPL"], since=SINCE, sources=_fake_sources(evs), judge_fn=_judge_material,
                 prior_fn=lambda t: None, enrich=lambda e: e)
    assert (r1["found"], r1["new"], r1["judged"], r1["material"]) == (3, 3, 2, 1)
    r2 = fw.poll(tickers=["AAPL"], since=SINCE, sources=_fake_sources(evs), judge_fn=_judge_material,
                 prior_fn=lambda t: None, enrich=lambda e: e)
    assert r2["new"] == 0                                   # stored once, never judged twice

    payload = {"decisions": {"AAPL": {"research_view": {"research_rating": "NEUTRAL"}}},
               "data": {"decisions": {"AAPL": {"research_view": {}}}}}
    fw.attach_to_payload(payload, "2026-11-30T00:00:00")
    w = payload["decisions"]["AAPL"]["research_view"]["filing_watch"]
    assert payload["data"]["decisions"]["AAPL"]["research_view"]["filing_watch"] == w          # the PDF's copy
    assert w["count"] == 1 and w["events"][0]["why"] == "why filing 1"
    later = {"decisions": {"AAPL": {"research_view": {}}}}
    fw.attach_to_payload(later, "2026-12-02T00:00:00")       # a report made after the filing shows nothing
    assert "filing_watch" not in later["decisions"]["AAPL"]["research_view"]

    dev = fw.development_for("AAPL", "2026-11-30T00:00:00")
    assert dev["kind"] == "filing" and dev["sources"][0]["fact"] == "why filing 1"
    delta = ud.merge_all({}, {"AAPL": [dev]})["AAPL"]
    assert delta["material"] and delta["events"][0]["source"] == "filing"
    assert delta["snippets"].startswith("REGULATORY FILING(S)") and delta["filing_development"]["headline"]
    assert "NEW REGULATORY FILING" in ud.research_brief(delta)

    fs = steward.material_filings_after("AAPL", "2026-11-30T00:00:00")
    assert len(fs) == 1
    v = {"ticker": "AAPL", "run_at": "2026-11-30T00:00:00", "valued": True, "static_fields": []}
    causes = steward.rerun_causes(v, comps_age=lambda ex: 1.0, scopes=[], ready={}, warn_days=8.0, filings=fs)
    assert [c["code"] for c in causes] == ["material_filing"]


def test_news_items_carry_the_verdict_and_skip_routine():
    from app.backend.services import filing_watcher as fw
    items = fw.to_news_items([{**_e(1), "material": True, "why": "Q3 beat"}, {**_e(2, "routine")}])
    assert len(items) == 1 and items[0]["summary"] == "Material: Q3 beat" and items[0]["source_tier"] == "regulatory"


def test_kill_switch(temp_db, monkeypatch):
    from app.backend.services import filing_watcher as fw
    monkeypatch.setenv("FILING_WATCH", "off")
    assert fw.poll(tickers=["AAPL"]) == {"enabled": False}
    p = {"decisions": {"AAPL": {"research_view": {}}}}
    assert fw.attach_to_payload(p, "2026-01-01T00:00:00") == p and "filing_watch" not in p["decisions"]["AAPL"]["research_view"]


def test_wording_says_filing_not_reader():
    from src.agents.pm.reader_text import material_update_sentence
    s = material_update_sentence({"status": "amended", "events": [{"headline": "8-K items 2.02"}],
                                  "user_development": {"headline": "x", "kind": "filing"}})
    assert s.startswith("Updated for the company's filing")


def test_covered_tickers_are_canonical_and_deduplicated(monkeypatch):
    from app.backend.services import filing_watcher as fw, news_ingest
    monkeypatch.setattr(news_ingest, "watched_tickers", lambda recent_days, limit: ["9988.HK", "09988.HK", "zts", "285A.T"])
    monkeypatch.setattr(fw, "holdco_template_tickers", lambda: [])
    monkeypatch.setattr(fw, "universe_tickers", lambda: [])
    assert fw.covered_tickers() == ["09988.HK", "ZTS", "285A.T"]


# ── holdco templates are always covered (owner, 2026-12-02) ────────────────

def _repo_template_tickers():
    from src.agents.analysis import holdco_sotp as hs
    return sorted((hs._load().get("templates") or {}))


def test_every_holdco_template_ticker_is_covered_even_without_a_report(monkeypatch):
    from app.backend.services import filing_watcher as fw, news_ingest
    from src.tools.ticker_canonical import canonical_ticker
    monkeypatch.setattr(news_ingest, "watched_tickers", lambda recent_days, limit: ["AAPL"])
    tpl = _repo_template_tickers()
    assert len(tpl) >= 20
    cov = fw.covered_tickers()
    assert cov[0] == "AAPL" and len(cov) == len(set(cov))
    for t in tpl:
        assert (canonical_ticker(t) or t).upper() in cov, t


def test_template_tickers_dedupe_against_the_watchlist_spelling(monkeypatch):
    from app.backend.services import filing_watcher as fw, news_ingest
    monkeypatch.setattr(news_ingest, "watched_tickers", lambda recent_days, limit: ["941.HK", "bidu"])
    monkeypatch.setattr(fw, "holdco_template_tickers", lambda: ["00941.HK", "BIDU", "028260.KS"])
    monkeypatch.setattr(fw, "universe_tickers", lambda: [])
    assert fw.covered_tickers() == ["00941.HK", "BIDU", "028260.KS"]


def test_template_tickers_unreadable_leaves_the_watchlist(monkeypatch):
    from app.backend.services import filing_watcher as fw, news_ingest
    from src.monitoring import holdco_refresh as hr
    monkeypatch.setattr(news_ingest, "watched_tickers", lambda recent_days, limit: ["ZTS"])
    monkeypatch.setattr(hr, "live_templates", lambda: (_ for _ in ()).throw(RuntimeError("bad file")))
    monkeypatch.setattr(fw, "universe_tickers", lambda: [])
    assert fw.covered_tickers() == ["ZTS"]


def test_template_tickers_route_to_their_exchange_poller(monkeypatch):
    """Every repo template routes to a primary-source poller in the spelling that poller expects (HK 5-digit .HK,
    KR 6-digit .KS, US bare symbol); SG has no poller and is skipped by design. JP / CN template keys (none yet)
    route too."""
    from app.backend.services import filing_watcher as fw, news_ingest
    monkeypatch.setattr(news_ingest, "watched_tickers", lambda recent_days, limit: [])
    monkeypatch.setattr(fw, "holdco_template_tickers", lambda: _repo_template_tickers() + ["9984.T", "600519.SS"])
    monkeypatch.setattr(fw, "universe_tickers", lambda: [])
    seen: dict[str, list] = {"US": [], "HK": [], "KR": [], "CN": [], "JP": []}

    def rec(m):
        return lambda t, since: seen[m].append(t) or []

    fw.collect(fw.covered_tickers(), SINCE, sources={m: rec(m) for m in seen})
    tpl = _repo_template_tickers()
    assert seen["US"] == ["BIDU"]
    assert sorted(seen["HK"]) == sorted(t for t in tpl if t.endswith(".HK"))
    assert all(len(t.split(".")[0]) == 5 for t in seen["HK"])
    assert sorted(seen["KR"]) == sorted(t for t in tpl if t.endswith(".KS"))
    assert sorted(seen["CN"]) == ["600519.SS", "603019.SS"] and seen["JP"] == [["9984.T"]]
    routed = {t for v in seen.values() for x in v for t in (x if isinstance(x, list) else [x])}
    assert {t for t in tpl if not t.endswith(".SI")} <= routed
    assert not any(t.endswith(".SI") for t in routed)


def test_a_periodic_report_for_a_template_ticker_raises_the_review_issue(temp_db, monkeypatch):
    """End to end: the watcher (template tickers in scope) stores a DART quarterly report for 028260.KS, and the holdco
    refresh's review-due detector reads it from filing_events."""
    from app.backend.services import filing_watcher as fw, news_ingest
    from src.monitoring import holdco_refresh as hr
    monkeypatch.setattr(news_ingest, "watched_tickers", lambda recent_days, limit: [])
    monkeypatch.setattr(fw, "holdco_template_tickers", lambda: ["028260.KS"])
    monkeypatch.setattr(fw, "universe_tickers", lambda: [])
    dart = ev._event("028260.KS", "DART", "", "분기보고서 (2026.09)", None, "2026-11-30T09:00:00", doc_id="r1",
                     signal="routine", category="periodic_report")
    src = {"US": lambda t, s: [], "HK": lambda t, s: [], "CN": lambda t, s: [], "JP": lambda ts, s: [],
           "KR": lambda t, s: [dart] if t == "028260.KS" else []}
    r = fw.poll(since=SINCE, sources=src, judge_fn=_judge_material, prior_fn=lambda t: None, enrich=lambda e: e)
    assert r["tickers"] == 1 and r["new"] == 1
    filed = hr.periodic_filings_since("028260.KS", date(2026, 11, 20))
    assert [f["title"] for f in filed] == ["분기보고서 (2026.09)"]
    fs = hr.review_findings({"028260.KS": {"built_as_of": "2026-11-20"}}, date(2026, 12, 2))
    assert fs and fs[0]["kind"] == hr.KIND_REVIEW and "분기보고서" in fs[0]["title"]
