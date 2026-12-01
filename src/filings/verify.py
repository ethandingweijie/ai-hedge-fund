"""A citation is `verified` only when its number matched a filed figure (owner D1, 2026-12-01).

Before this, two places marked citations verified without comparing anything: the registry prompt told the
model to tag statement figures `verified=true` when a filing was named, and the citation auditor's Phase 0 set
`verified=True` on any claim containing a financial keyword ("revenue", "margin", ...). Both are gone. Now:

  match_claim(entry, filing_facts) -> the matched fact or None

A claim matches when (1) it names a metric family the filing states (revenue / net income / operating income /
equity / shares), (2) a number in it, with its scale word (bn, billion, m, million, trillion, 億, 兆, 万), is
within 0.5% of the filed value, and (3) the claim (or its date) names the same fiscal year as the filed period.
No period, no match: a figure without a period cannot be tied to one filing. A currency symbol that is not the
filing's currency is no match either.

`verification` labels: matched_filing | matched_server_citation | unmatched | not_numeric.
"""
from __future__ import annotations

import re
import unicodedata
from datetime import date
from typing import Any, Optional

TOL = 0.005

_FAMILIES: dict[str, tuple[str, ...]] = {
    "revenue": ("revenue", "revenues", "net sales", "sales", "turnover", "top line", "売上", "営業収益", "營收", "营收",
                "营业收入"),
    "net_income": ("net income", "net profit", "profit attributable", "net earnings", "attributable to owners",
                   "attributable to shareholders", "純利益", "当期利益", "净利润", "淨利"),
    "operating_income": ("operating income", "operating profit", "ebit ", "営業利益", "营业利润"),
    "equity": ("shareholders' equity", "stockholders' equity", "shareholders equity", "stockholders equity",
               "total equity", "book value", "equity attributable", "純資産", "股东权益"),
    "shares": ("shares outstanding", "outstanding shares", "share count", "shares in issue", "発行済", "股本"),
}
_SCALE = {"trillion": 1e12, "tn": 1e12, "t": 1e12, "billion": 1e9, "bn": 1e9, "b": 1e9, "million": 1e6, "mn": 1e6,
          "mm": 1e6, "m": 1e6, "thousand": 1e3, "k": 1e3, "兆": 1e12, "億": 1e8, "亿": 1e8, "万": 1e4, "萬": 1e4,
          "百万": 1e6, "百萬": 1e6}
_NUM_RE = re.compile(
    r"(?P<cur>US\$|\$|¥|￥|JPY|USD|RMB|CNY|HK\$|HKD|€|£)?\s*"
    r"(?P<num>\d{1,3}(?:,\d{3})+(?:\.\d+)?|\d+(?:\.\d+)?)\s*"
    r"(?P<scale>trillion|billion|million|thousand|tn|bn|mn|mm|百万|百萬|兆|億|亿|万|萬|[tbmk](?![a-z]))?",
    re.I)
_CUR_CODE = {"US$": "USD", "$": "USD", "USD": "USD", "¥": "JPY", "￥": "JPY", "JPY": "JPY", "RMB": "CNY",
             "CNY": "CNY", "HK$": "HKD", "HKD": "HKD", "€": "EUR", "£": "GBP"}
_YEAR_RE = re.compile(r"(?:FY\s?|fiscal\s+(?:year\s+)?)?(20\d{2})(?:年)?", re.I)


def _numbers(text: str) -> list[tuple[float, Optional[str]]]:
    out = []
    t = unicodedata.normalize("NFKC", text or "")
    for m in _NUM_RE.finditer(t):
        raw = m.group("num").replace(",", "")
        try:
            v = float(raw)
        except ValueError:
            continue
        sc = (m.group("scale") or "").lower()
        if sc:
            v *= _SCALE.get(sc, _SCALE.get(m.group("scale") or "", 1.0))
        # a bare four-digit year is not an amount
        if not sc and not m.group("cur") and re.fullmatch(r"(19|20)\d{2}", raw):
            continue
        cur = m.group("cur")
        out.append((v, _CUR_CODE.get(cur.upper() if cur and cur.isalpha() else cur) if cur else None))
    return out


def _years(text: str) -> set[int]:
    return {int(y) for y in _YEAR_RE.findall(unicodedata.normalize("NFKC", text or ""))}


def _fy_years(period_end: Optional[str], fy: Any = None) -> set[int]:
    """The year labels a filed period answers to: its end year, the filer's fiscal-year tag, and -- for a fiscal
    year closing in the first quarter (Japan's March year end) -- the year it began, which some write as FY."""
    out: set[int] = set()
    try:
        d = date.fromisoformat(str(period_end)[:10])
        out.add(d.year)
        if d.month <= 3:
            out.add(d.year - 1)
    except (TypeError, ValueError):
        pass
    try:
        if fy:
            out.add(int(fy))
    except (TypeError, ValueError):
        pass
    return out


def _families(claim: str) -> list[str]:
    c = " " + unicodedata.normalize("NFKC", claim or "").lower() + " "
    return [f for f, kws in _FAMILIES.items() if any(k in c for k in kws)]


def has_number(claim: str) -> bool:
    return bool(_numbers(claim))


def match_claim(entry: dict, filing_facts: Optional[dict]) -> Optional[dict]:
    """The filed fact a citation's number matches (same metric family, same fiscal year, within 0.5%), or None."""
    rec = filing_facts or {}
    if not rec:
        return None
    claim = str(entry.get("claim") or "")
    fams = _families(claim)
    nums = _numbers(claim)
    if not fams or not nums:
        return None
    claim_years = _years(claim) | _years(str(entry.get("date") or ""))
    filed_ccy = str(rec.get("currency") or "").upper() or None
    for fam in fams:
        if fam == "shares":
            sh = rec.get("shares") or {}
            cands = ([{"value": sh.get("outstanding"), "period_end": sh.get("as_of"), "months": None,
                       "concept": "shares outstanding"}] if sh.get("outstanding") else [])
        else:
            cands = list((rec.get("facts") or {}).get(fam) or [])
        for fact in cands:
            fv = fact.get("value")
            if not isinstance(fv, (int, float)) or not fv:
                continue
            if not (claim_years & _fy_years(fact.get("period_end"), fact.get("fy"))):
                continue
            for v, ccy in nums:
                if fam != "shares" and ccy and filed_ccy and ccy != filed_ccy:
                    continue
                if abs(v - float(fv)) / abs(float(fv)) <= TOL:
                    return {"field": fam, "value": float(fv), "claimed": v, "period_end": fact.get("period_end"),
                            "concept": fact.get("concept"), "doc_id": rec.get("doc_id"), "url": rec.get("url"),
                            "form": rec.get("form"), "source": rec.get("source")}
    return None


def source_label(rec: dict) -> str:
    form = rec.get("form") or ""
    if rec.get("source") == "sec_companyfacts":
        return f"{rec.get('entity') or rec.get('ticker') or ''} Form {form} (SEC EDGAR, acc: {rec.get('doc_id')})".strip()
    if rec.get("source") == "tdnet_summary":
        return f"{rec.get('ticker') or ''} {form} (TDnet, {rec.get('filed') or ''})".strip()
    return str(rec.get("source") or "filing")


def apply_to_state(state: dict) -> dict:
    """Apply D1 to every citation list a run publishes: the primary registry (state["data"]["citation_registry"]),
    each ticker's registry in deep_research_map, and the brief's footnotes. Records the counts per ticker on
    state["data"]["citation_verification"]. Never raises."""
    try:
        data = state.get("data") or {}
        facts = data.get("filing_facts") or {}
        primary = data.get("primary_ticker") or (data.get("tickers") or [None])[0]
        out = data.setdefault("citation_verification", {})
        reg = data.get("citation_registry")
        if isinstance(reg, list):
            out[primary] = apply_verification(reg, facts.get(primary))
        for t, res in (data.get("deep_research_map") or {}).items():
            r = (res or {}).get("citation_registry") if isinstance(res, dict) else None
            if isinstance(r, list) and r is not reg:
                out[t] = apply_verification(r, facts.get(t))
        fn = data.get("industry_footnotes")
        if isinstance(fn, list):
            apply_verification(fn, facts.get(primary))
        return out
    except Exception:                                      # noqa: BLE001
        return {}


def apply_verification(registry: list[dict], filing_facts: Optional[dict]) -> dict:
    """Re-mark every registry entry under D1, in place. Returns counts by `verification` label.

    A server-harvested web citation (verification == 'matched_server_citation') keeps its status: the API
    resolved the URL and the quoted span, which is a different thing from a filed figure and is labelled so.
    Every other entry is verified only when match_claim finds its number in the filing."""
    counts: dict[str, int] = {}
    for e in registry or []:
        if not isinstance(e, dict):
            continue
        if e.get("verification") == "matched_server_citation":
            e["verified"] = True
        else:
            hit = match_claim(e, filing_facts)
            if hit:
                e["verified"] = True
                e["verification"] = "matched_filing"
                e["matched_fact"] = {k: hit[k] for k in ("field", "value", "period_end", "concept", "doc_id")}
                e["source_type"] = e.get("source_type") or "regulatory_filing"
                if not e.get("url") and hit.get("url"):
                    e["url"] = hit["url"]
                e["source_document"] = source_label(filing_facts or {})
            else:
                e["verified"] = False
                e["verification"] = "unmatched" if has_number(str(e.get("claim") or "")) else "not_numeric"
        counts[e["verification"]] = counts.get(e["verification"], 0) + 1
    return counts
