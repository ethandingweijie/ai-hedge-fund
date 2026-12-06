"""News terminal (owner, 2026-12-06): one ranked feed of STORIES across a scope of tickers.

The /news page used to list raw headlines for the watchlist. The terminal groups them into stories and ranks them, over
a scope the reader picks: the covered universe, their holdings, their watchlist, or holdings + watchlist ("mine").

Built entirely from what the watchers already store -- no new model call, no new upstream fetch:

  * **News stories** -- the ticker's `news_items` in the window, grouped by news_event_watcher.cluster (the same
    deterministic clustering the material-event watcher uses, so a story here is the story it judged). When the watcher
    has judged the story (news_events, matched by item or key terms), its verdict rides along: material, severity,
    direction, drivers, why.
  * **Filings** -- non-routine `filing_events` (the company speaking: results, guidance, offerings, ...), with the
    materiality judge's verdict. Routine filings never appear.

**Importance (0-100) is a disclosed formula, not a model score** (importance()). A judged verdict sets the band
(material high 90 / medium 78 / low 66; judged not material caps at 40); an unjudged story is scored on its evidence
-- reputable newsrooms, how many outlets, trigger words -- and capped at 55, below every material verdict, so an
unjudged story never outranks a judged one. Plaintiff-firm advertising carried only by press-release wires scores 8
(the materiality desk's own rule: a law firm "investigating claims" is advertising, not a lawsuit). Every story carries `importance_basis`, the sentence that explains its score.

Headlines are always an outlet's or the filing's own words (the cluster's lead item); `why` is the materiality desk's
sentence, shown only when the desk wrote one. Nothing here writes text of its own.
"""
from __future__ import annotations

import json
import logging
import threading
import time
from datetime import datetime, timedelta, timezone
from typing import Optional

logger = logging.getLogger(__name__)

SCOPES = ("mine", "holdings", "watchlist", "covered")
#: plus "ticker" (one company, with `ticker=`), used by the report's News tab
#: the most tickers one feed reads (a feed is per-ticker store reads; holdings + watchlist rarely pass 60)
MAX_TICKERS = 80
DEFAULT_HOURS = 48
MAX_HOURS = 24 * 7
#: a feed is cached this long per (scope tickers, window): the sweep writes every 15-60 min, a reader refreshes often
CACHE_S = 45.0

_CACHE: dict[tuple, tuple[float, list[dict]]] = {}
_LOCK = threading.Lock()


def _now() -> datetime:
    return datetime.now(timezone.utc)


def _iso_naive(dt: datetime) -> str:
    return dt.replace(tzinfo=None).isoformat(timespec="seconds")


# ── scope ──────────────────────────────────────────────────────────────────

def holdings_tickers(user_id: Optional[int]) -> list[str]:
    from src.data import db
    if user_id is None:
        return []
    try:
        rows = db.query("SELECT DISTINCT ticker FROM user_holdings WHERE user_id = ?", [user_id]) or []
    except Exception as exc:                               # noqa: BLE001
        logger.info("news terminal: holdings unreadable: %s", exc)
        return []
    return _dedupe(r["ticker"] for r in rows)


def covered_tickers() -> list[str]:
    try:
        from src.data.covered_universe import tickers
        return _dedupe(tickers())
    except Exception as exc:                               # noqa: BLE001
        logger.info("news terminal: covered universe unreadable: %s", exc)
        return []


def _dedupe(values) -> list[str]:
    out: list[str] = []
    for v in values:
        t = str(v or "").strip().upper()
        if t and t not in out:
            out.append(t)
    return out


def scope_tickers(scope: str, user_id: Optional[int]) -> list[str]:
    from app.backend.services import news_ingest
    if scope == "covered":
        return covered_tickers()[:MAX_TICKERS]
    if user_id is None:
        # signed out there is no "mine": the shared watchlist, like the old feed
        return news_ingest.watchlist_tickers(user_id=None)[:MAX_TICKERS]
    if scope == "holdings":
        return holdings_tickers(user_id)[:MAX_TICKERS]
    if scope == "watchlist":
        return news_ingest.watchlist_tickers(user_id=user_id)[:MAX_TICKERS]
    return _dedupe([*holdings_tickers(user_id), *news_ingest.watchlist_tickers(user_id=user_id)])[:MAX_TICKERS]


def default_scope(user_id: Optional[int]) -> str:
    """'mine' when the reader follows anything, else the covered universe (a new account's page is never empty)."""
    from app.backend.services import news_ingest
    if user_id is not None and (holdings_tickers(user_id) or news_ingest.watchlist_tickers(user_id=user_id)):
        return "mine"
    return "covered"


# ── importance ─────────────────────────────────────────────────────────────

_VERDICT_SCORE = {"high": 90, "medium": 78, "low": 66}


def importance(story: dict) -> tuple[int, str]:
    """(score 0-100, the sentence that explains it). See the module docstring for the bands."""
    sev = str(story.get("severity") or "").lower()
    if story.get("judged") and story.get("material"):
        base = _VERDICT_SCORE.get(sev, 78)
        bump = min(5, max(0, int(story.get("reputable_count") or 0) - 1)) if story["kind"] == "news" else 0
        what = "filing" if story["kind"] == "filing" else "story"
        return min(99, base + bump), f"Material {what}, {sev or 'medium'} severity (materiality desk)"
    if story["kind"] == "filing":
        if story.get("judged"):
            return 35, "Filing judged not material"
        hi = story.get("signal") == "high"
        return (50 if hi else 30), ("Results / high-signal filing, not yet reviewed" if hi
                                     else "Non-routine filing, not yet reviewed")
    if story.get("law_firm_notice"):
        return 8, "Law-firm notices seeking plaintiffs (press-release wires only); not itself a lawsuit"
    outlets = len(story.get("reputable_outlets") or [])
    items = int(story.get("item_count") or 1)
    trig = bool(story.get("triggers"))
    score = 15 + 10 * min(outlets, 3) + 3 * min(items - 1, 5) + (12 if trig else 0)
    parts = [f"{outlets} reputable newsroom{'s' if outlets != 1 else ''}", f"{items} article{'s' if items != 1 else ''}"]
    if trig:
        parts.append(f"names {', '.join(story['triggers'][:2])}")
    if story.get("judged"):
        return min(40, score), "Judged not material; " + ", ".join(parts)
    return min(55, score), "Not yet reviewed; " + ", ".join(parts)


# ── stories ────────────────────────────────────────────────────────────────

def _news_stories(ticker: str, since: datetime, now: datetime) -> list[dict]:
    from app.backend.services import news_event_watcher as nw
    since_iso = _iso_naive(since)
    items = nw.window_items(ticker, since_iso)
    if not items:
        return []
    try:
        names = nw.company_names(ticker)
        background = nw.background_titles(ticker, _iso_naive(now - timedelta(days=30)))
    except Exception:                                      # noqa: BLE001
        names, background = [], []
    stories = nw.cluster(items, ticker, names, background)
    try:
        nw.ensure_table()
        stored = nw.recent_events(ticker, days=max(nw.MATCH_DAYS, (now - since).days + 1), now=now)
    except Exception:                                      # noqa: BLE001
        stored = []
    out = []
    for s in stories:
        prev = nw.match_stored(s, stored) if stored else None
        srcs = nw.sources_of(s)
        if not srcs:
            continue        # only excluded outlets (video, stock-picking) carried it
        its = s.get("items") or []
        ads = [i for i in its if nw._LAWFIRM_RX.search(nw._norm(i.get("title") or ""))]
        wires = [i for i in its if i.get("outlet") == nw.WIRE_T]
        # no newsroom carries it (only press-release wires, plus video / stock-picking noise), it is plaintiff-firm
        # advertising, and it is about litigation or mostly adverts
        notice = (bool(ads) and bool(wires) and all(i.get("outlet") in (nw.WIRE_T, nw.EXCLUDED_T) for i in its)
                  and ("litigation" in (s.get("triggers") or []) or 2 * len(ads) >= len(wires)))
        st = {"id": nw.event_id_for(ticker, s), "kind": "news", "ticker": ticker,
              # plaintiff-firm advertising carried only by press-release wires: a notice, not a lawsuit
              "law_firm_notice": notice,
              "headline": s["headline"], "url": s.get("url"),
              "first_at": s["first_at"], "last_at": s["last_at"],
              "item_count": s["item_count"], "reputable_count": s["reputable_count"],
              "reputable_outlets": s["reputable_outlets"], "triggers": s["triggers"],
              "sources": [{k: x.get(k) for k in ("title", "url", "site", "published_at")} for x in srcs[:8]],
              "judged": prev is not None and prev.get("judged_by") is not None,
              "material": bool(prev and prev.get("material")), "severity": (prev or {}).get("severity"),
              "direction": (prev or {}).get("direction"), "drivers": (prev or {}).get("drivers") or [],
              "why": (prev or {}).get("why") if prev and prev.get("material") else None}
        out.append(st)
    return out


def _filing_stories(tickers: list[str], since: datetime) -> list[dict]:
    from src.data import db
    from app.backend.services import filing_watcher as fw
    if not tickers:
        return []
    try:
        fw.ensure_table()
    except Exception:                                      # noqa: BLE001
        return []
    out = []
    since_iso = _iso_naive(since)
    for i in range(0, len(tickers), 200):
        chunk = tickers[i:i + 200]
        try:
            rows = db.query(
                "SELECT event_id, ticker, source, form, title, url, filed_at, signal, category, material, severity, "
                "direction, drivers_json, why, judged_by FROM filing_events WHERE signal <> 'routine' AND filed_at >= ? "
                "AND ticker IN (" + ", ".join("?" * len(chunk)) + ")", [since_iso, *chunk]) or []
        except Exception as exc:                           # noqa: BLE001
            logger.info("news terminal: filing_events unreadable: %s", exc)
            return out
        for r in rows:
            r = dict(r)
            try:
                drivers = json.loads(r.get("drivers_json") or "[]")
            except (TypeError, ValueError):
                drivers = []
            label = f"{r.get('source') or ''} {r.get('form') or ''}".strip()
            at = str(r.get("filed_at") or "")[:19].replace("T", " ")
            out.append({"id": r["event_id"], "kind": "filing", "ticker": str(r["ticker"]).upper(),
                        "headline": r.get("title") or label, "url": r.get("url"),
                        "first_at": at, "last_at": at, "item_count": 1, "reputable_count": 0,
                        "reputable_outlets": [], "triggers": [], "category": r.get("category"),
                        "signal": r.get("signal"), "form_label": label,
                        "sources": [{"title": r.get("title"), "url": r.get("url"), "site": label, "published_at": at}],
                        "judged": r.get("judged_by") == "model",
                        "material": bool(r.get("material")), "severity": r.get("severity"),
                        "direction": r.get("direction"), "drivers": drivers,
                        "why": r.get("why") if r.get("material") else None})
    return out


def _report_links(tickers: list[str]) -> dict[str, dict]:
    """Covered names link to their published report; rating and target come along for the row."""
    try:
        from app.backend.services.covered_universe import coverage_list
        rows = coverage_list()
    except Exception:                                      # noqa: BLE001
        return {}
    want = set(tickers)
    return {r["ticker"]: {"run_id": r.get("run_id"), "name": r.get("name"), "rating": r.get("rating"),
                          "target": r.get("target"), "currency": r.get("currency")}
            for r in rows if r["ticker"] in want and r.get("status") == "ready"}


def stories_for(tickers: list[str], hours: int = DEFAULT_HOURS, now: Optional[datetime] = None,
                use_cache: bool = True) -> list[dict]:
    """Every story for the tickers in the window, scored, newest first (the caller filters and re-sorts)."""
    now = now or _now()
    hours = max(1, min(int(hours or DEFAULT_HOURS), MAX_HOURS))
    key = (tuple(sorted(tickers)), hours)
    if use_cache:
        with _LOCK:
            hit = _CACHE.get(key)
            if hit and time.monotonic() - hit[0] < CACHE_S:
                return [dict(s) for s in hit[1]]
    since = now - timedelta(hours=hours)
    stories: list[dict] = []
    for t in tickers:
        try:
            stories.extend(_news_stories(t, since, now))
        except Exception as exc:                           # noqa: BLE001
            logger.info("news terminal: stories for %s failed: %s", t, exc)
    stories.extend(_filing_stories(tickers, since))
    links = _report_links(tickers)
    for s in stories:
        s["importance"], s["importance_basis"] = importance(s)
        link = links.get(s["ticker"])
        if link:
            s["report"] = link
    stories.sort(key=lambda s: (s["last_at"], s["importance"]), reverse=True)
    with _LOCK:
        _CACHE[key] = (time.monotonic(), stories)
        if len(_CACHE) > 200:
            for k in sorted(_CACHE, key=lambda k: _CACHE[k][0])[:100]:
                _CACHE.pop(k, None)
    return [dict(s) for s in stories]


def feed(scope: Optional[str], user_id: Optional[int], *, min_importance: int = 0, sort: str = "latest",
         hours: int = DEFAULT_HOURS, ticker: Optional[str] = None, limit: int = 150) -> dict:
    if scope == "ticker" and ticker:
        # one company: the report's News tab (owner, 2026-12-06)
        tickers = [ticker.strip().upper()]
    else:
        scope = scope if scope in SCOPES else default_scope(user_id)
        tickers = scope_tickers(scope, user_id)
    stories = stories_for(tickers, hours=hours)
    total = len(stories)
    if ticker:
        stories = [s for s in stories if s["ticker"] == ticker.strip().upper()]
    stories = [s for s in stories if s["importance"] >= max(0, min(int(min_importance or 0), 100))]
    if sort == "top":
        stories.sort(key=lambda s: (s["importance"], s["last_at"]), reverse=True)
    return {"scope": scope, "tickers": tickers, "hours": max(1, min(int(hours or DEFAULT_HOURS), MAX_HOURS)),
            "total": total, "shown": min(len(stories), limit), "stories": stories[:limit],
            "as_of": _iso_naive(_now())}
