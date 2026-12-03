"""Why it moved (P1-5, owner 2026-12-03): why did the stock move?

Dated markers on the report's price chart at the significant moves, each with the item that explains it.

1. **Detection is deterministic** (`detect_moves`). A day is a move when its close-to-close return clears
   max(Z_MULT x the prior 60-session stdev, FLOOR_PCT) -- or when the return RELATIVE to the market index clears the
   same test on the relative series (a +1% day on a -5% tape is news too). Consecutive flagged days of the same sign
   merge into one window (compounded). The N largest per visible range are kept (RANGES), shown oldest first.
2. **Attribution never invents** (`attribute`). Items dated within one trading day either side of the window are
   candidates: a results date (FMP earnings calendar, with the EPS print), a non-routine filing (filing_events, SEC
   EDGAR, HKEXnews), a news headline. The cause line is the item's OWN words -- the judge's why / the headline / the
   EPS print -- never a model's. With nothing in the window the marker stays and says "No clear news found": the
   move happened, and hiding it would tell the reader the chart is quieter than it was.
   An optional model only PICKS among competing headlines (PRICE_MOVES_LLM=on, cheap tier, off by default); it never
   writes the cause line.
3. **Cached** per (ticker, range) in `price_moves_cache` (created lazily, JSON payload so no column ever needs an
   ALTER), refreshed on read after TTL_HOURS. A failed refresh serves the stale copy. No scheduler pass: one ticker
   costs ~5 cheap data calls plus one news call per move, once a day.
"""
from __future__ import annotations

import bisect
import json
import logging
import math
import os
import re
from datetime import date, datetime, timedelta, timezone
from typing import Callable, Optional

logger = logging.getLogger(__name__)

VERSION = 1
#: range label -> (calendar days shown, max markers). 1D is intraday: no markers.
RANGES: dict[str, tuple[int, int]] = {
    "1W": (7, 2), "1M": (31, 3), "3M": (92, 5), "1Y": (366, 8), "3Y": (1098, 10), "5Y": (1830, 12),
}
Z_MULT = 2.5
FLOOR_PCT = 4.0
VOL_WINDOW = 60
MIN_VOL_OBS = 20
#: calendar days fetched before the visible range so the first visible day has a 60-session stdev.
WARMUP_DAYS = 100
MATCH_WINDOW = 1           # trading days either side of the move window
TTL_HOURS = float(os.environ.get("PRICE_MOVES_TTL_HOURS", "12") or 12)
NO_NEWS = "No clear news found"
INDEX_FOR_MARKET = {"US": "SPY", "HK": "2800.HK"}

_CATEGORY_LABEL = {
    "results": "Results announcement", "guidance": "Guidance update", "mna": "Acquisition or disposal",
    "restatement": "Restatement", "distress": "Distress filing", "impairment": "Impairment",
    "restructuring": "Restructuring", "capital": "Capital action", "agreement": "Material agreement",
    "listing": "Listing notice", "late_filing": "Late filing notice", "periodic": "Periodic report",
    "auditor": "Auditor change", "control": "Change in control or major holder", "management": "Management change",
    "disclosure": "Regulation FD disclosure", "other": "Other material event",
}
_TIER_RANK = {"regulatory": 0, "authoritative": 1, "aggregator": 2}
#: Headline scoring (no model). A headline that says the stock moved the way it moved scores 2; one that names a
#: price-moving event scores 1; a listicle / promo / law-firm solicitation loses 3. Only a positive score (or a wire /
#: regulator headline that is not junk) may be the cause.
_UP_WORDS = re.compile(r"surg|soar|jump|rall|spike|climb|gains|gained|pops|popped|rocket|rebound|record high|涨|飙|飆|大升", re.I)
_DOWN_WORDS = re.compile(r"plung|tumbl|sink|sank|slump|drop|fall|fell|slid|crash|plummet|sell-?off|slip|tanks|tanked|"
                         r"跌|暴挫|大挫", re.I)
_EVENT_WORDS = re.compile(
    r"earning|results|revenue|profit|loss|guidance|outlook|forecast|beat|misses|missed|upgrade|downgrade|price target|"
    r"deal|acquir|merger|buyout|takeover|approv|fda|probe|investigat|antitrust|tariff|ban\b|sanction|export|"
    r"\bceo\b|resign|layoff|recall|dividend|buyback|offering|contract|guid|"
    r"业绩|財報|财报|盈利|亏损|虧損|预告|預告|指引|回购|回購|分拆|收购|收購|并购|监管|監管|罚|罰|"
    r"评级|評級|目标价|目標價|派息|配售|供股",
    re.I)
_JUNK_WORDS = re.compile(
    r"prediction|should you|stocks? to buy|best .{0,30}stocks|\b\d+ (stocks|reasons|things)|featured|\betf\b|"
    r"class action|investors? (have|who)|lawsuit filed|shareholder alert|reminds investors|deadline|"
    r"millionaire|billionaire|buffett|motley|trillion-dollar|what to know|here's (why|how|what)",
    re.I)


# ── 1. move detection ──────────────────────────────────────────────────────

def _stdev(xs: list[float]) -> Optional[float]:
    if len(xs) < 2:
        return None
    m = sum(xs) / len(xs)
    return math.sqrt(sum((x - m) ** 2 for x in xs) / (len(xs) - 1))


def _threshold(prior: list[float], k: float, floor_pct: float) -> float:
    """Percent threshold for the next return given the returns before it."""
    sd = _stdev(prior[-VOL_WINDOW:]) if len(prior) >= MIN_VOL_OBS else None
    return max(k * sd * 100.0 if sd is not None else 0.0, floor_pct)


def detect_moves(dates: list[str], closes: list[float], index_closes: Optional[dict[str, float]] = None, *,
                 visible_from: Optional[str] = None, cap: int = 8, k: float = Z_MULT,
                 floor_pct: float = FLOOR_PCT) -> list[dict]:
    """Abnormal moves in a daily close series, oldest first.

    `dates` / `closes` are aligned and ascending; `index_closes` maps date -> index close (optional). Returns dicts:
    date (last day of the window), start_date, days, move_pct, rel_move_pct, index_move_pct, threshold_pct, trigger.
    """
    n = min(len(dates), len(closes))
    rets: list[Optional[float]] = [None] * n
    rel: list[Optional[float]] = [None] * n
    idx_ret: list[Optional[float]] = [None] * n
    for i in range(1, n):
        a, b = closes[i - 1], closes[i]
        if not a or a <= 0 or b is None:
            continue
        rets[i] = b / a - 1.0
        if index_closes:
            ia, ib = index_closes.get(dates[i - 1]), index_closes.get(dates[i])
            if ia and ib and ia > 0:
                idx_ret[i] = ib / ia - 1.0
                rel[i] = rets[i] - idx_ret[i]

    flagged: list[tuple[int, int, str, float]] = []      # (i, sign, trigger, threshold)
    hist_abs: list[float] = []
    hist_rel: list[float] = []
    for i in range(1, n):
        r = rets[i]
        if r is None:
            continue
        thr = _threshold(hist_abs, k, floor_pct)
        hit = None
        if abs(r) * 100 >= thr:
            hit = (i, 1 if r > 0 else -1, "absolute", thr)
        elif rel[i] is not None:
            thr_rel = _threshold(hist_rel, k, floor_pct)
            if abs(rel[i]) * 100 >= thr_rel:
                hit = (i, 1 if rel[i] > 0 else -1, "relative", thr_rel)
        if hit:
            flagged.append(hit)
        hist_abs.append(r)
        if rel[i] is not None:
            hist_rel.append(rel[i])

    # Merge consecutive same-sign days into one window.
    windows: list[list[tuple[int, int, str, float]]] = []
    for f in flagged:
        if windows and f[0] == windows[-1][-1][0] + 1 and f[1] == windows[-1][-1][1]:
            windows[-1].append(f)
        else:
            windows.append([f])

    moves = []
    for w in windows:
        i0, i1 = w[0][0], w[-1][0]
        move = closes[i1] / closes[i0 - 1] - 1.0
        idx_move = None
        if all(idx_ret[i] is not None for i in range(i0, i1 + 1)):
            idx_move = math.prod(1 + idx_ret[i] for i in range(i0, i1 + 1)) - 1.0
        moves.append({
            "date": dates[i1][:10], "start_date": dates[i0][:10], "days": i1 - i0 + 1,
            "move_pct": round(move * 100, 2),
            "rel_move_pct": round((move - idx_move) * 100, 2) if idx_move is not None else None,
            "index_move_pct": round(idx_move * 100, 2) if idx_move is not None else None,
            "threshold_pct": round(max(x[3] for x in w), 2),
            "trigger": "absolute" if any(x[2] == "absolute" for x in w) else "relative",
        })
    if visible_from:
        moves = [m for m in moves if m["date"] >= visible_from]
    score = lambda m: max(abs(m["move_pct"]), abs(m["rel_move_pct"] or 0.0))  # noqa: E731
    moves = sorted(moves, key=score, reverse=True)[:max(0, cap)]
    return sorted(moves, key=lambda m: m["date"])


# ── 2. attribution ─────────────────────────────────────────────────────────

def _tidx(calendar: list[str], d: str) -> int:
    """Index of the first trading day on or after `d` (len(calendar) when after the last)."""
    return bisect.bisect_left(calendar, d[:10])


def _distance(i: int, lo: int, hi: int) -> int:
    return 0 if lo <= i <= hi else (lo - i if i < lo else i - hi)


def _clip(s: str, n: int = 180) -> str:
    s = re.sub(r"\s+", " ", str(s or "")).strip()
    return s if len(s) <= n else s[:n - 1].rstrip() + "…"


def _filing_cause(it: dict) -> str:
    if it.get("why"):
        return _clip(it["why"])
    title = _clip(it.get("title") or "")
    if it.get("source_name") == "SEC EDGAR":
        form = it.get("form") or ""
        label = ("Foreign issuer report" if form.startswith("6-K")
                 else _CATEGORY_LABEL.get(it.get("category") or "", "Filing"))
        return f"{label} ({form})" if form else label
    return title


def _earnings_cause(it: dict) -> str:
    a, e = it.get("eps_actual"), it.get("eps_estimated")
    if a is not None and e is not None:
        verdict = "beat" if a >= e else "missed"
        return f"Quarterly results: EPS {a:.2f} {verdict} the {e:.2f} expected"
    return "Quarterly results"


def headline_score(title: str, sign: int) -> int:
    t = title or ""
    score = 0
    if (_UP_WORDS if sign > 0 else _DOWN_WORDS).search(t):
        score += 2
    if _EVENT_WORDS.search(t):
        score += 1
    if _JUNK_WORDS.search(t):
        score -= 3
    return score


def _news_key(it: dict, dist: int, sign: int):
    return (-headline_score(it.get("title") or "", sign), dist, _TIER_RANK.get(it.get("tier") or "aggregator", 2))


def _strong_news(it: dict, sign: int) -> bool:
    """A headline may be the cause only when it says the stock moved that way or names a price-moving event, or comes
    from a regulator / wire and is not junk. An aggregator's market-wrap or flow line sits under `also`, never as the
    cause."""
    score = headline_score(it.get("title") or "", sign)
    return score > 0 or (score == 0 and (it.get("tier") or "aggregator") != "aggregator")


def _source(it: Optional[dict]) -> dict:
    if not it:
        return {"source_type": None, "source_url": None, "source_title": None, "source_name": None}
    return {"source_type": it["kind"], "source_url": it.get("url") or None,
            "source_title": _clip(it.get("title") or "", 200) or None, "source_name": it.get("source_name")}


def attribute(move: dict, items: list[dict], calendar: list[str], *, window: int = MATCH_WINDOW,
              llm_pick: Optional[Callable[[dict, list[dict]], Optional[int]]] = None) -> dict:
    """The cause of one move from the items dated within `window` trading days of it.

    Items: {kind: earnings|filing|news, date, title, url, source_name, ...}. Order of evidence: a results date, then a
    material / high-signal filing, then news (headline_score, then closeness, then provenance tier; a weak headline is
    never the cause), then any other non-routine filing. No candidate -> NO_NEWS and no source.
    """
    lo, hi = _tidx(calendar, move["start_date"]), _tidx(calendar, move["date"])
    cands = []
    for it in items:
        d = str(it.get("date") or "")[:10]
        if not d:
            continue
        dist = _distance(_tidx(calendar, d), lo, hi)
        if dist <= window:
            cands.append((dist, it))
    earn = sorted([c for c in cands if c[1]["kind"] == "earnings"], key=lambda c: c[0])
    fil = [c for c in cands if c[1]["kind"] == "filing"]
    fil_hi = sorted([c for c in fil if c[1].get("material") or c[1].get("signal") == "high"],
                    key=lambda c: (0 if c[1].get("material") else 1, c[0]))
    fil_med = sorted([c for c in fil if c not in fil_hi], key=lambda c: c[0])
    sign = 1 if (move.get("move_pct") or 0) >= 0 else -1
    if move.get("trigger") == "relative" and move.get("rel_move_pct") is not None:
        sign = 1 if move["rel_move_pct"] >= 0 else -1
    news = sorted([c for c in cands if c[1]["kind"] == "news"], key=lambda c: _news_key(c[1], c[0], sign))

    cause, src, kind, picked_by = NO_NEWS, None, None, "rule"
    if earn:
        e = earn[0][1]
        cause, kind = _earnings_cause(e), "earnings"
        results = [c for c in fil_hi if c[1].get("category") == "results"]
        strong = [c for c in news if _strong_news(c[1], sign)]
        src = (results or fil_hi or strong or [(0, None)])[0][1]
    elif fil_hi:
        src = fil_hi[0][1]
        cause, kind = _filing_cause(src), "filing"
    elif news and _strong_news(news[0][1], sign):
        best = news[0]
        top = _news_key(best[1], best[0], sign)[:2]
        tied = [c for c in news if _news_key(c[1], c[0], sign)[:2] == top]
        if llm_pick and len(tied) > 1:
            try:
                pick = llm_pick(move, [c[1] for c in tied[:6]])
            except Exception as exc:                       # noqa: BLE001
                logger.info("price moves: llm pick failed: %s", exc)
                pick = None
            if isinstance(pick, int) and 0 <= pick < min(len(tied), 6):
                best, picked_by = tied[pick], "model"
        src = best[1]
        cause, kind = _clip(src.get("title") or ""), "news"
    elif fil_med:
        src = fil_med[0][1]
        cause, kind = _filing_cause(src), "filing"

    used = {id(src)} if src else set()
    others = []
    for _d, it in (fil_hi + news + fil_med):
        if id(it) in used or not it.get("url"):
            continue
        if it["kind"] == "news" and headline_score(it.get("title") or "", sign) < 0:
            continue                                       # listicles and law-firm solicitations are not context
        others.append({"title": _clip(it.get("title") or "", 160), "url": it["url"], "source_type": it["kind"]})
        used.add(id(it))
        if len(others) >= 2:
            break
    out = {**move, "cause": cause, "cause_kind": kind, "picked_by": picked_by, **_source(src), "also": others}
    if kind == "earnings":
        out["source_type"] = "earnings" if not src else src["kind"]
    return out


# ── data (network; every fetcher injectable, every failure -> empty) ───────

def _safe(fn, *a, **kw):
    try:
        return fn(*a, **kw)
    except Exception as exc:                               # noqa: BLE001
        logger.info("price moves: %s failed: %s", getattr(fn, "__name__", fn), exc)
        return None


def _market(ticker: str) -> Optional[str]:
    try:
        from src.filings.events import market_of
        return market_of(ticker)
    except Exception:                                      # noqa: BLE001
        return None


def _canon(ticker: str) -> str:
    try:
        from src.tools.ticker_canonical import canonical_ticker
        return (canonical_ticker(ticker) or ticker).upper()
    except Exception:                                      # noqa: BLE001
        return ticker.upper()


def fetch_closes(ticker: str, start: str, end: str) -> list[tuple[str, float]]:
    from src.tools.api import get_prices
    rows = get_prices(ticker, start, end) or []
    out = {}
    for p in rows:
        t = str(getattr(p, "time", "") or "")[:10]
        c = getattr(p, "close", None)
        if t and c:
            out[t] = float(c)
    return sorted(out.items())


def _stored_filings(ticker: str, start: str, end: str) -> list[dict]:
    from app.backend.services import filing_watcher
    from src.data import db
    filing_watcher.ensure_table()
    rows = db.query("SELECT source, form, title, url, filed_at, signal, category, material, why FROM filing_events "
                    "WHERE ticker = ? AND filed_at >= ? AND filed_at <= ? AND signal <> 'routine'",
                    [_canon(ticker), start, end + "T23:59:59"]) or []
    cols = ("source", "form", "title", "url", "filed_at", "signal", "category", "material", "why")
    out = []
    for r in rows:
        d = {c: filing_watcher._row(r, c, i) for i, c in enumerate(cols)}
        out.append({"kind": "filing", "date": str(d["filed_at"])[:10], "title": d["title"], "url": d["url"],
                    "source_name": d["source"], "form": d["form"], "signal": d["signal"], "category": d["category"],
                    "material": bool(d["material"]), "why": d["why"]})
    return out


def _live_filings(ticker: str, start: str) -> list[dict]:
    from src.filings import events as ev
    m = _market(ticker)
    since = date.fromisoformat(start)
    raw = ev.sec_events(ticker, since) if m == "US" else ev.hk_events(_canon(ticker), since) if m == "HK" else []
    return [{"kind": "filing", "date": str(e["filed_at"])[:10], "title": e["title"], "url": e.get("url"),
             "source_name": e["source"], "form": e.get("form"), "signal": e["signal"], "category": e.get("category"),
             "material": False, "why": None}
            for e in (raw or []) if e.get("signal") != "routine"]


def _earnings(ticker: str, end: str) -> list[dict]:
    from src.tools.api import get_earnings_surprises
    rows = get_earnings_surprises(ticker, end, limit=24) or []
    return [{"kind": "earnings", "date": r["date"], "title": "Quarterly results", "url": None,
             "source_name": "Earnings calendar", "eps_actual": r.get("eps_actual"),
             "eps_estimated": r.get("eps_estimated")} for r in rows if r.get("date")]


def _news_rows(rows) -> list[dict]:
    from app.backend.services.news_store import classify_tier
    out = []
    for n in rows or []:
        d = n if isinstance(n, dict) else (n.model_dump() if hasattr(n, "model_dump") else {})
        title = d.get("title") or ""
        when = str(d.get("published_at") or d.get("date") or "")[:10]
        if not title or not when:
            continue
        site = d.get("site") or d.get("source") or ""
        out.append({"kind": "news", "date": when, "title": title, "url": d.get("url"), "source_name": site or None,
                    "tier": d.get("source_tier") or classify_tier(site)})
    return out


def fmp_news_window(ticker: str, start: str, end: str, limit: int = 50) -> list[dict]:
    """FMP /news/stock between two dates. get_company_news sends publishedAfter/Before (ignored by FMP: it returns the
    latest items) and leaves _fmp_get's free-tier cap of 5 on; this window needs from/to and the full page."""
    from src.tools.api import _STABLE, _fmp_get, _get_key
    rows = _fmp_get(f"{_STABLE}/news/stock", {"symbols": ticker, "from": start, "to": end, "limit": limit, "page": 0},
                    _get_key(None), uncap=True)
    return [{"title": r.get("title") or "", "url": r.get("url"), "site": r.get("site") or r.get("source") or "",
             "published_at": str(r.get("publishedDate") or r.get("date") or "")[:19]}
            for r in (rows if isinstance(rows, list) else [])]


def _news(ticker: str, moves: list[dict], start: str, end: str) -> list[dict]:
    from app.backend.services import news_store
    from src.tools.api import get_company_news
    out = _news_rows(news_store.get_items(_canon(ticker), limit=200))
    if _market(ticker) == "US":
        for m in moves:          # FMP serves history by date: one call per move window
            s = (date.fromisoformat(m["start_date"]) - timedelta(days=3)).isoformat()
            e = (date.fromisoformat(m["date"]) + timedelta(days=1)).isoformat()
            out += _news_rows(_safe(fmp_news_window, ticker, s, e))
    else:                        # HK / other adapters serve a recent list regardless of dates: one call
        out += _news_rows(_safe(get_company_news, ticker, end, start, 100))
    seen, uniq = set(), []
    for it in out:
        key = (it["date"], (it["title"] or "").strip().lower()[:120])
        if key not in seen:
            seen.add(key)
            uniq.append(it)
    return uniq


def gather_items(ticker: str, moves: list[dict], start: str, end: str) -> list[dict]:
    items: list[dict] = []
    for fn, args in ((_stored_filings, (ticker, start, end)), (_live_filings, (ticker, start)),
                     (_earnings, (ticker, end)), (_news, (ticker, moves, start, end))):
        items += _safe(fn, *args) or []
    # A filing seen both in the store (judged) and live keeps the judged copy.
    seen, out = set(), []
    for it in items:
        key = (it["kind"], it.get("url") or it.get("title"), it["date"])
        if key in seen:
            continue
        seen.add(key)
        out.append(it)
    return out


# ── optional model tie-break (picks, never writes) ─────────────────────────

def llm_enabled() -> bool:
    return os.environ.get("PRICE_MOVES_LLM", "off").strip().lower() in ("1", "on", "true", "yes")


def default_llm_pick(move: dict, cands: list[dict]) -> Optional[int]:
    """Which headline best explains the move: an index into `cands`, or None. Cheap tier, one short call."""
    from src.llm.models import ModelProvider, get_model
    model = os.environ.get("PRICE_MOVES_MODEL", "deepseek-v4-flash")
    llm = get_model(model, ModelProvider.DEEPSEEK, None)
    if llm is None:
        return None
    lines = "\n".join(f"{i}. [{c['date']}] {c.get('title') or ''}" for i, c in enumerate(cands))
    prompt = (f"A stock moved {move['move_pct']:+.1f}% on {move['date']}. Which ONE headline below most directly explains "
              f"that move? If none does, answer null.\n{lines}\n\nRespond in JSON format: {{\"index\": <number or null>}}")
    raw = llm.invoke([("human", prompt)])
    text = raw.content if hasattr(raw, "content") else str(raw)
    m = re.search(r"\"index\"\s*:\s*(null|\d+)", str(text))
    return None if not m or m.group(1) == "null" else int(m.group(1))


# ── compute + cache ────────────────────────────────────────────────────────

def compute_moves(ticker: str, range_key: str, *, today: Optional[date] = None,
                  closes_fn: Callable = fetch_closes, items_fn: Callable = gather_items,
                  llm_pick: Optional[Callable] = None) -> dict:
    range_key = range_key.upper()
    today = today or datetime.now(timezone.utc).date()
    base = {"ticker": ticker.upper(), "range": range_key, "as_of": today.isoformat(), "version": VERSION,
            "thresholds": {"z_mult": Z_MULT, "floor_pct": FLOOR_PCT, "vol_window": VOL_WINDOW,
                           "match_window_days": MATCH_WINDOW},
            "index": None, "events": []}
    if range_key not in RANGES:
        return base
    days, cap = RANGES[range_key]
    visible_from = (today - timedelta(days=days)).isoformat()
    start = (today - timedelta(days=days + WARMUP_DAYS)).isoformat()
    end = today.isoformat()
    series = closes_fn(ticker, start, end) or []
    if len(series) < 3:
        base["error"] = "no_prices"
        return base
    idx_sym = INDEX_FOR_MARKET.get(_market(ticker) or "")
    idx = dict(_safe(closes_fn, idx_sym, start, end) or []) if idx_sym else {}
    base["index"] = idx_sym if idx else None
    dates = [d for d, _ in series]
    moves = detect_moves(dates, [c for _, c in series], idx or None, visible_from=visible_from, cap=cap)
    if not moves:
        return base
    items = items_fn(ticker, moves, (date.fromisoformat(moves[0]["start_date"]) - timedelta(days=5)).isoformat(), end)
    pick = llm_pick if llm_pick is not None else (default_llm_pick if llm_enabled() else None)
    base["events"] = [attribute(m, items, dates, llm_pick=pick) for m in moves]
    return base


_DDL = ("CREATE TABLE IF NOT EXISTS price_moves_cache (ticker TEXT NOT NULL, range_key TEXT NOT NULL, "
        "computed_at TEXT NOT NULL, version INTEGER NOT NULL, payload_json TEXT NOT NULL, "
        "PRIMARY KEY (ticker, range_key))")
_ready_key: Optional[tuple] = None


def ensure_table() -> None:
    global _ready_key
    from src.data import db
    key = ("pg",) if db.is_postgres() else ("sqlite", db.get_db_path())
    if key != _ready_key:
        db.ensure_table(_DDL)
        _ready_key = key


def _read_cache(ticker: str, range_key: str) -> Optional[tuple[datetime, int, dict]]:
    from src.data import db
    r = db.query_one("SELECT computed_at, version, payload_json FROM price_moves_cache WHERE ticker = ? AND range_key = ?",
                     [ticker, range_key])
    if not r:
        return None
    try:
        at = datetime.fromisoformat(str(r["computed_at"]))
        return (at if at.tzinfo else at.replace(tzinfo=timezone.utc)), int(r["version"]), json.loads(r["payload_json"])
    except Exception:                                      # noqa: BLE001
        return None


def _write_cache(ticker: str, range_key: str, payload: dict, at: datetime) -> None:
    from src.data import db
    db.execute("INSERT INTO price_moves_cache (ticker, range_key, computed_at, version, payload_json) VALUES (?, ?, ?, ?, ?) "
               "ON CONFLICT (ticker, range_key) DO UPDATE SET computed_at = excluded.computed_at, "
               "version = excluded.version, payload_json = excluded.payload_json",
               [ticker, range_key, at.isoformat(timespec="seconds"), VERSION, json.dumps(payload, default=str)])


def get_moves(ticker: str, range_key: str = "1Y", *, now: Optional[datetime] = None,
              compute: Callable[..., dict] = compute_moves) -> dict:
    """The cached result when fresh (< TTL_HOURS, same VERSION), else recompute and store. Never raises."""
    t = (ticker or "").strip().upper()
    rk = (range_key or "1Y").strip().upper()
    now = now or datetime.now(timezone.utc)
    if rk not in RANGES:
        return {"ticker": t, "range": rk, "events": [], "index": None, "cached": False}
    cached = None
    try:
        ensure_table()
        cached = _read_cache(t, rk)
    except Exception as exc:                               # noqa: BLE001
        logger.info("price moves: cache read %s/%s failed: %s", t, rk, exc)
    if cached and cached[1] == VERSION and now - cached[0] < timedelta(hours=TTL_HOURS):
        return {**cached[2], "cached": True, "computed_at": cached[0].isoformat(timespec="seconds")}
    try:
        payload = compute(t, rk, today=now.date())
    except Exception as exc:                               # noqa: BLE001
        logger.warning("price moves: compute %s/%s failed: %s", t, rk, exc)
        payload = None
    if payload is None or payload.get("error"):
        if cached:                                         # a failed refresh serves the stale copy
            return {**cached[2], "cached": True, "stale": True, "computed_at": cached[0].isoformat(timespec="seconds")}
        return {**(payload or {"ticker": t, "range": rk, "events": [], "index": None}), "cached": False}
    try:
        _write_cache(t, rk, payload, now)
    except Exception as exc:                               # noqa: BLE001
        logger.info("price moves: cache write %s/%s failed: %s", t, rk, exc)
    return {**payload, "cached": False, "computed_at": now.isoformat(timespec="seconds")}
