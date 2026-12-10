"""China index constituent weights for the ETF look-through (owner, 2026-12-10).

FMP returns no holdings for the A-share index funds (510300.SS, 159919.SZ, 3188.HK on the CSI 300; 510050.SS on the
SSE 50; 510500.SS on the CSI 500; 588000.SS on the STAR 50). These funds fully replicate their index, so the page uses
the index's own constituent weights, published monthly by China Securities Index (CSIndex) as a "closeweight" Excel file.

Sources, newest first:
  1. the last month's file stored by `refresh()` in etf_metadata_cache (key `index_weights:{code}`), written by the
     daily `index_weights` scheduler job, which downloads only when the stored file is older than the last month end;
  2. the snapshot committed in src/data/index_weights/{code}.json.

A file is accepted only when it parses as that index (index code column matches), every row is an SSE or SZSE stock
with a six-digit code, and the weights add up to 100% +/- 1. Anything else is rejected and the older source stays.

Licensing (owner told, 2026-12-10): the weights value the fund; CSIndex's terms restrict commercial redistribution of
the full list, so take a licence before charging at scale for pages that display it.
"""
from __future__ import annotations

import io
import json
import logging
import re
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from typing import Optional

logger = logging.getLogger(__name__)

#: index code -> display name. Only these are downloaded or read.
INDEXES = {"000300": "CSI 300", "000016": "SSE 50", "000905": "CSI 500", "000688": "STAR 50"}
PROVIDER = "China Securities Index"
URL = ("https://oss-ch.csindex.com.cn/static/html/csindex/public/uploads/file/autofile/closeweight/"
       "{code}closeweight.xls")
SNAPSHOT_DIR = Path(__file__).resolve().parents[3] / "src" / "data" / "index_weights"
_CACHE_PREFIX = "index_weights:"
_MAX_BYTES = 2_000_000
_EXCHANGE_SUFFIX = {"shanghai stock exchange": ".SS", "shenzhen stock exchange": ".SZ"}


class IndexFileError(ValueError):
    pass


def parse_closeweight(raw: bytes, code: str) -> dict:
    """{"index_code", "index", "as_of" (YYYY-MM-DD), "constituents": [{"asset", "name", "weightPercentage"}]}.
    Raises IndexFileError on anything that is not a clean file for `code`."""
    import xlrd
    if code not in INDEXES:
        raise IndexFileError(f"unknown index {code}")
    if not raw or len(raw) > _MAX_BYTES:
        raise IndexFileError("empty or oversized file")
    try:
        sh = xlrd.open_workbook(file_contents=raw).sheet_by_index(0)
    except Exception as exc:                               # noqa: BLE001
        raise IndexFileError(f"not an Excel file: {exc}") from exc
    if sh.nrows < 2 or sh.ncols < 10:
        raise IndexFileError("unexpected layout")
    head = [str(x).lower() for x in sh.row_values(0)]
    if "weight" not in head[9] or "constituent code" not in head[4] or "exchange(eng)" not in head[8]:
        raise IndexFileError("unexpected header")
    out, dates, total = [], set(), 0.0
    for r in range(1, sh.nrows):
        v = sh.row_values(r)
        if str(v[1]).strip().zfill(6) != code:
            raise IndexFileError(f"row {r} belongs to index {v[1]}")
        sym = str(v[4]).strip()
        if isinstance(v[4], float):
            sym = f"{int(v[4]):06d}"
        if not re.fullmatch(r"\d{6}", sym):
            raise IndexFileError(f"row {r}: bad code {sym!r}")
        suf = _EXCHANGE_SUFFIX.get(str(v[8]).strip().lower())
        if not suf:
            raise IndexFileError(f"row {r}: exchange {v[8]!r}")
        try:
            w = float(v[9])
        except (TypeError, ValueError) as exc:
            raise IndexFileError(f"row {r}: weight {v[9]!r}") from exc
        if not (0 < w <= 100):
            raise IndexFileError(f"row {r}: weight {w}")
        d = str(v[0]).strip()
        if isinstance(v[0], float):
            d = str(int(v[0]))
        dates.add(d)
        total += w
        out.append({"asset": sym + suf, "name": str(v[6] or v[5]).strip(), "weightPercentage": round(w, 4)})
    if len(dates) != 1 or not re.fullmatch(r"\d{8}", next(iter(dates))):
        raise IndexFileError(f"dates {sorted(dates)[:3]}")
    if abs(total - 100.0) > 1.0:
        raise IndexFileError(f"weights add up to {total:.2f}%")
    d = next(iter(dates))
    return {"index_code": code, "index": INDEXES[code], "provider": PROVIDER,
            "as_of": f"{d[:4]}-{d[4:6]}-{d[6:]}", "constituents": out}


def _snapshot(code: str) -> Optional[dict]:
    p = SNAPSHOT_DIR / f"{code}.json"
    try:
        return json.loads(p.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None


def _stored(code: str) -> Optional[dict]:
    try:
        from src.data import db
        from app.backend.services.etf_metadata_service import _ensure_table
        _ensure_table()
        row = db.query_one("SELECT results_json FROM etf_metadata_cache WHERE cache_key = ?", [_CACHE_PREFIX + code])
        return json.loads(row["results_json"]) if row else None
    except Exception as exc:                               # noqa: BLE001
        logger.info("index_weights: stored read failed for %s: %s", code, exc)
        return None


def get_index(code: str) -> Optional[dict]:
    """Newest accepted weights for `code` (stored refresh or committed snapshot), None if neither exists."""
    if code not in INDEXES:
        return None
    cands = [x for x in (_stored(code), _snapshot(code)) if x and x.get("constituents")]
    return max(cands, key=lambda x: x.get("as_of") or "") if cands else None


def _last_month_end(today: date) -> date:
    return today.replace(day=1) - timedelta(days=1)


def refresh(codes: Optional[list[str]] = None, *, fetch=None, today: Optional[date] = None,
            force: bool = False) -> dict:
    """Download and store each index whose newest weights predate the last month end. `fetch(url) -> bytes` is
    injectable for tests. Returns {code: "stored <as_of>" | "current" | "error: ..."}."""
    from src.data import db
    from app.backend.services.etf_metadata_service import _ensure_table
    today = today or datetime.now(timezone.utc).date()
    due = _last_month_end(today).isoformat()
    if fetch is None:
        import httpx

        def fetch(url: str) -> bytes:
            r = httpx.get(url, timeout=60, headers={"User-Agent": "Mozilla/5.0"}, follow_redirects=False)
            r.raise_for_status()
            return r.content
    _ensure_table()
    out = {}
    for code in (codes or list(INDEXES)):
        cur = get_index(code)
        if not force and cur and (cur.get("as_of") or "") >= due:
            out[code] = "current"
            continue
        try:
            parsed = parse_closeweight(fetch(URL.format(code=code)), code)
        except Exception as exc:                           # noqa: BLE001
            logger.warning("index_weights: %s refresh failed: %s", code, exc)
            out[code] = f"error: {exc}"
            continue
        if cur and parsed["as_of"] < (cur.get("as_of") or ""):
            out[code] = "current"
            continue
        now = datetime.now(timezone.utc).isoformat()
        db.execute(
            "INSERT INTO etf_metadata_cache (cache_key, fetched_at, expires_at, results_json) VALUES (?, ?, ?, ?) "
            "ON CONFLICT(cache_key) DO UPDATE SET fetched_at = excluded.fetched_at, "
            "expires_at = excluded.expires_at, results_json = excluded.results_json",
            [_CACHE_PREFIX + code, now, "9999-12-31T00:00:00+00:00", json.dumps(parsed)],
        )
        out[code] = f"stored {parsed['as_of']}"
    return out
