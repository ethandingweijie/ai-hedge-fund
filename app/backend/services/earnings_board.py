"""Earnings calendar (owner, 2026-12-06): next results date, consensus, last quarter's actual vs estimate.

One FMP call per ticker (/stable/earnings, the per-symbol history: upcoming rows carry the consensus estimate with no
actual, reported rows carry both), cached in `earnings_board_cache` (JSON payload, created lazily, so no column ever
needs an ALTER) for TTL_HOURS. The consensus shown is FMP's -- a third party's -- and is labelled as such; nothing here
feeds a valuation.

"Results filed" closes the gap before FMP posts the actual: when the filing watcher has stored a results filing
(`filing_events.category = 'results'`: 8-K item 2.02, an HKEX results announcement, a TDnet 決算短信 ...) dated on or
after the next scheduled date, the row says so and links the filing, and the ticker's cache is refreshed on read so
FMP's figures appear as soon as FMP has them. The filing's own figures are never parsed into the row: the row shows
the provider's numbers or none.

Revenue surprise is withheld when the actual and the estimate are not on the same basis -- FMP's DBS row of
2026-08-05 set a half-year actual (S$12.36bn) against a quarterly estimate (S$5.98bn). A ratio outside
[1/REV_BASIS_RATIO, REV_BASIS_RATIO] is called a basis mismatch and the surprise is left blank.
"""
from __future__ import annotations

import json
import logging
import os
import threading
from datetime import date, datetime, timedelta, timezone
from typing import Callable, Optional

logger = logging.getLogger(__name__)

TTL_HOURS = 12
REV_BASIS_RATIO = 1.6
#: a results filing this many days before the scheduled date still counts (FMP dates drift by a day or two)
FILED_EARLY_DAYS = 3
#: reported rows are shown as "recent" for this long after the date
RECENT_DAYS = 14
FETCH_CONCURRENCY = 8
_STABLE = "https://financialmodelingprep.com/stable"

_DDL = ("CREATE TABLE IF NOT EXISTS earnings_board_cache (ticker TEXT PRIMARY KEY, payload_json TEXT NOT NULL, "
        "fetched_at TEXT NOT NULL)")
_ready = False
_ready_lock = threading.Lock()


def _now() -> datetime:
    return datetime.now(timezone.utc)


def _iso(dt: Optional[datetime] = None) -> str:
    return (dt or _now()).replace(tzinfo=None).isoformat(timespec="seconds")


def ensure_table() -> None:
    global _ready
    if _ready:
        return
    from src.data import db
    with _ready_lock:
        if not _ready:
            db.execute(_DDL)
            _ready = True


# ── provider ───────────────────────────────────────────────────────────────

def _f(v) -> Optional[float]:
    try:
        x = float(v)
    except (TypeError, ValueError):
        return None
    return x if x == x else None


def fetch_rows(ticker: str) -> Optional[list[dict]]:
    """FMP /stable/earnings for the ticker, newest first; None on failure (not cached, so the next read retries)."""
    api_key = os.environ.get("FMP_API_KEY") or ""
    if not api_key:
        return None
    try:
        from src.tools.fmp_transcripts import to_fmp_symbol
        sym = (to_fmp_symbol(ticker) or ticker).upper()
    except Exception:                                      # noqa: BLE001
        sym = ticker.upper()
    try:
        import requests
        resp = requests.get(f"{_STABLE}/earnings", params={"symbol": sym, "limit": 8, "apikey": api_key}, timeout=12)
        if resp.status_code != 200:
            return None
        data = resp.json() or []
    except Exception as exc:                               # noqa: BLE001
        logger.info("earnings board: fetch %s failed: %s", ticker, exc)
        return None
    out = []
    for r in data if isinstance(data, list) else []:
        d = str(r.get("date") or "")[:10]
        if not d:
            continue
        out.append({"date": d, "eps_actual": _f(r.get("epsActual")), "eps_estimate": _f(r.get("epsEstimated")),
                    "revenue_actual": _f(r.get("revenueActual")), "revenue_estimate": _f(r.get("revenueEstimated")),
                    "updated": str(r.get("lastUpdated") or "")[:10] or None})
    out.sort(key=lambda r: r["date"], reverse=True)
    return out


def _cached(ticker: str) -> Optional[tuple[list[dict], str]]:
    from src.data import db
    rows = db.query("SELECT payload_json, fetched_at FROM earnings_board_cache WHERE ticker = ?", [ticker]) or []
    if not rows:
        return None
    r = dict(rows[0])
    try:
        return json.loads(r["payload_json"]), str(r["fetched_at"])
    except (TypeError, ValueError):
        return None


def _store(ticker: str, rows: list[dict]) -> None:
    from src.data import db
    db.execute("INSERT INTO earnings_board_cache (ticker, payload_json, fetched_at) VALUES (?, ?, ?) "
               "ON CONFLICT (ticker) DO UPDATE SET payload_json = EXCLUDED.payload_json, fetched_at = EXCLUDED.fetched_at",
               [ticker, json.dumps(rows), _iso()])


# ── results filings ────────────────────────────────────────────────────────

def results_filings(tickers: list[str], since: str) -> dict[str, dict]:
    """The newest results filing per ticker on or after `since` (YYYY-MM-DD)."""
    from src.data import db
    out: dict[str, dict] = {}
    if not tickers:
        return out
    try:
        from app.backend.services import filing_watcher as fw
        fw.ensure_table()
        for i in range(0, len(tickers), 200):
            chunk = tickers[i:i + 200]
            rows = db.query("SELECT ticker, source, form, title, url, filed_at FROM filing_events WHERE category = 'results' "
                            "AND filed_at >= ? AND ticker IN (" + ", ".join("?" * len(chunk)) + ") ORDER BY filed_at",
                            [since, *chunk]) or []
            for r in rows:
                r = dict(r)
                out[str(r["ticker"]).upper()] = {"filed_at": str(r["filed_at"])[:19], "title": r.get("title"),
                                                 "url": r.get("url"),
                                                 "source": f"{r.get('source') or ''} {r.get('form') or ''}".strip()}
    except Exception as exc:                               # noqa: BLE001
        logger.info("earnings board: results filings unreadable: %s", exc)
    return out


# ── one row ────────────────────────────────────────────────────────────────

def _surprise(actual: Optional[float], est: Optional[float]) -> Optional[float]:
    if actual is None or est is None or est == 0:
        return None
    return round((actual - est) / abs(est) * 100, 1)


def _basis_ok(actual: Optional[float], est: Optional[float]) -> bool:
    if actual is None or est is None or est <= 0 or actual <= 0:
        return actual is not None and est is not None
    r = actual / est
    return 1 / REV_BASIS_RATIO <= r <= REV_BASIS_RATIO


def build_row(ticker: str, rows: list[dict], today: date, filing: Optional[dict]) -> dict:
    t = today.isoformat()
    upcoming = sorted([r for r in rows if r["date"] >= t and r["eps_actual"] is None and r["revenue_actual"] is None],
                      key=lambda r: r["date"])
    reported = [r for r in rows if r["eps_actual"] is not None or r["revenue_actual"] is not None]
    # an overdue scheduled row (date passed, no actual yet) is the one a results filing answers
    overdue = sorted([r for r in rows if r["date"] < t and r["eps_actual"] is None and r["revenue_actual"] is None
                      and (not reported or r["date"] > reported[0]["date"])], key=lambda r: r["date"])
    nxt = (overdue or upcoming or [None])[-1 if overdue else 0]
    last = reported[0] if reported else None
    row: dict = {"ticker": ticker, "next": None, "last": None, "status": "no_data" if not rows else "scheduled",
                 "results_filing": None}
    if nxt:
        days = (date.fromisoformat(nxt["date"]) - today).days
        row["next"] = {"date": nxt["date"], "days": days, "eps_estimate": nxt["eps_estimate"],
                       "revenue_estimate": nxt["revenue_estimate"]}
        if filing and filing["filed_at"][:10] >= (date.fromisoformat(nxt["date"]) - timedelta(days=FILED_EARLY_DAYS)).isoformat():
            row["status"] = "results_filed"
            row["results_filing"] = filing
        elif days < 0:
            row["status"] = "awaiting"
    if last:
        rev_ok = _basis_ok(last["revenue_actual"], last["revenue_estimate"])
        row["last"] = {"date": last["date"], "eps_actual": last["eps_actual"], "eps_estimate": last["eps_estimate"],
                       "eps_surprise_pct": _surprise(last["eps_actual"], last["eps_estimate"]),
                       "revenue_actual": last["revenue_actual"], "revenue_estimate": last["revenue_estimate"],
                       "revenue_surprise_pct": _surprise(last["revenue_actual"], last["revenue_estimate"]) if rev_ok else None,
                       "revenue_basis_mismatch": not rev_ok and last["revenue_actual"] is not None
                       and last["revenue_estimate"] is not None}
        if row["status"] != "results_filed" and (today - date.fromisoformat(last["date"])).days <= RECENT_DAYS:
            row["status"] = "reported"
    return row


def board(tickers: list[str], *, today: Optional[date] = None,
          fetch: Callable[[str], Optional[list[dict]]] = fetch_rows) -> list[dict]:
    """One row per ticker: cached provider rows (refreshed past TTL, or when a results filing is newer than the cache)."""
    ensure_table()
    today = today or _now().date()
    filings = results_filings(tickers, (today - timedelta(days=45)).isoformat())
    have: dict[str, list[dict]] = {}
    stale: list[str] = []
    cutoff = _iso(_now() - timedelta(hours=TTL_HOURS))
    for t in tickers:
        hit = None
        try:
            hit = _cached(t)
        except Exception as exc:                           # noqa: BLE001
            logger.info("earnings board: cache read %s failed: %s", t, exc)
        rows, fetched_at = (hit if hit else ([], ""))
        have[t] = rows
        if (hit is None or fetched_at < cutoff
                or (t in filings and filings[t]["filed_at"].replace(" ", "T") > fetched_at)):
            stale.append(t)
    if stale:
        from concurrent.futures import ThreadPoolExecutor
        with ThreadPoolExecutor(max_workers=min(FETCH_CONCURRENCY, len(stale))) as pool:
            for t, fresh in zip(stale, pool.map(fetch, stale)):
                if fresh is None:
                    continue          # keep the stale copy; the next read retries
                have[t] = fresh
                try:
                    _store(t, fresh)
                except Exception as exc:                   # noqa: BLE001
                    logger.info("earnings board: cache write %s failed: %s", t, exc)
    return [build_row(t, have[t] or [], today, filings.get(t)) for t in tickers]


def calendar(scope: Optional[str], user_id: Optional[int], *, days: int = 60, ticker: Optional[str] = None) -> dict:
    from app.backend.services import news_terminal as nt
    if ticker:
        scope, tickers = "ticker", [ticker.strip().upper()]
    else:
        scope = scope if scope in nt.SCOPES else nt.default_scope(user_id)
        tickers = nt.scope_tickers(scope, user_id)
    rows = board(tickers)
    links = nt._report_links(tickers)
    names = _names(tickers)
    days = max(7, min(int(days or 60), 180))
    upcoming, recent, later = [], [], []
    for r in rows:
        r["name"] = (links.get(r["ticker"]) or {}).get("name") or names.get(r["ticker"])
        if r["ticker"] in links:
            r["report"] = links[r["ticker"]]
        if r["status"] in ("results_filed", "reported", "awaiting"):
            recent.append(r)
        elif r["next"] and r["next"]["days"] <= days:
            upcoming.append(r)
        else:
            later.append(r)
    upcoming.sort(key=lambda r: r["next"]["date"])
    recent.sort(key=lambda r: ((r.get("results_filing") or {}).get("filed_at") or (r["last"] or {}).get("date") or ""),
                reverse=True)
    later.sort(key=lambda r: (r["next"] or {}).get("date") or "9999")
    return {"scope": scope, "tickers": tickers, "days": days, "recent": recent, "upcoming": upcoming, "later": later,
            "source": "Consensus and reported figures: Financial Modeling Prep. Results filings: SEC EDGAR, HKEXnews, "
                      "TDnet, DART, cninfo.", "as_of": _iso()}


def _names(tickers: list[str]) -> dict[str, str]:
    """Covered-universe names first (every covered name has one), then the screener's name cache."""
    from src.data import db
    out: dict[str, str] = {}
    try:
        from src.data.covered_universe import entry
        for t in tickers:
            e = entry(t)
            if e and e.get("name"):
                out[t] = e["name"]
    except Exception:                                      # noqa: BLE001
        pass
    tickers = [t for t in tickers if t not in out]
    try:
        if not db.table_exists("company_name_cache"):
            return out
        if not tickers:
            return out
        rows = db.query("SELECT ticker, name FROM company_name_cache WHERE ticker IN ("
                        + ", ".join("?" * len(tickers)) + ")", list(tickers)) or []
        for r in rows:
            r = dict(r)
            if r.get("name"):
                out[str(r["ticker"]).upper()] = str(r["name"])
    except Exception:                                      # noqa: BLE001
        pass
    return out
