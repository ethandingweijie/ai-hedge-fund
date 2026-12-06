"""News terminal + earnings calendar (owner, 2026-12-06).

The terminal reads only what the watchers store: news_items clustered into stories (with the material-event
watcher's verdict when it has one) and non-routine filing_events. Importance is a disclosed rule -- a judged material
verdict always outranks an unjudged story. The calendar reads FMP's per-symbol earnings rows and flags a results
filing before the provider posts the actual.
"""
from __future__ import annotations

from datetime import date, datetime

import pytest

from src.data import db
from tests.test_news_event_watcher import NVDA, _items


@pytest.fixture()
def temp_db(monkeypatch, tmp_path):
    monkeypatch.delenv("DATABASE_URL", raising=False)
    monkeypatch.delenv("FILING_WATCH", raising=False)
    monkeypatch.delenv("NEWS_EVENT_WATCH", raising=False)
    monkeypatch.setenv("RUN_ARCHIVE_PATH", str(tmp_path / "run_archive.db"))
    db.close_all_connections()
    from app.backend.services import news_store, news_terminal, earnings_board
    news_store._tables_ready_key = None
    news_terminal._CACHE.clear()
    earnings_board._ready = False
    monkeypatch.setattr(news_terminal, "_report_links", lambda tickers: {})
    yield
    db.close_all_connections()
    news_store._tables_ready_key = None
    earnings_board._ready = False


NOW = datetime(2026, 12, 4, 23, 0)


def _seed_news_and_judge():
    from app.backend.services import news_store, news_event_watcher as nw
    items = _items()
    news_store.upsert_items(items)

    def _judge(t, prior, events):
        return [{**e, "material": True, "severity": "high", "direction": "negative", "drivers": ["risk"],
                 "why": f"why: {e['title']}"} for e in events]

    nw.poll(tickers=["NVDA"], now=NOW, judge_fn=_judge, prior_fn=lambda t: None, names_fn=lambda t: ["NVIDIA"],
            background_fn=lambda t, s: [], related_fn=lambda t, s: [])


def _filing(event_id, signal, *, material=False, severity=None, category="results", filed_at="2026-12-04T21:45:00",
            judged="model"):
    from app.backend.services import filing_watcher as fw
    fw.ensure_table()
    e = {"event_id": event_id, "ticker": "NVDA", "source": "SEC EDGAR", "form": "8-K", "title": f"title {event_id}",
         "url": f"https://www.sec.gov/{event_id}", "filed_at": filed_at, "signal": signal, "category": category,
         "material": material, "severity": severity, "direction": "positive", "drivers": ["revenue"],
         "why": "Revenue up 30%." if material else None, "fallback": judged != "model"}
    fw._store(e)


# ── importance rule ────────────────────────────────────────────────────────

def test_a_judged_material_verdict_always_outranks_an_unjudged_story():
    from app.backend.services.news_terminal import importance
    loud = {"kind": "news", "judged": False, "reputable_outlets": ["a", "b", "c", "d"], "item_count": 30,
            "triggers": ["probe"]}
    quiet_material = {"kind": "news", "judged": True, "material": True, "severity": "low", "reputable_count": 1}
    assert importance(loud)[0] == 55 and "Not yet reviewed" in importance(loud)[1]
    assert importance(quiet_material)[0] == 66 > importance(loud)[0]
    # judged not material is capped below every unjudged ceiling
    assert importance({**loud, "judged": True})[0] == 40
    assert importance({"kind": "filing", "judged": True, "material": True, "severity": "high"})[0] == 90
    assert importance({"kind": "filing", "judged": False, "signal": "high"})[0] == 50
    # plaintiff-firm advertising on the wires sits under the page's default floor (10), judged or not
    assert importance({**loud, "law_firm_notice": True})[0] == 8


def test_wire_only_class_action_advertising_is_a_law_firm_notice(temp_db):
    from app.backend.services import news_store, news_terminal as nt
    rows = [("2026-12-04 10:00:00", "prnewswire.com", "ROSEN, TRUSTED INVESTOR COUNSEL, Encourages NVIDIA Corporation "
                                                       "Investors to Secure Counsel Before Important Deadline"),
            ("2026-12-04 11:00:00", "globenewswire.com", "Kaplan Fox Reminds NVIDIA Corporation Investors of a Securities "
                                                          "Class Action Deadline on January 8"),
            # prod 2026-12-05: plaintiff-firm copy the advert pattern misses, on the same wires
            ("2026-12-04 12:00:00", "prnewswire.com", "NVIDIA Corporation Sued for Securities Law Violations - Contact the "
                                                      "DJS Law Group to Discuss Your Rights"),
            ("2026-12-04 13:00:00", "globenewswire.com", "NVDA Investors Have Opportunity to Lead NVIDIA Corporation "
                                                          "Securities Fraud Lawsuit")]
    news_store.upsert_items(_items(rows))
    stories = nt.stories_for(["NVDA"], hours=48, now=NOW, use_cache=False)
    assert stories and all(s["law_firm_notice"] and s["importance"] == 8 for s in stories)


def test_a_newsroom_reporting_the_lawsuit_is_not_a_notice(temp_db):
    from app.backend.services import news_store, news_terminal as nt
    rows = [("2026-12-04 10:00:00", "prnewswire.com", "ROSEN Encourages NVIDIA Corporation Investors to Secure Counsel "
                                                       "in Securities Class Action"),
            ("2026-12-04 11:00:00", "reuters.com", "Nvidia hit with securities class action over China chip sales")]
    news_store.upsert_items(_items(rows))
    stories = nt.stories_for(["NVDA"], hours=48, now=NOW, use_cache=False)
    assert any(not s["law_firm_notice"] and s["importance"] > 8 for s in stories)


# ── stories ────────────────────────────────────────────────────────────────

def test_the_hearing_story_carries_the_desks_verdict_and_ranks_first_in_top(temp_db):
    from app.backend.services import news_terminal as nt
    _seed_news_and_judge()
    stories = nt.stories_for(["NVDA"], hours=72, now=NOW, use_cache=False)
    assert stories, "the seeded week produces stories"
    material = [s for s in stories if s["material"]]
    assert material and all(s["importance"] >= 90 and s["why"].startswith("why:") for s in material)
    assert all(not s["material"] for s in stories if not s["judged"])
    # every story carries the sentence behind its score, and the publishers' own headline
    titles = {t for _, _, t in NVDA}
    assert all(s["importance_basis"] for s in stories)
    assert all(s["headline"] in titles for s in stories if s["kind"] == "news")
    # no story is carried by video / stock-picking outlets alone, and no source of theirs is shown
    assert all("youtube" not in (x["site"] or "") and "fool.com" not in (x["site"] or "")
               for s in stories for x in s["sources"])
    top = sorted(stories, key=lambda s: (s["importance"], s["last_at"]), reverse=True)
    assert top[0]["material"]


def test_filings_join_the_feed_routine_ones_never_do(temp_db):
    from app.backend.services import news_terminal as nt
    _filing("sec:1", "high", material=True, severity="high")
    _filing("sec:2", "routine", category="other")
    _filing("sec:3", "medium", category="periodic", judged="type")
    stories = nt.stories_for(["NVDA"], hours=48, now=NOW, use_cache=False)
    ids = {s["id"]: s for s in stories}
    assert "sec:2" not in ids
    assert ids["sec:1"]["kind"] == "filing" and ids["sec:1"]["importance"] == 90 and ids["sec:1"]["why"]
    # a type-classified filing (model unavailable) is not "judged"
    assert ids["sec:3"]["judged"] is False and ids["sec:3"]["importance"] == 30


def test_feed_filters_by_floor_and_sorts_top(temp_db, monkeypatch):
    from app.backend.services import news_terminal as nt
    monkeypatch.setattr(nt, "scope_tickers", lambda scope, uid: ["NVDA"])
    monkeypatch.setattr(nt, "_now", lambda: nt.datetime(2026, 12, 4, 23, 0, tzinfo=nt.timezone.utc))
    _seed_news_and_judge()
    _filing("sec:1", "high", material=True, severity="medium", filed_at="2026-12-04T22:00:00")
    f = nt.feed("covered", None, min_importance=60, sort="top", hours=72)
    assert f["scope"] == "covered" and f["stories"]
    assert all(s["importance"] >= 60 for s in f["stories"])
    scores = [s["importance"] for s in f["stories"]]
    assert scores == sorted(scores, reverse=True)
    assert f["total"] >= len(f["stories"])


def test_scope_defaults_to_covered_for_a_reader_who_follows_nothing(temp_db, monkeypatch):
    from app.backend.services import news_terminal as nt, news_ingest
    monkeypatch.setattr(news_ingest, "watchlist_tickers", lambda user_id=None: [])
    assert nt.default_scope(None) == "covered"
    assert nt.default_scope(7) == "covered"
    monkeypatch.setattr(news_ingest, "watchlist_tickers", lambda user_id=None: ["AAPL"])
    assert nt.default_scope(7) == "mine"
    assert len(nt.scope_tickers("covered", None)) >= 30


def test_the_covered_universe_is_swept_for_news(temp_db):
    from app.backend.services import news_ingest
    from src.data.covered_universe import tickers
    swept = news_ingest.watched_tickers()
    assert set(tickers()) <= set(swept)


# ── earnings calendar ──────────────────────────────────────────────────────

NVDA_ROWS = [
    {"date": "2027-02-24", "eps_actual": None, "eps_estimate": 2.87, "revenue_actual": None, "revenue_estimate": 130.8e9},
    {"date": "2026-11-17", "eps_actual": 2.68, "eps_estimate": 2.49, "revenue_actual": 115.8e9, "revenue_estimate": 109.3e9},
]
DBS_ROWS = [
    {"date": "2027-02-08", "eps_actual": None, "eps_estimate": 0.907, "revenue_actual": None, "revenue_estimate": 5.66e9},
    {"date": "2026-08-05", "eps_actual": 1.09, "eps_estimate": 1.03, "revenue_actual": 12.36e9, "revenue_estimate": 5.98e9},
]


def test_row_next_consensus_and_last_surprise():
    from app.backend.services.earnings_board import build_row
    r = build_row("NVDA", NVDA_ROWS, date(2026, 11, 25), None)
    assert r["next"]["date"] == "2027-02-24" and r["next"]["eps_estimate"] == 2.87 and r["next"]["days"] == 91
    assert r["last"]["eps_surprise_pct"] == 7.6 and r["last"]["revenue_surprise_pct"] == 5.9
    assert r["status"] == "reported"          # inside RECENT_DAYS of 2026-11-17
    assert build_row("NVDA", NVDA_ROWS, date(2026, 12, 20), None)["status"] == "scheduled"


def test_half_year_revenue_against_a_quarterly_estimate_shows_no_surprise():
    from app.backend.services.earnings_board import build_row
    r = build_row("D05.SI", DBS_ROWS, date(2026, 12, 6), None)
    assert r["last"]["revenue_surprise_pct"] is None and r["last"]["revenue_basis_mismatch"]
    assert r["last"]["eps_surprise_pct"] == 5.8


def test_a_results_filing_flags_the_row_before_the_provider_posts_the_actual():
    from app.backend.services.earnings_board import build_row
    filing = {"filed_at": "2027-02-24T21:05:00", "title": "8-K item 2.02", "url": "u", "source": "SEC EDGAR 8-K"}
    r = build_row("NVDA", NVDA_ROWS, date(2027, 2, 25), filing)
    assert r["status"] == "results_filed" and r["results_filing"] == filing
    assert r["next"]["date"] == "2027-02-24" and r["next"]["days"] == -1
    # the same date passed with no filing seen: awaiting, never a guessed result
    assert build_row("NVDA", NVDA_ROWS, date(2027, 2, 25), None)["status"] == "awaiting"
    # last quarter's results filing does not flag the next quarter
    old = {**filing, "filed_at": "2026-11-17T21:05:00"}
    assert build_row("NVDA", NVDA_ROWS, date(2026, 12, 6), old)["status"] != "results_filed"


def test_board_caches_and_refetches_when_a_results_filing_is_newer(temp_db, monkeypatch):
    from app.backend.services import earnings_board as eb
    calls = []

    def fetch(t):
        calls.append(t)
        return NVDA_ROWS

    eb.board(["NVDA"], today=date(2026, 12, 6), fetch=fetch)
    eb.board(["NVDA"], today=date(2026, 12, 6), fetch=fetch)
    assert calls == ["NVDA"]                                   # second read is the cache
    _filing("sec:9", "high", category="results", filed_at="2099-01-01T00:00:00")
    eb.board(["NVDA"], today=date(2026, 12, 6), fetch=fetch)
    assert calls == ["NVDA", "NVDA"]                           # a results filing newer than the cache refreshes it


def test_a_failed_fetch_never_blanks_the_cached_row(temp_db):
    from app.backend.services import earnings_board as eb
    eb.board(["NVDA"], today=date(2026, 12, 6), fetch=lambda t: NVDA_ROWS)
    monkey = eb.TTL_HOURS
    eb.TTL_HOURS = -1
    try:
        rows = eb.board(["NVDA"], today=date(2026, 12, 6), fetch=lambda t: None)
    finally:
        eb.TTL_HOURS = monkey
    assert rows[0]["next"]["date"] == "2027-02-24"


def test_ticker_scope_is_one_company_for_the_report_tab(temp_db, monkeypatch):
    from app.backend.services import news_terminal as nt, earnings_board as eb
    monkeypatch.setattr(nt, "_now", lambda: nt.datetime(2026, 12, 4, 23, 0, tzinfo=nt.timezone.utc))
    _seed_news_and_judge()
    f = nt.feed("ticker", None, ticker="nvda", hours=72)
    assert f["tickers"] == ["NVDA"] and f["stories"] and all(s["ticker"] == "NVDA" for s in f["stories"])
    monkeypatch.setattr(eb, "fetch_rows", lambda t: NVDA_ROWS)
    cal = eb.calendar(None, None, ticker="NVDA")
    assert cal["scope"] == "ticker" and cal["tickers"] == ["NVDA"]
    assert len(cal["recent"] + cal["upcoming"] + cal["later"]) == 1
