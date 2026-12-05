"""Clickable source citations (P0-2, owner-approved 2026-12-03).

Builds, per ticker, ONE deduplicated list of the sources a report already carries, plus a map from the
report's key numbers to the sources behind them. Attached on read (app/backend/services/analysis_service
.get_run_result) so every stored report benefits, and built on the fly by the PDF when a payload lacks it.

    data["sources"][ticker] = {
        "version": 1,
        "items":  [{id, n, title, publisher, type, type_label, date, url, alt_url, where, snippet,
                    cited_for, verified, tier, origin}],
        "fields": {field_key: [id, ...]},        # key numbers -> sources (see FIELD_KEYS)
        "research_refs": {"<ref_id>": id},       # citation_registry [n] -> source
        "brief_refs":    {"<n>": id | None},     # the industry brief's [n] -> source (None = unresolved)
        "counts": {type: k},
    }

Rules (owner, 2026-12-03):
  * Never fabricate. A URL is only ever one the payload or an owner-maintained data file holds; a name-only
    source is listed without a link. A name is linked to a URL only on an exact (normalised) name match
    with a research entry that carries that URL.
  * A number with no source gets no field entry, so the UI shows no marker for it.
  * Pure and network-free; never raises from attach_sources().
"""
from __future__ import annotations

import hashlib
import json
import logging
import re
from functools import lru_cache
from pathlib import Path
from typing import Any, Callable, Iterable, Optional
from urllib.parse import parse_qsl, unquote, urlencode, urlsplit

logger = logging.getLogger(__name__)

VERSION = 1

#: display order and labels of the source types
TYPE_LABELS: dict[str, str] = {
    "filing": "Company filings",
    "release": "Company results releases",
    "transcript": "Earnings calls",
    "company_ir": "Company IR",
    "input": "Accepted inputs",
    "data_api": "Data providers",
    "research": "Third-party research",
    "search_result": "Search results",
    "news": "News",
}
TYPE_ORDER = list(TYPE_LABELS)
#: when two entries are the same source, the more specific type wins
_MERGE_RANK = {t: i for i, t in enumerate(("filing", "release", "transcript", "input", "data_api", "research",
                                           "company_ir", "news", "search_result"))}

#: the report fields the UI and PDF may mark (documentation; the builder emits only those it can source)
FIELD_KEYS = (
    "guidance", "guidance.consensus", "guidance.medium_term_target", "guidance.citations", "filed_forecast",
    "street_consensus", "consensus_pt", "financials", "filed_facts", "filed.revenue", "filed.net_income",
    "filed.equity", "filed.shares", "sotp", "sotp.discount", "sotp_crosscheck", "captive", "input.<kind>",
    "filing_watch", "research",
)

_DATA_DIR = Path(__file__).resolve().parents[1] / "data"

_FILING_HOSTS = {
    "sec.gov": "SEC EDGAR", "hkexnews.hk": "HKEXnews", "release.tdnet.info": "TDnet", "tdnet.info": "TDnet",
    "disclosure2.edinet-fsa.go.jp": "EDINET", "edinet-fsa.go.jp": "EDINET", "dart.fss.or.kr": "DART",
    "cninfo.com.cn": "CNINFO", "sgx.com": "SGX", "jpx.co.jp": "JPX",
}
_NEWS_HOSTS = ("reuters.com", "bloomberg.com", "cnbc.com", "wsj.com", "ft.com", "fool.com", "barrons.com",
               "marketwatch.com", "businesstimes.com.sg", "scmp.com", "nikkei.com", "theedgesingapore.com",
               "straitstimes.com", "investing.com", "finance.yahoo.com", "seekingalpha.com")
_ACCESSION_RE = re.compile(r"(?<!\d)\d{10}-\d{2}-\d{6}(?!\d)")
_FILENAME_RE = re.compile(r"[A-Za-z0-9][\w\-]{3,}\.(?:htm|html|pdf|xml|xbrl)", re.I)
_TRACKING_PARAMS = re.compile(r"^(utm_|gclid$|fbclid$|mc_|ref$|ref_src$)", re.I)


# ── small helpers ─────────────────────────────────────────────────────────────

def _s(v: Any) -> str:
    return v.strip() if isinstance(v, str) else ""


def valid_url(u: Any) -> Optional[str]:
    """The URL when it is an absolute http(s) link, else None. Never repairs or guesses one."""
    u = _s(u)
    if not u or " " in u:
        return None
    try:
        p = urlsplit(u)
    except ValueError:
        return None
    if p.scheme not in ("http", "https") or not p.netloc or "." not in p.netloc:
        return None
    return u


def norm_url(u: str) -> str:
    """Dedup key for a URL: no scheme, no www., no fragment, no tracking params, no trailing slash."""
    p = urlsplit(u)
    host = p.netloc.lower()
    if host.startswith("www."):
        host = host[4:]
    q = urlencode(sorted((k, v) for k, v in parse_qsl(p.query, keep_blank_values=True)
                         if not _TRACKING_PARAMS.match(k)))
    path = p.path.rstrip("/")
    return f"{host}{path}" + (f"?{q}" if q else "")


def host_of(u: Optional[str]) -> str:
    if not u:
        return ""
    h = urlsplit(u).netloc.lower()
    return h[4:] if h.startswith("www.") else h


def norm_name(s: str) -> str:
    return re.sub(r"[^a-z0-9]+", " ", (s or "").lower()).strip()


def title_from_url(u: str) -> str:
    """A readable title from the URL's own path (e.g. '.../AppLovin-Announces-Q3-Results/default.aspx'), else
    its host. Derived from the link itself, never invented."""
    p = urlsplit(u)
    segs = [unquote(x) for x in p.path.split("/") if x]
    while segs and re.fullmatch(r"(default|index)\.(aspx?|html?|php)|[0-9a-f\-]{16,}|\d+", segs[-1], re.I):
        segs.pop()
    pub = _publisher_for(u)
    if segs and pub in _FILING_HOSTS.values():
        return f"{pub} document {segs[-1]}"[:160]
    if segs:
        tail = re.sub(r"\.(aspx?|html?|php|pdf)$", "", segs[-1], flags=re.I)
        words = re.sub(r"[-_+]+", " ", tail).strip()
        if len(words) >= 8 and re.search(r"[A-Za-z]{3}", words):
            return f"{words[:1].upper()}{words[1:]}"[:160]
    return host_of(u) or u


def _publisher_for(url: Optional[str]) -> str:
    h = host_of(url)
    for k, v in _FILING_HOSTS.items():
        if h == k or h.endswith("." + k):
            return v
    return h


def classify(source_type: Any = None, url: Optional[str] = None, title: str = "") -> str:
    """One of TYPE_LABELS for a research entry: its stated type first, then its host, then its name."""
    st = _s(source_type).lower()
    t = (title or "").lower()
    h = host_of(url)
    if st in ("10-k", "10-q", "20-f", "8-k", "6-k", "40-f", "regulatory_filing", "sec_filing", "filing"):
        return "filing"
    if st in ("earnings_transcript", "transcript"):
        return "transcript"
    if st in ("press_release", "management_guidance"):
        return "release"
    if st in ("presentation", "company_ir"):
        return "company_ir"
    if st in ("financial_data", "data_api"):
        return "data_api"
    if st in ("third_party_research", "analyst_report", "research"):
        return "research"
    if st == "news":
        return "news"
    if any(h == k or h.endswith("." + k) for k in _FILING_HOSTS):
        return "filing"
    if re.search(r"\b(10-k|10-q|20-f|8-k|6-k|annual report|interim report|sec edgar|hkexnews|tdnet|edinet)\b|"
                 r"決算短信|有価証券報告書", t):
        return "filing"
    if re.search(r"\b(earnings call|transcript|conference call)\b", t):
        return "transcript"
    if re.search(r"\b(press release|results announcement|financial results|news release|performance highlights)\b", t):
        return "release"
    if re.match(r"^(ir|investors?|investor-relations)\.", h) or "/investor" in (url or "").lower():
        return "company_ir"
    if any(h == k or h.endswith("." + k) for k in _NEWS_HOSTS):
        return "news"
    return "search_result"


# ── the builder ───────────────────────────────────────────────────────────────

class _Registry:
    def __init__(self) -> None:
        self._items: dict[str, dict] = {}
        self._order: list[str] = []
        self.fields: dict[str, list[str]] = {}
        self._by_name_url: dict[str, str] = {}             # normalised research name -> URL (exact-match linking)
        self._name_date: dict[str, str] = {}               # normalised name of a link-less source -> its date key

    @staticmethod
    def _key(url: Optional[str], title: str, date: str) -> str:
        if url:
            return "u:" + norm_url(url)
        return "t:" + norm_name(title) + "|" + norm_name(date)

    def add(self, title: str, typ: str, *, url: Any = None, date: Any = None, where: Any = None,
            snippet: Any = None, publisher: Any = None, cited_for: Any = None, verified: Optional[bool] = None,
            tier: Any = None, origin: str = "", alt_url: Any = None) -> Optional[str]:
        url = valid_url(url)
        title = _s(title)[:240] or (title_from_url(url) if url else "")
        if not title:
            return None
        date = _s(date)
        key = self._key(url, title, date)
        sid = "s" + hashlib.sha1(key.encode("utf-8")).hexdigest()[:10]
        it = self._items.get(sid)
        if it is None:
            it = {"id": sid, "n": None, "title": title, "publisher": _s(publisher) or _publisher_for(url),
                  "type": typ, "date": date or None, "url": url, "alt_url": valid_url(alt_url),
                  "where": _s(where)[:400] or None, "snippet": _s(snippet)[:400] or None, "cited_for": [],
                  "verified": verified, "tier": _s(tier) or None, "origin": origin or None}
            self._items[sid] = it
            self._order.append(sid)
            if not url:
                self._name_date.setdefault(norm_name(title), date)
        else:
            # merge: the more specific type wins (a press release on an IR host is a release); empty fields are filled
            if _MERGE_RANK.get(typ, 99) < _MERGE_RANK.get(it["type"], 99):
                it["type"] = typ
            if (not it["title"] or it["title"] == host_of(it["url"]) or it["title"] == title_from_url(it["url"] or "")) \
                    and title and title != host_of(url):
                it["title"] = title
            for k, v in (("date", date), ("where", _s(where)[:400]), ("snippet", _s(snippet)[:400]),
                         ("publisher", _s(publisher)), ("tier", _s(tier)), ("origin", origin),
                         ("alt_url", valid_url(alt_url))):
                if v and not it.get(k):
                    it[k] = v
            if verified is True:
                it["verified"] = True
            elif verified is False and it["verified"] is None:
                it["verified"] = False
        c = _s(cited_for)
        if c and c not in it["cited_for"] and len(it["cited_for"]) < 5:
            it["cited_for"].append(c[:240])
        return sid

    def link(self, field: str, sid: Optional[str]) -> None:
        if not sid:
            return
        lst = self.fields.setdefault(field, [])
        if sid not in lst:
            lst.append(sid)

    def remember_name(self, name: str, url: Optional[str]) -> None:
        n = norm_name(name)
        if n and url and n not in self._by_name_url:
            self._by_name_url[n] = url

    def url_for_name(self, name: str) -> Optional[str]:
        """A URL for a name-only source: an exact (normalised) name match with a linked research entry, else a
        document identifier the name quotes verbatim -- an SEC accession number or a file name -- that exactly one
        URL already in the registry carries. Never a guess."""
        hit = self._by_name_url.get(norm_name(name))
        if hit:
            return hit
        ids = [a.replace("-", "") for a in _ACCESSION_RE.findall(name or "")]
        files = [f.lower() for f in _FILENAME_RE.findall(name or "")]
        if not ids and not files:
            return None
        urls = {it["url"] for it in self._items.values() if it.get("url")}
        match = set()
        for u in urls:
            tail = urlsplit(u).path.rstrip("/").rsplit("/", 1)[-1].lower()
            if any(a in u for a in ids) or (tail and tail in files):
                match.add(u)
        return next(iter(match)) if len(match) == 1 else None

    def finish(self) -> tuple[list[dict], dict[str, int]]:
        order = {t: i for i, t in enumerate(TYPE_ORDER)}
        first = {sid: i for i, sid in enumerate(self._order)}
        items = sorted(self._items.values(), key=lambda it: (order.get(it["type"], 99), first[it["id"]]))
        counts: dict[str, int] = {}
        for n, it in enumerate(items, start=1):
            it["n"] = n
            it["type_label"] = TYPE_LABELS.get(it["type"], it["type"])
            counts[it["type"]] = counts.get(it["type"], 0) + 1
        return items, counts


# ── data files (read-only; tests inject dicts) ────────────────────────────────

@lru_cache(maxsize=8)
def _load_json(path: str) -> dict:
    try:
        with open(path, encoding="utf-8") as fh:
            d = json.load(fh)
        return d if isinstance(d, dict) else {}
    except Exception:                                      # noqa: BLE001
        return {}


def _holdco_templates() -> dict:
    return (_load_json(str(_DATA_DIR / "holdco_sotp_templates.json")).get("templates") or {})


def _captive_inputs() -> dict:
    return (_load_json(str(_DATA_DIR / "captive_finance_inputs.json")).get("entries") or {})


def _industry_inputs() -> dict:
    return (_load_json(str(_DATA_DIR / "industry_inputs.json")).get("tickers") or {})


# ── per-section collectors ────────────────────────────────────────────────────

def _research(reg: _Registry, data: dict, out_refs: dict) -> None:
    entries = [e for e in (data.get("citation_registry") or []) if isinstance(e, dict)]
    # linked entries first, so a name-only entry can be matched to one of their URLs (exact name or quoted document id)
    entries.sort(key=lambda e: valid_url(e.get("url")) is None)
    for e in entries:
        name = _s(e.get("source_name"))
        url = valid_url(e.get("url")) or (reg.url_for_name(name) if name else None)
        if not url and not name:
            continue
        typ = classify(e.get("source_type"), url, name)
        verified = True if e.get("verification") == "matched_filing" else (
            bool(e.get("verified")) if e.get("verified") is not None else None)
        sid = reg.add(name or (title_from_url(url) if url else ""), typ, url=url, date=e.get("date"),
                      snippet=e.get("quote"), cited_for=e.get("claim"), verified=verified,
                      where=(f"speaker: {_s(e.get('speaker'))}" if _s(e.get("speaker")) else None),
                      origin="research")
        if sid is None:
            continue
        if name and url:
            reg.remember_name(name, url)
        if e.get("ref_id") is not None:
            out_refs[str(e["ref_id"])] = sid
        reg.link("research", sid)


def _brief(reg: _Registry, data: dict, out_refs: dict) -> None:
    for f in data.get("industry_footnotes") or []:
        if not isinstance(f, dict) or f.get("ref_id") is None:
            continue
        n = str(f["ref_id"])
        if f.get("source_type") == "unresolved":
            out_refs[n] = None
            continue
        name = _s(f.get("source_name"))
        url = valid_url(f.get("url")) or (reg.url_for_name(name) if name else None)
        sid = reg.add(name, classify(None if f.get("source_type") == "web" else f.get("source_type"), url, name),
                      url=url, date=f.get("date"), snippet=f.get("quote"), cited_for=f.get("claim"),
                      verified=(True if f.get("verification") == "matched_filing" else None),
                      where=(f"research notes, section {f['section'].upper()}" if _s(f.get("section")) else None),
                      origin="industry brief")
        out_refs[n] = sid
        reg.link("research", sid)


def _named(reg: _Registry, name: str, *, typ: Optional[str] = None, url: Any = None, **kw) -> Optional[str]:
    """A source known by name only; linked to a URL only on an exact research-name match."""
    name = _s(name)
    if not name:
        return None
    url = valid_url(url) or reg.url_for_name(name)
    if not url and norm_name(name) in reg._name_date:
        kw["date"] = reg._name_date[norm_name(name)]     # the same named source, dated differently elsewhere: one entry
    return reg.add(name, typ or classify(None, url, name), url=url, **kw)


def _guidance(reg: _Registry, ge: dict) -> None:
    tiers = {norm_name(_s(x.get("source"))): _s(x.get("tier"))
             for x in (ge.get("source_tiers") or []) if isinstance(x, dict)}
    g = ge.get("guidance") if isinstance(ge.get("guidance"), dict) else {}
    ff = ge.get("filed_forecast") if isinstance(ge.get("filed_forecast"), dict) else {}
    if g.get("source"):
        filed = g.get("status") == "filed"
        pdf, xbrl = valid_url(g.get("pdf_url")), valid_url(g.get("url"))
        sid = _named(reg, g["source"], typ=("filing" if filed else None),
                     url=(pdf or xbrl) if filed else (xbrl or pdf),
                     alt_url=(xbrl if filed and pdf else None),
                     date=(ff.get("filing_date") if filed else None) or ge.get("as_of"),
                     snippet=g.get("quote"), tier=tiers.get(norm_name(g["source"])),
                     where=("full-year forecast in the earnings summary (決算短信), summary XBRL" if filed else None),
                     cited_for=f"management guidance {ge.get('fiscal_year_1') or ''}".strip(), origin="guidance")
        reg.link("guidance", sid)
        if filed:
            reg.link("filed_forecast", sid)
    elif ff.get("url") or ff.get("source"):
        sid = _named(reg, ff.get("source") or "Company forecast (filed)", typ="filing", url=ff.get("url"),
                     date=ff.get("filing_date"), origin="guidance")
        reg.link("filed_forecast", sid)
        reg.link("guidance", sid)
    c = ge.get("consensus") if isinstance(ge.get("consensus"), dict) else {}
    if c.get("source"):
        sid = _named(reg, c["source"], typ="research", date=c.get("as_of"),
                     tier=tiers.get(norm_name(c["source"])), cited_for="consensus estimates", origin="guidance")
        reg.link("guidance.consensus", sid)
    mt = ge.get("medium_term_target") if isinstance(ge.get("medium_term_target"), dict) else {}
    if mt.get("source"):
        sid = _named(reg, mt["source"], tier=tiers.get(norm_name(mt["source"])),
                     cited_for=f"medium-term target {_s(mt.get('target_year'))}".strip(), origin="guidance")
        reg.link("guidance.medium_term_target", sid)
    for cit in ge.get("citations") or []:
        if isinstance(cit, str) and cit.strip():
            sid = _named(reg, cit, tier=tiers.get(norm_name(cit)), origin="guidance")
            reg.link("guidance.citations", sid)


def _fmp(reg: _Registry, entry: dict) -> None:
    sc = entry.get("street_consensus") if isinstance(entry.get("street_consensus"), dict) else {}
    car = entry.get("consensus_at_run") if isinstance(entry.get("consensus_at_run"), dict) else {}
    fetched = _s(car.get("fetched_at"))[:10] or None
    if sc.get("source"):
        bits = []
        if sc.get("analyst_count_eps"):
            bits.append(f"{sc['analyst_count_eps']} analysts (EPS)")
        if sc.get("analyst_count_revenue"):
            bits.append(f"{sc['analyst_count_revenue']} analysts (revenue)")
        if sc.get("fy1_period"):
            bits.append(f"FY1 ends {sc['fy1_period']}")
        sid = reg.add(_s(sc["source"]), "data_api", publisher="Financial Modeling Prep", date=fetched,
                      where="; ".join(bits) or None, origin="data provider")
        reg.link("street_consensus", sid)
    if isinstance(entry.get("consensus_pt"), dict) or car.get("target") is not None:
        bits = [f"{car['median']} median" if car.get("median") is not None else "",
                f"range {car['low']}-{car['high']}" if car.get("low") is not None and car.get("high") is not None else ""]
        sid = reg.add("FMP analyst price-target consensus", "data_api", publisher="Financial Modeling Prep",
                      date=fetched, where=", ".join(b for b in bits if b) or None, origin="data provider")
        reg.link("consensus_pt", sid)
    fu = entry.get("financials_used") if isinstance(entry.get("financials_used"), dict) else {}
    if fu.get("source"):
        sid = reg.add(_s(fu["source"]), "data_api", publisher="Financial Modeling Prep",
                      where=(f"latest balance sheet {fu['balance_sheet_period']}" if fu.get("balance_sheet_period") else None),
                      origin="data provider")
        reg.link("financials", sid)


def _filed_facts(reg: _Registry, rec: Optional[dict], recon: Optional[dict]) -> None:
    rec = rec if isinstance(rec, dict) else {}
    recon = recon if isinstance(recon, dict) else {}
    url = valid_url(rec.get("url")) or valid_url(recon.get("url"))
    if not url and not rec.get("doc_id") and not recon.get("doc_id"):
        return
    src = rec.get("source") or recon.get("source")
    form = rec.get("form") or recon.get("form")
    filed = rec.get("filed") or recon.get("filed_date")
    entity = _s(rec.get("entity"))
    pub = "SEC EDGAR" if src == "sec_companyfacts" else ("TDnet" if src == "tdnet_summary" else None)
    title = " ".join(x for x in (entity, form or ("Earnings summary (決算短信)" if src == "tdnet_summary" else "Filing"))
                     if x)
    if filed:
        title += f" (filed {filed})"
    where = []
    if rec.get("period_end"):
        where.append(f"period ended {rec['period_end']}")
    if rec.get("doc_id") or recon.get("doc_id"):
        where.append(f"document {rec.get('doc_id') or recon.get('doc_id')}")
    where.append("tagged XBRL figures" if src == "sec_companyfacts" else "summary XBRL")
    sid = reg.add(title, "filing", url=url, alt_url=rec.get("xbrl_url"), date=filed, publisher=pub,
                  where="; ".join(where), origin="filed facts")
    reg.link("filed_facts", sid)
    facts = rec.get("facts") if isinstance(rec.get("facts"), dict) else {}
    fields = recon.get("fields") if isinstance(recon.get("fields"), dict) else {}
    for f in ("revenue", "net_income", "equity"):
        if facts.get(f) or (fields.get(f) or {}).get("filed") is not None:
            reg.link(f"filed.{f}", sid)
    if rec.get("shares") or (fields.get("shares") or {}).get("filed") is not None:
        reg.link("filed.shares", sid)


_FMP_KEYS = ("fmp", "consensus", "line_items")


def _sotp(reg: _Registry, ticker: str, entry: dict, holdco: Callable[[], dict], captive: Callable[[], dict]) -> None:
    for key, field in (("sotp_breakdown", "sotp"), ("sotp_crosscheck", "sotp_crosscheck")):
        sb = entry.get(key)
        if not isinstance(sb, dict):
            continue
        for k, v in (sb.get("sources") or {}).items():
            v = _s(v)
            lv = v.lower()
            if lv == "holdco_template":
                tpl = (holdco() or {}).get(ticker) or {}
                if tpl:
                    sid = reg.add(f"Look-through template: {_s(tpl.get('name')) or ticker}", "input",
                                  date=tpl.get("built_as_of"), publisher="Owner-maintained template",
                                  where="divisions, stakes and holdco discount band (owner-accepted)",
                                  snippet=tpl.get("discount_source"), origin="holdco template")
                    reg.link(field, sid)
                    if tpl.get("discount_source"):
                        reg.link(f"{field}.discount", sid)
            elif lv.startswith("edinet"):
                sid = reg.add(f"{v} (annual securities report, segment note)", "filing", publisher="EDINET",
                              where="segment information note", origin="segment note")
                reg.link(field, sid)
            elif any(x in lv for x in _FMP_KEYS):
                sid = reg.add("Financial Modeling Prep (" + k.replace("_", " ") + ")", "data_api",
                              publisher="Financial Modeling Prep", origin="data provider")
                reg.link(field, sid)
            elif "comps store" in lv:
                sid = reg.add("Cross-market comps store (peer multiples)", "data_api",
                              publisher="Financial Modeling Prep", where="weekly peer-multiple refresh",
                              origin="data provider")
                reg.link(field, sid)
        # captive finance arm priced from an owner-accepted input
        for d in sb.get("derivation") or []:
            if not isinstance(d, dict) or not d.get("tangible_equity") or not d.get("source"):
                continue
            inp = (captive() or {}).get(ticker) or {}
            same = inp and norm_name(_s(inp.get("source"))) == norm_name(_s(d["source"]))
            sid = reg.add(_s(d["source"]), "input", url=(inp.get("source_url") if same else None),
                          date=(inp.get("as_of") if same else None), where=(inp.get("where") if same else None),
                          cited_for=f"captive finance arm ({_s(d.get('segment'))}): tangible equity and net debt",
                          origin="captive finance input")
            reg.link("captive", sid)


def _walk_source_urls(node: Any, path: tuple, out: list, depth: int = 0) -> None:
    if depth > 9:
        return
    if isinstance(node, dict):
        u = valid_url(node.get("source_url"))
        if u:
            out.append((path, node, u))
        for k, v in node.items():
            if isinstance(v, (dict, list)) and k not in ("three_statements", "forecast_context", "projection_rows",
                                                           "guidance_estimates", "sotp_breakdown", "sotp_crosscheck"):
                _walk_source_urls(v, path + (str(k),), out, depth + 1)
    elif isinstance(node, list):
        for v in node[:60]:
            _walk_source_urls(v, path, out, depth + 1)


_SCEN = {"bear", "base", "bull", "leg_inputs", "assumptions", "scenarios"}


def _inputs(reg: _Registry, ticker: str, entry: dict, industry: Callable[[], dict]) -> None:
    # 1. accepted industry inputs the run priced (input_checks names them; the URL prefix must match)
    checks = ((entry.get("input_checks") or {}).get("checks") or []) if isinstance(entry.get("input_checks"), dict) else []
    tk = (industry() or {}).get(ticker) or {}
    for c in checks:
        m = re.match(r"accepted (\w+) input is sourced", _s((c or {}).get("check")))
        if not m:
            continue
        kind = m.group(1)
        e = tk.get(kind) if isinstance(tk, dict) else None
        if not isinstance(e, dict):
            continue
        found: list = []
        _walk_source_urls(e.get("data") or {}, (), found)
        if not found:
            continue
        _, node, url = found[0]
        detail = _s(c.get("detail"))
        if detail and url[:60] not in detail:
            continue                                         # the file moved on since the run: not the same input
        period = _s(node.get("period")) or _s((e.get("data") or {}).get("fiscal_year"))
        title = f"{_s(e.get('company')) or ticker}: {kind.replace('_', ' ')} input" + (f" ({period})" if period else "")
        sid = reg.add(title, "input", url=url, date=period or None, snippet=node.get("quote"),
                      where="owner-accepted industry input", origin="industry input")
        reg.link(f"input.{kind}", sid)
    # 2. any other model input that carries its own source URL (backlog, FCF guidance, reserves, NAV ...)
    found = []
    _walk_source_urls(entry, (), found)
    for path, node, url in found:
        label = next((p for p in reversed(path) if p not in _SCEN and not p.isdigit()), "model input")
        label = label.replace("_", " ")
        period = _s(node.get("period"))
        sid = reg.add(f"{label[:1].upper()}{label[1:]} source" + (f" ({period})" if period else ""), "input",
                      url=url, date=period or None, snippet=node.get("quote"), origin="model input")
        reg.link("input." + re.sub(r"\W+", "_", label.lower()), sid)


def _filing_watch(reg: _Registry, ticker: str, payload: dict, data: dict) -> None:
    for decisions in (payload.get("decisions"), data.get("decisions")):
        dec = (decisions or {}).get(ticker) if isinstance(decisions, dict) else None
        fw = ((dec or {}).get("research_view") or {}).get("filing_watch") if isinstance(dec, dict) else None
        if not isinstance(fw, dict):
            continue
        for ev in fw.get("events") or []:
            if not isinstance(ev, dict):
                continue
            if ev.get("kind") == "news":
                # Owner, 2026-12-05: a material news event's sources are the reports themselves, typed as news.
                for s in ev.get("sources") or []:
                    if isinstance(s, dict) and (s.get("url") or s.get("title")):
                        sid = reg.add(_s(s.get("title")) or _s(ev.get("title")), "news", url=s.get("url"),
                                      date=_s(s.get("published_at"))[:10] or None, publisher=s.get("site"),
                                      snippet=ev.get("why"), where="reported after this report",
                                      origin="material news event")
                        reg.link("filing_watch", sid)
                continue
            title = " ".join(x for x in (_s(ev.get("form")), _s(ev.get("title"))) if x) or _s(ev.get("source"))
            sid = reg.add(title, "filing", url=ev.get("url"), date=_s(ev.get("filed_at"))[:10] or None,
                          publisher=ev.get("source"), snippet=ev.get("why"),
                          where="filed after this report", origin="filing watch")
            reg.link("filing_watch", sid)
        return


# ── public API ────────────────────────────────────────────────────────────────

def build_sources(data: dict, ticker: str, *, primary: bool = True, payload: Optional[dict] = None,
                  holdco: Optional[Callable[[], dict]] = None, captive: Optional[Callable[[], dict]] = None,
                  industry: Optional[Callable[[], dict]] = None) -> dict:
    """The registry for one ticker. `primary` adds the research sources (citation_registry and the brief's
    footnotes are stored for the run's primary ticker only)."""
    reg = _Registry()
    research_refs: dict[str, str] = {}
    brief_refs: dict[str, Optional[str]] = {}
    data = data if isinstance(data, dict) else {}
    if primary:
        _research(reg, data, research_refs)
        _brief(reg, data, brief_refs)
    dr = data.get("dcf_range") if isinstance(data.get("dcf_range"), dict) else {}
    entry = dr.get(ticker) if isinstance(dr.get(ticker), dict) else {}
    if isinstance(entry.get("guidance_estimates"), dict):
        _guidance(reg, entry["guidance_estimates"])
    _fmp(reg, entry)
    ff = data.get("filing_facts") if isinstance(data.get("filing_facts"), dict) else {}
    _filed_facts(reg, ff.get(ticker), entry.get("input_reconciliation"))
    _sotp(reg, ticker, entry, holdco or _holdco_templates, captive or _captive_inputs)
    _inputs(reg, ticker, entry, industry or _industry_inputs)
    _filing_watch(reg, ticker, payload or {}, data)
    items, counts = reg.finish()
    return {"version": VERSION, "items": items, "fields": reg.fields, "research_refs": research_refs,
            "brief_refs": brief_refs, "counts": counts}


def _tickers(payload: dict, data: dict) -> list[str]:
    out: list[str] = []
    for t in [payload.get("ticker"), *(data.get("tickers") or []), *((data.get("dcf_range") or {}).keys())]:
        if isinstance(t, str) and t and t not in out:
            out.append(t)
    return out


def attach_sources(payload: dict, **kw) -> dict:
    """data.sources[ticker] for every ticker of a stored run payload ({data: {...}}). Idempotent; never raises."""
    try:
        data = payload.get("data") if isinstance(payload, dict) else None
        if not isinstance(data, dict):
            return payload
        tickers = _tickers(payload, data)
        primary = tickers[0] if tickers else None
        out: dict = {}
        for t in tickers:
            if t in (data.get("dcf_range") or {}) or t == primary:
                out[t] = build_sources(data, t, primary=(t == primary), payload=payload, **kw)
        data["sources"] = out
    except Exception as exc:                               # noqa: BLE001 -- a citation list never breaks a report
        logger.warning("sources attach skipped: %s", exc)
    return payload


def sources_for(data: dict, ticker: str) -> Optional[dict]:
    """The registry the PDF prints: the attached one, else built now from the same payload."""
    try:
        reg = ((data or {}).get("sources") or {}).get(ticker)
        if isinstance(reg, dict) and reg.get("items") is not None:
            return reg
        tickers = [t for t in (data.get("tickers") or []) if isinstance(t, str)]
        return build_sources(data, ticker, primary=(not tickers or tickers[0] == ticker),
                             payload={"decisions": data.get("decisions")})
    except Exception as exc:                               # noqa: BLE001
        logger.warning("sources build skipped for %s: %s", ticker, exc)
        return None


def replace_brief_markers(text: str, reg: Optional[dict]) -> str:
    """The brief's [n] markers renumbered to the registry's numbers; an unresolved [n] becomes [?]. Used by the
    PDF so its text and its Sources list share one numbering (the web does the same in Markdown)."""
    if not text or not reg:
        return text
    refs = reg.get("brief_refs") or {}
    num = {it["id"]: it["n"] for it in reg.get("items") or []}

    def sub(m: "re.Match") -> str:
        k = m.group(1)
        if k not in refs:
            return m.group(0)
        sid = refs[k]
        return f"[{num[sid]}]" if sid in num else "[?]"
    return re.sub(r"\[(\d{1,3})\](?!\()", sub, text)


def items_for_field(reg: Optional[dict], field: str) -> list[dict]:
    if not reg:
        return []
    by_id = {it["id"]: it for it in reg.get("items") or []}
    return [by_id[i] for i in (reg.get("fields") or {}).get(field, []) if i in by_id]


def marker(reg: Optional[dict], *fields: str) -> str:
    """'[3,7]' for the sources behind the given fields, '' when none (never a marker without a source)."""
    ns: list[int] = []
    for f in fields:
        for it in items_for_field(reg, f):
            if it["n"] not in ns:
                ns.append(it["n"])
    return f"[{','.join(str(n) for n in sorted(ns))}]" if ns else ""


__all__ = ["attach_sources", "build_sources", "sources_for", "replace_brief_markers", "marker",
           "items_for_field", "classify", "valid_url", "norm_url", "title_from_url", "TYPE_LABELS", "FIELD_KEYS"]
