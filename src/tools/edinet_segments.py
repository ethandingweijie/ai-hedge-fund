"""Segment footnote for a Tokyo listing, from the EDINET 有価証券報告書 (annual securities report).

The statutory annual report is filed to EDINET (金融庁) as inline XBRL, and EDINET API v2 serves the same facts as
a CSV (``type=5``): one row per fact, with the element, the context, the unit and the value. The reportable-segment
note (セグメント情報) is tagged there with ordinary dimensional contexts, so no PDF geometry is involved:

    jpigp_cor:NetSalesIFRS | CurrentYearDuration_jpcrp030000-asr_E01777-000MusicReportableSegmentMember | JPY | 2120110000000

Values are raw XBRL facts -- already in units of the currency, never 百万円 / 千円 -- and the currency is the fact's
own unit (``JPY``), never a default. The member names are company-specific, so their English labels come from the
filing's own label linkbase (``type=1``, ``*_lab-en.xml``), with the Japanese label beside them; when that file
cannot be read the CamelCase member name is the fallback.

What the parser reads, for the current fiscal year:

* segment revenue -- the note's segment revenue line (external + inter-segment, as the filer presents it; the
  external and inter-segment parts are carried beside it where tagged);
* segment profit -- the filer's own measure, in order of preference: operating profit (Sony, Toyota, Honda);
  "segment profit" as the filer defines it (Hitachi: adjusted EBITA); profit attributable to owners of the parent
  (the trading houses report segment NET income, an equity-level measure that must never be grossed up to EBIT);
* gross profit, equity-method income and segment assets where tagged;
* the consolidated revenue, for the reconciliation check.

A map is rejected (None, with the reason in ``last_reason``) when it has fewer than two reportable segments, when a
segment carries no revenue (Mitsubishi Corp. tags only gross profit, equity-method income and net income -- the
revenue is reported missing, never estimated), when the facts carry no currency unit, or when neither the external
revenue sum nor the segment revenue sum is within 5% of consolidated revenue.

Downloads are cached on disk (``.cache/edinet``; ``EDINET_CACHE_DIR`` overrides) and EDINET calls are spaced
(``_MIN_INTERVAL_S``). EDINET_SEGMENTS=off turns the whole Japanese segment route back to what it was before this
module (golden replays pin it off). Best effort throughout: any failure returns None and never fails a run.

SEC fallback. Toyota, Sony and Honda also file a 20-F, and ``sec_adr_fallback`` tries it when EDINET yields nothing
-- but only when the result passes checks the SEC parser itself does not make for these filers: the currency came
from the filing's units (the parser defaults to USD, which labelled Toyota's yen as dollars), every segment sits on a
business-segment axis (ORIX's 20-F parses to revenue types and POSCO's to customer subtotals; Toyota's to a
"revenue flow" axis), and the segment revenue reconciles to consolidated revenue within 5%.
"""
from __future__ import annotations

import csv
import io
import json
import logging
import os
import re
import threading
import time
import zipfile
from datetime import date, timedelta
from pathlib import Path
from typing import Callable, Optional

logger = logging.getLogger(__name__)

EDINET_DOC_API = "https://api.edinet-fsa.go.jp/api/v2/documents/{doc_id}"
EDINET_LIST_API = "https://api.edinet-fsa.go.jp/api/v2/documents.json"
_UA = "Mozilla/5.0 (research client; filings resolver)"
_MIN_INTERVAL_S = 0.25
_TOLERANCE = 0.05

_CACHE_DIR = Path(os.environ.get(
    "EDINET_CACHE_DIR", Path(__file__).resolve().parents[2] / ".cache" / "edinet"))

_LAST_REASON: dict[str, str] = {}
_MEM: dict[tuple[str, str], Optional[dict]] = {}
_RATE_LOCK = threading.Lock()
_LAST_CALL = [0.0]


def enabled() -> bool:
    return os.environ.get("EDINET_SEGMENTS", "on").strip().lower() not in ("0", "off", "false", "no")


def last_reason(ticker: str) -> str:
    return _LAST_REASON.get(ticker, "")


# ── CSV facts ───────────────────────────────────────────────────────────────

#: The taxonomy prefix EDINET writes inside a context id: ``jpcrp030000-asr_``.
_SCHEMA_PREFIX_RE = re.compile(r"jp[a-z]+\d{6}-[a-z]+_")
#: A company-specific member carries the filer's EDINET code: ``E01777-000MusicReportableSegmentMember``.
_COMPANY_MEMBER_RE = re.compile(r"^E\d{5}-\d{3}(.+)$")
_NIL = {"", "－", "-", "―", "—", "△"}

#: Standard (taxonomy) members of the segment note.
_OTHER_MEMBERS = {
    "OtherReportableSegmentsMember",
    "OperatingSegmentsNotIncludedInReportableSegmentsAndOtherRevenueGeneratingBusinessActivitiesMember",
}
_TOTAL_MEMBERS = {"ReportableSegmentsMember", "TotalOfReportableSegmentsAndOthersMember"}
_RECONCILING_MEMBERS = {"ReconcilingItemsMember"}
_SEGMENT_MARKERS = _OTHER_MEMBERS | _TOTAL_MEMBERS | _RECONCILING_MEMBERS
#: Company members that reconcile rather than report a business. "Corporate" only as the whole name or a cost
#: centre: Marubeni's "Next Generation Corporate Development" is a reportable segment with revenue.
_RECONCILING_NAME_RE = re.compile(
    r"Eliminat|Adjustment|Reconcil|Unallocat|HeadOffice|"
    r"^Corporate(?:Expenses?|Costs?|Items?|AndOthers?|Assets)?(?:ReportableSegment)?Member$", re.I)


def _num(v: str) -> Optional[float]:
    s = (v or "").strip().replace(",", "")
    if s in _NIL:
        return None
    try:
        return float(s)
    except ValueError:
        return None


def read_csv_zip(blob: bytes) -> Optional[tuple[str, list[list[str]]]]:
    """(csv file name, rows) of the annual report's main CSV (``jpcrp*-asr-*``) inside a type=5 zip."""
    try:
        z = zipfile.ZipFile(io.BytesIO(blob))
    except zipfile.BadZipFile:
        return None
    names = [n for n in z.namelist() if n.endswith(".csv") and "/jpcrp" in ("/" + n.split("XBRL_TO_CSV/")[-1])]
    names = [n for n in names if "-asr-" in n] or names
    if not names:
        return None
    raw = z.read(names[0])
    for enc in ("utf-16", "utf-8-sig", "cp932"):
        try:
            text = raw.decode(enc)
            break
        except UnicodeDecodeError:
            continue
    else:
        return None
    rows = list(csv.reader(io.StringIO(text), delimiter="\t"))
    return names[0], rows


def _context(ctx: str) -> Optional[tuple[str, list[str]]]:
    """``CurrentYearDuration_jpcrp030000-asr_E01777-000XMember`` -> ("CurrentYearDuration", ["E01777-000XMember"])."""
    base, _, rest = (ctx or "").partition("_")
    rest = _SCHEMA_PREFIX_RE.sub("", rest)
    members = [m for m in rest.split("_") if m] if rest else []
    return base, members


def facts_from_rows(rows: list[list[str]]) -> list[dict]:
    """Rows of an EDINET XBRL-to-CSV file as facts: {element, local, context, members, unit, value}."""
    out = []
    for r in rows[1:] if rows else []:
        if len(r) < 9:
            continue
        val = _num(r[8])
        if val is None:
            continue
        base, members = _context(r[2])
        out.append({"element": r[0], "local": r[0].split(":")[-1], "label_ja": r[1], "context": base,
                    "members": members, "unit": (r[6] or "").strip(), "value": val})
    return out


def _member_local(m: str) -> tuple[str, bool]:
    mm = _COMPANY_MEMBER_RE.match(m)
    return (mm.group(1), True) if mm else (m, False)


def _camel_name(local: str) -> str:
    s = re.sub(r"(?:Reportable)?Segments?Member$|Member$", "", local)
    s = re.sub(r"(?<=[a-z0-9])(?=[A-Z])|(?<=[A-Z])(?=[A-Z][a-z])", " ", s)
    return s.replace(" And ", " and ").strip() or local


# ── Element choice ──────────────────────────────────────────────────────────

_REV_TOTAL_RE = re.compile(r"(Revenue|Sales)", re.I)
_REV_EXCLUDE_RE = re.compile(r"External|Intersegment|Cost|Gross|Profit|Expense|Income|Return|Discount|Deferred", re.I)
_REV_EXTERNAL_RE = re.compile(r"External", re.I)
_REV_INTERSEG_RE = re.compile(r"Intersegment", re.I)
#: (pattern, label, is operating income, basis). Order is preference.
_PROFIT_ELEMENTS = (
    (re.compile(r"^OperatingProfitLoss|^OperatingIncome(?:Loss)?(?:IFRS|USGAAP)?$", re.I),
     "Operating profit", True, "operating_income"),
    (re.compile(r"^SegmentProfitLoss|^SegmentIncome", re.I),
     "Segment profit (filer-defined measure)", False, "segment_profit_as_defined"),
    (re.compile(r"^OrdinaryIncome", re.I),
     "Ordinary income (経常利益)", False, "ordinary_income"),
    (re.compile(r"^ProfitLossAttributableToOwnersOfParent", re.I),
     "Profit attributable to owners of the parent", False, "net_income_attributable"),
)
_GROSS_RE = re.compile(r"^GrossProfit", re.I)
_EQUITY_INCOME_RE = re.compile(r"^ShareOfProfitLossOfInvestmentsAccountedForUsingEquityMethod|^EquityInEarnings", re.I)
_ASSETS_RE = re.compile(r"^(?:Segment)?Assets(?:IFRS|USGAAP)?$", re.I)
_CONSOLIDATED_REV_RE = re.compile(
    r"(NetSales|Revenue|OperatingRevenue|SalesRevenues?)\w*(SummaryOfBusinessResults|KeyFinancialData)$", re.I)


def _segment_table(facts: list[dict], context: str) -> dict:
    """{element: {member_token: (value, unit)}} for single-member facts in `context` that look like the segment note."""
    by_el: dict[str, dict[str, tuple[float, str]]] = {}
    for f in facts:
        if f["context"] != context or len(f["members"]) != 1:
            continue
        by_el.setdefault(f["element"], {})[f["members"][0]] = (f["value"], f["unit"])
    out = {}
    for el, vals in by_el.items():
        locs = [_member_local(m) for m in vals]
        n_company = sum(1 for loc, comp in locs if comp and not _RECONCILING_NAME_RE.search(loc))
        has_marker = any(loc in _SEGMENT_MARKERS for loc, _ in locs)
        has_reportable = any(comp and loc.endswith("ReportableSegmentMember") for loc, comp in locs)
        if n_company >= 1 and (has_marker or has_reportable):
            out[el] = vals
    return out


def _pick(table: dict, pred: Callable[[str], bool]) -> Optional[str]:
    """The element satisfying `pred` that covers the most company segment members."""
    best, best_n = None, 0
    for el, vals in table.items():
        if not pred(el.split(":")[-1]):
            continue
        n = sum(1 for m in vals if _member_local(m)[1])
        if n > best_n:
            best, best_n = el, n
    return best


def _consolidated(facts: list[dict], element: Optional[str]) -> Optional[tuple[float, str]]:
    """Group revenue: the segment revenue element with no member, else the summary-of-business-results revenue."""
    if element:
        for f in facts:
            if f["element"] == element and f["context"] == "CurrentYearDuration" and not f["members"]:
                return f["value"], f["unit"]
    for f in facts:
        if (f["context"] == "CurrentYearDuration" and not f["members"]
                and _CONSOLIDATED_REV_RE.search(f["local"]) and f["value"] > 0):
            return f["value"], f["unit"]
    return None


def _consolidated_profit(facts: list[dict], element: Optional[str]) -> Optional[tuple[float, str]]:
    """The group figure of the segment profit element (no member), e.g. consolidated profit attributable."""
    if not element:
        return None
    for f in facts:
        if f["element"] == element and f["context"] == "CurrentYearDuration" and not f["members"]:
            return f["value"], f["unit"]
    return None


def _equity_method_investments(facts: list[dict]) -> Optional[float]:
    """Consolidated investments accounted for using the equity method (carrying amount), when tagged."""
    for f in facts:
        if (f["context"] == "CurrentYearInstant" and not f["members"]
                and re.match(r"^InvestmentsAccountedForUsingEquityMethod", f["local"])):
            return f["value"]
    return None


def _profit_only_map(segs: list[dict], units: set, cons_profit, profit_el, profit_label, basis,
                     why_no_revenue: str, recon_profit: float = 0.0) -> tuple[Optional[dict], str]:
    """A revenue-less segment map (net income per segment), reconciled to consolidated net income attributable."""
    if cons_profit:
        units = set(units) | {cons_profit[1]}
    units.discard("")
    ccys = {u for u in units if re.fullmatch(r"[A-Z]{3}", u)}
    if len(ccys) != 1 or units - ccys:
        return None, f"segment facts carry no single currency unit ({sorted(units) or 'none'}) -- not defaulted"
    priced = [s for s in segs if s["profit"] is not None]
    if len(priced) < 2 or not cons_profit or not cons_profit[0]:
        return None, why_no_revenue + "; no consolidated net income to reconcile the profit-only map against"
    psum = sum(s["profit"] for s in priced)
    ratio = psum / cons_profit[0]
    if abs(ratio - 1) > _TOLERANCE:
        return None, why_no_revenue + f"; segment net income does not reconcile ({ratio:.3f}x consolidated)"
    return {
        "segments": segs, "n_segments": len(segs),
        "revenue_disclosed": False,
        "consolidated_revenue": None, "segment_sum_revenue": None, "sum_vs_consolidated": None,
        "external_sum_vs_consolidated": None,
        "consolidated_profit": cons_profit[0], "segment_sum_profit": psum, "profit_sum_vs_consolidated": ratio,
        "profit_label": profit_label, "profit_element": profit_el, "profit_is_operating_income": False,
        "profit_basis": basis, "profit_disclosed": True,
        "assets_disclosed": any(s["assets"] is not None for s in segs),
        "reported_currency": ccys.pop(), "units_multiplier": 1.0, "revenue_element": None,
        "segment_axis": "business_line", "reconciling_items": {"profit": recon_profit},
        "warnings": ["segment revenue is not tagged in the note -- profit-only map for the P/E segment SOTP; "
                     f"segment net income reconciles at {ratio:.3f}x consolidated"],
    }, ""


def build_segment_map(facts: list[dict], labels: Optional[dict] = None,
                      profit_only_ok: bool = False) -> tuple[Optional[dict], str]:
    """The provider contract from one annual report's facts, or (None, reason).

    `profit_only_ok` admits a note with no segment revenue at all when its segment profit is net income
    attributable that reconciles to the consolidated figure (the P/E segment SOTP; owner, 2026-12-02)."""
    labels = labels or {}
    dur = _segment_table(facts, "CurrentYearDuration")
    inst = _segment_table(facts, "CurrentYearInstant")
    if not dur:
        return None, "no dimensional segment note in the annual report"

    rev_el = _pick(dur, lambda n: bool(_REV_TOTAL_RE.search(n)) and not _REV_EXCLUDE_RE.search(n))
    ext_el = _pick(dur, lambda n: bool(_REV_EXTERNAL_RE.search(n)) and bool(_REV_TOTAL_RE.search(n)))
    int_el = _pick(dur, lambda n: bool(_REV_INTERSEG_RE.search(n)))
    profit_el, profit_label, is_opinc, basis = None, None, False, None
    for pat, lab, opi, bas in _PROFIT_ELEMENTS:
        profit_el = _pick(dur, lambda n, p=pat: bool(p.search(n)))
        if profit_el:
            profit_label, is_opinc, basis = lab, opi, bas
            break
    gross_el = _pick(dur, lambda n: bool(_GROSS_RE.search(n)))
    eq_el = _pick(dur, lambda n: bool(_EQUITY_INCOME_RE.search(n)))
    assets_el = _pick(inst, lambda n: bool(_ASSETS_RE.search(n)))

    # The rows: every company member that reports a business, plus the "all other" bucket.
    anchor = rev_el or ext_el or profit_el or gross_el
    if not anchor:
        return None, "segment note carries no revenue or profit element"
    # The union over every segment element, so a segment the revenue line omits is reported missing rather than
    # silently dropped from the map.
    members: list[str] = []
    for el in (rev_el, ext_el, profit_el, gross_el):
        for m in (dur.get(el) or {}) if el else ():
            if m not in members and (_member_local(m)[1] or _member_local(m)[0] in _OTHER_MEMBERS):
                members.append(m)
    rows = []
    for m in members:
        loc, comp = _member_local(m)
        if comp and _RECONCILING_NAME_RE.search(loc):
            continue
        is_other = loc in _OTHER_MEMBERS
        lab = labels.get(loc) or {}
        rows.append({"member_token": m, "local": loc, "is_other": is_other,
                     "name": ("All other" if is_other else (lab.get("en") or _camel_name(loc))),
                     "name_ja": ("その他" if is_other else lab.get("ja"))})
    reportable = [r for r in rows if not r["is_other"]]
    if len(reportable) < 2:
        return None, f"{len(reportable)} reportable segment(s) in the note -- single-segment filer or no segment tags"

    units = set()

    def val(el, table, m):
        if not el:
            return None
        v = table.get(el, {}).get(m)
        if v is None:
            return None
        units.add(v[1])
        return v[0]

    segs = []
    for r in rows:
        m = r["member_token"]
        rev = val(rev_el, dur, m)
        ext = val(ext_el, dur, m)
        inter = val(int_el, dur, m)
        if rev is None and ext is not None:
            rev = ext + (inter or 0.0)
        profit = val(profit_el, dur, m)
        segs.append({
            "name": r["name"], "name_ja": r["name_ja"], "revenue": rev, "revenue_external": ext,
            "revenue_intersegment": inter, "profit": profit,
            "margin": (profit / rev) if (profit is not None and rev) else None,
            "gross_profit": val(gross_el, dur, m), "equity_method_income": val(eq_el, dur, m),
            "assets": val(assets_el, inst, m), "member": f"edinet:OperatingSegmentsAxis={r['local']}",
            "is_other": r["is_other"],
        })
    # "All other" with nothing in it is not a row.
    segs = [s for s in segs if not (s["is_other"] and not s["revenue"] and s["profit"] is None)]

    missing = [s["name"] for s in segs if s["revenue"] is None and not s["is_other"]]
    cons_profit = _consolidated_profit(facts, profit_el)
    if missing:
        what = ", ".join(x for x in (
            "gross profit" if gross_el else None, "equity-method income" if eq_el else None,
            (profit_label or "").lower() or None) if x)
        why = (f"segment revenue is not tagged in the note for {len(missing)} of "
               f"{len(reportable)} segments ({what or 'no other measure'} only) -- reported missing, not estimated")
        # Owner, 2026-12-02 (Mitsubishi Corp.): a note with NO segment revenue at all may still serve the P/E
        # segment SOTP, which prices net income, not revenue. Reconciled on profit instead; a note with SOME
        # revenue is a partial disclosure and stays rejected (the revenue check applies wherever revenue exists).
        all_missing = len(missing) == len(reportable) and all(s["revenue"] is None for s in segs)
        if not (profit_only_ok and all_missing and basis == "net_income_attributable"):
            return None, why
        recon_p = sum(pair[0] for m, pair in dur.get(profit_el, {}).items()
                      if _member_local(m)[0] in _RECONCILING_MEMBERS
                      or (_member_local(m)[1] and _RECONCILING_NAME_RE.search(_member_local(m)[0])))
        return _profit_only_map(segs, units, cons_profit, profit_el, profit_label, basis, why, recon_p)

    cons = _consolidated(facts, rev_el or ext_el)
    if cons:
        units.add(cons[1])
    units.discard("")
    ccys = {u for u in units if re.fullmatch(r"[A-Z]{3}", u)}
    if len(ccys) != 1 or units - ccys:
        return None, f"segment facts carry no single currency unit ({sorted(units) or 'none'}) -- not defaulted"
    ccy = ccys.pop()

    seg_sum = sum(s["revenue"] or 0.0 for s in segs)
    ext_sum = (sum(s["revenue_external"] for s in segs)
               if all(s["revenue_external"] is not None for s in segs) else None)
    cons_rev = cons[0] if cons else None
    warnings: list[str] = []
    if not cons_rev:
        return None, "no consolidated revenue to reconcile the segment note against"
    ratio = seg_sum / cons_rev
    ext_ratio = (ext_sum / cons_rev) if ext_sum else None
    if not (abs(ratio - 1) <= _TOLERANCE or (ext_ratio is not None and abs(ext_ratio - 1) <= _TOLERANCE)):
        return None, (f"segment revenue does not reconcile: sum {ratio:.3f}x consolidated"
                      + (f", external {ext_ratio:.3f}x" if ext_ratio is not None else ""))
    if abs(ratio - 1) > _TOLERANCE:
        warnings.append(f"segment revenue (incl. inter-segment) is {ratio:.3f}x consolidated; external revenue "
                        f"reconciles at {ext_ratio:.3f}x")

    from src.tools.segment_normalize import _is_geographic
    if _is_geographic(segs):
        return None, "segments are geographic, not business lines"
    if any(s["profit"] is None for s in segs):
        warnings.append("one or more segments have no reported profit")
    if basis == "net_income_attributable":
        warnings.append("segment profit is profit attributable to owners of the parent (after tax, interest and "
                        "minorities; includes equity-method income) -- an equity-level measure, not EBIT")
    elif basis and not is_opinc:
        warnings.append(f"segment profit is the filer's own measure ({profit_el}) -- not IFRS operating profit")

    recon = {}
    for el, key in ((rev_el, "revenue"), (profit_el, "profit")):
        if el:
            recon[key] = sum(
                pair[0] for m, pair in dur.get(el, {}).items()
                if _member_local(m)[0] in _RECONCILING_MEMBERS
                or (_member_local(m)[1] and _RECONCILING_NAME_RE.search(_member_local(m)[0])))
    return {
        "segments": segs,
        "n_segments": len(segs),
        "consolidated_revenue": cons_rev,
        "segment_sum_revenue": seg_sum,
        "sum_vs_consolidated": ratio,
        "external_sum_vs_consolidated": ext_ratio,
        "profit_label": profit_label,
        "profit_element": profit_el,
        "consolidated_profit": cons_profit[0] if cons_profit else None,
        "revenue_disclosed": True,
        "profit_is_operating_income": bool(is_opinc),
        "profit_basis": basis if not is_opinc else "reported",
        "profit_disclosed": any(s["profit"] is not None for s in segs),
        "assets_disclosed": any(s["assets"] is not None for s in segs),
        "reported_currency": ccy,
        "units_multiplier": 1.0,
        "revenue_element": rev_el or ext_el,
        "segment_axis": "business_line",
        "reconciling_items": recon,
        "warnings": warnings,
    }, ""


# ── Labels (type=1 zip, label linkbase) ─────────────────────────────────────

_TAG_RE = re.compile(r"<link:(loc|labelArc|label)\b([^>]*?)(?:/>|>([^<]*)</link:label>)", re.S)
_ATTR_RE = re.compile(r'([\w:]+)="([^"]*)"')
_STANDARD_ROLE = "http://www.xbrl.org/2003/role/label"


def parse_label_linkbase(text: str) -> dict:
    """{member local name: standard label} from one label linkbase. Resolved through the links (loc -> labelArc ->
    label): filers name the xlink:label attributes differently (``label_XMember`` for one, ``jpcrp030000-asr_
    E02528-000_XMember_label`` for another), so the label id is never parsed for the member name."""
    locs, arcs, labs = {}, {}, {}
    for kind, attrs, body in _TAG_RE.findall(text or ""):
        a = dict(_ATTR_RE.findall(attrs))
        if kind == "loc":
            href = a.get("xlink:href", "")
            locs[a.get("xlink:label", "")] = href.split("#")[-1]
        elif kind == "labelArc":
            arcs.setdefault(a.get("xlink:from", ""), []).append(a.get("xlink:to", ""))
        elif a.get("xlink:role", _STANDARD_ROLE) == _STANDARD_ROLE:
            labs[a.get("xlink:label", "")] = (body or "").strip()
    out = {}
    for loc_label, elem_id in locs.items():
        m = re.search(r"E\d{5}-\d{3}_(\w+Member)$", elem_id)
        if not m:
            continue
        for to in arcs.get(loc_label, []):
            lab = labs.get(to)
            if lab:
                out.setdefault(m.group(1), lab)
    return out


def labels_from_xbrl_zip(blob: bytes) -> dict:
    """{member local name: {"en", "ja"}} from the filing's own label linkbases (standard-role labels only)."""
    out: dict[str, dict] = {}
    try:
        z = zipfile.ZipFile(io.BytesIO(blob))
    except zipfile.BadZipFile:
        return out
    for name in z.namelist():
        if "PublicDoc" not in name or not name.endswith(("_lab.xml", "_lab-en.xml")):
            continue
        lang = "en" if name.endswith("_lab-en.xml") else "ja"
        for local, lab in parse_label_linkbase(z.read(name).decode("utf-8", errors="replace")).items():
            out.setdefault(local, {}).setdefault(lang, lab)
    return out


# ── Network (cached, spaced) ────────────────────────────────────────────────

def _throttle() -> None:
    with _RATE_LOCK:
        wait = _MIN_INTERVAL_S - (time.time() - _LAST_CALL[0])
        if wait > 0:
            time.sleep(wait)
        _LAST_CALL[0] = time.time()


def _get(url: str, params: dict, timeout: float = 60.0):
    try:
        import requests
        _throttle()
        r = requests.get(url, params=params, headers={"User-Agent": _UA}, timeout=timeout)
        return r if r.status_code == 200 else None
    except Exception:                                      # noqa: BLE001
        return None


def _list_json(url: str, params: dict) -> Optional[dict]:
    """EDINET's daily document list, cached on disk once the day is over (a past day's list does not change)."""
    day = str(params.get("date") or "")
    path = _CACHE_DIR / "lists" / f"{day}.json"
    final = bool(day) and day < date.today().isoformat()
    if final and path.exists():
        try:
            return json.loads(path.read_text(encoding="utf-8"))
        except Exception:                                  # noqa: BLE001
            pass
    r = _get(url, params, timeout=30)
    if r is None:
        return None
    try:
        doc = r.json()
    except ValueError:
        return None
    if final and isinstance(doc, dict) and doc.get("results") is not None:
        slim = {"results": [{k: x.get(k) for k in ("docID", "secCode", "docTypeCode", "periodStart", "periodEnd",
                                                    "docDescription", "filerName", "edinetCode", "csvFlag")}
                            for x in doc.get("results") or [] if x.get("secCode")]}
        try:
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(json.dumps(slim, ensure_ascii=False), encoding="utf-8")
        except OSError:
            pass
        return slim
    return doc


def _document(doc_id: str, kind: int, api_key: str) -> Optional[bytes]:
    """A document zip (type 5 = CSV, type 1 = XBRL), cached on disk."""
    path = _CACHE_DIR / "docs" / f"{doc_id}_{kind}.zip"
    if path.exists() and path.stat().st_size > 1000:
        return path.read_bytes()
    r = _get(EDINET_DOC_API.format(doc_id=doc_id), {"type": kind, "Subscription-Key": api_key}, timeout=180)
    if r is None or not r.content[:2] == b"PK":
        return None
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(r.content)
    except OSError:
        pass
    return r.content


def _fy_end_candidates(ticker: str, end_date: str) -> list[str]:
    """Fiscal year ends to look for, newest first: FMP's latest annual period on or before `end_date` and the one
    before it; March 31 (most Tokyo filers) when FMP has nothing."""
    out: list[str] = []
    try:
        from src.markets import japan
        from src.tools.api import search_line_items
        rows = search_line_items(japan.to_fmp_code(ticker), ["revenue"], end_date, period="annual", limit=2,
                                 api_key=os.getenv("FMP_API_KEY"))
        for r in rows or []:
            p = str(getattr(r, "report_period", "") or "")[:10]
            if re.fullmatch(r"\d{4}-\d{2}-\d{2}", p) and p not in out:
                out.append(p)
    except Exception:                                      # noqa: BLE001
        pass
    if not out:
        try:
            e = date.fromisoformat(str(end_date)[:10])
        except ValueError:
            e = date.today()
        y = e.year if (e.month, e.day) > (3, 31) else e.year - 1
        out = [f"{y}-03-31", f"{y - 1}-03-31"]
    return out


def get_segment_footnote(ticker: str, end_date: str, *, api_key: Optional[str] = None,
                         find_annual: Optional[Callable[..., Optional[dict]]] = None,
                         fetch_doc: Optional[Callable[[str, int, str], Optional[bytes]]] = None,
                         fy_ends: Optional[list[str]] = None, profit_only_ok: bool = False) -> Optional[dict]:
    """Reportable segments from the latest 有価証券報告書 filed on or before `end_date`, or None (see last_reason).

    `profit_only_ok` (the P/E segment SOTP only) also admits a note with no segment revenue whose segment net
    income reconciles to the consolidated figure; every revenue consumer calls without it."""
    from src.markets import japan
    t = japan.to_canonical(ticker)
    if not enabled():
        _LAST_REASON[ticker] = "EDINET_SEGMENTS=off"
        return None
    key = api_key or os.environ.get("EDINET_API_KEY")
    if not key:
        _LAST_REASON[ticker] = "EDINET_API_KEY not set"
        return None
    if not japan.is_jp_ticker(t):
        _LAST_REASON[ticker] = "not a Tokyo listing"
        return None
    memo = (t, str(end_date or "")[:10], bool(profit_only_ok))
    if memo in _MEM:
        hit = _MEM[memo]
        return dict(hit, ticker=ticker) if hit else None
    try:
        as_of = date.fromisoformat(str(end_date)[:10])
    except ValueError:
        as_of = date.today()

    from src.markets.japan_filings import edinet_latest_annual
    finder = find_annual or (lambda tk, fy, k: edinet_latest_annual(tk, fy, api_key=k, fetch_json=_list_json,
                                                                    as_of=as_of))
    fetch = fetch_doc or _document
    ref = None
    for fy in (fy_ends or _fy_end_candidates(t, memo[1])):
        try:
            if date.fromisoformat(fy) + timedelta(days=50) > as_of:
                continue
        except ValueError:
            continue
        ref = finder(t, fy, key)
        if ref:
            break
    if not ref or not ref.get("doc_id"):
        _LAST_REASON[ticker] = f"no 有価証券報告書 on EDINET on or before {memo[1]}"
        _MEM[memo] = None
        return None

    blob = fetch(ref["doc_id"], 5, key)
    parsed = read_csv_zip(blob) if blob else None
    if not parsed:
        _LAST_REASON[ticker] = f"EDINET {ref['doc_id']}: CSV (type=5) not available"
        return None                                        # not memoised: a download failure may be transient
    csv_name, rows = parsed
    facts = facts_from_rows(rows)
    labels = {}
    try:
        xb = fetch(ref["doc_id"], 1, key)
        labels = labels_from_xbrl_zip(xb) if xb else {}
    except Exception:                                      # noqa: BLE001
        labels = {}
    out, why = build_segment_map(facts, labels, profit_only_ok=profit_only_ok)
    if not out:
        _LAST_REASON[ticker] = f"EDINET {ref['doc_id']}: {why}"
        _MEM[memo] = None
        return None
    m = re.search(r"_(\d{4}-\d{2}-\d{2})_\d{2}_\d{4}-\d{2}-\d{2}\.csv$", csv_name)
    period_end = ref.get("period_end") or (m.group(1) if m else None)
    if m and ref.get("period_end") and m.group(1) != ref["period_end"]:
        out["warnings"].append(f"CSV period {m.group(1)} differs from the EDINET list's {ref['period_end']}")
    if not labels:
        out["warnings"].append("segment names from XBRL member names (label linkbase unavailable)")
    out.update({
        "ticker": ticker, "period_end": period_end, "period_start": ref.get("period_start"),
        "fiscal_period": f"{ref.get('period_start')} to {period_end}",
        "filed": ref.get("filing_date"), "doc_id": ref["doc_id"], "edinet_code": ref.get("edinet_code"),
        "filer": ref.get("filer"),
        "source_url": ref.get("viewer_url"),
        "source_api": EDINET_DOC_API.format(doc_id=ref["doc_id"]) + "?type=5",
        "form": "有価証券報告書 (Annual Securities Report, EDINET)",
        "equity_method_investments": _equity_method_investments(facts),
    })
    _MEM[memo] = out
    _LAST_REASON.pop(ticker, None)
    return dict(out)


# ── SEC 20-F fallback, gated ────────────────────────────────────────────────

_BUSINESS_AXIS_RE = re.compile(r"(?:StatementBusinessSegmentsAxis|^ifrs-full_SegmentsAxis|OperatingSegmentsAxis)$")
_LAST_ADR_REASON: dict[str, str] = {}


def last_adr_reason(ticker: str) -> str:
    return _LAST_ADR_REASON.get(ticker, "")


def adr_route(ticker: str) -> Optional[str]:
    """The ADR whose 20-F may stand in for a Tokyo listing's segment note: same accounting basis only."""
    from src.markets import japan
    a = japan.adr_filer(ticker)
    return a["adr"] if a and a.get("basis_20f") == a.get("basis_jp") else None


def validate_sec_map(out: Optional[dict]) -> Optional[str]:
    """Why an SEC 20-F segment map must not stand in for a Tokyo filing, or None when it passes."""
    if not out or not out.get("segments"):
        return "no segment map"
    if not out.get("currency_from_units"):
        return (f"currency not stated in the filing's units (parser default "
                f"{out.get('reporting_currency') or out.get('reported_currency')})")
    axes = {(s.get("member") or "").split("=")[0] for s in out["segments"]}
    bad = sorted(a or "(none)" for a in axes if not _BUSINESS_AXIS_RE.search(a or ""))
    if bad:
        return f"segments are not on a business-segment axis ({', '.join(bad)})"
    if out.get("segment_axis") != "business_line":
        return f"segment axis is {out.get('segment_axis')}"
    cons, seg_sum = out.get("consolidated_revenue"), out.get("segment_sum_revenue")
    if not cons or not seg_sum:
        return "no consolidated revenue to reconcile against"
    ratio = seg_sum / cons
    elim = ((out.get("eliminations") or {}).get("revenue")) or 0.0
    if abs(ratio - 1) > _TOLERANCE and abs((seg_sum + elim) / cons - 1) > 0.01:
        return f"segment revenue is {ratio:.3f}x consolidated"
    return None


def sec_adr_fallback(ticker: str, end_date: str,
                     fetch: Optional[Callable[[str, str], Optional[dict]]] = None) -> Optional[dict]:
    """The ADR's 20-F segment map for a Tokyo listing, only when it passes `validate_sec_map`."""
    adr = adr_route(ticker)
    if not adr:
        _LAST_ADR_REASON[ticker] = "no same-basis ADR 20-F"
        return None
    if fetch is None:
        from src.tools.sec_segments import get_segment_footnote as fetch
    try:
        out = fetch(adr, end_date)
    except Exception as exc:                               # noqa: BLE001
        _LAST_ADR_REASON[ticker] = f"{adr}: {type(exc).__name__}"
        return None
    why = validate_sec_map(out)
    if why:
        _LAST_ADR_REASON[ticker] = f"{adr} 20-F rejected: {why}"
        return None
    out = dict(out, ticker=ticker)
    out.setdefault("warnings", [])
    out["warnings"] = list(out["warnings"]) + [f"segment map from the {adr} Form 20-F (EDINET unavailable)"]
    return out
