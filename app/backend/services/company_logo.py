"""
app/backend/services/company_logo.py
====================================
Company logo URL per ticker (P0-3, owner 2026-12-03).

Source: the `image` field of FMP's /stable/profile row (the same profile fetch src/tools/api.py makes for industry
and listing currency), asked in FMP's symbol form (`to_fmp_symbol`: HK 00700.HK -> 0700.HK, SG as-is, US share
classes hyphenated). FMP serves the image itself from financialmodelingprep.com; we only hand out the URL, the
browser loads it, and the frontend falls back to a letter circle when it fails to load.

Cache: in process, per canonical ticker, with a TTL -- a hit for a week (logos change rarely), a confirmed miss
(no profile row / no image) for a day, a fetch error for ten minutes, so a short FMP outage does not stick. The
cache is bounded (oldest entries dropped) because the logo route is public and takes any well-formed ticker.

Tests inject `fetcher` (ticker -> profile dict | None, raising on a transport error); nothing here touches the
network unless the default fetcher is used.
"""
from __future__ import annotations

import logging
import re
import threading
import time
from typing import Callable, Iterable, Optional

logger = logging.getLogger(__name__)

HIT_TTL_S = 7 * 24 * 3600
MISS_TTL_S = 24 * 3600
ERROR_TTL_S = 10 * 60
MAX_ENTRIES = 5000
MAX_BATCH = 60

#: A ticker the route will resolve: letters, digits and . - ^ = only (US, HK 00700.HK, SG D05.SI, KR 005930.KS, ...).
_TICKER_RE = re.compile(r"^[A-Z0-9][A-Z0-9.\-^=]{0,19}$")

_cache: dict[str, tuple[Optional[str], float]] = {}
_lock = threading.Lock()

Fetcher = Callable[[str], Optional[dict]]


def normalize(ticker: str) -> Optional[str]:
    """The canonical ticker (HK -> 00700.HK form), or None when it is not ticker-shaped."""
    t = (ticker or "").strip().upper()
    if not t or not _TICKER_RE.match(t):
        return None
    try:
        from src.tools.ticker_canonical import canonical_ticker
        t = canonical_ticker(t) or t
    except Exception:                                      # noqa: BLE001
        pass
    return t


def _default_fetcher(ticker: str) -> Optional[dict]:
    """FMP /stable/profile row for the ticker (FMP symbol form), or None when FMP has none."""
    import os
    from src.tools.api import _STABLE, _fmp_get
    from src.tools.fmp_transcripts import to_fmp_symbol
    rows = _fmp_get(f"{_STABLE}/profile", {"symbol": to_fmp_symbol(ticker)}, os.environ.get("FMP_API_KEY"))
    if isinstance(rows, list) and rows:
        return rows[0] or None
    if isinstance(rows, dict) and rows:
        return rows
    return None


def _clean_url(raw) -> Optional[str]:
    u = str(raw or "").strip()
    # https only: the page is served over https and a mixed-content image would be blocked (and http is not ours
    # to vouch for). FMP serves https.
    if not u.startswith("https://") or len(u) > 500 or any(c in u for c in ' "\'<>'):
        return None
    return u


def _put(t: str, url: Optional[str], ttl: float, now: float) -> None:
    with _lock:
        if len(_cache) >= MAX_ENTRIES and t not in _cache:
            for k, _ in sorted(_cache.items(), key=lambda kv: kv[1][1])[: max(1, MAX_ENTRIES // 10)]:
                _cache.pop(k, None)
        _cache[t] = (url, now + ttl)


def logo_url(ticker: str, fetcher: Optional[Fetcher] = None, now: Optional[float] = None) -> Optional[str]:
    """The logo URL for `ticker`, or None (no logo known: the frontend shows the letter circle). Never raises."""
    t = normalize(ticker)
    if t is None:
        return None
    now = time.time() if now is None else now
    with _lock:
        hit = _cache.get(t)
    if hit and hit[1] > now:
        return hit[0]
    try:
        row = (fetcher or _default_fetcher)(t)
    except Exception as exc:                               # noqa: BLE001
        logger.info("logo: profile fetch failed for %s (%s)", t, exc)
        _put(t, None, ERROR_TTL_S, now)
        return None
    url = _clean_url((row or {}).get("image")) if isinstance(row, dict) else None
    _put(t, url, HIT_TTL_S if url else MISS_TTL_S, now)
    return url


def logo_urls(tickers: Iterable[str], fetcher: Optional[Fetcher] = None,
              now: Optional[float] = None) -> dict[str, Optional[str]]:
    """{ticker as asked (upper-cased): url | None} for up to MAX_BATCH distinct tickers."""
    keys: list[str] = []
    for raw in tickers:
        k = (raw or "").strip().upper()
        if not k or k in keys:
            continue
        if len(keys) >= MAX_BATCH:
            break
        keys.append(k)
    if len(keys) <= 1:
        return {k: logo_url(k, fetcher=fetcher, now=now) for k in keys}
    # A cold list (the landing's 35 names) is one profile call per ticker: run them side by side; FMP's own token
    # bucket in _fmp_get still paces the calls.
    from concurrent.futures import ThreadPoolExecutor
    with ThreadPoolExecutor(max_workers=min(8, len(keys))) as pool:
        urls = list(pool.map(lambda k: logo_url(k, fetcher=fetcher, now=now), keys))
    return dict(zip(keys, urls))


def clear_cache() -> None:
    with _lock:
        _cache.clear()
