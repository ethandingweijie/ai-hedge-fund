"""
app/backend/services/mcp_server.py
===================================
The MCP connector (P3-11, owner 2026-12-03): our research inside Claude and ChatGPT as a remote MCP server.

Protocol: the Model Context Protocol over Streamable HTTP, hand-written (the official `mcp` SDK is not installed and
a lock change forces a full prod dependency reinstall, so no new dependency). The subset a read-only tool server
needs: JSON-RPC 2.0 `initialize` (protocolVersion negotiation), `notifications/initialized`, `ping`, `tools/list`,
`tools/call`; JSON responses only (no SSE stream, no sessions -- every request carries its bearer token). Batches are
accepted for 2025-03-26 clients.

Tools (read-only, v1 starts no runs):
  search_coverage    companies the caller can read a report on (system reports + their own): rating, target, date
  get_report         the latest readable report's summary: rating, target, IV, upside, methods + weights,
                     bull/base/bear, risks, thesis, data limitations, filings since, sources, deep link
  get_valuation      valuation detail: legs with multiples and their derivation, DCF assumptions, SOTP rows
  get_filing_alerts  material filings (filing_events) for one ticker or everything the caller follows

Access: the same rule as analysis_service.get_run_result -- a user reads their own rows and system rows
(web_runs.user_id IS NULL), never another user's. An owner review hold withholds rating, target and value here too.

Outputs are compact on purpose (an assistant pays for every token): rounded numbers, truncated prose, capped lists.
Every tool result is returned twice, as `structuredContent` and as its JSON text, per the spec's compatibility note.
"""
from __future__ import annotations

import json
import logging
import math
import os
import re
from datetime import datetime, timedelta, timezone
from typing import Any, Callable, Optional

logger = logging.getLogger(__name__)

#: newest first; the first is what we answer when the client asks for something we do not know.
SUPPORTED_PROTOCOL_VERSIONS = ("2025-11-25", "2025-06-18", "2025-03-26", "2024-11-05")
LATEST_PROTOCOL_VERSION = SUPPORTED_PROTOCOL_VERSIONS[0]
SERVER_NAME = "equitable-research"
SERVER_TITLE = "Equitable Research"
SERVER_VERSION = "1.0.0"


def server_info() -> dict:
    """MCP Implementation info; icons + websiteUrl (spec 2025-11-25) point at the app when APP_BASE_URL is set."""
    info: dict = {"name": SERVER_NAME, "title": SERVER_TITLE, "version": SERVER_VERSION}
    app = (os.environ.get("APP_BASE_URL") or "").strip().rstrip("/")
    if app:
        info["websiteUrl"] = app
        info["icons"] = [{"src": f"{app}/icon-512x512.png", "mimeType": "image/png", "sizes": ["512x512"]},
                         {"src": f"{app}/favicon.svg", "mimeType": "image/svg+xml", "sizes": ["any"]}]
    return info

DISCLAIMER = ("Not investment advice. AI-generated equity research for information only; it does not consider any "
              "reader's objectives, financial situation or needs.")

INSTRUCTIONS = (
    "Equity research from Equitable Research: for companies we cover, the latest report's rating (Overweight / Neutral / "
    "Underweight vs the market benchmark), 12-month target, intrinsic value, valuation methods, scenarios, risks, "
    "filing alerts and sources. Start with search_coverage to see what is covered, then get_report for a company's "
    "summary and get_valuation for the model detail. Quote the report date and link the report when you cite a "
    "figure; figures are as of the report date, not live. " + DISCLAIMER
)

JSONRPC_PARSE_ERROR = -32700
JSONRPC_INVALID_REQUEST = -32600
JSONRPC_METHOD_NOT_FOUND = -32601
JSONRPC_INVALID_PARAMS = -32602
JSONRPC_INTERNAL_ERROR = -32603

_READ_ONLY = {"readOnlyHint": True, "destructiveHint": False, "idempotentHint": True, "openWorldHint": False}

_TICKER_SCHEMA = {"type": "string", "description": "Ticker as listed, e.g. AAPL, BRK.B, 0700.HK, D05.SI, 7203.T",
                  "minLength": 1, "maxLength": 16}

TOOLS: list[dict] = [
    {
        "name": "search_coverage",
        "title": "Search covered companies",
        "description": ("List companies with a research report you can read (our published coverage plus your own "
                        "reports): ticker, name, latest report date, rating, 12-month target and currency. Filter by "
                        "ticker, company name or sector; omit the query to list the most recent."),
        "inputSchema": {
            "type": "object",
            "properties": {
                "query": {"type": "string", "maxLength": 60,
                          "description": "Ticker, company name or sector to match (case-insensitive)."},
                "limit": {"type": "integer", "minimum": 1, "maximum": 50, "default": 20},
            },
            "additionalProperties": False,
        },
        "annotations": {"title": "Search covered companies", **_READ_ONLY},
    },
    {
        "name": "get_report",
        "title": "Get the latest research report",
        "description": ("Summary of the latest research report on a company: rating, 12-month target, intrinsic value, "
                        "price at report, upside, valuation methods with weights, bull/base/bear scenarios, key risks, "
                        "thesis, data limitations, material filings and material news events since the report, "
                        "sources with URLs and a link to the full report."),
        "inputSchema": {"type": "object", "properties": {"ticker": _TICKER_SCHEMA}, "required": ["ticker"],
                        "additionalProperties": False},
        "annotations": {"title": "Get the latest research report", **_READ_ONLY},
    },
    {
        "name": "get_valuation",
        "title": "Get the valuation detail",
        "description": ("Valuation model behind the latest report on a company: each method (leg) with its weight and "
                        "value, multiples with how they were derived (peer multiple and adjustments), DCF assumptions "
                        "(growth path, margins, WACC, terminal growth), scenario values and SOTP segment rows."),
        "inputSchema": {"type": "object", "properties": {"ticker": _TICKER_SCHEMA}, "required": ["ticker"],
                        "additionalProperties": False},
        "annotations": {"title": "Get the valuation detail", **_READ_ONLY},
    },
    {
        "name": "get_filing_alerts",
        "title": "Get material filing alerts",
        "description": ("Material regulatory filings (SEC EDGAR, HKEXnews, TDnet, DART, cninfo) judged against what the "
                        "last report assumed: date, form, title, severity, direction, why it matters and the filing URL. "
                        "For one ticker, or for every company you follow (watchlist, holdings, readable reports). "
                        "news_events lists material press-reported events (clusters of reputable reporting, judged the "
                        "same way) separately from the filing alerts, with their source links."),
        "inputSchema": {
            "type": "object",
            "properties": {
                "ticker": _TICKER_SCHEMA,
                "days": {"type": "integer", "minimum": 1, "maximum": 180, "default": 30,
                         "description": "Look-back window in days."},
            },
            "additionalProperties": False,
        },
        "annotations": {"title": "Get material filing alerts", **_READ_ONLY},
    },
]
TOOL_NAMES = {t["name"] for t in TOOLS}


class ToolError(Exception):
    """A tool-level failure the assistant should see (isError result), not a protocol error."""


# ── small helpers ──────────────────────────────────────────────────────────

def _num(v, nd: int = 2) -> Optional[float]:
    if isinstance(v, bool) or v is None:
        return None
    try:
        f = float(v)
    except (TypeError, ValueError):
        return None
    if math.isnan(f) or math.isinf(f):
        return None
    if abs(f) >= 1e6:                       # large amounts: 4 significant figures are plenty
        return float(f"{f:.4g}")
    return round(f, nd)


def _pct(v, nd: int = 1) -> Optional[float]:
    f = _num(v, 6)
    return None if f is None else round(f * 100, nd)


_SENTENCE_END = re.compile(r"[.!?;](?=\s)")


def _text(v, n: int = 400) -> Optional[str]:
    """Whitespace-normalised text, at most `n` characters. Never cut mid-word (owner, 2026-12-07: an outside test
    read "mix shift to high-m"): past `n` it ends at the last sentence end in the second half of the window, else at
    the last word boundary, and says so with a trailing ellipsis."""
    if v is None:
        return None
    s = re.sub(r"\s+", " ", str(v)).strip()
    if not s:
        return None
    if len(s) <= n:
        return s
    window = s[:n - 1]
    ends = [m.end() for m in _SENTENCE_END.finditer(s[:n])]
    if ends and ends[-1] >= n // 2:
        return s[:ends[-1]].rstrip() + " …"
    sp = window.rfind(" ")
    if sp >= n // 2:
        return window[:sp].rstrip(" ,;:-") + "…"
    return window.rstrip() + "…"                            # one unbroken token (a URL): nothing better to do


def _prose(v) -> Optional[str]:
    """Full prose: whitespace normalised within paragraphs, paragraph breaks kept, nothing cut."""
    if v is None:
        return None
    paras = [re.sub(r"\s+", " ", p).strip() for p in re.split(r"\n\s*", str(v))]
    s = "\n".join(p for p in paras if p)
    return s or None


def _d(v) -> dict:
    return v if isinstance(v, dict) else {}


def _l(v) -> list:
    return v if isinstance(v, list) else []


def _row(r, key, idx=None):
    try:
        return r[key]
    except Exception:                                       # noqa: BLE001
        return r[idx] if idx is not None else None


def _date(v) -> Optional[str]:
    return str(v)[:10] if v else None


def app_base_url() -> str:
    return (os.environ.get("APP_BASE_URL") or "").rstrip("/")


def report_url(run_id: str) -> str:
    base = app_base_url()
    return f"{base}/#/report/{run_id}" if base else f"#/report/{run_id}"


def _validate_ticker(t) -> str:
    from app.backend.request_guards import is_valid_ticker_input
    if not isinstance(t, str) or not t.strip():
        raise ToolError("ticker must be a listed symbol such as AAPL, 0700.HK or D05.SI")
    t = t.strip()
    if is_valid_ticker_input(t):
        return t.upper()
    # A short company name (letters, digits, spaces, CJK) is resolved by search; anything else is refused.
    if len(t) <= 40 and re.fullmatch(r"[\w .&'\-\u3040-\u30ff\u3400-\u9fff]+", t):
        return t
    raise ToolError("ticker must be a listed symbol such as AAPL, 0700.HK or D05.SI, or a company name")


def _forms(ticker: str) -> list[str]:
    try:
        from src.tools.ticker_canonical import ticker_match_forms
        forms = ticker_match_forms(ticker)
    except Exception:                                       # noqa: BLE001
        forms = []
    return forms or [ticker.upper()]


def _canon(ticker: str) -> str:
    try:
        from src.tools.ticker_canonical import canonical_ticker
        return (canonical_ticker(ticker) or ticker).upper()
    except Exception:                                       # noqa: BLE001
        return ticker.upper()


# ── readable reports (web_runs) ────────────────────────────────────────────

def _readable_where(user_id: int) -> tuple[list[str], list]:
    """WHERE fragments for completed, user-facing web_runs rows the user may read (own + system)."""
    from app.backend.services.analysis_service import _json_field
    where = [
        "w.full_result_json IS NOT NULL",
        f"(w.is_checkpoint = 0 OR (w.is_checkpoint IS NULL AND "
        f"{_json_field('checkpoint', col='w.full_result_json')} IS NULL))",
        "(w.model_name IS NULL OR (w.model_name NOT LIKE ? AND w.model_name != 'synthetic-dd-trigger'))",
        "(w.user_id = ? OR w.user_id IS NULL)",
    ]
    return where, ["dd_%", user_id]


def latest_readable_run(ticker: str, user_id: int) -> Optional[dict]:
    """The newest report on `ticker` the user may read, as {run_id, run_at, ticker, user_id}."""
    from app.backend.services import analysis_service as svc
    svc._ensure_web_runs_table()
    where, params = _readable_where(user_id)
    forms = _forms(ticker)
    where.append("UPPER(w.ticker) IN (" + ", ".join(["UPPER(?)"] * len(forms)) + ")")
    params.extend(forms)
    row = svc._fetch_one("SELECT w.run_id, w.run_at, w.ticker, w.user_id FROM web_runs w WHERE "
                         + " AND ".join(where) + " ORDER BY w.run_at DESC LIMIT 1", params)
    if not row:
        return None
    return {"run_id": row["run_id"], "run_at": row["run_at"], "ticker": row["ticker"], "user_id": row["user_id"]}


# US listings (ADRs) whose report is on the Hong Kong line (owner, 2026-12-04): BABA -> 09988.HK etc.
ADR_TO_HK = {"BABA": "09988.HK", "JD": "09618.HK", "BIDU": "09888.HK", "NTES": "09999.HK", "BILI": "09626.HK",
             "NIO": "09866.HK", "LI": "02015.HK", "XPEV": "09868.HK", "TME": "01698.HK", "TCEHY": "00700.HK",
             "TCTZF": "00700.HK", "MPNGY": "03690.HK", "XIACY": "01810.HK", "BYDDY": "01211.HK", "PNGAY": "02318.HK",
             "TCOM": "09961.HK", "YUMC": "09987.HK", "ZTO": "02057.HK", "BEKE": "02423.HK", "HTHT": "01179.HK",
             "WB": "09898.HK", "PONY": "02026.HK", "KC": "03896.HK"}

# Chinese names for search (owner, 2026-12-04): users type 腾讯, not 00700.HK. Simplified and common short forms.
ZH_NAMES = {"00700.HK": "腾讯控股 腾讯", "09988.HK": "阿里巴巴 阿里", "09618.HK": "京东集团 京东", "09888.HK": "百度集团 百度",
            "09999.HK": "网易", "09626.HK": "哔哩哔哩 B站", "09866.HK": "蔚来", "02015.HK": "理想汽车 理想",
            "09868.HK": "小鹏汽车 小鹏", "01698.HK": "腾讯音乐", "03690.HK": "美团", "01810.HK": "小米集团 小米",
            "01211.HK": "比亚迪", "02318.HK": "中国平安 平安", "02026.HK": "小马智行", "PDD": "拼多多 PDD控股",
            "LKNCY": "瑞幸咖啡 瑞幸", "FUTU": "富途控股 富途", "JKS": "晶科能源 晶科", "00005.HK": "汇丰控股 汇丰",
            "00388.HK": "香港交易所 港交所", "01299.HK": "友邦保险 友邦", "00941.HK": "中国移动", "00939.HK": "建设银行",
            "01398.HK": "工商银行", "03988.HK": "中国银行", "09961.HK": "携程", "D05.SI": "星展银行", "U11.SI": "大华银行",
            "O39.SI": "华侨银行", "Z74.SI": "新加坡电信", "7203.T": "丰田汽车 丰田", "8031.T": "三井物产",
            "285A.T": "铠侠", "AAPL": "苹果", "MSFT": "微软", "NVDA": "英伟达", "TSLA": "特斯拉", "GOOGL": "谷歌 字母表",
            "AMZN": "亚马逊", "META": "Meta 脸书", "AMD": "超威半导体 超微", "INTC": "英特尔", "MU": "美光",
            "AVGO": "博通", "LLY": "礼来", "V": "维萨"}


def _bare_code_forms(t: str) -> list[str]:
    """A bare exchange code can be any market: 8031 is Mitsui on Tokyo, 700 is Tencent in Hong Kong."""
    if not t.isdigit():
        return []
    forms = [f"{t.zfill(5)}.HK", f"{t}.T"]
    if len(t) == 6:
        forms += [f"{t}.KS", f"{t}.KQ", f"{t}.SS", f"{t}.SZ"]
    return forms


def _candidates(ticker: str, user_id: int) -> list[dict]:
    """Readable reports a ticker-ish input could mean, best first: exact, US->HK listing, bare code, name."""
    meta = latest_readable_run(ticker, user_id)
    if meta:
        return [meta]
    alt = ADR_TO_HK.get(ticker.upper())
    if alt:
        meta = latest_readable_run(alt, user_id)
        if meta:
            return [{**meta, "resolved_note": f"{ticker.upper()} is covered on its Hong Kong listing {alt}."}]
    for f in _bare_code_forms(ticker):
        meta = latest_readable_run(f, user_id)
        if meta:
            return [{**meta, "resolved_note": f"{ticker} read as {meta['ticker']}."}]
    return []


def _not_found(ticker: str, user) -> ToolError:
    sugg = []
    if user is not None:
        try:
            sugg = [f"{r['ticker']} ({r.get('name') or r['ticker']})"
                    for r in search_coverage(user, ticker, 5).get("results", [])]
        except Exception:                                   # noqa: BLE001
            sugg = []
    if sugg:
        return ToolError(f"No report under the ticker {ticker}. Did you mean: " + "; ".join(sugg)
                         + "? Call again with one of these tickers.")
    return ToolError(f"No report on {ticker} is available to you. Use search_coverage to see covered companies; a "
                     f"company we have not covered needs an analysis run in the app.")


def _load_report(ticker: str, user_id: int, user=None) -> tuple[dict, dict]:
    from app.backend.services import analysis_service as svc
    cands = _candidates(ticker, user_id)
    if not cands and user is not None:
        # A company name ("Tencent", "腾讯"): resolve only when exactly one covered company matches.
        hits = search_coverage(user, ticker, 5).get("results", [])
        if len(hits) == 1:
            meta = latest_readable_run(hits[0]["ticker"], user_id)
            if meta:
                cands = [{**meta, "resolved_note": f"'{ticker}' read as {meta['ticker']} ({hits[0].get('name')})."}]
    if not cands:
        raise _not_found(ticker, user)
    meta = cands[0]
    payload = svc.get_run_result(meta["run_id"], user_id=user_id)
    if not payload:                      # access re-checked by get_run_result itself
        raise ToolError(f"No report on {ticker} is available to you.")
    return meta, payload


def _pick(payload: dict, ticker: str) -> tuple[str, dict, dict, dict]:
    """(payload ticker key, decision, dcf_range entry, data) for the report's subject."""
    data = _d(payload.get("data"))
    decisions = _d(payload.get("decisions")) or _d(data.get("decisions"))
    dr = _d(data.get("dcf_range"))
    cands = [payload.get("ticker"), ticker, _canon(ticker)] + list(decisions.keys())
    key = next((c for c in cands if c and (c in decisions or c in dr)), None) or (payload.get("ticker") or ticker)
    return key, _d(decisions.get(key)), _d(dr.get(key)), data


def _split_rating(label) -> tuple[Optional[str], Optional[str]]:
    """("Unrated", reason) / ("Withheld", reason) for unrated labels, else (label, None)."""
    if not label:
        return None, None
    s = str(label).strip()
    low = s.lower()
    if low.startswith("valuation withheld"):
        return "Withheld", (s[len("valuation withheld"):].lstrip(" :—-").strip() or None)
    if low.startswith("unrated"):
        return "Unrated", (s[len("unrated"):].lstrip(" :—-").strip() or None)
    return s, None


def _is_unrated(entry: dict, rv: dict) -> bool:
    return (_d(entry.get("rating_state")).get("state") == "unrated" or str(rv.get("research_rating") or "").upper()
            == "UNRATED" or _split_rating(rv.get("rating_label"))[0] in ("Unrated", "Withheld"))


def _company_name(data: dict, key: str) -> Optional[str]:
    subj = _d(_d(_d(data.get("peer_comparison")).get(key)).get(key))
    return subj.get("name") or None


def _cached_names(tickers: list[str]) -> dict[str, str]:
    """Names from company_name_cache only -- never a network lookup on the MCP path."""
    if not tickers:
        return {}
    try:
        from src.data import db
        if not db.table_exists("company_name_cache"):
            return {}
        rows = db.query("SELECT ticker, name FROM company_name_cache WHERE ticker IN ("
                        + ", ".join("?" * len(tickers)) + ")", list(tickers)) or []
        return {str(_row(r, "ticker", 0)).upper(): _row(r, "name", 1) for r in rows if _row(r, "name", 1)}
    except Exception as exc:                                # noqa: BLE001
        logger.debug("mcp: company names unavailable: %s", exc)
        return {}


def _hold_for(ticker: str) -> Optional[dict]:
    try:
        from app.backend.services import review_holds
        return review_holds.active(ticker)
    except Exception:                                       # noqa: BLE001
        return None


# ── search_coverage ────────────────────────────────────────────────────────

_SUMMARY_FIELDS = (
    ("rv_rating", ("decisions", "{T}", "research_view", "rating_label")),
    ("dec_rating", ("decisions", "{T}", "rating_label")),
    ("rv_target", ("decisions", "{T}", "research_view", "target_12m")),
    ("dec_target", ("decisions", "{T}", "price_target")),
    ("price", ("decisions", "{T}", "research_view", "price")),
    ("currency", ("data", "dcf_range", "{T}", "trading_currency")),
    ("name", ("data", "peer_comparison", "{T}", "{T}", "name")),
)
#: run_id -> extracted summary fields. Completed rows are immutable, so this never goes stale (holds apply after).
_SUMMARY_CACHE: dict[str, dict] = {}
_SUMMARY_CACHE_MAX = 5000


def _summary_select() -> str:
    """Per-row JSON extraction keyed by the row's own ticker, in the active dialect."""
    from src.data import db
    cols = []
    for alias, path in _SUMMARY_FIELDS:
        if db.is_postgres():
            parts = [("w.ticker" if p == "{T}" else f"'{p}'") for p in path]
            cols.append(f"(j #>> ARRAY[{', '.join(parts)}]::text[]) AS {alias}")
        else:
            segs = "".join((".\"' || w.ticker || '\"" if p == "{T}" else f".{p}") for p in path)
            cols.append(f"json_extract(w.full_result_json, '${segs}') AS {alias}")
    return ", ".join(cols)


def _summaries(run_ids: list[str]) -> dict[str, dict]:
    from app.backend.services import analysis_service as svc
    from src.data import db
    out = {r: _SUMMARY_CACHE[r] for r in run_ids if r in _SUMMARY_CACHE}
    missing = [r for r in run_ids if r not in out]
    for i in range(0, len(missing), 50):
        chunk = missing[i:i + 50]
        ph = ", ".join("?" * len(chunk))
        if db.is_postgres():
            sql = (f"SELECT w.run_id, {_summary_select()} FROM (SELECT run_id, ticker, "
                   f"NULLIF(full_result_json, '')::jsonb AS j FROM web_runs WHERE run_id IN ({ph})) w")
        else:
            sql = f"SELECT w.run_id, {_summary_select()} FROM web_runs w WHERE w.run_id IN ({ph})"
        for r in svc._fetch(sql, chunk) or []:
            rec = {alias: r[alias] for alias, _ in _SUMMARY_FIELDS}
            out[r["run_id"]] = rec
            if len(_SUMMARY_CACHE) < _SUMMARY_CACHE_MAX:
                _SUMMARY_CACHE[r["run_id"]] = rec
    return out


def search_coverage(user, query: Optional[str] = None, limit: int = 20) -> dict:
    from app.backend.services import analysis_service as svc
    svc._ensure_web_runs_table()
    try:
        limit = max(1, min(50, int(limit)))
    except (TypeError, ValueError):
        limit = 20
    q = (query or "").strip().lower()[:60] if isinstance(query, str) else ""
    where, params = _readable_where(user.id)
    rows = svc._fetch("SELECT w.run_id, w.run_at, w.ticker, w.user_id, w.final_action, w.sector, w.profile_name "
                      "FROM web_runs w WHERE " + " AND ".join(where) + " ORDER BY w.run_at DESC", params) or []
    latest: dict[str, Any] = {}
    for r in rows:                                          # newest first: the first row per ticker wins
        t = str(r["ticker"] or "").upper()
        if t and t not in latest:
            latest[t] = r
    tickers = list(latest.keys())
    names = _cached_names(tickers)
    summaries = _summaries([latest[t]["run_id"] for t in tickers])

    def _name(t):
        return (summaries.get(latest[t]["run_id"]) or {}).get("name") or names.get(t)

    if q:
        def _hit(t):
            r = latest[t]
            hay = " ".join(str(x or "") for x in (t, _name(t), r["sector"], r["profile_name"], ZH_NAMES.get(t),
                                                  " ".join(k for k, v in ADR_TO_HK.items() if v == t))).lower()
            return q in hay
        tickers = [t for t in tickers if _hit(t)]
    total = len(tickers)
    results = []
    for t in tickers[:limit]:
        r = latest[t]
        s = summaries.get(r["run_id"]) or {}
        rating = s.get("rv_rating") or s.get("dec_rating") or (str(r["final_action"]).title() if r["final_action"] else None)
        rating, reason = _split_rating(rating)
        target = s.get("rv_target") if s.get("rv_target") is not None else s.get("dec_target")
        if reason is not None or rating in ("Unrated", "Withheld"):
            target = None
        item = {"ticker": t, "name": _name(t), "report_date": _date(r["run_at"]), "rating": rating,
                "rating_reason": _text(reason, 200),
                "target_12m": _num(target), "price_at_report": _num(s.get("price")), "currency": s.get("currency"),
                "sector": r["sector"] or None, "report_url": report_url(r["run_id"]),
                "source": "own" if r["user_id"] is not None else "published"}
        if _hold_for(t):
            item.update({"rating": "Under Review", "target_12m": None})
        results.append({k: v for k, v in item.items() if v is not None})
    return {"count": len(results), "total_matches": total, "results": results,
            "note": "Figures are as of each report date. " + DISCLAIMER}


# ── get_report ─────────────────────────────────────────────────────────────

def _sources(data: dict, cap: int = 12) -> list[dict]:
    """Report sources with URLs: the sources registry when the payload carries one, else citation_registry."""
    reg = None
    for k in ("sources_registry", "source_registry", "sources"):
        v = data.get(k)
        if isinstance(v, dict) and isinstance(v.get("sources") or v.get("items"), list):
            v = v.get("sources") or v.get("items")
        if isinstance(v, list) and v:
            reg = v
            break
    reg = reg if reg is not None else _l(data.get("citation_registry"))
    out, seen = [], set()
    for e in reg:
        if not isinstance(e, dict):
            continue
        url = e.get("url") or e.get("source_url") or e.get("link")
        if not url or not str(url).startswith(("http://", "https://")) or url in seen:
            continue
        seen.add(url)
        item = {"id": e.get("ref_id") or e.get("id"), "title": _text(e.get("title") or e.get("source_name") or e.get("claim"), 120),
                "url": url, "date": _date(e.get("date") or e.get("published_at")) or None,
                "type": e.get("source_type") or e.get("type") or e.get("kind")}
        out.append({k: v for k, v in item.items() if v})
        if len(out) >= cap:
            break
    return out


def _scenarios(entry: dict, data: dict, key: str, values: bool = True) -> dict:
    sa = _d(_d(data.get("scenario_analysis")).get(key))
    t12 = _d(entry.get("12m_targets"))
    out = {}
    for sc in ("bull", "base", "bear"):
        e, s = _d(entry.get(sc)), _d(sa.get(sc))
        item = {"intrinsic_value": _num(e.get("intrinsic_value")) if values else None,
                "target_12m": _num(t12.get(sc)) if values else None,
                "probability": _num(s.get("probability")), "assumptions": _text(s.get("assumptions"), 300)}
        item = {k: v for k, v in item.items() if v is not None}
        if item:
            out[sc] = item
    return out


def _methods(entry: dict, values: bool = True) -> list[dict]:
    base = _d(entry.get("base"))
    table = _d(base.get("method_iv_table"))
    out = []
    for w in _l(base.get("effective_weights")) or [{"method": p.get("name"), "weight": p.get("weight")}
                                                      for p in _l(base.get("profile_weights")) if isinstance(p, dict)]:
        if not isinstance(w, dict):
            continue
        m = w.get("method")
        wt = _num(w.get("weight"), 3)
        if not wt:                                          # a zero-weight method does not feed the answer
            continue
        val = table.get(w.get("value_key") or m) if values else None
        out.append({k: v for k, v in {"method": m, "weight": wt, "value": _num(val)}.items() if v is not None})
    return out


# ── rating logic (owner, 2026-12-07, item A) ───────────────────────────────
#
# Read from the stored research view (src/decisions/ratings.build_research_view), never re-derived: the tactical
# rating IS the 12-month TSR test against the benchmark; the published rating is that, unless a cap (valuation
# unreconciled, value-trap gate, stale research) or a review hold moved it. The Neutral band is stated from the
# view's own price, benchmark expected return and dividend yield with the rating rule's threshold -- the same band
# the computed key_risks sentence quotes (src/agents/pm/reader_text.build_risks_to_rating).

_RATING_WORDS = {"OVERWEIGHT": "Overweight", "NEUTRAL": "Neutral", "UNDERWEIGHT": "Underweight", "UNRATED": "Unrated"}


def _rating_word(v) -> Optional[str]:
    return _RATING_WORDS.get(str(v or "").upper()) or (str(v) if v else None)


def _rating_threshold() -> float:
    try:
        from src.decisions.ratings import RATING_THRESHOLD
        return float(RATING_THRESHOLD)
    except Exception:                                       # noqa: BLE001
        return 0.05


def _neutral_band(rv: dict, target) -> Optional[dict]:
    price = _num(rv.get("price"), 6)
    exp = _num(_d(rv.get("benchmark")).get("expected_return"), 6)
    if not price or exp is None:
        return None
    yld = _num(rv.get("dividend_yield"), 6) or 0.0
    thr = _rating_threshold()
    lo, hi = price * (1 + exp - thr - yld), price * (1 + exp + thr - yld)
    out = {"low": _num(lo), "high": _num(hi),
           "basis": (f"the 12-month targets at which total return (capital gain + dividend yield {yld:.1%}) sits "
                     f"within {thr * 100:.0f} percentage points of the benchmark's expected {exp:.1%}, at the report "
                     f"price {price:,.2f}")}
    t = _num(target, 6)
    if t is not None:
        out["target"] = _num(t)
        out["target_position"] = "inside" if lo <= t <= hi else ("above" if t > hi else "below")
    return out


def _cap_reason(rv: dict) -> Optional[str]:
    notes = [str(n) for n in _l(_d(rv.get("compliance")).get("notes")) if n]
    hit = next((n for n in notes if re.search(r"\bcapped\b|\bblocked\b", n, re.I)), None)
    if hit:
        return _prose(hit)
    vu = _d(rv.get("valuation_unreconciled"))
    if vu:
        return _prose(f"valuation unreconciled: {vu.get('hi_leg')} is {vu.get('ratio')}x {vu.get('lo_leg')}")
    return None


def _rating_logic(rv: dict, target, *, under_review: bool, unrated: bool, rating) -> Optional[dict]:
    if under_review:
        return {"published_rating": "Under Review",
                "note": "The rating, its basis and the bands are withheld while the report is under review."}
    if unrated:
        return {"published_rating": rating or "Unrated",
                "note": "No rating applies: no intrinsic value or 12-month target is published, so there is no total "
                        "return to rate."}
    tact = rv.get("tactical_rating")
    if not rv or not tact:
        return None                                         # a run from before the rating layer
    pub = str(rv.get("research_rating") or "").upper() or None
    cap = bool(pub and pub != str(tact).upper())
    band = _neutral_band(rv, target)
    bench = _d(rv.get("benchmark"))
    out = {
        "published_rating": rv.get("rating_label") or _rating_word(pub),
        "tsr_rating": _rating_word(tact),
        "tsr_rating_basis": _prose(rv.get("callout")),
        "tactical_rating": _rating_word(tact),
        "structural_rating": _rating_word(rv.get("structural_rating")),
        "cap_applied": cap,
        "cap_reason": (_cap_reason(rv) or "the published rating differs from the TSR rating; no reason is recorded")
        if cap else None,
        "tsr_12m_pct": _pct(rv.get("tsr_12m")),
        "benchmark": bench.get("name"),
        "benchmark_expected_return_pct": _pct(bench.get("expected_return"), 2),
        "excess_return_bps": rv.get("excess_return_bps"),
        "neutral_band": band,
        "compliance_status": _d(rv.get("compliance")).get("status"),
        "compliance_notes": [_prose(n) for n in _l(_d(rv.get("compliance")).get("notes")) if n] or None,
        "note": ("tsr_rating is the 12-month total return against the benchmark (the engine's tactical rating); the "
                 "published rating differs from it only when cap_applied is true."),
    }
    return {k: v for k, v in out.items() if v is not None}


_BAND_SENTENCE = re.compile(r"^\s*The rating (stays Neutral while|falls to Neutral if|rises to Neutral if)", re.I)


def _band_sentence_holds(kind: str, logic: dict) -> bool:
    """Whether a computed band sentence agrees with the published rating and target."""
    pub = str(logic.get("published_rating") or "").lower()
    pos = _d(logic.get("neutral_band")).get("target_position")
    if logic.get("cap_applied"):
        return False
    if kind.startswith("stays"):
        return pub == "neutral" and pos in (None, "inside")
    if kind.startswith("falls"):
        return pub == "overweight" and pos in (None, "above")
    return pub == "underweight" and pos in (None, "below")


def _band_replacement(logic: dict, ccy: Optional[str]) -> Optional[str]:
    band = _d(logic.get("neutral_band"))
    c = f"{ccy} " if ccy else ""
    rng = (f"about {c}{band['low']:,.2f} to {c}{band['high']:,.2f}"
           if isinstance(band.get("low"), (int, float)) and isinstance(band.get("high"), (int, float)) else None)
    tgt = band.get("target")
    if logic.get("cap_applied"):
        s = (f"The published rating is {logic.get('published_rating')} because a cap applies "
             f"(see rating_logic.cap_reason); on 12-month total return alone the rating would be "
             f"{logic.get('tsr_rating')}.")
        if rng and tgt is not None:
            s += f" The Neutral band at the report price is {rng}; the 12-month target {c}{tgt:,.2f} sits " \
                 f"{band.get('target_position')} it."
        return s
    if rng and tgt is not None:
        return (f"At the report price the Neutral band for the 12-month target is {rng}; the published target "
                f"{c}{tgt:,.2f} sits {band.get('target_position')} it, so the rating is {logic.get('published_rating')}.")
    return None


def _key_risks(dec: dict, logic: Optional[dict], ccy: Optional[str]) -> tuple[list[str], Optional[str]]:
    """The computed risks to the rating, full sentences. A band sentence that contradicts the published rating or
    target (a capped name told "stays Neutral while the target sits between X and Y" with the target outside it) is
    replaced once by one that states the cap and the band."""
    out, replaced = [], False
    for x in _l(dec.get("risks_to_rating"))[:6]:
        s = _prose(x)
        if not s:
            continue
        m = _BAND_SENTENCE.match(s)
        if m and logic and logic.get("tsr_rating") and not _band_sentence_holds(m.group(1).lower(), logic):
            if not replaced:
                rep = _band_replacement(logic, ccy)
                if rep:
                    out.append(rep)
                replaced = True
            continue
        out.append(s)
    note = ("A stored band sentence contradicted the published rating or target and was replaced from rating_logic."
            if replaced else None)
    return out, note


def get_report(user, ticker) -> dict:
    t = _validate_ticker(ticker)
    meta, payload = _load_report(t, user.id, user)
    key, dec, entry, data = _pick(payload, meta.get("ticker") or t)
    rv = _d(dec.get("research_view"))
    under_review = bool(rv.get("under_review")) or _d(entry.get("rating_state")).get("code") == "owner_review_hold"
    unrated = _is_unrated(entry, rv) and not under_review      # a review hold has its own wording
    rating, rating_reason = _split_rating(rv.get("rating_label") or dec.get("rating_label") or dec.get("action"))
    if unrated and rating not in ("Unrated", "Withheld"):
        rating = "Unrated"
    rs = _d(entry.get("rating_state"))
    if unrated and not rating_reason:
        rating_reason = rs.get("reason")
    disc = _d(_d(data.get("report_disclosures")).get(key))
    price = rv.get("price") if rv.get("price") is not None else _d(entry.get("pt_bridge")).get("spot")
    target = rv.get("target_12m") if "target_12m" in rv else dec.get("price_target")
    iv = rv.get("intrinsic_value") if "intrinsic_value" in rv else _d(entry.get("base")).get("intrinsic_value")
    hide = under_review or unrated
    upside = (float(target) / float(price) - 1) if (target and price and not hide) else None
    from src.utils.report_disclosures import is_corrected_divergence
    limitations = [_text(x, 240) for x in _l(disc.get("data_limitations"))
                   + [r for r in _l(data.get("research_degraded_reasons")) if not is_corrected_divergence(r)]]
    _fw_events = [e for e in _l(_d(rv.get("filing_watch")).get("events")) if isinstance(e, dict)]
    filings = [{k: v for k, v in {"filed_at": _date(e.get("filed_at")), "form": e.get("form"),
                                  "title": _text(e.get("title"), 160), "severity": e.get("severity"),
                                  "why": _text(e.get("why"), 240), "url": e.get("url")}.items() if v}
               for e in _fw_events if e.get("kind") != "news"]
    news_events = [_news_alert(e) for e in _fw_events if e.get("kind") == "news"]
    cons = _d(entry.get("consensus_pt"))
    logic = _rating_logic(rv, target, under_review=under_review, unrated=unrated, rating=rating)
    risks, risks_note = _key_risks(dec, logic, entry.get("trading_currency"))
    out = {
        "ticker": key,
        "name": _company_name(data, key) or _cached_names([key]).get(key),
        "report_date": _date(meta["run_at"]),
        "report_url": report_url(meta["run_id"]),
        "run_id": meta["run_id"],
        "source": "own" if meta["user_id"] is not None else "published",
        "rating": rating,
        "rating_reason": _text(rating_reason, 300),
        "under_review": under_review or None,
        "resolved_from": meta.get("resolved_note"),
        "review_note": _text(rv.get("callout"), 300) if under_review else None,
        "currency": entry.get("trading_currency"),
        "price_at_report": _num(price),
        "price_as_of": rv.get("price_as_of"),
        "target_12m": None if hide else _num(target),
        "intrinsic_value": None if hide else _num(iv),
        "upside_to_target_pct": _pct(upside),
        "total_return_12m_pct": None if hide else _pct(rv.get("tsr_12m")),
        "rating_basis": None if (under_review or unrated) else _prose(rv.get("callout")),
        "rating_logic": logic,
        "headline": _text(dec.get("headline"), 200),
        "thesis": _text(dec.get("rationale") or dec.get("reasoning"), 900),
        "profile": entry.get("profile") or data.get("profile_name"),
        "sector": data.get("sector"),
        "anchor_method": entry.get("anchor_method"),
        "valuation_methods": None if under_review else _methods(entry, values=not unrated),
        "scenarios": None if under_review else _scenarios(entry, data, key, values=not unrated),
        "unpublished_note": ("No intrinsic value, target or method values are published for this report; the methods "
                             "and scenario assumptions are listed for context only.") if unrated else None,
        "consensus_target": _num(cons.get("consensus") or cons.get("median")),
        "key_risks": risks,
        "key_risks_note": risks_note,
        "data_limitations": [x for x in limitations if x][:6],
        "coverage_note": _text(_d(rv.get("coverage")).get("note"), 240),
        "filings_since_report": filings or None,
        "news_events_since_report": news_events or None,
        "sources": _sources(data),
        "disclaimer": DISCLAIMER,
    }
    return {k: v for k, v in out.items() if v not in (None, [], {})}


# ── get_valuation ──────────────────────────────────────────────────────────

_LEG_KEYS = ("kind", "metric", "basis", "target_yield", "capitalisation_rate", "consensus_value")


def _peer_list(v) -> Optional[list]:
    """members_used-style peer lists (list of dicts, or a str() of one from older runs) as clean rows."""
    if isinstance(v, str) and v.lstrip().startswith("[{"):
        import ast
        try:
            v = ast.literal_eval(v)
        except (ValueError, SyntaxError):
            return None
    if not isinstance(v, list) or not v or not all(isinstance(x, dict) for x in v):
        return None
    rows = []
    for x in v[:15]:
        r = {"symbol": x.get("symbol") or x.get("ticker"), "name": _text(x.get("name"), 60),
             "value": _num(x.get("value"), 2)}
        rows.append({k: val for k, val in r.items() if val is not None})
    return rows


def _deriv_value(v):
    if isinstance(v, bool):
        return v
    if isinstance(v, (int, float)):
        return _num(v, 3)
    peers = _peer_list(v)
    if peers is not None:
        return peers
    if isinstance(v, (list, dict)):
        return None
    return _text(v, 140)


def _leg(name: str, li: dict, weight, value) -> dict:
    out: dict[str, Any] = {"method": name, "weight": _num(weight, 3), "value": _num(value)}
    for k in _LEG_KEYS:
        if li.get(k) not in (None, ""):
            out[k] = _num(li[k], 4) if isinstance(li[k], (int, float)) and not isinstance(li[k], bool) else _text(li[k], 140)
    if li.get("metric_value") is not None:
        out["metric_value"] = _num(li.get("metric_value"))
    if li.get("per_share_metric") is not None:
        out["per_share_metric"] = _num(li.get("per_share_metric"))
    if li.get("multiple") is not None:
        out["multiple"] = _num(li.get("multiple"))
    parts = _d(li.get("multiple_parts"))
    if parts:
        out["multiple_derivation"] = {k: _deriv_value(v) for k, v in parts.items() if v is not None}
    return {k: v for k, v in out.items() if v is not None}


def _dcf(entry: dict) -> Optional[dict]:
    base = _d(entry.get("base"))
    li = _d(base.get("leg_inputs"))
    d = _d(li.get("DCF")) or next((v for v in li.values() if isinstance(v, dict) and v.get("kind") == "dcf"), {})
    if not d and not base:
        return None
    rows = [{"year": r.get("year_label"), "revenue": _num(r.get("revenue")), "growth_pct": _pct(r.get("growth_pct")),
             "fcf_margin_pct": _pct(r.get("fcf_margin")), "fcf": _num(r.get("fcf"))}
            for r in _l(d.get("projection_rows") or entry.get("projection_rows"))[:10] if isinstance(r, dict)]
    out = {
        "value_per_share": _num(d.get("value") or base.get("iv_dcf")),
        "revenue_base": _num(d.get("revenue_base") or entry.get("revenue_base")),
        "fcf_margin_start_pct": _pct(d.get("fcf_margin_base") or base.get("fcf_margin_start")),
        "growth_path_pct": [_pct(g) for g in _l(d.get("growth_schedule"))] or None,
        "wacc_pct": _pct(d.get("wacc") or entry.get("wacc")),
        "terminal_growth_pct": _pct(d.get("tgr") if d.get("tgr") is not None else base.get("tgr")),
        "terminal_formula": d.get("terminal_formula"),
        "terminal_value_share_pct": _share_pct(base.get("tv_pct")),
        "pv_fcf_per_share": _num(d.get("pv_fcf_per_share") or entry.get("pv_fcf_base")),
        "pv_terminal_per_share": _num(d.get("pv_tv_per_share") or entry.get("pv_tv_base")),
        "net_debt": _num(d.get("net_debt") if d.get("net_debt") is not None else entry.get("net_debt")),
        "shares": _num(d.get("shares") or entry.get("shares_outstanding")),
        "projection": rows or None,
    }
    wb = _d(entry.get("wacc_build"))
    bb = _d(wb.get("base_breakdown"))
    fc = _d(wb.get("firm_capm"))
    if wb and fc:
        # Connector sweep 2026-12-04: under the firm CAPM (owner, 2026-11-25) the sector table rate and its regime
        # overlay are replaced, not used -- AAPL published "Tech 8.25% + macro overlay 1.5%" beside a 10.29% WACC
        # that contained neither. Publish the build the rate actually came from.
        out["wacc_build"] = {k: v for k, v in {"basis": "firm CAPM", "risk_free_pct": _pct(fc.get("rf"), 2),
                                                "risk_free_source": fc.get("rf_source"),
                                                "beta": _num(fc.get("beta_levered"), 3),
                                                "industry": fc.get("industry"),
                                                "equity_risk_premium_pct": _pct(fc.get("erp"), 2),
                                                "country_risk_premium_pct": _pct(fc.get("crp"), 2),
                                                "cost_of_equity_pct": _pct(fc.get("cost_of_equity"), 2),
                                                "cost_of_debt_pct": _pct(fc.get("cost_of_debt"), 2),
                                                "debt_weight_pct": _pct(fc.get("dv_ratio"), 2),
                                                "wacc_pct": _pct(fc.get("wacc"), 2),
                                                "credit_rating": wb.get("rating"),
                                                "rating_source": wb.get("rating_source")}.items() if v is not None}
    elif wb:
        out["wacc_build"] = {k: v for k, v in {"basis": "sector / profile table", "table": bb.get("table"),
                                                "lookup": bb.get("lookup"),
                                                "table_rate_pct": _pct(bb.get("table_rate")),
                                                "macro_overlay_pct": _pct(bb.get("macro_overlay")),
                                                "credit_rating": wb.get("rating"),
                                                "rating_source": wb.get("rating_source")}.items() if v is not None}
    return {k: v for k, v in out.items() if v not in (None, [], {})}


def _dcf_weighted(entry: dict) -> bool:
    """True when a DCF-family leg carries weight in the answer (connector sweep 2026-12-05: NIO published a -36.29 DCF
    with its full projection while the DCF carried no weight -- a display-only figure)."""
    for w in _l(_d(entry.get("base")).get("effective_weights")):
        if isinstance(w, dict) and "DCF" in str(w.get("method") or "") and _num(w.get("weight"), 3):
            return True
    return False


def _money(v) -> Optional[str]:
    f = _num(v, 0)
    if f is None:
        return None
    return f"{f / 1e9:,.2f}bn" if abs(f) >= 1e8 else f"{f / 1e6:,.1f}m"


#: The engine's loss-maker kinds in a reader's words.
_LM_KIND = {"pre_profit_growth": "pre-profit grower", "profitable_history": "loss after a profitable history",
            "turnaround": "turnaround", "structural_decline": "structural decline", "cyclical": "cyclical at a loss",
            "other": "loss-maker (no path to a peer margin)", "financial": "financial (outside the loss-maker path)",
            "biopharma": "biopharma (risk-adjusted pipeline NPV)"}


def _path_reason(reason) -> Optional[str]:
    """The path's not-applied reason without the engine's boilerplate clause (connector sweep 2026-12-05: the reason
    ran to 300 characters and was cut mid-word)."""
    s = str(reason or "")
    s = re.sub(r"; an industry or profile basket of at least \d+ profitable members from this market is needed", "", s)
    s = s.replace("no market-derived steady-state margin (", "no market-derived target margin (")
    s = s.replace("the DCF keeps today's treatment", "the DCF is projected as for any other company")
    return s or None


def _reinvest_text(p: dict) -> Optional[str]:
    """CFA round 2 D7: the base case's FCF on the path is NOPAT less the reinvestment growth needs."""
    r = _d(_d(_d(p.get("reinvestment")).get("by_scenario")).get("base"))
    if not r.get("applied") or not isinstance(r.get("sales_to_capital"), (int, float)):
        return None
    d = [x for x in _l(r.get("deduction")) if isinstance(x, (int, float))]
    yr5 = f", {d[min(4, len(d) - 1)]:.1%} of revenue by year 5" if d else ""
    return _text(f"free cash flow is the target margin less the reinvestment growth needs: sales-to-capital "
                 f"{r['sales_to_capital']:.2f} ({r.get('source')}){yr5} ({str(r.get('status') or 'PROPOSED')})", 240)


def _phase_text(ph: dict) -> dict:
    """The path's phase-in weight when it is below full (PROPOSED), with its basis in one line."""
    w = _num(ph.get("weight"), 6) if ph else None
    if w is None or w >= 1:
        return {}
    lo, hi = (list(ph.get("growth_band") or []) + [None, None])[:2]
    return {"weight_pct": _pct(w),
            "weight_basis": (f"phased in on revenue growth ({_pct(lo)}% to {_pct(hi)}%) and on the gap between the start "
                             f"margin and the target (full at {_pct(ph.get('gap_full'))} points); the DCF is "
                             f"today's treatment plus this share of the move to the path ({ph.get('status') or 'PROPOSED'})")}


def _pre_revenue(lm: dict) -> dict:
    """A pre-revenue name (gap 1): the method that applies, the state of its review-gated input, and the runway. The
    name is Unrated (owner rule), so no per-share figure is published here."""
    inp = _d(lm.get("input"))
    st = str(inp.get("status") or "").lower()
    status = {"accepted": "ACCEPTED", "pending": "PROPOSED (pending owner review)"}.get(st, "none on file")
    bs = _d(lm.get("balance_sheet"))
    m = _num(lm.get("cash_runway_months"), 1)
    out = {"kind": "pre-revenue", "method": lm.get("method"),
           "input": (f"{inp.get('kind') or 'input'}: {status}" if inp else "none on file"),
           "cash_runway": ((f"{m:.0f} months of cash at the latest burn of {_money(bs.get('annual_burn'))} a year"
                            if m is not None else "not assessed (no burn or no reported cash)"))}
    if lm.get("method") is None:
        out["method"] = "none applies"
    return {k: v for k, v in out.items() if v not in (None, "")}


def _loss_maker(entry: dict, values: bool = True) -> Optional[dict]:
    """The loss-maker record (LOSSMAKER_VALUATION), stated for a reader: what kind of loss-maker, which methods do not
    apply and why (weight 0, no value), the path target and where it came from, and the cash runway in plain words.
    `values=False` (unrated / withheld) leaves out every per-share figure."""
    lm = _d(entry.get("lossmaker"))
    if not lm:
        return None
    if lm.get("kind") == "pre_revenue":
        return _pre_revenue(lm)
    st = _d(lm.get("state"))
    out: dict = {"kind": _LM_KIND.get(str(st.get("kind") or ""), str(st.get("kind") or "").replace("_", " ") or None)}
    if lm.get("out_of_scope"):
        out["not_on_the_loss_maker_path"] = _text(
            f"{lm.get('out_of_scope')}: valued on its own profile's methods, with no path to a peer margin, no moved "
            "weight and no equity-raise runway", 300)
    tb = _d(entry.get("ttm_base") or lm.get("ttm_base"))
    if tb.get("applied") and tb.get("quarters"):
        out["valuation_base"] = (f"the trailing twelve months to {_l(tb.get('quarters'))[-1]}, not the fiscal year to "
                                 f"{tb.get('fiscal_year_end')} (a loss-making year with four newer quarters; PROPOSED)")
    elif tb.get("withdrawn"):
        out["valuation_base"] = _text(f"the fiscal year to {tb.get('fiscal_year_end')}, not rolled to the trailing "
                                      f"twelve months: {tb.get('withdrawn')}", 240)
    na = []
    for r in _l(lm.get("not_applicable")):
        if not isinstance(r, dict):
            continue
        why = r.get("kept_reason") or (f"{r.get('denominator')} is at or below zero" if r.get("denominator") else None)
        na.append({k: v for k, v in {
            "method": r.get("method"), "weight": 0,
            "reason": _text(f"does not apply to a loss-making company: {why}" if why
                            else "does not apply to a loss-making company", 260),
            "weight_moved_to": r.get("moved_to")}.items() if v not in (None, "")})
    for r in _l(_d(lm.get("own_basket_only")).get("refused")):
        if isinstance(r, dict):
            na.append({"method": r.get("method"), "weight": 0,
                       "reason": _text(f"not priced: {r.get('detail')}", 260)})
    if na:
        out["methods_not_applicable"] = na
    p = _d(lm.get("path"))
    tg = _d(p.get("target"))
    if p.get("applied") and tg:
        ph = _d(p.get("phase_in"))
        out["path_to_profitability"] = {k: v for k, v in {
            "target_ebit_margin_pct": _pct(tg.get("ebit_margin")), "years_to_target": p.get("ramp_years"),
            "start_margin_pct": _pct(p.get("start")), "source": tg.get("source"),
            "status": tg.get("status"), "basis": _text(tg.get("basis"), 400),
            "peers": [m.get("symbol") for m in _l(tg.get("members")) if isinstance(m, dict)] or None,
            "reinvestment": _reinvest_text(p),
            **_phase_text(ph)}.items()
            if v is not None}
    elif p:
        out["path_to_profitability"] = {"applied": False, "reason": _text(_path_reason(p.get("reason")), 300)}
    rw = _d(lm.get("runway"))
    if rw and rw.get("assessed") is False:
        out["cash_runway"] = _text(f"not assessed: {rw.get('reason')}", 200)
    elif rw:
        s = (f"{rw.get('runway_months'):.0f} months of cash at the current burn of {_money(rw.get('annual_burn'))} a year "
             f"({rw.get('burn_basis')})" if isinstance(rw.get("runway_months"), (int, float)) else None)
        if s and rw.get("applied"):
            s += (f"; under {rw.get('threshold_months'):.0f} months, so a raise of {_money(rw.get('raise'))} is priced in"
                  + (f" at {rw.get('issue_price'):.2f} a share" if values and rw.get("issue_price") else "")
                  + f" ({float(rw.get('dilution') or 0):.1%} dilution)")
        elif s:
            s += "; no raise is priced in"
        out["cash_runway"] = s
    elif lm.get("out_of_scope"):
        pass
    elif lm:
        out["cash_runway"] = ("no cash burn: operating cash flow covered maintenance capex in the latest year, so no "
                              "raise is priced in")
    if lm.get("turnaround"):
        t = _d(lm.get("turnaround"))
        out["turnaround_margin"] = {k: v for k, v in {"ebit_margin_pct": _pct(t.get("ebit_margin")),
                                                     "status": t.get("status"),
                                                     "basis": _text(t.get("basis"), 200)}.items() if v is not None}
    if lm.get("unit_economics_bridge"):
        out["unit_economics_bridge"] = lm.get("unit_economics_bridge")
    return {k: v for k, v in out.items() if v not in (None, [], {})}


def _share_pct(v) -> Optional[float]:
    """A share stored as a fraction (0.48) or already in percent (48.0)."""
    f = _num(v, 6)
    if f is None:
        return None
    return round(f * 100, 1) if abs(f) <= 1.5 else round(f, 1)


def _sotp(entry: dict) -> Optional[dict]:
    s = _d(entry.get("sotp_breakdown"))
    if not s:
        return None
    rows = [{k: v for k, v in {"segment": _text(r.get("name"), 100), "method": r.get("method"),
                               "multiple": _num(r.get("multiple")), "value": _num(r.get("value")),
                               "share_pct": _pct(r.get("value_split_pct")),
                               "note": _text(r.get("rationale"), 120)}.items() if v is not None}
            for r in _l(s.get("rows"))[:20] if isinstance(r, dict)]
    out = {"method": s.get("method"), "currency": s.get("reporting_currency"), "summary": _text(s.get("sentence"), 500),
           "segments": rows, "segment_value": _num(s.get("segment_value")), "net_cash": _num(s.get("net_cash")),
           "nav": _num(s.get("nav")), "holdco_discount_pct": _pct(s.get("holdco_discount_pct")),
           "per_share": _num(s.get("per_share")), "weight": _num(s.get("weight"), 3),
           "basis_note": _text(s.get("basis_note"), 240)}
    return {k: v for k, v in out.items() if v not in (None, [], {})}


def get_valuation(user, ticker) -> dict:
    t = _validate_ticker(ticker)
    meta, payload = _load_report(t, user.id, user)
    key, dec, entry, data = _pick(payload, meta.get("ticker") or t)
    rv = _d(dec.get("research_view"))
    head = {"ticker": key, "report_date": _date(meta["run_at"]), "report_url": report_url(meta["run_id"]),
            "currency": entry.get("trading_currency")}
    if meta.get("resolved_note"):
        head["resolved_from"] = meta["resolved_note"]
    if rv.get("under_review") or _d(entry.get("rating_state")).get("code") == "owner_review_hold":
        return {**head, "under_review": True, "review_note": _text(rv.get("callout"), 300),
                "note": "The valuation is withheld while the report is under review.", "disclaimer": DISCLAIMER}
    if not entry:
        raise ToolError(f"The latest report on {t} has no valuation model attached.")
    if _is_unrated(entry, rv):
        # Same rule as the app: an unrated or withheld report publishes no values (owner, 2026-12-04).
        rating, reason = _split_rating(rv.get("rating_label") or dec.get("rating_label"))
        base = _d(entry.get("base"))
        # The profile's INTENDED method set (connector sweep 2026-12-05: XPeng listed "P/BV 100%" -- the one leg that
        # survived -- under a rationale that says EV/Revenue anchors the cohort).
        methods = [{"method": p.get("name"), "weight": _num(p.get("weight"), 3)}
                   for p in _l(base.get("profile_weights")) if isinstance(p, dict) and _num(p.get("weight"), 3)] or [
                   {"method": w.get("method"), "weight": _num(w.get("weight"), 3)}
                   for w in _l(base.get("effective_weights")) if isinstance(w, dict) and _num(w.get("weight"), 3)]
        out = {**head, "rating": rating if rating in ("Unrated", "Withheld") else "Unrated",
               "rating_reason": _text(reason or _d(entry.get("rating_state")).get("reason"), 300),
               "profile": entry.get("profile"), "anchor_method": entry.get("anchor_method"),
               "profile_rationale": _text(entry.get("profile_rationale"), 300),
               "price_at_report": _num(rv.get("price") if rv.get("price") is not None
                                       else _d(entry.get("pt_bridge")).get("spot")),
               "intended_methods": methods or None,
               "loss_maker": _loss_maker(entry, values=False),
               "scenarios": _scenarios(entry, data, key, values=False) or None,
               "note": ("This report is unrated: no intrinsic value, target, method values or DCF are published "
                        "until the issue in rating_reason is resolved."),
               "disclaimer": DISCLAIMER}
        return {k: v for k, v in out.items() if v not in (None, [], {})}
    base = _d(entry.get("base"))
    li = _d(base.get("leg_inputs"))
    table = _d(base.get("method_iv_table"))
    weighted = []
    for w in _l(base.get("effective_weights")):
        if isinstance(w, dict):
            m = w.get("method")
            vk = w.get("value_key") or m
            if not _num(w.get("weight"), 3):                # zero weight: a cross-check, not a leg
                continue
            leg = _leg(m, _d(li.get(vk)) or _d(li.get(m)), w.get("weight"), table.get(vk))
            if w.get("bucket"):
                leg["bucket"] = w.get("bucket")
            weighted.append(leg)
    used = {x.get("method") for x in weighted}
    # A method that does not apply to a loss-maker carries no value anywhere (no display-only figure).
    _na = {r.get("method") for r in _l(entry.get("methods_not_applicable")) if isinstance(r, dict)}
    cross = [{"method": m, "value": _num(v)} for m, v in table.items()
             if m not in used and m not in _na and v is not None and not (m == "DCF" and "DCF (2-stage)" in used)]
    pt = _d(entry.get("pt_bridge"))
    cons = _d(entry.get("consensus_pt"))
    out = {
        **head,
        "profile": entry.get("profile"),
        "anchor_method": entry.get("anchor_method"),
        "profile_rationale": _text(entry.get("profile_rationale"), 300),
        "intrinsic_value": _num(rv.get("intrinsic_value") if rv.get("intrinsic_value") is not None
                                else base.get("intrinsic_value")),
        "target_12m": _num(rv.get("target_12m") if rv.get("target_12m") is not None else dec.get("price_target")),
        "price_at_report": _num(rv.get("price") if rv.get("price") is not None else pt.get("spot")),
        "target_method": _text(entry.get("12m_pt_method"), 300),
        "capture": _num(pt.get("capture"), 3),
        "legs": weighted,
        "cross_checks": cross or None,
        "scenarios": _scenarios(entry, data, key),
        "dcf": _dcf(entry) if _dcf_weighted(entry) else None,
        "dcf_note": (None if (_dcf_weighted(entry) or (_dcf(entry) or {}).get("value_per_share") is None) else
                     "The DCF carries no weight in this valuation, so its figures are not published."),
        "loss_maker": _loss_maker(entry),
        "sotp": _sotp(entry),
        "consensus_target": {k: _num(v) for k, v in cons.items() if v is not None} or None,
        "disclaimer": DISCLAIMER,
    }
    return {k: v for k, v in out.items() if v not in (None, [], {})}


# ── get_filing_alerts ──────────────────────────────────────────────────────

def followed_tickers(user_id: int) -> list[str]:
    """Watchlist + holdings + tickers with a readable report, canonical and de-duplicated."""
    from app.backend.services import analysis_service as svc
    from src.data import db
    out: list[str] = []

    def _add(t):
        c = _canon(str(t or "").strip())
        if c and c not in out:
            out.append(c)

    for table in ("watchlist", "user_holdings"):
        try:
            if db.table_exists(table) and db.column_exists(table, "user_id"):
                for r in db.query(f"SELECT DISTINCT ticker FROM {table} WHERE user_id = ?", [user_id]) or []:
                    _add(_row(r, "ticker", 0))
        except Exception as exc:                            # noqa: BLE001
            logger.debug("mcp: %s unreadable: %s", table, exc)
    svc._ensure_web_runs_table()
    where, params = _readable_where(user_id)
    for r in svc._fetch("SELECT DISTINCT w.ticker FROM web_runs w WHERE " + " AND ".join(where), params) or []:
        _add(r["ticker"])
    return out


def get_filing_alerts(user, ticker=None, days=30) -> dict:
    from app.backend.services import filing_watcher as fw
    from src.data import db
    try:
        days = max(1, min(180, int(days if days is not None else 30)))
    except (TypeError, ValueError):
        days = 30
    if ticker not in (None, ""):
        raw = _validate_ticker(ticker)
        cands = _candidates(raw, user.id)
        resolved = cands[0]["ticker"].upper() if cands else _canon(raw)
        followed = followed_tickers(user.id)
        if not cands and resolved not in followed:
            raise ToolError(f"{raw} is not covered by a report you can read and is not on your watchlist or holdings, "
                            f"so no filings are tracked for it. Use search_coverage to find covered companies.")
        tickers = list(dict.fromkeys([resolved] + [f.upper() for f in _forms(resolved)]))
    else:
        tickers = followed_tickers(user.id)
    since = (datetime.now(timezone.utc) - timedelta(days=days)).replace(tzinfo=None).isoformat(timespec="seconds")
    events: list[dict] = []
    if tickers:
        fw.ensure_table()
        for i in range(0, len(tickers), 200):
            chunk = tickers[i:i + 200]
            rows = db.query("SELECT event_id, ticker, source, form, title, url, filed_at, severity, direction, drivers_json, "
                            "why, judged_by FROM filing_events WHERE material = 1 AND filed_at >= ? AND ticker IN ("
                            + ", ".join("?" * len(chunk)) + ") ORDER BY filed_at DESC LIMIT 50", [since, *chunk]) or []
            events.extend(fw._ev_row(r) for r in rows)
    events.sort(key=lambda e: str(e.get("filed_at") or ""), reverse=True)
    # Owner, 2026-12-05: material news events, a sibling list (the alerts keep their filings-only shape).
    news: list[dict] = []
    if tickers:
        try:
            from app.backend.services import news_event_watcher as nw
            news = [_news_alert(e) for e in nw.material_for(tickers, since, limit=25)]
        except Exception as exc:                            # noqa: BLE001
            logger.info("mcp: news events unavailable: %s", exc)
    alerts = [{k: v for k, v in {"ticker": e.get("ticker"), "filed_at": _date(e.get("filed_at")), "source": e.get("source"),
                                 "form": e.get("form"), "title": _text(e.get("title"), 160), "severity": e.get("severity"),
                                 "direction": e.get("direction"), "why": _text(e.get("why"), 300),
                                 "url": e.get("url")}.items() if v}
              for e in events[:25]]
    return {"days": days, "tickers_checked": len(tickers), "count": len(alerts), "alerts": alerts,
            "news_events": news, "news_count": len(news),
            "note": ("Material filings and material news events judged against each company's last report; the "
                     "report's figures do not reflect filings or events after its date. " + DISCLAIMER)}


def _news_alert(e: dict) -> dict:
    """A material news event for the connector, marked as one (kind "news", label "Material event (news)")."""
    return {k: v for k, v in {
        "kind": "news", "label": "Material event (news)", "ticker": e.get("ticker"), "date": _date(e.get("filed_at")),
        "headline": _text(e.get("title"), 160), "severity": e.get("severity"), "direction": e.get("direction"),
        "why": _text(e.get("why"), 300), "url": e.get("url"),
        "sources": [{k2: v2 for k2, v2 in {"outlet": s.get("site"), "title": _text(s.get("title"), 160),
                                           "date": _date(s.get("published_at")), "url": s.get("url")}.items() if v2}
                    for s in _l(e.get("sources"))[:5] if isinstance(s, dict)] or None}.items() if v}


# ── JSON-RPC dispatch ──────────────────────────────────────────────────────

_TOOL_FUNCS: dict[str, Callable[..., dict]] = {
    "search_coverage": lambda user, a: search_coverage(user, a.get("query"), a.get("limit", 20)),
    "get_report": lambda user, a: get_report(user, a.get("ticker")),
    "get_valuation": lambda user, a: get_valuation(user, a.get("ticker")),
    "get_filing_alerts": lambda user, a: get_filing_alerts(user, a.get("ticker"), a.get("days", 30)),
}


def negotiate_version(requested) -> str:
    return requested if requested in SUPPORTED_PROTOCOL_VERSIONS else LATEST_PROTOCOL_VERSION


def _result(id_, result: dict) -> dict:
    return {"jsonrpc": "2.0", "id": id_, "result": result}


def _error(id_, code: int, message: str, data: Any = None) -> dict:
    err: dict[str, Any] = {"code": code, "message": message}
    if data is not None:
        err["data"] = data
    return {"jsonrpc": "2.0", "id": id_, "error": err}


def _tool_result(payload: dict, is_error: bool = False) -> dict:
    text = json.dumps(payload, ensure_ascii=False, separators=(",", ":"), default=str)
    return {"content": [{"type": "text", "text": text}], "structuredContent": payload, "isError": is_error}


def call_tool(user, name: str, arguments: dict, *, quota_check: Callable[[Any], Optional[str]],
              record: Callable[[Any], None]) -> dict:
    """Run one tool. Returns an MCP CallToolResult (tool failures come back with isError, per the spec)."""
    refusal = quota_check(user)
    if refusal:
        return _tool_result({"error": refusal}, is_error=True)
    try:
        record(user)
    except Exception as exc:                                # noqa: BLE001
        logger.warning("mcp: usage record failed for user %s: %s", getattr(user, "id", None), type(exc).__name__)
    try:
        return _tool_result(_TOOL_FUNCS[name](user, arguments))
    except ToolError as exc:
        return _tool_result({"error": str(exc)}, is_error=True)
    except Exception:                                       # noqa: BLE001
        logger.exception("mcp: tool %s failed for user %s", name, getattr(user, "id", None))
        return _tool_result({"error": "The research service could not answer this request. Please try again."},
                            is_error=True)


def handle_message(msg: Any, user, *, quota_check: Callable[[Any], Optional[str]],
                   record: Callable[[Any], None]) -> Optional[dict]:
    """One JSON-RPC message -> its response, or None for a notification (or a client response)."""
    if not isinstance(msg, dict) or msg.get("jsonrpc") != "2.0":
        return _error(msg.get("id") if isinstance(msg, dict) else None, JSONRPC_INVALID_REQUEST, "Invalid Request")
    method = msg.get("method")
    has_id = "id" in msg
    id_ = msg.get("id")
    if method is None:
        # A response from the client (we never send requests to it): nothing to answer.
        return None if ("result" in msg or "error" in msg) else _error(id_, JSONRPC_INVALID_REQUEST, "Invalid Request")
    if not isinstance(method, str) or (has_id and (not isinstance(id_, (str, int)) or isinstance(id_, bool))):
        return _error(id_ if isinstance(id_, (str, int)) else None, JSONRPC_INVALID_REQUEST, "Invalid Request")
    if not has_id:                                          # notifications/initialized, cancelled, progress ...
        return None
    params = msg.get("params")
    if params is not None and not isinstance(params, dict):
        return _error(id_, JSONRPC_INVALID_PARAMS, "params must be an object")
    params = params or {}

    if method == "initialize":
        return _result(id_, {
            "protocolVersion": negotiate_version(params.get("protocolVersion")),
            "capabilities": {"tools": {"listChanged": False}},
            "serverInfo": server_info(),
            "instructions": INSTRUCTIONS,
        })
    if method == "ping":
        return _result(id_, {})
    if method == "tools/list":
        return _result(id_, {"tools": TOOLS})
    if method == "tools/call":
        name = params.get("name")
        args = params.get("arguments")
        if name not in TOOL_NAMES:
            return _error(id_, JSONRPC_INVALID_PARAMS, f"Unknown tool: {str(name)[:60]}")
        if args is not None and not isinstance(args, dict):
            return _error(id_, JSONRPC_INVALID_PARAMS, "arguments must be an object")
        return _result(id_, call_tool(user, name, args or {}, quota_check=quota_check, record=record))
    if method in ("resources/list", "resources/templates/list"):
        return _result(id_, {"resources": []} if method == "resources/list" else {"resourceTemplates": []})
    if method == "prompts/list":
        return _result(id_, {"prompts": []})
    return _error(id_, JSONRPC_METHOD_NOT_FOUND, f"Method not found: {method[:60]}")
