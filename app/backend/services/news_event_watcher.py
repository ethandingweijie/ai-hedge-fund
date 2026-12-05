"""Material news events (owner, 2026-12-05).

The filing watcher (filing_watcher.py) only sees what a company files. NVDA's CEO testified to the Senate on
2026-12-03 -- chip smuggling to China, a securities class action, senators probing exports -- and ~15 reputable
stories sat in news_items with nothing flagging them. This watcher gives press-reported events the filing treatment.

Every hour, piggy-backed on the filing_watch task (worker.run_filing_watch_task), for the same covered tickers:

  1. **Cluster** the last WINDOW_HOURS of the ticker's news_items into stories -- deterministic, no model: titles are
     reduced to distinctive key terms (the company's own name, which is in every headline, drops out via the name
     cache and the ticker's month of headlines; Chinese titles use character bigrams), an item joins the story it
     shares the most terms with, and stories naming the same trigger family are one event. Market wraps and
     fund-flow lists are never clustered.
  2. **Qualify** a story when it has >= MIN_REPUTABLE items from the reputable-outlet allow-list (REPUTABLE) from at
     least MIN_OUTLETS different newsrooms, or any item names a trigger (hearing, testimony, subpoena, probe, class
     action, export controls, CEO departure, restatement, fraud, delisting, profit warning ... and the Chinese
     equivalents). YouTube, Motley Fool, 24/7 Wall St, Seeking Alpha and the like never count and never trigger
     (EXCLUDED); press-release wires never count toward volume and trigger only as a lawsuit / class action (a law
     firm "investigating claims" is advertising).
  3. **Judge** qualifying stories with the SAME materiality judge the filings use (src/filings/events.judge): one
     fast-tier call per ticker per poll, against prior_context(ticker), the story presented as one "News event" item
     -- headline set, outlets, dates -- with the ticker's recent non-routine filings beside it, so the judge can link
     e.g. NVDA's NT 10-Q of 2026-12-04 in its why.
  4. **Store** every judged story in `news_events` (a new table: event_id stable from the story's first-seen items,
     the item ids and key terms it has absorbed, its outlets as links). A story judged once is not judged again as
     articles arrive, unless it materially grows: its reputable count doubles (and reaches MIN_REPUTABLE), or a new
     trigger family appears (a hearing story that turns into a CEO departure).

A material story then does what a material filing does (filing_watcher.material_since unions it in, labelled
"Material event (news)" with its source links): "New since this report" on web, mobile and PDF, the bell and web
push, the next analysis of the ticker (a material development, kind "news_event"), and -- high severity on a
published report -- a steward re-valuation proposal. The MCP connector's get_filing_alerts lists them as news_events.

Kill switch NEWS_EVENT_WATCH=off. Cost: clustering is free; the judge is one fast-tier call per ticker that has a new
or grown qualifying story in the poll.
"""
from __future__ import annotations

import hashlib
import json
import logging
import os
import re
import unicodedata
from collections import Counter
from datetime import datetime, timedelta, timezone
from typing import Callable, Iterable, Optional

logger = logging.getLogger(__name__)

#: the source label stored and shown for a news event (the filings show "SEC EDGAR", "HKEXnews", ...)
NEWS_SOURCE = "News event"
LABEL = "Material event (news)"
WINDOW_HOURS = int(os.environ.get("NEWS_EVENT_WINDOW_HOURS", "48") or 48)
MIN_REPUTABLE = int(os.environ.get("NEWS_EVENT_MIN_REPUTABLE", "3") or 3)
#: ...from at least this many different reputable newsrooms (one desk's three daily flow lists are not an event)
MIN_OUTLETS = int(os.environ.get("NEWS_EVENT_MIN_OUTLETS", "2") or 2)
#: how far back a stored story can absorb a new cluster (so day 3 of a story is not a new event)
MATCH_DAYS = 7
#: headlines the judge sees per story, and links kept on the stored event
JUDGE_HEADLINES = 14
KEEP_SOURCES = 12


def enabled() -> bool:
    return os.environ.get("NEWS_EVENT_WATCH", "on").strip().lower() not in ("0", "off", "false", "no")


def _now() -> datetime:
    return datetime.now(timezone.utc)


def _ts(v) -> str:
    """news_items.published_at (sqlite text 'YYYY-MM-DD HH:MM:SS', PG text or timestamp) -> 'YYYY-MM-DDTHH:MM:SS'."""
    if isinstance(v, datetime):
        if v.tzinfo:
            v = v.astimezone(timezone.utc).replace(tzinfo=None)
        return v.isoformat(timespec="seconds")
    s = str(v or "").strip().replace(" ", "T")
    if len(s) > 19 and s[19] in "+-Z":
        try:
            return (datetime.fromisoformat(s.replace("Z", "+00:00")).astimezone(timezone.utc)
                    .replace(tzinfo=None).isoformat(timespec="seconds"))
        except ValueError:
            pass
    return s[:19]


# ── outlets ────────────────────────────────────────────────────────────────

#: Reputable newsrooms: count toward the volume threshold (owner list, 2026-12-05, plus the HK/SG/China desks).
REPUTABLE = frozenset({
    "reuters.com", "bloomberg.com", "wsj.com", "ft.com", "cnbc.com", "apnews.com", "ap.org", "nytimes.com",
    "washingtonpost.com", "economist.com", "barrons.com", "marketwatch.com", "businessinsider.com", "techcrunch.com",
    "theinformation.com", "nikkei.com", "asia.nikkei.com", "scmp.com", "caixin.com", "caixinglobal.com",
    "straitstimes.com", "businesstimes.com.sg", "channelnewsasia.com", "theedgesingapore.com", "theedgemarkets.com",
    "investopedia.com", "fortune.com", "axios.com", "politico.com", "bbc.com", "bbc.co.uk", "theguardian.com",
    "latimes.com", "yicai.com", "21jingji.com", "stcn.com", "cls.cn", "thepaper.cn", "jiemian.com", "nbd.com.cn",
    "eeo.com.cn", "cnstock.com", "cs.com.cn", "hkej.com", "thestandard.com.hk",
})
#: AKShare (Chinese) and yfinance (SG) feeds name the outlet, not its domain.
REPUTABLE_NAMES = ("财新", "财联社", "证券时报", "第一财经", "21世纪经济报道", "澎湃新闻", "界面新闻", "每日经济新闻",
                   "经济观察", "上海证券报", "中国证券报", "信报", "南华早报", "日经", "Reuters", "Bloomberg",
                   "Wall Street Journal", "Financial Times", "CNBC", "Associated Press", "Barron's", "MarketWatch",
                   "Business Insider", "Nikkei", "South China Morning Post", "Caixin", "Straits Times", "Business Times",
                   "CNA", "The Edge")
EXCLUDED_NAMES = ("youtube", "motley fool", "seeking alpha", "zacks", "simply wall st", "insider monkey", "benzinga",
                  "investorplace", "tipranks", "gurufocus", "24/7 wall st", "marketbeat")
WIRE_NAMES = ("pr newswire", "globe newswire", "globenewswire", "business wire", "newsfile", "accesswire")
#: Never count, never trigger: video, retail stock-picking and opinion mills, content farms.
EXCLUDED = frozenset({
    "youtube.com", "youtu.be", "fool.com", "247wallst.com", "seekingalpha.com", "zacks.com", "benzinga.com",
    "gurufocus.com", "invezz.com", "marketbeat.com", "defenseworld.net", "finbold.com", "stockanalysis.com",
    "investorplace.com", "insidermonkey.com", "tipranks.com", "etftrends.com", "schaeffersresearch.com",
    "fxempire.com", "simplywall.st", "aaii.com", "thestreet.com", "kiplinger.com", "nasdaq.com",
})
#: Press-release wires: a law-firm "investor alert" is a trigger, never volume.
WIRES = frozenset({"prnewswire.com", "globenewswire.com", "businesswire.com", "newsfilecorp.com", "accesswire.com",
                   "einpresswire.com", "accessnewswire.com", "newswire.ca"})
#: Items the filing watcher itself put in the feed: filings are judged there, never twice.
FILING_SITES = ("sec edgar", "hkexnews", "tdnet", "dart", "cninfo")
FILING_HOSTS = frozenset({"sec.gov", "hkexnews.hk", "hkex.com.hk", "cninfo.com.cn", "dart.fss.or.kr", "tdnet.info"})

REPUTABLE_T, WIRE_T, OTHER_T, EXCLUDED_T, FILING_T = "reputable", "wire", "other", "excluded", "filing"


def _host(site: Optional[str], url: Optional[str] = None) -> str:
    s = (site or "").strip().lower()
    if not s and url:
        m = re.match(r"https?://([^/]+)", url.strip().lower())
        s = m.group(1) if m else ""
    s = re.sub(r"^https?://", "", s).split("/")[0]
    return s[4:] if s.startswith("www.") else s


def _in(host: str, domains: frozenset) -> bool:
    return any(host == d or host.endswith("." + d) for d in domains)


def outlet_class(site: Optional[str], url: Optional[str] = None) -> str:
    """reputable | wire | other | excluded | filing, from the publisher domain (FMP), the outlet name (AKShare,
    yfinance) or, failing both, the link's host."""
    raw = (site or "").strip()
    low = raw.lower()
    hosts = {h for h in (_host(site), _host(None, url) if url else "") if h}
    if any(_in(h, FILING_HOSTS) for h in hosts) or low in FILING_SITES:
        return FILING_T
    if any(_in(h, EXCLUDED) for h in hosts) or any(n in low for n in EXCLUDED_NAMES):
        return EXCLUDED_T
    if any(_in(h, WIRES) for h in hosts) or any(n in low for n in WIRE_NAMES):
        return WIRE_T
    if any(_in(h, REPUTABLE) for h in hosts) or any(n.lower() in low for n in REPUTABLE_NAMES):
        return REPUTABLE_T
    return OTHER_T


# ── triggers ───────────────────────────────────────────────────────────────

#: (family, pattern on the normalised title). First family per pattern; a title can carry several families.
TRIGGERS: list[tuple[str, str]] = [
    ("testimony", r"\bhearings?\b|\btestif(y|ied|ies|ying)\b|\btestimony\b|\bsubpoena|\bgrill(ed|ing)\b.*\b(senat|congress|lawmaker|house)"),
    ("investigation", r"\bprobe[sd]?\b|\bprobing\b|\binvestigat(ion|ions|ing|e|es|ed)\b|\binquiry\b|\bdoj\b|\braid(ed)?\b"),
    ("litigation", r"class[- ]action|\blawsuits?\b|\bsued\b|\bsues\b|\bindict(ed|ment)\b|\bcharged\b|\bsettle(s|d|ment)\b.*\b(sec|doj|ftc)\b"),
    ("export_control", r"export (ban|bans|control|controls|curb|curbs|restriction|restrictions|license|licen[cs]es)|"
                       r"\bsanction(s|ed)?\b|\bentity list\b|\bsmuggl"),
    # a product recall, not "I do not recall"
    ("recall", r"\b(recalls?|recalled|recalling)\b.{0,40}\b(vehicles?|cars?|trucks?|products?|units?|devices?|drugs?|"
               r"batch(es)?|models?|phones?|batter(y|ies)|airbags?|chargers?)\b|\b(safety|voluntary|product|vehicle)\s+recalls?\b"),
    ("management", r"\b(ceo|cfo|chief executive|chief financial officer|chairman|chairwoman|founder)\b.{0,40}"
                   r"\b(resign|resigns|resigned|resignation|depart|departs|departure|steps? down|stepping down|fired|"
                   r"ousted|exits?|leav(e|es|ing)|replaced|terminated)\b|\b(resign|resigns|resigned|fired|ousted)\b.{0,30}\b(ceo|cfo|chief executive)\b"),
    ("accounting", r"\brestat(e|es|ed|ement)\b|\baccounting\b|\bmaterial weakness|\bauditor\b.{0,20}\b(resign|quit|warn)|"
                   r"\b(delay|delays|delayed|miss|misses|late)\b.{0,30}\b(10-q|10-k|20-f|filing|annual report|results)\b|\bnt 10-[qk]\b"),
    ("fraud", r"\bfraud\b|\bshort[- ]seller\b|\bshort report\b|\bponzi\b|\bembezzl"),
    ("listing", r"\bdelist(ing|ed|s)?\b|\btrading halt\b|\bsuspended trading\b|\bbankrupt"),
    ("guidance", r"guidance cut|cuts? (its |full-year |annual )?(guidance|outlook|forecast)|"
                 r"lower(s|ed)? (its |full-year |annual )?(guidance|outlook|forecast)|profit warning|warns? on (profit|sales|earnings)|"
                 r"slash(es|ed)? (its )?(guidance|outlook|forecast)"),
    # Chinese (HK / China names): hearing, testimony, investigation, class action, export controls, sanctions, recall,
    # resignation, fraud, restatement, delisting, profit warning.
    ("testimony", r"听证|聽證|作证|作證|传唤|傳喚"),
    ("investigation", r"调查|調查|立案|约谈|約談|被查|留置"),
    ("litigation", r"集体诉讼|集體訴訟|诉讼|訴訟|起诉|起訴"),
    ("export_control", r"出口管制|禁令|制裁|实体清单|實體清單|走私"),
    ("recall", r"召回"),
    ("management", r"(董事长|董事長|总裁|總裁|行政总裁|行政總裁|首席执行官|首席執行官|ceo|cfo).{0,8}(辞职|辭職|离职|離職|被免|下台|卸任)"),
    ("fraud", r"财务造假|財務造假|造假|欺诈|欺詐|做空报告|做空報告"),
    ("accounting", r"会计差错|會計差錯|重述|审计师辞任|核數師辭任|延迟披露|延遲披露"),
    ("listing", r"退市|除牌|停牌|暂停买卖|暫停買賣"),
    ("guidance", r"盈利预警|盈利預警|业绩预警|業績預警|下调.{0,4}(指引|预期)|下調.{0,4}(指引|預期)"),
]
_TRIGGER_RX = [(fam, re.compile(p, re.I)) for fam, p in TRIGGERS]
#: A wire item triggers only as a filed lawsuit / class action: law-firm "investigates claims" and "securities fraud"
#: copy is advertising, not an event.
WIRE_FAMILIES = ("litigation",)
#: Market wraps and fund-flow lists: about the tape, not the company; never clustered.
_ROUTINE_RX = re.compile(r"港股通|南向资金|南向資金|北向资金|北向資金|成交活跃股|成交活躍股|龙虎榜|龍虎榜|融资融券|融資融券|"
                         r"资金流向|資金流向|主力资金|净买入|淨買入|净卖出|淨賣出|"
                         r"stocks? making (the )?biggest moves|biggest (stock )?movers|premarket movers|stocks? to watch|"
                         r"top (gainers|losers)|^market (open|close)\b|stock market today|before the bell|"
                         r"will s&p 500 open|dow jones futures|to watch (this|next) week|\bweek ahead\b|what to watch|"
                         r"things to know|morning brief", re.I)
#: law-firm advertising language: still a litigation trigger, but never the story's headline
_LAWFIRM_RX = re.compile(r"investor(s)? (alert|notice)|shareholder (alert|notice)|reminds? (investors|shareholders)|"
                         r"lead plaintiff|deadline|secure counsel|law (firm|offices)|\bllp\b|investors with (losses|substantial)",
                         re.I)


def _norm(s: str) -> str:
    return unicodedata.normalize("NFKC", s or "").lower()


def triggers_in(title: str) -> list[str]:
    t = _norm(title)
    out: list[str] = []
    for fam, rx in _TRIGGER_RX:
        if fam not in out and rx.search(t):
            out.append(fam)
    return out


# ── clustering (deterministic, no model) ───────────────────────────────────

_STOP = frozenset("""
a an the and or but of to in on at by for from with as is are was were be been being it its it's this that these those
he she they we you i his her their our your him them us me my not no yes so if than then there here what which who whom
whose why how when where while after before over under into onto about against between through during amid amidst
says say said tells told report reports reported according new latest today now just more most less least very much
many some any all also can could will would should may might must does did do doing done has have had having get gets
got up down out off again still yet ever even only own same other another each every both few such too s t
stock stocks share shares investor investors market markets price prices trading trade traders buy sell hold why
company companies inc corp corporation ltd plc group holdings co nyse nasdaq week weeks day days year years month
months quarter here's what heres know need want look looks looking big top key one two three first last next time
amp quot via update updates live news breaking analyst analysts wall street
""".split())

_WORD_RX = re.compile(r"[a-z][a-z0-9'&\-]*[a-z0-9]|[a-z]|\d{2,}")
_CJK_RX = re.compile("[\u3400-\u9fff\uf900-\ufaff]+")


def _stem(w: str) -> str:
    w = w.strip("'-&").replace("'s", "")
    if len(w) > 5 and w.endswith("ies"):
        return w[:-3] + "y"
    if len(w) > 6 and w.endswith("ing"):
        return w[:-3]
    if len(w) > 5 and w.endswith("ed"):
        return w[:-2]
    if len(w) > 4 and w.endswith("s") and not w.endswith("ss"):
        return w[:-1]
    return w


def terms(title: str) -> set[str]:
    """A headline's key terms: stemmed content words (>= 3 letters, no stop words) and CJK character bigrams."""
    t = _norm(title)
    out: set[str] = set()
    for w in _WORD_RX.findall(_CJK_RX.sub(" ", t)):
        if w in _STOP or len(w) < 3:
            continue
        s = _stem(w)
        if s and s not in _STOP and len(s) >= 3:
            out.add(s)
    for run in _CJK_RX.findall(t):
        if len(run) == 1:
            continue
        out.update(run[i:i + 2] for i in range(len(run) - 1))
    return out


def _common_terms(token_sets: list[set[str]], ticker: str, names: Iterable[str] = (),
                  background: Iterable[str] = ()) -> set[str]:
    """The ticker's own name in its own feed: in most headlines, so it links nothing. Document frequency >= 40% in the
    ticker's longer feed (`background` titles, at least 8) -- or, without one, >= 70% in the window itself (a big
    story's own words, "Jensen Huang" in a hearing week, stay) -- plus the ticker symbol and the company-name words."""
    common = set()
    bg = [terms(b) for b in background or ()]
    if len(bg) >= 8:
        df = Counter(t for s in bg for t in s)
        common |= {t for t, c in df.items() if c / len(bg) >= 0.4}
    elif len(token_sets) >= 6:
        n = len(token_sets)
        df = Counter(t for s in token_sets for t in s)
        common = {t for t, c in df.items() if c / n >= 0.7}
    base = (ticker or "").split(".")[0].lower()
    if base:
        common |= {base, _stem(base)}
    for nm in names:
        common |= terms(nm)
    return common


def _shared(a: set[str], b: Counter) -> int:
    return sum(1 for t in a if b.get(t, 0) >= 1)


def _joins(a: set[str], b: Counter) -> int:
    """How well an item fits a story: the number of shared key terms when they are >= 2 and cover >= 25% of the
    item's terms (one is enough for an item with only one or two terms); 0 when it does not fit."""
    if not a:
        return 0
    shared = _shared(a, b)
    need = 2 if len(a) >= 3 else 1
    return shared if shared >= need and shared / len(a) >= 0.25 else 0


def _family_of(its: list[dict]) -> Optional[str]:
    """A story's primary trigger family: the one most of its items carry (ties: TRIGGERS order)."""
    c = Counter(f for i in its for f in i["_fam"])
    if not c:
        return None
    order = [f for f, _ in TRIGGERS]
    return sorted(c, key=lambda f: (-c[f], order.index(f)))[0]


def cluster(items: list[dict], ticker: str, names: Iterable[str] = (), background: Iterable[str] = ()) -> list[dict]:
    """Group a ticker's items into events, deterministically (same input, same output).

    1. Stories: items oldest first; each joins the story it shares the most key terms with (a trigger family counts
       as a shared term, so two "class action" headlines link on one more word), else starts one.
    2. Events: stories with the same primary trigger family are one event (every "hearing" story of the window is the
       hearing); a story with no trigger joins the event it shares >= 2 terms with, or one term the event's items use
       >= 3 times ("Jensen Huang's Capitol Hill crucible" joins the hearing).
    Returns events with their items (each item gains `terms`, `outlet`, `triggers`)."""
    rows = []
    for it in items:
        oc = outlet_class(it.get("site"), it.get("url"))
        if oc == FILING_T or _ROUTINE_RX.search(_norm(it.get("title") or "")):
            continue
        rows.append({**it, "published_at": _ts(it.get("published_at")), "outlet": oc,
                     "_terms": terms(it.get("title") or "")})
    rows.sort(key=lambda r: (r["published_at"], str(r.get("item_id") or "")))
    common = _common_terms([r["_terms"] for r in rows], ticker, names, background)
    stories: list[dict] = []
    for r in rows:
        r["terms"] = sorted(r.pop("_terms") - common)
        r["_fam"] = triggers_in(r.get("title") or "")
        # video / stock-picking outlets link a story but never trigger one
        r["triggers"] = ([] if r["outlet"] == EXCLUDED_T else
                         [f for f in r["_fam"] if f in WIRE_FAMILIES] if r["outlet"] == WIRE_T else r["_fam"])
        ts = set(r["terms"]) | {f"#{f}" for f in r["_fam"]}
        best, score = None, 0
        for s in stories:
            k = _joins(ts, s["_tf"])
            if k > score:
                best, score = s, k
        if best is None:
            best = {"items": [], "_tf": Counter()}
            stories.append(best)
        best["items"].append(r)
        best["_tf"].update(ts)
    events: list[dict] = []
    by_fam: dict[str, dict] = {}
    loose = []
    for s in stories:
        fam = _family_of(s["items"])
        if fam is None:
            loose.append(s)
        elif fam in by_fam:
            by_fam[fam]["items"] += s["items"]
            by_fam[fam]["_tf"].update(s["_tf"])
        else:
            by_fam[fam] = {"items": list(s["items"]), "_tf": Counter(s["_tf"])}
            events.append(by_fam[fam])
    for s in loose:
        st = {t for t in s["_tf"] if not t.startswith("#")}
        best, score = None, 0
        for e in events:
            shared = [t for t in st if e["_tf"].get(t, 0) >= 1]
            strong = any(e["_tf"][t] >= 3 for t in shared)
            k = len(shared) if (len(shared) >= 2 or strong) else 0
            if k > score:
                best, score = e, k
        if best is None:
            events.append({"items": list(s["items"]), "_tf": Counter(s["_tf"])})
        else:
            best["items"] += s["items"]
            best["_tf"].update(s["_tf"])
    for e in events:
        e["items"].sort(key=lambda r: (r["published_at"], str(r.get("item_id") or "")))
    events.sort(key=lambda e: (e["items"][0]["published_at"], str(e["items"][0].get("item_id") or "")))
    return [_summarise(e, ticker) for e in events]


def _summarise(s: dict, ticker: str) -> dict:
    its = s["items"]
    tf: Counter = s["_tf"]
    rep = [i for i in its if i["outlet"] == REPUTABLE_T]
    trig: list[str] = []
    for i in its:
        for f in i["triggers"]:
            if f not in trig:
                trig.append(f)
    # the headline: the newest reputable item naming the trigger, else the newest reputable, then other outlets the
    # same way, then a wire's lawsuit notice; never a law firm's advertising when anything else carries the story
    def _pick(outlet, need_trigger):
        return next((i for i in reversed(its) if i["outlet"] == outlet and (i["triggers"] or not need_trigger)
                     and not (outlet == WIRE_T and not need_trigger and _LAWFIRM_RX.search(i["title"] or ""))), None)
    lead = (_pick(REPUTABLE_T, True) or _pick(REPUTABLE_T, False) or _pick(OTHER_T, True) or _pick(OTHER_T, False)
            or _pick(WIRE_T, True) or its[-1])
    ranked = [(t, c) for t, c in tf.most_common() if not t.startswith("#")]
    key_terms = [t for t, c in ranked if c >= 2][:12] or [t for t, _ in ranked[:8]]
    return {"ticker": ticker.upper(), "items": its, "item_ids": [str(i.get("item_id")) for i in its],
            "first_at": its[0]["published_at"], "last_at": its[-1]["published_at"],
            "item_count": len(its), "reputable_count": len(rep),
            "reputable_outlets": sorted({_host(i.get("site"), i.get("url")) or str(i.get("site")) for i in rep}),
            "triggers": trig, "terms": key_terms, "headline": str(lead.get("title") or "")[:300],
            "url": lead.get("url")}


def qualifies(story: dict, min_reputable: int = MIN_REPUTABLE, min_outlets: int = MIN_OUTLETS) -> bool:
    """>= min_reputable reputable items from >= min_outlets newsrooms, or any trigger."""
    volume = story["reputable_count"] >= min_reputable and len(story["reputable_outlets"]) >= min_outlets
    return volume or bool(story["triggers"])


def event_id_for(ticker: str, story: dict) -> str:
    """Stable id from the story's first-seen item (its earliest item when first judged)."""
    seed = f"{ticker.upper()}|{story['item_ids'][0] if story['item_ids'] else story['headline']}"
    return "news:" + hashlib.sha1(seed.encode("utf-8", "replace")).hexdigest()[:16]


def sources_of(story: dict, keep: int = KEEP_SOURCES) -> list[dict]:
    """The story's links for the report and the judge: reputable first, then other outlets, then wires; newest first
    within each; excluded outlets (video, stock-picking) are never shown."""
    rank = {REPUTABLE_T: 0, OTHER_T: 1, WIRE_T: 2}
    its = [i for i in story["items"] if i["outlet"] in rank]
    its.sort(key=lambda i: (rank[i["outlet"]], [-ord(c) for c in i["published_at"]]))
    return [{"title": str(i.get("title") or "")[:240], "url": i.get("url"), "site": _host(i.get("site"), i.get("url"))
             or i.get("site"), "published_at": i["published_at"], "outlet": i["outlet"]} for i in its[:keep]]


# ── storage ────────────────────────────────────────────────────────────────

_DDL = ("CREATE TABLE IF NOT EXISTS news_events (event_id TEXT PRIMARY KEY, ticker TEXT NOT NULL, headline TEXT NOT NULL, "
        "url TEXT, first_at TEXT NOT NULL, last_at TEXT NOT NULL, filed_at TEXT NOT NULL, item_count INTEGER, "
        "reputable_count INTEGER, judged_reputable INTEGER, triggers_json TEXT, terms_json TEXT, item_ids_json TEXT, "
        "sources_json TEXT, related_json TEXT, material INTEGER, severity TEXT, direction TEXT, drivers_json TEXT, "
        "why TEXT, judged_by TEXT, judged_at TEXT, created_at TEXT NOT NULL, updated_at TEXT NOT NULL)")
_IDX = "CREATE INDEX IF NOT EXISTS idx_news_events_ticker ON news_events(ticker, filed_at)"
_COLS = ("event_id", "ticker", "headline", "url", "first_at", "last_at", "filed_at", "item_count", "reputable_count",
         "judged_reputable", "triggers_json", "terms_json", "item_ids_json", "sources_json", "related_json", "material",
         "severity", "direction", "drivers_json", "why", "judged_by", "judged_at", "created_at", "updated_at")


def ensure_table() -> None:
    from src.data import db
    db.ensure_table(_DDL)
    db.ensure_table(_IDX)


def _row(r, key, idx):
    try:
        return r[key]
    except Exception:                                      # noqa: BLE001
        return r[idx]


def _j(v, default):
    try:
        out = json.loads(v) if v else default
        return out if isinstance(out, type(default)) else default
    except (TypeError, ValueError):
        return default


def _load(r) -> dict:
    d = {c: _row(r, c, i) for i, c in enumerate(_COLS)}
    for c, default in (("triggers_json", []), ("terms_json", []), ("item_ids_json", []), ("sources_json", []),
                       ("related_json", []), ("drivers_json", [])):
        d[c[:-5]] = _j(d.pop(c), default)
    d["material"] = bool(d.get("material"))
    return d


def recent_events(ticker: str, days: int = MATCH_DAYS, now: Optional[datetime] = None) -> list[dict]:
    from src.data import db
    since = ((now or _now()) - timedelta(days=days)).replace(tzinfo=None).isoformat(timespec="seconds")
    rows = db.query("SELECT " + ", ".join(_COLS) + " FROM news_events WHERE ticker = ? AND last_at >= ? "
                    "ORDER BY first_at", [ticker.upper(), since]) or []
    return [_load(r) for r in rows]


def _write(e: dict) -> None:
    from src.data import db
    vals = [e["event_id"], e["ticker"], e["headline"][:300], e.get("url"), e["first_at"], e["last_at"], e["filed_at"],
            e.get("item_count"), e.get("reputable_count"), e.get("judged_reputable"), json.dumps(e.get("triggers") or []),
            json.dumps(e.get("terms") or []), json.dumps((e.get("item_ids") or [])[-400:]),
            json.dumps(e.get("sources") or [], ensure_ascii=False), json.dumps(e.get("related") or [], ensure_ascii=False),
            1 if e.get("material") else 0, e.get("severity"), e.get("direction"), json.dumps(e.get("drivers") or []),
            e.get("why"), e.get("judged_by"), e.get("judged_at"), e.get("created_at") or _iso(), _iso()]
    upd = ", ".join(f"{c} = EXCLUDED.{c}" for c in _COLS if c not in ("event_id", "created_at"))
    db.execute(f"INSERT INTO news_events ({', '.join(_COLS)}) VALUES ({', '.join('?' * len(_COLS))}) "
               f"ON CONFLICT (event_id) DO UPDATE SET {upd}", vals)


def _iso(dt: Optional[datetime] = None) -> str:
    return (dt or _now()).replace(tzinfo=None).isoformat(timespec="seconds")


# ── matching a story to what is already stored (dedupe) ────────────────────

def match_stored(story: dict, stored: list[dict]) -> Optional[dict]:
    """The stored event this story continues: it holds one of the story's items, or the key terms overlap (Jaccard
    >= 0.3) -- the second covers day 3 of a story whose first articles have left the window."""
    ids = set(story["item_ids"])
    for s in stored:
        if ids & set(s.get("item_ids") or []):
            return s
    st = set(story["terms"])
    best, best_j = None, 0.0
    for s in stored:
        o = set(s.get("terms") or [])
        if not st or not o:
            continue
        j = len(st & o) / len(st | o)
        if j >= 0.3 and j > best_j:
            best, best_j = s, j
    return best


def grew(story: dict, prev: dict, min_reputable: int = MIN_REPUTABLE) -> bool:
    """A judged story is re-judged only when it materially grows: the reputable count doubles (and reaches the volume
    threshold), or a trigger family appears that the judged story did not have."""
    judged = int(prev.get("judged_reputable") or 0)
    now = story["reputable_count"]
    if now >= max(min_reputable, 2 * judged) and now > judged:
        return True
    return bool(set(story["triggers"]) - set(prev.get("triggers") or []))


# ── one poll ───────────────────────────────────────────────────────────────

def window_items(ticker: str, since_iso: str) -> list[dict]:
    from src.data import db
    rows = db.query("SELECT item_id, ticker, published_at, title, url, site, source_tier FROM news_items "
                    "WHERE ticker = ? AND published_at >= ? ORDER BY published_at", [ticker.upper(), since_iso.replace("T", " ")]) or []
    cols = ("item_id", "ticker", "published_at", "title", "url", "site", "source_tier")
    return [{c: _row(r, c, i) for i, c in enumerate(cols)} for r in rows]


def background_titles(ticker: str, since_iso: str, limit: int = 300) -> list[str]:
    """The ticker's headlines over the last month: what is in most of them is its own name, not an event."""
    from src.data import db
    rows = db.query("SELECT title FROM news_items WHERE ticker = ? AND published_at >= ? ORDER BY published_at DESC LIMIT ?",
                    [ticker.upper(), since_iso.replace("T", " "), limit]) or []
    return [str(_row(r, "title", 0) or "") for r in rows]


_NAME_NOISE = re.compile(r"\b(inc|corp|corporation|co|company|ltd|limited|plc|group|holdings?|class [a-z]|the|sa|ag|nv|se|"
                         r"incorporated|technologies|technology)\b\.?", re.I)


def company_names(ticker: str) -> list[str]:
    """The company's name from the name cache (never a network call), plus its Chinese name for China / HK lines.
    Generic words (Inc, Holdings, Technologies) are dropped so they never become 'the name'."""
    from src.data import db
    out: list[str] = []
    try:
        if db.table_exists("company_name_cache"):
            r = db.query_one("SELECT name FROM company_name_cache WHERE ticker = ?", [ticker.upper()])
            if r and _row(r, "name", 0):
                out.append(_NAME_NOISE.sub(" ", str(_row(r, "name", 0))))
    except Exception:                                      # noqa: BLE001
        pass
    try:
        from src.markets.china import company_name_zh
        zh = company_name_zh(ticker)
        if zh:
            out.append(zh)
    except Exception:                                      # noqa: BLE001
        pass
    return out


def related_filings(ticker: str, since_iso: str) -> list[dict]:
    """The ticker's non-routine filings since the window opened (material first), for the judge to link."""
    from src.data import db
    try:
        from app.backend.services.filing_watcher import ensure_table as _fe
        _fe()
        rows = db.query("SELECT source, form, title, url, filed_at, material, severity, why FROM filing_events "
                        "WHERE ticker = ? AND filed_at >= ? AND signal <> 'routine' ORDER BY material DESC, filed_at DESC "
                        "LIMIT 6", [ticker.upper(), since_iso[:19]]) or []
    except Exception as exc:                               # noqa: BLE001
        logger.info("news events: related filings for %s unreadable: %s", ticker, exc)
        return []
    cols = ("source", "form", "title", "url", "filed_at", "material", "severity", "why")
    return [{c: _row(r, c, i) for i, c in enumerate(cols)} for r in rows]


def as_judge_event(story: dict, related: list[dict]) -> dict:
    """The story in the filing judge's event shape: source "News event", the headline set as its excerpt."""
    lines = [f"Press reports ({story['item_count']} items, {story['reputable_count']} from reputable newsrooms: "
             f"{', '.join(story['reputable_outlets']) or 'none'}) between {story['first_at'][:16]} and "
             f"{story['last_at'][:16]} UTC."]
    if story["triggers"]:
        lines.append(f"Event terms: {', '.join(story['triggers'])}.")
    lines.append("Headlines:")
    for s in sources_of(story, keep=JUDGE_HEADLINES):
        tag = " (press-release wire)" if s["outlet"] == WIRE_T else ""
        lines.append(f"- {s['published_at'][:16]} {s['site']}{tag}: {s['title'][:160]}")
    if related:
        lines.append("The company's own filings in the same window:")
        for f in related:
            lines.append(f"- {f.get('source')} {f.get('form') or ''} {str(f.get('filed_at'))[:16]}: {f.get('title')}"
                         + (f" -- judged material: {f.get('why')}" if f.get("material") and f.get("why") else ""))
    return {"event_id": story.get("event_id") or event_id_for(story["ticker"], story), "ticker": story["ticker"],
            "source": NEWS_SOURCE, "form": "", "title": story["headline"], "url": story.get("url"),
            "filed_at": story["last_at"], "items": [], "signal": "high", "category": "news",
            "text": "\n".join(lines)}


def poll(*, tickers: Optional[list[str]] = None, now: Optional[datetime] = None,
         items_fn: Callable[[str, str], list[dict]] = window_items,
         related_fn: Callable[[str, str], list[dict]] = related_filings,
         judge_fn: Optional[Callable] = None, prior_fn: Optional[Callable[[str], Optional[dict]]] = None,
         names_fn: Optional[Callable[[str], list[str]]] = None,
         background_fn: Optional[Callable[[str, str], list[str]]] = None) -> dict:
    """Cluster, qualify, de-duplicate against the store, judge the new and the grown, store, return what is new."""
    if not enabled():
        return {"enabled": False}
    from app.backend.services import filing_watcher as fw
    from src.filings import events as ev
    ensure_table()
    now = now or _now()
    since = (now - timedelta(hours=WINDOW_HOURS)).replace(tzinfo=None).isoformat(timespec="seconds")
    tickers = fw.covered_tickers() if tickers is None else tickers
    prior_fn = prior_fn or fw.prior_context
    stats = {"stories": 0, "qualifying": 0, "judged": 0, "updated": 0, "material": 0}
    new_events: list[dict] = []
    for t in tickers:
        try:
            items = items_fn(t, since)
        except Exception as exc:                           # noqa: BLE001
            logger.info("news events: items for %s unreadable: %s", t, exc)
            continue
        if not items:
            continue
        try:
            names = (names_fn or company_names)(t)
            background = (background_fn or background_titles)(t, (now - timedelta(days=30)).replace(tzinfo=None).isoformat(timespec="seconds"))
        except Exception as exc:                           # noqa: BLE001
            logger.info("news events: names / background for %s unreadable: %s", t, exc)
            names, background = [], []
        stories = cluster(items, t, names, background)
        stats["stories"] += len(stories)
        qual = [s for s in stories if qualifies(s)]
        stats["qualifying"] += len(qual)
        if not qual:
            continue
        stored = recent_events(t, now=now)
        todo: list[tuple[dict, Optional[dict]]] = []
        used: set[str] = set()
        for s in qual:
            prev = match_stored(s, stored)
            if prev is not None and prev["event_id"] in used:
                continue            # a second fragment of a story this poll already re-judges
            if prev is not None:
                used.add(prev["event_id"])
            if prev is None:
                s["event_id"] = event_id_for(t, s)
                todo.append((s, None))
            elif grew(s, prev):
                s["event_id"] = prev["event_id"]
                todo.append((s, prev))
            else:
                # absorbed without a new verdict: keep its items and links current, so the next poll still matches it
                merged = {**prev, "item_ids": list(dict.fromkeys((prev.get("item_ids") or []) + s["item_ids"])),
                          "last_at": max(prev["last_at"], s["last_at"]), "item_count": max(int(prev.get("item_count") or 0), s["item_count"]),
                          "reputable_count": max(int(prev.get("reputable_count") or 0), s["reputable_count"]),
                          "terms": list(dict.fromkeys((prev.get("terms") or []) + s["terms"]))[:24],
                          "sources": _merge_sources(prev.get("sources") or [], sources_of(s))}
                if merged["item_ids"] != prev.get("item_ids") or merged["last_at"] != prev["last_at"]:
                    try:
                        _write(merged)
                        stats["updated"] += 1
                    except Exception as exc:               # noqa: BLE001
                        logger.warning("news events: update %s failed: %s", prev["event_id"], exc)
        if not todo:
            continue
        related = related_fn(t, since)
        cand = [as_judge_event(s, related) for s, _ in todo]
        res = (judge_fn or ev.judge)(t, prior_fn(t), cand)
        stats["judged"] += len(todo)
        for (s, prev), j in zip(todo, res):
            if j.get("fallback"):
                # no verdict (model unavailable): store nothing, so the next poll asks again
                continue
            e = {"event_id": s["event_id"], "ticker": t.upper(), "headline": s["headline"], "url": s.get("url"),
                 "first_at": min(s["first_at"], (prev or {}).get("first_at") or s["first_at"]), "last_at": s["last_at"],
                 # the event's "as of" for "new since this report": when it was (re)judged on the press it had then
                 "filed_at": s["last_at"],
                 "item_count": s["item_count"], "reputable_count": s["reputable_count"],
                 "judged_reputable": s["reputable_count"], "triggers": list(dict.fromkeys(((prev or {}).get("triggers") or []) + s["triggers"])),
                 "terms": list(dict.fromkeys(s["terms"] + ((prev or {}).get("terms") or [])))[:24],
                 "item_ids": list(dict.fromkeys(((prev or {}).get("item_ids") or []) + s["item_ids"])),
                 "sources": _merge_sources((prev or {}).get("sources") or [], sources_of(s)),
                 "related": [{k: f.get(k) for k in ("source", "form", "title", "url", "filed_at")} for f in related
                             if f.get("material")][:3],
                 "material": bool(j.get("material")), "severity": j.get("severity"), "direction": j.get("direction"),
                 "drivers": j.get("drivers") or [], "why": j.get("why"), "judged_by": "model", "judged_at": _iso(now),
                 "created_at": (prev or {}).get("created_at")}
            # a grown story keeps an earlier "material" verdict's date if the new verdict is weaker
            if prev and prev.get("material") and not e["material"]:
                e.update({k: prev.get(k) for k in ("material", "severity", "direction", "drivers", "why", "filed_at")})
            try:
                _write(e)
            except Exception as exc:                       # noqa: BLE001
                logger.warning("news events: store %s failed: %s", e["event_id"], exc)
                continue
            if e["material"] and not (prev and prev.get("material") and prev.get("severity") == e["severity"]):
                stats["material"] += 1
                new_events.append({**e, "kind": "news", "source": NEWS_SOURCE, "form": "", "title": e["headline"]})
    return {"enabled": True, "tickers": len(tickers), "since": since, **stats,
            "material_events": [{k: e.get(k) for k in ("ticker", "headline", "filed_at", "severity", "why", "url")}
                                for e in new_events][:50],
            "_new_events": new_events}


def _merge_sources(old: list[dict], new: list[dict], keep: int = KEEP_SOURCES) -> list[dict]:
    seen, out = set(), []
    rank = {REPUTABLE_T: 0, OTHER_T: 1, WIRE_T: 2}
    for s in sorted([*new, *old], key=lambda s: (rank.get(s.get("outlet"), 3), [-ord(c) for c in str(s.get("published_at") or "")])):
        k = s.get("url") or s.get("title")
        if k in seen:
            continue
        seen.add(k)
        out.append(s)
    return out[:keep]


async def run_poll() -> dict:
    """The worker body (after the filing poll, so the same hour's filings are on file for the judge)."""
    import asyncio
    res = await asyncio.to_thread(poll)
    new_events = res.pop("_new_events", []) or []
    if new_events:
        try:
            from app.backend.services import notifications
            res["notifications"] = await asyncio.to_thread(notifications.fanout_filings, new_events)
        except Exception as exc:                           # noqa: BLE001
            logger.warning("news events: notifications failed: %s", exc)
    return res


# ── reads: the report, the next run, the steward, MCP ──────────────────────

def as_watch_event(e: dict) -> dict:
    """A stored event in the filing-watch event shape the report, PDF and MCP read, marked kind "news"."""
    return {"event_id": e["event_id"], "ticker": e["ticker"], "kind": "news", "source": NEWS_SOURCE, "label": LABEL,
            "form": "", "title": e["headline"], "url": e.get("url"), "filed_at": e["filed_at"],
            "first_at": e.get("first_at"), "severity": e.get("severity"), "direction": e.get("direction"),
            "drivers": e.get("drivers") or [], "why": e.get("why"), "judged_by": e.get("judged_by"),
            "reputable_count": e.get("reputable_count"), "item_count": e.get("item_count"),
            "sources": [{k: s.get(k) for k in ("title", "url", "site", "published_at")} for s in (e.get("sources") or [])][:6],
            "related_filings": e.get("related") or []}


def material_since(ticker: str, since_iso: Optional[str], limit: int = 20, severity: Optional[str] = None) -> list[dict]:
    """Material news events for the ticker dated after `since_iso` (a report's run_at), newest first."""
    from src.data import db
    if not ticker or not since_iso or not enabled():
        return []
    try:
        ensure_table()
        sql = ("SELECT " + ", ".join(_COLS) + " FROM news_events WHERE ticker = ? AND material = 1 AND filed_at > ?"
               + (" AND severity = ?" if severity else "") + " ORDER BY filed_at DESC LIMIT ?")
        rows = db.query(sql, [ticker.upper(), str(since_iso)[:19].replace(" ", "T"), *([severity] if severity else []), limit]) or []
    except Exception as exc:                               # noqa: BLE001
        logger.info("news events: material_since(%s) failed: %s", ticker, exc)
        return []
    return [as_watch_event(_load(r)) for r in rows]


def material_for(tickers: list[str], since_iso: str, limit: int = 50) -> list[dict]:
    """Material news events across tickers since `since_iso`, newest first (the MCP alerts)."""
    from src.data import db
    if not tickers or not enabled():
        return []
    out: list[dict] = []
    try:
        ensure_table()
        for i in range(0, len(tickers), 200):
            chunk = [t.upper() for t in tickers[i:i + 200]]
            rows = db.query("SELECT " + ", ".join(_COLS) + " FROM news_events WHERE material = 1 AND filed_at >= ? AND ticker IN ("
                            + ", ".join("?" * len(chunk)) + ") ORDER BY filed_at DESC LIMIT ?", [since_iso[:19], *chunk, limit]) or []
            out.extend(as_watch_event(_load(r)) for r in rows)
    except Exception as exc:                               # noqa: BLE001
        logger.info("news events: material_for failed: %s", exc)
        return []
    out.sort(key=lambda e: str(e.get("filed_at") or ""), reverse=True)
    return out[:limit]


def development_for(ticker: str, since_iso: Optional[str]) -> Optional[dict]:
    """The material news events since the ticker's last report as ONE development for the next run (kind
    "news_event"): the research is amended from the reporting, which the sources carry."""
    evs = material_since(ticker, since_iso, limit=4)
    if not evs:
        return None
    top = evs[0]
    head = top["title"] if len(evs) == 1 else f"{len(evs)} material news events since the last report, latest: {top['title']}"
    srcs = []
    for e in evs:
        for s in (e.get("sources") or [])[:4]:
            srcs.append({"title": f"{s.get('site') or ''}: {s.get('title') or ''}".strip(": ")[:200], "url": s.get("url"),
                         "date": str(s.get("published_at") or "")[:10], "fact": e.get("why") or ""})
    return {"kind": "news_event", "headline": head[:200], "date": str(top["filed_at"])[:10],
            "summary": " | ".join(f"{str(e['filed_at'])[:10]}: {e.get('why') or e['title']}" for e in evs)[:900],
            "relevance": top.get("why") or top["title"], "sources": srcs[:8]}


# ── owner tools (admin routes) ─────────────────────────────────────────────

def list_events(ticker: Optional[str] = None, days: int = 7, material_only: bool = False) -> list[dict]:
    """Judged events, newest first (GET /admin/news-events)."""
    from src.data import db
    ensure_table()
    since = (_now() - timedelta(days=max(1, min(int(days or 7), 180)))).replace(tzinfo=None).isoformat(timespec="seconds")
    sql = "SELECT " + ", ".join(_COLS) + " FROM news_events WHERE filed_at > ?"
    params: list = [since]
    if ticker:
        sql += " AND ticker = ?"
        params.append(ticker.upper())
    if material_only:
        sql += " AND material = 1"
    rows = db.query(sql + " ORDER BY filed_at DESC LIMIT 300", params) or []
    out = []
    for r in rows:
        d = _load(r)
        d.pop("item_ids", None)
        out.append(d)
    return out


def preview(ticker: str, now: Optional[datetime] = None) -> dict:
    """The window's stories for one ticker, which qualify and why -- no model call, nothing written."""
    now = now or _now()
    since = (now - timedelta(hours=WINDOW_HOURS)).replace(tzinfo=None).isoformat(timespec="seconds")
    t = ticker.upper()
    items = window_items(t, since)
    stories = cluster(items, t, company_names(t),
                      background_titles(t, (now - timedelta(days=30)).replace(tzinfo=None).isoformat(timespec="seconds")))
    return {"ticker": t, "since": since, "items": len(items), "enabled": enabled(),
            "stories": [{"qualifies": qualifies(s), "headline": s["headline"], "item_count": s["item_count"],
                         "reputable_count": s["reputable_count"], "reputable_outlets": s["reputable_outlets"],
                         "triggers": s["triggers"], "terms": s["terms"], "first_at": s["first_at"], "last_at": s["last_at"],
                         "items": [{"at": i["published_at"], "outlet": i["outlet"], "site": i.get("site"),
                                    "triggers": i["triggers"], "title": i.get("title")} for i in s["items"]]}
                        for s in sorted(stories, key=lambda s: (not qualifies(s), -s["item_count"]))]}
