"""Compare stored reports side by side (landing search, 2026-12-04).

A user types "NVDA vs AMD vs AVGO", "compare MOH UNH CVS", "China internet" or "peers of NVDA" in the landing search
and gets the latest stored report on each name side by side, with deterministic comparison insights. Nothing here
starts an analysis or spends a credit: every figure is read from a finished report (web_runs.full_result_json) the
caller may already open.

Pieces
  * parse_query     -- pure: raw text -> tickers (explicit list) or a peer set (market and/or sector words, "peers of X").
  * readable_index  -- the newest finished report per ticker the caller may read (system runs, user_id NULL, plus the
                       caller's own runs; signed out, system runs only), skipping the History hide list, from
                       web_runs columns only; the payload is never loaded for the index.
  * extract         -- pure: one stored payload -> the comparable fields, exactly as the report published them.
                       Cached per run in `compare_summaries` (a new table; no existing table is altered), keyed by
                       EXTRACT_VERSION so a change to the extractor re-reads old runs.
  * compare         -- rows for the requested tickers: review holds withdraw the rating and target on read (as the
                       report does), estimate overrides are applied on read (as get_run_result does), freshness and a
                       USD equivalent of the money fields for cross-listing comparison.
  * insights        -- pure: deterministic rules over the rows (cheapest vs intrinsic value, widest gap to consensus,
                       most aggressive growth vs what the price implies, rating changes, stale or mixed-date reports).
  * narrative       -- optional, on request only: one cheap LLM call over a facts block built from the rows; every
                       figure in the reply must already be in the facts block (numeric-leak guard) or the narrative is
                       withheld. Off unless COMPARE_NARRATIVE=on (owner, 2026-12-04).

No new valuation number is computed: upside, gap-to-consensus and the USD column are arithmetic on the stored
figures (the same arithmetic the coverage list uses for upside), never a new target or value.
"""
from __future__ import annotations

import hashlib
import json
import logging
import os
import re
import threading
import time
from collections import OrderedDict
from datetime import datetime
from decimal import Decimal, InvalidOperation
from typing import Callable, Optional

logger = logging.getLogger(__name__)

#: bump when extract() changes what it keeps; cached summaries of an older version are re-read.
EXTRACT_VERSION = 1
MAX_TICKERS = 8
HISTORY_DEPTH = 4
#: report age bands, in days (the coverage list marks a report amber once it is a week old).
FRESH_DAYS = 7
STALE_DAYS = 30
#: reports priced more than this many days apart are flagged as not like-for-like.
MIXED_DATES_DAYS = 14

NARRATIVE_MODEL = "deepseek-v4-flash"      # override: COMPARE_NARRATIVE_MODEL


# ── small helpers ──────────────────────────────────────────────────────────

def _g(row, key: str, idx: int):
    try:
        return row[key]
    except Exception:                                      # noqa: BLE001
        return row[idx]


def _num(v) -> Optional[float]:
    if isinstance(v, bool):
        return None
    try:
        f = float(v)
    except (TypeError, ValueError):
        return None
    return f if f == f and f not in (float("inf"), float("-inf")) else None


def _d(v) -> dict:
    return v if isinstance(v, dict) else {}


def _parse_ts(ts) -> Optional[datetime]:
    if not ts:
        return None
    s = str(ts).replace("Z", "").replace(" ", "T")[:26]
    try:
        return datetime.fromisoformat(s).replace(tzinfo=None)
    except ValueError:
        try:
            return datetime.fromisoformat(s[:19]).replace(tzinfo=None)
        except ValueError:
            return None


def _canon(t: str) -> str:
    t = str(t or "").strip().upper()
    if not t:
        return t
    try:
        from src.tools.ticker_canonical import canonical_ticker
        return (canonical_ticker(t) or t).upper()
    except Exception:                                      # noqa: BLE001
        return t


def listing_market(ticker: str) -> str:
    """Listing market from the symbol: US / HK / SG / CN / JP / KR."""
    t = (ticker or "").upper()
    if t.endswith(".HK"):
        return "HK"
    if t.endswith(".SI"):
        return "SG"
    if t.endswith(".SS") or t.endswith(".SZ"):
        return "CN"
    if t.endswith(".T"):
        return "JP"
    if t.endswith(".KS") or t.endswith(".KQ"):
        return "KR"
    return "US"


_MARKET_CCY = {"US": "USD", "HK": "HKD", "SG": "SGD", "CN": "CNY", "JP": "JPY", "KR": "KRW"}


# ── query grammar ──────────────────────────────────────────────────────────

#: market words -> region key. "CN" is the China region: HK and A-share listings, US-listed China names (covered
#: market "US-China") and any name whose profile says China.
MARKET_WORDS: dict[str, tuple[str, ...]] = {
    "US": ("us", "u.s.", "usa", "american", "america", "united states", "美国", "美股"),
    "HK": ("hk", "hong kong", "hongkong", "香港", "港股"),
    "SG": ("sg", "singapore", "singaporean", "新加坡"),
    "CN": ("china", "chinese", "中国", "中概", "中概股"),
    "JP": ("japan", "japanese", "日本"),
    "KR": ("korea", "korean", "south korea", "韩国"),
}

#: sector words -> (aliases typed, substrings matched against the report's sector / profile / industry).
SECTOR_WORDS: dict[str, tuple[tuple[str, ...], tuple[str, ...]]] = {
    "banks": (("bank", "banks", "banking", "lenders", "银行"), ("bank",)),
    "insurers": (("insurer", "insurers", "insurance", "保险"), ("insur",)),
    "internet": (("internet", "e-commerce", "ecommerce", "platform", "platforms", "互联网"),
                 ("internet", "platform", "e-commerce", "ecommerce", "marketplace", "hyperscaler")),
    "semiconductors": (("semis", "semi", "semiconductor", "semiconductors", "chip", "chips", "chipmakers", "半导体", "芯片"),
                       ("semi", "fabless", "foundry", "memory", "chip")),
    "software": (("software", "saas", "软件"), ("saas", "software")),
    "healthcare": (("healthcare", "health care", "health", "pharma", "pharmaceuticals", "biotech", "biopharma",
                    "drugmakers", "managed care", "医药", "医疗"),
                   ("pharma", "biotech", "health", "managed care", "drug", "cdmo", "life science")),
    "reits": (("reit", "reits", "real estate", "property", "properties", "房地产"), ("reit", "real estate", "property")),
    "telecom": (("telco", "telcos", "telecom", "telecoms", "电信"), ("telco", "telecom")),
    "energy": (("energy", "oil", "utilities", "utility", "power", "能源"), ("energy", "oil", "utilit", "power", "renewab")),
    "autos": (("auto", "autos", "automakers", "carmakers", "cars", "ev", "evs", "汽车"), ("auto", "vehicle")),
    "consumer": (("consumer", "retail", "retailers", "消费"), ("consumer", "retail")),
    "crypto": (("crypto", "bitcoin", "加密"), ("crypto", "btc", "digital asset")),
    "industrials": (("industrial", "industrials", "工业"), ("industrial",)),
    "financials": (("financials", "financial", "金融"),
                   ("financ", "bank", "insur", "exchange", "asset manag", "payment")),
    "tech": (("tech", "technology", "科技"), ("tech", "software", "semi", "internet", "saas", "platform")),
    # AI (owner, 2026-12-05: "China AI players" must read as a peer set). Matched on the industry words that are
    # specifically AI or its compute (AI / vision, AI infrastructure, neoclouds, hyperscalers, cloud, chips), plus the
    # named platforms in AI_THEME_LISTINGS -- a "China internet platform" profile alone does not make a name an AI
    # player (PDD, JD and Meituan share it with Alibaba, Tencent and Baidu).
    "ai": (("ai", "a.i.", "artificial intelligence", "genai", "gen ai", "人工智能", "大模型"),
           ("ai /", "ai infra", "artificial intelligence", "neocloud", "hyperscaler", "cloud computing",
            "semiconductor", "fabless", "foundry")),
}

#: Named AI players beyond the industry match (owner-editable, like CHINA_EXPOSURE_LISTINGS): platforms whose profile
#: is a general internet platform but which build and sell frontier models and AI cloud. Canonical tickers.
AI_THEME_LISTINGS: frozenset[str] = frozenset({
    "09988.HK", "BABA", "00700.HK", "TCEHY", "09888.HK", "BIDU",
})

_COMPARE_PREFIX = re.compile(r"^\s*(?:(?:compare|comparing|comp)\b|对比|比较)\s*[:：]?\s*", re.I)
_PEERS_OF = re.compile(r"^\s*(?:peers?|comps?|competitors?|rivals?)\s+(?:of|for|to)\s+(\S+)\s*$", re.I)
_X_PEERS = re.compile(r"^\s*(\S+)\s+(?:peers?|comps?|competitors?|rivals?|同业|同行)\s*$", re.I)
_EXPLICIT_SEP = re.compile(r"\s+(?:vs\.?|versus|v\.?|and|with|对|和)\s+|\s*[,，、&+/|;]\s*", re.I)
_TICKER_LIKE = re.compile(r"^[A-Za-z0-9]{1,6}(?:[.\-][A-Za-z0-9]{1,3})?$")
_STOP = {"the", "of", "in", "all", "my", "stocks", "stock", "names", "companies", "shares", "sector", "sectors",
         "listed", "listings", "reports", "report", "show", "me", "our", "covered", "coverage", "peers", "peer",
         "compare", "vs", "versus", "and", "big", "large", "top", "leading", "major", "giants", "players"}


def _find_words(text: str, aliases: tuple[str, ...]) -> list[str]:
    hits = []
    for a in aliases:
        if re.search(r"[一-鿿]", a):
            if a in text:
                hits.append(a)
        elif re.search(r"(?<![a-z0-9])" + re.escape(a) + r"(?![a-z0-9])", text):
            hits.append(a)
    return hits


def peer_terms(text: str) -> dict:
    """{markets: [...], sectors: [...], leftover: [...]} from free text."""
    low = " " + (text or "").lower() + " "
    markets, sectors, used = [], [], []
    for key, aliases in MARKET_WORDS.items():
        h = _find_words(low, aliases)
        if h:
            markets.append(key)
            used += h
    for key, (aliases, _m) in SECTOR_WORDS.items():
        h = _find_words(low, aliases)
        if h:
            sectors.append(key)
            used += h
    rest = low
    for u in sorted(used, key=len, reverse=True):
        rest = rest.replace(u, " ")
    leftover = [w for w in re.split(r"[\s,]+", rest) if w and w not in _STOP]
    # "us" is also a pronoun: "show us banks" should not read as a US filter when another market was named.
    if "US" in markets and len(markets) > 1 and not _find_words(low, ("usa", "u.s.", "american", "america", "united states", "美国", "美股")):
        markets.remove("US")
    return {"markets": markets, "sectors": sectors, "leftover": leftover}


def _resolve_part(part: str, known: dict[str, dict]) -> tuple[Optional[str], str]:
    """(ticker, how): how is 'report' (we have one), 'missing' (ticker-like, no report) or 'unresolved'."""
    p = part.strip().strip("'\"").strip()
    if not p:
        return None, "unresolved"
    try:
        from src.tools.ticker_canonical import ticker_match_forms
        forms = [f.upper() for f in (ticker_match_forms(p) or [])]
    except Exception:                                      # noqa: BLE001
        forms = []
    c = _canon(p)
    for f in [c, p.upper(), *forms]:
        if f in known:
            return f, "report"
    low = p.lower()
    if len(low) >= 3:
        exact = [t for t, e in known.items() if (e.get("name") or "").lower() == low]
        if len(exact) == 1:
            return exact[0], "report"
        pre = [t for t, e in known.items() if (e.get("name") or "").lower().startswith(low)]
        if len(pre) == 1:
            return pre[0], "report"
        # A covered name with no report yet ("Apple" before AAPL's first system report): missing under its ticker.
        try:
            from src.data.covered_universe import load as _load_uni
            uni = [e for e in _load_uni() if (e.get("name") or "").lower() == low
                   or (e.get("name") or "").lower().startswith(low)]
        except Exception:                                  # noqa: BLE001
            uni = []
        if len(uni) == 1:
            return uni[0]["ticker"], "missing"
    # Ticker-shaped: capitals as typed, a digit or a dot, or four letters or fewer ("snow"). "Apple" / "tesla" typed
    # as words are names we could not place, not tickers -- never offered as a run on a symbol that may not exist.
    if _TICKER_LIKE.match(p) and (p == p.upper() or len(p) <= 4 or re.search(r"[\d.]", p)):
        return c, "missing"
    return None, "unresolved"


def parse_query(text: str, known: dict[str, dict]) -> dict:
    """Read the landing search text.

    Returns {kind, tickers, missing, unresolved, peer}:
      kind = 'tickers'  an explicit list ("NVDA vs AMD", "compare MOH UNH CVS", "AAPL, MSFT")
             'peers_of' the peers of one name ("peers of NVDA", "NVDA peers")
             'peers'    a peer set by market and/or sector ("China internet", "Singapore banks")
             'none'     nothing comparable could be read
      tickers    -- resolved names we hold a report on, in the order typed (deduplicated)
      missing    -- ticker-like names we hold no report on (the page offers to run one; never auto-runs)
      unresolved -- words that are neither a ticker nor a known name
      peer       -- {markets, sectors, of} for the peer kinds
    `known` is {canonical ticker: {name, ...}} for the names the caller may read (readable_index).
    """
    raw = (text or "").strip()
    out = {"kind": "none", "tickers": [], "missing": [], "unresolved": [], "peer": None, "text": raw[:200]}
    if not raw:
        return out
    body = _COMPARE_PREFIX.sub("", raw).strip()

    m = _PEERS_OF.match(body) or _X_PEERS.match(body)
    if m:
        t, how = _resolve_part(m.group(1), known)
        if how == "report":
            out.update(kind="peers_of", tickers=[t], peer={"markets": [], "sectors": [], "of": t})
        elif how == "missing":
            out.update(kind="peers_of", missing=[t], peer={"markets": [], "sectors": [], "of": t})
        else:
            out["unresolved"] = [m.group(1)]
        return out

    explicit = bool(_EXPLICIT_SEP.search(" " + body + " ")) and len([p for p in _EXPLICIT_SEP.split(body) if p.strip()]) >= 2
    parts = [p for p in (_EXPLICIT_SEP.split(body) if explicit else re.split(r"\s+", body)) if p and p.strip()]

    resolved = [_resolve_part(p, known) for p in parts]
    n_hit = sum(1 for t, how in resolved if how in ("report", "missing"))
    terms = peer_terms(body)
    all_tickerish = n_hit == len(parts)
    if explicit or (len(parts) >= 2 and all_tickerish and not (terms["markets"] or terms["sectors"])):
        seen = set()
        for p, (t, how) in zip(parts, resolved):
            if how == "unresolved" or t in seen:
                if how == "unresolved":
                    out["unresolved"].append(p.strip())
                continue
            seen.add(t)
            (out["tickers"] if how == "report" else out["missing"]).append(t)
        if out["tickers"] or out["missing"]:
            out["kind"] = "tickers"
        return out

    if terms["markets"] or terms["sectors"]:
        out.update(kind="peers", peer={"markets": terms["markets"], "sectors": terms["sectors"], "of": None},
                   unresolved=terms["leftover"])
        return out

    if len(parts) == 1:
        t, how = resolved[0]
        if how == "report":
            out.update(kind="tickers", tickers=[t])
        elif how == "missing":
            out.update(kind="tickers", missing=[t])
        else:
            out["unresolved"] = [parts[0]]
    else:
        out["unresolved"] = parts
    return out


# ── classification (peer sets) ─────────────────────────────────────────────

#: China exposure for the "China" / "中国" peer word (owner, 2026-12-04). Mainland A and B shares (.SS / .SZ) always
#: count. Beyond those, ONLY the Hong Kong and US listings named here count: companies whose operations are mainly in
#: mainland China. A Hong Kong listing is not China exposure by itself -- HSBC (00005.HK), Standard Chartered
#: (02888.HK), AIA (01299.HK), HKEX (00388.HK), CK Hutchison (00001.HK), CLP, Hang Seng Bank, the HK property
#: landlords and similar HK / international names are deliberately absent. Canonical tickers (5-digit .HK, bare US).
#: Add a name here when the owner asks; docs/COMPARE_SEARCH.md lists the groups.
CHINA_EXPOSURE_LISTINGS: frozenset[str] = frozenset({
    # Internet, platforms, media
    "09988.HK", "BABA", "00700.HK", "TCEHY", "03690.HK", "09618.HK", "JD", "09888.HK", "BIDU", "09999.HK", "NTES",
    "PDD", "09961.HK", "TCOM", "01024.HK", "09626.HK", "BILI", "01698.HK", "TME", "02423.HK", "BEKE", "09898.HK",
    "WB", "00020.HK", "09698.HK", "GDS", "VNET", "IQ", "ATHM", "YMM", "TAL", "EDU", "09901.HK", "01797.HK",
    "FUTU", "02057.HK", "ZTO", "06618.HK", "00268.HK", "00772.HK",
    "03896.HK", "KC",                     # Kingsoft Cloud (added 2026-12-05 with the AI theme)
    # Hardware, autos, mobility
    "01810.HK", "01211.HK", "BYDDY", "09866.HK", "NIO", "09868.HK", "XPEV", "02015.HK", "LI", "02026.HK", "PONY",
    "00175.HK", "02238.HK", "02333.HK", "00992.HK", "00981.HK", "01347.HK", "02382.HK", "00285.HK", "09863.HK",
    "09660.HK",                           # Horizon Robotics (added 2026-12-05 with the AI theme)
    # Consumer
    "LKNCY", "02319.HK", "00291.HK", "06862.HK", "09633.HK", "02331.HK", "02020.HK", "YUMC", "09987.HK", "00168.HK",
    "06186.HK", "09992.HK", "00322.HK", "00151.HK", "02097.HK", "06690.HK",
    # Healthcare
    "02269.HK", "01177.HK", "01093.HK", "01801.HK", "06160.HK", "BGNE", "ONC", "02359.HK", "BZ",
    # Solar, energy, materials, utilities
    "JKS", "00968.HK", "03800.HK", "00857.HK", "00386.HK", "00883.HK", "01088.HK",
    "00902.HK", "00836.HK", "02688.HK", "01171.HK", "02899.HK", "02600.HK", "00916.HK", "03993.HK",
    # Property (mainland developers and managers)
    "00688.HK", "01109.HK", "02202.HK", "00960.HK", "01209.HK", "06098.HK", "00884.HK",
    # Banks, insurers, brokers (mainland)
    "00939.HK", "01398.HK", "03988.HK", "01288.HK", "03968.HK", "03328.HK", "00998.HK", "01988.HK", "06818.HK",
    "02318.HK", "02628.HK", "02601.HK", "01339.HK", "02328.HK", "06030.HK", "06837.HK", "03908.HK",
    # Telecoms, industrials, infrastructure (SOEs)
    "00941.HK", "00762.HK", "00728.HK", "01766.HK", "01800.HK", "00390.HK", "01186.HK", "00753.HK", "00670.HK",
    "01055.HK", "02039.HK", "01919.HK", "00144.HK",
})


def china_exposed(ticker: str) -> bool:
    """A mainland A/B share, or a listing named in CHINA_EXPOSURE_LISTINGS."""
    t = (ticker or "").upper()
    return listing_market(t) == "CN" or t in CHINA_EXPOSURE_LISTINGS

def classify(ticker: str, web_sector: Optional[str] = None, web_profile: Optional[str] = None,
             covered_market: Optional[str] = None) -> dict:
    """{market, region_cn, text} for peer matching, from cheap sources only: the listing suffix, the covered-universe
    market, web_runs.sector / profile_name and the static ticker lookup. Never loads a payload."""
    sector = web_sector or ""
    profile = web_profile or ""
    industry = ""
    try:
        from src.data import sector_profiles as sp
        hit = sp.TICKER_SECTOR_LOOKUP.get(ticker) or sp.SGX_TICKER_SECTOR_LOOKUP.get(ticker)
        if not hit and ticker.endswith(".HK"):
            hit = sp.TICKER_SECTOR_LOOKUP.get(ticker.lstrip("0")) or sp.TICKER_SECTOR_LOOKUP.get(ticker[1:])
        if hit:
            sector = sector or str(hit[0] or "")
            profile = profile or str(hit[1] or "")
            industry = str(hit[2] or "") if len(hit) > 2 else ""
    except Exception:                                      # noqa: BLE001
        pass
    mkt = listing_market(ticker)
    text = f"{sector} | {profile} | {industry}".lower()
    region_cn = china_exposed(ticker)          # the explicit list, never "every HK listing" (owner, 2026-12-04)
    if ticker.upper() in AI_THEME_LISTINGS:
        text += " | artificial intelligence"
    return {"market": mkt, "region_cn": region_cn, "text": text, "sector": sector or None,
            "profile": profile or None, "industry": industry or None}


def matches_peer(cls: dict, markets: list[str], sectors: list[str]) -> bool:
    if markets:
        ok = False
        for m in markets:
            if m == "CN" and cls["region_cn"]:
                ok = True
            elif m == cls["market"] and not (m == "US" and cls["region_cn"]):
                ok = True
        if not ok:
            return False
    if sectors:
        return any(any(s in cls["text"] for s in SECTOR_WORDS[k][1]) for k in sectors)
    return True


# ── the readable index (no payloads) ───────────────────────────────────────

def readable_index(user_id: Optional[int]) -> dict[str, dict]:
    """{canonical ticker: {ticker, run_id, run_at, owner, sector, profile, history: [{run_id, run_at}], name, market,
    currency, covered}} -- the newest finished report per ticker the caller may read: system runs (user_id NULL) and,
    for a signed-in caller, their own runs. Other users' runs are never read."""
    from src.data import db
    from app.backend.services.analysis_service import _ensure_web_runs_table
    _ensure_web_runs_table()
    sql = ("SELECT run_id, ticker, run_at, user_id, sector, profile_name FROM web_runs "
           "WHERE is_checkpoint = 0 AND full_result_json IS NOT NULL "
           "AND (model_name IS NULL OR model_name NOT LIKE ?) AND ")
    params: list = ["dd_%"]
    if user_id is None:
        sql += "user_id IS NULL "
    else:
        sql += "(user_id IS NULL OR user_id = ?) "
        params.append(user_id)
    # The History hide list (owner, 2026-12-04): it holds archive run ids, and a CLI run's web_runs row can carry the
    # same id as run_id, so both columns are checked. NULL archive ids need the explicit guard (NOT IN on NULL).
    sql += ("AND run_id NOT IN (SELECT run_id FROM history_hidden_runs) "
            "AND (archive_run_id IS NULL OR archive_run_id NOT IN (SELECT run_id FROM history_hidden_runs)) ")
    sql += "ORDER BY run_at DESC LIMIT 5000"
    rows = db.query(sql, params) or []
    try:
        from src.data.covered_universe import load as _load_uni
        uni = {e["ticker"]: e for e in _load_uni()}
    except Exception:                                      # noqa: BLE001
        uni = {}
    out: dict[str, dict] = {}
    for r in rows:
        t = _canon(_g(r, "ticker", 1))
        if not t:
            continue
        rec = {"run_id": str(_g(r, "run_id", 0)), "run_at": str(_g(r, "run_at", 2))}
        e = out.get(t)
        if e is None:
            cov = uni.get(t)
            out[t] = {"ticker": t, **rec, "own": _g(r, "user_id", 3) is not None,
                      "sector": _g(r, "sector", 4), "profile": _g(r, "profile_name", 5),
                      "name": cov["name"] if cov else None,
                      "market": cov["market"] if cov else listing_market(t),
                      "currency": cov["currency"] if cov else _MARKET_CCY.get(listing_market(t), "USD"),
                      "covered": bool(cov), "history": []}
        elif len(e["history"]) < HISTORY_DEPTH:
            e["history"].append(rec)
    return out


# ── extraction (pure) ──────────────────────────────────────────────────────

def _pick(payload: dict, ticker: str, key: str) -> dict:
    data = _d(payload.get("data"))
    m = _d(data.get(key))
    v = m.get(ticker)
    if not isinstance(v, dict) and len(m) == 1:
        v = next(iter(m.values()))
    return _d(v)


def _decision(payload: dict, ticker: str) -> dict:
    data = _d(payload.get("data"))
    decs = payload.get("decisions") or data.get("decisions") or {}
    dec = decs.get(ticker) if isinstance(decs, dict) else None
    if not isinstance(dec, dict) and isinstance(decs, dict) and len(decs) == 1:
        dec = next(iter(decs.values()))
    return _d(dec)


def _payload_ticker(payload: dict, ticker: str) -> str:
    """The key the payload files this ticker under (a stored run may hold a pre-canonical spelling)."""
    data = _d(payload.get("data"))
    for k in ("decisions",):
        m = payload.get(k) or data.get(k) or {}
        if isinstance(m, dict):
            if ticker in m:
                return ticker
            for kk in m:
                if _canon(kk) == ticker:
                    return kk
    pt = payload.get("ticker")
    return str(pt) if pt else ticker


def _pct(a: Optional[float], b: Optional[float]) -> Optional[float]:
    if a is None or b is None or b == 0:
        return None
    return round((a / b - 1) * 100, 1)


def extract(ticker: str, payload: dict) -> dict:
    """The comparable fields of one stored report, as published. Missing pieces are None, never guessed."""
    payload = payload if isinstance(payload, dict) else {}
    key = _payload_ticker(payload, ticker)
    data = _d(payload.get("data"))
    dec = _decision(payload, key)
    rv = _d(dec.get("research_view"))
    sa = _pick(payload, key, "scenario_analysis")
    dr = _pick(payload, key, "dcf_range")
    recon = _d(sa.get("reconciliation"))
    base = _d(dr.get("base"))
    peers = _pick(payload, key, "peer_comparison")
    subj = _d(peers.get(key)) or next((_d(v) for v in peers.values() if _d(v).get("is_subject")), {})

    action = str(dec.get("action") or "").upper() or None
    under_review = bool(rv.get("under_review"))
    price = _num(rv.get("price")) or _num(sa.get("current_price")) or _num(_d(dr.get("pt_bridge")).get("spot"))
    target = _num(rv.get("target_12m")) if rv else None
    if target is None and not under_review:
        target = _num(sa.get("12m_price_target")) or _num(dec.get("price_target"))
    iv = _num(rv.get("intrinsic_value")) or _num(recon.get("blended_iv"))
    up_t = _num(recon.get("upside_to_pt_pct"))
    if up_t is None:
        up_t = _num(sa.get("pt_upside_pct"))
    if up_t is None:
        up_t = _pct(target, price)
    up_iv = _num(recon.get("upside_to_iv_pct"))
    if up_iv is None:
        up_iv = _pct(iv, price)

    cat = _d(dr.get("consensus_at_run"))
    cpt = _d(dr.get("consensus_pt"))
    cons = _num(cat.get("target")) or _num(cpt.get("consensus"))
    cons_ccy = (cat.get("currency") or None)
    trading_ccy = (dr.get("trading_currency") or None)
    sc = _d(dr.get("street_consensus"))

    sc_targets = _d(sa.get("12m_targets_by_scenario")) or _d(dr.get("12m_targets"))
    scen = {}
    for s in ("bear", "base", "bull"):
        node = _d(sa.get(s))
        scen[s] = {"target_12m": _num(sc_targets.get(s)), "intrinsic_value": _num(_d(dr.get(s)).get("intrinsic_value")),
                   "probability": _num(node.get("probability"))}

    legs = []
    table = _d(base.get("method_iv_table"))
    for e in base.get("effective_weights") or []:
        if not isinstance(e, dict):
            continue
        k = e.get("value_key") or e.get("method")
        w = _num(e.get("weight"))
        if k and w and w > 0:
            legs.append({"method": str(e.get("method") or k), "weight": round(w, 4), "value": _num(table.get(k))})
    if not legs:
        for e in base.get("profile_weights") or []:
            if isinstance(e, dict) and e.get("name") and (_num(e.get("weight")) or 0) > 0:
                legs.append({"method": str(e["name"]), "weight": round(_num(e["weight"]), 4),
                             "value": _num(table.get(e["name"]))})

    rdcf = _d(dr.get("reverse_dcf"))
    ca = _d(dec.get("change_attribution"))
    prior = _d(ca.get("prior"))
    bm = _d(rv.get("benchmark"))
    risks = [str(r)[:300] for r in (dec.get("risks_to_rating") or []) if isinstance(r, str) and r.strip()][:3]

    return {
        "v": EXTRACT_VERSION,
        "name": subj.get("name") or None,
        "sector": data.get("sector") or None,
        "profile": dr.get("profile") or data.get("profile_name") or None,
        "industry": subj.get("industry") or None,
        "currency": (trading_ccy or "").upper() or None,
        "headline": (str(dec.get("headline"))[:300] if dec.get("headline") else None),
        "rating": rv.get("rating_label") or dec.get("rating_label") or (action.title() if action else None),
        "rating_code": rv.get("research_rating") or dec.get("research_rating") or action,
        "action": action,
        "under_review": under_review,
        "material_unreflected": bool(rv.get("material_unreflected")),
        "price": price,
        "price_as_of": rv.get("price_as_of") or None,
        "target_12m": target,
        "intrinsic_value": iv,
        "upside_to_target_pct": up_t,
        "upside_to_iv_pct": up_iv,
        "tsr_12m_pct": round(_num(rv.get("tsr_12m")) * 100, 1) if _num(rv.get("tsr_12m")) is not None else None,
        "excess_return_bps": _num(rv.get("excess_return_bps")),
        "benchmark": bm.get("name") or None,
        "benchmark_return_pct": round(_num(bm.get("expected_return")) * 100, 1) if _num(bm.get("expected_return")) is not None else None,
        "scenarios": scen,
        "consensus_target": cons,
        "consensus_currency": (str(cons_ccy).upper() if cons_ccy else None),
        "consensus_low": _num(cat.get("low")) or _num(cpt.get("low")),
        "consensus_high": _num(cat.get("high")) or _num(cpt.get("high")),
        "analyst_count": _num(sc.get("analyst_count_eps")),
        "cost_of_capital_pct": round(_num(dr.get("wacc")) * 100, 2) if _num(dr.get("wacc")) is not None else None,
        "growth_base_pct": round(_num(base.get("growth_rate")) * 100, 1) if _num(base.get("growth_rate")) is not None else None,
        "fcf_margin_pct": round(_num(base.get("fcf_margin_start")) * 100, 1) if _num(base.get("fcf_margin_start")) is not None else None,
        "terminal_growth_pct": round(_num(base.get("tgr")) * 100, 2) if _num(base.get("tgr")) is not None else None,
        "terminal_value_share_pct": round(_num(base.get("tv_pct")) * 100, 1) if _num(base.get("tv_pct")) is not None else None,
        "model_cagr10_pct": round(_num(rdcf.get("model_cagr10")) * 100, 1) if _num(rdcf.get("model_cagr10")) is not None else None,
        "implied_cagr10_pct": round(_num(rdcf.get("implied_cagr10")) * 100, 1) if (rdcf.get("solved") and _num(rdcf.get("implied_cagr10")) is not None) else None,
        "legs": legs,
        "multiples": {
            "pe": _num(subj.get("pe_ratio")), "ev_ebitda": _num(subj.get("ev_ebitda")),
            "ev_revenue": _num(subj.get("ev_revenue")), "pb": _num(subj.get("pb_ratio")),
            "fcf_yield_pct": round(_num(subj.get("fcf_yield")) * 100, 1) if _num(subj.get("fcf_yield")) is not None else None,
            "net_margin_pct": round(_num(subj.get("net_margin")) * 100, 1) if _num(subj.get("net_margin")) is not None else None,
            "market_cap_usd": _num(subj.get("market_cap_usd")),
        },
        "risks": risks,
        "change": {
            "rating_change": ca.get("rating_change") or None,
            "prior_rating": prior.get("rating") or None,
            "prior_target": _num(prior.get("target")),
            "prior_date": prior.get("date") or None,
        },
    }


# ── summary cache (new table; nothing existing is altered) ─────────────────

_READY: dict = {"key": None}
_DDL = ("CREATE TABLE IF NOT EXISTS compare_summaries (run_id TEXT PRIMARY KEY, ticker TEXT NOT NULL, "
        "version INTEGER NOT NULL, summary_json TEXT NOT NULL, created_at TEXT NOT NULL)")


def ensure_table() -> None:
    from src.data import db
    key = (db.is_postgres(), os.environ.get("DATABASE_URL", "") and "pg" or db.get_db_path())
    if _READY["key"] == key:
        return
    db.ensure_table(_DDL)
    _READY["key"] = key


def _load_payload(run_id: str) -> dict:
    from src.data import db
    row = db.query_one("SELECT full_result_json FROM web_runs WHERE run_id = ?", [run_id])
    try:
        return json.loads(_g(row, "full_result_json", 0) or "{}") if row else {}
    except (TypeError, ValueError):
        return {}


def _active_overrides(run_id: str) -> bool:
    try:
        from app.backend.services import estimate_override_service as eo
        return bool(eo.list_active(run_id))
    except Exception:                                      # noqa: BLE001
        return False


def summary_for(run_id: str, ticker: str) -> dict:
    """extract() of one stored run, cached by run id. A run with an active estimate override is re-read with the
    override applied (as the report shows it) and not cached."""
    from src.data import db
    if _active_overrides(run_id):
        payload = _load_payload(run_id)
        try:
            from app.backend.services import estimate_override_service as eo
            eo.apply_saved(run_id, payload)
        except Exception as exc:                           # noqa: BLE001
            logger.info("compare: override apply failed for %s: %s", run_id, exc)
        return extract(ticker, payload)
    ensure_table()
    row = db.query_one("SELECT version, summary_json FROM compare_summaries WHERE run_id = ?", [run_id])
    if row and int(_g(row, "version", 0) or 0) == EXTRACT_VERSION:
        try:
            return json.loads(_g(row, "summary_json", 1))
        except (TypeError, ValueError):
            pass
    s = extract(ticker, _load_payload(run_id))
    try:
        if row:
            db.execute("UPDATE compare_summaries SET version = ?, summary_json = ?, created_at = ? WHERE run_id = ?",
                       [EXTRACT_VERSION, json.dumps(s), datetime.now().isoformat(), run_id])
        else:
            db.execute("INSERT INTO compare_summaries (run_id, ticker, version, summary_json, created_at) "
                       "VALUES (?, ?, ?, ?, ?) ON CONFLICT (run_id) DO NOTHING",
                       [run_id, ticker, EXTRACT_VERSION, json.dumps(s), datetime.now().isoformat()])
    except Exception as exc:                               # noqa: BLE001
        logger.info("compare: summary cache write for %s failed: %s", run_id, exc)
    return s


# ── rows ───────────────────────────────────────────────────────────────────

def _held() -> dict[str, dict]:
    try:
        from app.backend.services import review_holds
        return {_canon(h["ticker"]): h for h in review_holds.list_active()}
    except Exception as exc:                               # noqa: BLE001
        logger.info("compare: review holds unreadable: %s", exc)
        return {}


def default_fx(ccy: str) -> dict:
    """{rate, fallback} converting one unit of ccy to USD; rate None when the pair cannot be resolved."""
    if not ccy or ccy == "USD":
        return {"rate": 1.0, "fallback": False}
    try:
        from src.tools.api import get_fx_rate_detail
        d = get_fx_rate_detail(ccy, "USD")
        r = _num(d.get("rate"))
        return {"rate": r if r and r > 0 else None, "fallback": bool(d.get("fallback"))}
    except Exception:                                      # noqa: BLE001
        return {"rate": None, "fallback": False}


def freshness(run_at: Optional[str], now: datetime) -> dict:
    at = _parse_ts(run_at)
    if at is None:
        return {"age_days": None, "band": "unknown"}
    age = max(0.0, (now - at).total_seconds() / 86400)
    band = "fresh" if age < FRESH_DAYS else ("aging" if age <= STALE_DAYS else "stale")
    return {"age_days": round(age, 1), "band": band}


_MONEY = ("price", "target_12m", "intrinsic_value", "consensus_target")

# The page's one rating vocabulary (app/frontend/src/lib/ratingVocab.ts): research ratings and older trade actions
# both read as Buy / Hold / Sell, so "Overweight" (new report) and "Buy" (old report) are the same opinion.
_PLAIN = {"OVERWEIGHT": "Buy", "NEUTRAL": "Hold", "UNDERWEIGHT": "Sell", "BUY": "Buy", "STRONG_BUY": "Buy",
          "HOLD": "Hold", "SELL": "Sell", "SHORT": "Sell", "COVER": "Hold"}


def plain_rating(label: Optional[str], code: Optional[str] = None, under_review: bool = False) -> Optional[str]:
    if under_review:
        return "Under review"
    for v in (code, label):
        k = re.sub(r"[\s\-]+", "_", str(v or "").strip().upper())
        if not k:
            continue
        if k.startswith("UNRATED"):
            return "Unrated"
        if k.startswith("UNDER_REVIEW"):
            return "Under review"
        if k in _PLAIN:
            return _PLAIN[k]
    return None


def build_row(idx: dict, summ: dict, hold: Optional[dict], fx: dict, now: datetime) -> dict:
    s = json.loads(json.dumps(summ))                       # never mutate the cached copy
    ccy = (s.get("currency") or idx.get("currency") or "USD").upper()
    if hold:
        # The report's own rule: an owner review hold withdraws the rating and target on read.
        s.update(rating="Under review", rating_code="UNRATED", under_review=True, target_12m=None,
                 upside_to_target_pct=None, intrinsic_value=None, upside_to_iv_pct=None)
        for v in s["scenarios"].values():
            v["target_12m"] = None
            v["intrinsic_value"] = None
    cons_same_ccy = s.get("consensus_currency") in (None, ccy)
    vs_cons = _pct(s.get("target_12m"), s.get("consensus_target")) if cons_same_ccy else None
    rate = fx.get("rate")
    usd = {k: (round(s[k] * rate, 4) if (rate and s.get(k) is not None and (k != "consensus_target" or cons_same_ccy)) else None)
           for k in _MONEY}
    return {
        "ticker": idx["ticker"],
        "name": s.get("name") or idx.get("name") or idx["ticker"],
        "market": idx.get("market"),
        "covered": idx.get("covered", False),
        "own_report": idx.get("own", False),
        "run_id": idx["run_id"],
        "run_at": idx["run_at"],
        "freshness": freshness(idx["run_at"], now),
        "currency": ccy,
        "fx_to_usd": rate,
        "fx_fallback": bool(fx.get("fallback")),
        "usd": usd,
        "target_vs_consensus_pct": vs_cons,
        **{k: v for k, v in s.items() if k not in ("v", "currency", "name")},
        "rating_plain": plain_rating(s.get("rating"), s.get("rating_code"), bool(s.get("under_review"))),
        "hold_reason": (hold or {}).get("reason"),
    }


def _history(idx: dict, summary_fn: Callable[[str, str], dict]) -> list[dict]:
    out = []
    for h in idx.get("history") or []:
        try:
            s = summary_fn(h["run_id"], idx["ticker"])
        except Exception as exc:                           # noqa: BLE001
            logger.info("compare: history read failed for %s: %s", h["run_id"], exc)
            continue
        out.append({"run_id": h["run_id"], "run_at": h["run_at"], "rating": s.get("rating"),
                    "rating_code": s.get("rating_code"),
                    "rating_plain": plain_rating(s.get("rating"), s.get("rating_code"), bool(s.get("under_review"))),
                    "target_12m": s.get("target_12m"), "price": s.get("price")})
    return out


def compare(text: Optional[str] = None, tickers: Optional[list[str]] = None, *, user_id: Optional[int] = None,
            now: Optional[datetime] = None, index: Optional[dict] = None,
            summary_fn: Optional[Callable[[str, str], dict]] = None,
            fx_fn: Optional[Callable[[str], dict]] = None, holds: Optional[dict] = None) -> dict:
    """The comparison for a search text or an explicit ticker list. Reads stored reports only."""
    now = now or datetime.now()
    index = readable_index(user_id) if index is None else index
    summary_fn = summary_fn or summary_for
    fx_fn = fx_fn or default_fx
    holds = _held() if holds is None else holds

    if tickers:
        q = parse_query(", ".join(tickers), index)
        q["kind"] = "tickers" if (q["tickers"] or q["missing"]) else "none"
    else:
        q = parse_query(text or "", index)

    picked: list[str] = list(q["tickers"])
    peer_label = None
    if q["kind"] in ("peers", "peers_of"):
        markets, sectors = (q["peer"] or {}).get("markets") or [], (q["peer"] or {}).get("sectors") or []
        anchor = (q["peer"] or {}).get("of")
        anchor_cls = None
        if anchor and anchor in index:
            a = index[anchor]
            anchor_cls = classify(anchor, a.get("sector"), a.get("profile"), a.get("market"))
        cands = []
        for t, e in index.items():
            if t == anchor:
                continue
            cls = classify(t, e.get("sector"), e.get("profile"), e.get("market"))
            if anchor_cls is not None:
                # Peers of X: the same profile when the static map names one, else the same broad sector.
                ap, cp = (anchor_cls.get("profile") or "").lower(), (cls.get("profile") or "").lower()
                same = (ap and ap == cp) or (not ap and (anchor_cls.get("sector") or "").lower() == (cls.get("sector") or "").lower() != "")
                if not same:
                    continue
            elif not matches_peer(cls, markets, sectors):
                continue
            cands.append((0 if e.get("covered") else 1, -(_parse_ts(e["run_at"]) or datetime.min).timestamp(), t))
        cands.sort()
        found = [c[2] for c in cands]
        q["peer_total"] = len(found) + (1 if anchor and anchor in index else 0)
        picked = ([anchor] if anchor and anchor in index else []) + found
        peer_label = {"markets": markets, "sectors": sectors, "of": anchor,
                      "profile": (anchor_cls or {}).get("profile") if anchor_cls else None}

    truncated = max(0, len(picked) - MAX_TICKERS)
    picked = picked[:MAX_TICKERS]

    fx_cache: dict[str, dict] = {}
    rows = []
    for t in picked:
        idx = index[t]
        try:
            summ = summary_fn(idx["run_id"], t)
        except Exception as exc:                           # noqa: BLE001
            logger.warning("compare: summary for %s (%s) failed: %s", t, idx["run_id"], exc)
            continue
        ccy = (summ.get("currency") or idx.get("currency") or "USD").upper()
        if ccy not in fx_cache:
            fx_cache[ccy] = fx_fn(ccy)
        row = build_row(idx, summ, holds.get(t), fx_cache[ccy], now)
        row["history"] = _history(idx, summary_fn)
        rows.append(row)

    missing = [{"ticker": t, "reason": "no_report"} for t in q["missing"]]
    return {
        "query": {"text": q.get("text"), "kind": q["kind"], "tickers": [r["ticker"] for r in rows],
                  "unresolved": q["unresolved"], "peer": peer_label, "truncated": truncated,
                  "peer_total": q.get("peer_total")},
        "rows": rows,
        "missing": missing,
        "insights": insights(rows, now=now),
        "generated_at": now.isoformat(timespec="seconds"),
        "limits": {"max_tickers": MAX_TICKERS, "fresh_days": FRESH_DAYS, "stale_days": STALE_DAYS},
        "narrative_enabled": narrative_enabled(),
    }


# ── insights (pure) ────────────────────────────────────────────────────────

def _rank(rows: list[dict], key: Callable[[dict], Optional[float]]) -> list[tuple[float, dict]]:
    vals = [(key(r), r) for r in rows]
    return sorted([(v, r) for v, r in vals if v is not None], key=lambda x: x[0], reverse=True)


def insights(rows: list[dict], now: Optional[datetime] = None) -> list[dict]:
    """Deterministic comparison notes. Each is {kind, tickers, values}; the page words them (i18n), the narrative
    reads them as facts. Rules need at least two rows with the figure, except the per-name flags."""
    out: list[dict] = []
    rated = [r for r in rows if not r.get("under_review")]

    iv = _rank(rated, lambda r: r.get("upside_to_iv_pct"))
    if len(iv) >= 2:
        (v1, r1), (vn, rn) = iv[0], iv[-1]
        out.append({"kind": "cheapest_vs_value", "tickers": [r1["ticker"], rn["ticker"]],
                    "values": {"top": v1, "bottom": vn, "spread_pp": round(v1 - vn, 1)}})

    up = _rank(rated, lambda r: r.get("upside_to_target_pct"))
    if len(up) >= 2 and up[0][1]["ticker"] != (iv[0][1]["ticker"] if iv else None):
        out.append({"kind": "top_target_upside", "tickers": [up[0][1]["ticker"], up[-1][1]["ticker"]],
                    "values": {"top": up[0][0], "bottom": up[-1][0]}})

    cons = sorted([(abs(r["target_vs_consensus_pct"]), r) for r in rated if r.get("target_vs_consensus_pct") is not None],
                  key=lambda x: x[0], reverse=True)
    if len(cons) >= 2 or (len(cons) == 1 and len(rows) >= 2):
        r = cons[0][1]
        out.append({"kind": "widest_consensus_gap", "tickers": [r["ticker"]],
                    "values": {"gap_pct": r["target_vs_consensus_pct"],
                               "direction": "above" if r["target_vs_consensus_pct"] > 0 else "below",
                               "ours": r.get("target_12m"), "consensus": r.get("consensus_target"),
                               "currency": r.get("currency")}})

    agg = _rank(rows, lambda r: (round(r["model_cagr10_pct"] - r["implied_cagr10_pct"], 1)
                                 if r.get("model_cagr10_pct") is not None and r.get("implied_cagr10_pct") is not None else None))
    if len(agg) >= 2:
        (v1, r1), (vn, rn) = agg[0], agg[-1]
        out.append({"kind": "growth_vs_implied", "tickers": [r1["ticker"], rn["ticker"]],
                    "values": {"top_gap_pp": v1, "top_model": r1["model_cagr10_pct"], "top_implied": r1["implied_cagr10_pct"],
                               "bottom_gap_pp": vn, "bottom_model": rn["model_cagr10_pct"], "bottom_implied": rn["implied_cagr10_pct"]}})

    rng = _rank(rated, lambda r: (round((r["scenarios"]["bull"]["target_12m"] - r["scenarios"]["bear"]["target_12m"])
                                        / r["price"] * 100, 1)
                                  if r.get("price") and r["scenarios"]["bull"]["target_12m"] is not None
                                  and r["scenarios"]["bear"]["target_12m"] is not None else None))
    if len(rng) >= 2:
        out.append({"kind": "widest_scenario_range", "tickers": [rng[0][1]["ticker"], rng[-1][1]["ticker"]],
                    "values": {"top": rng[0][0], "bottom": rng[-1][0]}})

    ke = _rank(rows, lambda r: r.get("cost_of_capital_pct"))
    if len(ke) >= 2 and ke[0][0] - ke[-1][0] >= 1.0:
        out.append({"kind": "cost_of_capital_spread", "tickers": [ke[0][1]["ticker"], ke[-1][1]["ticker"]],
                    "values": {"top": ke[0][0], "bottom": ke[-1][0]}})

    def _pr(r: dict) -> Optional[str]:
        return r.get("rating_plain") or plain_rating(r.get("rating"), r.get("rating_code"), bool(r.get("under_review"))) \
            or r.get("rating")

    by_rating: dict[str, list[str]] = {}
    for r in rows:
        if _pr(r):
            by_rating.setdefault(_pr(r), []).append(r["ticker"])
    if len(rows) >= 2 and len(by_rating) >= 2:
        out.append({"kind": "rating_split", "tickers": [t for v in by_rating.values() for t in v],
                    "values": {"groups": by_rating}})
    elif len(rows) >= 2 and len(by_rating) == 1:
        out.append({"kind": "rating_same", "tickers": [r["ticker"] for r in rows],
                    "values": {"rating": next(iter(by_rating))}})

    # A rating change compares Buy / Hold / Sell, so an old "Buy" report followed by a new "Overweight" is no change.
    for r in rows:
        cur = _pr(r)
        if not cur or r.get("under_review"):
            continue
        ch = r.get("change") or {}
        prior = plain_rating(ch.get("prior_rating")) or ch.get("prior_rating")
        prior_date = ch.get("prior_date")
        if not prior:
            hist = [h for h in (r.get("history") or []) if h.get("rating")]
            if hist:
                prior = hist[0].get("rating_plain") or plain_rating(hist[0].get("rating"), hist[0].get("rating_code")) \
                    or hist[0]["rating"]
                prior_date = str(hist[0].get("run_at") or "")[:10] or None
        if prior and prior != cur and prior not in ("Under review", "Unrated"):
            out.append({"kind": "rating_changed", "tickers": [r["ticker"]],
                        "values": {"from": prior, "to": cur, "prior_date": prior_date}})

    stale = [r for r in rows if r["freshness"]["band"] == "stale"]
    if stale:
        out.append({"kind": "stale_reports", "tickers": [r["ticker"] for r in stale],
                    "values": {"days": STALE_DAYS, "oldest_days": max(int(r["freshness"]["age_days"] or 0) for r in stale)}})
    dates = [d for d in (_parse_ts(r.get("run_at")) for r in rows) if d]
    if len(dates) >= 2:
        span = (max(dates) - min(dates)).days
        if span > MIXED_DATES_DAYS:
            out.append({"kind": "mixed_report_dates", "tickers": [r["ticker"] for r in rows],
                        "values": {"span_days": span}})
    held = [r["ticker"] for r in rows if r.get("under_review")]
    if held:
        out.append({"kind": "under_review", "tickers": held, "values": {}})
    ccys = sorted({r["currency"] for r in rows})
    if len(ccys) > 1:
        out.append({"kind": "mixed_currencies", "tickers": [r["ticker"] for r in rows],
                    "values": {"currencies": ccys, "fallback_fx": any(r.get("fx_fallback") for r in rows),
                               "unconverted": [r["ticker"] for r in rows if r.get("fx_to_usd") is None]}})
    return out


# ── optional narrative (LLM, guarded) ──────────────────────────────────────

def narrative_enabled() -> bool:
    """Off unless COMPARE_NARRATIVE is explicitly on (owner, 2026-12-04). The compare response carries the flag so
    the page hides the button."""
    return os.environ.get("COMPARE_NARRATIVE", "").strip().lower() in ("1", "on", "true", "yes")


def _fmt(v, nd: int = 1) -> str:
    if v is None:
        return "n/a"
    return f"{v:,.{nd}f}"


def facts_block(result: dict) -> str:
    """The only material the narrative may use: one line per report plus the insight lines."""
    lines = []
    for r in result.get("rows") or []:
        ccy = r.get("currency") or ""
        parts = [f"{r['ticker']} ({r.get('name')}), report dated {str(r.get('run_at') or '')[:10]}",
                 f"rating {r.get('rating_plain') or r.get('rating') or 'n/a'}"]
        if r.get("price") is not None:
            parts.append(f"price {ccy} {_fmt(r['price'], 2)}")
        if r.get("target_12m") is not None:
            parts.append(f"12-month target {ccy} {_fmt(r['target_12m'], 2)} ({_fmt(r.get('upside_to_target_pct'))}% upside)")
        if r.get("intrinsic_value") is not None:
            parts.append(f"intrinsic value {ccy} {_fmt(r['intrinsic_value'], 2)} ({_fmt(r.get('upside_to_iv_pct'))}% vs price)")
        if r.get("target_vs_consensus_pct") is not None:
            parts.append(f"target {_fmt(r['target_vs_consensus_pct'])}% vs consensus {ccy} {_fmt(r.get('consensus_target'), 2)}")
        if r.get("growth_base_pct") is not None:
            parts.append(f"base growth {_fmt(r['growth_base_pct'])}%")
        if r.get("model_cagr10_pct") is not None and r.get("implied_cagr10_pct") is not None:
            parts.append(f"model 10-year growth {_fmt(r['model_cagr10_pct'])}% vs {_fmt(r['implied_cagr10_pct'])}% implied by the price")
        if r.get("cost_of_capital_pct") is not None:
            parts.append(f"cost of capital {_fmt(r['cost_of_capital_pct'], 2)}%")
        if r.get("under_review"):
            parts.append("under review: no rating or target published")
        lines.append("; ".join(parts))
    for i in result.get("insights") or []:
        lines.append(f"insight {i['kind']}: tickers {', '.join(i['tickers'])}; "
                     + ", ".join(f"{k} {v}" for k, v in (i.get("values") or {}).items() if not isinstance(v, (dict, list))))
    return "\n".join(lines)


_NUM = re.compile(r"\d[\d,]*\.?\d*")


def _norm_num(tok: str) -> Optional[str]:
    t = tok.replace(",", "").rstrip(".")
    try:
        d = Decimal(t)
    except InvalidOperation:
        return None
    s = format(d.normalize(), "f")
    return s


def leaked_figures(source: str, text: str) -> set[str]:
    """Figures in `text` that `source` never contains (1.50 == 1.5; single digits are allowed: "two names", "3 of")."""
    have = {n for n in (_norm_num(t) for t in _NUM.findall(source or "")) if n is not None}
    out = set()
    for t in _NUM.findall(text or ""):
        n = _norm_num(t)
        if n is None or len(n.replace(".", "").replace("-", "")) <= 1:
            continue
        if n not in have:
            out.add(n)
    return out


_SYSTEM = (
    "You write a short comparison of equity research reports for an investor. Use ONLY the facts provided. "
    "Do not compute new numbers, do not round differently, do not add targets, prices, dates or forecasts that are "
    "not in the facts, and do not give advice. Copy every figure exactly as written in the facts. Two to four "
    "sentences, plain prose, no lists. Respond in JSON format: {\"narrative\": \"...\"}"
)

_N_CACHE: "OrderedDict[str, tuple[float, dict]]" = OrderedDict()
_N_LOCK = threading.Lock()
_N_TTL_S = 24 * 3600


def _default_narrator(system: str, user: str) -> Optional[str]:
    from pydantic import BaseModel

    class _Out(BaseModel):
        narrative: str = ""

    from src.llm.models import ModelProvider, get_model
    try:
        llm = get_model(os.environ.get("COMPARE_NARRATIVE_MODEL", NARRATIVE_MODEL), ModelProvider.DEEPSEEK, None)
    except Exception as exc:                               # noqa: BLE001
        logger.info("compare narrative: model unavailable (%s)", exc)
        return None
    if llm is None:
        return None
    msgs = [("system", system), ("human", user)]
    try:
        return llm.with_structured_output(_Out, method="json_mode").invoke(msgs).narrative
    except Exception as exc:                               # noqa: BLE001
        logger.info("compare narrative: structured output failed (%s); retrying raw", exc)
        raw = llm.invoke(msgs)
        text = raw.content if hasattr(raw, "content") else str(raw)
        s, e = text.find("{"), text.rfind("}")
        return json.loads(text[s:e + 1]).get("narrative") if s >= 0 and e > s else None


def narrative(result: dict, *, user_id: Optional[int] = None,
              narrator: Optional[Callable[[str, str], Optional[str]]] = None) -> dict:
    """{narrative, status, leaked?}. status: ok | disabled | too_few | unavailable | withheld (a figure not in the
    facts) | error. The page works without it."""
    if not narrative_enabled():
        return {"narrative": None, "status": "disabled"}
    if len(result.get("rows") or []) < 2:
        return {"narrative": None, "status": "too_few"}
    facts = facts_block(result)
    key = hashlib.sha256(f"v{EXTRACT_VERSION}|{facts}".encode("utf-8")).hexdigest()[:32]
    with _N_LOCK:
        hit = _N_CACHE.get(key)
        if hit and time.time() - hit[0] < _N_TTL_S:
            return dict(hit[1])
    user = f"FACTS (json-safe text):\n{facts}\n\nWrite the comparison. Respond in JSON format."
    call = narrator or _default_narrator
    try:
        if narrator is None:
            try:
                from src.llm import cost_meter
                with cost_meter.metered_run(f"compare_narrative:{key[:16]}", user_id=user_id,
                                            model_name=os.environ.get("COMPARE_NARRATIVE_MODEL", NARRATIVE_MODEL),
                                            run_type="compare_narrative"):
                    text = call(_SYSTEM, user)
            except ImportError:
                text = call(_SYSTEM, user)
        else:
            text = call(_SYSTEM, user)
    except Exception as exc:                               # noqa: BLE001
        logger.warning("compare narrative failed: %s", exc)
        return {"narrative": None, "status": "error"}
    if not text or not str(text).strip():
        return {"narrative": None, "status": "unavailable"}
    text = str(text).strip()[:1500]
    leaked = leaked_figures(facts, text)
    out = ({"narrative": None, "status": "withheld", "leaked": sorted(leaked)} if leaked
           else {"narrative": text, "status": "ok"})
    with _N_LOCK:
        _N_CACHE[key] = (time.time(), dict(out))
        while len(_N_CACHE) > 500:
            _N_CACHE.popitem(last=False)
    return out


def universe(user_id: Optional[int]) -> list[dict]:
    """The names the caller can compare (newest readable report per ticker), for the search autocomplete."""
    idx = readable_index(user_id)
    rows = []
    for t, e in idx.items():
        cls = classify(t, e.get("sector"), e.get("profile"), e.get("market"))
        rows.append({"ticker": t, "name": e.get("name"), "market": e.get("market"), "currency": e.get("currency"),
                     "run_id": e["run_id"], "run_at": e["run_at"], "covered": e.get("covered", False),
                     "sector": cls.get("sector"), "profile": cls.get("profile")})
    rows.sort(key=lambda r: (0 if r["covered"] else 1, r["ticker"]))
    return rows
