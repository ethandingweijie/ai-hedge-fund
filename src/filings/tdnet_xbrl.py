"""The TDnet 決算短信 (kessan tanshin) summary iXBRL, read without an LLM.

Shared by the filing-facts phase (actuals, share counts) and the Japan guidance work (the company's full-year
forecast, 通期業績予想). One function, `parse_tdnet_summary_xbrl(zip_bytes) -> dict`, so the two never parse the
same document two ways.

What the summary carries (probed 2026-12-01 on four filers, all Q2 FY2027/3 tanshin released in November 2026):

  * IFRS (Toyota 7203.T, Sony 6758.T; file tse-scedifsy-*): elements end in "IFRS" -- OperatingRevenuesIFRS or
    NetSalesIFRS, OperatingIncomeIFRS, ProfitBeforeTaxIFRS, ProfitAttributableToOwnersOfParentIFRS,
    EquityAttributableToOwnersOfParentIFRS, TotalEquityIFRS, BasicEarningsPerShareIFRS.
  * J-GAAP (Nintendo 7974.T; tse-scedjpsy-*): no suffix -- NetSales, OperatingIncome, OrdinaryIncome,
    ProfitAttributableToOwnersOfParent, OwnersEquity (株主資本 + accumulated OCI: the parent's equity), NetAssets
    (which includes minorities and subscription rights), NetIncomePerShare.
  * J-GAAP bank (MUFG 8306.T; tse-scedjpsm-*): OrdinaryRevenuesBK instead of net sales (kept apart: a bank's
    ordinary revenues are not the revenue a data provider reports), otherwise the J-GAAP names.
  * Shares (all but Sony, whose summary omits them): NumberOfIssuedAndOutstandingSharesAtTheEndOfFiscalYear
    IncludingTreasuryStock, NumberOfTreasuryStockAtTheEndOfFiscalYear, AverageNumberOfShares.
  * Contexts: CurrentAccumulatedQ2Duration_ConsolidatedMember_ResultMember (the half year to date),
    PriorYearInstant_* (the last fiscal year end), CurrentYearDuration_ConsolidatedMember_ForecastMember (the
    full-year forecast; Lower/UpperMember when the company gives a range), NextYearDuration_* in a Q4 release.
  * Amounts carry scale="6" (millions of yen) and sign="-" for a negative.

US-GAAP filers (a few: names ending "US") are handled by the same suffix rule but were NOT probed.
"""
from __future__ import annotations

import calendar
import html
import io
import re
import unicodedata
import zipfile
from datetime import date
from typing import Any, Optional

_FACT_RE = re.compile(r"<ix:(nonFraction|nonNumeric)\b([^>]*)>(.*?)</ix:\1>", re.S | re.I)
_ATTR_RE = re.compile(r'([\w:.-]+)\s*=\s*"([^"]*)"')
_TAG_RE = re.compile(r"<[^>]+>")
_SUFFIX_RE = re.compile(r"(IFRS|US|BK|IN)$")
_CTX_RE = re.compile(r"^(Current|Prior|Next)(Year|AccumulatedQ([1-3]))(Duration|Instant)(.*)$")

#: canonical field -> element stems (the name with the tse-ed-t: prefix and the basis suffix removed)
_STEMS: dict[str, tuple[str, ...]] = {
    "revenue": ("NetSales", "OperatingRevenues", "Revenue", "Revenues", "Sales", "NetRevenue", "NetRevenues"),
    "ordinary_revenues": ("OrdinaryRevenues",),
    "operating_income": ("OperatingIncome", "OperatingProfit"),
    "ordinary_income": ("OrdinaryIncome",),
    "pretax_income": ("ProfitBeforeTax", "IncomeBeforeIncomeTaxes", "IncomeBeforeIncomeTaxesAndEquityInEarnings"),
    "net_income": ("ProfitAttributableToOwnersOfParent", "NetIncomeAttributableToOwnersOfParent",
                   "NetIncomeAttributableToShareholdersOfParent", "NetIncomeAttributableToParent"),
    "net_income_nonconsolidated": ("NetIncome",),
    "equity": ("EquityAttributableToOwnersOfParent", "OwnersEquity", "ShareholdersEquity",
               "EquityAttributableToShareholdersOfParent", "TotalShareholdersEquity"),
    "total_equity": ("TotalEquity", "NetAssets"),
    "total_assets": ("TotalAssets",),
    "eps": ("BasicEarningsPerShare", "NetIncomePerShare"),
    "shares_issued": ("NumberOfIssuedAndOutstandingSharesAtTheEndOfFiscalYearIncludingTreasuryStock",),
    "shares_treasury": ("NumberOfTreasuryStockAtTheEndOfFiscalYear",),
    "shares_average": ("AverageNumberOfShares",),
}
_STEM_TO_FIELD = {s: f for f, stems in _STEMS.items() for s in stems}
_SHARE_FIELDS = ("shares_issued", "shares_treasury", "shares_average")


def _month_end(y: int, m: int) -> date:
    return date(y, m, calendar.monthrange(y, m)[1])


def _shift_months(d: date, months: int) -> date:
    """`d` (a month end) moved by `months`, landing on that month's end."""
    total = d.year * 12 + (d.month - 1) + months
    return _month_end(total // 12, total % 12 + 1)


def _num(text: str, attrs: dict) -> Optional[float]:
    t = unicodedata.normalize("NFKC", html.unescape(_TAG_RE.sub("", text or ""))).strip()
    fmt = (attrs.get("format") or "").lower()
    if not t:
        return None
    if "zero" in fmt or t in ("-", "―", "－", "—"):
        return 0.0
    if "numcommadecimal" in fmt:
        t = t.replace(".", "").replace(" ", "").replace(",", ".")
    else:
        t = t.replace(",", "").replace(" ", "")
    neg = t.startswith(("△", "▲", "-"))
    t = t.lstrip("△▲-")
    try:
        v = float(t)
    except ValueError:
        return None
    try:
        v *= 10 ** int(attrs.get("scale") or 0)
    except ValueError:
        pass
    if attrs.get("sign") == "-" or neg:
        v = -v
    return v


def _stem(name: str) -> str:
    local = name.split(":", 1)[-1]
    return _SUFFIX_RE.sub("", local) if local not in _STEM_TO_FIELD else local


def _basis(names: list[str], zip_names: list[str]) -> Optional[str]:
    for n in zip_names:
        low = n.lower()
        if "scedif" in low:
            return "IFRS"
        if "scedus" in low:
            return "US GAAP"
        if "scedjp" in low:
            return "J-GAAP"
    if any(n.endswith("IFRS") for n in names):
        return "IFRS"
    if any(n.endswith("US") for n in names):
        return "US GAAP"
    return "J-GAAP" if names else None


def _summary_html(zf: zipfile.ZipFile) -> tuple[Optional[str], Optional[str]]:
    names = zf.namelist()
    cands = [n for n in names if "summary" in n.lower() and n.lower().endswith((".htm", ".html"))]
    cands = cands or [n for n in names if n.lower().endswith("ixbrl.htm")]
    if not cands:
        return None, None
    n = sorted(cands, key=len)[0]
    return n, zf.read(n).decode("utf-8", "replace")


def _parse_date_jp(s: str) -> Optional[str]:
    t = unicodedata.normalize("NFKC", html.unescape(_TAG_RE.sub("", s or ""))).strip()
    m = re.search(r"(\d{4})\s*[年/-]\s*(\d{1,2})\s*[月/-]\s*(\d{1,2})", t)
    if not m:
        return None
    try:
        return date(int(m.group(1)), int(m.group(2)), int(m.group(3))).isoformat()
    except ValueError:
        return None


def parse_tdnet_summary_xbrl(zip_bytes: bytes, fy_end_hint: Optional[str] = None) -> dict:
    """Everything the summary states, normalised. Never raises: an unreadable zip returns {"error": ...}.

    `fy_end_hint` ("YYYY-MM", from the TDnet title via japan_filings.classify_title) is used only when the
    summary has no FiscalYearEnd element (Sony's does not).

    {
      "basis": "IFRS" | "J-GAAP" | "US GAAP", "currency": "JPY", "document": <summary file name>,
      "filing_date": "YYYY-MM-DD", "fiscal_year_end": "YYYY-MM-DD", "quarter": 1-4,
      "period_end": <end of the period this release reports>, "period_months": 3/6/9/12,
      "consolidated": bool,
      "actuals":  {field: {"value", "period_end", "months"}}            # this release's period (flows) / date (stocks)
      "prior":    {field: {"value", "period_end", "months"}}            # the comparatives (prior period, prior year end)
      "forecast": {field: {"value", "period_end", "months": 12, "low"?, "high"?}} | {}  # full-year 通期業績予想
      "forecast_revised": bool | None,                                  # 業績予想の修正 flagged in this release
      "dividend_forecast": {"annual": float} | {},
      "shares": {"issued", "treasury", "outstanding", "as_of", "average", "average_months"} (keys present when filed),
      "facts": [ {field, value, period_end, months, kind, consolidated, element, context} ... ]   # every fact read
    }
    Values are in yen (scale applied), shares in shares, per-share figures in yen.
    """
    try:
        zf = zipfile.ZipFile(io.BytesIO(zip_bytes))
    except Exception as exc:                               # noqa: BLE001
        return {"error": f"not a zip: {type(exc).__name__}"}
    doc, body = _summary_html(zf)
    if not body:
        return {"error": "no summary iXBRL in the zip"}

    raw: list[tuple[str, str, dict, str]] = []             # (kind, name, attrs, text)
    for m in _FACT_RE.finditer(body):
        attrs = dict(_ATTR_RE.findall(m.group(2)))
        raw.append((m.group(1).lower(), attrs.get("name", ""), attrs, m.group(3)))

    def _text(local: str) -> Optional[str]:
        for kind, name, attrs, text in raw:
            if name.split(":", 1)[-1] == local:
                return text
        return None

    fye = _parse_date_jp(_text("FiscalYearEnd") or "")
    if not fye:
        t = unicodedata.normalize("NFKC", _TAG_RE.sub("", _text("FiscalYearEnd") or "")).strip()
        fye = t[:10] if re.match(r"\d{4}-\d{2}-\d{2}", t) else None
    if not fye and fy_end_hint:
        # Sony's summary carries no FiscalYearEnd element; the TDnet title does ("2027年3月期" -> 2027-03).
        mh = re.match(r"(\d{4})-(\d{1,2})", str(fy_end_hint))
        if mh:
            fye = _month_end(int(mh.group(1)), int(mh.group(2))).isoformat()
    try:
        quarter = int(float(_num(_text("QuarterlyPeriod") or "", {}) or 4))
    except (TypeError, ValueError):
        quarter = 4
    quarter = quarter if quarter in (1, 2, 3, 4) else 4
    fy_end = date.fromisoformat(fye) if fye else None
    names = [n.split(":", 1)[-1] for _, n, _, _ in raw]
    currencies = {a.get("unitRef") for k, n, a, _ in raw if k == "nonfraction" and a.get("unitRef")
                  and "per" not in a.get("unitRef", "").lower() and a.get("unitRef") not in ("Pure", "Shares")}
    out: dict[str, Any] = {
        "basis": _basis(names, zf.namelist()), "currency": (sorted(currencies)[0] if len(currencies) == 1 else
                                                            ("JPY" if "JPY" in currencies else None)),
        "document": doc, "filing_date": _parse_date_jp(_text("FilingDate") or ""),
        "fiscal_year_end": fye, "quarter": quarter,
        "actuals": {}, "prior": {}, "forecast": {}, "dividend_forecast": {}, "shares": {}, "facts": [],
        "forecast_revised": None,
    }
    if fy_end:
        cur_end = fy_end if quarter == 4 else _shift_months(fy_end, -(12 - 3 * quarter))
        out["period_end"] = cur_end.isoformat()
        out["period_months"] = 12 if quarter == 4 else 3 * quarter
    else:
        cur_end = None
        out["period_end"], out["period_months"] = None, None
    rev = _text("CorrectionOfConsolidatedFinancialForecastInThisQuarter") or _text(
        "CorrectionOfFinancialForecastInThisQuarter")
    if rev is not None:
        t = unicodedata.normalize("NFKC", _TAG_RE.sub("", rev)).strip()
        out["forecast_revised"] = True if t.startswith("有") else (False if t.startswith("無") else None)

    for kind, name, attrs, text in raw:
        if kind != "nonfraction":
            continue
        local = name.split(":", 1)[-1]
        stem = _stem(local)
        ctx = attrs.get("contextRef", "")
        m = _CTX_RE.match(ctx)
        if not m:
            continue
        when, span, qn, dur, members = m.group(1), m.group(2), m.group(3), m.group(4), m.group(5)
        if stem == "DividendPerShare":
            if "AnnualMember" in members and "ForecastMember" in members and when in ("Current", "Next"):
                v = _num(text, attrs)
                if v is not None:
                    out["dividend_forecast"]["annual"] = v
            continue
        field = _STEM_TO_FIELD.get(stem)
        if not field:
            continue
        v = _num(text, attrs)
        if v is None:
            continue
        consolidated = "NonConsolidatedMember" not in members
        if "ForecastMember" in members:
            fkind = "forecast"
        elif "LowerMember" in members:
            fkind = "forecast_low"
        elif "UpperMember" in members:
            fkind = "forecast_high"
        else:
            fkind = "actual"
        # the period this context covers
        months = None if dur == "Instant" else (12 if span == "Year" else 3 * int(qn))
        end = None
        if fy_end:
            if span == "Year":
                end = {"Current": fy_end, "Prior": _shift_months(fy_end, -12),
                       "Next": _shift_months(fy_end, 12)}[when]
                if when == "Current" and fkind == "actual" and quarter != 4:
                    # a CurrentYear instant in a quarterly release is the period end, not the fiscal year end
                    end = cur_end if dur == "Instant" else fy_end
            else:
                base = _shift_months(fy_end, -(12 - 3 * int(qn)))
                end = base if when == "Current" else _shift_months(base, -12 if when == "Prior" else 12)
        fact = {"field": field, "value": v, "period_end": end.isoformat() if end else None, "months": months,
                "kind": fkind, "consolidated": consolidated, "element": local, "context": ctx}
        out["facts"].append(fact)

    def _pick(pred) -> dict:
        """field -> fact, consolidated preferred over non-consolidated."""
        res: dict = {}
        for f in out["facts"]:
            if not pred(f):
                continue
            cur = res.get(f["field"])
            if cur is None or (f["consolidated"] and not cur["consolidated"]):
                res[f["field"]] = f
        return res

    cur_iso = out["period_end"]
    acts = _pick(lambda f: f["kind"] == "actual" and f["period_end"] == cur_iso)
    prior = _pick(lambda f: f["kind"] == "actual" and f["period_end"] and cur_iso and f["period_end"] < cur_iso)
    fc_end = None
    if fy_end:
        fc_end = (_shift_months(fy_end, 12) if quarter == 4 else fy_end).isoformat()
    fcs = _pick(lambda f: f["kind"] == "forecast" and f["months"] == 12 and f["period_end"] == fc_end)
    lows = _pick(lambda f: f["kind"] == "forecast_low" and f["months"] == 12 and f["period_end"] == fc_end)
    highs = _pick(lambda f: f["kind"] == "forecast_high" and f["months"] == 12 and f["period_end"] == fc_end)

    def _slim(f: dict) -> dict:
        return {"value": f["value"], "period_end": f["period_end"], "months": f["months"],
                "consolidated": f["consolidated"]}

    out["actuals"] = {k: _slim(f) for k, f in acts.items() if k not in _SHARE_FIELDS}
    out["prior"] = {k: _slim(f) for k, f in prior.items() if k not in _SHARE_FIELDS}
    out["consolidated"] = any(f["consolidated"] for f in acts.values() if f["field"] not in _SHARE_FIELDS) \
        if acts else None
    fc: dict = {k: _slim(f) for k, f in fcs.items() if k not in _SHARE_FIELDS}
    for k in set(lows) | set(highs):
        if k in _SHARE_FIELDS:
            continue
        lo, hi = lows.get(k), highs.get(k)
        entry = fc.setdefault(k, {"value": None, "period_end": fc_end, "months": 12,
                                  "consolidated": (lo or hi)["consolidated"]})
        entry["low"] = lo["value"] if lo else None
        entry["high"] = hi["value"] if hi else None
        if entry["value"] is None and lo and hi:
            entry["value"] = (lo["value"] + hi["value"]) / 2.0
    out["forecast"] = fc

    sh = acts
    issued, treasury, avg = sh.get("shares_issued"), sh.get("shares_treasury"), sh.get("shares_average")
    shares: dict = {}
    if issued:
        shares["issued"] = issued["value"]
        shares["as_of"] = issued["period_end"]
    if treasury:
        shares["treasury"] = treasury["value"]
    if issued and treasury:
        shares["outstanding"] = issued["value"] - treasury["value"]
    if avg:
        shares["average"] = avg["value"]
        shares["average_months"] = avg["months"]
    out["shares"] = shares
    return out
