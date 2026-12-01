"""The company's own full-year forecast (通期業績予想) from the TDnet 決算短信 summary iXBRL (filing plan P0-4, owner D4).

Japanese issuers restate a numeric full-year forecast in every 決算短信 (kessan tanshin). Before this module it reached
the valuation only if a web page paraphrased it into deep research section 2G. Here it is read from the filing itself
-- the summary iXBRL inside the XBRL zip whose URL the TDnet ref already carries (src/markets/japan_filings.py,
`xbrl_url`) -- with no LLM, and handed to the guidance block as the company's guidance (owner D4: for Japan the filed
forecast REPLACES web-derived guidance when present; the model's bear / base / bull stay its own, anchored on it).

    latest_forecast(ticker) -> {fy_end, revenue, operating_income, net_income, eps, dps, basis, filing_date, url,
                                source, ...} | None

Element names (verified 2026-12-01 against live filings; everything is in the `tse-ed-t` namespace):

  * IFRS filers carry an `IFRS` suffix: Toyota 7203.T `OperatingRevenuesIFRS`, Sony 6758.T `NetSalesIFRS`,
    MHI 7011.T `SalesIFRS`, `OperatingIncomeIFRS`, `ProfitAttributableToOwnersOfParentIFRS`,
    `BasicEarningsPerShareIFRS`.
  * J-GAAP filers carry none: Nintendo 7974.T and Daikin 6367.T `NetSales`, `OperatingIncome`, `OrdinaryIncome`,
    `ProfitAttributableToOwnersOfParent`, `NetIncomePerShare`.
  * A bank (MUFG 8306.T, J-GAAP) files only its dividend forecast as a number; its profit target is prose
    (`PreambleToForecasts`). No revenue forecast is read for it -- the bank model prices banks anyway.
  * Contexts: `CurrentYearDuration_ConsolidatedMember_ForecastMember` (a point forecast; a Q1-Q3 tanshin),
    `NextYearDuration_..._ForecastMember` (the annual tanshin's forecast for the next year), and `UpperMember` /
    `LowerMember` for a range. Dividends: `..._AnnualMember_NonConsolidatedMember_ForecastMember`. Values carry
    `scale` (6 = millions of yen) and `sign="-"`; a withheld item is `xsi:nil="true"`.

A company that withholds its forecast (業績予想は非開示 / 未定, Kioxia 285A.T) yields None. US-GAAP and JMIS suffixes
(`US`, `JMIS`) are read like IFRS; they were not seen in the probe (UNVERIFIED).

Storage: the parsed forecast is kept in a small table (`tdnet_forecasts`, CREATE TABLE IF NOT EXISTS -- a new table,
no ALTER) because TDnet keeps about one month of filings: after that the latest forecast is read from the table.

Best effort throughout: a failure, a timeout (TDNET_FORECAST_TIMEOUT_S, default 20 s) or no forecast returns None and
the run proceeds on the research's guidance. TDNET_FORECAST=off disables it (golden replays pin it off: no network).
"""
from __future__ import annotations

import copy
import html
import io
import json
import logging
import os
import re
import threading
import time
import unicodedata
import zipfile
from concurrent.futures import ThreadPoolExecutor, TimeoutError as _FutTimeout
from datetime import date, datetime, timezone
from typing import Callable, Optional

logger = logging.getLogger(__name__)

SOURCE_LABEL = "決算短信 forecast (TDnet)"
_UA = "Mozilla/5.0 (research client; filings resolver)"
_MEM_TTL_S = 6 * 3600.0
_MEM: dict[str, tuple[float, Optional[dict]]] = {}
_MEM_LOCK = threading.Lock()

#: Element stems (prefix and IFRS / US / JMIS suffix removed), in order of preference.
_REVENUE = ("NetSales", "OperatingRevenues", "Revenue", "Revenues", "Sales", "OperatingRevenue", "NetRevenue",
            "NetRevenues", "SalesAndOperatingRevenue", "SalesRevenue", "TotalRevenue")
_OPERATING = ("OperatingIncome", "OperatingProfit", "OperatingProfitLoss", "BusinessProfit", "CoreOperatingProfit")
_NET_INCOME = ("ProfitAttributableToOwnersOfParent", "NetIncomeAttributableToOwnersOfParent",
               "NetIncomeAttributableToParent", "NetIncome", "Profit")
_EPS = ("BasicEarningsPerShare", "NetIncomePerShare", "BasicNetIncomePerShare", "EarningsPerShare")
_ORDINARY = ("OrdinaryIncome",)
_SUFFIXES = ("IFRS", "JMIS", "US")

_IX_RE = re.compile(r"<ix:nonFraction\b([^>]*?)(?:/>|>(.*?)</ix:nonFraction>)", re.S)
_NN_RE = re.compile(r"<ix:nonNumeric\b([^>]*?)(?:/>|>(.*?)</ix:nonNumeric>)", re.S)
_ATTR_RE = re.compile(r'([\w:\-]+)="([^"]*)"')
_TAG_RE = re.compile(r"<[^>]+>")


def enabled() -> bool:
    return os.environ.get("TDNET_FORECAST", "on").strip().lower() not in ("0", "off", "false", "no")


def _timeout_s() -> float:
    try:
        return max(1.0, float(os.environ.get("TDNET_FORECAST_TIMEOUT_S", "20")))
    except ValueError:
        return 20.0


# ── parsing (pure) ─────────────────────────────────────────────────────────

def _stem(name: str) -> str:
    n = name.split(":", 1)[-1]
    for suf in _SUFFIXES:
        if n.endswith(suf) and len(n) > len(suf):
            return n[: -len(suf)]
    return n


def _number(attrs: dict, body: Optional[str]) -> Optional[float]:
    if attrs.get("xsi:nil") == "true" or body is None:
        return None
    txt = unicodedata.normalize("NFKC", html.unescape(_TAG_RE.sub("", body))).strip()
    txt = txt.replace(",", "").replace(" ", "")
    if not txt or not re.fullmatch(r"-?\d+(?:\.\d+)?", txt):
        return None
    v = float(txt)
    try:
        v *= 10 ** int(attrs.get("scale") or 0)
    except ValueError:
        return None
    return -v if attrs.get("sign") == "-" else v


def _ctx_kind(ctx: str) -> Optional[tuple[str, str, str]]:
    """(period, consolidation, kind) for a full-year forecast context, else None.
    period: 'current' | 'next'; consolidation: 'consolidated' | 'non'; kind: 'point' | 'upper' | 'lower'."""
    if ctx.startswith("CurrentYearDuration"):
        period = "current"
    elif ctx.startswith("NextYearDuration"):
        period = "next"
    else:
        return None                                       # half-year / quarter / prior-year contexts
    if "NonConsolidatedMember" in ctx:
        cons = "non"
    elif "ConsolidatedMember" in ctx:
        cons = "consolidated"
    else:
        cons = "consolidated"
    if ctx.endswith("ForecastMember"):
        kind = "point"
    elif ctx.endswith("UpperMember"):
        kind = "upper"
    elif ctx.endswith("LowerMember"):
        kind = "lower"
    else:
        return None
    return period, cons, kind


def _text(attrs_body: tuple[str, Optional[str]]) -> str:
    return unicodedata.normalize("NFKC", html.unescape(_TAG_RE.sub("", attrs_body[1] or ""))).strip()


def _jp_date(s: str) -> Optional[str]:
    s = unicodedata.normalize("NFKC", s or "")
    m = re.search(r"(\d{4})[-/年](\d{1,2})[-/月](\d{1,2})", s)
    if not m:
        return None
    try:
        return date(int(m.group(1)), int(m.group(2)), int(m.group(3))).isoformat()
    except ValueError:
        return None


def parse_summary_ixbrl(doc: str) -> Optional[dict]:
    """The full-year forecast in one 決算短信 summary iXBRL document, or None when it carries none.

    Returns {fy_end, period ('current' | 'next'), consolidated (bool), revenue, operating_income, ordinary_income,
    net_income, eps, dps (each {low, mid, high} in yen, mid = the point forecast or the range midpoint), elements
    (which stem each came from), change_pct (the filing's own year-on-year change for the forecast, decimals),
    revised (bool | None), filing_date, document_name}."""
    if not doc:
        return None
    facts: dict[tuple[str, str], dict] = {}      # (stem, ctx) -> value
    for m in _IX_RE.finditer(doc):
        attrs = dict(_ATTR_RE.findall(m.group(1)))
        name, ctx = attrs.get("name") or "", attrs.get("contextRef") or ""
        if not name or not ctx:
            continue
        v = _number(attrs, m.group(2))
        facts[(_stem(name), ctx)] = {"value": v, "name": name}
    nn: dict[str, str] = {}
    for m in _NN_RE.finditer(doc):
        attrs = dict(_ATTR_RE.findall(m.group(1)))
        stem = _stem(attrs.get("name") or "")
        if stem and stem not in nn:
            nn[stem] = _text((m.group(1), m.group(2)))

    def pick(stems: tuple[str, ...], period: str, cons: str, dividend: bool = False):
        for st in stems:
            got: dict[str, float] = {}
            for (s, ctx), f in facts.items():
                if s != st or f["value"] is None:
                    continue
                k = _ctx_kind(ctx)
                if not k or k[0] != period:
                    continue
                if dividend:
                    if "AnnualMember" not in ctx:
                        continue
                elif k[1] != cons:
                    continue
                got[k[2]] = f["value"]
            if got:
                lo, hi = got.get("lower"), got.get("upper")
                mid = got.get("point")
                if mid is None and lo is not None and hi is not None:
                    mid = (lo + hi) / 2.0
                elif mid is None:
                    mid = lo if lo is not None else hi
                return {"low": lo if lo is not None else mid, "mid": mid, "high": hi if hi is not None else mid}, st
        return None, None

    out = None
    for period in ("next", "current"):           # an annual tanshin forecasts the NEXT year; Q1-Q3 the current one
        for cons in ("consolidated", "non"):
            rev, rev_el = pick(_REVENUE, period, cons)
            oi, oi_el = pick(_OPERATING, period, cons)
            ni, ni_el = pick(_NET_INCOME, period, cons)
            eps, eps_el = pick(_EPS, period, cons)
            if rev or oi or ni or eps:
                dps, _ = pick(("DividendPerShare",), period, cons, dividend=True)
                ordi, _ = pick(_ORDINARY, period, cons)
                chg = {}
                for key, el in (("revenue", rev_el), ("operating_income", oi_el), ("net_income", ni_el)):
                    if not el:
                        continue
                    for (s, ctx), f in facts.items():
                        k = _ctx_kind(ctx)
                        if s == "ChangeIn" + el and k and k[0] == period and k[1] == cons and k[2] == "point" and f["value"] is not None:
                            chg[key] = round(float(f["value"]), 6)
                out = {"period": period, "consolidated": cons == "consolidated", "revenue": rev, "operating_income": oi,
                       "ordinary_income": ordi, "net_income": ni, "eps": eps, "dps": dps,
                       "elements": {"revenue": rev_el, "operating_income": oi_el, "net_income": ni_el, "eps": eps_el},
                       "change_pct": chg}
                break
        if out:
            break
    if not out:
        return None
    fy = _jp_date(nn.get("FiscalYearEnd", ""))
    if fy and out["period"] == "next":
        d = date.fromisoformat(fy)
        try:
            fy = d.replace(year=d.year + 1).isoformat()
        except ValueError:                                 # 29 Feb
            fy = date(d.year + 1, d.month, 28).isoformat()
    rev_flag = nn.get("CorrectionOfConsolidatedFinancialForecastInThisQuarter")
    out.update({"fy_end": fy, "filing_date": _jp_date(nn.get("FilingDate", "")),
                "document_name": (nn.get("DocumentName") or "")[:120] or None,
                "revised": (True if rev_flag in ("有", "true") else False if rev_flag in ("無", "false") else None)})
    return out


def parse_tdnet_zip(blob: bytes) -> Optional[dict]:
    """The forecast in a TDnet XBRL zip (the Summary/*-ixbrl.htm member), or None."""
    try:
        z = zipfile.ZipFile(io.BytesIO(blob))
    except Exception:                                      # noqa: BLE001
        return None
    for n in z.namelist():
        if "/Summary/" in n.replace("\\", "/") and n.endswith("-ixbrl.htm"):
            try:
                return parse_summary_ixbrl(z.read(n).decode("utf-8", "replace"))
            except Exception:                              # noqa: BLE001
                return None
    return None


# ── storage ────────────────────────────────────────────────────────────────

_DDL = """CREATE TABLE IF NOT EXISTS tdnet_forecasts (
    ticker TEXT NOT NULL,
    url TEXT NOT NULL,
    filing_date TEXT,
    fy_end TEXT,
    payload_json TEXT NOT NULL,
    fetched_at TEXT NOT NULL,
    PRIMARY KEY (ticker, url)
)"""
_ready_key = None


def _ensure_table() -> None:
    global _ready_key
    from src.data import db
    k = ("pg",) if db.is_postgres() else ("sqlite", db.get_db_path())
    if k != _ready_key:
        db.ensure_table(_DDL)
        _ready_key = k


def _store(ticker: str, fc: dict) -> None:
    try:
        from src.data import db
        _ensure_table()
        db.execute("DELETE FROM tdnet_forecasts WHERE ticker = ? AND url = ?", [ticker, fc["url"]])
        db.execute("INSERT INTO tdnet_forecasts (ticker, url, filing_date, fy_end, payload_json, fetched_at) "
                   "VALUES (?, ?, ?, ?, ?, ?)",
                   [ticker, fc["url"], fc.get("filing_date"), fc.get("fy_end"), json.dumps(fc, ensure_ascii=False),
                    datetime.now(timezone.utc).isoformat()])
    except Exception as exc:                               # noqa: BLE001
        logger.debug("tdnet_forecast store failed for %s: %s", ticker, exc)


def _stored(ticker: str, url: Optional[str] = None) -> Optional[dict]:
    """The stored forecast for `url`, else the latest stored one whose fiscal year has not ended."""
    try:
        from src.data import db
        _ensure_table()
        if url:
            row = db.query_one("SELECT payload_json FROM tdnet_forecasts WHERE ticker = ? AND url = ?", [ticker, url])
        else:
            row = db.query_one("SELECT payload_json FROM tdnet_forecasts WHERE ticker = ? AND fy_end >= ? "
                               "ORDER BY filing_date DESC LIMIT 1", [ticker, date.today().isoformat()])
        if not row:
            return None
        raw = row["payload_json"] if not isinstance(row, (tuple, list)) else row[0]
        return json.loads(raw)
    except Exception as exc:                               # noqa: BLE001
        logger.debug("tdnet_forecast read failed for %s: %s", ticker, exc)
        return None


# ── the entry point ────────────────────────────────────────────────────────

def _get_bytes(url: str, timeout: float = 15.0) -> Optional[bytes]:
    try:
        import requests
        r = requests.get(url, headers={"User-Agent": _UA}, timeout=timeout)
        return r.content if r.status_code == 200 else None
    except Exception:                                      # noqa: BLE001
        return None


def _finish(parsed: dict, row: dict) -> dict:
    basis = row.get("basis")
    filing_date = row.get("date") or row.get("filing_date") or parsed.get("filing_date")
    return {**parsed, "basis": basis, "filing_date": filing_date, "url": row.get("xbrl_url"),
            "pdf_url": row.get("pdf_url") or row.get("filing_url"), "title": row.get("title"),
            "currency": "JPY", "source": f"{SOURCE_LABEL}, {filing_date}"}


def _live(ticker: str, ref: Optional[dict], fetch_bytes: Callable[[str], Optional[bytes]],
          tanshin_lookup: Optional[Callable[[str], Optional[dict]]]) -> Optional[dict]:
    row = None
    if isinstance(ref, dict) and ref.get("source") == "TDnet" and ref.get("xbrl_url"):
        row = {"xbrl_url": ref["xbrl_url"], "date": ref.get("filing_date"), "basis": ref.get("basis"),
               "pdf_url": ref.get("filing_url"), "title": ref.get("title")}
    if row is None:
        from src.markets import japan_filings as jf
        row = (tanshin_lookup or jf.latest_tanshin)(ticker)
    if not row or not row.get("xbrl_url"):
        return None
    hit = _stored(ticker, row["xbrl_url"])
    if hit:
        return hit
    blob = fetch_bytes(row["xbrl_url"])
    if not blob:
        return None
    parsed = parse_tdnet_zip(blob)
    if not parsed:
        return None
    fc = _finish(parsed, row)
    _store(ticker, fc)
    return fc


def latest_forecast(ticker: str, ref: Optional[dict] = None, *,
                    fetch_bytes: Callable[[str], Optional[bytes]] = _get_bytes,
                    tanshin_lookup: Optional[Callable[[str], Optional[dict]]] = None,
                    timeout_s: Optional[float] = None, use_memory: bool = True) -> Optional[dict]:
    """The latest filed full-year forecast for a Tokyo listing, or None.

    {fy_end, revenue, operating_income, net_income, eps, dps ({low, mid, high} yen), basis, filing_date, url, source,
     period, consolidated, elements, change_pct, revised, ...}. `ref` is the TDnet filing ref from Phase 2.7
    (edgar_filing_refs[ticker]) when it has one; otherwise the latest 決算短信 is looked up. Falls back to the latest
    stored forecast whose fiscal year has not ended (TDnet keeps about a month). Never raises."""
    try:
        from src.markets import japan
        if not enabled() or not japan.is_jp_ticker(ticker):
            return None
        t = japan.to_canonical(ticker)
    except Exception:                                      # noqa: BLE001
        return None
    if use_memory:
        with _MEM_LOCK:
            hit = _MEM.get(t)
            if hit and time.time() - hit[0] < _MEM_TTL_S:
                return copy.deepcopy(hit[1])
    fc = None
    ex = ThreadPoolExecutor(max_workers=1)
    try:
        fut = ex.submit(_live, t, ref, fetch_bytes, tanshin_lookup)
        fc = fut.result(timeout=timeout_s if timeout_s is not None else _timeout_s())
    except _FutTimeout:
        logger.info("tdnet_forecast: live lookup for %s timed out; reading the stored forecast", t)
    except Exception as exc:                               # noqa: BLE001
        logger.info("tdnet_forecast: live lookup for %s failed: %s", t, exc)
    finally:
        ex.shutdown(wait=False)
    if fc is None:
        fc = _stored(t)
    if use_memory:
        with _MEM_LOCK:
            _MEM[t] = (time.time(), copy.deepcopy(fc))
    return fc


# ── into the guidance block (owner D4) ─────────────────────────────────────

def _year(s) -> Optional[int]:
    m = re.search(r"(19|20)\d{2}", str(s or ""))
    return int(m.group(0)) if m else None


def _yen(v: Optional[float]) -> str:
    if v is None:
        return "n/a"
    a = abs(v)
    if a >= 1e12:
        return f"¥{v / 1e12:,.2f}tn"
    if a >= 1e9:
        return f"¥{v / 1e9:,.1f}bn"
    return f"¥{v:,.2f}"


#: A filed forecast's revenue growth against FMP's FY0 revenue that sits further than this from the filing's own
#: year-on-year change is on another basis (FMP's revenue line differs from the issuer's): the filing's change wins.
GROWTH_BASIS_TOLERANCE = 0.03


def apply_to_block(block: Optional[dict], fc: Optional[dict], *, revenue_fy0: Optional[float], fy0_year: Optional[int],
                   da_pct: Optional[float] = None) -> tuple[Optional[dict], Optional[str]]:
    """(block, note): the guidance block with the filed forecast as its guidance (owner D4: REPLACES the web-derived
    guidance), the model's bear / base / bull anchored on it, or (block unchanged, why not).

    Anchoring: base FY+1 revenue growth = the filed forecast's growth over FY0 revenue; bear and bull keep the model's
    own offsets from its base. Base FY+1 EPS = the filed EPS, bear / bull at the model's ratios to its base. Base FY+1
    EBITDA margin = the filed operating margin + the history's D&A / revenue (the forecast engine converts EBITDA back
    to EBIT at the same intensity, so the year-1 EBIT margin is the filed one); the model's FY+2 margins and every
    scenario keep their offsets. FY+2 growth stays the model's. With no model rows, all three scenarios start at the
    filed forecast and the engine's scenario moves spread them."""
    if not fc or not isinstance(fc, dict):
        return block, None
    fy_year = _year(fc.get("fy_end"))
    rev = (fc.get("revenue") or {}).get("mid")
    oi = (fc.get("operating_income") or {}).get("mid")
    eps = (fc.get("eps") or {}).get("mid")
    if fy_year is None:
        return block, "the filed forecast has no fiscal year end"
    if fy0_year and fy_year <= fy0_year:
        return block, (f"the filed forecast is for FY{fy_year}, a year already reported (last actual FY{fy0_year}): "
                       "not applied")
    if fy0_year and fy_year > fy0_year + 2:
        return block, f"the filed forecast is for FY{fy_year}, more than two years past the last actual FY{fy0_year}"
    if rev is None and eps is None:
        return block, "the filed forecast carries neither revenue nor EPS"
    g = None
    g_note = None
    if rev is not None and revenue_fy0 and revenue_fy0 > 0 and (not fy0_year or fy_year == fy0_year + 1):
        g = float(rev) / float(revenue_fy0) - 1.0
        chg = (fc.get("change_pct") or {}).get("revenue")
        if isinstance(chg, (int, float)) and abs(g - float(chg)) > GROWTH_BASIS_TOLERANCE:
            g_note = (f"filed revenue {_yen(rev)} is {g:+.1%} on the data provider's FY{fy0_year} revenue but "
                      f"{float(chg):+.1%} on the filing's own prior year: another revenue basis, the filing's change is used")
            g = float(chg)
    elif rev is not None and isinstance((fc.get("change_pct") or {}).get("revenue"), (int, float)):
        g = float(fc["change_pct"]["revenue"])
    out = copy.deepcopy(block) if isinstance(block, dict) else {}
    prior_guidance = out.get("guidance") if isinstance(out.get("guidance"), dict) else None
    est_in = out.get("estimates") if isinstance(out.get("estimates"), dict) else {}
    model_fy1 = _year(out.get("fiscal_year_1"))
    same_year = model_fy1 is None or model_fy1 == fy_year
    mb = (est_in.get("base") or {}) if same_year else {}
    op_m = (float(oi) / float(rev)) if (oi is not None and rev) else None
    ebitda_m1 = (op_m + float(da_pct or 0.0)) if op_m is not None else None
    est: dict[str, dict] = {}
    for sc in ("bear", "base", "bull"):
        row_in = (est_in.get(sc) or {}) if same_year else {}
        row = dict(row_in)
        if g is not None:
            off = (float(row_in["revenue_growth_fy1"]) - float(mb["revenue_growth_fy1"])
                   if isinstance(row_in.get("revenue_growth_fy1"), (int, float)) and isinstance(mb.get("revenue_growth_fy1"), (int, float)) else 0.0)
            row["revenue_growth_fy1"] = round(g + off, 6)
        if eps is not None:
            ratio = (float(row_in["eps_fy1"]) / float(mb["eps_fy1"])
                     if isinstance(row_in.get("eps_fy1"), (int, float)) and isinstance(mb.get("eps_fy1"), (int, float)) and mb["eps_fy1"] > 0 else 1.0)
            row["eps_fy1"] = round(float(eps) * ratio, 4)
            if isinstance(row_in.get("eps_fy2"), (int, float)) and isinstance(row_in.get("eps_fy1"), (int, float)) and row_in["eps_fy1"] > 0:
                row["eps_fy2"] = round(row["eps_fy1"] * float(row_in["eps_fy2"]) / float(row_in["eps_fy1"]), 4)
        if ebitda_m1 is not None:
            m_off = (float(row_in["ebitda_margin_fy1"]) - float(mb["ebitda_margin_fy1"])
                     if isinstance(row_in.get("ebitda_margin_fy1"), (int, float)) and isinstance(mb.get("ebitda_margin_fy1"), (int, float)) else 0.0)
            shift = (ebitda_m1 - float(mb["ebitda_margin_fy1"])) if isinstance(mb.get("ebitda_margin_fy1"), (int, float)) else None
            row["ebitda_margin_fy1"] = round(ebitda_m1 + m_off, 6)
            if isinstance(row_in.get("ebitda_margin_fy2"), (int, float)) and shift is not None:
                row["ebitda_margin_fy2"] = round(float(row_in["ebitda_margin_fy2"]) + shift, 6)
            elif not same_year:
                row.pop("ebitda_margin_fy2", None)
        if not same_year:
            for k in ("revenue_growth_fy2", "eps_fy2", "ebitda_margin_fy2"):
                row.pop(k, None)
        est[sc] = row
    if est["base"].get("revenue_growth_fy1") is None and est["base"].get("eps_fy1") is None:
        return block, "the filed forecast could not be placed against the last actual year"

    def rng(d):
        return {k: (d or {}).get(k) for k in ("low", "mid", "high")} if d else None
    parts = [f"売上 {_yen(rev)}" if rev is not None else None, f"営業利益 {_yen(oi)}" if oi is not None else None,
             f"EPS ¥{eps:,.2f}" if eps is not None else None,
             f"DPS ¥{(fc.get('dps') or {}).get('mid'):,.2f}" if (fc.get("dps") or {}).get("mid") is not None else None]
    guidance = {
        "revenue_growth": ({"low": g, "mid": g, "high": g} if g is not None else None),
        "revenue": ({**rng(fc.get("revenue")), "currency": "JPY", "scale": None} if fc.get("revenue") else None),
        "operating_income": ({**rng(fc.get("operating_income")), "currency": "JPY"} if fc.get("operating_income") else None),
        "operating_margin": ({"low": op_m, "mid": op_m, "high": op_m} if op_m is not None else None),
        "net_income": ({**rng(fc.get("net_income")), "currency": "JPY"} if fc.get("net_income") else None),
        "ebitda_margin": None,
        "eps": ({**rng(fc.get("eps")), "currency": "JPY", "eps_basis": "reported (basic, filed)"} if fc.get("eps") else None),
        "dps": ({**rng(fc.get("dps")), "currency": "JPY"} if fc.get("dps") else None),
        "basis": fc.get("basis") or None,
        "status": "filed",
        "quote": ("通期業績予想 FY" + str(fy_year) + ": " + ", ".join(p for p in parts if p))[:200],
        "source": fc.get("source") or SOURCE_LABEL,
        "url": fc.get("url"),
        "pdf_url": fc.get("pdf_url"),
        "revised": fc.get("revised"),
    }
    out["guidance"] = guidance
    out["estimates"] = est
    if eps is not None:
        out["_eps_filed"] = True                           # the company's own EPS: on its share count by definition
    out.pop("_eps_adjusted", None)
    out["confidence"] = "HIGH"
    out["fiscal_year_1"] = f"FY{fy_year}"
    if not same_year:
        out["fiscal_year_2"] = None
    out["as_of"] = fc.get("filing_date") or out.get("as_of")
    if isinstance(out.get("guidance_vs_consensus_pct"), (int, float)):
        out["guidance_vs_consensus_pct"] = None            # measured against the web guidance it replaced
    out["filed_forecast"] = {
        "fy_end": fc.get("fy_end"), "revenue": rev, "operating_income": oi, "net_income": (fc.get("net_income") or {}).get("mid"),
        "eps": eps, "dps": (fc.get("dps") or {}).get("mid"), "operating_margin": op_m, "revenue_growth": g,
        "revenue_growth_note": g_note, "basis": fc.get("basis"), "consolidated": fc.get("consolidated"),
        "filing_date": fc.get("filing_date"), "url": fc.get("url"), "source": fc.get("source"),
        "revised": fc.get("revised"), "elements": fc.get("elements"),
        "replaced_guidance_source": (prior_guidance or {}).get("source") if prior_guidance else None,
        "anchored": "model offsets kept" if (same_year and mb) else ("no model rows for that year: all scenarios start at the filed forecast"),
    }
    cits = [c for c in (out.get("citations") or []) if c]
    out["citations"] = [guidance["source"]] + [c for c in cits if c != guidance["source"]][:7]
    return out, g_note
