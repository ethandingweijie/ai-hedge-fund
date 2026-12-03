"""Guidance track record (P1-4, owner 2026-12-03).

Per recent fiscal year: what management guided, what the company then reported, the beat / miss against the
guided midpoint, and a one-line track record ("results at or above guidance in 5 of 6 tracked years; on average
-2.0% against the guided midpoint"). Nothing here is estimated or re-derived by a model; every row pairs two figures that already exist.

Guided figures (each row says which):
  filed      the company's own filed forecast: TDnet 決算短信 通期業績予想 rows kept in `tdnet_forecasts` (one per
             filing, so revisions are kept), and archived runs whose guidance block was replaced by the filed
             forecast (guidance.status == "filed")
  research   management guidance as captured by deep research section 2G -> the guidance_estimates extractor,
             recorded in every archived run (ticker_signals.dcf_range_json -> guidance_estimates.guidance) and in
             the report being read

Reported figures, per metric, in this order: the company's filing (filing_facts: SEC companyfacts / TDnet
summary, and the report's own data.filing_facts), the report's own statements (data.raw_financials, FMP), then a
live FMP annual fetch only for a guided year the report predates (GUIDANCE_TRACK_LIVE=off disables it).

Matching rules (never fabricate):
  * a guided fiscal year maps to a period END date (the filed forecast's fy_end, else the statements' period end
    for that label, else the latest statement period end moved by whole years); reported rows match within 31 days
  * the guide used is the LAST one given before the results were out (the filing date when known, else period end
    + 45 days); earlier guides for the same year count as revisions
  * a guide given more than 550 days before the period ended, or after its results, is not used
  * ranges: beat / miss is measured on the midpoint, the range is shown, "met" means at or above the low end
  * amounts need the same currency (when both are known) and a plausible ratio (0.5x-2x): a quarterly figure read
    as the year, or a wrong scale, is omitted, never shown as a 75% miss
  * EPS guided on an adjusted / non-GAAP basis is not compared with reported (GAAP) EPS
  * banks and insurers: only EPS and net income (their "revenue" in the statements is not what they guide)
  * a year without both a guide and a reported figure is omitted; `omitted` counts why

Cache: the history (archive guides, filed forecasts, filed facts, live rows) per ticker per day, in process.
Kill switch: GUIDANCE_TRACK=off. Never raises from attach_to_payload.
"""
from __future__ import annotations

import json
import logging
import math
import os
import re
import threading
from concurrent.futures import ThreadPoolExecutor, TimeoutError as _FutTimeout
from datetime import date, datetime, timedelta, timezone
from typing import Callable, Iterable, Optional

logger = logging.getLogger(__name__)

TRACK_VERSION = 1

METRICS: dict[str, dict] = {
    "revenue": {"label": "Revenue", "kind": "amount"},
    "revenue_growth": {"label": "Revenue growth", "kind": "rate"},
    "operating_income": {"label": "Operating income", "kind": "amount"},
    "operating_margin": {"label": "Operating margin", "kind": "rate"},
    "ebitda_margin": {"label": "EBITDA margin", "kind": "rate"},
    "net_income": {"label": "Net income", "kind": "amount"},
    "eps": {"label": "EPS", "kind": "per_share"},
}
#: The metric a period's met / missed verdict and the average are read on, first present wins.
PRIMARY_ORDER = ("revenue", "revenue_growth", "eps", "operating_income", "net_income", "operating_margin",
                 "ebitda_margin")
BALANCE_SHEET_METRICS = ("eps", "net_income")
#: Figures a filed-forecast block carries that the engine DERIVED (growth on FMP's FY0, margin from two amounts):
#: the filed amounts are compared instead.
_FILED_DERIVED = ("revenue_growth", "operating_margin", "ebitda_margin")

MATCH_DAYS = 31
RESULTS_LAG_DAYS = 45
MAX_LEAD_DAYS = 550
AMOUNT_RATIO_BAND = (0.5, 2.0)
EPS_RATIO_BAND = (1 / 3, 3.0)
RATE_MAX_GAP = 0.5
MET_TOL_REL = 0.005
MET_TOL_PTS = 0.001
SHOW_LATEST = 4
ARCHIVE_ROW_LIMIT = 150
LIVE_TIMEOUT_S = 8.0

_SCALES = {"tn": 1e12, "trillion": 1e12, "t": 1e12, "bn": 1e9, "b": 1e9, "billion": 1e9, "billions": 1e9,
           "m": 1e6, "mn": 1e6, "mm": 1e6, "million": 1e6, "millions": 1e6, "k": 1e3, "thousand": 1e3,
           "thousands": 1e3, "units": 1.0, "unit": 1.0, "": 1.0}
_ADJUSTED_RE = re.compile(r"adjust|non[- ]?gaap|core|underlying|normali[sz]ed|pro[- ]?forma|cash eps", re.I)

_CACHE: dict[tuple, dict] = {}
_CACHE_LOCK = threading.Lock()


def enabled() -> bool:
    return os.environ.get("GUIDANCE_TRACK", "on").strip().lower() not in ("0", "off", "false", "no")


def live_enabled() -> bool:
    return os.environ.get("GUIDANCE_TRACK_LIVE", "on").strip().lower() not in ("0", "off", "false", "no")


# ── small parsers ────────────────────────────────────────────────────────────

def _num(v) -> Optional[float]:
    if v is None or isinstance(v, bool):
        return None
    try:
        f = float(v)
    except (TypeError, ValueError):
        return None
    return f if math.isfinite(f) else None


def _d(s) -> Optional[date]:
    if isinstance(s, datetime):
        return s.date()
    if isinstance(s, date):
        return s
    m = re.match(r"^\s*((?:19|20)\d{2}-\d{2}-\d{2})", str(s or ""))
    if not m:
        return None
    try:
        return date.fromisoformat(m.group(1))
    except ValueError:
        return None


def _fy_year(v) -> Optional[int]:
    if v is None or isinstance(v, bool):
        return None
    if isinstance(v, (int, float)):
        y = int(v)
        return y if 1990 <= y <= 2100 else None
    m = re.search(r"(19|20)\d{2}", str(v))
    return int(m.group(0)) if m else None


def _plus_years(d: date, n: int) -> date:
    try:
        return d.replace(year=d.year + n)
    except ValueError:                                     # 29 Feb
        return d.replace(year=d.year + n, day=28)


def _rng(r) -> Optional[dict]:
    """{low, mid, high} from a guidance range; mid = the stated mid, else the midpoint, else the one bound."""
    if not isinstance(r, dict):
        return None
    lo, mid, hi = _num(r.get("low")), _num(r.get("mid")), _num(r.get("high"))
    if mid is None:
        if lo is not None and hi is not None:
            mid = (lo + hi) / 2.0
        else:
            mid = lo if lo is not None else hi
    if mid is None:
        return None
    lo = mid if lo is None else lo
    hi = mid if hi is None else hi
    if lo > hi:
        lo, hi = hi, lo
    return {"low": lo, "mid": mid, "high": hi}


def _scale_mult(scale) -> Optional[float]:
    if scale is None:
        return 1.0
    return _SCALES.get(str(scale).strip().lower().rstrip("."))


def _ccy(v) -> Optional[str]:
    s = str(v or "").strip().upper()
    return s[:3] if re.match(r"^[A-Z]{3}", s) else None


# ── guides ───────────────────────────────────────────────────────────────────

def guides_from_block(block: Optional[dict], *, run_date: Optional[str], run_id: Optional[str] = None,
                      origin: str = "archive") -> list[dict]:
    """The guided figures in one guidance_estimates block (one per metric), or []."""
    if not isinstance(block, dict):
        return []
    g = block.get("guidance") if isinstance(block.get("guidance"), dict) else {}
    if not g:
        return []
    ff = block.get("filed_forecast") if isinstance(block.get("filed_forecast"), dict) else {}
    filed = str(g.get("status") or "").lower() == "filed" or bool(ff)
    fy = _fy_year(block.get("fiscal_year_1")) or _fy_year((ff or {}).get("fy_end"))
    if fy is None:
        return []
    given = _d((ff or {}).get("filing_date")) if filed else None
    given = given or _d(block.get("as_of")) or _d(run_date)
    if given is None:
        return []
    fy_end = _d((ff or {}).get("fy_end")) if filed else None
    out = []
    for m in METRICS:
        if filed and m in _FILED_DERIVED:
            continue
        r = _rng(g.get(m))
        if r is None:
            continue
        raw = g.get(m) if isinstance(g.get(m), dict) else {}
        out.append({
            "fy": fy, "fy_end": fy_end.isoformat() if fy_end else None, "metric": m, **r,
            "currency": _ccy(raw.get("currency")) or ("JPY" if filed and METRICS[m]["kind"] != "rate" else None),
            "scale": raw.get("scale"), "eps_basis": raw.get("eps_basis"),
            "source_kind": "filed" if filed else "research",
            "source": str(g.get("source") or ("filed forecast" if filed else "research"))[:160],
            "given": given.isoformat(), "recorded": (_d(run_date) or given).isoformat(), "run_id": run_id,
            "origin": origin,
        })
    return out


def guides_from_tdnet(row: dict) -> list[dict]:
    """One stored TDnet forecast (tdnet_forecasts.payload_json) -> guides (amounts in yen, EPS in yen)."""
    if not isinstance(row, dict):
        return []
    fy_end = _d(row.get("fy_end"))
    given = _d(row.get("filing_date"))
    if fy_end is None or given is None:
        return []
    out = []
    for m in ("revenue", "operating_income", "net_income", "eps"):
        r = _rng(row.get(m))
        if r is None:
            continue
        out.append({"fy": fy_end.year, "fy_end": fy_end.isoformat(), "metric": m, **r,
                    "currency": _ccy(row.get("currency")) or "JPY", "scale": None,
                    "eps_basis": "reported (filed)" if m == "eps" else None, "source_kind": "filed",
                    "source": str(row.get("source") or "決算短信 forecast (TDnet)")[:160],
                    "given": given.isoformat(), "recorded": given.isoformat(), "run_id": None, "origin": "tdnet",
                    "revised": row.get("revised")})
    return out


def _dedupe(guides: Iterable[dict]) -> list[dict]:
    """One guide per (year, metric, date given, midpoint, kind): the EARLIEST recording of it is kept, so a guide
    first captured before the results is not lost to a later run that repeated it."""
    best: dict[tuple, dict] = {}
    for g in guides:
        k = (g["fy"], g["metric"], g["given"], round(g["mid"], 6), g["source_kind"])
        if k not in best or str(g.get("recorded") or "") < str(best[k].get("recorded") or ""):
            best[k] = g
    return list(best.values())


# ── reported figures ─────────────────────────────────────────────────────────

def _actual_rows_from_raw(raw: Optional[dict], source: str) -> list[dict]:
    """data.raw_financials {"FY2025": {...}} -> [{label_year, period_end, values{m: v}, source}]."""
    out = []
    if not isinstance(raw, dict):
        return out
    # "FY2026 (ending 2026-01-25)" carries its period end in the key; dated variants first so an undated
    # "FY2026" twin merges onto them by label
    items = [(k, v) for k, v in raw.items() if isinstance(v, dict) and str(k).upper().startswith("FY")]
    items.sort(key=lambda kv: (_d(re.sub(r"^.*?ending\s+", "", str(kv[0]), flags=re.I)) is None, str(kv[0])))
    for label, row in items:
        y = _fy_year(label)
        if y is None:
            continue
        pe = (_d(row.get("period_end")) or _d(row.get("report_period")) or _d(row.get("date"))
              or _d(re.sub(r"^.*?ending\s+", "", str(label), flags=re.I)))
        vals = {"revenue": _num(row.get("revenue")), "operating_income": _num(row.get("operating_income")),
                "ebitda": _num(row.get("ebitda")), "net_income": _num(row.get("net_income")),
                "eps": _num(row.get("earnings_per_share"))}
        if all(v is None for v in vals.values()):
            continue
        out.append({"label_year": y, "period_end": pe, "values": vals, "source": source, "filed_at": None})
    return out


def _actual_rows_from_used(dr: Optional[dict], source: str) -> list[dict]:
    """dcf_range.financials_used.rows (the annual rows the engine valued on, each with its period date)."""
    fu = (dr or {}).get("financials_used") if isinstance(dr, dict) else None
    rows = fu.get("rows") if isinstance(fu, dict) else None
    out = []
    for r in rows if isinstance(rows, list) else []:
        if not isinstance(r, dict):
            continue
        pe = _d(r.get("period"))
        if pe is None:
            continue
        vals = {"revenue": _num(r.get("revenue")), "operating_income": _num(r.get("operating_income")),
                "ebitda": _num(r.get("ebitda")), "net_income": _num(r.get("net_income"))}
        if all(v is None for v in vals.values()):
            continue
        out.append({"label_year": None, "period_end": pe, "values": vals, "source": source, "filed_at": None})
    return out


def _actual_rows_from_filed(rec: Optional[dict]) -> list[dict]:
    """A filing_facts record (sec_companyfacts / tdnet_summary) -> annual rows by period end."""
    if not isinstance(rec, dict) or not isinstance(rec.get("facts"), dict):
        return []
    src = rec.get("source") or "filing"
    label = {"sec_companyfacts": "SEC filing", "tdnet_summary": "TDnet filing"}.get(src, "company filing")
    by_end: dict[date, dict] = {}
    for field in ("revenue", "operating_income", "net_income", "eps"):
        for f in rec["facts"].get(field) or []:
            if not isinstance(f, dict) or f.get("months") != 12:
                continue
            pe, v = _d(f.get("period_end")), _num(f.get("value"))
            if pe is None or v is None:
                continue
            row = by_end.setdefault(pe, {"label_year": None, "period_end": pe, "values": {}, "currency": _ccy(rec.get("currency")),
                                         "source": f"{label}{' ' + str(f.get('form') or rec.get('form')) if (f.get('form') or rec.get('form')) else ''}",
                                         "filed_at": _d(f.get("filed")) or _d(rec.get("filed"))})
            if field in row["values"]:
                continue                                   # consolidated / newest first in the record
            row["values"][field] = v
            fa = _d(f.get("filed")) or _d(rec.get("filed"))
            if fa and (row["filed_at"] is None or fa < row["filed_at"]):
                row["filed_at"] = fa
    return list(by_end.values())


def _li_rows(items) -> list[dict]:
    out = []
    for li in items or []:
        pe = _d(getattr(li, "report_period", None))
        if pe is None:
            continue
        eps = _num(getattr(li, "earnings_per_share", None))
        vals = {"revenue": _num(getattr(li, "revenue", None)), "operating_income": _num(getattr(li, "operating_income", None)),
                "ebitda": _num(getattr(li, "ebitda", None)), "net_income": _num(getattr(li, "net_income", None)), "eps": eps}
        out.append({"label_year": None, "period_end": pe, "values": vals, "source": "FMP statements",
                    "currency": _ccy(getattr(li, "currency", None)), "filed_at": None})
    return out


def _default_live_annuals(ticker: str, end_date: str) -> list[dict]:
    from src.tools.api import search_line_items
    items = search_line_items(ticker, ["revenue", "operating_income", "ebitda", "net_income", "earnings_per_share"],
                              end_date, period="annual", limit=5)
    return _li_rows(items)


class _Periods:
    """Reported rows merged by period end (31 days), each metric keeping the first source that supplied it
    (filings are added first, so a filed figure wins)."""

    def __init__(self) -> None:
        self.rows: list[dict] = []

    def find(self, end: Optional[date]) -> Optional[dict]:
        if end is None:
            return None
        best = None
        for r in self.rows:
            if r["period_end"] is None:
                continue
            gap = abs((r["period_end"] - end).days)
            if gap <= MATCH_DAYS and (best is None or gap < best[0]):
                best = (gap, r)
        return best[1] if best else None

    def add(self, row: dict) -> None:
        tgt = self.find(row["period_end"]) if row["period_end"] else None
        if tgt is None and row["period_end"] is None and row.get("label_year"):
            y = row["label_year"]
            tgt = (next((r for r in self.rows if r.get("label_year") == y), None)
                   or next((r for r in self.rows if r.get("label_year") is None and r["period_end"]
                            and r["period_end"].year == y), None))
        if tgt is None:
            tgt = {"period_end": row["period_end"], "label_year": row.get("label_year"), "values": {},
                   "sources": {}, "currency": {}, "filed_at": None}
            self.rows.append(tgt)
        if tgt.get("label_year") is None and row.get("label_year"):
            tgt["label_year"] = row["label_year"]
        if tgt["period_end"] is None and row["period_end"] is not None:
            tgt["period_end"] = row["period_end"]
        for k, v in (row.get("values") or {}).items():
            if v is None or k in tgt["values"]:
                continue
            tgt["values"][k] = v
            tgt["sources"][k] = row["source"]
            tgt["currency"][k] = row.get("currency")
        fa = row.get("filed_at")
        if fa and (tgt["filed_at"] is None or fa < tgt["filed_at"]):
            tgt["filed_at"] = fa

    def label_end(self, year: int) -> Optional[date]:
        r = next((r for r in self.rows if r.get("label_year") == year and r["period_end"]), None)
        if r:
            return r["period_end"]
        anchored = [r for r in self.rows if r.get("label_year") and r["period_end"]]
        if anchored:
            a = max(anchored, key=lambda r: r["period_end"])
            return _plus_years(a["period_end"], year - a["label_year"])
        return None

    def prior(self, row: dict) -> Optional[dict]:
        if row.get("period_end"):
            return self.find(_plus_years(row["period_end"], -1))
        if row.get("label_year"):
            return next((r for r in self.rows if r.get("label_year") == row["label_year"] - 1), None)
        return None


def _actual(periods: _Periods, row: dict, metric: str) -> Optional[tuple[float, str, Optional[str]]]:
    """(value, source, currency) of a reported metric for one period; rates are derived from that period's
    amounts (growth against the prior year's revenue)."""
    vals, srcs, ccys = row["values"], row["sources"], row["currency"]
    if metric in ("revenue", "operating_income", "net_income", "eps"):
        v = vals.get(metric)
        return (v, srcs.get(metric), ccys.get(metric)) if v is not None else None
    rev = vals.get("revenue")
    if not rev or rev <= 0:
        return None
    if metric == "revenue_growth":
        p = periods.prior(row)
        prev = (p or {}).get("values", {}).get("revenue")
        if not prev or prev <= 0:
            return None
        src = srcs.get("revenue")
        psrc = (p or {}).get("sources", {}).get("revenue")
        return rev / prev - 1.0, (src if src == psrc else f"{src}; prior year {psrc}"), None
    if metric == "operating_margin":
        oi = vals.get("operating_income")
        return (oi / rev, srcs.get("operating_income"), None) if oi is not None else None
    if metric == "ebitda_margin":
        e = vals.get("ebitda")
        return (e / rev, srcs.get("ebitda"), None) if e is not None else None
    return None


# ── history (cached per ticker per day) ──────────────────────────────────────

def _forms(ticker: str) -> list[str]:
    try:
        from src.tools.ticker_canonical import ticker_match_forms
        return ticker_match_forms(ticker) or [ticker.upper()]
    except Exception:                                      # noqa: BLE001
        return [str(ticker or "").upper()]


def _default_archive_rows(ticker: str) -> list[dict]:
    """[{run_id, run_at, dcf_range}] for archived runs of this ticker that carry a guidance block."""
    from src.memory import run_archive as ra
    forms = _forms(ticker)
    ph = ",".join("?" for _ in forms)
    rows = ra._fetch(
        f"SELECT ts.run_id, r.run_at, ts.dcf_range_json FROM ticker_signals ts JOIN runs r ON r.run_id = ts.run_id "
        f"WHERE ts.ticker IN ({ph}) AND ts.dcf_range_json IS NOT NULL AND ts.dcf_range_json LIKE ? "
        f"ORDER BY r.run_at DESC LIMIT {ARCHIVE_ROW_LIMIT}", forms + ["%guidance_estimates%"])
    out = []
    for r in rows:
        try:
            dr = json.loads(r["dcf_range_json"])
        except (TypeError, ValueError):
            continue
        if isinstance(dr, dict):
            out.append({"run_id": r["run_id"], "run_at": r["run_at"], "dcf_range": dr})
    return out


def _default_tdnet_rows(ticker: str) -> list[dict]:
    try:
        from src.markets import japan
        if not japan.is_jp_ticker(ticker):
            return []
        t = japan.to_canonical(ticker)
    except Exception:                                      # noqa: BLE001
        return []
    from src.data import db
    from src.filings import tdnet_forecast as tf
    tf._ensure_table()
    out = []
    for r in db.query("SELECT payload_json FROM tdnet_forecasts WHERE ticker = ? ORDER BY filing_date", [t]):
        try:
            out.append(json.loads(r["payload_json"]))
        except (TypeError, ValueError, KeyError):
            continue
    return out


def _default_filed_records(ticker: str) -> list[dict]:
    from src.data import db
    from src.filings import store
    store._ensure()
    forms = _forms(ticker)
    ph = ",".join("?" for _ in forms)
    out = []
    for r in db.query(f"SELECT payload_json FROM filing_facts WHERE ticker IN ({ph}) "
                      "AND source IN ('sec_companyfacts', 'tdnet_summary') ORDER BY fetched_at DESC LIMIT 40", forms):
        try:
            out.append(json.loads(r["payload_json"]))
        except (TypeError, ValueError, KeyError):
            continue
    return out


def _safe(fn: Callable, ticker: str, what: str) -> list:
    try:
        return list(fn(ticker) or [])
    except Exception as exc:                               # noqa: BLE001
        logger.info("guidance_track: %s for %s unavailable: %s", what, ticker, exc)
        return []


def _db_key() -> str:
    try:
        from src.data import db
        return "pg" if db.is_postgres() else db.get_db_path()
    except Exception:                                      # noqa: BLE001
        return "?"


def _history(ticker: str, today: date, archive_rows_fn, tdnet_rows_fn, filed_records_fn) -> dict:
    key = (ticker, today.isoformat(), _db_key())
    injected = any(f is not None for f in (archive_rows_fn, tdnet_rows_fn, filed_records_fn))
    if not injected:
        with _CACHE_LOCK:
            hit = _CACHE.get(key)
        if hit is not None:
            return hit
    guides: list[dict] = []
    for r in _safe(archive_rows_fn or _default_archive_rows, ticker, "archive"):
        dr = r.get("dcf_range") if isinstance(r, dict) else None
        if isinstance(dr, dict):
            guides += guides_from_block(dr.get("guidance_estimates"), run_date=str(r.get("run_at") or "")[:10],
                                        run_id=r.get("run_id"))
    for row in _safe(tdnet_rows_fn or _default_tdnet_rows, ticker, "tdnet forecasts"):
        guides += guides_from_tdnet(row)
    filed_rows: list[dict] = []
    for rec in _safe(filed_records_fn or _default_filed_records, ticker, "filed facts"):
        filed_rows += _actual_rows_from_filed(rec)
    hist = {"guides": guides, "filed_rows": filed_rows, "live_rows": None}
    if not injected:
        with _CACHE_LOCK:
            if len(_CACHE) >= 512:                         # a day's worth of tickers; older days fall out
                _CACHE.clear()
            _CACHE[key] = hist
    return hist


def _live_rows(ticker: str, today: date, fn: Optional[Callable]) -> list[dict]:
    fn = fn or _default_live_annuals
    ex = ThreadPoolExecutor(max_workers=1)
    try:
        return list(ex.submit(fn, ticker, today.isoformat()).result(timeout=LIVE_TIMEOUT_S) or [])
    except _FutTimeout:
        logger.info("guidance_track: live annuals for %s timed out", ticker)
    except Exception as exc:                               # noqa: BLE001
        logger.info("guidance_track: live annuals for %s failed: %s", ticker, exc)
    finally:
        ex.shutdown(wait=False)
    return []


# ── the comparison ───────────────────────────────────────────────────────────

def _compare(g: dict, actual: float, a_ccy: Optional[str], reported_ccy: Optional[str]) -> tuple[Optional[dict], Optional[str]]:
    """(row fields, None) or (None, why omitted)."""
    kind = METRICS[g["metric"]]["kind"]
    lo, mid, hi = g["low"], g["mid"], g["high"]
    if kind == "rate":
        if abs(actual - mid) > RATE_MAX_GAP:
            return None, "period mismatch (rate gap over 50 points)"
        return {"vs_guide": actual - mid, "vs_unit": "pts", "met": actual >= lo - MET_TOL_PTS,
                "guided": {"low": lo, "mid": mid, "high": hi}}, None
    gc = g.get("currency")
    ac = a_ccy or reported_ccy
    if gc and ac and gc != ac:
        return None, "currency differs from the reported figures"
    if kind == "per_share":
        if g.get("eps_basis") and _ADJUSTED_RE.search(str(g["eps_basis"])) and not re.search(r"filed|reported", str(g["eps_basis"]), re.I):
            return None, "adjusted EPS guided (reported EPS is GAAP)"
        mult = 1.0
    else:
        mult = _scale_mult(g.get("scale"))
        if mult is None:
            return None, "unknown scale"
    lo, mid, hi = lo * mult, mid * mult, hi * mult
    if mid > 0 and actual > 0:
        band = EPS_RATIO_BAND if kind == "per_share" else AMOUNT_RATIO_BAND
        if not (band[0] <= actual / mid <= band[1]):
            return None, "scale or period mismatch"
        vs = actual / mid - 1.0
    elif mid != 0:
        vs = (actual - mid) / abs(mid)
    else:
        return None, "zero guide"
    tol = MET_TOL_REL * abs(lo) if lo else 0.0
    return {"vs_guide": vs, "vs_unit": "pct", "met": actual >= lo - tol,
            "guided": {"low": lo, "mid": mid, "high": hi}}, None


def _primary_pct(row: dict) -> Optional[float]:
    """The period's surprise in percent: amounts and EPS as is, revenue growth as the revenue surprise."""
    if row["vs_unit"] == "pct":
        return row["vs_guide"]
    if row["metric"] == "revenue_growth":
        mid = row["guided"]["mid"]
        return (1.0 + row["actual"]) / (1.0 + mid) - 1.0 if mid > -0.99 else None
    return None


def _family(data: dict, dr: dict) -> Optional[str]:
    fs = data.get("financial_statements") if isinstance(data.get("financial_statements"), dict) else {}
    if fs.get("layout") == "bank":
        return "bank"
    fcx = dr.get("forecast_context") if isinstance(dr.get("forecast_context"), dict) else {}
    if fcx.get("bank_model") or dr.get("bank_breakdown"):
        return "bank"
    ts = dr.get("three_statements") if isinstance(dr.get("three_statements"), dict) else {}
    if ts.get("kind") in ("bank", "insurer"):
        return ts["kind"]
    fm = ((dr.get("guidance_estimates") or {}).get("family_metrics") or {}) if isinstance(dr.get("guidance_estimates"), dict) else {}
    if isinstance(fm, dict) and fm.get("family") in ("bank", "insurer"):
        return fm["family"]
    return None


def _fmt_pct(v: float) -> str:
    return f"{'+' if v >= 0 else '-'}{abs(v) * 100:.1f}%"


def build_guidance_track(ticker: str, *, data: Optional[dict] = None, run_at: Optional[str] = None,
                         today: Optional[date] = None, archive_rows_fn: Optional[Callable] = None,
                         tdnet_rows_fn: Optional[Callable] = None, filed_records_fn: Optional[Callable] = None,
                         live_annuals_fn: Optional[Callable] = None, live: Optional[bool] = None) -> dict:
    """The guidance-against-results block for one ticker. `data` is the report's payload.data (its own guidance,
    statements and filed facts); the injectable callables replace the database / network reads in tests."""
    ticker = str(ticker or "").strip().upper()
    today = today or datetime.now(timezone.utc).date()
    data = data if isinstance(data, dict) else {}
    dr_all = data.get("dcf_range") if isinstance(data.get("dcf_range"), dict) else {}
    dr = dr_all.get(ticker) if isinstance(dr_all.get(ticker), dict) else {}
    family = _family(data, dr)
    allowed = BALANCE_SHEET_METRICS if family in ("bank", "insurer") else tuple(METRICS)

    hist = _history(ticker, today, archive_rows_fn, tdnet_rows_fn, filed_records_fn)
    guides = list(hist["guides"])
    guides += guides_from_block(dr.get("guidance_estimates"), run_date=str(run_at or "")[:10], origin="report")
    guides = _dedupe(g for g in guides if g["metric"] in allowed)

    reported_ccy = _ccy((data.get("financial_statements") or {}).get("currency")) if isinstance(
        data.get("financial_statements"), dict) else None
    periods = _Periods()
    ff = (data.get("filing_facts") or {}).get(ticker) if isinstance(data.get("filing_facts"), dict) else None
    for row in _actual_rows_from_filed(ff) + list(hist["filed_rows"]):
        periods.add(row)
    for row in (_actual_rows_from_used(dr, "FMP statements (report)")
                + _actual_rows_from_raw(data.get("raw_financials"), "FMP statements (report)")):
        row["currency"] = reported_ccy
        periods.add(row)
    # label years for filed rows: the statements' label for that period end, else the calendar year it ended
    for r in periods.rows:
        if r.get("label_year") is None and r["period_end"]:
            r["label_year"] = r["period_end"].year

    def _end_for(g: dict) -> Optional[date]:
        return _d(g.get("fy_end")) or periods.label_end(g["fy"])

    def _results_date(end: date, prow: Optional[dict]) -> tuple[date, bool]:
        if prow and prow.get("filed_at"):
            return prow["filed_at"], False
        return end + timedelta(days=RESULTS_LAG_DAYS), True

    # a guided year whose results should be out but which the report's own data predates: one live fetch
    use_live = live_enabled() if live is None else live
    if use_live or live_annuals_fn is not None:
        need = False
        for g in guides:
            end = _end_for(g)
            if end and end + timedelta(days=RESULTS_LAG_DAYS) <= today:
                p = periods.find(end)
                if p is None or (METRICS[g["metric"]]["kind"] != "rate" and g["metric"] not in p["values"]):
                    need = True
                    break
        if need:
            if hist["live_rows"] is None:
                hist["live_rows"] = _live_rows(ticker, today, live_annuals_fn)
            for row in hist["live_rows"]:
                periods.add(row)
            for r in periods.rows:
                if r.get("label_year") is None and r["period_end"]:
                    r["label_year"] = r["period_end"].year

    omitted: dict[str, int] = {}

    def _omit(why: str) -> None:
        omitted[why] = omitted.get(why, 0) + 1

    by_cell: dict[tuple, list[dict]] = {}
    pending_years: set[int] = set()
    for g in guides:
        end = _end_for(g)
        if end is None:
            _omit("no period end for the guided year")
            continue
        prow = periods.find(end)
        res_date, estimated = _results_date(end, prow)
        given = _d(g["given"])
        if prow is None:
            if end + timedelta(days=RESULTS_LAG_DAYS) > today:
                pending_years.add(g["fy"])
            else:
                _omit("no reported figure")
            continue
        if given is None or given >= res_date:
            _omit("guide given after the results")
            continue
        recorded = _d(g.get("recorded")) or given
        if recorded >= res_date:
            # captured by a run made after the results: a look back, not a record kept at the time
            _omit("guide first recorded after the results")
            continue
        if (end - given).days > MAX_LEAD_DAYS:
            _omit("guide given too early for the period")
            continue
        by_cell.setdefault((end.isoformat(), g["metric"]), []).append({**g, "_end": end, "_prow": prow,
                                                                        "_res": res_date, "_est": estimated})

    period_map: dict[str, dict] = {}
    for (end_iso, metric), gs in by_cell.items():
        gs.sort(key=lambda x: (x["given"], x["source_kind"] == "filed"))
        last = gs[-1]
        prow = last["_prow"]
        act = _actual(periods, prow, metric)
        if act is None:
            _omit("no reported figure")
            continue
        value, a_src, a_ccy = act
        cmp_row, why = _compare(last, value, a_ccy, reported_ccy)
        if cmp_row is None:
            _omit(why or "not comparable")
            continue
        prior_mids = sorted({round(x["mid"], 6) for x in gs[:-1] if round(x["mid"], 6) != round(last["mid"], 6)})
        row = {
            "metric": metric, "label": METRICS[metric]["label"], "kind": METRICS[metric]["kind"],
            **cmp_row, "actual": value,
            "currency": (None if METRICS[metric]["kind"] == "rate" else (last.get("currency") or a_ccy or reported_ccy)),
            "guide_source_kind": last["source_kind"], "guide_source": last["source"], "given": last["given"],
            "actual_source": a_src, "guides_recorded": len(gs), "revised": len(prior_mids) > 0,
            "eps_basis": last.get("eps_basis") if metric == "eps" else None,
        }
        p = period_map.setdefault(end_iso, {
            "period": f"FY{last['fy']}", "period_end": end_iso,
            "results_date": last["_res"].isoformat(), "results_date_estimated": last["_est"], "rows": []})
        p["rows"].append(row)

    out_periods = []
    for p in period_map.values():
        p["rows"].sort(key=lambda r: PRIMARY_ORDER.index(r["metric"]) if r["metric"] in PRIMARY_ORDER else 99)
        prim = p["rows"][0]
        p["primary_metric"] = prim["metric"]
        p["met"] = bool(prim["met"])
        p["primary_vs_guide_pct"] = _primary_pct(prim)
        out_periods.append(p)
    out_periods.sort(key=lambda p: p["period_end"], reverse=True)

    n = len(out_periods)
    met = sum(1 for p in out_periods if p["met"])
    pcts = [p["primary_vs_guide_pct"] for p in out_periods if p["primary_vs_guide_pct"] is not None]
    avg = sum(pcts) / len(pcts) if pcts else None
    if n:
        summary = f"Results at or above guidance in {met} of {n} tracked year{'s' if n != 1 else ''}"
        if avg is not None:
            summary += f"; on average {_fmt_pct(avg)} against the guided midpoint"
        summary += "."
    else:
        summary = "No guidance track record yet."
    kinds = sorted({r["guide_source_kind"] for p in out_periods for r in p["rows"]})
    return {
        "version": TRACK_VERSION, "ticker": ticker, "as_of": today.isoformat(), "family": family,
        "periods": out_periods, "tracked_periods": n, "met_periods": met,
        "avg_vs_guide_pct": avg, "summary": summary,
        "awaiting_results": sorted(pending_years), "guides_recorded": len(guides),
        "omitted": omitted, "guide_sources": kinds, "show_latest": SHOW_LATEST,
        "basis_note": ("A year counts as delivered when the result is at or above the low end of the guided range; "
                       "gaps are measured on the midpoint. "
                       "Rates (growth, margins) in percentage points; each period's verdict is read on its first "
                       "metric (revenue, then revenue growth, EPS, operating income)."),
    }


def attach_to_payload(payload: dict, run_at: Optional[str] = None, **kw) -> dict:
    """payload.data.guidance_track[ticker], on read. The PDF builder and the web both read payload.data.
    Never raises; GUIDANCE_TRACK=off leaves the payload as stored."""
    try:
        if not enabled() or not isinstance(payload, dict):
            return payload
        data = payload.get("data")
        if not isinstance(data, dict):
            return payload
        tickers = [t for t in (list(data.get("tickers") or []) or [payload.get("ticker")]) if t]
        if not tickers:
            return payload
        track = dict(data.get("guidance_track")) if isinstance(data.get("guidance_track"), dict) else {}
        for t in tickers[:3]:
            try:
                track[t] = build_guidance_track(t, data=data, run_at=run_at or payload.get("run_at"), **kw)
            except Exception as exc:                       # noqa: BLE001
                logger.info("guidance_track: %s skipped: %s", t, exc)
        if track:
            data["guidance_track"] = track
    except Exception as exc:                               # noqa: BLE001
        logger.info("guidance_track attach skipped: %s", exc)
    return payload
