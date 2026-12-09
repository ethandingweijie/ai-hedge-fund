"""Build the look-through SOTP templates of the Korean chaebol holdcos from DART filings (importable: the CLI is
scripts/build_kr_holdco_templates.py, and the steward's holdco refresh calls build_one()).

    python scripts/build_kr_holdco_templates.py --as-of 2026-12-01                      # report only
    python scripts/build_kr_holdco_templates.py --as-of 2026-12-01 --write              # + write the templates
    python scripts/build_kr_holdco_templates.py --as-of 2026-12-01 --report out.json 034730.KS

Re-run quarterly, after each half-year / annual report (stakes) and each quarterly report (parent net debt).

Owner rules (Korea decision 6, 2026-11-28; templates 2026-12-02):

  * Stakes from the PRIMARY source: DART OpenAPI 타법인출자현황 (``otrCprInvstmntSttus.json``) of the latest
    half-year or annual report -- the SHARE COUNT the holdco reports holding, never a press percentage. A stake is
    priced as shares x the line's last close (holdco_sotp ``shares_held``), so it does not depend on which share basis
    FMP's Korean market cap happens to use.
  * An investee that cannot be matched to a listing, or has no price, is REPORTED in the template's ``unmarked`` list
    with its filed carrying amount -- never assumed, never valued at book.
  * Parent net debt from the holdco's SEPARATE (별도) statements of the latest quarter (``fnlttSinglAcntAll.json``,
    ``fs_div=OFS``): borrowings + bonds + lease liabilities - cash - short-term deposits - current FVTPL financial
    assets, each component listed. It is the template's ``net_debt_override`` (dated, with the filing number); a
    holdco whose separate balance sheet cannot be read gets no template.
  * The holdco discount is MEASURED, never a constant: at each month end over 36 months, 1 - market cap / look-through
    NAV on the SAME scope (listed stakes at that month end's closes, minus parent net debt, with the stake table,
    balance sheet and share count of the latest report whose period ended on or before that month end). The median is
    the template's discount; quartiles, range and today's discount are recorded beside it.
  * Every template is written ``status: "PROPOSED (owner to accept)"``. The engine reads it once the ticker is on
    FEATURE_RESOURCE_HOLDCO_TICKERS (with FEATURE_RESOURCE_HOLDCO_MAP_V2 on); until then korea.holdco_pending_verdict
    withholds the valuation.

Credentials come from the environment and are never printed: ``FMP_API_KEY`` (.env.local), ``DART_API_KEY`` (on
Railway; ``--railway-dart`` reads it from the web service in-process). Raw DART responses are cached under
.cache/dart/holdco/ so a re-run of the same as-of date is reproducible.
"""
from __future__ import annotations

import argparse
import json
import os
import re
import statistics
import sys
from datetime import date, timedelta
from pathlib import Path
from typing import Callable, Optional

ROOT = Path(__file__).resolve().parents[2]

TEMPLATES_PATH = ROOT / "src" / "data" / "holdco_sotp_templates.json"
CACHE_DIR = ROOT / ".cache" / "dart" / "holdco"
STATUS = "PROPOSED (owner to accept)"
WINDOW_MONTHS = 36
#: A stake table whose unlisted share of filed carrying value differs from the latest table's by more than this is a
#: different NAV scope, and its months are left out of the discount measure. SK Inc before the Nov 2024 SK E&S merger
#: is the case: SK E&S (90%, unlisted, book KRW 2.6tn) sat outside the listed-stake NAV, so the market cap exceeded
#: that NAV (discounts of -40% to -80%); after the merger the same value is SK Innovation shares inside it.
SCOPE_TOLERANCE = 0.10

#: ticker -> (DART corp_code, English name). 402340.KS is SK Square (DART corp_name SK스퀘어, corp_code 01596425).
HOLDCOS: dict[str, tuple[str, str]] = {
    "028260.KS": ("00149655", "Samsung C&T"),
    "034730.KS": ("00181712", "SK Inc"),
    "003550.KS": ("00120021", "LG Corp"),
    "402340.KS": ("01596425", "SK Square"),
    "000880.KS": ("00160588", "Hanwha Corp"),
}

#: Investees listed OUTSIDE Korea, keyed by the DART table's name. Owner-curated: a foreign listing cannot be resolved
#: from the DART registry. (FMP symbol, quote currency).
FOREIGN_LISTINGS: dict[str, tuple[str, str]] = {
    "IONQ, Inc.": ("IONQ", "USD"),
    "Grail, Inc.": ("GRAL", "USD"),
}

#: DART table names that differ from the registry's corp_name (normalised form -> 6-digit stock code).
NAME_ALIASES: dict[str, str] = {
    "삼성생명보험": "032830",        # registry: 삼성생명
    "한화생명보험": "088350",        # registry: 한화생명 (Hanwha Life, 43.24% held by 000880.KS)
    "삼성E&A": "028050",             # table: 삼성E&A(구 삼성엔지니어링)
    "SK위탁관리부동산투자회사": "395400",  # table: 에스케이위탁관리부동산투자회사; registry: SK리츠 (SK REIT)
}

_REPORT_END = {"11013": "03-31", "11012": "06-30", "11014": "09-30", "11011": "12-31"}
_REPORT_NAME = {"11013": "Q1 report", "11012": "half-year report", "11014": "Q3 report", "11011": "business report"}


# ── pure helpers (unit-tested offline) ───────────────────────────────────────
def num(s) -> Optional[float]:
    """'1,234' -> 1234.0; '-', '' and None -> None."""
    if isinstance(s, (int, float)):
        return float(s)
    t = str(s or "").replace(",", "").strip()
    if not t or t == "-":
        return None
    try:
        return float(t)
    except ValueError:
        return None


def norm_name(name: str) -> str:
    """A DART company name reduced for matching: legal-form markers, parentheticals, footnote marks and spaces
    removed; 엘지 / 에스케이 spelled LG / SK as the registry spells them."""
    s = str(name or "")
    s = re.sub(r"\(주\)|㈜|주식회사", "", s)
    s = re.sub(r"\(\*\d+\)", "", s)
    s = re.sub(r"\(.*?\)|（.*?）", "", s)
    s = s.replace("엘지", "LG").replace("에스케이", "SK")
    return re.sub(r"\s+", "", s).upper()


def listed_index(corp_codes: dict) -> dict[str, str]:
    """{normalised corp_name: stock_code} over the DART registry's listed filers (names that collide are dropped)."""
    out: dict[str, str] = {}
    dup: set[str] = set()
    for sc, row in (corp_codes or {}).items():
        k = norm_name(row.get("corp_name") or "")
        if not k:
            continue
        if k in out and out[k] != sc:
            dup.add(k)
        out[k] = sc
    for k in dup:
        out.pop(k, None)
    return out


def match_investee(name: str, index: dict[str, str]) -> tuple[Optional[str], str]:
    """(6-digit stock code, how) for a DART investee name, or (None, why)."""
    k = norm_name(name)
    if k in NAME_ALIASES:
        return NAME_ALIASES[k], "alias"
    if k in index:
        return index[k], "registry name"
    return None, "no listed filer of that name in the DART registry"


def parse_investments(rows: list[dict]) -> list[dict]:
    """The 타법인출자현황 rows as {name, purpose, shares, pct, book, rcept_no, stlm_dt}; the 합계 row dropped."""
    out = []
    for r in rows or []:
        nm = str(r.get("inv_prm") or "").strip()
        if not nm or nm in ("합계", "-"):
            continue
        pct = num(r.get("trmend_blce_qota_rt"))
        out.append({"name": nm, "purpose": str(r.get("invstmnt_purps") or "").strip(),
                    "shares": num(r.get("trmend_blce_qy")),
                    "pct": (pct / 100.0) if pct is not None else None,
                    "book": num(r.get("trmend_blce_acntbk_amount")),
                    "rcept_no": r.get("rcept_no"), "stlm_dt": r.get("stlm_dt")})
    return out


_DEBT_WORDS = ("차입금", "사채", "유동성장기", "리스부채")
_DEBT_EXCLUDE = ("파생", "이자", "충당")
_CASH_IDS = ("ifrs-full_CashAndCashEquivalents", "ifrs-full_ShorttermDepositsNotClassifiedAsCashEquivalents",
             "ifrs-full_CurrentFinancialAssetsAtFairValueThroughProfitOrLoss")
_CASH_NAMES = ("현금및현금성자산", "단기금융상품", "금융기관예치금", "단기투자자산")


def net_debt_from_bs(rows: list[dict]) -> Optional[dict]:
    """Parent net debt from a separate (OFS) balance sheet: {net_debt, debt: {...}, cash: {...}, rcept_no}.

    Debt = every BS liability line named as a borrowing, bond, current portion of long-term debt or lease liability
    (derivatives, accrued interest and provisions excluded); cash = cash and equivalents, short-term deposits and
    current FVTPL financial assets. None when the statement has no cash line (unreadable, never zero)."""
    debt, cash = {}, {}
    rcept = None
    for r in rows or []:
        if r.get("sj_div") != "BS":
            continue
        rcept = rcept or r.get("rcept_no")
        aid, nm = str(r.get("account_id") or ""), str(r.get("account_nm") or "").replace(" ", "")
        v = num(r.get("thstrm_amount"))
        if v is None:
            continue
        # Prefix match: C&T files current FVTPL as ...ProfitOrLossMandatorilyMeasuredAtFairValue.
        if aid.startswith(_CASH_IDS) or any(w in nm for w in _CASH_NAMES):
            cash[f"{nm} ({aid})"] = v
        elif any(w in nm for w in _DEBT_WORDS) and not any(w in nm for w in _DEBT_EXCLUDE):
            debt[f"{nm} ({aid})"] = v
    if not cash:
        return None
    return {"net_debt": sum(debt.values()) - sum(cash.values()), "debt": debt, "cash": cash,
            "debt_total": sum(debt.values()), "cash_total": sum(cash.values()), "rcept_no": rcept}


def shares_outstanding(rows: list[dict]) -> Optional[float]:
    """Outstanding shares (issued less treasury), common + preferred: the 합계 row's 유통주식수."""
    for r in rows or []:
        if str(r.get("se") or "").strip() == "합계":
            return num(r.get("distb_stock_co"))
    return None


def month_ends(as_of: date, n: int) -> list[date]:
    """The n month ends strictly before `as_of`'s month, oldest first."""
    out, y, m = [], as_of.year, as_of.month
    for _ in range(n):
        first = date(y, m, 1)
        out.append(first - timedelta(days=1))
        y, m = (y, m - 1) if m > 1 else (y - 1, 12)
    return sorted(out)


def close_on_or_before(series: dict[str, float], d: date, lookback_days: int = 10) -> Optional[float]:
    """The last close in `series` ({'YYYY-MM-DD': close}) on or before d, within lookback_days."""
    for i in range(lookback_days + 1):
        v = series.get((d - timedelta(days=i)).isoformat())
        if isinstance(v, (int, float)) and v > 0:
            return float(v)
    return None


def latest_on_or_before(periods: dict[str, object], d: date):
    """(period_end, value) for the latest period key ('YYYY-MM-DD') on or before d, or (None, None)."""
    keys = sorted(k for k in periods if k <= d.isoformat())
    return (keys[-1], periods[keys[-1]]) if keys else (None, None)


def nav_at(stakes: list[dict], price_of: Callable[[str], Optional[float]], net_debt: float
           ) -> tuple[Optional[float], list[dict], list[str]]:
    """(NAV, priced rows, unpriced listings): sum of shares x price (x FX, folded into price_of) less net debt."""
    rows, missing = [], []
    for s in stakes:
        px = price_of(s["listed"])
        if px is None:
            missing.append(s["listed"])
            continue
        rows.append({**s, "price_krw": px, "value": s["shares"] * px})
    if not rows:
        return None, rows, missing
    return sum(r["value"] for r in rows) - net_debt, rows, missing


def unlisted_book_share(listed: list[dict], unmarked: list[dict]) -> Optional[float]:
    """The share of a stake table's filed carrying value that sits OUTSIDE the listed-stake NAV."""
    lb = sum((s.get("book") or 0.0) for s in listed)
    ub = sum((u.get("carrying_value") or 0.0) for u in unmarked)
    return (ub / (lb + ub)) if (lb + ub) > 0 else None


def comparable_periods(shares: dict[str, Optional[float]], latest: str, tol: float = SCOPE_TOLERANCE) -> set[str]:
    """Stake-table periods on the latest table's NAV scope: unlisted book share within `tol` of the latest's."""
    ref = shares.get(latest)
    if ref is None:
        return set(shares)
    return {pe for pe, v in shares.items() if v is not None and abs(v - ref) <= tol}


def discount_stats(samples: list[dict]) -> Optional[dict]:
    """Median / quartiles / range of the monthly discounts (each sample {date, discount, ...})."""
    ds = sorted(s["discount"] for s in samples if isinstance(s.get("discount"), (int, float)))
    if len(ds) < 12:
        return None
    q = statistics.quantiles(ds, n=4, method="inclusive")
    return {"n": len(ds), "median": statistics.median(ds), "p25": q[0], "p75": q[2], "min": ds[0], "max": ds[-1]}


def division_for(stake: dict, report: dict) -> dict:
    """A template market_stake row for one listed stake."""
    pct = stake.get("pct")
    return {
        "name": stake["label"],
        "basis": "market_stake",
        "listed": stake["listed"],
        "shares_held": stake["shares"],
        "stake_pct": round(pct, 6) if isinstance(pct, (int, float)) else None,
        "status": STATUS,
        "source": (f"DART {report['name']} for the period ended {report['period_end']} (rcept_no {report['rcept_no']}), "
                   f"타법인출자현황: {stake['shares']:,.0f} shares, {('%.2f%%' % (pct * 100)) if pct is not None else 'n/a'} "
                   f"as filed (DART name '{stake['dart_name']}', matched to {stake['listed']} by {stake['how']}). "
                   f"Priced as shares x last close."),
    }


#: Unmarked investees below this filed carrying amount are summarised in one row rather than listed one by one.
UNMARKED_LIST_FLOOR = 10e9


def summarise_unmarked(unmarked: list[dict], floor: float = UNMARKED_LIST_FLOOR) -> list[dict]:
    """Every unmarked investee at or above `floor` (largest first), then one row totalling the rest."""
    big = sorted([u for u in unmarked if (u.get("carrying_value") or 0) >= floor],
                 key=lambda u: -(u.get("carrying_value") or 0))
    small = [u for u in unmarked if (u.get("carrying_value") or 0) < floor]
    if small:
        big.append({"name": f"{len(small)} other investees", "stake_pct": None,
                    "carrying_value": sum((u.get("carrying_value") or 0) for u in small),
                    "reason": f"each below KRW {floor / 1e9:,.0f}bn carrying value; listed in the DART table"})
    return big


def build_template(*, ticker: str, name: str, as_of: date, report: dict, stakes: list[dict], unmarked: list[dict],
                   bs: dict, bs_report: dict, stats: dict, current: dict, samples: list[dict],
                   window_months: int = WINDOW_MONTHS) -> dict:
    """The template entry for one holdco (pure: every input already fetched)."""
    med = round(stats["median"], 4)
    return {
        "name": name,
        "currency": "KRW",
        "status": STATUS,
        "built_by": "scripts/build_kr_holdco_templates.py",
        "built_as_of": as_of.isoformat(),
        "holdco_discount": [med, med],
        "discount_source": (
            f"MEASURED (owner rule: the holdco discount is not a constant): median of {stats['n']} month-end "
            f"discounts {samples[0]['date']}..{samples[-1]['date']}, each 1 - market cap / look-through NAV on this "
            f"template's scope (listed stakes at that month end's closes, less parent net debt, with the stake "
            f"table, balance sheet and share count of the latest report on or before that date). Median "
            f"{stats['median']:.1%}, interquartile {stats['p25']:.1%}-{stats['p75']:.1%}, range "
            f"{stats['min']:.1%}-{stats['max']:.1%}; {as_of.isoformat()} discount {current['discount']:.1%}. "
            f"Unlisted stakes and the parent's own operations are NOT in the NAV, so their value sits inside "
            f"the measured discount on both sides of the comparison."),
        "discount_measurement": {
            "method": "1 - (holdco price x outstanding common+preferred) / (sum of listed stakes at market - parent net debt)",
            "window_months": window_months, **{k: (round(v, 4) if isinstance(v, float) else v) for k, v in stats.items()},
            "current": {k: (round(v, 4) if isinstance(v, float) else v) for k, v in current.items()},
            "samples": [{"date": s["date"], "discount": round(s["discount"], 4)} for s in samples],
        },
        "net_debt_override": {
            "value": round(bs["net_debt"]),
            "currency": "KRW",
            "as_of": bs_report["period_end"],
            "source": (f"DART {bs_report['name']} for the period ended {bs_report['period_end']} (rcept_no "
                       f"{bs['rcept_no']}), SEPARATE statements (fs_div OFS): debt {bs['debt_total']:,.0f} - cash "
                       f"{bs['cash_total']:,.0f}. Parent level: every listed stake is marked at market with its own "
                       f"debt inside its price, so consolidated net debt would count the subsidiaries' twice."),
            "components": {"debt": bs["debt"], "cash": bs["cash"]},
        },
        **({"shares_override": {
            "value": round(current["shares"]),
            "as_of": current["date"],
            "source": ("DART stock totals (stockTotqySttus) of the latest report on or before the build: common + "
                       "preferred outstanding, treasury excluded -- the count every discount sample above is measured "
                       "on, so the look-through applies the discount on the same basis (FMP's per-line shares-float "
                       "is not reliable for Korean preferred lines: Hanwha 000885.KS 153m)."),
        }} if isinstance(current.get("shares"), (int, float)) and current["shares"] > 0 else {}),
        "divisions": [division_for(s, report) for s in stakes],
        "unmarked": summarise_unmarked(unmarked),
        "unmarked_note": (
            f"{len(unmarked)} investees in the {report['name']} ({report['period_end']}, rcept_no "
            f"{report['rcept_no']}) are not valued -- unlisted, unmatched or unpriced. Owner rule: a stake that "
            f"cannot be valued is reported, never assumed. Filed carrying amount of those: "
            f"KRW {sum((u.get('carrying_value') or 0) for u in unmarked) / 1e12:,.2f}tn (book, not a valuation)."),
    }


# ── network layer ─────────────────────────────────────────────────────────────
class Sources:
    """DART + FMP reads with an on-disk DART cache. Keys stay in the environment and are never printed."""

    def __init__(self, refresh: bool = False):
        self.refresh = refresh
        self._fmp_cache: dict[tuple, dict] = {}

    def dart(self, endpoint: str, params: dict) -> dict:
        from src.markets import korea_dart as kd
        key = "_".join([endpoint] + [f"{k}-{params[k]}" for k in sorted(params)])
        cf = CACHE_DIR / f"{key}.json"
        if cf.exists() and not self.refresh:
            return json.loads(cf.read_text(encoding="utf-8"))
        if not kd.api_key():
            raise SystemExit("DART_API_KEY is not set (use --railway-dart)")
        body = kd._get(f"{endpoint}.json", params).json() or {}
        CACHE_DIR.mkdir(parents=True, exist_ok=True)
        cf.write_text(json.dumps(body, ensure_ascii=False), encoding="utf-8")
        return body

    def corp_codes(self) -> dict:
        from src.markets import korea_dart as kd
        return kd._corp_codes()

    def company(self, corp_code: str) -> dict:
        return self.dart("company", {"corp_code": corp_code})

    def daily(self, symbol: str, start: date, end: date) -> dict[str, float]:
        k = (symbol, start, end)
        if k not in self._fmp_cache:
            from src.tools.api import _STABLE, _fmp_get
            rows = _fmp_get(f"{_STABLE}/historical-price-eod/non-split-adjusted",
                            {"symbol": symbol, "from": start.isoformat(), "to": end.isoformat()},
                            os.environ.get("FMP_API_KEY")) or []
            self._fmp_cache[k] = {r["date"]: float(r.get("adjClose") or r.get("close") or 0)
                                  for r in rows if isinstance(r, dict) and r.get("date")}
        return self._fmp_cache[k]


def _reports(src: Sources, corp_code: str, endpoint: str, as_of: date, codes: tuple[str, ...], extra: dict = None
             ) -> dict[str, dict]:
    """{period_end: {rows, rcept_no, name, period_end}} for each filed report of `codes` from as_of-4y to as_of."""
    out = {}
    for y in range(as_of.year - 4, as_of.year + 1):
        for rc in codes:
            pe = f"{y}-{_REPORT_END[rc]}"
            if pe > as_of.isoformat():
                continue
            body = src.dart(endpoint, {"corp_code": corp_code, "bsns_year": str(y), "reprt_code": rc, **(extra or {})})
            if str(body.get("status")) != "000":
                continue
            rows = body.get("list") or []
            if not rows:
                continue
            out[pe] = {"rows": rows, "rcept_no": rows[0].get("rcept_no"), "name": _REPORT_NAME[rc], "period_end": pe}
    return out


def _listing_of(src: Sources, code: str, corp_codes: dict) -> tuple[Optional[str], str]:
    """'005930' -> ('005930.KS', English name) from DART company.json corp_cls (Y KOSPI, K KOSDAQ)."""
    cc = (corp_codes.get(code) or {}).get("corp_code")
    if not cc:
        return None, ""
    info = src.company(cc)
    suf = {"Y": ".KS", "K": ".KQ"}.get(str(info.get("corp_cls") or ""))
    return (f"{code}{suf}" if suf else None), str(info.get("corp_name_eng") or info.get("corp_name") or code)


def resolve_stakes(src: Sources, rows: list[dict], corp_codes: dict, index: dict, self_code: str
                   ) -> tuple[list[dict], list[dict]]:
    """(listed stakes, unmarked) for one investment table."""
    listed, unmarked = [], []
    for r in parse_investments(rows):
        if not r["shares"] or r["shares"] <= 0:
            if r["book"]:
                unmarked.append({"name": r["name"], "stake_pct": r["pct"], "carrying_value": r["book"],
                                 "reason": "no share count filed (non-share interest: fund, partnership or LLC)"})
            continue
        if "우선주" in r["name"]:
            unmarked.append({"name": r["name"], "stake_pct": r["pct"], "carrying_value": r["book"],
                             "reason": "preferred holding: owner rule (d) resolves a preferred line through its common, "
                                       "not auto-priced"})
            continue
        fx = FOREIGN_LISTINGS.get(r["name"].strip())
        if fx:
            listed.append({**r, "listed": fx[0], "ccy": fx[1], "label": f"{r['name'].strip()} ({fx[0]})",
                           "dart_name": r["name"].strip(), "how": "owner-curated foreign listing"})
            continue
        code, how = match_investee(r["name"], index)
        if not code or code == self_code:
            unmarked.append({"name": r["name"].strip(), "stake_pct": r["pct"], "carrying_value": r["book"],
                             "reason": "unlisted" if not code else "own shares"})
            continue
        sym, eng = _listing_of(src, code, corp_codes)
        if not sym:
            unmarked.append({"name": r["name"].strip(), "stake_pct": r["pct"], "carrying_value": r["book"],
                             "reason": f"stock code {code} is not a KOSPI/KOSDAQ listing"})
            continue
        listed.append({**r, "listed": sym, "ccy": "KRW", "label": f"{eng} ({sym})", "dart_name": r["name"].strip(),
                       "how": how})
    return listed, unmarked


def build_one(src: Sources, ticker: str, as_of: date, window_months: Optional[int] = None) -> dict:
    """Build one holdco's template. `window_months` (default 36) is the discount window: the owner set 24 for the SK
    names on 2026-12-02 (`discount_measurement.owner_window`), and a rebuild keeps the window the owner chose."""
    window = int(window_months or WINDOW_MONTHS)
    corp_code, name = HOLDCOS[ticker]
    corp_codes = src.corp_codes()
    index = listed_index(corp_codes)
    inv = _reports(src, corp_code, "otrCprInvstmntSttus", as_of, ("11012", "11011"))
    bss = {}
    for pe, rep in _reports(src, corp_code, "fnlttSinglAcntAll", as_of, ("11013", "11012", "11014", "11011"),
                            {"fs_div": "OFS"}).items():
        nd = net_debt_from_bs(rep["rows"])
        if nd:
            bss[pe] = {**nd, "report": {k: rep[k] for k in ("rcept_no", "name", "period_end")}}
    shs = {}
    for pe, rep in _reports(src, corp_code, "stockTotqySttus", as_of, ("11012", "11011")).items():
        v = shares_outstanding(rep["rows"])
        if v:
            shs[pe] = v
    if not inv or not bss or not shs:
        return {"ticker": ticker, "error": "DART investments, separate balance sheet or share count unavailable"}
    tables = {pe: resolve_stakes(src, rep["rows"], corp_codes, index, ticker[:6]) for pe, rep in inv.items()}
    latest_pe = max(tables)
    scope = {pe: unlisted_book_share(*t) for pe, t in tables.items()}
    comparable = comparable_periods(scope, latest_pe)

    start = as_of - timedelta(days=31 * (max(window, WINDOW_MONTHS) + 2))
    syms = {s["listed"] for lst, _ in tables.values() for s in lst} | {ticker}
    series = {s: src.daily(s, start, as_of) for s in syms}
    usd = src.daily("USDKRW", start, as_of)
    ccy = {s["listed"]: s["ccy"] for lst, _ in tables.values() for s in lst}

    def _pricer(d: date):
        def price_of(sym: str) -> Optional[float]:
            px = close_on_or_before(series.get(sym) or {}, d)
            if px is None:
                return None
            if ccy.get(sym, "KRW") == "USD":
                fx = close_on_or_before(usd, d)
                return px * fx if fx else None
            return px
        return price_of

    def _sample(d: date) -> Optional[dict]:
        pe_i, tbl = latest_on_or_before(tables, d)
        _, bs = latest_on_or_before(bss, d)
        _, sh = latest_on_or_before(shs, d)
        hp = close_on_or_before(series[ticker], d)
        if not tbl or not bs or not sh or not hp:
            return None
        nav, rows, missing = nav_at(tbl[0], _pricer(d), bs["net_debt"])
        if not nav or nav <= 0:
            return None
        mcap = hp * sh
        return {"date": d.isoformat(), "discount": 1.0 - mcap / nav, "nav": nav, "market_cap": mcap,
                "holdco_price": hp, "shares": sh, "stake_table": pe_i, "unpriced": missing}

    all_samples = [s for s in (_sample(d) for d in month_ends(as_of, window)) if s]
    samples = [s for s in all_samples if s["stake_table"] in comparable]
    excluded = [s for s in all_samples if s["stake_table"] not in comparable]
    stats = discount_stats(samples)
    pe_now, (stakes_now, unmarked_now) = latest_on_or_before(tables, as_of)
    bs_pe, bs_now = latest_on_or_before(bss, as_of)
    cur = _sample(as_of)
    if not stats or not cur:
        return {"ticker": ticker, "error": "too few month-end samples to measure the discount", "samples": samples}
    price_now = _pricer(as_of)
    _, priced, missing = nav_at(stakes_now, price_now, bs_now["net_debt"])
    # A stake with no price today is reported, not valued: dropped from the template and listed as unmarked.
    keep = [s for s in stakes_now if s["listed"] not in missing]
    unmarked = unmarked_now + [{"name": s["dart_name"], "stake_pct": s["pct"], "carrying_value": s["book"],
                                "reason": f"listed as {s['listed']} but no price from FMP"} for s in stakes_now
                               if s["listed"] in missing]
    report = {k: inv[pe_now][k] for k in ("rcept_no", "name", "period_end")}
    tpl = build_template(ticker=ticker, name=name, as_of=as_of, report=report, stakes=keep, unmarked=unmarked,
                         bs=bs_now, bs_report=bs_now["report"], stats=stats,
                         current={k: cur[k] for k in ("date", "discount", "nav", "market_cap", "holdco_price", "shares")},
                         samples=samples, window_months=window)
    tpl["discount_measurement"]["scope"] = {
        "unlisted_book_share_by_table": {pe: (round(v, 4) if v is not None else None) for pe, v in sorted(scope.items())},
        "tolerance": SCOPE_TOLERANCE,
        "excluded_months": [{"date": s["date"], "stake_table": s["stake_table"], "discount": round(s["discount"], 4)}
                            for s in excluded],
    }
    if excluded:
        tpl["discount_source"] += (
            f" {len(excluded)} month(s) excluded as a different NAV scope (stake tables "
            f"{', '.join(sorted({s['stake_table'] for s in excluded}))}: unlisted share of carrying value more than "
            f"{SCOPE_TOLERANCE:.0%} from the latest table's {scope[latest_pe]:.0%}).")
    gav = sum(r["value"] for r in priced)
    nav_ps = cur["nav"] / cur["shares"]
    iv_ps = nav_ps * (1.0 - stats["median"])
    return {
        "ticker": ticker, "name": name, "template": tpl,
        "stake_table": [{"affiliate": r["label"], "listed": r["listed"], "shares": r["shares"], "stake_pct": r["pct"],
                         "price_krw": r["price_krw"], "value_krw": r["value"], "share_of_gav": r["value"] / gav}
                        for r in sorted(priced, key=lambda x: -x["value"])],
        "unmarked": unmarked, "gav": gav, "parent_net_debt": bs_now["net_debt"], "net_debt_detail": bs_now,
        "nav": cur["nav"], "shares": cur["shares"], "nav_per_share": nav_ps, "price": cur["holdco_price"],
        "discount": stats, "current_discount": cur["discount"], "iv_per_share": iv_ps,
        "iv_vs_price": iv_ps / cur["holdco_price"] - 1.0, "samples": samples, "excluded_samples": excluded,
        "scope": scope,
    }


def write_templates(results: list[dict], path: Path = TEMPLATES_PATH) -> None:
    """Insert / replace each holdco's entry; LF line endings and the file's two-space layout preserved."""
    doc = json.loads(path.read_bytes())
    note = ("v12 (2026-12-02): Korean chaebol holdcos (028260.KS Samsung C&T, 034730.KS SK Inc, 003550.KS LG Corp, "
            "402340.KS SK Square) built from DART by scripts/build_kr_holdco_templates.py and marked PROPOSED (owner "
            "to accept). Stakes are the filed SHARE COUNTS (shares_held, priced shares x last close), parent net debt "
            "is the dated separate-statement figure (net_debt_override), and each holdco_discount is that holdco's "
            "own 36-month median discount to the same-scope NAV (discount_measurement). Unlisted / unpriced "
            "investees are listed under `unmarked`, never valued. The engine values these four on the look-through "
            "alone (korea.lookthrough_only_methods) once the ticker is on FEATURE_RESOURCE_HOLDCO_TICKERS.")
    if not any(str(x).startswith("v12 (2026-12-02): Korean") for x in doc.get("_doc") or []):
        doc.setdefault("_doc", []).append(note)
        doc["version"] = max(int(doc.get("version") or 0), 12)
    for r in results:
        if r.get("template"):
            doc["templates"][r["ticker"]] = r["template"]
    with open(path, "wb") as fh:
        fh.write((json.dumps(doc, indent=2, ensure_ascii=False) + "\n").encode("utf-8"))


def _railway_dart_key() -> None:
    """DART_API_KEY from the Railway web service, into this process only (never printed)."""
    import subprocess
    out = subprocess.run(
        ["railway", "variables", "-s", os.environ.get("RAILWAY_SERVICE", "ai-hedge-fund"),
         "-p", os.environ.get("RAILWAY_PROJECT", "050389fd-bcb9-490c-899d-e6a32214ab3e"),
         "-e", os.environ.get("RAILWAY_ENVIRONMENT", "51c55952-3eaa-4827-a1ed-308b771e8a25"), "--json"],
        capture_output=True, text=True, shell=(os.name == "nt")).stdout
    key = (json.loads(out or "{}") or {}).get("DART_API_KEY")
    if not key:
        raise SystemExit("DART_API_KEY not found on the Railway service")
    os.environ["DART_API_KEY"] = key


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("tickers", nargs="*", default=list(HOLDCOS))
    ap.add_argument("--as-of", default=date.today().isoformat())
    ap.add_argument("--write", action="store_true", help="write the templates into holdco_sotp_templates.json")
    ap.add_argument("--report", help="write the full build report (stake tables, samples) to this JSON path")
    ap.add_argument("--railway-dart", action="store_true", help="read DART_API_KEY from Railway in-process")
    ap.add_argument("--refresh", action="store_true", help="ignore the on-disk DART cache")
    a = ap.parse_args()
    try:
        from dotenv import load_dotenv
        load_dotenv(ROOT / ".env.local", override=False)
    except Exception:                                      # noqa: BLE001
        pass
    os.environ.pop("DATABASE_URL", None)
    if a.railway_dart:
        _railway_dart_key()
    as_of = date.fromisoformat(a.as_of)
    src = Sources(refresh=a.refresh)
    results = [build_one(src, t, as_of) for t in a.tickers]
    for r in results:
        if r.get("error"):
            print(f"{r['ticker']}: NOT BUILT -- {r['error']}")
            continue
        d = r["discount"]
        print(f"\n{r['ticker']} {r['name']}: GAV {r['gav'] / 1e12:,.2f}tn, parent net debt "
              f"{r['parent_net_debt'] / 1e12:,.2f}tn, NAV {r['nav'] / 1e12:,.2f}tn = {r['nav_per_share']:,.0f}/sh "
              f"vs price {r['price']:,.0f}")
        print(f"  discount: median {d['median']:.1%} (IQR {d['p25']:.1%}-{d['p75']:.1%}, range {d['min']:.1%}-"
              f"{d['max']:.1%}, n={d['n']}); today {r['current_discount']:.1%} -> IV {r['iv_per_share']:,.0f} "
              f"({r['iv_vs_price']:+.1%})")
        for s in r["stake_table"]:
            print(f"  {s['affiliate']:<48} {s['shares']:>15,.0f} {('%.2f%%' % (s['stake_pct'] * 100)) if s['stake_pct'] is not None else '   n/a':>8} "
                  f"{s['value_krw'] / 1e12:>8,.2f}tn {s['share_of_gav']:>6.1%}")
        print(f"  unmarked: {len(r['unmarked'])} investees, book KRW "
              f"{sum((u.get('carrying_value') or 0) for u in r['unmarked']) / 1e12:,.2f}tn")
    if a.report:
        Path(a.report).write_text(json.dumps(results, ensure_ascii=False, indent=1, default=str), encoding="utf-8")
    if a.write:
        write_templates([r for r in results if not r.get("error")])
        print(f"\nwrote {sum(1 for r in results if not r.get('error'))} template(s) to {TEMPLATES_PATH}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
