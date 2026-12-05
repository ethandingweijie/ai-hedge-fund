"""Filing and event watcher, the service half (owner, 2026-12-02).

Every hour the worker polls the primary sources (src/filings/events.py) for the covered tickers -- every watchlist,
every holding, every name with a published report in the last 180 days -- and for each NEW filing:

  1. stores it in `filing_events` (all filings, routine ones included, so the record is complete);
  2. drops routine filings by type, and asks the materiality judge about the rest: one model call per ticker,
     against what that ticker's last report assumed (target, rating, assumptions, catalysts);
  3. puts every non-routine filing in the ticker's News feed as a regulatory item (the judge's one-line "why" as its
     summary) and pushes it live to open pages over the existing news bus.

What a material filing then does:

  * **On the report (read time, no stored run is rewritten).** get_run_result attaches
    research_view.filing_watch: the material filings made AFTER the report ran. Web, mobile and PDF show "New since
    this report" with the filing, the source, the why, and that the numbers do not reflect it yet.
  * **In the next analysis of that ticker.** The filings ride in as a material development (the same path a verified
    market question takes, src/memory/user_development.py): a covered ticker's research is amended from the filing
    text and repriced; the report's material-news line then says it was incorporated.
  * **For the owner.** A high-severity material filing on a published report becomes a steward re-valuation
    proposal (src/monitoring/steward.py) -- re-runs are still the owner's call.

Press-reported events get the same treatment from news_event_watcher.py (owner, 2026-12-05): material_since and
attach_to_payload merge them in (kind "news"), developments_for adds them as a development of their own.

Kill switch FILING_WATCH=off. Cost: SEC / HKEXnews / TDnet / DART / cninfo are free; the judge is one fast-tier call
per ticker that has a non-routine filing in the poll.
"""
from __future__ import annotations

import json
import logging
import os
from datetime import date, datetime, timedelta, timezone
from typing import Callable, Optional

logger = logging.getLogger(__name__)

LOOKBACK_DAYS = int(os.environ.get("FILING_WATCH_LOOKBACK_DAYS", "3") or 3)
MAX_TICKERS = int(os.environ.get("FILING_WATCH_MAX_TICKERS", "400") or 400)
#: events shown on a report, newest first.
SHOW_MAX = 5


def _now() -> datetime:
    return datetime.now(timezone.utc)


def _iso(dt: Optional[datetime] = None) -> str:
    return (dt or _now()).replace(tzinfo=None).isoformat(timespec="seconds")


_DDL = ("CREATE TABLE IF NOT EXISTS filing_events (event_id TEXT PRIMARY KEY, ticker TEXT NOT NULL, source TEXT NOT NULL, "
        "form TEXT, title TEXT NOT NULL, url TEXT, filed_at TEXT NOT NULL, signal TEXT NOT NULL, category TEXT, "
        "material INTEGER, severity TEXT, direction TEXT, drivers_json TEXT, why TEXT, judged_by TEXT, created_at TEXT NOT NULL)")
_IDX = "CREATE INDEX IF NOT EXISTS idx_filing_events_ticker ON filing_events(ticker, filed_at)"


def ensure_table() -> None:
    from src.data import db
    db.ensure_table(_DDL)
    db.ensure_table(_IDX)


def _row(r, key, idx):
    try:
        return r[key]
    except Exception:                                      # noqa: BLE001
        return r[idx]


def _known(ids: list[str]) -> set[str]:
    from src.data import db
    out: set[str] = set()
    for i in range(0, len(ids), 200):
        chunk = ids[i:i + 200]
        rows = db.query(f"SELECT event_id FROM filing_events WHERE event_id IN ({', '.join('?' * len(chunk))})", chunk) or []
        out.update(str(_row(r, "event_id", 0)) for r in rows)
    return out


def _store(e: dict) -> None:
    from src.data import db
    db.execute("INSERT INTO filing_events (event_id, ticker, source, form, title, url, filed_at, signal, category, material, "
               "severity, direction, drivers_json, why, judged_by, created_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?) "
               "ON CONFLICT (event_id) DO NOTHING",
               [e["event_id"], e["ticker"], e["source"], e.get("form"), e["title"], e.get("url"), e["filed_at"],
                e["signal"], e.get("category"), 1 if e.get("material") else 0, e.get("severity"), e.get("direction"),
                json.dumps(e.get("drivers") or []), e.get("why"),
                "type" if e.get("fallback") else ("model" if e.get("signal") != "routine" else "type"), _iso()])


# ── covered tickers and their last report ──────────────────────────────────

def holdco_template_tickers() -> list[str]:
    """Every ticker with a look-through template (the repo file plus accepted overlays): the holdco refresh
    (src/monitoring/holdco_refresh.py) raises its review-due issue from a periodic report in filing_events, so these
    are watched whether or not anyone has a report on them (owner, 2026-12-02). SG has no primary-source poller
    (src/filings/events.py), so the .SI templates stay on the 180-day age clock."""
    try:
        from src.monitoring.holdco_refresh import live_templates
        return sorted(live_templates())
    except Exception as exc:                               # noqa: BLE001
        logger.info("filing watch: holdco templates unreadable: %s", exc)
        return []


def universe_tickers() -> list[str]:
    """The covered universe (src/data/covered_universe.json, owner 2026-12-03): the names the system keeps a finished
    report on. Always watched, so a material filing triggers the nightly covered build's refresh of that name."""
    try:
        from src.data.covered_universe import tickers
        return tickers()
    except Exception as exc:                               # noqa: BLE001
        logger.info("filing watch: covered universe unreadable: %s", exc)
        return []


def covered_tickers() -> list[str]:
    from app.backend.services.news_ingest import watched_tickers
    from src.tools.ticker_canonical import canonical_ticker
    out: list[str] = []
    # One canonical spelling per company: a watchlist "9988.HK" and a report's "09988.HK" are the same issuer, and the
    # report banner looks filings up by the report's (canonical) ticker. Holdco template tickers and the covered
    # universe are unioned in after the watchlist and are not counted against MAX_TICKERS.
    for t in list(watched_tickers(recent_days=180, limit=MAX_TICKERS)) + holdco_template_tickers() + universe_tickers():
        try:
            c = (canonical_ticker(t) or t).upper()
        except Exception:                                  # noqa: BLE001
            c = t.upper()
        if c not in out:
            out.append(c)
    return out


def prior_context(ticker: str) -> Optional[dict]:
    """What the ticker's latest report assumed, for the judge. None when no report is on file."""
    try:
        from src.memory.report_recap import get_recent_recap
        rc = get_recent_recap(ticker, max_age_days=365)
    except Exception:                                      # noqa: BLE001
        rc = None
    if not rc:
        return None
    rj = rc.get("recap_json") or {}
    return {"run_at": rc.get("run_at"), "rating": rc.get("final_action"), "target": rj.get("price_target"),
            "iv": rj.get("intrinsic_value"), "assumptions": rj.get("assumptions") or [], "catalysts": rj.get("catalysts") or []}


# ── one poll ───────────────────────────────────────────────────────────────

def collect(tickers: list[str], since: date, *, sources: Optional[dict] = None) -> list[dict]:
    from src.filings import events as ev
    src = {"US": ev.sec_events, "HK": ev.hk_events, "KR": ev.kr_events, "CN": ev.cn_events, "JP": ev.jp_events,
           **(sources or {})}
    out: list[dict] = []
    jp = []
    for t in tickers:
        m = ev.market_of(t)
        if m == "JP":
            jp.append(t)
        elif m in ("US", "HK", "KR", "CN"):
            out += src[m](t, since) or []
    if jp:
        out += src["JP"](jp, since) or []
    return out


def _enrich(e: dict) -> dict:
    """The filing's own words for the judge, where the source serves them cheaply (SEC primary documents)."""
    if e["source"] == "SEC EDGAR" and e["signal"] in ("high", "medium") and e.get("form") in ("8-K", "8-K/A", "6-K"):
        from src.filings.events import sec_document_text, sec_exhibit_99_url
        ex = sec_exhibit_99_url(e.get("url")) if ("2.02" in (e.get("items") or []) or e.get("form") == "6-K") else None
        e["text"] = sec_document_text(ex) if ex else ""
        if len(e["text"]) < 400:
            e["text"] = (e["text"] + " " + sec_document_text(e.get("url"))).strip()
    elif e["source"] in ("HKEXnews", "TDnet", "cninfo") and e["signal"] == "high":
        from src.filings.events import pdf_head_text
        e["text"] = pdf_head_text(e.get("url"))
    return e


def poll(*, tickers: Optional[list[str]] = None, since: Optional[date] = None, sources: Optional[dict] = None,
         judge_fn: Optional[Callable] = None, prior_fn: Callable[[str], Optional[dict]] = prior_context,
         enrich: Callable[[dict], dict] = _enrich) -> dict:
    """Collect, de-duplicate against the store, judge, store, and return what is new."""
    from src.filings import events as ev
    if not ev.enabled():
        return {"enabled": False}
    ensure_table()
    tickers = covered_tickers() if tickers is None else tickers
    since = since or (_now().date() - timedelta(days=LOOKBACK_DAYS))
    found = collect(tickers, since, sources=sources)
    seen_ids: set[str] = set()
    uniq = []
    for e in found:
        if e["event_id"] not in seen_ids:
            seen_ids.add(e["event_id"])
            uniq.append(e)
    known = _known([e["event_id"] for e in uniq])
    new = [e for e in uniq if e["event_id"] not in known]
    by_t: dict[str, list[dict]] = {}
    for e in new:
        by_t.setdefault(e["ticker"], []).append(e)
    judged: list[dict] = []
    for t, es in by_t.items():
        es = sorted(es, key=lambda e: e["filed_at"], reverse=True)
        cand = [enrich(e) if e["signal"] != "routine" else e for e in es]
        res = (judge_fn or ev.judge)(t, prior_fn(t) if any(e["signal"] != "routine" for e in cand) else None, cand)
        for e in res:
            try:
                _store(e)
            except Exception as exc:                       # noqa: BLE001
                logger.warning("filing watch: store %s failed: %s", e.get("event_id"), exc)
        judged += res
    material = [e for e in judged if e.get("material")]
    return {"enabled": True, "tickers": len(tickers), "since": since.isoformat(), "found": len(uniq), "new": len(new),
            "judged": sum(1 for e in judged if e["signal"] != "routine"), "material": len(material),
            "material_events": [{k: e.get(k) for k in ("ticker", "source", "form", "title", "filed_at", "severity", "why", "url")}
                                for e in material][:50],
            "_new_events": judged}


def to_news_items(events: list[dict]) -> list[dict]:
    """Non-routine filings as regulatory items for the ticker's News feed (the judge's why as the summary)."""
    from app.backend.services import news_ingest, news_store
    out = []
    for e in events:
        if e.get("signal") == "routine":
            continue
        it = news_ingest._item(e["ticker"], e["title"], e.get("url"), e["filed_at"].replace("T", " "), e["source"],
                               tier=news_store.TIER_REGULATORY)
        if not it:
            continue
        if e.get("why"):
            it["summary"] = (("Material: " if e.get("material") else "") + e["why"])[:600]
        out.append(it)
    return out


async def run_poll() -> dict:
    """The worker task body: poll, then feed the News store and the live bus."""
    import asyncio
    from app.backend.services import news_bus, news_store
    res = await asyncio.to_thread(poll)
    new_events = res.pop("_new_events", []) or []
    items = to_news_items(new_events)
    # Owner, 2026-12-02: material filings reach the users who follow the ticker (bell + web push).
    try:
        from app.backend.services import notifications
        res["notifications"] = await asyncio.to_thread(notifications.fanout_filings,
                                                       [e for e in new_events if e.get("material")])
    except Exception as exc:                               # noqa: BLE001
        logger.warning("filing watch: notifications failed: %s", exc)
    if items:
        try:
            await asyncio.to_thread(news_store.upsert_items, items)
            await news_bus.publish_many(items)
        except Exception as exc:                           # noqa: BLE001
            logger.warning("filing watch: news feed failed: %s", exc)
    res["news_items"] = len(items)
    return res


# ── reads: the report, the next run, the steward ───────────────────────────

def _ev_row(r) -> dict:
    cols = ("event_id", "ticker", "source", "form", "title", "url", "filed_at", "severity", "direction", "drivers_json", "why",
            "judged_by")
    d = {c: _row(r, c, i) for i, c in enumerate(cols)}
    try:
        d["drivers"] = json.loads(d.pop("drivers_json") or "[]")
    except (TypeError, ValueError):
        d["drivers"] = []
    return d


def material_since(ticker: str, since_iso: Optional[str], limit: int = 20, *, include_news: bool = True,
                   include_filings: bool = True) -> list[dict]:
    """Material filings for the ticker filed after `since_iso` (a report's run_at), newest first -- and, unless
    include_news is False, the material news events (news_event_watcher, kind "news", source "News event") dated
    after it, merged by date (owner, 2026-12-05)."""
    if not ticker or not since_iso:
        return []
    out = _material_filings_since(ticker, since_iso, limit) if include_filings else []
    if include_news:
        try:
            from app.backend.services import news_event_watcher as nw
            news = nw.material_since(ticker, since_iso, limit=limit)
        except Exception as exc:                           # noqa: BLE001
            logger.info("filing watch: news events for %s unreadable: %s", ticker, exc)
            news = []
        if news:
            out = sorted(out + news, key=lambda e: str(e.get("filed_at") or ""), reverse=True)[:limit]
    return out


def _material_filings_since(ticker: str, since_iso: str, limit: int) -> list[dict]:
    from src.data import db
    try:
        ensure_table()
        rows = db.query("SELECT event_id, ticker, source, form, title, url, filed_at, severity, direction, drivers_json, why, "
                        "judged_by FROM filing_events WHERE ticker = ? AND material = 1 AND filed_at > ? "
                        "ORDER BY filed_at DESC LIMIT ?", [ticker.upper(), str(since_iso)[:19], limit]) or []
    except Exception as exc:                               # noqa: BLE001
        logger.info("filing watch: material_since(%s) failed: %s", ticker, exc)
        return []
    return [_ev_row(r) for r in rows]


def attach_to_payload(payload: dict, run_at: Optional[str]) -> dict:
    """research_view.filing_watch on each ticker's decision: what was filed after this report, applied on read."""
    if not run_at or not isinstance(payload, dict):
        return payload
    from src.filings import events as ev
    from app.backend.services import news_event_watcher as nw
    filings_on, news_on = ev.enabled(), nw.enabled()
    if not (filings_on or news_on):
        return payload
    # The web reads payload.decisions; the PDF builder reads payload.data.decisions (separate copies once stored).
    # Owner, 2026-12-05: material news events ride in the same list (kind "news", labelled "Material event (news)",
    # with their source links), each switch gating its own half.
    cache: dict[str, list] = {}
    for decisions in (payload.get("decisions"), (payload.get("data") or {}).get("decisions")):
        for t, dec in (decisions or {}).items():
            rv = (dec or {}).get("research_view") if isinstance(dec, dict) else None
            if not isinstance(rv, dict):
                continue
            if t not in cache:
                cache[t] = material_since(t, run_at, include_filings=filings_on, include_news=news_on)
            evs = cache[t]
            if evs:
                n_news = sum(1 for e in evs if e.get("kind") == "news")
                rv["filing_watch"] = {"since": str(run_at)[:19], "count": len(evs), "events": evs[:SHOW_MAX],
                                      "filings": len(evs) - n_news, "news": n_news,
                                      "highest": "high" if any(e.get("severity") == "high" for e in evs) else "medium"}
    return payload


def development_for(ticker: str, since_iso: Optional[str]) -> Optional[dict]:
    """The material filings since the ticker's last report as ONE development for the next run (kind "filing")."""
    evs = material_since(ticker, since_iso, limit=6, include_news=False)
    if not evs:
        return None
    top = evs[0]
    head = top["title"] if len(evs) == 1 else f"{len(evs)} material filings since the last report, latest: {top['title']}"
    return {"kind": "filing", "headline": head[:200], "date": str(top["filed_at"])[:10],
            "summary": " | ".join(f"{e['source']} {str(e['filed_at'])[:10]}: {e.get('why') or e['title']}" for e in evs)[:900],
            "relevance": top.get("why") or top["title"],
            "sources": [{"title": f"{e['source']} {e.get('form') or ''} {e['title']}".strip()[:200], "url": e.get("url"),
                         "date": str(e["filed_at"])[:10], "fact": e.get("why") or ""} for e in evs]}


def developments_for(ticker: str, since_iso: Optional[str]) -> list[dict]:
    """Everything the next run of the ticker should fold in: the material filings (kind "filing") and, as a separate
    development, the material news events (kind "news_event", news_event_watcher) since its last report."""
    out = []
    f = development_for(ticker, since_iso)
    if f:
        out.append(f)
    try:
        from app.backend.services import news_event_watcher as nw
        n = nw.development_for(ticker, since_iso)
    except Exception as exc:                               # noqa: BLE001
        logger.info("filing watch: news development for %s failed: %s", ticker, exc)
        n = None
    if n:
        out.append(n)
    return out
