"""
src/research_ideas/sw46/forensic_capital.py
============================================
Forensic capital layer for SW50 (owner decision 3, 2026-12-05):

  "My valuation methodology includes atypical depreciation accounting -
   limiting server life to 4 years, for instance. Also within the valuation
   process, accounting for purchase commitments, construction in progress,
   unoccupied and finance/capital leases, and the Heretic's Guide theses on
   the capital cycle."

Inputs come from the filer's own 10-K, never typed by hand without a cited
filing line. Two stages:

  1. parse_report(report) reads one as-reported 10-K (FMP
     financial-reports-json, which is the filing's XBRL detail tables) and
     returns every candidate value WITH its citation (section header, line
     label, member context). Deterministic, no network.
  2. scripts/sw50_forensic_extract.py runs the parser over the universe and
     writes src/research_ideas/data/sw50_forensic_capital.json, the sourced
     input file the screen reads at runtime. Values the parser cannot reach
     (a combined table, an undisclosed figure) are added there by hand ONLY
     with the filing line they come from.

What the layer computes (compute_forensic, all pre-tax, reporting currency):

  a) server-life cap: gross server / network PP&E x (1/4 - 1/L) where L is
     the disclosed useful life (upper end of the disclosed range — ranges mix
     short-lived PCs and devices with servers) and L > 4.
  b) construction in progress: CIP depreciated over the life of the class it
     goes into — split between servers (4 y under the cap) and buildings
     (their disclosed life) pro rata to the in-service gross balances of the
     two classes (PROPOSED rule; constants in sw50_constants.json).
  c) purchase commitments: kept in capital for every filer, tagged by type
     (capacity / compute / cloud vs inventory vs unspecified) from the
     filing text.
  d) leases: finance leases stay in capital and are debt-like (already
     inside total debt); leases signed but not yet commenced ("unoccupied")
     are added to capital; operating leases keep the published treatment
     (LT operating lease liabilities are subtracted from capital).
"""
from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any, Optional


_DATA = Path(__file__).resolve().parents[1] / "data"
FORENSIC_FILE = _DATA / "sw50_forensic_capital.json"
CONSTANTS_FILE = _DATA / "sw50_constants.json"
HK_DISCLOSURES_FILE = _DATA / "hk50_disclosures.json"

# ─── Parser patterns ──────────────────────────────────────────────────────

_SERVER_PAT = re.compile(
    r"server|network(ing)? (equipment|assets)|computer(,)? (and )?network|computer equipment|"
    r"computer hardware|technical infrastructure|information technology (assets|equipment)",
    re.IGNORECASE,
)
_BUILDING_PAT = re.compile(r"\bbuildings?\b", re.IGNORECASE)
_CIP_PAT = re.compile(r"construction[- ]in[- ]progress|assets not yet (placed )?in service", re.IGNORECASE)
_LIFE_PAT = re.compile(r"useful li(fe|ves)", re.IGNORECASE)
_GROSS_EXCLUDE = re.compile(
    r"accumulated|\bnet\b|depreciation|amortization|lease|percentage|additions|acquired|"
    r"impairment|disposal|payable|commit|interest|capitaliz", re.IGNORECASE)
_PPE_SECTION = re.compile(
    r"property|equipment|fixed assets|supplemental financial statement|balance sheet components|"
    r"long-lived assets", re.IGNORECASE)
_NOT_COMMENCED_PAT = re.compile(
    r"not yet commenced|additional (operating |finance )?(and finance )?leases?(,| that| primarily)|"
    r"additional (operating )?lease commitments|leases? signed but not (yet )?commenced",
    re.IGNORECASE)
_NOT_COMMENCED_EXCLUDE = re.compile(r"term|prepayment|years?\b|discount|rate|location", re.IGNORECASE)
_CTX_SKIP = re.compile(
    r"\[(abstract|line items|table|axis)\]|^items$|^property,? plant,? and equipment$|"
    r"^summary of accounting policies$", re.IGNORECASE)
_YEAR_ROW = re.compile(r"^(fiscal )?(19|20)\d{2}$|^thereafter$", re.IGNORECASE)
_PURCHASE_PAT = re.compile(r"purchase (obligation|commitment)s?|unconditional purchase|non-?cancell?able "
                           r"(purchase|commitment)", re.IGNORECASE)
_PO_CAPACITY = re.compile(
    r"cloud|compute|capacity|hosting|data ?cent|server|gpu|infrastructure|co-?location|energy|power|"
    r"network services|third-party (cloud|hosting)|bandwidth|wafer|supply agreement", re.IGNORECASE)
_PO_INVENTORY = re.compile(
    r"inventory|merchandise|finished goods|raw material|footwear|apparel|product purchase|for product|"
    r"open purchase orders|independent manufacturers|commodit|"
    r"manufactur|contract manufacturer|suppliers? for (the )?(purchase|production)", re.IGNORECASE)


def _units(header: str) -> Optional[float]:
    h = str(header or "")
    m = re.search(r"in\s*(billions|millions|thousands)", h, re.IGNORECASE)
    if m:
        return {"billions": 1e9, "millions": 1e6, "thousands": 1e3}[m.group(1).lower()]
    return None


def _years(text: str) -> Optional[float]:
    """'5 years 6 months' -> 5.5, '6 years' -> 6.0."""
    m = re.search(r"(\d+(?:\.\d+)?)\s*years?(?:\s*(\d+)\s*months?)?", str(text), re.IGNORECASE)
    if not m:
        return None
    y = float(m.group(1))
    if m.group(2):
        y += float(m.group(2)) / 12.0
    return y


def _first_number(vals: Any) -> Optional[float]:
    for v in (vals if isinstance(vals, list) else [vals]):
        if isinstance(v, bool):
            continue
        if isinstance(v, (int, float)):
            return float(v)
    return None


def parse_report(report: dict) -> dict:
    """Candidate forensic inputs from one as-reported 10-K, each with a citation.

    Returns {"server_life": [...], "building_life": [...], "server_gross": [...],
    "building_gross": [...], "cip": [...], "leases_not_commenced": [...],
    "purchase_obligation_text": [...]} where every candidate is
    {"value", "section", "label", "context"} (money already in units)."""
    out: dict[str, list] = {k: [] for k in (
        "server_life", "building_life", "server_gross", "building_gross", "cip",
        "leases_not_commenced", "purchase_obligation_text")}
    if not isinstance(report, dict):
        return out
    seen: set = set()
    for section, rows in report.items():
        if not isinstance(rows, list) or not rows or not isinstance(rows[0], dict):
            continue
        header = str(next(iter(rows[0].keys()), ""))
        # Text sections: only mined for the purchase-obligation type.
        for row in rows:
            if not isinstance(row, dict):
                continue
            for k, v in row.items():
                for s in (v if isinstance(v, list) else [v]):
                    if isinstance(s, str) and len(s) > 80 and _PURCHASE_PAT.search(s):
                        for m in _PURCHASE_PAT.finditer(s):
                            snip = s[max(0, m.start() - 250): m.end() + 250]
                            key = ("po", snip[:80])
                            if key not in seen:
                                seen.add(key)
                                out["purchase_obligation_text"].append(
                                    {"value": None, "section": str(section), "label": str(k)[:120],
                                     "context": snip})
        if "detail" not in header.lower():
            continue
        units = _units(header)
        ppe_section = bool(_PPE_SECTION.search(header))
        ctx: list[str] = []
        for row in rows[1:]:
            if not isinstance(row, dict):
                continue
            for label, vals in row.items():
                label_s = str(label)
                vlist = vals if isinstance(vals, list) else [vals]
                nonempty = [x for x in vlist if x not in (None, "", " ")]
                if not nonempty:
                    if not _CTX_SKIP.search(label_s):
                        ctx = (ctx + [label_s])[-2:]
                    continue
                context = ctx[-1] if ctx else ""
                member = ctx[-2] if len(ctx) > 1 else ""
                cite = {"section": header[:160], "label": label_s[:160], "context": context[:160]}
                # useful lives (the member row right above the value names the class)
                if _LIFE_PAT.search(label_s) and not re.search(r"minimum", context, re.IGNORECASE):
                    for x in nonempty:
                        yrs = _years(x) if isinstance(x, str) else None
                        if yrs is None:
                            continue
                        if _SERVER_PAT.search(context) or (_SERVER_PAT.search(label_s) and not context):
                            out["server_life"].append({"value": yrs, "explicit": bool(
                                re.search(r"server", context or label_s, re.IGNORECASE)), **cite})
                        elif _BUILDING_PAT.search(context):
                            out["building_life"].append({"value": yrs, **cite})
                    continue
                num = _first_number(vlist)
                if num is None or units is None:
                    continue
                money = abs(num) * units
                if _YEAR_ROW.search(label_s.strip()):
                    continue
                if label_s.strip().lower() == "total":
                    lnc_hit = bool(_NOT_COMMENCED_PAT.search(member))
                else:
                    lnc_hit = bool(_NOT_COMMENCED_PAT.search(f"{label_s} | {context}"))
                if (lnc_hit and not _NOT_COMMENCED_EXCLUDE.search(label_s)
                        and not re.search(r"guarantee|investment", label_s + header, re.IGNORECASE)):
                    key = ("lnc", round(money))
                    if key not in seen:
                        seen.add(key)
                        out["leases_not_commenced"].append({"value": money, **cite})
                    continue
                if not ppe_section or _GROSS_EXCLUDE.search(label_s):
                    continue
                # the class is the line label when it names one, else the member context
                cls_text = label_s if (_SERVER_PAT.search(label_s) or _CIP_PAT.search(label_s)
                                       or _BUILDING_PAT.search(label_s)) else (ctx[-1] if ctx else "")
                if not cls_text or re.search(r"minimum|maximum", cls_text, re.IGNORECASE):
                    continue
                if _CIP_PAT.search(cls_text):
                    kind = "cip"
                elif _SERVER_PAT.search(cls_text):
                    kind = "server_gross"
                elif _BUILDING_PAT.search(cls_text) and not re.search(r"leasehold", cls_text, re.IGNORECASE):
                    kind = "building_gross"
                else:
                    continue
                key = (kind, round(money))
                if key in seen:
                    continue
                seen.add(key)
                out[kind].append({"value": money, **cite})
    return out


def classify_purchase_obligation(snippets: list[str]) -> str:
    """capacity | inventory | mixed | unspecified, from the filing's own words."""
    cap = sum(len(_PO_CAPACITY.findall(s)) for s in snippets)
    inv = sum(len(_PO_INVENTORY.findall(s)) for s in snippets)
    if cap == 0 and inv == 0:
        return "unspecified"
    if cap >= 2 * max(inv, 1) or (inv == 0 and cap > 0):
        return "capacity"
    if inv >= 2 * max(cap, 1) or (cap == 0 and inv > 0):
        return "inventory"
    return "mixed"


def summarise_candidates(cands: dict) -> dict:
    """Pick one value per field from parse_report output (deterministic rules).

    server_life   : max over server-class lives (upper end of the range)
    building_life : max over building lives
    server_gross  : largest server-class gross balance (latest period)
    building_gross: largest building-class gross balance
    cip           : largest CIP balance
    leases_not_commenced: current + noncurrent pieces summed when the filing
                    splits them; otherwise the largest single disclosure."""
    def _pick_max(key):
        rows = cands.get(key) or []
        return max(rows, key=lambda r: r["value"]) if rows else None

    out: dict[str, Any] = {}
    explicit = [r for r in (cands.get("server_life") or []) if r.get("explicit")]
    if explicit:
        # a life stated for servers beats a generic computer/network range
        cands = {**cands, "server_life": explicit}
    for key in ("server_life", "building_life", "server_gross", "building_gross", "cip"):
        r = _pick_max(key)
        if r is not None:
            out[key] = r["value"]
            out[f"{key}_cite"] = f'{r["section"]} :: {r["label"]}' + (f' [{r["context"]}]' if r["context"] else "")
    lnc = cands.get("leases_not_commenced") or []
    if lnc:
        cur = [r for r in lnc if re.search(r"\bcurrent\b", r["label"], re.I) and not re.search(r"noncurrent", r["label"], re.I)]
        non = [r for r in lnc if re.search(r"noncurrent|non-current", r["label"], re.I)]
        if cur and non:
            out["leases_not_commenced"] = cur[0]["value"] + non[0]["value"]
            out["leases_not_commenced_cite"] = f'{non[0]["section"]} :: {cur[0]["label"]} + {non[0]["label"]}'
        else:
            r = max(lnc, key=lambda r: r["value"])
            out["leases_not_commenced"] = r["value"]
            out["leases_not_commenced_cite"] = f'{r["section"]} :: {r["label"]}'
    po = cands.get("purchase_obligation_text") or []
    out["purchase_obligation_type"] = classify_purchase_obligation([r["context"] for r in po])
    if po:
        out["purchase_obligation_type_cite"] = f'{po[0]["section"]} :: "{po[0]["context"][:200].strip()}"'
    return out


# ─── Runtime: sourced file + constants ────────────────────────────────────

_CACHE: dict[str, Any] = {}


def load_constants() -> dict:
    if "constants" not in _CACHE:
        try:
            _CACHE["constants"] = json.loads(CONSTANTS_FILE.read_text(encoding="utf-8"))
        except FileNotFoundError:
            _CACHE["constants"] = {}
    return _CACHE["constants"]


def constant(name: str, default: float) -> float:
    entry = (load_constants().get("constants") or {}).get(name)
    if isinstance(entry, dict) and entry.get("value") is not None:
        return float(entry["value"])
    return default


def load_forensic_inputs() -> dict:
    if "forensic" not in _CACHE:
        try:
            doc = json.loads(FORENSIC_FILE.read_text(encoding="utf-8"))
        except FileNotFoundError:
            doc = {}
        out = {k: v for k, v in doc.items() if not k.startswith("_")}
        # HK50: the forensic section of the annual-report disclosures file
        # (hk50_disclosures.json, keyed by HK50 ticker, cited per value).
        try:
            hk = json.loads(HK_DISCLOSURES_FILE.read_text(encoding="utf-8"))
        except FileNotFoundError:
            hk = {}
        for t, rec in hk.items():
            if not t.startswith("_") and isinstance(rec, dict) and rec.get("forensic"):
                out.setdefault(t, rec["forensic"])
        _CACHE["forensic"] = out
    return _CACHE["forensic"]


def compute_forensic(ticker: str, fx: float = 1.0, inputs: Optional[dict] = None) -> dict:
    """Pre-tax forensic depreciation pieces and capital items for one name.

    Returns {"server_cap_charge", "cip_charge", "cip_charge_published_basis",
    "leases_not_commenced", "purchase_obligation_type", "server_life",
    "server_gross", "cip", "notes": [...], "sources": {...}} — money in the
    listing currency (fx applied). Empty dict when the name has no sourced
    inputs."""
    rec = inputs if inputs is not None else load_forensic_inputs().get(ticker)
    if not rec:
        return {}
    cap = constant("server_life_cap_years", 4.0)
    out: dict[str, Any] = {"notes": [], "sources": {}, "available": bool(rec.get("available", True))}
    life = rec.get("server_life")
    gross = rec.get("server_gross")
    b_gross = rec.get("building_gross")
    b_life = rec.get("building_life") or constant("building_life_default_years", 30.0)
    out.update(server_life=life, server_gross=(gross * fx if gross else None),
               building_gross=(b_gross * fx if b_gross else None), building_life=b_life)
    for k in ("server_life", "server_gross", "building_gross", "building_life", "cip",
              "leases_not_commenced", "purchase_obligation_type", "purchase_commitments"):
        if rec.get(f"{k}_cite"):
            out["sources"][k] = rec[f"{k}_cite"]

    charge = 0.0
    if life and gross and life > cap:
        charge = gross * (1.0 / cap - 1.0 / life)
        out["notes"].append(f"server life {life:g}y capped at {cap:g}y")
    out["server_cap_charge"] = charge * fx

    cip = rec.get("cip")
    cip_charge = 0.0
    published_basis = None
    if cip:
        if gross and b_gross:
            w_s = gross / (gross + b_gross)
        elif rec.get("cip_server_share") is not None:
            # stated per name: HK50 utilities/telcos/makers have no compute-
            # server class, so their CIP is plant at the building/plant life
            w_s = float(rec["cip_server_share"])
        else:
            w_s = constant("cip_server_share_default", 1.0)
        srv_life = min(life, cap) if life else cap
        cip_charge = cip * (w_s / srv_life + (1.0 - w_s) / b_life)
        out["cip_server_share"] = w_s
        if rec.get("cip_published_life"):
            published_basis = cip / float(rec["cip_published_life"]) * fx
        out["notes"].append(f"CIP {w_s:.0%} servers @ {srv_life:g}y, {1 - w_s:.0%} buildings @ {b_life:g}y")
    out["cip"] = cip * fx if cip else None
    out["cip_charge"] = cip_charge * fx
    out["cip_charge_published_basis"] = published_basis
    lnc = rec.get("leases_not_commenced")
    out["leases_not_commenced"] = lnc * fx if lnc else 0.0
    out["purchase_obligation_type"] = rec.get("purchase_obligation_type") or "unspecified"
    if rec.get("purchase_commitments"):
        out["purchase_commitments"] = rec["purchase_commitments"] * fx
    return out
