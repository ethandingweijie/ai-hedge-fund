"""Material news events (owner, 2026-12-05): press-reported events get the filing treatment.

Fixture: NVDA's week of 2026-12-02..04 as prod's news_items held it -- the CEO's Senate testimony (chip smuggling to
China), the securities class action the law firms advertised, the 10-Q delay -- beside the video, stock-picking and
press-release noise that must never count toward the volume threshold."""
from __future__ import annotations

from datetime import datetime, timedelta

import pytest

from src.data import db


@pytest.fixture()
def temp_db(monkeypatch, tmp_path):
    monkeypatch.delenv("DATABASE_URL", raising=False)
    monkeypatch.delenv("FILING_WATCH", raising=False)
    monkeypatch.delenv("NEWS_EVENT_WATCH", raising=False)
    monkeypatch.setenv("RUN_ARCHIVE_PATH", str(tmp_path / "run_archive.db"))
    db.close_all_connections()
    yield
    db.close_all_connections()


# (published_at, site, title) -- real prod headlines, 2026-12-02..04
NVDA = [
    ("2026-12-02 10:11:00", "prnewswire.com", "NVDA Shareholder Alert: Investors With Losses May Seek to Lead the Class Action "
                                              "in NVIDIA CORPORATION Securities Lawsuit - Contact"),
    ("2026-12-02 15:07:00", "prnewswire.com", "Dane Technologies Launches Dane AiR DC 2.0, a Next-generation Autonomous "
                                              "Inventory Robot Powered by NVIDIA"),
    ("2026-12-02 16:45:00", "newsfilecorp.com", "NVDA EQUITY ACTION REMINDER: Faruqi & Faruqi, LLP Reminds NVIDIA (NVDA) "
                                                "Investors of Securities Class Action Lawsuit Deadline on January 8"),
    ("2026-12-03 10:15:00", "fool.com", "Should You Buy Nvidia After Its Stock Price Fell 25% in a Month?"),
    ("2026-12-03 10:31:00", "marketwatch.com", "They lined up at 3:45 a.m. for the Jensen Huang hearing."),
    ("2026-12-03 10:48:00", "techcrunch.com", "Warren tears into Nvidia's Huang over China chip sales and Trump ties"),
    ("2026-12-03 10:52:00", "nypost.com", "Jensen Huang changes his story at Senate hearing — dropping hedge on Chinese "
                                          "lover, conceding chip smuggling"),
    ("2026-12-03 11:03:00", "reuters.com", "Senator Warren calls Trump ownership of Nvidia stock 'huge corruption scandal'"),
    ("2026-12-03 11:26:00", "youtube.com", "Nvidia CEO Jensen Huang: Did not discuss Alice Huang with President Trump"),
    ("2026-12-03 15:00:00", "youtube.com", "Jensen Huang faced the Senate. Here is what we learned"),
    ("2026-12-03 15:24:00", "businessinsider.com", "Photo of Jensen Huang's handwritten notes reveals his congressional "
                                                   "hearing talking points"),
    ("2026-12-03 15:25:00", "youtube.com", "Nvidia's Huang Faces Senate Grilling"),
    ("2026-12-03 16:26:00", "marketwatch.com", "Congress is fired up about Nvidia. Jensen Huang's Washington problems are "
                                               "just beginning."),
    ("2026-12-03 16:28:00", "wsj.com", "Jensen Huang Faces Tough Questions"),
    ("2026-12-03 16:45:00", "fool.com", "Is Nvidia Stock a Buy Right Now?"),
    ("2026-12-03 17:18:00", "foxbusiness.com", "Nvidia CEO Jensen Huang's Senate testimony raises questions about possible "
                                               "legal fallout"),
    ("2026-12-03 17:46:00", "techcrunch.com", "Trump backs congressional investigation into Nvidia CEO Jensen Huang"),
    ("2026-12-03 17:47:00", "youtube.com", "Sen. Warren Says Huang Lacks Credibility After Bruising Testimony"),
    ("2026-12-03 18:07:00", "cnbc.com", "I sat behind Jensen Huang. Today, he was the loneliest man in Washington"),
    ("2026-12-03 21:33:00", "wsj.com", "The Day Jensen Huang's Master of the Universe Image Crumbled on Capitol Hill"),
    ("2026-12-04 02:20:00", "businessinsider.com", "China was watching Jensen Huang's hearing too — and people got really "
                                                   "locked in on these 4 things"),
    ("2026-12-04 09:59:00", "marketwatch.com", "Nvidia's stock slides as report says the company may miss its 10-Q filing "
                                               "deadline"),
    ("2026-12-04 10:01:00", "fool.com", "Jensen Huang's Credibility Problem Could Weigh on Nvidia Stock."),
    ("2026-12-04 17:31:00", "investopedia.com", "Nvidia Stock Extends Retreat After Company Delays Quarterly Filing"),
    ("2026-12-04 19:41:00", "marketwatch.com", "Jensen Huang said 'I do not recall' more than 100 times in House testimony "
                                               "— and other new takeaways"),
    ("2026-12-04 21:45:00", "SEC EDGAR", "NT 10-Q"),
]


def _items(rows=NVDA, ticker="NVDA", upto: str = "9999"):
    from app.backend.services import news_store
    out = []
    for at, site, title in rows:
        if at >= upto:
            continue
        url = f"https://{site}/{abs(hash(title)) % 10**9}" if "." in site else "https://www.sec.gov/x.htm"
        out.append({"item_id": news_store.make_item_id(url, title, at), "ticker": ticker, "published_at": at,
                    "title": title, "url": url, "site": site, "source_tier": news_store.classify_tier(site)})
    return out


# ── outlets and triggers ───────────────────────────────────────────────────

def test_outlets_youtube_and_fool_never_count_wires_and_filings_apart():
    from app.backend.services import news_event_watcher as nw
    assert nw.outlet_class("reuters.com") == nw.outlet_class("www.wsj.com") == nw.outlet_class("证券时报网") == "reputable"
    assert nw.outlet_class("youtube.com") == nw.outlet_class("fool.com") == nw.outlet_class("247wallst.com") == "excluded"
    assert nw.outlet_class("seekingalpha.com") == "excluded"
    assert nw.outlet_class("prnewswire.com") == nw.outlet_class("globenewswire.com") == "wire"
    assert nw.outlet_class("SEC EDGAR") == nw.outlet_class("HKEXnews") == nw.outlet_class("hkexnews.hk") == "filing"
    assert nw.outlet_class("nypost.com") == "other"


@pytest.mark.parametrize("title,fams", [
    ("Nvidia CEO Jensen Huang's Senate testimony raises questions", ["testimony"]),
    ("Investors May Seek to Lead the Class Action in NVIDIA Securities Lawsuit", ["litigation"]),
    ("Trump backs congressional investigation into Nvidia CEO Jensen Huang", ["investigation"]),
    ("Nvidia's stock slides as report says the company may miss its 10-Q filing deadline", ["accounting"]),
    ("Jensen Huang said 'I do not recall' more than 100 times", []),                 # not a product recall
    ("Toyota recalls 1 million vehicles over airbag fault", ["recall"]),
    ("Boeing CEO steps down after door-plug blowout", ["management"]),
    ("Commerce tightens export controls on AI chips to China", ["export_control"]),
    ("证监会对某公司立案调查", ["investigation"]),
    ("美国扩大对华芯片出口管制", ["export_control"]),
])
def test_triggers(title, fams):
    from app.backend.services import news_event_watcher as nw
    assert nw.triggers_in(title) == fams


# ── clustering and the threshold ───────────────────────────────────────────

def test_nvda_senate_hearing_clusters_and_qualifies_on_reputable_volume():
    from app.backend.services import news_event_watcher as nw
    stories = nw.cluster(_items(upto="2026-12-04 00:00"), "NVDA", ["NVIDIA"])
    assert all(i["outlet"] != "filing" for s in stories for i in s["items"])
    hearing = max(stories, key=lambda s: s["reputable_count"])
    assert "testimony" in hearing["triggers"] and nw.qualifies(hearing)
    # reuters, wsj, cnbc, marketwatch, techcrunch, businessinsider -- never youtube or fool
    assert hearing["reputable_count"] >= 6 and len(hearing["reputable_outlets"]) >= 4
    assert not {"youtube.com", "fool.com"} & set(hearing["reputable_outlets"])
    yt = [i for i in hearing["items"] if i["outlet"] == "excluded"]
    assert yt and all(i["triggers"] == [] for i in yt)                               # linked, never a trigger
    assert hearing["headline"] and "Alert" not in hearing["headline"]                # a newsroom's headline, not an ad
    assert {s["site"] for s in nw.sources_of(hearing)} & {"reuters.com", "wsj.com", "cnbc.com"}
    assert not any(s["site"] in ("youtube.com", "fool.com") for s in nw.sources_of(hearing))
    # deterministic
    again = nw.cluster(_items(upto="2026-12-04 00:00"), "NVDA", ["NVIDIA"])
    assert [s["item_ids"] for s in again] == [s["item_ids"] for s in stories]


def test_youtube_and_fool_volume_alone_never_qualifies():
    from app.backend.services import news_event_watcher as nw
    rows = [("2026-12-03 10:00:00", "youtube.com", "Nvidia chip demand surges in Asia"),
            ("2026-12-03 11:00:00", "fool.com", "Nvidia chip demand surges: buy now?"),
            ("2026-12-03 12:00:00", "youtube.com", "Why Nvidia chip demand surges"),
            ("2026-12-03 13:00:00", "247wallst.com", "Nvidia chip demand surges again")]
    st = nw.cluster(_items(rows), "NVDA", ["NVIDIA"])
    assert len(st) == 1 and st[0]["reputable_count"] == 0 and not nw.qualifies(st[0])


def test_volume_needs_three_reputable_items_from_two_newsrooms():
    from app.backend.services import news_event_watcher as nw
    one_desk = [("2026-12-03 10:00:00", "wsj.com", "Acme widget sales slump in Europe"),
                ("2026-12-03 11:00:00", "wsj.com", "Opinion: Acme widget sales slump"),
                ("2026-12-03 12:00:00", "wsj.com", "Acme widget sales slump deepens")]
    st = nw.cluster(_items(one_desk, "ACME"), "ACME")
    assert st[0]["reputable_count"] == 3 and not nw.qualifies(st[0])
    two = one_desk[:2] + [("2026-12-03 12:00:00", "reuters.com", "Acme widget sales slump deepens")]
    assert nw.qualifies(nw.cluster(_items(two, "ACME"), "ACME")[0])


def test_wire_class_action_is_a_trigger_never_volume_and_law_firm_investigations_are_not():
    from app.backend.services import news_event_watcher as nw
    st = nw.cluster(_items(NVDA[:3]), "NVDA", ["NVIDIA"])
    ca = next(s for s in st if "litigation" in s["triggers"])
    assert ca["reputable_count"] == 0 and nw.qualifies(ca)
    assert all("Dane" not in i["title"] for i in ca["items"])                         # the product release is apart
    ad = [("2026-12-03 10:00:00", "globenewswire.com", "INVESTOR ALERT: Pomerantz Law Firm Investigates Claims On Behalf "
                                                      "of Investors of ServiceNow, Inc. - NOW")]
    assert not nw.qualifies(nw.cluster(_items(ad, "NOW"), "NOW")[0])


def test_flow_lists_and_market_wraps_are_never_clustered():
    from app.backend.services import news_event_watcher as nw
    rows = [("2026-12-04 22:18:00", "证券时报网", "港股通连续净买入股名单"),
            ("2026-12-04 22:20:00", "财联社", "南向资金今日成交活跃股名单（12月4日）"),
            ("2026-12-04 22:21:00", "第一财经", "12月4日港股通净买入37.81亿港元")]
    assert nw.cluster(_items(rows, "00700.HK"), "00700.HK") == []


# ── the poll: judge once, re-judge on growth, kill switch ──────────────────

NOW = datetime(2026, 12, 3, 18, 0)


def _poll(items, now=NOW, judge=None, related=None):
    from app.backend.services import news_event_watcher as nw
    calls = []

    def _judge(t, prior, events):
        calls.append(events)
        return [{**e, "material": True, "severity": "high", "direction": "negative", "drivers": ["risk"],
                 "why": f"why: {e['title']}"} for e in events]

    res = nw.poll(tickers=["NVDA"], now=now, items_fn=lambda t, s: [i for i in items if i["published_at"] >= s.replace("T", " ")
                                                                    and i["published_at"] < now.isoformat(sep=" ")],
                  related_fn=related or (lambda t, s: []), judge_fn=judge or _judge, prior_fn=lambda t: None,
                  names_fn=lambda t: ["NVIDIA"], background_fn=lambda t, s: [])
    return res, calls


def test_poll_judges_once_and_rejudges_only_when_the_story_doubles(temp_db):
    from app.backend.services import news_event_watcher as nw
    items = _items()
    r1, c1 = _poll(items, now=datetime(2026, 12, 3, 12, 0))
    assert r1["judged"] >= 1 and len(c1) == 1                                         # one call for the ticker
    first = {e["event_id"]: e for e in nw.list_events("NVDA", days=30)}
    # the same hour again, and an hour later with one more reputable story: no new verdict
    r2, c2 = _poll(items, now=datetime(2026, 12, 3, 12, 0))
    assert c2 == [] and r2["judged"] == 0
    r3, c3 = _poll(items, now=datetime(2026, 12, 3, 16, 0))
    assert c3 == []
    # by evening the hearing has doubled in reputable reporting -> one re-judgement, same event id
    r4, c4 = _poll(items, now=datetime(2026, 12, 3, 22, 0))
    assert len(c4) == 1
    later = {e["event_id"]: e for e in nw.list_events("NVDA", days=30)}
    assert set(first) <= set(later)
    hearing = max(later.values(), key=lambda e: e["reputable_count"])
    assert hearing["material"] and hearing["judged_reputable"] >= 6 and hearing["sources"]
    # the judge saw the story as one "News event" item, headlines and outlets in its excerpt
    ev = c4[0][0]
    assert ev["source"] == "News event" and "Headlines:" in ev["text"] and "youtube" not in ev["text"]


def test_related_filings_reach_the_judge(temp_db):
    seen = []

    def judge(t, prior, events):
        seen.extend(events)
        return [{**e, "material": True, "severity": "high", "why": "x", "drivers": [], "direction": "negative"} for e in events]

    nt10q = {"source": "SEC EDGAR", "form": "NT 10-Q", "title": "NT 10-Q", "url": "https://www.sec.gov/x.htm",
             "filed_at": "2026-12-04T21:45:00", "material": 1, "severity": "high", "why": "Late 10-Q."}
    _poll(_items(), now=datetime(2026, 12, 4, 22, 30), judge=judge, related=lambda t, s: [nt10q])
    assert seen and all("NT 10-Q" in e["text"] and "Late 10-Q." in e["text"] for e in seen)


def test_judge_prompt_is_unchanged_for_filings_and_explains_news_events():
    from src.filings import events as ev
    filing = {"source": "SEC EDGAR", "form": "8-K", "filed_at": "2026-12-01T10:00:00", "title": "8-K", "signal": "high"}
    sys_f, _ = ev.judge_prompt("NVDA", None, [filing])
    assert "NEWS EVENTS" not in sys_f
    news = {"source": "News event", "form": "", "filed_at": "2026-12-03T18:00:00", "title": "Senate hearing",
            "signal": "high", "text": "x" * 2500}
    sys_n, human = ev.judge_prompt("NVDA", None, [news])
    assert "NEWS EVENTS" in sys_n and "x" * 2500 in human                            # the longer excerpt survives


def test_model_unavailable_stores_nothing_so_the_next_poll_asks_again(temp_db):
    from app.backend.services import news_event_watcher as nw
    from src.filings import events as ev
    res, _ = _poll(_items(), judge=lambda t, p, es: ev.judge(t, p, es, llm=lambda s, h: None))
    assert res["judged"] >= 1 and nw.list_events("NVDA", days=30) == []


def test_kill_switch(temp_db, monkeypatch):
    from app.backend.services import filing_watcher as fw, news_event_watcher as nw
    _poll(_items())
    assert nw.material_since("NVDA", "2026-12-01T00:00:00")
    monkeypatch.setenv("NEWS_EVENT_WATCH", "off")
    assert nw.poll(tickers=["NVDA"]) == {"enabled": False}
    assert nw.material_since("NVDA", "2026-12-01T00:00:00") == []
    p = {"decisions": {"NVDA": {"research_view": {}}}}
    fw.attach_to_payload(p, "2026-12-01T00:00:00")
    assert "filing_watch" not in p["decisions"]["NVDA"]["research_view"]


# ── what a material event does ─────────────────────────────────────────────

def test_attach_to_both_payload_copies_labelled_news_with_links(temp_db):
    from app.backend.services import filing_watcher as fw
    _poll(_items())
    payload = {"decisions": {"NVDA": {"research_view": {"research_rating": "OVERWEIGHT"}}},
               "data": {"decisions": {"NVDA": {"research_view": {}}}}}
    fw.attach_to_payload(payload, "2026-12-01T00:00:00")
    w = payload["decisions"]["NVDA"]["research_view"]["filing_watch"]
    assert payload["data"]["decisions"]["NVDA"]["research_view"]["filing_watch"] == w          # the PDF's copy
    assert w["news"] == w["count"] >= 1 and w["filings"] == 0
    e = w["events"][0]
    assert e["kind"] == "news" and e["label"] == "Material event (news)" and e["source"] == "News event"
    assert e["sources"] and all(s["url"] for s in e["sources"])
    after = {"decisions": {"NVDA": {"research_view": {}}}}
    fw.attach_to_payload(after, "2026-12-05T00:00:00")                                # a later report: nothing new
    assert "filing_watch" not in after["decisions"]["NVDA"]["research_view"]


def test_next_run_development_and_wording(temp_db):
    from app.backend.services import filing_watcher as fw
    from src.agents.pm.reader_text import material_update_sentence
    from src.memory import user_development as ud
    _poll(_items())
    devs = fw.developments_for("NVDA", "2026-12-01T00:00:00")
    assert [d["kind"] for d in devs] == ["news_event"]
    assert fw.development_for("NVDA", "2026-12-01T00:00:00") is None               # filings-only, as before
    dev = devs[0]
    assert dev["sources"] and dev["sources"][0]["url"]
    delta = ud.merge_all({}, {"NVDA": devs})["NVDA"]
    assert delta["material"] and delta["events"][0]["source"] == "news_event"
    assert delta["snippets"].startswith("MATERIAL NEWS EVENT") and delta["news_event_development"]["headline"]
    assert delta["user_development"]["kind"] == "news_event"
    assert "MATERIAL NEWS EVENT" in ud.research_brief(delta)
    s = material_update_sentence({"status": "amended", "events": [{"headline": "Senate hearing"}],
                                  "user_development": {"headline": "x", "kind": "news_event"}})
    assert s.startswith("Updated for a material news event")


def test_steward_proposes_on_a_high_severity_news_event(temp_db):
    from src.monitoring import steward
    _poll(_items())
    fs = steward.material_filings_after("NVDA", "2026-12-01T00:00:00")
    assert fs and all(f["kind"] == "news" and f["source"] == "News event" for f in fs)
    v = {"ticker": "NVDA", "run_at": "2026-12-01T00:00:00", "valued": True, "static_fields": []}
    causes = steward.rerun_causes(v, comps_age=lambda ex: 1.0, scopes=[], ready={}, warn_days=8.0, filings=fs)
    assert [c["code"] for c in causes] == ["material_news_event"]


def test_notifications_label_news_events_and_announce_once(temp_db, monkeypatch):
    from app.backend.services import notifications as nt
    monkeypatch.delenv("NOTIFICATIONS", raising=False)
    nt.ensure_tables()
    e = {"event_id": "news:abc", "ticker": "NVDA", "kind": "news", "source": "News event", "form": "",
         "title": "Senate hearing", "material": True, "severity": "high", "why": "CEO testified on chip smuggling."}
    rec = lambda t: {1: {"why": "watchlist", "run_id": "r1"}}                           # noqa: E731
    assert nt.fanout_filings([e], send=lambda *a, **k: (False, None), recipients=rec)["created"] == 1
    item = nt.list_for(1)["items"][0]
    assert item["title"] == "NVDA: material event (news) (high impact)" and item["kind"] == "news_event"
    assert nt.fanout_filings([e], send=lambda *a, **k: (False, None), recipients=rec)["created"] == 0


def test_news_event_sources_are_typed_news():
    from src.utils import source_registry as sr
    T = "NVDA"
    payload = {"ticker": T, "decisions": {T: {"research_view": {"filing_watch": {"events": [
        {"kind": "news", "source": "News event", "title": "Senate hearing", "filed_at": "2026-12-03T18:00:00",
         "why": "CEO testified.", "sources": [{"title": "Jensen Huang Faces Tough Questions", "url": "https://wsj.com/a",
                                                "site": "wsj.com", "published_at": "2026-12-03T16:28:00"}]}]}}}},
        "data": {"tickers": [T]}}
    sr.attach_sources(payload, holdco=dict, captive=dict, industry=dict)
    it = sr.items_for_field(payload["data"]["sources"][T], "filing_watch")
    assert it and it[0]["type"] == "news" and it[0]["url"] == "https://wsj.com/a"


def test_worker_runs_the_news_poll_after_the_filing_poll(monkeypatch):
    import asyncio
    from app.backend import worker
    from app.backend.services import filing_watcher, news_event_watcher
    order = []

    async def fpoll():
        order.append("filings")
        return {"tickers": 1, "new": 0, "judged": 0, "material": 0, "news_items": 0}

    async def npoll():
        order.append("news")
        return {"enabled": True, "stories": 3, "qualifying": 1, "judged": 1, "material": 1}

    monkeypatch.setattr(filing_watcher, "run_poll", fpoll)
    monkeypatch.setattr(news_event_watcher, "run_poll", npoll)
    out = asyncio.run(worker.run_filing_watch_task({}))
    assert order == ["filings", "news"] and out["news_events"]["material"] == 1


def test_window_reads_use_the_store(temp_db):
    """The production readers (news_items window, background, names) work on the real tables."""
    from app.backend.services import news_event_watcher as nw, news_store
    news_store.upsert_items(_items())
    since = (NOW - timedelta(hours=48)).isoformat(timespec="seconds")
    got = nw.window_items("NVDA", since)
    assert got and all(str(i["published_at"]) >= since.replace("T", " ") for i in got)
    assert len(nw.background_titles("NVDA", "2026-11-01T00:00:00")) == len(NVDA)
    assert nw.company_names("NVDA") == []                                              # no cache, no network
    assert nw.preview("NVDA", now=NOW)["stories"]
