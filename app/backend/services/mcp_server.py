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
  get_model          the three-statement model: history + FY+1E..FY+5E lines, scenarios, tie-out, assumptions with
                     source and vintage, the forecast's per-year path and why (owner, 2026-12-07)

Access: the same rule as analysis_service.get_run_result -- a user reads their own rows and system rows
(web_runs.user_id IS NULL), never another user's. An owner review hold withholds rating, target and value here too.

Outputs are compact on purpose (an assistant pays for every token): rounded numbers and capped lists. Prose is never
cut mid-word; the thesis and scenario text are returned whole (owner, 2026-12-07).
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
    "summary and get_valuation for the valuation detail, get_model for the financial statements. Quote the report date and link the report when you cite a "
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
    {
        "name": "get_model",
        "title": "Get the financial model",
        "description": ("The three-statement model behind the latest report on a company: income statement, cash flow "
                        "and balance sheet lines (revenue to FCFF, cash, debt, equity, shares) for the filed history "
                        "years and FY+1E..FY+5E, bull/bear statements when stored, the tie-out assertion results, each "
                        "statement assumption with its source and vintage, and the forecast's per-year path with "
                        "whether each year comes from guidance, the street or the archetype fade, and why. Fiscal "
                        "years and the statement and price currencies are labelled."),
        "inputSchema": {"type": "object", "properties": {"ticker": _TICKER_SCHEMA}, "required": ["ticker"],
                        "additionalProperties": False},
        "annotations": {"title": "Get the financial model", **_READ_ONLY},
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

def _registry(data: dict, key: str) -> Optional[dict]:
    """The P0-2 source registry for the report's subject: data["sources"][ticker] = {version, items, fields, ...},
    attached on read by get_run_result (src/utils/source_registry.attach_sources). None when the run has none."""
    s = _d(data.get("sources"))
    reg = s.get(key) if isinstance(s.get(key), dict) else None
    if reg is None and isinstance(s.get("items"), list):     # a flat registry (one ticker)
        reg = s
    return reg if reg and isinstance(reg.get("items"), list) else None


class _Cite:
    """Registry numbering for figures (owner, 2026-12-07): the same [n] the web report and PDF print. A figure is
    tagged with the [n] of the registry `fields` entries behind it; a figure the model produced from those inputs
    says so ("model estimate", with its inputs' [n]); nothing is ever invented."""

    MODEL = "model estimate"

    def __init__(self, reg: Optional[dict]):
        reg = reg or {}
        self.n_by_id = {it.get("id"): it.get("n") for it in _l(reg.get("items"))
                        if isinstance(it, dict) and isinstance(it.get("n"), int)}
        self.fields = _d(reg.get("fields"))

    def ns(self, *keys: str) -> list[int]:
        out: set[int] = set()
        for k in keys:
            ids = self.fields.get(k)
            if not ids and k.endswith(".*"):
                ids = [i for f, v in self.fields.items() if f.startswith(k[:-1]) for i in _l(v)]
            for i in _l(ids):
                n = self.n_by_id.get(i)
                if isinstance(n, int):
                    out.add(n)
        return sorted(out)

    def sourced(self, *keys: str, fallback: str = MODEL) -> dict:
        """{"sources": [n]} for a figure taken from a sourced input, else {"source": fallback}."""
        n = self.ns(*keys)
        return {"sources": n} if n else {"source": fallback}

    def model(self, *input_keys: str) -> dict:
        """A model output: {"source": "model estimate", "input_sources": [n of the inputs it was built from]}."""
        n = self.ns(*input_keys)
        return {"source": self.MODEL, **({"input_sources": n} if n else {})}


#: registry fields a leg's metric is read from, by the words its metric label uses
def _metric_fields(metric) -> tuple[str, ...]:
    m = str(metric or "").lower()
    if not m:                                               # DCF, rNPV, SOTP: built on the whole forecast
        return ("guidance", "street_consensus", "financials", "filed.*")
    keys: list[str] = []
    if "consensus" in m or "street" in m:
        keys += ["street_consensus", "guidance.consensus"]
    if "guidance" in m or "forecast" in m:
        keys += ["guidance", "filed_forecast"]
    if not keys or any(w in m for w in ("ttm", "trailing", "normalis", "fy", "book", "net income", "nav")):
        keys += ["financials", "filed_facts", "filed.*"]
    return tuple(keys)


_CUT_URL = re.compile(r"(\.\.\.|…)/?$")


def _url_fields(url) -> dict:
    """A source address as the PDF prints it (sanity 2026-12-07): one the research notes stored cut short
    ("/press-release/2026/...") opens nothing, so it is returned as text under url_cut_short, never as url."""
    if not url:
        return {}
    u = str(url)
    if _CUT_URL.search(u):
        return {"url_cut_short": u[:150], "url_note": "address cut short in the research notes; not a working link"}
    return {"url": u}


def _registry_items(reg: dict) -> list[dict]:
    """Every registry item in [n] order (compact: a long title ends at a word boundary, empty fields dropped)."""
    out = []
    for it in _l(reg.get("items")):
        if not isinstance(it, dict):
            continue
        item = {"n": it.get("n"), "title": _text(it.get("title"), 120), "publisher": it.get("publisher") or None,
                "type": it.get("type"), "date": it.get("date"),
                **_url_fields(it.get("url") or it.get("alt_url")), "verified": it.get("verified"), "tier": it.get("tier")}
        out.append({k: v for k, v in item.items() if v not in (None, "")})
    return sorted(out, key=lambda x: x.get("n") if isinstance(x.get("n"), int) else 10 ** 6)


def _source_types(reg: Optional[dict]) -> Optional[dict]:
    """{type: label} for the types present, so items carry the short type code only."""
    if not reg:
        return None
    seen = {it.get("type"): it.get("type_label") for it in _l(reg.get("items")) if isinstance(it, dict)}
    return {k: v for k, v in seen.items() if k and v} or None


def _sources(data: dict, key: Optional[str] = None, cap: int = 30) -> list[dict]:
    """Report sources: the P0-2 per-ticker registry (every item, the web/PDF numbering), else -- for runs without
    one -- the raw citation_registry entries with URLs."""
    reg = _registry(data, key) if key else None
    if reg is not None:
        return _registry_items(reg)
    reg = _l(data.get("citation_registry"))
    out, seen = [], set()
    for e in reg:
        if not isinstance(e, dict):
            continue
        url = e.get("url") or e.get("source_url") or e.get("link")
        if not url or not str(url).startswith(("http://", "https://")) or url in seen:
            continue
        seen.add(url)
        item = {"id": e.get("ref_id") or e.get("id"), "title": _text(e.get("title") or e.get("source_name") or e.get("claim"), 120),
                **_url_fields(url), "date": _date(e.get("date") or e.get("published_at")) or None,
                "type": e.get("source_type") or e.get("type") or e.get("kind")}
        out.append({k: v for k, v in item.items() if v})
        if len(out) >= cap:
            break
    return out


def _scenarios(entry: dict, data: dict, key: str, values: bool = True, cite: Optional[_Cite] = None,
               redact: bool = False) -> dict:
    """Bull/base/bear: values (when published) and the full assumption text (owner, 2026-12-07: no 300-character
    cut). `redact` strips currency values and multiples from the text (unrated, withheld, under review)."""
    sa = _d(_d(data.get("scenario_analysis")).get(key))
    t12 = _d(entry.get("12m_targets"))
    out = {}
    for sc in ("bull", "base", "bear"):
        e, s = _d(entry.get(sc)), _d(sa.get(sc))
        text = _prose(s.get("assumptions"))
        if redact and text:
            text = _redact(text)[0]
        item = {"intrinsic_value": _num(e.get("intrinsic_value")) if values else None,
                "target_12m": _num(t12.get(sc)) if values else None,
                "probability": _num(s.get("probability")), "assumptions": text}
        item = {k: v for k, v in item.items() if v is not None}
        if values and cite is not None and ("intrinsic_value" in item or "target_12m" in item):
            item.update(cite.model("guidance", "financials", "street_consensus"))
        if item:
            out[sc] = item
    return out


# ── thesis text: redaction and the deterministic number check (owner, 2026-12-07, item F) ──────────────────────
#
# By formula, not by word list: a currency amount is a currency marker (symbol or ISO code) next to a number; a
# multiple is a number followed by "x" / "×"; a percentage is a number followed by "%" / "per cent"; a gap is a
# number followed by "percentage points" / "pp" / "bps". No LLM anywhere.

_CCY_MARK = r"(?:US\$|HK\$|S\$|A\$|C\$|NT\$|NZ\$|R\$|\$|RMB|CNY|HKD|SGD|USD|JPY|KRW|EUR|GBP|AUD|TWD|¥|€|£|₩)"
_NUMBER = r"(?<![\d.,])[-−+]?(?:\d{1,3}(?:,\d{3})+|\d+)(?:\.\d+)?"
_MAGNITUDE = r"(?:\s?(?:bn|billion|b|mn|million|m|k|tn|trillion|t|thousand)(?![A-Za-z]))"
_CCY_FIGURE = re.compile(rf"(?<![A-Za-z0-9]){_CCY_MARK}\s?(?P<num>{_NUMBER})(?P<mag>{_MAGNITUDE})?", re.I)
_CCY_SUFFIX = re.compile(rf"(?P<num>{_NUMBER})(?P<mag>{_MAGNITUDE})?\s?(?:HKD|USD|SGD|RMB|CNY|JPY|KRW|EUR|GBP|AUD|"
                         rf"yuan|dollars?)\b", re.I)
_MULTIPLE = re.compile(r"(?<![\w.])\d+(?:\.\d+)?\s?(?:x|×)(?![A-Za-z0-9])|(?<![\w.])\d+(?:\.\d+)?\s(?:times)\b", re.I)
_PERCENT = re.compile(rf"(?P<num>{_NUMBER})\s?(?:%|per ?cent\b)", re.I)
_GAP = re.compile(rf"(?P<num>{_NUMBER})\s?(?:percentage points?|pp\b|bps\b|basis points?)", re.I)
REDACTED = "[value redacted]"


def _redact(text: str) -> tuple[str, int]:
    """Currency amounts and multiples replaced by REDACTED; returns (text, how many)."""
    n = 0

    def _sub(m):
        nonlocal n
        n += 1
        return REDACTED
    for rx in (_CCY_FIGURE, _CCY_SUFFIX, _MULTIPLE):
        text = rx.sub(_sub, text)
    return text, n


def _to_float(s: str) -> Optional[float]:
    try:
        return float(str(s).replace(",", "").replace("−", "-"))
    except (TypeError, ValueError):
        return None


def _decimals(s: str) -> int:
    s = str(s)
    return len(s.split(".", 1)[1]) if "." in s else 0


#: words in the text that say what a figure is; each maps to the tags a published value carries
_LABELS = (
    (re.compile(r"\bdcf\b|discounted cash", re.I), "dcf"),
    (re.compile(r"\bddm\b|dividend discount", re.I), "ddm"),
    (re.compile(r"\bwacc\b|cost of capital|discount rate", re.I), "wacc"),
    (re.compile(r"cost of equity", re.I), "coe"),
    (re.compile(r"intrinsic value|fair value|\bIV\b"), "iv"),
    (re.compile(r"price target|\btarget\b", re.I), "target"),
    (re.compile(r"total (?:shareholder )?return|\btsr\b", re.I), "tsr"),
    (re.compile(r"dividend yield", re.I), "yield"),
    (re.compile(r"\bgrowth\b|\bcagr\b|\btgr\b", re.I), "growth"),
    (re.compile(r"\bmargins?\b", re.I), "margin"),
    (re.compile(r"\beps\b|earnings per share", re.I), "eps"),
    (re.compile(r"\bdps\b|dividend per share|\bdividend\b", re.I), "dividend"),
)
#: which labels can name which unit (a "target" beside a percentage is an upside, not the target itself)
_LABEL_UNITS = {"ccy": {"dcf", "ddm", "iv", "target", "eps", "dividend"},
                "pct": {"dcf", "ddm", "wacc", "coe", "tsr", "yield", "growth", "margin"}, "pp": set()}
#: a currency figure that opens a range whose far end carries a magnitude ("SGD 1.8-2.0B") is an aggregate too
_RANGE_MAGNITUDE = re.compile(rf"\s?(?:-|–|to)\s?{_CCY_MARK}?\s?(?:\d[\d,]*(?:\.\d+)?){_MAGNITUDE}", re.I)
#: labels whose unmatched figure is a claim about OUR valuation (growth and yield also describe the business)
_VALUATION_LABELS = {"dcf", "ddm", "wacc", "coe", "iv", "target", "tsr"}
_VALUATION_SENTENCE = re.compile(r"total (?:shareholder )?return|\btsr\b|price target|12-month target|intrinsic value|"
                                 r"fair value|\bwacc\b|cost of (?:equity|capital)|\bdcf\b|\bddm\b|benchmark|"
                                 r"convergence|terminal", re.I)
_BENCH_WORDS = re.compile(r"benchmark|\bindex\b|S&P|Hang Seng|Straits Times|TOPIX|KOSPI|CSI ?300|the market'?s "
                          r"expected", re.I)
_BEHIND = re.compile(r"\btrail(?:s|ing|ed)?\b|\bbehind\b|\blag(?:s|ging)?\b|short of|underperform|\bbelow\b", re.I)
_AHEAD = re.compile(r"\bahead\b|\bexceed(?:s|ing)?\b|\bbeat(?:s|ing)?\b|outperform|\babove\b", re.I)


def _catalogue(key, dec, rv, entry, data, cite: _Cite) -> list[dict]:
    """Every published figure a thesis may quote: {unit, value, field, tags, cite}. Per-share amounts in the trading
    currency; percentages as percent; gaps in percentage points."""
    out: list[dict] = []

    def add(unit, value, field, tags, c=None):
        v = _num(value, 6)
        if v is not None:
            out.append({"unit": unit, "value": v, "field": field, "tags": set(tags), "cite": c or {"source": _Cite.MODEL}})

    model = cite.model("guidance", "financials", "street_consensus")
    base = _d(entry.get("base"))
    price = rv.get("price") if rv.get("price") is not None else _d(entry.get("pt_bridge")).get("spot")
    target = rv.get("target_12m") if rv.get("target_12m") is not None else dec.get("price_target")
    iv = rv.get("intrinsic_value") if rv.get("intrinsic_value") is not None else base.get("intrinsic_value")
    add("ccy", price, "price_at_report", {"price"}, {"source": "market price at the report date"})
    add("ccy", target, "target_12m", {"target"}, model)
    add("ccy", iv, "intrinsic_value", {"iv"}, model)
    table = _d(base.get("method_iv_table"))
    for m, v in table.items():
        ml = str(m).lower()
        tags = {"leg"} | ({"dcf"} if "dcf" in ml else set()) | ({"ddm"} if "ddm" in ml or "dividend" in ml else set())
        li = _d(_d(base.get("leg_inputs")).get(m))
        add("ccy", v, f"valuation_methods[{m}].value", tags, cite.model(*_metric_fields(li.get("metric"))))
    # each leg's own inputs: its per-share metric (EPS, BVPS) and the rates a GGM / DDM / RI leg runs on
    _rate_tags = {"coe": "coe", "cost_of_equity": "coe", "ke": "coe", "roe": "roe", "rote": "roe", "g": "growth",
                  "tgr": "growth", "growth": "growth", "wacc": "wacc", "payout": "payout", "target_yield": "yield"}
    for m, li in _d(base.get("leg_inputs")).items():
        if not isinstance(li, dict):
            continue
        ml = str(li.get("metric") or m).lower()
        tag = "dividend" if ("dps" in ml or "dividend" in ml) else "eps"
        add("ccy", li.get("per_share_metric"), f"valuation_methods[{m}].per_share_metric", {tag, "metric"},
            cite.sourced(*_metric_fields(li.get("metric")), fallback="financial data (no numbered source)"))
        for k, tg in _rate_tags.items():
            v = li.get(k)
            if isinstance(v, (int, float)) and not isinstance(v, bool) and -1 < v < 1:
                add("pct", _pct(v, 4), f"valuation_methods[{m}].{k}_pct", {tg}, model)
    # the model's own per-share estimates and the rates its statements run on (in the valuation currency)
    ts = _d(entry.get("three_statements"))
    fx = _num(ts.get("fx_to_valuation"), 8) or 1.0
    eps = [x for x in _l(_d(ts.get("income")).get("eps") or _d(ts.get("rows")).get("eps")) if isinstance(x, (int, float))]
    for i, x in enumerate(eps[:2]):
        add("ccy", x * fx, f"model.eps[FY+{i + 1}E]", {"eps"}, model)
    dps = [x for x in _l(_d(ts.get("income")).get("dividends_per_share") or _d(ts.get("rows")).get("dividend_per_share"))
           if isinstance(x, (int, float))]
    for i, x in enumerate(dps[:2]):
        add("ccy", x * fx, f"model.dividend_per_share[FY+{i + 1}E]", {"dividend"}, model)
    sa = {**_d(_d(entry.get("forecast_context")).get("statement_assumptions")), **_d(ts.get("assumptions"))}
    for k, tg in (("coe", "coe"), ("management_target_roe", "roe"), ("payout_ratio", "payout")):
        v = _d(sa.get(k)).get("value") if isinstance(sa.get(k), dict) else sa.get(k)
        if isinstance(v, (int, float)) and not isinstance(v, bool):
            add("pct", _pct(v, 4), f"model.assumptions.{k}_pct", {tg}, model)
    for k in ("steady_roe", "steady_rote"):
        add("pct", _pct(ts.get(k), 4), f"model.{k}_pct", {"roe"}, model)
    t12 = _d(entry.get("12m_targets"))
    for sc in ("bull", "base", "bear"):
        add("ccy", _d(entry.get(sc)).get("intrinsic_value"), f"scenarios.{sc}.intrinsic_value", {"iv", "scenario"}, model)
        add("ccy", t12.get(sc), f"scenarios.{sc}.target_12m", {"target", "scenario"}, model)
        add("pct", _pct(_d(_d(_d(data.get("scenario_analysis")).get(key)).get(sc)).get("probability"), 4),
            f"scenarios.{sc}.probability", {"probability"}, model)
    cons = _d(entry.get("consensus_pt"))
    add("ccy", cons.get("consensus") or cons.get("median"), "consensus_target", {"target", "consensus"},
        cite.sourced("consensus_pt", fallback="consensus data"))
    add("ccy", _d(entry.get("sotp_breakdown")).get("per_share"), "sotp.per_share", {"sotp"},
        cite.sourced("sotp", fallback=_Cite.MODEL))
    add("ccy", rv.get("projected_dps"), "projected_dividend_per_share", {"dividend"}, model)
    band = _neutral_band(rv, target) or {}
    add("ccy", band.get("low"), "rating_logic.neutral_band.low", {"band"}, model)
    add("ccy", band.get("high"), "rating_logic.neutral_band.high", {"band"}, model)
    prior = _d(_d(_d(data.get("prior_recap")).get(key)).get("recap_json"))
    add("ccy", prior.get("price_target"), "prior_report.target_12m", {"target", "prior"}, {"source": "prior report"})
    # percentages
    bench = _d(rv.get("benchmark"))
    add("pct", _pct(rv.get("tsr_12m"), 4), "rating_logic.tsr_12m_pct", {"tsr"}, model)
    add("pct", _pct(rv.get("capital_gain_12m"), 4), "capital_gain_12m_pct", {"tsr", "capital"}, model)
    add("pct", _pct(rv.get("dividend_yield"), 4), "dividend_yield_pct", {"yield"}, model)
    add("pct", _pct(bench.get("expected_return"), 4), "rating_logic.benchmark_expected_return_pct",
        {"benchmark", "coe"}, {"source": "benchmark (risk-free + equity premium + country risk)"})
    for k, tag in (("risk_free", "rf"), ("equity_risk_premium", "erp"), ("country_risk_premium", "crp")):
        add("pct", _pct(bench.get(k), 4), f"benchmark.{k}_pct", {tag}, {"source": "benchmark inputs"})
    if isinstance(rv.get("excess_return_bps"), (int, float)):
        add("pp", rv["excess_return_bps"] / 100.0, "rating_logic.excess_return_bps", {"excess"}, model)
    fc = _d(_d(entry.get("wacc_build")).get("firm_capm"))
    add("pct", _pct(fc.get("cost_of_equity"), 4), "dcf.wacc_build.cost_of_equity_pct", {"coe"}, model)
    add("pct", _pct(entry.get("wacc"), 4), "dcf.wacc_pct", {"wacc"}, model)
    li_dcf = _d(_d(base.get("leg_inputs")).get("DCF")) or next(
        (v for v in _d(base.get("leg_inputs")).values() if isinstance(v, dict) and v.get("kind") == "dcf"), {})
    add("pct", _pct(li_dcf.get("wacc"), 4), "dcf.wacc_pct", {"wacc"}, model)
    add("pct", _pct(li_dcf.get("tgr") if li_dcf.get("tgr") is not None else base.get("tgr"), 4),
        "dcf.terminal_growth_pct", {"growth", "terminal"}, model)
    add("pct", _pct(li_dcf.get("growth_base") if li_dcf.get("growth_base") is not None else base.get("growth_rate"), 4),
        "dcf.growth_base_pct", {"growth"}, cite.model("guidance", "street_consensus"))
    for i, g in enumerate(_l(li_dcf.get("growth_schedule"))[:10]):
        add("pct", _pct(g, 4), f"dcf.growth_path_pct[{i}]", {"growth"}, cite.model("guidance", "street_consensus"))
    add("pct", _pct(li_dcf.get("fcf_margin_base") or base.get("fcf_margin_start"), 4), "dcf.fcf_margin_start_pct",
        {"margin"}, model)
    pt = _d(entry.get("pt_bridge"))
    add("pct", _pct(pt.get("capture"), 4), "capture_pct", {"capture"}, model)
    try:
        if target and price:
            add("pct", (float(target) / float(price) - 1) * 100, "upside_to_target_pct", {"upside", "target"}, model)
        if iv and price:
            add("pct", (float(iv) / float(price) - 1) * 100, "upside_to_intrinsic_value_pct", {"upside", "iv"}, model)
    except (TypeError, ValueError, ZeroDivisionError):
        pass
    for w in _l(base.get("effective_weights")):
        if isinstance(w, dict):
            add("pct", _pct(w.get("weight"), 4), f"valuation_methods[{w.get('method')}].weight", {"weight"}, model)
    add("pct", _share_pct(base.get("tv_pct")), "dcf.terminal_value_share_pct", {"terminal"}, model)
    return out


def _label_near(text: str, start: int, end: int, unit: str = "ccy") -> Optional[str]:
    """The label a figure is given: a label word right after it in the same clause, else the nearest before it in
    the same clause (within 45 characters). Only labels that can name a figure of this unit count."""
    ok = _LABEL_UNITS.get(unit, set())
    after = re.split(r"[,;.()]|\band\b", text[end:end + 25], maxsplit=1)[0]
    for rx, tag in _LABELS:
        if tag in ok and re.match(r"\s*(?:[A-Za-z\-]+\s+)?(?:" + rx.pattern + ")", after, rx.flags):
            return tag
    # the figure's own clause: back to the last sentence end, comma, parenthesis or semicolon
    clause_start = max(text.rfind(". ", 0, start), text.rfind("\n", 0, start), text.rfind(";", 0, start),
                       text.rfind(",", 0, start), text.rfind("(", 0, start), text.rfind(")", 0, start), -1) + 1
    before = text[max(clause_start, start - 45):start]
    best, pos = None, -1
    for rx, tag in _LABELS:
        if tag not in ok:
            continue
        for m in rx.finditer(before):
            if m.end() > pos:
                best, pos = tag, m.end()
    return best


def _sentence_at(text: str, i: int) -> str:
    a = max(text.rfind(". ", 0, i), text.rfind("\n", 0, i)) + 1
    b = min([x for x in (text.find(". ", i), text.find("\n", i)) if x >= 0] or [len(text)])
    return text[a:b]


def _matches(unit: str, x: float, dec: int, cat: list[dict]) -> list[dict]:
    tol_abs = 0.5 * 10 ** (-dec)
    return [c for c in cat if c["unit"] == unit
            and abs(abs(x) - abs(c["value"])) <= tol_abs + 0.006 * abs(c["value"]) + 1e-9]


def _thesis_check(text: str, cat: list[dict], rv: dict) -> tuple[list[dict], list[str]]:
    """(thesis_claims, consistency_notes). Claims: each per-share currency figure and each valuation percentage in
    the thesis, matched to the published value it quotes (with that value's sources) or listed as unsupported.
    Notes: a figure that matches no published value; a figure whose label names one thing while it matches another
    (a scenario value called "DCF"); a benchmark direction the rating view contradicts. Reports, never rewrites."""
    claims: list[dict] = []
    notes: list[str] = []
    tags_present = set().union(*[c["tags"] for c in cat]) if cat else set()
    figures = []
    for rx, unit in ((_CCY_FIGURE, "ccy"), (_CCY_SUFFIX, "ccy"), (_GAP, "pp"), (_PERCENT, "pct")):
        for m in rx.finditer(text):
            if any(m.start() < e and s < m.end() for s, e, *_ in figures):
                continue                                    # one figure, one reading
            if unit == "ccy" and (m.group("mag") or _RANGE_MAGNITUDE.match(text, m.end())):
                continue                                    # an aggregate ($8bn of cash): research, not a per-share value
            figures.append((m.start(), m.end(), unit, m))
    for s, e, unit, m in sorted(figures, key=lambda f: f[0]):
        raw = m.group(0).strip()
        x = _to_float(m.group("num"))
        if x is None:
            continue
        sentence = _sentence_at(text, s)
        label = _label_near(text, s, e, unit)
        if unit == "pct" and not (label in _VALUATION_LABELS or _VALUATION_SENTENCE.search(sentence)):
            continue                                        # a business statistic, not a claim about the valuation
        if unit == "pp" and not (_BENCH_WORDS.search(sentence) or re.search(r"\breturn\b", sentence, re.I)):
            continue                                        # a spread move (credit cost, NIM), not the rating gap
        hits = _matches(unit, x, _decimals(m.group("num")), cat)
        if label and hits and not any(label in h["tags"] for h in hits) and label in tags_present:
            own = [c for c in cat if label in c["tags"] and c["unit"] == unit]
            notes.append(_text(f"'{raw}' is called {label.upper() if len(label) <= 4 else label} but matches "
                               f"{', '.join(h['field'] for h in hits[:3])}"
                               + (f"; the published {label} figure is {own[0]['value']:,.2f} ({own[0]['field']})"
                                  if own else "") + ".", 300))
        if hits:
            h = next((h for h in hits if label and label in h["tags"]), hits[0])
            claims.append({"text": raw, "value": x, "matched_field": h["field"], **h["cite"]})
        else:
            claims.append({"text": raw, "value": x, "matched_field": None, "unsupported": True})
            if (unit == "ccy" and label not in ("eps", "dividend")) or label in _VALUATION_LABELS or unit == "pp":
                notes.append(_text(f"'{raw}'" + (f" ({label})" if label else "")
                                   + " matches no published value, leg or scenario within rounding.", 240))
    exc = rv.get("excess_return_bps")
    if isinstance(exc, (int, float)) and exc != 0:
        for sent in re.split(r"(?<=[.!?])\s+|\n", text):
            if not _BENCH_WORDS.search(sent):
                continue
            behind, ahead = bool(_BEHIND.search(sent)), bool(_AHEAD.search(sent))
            if behind == ahead:
                continue
            if (behind and exc > 0) or (ahead and exc < 0):
                notes.append(_text(f"The text says the return is {'behind' if behind else 'ahead of'} the benchmark, "
                                   f"but the rating view has it {abs(exc):,.0f} bps {'ahead' if exc > 0 else 'behind'}: "
                                   f"\"{sent.strip()}\"", 400))
    return claims, notes[:12]


def _recap_catalysts(run_id: str) -> list[str]:
    """This report's watched catalysts, from its recap row (report_recaps.recap_json.catalysts), when one exists."""
    try:
        from src.data import db
        if not db.table_exists("report_recaps"):
            return []
        rows = db.query("SELECT recap_json FROM report_recaps WHERE run_id = ?", [run_id]) or []
        for r in rows:
            j = _row(r, "recap_json", 0)
            j = json.loads(j) if isinstance(j, str) else j
            return [c for c in (_prose(x) for x in _l(_d(j).get("catalysts"))) if c][:8]
    except Exception as exc:                                # noqa: BLE001
        logger.debug("mcp: recap catalysts unavailable: %s", exc)
    return []


#: Owner, 2026-12-07 (item G): a leg or cross-check worth more than this multiple of the report price, or less than
#: its reciprocal, carries a plausibility_flag. The owner-set constants file (src/data/valuation_constants.json) has
#: no bound on a per-share value against the price -- its multiple_bands bound multiple LEVELS and are applied as
#: well (_band_flag) -- and src/decisions/ratings.LEG_DISPERSION_CAP (2.5) bounds legs against each other, not the
#: price. The flag reports; nothing is clamped or dropped. Note: at 5x the prod MU cross-check (3,468 vs 753 spot,
#: 4.6x) is NOT flagged; tighten the constant if the owner wants it caught.
LEG_PLAUSIBILITY_SPOT_RATIO = 5.0


def _plausibility(value, spot) -> Optional[dict]:
    v, s = _num(value, 6), _num(spot, 6)
    if v is None or not s or s <= 0:
        return None
    r = v / s
    lim = LEG_PLAUSIBILITY_SPOT_RATIO
    if v <= 0:
        why = "a zero or negative value per share"
    elif r > lim:
        why = f"more than {lim:g}x the report price"
    elif r < 1 / lim:
        why = f"less than 1/{lim:g} of the report price"
    else:
        return None
    return {"ratio_to_price": round(r, 3), "reason": why,
            "bound": f"LEG_PLAUSIBILITY_SPOT_RATIO = {lim:g} (connector constant; flag only, nothing is clamped)"}


_BAND_FIELD = (("ev_multiple", "ebitda", "ev_ebitda"), ("equity_multiple", "eps", "pe"),
               ("equity_multiple", "net income", "pe"))


def _band_flag(li: dict, entry: dict) -> Optional[dict]:
    """The owner's plausibility band on the multiple LEVEL (valuation_constants.multiple_bands, flag-only by design),
    when one is authored for this market, profile and field."""
    mult = _num(li.get("multiple"), 6)
    if mult is None:
        return None
    kind, metric = str(li.get("kind") or ""), str(li.get("metric") or "").lower()
    field = next((f for k, w, f in _BAND_FIELD if kind == k and w in metric), None)
    if not field:
        return None
    market = _d(entry.get("multiples_used")).get("comp_market")
    try:
        from src.data import valuation_constants as vc
        recs = vc.check_multiples(market, entry.get("profile"), {field: mult})
        reviewed = vc.bands_reviewed()
    except Exception:                                       # noqa: BLE001
        return None
    if not recs:
        return None
    r = recs[0]
    return {"field": field, "multiple": _num(mult), "band": r["band"], "side": r["side"],
            "band_key": r["source_key"],
            "bound": (f"owner multiple band, src/data/valuation_constants.json multiple_bands"
                      + (f" (reviewed {reviewed.get('last_reviewed')})" if reviewed.get("last_reviewed") else ""))}


def _intended_methods(entry: dict) -> list[dict]:
    """One method list for an unrated name, in both tools (owner, 2026-12-07, item G): the profile's INTENDED set
    with its weights, each marked computed or not. get_report listed effective_weights and get_valuation
    profile_weights, so the two disagreed."""
    base = _d(entry.get("base"))
    table = _d(base.get("method_iv_table"))
    eff = {w.get("method") for w in _l(base.get("effective_weights")) if isinstance(w, dict) and _num(w.get("weight"), 3)}
    rows = [(p.get("name"), p.get("weight")) for p in _l(base.get("profile_weights")) if isinstance(p, dict)]
    if not any(_num(w, 3) for _, w in rows):
        rows = [(w.get("method"), w.get("weight")) for w in _l(base.get("effective_weights")) if isinstance(w, dict)]
    out = []
    for m, w in rows:
        wt = _num(w, 3)
        if not wt:
            continue
        item = {"method": m, "weight": wt}
        if m not in eff and table.get(m) is None:
            item["computed"] = False
        out.append(item)
    return out


def _methods(entry: dict, values: bool = True, cite: Optional[_Cite] = None) -> list[dict]:
    if not values:
        return _intended_methods(entry)
    base = _d(entry.get("base"))
    table = _d(base.get("method_iv_table"))
    li = _d(base.get("leg_inputs"))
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
        item = {k: v for k, v in {"method": m, "weight": wt, "value": _num(val)}.items() if v is not None}
        leg_in = _d(li.get(w.get("value_key") or m) or li.get(m))
        if cite is not None and "value" in item:
            item.update(cite.model(*_metric_fields(leg_in.get("metric"))))
        if "value" in item:
            flag = _plausibility(item["value"], _spot(entry))
            if flag:
                item["plausibility_flag"] = flag
            band = _band_flag(leg_in, entry)
            if band:
                item["multiple_band_flag"] = band
        out.append(item)
    return out


def _spot(entry: dict, rv: Optional[dict] = None):
    rv = rv or {}
    return rv.get("price") if rv.get("price") is not None else _d(entry.get("pt_bridge")).get("spot")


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
    reg = _registry(data, key)
    cite = _Cite(reg)
    # F (owner, 2026-12-07): the full thesis. A name with no published value has its currency figures and
    # multiples redacted by formula (prod 09626.HK leaked "HK$92.73 on 9.87x" past the writer's prompt ban).
    thesis = _prose(dec.get("rationale") or dec.get("reasoning"))
    headline = _prose(dec.get("headline"))
    catalysts = _recap_catalysts(meta["run_id"])
    redacted = 0
    if hide:
        n = 0
        if thesis:
            thesis, n = _redact(thesis)
            redacted += n
        if headline:
            headline, n = _redact(headline)
            redacted += n
        red_risks = []
        for s in risks:
            s2, n = _redact(s)
            redacted += n
            red_risks.append(s2)
        risks = red_risks
        red_cat = []
        for s in catalysts:
            s2, n = _redact(s)
            redacted += n
            red_cat.append(s2)
        catalysts = red_cat
    claims, notes = (_thesis_check(thesis or "", _catalogue(key, dec, rv, entry, data, cite), rv)
                     if (thesis and not hide) else ([], []))
    change_view = [s for s in risks if re.match(r"(Upside|Downside) risk|The (rating|published rating)|At the report "
                                                r"price the Neutral band", s)]
    figure_sources = None if hide else {k: v for k, v in {
        "price_at_report": {"source": "market price at the report date"},
        "target_12m": cite.model("guidance", "financials", "street_consensus"),
        "intrinsic_value": cite.model("guidance", "financials", "street_consensus"),
        "total_return_12m_pct": cite.model("guidance", "financials", "street_consensus"),
        "consensus_target": cite.sourced("consensus_pt", fallback="consensus data")
        if (cons.get("consensus") or cons.get("median")) is not None else None,
    }.items() if v}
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
        "figure_sources": figure_sources,
        "headline": headline,
        "thesis": thesis,
        "values_redacted_note": (f"{redacted} currency value(s) and multiple(s) were redacted from the text: no value "
                                 f"is published for this report.") if redacted else None,
        "thesis_claims": claims or None,
        "consistency_notes": notes or None,
        "consistency_basis": ("Deterministic check of the thesis's per-share currency figures and valuation "
                              "percentages against the published values, legs and scenarios (within rounding); "
                              "business statistics and aggregates are not checked. The text is not rewritten.")
        if (thesis and not hide) else None,
        "catalysts": catalysts or None,
        "what_would_change_the_view": change_view or None,
        "profile": entry.get("profile") or data.get("profile_name"),
        "sector": data.get("sector"),
        "anchor_method": entry.get("anchor_method"),
        "valuation_methods": None if under_review else _methods(entry, values=not unrated, cite=cite),
        "scenarios": None if under_review else _scenarios(entry, data, key, values=not unrated, cite=cite,
                                                           redact=hide),
        "unpublished_note": ("No intrinsic value, target or method values are published for this report; the methods "
                             "and scenario assumptions are listed for context only.") if unrated else None,
        "consensus_target": _num(cons.get("consensus") or cons.get("median")),
        "key_risks": risks,
        "key_risks_note": risks_note,
        "data_limitations": [x for x in limitations if x][:6],
        "coverage_note": _text(_d(rv.get("coverage")).get("note"), 240),
        "filings_since_report": [{**f, **cite.sourced("filing_watch", fallback="filing watch")} for f in filings]
        or None,
        "news_events_since_report": news_events or None,
        "sources": _sources(data, key),
        "source_types": _source_types(reg),
        "sources_note":("Numbered as in the web report and PDF; a figure's sources: [n] refers to these. "
                         "\"model estimate\" marks a figure our model produced (input_sources lists what it was "
                         "built from).") if reg is not None else None,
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
    timing = _d(d.get("timing"))
    fy0_year = None
    if re.match(r"\d{4}-\d{2}-\d{2}", str(timing.get("fy0_end") or "")):
        fy0_year = int(str(timing["fy0_end"])[:4])          # FY ending 2025-12-31 is FY2025; year t is FY2025+t
    rows = []
    for i, r in enumerate(_l(d.get("projection_rows") or entry.get("projection_rows"))[:10]):
        if not isinstance(r, dict):
            continue
        # C (owner, 2026-12-07): the dated DCF's own row fields -- fiscal year, the share of the year still to count
        # (stub), the year's WACC, its mid-year discount factor and the present value.
        row = {"year": r.get("year_label"),
               "fiscal_year": f"FY{fy0_year + i + 1}E" if fy0_year else None,
               "revenue": _num(r.get("revenue")), "growth_pct": _pct(r.get("growth_pct")),
               "fcf_margin_pct": _pct(r.get("fcf_margin")), "fcf": _num(r.get("fcf")),
               "flow_fraction": _num(r.get("flow_fraction"), 4), "wacc_pct": _pct(r.get("wacc"), 2),
               "discount_factor": _num(r.get("discount_factor"), 4), "pv_fcf": _num(r.get("pv_fcf")),
               "below_fcf_floor": True if r.get("below_fcf_floor") else None}
        rows.append({k: v for k, v in row.items() if v is not None})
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
        "timing": {k: v for k, v in {"convention": timing.get("convention"), "fy0_end": timing.get("fy0_end"),
                                     "balance_sheet_date": timing.get("balance_sheet_date"),
                                     "valuation_date": timing.get("valuation_date"),
                                     "roll_forward_years": _num(timing.get("roll_forward_years"), 4),
                                     "terminal_mid_year": timing.get("tv_mid_year")}.items() if v is not None} or None,
        "terminal": _dcf_terminal(d, base, rows),
        "equity_bridge": _dcf_bridge(d, entry),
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


def _dcf_terminal(d: dict, base: dict, rows: list) -> Optional[dict]:
    """The terminal value's inputs as the engine used them (dcf_agent._project_dcf): the final year's WACC; under the
    value-driver formula RONIC = that WACC + the owner's moat spread, and reinvestment = g / RONIC."""
    tgr = _num(d.get("tgr") if d.get("tgr") is not None else base.get("tgr"), 6)
    wacc_t = next((r.get("wacc_pct") for r in reversed(rows) if r.get("wacc_pct") is not None), None)
    wacc_t = (wacc_t / 100.0) if wacc_t is not None else _num(d.get("wacc"), 6)
    if tgr is None and wacc_t is None:
        return None
    out = {"formula": d.get("terminal_formula"), "terminal_growth_pct": _pct(tgr, 2),
           "terminal_wacc_pct": _pct(wacc_t, 2), "pv_terminal_per_share": _num(d.get("pv_tv_per_share")),
           "terminal_value_share_pct": _share_pct(base.get("tv_pct")),
           "terminal_nopat_ratio": _num(d.get("terminal_nopat_ratio"), 4),
           "loss_of_exclusivity_multiplier": _num(d.get("terminal_loe_multiplier"), 4)
           if d.get("terminal_loe_multiplier") not in (None, 1, 1.0) else None}
    if d.get("terminal_formula") == "value_driver" and wacc_t is not None:
        ronic = wacc_t + float(d.get("terminal_ronic_spread") or 0.0)
        out.update({"ronic_pct": _pct(ronic, 2), "ronic_spread_pct": _pct(d.get("terminal_ronic_spread") or 0.0, 2),
                    "reinvestment_rate_pct": _pct((tgr / ronic) if (tgr is not None and ronic > 0) else None, 2),
                    "basis": "TV = NOPAT(T+1) x (1 - g / RONIC) / (WACC - g); RONIC = terminal WACC + moat spread"})
    return {k: v for k, v in out.items() if v is not None}


def _dcf_bridge(d: dict, entry: dict) -> Optional[dict]:
    """EV to equity as dcf_agent.build_equity_bridge applies it: equity = EV - net debt - minority interest -
    preferred + equity-accounted stakes; EV is the PV of the projected FCF plus the PV of the terminal value."""
    shares = _num(d.get("shares") or entry.get("shares_outstanding"), 6)
    pvf, pvt = _num(d.get("pv_fcf_per_share"), 6), _num(d.get("pv_tv_per_share"), 6)
    if not shares or pvf is None or pvt is None:
        return None
    nd = _num(d.get("net_debt") if d.get("net_debt") is not None else entry.get("net_debt"), 6) or 0.0
    mi = max(_num(d.get("minority_interest"), 6) or 0.0, 0.0)
    pf = max(_num(d.get("preferred_equity"), 6) or 0.0, 0.0)
    noa = max(_num(d.get("non_operating_assets"), 6) or 0.0, 0.0)
    ev = (pvf + pvt) * shares
    eq = ev - nd - mi - pf + noa
    return {"enterprise_value": _num(ev), "net_debt": _num(nd), "minority_interest": _num(mi),
            "preferred_equity": _num(pf), "equity_accounted_stakes": _num(noa), "equity_value": _num(eq),
            "shares": _num(shares), "value_per_share": _num(eq / shares),
            "basis": "equity = EV - net debt - minority interest - preferred + equity-accounted stakes; amounts in "
                     "the valuation currency, EV = (PV of FCF + PV of TV) per share x shares"}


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
        # survived -- under a rationale that says EV/Revenue anchors the cohort); the same list get_report gives.
        methods = _intended_methods(entry)
        out = {**head, "rating": rating if rating in ("Unrated", "Withheld") else "Unrated",
               "rating_reason": _text(reason or _d(entry.get("rating_state")).get("reason"), 300),
               "profile": entry.get("profile"), "anchor_method": entry.get("anchor_method"),
               "profile_rationale": _prose(entry.get("profile_rationale")),
               "price_at_report": _num(rv.get("price") if rv.get("price") is not None
                                       else _d(entry.get("pt_bridge")).get("spot")),
               "intended_methods": methods or None,
               "loss_maker": _loss_maker(entry, values=False),
               "scenarios": _scenarios(entry, data, key, values=False, redact=True) or None,
               "note": ("This report is unrated: no intrinsic value, target, method values or DCF are published "
                        "until the issue in rating_reason is resolved."),
               "disclaimer": DISCLAIMER}
        return {k: v for k, v in out.items() if v not in (None, [], {})}
    base = _d(entry.get("base"))
    li = _d(base.get("leg_inputs"))
    table = _d(base.get("method_iv_table"))
    cite = _Cite(_registry(data, key))
    weighted = []
    for w in _l(base.get("effective_weights")):
        if isinstance(w, dict):
            m = w.get("method")
            vk = w.get("value_key") or m
            if not _num(w.get("weight"), 3):                # zero weight: a cross-check, not a leg
                continue
            leg_in = _d(li.get(vk)) or _d(li.get(m))
            leg = _leg(m, leg_in, w.get("weight"), table.get(vk))
            if w.get("bucket"):
                leg["bucket"] = w.get("bucket")
            leg.update(cite.model(*_metric_fields(leg_in.get("metric"))))
            if leg_in.get("per_share_metric") is not None or leg_in.get("metric_value") is not None:
                leg["metric_sources"] = cite.sourced(*_metric_fields(leg_in.get("metric")),
                                                     fallback="financial data (no numbered source)")
            flag = _plausibility(leg.get("value"), _spot(entry, rv))
            if flag:
                leg["plausibility_flag"] = flag
            band = _band_flag(leg_in, entry)
            if band:
                leg["multiple_band_flag"] = band
            weighted.append(leg)
    used = {x.get("method") for x in weighted}
    # A method that does not apply to a loss-maker carries no value anywhere (no display-only figure).
    _na = {r.get("method") for r in _l(entry.get("methods_not_applicable")) if isinstance(r, dict)}
    # One valuation is shown once (analyst review 2026-12-09, CRWD): a profile leg that priced the same projection as a
    # weighted DCF leg, and a row the engine left off its cross-check list because it IS a weighted leg under another
    # name (core "DCF" beside "DCF (FCF+)", "Forward P/E" beside a forward-priced "P/E"), are not cross-checks.
    _na |= {r.get("method") for r in _l(base.get("duplicate_legs")) if isinstance(r, dict)}
    _xc = base.get("cross_check_methods")
    if isinstance(_xc, list):
        _na |= {m for m in table if m not in _xc and ("DCF" in str(m) or str(m).startswith("Forward "))}
    cross = [{"method": m, "value": _num(v), **cite.model(*_metric_fields(_d(li.get(m)).get("metric")))}
             for m, v in table.items()
             if m not in used and m not in _na and v is not None and not (m == "DCF" and "DCF (2-stage)" in used)]
    for c in cross:
        flag = _plausibility(c.get("value"), _spot(entry, rv))
        if flag:
            c["plausibility_flag"] = flag
        band = _band_flag(_d(li.get(c["method"])), entry)
        if band:
            c["multiple_band_flag"] = band
    flagged = [x["method"] for x in weighted + cross if x.get("plausibility_flag") or x.get("multiple_band_flag")]
    pt = _d(entry.get("pt_bridge"))
    cons = _d(entry.get("consensus_pt"))
    sotp = _sotp(entry)
    if sotp:
        sotp.update(cite.sourced("sotp", "sotp.discount", fallback=_Cite.MODEL))
    dcf = _dcf(entry) if _dcf_weighted(entry) else None
    if dcf:
        dcf.update(cite.model("guidance", "street_consensus", "financials", "filed.*"))
    model = cite.model("guidance", "financials", "street_consensus")
    out = {
        **head,
        "profile": entry.get("profile"),
        "anchor_method": entry.get("anchor_method"),
        "profile_rationale": _prose(entry.get("profile_rationale")),
        "figure_sources": {"intrinsic_value": model, "target_12m": model,
                           "price_at_report": {"source": "market price at the report date"},
                           **({"consensus_target": cite.sourced("consensus_pt", fallback="consensus data")}
                              if cons else {})},
        "intrinsic_value": _num(rv.get("intrinsic_value") if rv.get("intrinsic_value") is not None
                                else base.get("intrinsic_value")),
        "target_12m": _num(rv.get("target_12m") if rv.get("target_12m") is not None else dec.get("price_target")),
        "price_at_report": _num(rv.get("price") if rv.get("price") is not None else pt.get("spot")),
        "target_method": _text(entry.get("12m_pt_method"), 300),
        "capture": _num(pt.get("capture"), 3),
        "legs": weighted,
        "cross_checks": cross or None,
        "plausibility_note": (f"Flagged as implausible against the report price or the owner's multiple band: "
                              f"{', '.join(map(str, flagged))}. Flags report; the values are as published.")
        if flagged else None,
        "scenarios": _scenarios(entry, data, key, cite=cite),
        "dcf": dcf,
        "dcf_note": (None if (_dcf_weighted(entry) or (_dcf(entry) or {}).get("value_per_share") is None) else
                     "The DCF carries no weight in this valuation, so its figures are not published."),
        "loss_maker": _loss_maker(entry),
        "sotp": sotp,
        "consensus_target": {k: _num(v) for k, v in cons.items() if v is not None} or None,
        "disclaimer": DISCLAIMER,
    }
    return {k: v for k, v in out.items() if v not in (None, [], {})}


# ── get_model (owner, 2026-12-07, item B) ──────────────────────────────────
#
# The run's three-statement model as the web report and the workbook show it: read through get_run_result, so the
# on-read statement refresh (three_statement.refresh_payload_on_read) and any saved estimate override have already
# been applied; the stored run is never rewritten. Amounts are in MILLIONS of the STATEMENT currency (an HK name
# reports in RMB while it is priced in HKD: both are labelled). Expense and outflow lines are positive amounts.

#: (line, forecast getter, history field(s) in raw_financials, history sign)
def _fc(sec, key, sign=1.0):
    return lambda th, i: (sign * float(_l(_d(th.get(sec)).get(key))[i])
                          if i < len(_l(_d(th.get(sec)).get(key)))
                          and isinstance(_l(_d(th.get(sec)).get(key))[i], (int, float)) else None)


def _fc_sum(*getters):
    def g(th, i):
        vals = [f(th, i) for f in getters]
        return None if all(v is None for v in vals) else sum(v or 0.0 for v in vals)
    return g


_MODEL_LINES = (
    ("revenue", _fc("income", "revenue"), ("revenue",), 1.0),
    ("gross_profit", _fc("income", "gross_profit"), ("gross_profit",), 1.0),
    ("rnd", _fc("income", "rnd", -1.0), ("research_and_development",), 1.0),
    ("sga", _fc("income", "sga_other", -1.0), ("selling_general_admin",), 1.0),
    ("opex", _fc("income", "opex", -1.0), ("operating_expense",), 1.0),
    ("ebitda", _fc("income", "ebitda"), ("ebitda",), 1.0),
    ("da", _fc("income", "da", -1.0), ("depreciation_and_amortization",), 1.0),
    ("ebit", _fc("income", "ebit"), ("operating_income",), 1.0),
    ("interest_expense", _fc("income", "interest_expense", -1.0), ("interest_expense",), 1.0),
    ("interest_income", _fc("income", "interest_income"), ("interest_income",), 1.0),
    ("tax", _fc("income", "tax", -1.0), ("income_tax_expense",), 1.0),
    ("net_income", _fc("income", "net_income"), ("net_income",), 1.0),
    ("capex", _fc("cashflow", "capex", -1.0), ("capital_expenditure",), -1.0),
    ("delta_nwc", _fc("cashflow", "change_nwc", -1.0), ("change_in_working_capital",), -1.0),
    ("fcf_cfo_less_capex", _fc("cashflow", "fcf"), ("free_cash_flow",), 1.0),
    ("cash", _fc("balance", "cash"), ("cash_and_equivalents",), 1.0),
    ("debt", _fc_sum(_fc("balance", "short_term_debt"), _fc("balance", "long_term_debt")),
     ("short_term_debt", "long_term_debt"), 1.0),
    ("equity", _fc("balance", "equity"), ("shareholders_equity",), 1.0),
)
_LINE_NOTES = {
    "rnd": "research & development", "sga": "SG&A and other operating expense (operating expense less R&D)",
    "opex": "operating expense as reported (gross profit less EBIT)",
    "delta_nwc": "increase in net working capital (a cash outflow when positive)",
    "fcf_cfo_less_capex": "operating cash flow less capex (levered); FCFF is the separate fcff line",
    "fcff": "free cash flow to the firm the DCF discounts (EBIT x (1 - tax) + D&A - capex - change in NWC), "
            "forecast years only; no filed equivalent",
    "debt": "short-term + long-term debt", "shares": "shares outstanding, millions",
}
#: guidance_forecast row phase -> (source label, the steps that say why)
_PHASES = {"guided": ("guidance", (1, 4, 5)), "street consensus": ("street consensus", (4, 5)),
           "engine path": ("engine path (no guided or street figure for the year)", (4, 5)),
           "fade": ("archetype fade", (2, 7)), "steady": ("steady state (terminal)", (7,))}
_MILLION = 1e6


def _m(v, nd: int = 2) -> Optional[float]:
    f = _num(v, 9) if not isinstance(v, (int, float)) or abs(v) < 1e6 else float(v)
    return None if f is None else round(f / _MILLION, nd)


def _raw_years(data: dict, key: str) -> dict:
    raw = _d(data.get("raw_financials"))
    if isinstance(raw.get(key), dict) and not str(key).startswith("FY"):
        raw = raw[key]
    return {k: v for k, v in raw.items() if re.fullmatch(r"FY\d{4}", str(k)) and isinstance(v, dict)}


def _hist_value(row: dict, fields: tuple, sign: float):
    vals = [row.get(f) for f in fields]
    if all(not isinstance(v, (int, float)) or isinstance(v, bool) for v in vals):
        return None
    total = sum(float(v) for v in vals if isinstance(v, (int, float)) and not isinstance(v, bool))
    if fields == ("capital_expenditure",):
        return abs(total)                                   # an outflow, whichever sign the provider files it with
    return sign * total


def _vintage(src: str, *, fy0: Optional[str], guidance_as_of, price_as_of, report_date) -> Optional[str]:
    s = str(src or "").lower()
    if "guid" in s:
        return f"guidance as of {guidance_as_of}" if guidance_as_of else "guidance (date not recorded)"
    if "consensus" in s or "street" in s:
        return "street consensus at the report date"
    if any(w in s for w in ("history", "filing", "filed", "line items", "bank metrics", "regression", "latest year")):
        return f"filed years to {fy0}" if fy0 else "filed history"
    if "spot" in s:
        return f"price as of {price_as_of or report_date}"
    if "user override" in s:
        return "your saved estimate override"
    return f"report date {report_date}"


def _industrial_statements(th: dict, gf_rows: list, fx: float, hist: dict, with_history: bool) -> dict:
    labels = [str(x) for x in _l(th.get("fy_labels"))]
    n = len(labels)
    hist_cols = sorted(hist) if with_history else []
    lines: dict[str, list] = {}
    for name, getter, fields, sign in _MODEL_LINES:
        h = [_m(_hist_value(hist[y], fields, sign)) for y in hist_cols]
        f = [_m(getter(th, i)) for i in range(n)]
        if any(v is not None for v in h + f):
            lines[name] = h + f
    # FCFF: the forecast rows' unlevered FCF, which are in the valuation currency, back in the statement currency
    fcff = [(_m(float(r["ufcf"]) / fx) if isinstance(_d(r).get("ufcf"), (int, float)) else None) for r in gf_rows[:n]]
    if any(v is not None for v in fcff):
        lines["fcff"] = [None] * len(hist_cols) + fcff + [None] * (n - len(fcff))
    sh_h = [_m(hist[y].get("shares_outstanding"), 3) for y in hist_cols]
    sh_f = [_m(x, 3) if isinstance(x, (int, float)) else None for x in _l(_d(th.get("income")).get("shares"))[:n]]
    lines["shares"] = sh_h + sh_f + [None] * (n - len(sh_f))
    eps = [_num(x, 4) for x in _l(_d(th.get("income")).get("eps"))[:n]]
    if eps:
        lines["eps"] = [_num(hist[y].get("earnings_per_share"), 4) for y in hist_cols] + eps
    return {"columns": hist_cols + labels, "history_columns": len(hist_cols), "lines": lines}


def _bank_statements(th: dict) -> dict:
    labels = [str(x) for x in _l(th.get("fy_labels"))]
    lines = {}
    for k, vals in _d(th.get("rows")).items():
        if not isinstance(vals, list):
            continue
        big = any(isinstance(v, (int, float)) and abs(v) >= 1e6 for v in vals)
        lines[k] = [(_m(v) if big else _num(v, 4)) if isinstance(v, (int, float)) else None for v in vals]
    return {"columns": labels, "history_columns": 0, "lines": lines,
            "units_note": "lines with amounts of a million or more are in millions; rates and per-share figures as is"}


def _tie_out(th: dict) -> Optional[dict]:
    rec = _d(th.get("reconciliation"))
    if not rec:
        return None
    by_id: dict = {}
    for a in _l(rec.get("assertions")):
        if not isinstance(a, dict):
            continue
        g = by_id.setdefault(a.get("id"), {"id": a.get("id"), "name": a.get("name"), "years": [], "passed": 0,
                                           "max_abs_diff": 0.0})
        g["years"].append(a.get("year"))
        g["passed"] += 1 if a.get("ok") else 0
        d = _num(a.get("diff"), 6)
        if d is not None:
            g["max_abs_diff"] = max(g["max_abs_diff"], round(abs(d), 4))
    return {"ok": rec.get("ok"), "suite": rec.get("suite"),
            "failures": [{k: f.get(k) for k in ("id", "name", "year", "diff")} for f in _l(rec.get("failures"))],
            "assertions": [{**{k: v for k, v in g.items() if k != "years"}, "checked": len(g["years"])}
                           for g in by_id.values()],
            "diff_unit": "statement currency (not millions)"}


def _forecast_steps(gf: dict, fy0, cite: _Cite) -> Optional[dict]:
    if not gf:
        return None
    steps = [{"n": s.get("n"), "title": s.get("title"), "detail": _prose(s.get("detail"))}
             for s in _l(gf.get("steps")) if isinstance(s, dict)]
    years = []
    for r in _l(gf.get("rows")):
        if not isinstance(r, dict):
            continue
        phase = str(r.get("phase") or "")
        label, why = _PHASES.get(phase, (phase or None, ()))
        src = (cite.sourced("guidance", "guidance.citations", fallback="guidance (no numbered source)")
               if phase == "guided" else
               cite.sourced("street_consensus", fallback="street consensus (no numbered source)")
               if phase == "street consensus" else {"source": _Cite.MODEL})
        yr = r.get("year")
        years.append({k: v for k, v in {
            "fiscal_year": (f"FY{int(fy0) + int(yr)}E" if isinstance(fy0, int) and isinstance(yr, int) else f"FY+{yr}E"),
            "revenue_growth_pct": _pct(r.get("growth"), 2), "ebit_margin_pct": _pct(r.get("ebit_margin"), 2),
            "fcf_margin_pct": _pct(r.get("fcf_margin"), 2), "phase": phase or None, "basis": label,
            "why_steps": list(why) or None, **src}.items() if v is not None})
    term = _d(gf.get("terminal"))
    return {k: v for k, v in {
        "archetype": gf.get("archetype"), "archetype_name": gf.get("archetype_name"),
        "archetype_reason": _prose(gf.get("archetype_reason")),
        "horizon_years": gf.get("horizon_years"), "fade_years": gf.get("fade_years"),
        "street_years": gf.get("street_years"), "margin_source": gf.get("margin_source"),
        "years": years or None, "steps": steps or None,
        "invariants": [{k: i.get(k) for k in ("id", "name", "ok", "detail") if i.get(k) is not None}
                       for i in _l(gf.get("invariants")) if isinstance(i, dict)] or None,
        "flags": [_prose(f) for f in _l(gf.get("flags"))] or None,
        "terminal": {k: (_pct(v, 2) if k in ("tgr", "wacc", "roic_terminal", "reinvestment_rate") else _num(v))
                     for k, v in term.items() if v is not None} or None,
    }.items() if v is not None}


def get_model(user, ticker) -> dict:
    t = _validate_ticker(ticker)
    meta, payload = _load_report(t, user.id, user)
    key, dec, entry, data = _pick(payload, meta.get("ticker") or t)
    rv = _d(dec.get("research_view"))
    head = {"ticker": key, "report_date": _date(meta["run_at"]), "report_url": report_url(meta["run_id"])}
    if meta.get("resolved_note"):
        head["resolved_from"] = meta["resolved_note"]
    if rv.get("under_review") or _d(entry.get("rating_state")).get("code") == "owner_review_hold":
        return {**head, "under_review": True,
                "note": "The model is withheld while the report is under review.", "disclaimer": DISCLAIMER}
    if _is_unrated(entry, rv):
        return {**head, "rating": "Unrated",
                "note": ("This report is unrated: no valuation is published, and the forecast model that feeds it is "
                         "withheld with it. get_report gives the thesis and the intended methods."),
                "disclaimer": DISCLAIMER}
    th = _d(entry.get("three_statements"))
    if th.get("skipped") and _d(th.get("reconciliation")).get("failures"):
        # The engine's mandate: a failed tie-out withholds the statements; the trace is what is published.
        return {**head, "model_withheld": (_prose(th.get("skipped")) or "").rstrip("."),
                "tie_out": _tie_out(th),
                "note": "The statements failed their tie-out assertions, so they are withheld; the failures are listed.",
                "disclaimer": DISCLAIMER}
    if not th or th.get("skipped") or not (th.get("income") or th.get("rows")):
        why = (_prose(th.get("skipped")) or "").rstrip(".") if th.get("skipped") else \
            "this run carries no three-statement model"
        raise ToolError(f"The latest report on {key} has no financial model to show: {why}.")
    ctx = _d(entry.get("forecast_context"))
    gf = _d(entry.get("guidance_forecast"))
    cite = _Cite(_registry(data, key))
    fx = _num(th.get("fx_to_valuation") or ctx.get("fx_to_valuation"), 8) or 1.0
    stmt_ccy = entry.get("statement_currency") or entry.get("reported_currency")
    price_ccy = entry.get("trading_currency")
    val_ccy = _d(ctx.get("inputs")).get("valuation_currency") or price_ccy
    fy0 = _d(ctx.get("history")).get("fy0") or _d(th.get("opening")).get("fiscal_year")
    fy0 = int(fy0) if isinstance(fy0, (int, float)) else None
    bank = th.get("kind") in ("bank", "insurer")
    hist = {} if bank else _raw_years(data, key)
    statements = (_bank_statements(th) if bank else
                  _industrial_statements(th, _l(gf.get("rows")), fx, hist, with_history=True))
    if bank and fy0 is None and str(ctx.get("fiscal_year_1") or "").startswith("FY"):
        try:
            fy0 = int(str(ctx["fiscal_year_1"])[2:6]) - 1
        except ValueError:
            pass
    if bank and fy0 is not None:
        statements["columns"] = [f"FY{fy0 + i + 1}E" for i in range(len(statements["columns"]))]
    scen = {}
    for sc, sth in _d(entry.get("three_statements_scenarios")).items():
        sth = _d(sth)
        if not (sth.get("income") or sth.get("rows")) or sth.get("skipped"):
            continue
        s = (_bank_statements(sth) if bank else
             _industrial_statements(sth, _l(_d(_d(entry.get("guidance_forecast_scenarios")).get(sc)).get("rows")),
                                    fx, {}, with_history=False))
        if bank and fy0 is not None:
            s["columns"] = [f"FY{fy0 + i + 1}E" for i in range(len(s["columns"]))]
        scen[sc] = {**s, "tie_out": _tie_out(sth)}
    ge = _d(entry.get("guidance_estimates"))
    sa = _d(ctx.get("statement_assumptions")) or _d(th.get("assumptions"))
    opening_label = _d(th.get("opening")).get("fy_label") or (f"FY{fy0}" if fy0 else None)
    assumptions = []
    for k, a in sa.items():
        if str(k).startswith("_") or not isinstance(a, dict):
            continue
        v = a.get("value")
        item = {"line": k, "value": (_num(v, 4) if not isinstance(v, (int, float)) or abs(v) < 1e6 else _m(v)),
                "unit": "millions" if isinstance(v, (int, float)) and abs(v) >= 1e6 else None,
                "source": a.get("source"), "vintage": _vintage(a.get("source"), fy0=opening_label,
                                                               guidance_as_of=ge.get("as_of"),
                                                               price_as_of=rv.get("price_as_of"),
                                                               report_date=head["report_date"]),
                "needed_for": a.get("needed_for")}
        if isinstance(v, (str, bool)):
            item["value"] = v
        extra = {ek: (_m(ev) if isinstance(ev, (int, float)) and abs(ev) >= 1e6 else
                      _num(ev, 4) if isinstance(ev, (int, float)) else ev)
                 for ek, ev in a.items() if ek not in ("value", "source", "needed_for")
                 and isinstance(ev, (int, float, str, list)) and not isinstance(ev, bool)}
        if extra:
            item["detail"] = extra
        assumptions.append({kk: vv for kk, vv in item.items() if vv is not None})
    hist_src = cite.sourced("filed.*", "financials", "filed_facts", fallback="filed financial data (no numbered source)")
    # the model's own currency (sanity 2026-12-07): a bank / insurer model stored in the valuation currency is not in
    # the statement currency (00005.HK: HKD model, statements filed in USD)
    if th.get("currency") == "valuation":
        model_ccy, model_basis = (val_ccy or "the valuation currency"), "the valuation currency"
    else:
        model_ccy, model_basis = (stmt_ccy or "the statement currency"), "the statement currency"
    out = {
        **head,
        "currency": {
            "statement_currency": stmt_ccy, "price_currency": price_ccy, "valuation_currency": val_ccy,
            "statement_to_valuation_fx": fx, "model_currency": model_ccy if model_ccy[:4] != "the " else None,
            "note": (f"The model is in {model_ccy}, converted from the {stmt_ccy} filings; the share price and per-share values are in {price_ccy}."
                     if th.get("currency") == "valuation" and stmt_ccy and model_ccy != stmt_ccy else
                     f"Statements are in {stmt_ccy}; the share price and per-share values are in {price_ccy}."
                     if stmt_ccy and price_ccy and stmt_ccy != price_ccy else
                     f"Statements and price are both in {stmt_ccy or price_ccy}."),
        },
        "units": (f"millions of {model_ccy} ({model_basis}; shares in millions; EPS per share in {model_ccy}); "
                  "expense and outflow lines are positive amounts"),
        "kind": th.get("kind") or "industrial",
        "fiscal_years": {"last_filed": opening_label,
                         "history": statements["columns"][:statements["history_columns"]] or None,
                         "forecast": statements["columns"][statements["history_columns"]:]},
        "base": statements,
        "line_notes": None if bank else {k: v for k, v in _LINE_NOTES.items() if k in statements["lines"]},
        "history_sources": hist_src if statements["history_columns"] else None,
        "forecast_source": cite.model("guidance", "street_consensus", "financials", "filed.*"),
        "scenarios": scen or None,
        "scenarios_note": None if scen else "No bull / bear statements are stored on this run.",
        "tie_out": _tie_out(th),
        "statement_assumptions": assumptions or None,
        "guidance_forecast": _forecast_steps(gf, fy0, cite),
        "model_notes": [_prose(x) for x in _l(th.get("notes"))] or None,
        "refreshed_basis": th.get("refreshed_basis"),
        "note": ("As the web report shows it: rebuilt on read on the current statement basis, with any estimate "
                 "override you saved applied. Figures are as of the report date."),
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
    "get_model": lambda user, a: get_model(user, a.get("ticker")),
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
