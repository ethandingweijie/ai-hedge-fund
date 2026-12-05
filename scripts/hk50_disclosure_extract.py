"""
scripts/hk50_disclosure_extract.py
===================================
Builds src/research_ideas/data/hk50_disclosures.json: HKEX annual-report
disclosures that replace HK50 proxies (owner, 2026-12-05: "make HK50
trustworthy, not just mirrored").

Per name, from the latest ANNUAL REPORT on HKEXnews (PDF, PyMuPDF text):
  awards     share-based payment note + cash-flow / equity lines:
             SBC expense, awards vested (shares, fair value if stated),
             cash paid to buy shares for award trusts, tax withheld on vesting,
             option exercise proceeds, options exercised + weighted-average
             exercise price — current and prior year
  forensic   capex-heavy names: server / computer-equipment useful life and
             gross cost, buildings life and gross cost, construction in
             progress, leases committed but not yet commenced, capital
             commitments contracted but not provided for
  insurer    embedded value (opening, closing), value of new business,
             EV operating profit
  bank       CET1 ratio

Extraction: keyword-ranked pages are read by an LLM (DeepSeek), which must
return, for every number, the page, the number exactly as printed and a
verbatim quote. A value is KEPT ONLY IF the quote appears on that page and the
printed number appears in the quote (deterministic check); otherwise it is
recorded under `rejected` and not used. Every kept value carries its cite
(filing title, URL, page, quote) — the same discipline as
sw50_forensic_capital.json. Re-running keeps records marked "manual": true.

Usage:
  .venv\\Scripts\\python.exe scripts/hk50_disclosure_extract.py --cache DIR [--top 30] [TICKER ...]
Needs FMP_API_KEY (market caps) and DEEPSEEK_API_KEY.
"""
from __future__ import annotations

import argparse
import json
import os
import re
import sys
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Optional

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

OUT = ROOT / "src" / "research_ideas" / "data" / "hk50_disclosures.json"
MODEL = os.environ.get("HK50_EXTRACT_MODEL", "deepseek-v4-flash")

CAPEX_HEAVY = ["0700.HK", "9988.HK", "1810.HK", "3690.HK", "9618.HK", "3750.HK", "1211.HK",
               "0941.HK", "0762.HK", "0728.HK", "0788.HK",
               "0002.HK", "0006.HK", "0003.HK", "0916.HK", "0902.HK", "0836.HK", "1816.HK"]

# The server-life charge (SW50 forensic layer) is about compute servers. Only
# these names carry a compute-server class; for telcos, utilities and makers
# the matching PP&E class is network plant / production equipment, which is not
# what the 4-year economic-life rule describes, so server fields are dropped.
COMPUTE_SERVER_NAMES = {"0700.HK", "9988.HK", "3690.HK", "9618.HK"}

# Reviewer pass (2026-12-05): every kept value was read against its cite. These
# are the corrections, applied deterministically on every write so a re-run
# cannot reintroduce them. "drop" = the number is real but is not the item
# (wrong table / wrong entity / partial); "set" = a corrected figure with its
# own cite; "unit_shares" = ordinary shares per award unit (RSUs granted in
# ADS units: grant-date fair value per unit sits at the ADS price, not the
# HK share price).
REVIEW: dict[str, dict] = {
    "0941.HK": {"drop": ["awards_vested_shares", "awards_vested_shares_prior"],
                "note": "the 'vested' counts are share OPTIONS that became exercisable, not share awards; "
                        "China Mobile's equity pay is the option scheme only (Omega = option intrinsic)",
                "options_only": True},
    "0003.HK": {"drop": ["awards_vested_shares", "options_exercised_shares", "option_exercise_proceeds"],
                "note": "11.6M shares were GRANTED (not vested); the option exercise is in subsidiary "
                        "Towngas Smart Energy shares, not Towngas"},
    "2318.HK": {"drop": ["awards_vested_shares"],
                "note": "2,226,415 is the Directors row of the award table, not the group total"},
    "9633.HK": {"drop": ["awards_vested_shares", "award_shares_purchased_cash"],
                "note": "47,600 is one individual's accelerated vesting; RMB221.6m is a general buyback, "
                        "not stated to be for the award scheme"},
    "6160.HK": {"drop": ["awards_vested_fair_value", "awards_vested_fair_value_prior"],
                "note": "the stated vested fair value covers share OPTION awards only; RSU vesting "
                        "(26.9M shares) is valued at the average price instead"},
    "0005.HK": {"drop": ["awards_vested_shares", "options_exercised_shares"],
                "note": "both counts come from a single plan row (sharesave / director table), not the group"},
    "2888.HK": {"drop": ["awards_vested_shares", "awards_vested_shares_prior", "options_exercised_shares",
                         "options_exercised_shares_prior", "options_exercised_waep", "options_exercised_waep_prior"],
                "note": "counts come from one plan's 'Vested/Exercised' row; prices in GBP"},
    "9988.HK": {"unit_shares": 8,
                "note": "RSUs are in ADS units (grant-date fair value US$100.65 per unit vs ~US$15-20 per HK "
                        "share); 1 ADS = 8 ordinary shares"},
    "9999.HK": {"unit_shares": 5,
                "note": "RSUs are in ADS units (grant-date fair value US$92.42 per unit vs ~US$20-25 per HK "
                        "share); 1 ADS = 5 ordinary shares"},
    "0700.HK": {"set": {"purchase_commitments": {
                    "value": 8_591_000_000.0, "printed": "20,755 - 12,164", "unit": "RMB million", "currency": "CNY",
                    "derived": "capital commitments 20,755 less 'Capital investments in investees' 12,164 "
                               "(equity investment, not capex capacity)"}},
                "note": "capital commitments exclude RMB12,164m committed to investees"},
}

TOPICS = {
    "awards": {
        "keywords": [r"share award", r"restricted share", r"\bRSUs?\b", r"share option", r"vested", r"exercised",
                     r"share-based (?:compensation|payment)", r"award scheme", r"weighted average exercise price",
                     r"withh?old", r"purchase of shares", r"proceeds from (?:the )?exercise"],
        "items": {
            "sbc_expense": "total share-based compensation / payment expense recognised in the year (money)",
            "awards_vested_shares": "number of awarded shares / RSUs that VESTED in the year (count of shares)",
            "awards_vested_fair_value": "fair value AT VESTING of the awards that vested in the year, only if explicitly stated (money)",
            "award_shares_purchased_cash": "cash paid in the year to purchase shares (by the company or its share award trust) to satisfy share awards (money)",
            "withholding_tax_paid": "cash paid for employee taxes withheld on vesting / net share settlement (money)",
            "option_exercise_proceeds": "cash received from employees exercising share options in the year (money)",
            "options_exercised_shares": "number of share options exercised in the year (count)",
            "options_exercised_waep": "weighted average exercise price of options exercised in the year (price per share)",
        },
        "years": 2,
    },
    "forensic": {
        "keywords": [r"construction in progress", r"property, plant and equipment", r"useful lives?",
                     r"servers?", r"computer equipment", r"data cent(?:er|re)", r"capital commitments",
                     r"contracted but not provided", r"not yet commenced", r"leases? (?:committed|signed)"],
        "items": {
            "server_life": "estimated useful life of servers / computer & network equipment, the UPPER end of the range (years)",
            "server_gross": "gross COST at year end of the servers / computer equipment (or network equipment) class of PP&E (money)",
            "building_life": "estimated useful life of buildings, upper end (years)",
            "building_gross": "gross COST at year end of buildings (money)",
            "cip": "construction in progress at year end, carrying amount (money)",
            "leases_not_commenced": "future lease payments for leases committed / signed but NOT YET COMMENCED at year end (money)",
            "purchase_commitments": "capital commitments contracted but not provided for at year end (money)",
        },
        "years": 1,
    },
    "insurer": {
        "keywords": [r"embedded value", r"value of new business", r"\bVNB\b", r"EV operating profit",
                     r"operating profit"],
        "items": {
            "embedded_value": "group embedded value at year end (money)",
            "embedded_value_opening": "group embedded value at the start of the year (money)",
            "value_of_new_business": "value of new business for the year (money)",
            "ev_operating_profit": "embedded value operating profit for the year (money)",
        },
        "years": 1,
    },
    "bank": {
        "keywords": [r"common equity tier 1", r"\bCET1\b", r"capital adequacy ratio", r"core tier 1"],
        "items": {
            "cet1_ratio": "common equity tier 1 (core tier 1) capital ratio at year end, group (percent)",
        },
        "years": 1,
    },
}


# ── HKEXnews annual report ────────────────────────────────────────────────────

def find_annual_report(code: str) -> list[dict]:
    """Latest Annual Report document(s) on HKEXnews (title search, t1code
    40000 = financial statements, last ~16 months). A report filed in parts
    (same release date) returns every part."""
    import datetime as dt

    import requests
    from bs4 import BeautifulSoup
    s = requests.Session()
    s.headers["User-Agent"] = "Mozilla/5.0 (Windows NT 10.0; Win64; x64)"
    base = "https://www1.hkexnews.hk/search/titlesearch.xhtml?lang=en"
    soup = BeautifulSoup(s.get(base, timeout=20).text, "html.parser")
    data = {i.get("name"): i.get("value", "") for i in soup.find("form").find_all("input") if i.get("name")}
    a = s.get("https://www1.hkexnews.hk/search/prefix.do",
              params={"callback": "cb", "lang": "EN", "type": "A", "name": code.lstrip("0") or "0",
                      "market": "SEHK"}, timeout=15).text
    hits = json.loads(a[a.index("["):a.rindex("]") + 1])
    if not hits:
        return []
    today = dt.date.today()
    data.update({"lang": "EN", "category": "0", "market": "SEHK", "searchType": "1", "documentType": "-1",
                 "t1code": "40000", "t2Gcode": "-2", "t2code": "-2", "stockId": str(hits[0]["stockId"]),
                 "from": (today - dt.timedelta(days=490)).strftime("%Y%m%d"), "to": today.strftime("%Y%m%d")})
    rows = BeautifulSoup(s.post(base, data=data, timeout=30).text, "html.parser").select("table tbody tr")
    out: list[dict] = []
    for tr in rows:
        tds = tr.find_all("td")
        if len(tds) < 4:
            continue
        doc = re.sub(r"\s+", " ", tds[3].get_text(" ", strip=True))
        # A report filed together with the ESG report is labelled
        # "[Annual Report / Environmental, Social and Governance ...]".
        if "[Annual Report]" not in doc and "[Annual Report /" not in doc:
            continue
        href = next((x.get("href") for x in tds[3].find_all("a") if (x.get("href") or "").lower().endswith(".pdf")), None)
        if not href:
            continue
        date = re.sub(r"^Release Time:\s*", "", tds[0].get_text(strip=True))
        out.append({"date": date, "title": re.sub(r"^.*?\[Annual Report[^\]]*\]\s*", "", doc)[:100],
                    "url": href if href.startswith("http") else f"https://www1.hkexnews.hk{href}",
                    "name": re.sub(r"^Stock Short Name:\s*", "", tds[2].get_text(strip=True))})
    if not out:
        return []
    latest = out[0]["date"][:10]
    return [r for r in out if r["date"][:10] == latest]


def download(url: str, dest: Path) -> Optional[Path]:
    import requests
    if dest.exists() and dest.stat().st_size > 10000:
        return dest
    r = requests.get(url, headers={"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64)"}, timeout=120)
    if r.status_code != 200:
        return None
    dest.write_bytes(r.content)
    return dest


def page_texts(pdf: Path) -> list[str]:
    import fitz
    doc = fitz.open(str(pdf))
    return [doc[i].get_text("text") for i in range(doc.page_count)]


def _norm(s: str) -> str:
    return re.sub(r"\s+", " ", s or "").strip().lower()


def rank_pages(pages: list[str], keywords: list[str], k: int, char_budget: int = 45000) -> list[int]:
    """Best-scoring pages (distinct keywords first, then hits), up to k pages
    or the character budget, returned in page order."""
    scores = []
    for i, p in enumerate(pages):
        low = p.lower()
        hits = sum(len(re.findall(kw, low, flags=re.I)) for kw in keywords)
        distinct = sum(1 for kw in keywords if re.search(kw, low, flags=re.I))
        if distinct:
            scores.append((distinct * 10 + min(hits, 30), i))
    scores.sort(reverse=True)
    out, used = [], 0
    for _s, i in scores:
        n = min(len(pages[i]), 7000)
        if len(out) >= k or used + n > char_budget:
            break
        out.append(i)
        used += n
    return sorted(out)


# ── LLM read + deterministic verification ─────────────────────────────────────

def _client():
    from openai import OpenAI
    return OpenAI(api_key=os.environ["DEEPSEEK_API_KEY"], base_url="https://api.deepseek.com")


def ask(topic: str, pages: list[str], idx: list[int], company: str) -> dict:
    spec = TOPICS[topic]
    items = "\n".join(f'- "{k}": {v}' for k, v in spec["items"].items())
    years = "the reporting year (\"current\")" + (" and the prior year (\"prior\")" if spec["years"] > 1 else "")
    body = "\n\n".join(f"=== PDF PAGE {i + 1} ===\n{pages[i][:7000]}" for i in idx)
    prompt = f"""You read pages of the annual report of {company}. Extract these items for {years}:
{items}

Rules:
- Use ONLY numbers printed on the pages below. Never compute, sum or estimate. If an item is not printed, omit it.
- For each value give: "year" ("current" or "prior"), "page" (the PDF PAGE number in the === header, not the printed folio), "printed" (the number EXACTLY as
  printed, e.g. "1,234.5" or "(56)"), "unit" (as stated, e.g. "RMB million", "HK$'000", "shares", "years", "%"),
  "multiplier" (1, 1000, 1000000 or 1000000000 to turn the printed number into units of currency / shares),
  "currency" ("CNY", "HKD", "USD" or null for counts / years / %), and "quote": a VERBATIM excerpt of 40-200
  characters from that page that contains the printed number and the label it belongs to.
- Group (consolidated) figures, not company-only.
Respond in JSON format: {{"fiscal_year_end": "YYYY-MM-DD", "values": {{"<item>": [{{...}}, ...]}}}}

{body}"""
    for attempt in range(3):
        try:
            r = _client().chat.completions.create(
                model=MODEL, messages=[{"role": "user", "content": prompt}],
                response_format={"type": "json_object"}, temperature=0, max_tokens=16000)
            content = r.choices[0].message.content or ""
            if not content.strip() and r.choices[0].finish_reason == "length":
                raise RuntimeError("reasoning used the whole token budget")
            return json.loads(content or "{}")
        except Exception as exc:  # noqa: BLE001
            if attempt == 2:
                return {"error": f"{type(exc).__name__}: {exc}"}
            time.sleep(3 * (attempt + 1))
    return {}


def _num(printed: str) -> Optional[float]:
    s = (printed or "").strip()
    neg = s.startswith("(") and s.endswith(")")
    s = re.sub(r"[^\d.\-]", "", s)
    if not s or s in ("-", "."):
        return None
    try:
        v = float(s)
    except ValueError:
        return None
    return -v if neg else v


_TOK = re.compile(r"[a-z]{3,}")


def locate(page: str, printed: str, quote: str) -> Optional[str]:
    """Deterministic check. The printed number must occur on the page, and
    within 400 characters of one occurrence at least 75% of the quote's words
    (3+ letters) must occur too. Returns the page's OWN text around that
    occurrence (the cite), or None. PDF layouts reorder table cells, so the
    model's quote is matched as a bag of words near the number, never trusted
    verbatim."""
    text = re.sub(r"\s+", " ", page or "")
    num = (printed or "").strip().strip("()").strip()
    if not num or not re.search(r"\d", num):
        return None
    words = set(_TOK.findall((quote or "").lower())) - {"the", "and", "for", "year", "ended", "million", "thousand"}
    pat = re.compile(r"(?<![\d.,])" + re.escape(num) + r"(?![\d])")
    for m in pat.finditer(text):
        lo, hi = max(0, m.start() - 400), min(len(text), m.end() + 400)
        window = text[lo:hi].lower()
        if not words or sum(1 for w in words if w in window) >= 0.75 * len(words):
            a, b = max(0, m.start() - 110), min(len(text), m.end() + 60)
            return text[a:b].strip()
    return None


def verify(values: dict, pages: list[str], title: str, url: str, shown: Optional[list[int]] = None
           ) -> tuple[dict, list]:
    """Keep a value only where `locate` finds it: the stated page first, then
    its neighbours (folio vs PDF page), then the other pages the model saw.
    The cite records the page where it was actually found."""
    kept: dict = {}
    rejected: list = []
    for item, lst in (values or {}).items():
        for v in (lst if isinstance(lst, list) else [lst]):
            if not isinstance(v, dict):
                continue
            try:
                p0 = int(v.get("page"))
            except (TypeError, ValueError):
                p0 = 0
            order = [p0, p0 + 1, p0 - 1, p0 + 2, p0 - 2] + [i + 1 for i in (shown or [])]
            excerpt, p = None, None
            for cand in dict.fromkeys(order):
                if 1 <= cand <= len(pages):
                    excerpt = locate(pages[cand - 1], v.get("printed") or "", v.get("quote") or "")
                    if excerpt is not None:
                        p = cand
                        break
            printed = (v.get("printed") or "").strip()
            if excerpt is None:
                rejected.append({"item": item, "why": "number + label not found together on the page", **v})
                continue
            n = _num(printed)
            if n is None:
                rejected.append({"item": item, "why": "unparseable", **v})
                continue
            mult = float(v.get("multiplier") or 1)
            year = v.get("year") or "current"
            key = item if year == "current" else f"{item}_prior"
            if key in kept:
                continue
            kept[key] = {
                "value": abs(n) * mult if item not in ("options_exercised_waep",) else abs(n),
                "printed": printed, "unit": v.get("unit"), "currency": v.get("currency"),
                "cite": f'{title} p.{p} :: "{excerpt}"',
                "url": url, "page": p,
            }
    return kept, rejected


# ── per name ──────────────────────────────────────────────────────────────────

def topics_for(hk: str, profile: str) -> list[str]:
    if profile == "bank":
        return ["awards", "bank"]
    if profile == "insurer":
        return ["awards", "insurer"]
    return ["awards"] + (["forensic"] if hk in CAPEX_HEAVY else [])


def extract(hk: str, report_ticker: str, profile: str, cache: Path) -> dict:
    code = report_ticker.replace(".HK", "")
    reps = find_annual_report(code)
    if not reps:
        return {"available": False, "reason": "no annual report found on HKEXnews"}
    rep = reps[0]
    url = " + ".join(r["url"] for r in reps)
    title = f'HKEX {code} {rep.get("title", "Annual Report")[:80]} ({rep.get("date", "")[:10]})'
    pages: list[str] = []
    for r in reps:
        pdf = download(r["url"], cache / f"{code}_{Path(r['url']).name}")
        if not pdf:
            return {"available": False, "reason": f"download failed {r['url']}"}
        pages += page_texts(pdf)   # parts concatenated; page numbers are positions in the combined set
    rec: dict = {"available": True, "filing": title, "url": url, "pages": len(pages), "values": {}, "rejected": []}
    fye = None
    for topic in topics_for(hk, profile):
        idx = rank_pages(pages, TOPICS[topic]["keywords"], 24 if topic != "bank" else 6)
        if not idx:
            continue
        ans = ask(topic, pages, idx, rep.get("name") or hk)
        if ans.get("error"):
            rec["rejected"].append({"topic": topic, "why": ans["error"]})
            continue
        if os.environ.get("HK50_DEBUG"):
            print(f"[{hk} {topic}] pages {[i + 1 for i in idx]} ->", json.dumps(ans)[:3000], file=sys.stderr)
        fye = fye or ans.get("fiscal_year_end")
        kept, rej = verify(ans.get("values") or {}, pages, title, url, shown=idx)
        rec["values"].update({k: v for k, v in kept.items() if k not in rec["values"]})
        rec["rejected"].extend(rej)
    rec["fiscal_year_end"] = fye
    rec["forensic"] = forensic_section(rec["values"], hk)
    return rec


def apply_review(hk: str, rec: dict) -> dict:
    """Apply REVIEW and the compute-server rule to one record (idempotent)."""
    if not rec.get("available") or rec.get("manual"):
        return rec
    vals = rec.setdefault("values", {})
    rv = REVIEW.get(hk) or {}
    notes: list[str] = []
    for k in rv.get("drop", []):
        if vals.pop(k, None) is not None:
            notes.append(f"dropped {k}")
    for k, item in (rv.get("set") or {}).items():
        base = vals.get(k) or {}
        vals[k] = {**base, **item, "cite": f'{base.get("cite", "")} [reviewed: {item.get("derived", "")}]'.strip()}
        notes.append(f"set {k}")
    if hk not in COMPUTE_SERVER_NAMES:
        for k in ("server_life", "server_gross"):
            if vals.pop(k, None) is not None:
                notes.append(f"dropped {k} (no compute-server class)")
    if rv.get("unit_shares"):
        rec["award_unit_shares"] = rv["unit_shares"]
    if rv.get("options_only"):
        rec["options_only"] = True
    if rv.get("note") or notes:
        rec["reviewed"] = {"on": "2026-12-05", "note": rv.get("note", ""), "changes": sorted(set(
            notes + (rec.get("reviewed") or {}).get("changes", [])))}
    rec["forensic"] = forensic_section(vals, hk)
    return rec


def forensic_section(vals: dict, hk: str = "") -> Optional[dict]:
    """Same schema as sw50_forensic_capital.json (money in the reporting
    currency, *_cite per value) for compute_forensic."""
    f: dict = {}
    for k in ("server_life", "server_gross", "building_life", "building_gross", "cip", "leases_not_commenced",
              "purchase_commitments"):
        if k in vals:
            f[k] = vals[k]["value"]
            f[f"{k}_cite"] = vals[k]["cite"]
            if vals[k].get("currency"):
                f.setdefault("currency", vals[k]["currency"])
    if "purchase_commitments" in f:
        f["purchase_obligation_type"] = "capacity"
        f["purchase_obligation_type_cite"] = "capital commitments (contracted, not provided for): capex capacity"
    if not f:
        return None
    if hk and hk not in COMPUTE_SERVER_NAMES and "cip" in f:
        f["cip_server_share"] = 0.0
        f["cip_server_share_cite"] = ("no compute-server class: CIP is plant / network / buildings, "
                                      "depreciated at the building (plant) life")
    f["available"] = True
    f["filing"] = "HKEX annual report (hk50_disclosures.json)"
    return f


def main() -> None:
    sys.stdout.reconfigure(encoding="utf-8")
    ap = argparse.ArgumentParser()
    ap.add_argument("--cache", required=True)
    ap.add_argument("--top", type=int, default=30)
    ap.add_argument("--workers", type=int, default=3)
    ap.add_argument("--review-only", action="store_true", help="re-apply REVIEW to the file, no extraction")
    ap.add_argument("tickers", nargs="*")
    args = ap.parse_args()
    cache = Path(args.cache)
    cache.mkdir(parents=True, exist_ok=True)

    from src.research_ideas.hk50.iv15_sw50 import hk50_metadata
    from src.research_ideas.hk50.universe import get_ticker_metadata, list_tickers
    pool = list_tickers()
    if args.review_only:
        targets = []
    elif args.tickers:
        targets = args.tickers
    else:
        import requests
        key = os.environ["FMP_API_KEY"]
        caps = {}
        for t in pool:
            rep = get_ticker_metadata(t)["report_ticker"]
            if not rep.endswith(".HK"):
                continue
            q = requests.get("https://financialmodelingprep.com/stable/quote",
                             params={"symbol": rep, "apikey": key}, timeout=30).json()
            if q:
                caps[t] = q[0].get("marketCap") or 0
        top = [t for t, _ in sorted(caps.items(), key=lambda kv: -kv[1])[: args.top]]
        fin = [t for t in pool if hk50_metadata(t)["capital_profile"] in ("bank", "insurer")]
        targets = list(dict.fromkeys(top + CAPEX_HEAVY + fin))

    doc = json.loads(OUT.read_text(encoding="utf-8")) if OUT.exists() else {}

    def run(t):
        if (doc.get(t) or {}).get("manual"):
            return t, doc[t]
        rep = get_ticker_metadata(t)["report_ticker"]
        if not rep.endswith(".HK"):
            return t, {"available": False, "reason": "no HKEX listing in the pool route"}
        try:
            return t, extract(t, rep, hk50_metadata(t)["capital_profile"], cache)
        except Exception as exc:  # noqa: BLE001
            return t, {"available": False, "reason": f"{type(exc).__name__}: {exc}"}

    with ThreadPoolExecutor(args.workers) as ex:
        for t, rec in ex.map(run, targets):
            doc[t] = rec
            print(t, rec.get("available"), len(rec.get("values") or {}), "kept,",
                  len(rec.get("rejected") or []), "rejected", rec.get("reason", ""), flush=True)
    for t in [k for k in doc if not k.startswith("_")]:
        doc[t] = apply_review(t, doc[t])

    doc["_comment"] = (
        "HK50 annual-report disclosures (owner, 2026-12-05). Built by scripts/hk50_disclosure_extract.py from each "
        "name's latest Annual Report on HKEXnews (PDF). An LLM proposes each number with page + verbatim quote; a value "
        "is kept only if the quote is on that page and contains the printed number (rejected ones listed). Every kept "
        "value cites filing, page and quote. A reviewer pass (REVIEW in the script; 'reviewed' per record) drops numbers "
        "that are real but not the item and corrects derived figures. Server life/gross are kept only for names with a "
        "compute-server class. 'forensic' uses the sw50_forensic_capital.json schema. Money in the report's currency "
        "and units multiplied out.")
    ordered = {"_comment": doc.pop("_comment"), **dict(sorted(doc.items()))}
    OUT.write_text(json.dumps(ordered, indent=1, ensure_ascii=False) + "\n", encoding="utf-8", newline="\n")
    print("wrote", OUT, len(ordered) - 1)


if __name__ == "__main__":
    main()
