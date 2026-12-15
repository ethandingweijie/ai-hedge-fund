"""Clickable source citations (P0-2, owner-approved 2026-12-03).

Builds, per ticker, ONE deduplicated list of the sources a report already carries, plus a map from the
report's key numbers to the sources behind them. Attached on read (app/backend/services/analysis_service
.get_run_result) so every stored report benefits, and built on the fly by the PDF when a payload lacks it.

    data["sources"][ticker] = {
        "version": 2,
        "items":  [{id, n, title, publisher, type, type_label, date, url, alt_url, where, snippet,
                    cited_for, verified, tier, tier_note, origin}],
        "fields": {field_key: [id, ...]},        # key numbers -> sources (see FIELD_KEYS)
        "research_refs": {"<ref_id>": id},       # citation_registry [n] -> source
        "brief_refs":    {"<n>": id | None},     # the industry brief's [n] -> source (None = unresolved)
        "counts": {type: k},
        "excluded": [{id, title, url, type, reason}],   # wrong-company sources: listed for audit, never numbered
    }

Rules (owner, 2026-12-03):
  * Never fabricate. A URL is only ever one the payload or an owner-maintained data file holds; a name-only
    source is listed without a link. A name is linked to a URL only on an exact (normalised) name match
    with a research entry that carries that URL.
  * A number with no source gets no field entry, so the UI shows no marker for it.
  * Pure and network-free; never raises from attach_sources().

Source quality (owner, 2026-12-07; VERSION 2):
  * `tier` on every item -- "primary" (filings, exchange, the company's own IR / results / site), "established"
    (data providers, recognised news, wires and research publishers, regulators) or "low" (social, video,
    user-generated, AI answer engines, the owner's opinion-mill list, unknown hosts). From the host first, then
    the type; see _tier(). Nothing is dropped for tier: a low item stays numbered, sorted last within its type
    group, and marked "low-tier" by web and PDF. A grade the run itself recorded (guidance `source_tiers`, e.g.
    "secondary (aggregator / market research)") is kept verbatim in `tier_note` and can only lower the tier.
  * `excluded` -- research-side sources (citation registry, brief footnotes, guidance citations, material news)
    whose title, publisher or URL names a DIFFERENT issuer and does not name ours (see _wrong_company()), e.g.
    a Mitsui Chemicals release in the Mitsui & Co. (8031.T) report. Deterministic, no model. They get no number;
    every `fields` / `research_refs` entry pointing at one is dropped, so its marker disappears. `brief_refs`
    keeps the id (the brief's text cites it): a brief [n] whose id is in `excluded` renders no marker
    (replace_brief_markers, web BriefCite). Filings and anything fetched for the ticker itself (filed facts,
    filing watch, data providers, owner inputs) are never excluded.
  * Numbers are 1..N over the kept items. No stored text depends on them: every marker resolves through an id
    (fields, research_refs, brief_refs), so a source dropped above another only shifts the printed numbers.
  * attach_sources() rebuilds on every read; sources_for() rebuilds an attached registry of an older VERSION.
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

VERSION = 2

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


# ── source tier (owner, 2026-12-07) ───────────────────────────────────────────

#: Social, video, user-generated and AI-answer hosts: always "low". The owner's own outlet lists
#: (app/backend/services/news_event_watcher: EXCLUDED opinion mills -> low; REPUTABLE newsrooms and WIRES ->
#: established; FILING_HOSTS -> primary) are read from there, so one edit there moves both.
LOW_TIER_HOSTS = (
    "youtube.com", "youtu.be", "facebook.com", "fb.com", "instagram.com", "linkedin.com", "twitter.com", "x.com",
    "threads.net", "reddit.com", "tiktok.com", "quora.com", "medium.com", "substack.com", "blogspot.com",
    "wordpress.com", "tumblr.com", "zhihu.com", "xueqiu.com", "weibo.com", "stocktwits.com", "perplexity.ai",
    "chatgpt.com", "chat.openai.com", "gemini.google.com", "you.com", "phind.com", "poe.com",
)
#: Names of the same, for a source recorded by name only ("... (YouTube)").
LOW_TIER_NAMES = ("youtube", "facebook", "instagram", "linkedin", "twitter", "reddit", "tiktok", "quora", "substack",
                  "perplexity", "chatgpt", "stocktwits", "zhihu", "xueqiu", "weibo")
#: Recognised data providers, research publishers and news desks the owner lists above do not already carry.
ESTABLISHED_TIER_HOSTS = (
    "finance.yahoo.com", "morningstar.com", "spglobal.com", "fitchratings.com", "moodys.com", "marketscreener.com",
    "macrotrends.net", "companiesmarketcap.com", "gartner.com", "idc.com", "counterpointresearch.com",
    "trendforce.com", "srgresearch.com", "emarketer.com", "insiderintelligence.com", "statista.com", "quartr.com",
    "bis.org", "imf.org", "worldbank.org", "oecd.org", "mckinsey.com", "gsma.com", "octus.com", "forbes.com",
    "cnn.com", "investing.com", "edgar-online.com", "barchart.com", "finviz.com", "eastmoney.com", "sina.com.cn",
    "sina.cn", "10jqka.com.cn", "ifeng.com", "wallstreetcn.com", "36kr.com", "kedglobal.com", "koreaherald.com",
    "koreatimes.co.kr", "yna.co.kr", "mk.co.kr", "hankyung.com", "japantimes.co.jp", "kabutan.jp",
    "theglobeandmail.com", "westlaw.com", "yougov.com", "theedgemalaysia.com", "utusan.com.my", "hkex.com.hk",
    # banks, brokers, asset managers and consultancies publishing their own research
    "ubs.com", "goldmansachs.com", "gs.com", "jpmorgan.com", "morganstanley.com", "citigroup.com", "citi.com",
    "bofa.com", "hsbc.com", "barclays.com", "nomura.com", "mizuho-fg.com", "macquarie.com", "jefferies.com",
    "bernstein.com", "dbs.com", "dbs.com.sg", "ocbc.com", "uobkayhian.com", "uobkh.com.sg", "cgsi.com",
    "maybank.com", "cicc.com", "citics.com", "blackrock.com", "allianzgi.com", "schroders.com", "pimco.com",
    "td.com", "pwc.com", "pwchk.com", "kpmg.com", "ey.com", "deloitte.com", "bain.com", "bcg.com",
    "woodmac.com", "iea.org", "fitchsolutions.com",
)
#: Company-IR document hosts (Q4 Inc. serves many issuers' results decks and releases).
_IR_HOSTS = ("q4cdn.com", "q4web.com", "gcs-web.com")
_PRIMARY_TYPES = ("filing", "release", "transcript", "company_ir")


@lru_cache(maxsize=1)
def _owner_outlets() -> tuple[tuple, tuple, tuple, tuple]:
    """(low hosts, established hosts, primary hosts, low names) from the owner's outlet lists; empty when that
    module cannot load (the lists above still apply)."""
    try:
        from app.backend.services import news_event_watcher as nw
        return (tuple(nw.EXCLUDED), tuple(nw.REPUTABLE) + tuple(nw.WIRES), tuple(nw.FILING_HOSTS),
                tuple(nw.EXCLUDED_NAMES))
    except Exception:                                      # noqa: BLE001 -- pure module: fall back to our own lists
        return ((), (), (), ())


def _host_in(h: str, hosts: Iterable[str]) -> bool:
    return bool(h) and any(h == k or h.endswith("." + k) for k in hosts)


def _site_label(h: str) -> str:
    """The registrable label of a host: 'mitsuichemicals' for jp.mitsuichemicals.com, 'mitsui' for mitsui.co.jp."""
    parts = [p for p in h.split(".") if p]
    if len(parts) >= 3 and len(parts[-1]) == 2 and parts[-2] in ("co", "com", "net", "org", "ne", "or", "ac", "gov", "go"):
        parts = parts[:-2]
    elif len(parts) >= 2:
        parts = parts[:-1]
    return parts[-1] if parts else ""


def _foreign_ir(it: dict, issuer: Optional["_Issuer"]) -> bool:
    """An investor-relations site (ir./investors. host or an /investor path) that is not the issuer's own: another
    company's IR page (A-share review 2026-12-15: Beyond Meat and Boyd Group on BYD, Lloyds and Coca-Cola on BoCom,
    Smucker on SMIC, all graded primary "Company IR"). Only decided when the issuer's own sites are known."""
    if issuer is None or not issuer.own_labels:
        return False
    h = host_of(it.get("url"))
    if not h or issuer.is_own_site(h) or _host_in(h, _FILING_HOSTS):
        return False
    return bool(re.match(r"^(ir|investors?|investor-relations)\.", h) or "/investor" in (it.get("url") or "").lower())


def _tier(it: dict, issuer: Optional["_Issuer"] = None, note: Optional[str] = None) -> str:
    """primary | established | low, from the host first, then the type. A grade the run recorded can only lower it."""
    low, est, prim, low_names = _owner_outlets()
    h = host_of(it.get("url"))
    if it.get("type") == "company_ir" and _foreign_ir(it, issuer):
        it["type"] = "search_result"                         # another company's IR page is not this company's IR
    typ = it.get("type")
    if h:
        if _host_in(h, LOW_TIER_HOSTS) or _host_in(h, low):
            t = "low"
        elif (_host_in(h, _FILING_HOSTS) or _host_in(h, prim) or _host_in(h, _IR_HOSTS)
              or (re.match(r"^(ir|investors?|investor-relations)\.", h) and not _foreign_ir(it, issuer))
              or (issuer is not None and issuer.is_own_site(h))):
            t = "primary"
        elif typ in _PRIMARY_TYPES:
            t = "primary"
        elif (_host_in(h, est) or _host_in(h, ESTABLISHED_TIER_HOSTS) or _host_in(h, _NEWS_HOSTS)
              or re.search(r"(^|\.)gov(\.[a-z]{2})?$|\.go\.[a-z]{2}$|\.gov\.[a-z]{2}$", h)):
            t = "established"
        elif typ in ("data_api", "input"):
            t = "established"
        else:
            t = "low"                                       # an unrecognised host: an unknown blog until listed
    else:
        name = (it.get("title") or "").lower() + " " + (it.get("publisher") or "").lower()
        if any(k in name for k in LOW_TIER_NAMES) or any(k in name for k in low_names):
            t = "low"
        else:
            t = "primary" if typ in _PRIMARY_TYPES else "established"
    n = (note or "").lower()
    if t == "primary" and n and not n.startswith("primary"):
        t = "established"                                   # the run graded it secondary (aggregator / research)
    return t


# ── wrong-company detection (owner, 2026-12-07) ──────────────────────────────

#: Words that, right after our name's distinctive stem, make it ANOTHER issuer's name ("Mitsui Chemicals",
#: "Mitsui Fudosan", "Toyota Industries"). Deliberately narrow: words a headline commonly puts after a company
#: name ("financial results", "securities class action", "capital spending", "energy", "music", "bank") are left
#: out, so "Mitsui financial results" never reads as a different company.
OTHER_ISSUER_WORDS = frozenset({
    "chemical", "chemicals", "chem", "petrochemical", "petrochemicals", "kagaku", "fudosan", "realty", "mining",
    "kinzoku", "steel", "kaiun", "osk", "kensetsu", "denki", "electronics", "industries", "sangyo", "shoji",
    "tsusho", "seiyaku", "pharma", "pharmaceutical", "pharmaceuticals", "biologics", "shipbuilding", "airlines",
    "ginko", "shoken", "reit",
})
#: Legal-form words: after the stem they still name our issuer ("Mitsui & Co.", "Tencent Holdings").
_LEGAL_WORDS = frozenset({"co", "company", "corp", "corporation", "inc", "incorporated", "ltd", "limited", "plc", "llc",
                          "holdings", "holding", "group", "kk", "sa", "ag", "nv", "se", "the", "and", "s", "class",
                          "a", "b", "common", "ordinary", "stock", "shares", "adr"})
#: A first word too common to identify an issuer alone ("China Mobile" -> stem "china mobile").
_GENERIC_WORDS = frozenset({
    "china", "chinese", "japan", "japanese", "korea", "korean", "singapore", "hong", "kong", "asia", "asian",
    "pacific", "united", "american", "america", "national", "international", "first", "general", "global", "new",
    "great", "royal", "bank", "the", "of", "and", "advanced", "applied", "us", "sg", "hk", "cn", "jp", "kr",
    "oversea", "overseas", "development", "industrial", "commercial", "golden", "star", "sun", "central", "western",
    "eastern", "southern", "northern", "digital", "public", "jiangsu", "shanghai", "beijing", "shenzhen",
    "guangdong", "zhejiang", "tokyo", "osaka", "seoul",
})
#: Exchange-qualified tickers in a title or URL, with the exchange each names. Only a ticker on OUR exchange is
#: evidence of another issuer: a dual listing (600276.SS / 1276.HK, an ADR) is the same company on another one.
_TICKER_FORMS = (
    (re.compile(r"\b(\d{4})\.T\b"), "T"), (re.compile(r"\b(\d{4,5})\.HK\b"), "HK"),
    (re.compile(r"\b([A-Z0-9]{3})\.SI\b"), "SI"), (re.compile(r"\b(\d{6})\.(?:KS|KQ)\b"), "KR"),
    (re.compile(r"\b(\d{6})\.SS\b"), "SS"), (re.compile(r"\b(\d{6})\.SZ\b"), "SZ"),
    (re.compile(r"\b(?:TYO|TSE)\s*:\s*(\d{4})\b"), "T"), (re.compile(r"\b(?:HKEX|SEHK)\s*:\s*(\d{1,5})\b"), "HK"),
    (re.compile(r"\b(?:NYSE|NASDAQ|Nasdaq|NasdaqGS|AMEX)\s*:\s*([A-Z]{1,5}(?:\.[A-Z])?)\b"), "US"),
)
_EXCHANGE_OF_SUFFIX = {"T": "T", "HK": "HK", "SI": "SI", "KS": "KR", "KQ": "KR", "SS": "SS", "SZ": "SZ"}
#: Collectors whose sources the research chose (and so may be about someone else). Everything else -- filed facts,
#: the filing watch, data providers, owner templates and inputs -- was fetched for this ticker and is never excluded.
_EXCLUDABLE_ORIGINS = frozenset({"research", "industry brief", "guidance", "material news event"})
#: What may follow the company's own name in its own site's host label (uobgroup.com, tencentholdings.com).
_OWN_SITE_SUFFIXES = _LEGAL_WORDS | {"ir", "investor", "investors", "news", "global", "online", "corporate", ""}


def _code(t: str) -> str:
    """'8031' for 8031.T, '700' for 00700.HK, 'Z74' for Z74.SI, 'MU' for MU."""
    c = (t or "").split(".")[0].upper()
    return c.lstrip("0") or c if c.isdigit() else c


class _Issuer:
    """Who the report is about: name stems with what may follow them, own tickers, related holdings."""

    def __init__(self, ticker: str, names: Iterable[str], related: Iterable[str] = ()) -> None:
        self.ticker = ticker
        self.codes = {_code(ticker)}
        sfx = ticker.rsplit(".", 1)[1].upper() if "." in (ticker or "") else ""
        self.exchange = _EXCHANGE_OF_SUFFIX.get(sfx, "US" if not sfx else sfx)
        self.stems: dict[tuple, set] = {}                  # stem tokens -> the words our own names put after it
        self.own_labels: set = set()                        # registrable host labels that are the company's own site
        self.related: list[str] = []                        # normalised names of holdings / segments (never "other")
        names = [n for n in names if _s(n)]
        self.display = re.sub(r"\s+", " ", _s(names[0])) if names else ticker
        for nm in names:
            for part in self._split(nm):
                self._add_name(part)
        for r in related:
            r = _s(r)
            for tk in re.findall(r"\(([0-9A-Z]{1,6}\.[A-Z]{1,2}|[A-Z]{1,5})\)", r):
                self.codes.add(_code(tk))
            rn = norm_name(re.sub(r"\([^)]*\)", " ", r))
            if rn:
                self.related.append(rn)

    @staticmethod
    def _split(nm: str) -> list[str]:
        """'Singapore Telecommunications (Singtel)' -> both names."""
        nm = _s(nm)
        if not nm:
            return []
        out = [re.sub(r"\([^)]*\)", " ", nm)]
        out += [x for x in re.findall(r"\(([^)]+)\)", nm) if not re.fullmatch(r"[0-9A-Z.\s:]+", x) or len(x) > 6]
        return out

    def _add_name(self, nm: str) -> None:
        toks = norm_name(nm).split()
        while toks and toks[-1] in _LEGAL_WORDS:
            toks.pop()
        if not toks:
            return
        # the company's own site: its compact name, its initials (uob.com.sg, amd.com), a distinctive word (hengrui.com)
        self.own_labels.add("".join(toks))
        core = [t for t in toks if t not in ("of", "and", "the")]
        if len(core) >= 3:
            self.own_labels.add("".join(t[0] for t in core))
        if toks[0] in _GENERIC_WORDS:
            if len(toks) < 2 or toks[1] in _GENERIC_WORDS:
                return                                      # nothing distinctive ("Bank of America"): no detection
            stem, rest = tuple(toks[:2]), toks[2:]
            if len(toks[1]) >= 5:
                self.own_labels.add(toks[1])                # "Jiangsu Hengrui" -> hengrui.com
        else:
            if len(toks[0]) < 3:
                return                                      # "SK", "LG": too short to tell apart
            stem, rest = (toks[0],), toks[1:]
        self.stems.setdefault(stem, set())
        if rest:
            self.stems[stem].add(rest[0])
        self.own_labels.add("".join(stem))

    def is_own_site(self, host: str) -> bool:
        """mitsui.com, uobgroup.com, nvidianews.nvidia.com -- not mitsuichemicals.com."""
        label = _site_label(host)
        if not label:
            return False
        for own in self.own_labels:
            if label == own or (label.startswith(own) and label[len(own):].strip("-") in _OWN_SITE_SUFFIXES):
                return True
        return False


def _url_words(url: Optional[str]) -> str:
    if not url:
        return ""
    p = urlsplit(url)
    return unquote(p.path) + " " + unquote(p.query)


def _wrong_company(it: dict, issuer: "_Issuer") -> Optional[str]:
    """Why this source is about a different issuer, else None. It is when its title, publisher or URL names
    (a) a company sharing our distinctive stem but followed by another issuer's business word (OTHER_ISSUER_WORDS,
    not a word of our own name), or (b) an exchange-qualified ticker that is not ours -- AND nowhere names our
    issuer (the stem followed by our own words, a legal form, or anything not on that list; our ticker or code; our
    own site). Holdings and segments the payload or the owner's template list are never "another" company."""
    title, pub, url = it.get("title") or "", it.get("publisher") or "", it.get("url")
    host = host_of(url)
    raw = " ".join(x for x in (title, pub if pub != host else "", _url_words(url)) if x)
    toks = norm_name(raw).split()
    others: list[str] = []
    ours = False
    for stem, own_next in issuer.stems.items():
        k = len(stem)
        for i in range(len(toks) - k + 1):
            if tuple(toks[i:i + k]) != stem:
                continue
            nxt = toks[i + k] if i + k < len(toks) else ""
            if nxt in OTHER_ISSUER_WORDS and nxt not in own_next:
                phrase = " ".join(stem) + " " + nxt
                if not any(phrase in r or r in phrase for r in issuer.related):
                    others.append(phrase)
                    continue
            ours = True                                     # our name, a legal form, or nothing that says otherwise
        # the host itself: mitsuichemicals.com is another issuer's site; mitsui.com (or anything else) is not evidence
        label = _site_label(host)
        sc = "".join(stem)
        if label and label.startswith(sc) and not issuer.is_own_site(host):
            rest = label[len(sc):].strip("-")
            phrase = " ".join(stem) + " " + rest
            if rest in OTHER_ISSUER_WORDS and rest not in own_next \
                    and not any(phrase in r or r in phrase for r in issuer.related):
                others.append(phrase)
            else:
                ours = True
    if host and issuer.is_own_site(host):
        ours = True
    # tickers: ours (or a holding's) anywhere names us; another ticker on OUR exchange is evidence
    text = f"{title} {url or ''}"
    for c in issuer.codes:
        if (c.isdigit() and len(c) >= 3 and re.search(rf"(?<!\d){c}(?!\d)", raw)) or \
                (not c.isdigit() and len(c) >= 2 and re.search(rf"(?<![A-Za-z0-9]){re.escape(c)}(?![A-Za-z0-9])", title)):
            ours = True
    own = _code(issuer.ticker)
    for rx, exch in _TICKER_FORMS:
        if exch != issuer.exchange:
            continue                                        # another exchange: a dual listing or ADR is still us
        for m in rx.finditer(text):
            c = _code(m.group(1))
            if c not in issuer.codes and not (c.startswith(own) or own.startswith(c)):   # GOOG / GOOGL share classes
                others.append(m.group(0))
    if ours or not others:
        return None
    other = others[0] if re.search(r"[.:]", others[0]) else others[0].title()
    return f"names {other}, not {issuer.display} ({issuer.ticker})"


def _issuer_for(ticker: str, data: dict, entry: dict, holdco: Callable[[], dict], industry: Callable[[], dict],
                covered: Callable[[], list]) -> Optional[_Issuer]:
    """The issuer's own names from the payload (peer table, filed facts) and the owner's data files (covered
    universe, holdco template, industry inputs); its related holdings from the holdco template and SOTP rows."""
    names: list[str] = []
    pc = data.get("peer_comparison") if isinstance(data.get("peer_comparison"), dict) else {}
    own = (pc.get(ticker) or {}).get(ticker) if isinstance(pc.get(ticker), dict) else None
    if isinstance(own, dict):
        names.append(_s(own.get("name")))
    ff = (data.get("filing_facts") or {}).get(ticker) if isinstance(data.get("filing_facts"), dict) else None
    if isinstance(ff, dict):
        names.append(_s(ff.get("entity")).replace("\xa0", " "))
    cn = data.get("company_names") if isinstance(data.get("company_names"), dict) else {}
    names.append(_s(cn.get(ticker)))
    names.append(_s(data.get("company_name")) if data.get("ticker") in (None, ticker) else "")
    # the run's own log names the company it classified: "... for United Overseas Bank Limited (ticker: U11.SI)"
    for p in (data.get("progress_log") or [])[:80] if isinstance(data.get("progress_log"), list) else []:
        if isinstance(p, dict):
            m = re.search(r"\bfor (.{2,120}?) \(ticker: " + re.escape(ticker) + r"\)", _s(p.get("summary")) or _s(p.get("status")))
            if m:
                names.append(m.group(1))
                break
    for row in (covered() or []):
        if isinstance(row, dict) and row.get("ticker") == ticker:
            names.append(_s(row.get("name")))
            names.extend(_s(a) for a in (row.get("aliases") or []) if isinstance(a, str))
    tpl = (holdco() or {}).get(ticker) or {}
    related: list[str] = []
    if isinstance(tpl, dict):
        names.append(_s(tpl.get("name")))
        related += [_s(d.get("name")) for d in (tpl.get("divisions") or []) if isinstance(d, dict)]
    ii = (industry() or {}).get(ticker) or {}
    if isinstance(ii, dict):
        names += [_s(v.get("company")) for v in ii.values() if isinstance(v, dict)]
    for key in ("sotp_breakdown", "sotp_crosscheck"):
        sb = entry.get(key) if isinstance(entry.get(key), dict) else {}
        for k in ("rows", "associates", "derivation"):
            for r in (sb.get(k) or []) if isinstance(sb.get(k), list) else []:
                if isinstance(r, dict):
                    related.append(_s(r.get("name")) or _s(r.get("segment")))
    names = [n for n in names if n]
    if not names:
        return None
    iss = _Issuer(ticker, names, [r for r in related if r])
    return iss if (iss.stems or iss.own_labels) else None


# ── the builder ───────────────────────────────────────────────────────────────

class _Registry:
    def __init__(self) -> None:
        self._items: dict[str, dict] = {}
        self._order: list[str] = []
        self.fields: dict[str, list[str]] = {}
        self._by_name_url: dict[str, str] = {}             # normalised research name -> URL (exact-match linking)
        self._name_date: dict[str, str] = {}               # normalised name of a link-less source -> its date key
        self.origins: dict[str, set] = {}                  # id -> every collector that added it (exclusion scope)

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
        self.origins.setdefault(sid, set()).add(origin or "")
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

    def exclude(self, issuer: Optional["_Issuer"]) -> list[dict]:
        """Removes the research-side items that name a different issuer (see _wrong_company); returns them."""
        out: list[dict] = []
        if issuer is None or not issuer.stems:
            return out
        for sid in list(self._order):
            it = self._items[sid]
            if it["type"] == "filing" or not (self.origins.get(sid, set()) <= _EXCLUDABLE_ORIGINS):
                continue                                     # filings and anything fetched for the ticker: never
            if it["type"] not in ("research", "search_result", "news", "release", "transcript", "company_ir"):
                continue
            reason = _wrong_company(it, issuer)
            if not reason:
                continue
            del self._items[sid]
            self._order.remove(sid)
            out.append({"id": sid, "title": it["title"], "url": it["url"], "type": it["type"], "reason": reason})
        if out:
            gone = {x["id"] for x in out}
            for k in list(self.fields):
                self.fields[k] = [i for i in self.fields[k] if i not in gone]
                if not self.fields[k]:
                    del self.fields[k]
        return out

    def finish(self, issuer: Optional["_Issuer"] = None) -> tuple[list[dict], dict[str, int]]:
        order = {t: i for i, t in enumerate(TYPE_ORDER)}
        first = {sid: i for i, sid in enumerate(self._order)}
        for it in self._items.values():
            note = it.get("tier")                            # a grade the run recorded (guidance source_tiers)
            it["tier_note"] = note or None
            it["tier"] = _tier(it, issuer, note)
        # low-tier sources last within their type group; nothing is dropped for tier alone
        items = sorted(self._items.values(),
                       key=lambda it: (order.get(it["type"], 99), it["tier"] == "low", first[it["id"]]))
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


def _covered_universe() -> list:
    names = _load_json(str(_DATA_DIR / "covered_universe.json")).get("names")
    return names if isinstance(names, list) else []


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
                  industry: Optional[Callable[[], dict]] = None, covered: Optional[Callable[[], list]] = None) -> dict:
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
    try:
        issuer = _issuer_for(ticker, data, entry, holdco or _holdco_templates, industry or _industry_inputs,
                             covered or _covered_universe)
    except Exception as exc:                               # noqa: BLE001 -- no identity: nothing is excluded
        logger.info("source identity skipped for %s: %s", ticker, exc)
        issuer = None
    excluded = reg.exclude(issuer)
    if excluded:
        gone = {x["id"] for x in excluded}
        research_refs = {k: v for k, v in research_refs.items() if v not in gone}
        # brief_refs keep the id: the brief's text cites it, and an id listed in `excluded` renders no marker
    items, counts = reg.finish(issuer)
    return {"version": VERSION, "items": items, "fields": reg.fields, "research_refs": research_refs,
            "brief_refs": brief_refs, "counts": counts, "excluded": excluded}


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
        if isinstance(reg, dict) and reg.get("items") is not None and reg.get("version") == VERSION:
            return reg                                     # an older shape (no tier / excluded) is rebuilt below
        tickers = [t for t in (data.get("tickers") or []) if isinstance(t, str)]
        return build_sources(data, ticker, primary=(not tickers or tickers[0] == ticker),
                             payload={"decisions": data.get("decisions")})
    except Exception as exc:                               # noqa: BLE001
        logger.warning("sources build skipped for %s: %s", ticker, exc)
        return None


def replace_brief_markers(text: str, reg: Optional[dict]) -> str:
    """The brief's [n] markers renumbered to the registry's numbers; an unresolved [n] becomes [?]; an [n] whose
    source was excluded as another company's disappears. Used by the PDF so its text and its Sources list share
    one numbering (the web does the same in Markdown)."""
    if not text or not reg:
        return text
    refs = reg.get("brief_refs") or {}
    num = {it["id"]: it["n"] for it in reg.get("items") or []}
    gone = {x.get("id") for x in reg.get("excluded") or [] if isinstance(x, dict)}

    def sub(m: "re.Match") -> str:
        k = m.group(1)
        if k not in refs:
            return m.group(0)
        sid = refs[k]
        if sid in num:
            return f"[{num[sid]}]"
        return "" if sid and sid in gone else "[?]"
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
           "items_for_field", "classify", "valid_url", "norm_url", "title_from_url", "TYPE_LABELS", "FIELD_KEYS",
           "LOW_TIER_HOSTS", "ESTABLISHED_TIER_HOSTS", "OTHER_ISSUER_WORDS"]
