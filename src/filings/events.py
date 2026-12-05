"""Filing and event watcher, the source half (owner, 2026-12-02).

One adapter per primary source, each returning the same event shape, a deterministic pre-filter that drops routine
filings without a model call, and the materiality judge -- one structured LLM call per ticker per poll, over the
ticker's new non-routine filings, against what its last report assumed.

    US  SEC EDGAR submissions (8-K items, 6-K, 10-Q/10-K/20-F/40-F, 13D, tender / merger forms, NT late filings)
        -- real time, where the existing US news feed (FMP) runs ~4.4h behind
    HK  HKEXnews announcements (results, profit warnings, inside information, notifiable / connected transactions)
    JP  TDnet (決算短信, 業績予想の修正, 配当, 自己株式, M&A) -- one day page serves every Tokyo name
    KR  DART list API (잠정실적, 주요사항보고서, 유상증자, 자기주식, 합병, 장래사업ㆍ경영계획, 기업가치제고계획)
    CN  cninfo (业绩预告/快报, 定期报告, 重大资产重组, 回购, 分红, 立案调查)
    SG  no primary-source API (SGX announcements need a browser token); SG stays on the news feed

Event: {event_id, ticker, source, form, title, url, filed_at (ISO, UTC where the source gives a time), items,
        signal: high | medium | routine, category}

Kill switch FILING_WATCH=off (the backend service checks it). Never raises: a source that fails returns [].
"""
from __future__ import annotations

import html
import json
import logging
import os
import re
import unicodedata
from datetime import date, datetime, timedelta, timezone
from typing import Callable, Optional

logger = logging.getLogger(__name__)

HIGH, MEDIUM, ROUTINE = "high", "medium", "routine"


def enabled() -> bool:
    return os.environ.get("FILING_WATCH", "on").strip().lower() not in ("0", "off", "false", "no")


def market_of(ticker: str) -> Optional[str]:
    t = (ticker or "").strip().upper()
    if t.endswith(".HK"):
        return "HK"
    if t.endswith(".SI"):
        return "SG"
    if t.endswith((".KS", ".KQ")):
        return "KR"
    if t.endswith((".SS", ".SZ")):
        return "CN"
    if t.endswith(".T"):
        return "JP"
    from src.filings.phase import market_of as _m
    return _m(t)


def _event(ticker, source, form, title, url, filed_at, *, doc_id, items=None, signal=ROUTINE, category="other",
           extra=None) -> dict:
    return {"event_id": f"{source}:{doc_id}", "ticker": ticker.upper(), "source": source, "form": form or "",
            "title": (title or "").strip()[:400], "url": url, "filed_at": filed_at, "items": items or [],
            "signal": signal, "category": category, **(extra or {})}


# ── classification (no model) ──────────────────────────────────────────────

#: 8-K item -> (signal, category). Items not listed are medium/other; 9.01 (exhibits) and 5.07 (vote results) alone
#: are routine.
SEC_ITEMS: dict[str, tuple[str, str]] = {
    "2.02": (HIGH, "results"), "4.02": (HIGH, "restatement"), "1.03": (HIGH, "distress"), "2.06": (HIGH, "impairment"),
    "2.01": (HIGH, "mna"), "1.01": (MEDIUM, "agreement"), "1.02": (MEDIUM, "agreement"), "2.03": (MEDIUM, "capital"),
    "2.04": (HIGH, "distress"), "2.05": (HIGH, "restructuring"), "3.01": (HIGH, "listing"), "3.02": (MEDIUM, "capital"),
    "3.03": (MEDIUM, "capital"), "4.01": (MEDIUM, "auditor"), "5.01": (HIGH, "control"), "5.02": (MEDIUM, "management"),
    "7.01": (MEDIUM, "disclosure"), "8.01": (MEDIUM, "other"), "5.03": (ROUTINE, "governance"),
    "5.07": (ROUTINE, "governance"), "9.01": (ROUTINE, "exhibits"), "5.08": (ROUTINE, "governance"),
}
SEC_FORMS: dict[str, tuple[str, str]] = {
    "10-Q": (MEDIUM, "periodic"), "10-K": (MEDIUM, "periodic"), "20-F": (MEDIUM, "periodic"), "40-F": (MEDIUM, "periodic"),
    "6-K": (MEDIUM, "disclosure"), "SC 13D": (HIGH, "control"), "SC 13D/A": (MEDIUM, "control"),
    "SC TO-T": (HIGH, "mna"), "SC TO-I": (MEDIUM, "capital"), "SC 14D9": (HIGH, "mna"), "DEFM14A": (HIGH, "mna"),
    "PREM14A": (HIGH, "mna"), "S-4": (HIGH, "mna"), "425": (MEDIUM, "mna"), "NT 10-K": (HIGH, "late_filing"),
    "NT 10-Q": (HIGH, "late_filing"), "NT 20-F": (HIGH, "late_filing"), "S-3": (MEDIUM, "capital"),
    "S-3ASR": (MEDIUM, "capital"), "424B5": (MEDIUM, "capital"), "424B2": (ROUTINE, "capital"),
    "15-12B": (HIGH, "listing"), "25-NSE": (HIGH, "listing"),
}

#: (regex on the normalised title, signal, category), first match wins. One table per source's language.
_HK_RULES = [
    # HK rule: a full annual / interim report always follows the results announcement, so it repeats known figures.
    (r"interim/half-year report|annual report|\[esg|environmental, social|中期報告|年報|環境、社會", ROUTINE, "periodic_report"),
    (r"transaction in own shares|voting rights and capital|total voting rights|share scheme|grant of (share )?awards|"
     r"grant of (share )?options|股份計劃|授出|exercise of (share )?options|next day disclosure|monthly return|翌日披露|月報表|form of proxy|代表委任|notification letter|"
     r"list of directors|董事名單|change in hong kong share registrar|date of board meeting|董事會會議召開日期", ROUTINE, "routine"),
    (r"profit warning|盈利警告|positive profit alert|盈利預告|inside information|內幕消息", HIGH, "guidance"),
    (r"(annual|interim|quarterly|final) results|業績公告|年度業績|中期業績|季度業績", HIGH, "results"),
    (r"very substantial|major transaction|非常重大|主要交易|privati[sz]ation|私有化|general offer|全面要約|"
     r"scheme of arrangement|協議安排", HIGH, "mna"),
    (r"rights issue|供股|placing|配售|subscription of new shares|認購新股|convertible bonds|可換股債券", HIGH, "capital"),
    (r"trading halt|短暫停牌|suspension of trading|暫停買賣|resumption|復牌|winding.up|清盤", HIGH, "listing"),
    (r"discloseable transaction|須予披露|connected transaction|關連交易|acquisition|收購|disposal|出售", MEDIUM, "mna"),
    (r"dividend|股息|派息|share buy.?back|購回|repurchase", MEDIUM, "capital"),
    (r"resignation|辭任|appointment|委任|change of (auditor|company secretary)|更換核數師", MEDIUM, "management"),
    (r"circular|通函|voluntary announcement|自願公告|business update|業務更新",
     MEDIUM, "disclosure"),
]
_JP_RULES = [
    (r"訂正|自己株式の取得状況|取得状況|コーポレート・ガバナンス|定款|独立役員|株主総会招集", ROUTINE, "routine"),
    (r"業績予想.*修正|配当予想.*修正|特別損失|特別利益|減損", HIGH, "guidance"),
    (r"決算短信", HIGH, "results"),
    (r"公開買付|TOB|株式交換|株式移転|合併|経営統合|事業譲渡|子会社化|買収", HIGH, "mna"),
    (r"第三者割当|新株|公募|自己株式の取得|自己株式の消却|株式分割", MEDIUM, "capital"),
    (r"中期経営計画|経営計画|資本コスト|株価を意識", HIGH, "guidance"),
    (r"代表取締役|社長|人事", MEDIUM, "management"),
    (r"配当|剰余金", MEDIUM, "capital"),
]
_KR_RULES = [
    (r"임원ㆍ주요주주특정증권|임원.주요주주|기재정정|첨부정정|증권발행실적|대규모기업집단", ROUTINE, "routine"),
    (r"잠정실적|영업\(잠정\)실적|매출액또는손익구조|손익구조30%", HIGH, "results"),
    (r"장래사업.?경영계획|기업가치제고계획|영업실적등에대한전망|공정공시", HIGH, "guidance"),
    (r"합병|분할|영업양수|영업양도|주식교환|공개매수|타법인주식및출자증권취득|최대주주변경", HIGH, "mna"),
    (r"유상증자|무상증자|감자|전환사채|신주인수권부사채|교환사채", HIGH, "capital"),
    (r"횡령|배임|상장폐지|관리종목|회생절차|부도|거래정지|매매거래정지", HIGH, "distress"),
    (r"자기주식|현금ㆍ현물배당|현금.현물배당|주식소각|배당", MEDIUM, "capital"),
    (r"단일판매ㆍ공급계약|단일판매.공급계약|투자판단관련주요경영사항|주요사항보고서", MEDIUM, "disclosure"),
    (r"사업보고서|반기보고서|분기보고서", MEDIUM, "periodic"),
    (r"주식등의대량보유상황보고서", MEDIUM, "control"),
]
_CN_RULES = [
    (r"摘要|英文版|更正|法律意见书|独立董事|监事会|核查意见|保荐|会议资料|提示性公告的补充", ROUTINE, "routine"),
    (r"业绩预告|业绩快报|业绩预增|业绩预减|业绩预亏|预盈|扭亏", HIGH, "guidance"),
    (r"年度报告|半年度报告|季度报告|中期报告", HIGH, "results"),
    (r"立案|处罚|退市|风险警示|\*ST|重大诉讼|仲裁|破产重整", HIGH, "distress"),
    (r"重大资产重组|资产重组|吸收合并|收购|要约", HIGH, "mna"),
    (r"非公开发行|定向增发|向特定对象发行|配股|可转换公司债券|可转债", HIGH, "capital"),
    (r"回购|利润分配|分红|派息|权益分派", MEDIUM, "capital"),
    (r"股权激励|员工持股|减持|增持|质押", MEDIUM, "control"),
    (r"董事长|总经理|总裁|辞职|聘任", MEDIUM, "management"),
    (r"停牌|复牌", HIGH, "listing"),
]


def _norm(s: str) -> str:
    return unicodedata.normalize("NFKC", s or "").lower()


def classify(rules: list, title: str) -> tuple[str, str]:
    t = _norm(title)
    for pat, sig, cat in rules:
        if re.search(pat, t, re.I):
            return sig, cat
    return MEDIUM, "other"


def classify_sec(form: str, items: list[str]) -> tuple[str, str]:
    f = (form or "").upper()
    if f in ("8-K", "8-K/A"):
        graded = [SEC_ITEMS.get(i, (MEDIUM, "other")) for i in items or []]
        if not graded:
            return MEDIUM, "disclosure"
        rank = {HIGH: 2, MEDIUM: 1, ROUTINE: 0}
        return max(graded, key=lambda g: rank[g[0]])
    if f in SEC_FORMS:
        return SEC_FORMS[f]
    if f.startswith(("4", "3", "5", "144", "SC 13G", "S-8", "11-K", "DEF 14A", "ARS", "8-A12B", "FWP", "CERT", "UPLOAD",
                     "CORRESP", "EFFECT", "D", "SD", "13F", "N-")):
        return ROUTINE, "routine"
    return ROUTINE, "other"


# ── US: SEC EDGAR submissions ──────────────────────────────────────────────

def _sec_get_json(url: str) -> Optional[dict]:
    from src.filings.sec_facts import _default_fetch_json
    return _default_fetch_json(url)


def sec_events(ticker: str, since: date, *, fetch_json: Callable[[str], Optional[dict]] = _sec_get_json,
               cik: Optional[str] = None) -> list[dict]:
    """Every filing since `since` from data.sec.gov/submissions (newest ~1000 are inline; enough for a poll)."""
    try:
        if cik is None:
            from src.filings.sec_facts import resolve_cik
            cik = resolve_cik(ticker)
        if not cik:
            return []
        doc = fetch_json(f"https://data.sec.gov/submissions/CIK{str(cik).zfill(10)}.json") or {}
        rec = ((doc.get("filings") or {}).get("recent") or {})
        forms = rec.get("form") or []
        out = []
        for i, form in enumerate(forms):
            fd = (rec.get("filingDate") or [None] * len(forms))[i]
            if not fd or fd < since.isoformat():
                continue
            acc = (rec.get("accessionNumber") or [""] * len(forms))[i]
            prim = (rec.get("primaryDocument") or [""] * len(forms))[i]
            acc_t = (rec.get("acceptanceDateTime") or [None] * len(forms))[i]
            items = [x.strip() for x in str((rec.get("items") or [""] * len(forms))[i] or "").split(",") if x.strip()]
            desc = (rec.get("primaryDocDescription") or [""] * len(forms))[i]
            sig, cat = classify_sec(form, items)
            url = (f"https://www.sec.gov/Archives/edgar/data/{int(cik)}/{acc.replace('-', '')}/{prim}"
                   if acc and prim else None)
            title = f"{form}" + (f" items {', '.join(items)}" if items else "") + (f": {desc}" if desc and desc != form else "")
            out.append(_event(ticker, "SEC EDGAR", form, title, url,
                              (acc_t or fd)[:19].replace("Z", "") if acc_t else f"{fd}T00:00:00",
                              doc_id=acc, items=items, signal=sig, category=cat))
        return out
    except Exception as exc:                               # noqa: BLE001
        logger.info("filing watch: SEC %s failed: %s", ticker, exc)
        return []


def sec_exhibit_99_url(url: Optional[str], fetch_json: Callable[[str], Optional[dict]] = _sec_get_json) -> Optional[str]:
    """The press release (Exhibit 99.x) in the same accession folder, or None. An 8-K 2.02 / 6-K body only points to
    it; the figures are in the exhibit."""
    if not url or "/Archives/edgar/data/" not in url:
        return None
    folder = url.rsplit("/", 1)[0]
    try:
        idx = fetch_json(folder + "/index.json") or {}
        names = [str(i.get("name") or "") for i in ((idx.get("directory") or {}).get("item") or [])]
    except Exception:                                      # noqa: BLE001
        return None
    primary = url.rsplit("/", 1)[-1].lower()
    docs = [n for n in names if n.lower().endswith((".htm", ".html")) and n.lower() != primary
            and not re.match(r"(\d{10}-\d{2}-\d{6}|r\d+\.htm)", n.lower())]
    for pat in (r"ex[-_]?99[-_.]?0?1|ex991|exhibit[-_]?99[-_.]?1", r"ex[-_]?99|exhibit[-_]?99",
                r"press|earnings|release|results|(^|[^a-z])pr(\d|[^a-z]|$)|q\dfy\d+pr"):
        hit = next((n for n in docs if re.search(pat, n.lower())), None)
        if hit:
            return f"{folder}/{hit}"
    return docs[0] if len(docs) == 1 else None


def sec_document_text(url: Optional[str], max_chars: int = 3500) -> str:
    """The primary document's visible text (8-K body, or the 6-K cover), for the judge. Empty on any failure.
    An 8-K 2.02 body usually points to Exhibit 99.1; the judge still gets the items and the cover text."""
    if not url or not url.endswith((".htm", ".html", ".txt")):
        return ""
    try:
        import requests
        from src.data.sec_edgar import _SEC_UA, _throttle
        _throttle()
        r = requests.get(url, headers={"User-Agent": _SEC_UA}, timeout=20)
        if r.status_code != 200:
            return ""
        txt = re.sub(r"(?is)<(script|style)[^>]*>.*?</\1>", " ", r.text[:400_000])
        txt = html.unescape(re.sub(r"<[^>]+>", " ", txt))
        return re.sub(r"\s+", " ", txt).strip()[:max_chars]
    except Exception:                                      # noqa: BLE001
        return ""


PDF_MAX_BYTES = 12 * 1024 * 1024


def pdf_head_text(url: Optional[str], max_pages: int = 3, max_chars: int = 3500, fetch_bytes=None) -> str:
    """The first pages of a filing PDF (HKEXnews / TDnet / cninfo), for the judge: a results announcement, profit
    warning, 業績予想の修正 or 业绩预告 states its figures up front. Empty on any failure or above PDF_MAX_BYTES."""
    if not url or not url.lower().split("?")[0].endswith(".pdf"):
        return ""
    try:
        if fetch_bytes is None:
            import requests
            r = requests.get(url, headers={"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64)"}, timeout=25, stream=True)
            if r.status_code != 200:
                return ""
            buf = bytearray()
            for chunk in r.iter_content(65536):
                buf.extend(chunk)
                if len(buf) > PDF_MAX_BYTES:
                    return ""
            blob = bytes(buf)
        else:
            blob = fetch_bytes(url) or b""
        import fitz                                        # PyMuPDF
        doc = fitz.open(stream=blob, filetype="pdf")
        parts = [doc[i].get_text("text") for i in range(min(max_pages, doc.page_count))]
        return re.sub(r"\s+", " ", " ".join(parts)).strip()[:max_chars]
    except Exception as exc:                               # noqa: BLE001
        logger.info("filing watch: pdf text failed %s: %s", url, exc)
        return ""


# ── HK: HKEXnews ───────────────────────────────────────────────────────────

def _hk_time(s: str) -> Optional[str]:
    """HKEXnews 'dd/mm/yyyy hh:mm' (HKT) -> ISO UTC."""
    m = re.match(r"(\d{2})/(\d{2})/(\d{4})(?:\s+(\d{2}):(\d{2}))?", str(s or "").strip())
    if not m:
        return None
    d, mo, y, hh, mm = m.groups()
    dt = datetime(int(y), int(mo), int(d), int(hh or 0), int(mm or 0)) - timedelta(hours=8)
    return dt.isoformat(timespec="seconds")


def hk_events(ticker: str, since: date, *, search=None) -> list[dict]:
    try:
        if search is None:
            from src.tools.hkex_news_api import search_hkex_announcements as search
        code = ticker.upper().split(".")[0]
        rows = search(code, category="-2", max_results=40) or []
        out = []
        for r in rows:
            at = _hk_time(r.get("date"))
            if not at or at[:10] < since.isoformat():
                continue
            raw = str(r.get("title") or "")
            sig, cat = classify(_HK_RULES, f"{raw} {r.get('category') or ''}")
            raw = re.sub(r"\s*\(\s*[\d.,]+\s*[KM]B\s*\)\s*$", "", raw, flags=re.I)
            m = re.match(r"^(.*?)\s*-\s*\[(.*?)\]\s*(.+)$", raw, flags=re.S)
            form, title = ((m.group(2).strip(), m.group(3).strip()) if m else (r.get("category") or "", raw))
            title = re.sub(r"\s+", " ", title)
            doc = (r.get("url") or "").rsplit("/", 1)[-1] or f"{code}-{at}-{abs(hash(title)) % 10**8}"
            out.append(_event(ticker, "HKEXnews", form, title, r.get("url"), at, doc_id=doc,
                              signal=sig, category=cat))
        return out
    except Exception as exc:                               # noqa: BLE001
        logger.info("filing watch: HKEX %s failed: %s", ticker, exc)
        return []


# ── JP: TDnet ──────────────────────────────────────────────────────────────

def jp_events(tickers: list[str], since: date, today: Optional[date] = None, *, day_rows=None) -> list[dict]:
    """One TDnet list per day serves every covered Tokyo name."""
    try:
        from src.markets import japan
        if day_rows is None:
            from src.markets.japan_filings import tdnet_day as day_rows
        today = today or date.today()
        want = {japan.local_code5(t): japan.to_canonical(t) for t in tickers if japan.is_jp_ticker(t)}
        want.pop(None, None)
        if not want:
            return []
        out = []
        d = max(since, today - timedelta(days=30))
        while d <= today:
            for r in day_rows(d) or []:
                t = want.get(r.get("code5"))
                if not t:
                    continue
                at = None
                if r.get("time"):
                    try:
                        hh, mm = str(r["time"]).split(":")[:2]
                        at = (datetime(d.year, d.month, d.day, int(hh), int(mm)) - timedelta(hours=9)).isoformat(timespec="seconds")
                    except ValueError:
                        at = None
                sig, cat = classify(_JP_RULES, r.get("title", ""))
                doc = (r.get("pdf_url") or "").rsplit("/", 1)[-1] or f"{r.get('code5')}-{d}-{abs(hash(r.get('title'))) % 10**8}"
                out.append(_event(t, "TDnet", "", r.get("title"), r.get("pdf_url"), at or f"{d.isoformat()}T00:00:00",
                                  doc_id=doc, signal=sig, category=cat,
                                  extra={"xbrl_url": r.get("xbrl_url")}))
            d += timedelta(days=1)
        return out
    except Exception as exc:                               # noqa: BLE001
        logger.info("filing watch: TDnet failed: %s", exc)
        return []


# ── KR: DART ───────────────────────────────────────────────────────────────

def kr_events(ticker: str, since: date, today: Optional[date] = None, *, get=None, corp_codes=None) -> list[dict]:
    try:
        from src.markets import korea, korea_dart as kd
        if not kd.api_key() and get is None:
            return []
        get = get or kd._get
        common = korea.common_of(ticker)
        corp = (corp_codes or kd._corp_codes)().get((common or "")[:6]) if common else None
        if not corp:
            return []
        end = today or date.today()
        resp = get("list.json", {"corp_code": corp["corp_code"], "bgn_de": since.strftime("%Y%m%d"),
                                 "end_de": end.strftime("%Y%m%d"), "page_count": 100})
        body = resp.json() if getattr(resp, "status_code", 200) == 200 else {}
        if str((body or {}).get("status")) not in ("000",):
            return []
        out = []
        for r in body.get("list") or []:
            nm = str(r.get("report_nm") or "")
            sig, cat = classify(_KR_RULES, nm)
            rcp = str(r.get("rcept_no") or "")
            dt = str(r.get("rcept_dt") or "")
            at = f"{dt[:4]}-{dt[4:6]}-{dt[6:8]}T00:00:00" if len(dt) == 8 else None
            if not rcp or not at:
                continue
            out.append(_event(ticker, "DART", "", nm.strip(), f"https://dart.fss.or.kr/dsaf001/main.do?rcpNo={rcp}", at,
                              doc_id=rcp, signal=sig, category=cat))
        return out
    except Exception as exc:                               # noqa: BLE001
        logger.info("filing watch: DART %s failed: %s", ticker, exc)
        return []


# ── CN: cninfo ─────────────────────────────────────────────────────────────

def cn_events(ticker: str, since: date, today: Optional[date] = None, *, post=None, org=None) -> list[dict]:
    try:
        from src.markets.china import normalize
        from src.tools import cninfo_api as ci
        t = normalize(ticker)
        org = org if org is not None else (ci.resolve_org(ticker) if t else None)
        if not org:
            return []
        post = post or ci._post
        end = today or date.today()
        sh = t.endswith(".SS")
        res = post("/new/hisAnnouncement/query", {
            "stock": f"{org['code']},{org['org_id']}", "tabName": "fulltext", "pageSize": 50, "pageNum": 1,
            "column": "sse" if sh else "szse", "plate": "sh" if sh else "sz", "category": "",
            "seDate": f"{since.isoformat()}~{end.isoformat()}", "isHLtitle": "true"})
        out = []
        for a in (res or {}).get("announcements") or [] if isinstance(res, dict) else []:
            title = re.sub(r"<[^>]+>", "", str(a.get("announcementTitle") or ""))
            try:
                at = datetime.fromtimestamp(float(a.get("announcementTime")) / 1000.0, tz=timezone.utc)
            except (TypeError, ValueError, OSError):
                continue
            sig, cat = classify(_CN_RULES, title)
            url = ci._STATIC + str(a.get("adjunctUrl") or "").lstrip("/") if a.get("adjunctUrl") else None
            out.append(_event(ticker, "cninfo", "", title, url, at.replace(tzinfo=None).isoformat(timespec="seconds"),
                              doc_id=str(a.get("announcementId") or a.get("adjunctUrl") or title), signal=sig, category=cat))
        return out
    except Exception as exc:                               # noqa: BLE001
        logger.info("filing watch: cninfo %s failed: %s", ticker, exc)
        return []


# ── the materiality judge (one call per ticker) ────────────────────────────

SEVERITIES = ("high", "medium", "low")
DRIVERS = ("revenue", "margins", "guidance", "capital_structure", "share_count", "dividend", "control", "risk",
           "accounting", "management")


def judge_prompt(ticker: str, prior: Optional[dict], events: list[dict]) -> tuple[str, str]:
    system = ("You are the materiality desk of an equity research team. For each new regulatory filing, decide whether "
              "it is MATERIAL to the company's valuation or to the thesis of our last report. Material means it changes, "
              "or very likely changes, revenue, margins, management guidance, capital structure, share count, dividends, "
              "control, legal or accounting risk. Results releases, guidance changes, profit warnings, M&A, offerings, "
              "restatements, late filings and regulatory actions are usually material; routine governance, small "
              "connected transactions, director dealings and administrative notices are not. A full annual / interim / "
              "quarterly REPORT that follows a results announcement already made repeats known figures: not material "
              "unless it reveals something new. Routine funding for a large bank or insurer (debt tenders, note issues, "
              "capital instrument calls) is not material unless it changes capital ratios or the share count. Judge "
              "only what the filing says; never guess figures it does not contain. Write `why` for a customer: what was "
              "filed and its effect, with the figures it states; never mention our report, its existence, or this "
              "review. Respond in JSON format.")
    if any(e.get("source") == "News event" for e in events):
        # Owner, 2026-12-05 (material news events): a press-reported event, judged by the same desk. The item lists the
        # story's headlines and outlets instead of a filing's text, and the company's own filings in the same window.
        system += (" Some items are NEWS EVENTS, not filings: a cluster of press reports about one development, with "
                   "its headlines, outlets and dates. Judge the development the reports describe (a congressional "
                   "hearing, an investigation, a lawsuit, export controls, a management change, an accounting or "
                   "filing delay), not the volume of coverage: commentary, opinion and stock-move stories are not "
                   "material on their own, and a law firm advertising for plaintiffs is not a lawsuit unless one is "
                   "filed. State only facts the headlines carry. When the company's own filings in the same window "
                   "bear on the development (a late-filing notice, an 8-K), name them in `why`.")
    ctx = "No prior report on file."
    if prior:
        ctx = (f"Our last report ({str(prior.get('run_at') or '')[:10]}): rating {prior.get('rating') or 'n/a'}, "
               f"12-month target {prior.get('target')}, intrinsic value {prior.get('iv')}. "
               f"Key assumptions: {'; '.join((prior.get('assumptions') or [])[:5]) or 'n/a'}. "
               f"Watched catalysts: {'; '.join((prior.get('catalysts') or [])[:5]) or 'n/a'}.")
    lines = []
    for i, e in enumerate(events):
        bit = f"[{i}] {e['source']} {e.get('form') or ''} {e['filed_at'][:16]} -- {e['title']}"
        if e.get("items"):
            bit += f" (8-K items {', '.join(e['items'])})"
        if e.get("forecast_change"):
            bit += f" | filed forecast: {e['forecast_change']}"
        if e.get("text"):
            bit += f"\n    excerpt: {e['text'][:3000 if e.get('source') == 'News event' else 1500]}"
        lines.append(bit)
    human = (f"Ticker: {ticker}\n{ctx}\n\nNew filings:\n" + "\n".join(lines) +
             "\n\nReturn a JSON object: {\"judgements\": [{\"index\": 0, \"material\": true|false, "
             "\"severity\": \"high|medium|low\", \"drivers\": [one or more of " + ", ".join(DRIVERS) + "], "
             "\"why\": \"one sentence a customer can read: what was filed and what it does to our numbers or thesis\", "
             "\"direction\": \"positive|negative|mixed|unclear\"}]} -- one entry per filing, same indexes.")
    return system, human


def parse_judgement(raw: dict, n: int) -> dict[int, dict]:
    out: dict[int, dict] = {}
    for j in (raw or {}).get("judgements") or []:
        try:
            i = int(j.get("index"))
        except (TypeError, ValueError):
            continue
        if not 0 <= i < n:
            continue
        sev = str(j.get("severity") or "").lower()
        out[i] = {"material": bool(j.get("material")), "severity": sev if sev in SEVERITIES else "medium",
                  "drivers": [d for d in (j.get("drivers") or []) if d in DRIVERS][:5],
                  "why": str(j.get("why") or "")[:400],
                  "direction": str(j.get("direction") or "unclear").lower()[:10]}
    return out


def fallback_judgement(e: dict) -> dict:
    """No model available: the filing type decides, and says so."""
    high = e.get("signal") == HIGH
    return {"material": high, "severity": "medium" if high else "low", "drivers": [],
            "why": f"{e['source']} {e.get('form') or ''} {e['category']} filing (classified by filing type; the "
                   f"materiality review was unavailable)".replace("  ", " "),
            "direction": "unclear", "fallback": True}


def _default_llm(system: str, human: str) -> Optional[dict]:
    from src.llm.models import ModelProvider, get_model
    from src.memory.report_recap import RECAP_MODEL_NAME
    llm = get_model(RECAP_MODEL_NAME, ModelProvider.ALIBABA, None)
    if llm is None:
        return None
    try:
        from src.research_ideas.complacency import qwen_throttle
        qwen_throttle.acquire(weight=1.0)
    except Exception:                                      # noqa: BLE001
        pass
    raw = llm.invoke([("system", system), ("human", human)])
    text = raw.content if hasattr(raw, "content") else str(raw)
    s, e = text.find("{"), text.rfind("}")
    return json.loads(text[s:e + 1]) if 0 <= s < e else None


def judge(ticker: str, prior: Optional[dict], events: list[dict], llm: Callable[[str, str], Optional[dict]] = _default_llm
          ) -> list[dict]:
    """Each event with {material, severity, drivers, why, direction}; routine events are never sent and stay
    non-material. One model call for the ticker's batch; a failed call falls back to the filing type."""
    out = [dict(e) for e in events]
    todo = [i for i, e in enumerate(out) if e.get("signal") != ROUTINE]
    for i, e in enumerate(out):
        if i not in todo:
            e.update({"material": False, "severity": "low", "drivers": [], "why": "", "direction": "unclear"})
    if not todo:
        return out
    batch = [out[i] for i in todo][:15]
    got: dict[int, dict] = {}
    try:
        system, human = judge_prompt(ticker, prior, batch)
        got = parse_judgement(llm(system, human) or {}, len(batch))
    except Exception as exc:                               # noqa: BLE001
        logger.info("filing watch: judge %s failed: %s", ticker, exc)
    for k, i in enumerate(todo):
        out[i].update(got.get(k) or fallback_judgement(out[i]))
    return out
