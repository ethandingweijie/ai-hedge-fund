"""Routing learning loop (owner, 2026-12-15): check every unpinned name a user values against the routing lessons.

The A-share review of 2026-12-15 found seven ways a name lands on the wrong valuation profile or peer basket
(src/data/routing_lessons.json, docs/ROUTING_LESSONS.md). The fix then was manual: 28 pins, nine sub-cohorts, one
market calibration row. This module turns the same checks into a nightly loop over the reports users actually ran:

  1. detect   for each latest report of a name with NO code pin and NO accepted overlay, test lessons L1-L6 against
              the report itself (routing trace, leg weights and values, leg inputs).
  2. suggest  when one fires, read the company description (FMP profile) and suggest a route SEMANTICALLY (owner,
              2026-12-15): a language model reads what the company does against the lessons, the profile catalogue
              (with each profile's methods), the market's sub-cohorts (with their members) and the owner's own
              decisions as precedent -- accepted routes, rejected suggestions with the owner's reason, and the seed
              decisions of the A-share review (src/data/routing_precedent.json). Its answer is used only if the
              profile and sub-cohort exist in code and it is confident; otherwise (or with the model unavailable,
              ROUTING_SEMANTIC=off) the deterministic suggester runs: owner exemplars by description words, then
              the keyword rules. Tested on the 33 decisions of 2026-12-15: semantic with precedent 28/33 routes and
              31/33 baskets, keyword rules 21 and 22.
  3. propose  a ``routing_update`` proposal in the Owner Console carrying a PROPOSED overlay version
              (src/data/routing_overlay_store.py): the signals, the current route, the suggestion and why.
  4. learn    accepting it makes the route live for that ticker (code pins still win) and records its description
              words as an exemplar, so the next name like it is suggested from that decision; rejecting it is
              remembered (the same candidate is never proposed again).
  5. promote  accepted overlays older than PROMOTE_AFTER_DAYS are listed in the digest to be written into code.

A lesson that fires with no suggestion is still an issue in the ledger (``routing_suspect``), so a name nobody has a
rule for is seen, not silently priced. Nothing here moves a valuation until the owner accepts.

Network calls (the FMP profile) live only in ``describe``, injectable for tests. Kill switch STEWARD_ROUTING_REVIEW=off.
"""
from __future__ import annotations

import json
import logging
import os
import re
import statistics
import uuid
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Callable, Optional

logger = logging.getLogger(__name__)

ENV = "STEWARD_ROUTING_REVIEW"
PROPOSAL_KIND = "routing_update"
ISSUE_KIND = "routing_suspect"
LESSONS_PATH = Path(__file__).resolve().parents[2] / "src" / "data" / "routing_lessons.json"
PROMOTE_AFTER_DAYS = 30
MAX_PROPOSALS_PER_PASS = 15
#: L3: the DCF-family legs carry at least this weight ...
DCF_WEIGHT_MIN = 0.45
#: ... and sit below this fraction of the multiples legs' median
DCF_VS_MULTIPLES = 0.5
#: L4: a multiples leg this far from the price (either way) prices another business
LEG_PRICE_BAND = 3.0
#: exemplar match: minimum Jaccard overlap of description words within the same FMP label
EXEMPLAR_MIN_OVERLAP = 0.2
SEMANTIC_ENV = "ROUTING_SEMANTIC"
PRECEDENT_PATH = Path(__file__).resolve().parents[2] / "src" / "data" / "routing_precedent.json"
#: a semantic answer below this confidence (or flagged no_fit) is not proposed: the name stays an open issue
SEMANTIC_MIN_CONFIDENCE = 0.55
#: precedent lines sent with each call (same FMP label first, then nearest by description words)
PRECEDENT_MAX = 30
_MAP_WINNERS = ("industry_map", "router_industry_map")
#: L6: the markets each bank-calibration row was built on (dcf_agent._BANK_PROFILE_CALIBRATION comments); a row not
#: listed is US-built. A market row in dcf_agent._BANK_CALIBRATION_MARKET also counts as home.
CALIBRATION_HOME: dict[str, frozenset] = {
    "EM Bank": frozenset({"HKSE", "SHH", "SHZ"}),
    "Money Center Bank (SG)": frozenset({"SES"}),
    "Money Center Bank (JP)": frozenset({"JPX"}),
    "Money Center Bank (EU)": frozenset({"LSE", "EURONEXT", "XETRA"}),
}
_STOP = frozenset("the and for with its inc ltd co company group limited corporation plc holdings of in on to a an by "
                  "as is are from other products services which this that be or at was were has have also it into "
                  "their through well including such provides offers engaged operates principally main mainly china "
                  "chinese people's republic headquartered founded based".split())


def enabled() -> bool:
    return os.environ.get(ENV, "on").strip().lower() not in ("0", "off", "false", "no")


def load_lessons(path: Path = LESSONS_PATH) -> dict:
    return json.loads(path.read_text(encoding="utf-8"))


def tokens(text: Optional[str]) -> list[str]:
    """Lower-case content words of a description, de-duplicated in order (stop words and short words dropped)."""
    seen: dict[str, None] = {}
    for w in re.findall(r"[a-z][a-z\-]{2,}", (text or "").lower()):
        if w not in _STOP:
            seen.setdefault(w, None)
    return list(seen)[:400]


# ── who is checked ───────────────────────────────────────────────────────────

def is_pinned(ticker: str) -> bool:
    """A code pin or an accepted overlay already decided this name's route: the loop leaves it alone."""
    t = (ticker or "").upper()
    from src.data.sector_profiles import TICKER_SECTOR_LOOKUP, SGX_TICKER_SECTOR_LOOKUP
    if t in TICKER_SECTOR_LOOKUP or t in SGX_TICKER_SECTOR_LOOKUP:
        return True
    from src.markets.china import CN_TICKER_SECTOR_LOOKUP
    if t in CN_TICKER_SECTOR_LOOKUP:
        return True
    from src.data import routing_overlay_store as store
    return t in store.accepted_overlays()


# ── 1. detect ────────────────────────────────────────────────────────────────

def _is_dcf(key: str) -> bool:
    return str(key or "").upper().startswith("DCF") or "DCF" in str(key or "").upper().split(" (")[0]


def signals(ticker: str, payload: dict, lessons: Optional[dict] = None) -> list[dict]:
    """The lessons that fire on one report: [{lesson, detail}]. Pure: reads the payload only."""
    from src.monitoring.steward import _exchange_of
    lessons = lessons or load_lessons()
    t = (ticker or "").upper()
    data = (payload or {}).get("data", payload or {}) or {}
    dr = (data.get("dcf_range") or {}).get(t) or {}
    if not isinstance(dr, dict) or not dr:
        return []
    base = dr.get("base") or {}
    rt = dr.get("routing_trace") or {}
    ir = rt.get("industry_routing") or {}
    label = ir.get("industry") or ""
    winner = rt.get("winner") or rt.get("router_source") or ""
    by_map = winner in _MAP_WINNERS
    ex = _exchange_of(t)
    out: list[dict] = []
    if by_map and label in set(lessons.get("mixed_labels") or []):
        out.append({"lesson": "L1", "detail": f"routed by the industry map on FMP '{label}', a label that holds "
                                              f"several businesses"})
    if by_map and ex not in set(lessons.get("map_markets") or []):
        out.append({"lesson": "L2", "detail": f"a {ex} listing routed on the industry map built for "
                                              f"{', '.join(lessons.get('map_markets') or [])}"})
    ivs = base.get("method_iv_table") or {}
    spot = (dr.get("pt_bridge") or {}).get("spot") or dr.get("current_price")
    weights = {(e.get("value_key") or e.get("method")): float(e.get("weight") or 0)
               for e in base.get("effective_weights") or [] if (e.get("weight") or 0) > 0}

    def _iv(k):
        v = ivs.get(k)
        v = v.get("iv") if isinstance(v, dict) else v
        return float(v) if isinstance(v, (int, float)) and v == v else None

    dcf_w = sum(w for k, w in weights.items() if _is_dcf(k))
    dcf_iv = [(_iv(k), w) for k, w in weights.items() if _is_dcf(k) and _iv(k) is not None]
    mult_iv = [_iv(k) for k in weights if not _is_dcf(k) and _iv(k) is not None and _iv(k) > 0]
    if dcf_w >= DCF_WEIGHT_MIN and dcf_iv and mult_iv:
        d = sum(v * w for v, w in dcf_iv) / sum(w for _, w in dcf_iv)
        m = statistics.median(mult_iv)
        if m > 0 and d < DCF_VS_MULTIPLES * m:
            out.append({"lesson": "L3", "detail": f"DCF legs carry {dcf_w:.0%} of the weight at {d:,.2f} against a "
                                                  f"multiples median of {m:,.2f} ({dr.get('profile')})"})
    li = base.get("leg_inputs") or {}
    if isinstance(spot, (int, float)) and spot > 0:
        for k in weights:
            if _is_dcf(k):
                continue
            v = _iv(k)
            mp = ((li.get(k) or {}).get("multiple_parts") or {}) if isinstance(li.get(k), dict) else {}
            if v is None or "peer" not in str(mp.get("peer_source") or "peer"):
                continue
            r = v / spot
            if r < 1 / LEG_PRICE_BAND or r > LEG_PRICE_BAND:
                out.append({"lesson": "L4", "detail": f"{k} at {v:,.2f} is {r:.2f}x the price "
                                                      f"({mp.get('peer_source') or 'peer basket'})"})
                break
    for k, L in li.items():
        if isinstance(L, dict) and "relabelled trailing" in str(L.get("metric") or "") and weights.get(k):
            out.append({"lesson": "L5", "detail": f"{k}: the basket has no forward multiple, so trailing earnings "
                                                  f"were priced"})
            break
    if ex != "US":
        from src.agents.analysis import dcf_agent as _d
        for k, L in li.items():
            src = str(((L or {}).get("multiple_parts") or {}).get("peer_source") or "") if isinstance(L, dict) else ""
            prof = dr.get("profile")
            if "bank calibration" in src and weights.get(k) and ex not in CALIBRATION_HOME.get(prof, frozenset()) \
                    and (_d._calibration_market(t), prof) not in _d._BANK_CALIBRATION_MARKET:
                out.append({"lesson": "L6", "detail": f"{k} priced on the '{dr.get('profile')}' calibration row, "
                                                      f"which is not built on {ex} listings"})
                break
    return out


# ── 2. suggest ───────────────────────────────────────────────────────────────

def _kw_hit(kw: str, text: str) -> bool:
    return re.search(r"(?<![a-z])" + re.escape(kw.lower()), text) is not None


def suggest(ticker: str, *, label: str, description: Optional[str], lessons: Optional[dict] = None,
            exemplars: Optional[list[dict]] = None) -> Optional[dict]:
    """{sector, profile, subcohort?, basis, source} or None. The owner's own accepted decisions first (same FMP label,
    nearest description), then the keyword rules. A sub-cohort only where the market has one."""
    from src.monitoring.steward import _exchange_of
    from src.data.sector_profiles import INDUSTRY_VALUATION_PROFILES, SUBCOHORT_BASKETS
    lessons = lessons or load_lessons()
    t = (ticker or "").upper()
    ex = _exchange_of(t)
    cn = ex in ("SHH", "SHZ")
    toks = set(tokens(description))
    text = (description or "").lower()

    def _ok(sector, profile):
        return bool(INDUSTRY_VALUATION_PROFILES.get(sector or "", {}).get(profile or ""))

    if exemplars is None:
        from src.data import routing_overlay_store as store
        exemplars = store.exemplars()
    best, best_j = None, 0.0
    for e in exemplars or []:
        if e.get("ticker") == t or (e.get("label") or "") != (label or "") or not _ok(e.get("sector"), e.get("profile")):
            continue
        et = set(e.get("tokens") or [])
        j = len(toks & et) / len(toks | et) if toks and et else 0.0
        if j > best_j:
            best, best_j = e, j
    if best and best_j >= EXEMPLAR_MIN_OVERLAP:
        sc = best.get("subcohort") if (best.get("subcohort") in SUBCOHORT_BASKETS
                                       and _exchange_of(best["ticker"]) in (("SHH", "SHZ") if cn else (ex,))) else None
        return {"sector": best["sector"], "profile": best["profile"], **({"subcohort": sc} if sc else {}),
                "basis": f"like {best['ticker']} (owner-accepted route; {best_j:.0%} of description words shared)",
                "source": "exemplar"}
    if not text:
        return None
    for r in lessons.get("rules") or []:
        if r.get("label") and r["label"] != label:
            continue
        hit = next((kw for kw in r.get("keywords") or [] if _kw_hit(kw, text)), None)
        if not hit or not _ok(r.get("sector"), r.get("profile")):
            continue
        sc = r.get("subcohort_cn") if cn and r.get("subcohort_cn") in SUBCOHORT_BASKETS else None
        return {"sector": r["sector"], "profile": r["profile"], **({"subcohort": sc} if sc else {}),
                "basis": f"description mentions '{hit}' (rule, lesson {r.get('lesson')})", "source": "rule"}
    return None


# ── 2b. semantic suggestion ──────────────────────────────────────────────────

def semantic_enabled() -> bool:
    return os.environ.get(SEMANTIC_ENV, "on").strip().lower() not in ("0", "off", "false", "no")


def precedent(label: str, description: Optional[str], *, ticker: str = "") -> list[str]:
    """The owner's decisions as lines for the prompt: accepted (overlays + the seed file), rejected with the reason,
    left-unpinned. Same FMP label first, then nearest by description words; at most PRECEDENT_MAX."""
    from src.data import routing_overlay_store as store
    rows: list[dict] = []
    try:
        rows += [{**d} for d in json.loads(PRECEDENT_PATH.read_text(encoding="utf-8")).get("decisions") or []]
    except Exception:                                      # noqa: BLE001
        pass
    rows += [{**e, "decision": "accepted"} for e in store.exemplars()]
    rows += [{**e, "decision": "rejected"} for e in store.rejections()]
    toks = set(tokens(description))
    seen, ranked = set(), []
    for r in rows:
        k = (r.get("ticker"), r.get("decision"), r.get("profile"), r.get("subcohort"))
        if r.get("ticker") == (ticker or "").upper() or k in seen:
            continue
        seen.add(k)
        rt = set(r.get("tokens") or tokens(r.get("description")))
        j = len(toks & rt) / len(toks | rt) if toks and rt else 0.0
        ranked.append(((r.get("label") or "") == (label or ""), j, r))
    ranked.sort(key=lambda x: (x[0], x[1]), reverse=True)
    out = []
    for _, _, r in ranked[:PRECEDENT_MAX]:
        who = f"{r.get('name') or r.get('ticker')} ({r.get('ticker')}, label '{r.get('label') or ''}')"
        desc = (r.get("description") or "")[:200]
        if r.get("decision") == "accepted":
            out.append(f"- {who}: ACCEPTED {r.get('sector')} | {r.get('profile')}, sub-cohort {r.get('subcohort')}. {desc}")
        elif r.get("decision") == "rejected":
            out.append(f"- {who}: REJECTED {r.get('sector')} | {r.get('profile')}"
                       f"{', sub-cohort ' + r['subcohort'] if r.get('subcohort') else ''} -- owner: {r.get('note') or 'no reason'}")
        else:
            out.append(f"- {who}: left UNPINNED ({r.get('note') or 'default route kept'}). {desc}")
    return out


def _catalogue(market: str) -> str:
    from src.data.sector_profiles import INDUSTRY_VALUATION_PROFILES
    cn = market in ("SHH", "SHZ")
    rows = []
    for s, profs in INDUSTRY_VALUATION_PROFILES.items():
        for p, d in profs.items():
            suf = p[p.rfind("(") + 1:-1] if p.endswith(")") else ""
            if suf in ("SG", "HK", "JP", "EU", "US") and not (suf == "HK" and cn) and not (
                    {"SG": "SES", "HK": "HKSE", "JP": "JPX"}.get(suf) == market):
                continue
            meth = ", ".join(m.get("name", "") for m in (d.get("methods") or []) if isinstance(m, dict))
            rows.append(f"- {s} | {p}: {str(d.get('rationale') or '')[:170]} [methods: {meth}]")
    return "\n".join(rows)


def _subcohorts(market: str) -> str:
    from src.data.sector_profiles import SUBCOHORT_BASKETS
    if market not in ("SHH", "SHZ"):
        return "(none for this market)"
    return "\n".join(f"- {k}: {', '.join(v)}" for k, v in SUBCOHORT_BASKETS.items() if k.startswith("CN "))


_SEM_SYSTEM = """You route a listed company to the valuation profile and peer basket an equity analyst would use.
Lessons from past routing errors (do not repeat them):
{lessons}
Rules:
1. Decide from what the company actually does and how it earns money, not from its data-vendor industry label.
2. Pick exactly one (sector, profile) pair from the catalogue, copied verbatim (sector and profile as separate keys).
   A profile describes HOW the business is valued (its methods): choose the one whose methods fit its economics.
3. A sub-cohort is a hand-picked basket of the same business. Pick one only if its members do the SAME thing as this
   company; if the closest basket is a different business, return null. Never force a basket.
4. If no profile genuinely fits better than the current route, set no_fit true and confidence below 0.5.
5. The owner's decisions below are precedent: follow them for companies like them; rejections show what NOT to do.
Answer in json with keys: sector, profile, subcohort, no_fit, confidence (0-1), reasoning (two sentences)."""


def _llm_route(system: str, human: str) -> Optional[dict]:
    """One strict-json call on the pipeline's fast Qwen model (thinking off). None on any failure."""
    from pydantic import BaseModel, Field

    class _Route(BaseModel):
        sector: str = ""
        profile: str = ""
        subcohort: Optional[str] = None
        no_fit: bool = False
        confidence: float = Field(0.5, ge=0, le=1)
        reasoning: str = ""
    try:
        from src.memory.assumption_extract import _get_bundle_client, _structured_call
        client, _ = _get_bundle_client()
        if client is None:
            return None
        out = _structured_call(client, _Route, system, human)
        return out.model_dump() if out is not None else None
    except Exception as exc:                               # noqa: BLE001
        logger.warning("routing_review semantic call failed: %s", exc)
        return None


def semantic_suggest(ticker: str, *, label: str, info: dict, current: dict, fired: list[dict],
                     lessons: Optional[dict] = None,
                     llm_fn: Optional[Callable[[str, str], Optional[dict]]] = None) -> Optional[dict]:
    """{sector, profile, subcohort?, basis, source='semantic', confidence} or None (off, no description, model down,
    an answer that does not exist in code, or one it is not confident in)."""
    if not semantic_enabled() or not (info or {}).get("description"):
        return None
    from src.monitoring.steward import _exchange_of
    from src.data.sector_profiles import INDUSTRY_VALUATION_PROFILES, SUBCOHORT_BASKETS
    lessons = lessons or load_lessons()
    t = (ticker or "").upper()
    ex = _exchange_of(t)
    les = "\n".join(f"{k}. {v.get('title')}: {v.get('why')}" for k, v in (lessons.get("lessons") or {}).items())
    human = (f"Company: {info.get('name') or t} ({t}), market {ex}, data-vendor label '{label}'.\n"
             f"Description: {(info.get('description') or '')[:1800]}\n"
             f"Current route: {current.get('sector')} | {current.get('profile')}. Checks that fired on its report: "
             f"{'; '.join(s['lesson'] + ' ' + s['detail'] for s in fired) or 'none'}.\n\n"
             f"Catalogue (sector | profile: rationale [methods]):\n{_catalogue(ex)}\n\n"
             f"Sub-cohorts available in this market:\n{_subcohorts(ex)}\n\n"
             f"Owner decisions (precedent):\n{chr(10).join(precedent(label, info.get('description'), ticker=t)) or '(none yet)'}"
             f"\n\nReturn the json.")
    ans = (llm_fn or _llm_route)(_SEM_SYSTEM.format(lessons=les), human)
    if not isinstance(ans, dict):
        return None
    sector, profile = str(ans.get("sector") or "").strip(), str(ans.get("profile") or "").strip()
    if "|" in profile:                                     # "Tech | Networking ..." -> the profile alone
        sector, profile = [x.strip() for x in profile.split("|", 1)]
    if not INDUSTRY_VALUATION_PROFILES.get(sector, {}).get(profile):
        logger.info("routing_review %s: semantic answer %s | %s is not a profile in code", t, sector, profile)
        return None
    conf = float(ans.get("confidence") or 0.0)
    if ans.get("no_fit") or conf < SEMANTIC_MIN_CONFIDENCE:
        return None
    sc = ans.get("subcohort")
    sc = sc if (sc in SUBCOHORT_BASKETS and ex in ("SHH", "SHZ") and str(sc).startswith("CN ")) else None
    return {"sector": sector, "profile": profile, **({"subcohort": sc} if sc else {}),
            "basis": f"{str(ans.get('reasoning') or '').strip()} (semantic, confidence {conf:.0%})",
            "source": "semantic", "confidence": conf}


def describe(ticker: str) -> dict:
    """{description, industry, name} from the FMP profile; {} on any failure. The module's one network read."""
    try:
        from src.data.regional_comps import _fmp_get, _STABLE
        from src.tools.intl_provider import detect_market, fmp_symbol
        key = ticker.strip().upper()
        m = detect_market(key)
        rows = _fmp_get(f"{_STABLE}/profile", {"symbol": fmp_symbol(key, m) if m else key}, api_key=None)
        if isinstance(rows, list) and rows:
            r = rows[0]
            return {"description": r.get("description") or "", "industry": r.get("industry") or "",
                    "name": r.get("companyName") or ""}
    except Exception as exc:                               # noqa: BLE001
        logger.debug("routing_review describe %s: %s", ticker, exc)
    return {}


# ── 3. propose ───────────────────────────────────────────────────────────────

def _pending_proposal(ticker: str) -> Optional[str]:
    from src.data import db
    from src.data.routing_overlay_store import _row
    row = db.query_one("SELECT id FROM steward_proposals WHERE ticker = ? AND kind = ? AND status = 'pending' "
                       "ORDER BY created_at DESC LIMIT 1", [ticker.upper(), PROPOSAL_KIND])
    return _row(row, "id", 0) if row else None


def propose(ticker: str, route: dict, *, current: dict, fired: list[dict], label: str, desc_tokens: list[str],
            run_id: Optional[str], description: Optional[str] = None, name: Optional[str] = None) -> dict:
    """A routing_update proposal carrying a PROPOSED overlay version (the entry keeps the description words, so an
    acceptance becomes an exemplar)."""
    from src.data import db
    from src.data import routing_overlay_store as store
    from src.monitoring import steward as sw
    t = ticker.upper()
    pid = uuid.uuid4().hex[:12]
    entry = {"sector": route["sector"], "profile": route["profile"], "subcohort": route.get("subcohort"),
             "basis": route.get("basis"), "label": label, "market": sw._exchange_of(t), "tokens": desc_tokens,
             "description": (description or "")[:300], "name": name, "source": route.get("source"),
             "confidence": route.get("confidence")}
    version = store.propose(t, entry, source=f"routing_review:{route.get('source')}", proposal_id=pid,
                            diff={"before": current, "after": {k: entry[k] for k in ("sector", "profile", "subcohort")},
                                  "signals": fired})
    cause = {"code": "routing_review", "routing_version": version, "signals": fired, "current": current,
             "suggested": {k: entry[k] for k in ("sector", "profile", "subcohort", "basis", "source", "confidence")},
             "why": (f"{'; '.join(s['lesson'] + ': ' + s['detail'] for s in fired)}. Suggested "
                     f"{route['profile']}{' + ' + route['subcohort'] if route.get('subcohort') else ''}: "
                     f"{route.get('basis')}.")}
    db.execute("INSERT INTO steward_proposals (id, created_at, ticker, kind, status, causes_json, before_json) "
               "VALUES (?, ?, ?, ?, 'pending', ?, ?)",
               [pid, sw._iso(), t, PROPOSAL_KIND, json.dumps([cause], default=str),
                json.dumps({**current, "run_id": run_id}, default=str)])
    return {"id": pid, "ticker": t, "version": version, "route": cause["suggested"]}


# ── 5. promote ───────────────────────────────────────────────────────────────

def promotion_due(now: Optional[datetime] = None) -> list[dict]:
    """Accepted overlays older than PROMOTE_AFTER_DAYS: write them into code (CN_PROFILE_PINS / TICKER_SECTOR_LOOKUP,
    SUBCOHORT_BASKETS) so the repo stays the record, then revert the overlay."""
    from src.data import db
    from src.data.routing_overlay_store import _row
    cut = ((now or datetime.now(timezone.utc)).replace(tzinfo=None) - timedelta(days=PROMOTE_AFTER_DAYS)).isoformat()
    try:
        rows = db.query("SELECT ticker, version, entry_json, decided_at FROM routing_overlay_versions "
                        "WHERE status = 'accepted' AND decided_at < ? ORDER BY decided_at", [cut]) or []
    except Exception:                                      # noqa: BLE001
        return []
    out = []
    for r in rows:
        try:
            e = json.loads(_row(r, "entry_json", 2) or "{}")
        except (TypeError, ValueError):
            e = {}
        out.append({"ticker": _row(r, "ticker", 0), "version": _row(r, "version", 1),
                    "accepted_at": _row(r, "decided_at", 3),
                    **{k: e.get(k) for k in ("sector", "profile", "subcohort", "basis")}})
    return out


# ── the pass ─────────────────────────────────────────────────────────────────

def run(views: list[dict], payload_fn: Callable[[str], dict], *, propose_on: bool = True,
        describe_fn: Callable[[str], dict] = describe,
        llm_fn: Optional[Callable[[str, str], Optional[dict]]] = None) -> dict:
    """One pass over the latest reports. Returns {findings, proposals, checked, promote, errors}. Never raises."""
    if not enabled():
        return {"disabled": True, "findings": [], "proposals": [], "checked": [], "promote": [], "errors": []}
    from src.monitoring.steward import finding, SEV_WARN
    from src.data import routing_overlay_store as store
    lessons = load_lessons()
    findings, proposals, checked, errors = [], [], [], []
    for v in views or []:
        t = (v.get("ticker") or "").upper()
        if not t or not v.get("valued"):
            continue
        try:
            if is_pinned(t):
                continue
            checked.append(t)
            payload = payload_fn(v["run_id"])
            fired = signals(t, payload, lessons)
            if not fired:
                continue
            data = (payload or {}).get("data", payload or {}) or {}
            dr = (data.get("dcf_range") or {}).get(t) or {}
            label = ((dr.get("routing_trace") or {}).get("industry_routing") or {}).get("industry") or ""
            current = {"sector": dr.get("sector") or (dr.get("routing_trace") or {}).get("final_sector"),
                       "profile": dr.get("profile"), "label": label}
            findings.append(finding(ISSUE_KIND, f"{t}: routing lessons {', '.join(s['lesson'] for s in fired)} "
                                                f"fire on {current['profile']}", ticker=t,
                                    severity=SEV_WARN, evidence={"run_id": v["run_id"], "signals": fired,
                                                                 "current": current}))
            if not propose_on or len(proposals) >= MAX_PROPOSALS_PER_PASS or _pending_proposal(t):
                continue
            info = describe_fn(t) or {}
            lbl = label or info.get("industry") or ""
            route = semantic_suggest(t, label=lbl, info=info, current=current, fired=fired, lessons=lessons,
                                     llm_fn=llm_fn) \
                or suggest(t, label=lbl, description=info.get("description"), lessons=lessons)
            if not route or (route["profile"] == current["profile"] and not route.get("subcohort")):
                continue
            if store.decided_candidate(t, store.candidate_key(route)):
                continue                                   # proposed, accepted or rejected before: never again
            proposals.append(propose(t, route, current=current, fired=fired, label=label,
                                     desc_tokens=tokens(info.get("description")), run_id=v.get("run_id"),
                                     description=info.get("description"), name=info.get("name")))
        except Exception as exc:                           # noqa: BLE001
            errors.append(f"{t}: {type(exc).__name__}: {exc}")
    return {"findings": findings, "proposals": proposals, "checked": checked, "promote": promotion_due(),
            "errors": errors[:20]}
