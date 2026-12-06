"""Describe a screen (P1-7, owner 2026-12-03): the screener read from plain English.

The user types plain English on the screener ("profitable HK tech under 15x earnings with net
cash") and gets the screener's own filters back, as chips they can edit. Saved screens keep the
query and the filters so a screen can be re-run.

Pieces
------
* FIELDS -- the field catalogue. The ONLY fields a parse may return; the LLM is shown it verbatim
  and every filter it returns is validated against it here (unknown field dropped, operator
  checked, value converted to the field's unit, clamped to the field's range).
* parse_rules -- a deterministic fast path for the common phrasings. When it consumes the whole
  query no model is called.
* parse_query -- rules, then one deepseek-v4-flash json_mode call for anything the rules could not
  read, cached by normalized query, metered (cost_meter, run_type "screener_parse").
* metrics_for -- the per-ticker values the metric filters test, read from the screener's own
  knowledge-graph TTM cache (kg_ticker_metrics) and converted to catalogue units.
* saved screens -- table saved_screens, created lazily; CRUD scoped to the owner.

Units (one convention, used by the catalogue, the parser, the metric map and the frontend):
  pct   -> percent numbers (30 = 30%); stored metrics are fractions and are x100 in metrics_for
  x     -> a multiple (15 = 15x)
  usd   -> absolute US dollars (10e9 = $10bn); HK$/S$/¥/₩ amounts are converted at live FX
  score -> 0-100 (VGPM grades and the composite)
"""
from __future__ import annotations

import hashlib
import json
import logging
import os
import re
import threading
import time
import uuid
from collections import OrderedDict, deque
from datetime import datetime, timezone
from typing import Any, Callable, Optional

from pydantic import BaseModel, Field

logger = logging.getLogger(__name__)

PARSE_MODEL_NAME = "deepseek-v4-flash"      # override: SCREENER_PARSE_MODEL env
#: Bump when FIELDS or the rules change what a query parses to; it is part of the cache key.
CATALOGUE_VERSION = 6   # v6: ALL markets view, market lists (Asian, "Japanese and Korean"); v5: vague terms (low valuation, growth, quality, momentum) read by rules; v4: themes (China tech, e-commerce), biopharma = biotech + pharma, NASDAQ/NYSE exchange filter; v2 2026-12-06: S-REITs, REIT sub-types, property developers, below book, negation guard; v3: JP + KR markets, yen/won amounts, "high dividend"

MAX_QUERY_CHARS = 300

# ── field catalogue ────────────────────────────────────────────────────────

#: FMP's sector names -- the same 11 in every market (ScreenerPage FMP_SECTOR_ORDER).
SECTORS = [
    "Technology", "Financial Services", "Healthcare", "Consumer Cyclical", "Consumer Defensive",
    "Industrials", "Communication Services", "Energy", "Basic Materials", "Real Estate", "Utilities",
]
MARKETS = ["US", "HK", "SG", "JP", "KR"]
#: "ALL" is the screener's merged view of every market (owner, 2026-12-06); a list of markets narrows it.
MARKET_VALUES = MARKETS + ["ALL"]
ASIA_MARKETS = ["HK", "SG", "JP", "KR"]
SORTS = ["composite", "valuation", "growth", "profitability", "momentum", "marketCap", "price", "change"]
#: Examples shown to the model; the filter is a case-insensitive substring of FMP's industry name.
INDUSTRY_EXAMPLES = [
    "Semiconductors", "Software - Application", "Software - Infrastructure", "Banks - Regional",
    "Banks - Diversified", "Insurance - Life", "Biotechnology", "Drug Manufacturers - General",
    "REIT - Retail", "Oil & Gas Integrated", "Auto - Manufacturers", "Internet Content & Information",
    "Telecommunications Services", "Airlines, Airports & Air Services", "Gambling, Resorts & Casinos",
]

NUM_OPS = ("gt", "gte", "lt", "lte", "between")

#: Online marketplaces / e-commerce platforms by name (owner, 2026-12-06). FMP files Alibaba, JD and Meituan under
#: "Specialty Retail" (with ordinary retailers) and Amazon likewise, so no industry label finds them: a named list.
ECOMMERCE_PLATFORMS = frozenset({
    "09988.HK", "09618.HK", "03690.HK",                                   # Alibaba, JD, Meituan (HK lines)
    "BABA", "JD", "PDD", "VIPS",                                          # Chinese platforms, US lines
    "AMZN", "EBAY", "ETSY", "CHWY", "W", "MELI", "SE", "CPNG",
})
#: Themes a screener row is tagged with (row_themes); one filter that spans sectors (owner, 2026-12-06).
THEMES: dict[str, dict] = {
    "china_tech": {"label": "China tech incl. internet platforms",
                   "help": "HK listings: Technology sector, internet content and gaming, plus the e-commerce "
                           "platforms (Alibaba, JD, Meituan)"},
    "ecommerce": {"label": "E-commerce platforms",
                  "help": "named list: Alibaba, JD, Meituan, PDD, Vipshop, Amazon, eBay, Etsy, Chewy, Wayfair, "
                          "MercadoLibre, Sea, Coupang"},
}
_CHINA_TECH_INDUSTRIES = ("internet content", "electronic gaming", "internet retail")


def row_themes(row: dict) -> list[str]:
    """The THEMES a screener row belongs to (tag_themes writes them on every response row)."""
    sym = str(row.get("symbol") or "").upper()
    ind = str(row.get("industry") or "").lower()
    out = []
    if sym.endswith(".HK") and (row.get("sector") == "Technology" or sym in ECOMMERCE_PLATFORMS
                                or any(k in ind for k in _CHINA_TECH_INDUSTRIES)):
        out.append("china_tech")
    if sym in ECOMMERCE_PLATFORMS or "internet retail" in ind:
        out.append("ecommerce")
    return out


def tag_themes(result: dict) -> dict:
    """Write `themes` on every row of a screener response, in place. Never raises."""
    try:
        for item in (result or {}).get("items") or []:
            item["themes"] = row_themes(item)
    except Exception as exc:  # noqa: BLE001
        logger.warning("screener theme tagging failed: %s", exc)
    return result

#: source: "row" = a value on the screener row itself; "metrics" = from metrics_for (TTM cache).
#: positive_only: a multiple is only meaningful when positive (a loss-maker's P/E is not "under 15x").
FIELDS: dict[str, dict] = {
    "market": {"kind": "enum", "label": "Market", "ops": ["eq", "in"], "values": MARKET_VALUES, "source": "control",
               "help": "ALL = every market merged; 'in' takes a list of markets"},
    "sector": {"kind": "enum", "label": "Sector", "ops": ["eq", "in"], "values": SECTORS + ["Other"],
               "source": "row"},
    "industry": {"kind": "text", "label": "Industry", "ops": ["contains", "in"], "source": "row",
                 "help": "substring of the FMP industry name; 'in' takes a list and matches any of them"},
    "theme": {"kind": "enum", "label": "Theme", "ops": ["eq"], "values": list(THEMES), "source": "row",
              "help": "; ".join(f"{k}: {v['help']}" for k, v in THEMES.items())},
    "exchange": {"kind": "enum", "label": "Exchange", "ops": ["eq", "in"], "values": ["NASDAQ", "NYSE", "AMEX"],
                 "source": "row", "help": "US listings only"},
    "sort": {"kind": "enum", "label": "Sort", "ops": ["eq"], "values": SORTS, "source": "control"},
    "market_cap_usd": {"kind": "number", "label": "Market cap", "unit": "usd", "min": 0, "max": 5e13,
                       "source": "row", "help": "US dollars; HK/SG/JP/KR caps converted at live FX"},
    # VGPM grades (0-100, peer-relative within the market) -- on every row
    "composite": {"kind": "number", "label": "Overall score", "unit": "score", "min": 0, "max": 100, "source": "row"},
    "score_valuation": {"kind": "number", "label": "Valuation score", "unit": "score", "min": 0, "max": 100, "source": "row"},
    "score_growth": {"kind": "number", "label": "Growth score", "unit": "score", "min": 0, "max": 100, "source": "row"},
    "score_profitability": {"kind": "number", "label": "Profitability score", "unit": "score", "min": 0, "max": 100, "source": "row"},
    "score_momentum": {"kind": "number", "label": "Momentum score", "unit": "score", "min": 0, "max": 100, "source": "row"},
    "beta": {"kind": "number", "label": "Beta", "unit": "ratio", "min": -5, "max": 10, "source": "row"},
    "change_pct": {"kind": "number", "label": "Day change", "unit": "pct", "min": -100, "max": 1000, "source": "row"},
    # Valuation (TTM unless stated)
    "pe": {"kind": "number", "label": "P/E", "unit": "x", "min": 0, "max": 1000, "positive_only": True, "source": "metrics"},
    "fwd_pe": {"kind": "number", "label": "Forward P/E", "unit": "x", "min": 0, "max": 1000, "positive_only": True, "source": "metrics"},
    "pb": {"kind": "number", "label": "P/B", "unit": "x", "min": 0, "max": 200, "positive_only": True, "source": "metrics"},
    "ev_ebitda": {"kind": "number", "label": "EV/EBITDA", "unit": "x", "min": 0, "max": 500, "positive_only": True, "source": "metrics"},
    "ev_sales": {"kind": "number", "label": "EV/Sales", "unit": "x", "min": 0, "max": 200, "positive_only": True, "source": "metrics"},
    "peg": {"kind": "number", "label": "PEG", "unit": "x", "min": 0, "max": 50, "positive_only": True, "source": "metrics"},
    "div_yield": {"kind": "number", "label": "Dividend yield", "unit": "pct", "min": 0, "max": 50, "source": "metrics"},
    "fcf_yield": {"kind": "number", "label": "FCF yield", "unit": "pct", "min": -100, "max": 100, "source": "metrics"},
    # Growth (latest fiscal year vs prior unless stated)
    "rev_growth": {"kind": "number", "label": "Revenue growth", "unit": "pct", "min": -100, "max": 1000, "source": "metrics"},
    "rev_cagr_3y": {"kind": "number", "label": "Revenue CAGR (3y)", "unit": "pct", "min": -100, "max": 1000, "source": "metrics"},
    "eps_growth": {"kind": "number", "label": "EPS growth", "unit": "pct", "min": -1000, "max": 10000, "source": "metrics"},
    "fwd_rev_growth": {"kind": "number", "label": "Forward revenue growth", "unit": "pct", "min": -100, "max": 1000, "source": "metrics"},
    "fwd_eps_growth": {"kind": "number", "label": "Forward EPS growth", "unit": "pct", "min": -1000, "max": 10000, "source": "metrics"},
    # Profitability
    "net_margin": {"kind": "number", "label": "Net margin", "unit": "pct", "min": -1000, "max": 100, "source": "metrics"},
    "gross_margin": {"kind": "number", "label": "Gross margin", "unit": "pct", "min": -1000, "max": 100, "source": "metrics"},
    "roe": {"kind": "number", "label": "ROE", "unit": "pct", "min": -1000, "max": 1000, "source": "metrics"},
    "roic": {"kind": "number", "label": "ROIC", "unit": "pct", "min": -1000, "max": 1000, "source": "metrics"},
    # Balance sheet
    "net_cash_pct_mcap": {"kind": "number", "label": "Net cash / market cap", "unit": "pct", "min": -1000, "max": 100,
                          "source": "metrics", "help": "net cash as % of market cap; > 0 means net cash, < 0 net debt"},
    # Momentum (price return, %)
    "price_1y": {"kind": "number", "label": "1-year return", "unit": "pct", "min": -100, "max": 10000, "source": "metrics"},
    "price_6m": {"kind": "number", "label": "6-month return", "unit": "pct", "min": -100, "max": 10000, "source": "metrics"},
    "price_3m": {"kind": "number", "label": "3-month return", "unit": "pct", "min": -100, "max": 10000, "source": "metrics"},
    # Equitable's 100-question checklist (hq_watchlist): share of answered questions that pass.
    "hq_score": {"kind": "number", "label": "100-question score", "unit": "pct", "min": 0, "max": 100,
                 "source": "metrics", "help": "share of the 100-question checklist answered yes; only names in its cohort"},
    "hq_quant": {"kind": "number", "label": "100-question quantitative", "unit": "pct", "min": 0, "max": 100,
                 "source": "metrics"},
    "hq_qual": {"kind": "number", "label": "100-question qualitative", "unit": "pct", "min": 0, "max": 100,
                "source": "metrics"},
}

for _f_def in FIELDS.values():
    if _f_def["kind"] == "number":
        _f_def.setdefault("ops", list(NUM_OPS))

#: Raw kg_ticker_metrics key ->(catalogue field, multiplier to catalogue unit).
_METRIC_SOURCES: dict[str, tuple[str, float]] = {
    "pe": ("pe", 1.0), "fwd_pe": ("fwd_pe", 1.0), "pb": ("pb", 1.0), "ev_ebitda": ("ev_ebitda", 1.0),
    "ev_sales": ("ev_sales", 1.0), "peg": ("peg", 1.0),
    "rev_growth": ("rev_growth", 100.0), "rev_cagr_3y": ("rev_cagr_3y", 100.0), "eps_growth": ("eps_growth", 100.0),
    "fwd_rev_growth": ("fwd_rev_growth", 100.0), "fwd_eps_growth": ("fwd_eps_growth", 100.0),
    "net_margin": ("net_margin", 100.0), "gross_margin": ("gross_margin", 100.0), "roe": ("roe", 100.0),
    "roic": ("roic", 100.0), "net_cash_to_mcap": ("net_cash_pct_mcap", 100.0),
    "div_yield": ("div_yield", 100.0), "fcf_yield": ("fcf_yield", 100.0),
    # FMP stock-price-change already returns percent numbers.
    "price_1y": ("price_1y", 1.0), "price_6m": ("price_6m", 1.0), "price_3m": ("price_3m", 1.0),
}
#: The multiplier above assumes the screener_service.METRIC_UNITS_VERSION 2 contract. Units are
#: never guessed from a value's size (a 0.5% yield stored as 0.005 must not read as 50%):
#:   * version 2 rows (stamped "metric_units": 2) -> every field as above.
#:   * version 1 rows (_fetch_ticker_metrics before the stamp; recognised by last_earnings_date,
#:     which that writer always set) -> the same, EXCEPT fcf_yield: v1 stored a ratio when FMP sent
#:     freeCashFlowYieldTTM and a percent when it fell back to 1/P_FCF, and the row does not say
#:     which, so it is missing until the next refresh rewrites the row.
#:   * anything else (the legacy HK/SG fetchers, which mix units and guess by magnitude) -> only the
#:     unit-free multiples are used.
_V1_UNKNOWN = frozenset({"fcf_yield"})
_MULTIPLES = frozenset({"pe", "fwd_pe", "pb", "ev_ebitda", "ev_sales", "peg"})


def _units_version(raw: dict) -> int:
    try:
        v = int(raw.get("metric_units") or 0)
    except (TypeError, ValueError):
        v = 0
    if v:
        return v
    return 1 if "last_earnings_date" in raw else 0


def metric_field_keys() -> list[str]:
    return [k for k, f in FIELDS.items() if f.get("source") == "metrics"]


def catalogue_for_prompt() -> list[dict]:
    """The catalogue as the model sees it: name, label, kind, unit, ops, range, allowed values."""
    out = []
    for name, f in FIELDS.items():
        row = {"field": name, "label": f["label"], "kind": f["kind"], "ops": f["ops"]}
        for k in ("unit", "min", "max", "values", "help"):
            if k in f:
                row[k] = f[k]
        if name == "industry":
            row["examples"] = INDUSTRY_EXAMPLES
        out.append(row)
    return out


def public_catalogue() -> dict:
    return {"version": CATALOGUE_VERSION, "fields": catalogue_for_prompt()}


# ── value parsing / validation ─────────────────────────────────────────────

_MAG = {"k": 1e3, "thousand": 1e3, "m": 1e6, "mn": 1e6, "mm": 1e6, "million": 1e6, "b": 1e9, "bn": 1e9,
        "billion": 1e9, "t": 1e12, "tn": 1e12, "trillion": 1e12}
_CCY_PREFIX = [("us$", "USD"), ("usd", "USD"), ("hk$", "HKD"), ("hkd", "HKD"), ("s$", "SGD"), ("sgd", "SGD"),
               ("jp¥", "JPY"), ("¥", "JPY"), ("jpy", "JPY"), ("₩", "KRW"), ("krw", "KRW"), ("$", "USD")]
#: A currency written after the amount ("¥1tn" is a prefix; "1 trillion yen" and "5tn won" are suffixes).
_CCY_SUFFIX = [("yen", "JPY"), ("jpy", "JPY"), ("won", "KRW"), ("krw", "KRW"), ("hkd", "HKD"), ("sgd", "SGD"),
               ("usd", "USD")]
_AMOUNT_RE = re.compile(r"^(-?\d+(?:\.\d+)?)\s*(trillion|thousand|billion|million|tn|bn|mn|mm|k|m|b|t)?$")


def _fx_to_usd(ccy: str) -> Optional[float]:
    """1 unit of ccy in USD, or None. Never a silent 1.0 (get_fx_rate's contract)."""
    if ccy == "USD":
        return 1.0
    try:
        from src.tools.api import get_fx_rate
        return get_fx_rate(ccy, "USD")
    except Exception:  # noqa: BLE001
        return None


class _BadValue(ValueError):
    pass


def to_unit(value: Any, unit: str, fx: Callable[[str], Optional[float]] = None) -> float:
    """One value from the model or the rules -> a float in the field's catalogue unit.

    Numbers are taken as already in the catalogue unit. Strings may carry %, x, a currency prefix
    and a magnitude ("30%", "15x", "$10bn", "HK$80b"). A market cap given as a bare small number
    ("10") is read as billions -- no listed company is worth $10."""
    fx = fx or _fx_to_usd
    if isinstance(value, bool):
        raise _BadValue("boolean is not a number")
    if isinstance(value, (int, float)):
        v = float(value)
        if unit == "usd" and 0 < abs(v) < 1e5:
            v *= 1e9
        return v
    if not isinstance(value, str):
        raise _BadValue(f"not a number: {value!r}")
    s = value.strip().lower().replace(",", "").replace(" ", "")
    if not s:
        raise _BadValue("empty value")
    ccy = None
    for pre, code in _CCY_PREFIX:
        if s.startswith(pre):
            ccy, s = code, s[len(pre):]
            break
    if ccy is None:
        for suf, code in _CCY_SUFFIX:
            if s.endswith(suf):
                ccy, s = code, s[:-len(suf)]
                break
    if s.endswith("%"):
        s = s[:-1]
    elif s.endswith("percent"):
        s = s[:-len("percent")]
    elif unit in ("x", "ratio") and (s.endswith("x") or s.endswith("times")):
        s = s[:-1] if s.endswith("x") else s[:-len("times")]
    m = _AMOUNT_RE.match(s)
    if not m:
        raise _BadValue(f"could not read {value!r}")
    v = float(m.group(1))
    mag = m.group(2)
    if unit == "usd":
        if mag:
            v *= _MAG[mag]
        elif 0 < abs(v) < 1e5:
            v *= 1e9
        if ccy and ccy != "USD":
            rate = fx(ccy)
            if not rate:
                raise _BadValue(f"no {ccy}->USD rate to convert {value!r}")
            v *= rate
    elif mag:
        raise _BadValue(f"{value!r} has a magnitude but the field is in {unit}")
    return v


def _clamp(v: float, f: dict, notes: list[str], label: str) -> float:
    lo, hi = f.get("min"), f.get("max")
    if lo is not None and v < lo:
        notes.append(f"{label}: {v:g} raised to the minimum {lo:g}")
        return float(lo)
    if hi is not None and v > hi:
        notes.append(f"{label}: {v:g} lowered to the maximum {hi:g}")
        return float(hi)
    return v


_OP_ALIASES = {"=": "eq", "==": "eq", "is": "eq", ">": "gt", ">=": "gte", "<": "lt", "<=": "lte", "min": "gte",
               "max": "lte", "above": "gt", "below": "lt", "over": "gt", "under": "lt", "range": "between",
               "includes": "contains", "like": "contains"}


def _describe(f: dict) -> str:
    return f"{f.get('field')} {f.get('op')} {f.get('value')}".strip()


def validate_filters(raw: Any, fx: Callable[[str], Optional[float]] = None
                     ) -> tuple[list[dict], list[str], list[str]]:
    """Model/rules output -> (valid filters, dropped descriptions, notes).

    Every filter is {field, op, value}; `between` carries value [lo, hi]. Unknown fields, unknown
    operators, values that are not in the allowed set and unreadable numbers are dropped and
    reported. A later filter on the same field and operator replaces an earlier one."""
    out: "OrderedDict[tuple, dict]" = OrderedDict()
    dropped: list[str] = []
    notes: list[str] = []
    for item in (raw if isinstance(raw, list) else []):
        if not isinstance(item, dict):
            dropped.append(str(item)[:80])
            continue
        name = str(item.get("field") or "").strip()
        f = FIELDS.get(name)
        if f is None:
            dropped.append(_describe(item)[:80])
            continue
        op = str(item.get("op") or "").strip().lower()
        op = _OP_ALIASES.get(op, op)
        if f["kind"] == "enum" and op == "in" and "in" not in f["ops"]:
            op = "eq"
        if op not in f["ops"]:
            dropped.append(_describe(item)[:80])
            continue
        value = item.get("value")
        try:
            if f["kind"] == "enum":
                allowed = {v.lower(): v for v in f["values"]}
                vals = value if isinstance(value, list) else [value]
                canon = [allowed.get(str(v).strip().lower()) for v in vals]
                if not canon or any(c is None for c in canon):
                    raise _BadValue("not an allowed value")
                if op == "in":
                    canon = list(dict.fromkeys(canon))
                    if len(canon) == 1:
                        op, value = "eq", canon[0]
                    else:
                        value = canon
                else:
                    value = canon[0]
            elif f["kind"] == "text" and op == "in":
                vals = [str(v).strip()[:60] for v in (value if isinstance(value, list) else [value]) if str(v).strip()]
                vals = list(dict.fromkeys(vals))[:8]
                if not vals:
                    raise _BadValue("empty text")
                op, value = ("contains", vals[0]) if len(vals) == 1 else ("in", vals)
            elif f["kind"] == "text":
                value = str(value or "").strip()[:60]
                if not value:
                    raise _BadValue("empty text")
            else:
                if op == "between":
                    pair = value if isinstance(value, (list, tuple)) else [value, item.get("value2")]
                    if len(pair) != 2 or pair[0] is None or pair[1] is None:
                        raise _BadValue("between needs two values")
                    lo = _clamp(to_unit(pair[0], f["unit"], fx), f, notes, f["label"])
                    hi = _clamp(to_unit(pair[1], f["unit"], fx), f, notes, f["label"])
                    value = [min(lo, hi), max(lo, hi)]
                else:
                    if isinstance(value, (list, tuple)):
                        raise _BadValue("one value expected")
                    value = _clamp(to_unit(value, f["unit"], fx), f, notes, f["label"])
        except _BadValue as exc:
            dropped.append(f"{_describe(item)[:80]} ({exc})")
            continue
        out[(name, op)] = {"field": name, "op": op, "value": value}
    return list(out.values()), dropped, notes


# ── deterministic fast path ────────────────────────────────────────────────

_LT = r"(?:\b(?:under|below|less\s+than|lower\s+than|cheaper\s+than|at\s+most|no\s+more\s+than|max(?:imum)?|sub)\b|<=?)"
_GT = r"(?:\b(?:over|above|more\s+than|greater\s+than|higher\s+than|at\s+least|exceeding|min(?:imum)?)\b|>=?)"
_NUM = r"(\d+(?:\.\d+)?)"

_MULTIPLE_ALIASES: list[tuple[str, str]] = [
    ("fwd_pe", r"(?:forward|fwd|next[- ]year)\s+(?:p/?e|pe|earnings)"),
    ("ev_ebitda", r"ev\s*/\s*ebitda|ebitda"),
    ("ev_sales", r"ev\s*/\s*(?:sales|revenue)|p\s*/\s*s|price[- ]to[- ]sales|sales"),
    ("pb", r"p\s*/\s*b|pb|price[- ]to[- ]book|book(?:\s+value)?"),
    ("peg", r"peg(?:\s+ratio)?"),
    ("pe", r"(?:trailing\s+)?(?:p\s*/\s*e|pe|price[- ]to[- ]earnings|earnings)"),
]
_PCT_ALIASES: list[tuple[str, str]] = [
    ("hq_score", r"(?:100|hundred)[- ]?(?:question|q)(?:\s+checklist)?\s+score"),
    ("fwd_rev_growth", r"forward\s+(?:revenue|sales)\s+growth"),
    ("fwd_eps_growth", r"forward\s+(?:eps|earnings)\s+growth"),
    ("rev_cagr_3y", r"(?:3|three)[- ]?y(?:ea)?r?\s+(?:revenue|sales)\s+(?:cagr|growth)|revenue\s+cagr"),
    ("eps_growth", r"(?:eps|earnings)\s+growth"),
    ("rev_growth", r"(?:revenue|sales|top[- ]line)\s+growth|growth"),
    ("gross_margin", r"gross\s+margins?"),
    ("net_margin", r"(?:net\s+(?:profit\s+)?|profit\s+)margins?|margins?"),
    ("roic", r"roic|return\s+on\s+invested\s+capital"),
    ("roe", r"roe|return\s+on\s+equity"),
    ("fcf_yield", r"(?:fcf|free[- ]cash[- ]flow)\s+yield"),
    ("div_yield", r"dividend\s+yield|yielding|yield"),
    ("price_1y", r"(?:1|one)[- ]?y(?:ea)?r?\s+(?:return|performance)|return\s+over\s+the\s+(?:past|last)\s+year"),
]
_INDUSTRY_WORDS: list[tuple[str, str]] = [
    # REIT sub-types first: "industrial REITs" is FMP industry "REIT - Industrial" (sector Real
    # Estate), never sector Industrials -- that combination matched no row at all.
    (r"industrial\s+reits?", "REIT - Industrial"),
    (r"office\s+reits?", "REIT - Office"),
    (r"retail\s+reits?", "REIT - Retail"),
    (r"(?:health\s*care|healthcare|medical)\s+reits?", "REIT - Healthcare"),
    (r"residential\s+reits?", "REIT - Residential"),
    (r"(?:hotel|hospitality|lodging)\s+reits?", "REIT - Hotel"),
    (r"diversified\s+reits?", "REIT - Diversified"),
    (r"mortgage\s+reits?", "REIT - Mortgage"),
    (r"(?:property|real\s+estate|land)\s+developers?", "Real Estate - Development"),
    # Japan's sogo shosha carry FMP's "Conglomerates" label on the JPX (with some industrial groups beside them).
    (r"(?:general\s+)?trading\s+(?:houses?|compan(?:y|ies)|firms?)|sogo\s+shosha", "Conglomerates"),
    (r"semis|semiconductors?|chip\s*makers?|chips?", "Semiconductor"),
    (r"software|saas", "Software"),
    (r"banks|banking|lenders", "Banks"),
    (r"insurers|insurance", "Insurance"),
    (r"biotechs?|biotechnology", "Biotechnology"),
    (r"pharma|pharmaceuticals?|drug\s*makers?", "Drug Manufacturers"),
    (r"reits?", "REIT"),
    (r"oil\s*(?:&|and)\s*gas|oil", "Oil & Gas"),
    (r"airlines?", "Airlines"),
    (r"auto\s*makers?|car\s*makers?|automakers?|autos", "Auto"),
    (r"casinos?|gaming", "Gambling"),
    (r"telcos?|telecoms?", "Telecom"),
    (r"internet", "Internet"),
]
_SECTOR_WORDS: list[tuple[str, str]] = [
    (r"tech|technology", "Technology"),
    (r"financials?|finance", "Financial Services"),
    (r"health\s*care|healthcare|medical", "Healthcare"),
    (r"energy", "Energy"),
    (r"utilities|utility", "Utilities"),
    (r"real\s+estate|property|properties", "Real Estate"),
    (r"industrials?", "Industrials"),
    (r"materials|mining|miners|chemicals", "Basic Materials"),
    (r"consumer\s+staples|staples|consumer\s+defensive", "Consumer Defensive"),
    (r"consumer\s+discretionary|discretionary|consumer\s+cyclical|retailers?|retail", "Consumer Cyclical"),
    (r"communication(?:s)?(?:\s+services)?|media", "Communication Services"),
]
_SORT_WORDS: list[tuple[str, str]] = [
    (r"cheapest|best\s+value|most\s+undervalued", "valuation"),
    (r"fastest[- ]growing|highest\s+growth|best\s+growth", "growth"),
    (r"most\s+profitable|highest\s+quality|best\s+quality", "profitability"),
    (r"best\s+momentum|strongest\s+momentum|top\s+performers?", "momentum"),
    (r"biggest|largest", "marketCap"),
]
#: Vague words -> a VGPM score filter (run after _SORT_WORDS, so "most undervalued" stays a sort).
_VAGUE_SCORE_WORDS: list[tuple[str, str, str, float]] = [
    (r"(?:low|cheap|attractive|undemanding|depressed|modest|reasonable)\s+valuations?|cheaply\s+valued|cheap|"
     r"under-?valued|inexpensive|bargains?|value\s+(?:stocks|plays|names|picks)", "score_valuation", "gte", 70.0),
    (r"(?:high|rich|stretched|demanding|expensive|lofty|full)\s+valuations?|richly\s+valued|expensive|"
     r"over-?valued|pricey", "score_valuation", "lte", 30.0),
    (r"growth\s+(?:stocks|names|companies|plays|picks)|high[- ]growth|fast[- ]growing|rapidly\s+growing|growing",
     "score_growth", "gte", 70.0),
    (r"(?:high[- ])?quality(?:\s+(?:stocks|names|companies|compounders))?|compounders", "score_profitability", "gte", 70.0),
    (r"(?:strong|positive|good)\s+momentum|momentum\s+(?:stocks|names|plays)|trending\s+up|winners",
     "score_momentum", "gte", 70.0),
    (r"beaten[- ]down|out\s+of\s+favou?r|laggards|losers", "score_momentum", "lte", 30.0),
    # The model read these as beta < 1, <= 1 or <= 0.8 on different runs; one fixed reading.
    (r"defensive(?:\s+(?:stocks|names|plays))?|low[- ]risk|low[- ]vol(?:atility)?", "beta", "lte", 0.8),
]
#: The US screener's universe floor (screener_service._US_UNIVERSE_FLOOR); a smaller cap finds no US rows.
_US_FLOOR_USD = 2e9

_SIZE_WORDS: list[tuple[str, str, Any]] = [
    (r"mega[- ]?caps?", "gte", 200e9),
    (r"large[- ]?caps?|big[- ]?caps?", "gte", 10e9),
    (r"mid[- ]?caps?", "between", [2e9, 10e9]),
    (r"small[- ]?caps?", "between", [300e6, 2e9]),
    (r"micro[- ]?caps?", "lte", 300e6),
]
_STOPWORDS = {
    "stocks", "stock", "companies", "company", "names", "shares", "equities", "firms", "businesses", "plays",
    "with", "and", "that", "which", "are", "is", "have", "has", "having", "a", "an", "the", "in", "on", "of", "for",
    "listed", "trading", "at", "than", "show", "me", "find", "give", "list", "screen", "all", "any", "only",
    "plus", "also", "who", "whose", "where", "by", "to", "sector", "market", "exchange", "cap", "caps", "ratio",
    "x", "times", "%", "percent", "a", "&", "+", "-", "/", "but", "or", "i", "want", "looking", "get", "some",
    "their", "its", "it", "be", "being", "positive", "strong", "good", "high", "low", "name", "ones", "per",
    "share", "valuation", "valuations", "trade", "trades", "priced", "currently", "now", "today",
}


def normalize_query(q: str) -> str:
    q = (q or "").replace("’", "'").replace("–", "-").replace("—", "-")
    q = re.sub(r"\s+", " ", q.strip().lower())
    q = re.sub(r"(\d)\s+x\b", r"\1x", q)
    q = re.sub(r"(\d)\s+%", r"\1%", q)
    return q.strip(" .!?;:")


_CHINA_RE = r"\b(?:china|chinese|prc)\b"
#: Japan and Korea joined the screener 2026-12-06 (owner); mainland A-shares are still not held.
_JAPAN_RE = r"\b(?:japan(?:ese)?|tse|tokyo|topix|nikkei|jpx)\b"
_KOREA_RE = r"\b(?:(?:south\s+)?korea(?:n)?|kospi|kosdaq|krx)\b"
_UNCOVERED_RE = r"\b(?:a[- ]shares?|shanghai|shenzhen)\b"
_UNCOVERED_NAMES = [(r"\b(?:a[- ]shares?|shanghai|shenzhen)\b", "mainland A-shares")]
_COVERED_TEXT = "the screener covers US, Hong Kong, Singapore, Japan and Korea listings"
#: "high dividend" names no number; the owner's reading (2026-12-06) is a 4% yield, shown as an editable chip.
HIGH_YIELD_PCT = 4.0
_HIGH_YIELD_RE = r"\b(?:high[- ](?:dividends?|yield(?:ing|s)?|dividend[- ]yield)|big\s+dividends?)\b"


def market_notes(query: str) -> tuple[list[str], list[str]]:
    """(not applied, notes) for markets: the screener holds US, Hong Kong, Singapore, Japan and Korea."""
    q = normalize_query(query)
    unapplied = [f"{name} ({_COVERED_TEXT})"
                 for pat, name in _UNCOVERED_NAMES if re.search(pat, q)]
    notes = (["China: screened through Hong Kong listings"]
             if re.search(_CHINA_RE, q) and "mainland A-shares" not in " ".join(unapplied) else [])
    if re.search(r"\b(?:us|u\.s\.?|usa|american|nasdaq|nyse)\b", q) and re.search(r"\btech(?:nology)?\b", q) \
            and not re.search(_CHINA_RE, q):
        notes.append("Alphabet and Meta are classified Communication Services and Amazon Consumer Cyclical, "
                     "so the Technology sector leaves them out")
    if re.search(_HIGH_YIELD_RE, q):
        notes.append(f"\"High dividend\" read as a dividend yield of at least {HIGH_YIELD_PCT:g}%; edit the filter to change it")
    return unapplied, notes


def parse_rules(query: str, fx: Callable[[str], Optional[float]] = None
                ) -> tuple[list[dict], list[str]]:
    """Deterministic parse: (raw filters, leftover words). Leftover empty means fully read."""
    original = (query or "").strip()
    text = " " + normalize_query(original) + " "
    raw: list[dict] = []

    def eat(pattern: str, fn) -> None:
        nonlocal text
        rx = re.compile(pattern)
        while True:
            m = rx.search(text)
            if not m:
                return
            fn(m)
            text = text[:m.start()] + " " * (m.end() - m.start()) + text[m.end():]

    # Markets. "US" is matched case-sensitively in the original so "show us" is not a market.
    # A currency prefix (US$, HK$) is an amount, not a market: (?!\$).
    if re.search(r"\b(?:US|USA)\b(?!\$)|\bU\.S\.", original):
        raw.append({"field": "market", "op": "eq", "value": "US"})
        text = re.sub(r"\b(?:us|u\.s\.?|usa)(?=\s|$)", " ", text)
    eat(r"\b(?:global(?:ly)?|worldwide|world|international(?:ly)?|all\s+markets|across\s+(?:all\s+)?markets|any\s+market)\b",
        lambda m: raw.append({"field": "market", "op": "eq", "value": "ALL"}))
    eat(r"\b(?:asia(?:n)?(?:[- ]pacific)?|apac)\b",
        lambda m: raw.append({"field": "market", "op": "in", "value": list(ASIA_MARKETS)}))
    eat(r"\bamerican\b", lambda m: raw.append({"field": "market", "op": "eq", "value": "US"}))
    for _ex in ("nasdaq", "nyse"):
        eat(r"\b" + _ex + r"(?:[- ]listed)?\b", lambda m, ex=_ex.upper(): raw.extend([
            {"field": "market", "op": "eq", "value": "US"}, {"field": "exchange", "op": "eq", "value": ex}]))
    # "Chinese tech" means the platforms too (owner, 2026-12-06): Tencent, Baidu and Kuaishou are FMP
    # Communication Services and Alibaba, JD and Meituan Consumer Cyclical, so the Technology sector misses them.
    # "HK tech" too: the Hang Seng Tech index itself is mostly these platforms.
    if re.search(_CHINA_RE, text) or re.search(r"\b(?:hk|hong\s+kong|hang\s+seng)\b", text):
        eat(r"\b(?:tech(?:nology)?|internet\s+platforms?)(?:\s+(?:stocks|names|companies|sector))?\b",
            lambda m: raw.extend([{"field": "market", "op": "eq", "value": "HK"},
                                  {"field": "theme", "op": "eq", "value": "china_tech"}]))
    eat(r"\b(?:e-?\s?commerce|online\s+(?:retail(?:ers)?|shopping|marketplaces?)|internet\s+retail(?:ers)?)"
        r"(?:\s+(?:platforms?|stocks|names|companies))?\b",
        lambda m: raw.append({"field": "theme", "op": "eq", "value": "ecommerce"}))
    # "biopharma" is both industries: biotech alone dropped every large pharma name.
    eat(r"\bbio-?\s?pharma(?:ceuticals?)?(?:\s+(?:stocks|names|companies))?\b",
        lambda m: raw.append({"field": "industry", "op": "in", "value": ["Biotechnology", "Drug Manufacturers"]}))
    eat(r"\b(?:hk|hong\s+kong|hkex|hang\s+seng)\b(?!\$)",
        lambda m: raw.append({"field": "market", "op": "eq", "value": "HK"}))
    eat(r"\b(?:sg|singapore|sgx)\b(?!\$)", lambda m: raw.append({"field": "market", "op": "eq", "value": "SG"}))
    eat(_JAPAN_RE, lambda m: raw.append({"field": "market", "op": "eq", "value": "JP"}))
    eat(_KOREA_RE, lambda m: raw.append({"field": "market", "op": "eq", "value": "KR"}))
    # "S-REITs" is Singapore's own word for its REITs: the market and the industry in one.
    eat(r"\bs-?\s?reits?\b", lambda m: raw.extend([{"field": "market", "op": "eq", "value": "SG"},
                                                  {"field": "industry", "op": "contains", "value": "REIT"}]))
    # China is screened through its Hong Kong listings (parse_query adds a note); markets the
    # screener does not hold are consumed here and reported by parse_query as not applied.
    eat(_CHINA_RE, lambda m: raw.append({"field": "market", "op": "eq", "value": "HK"}))
    eat(_UNCOVERED_RE, lambda m: None)
    eat(r"\b(?:listed|listings?)\s+in\b", lambda m: None)
    # "scoring over 70% on the 100-question checklist"
    for op, cmp_ in (("gte", _GT), ("lte", _LT)):
        eat(r"\bscor(?:e|es|ing)\s+" + cmp_ + r"\s*" + _NUM + r"\s?(?:%|percent|pct)?\s+on\s+(?:the\s+|our\s+)?"
            r"(?:100|hundred)[- ]?(?:question|q)(?:\s+(?:checklist|list|test))?\b",
            lambda m, o=op: raw.append({"field": "hq_score", "op": o, "value": float(m.group(1))}))

    # Market cap with an amount: "over $10bn", "market cap under HK$50b".
    cur = r"(us\$|hk\$|s\$|jp¥|¥|₩|\$|usd\s?|hkd\s?|sgd\s?|jpy\s?|krw\s?)?"
    mag = r"\s?(trillion|billion|million|tn|bn|mn|t|b|m)\b(?:\s?(yen|won|jpy|krw))?"
    cap_pre = r"(?:(?:market\s+cap(?:itali[sz]ation)?|mkt\s+cap|valued\s+at|worth)\s+(?:of\s+)?)?"
    cap_post = r"(?:\s+(?:in\s+)?(?:market\s+cap(?:itali[sz]ation)?|mkt\s+cap|valuation))?"

    def _cap(op):
        def fn(m):
            raw.append({"field": "market_cap_usd", "op": op,
                        "value": f"{m.group(1) or ''}{m.group(2)}{m.group(3)}{m.group(4) or ''}".replace(" ", "")})
        return fn
    eat(cap_pre + _LT + r"\s*" + cur + _NUM + mag + cap_post, _cap("lte"))
    eat(cap_pre + _GT + r"\s*" + cur + _NUM + mag + cap_post, _cap("gte"))
    for pat, op, val in _SIZE_WORDS:
        eat(r"\b(?:" + pat + r")\b", lambda m, op=op, val=val: raw.append(
            {"field": "market_cap_usd", "op": op, "value": val}))

    # Multiples: "under 15x earnings", "P/E below 20", "EV/EBITDA under 8x".
    for field, alias in _MULTIPLE_ALIASES:
        for op, cmp_ in (("lte", _LT), ("gte", _GT)):
            eat(cmp_ + r"\s*" + _NUM + r"\s?(?:x|times)\s+(?:" + alias + r")\b",
                lambda m, f=field, o=op: raw.append({"field": f, "op": o, "value": float(m.group(1))}))
            eat(r"\b(?:" + alias + r")(?:\s+ratio)?\s+(?:of\s+|is\s+)?" + cmp_ + r"\s*" + _NUM + r"\s?(?:x|times)?\b",
                lambda m, f=field, o=op: raw.append({"field": f, "op": o, "value": float(m.group(1))}))

    # Percent metrics: "revenue growth over 30%", "over 30% revenue growth", "ROE above 15%".
    for field, alias in _PCT_ALIASES:
        for op, cmp_ in (("gte", _GT), ("lte", _LT)):
            eat(r"\b(?:" + alias + r")\s+(?:of\s+|is\s+)?" + cmp_ + r"\s*(-?" + _NUM[1:] + r"\s?(?:%|percent|pct)?",
                lambda m, f=field, o=op: raw.append({"field": f, "op": o, "value": float(m.group(1))}))
            eat(cmp_ + r"\s*(-?" + _NUM[1:] + r"\s?(?:%|percent|pct)\s+(?:" + alias + r")\b",
                lambda m, f=field, o=op: raw.append({"field": f, "op": o, "value": float(m.group(1))}))

    # Qualitative words.
    eat(r"\b(?:unprofitable|loss[- ]making|money[- ]losing)\b",
        lambda m: raw.append({"field": "net_margin", "op": "lt", "value": 0}))
    eat(r"\b(?:profitable|profit[- ]making|in\s+profit|positive\s+(?:net\s+)?margins?)\b",
        lambda m: raw.append({"field": "net_margin", "op": "gt", "value": 0}))
    eat(r"\b(?:net[- ]cash(?:\s+(?:balance\s+sheets?|positions?))?|cash[- ]rich|debt[- ]free|no\s+net\s+debt)\b",
        lambda m: raw.append({"field": "net_cash_pct_mcap", "op": "gt", "value": 0}))
    eat(r"\bnet[- ]debt\b", lambda m: raw.append({"field": "net_cash_pct_mcap", "op": "lt", "value": 0}))
    eat(_HIGH_YIELD_RE + r"(?:\s+(?:stocks|names|payers|plays))?",
        lambda m: raw.append({"field": "div_yield", "op": "gte", "value": HIGH_YIELD_PCT}))
    eat(r"\b(?:dividend[- ](?:payers?|paying)|pays?\s+(?:a\s+)?dividends?|dividend\s+stocks)\b",
        lambda m: raw.append({"field": "div_yield", "op": "gt", "value": 0}))
    # "trading below book" is P/B under 1x by definition (no threshold is being picked).
    eat(r"\b(?:below|under|beneath|less\s+than)\s+(?:their\s+|its\s+)?book(?:\s+value)?\b",
        lambda m: raw.append({"field": "pb", "op": "lt", "value": 1}))

    # A negated industry or sector ("excluding semiconductors", "not regional banks") must never
    # become the positive filter: there is no exclusion operator, so the phrase is left unread
    # (the model gets it; with no model it is reported as unparsed).
    negated: list[str] = []
    _neg_alt = "|".join(p for p, _ in _INDUSTRY_WORDS + _SECTOR_WORDS)
    eat(r"\b(?:not|no|excluding|exclude|excludes|except(?:\s+for)?|without|other\s+than|apart\s+from|ex)\s+"
        r"(?:(?:any|the|in)\s+)?(?:[a-z]+\s+)?(?:" + _neg_alt + r")\b",
        lambda m: negated.extend(m.group(0).split()))

    # Industry before sector: "semis" is an industry, not a sector.
    for pat, sub in _INDUSTRY_WORDS:
        eat(r"\b(?:" + pat + r")\b", lambda m, s=sub: raw.append({"field": "industry", "op": "contains", "value": s}))
    sectors: list[str] = []
    for pat, sec in _SECTOR_WORDS:
        eat(r"\b(?:" + pat + r")\b", lambda m, s=sec: sectors.append(s))
    sectors = list(dict.fromkeys(sectors))
    if len(sectors) == 1:
        raw.append({"field": "sector", "op": "eq", "value": sectors[0]})
    elif sectors:
        raw.append({"field": "sector", "op": "in", "value": sectors})
    for pat, key in _SORT_WORDS:
        eat(r"\b(?:" + pat + r")\b", lambda m, k=key: raw.append({"field": "sort", "op": "eq", "value": k}))

    # Vague terms (owner, 2026-12-06): read by fixed rules so the same words give the same screen every time and
    # cost no model call. "valuation", "low" and "high" are stopwords, which made "US tech with low valuation" read
    # as all of US tech with nothing reported. Thresholds are the model prompt's: 70 = top of the market's peer
    # ranking, 30 = bottom; parse_query adds a note saying so.
    for pat, field, op, v in _VAGUE_SCORE_WORDS:
        eat(r"\b(?:" + pat + r")\b", lambda m, f=field, o=op, x=v: raw.append({"field": f, "op": o, "value": x}))

    # Two or more named markets ("Japanese and Korean banks") are a list, not the last one named.
    named = list(dict.fromkeys(f["value"] for f in raw if f["field"] == "market" and f["op"] == "eq"
                               and f["value"] != "ALL"))
    listed = [v for f in raw if f["field"] == "market" and f["op"] == "in" for v in f["value"]]
    if len(named) > 1 or (listed and named):
        raw = [f for f in raw if f["field"] != "market"] + [
            {"field": "market", "op": "in", "value": list(dict.fromkeys(listed + named))}]
    elif named or listed:
        # A named market narrows "global" ("global banks in Japan" is Japan).
        raw = [f for f in raw if not (f["field"] == "market" and f["value"] == "ALL")]

    leftover = [w for w in re.findall(r"[a-z0-9$%.\-/']+", text)
                if w.strip(".-/'") and w.strip(".-/'") not in _STOPWORDS]
    return raw, negated + leftover


# ── LLM path ───────────────────────────────────────────────────────────────

_SYSTEM = """You turn a plain-English stock screen into filters for a stock screener.
Use ONLY the fields in the FIELD CATALOGUE, with one of each field's ops. Never invent a field.

Value rules:
- unit "pct": percent numbers ("over 30%" -> 30). unit "x": the multiple ("under 15x earnings" -> pe lte 15).
- unit "usd": a string with currency and magnitude is fine ("$10bn", "HK$80bn"); or a number in US dollars.
- unit "score": 0-100.
- "between": value is [low, high].
- enum fields: value must be one of "values" exactly; sector "in" takes a list.
- industry "contains": a short substring of an FMP industry name (see examples), e.g. "Semiconductor".
- "profitable" -> net_margin gt 0. "net cash" -> net_cash_pct_mcap gt 0. "net debt" -> net_cash_pct_mcap lt 0.
- "cheap"/"expensive"/"low valuation" without a number: use score_valuation (gte 70 cheap, lte 30 expensive).
- "growth stocks" -> score_growth gte 70. "quality" -> score_profitability gte 70. "momentum" -> score_momentum
  gte 70; "beaten down" -> score_momentum lte 30. Use hq_score ONLY when the user names the 100-question checklist.
- Only add "market" when the user names one: US, HK (Hong Kong), SG (Singapore), JP (Japan, Tokyo, TSE, TOPIX,
  Nikkei), KR (Korea, KOSPI, KOSDAQ). "global"/"all markets" -> market eq ALL. Several markets, or "Asian" ->
  market in [list] (Asian = HK, SG, JP, KR). China / Chinese companies -> market HK (screened through their Hong Kong
  listings). Mainland A-shares are not in the screener: put them in "unparsed". Only add "sort" when asked to rank.
- "high dividend" / "high yield" with no number -> div_yield gte 4.
- "Chinese tech" / "China tech" -> market HK + theme china_tech (it includes the internet and e-commerce
  platforms). "e-commerce" / "online retail" -> theme ecommerce. "biopharma" -> industry in
  ["Biotechnology", "Drug Manufacturers"]. "NASDAQ" / "NYSE" -> market US + exchange.
- unit "usd" amounts may be in yen or won ("¥1tn", "5tn won"); keep the currency in the string.
- "100-question score" / "the 100-question checklist" -> hq_score (percent of checklist questions passed).
- Anything you cannot express with these fields goes in "unparsed" as the user's own words. Do not guess.

Respond in JSON format, exactly this schema:
{"filters": [{"field": "<catalogue field>", "op": "<op>", "value": <number | string | list>}],
 "unparsed": ["<phrase>"],
 "explanation": "<one short sentence saying how the query was read>"}"""


class _ParseOut(BaseModel):
    filters: list[dict] = Field(default_factory=list)
    unparsed: list[str] = Field(default_factory=list)
    explanation: str = ""


def _model_name() -> str:
    return os.environ.get("SCREENER_PARSE_MODEL", PARSE_MODEL_NAME)


def _default_llm(system: str, user: str) -> Optional[_ParseOut]:
    """One json_mode call on the project's model helper. None when no key is configured."""
    from src.llm.models import ModelProvider, get_model
    try:
        llm = get_model(_model_name(), ModelProvider.DEEPSEEK, None)
    except Exception as exc:  # noqa: BLE001 -- missing key raises ValueError
        logger.info("screener parse: model unavailable (%s)", exc)
        return None
    if llm is None:
        return None
    messages = [("system", system), ("human", user)]
    try:
        return llm.with_structured_output(_ParseOut, method="json_mode").invoke(messages)
    except Exception as exc:  # noqa: BLE001
        logger.warning("screener parse: structured output failed (%s); retrying raw", exc)
        raw = llm.invoke(messages)
        text = raw.content if hasattr(raw, "content") else str(raw)
        start, end = text.find("{"), text.rfind("}")
        if start >= 0 and end > start:
            return _ParseOut(**json.loads(text[start:end + 1]))
        return None


def _user_prompt(query: str) -> str:
    return ("FIELD CATALOGUE (json):\n" + json.dumps(catalogue_for_prompt(), separators=(",", ":"))
            + f"\n\nQUERY: {query}\n\nRespond in JSON format.")


def _metered_call(llm_caller, system: str, user: str, user_id: Optional[int]):
    """Run the call under a cost_meter run so its tokens land in run_costs as run_type screener_parse."""
    try:
        from src.llm import cost_meter
    except Exception:  # noqa: BLE001
        return llm_caller(system, user), None
    with cost_meter.metered_run(f"screener_parse:{uuid.uuid4().hex[:16]}", user_id=user_id,
                                model_name=_model_name(), run_type="screener_parse") as meter:
        out = llm_caller(system, user)
    try:
        return out, cost_meter.cost_of(meter.snapshot()).get("usd")
    except Exception:  # noqa: BLE001
        return out, None


# ── cache ──────────────────────────────────────────────────────────────────

_CACHE_MAX = 2000
_CACHE_TTL_S = 7 * 86400
_cache: "OrderedDict[str, tuple[float, dict]]" = OrderedDict()
_cache_lock = threading.Lock()


def cache_key(query: str) -> str:
    return hashlib.sha256(f"v{CATALOGUE_VERSION}|{normalize_query(query)}".encode("utf-8")).hexdigest()[:32]


def _cache_get(key: str) -> Optional[dict]:
    with _cache_lock:
        hit = _cache.get(key)
        if not hit:
            return None
        at, val = hit
        if time.time() - at > _CACHE_TTL_S:
            _cache.pop(key, None)
            return None
        _cache.move_to_end(key)
        return json.loads(json.dumps(val))


def _cache_put(key: str, val: dict) -> None:
    with _cache_lock:
        _cache[key] = (time.time(), json.loads(json.dumps(val)))
        _cache.move_to_end(key)
        while len(_cache) > _CACHE_MAX:
            _cache.popitem(last=False)


def clear_cache() -> None:
    with _cache_lock:
        _cache.clear()


# ── rate limit (LLM calls only; rules and cache hits are free) ────────────

#: (calls, window seconds). Signed-out callers are keyed by client address and get less.
LIMITS_SIGNED_IN = ((20, 3600), (100, 86400))
LIMITS_SIGNED_OUT = ((5, 3600), (20, 86400))
_rl: dict[str, deque] = {}
_rl_lock = threading.Lock()


class RateLimited(Exception):
    def __init__(self, retry_after: int):
        super().__init__("rate limited")
        self.retry_after = retry_after


def check_rate(key: str, signed_in: bool, now: Optional[float] = None) -> None:
    """Sliding window per key; raises RateLimited. In-process (per replica)."""
    now = time.time() if now is None else now
    limits = LIMITS_SIGNED_IN if signed_in else LIMITS_SIGNED_OUT
    longest = max(w for _, w in limits)
    with _rl_lock:
        q = _rl.setdefault(key, deque())
        while q and now - q[0] > longest:
            q.popleft()
        for n, window in limits:
            recent = [t for t in q if now - t <= window]
            if len(recent) >= n:
                raise RateLimited(int(window - (now - recent[0])) + 1)
        q.append(now)


def reset_rate_limits() -> None:
    with _rl_lock:
        _rl.clear()


# ── parse ──────────────────────────────────────────────────────────────────

def _fmt_value(field: str, value: Any) -> str:
    f = FIELDS[field]
    unit = f.get("unit")

    def one(v):
        if unit == "pct":
            return f"{v:g}%"
        if unit == "x":
            return f"{v:g}x"
        if unit == "usd":
            for div, suf in ((1e12, "T"), (1e9, "B"), (1e6, "M")):
                if abs(v) >= div:
                    return f"${v / div:g}{suf}"
            return f"${v:g}"
        return f"{v:g}" if isinstance(v, (int, float)) else str(v)
    if field == "theme":
        return THEMES.get(str(value), {}).get("label", str(value))
    if isinstance(value, list):
        return " – ".join(one(v) for v in value) if f["kind"] == "number" else " or ".join(map(str, value))
    return one(value)


_OP_WORDS = {"eq": "", "in": "in", "contains": "contains", "gt": ">", "gte": "≥", "lt": "<", "lte": "≤",
             "between": ""}


def describe_filter(flt: dict) -> str:
    f = FIELDS[flt["field"]]
    op = _OP_WORDS.get(flt["op"], flt["op"])
    return " ".join(p for p in (f["label"], op, _fmt_value(flt["field"], flt["value"])) if p)


def parse_query(query: str, *, user_id: Optional[int] = None, rate_key: Optional[str] = None,
                llm_caller=None, fx: Callable[[str], Optional[float]] = None) -> dict:
    """{filters, unparsed, explanation, notes, source, cached, model, cost_usd}.

    source: "rules" (fast path read everything), "ai" (model), "rules_partial" (model unavailable
    or failed; the words the rules could not read are in unparsed). Raises ValueError on an empty
    or over-long query and RateLimited when a model call is over the caller's limit."""
    q = (query or "").strip()
    if not q:
        raise ValueError("query is empty")
    if len(q) > MAX_QUERY_CHARS:
        raise ValueError(f"query is longer than {MAX_QUERY_CHARS} characters")
    key = cache_key(q)
    hit = _cache_get(key)
    if hit is not None:
        hit["cached"] = True
        hit["cost_usd"] = 0.0
        return hit

    rules_raw, leftover = parse_rules(q, fx=fx)
    filters, dropped, notes = validate_filters(rules_raw, fx=fx)
    result: dict
    if not leftover:
        result = {"filters": filters, "unparsed": dropped, "notes": notes, "source": "rules",
                  "model": None, "cost_usd": 0.0}
    else:
        if rate_key:
            check_rate(rate_key, signed_in=user_id is not None)
        out, cost = None, None
        try:
            out, cost = _metered_call(llm_caller or _default_llm, _SYSTEM, _user_prompt(q), user_id)
        except Exception as exc:  # noqa: BLE001
            logger.warning("screener parse: model call failed (%s)", exc)
        if out is None:
            result = {"filters": filters, "unparsed": [" ".join(leftover)] + dropped, "notes": notes,
                      "source": "rules_partial", "model": None, "cost_usd": cost or 0.0}
        else:
            ai_filters, ai_dropped, ai_notes = validate_filters(out.filters, fx=fx)
            unparsed = [str(u).strip()[:120] for u in (out.unparsed or []) if str(u).strip()]
            result = {"filters": ai_filters, "unparsed": unparsed + ai_dropped, "notes": ai_notes,
                      "source": "ai", "model": _model_name(), "cost_usd": cost,
                      "model_explanation": str(out.explanation or "")[:300]}
    m_unapplied, m_notes = market_notes(q)
    result["unparsed"] = list(dict.fromkeys(m_unapplied + [
        u for u in result["unparsed"]
        if not re.fullmatch(r"(?i)\s*(a[- ]shares?|shanghai|shenzhen)\s*", u)]))
    extra = []
    if any(f["field"].startswith("score_") for f in result["filters"]):
        extra.append("Scores are 0-100 grades against the stock's own market and industry peers: 70+ is the top of "
                     "the ranking, 30 and below the bottom")
    mkt = next((f["value"] for f in result["filters"] if f["field"] == "market"), "US")
    cap_hi = [f["value"] if f["op"] in ("lt", "lte") else f["value"][1] for f in result["filters"]
              if f["field"] == "market_cap_usd" and f["op"] in ("lt", "lte", "between")]
    if mkt == "US" and cap_hi and min(cap_hi) < _US_FLOOR_USD:
        extra.append("The US screener holds companies above $2bn, so a smaller US market cap finds nothing; try HK, "
                     "SG, Japan or Korea for smaller companies")
    result["notes"] = list(dict.fromkeys(m_notes + result["notes"] + extra))
    result["explanation"] = _explain(result)
    result["cached"] = False
    # A degraded parse is not cached: the next try may reach the model.
    if result["source"] != "rules_partial":
        _cache_put(key, result)
    return result


def _explain(result: dict) -> str:
    parts = [describe_filter(f) for f in result["filters"]]
    if not parts:
        return "No screener filters matched that description."
    lead = "Read as: " + " · ".join(parts)
    extra = result.get("model_explanation")
    return f"{lead}. {extra}" if extra else lead


# ── metric values for the metric filters ───────────────────────────────────

MAX_METRIC_SYMBOLS = 6000
_METRIC_CHUNK = 500


def _f(v) -> Optional[float]:
    try:
        x = float(v)
    except (TypeError, ValueError):
        return None
    return x if x == x and x not in (float("inf"), float("-inf")) else None


def convert_metrics(raw: dict) -> dict:
    """One kg_ticker_metrics blob -> {catalogue field: value in catalogue unit}; missing keys and
    fields whose stored unit is not known (see _METRIC_SOURCES notes) are omitted."""
    version = _units_version(raw)
    out: dict[str, float] = {}
    for src, (field, mult) in _METRIC_SOURCES.items():
        if version == 0 and src not in _MULTIPLES:
            continue
        if version == 1 and src in _V1_UNKNOWN:
            continue
        v = _f(raw.get(src))
        if v is not None:
            out[field] = round(v * mult, 4)
    return out


def _hundred_q_scores(symbols: list[str]) -> dict[str, dict]:
    """100-question checklist scores (hq_watchlist; fractions there) in percent, for the
    symbols in its cohort. Empty when the table is absent."""
    from src.data import db
    out: dict[str, dict] = {}
    try:
        if not db.table_exists("hq_watchlist"):
            return out
        for i in range(0, len(symbols), _METRIC_CHUNK):
            chunk = symbols[i:i + _METRIC_CHUNK]
            rows = db.query(
                "SELECT ticker, composite_pct, quant_composite_pct, qual_composite_pct FROM hq_watchlist "
                "WHERE ticker IN (" + ",".join("?" * len(chunk)) + ")", chunk) or []
            for r in rows:
                d = dict(r)
                vals = {}
                for src, field in (("composite_pct", "hq_score"), ("quant_composite_pct", "hq_quant"),
                                   ("qual_composite_pct", "hq_qual")):
                    v = _f(d.get(src))
                    if v is not None:
                        vals[field] = round(v * 100 if v <= 1 else v, 2)
                if vals:
                    out[d["ticker"]] = vals
    except Exception as exc:  # noqa: BLE001
        logger.info("screener metrics: 100-question read failed (%s)", exc)
    return out


def metrics_for(symbols: list[str]) -> dict:
    """{metrics: {symbol: {field: value}}, missing: [...], fields: [...]}, from the screener's own
    TTM cache. Expired rows are still served: the weekly refresh replaces them, and a week-old P/E
    screens better than no P/E. Never calls a provider."""
    syms = list(dict.fromkeys(s.strip() for s in symbols if s and s.strip()))[:MAX_METRIC_SYMBOLS]
    out: dict[str, dict] = {}
    if syms:
        from src.data import db
        try:
            for i in range(0, len(syms), _METRIC_CHUNK):
                chunk = syms[i:i + _METRIC_CHUNK]
                rows = db.query(
                    "SELECT ticker, ttm_metrics_json FROM kg_ticker_metrics WHERE ticker IN ("
                    + ",".join("?" * len(chunk)) + ")", chunk) or []
                for r in rows:
                    d = dict(r)
                    try:
                        blob = json.loads(d.get("ttm_metrics_json") or "{}")
                    except (TypeError, ValueError):
                        continue
                    conv = convert_metrics(blob)
                    if conv:
                        out[d["ticker"]] = conv
        except Exception as exc:  # noqa: BLE001 -- table absent on a fresh db
            logger.info("screener metrics: kg read failed (%s)", exc)
        for ticker, vals in _hundred_q_scores(syms).items():
            out.setdefault(ticker, {}).update(vals)
    return {"metrics": out, "missing": [s for s in syms if s not in out], "fields": metric_field_keys()}


# ── saved screens ──────────────────────────────────────────────────────────

MAX_SAVED_PER_USER = 50
_READY = {"v": False}


def ensure_tables() -> None:
    if _READY["v"]:
        return
    from src.data import db
    db.ensure_table(
        "CREATE TABLE IF NOT EXISTS saved_screens (id TEXT PRIMARY KEY, user_id INTEGER NOT NULL, "
        "name TEXT NOT NULL, query TEXT, filters_json TEXT NOT NULL, created_at TEXT NOT NULL, "
        "updated_at TEXT NOT NULL)")
    db.execute("CREATE INDEX IF NOT EXISTS idx_saved_screens_user ON saved_screens (user_id, updated_at)")
    _READY["v"] = True


def _now() -> str:
    return datetime.now(timezone.utc).replace(microsecond=0).isoformat()


def _row(r) -> dict:
    d = dict(r)
    try:
        filters = json.loads(d.get("filters_json") or "[]")
    except (TypeError, ValueError):
        filters = []
    return {"id": d["id"], "name": d["name"], "query": d.get("query") or "", "filters": filters,
            "created_at": d["created_at"], "updated_at": d["updated_at"]}


def _clean_name(name: str) -> str:
    n = re.sub(r"\s+", " ", (name or "").strip())[:80]
    if not n:
        raise ValueError("name is empty")
    return n


def _clean_filters(filters: Any) -> list[dict]:
    valid, dropped, _ = validate_filters(filters, fx=lambda c: None)
    if dropped:
        raise ValueError("invalid filters: " + "; ".join(dropped[:5]))
    return valid


def list_saved(user_id: int) -> list[dict]:
    from src.data import db
    ensure_tables()
    rows = db.query("SELECT id, name, query, filters_json, created_at, updated_at FROM saved_screens "
                    "WHERE user_id = ? ORDER BY updated_at DESC", [user_id]) or []
    return [_row(r) for r in rows]


def get_saved(user_id: int, screen_id: str) -> Optional[dict]:
    from src.data import db
    ensure_tables()
    r = db.query_one("SELECT id, name, query, filters_json, created_at, updated_at FROM saved_screens "
                     "WHERE id = ? AND user_id = ?", [screen_id, user_id])
    return _row(r) if r else None


class TooMany(Exception):
    pass


def create_saved(user_id: int, name: str, query: str, filters: Any) -> dict:
    from src.data import db
    ensure_tables()
    n = db.query_one("SELECT COUNT(*) AS n FROM saved_screens WHERE user_id = ?", [user_id])
    if n is not None and int(dict(n)["n"]) >= MAX_SAVED_PER_USER:
        raise TooMany(f"at most {MAX_SAVED_PER_USER} saved screens")
    clean = _clean_filters(filters)
    sid, now = uuid.uuid4().hex, _now()
    db.execute("INSERT INTO saved_screens (id, user_id, name, query, filters_json, created_at, updated_at) "
               "VALUES (?, ?, ?, ?, ?, ?, ?)",
               [sid, user_id, _clean_name(name), (query or "").strip()[:MAX_QUERY_CHARS], json.dumps(clean),
                now, now])
    return get_saved(user_id, sid)


def update_saved(user_id: int, screen_id: str, *, name: Optional[str] = None, query: Optional[str] = None,
                 filters: Any = None) -> Optional[dict]:
    from src.data import db
    cur = get_saved(user_id, screen_id)
    if cur is None:
        return None
    new_name = _clean_name(name) if name is not None else cur["name"]
    new_query = (query or "").strip()[:MAX_QUERY_CHARS] if query is not None else cur["query"]
    new_filters = _clean_filters(filters) if filters is not None else cur["filters"]
    db.execute("UPDATE saved_screens SET name = ?, query = ?, filters_json = ?, updated_at = ? "
               "WHERE id = ? AND user_id = ?",
               [new_name, new_query, json.dumps(new_filters), _now(), screen_id, user_id])
    return get_saved(user_id, screen_id)


def delete_saved(user_id: int, screen_id: str) -> bool:
    from src.data import db
    ensure_tables()
    if get_saved(user_id, screen_id) is None:
        return False
    db.execute("DELETE FROM saved_screens WHERE id = ? AND user_id = ?", [screen_id, user_id])
    return True
