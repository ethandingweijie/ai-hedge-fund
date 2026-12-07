"""Profit-based segment SOTP for the Japanese conglomerates -- a CROSS-CHECK, never a blend leg (owner, 2026-12-02).

Each reportable segment from the EDINET 有価証券報告書 note is valued on its OWN earnings at a multiple read from the
current market, and the parts are bridged to equity per share:

* operating-profit filers (Sony, Hitachi, Toyota, Honda): segment operating profit x EV/EBIT, the median of a named
  peer basket; Sigma(EV) - net debt - minorities = equity;
* captive finance arms (Toyota Financial Services, Honda's financial services business): justified P/TBV,
  (RoTE - g) / (CoE - g), on the arm's tangible book (the owner's 2026-11-25 auto rule: industrial on EV/EBIT ex
  captive, captive at P/TBV vs RoTE / CoE). The filing does not tag the arm's equity or debt, so the arm needs an
  owner-accepted input (src/data/captive_finance_inputs.json, or a newer year the owner accepted from the steward's
  captive refresh, src/data/captive_input_store.py); without one -- or with one more than 300 days older than the
  segment note's period end (stale) -- the row is unpriced and no total is published: a SOTP missing its finance
  arm is not a valuation of the company;
* trading houses: segment profit attributable to owners x P/E, the median of a named peer basket; no net-debt
  bridge (the earnings are after interest and minorities).

Multiples. Never a literal: every multiple is the screened median (market-cap sanity, MAD trim, floor) of a named
basket in `regional_comps.CROSS_MARKET_BASKETS` ("Segment: ..."), refreshed weekly with the cross-market store,
and every row carries its derivation (members and values, median, basis, store date). A basket below its floor
leaves the row unpriced and named. The baskets, the segment-to-basket table and the floor of four are ACCEPTED (owner,
2026-12-02), with the MAD screen's fence capped at 3x the median inside these baskets
(regional_comps.SEGMENT_TRIM_MAX_RATIO).

Equity bridge (no double count with 5800168b / D2): the SOTP prices its own parts and adds NO stake on top. Where
segment profit includes equity-method income (Sony, the trading houses) the associates are inside the parts; where
it excludes it (Toyota, Honda) the associates are NOT added and the omission is flagged with their carrying amount.

Rows whose profit is a loss are carried at zero and named (a loss is not capitalised at a multiple); no segment row is
ever negative (owner, 2026-12-02, accepted: Honda's Automobile business, an operating loss of 1.41tn in FY2026/3,
is a zero row, not a deduction). The captive arm is discounted at the PARENT's firm CAPM cost of equity (owner,
2026-12-02, accepted): the arm has no listed equity of its own to read a beta from. "All other"
and the reconciling (corporate / elimination) line are valued at the company's own blended multiple -- the
value-weighted multiple of its priced rows -- which is stated on the row.

SEGMENT_EARNINGS_SOTP=off disables it (golden replays pin it off).
"""
from __future__ import annotations

import json
import os
from pathlib import Path
from typing import Callable, Optional

#: Japanese statutory effective tax rate (src/markets/japan.STATUTORY_TAX_RATE source): the captive RoTE is after tax.
_JP_TAX = 0.2974

_CAPTIVE_INPUTS_PATH = Path(__file__).resolve().parents[2] / "data" / "captive_finance_inputs.json"

#: Segment -> (basket, basis) per Tokyo listing, keyed by the EDINET member's local name. ACCEPTED (owner, 2026-12-02):
#: the basket for each segment is a judgement about which listed businesses it resembles; it is written down here
#: so it can be reviewed, and a segment not in the table is unpriced, never matched by keyword.
EV_EBIT, P_E, P_TBV, BLENDED = "ev_ebit", "pe", "p_tbv", "blended"
SEGMENT_BASKETS: dict[str, dict[str, tuple[Optional[str], str]]] = {
    "6758.T": {   # Sony Group
        "GameAndNetworkServicesReportableSegmentMember": ("Segment: Video Games", EV_EBIT),
        "MusicReportableSegmentMember": ("Segment: Recorded Music", EV_EBIT),
        "PicturesReportableSegmentMember": ("Segment: Film & TV Content", EV_EBIT),
        "EntertainmentTechnologyAndServicesReportableSegmentMember": ("Segment: Consumer Electronics", EV_EBIT),
        "ImagingAndSensingSolutionsReportableSegmentMember": ("Segment: Image Sensors & Semiconductors", EV_EBIT),
        "OtherReportableSegmentsMember": (None, BLENDED),
    },
    "6501.T": {   # Hitachi
        "DigitalSystemsAndServicesReportableSegmentMember": ("Segment: IT Services", EV_EBIT),
        "EnergyReportableSegmentMember": ("Segment: Power & Grid Equipment", EV_EBIT),
        "MobilityReportableSegmentMember": ("Segment: Rail & Mobility Systems", EV_EBIT),
        "ConnectiveIndustriesReportableSegmentMember": ("Segment: Industrial & Building Systems", EV_EBIT),
        "OtherReportableSegmentsMember": (None, BLENDED),
    },
    "7203.T": {   # Toyota Motor
        "AutomotiveReportableSegmentMember": ("Segment: Automakers", EV_EBIT),
        "FinancialServicesReportableSegmentMember": ("Segment: Captive & Consumer Finance", P_TBV),
        "OtherReportableSegmentsMember": (None, BLENDED),
    },
    "7267.T": {   # Honda Motor
        "MotorcycleBusinessReportableSegmentMember": ("Segment: Motorcycles & Power Products", EV_EBIT),
        "AutomobileBusinessReportableSegmentMember": ("Segment: Automakers", EV_EBIT),
        "FinancialServicesBusinessReportableSegmentMember": ("Segment: Captive & Consumer Finance", P_TBV),
        "PowerProductAndOtherBusinessesReportableSegmentMember": ("Segment: Motorcycles & Power Products", EV_EBIT),
    },
    "8058.T": {   # Mitsubishi Corp.
        "EnvironmentalEnergyReportableSegmentMember": ("Segment: Energy & Resources", P_E),
        "MaterialsSolutionReportableSegmentMember": ("Segment: Chemicals", P_E),
        "MineralResourcesReportableSegmentMember": ("Segment: Metals & Mining", P_E),
        "UrbanDevelopmentAndInfrastructureReportableSegmentMember": ("Segment: Real Estate & Leasing", P_E),
        "MobilityReportableSegmentMember": ("Segment: Machinery & Mobility", P_E),
        "FoodIndustryReportableSegmentMember": ("Segment: Food & Agri", P_E),
        "SmartLifeCreationReportableSegmentMember": ("Segment: Consumer & Retail", P_E),
        "PowerSolutionReportableSegmentMember": ("Segment: Power & Infrastructure", P_E),
        "OperatingSegmentsNotIncludedInReportableSegmentsAndOtherRevenueGeneratingBusinessActivitiesMember": (None, BLENDED),
    },
    "8001.T": {   # ITOCHU
        "TextileReportableSegmentMember": ("Segment: Consumer & Retail", P_E),
        "MachineryReportableSegmentMember": ("Segment: Machinery & Mobility", P_E),
        "MetalsAndMineralsReportableSegmentMember": ("Segment: Metals & Mining", P_E),
        "EnergyAndChemicalsReportableSegmentMember": ("Segment: Energy & Resources", P_E),
        "FoodReportableSegmentMember": ("Segment: Food & Agri", P_E),
        "GeneralProductsAndRealtyReportableSegmentMember": ("Segment: Real Estate & Leasing", P_E),
        "ICTAndFinancialBusinessReportableSegmentMember": ("Segment: Telecom, Media & IT", P_E),
        "The8thReportableSegmentMember": ("Segment: Consumer & Retail", P_E),    # FamilyMart
    },
    "8031.T": {   # Mitsui & Co.
        "MineralAndMetalResourcesReportableSegmentMember": ("Segment: Metals & Mining", P_E),
        "EnergyReportableSegmentMember": ("Segment: Energy & Resources", P_E),
        "MachineryAndInfrastructureReportableSegmentMember": ("Segment: Machinery & Mobility", P_E),
        "ChemicalsReportableSegmentMember": ("Segment: Chemicals", P_E),
        "IronAndSteelProductsReportableSegmentMember": ("Segment: Steel", P_E),
        "LifestyleReportableSegmentMember": ("Segment: Consumer & Retail", P_E),
        "InnovationAndCorporateDevelopmentReportableSegmentMember": ("Segment: Telecom, Media & IT", P_E),
        "OperatingSegmentsNotIncludedInReportableSegmentsAndOtherRevenueGeneratingBusinessActivitiesMember": (None, BLENDED),
    },
    "8053.T": {   # Sumitomo Corp.
        "SteelReportableSegmentMember": ("Segment: Steel", P_E),
        "AutomotiveReportableSegmentMember": ("Segment: Machinery & Mobility", P_E),
        "TransportationAndConstructiReportableSegmentMember": ("Segment: Machinery & Mobility", P_E),
        "DiverseUrbanDevelopmentReportableSegmentMember": ("Segment: Real Estate & Leasing", P_E),
        "MediaAndDigitalReportableSegmentMember": ("Segment: Telecom, Media & IT", P_E),
        "LifestyleBusinessReportableSegmentMember": ("Segment: Consumer & Retail", P_E),
        "MineralResourcesReportableSegmentMember": ("Segment: Metals & Mining", P_E),
        "ChemicalSolutionsReportableSegmentMember": ("Segment: Chemicals", P_E),
        "EnergyTransformationBusinessReportableSegmentMember": ("Segment: Power & Infrastructure", P_E),
    },
    "8002.T": {   # Marubeni
        "LifestyleReportableSegmentMember": ("Segment: Consumer & Retail", P_E),
        "FoodAndAgriBusinessReportableSegmentMember": ("Segment: Food & Agri", P_E),
        "MetalsAndMineralResourcesReportableSegmentMember": ("Segment: Metals & Mining", P_E),
        "EnergyAndChemicalsReportableSegmentMember": ("Segment: Energy & Resources", P_E),
        "PowerAndInfrastructureServicesReportableSegmentMember": ("Segment: Power & Infrastructure", P_E),
        "FinanceLeasingAndRealEstateBusinessReportableSegmentMember": ("Segment: Real Estate & Leasing", P_E),
        "AerospaceAndMobilityReportableSegmentMember": ("Segment: Machinery & Mobility", P_E),
        "ITSolutionsReportableSegmentMember": ("Segment: Telecom, Media & IT", P_E),
        "NextGenerationBusinessDevelopmentReportableSegmentMember": (None, BLENDED),
        "NextGenerationCorporateDevelopmentReportableSegmentMember": (None, BLENDED),
    },
}

_LABEL = {EV_EBIT: "EV/EBIT", P_E: "P/E", P_TBV: "P/TBV", BLENDED: "blended"}


def enabled() -> bool:
    return os.environ.get("SEGMENT_EARNINGS_SOTP", "on").strip().lower() not in ("0", "off", "false", "no")


def covered(ticker: str) -> bool:
    return str(ticker or "").upper() in SEGMENT_BASKETS


#: a captive input whose fiscal year end is more than this many days before the segment note's period end is a
#: different year's balance sheet: the captive row is left unpriced (owner, 2026-12-02).
CAPTIVE_STALE_DAYS = 300


def _usable(e: dict) -> bool:
    if str(e.get("status") or "").lower() != "accepted":
        return False
    return all(isinstance(e.get(k), (int, float)) for k in ("tangible_equity", "net_debt")) and e["tangible_equity"] > 0


def captive_input(ticker: str, path: Optional[Path] = None) -> Optional[dict]:
    """The owner-ACCEPTED captive-finance figures for a listing ({tangible_equity, net_debt, source, as_of}), else
    None. Pending / missing entries are never read.

    Without an explicit `path`, the latest version the owner accepted in the Owner Console (the steward's captive
    refresh, src/data/captive_input_store.py) is preferred over the repo file; CAPTIVE_INPUT_OVERLAY=off reads the
    file only."""
    t = str(ticker).upper()
    if path is None:
        try:
            from src.data import captive_input_store as store
            ov = store.accepted_overlays().get(t)
        except Exception:                                  # noqa: BLE001
            ov = None
        if ov and _usable(ov):
            return ov
    try:
        doc = json.loads((path or _CAPTIVE_INPUTS_PATH).read_text(encoding="utf-8"))
    except Exception:                                      # noqa: BLE001
        return None
    e = (doc.get("entries") or {}).get(t) or {}
    return e if _usable(e) else None


def captive_stale(as_of, period_end) -> Optional[str]:
    """Why an accepted captive input cannot price the arm against a segment note ending `period_end`, or None: its
    fiscal year end is more than CAPTIVE_STALE_DAYS before the note's (a different year's balance sheet)."""
    from datetime import date
    try:
        a = date.fromisoformat(str(as_of or "")[:10])
        p = date.fromisoformat(str(period_end or "")[:10])
    except ValueError:
        return None
    gap = (p - a).days
    if gap > CAPTIVE_STALE_DAYS:
        return (f"captive input as of {a.isoformat()} is stale against the segment note's period end {p.isoformat()} "
                f"({gap} days, over {CAPTIVE_STALE_DAYS})")
    return None


def _store_basket(name: str, field: str, exclude: Optional[str]) -> Optional[dict]:
    """Screened median of one segment basket from the cross-market store, with its members."""
    from src.data import regional_comps as rc
    spec = rc.CROSS_MARKET_BASKETS.get(name) or {}
    syms = tuple(spec.get("symbols") or ())
    if not syms:
        return None
    cell = (rc.basket_multiples(rc.CROSS_MARKET_EXCHANGE, syms, name, exclude=exclude) or {}).get(field)
    return cell if isinstance(cell, dict) and isinstance(cell.get("value"), (int, float)) else None


def _derivation_text(basket: str, field: str, cell: dict) -> str:
    used = cell.get("members_used") or []
    vals = ", ".join(f"{m.get('symbol')} {float(m['value']):.1f}x" for m in used if isinstance(m.get("value"), (int, float)))
    trimmed = cell.get("members_trimmed") or []
    tail = f"; trimmed {', '.join(str(t.get('symbol')) for t in trimmed)}" if trimmed else ""
    return (f"{_LABEL.get(field, field)} {float(cell['value']):.1f}x = median of {cell.get('peer_count')} "
            f"[{basket}]: {vals}{tail}")


def build(footnote: dict, ticker: str, *, shares: Optional[float], net_debt: Optional[float],
          minority_interest: float = 0.0, preferred_equity: float = 0.0, currency: str = "JPY",
          fx: float = 1.0, cost_of_equity: Optional[float] = None, growth: float = 0.0,
          intrinsic_value: Optional[float] = None,
          peer: Optional[Callable[[str, str, Optional[str]], Optional[dict]]] = None,
          captive: Optional[Callable[[str], Optional[dict]]] = None) -> Optional[dict]:
    """The cross-check in the analyst SOTP format (`sotp_breakdown` shape, `cross_check: True`, weight 0), or None
    when the listing has no segment table or the note no usable segments.

    `fx` converts the note's currency into `currency`. `peer(basket, field, exclude)` returns a basket median cell
    (default: the cross-market store); `captive(ticker)` the accepted captive figures (default: the input file)."""
    t = str(ticker or "").upper()
    table = SEGMENT_BASKETS.get(t)
    segs = (footnote or {}).get("segments") or []
    if not table or not segs:
        return None
    peer = peer or _store_basket
    captive = captive or captive_input
    fx = float(fx or 1.0)
    pe_basis = (footnote.get("profit_basis") == "net_income_attributable")
    rows: list[dict] = []
    flags: list[str] = []
    derivation: list[dict] = []
    unpriced: list[str] = []
    pending_blended: list[dict] = []
    captive_row: Optional[dict] = None
    cache: dict[tuple, Optional[dict]] = {}

    for s in segs:
        local = str(s.get("member") or "").split("=")[-1]
        basket, basis = table.get(local, (None, None))
        name = s.get("name") or local
        profit = s.get("profit")
        profit = float(profit) * fx if isinstance(profit, (int, float)) else None
        rev = s.get("revenue")
        row = {"name": name, "revenue_fwd": (float(rev) * fx) if isinstance(rev, (int, float)) else None,
               "ebit": profit, "method": _LABEL.get(basis or "", "unpriced"), "multiple": None, "value": 0.0,
               "rationale": None, "basket": basket}
        if basis is None:
            row["rationale"] = "segment not in the proposed segment-to-basket table -- unpriced"
            unpriced.append(name)
        elif profit is None:
            row["rationale"] = "no segment profit in the filing -- unpriced"
            unpriced.append(name)
        elif basis == P_TBV:
            captive_row = row
        elif profit <= 0:
            row["rationale"] = "loss-making: carried at zero (a loss is not capitalised at a multiple)"
            row["method"] = f"{_LABEL[basis] if basis != BLENDED else 'blended'} (loss)"
        elif basis == BLENDED:
            pending_blended.append(row)
        else:
            key = (basket, basis)
            if key not in cache:
                try:
                    cache[key] = peer(basket, basis, t)
                except Exception:                          # noqa: BLE001
                    cache[key] = None
            cell = cache[key]
            if not cell or cell.get("value") is None or cell["value"] <= 0:
                row["rationale"] = f"[{basket}] has no {_LABEL[basis]} median in the store (below its floor) -- unpriced"
                unpriced.append(name)
            else:
                m = float(cell["value"])
                row.update(multiple=round(m, 2), value=profit * m, rationale=_derivation_text(basket, basis, cell))
                derivation.append({"segment": name, "basket": basket, "field": basis, "median": round(m, 4),
                                   "peer_count": cell.get("peer_count"),
                                   "members": [{"symbol": x.get("symbol"), "name": x.get("name"),
                                                "value": x.get("value")} for x in (cell.get("members_used") or [])],
                                   "trimmed": [x.get("symbol") for x in (cell.get("members_trimmed") or [])],
                                   "subject_excluded": bool(cell.get("subject_excluded"))})
        rows.append(row)

    priced = [r for r in rows if r.get("multiple") and r["value"] > 0]
    pos_profit = sum(r["ebit"] for r in priced)
    blended = (sum(r["value"] for r in priced) / pos_profit) if pos_profit > 0 else None
    basis_word = "P/E" if pe_basis else "EV/EBIT"
    for r in pending_blended:
        if blended is None:
            r["rationale"] = "no priced segment to take a blended multiple from -- unpriced"
            unpriced.append(r["name"])
            continue
        r.update(multiple=round(blended, 2), value=r["ebit"] * blended, method=f"{basis_word} (blended)",
                 rationale=f"the company's own blended {basis_word} {blended:.1f}x (value-weighted over its priced "
                           f"segments), not a peer median")

    adjustments: list[dict] = []
    recon = ((footnote.get("reconciling_items") or {}).get("profit"))
    # Hitachi's segment profit was put on an operating basis by spreading the central cost already; a separate
    # corporate line would count it twice.
    already_spread = footnote.get("profit_basis") == "derived_from_reported_less_central"
    if isinstance(recon, (int, float)) and recon and not already_spread and blended is not None:
        amt = float(recon) * fx * blended
        adjustments.append({"label": f"Corporate & eliminations ({float(recon) * fx / 1e9:,.1f}bn at the blended "
                                     f"{basis_word} {blended:.1f}x)", "amount": amt})

    captive_value = None
    captive_nd = 0.0
    if captive_row is not None:
        inp = None
        try:
            inp = captive(t)
        except Exception:                                  # noqa: BLE001
            inp = None
        stale = captive_stale(inp.get("as_of"), footnote.get("period_end")) if inp else None
        if not inp:
            captive_row["rationale"] = ("captive tangible book and net debt are not tagged in the filing; justified "
                                        "P/TBV needs an owner-accepted input (src/data/captive_finance_inputs.json) "
                                        "-- unpriced, no total published")
            unpriced.append(captive_row["name"])
        elif stale:
            # Owner, 2026-12-02: last year's captive balance sheet against this year's segment profit is not a RoTE;
            # the row is unpriced (as with a missing input) until the refreshed input is accepted.
            captive_row["rationale"] = (f"{stale}: the steward's captive refresh proposes the newer year for the "
                                        f"owner to accept -- unpriced, no total published")
            captive_row["stale"] = True
            unpriced.append(captive_row["name"])
        elif cost_of_equity is None or cost_of_equity <= growth:
            captive_row["rationale"] = "no cost of equity above g for the justified P/TBV -- unpriced"
            unpriced.append(captive_row["name"])
        elif ((captive_row["ebit"] or 0.0) * (1.0 - _JP_TAX) / (float(inp["tangible_equity"]) * fx)) <= growth:
            # owner, 2026-12-07: no P/TBV floor -- a return at or below g has no franchise value to price
            captive_row["rationale"] = "return on tangible equity at or below g for the justified P/TBV -- unpriced"
            unpriced.append(captive_row["name"])
        else:
            tbv = float(inp["tangible_equity"]) * fx
            rote = (captive_row["ebit"] or 0.0) * (1.0 - _JP_TAX) / tbv
            ptbv = (rote - growth) / (cost_of_equity - growth)      # owner, 2026-12-07: no P/B cap or floor; the Gordon form is the answer, its denominator is guarded above
            captive_value = ptbv * tbv
            captive_nd = float(inp["net_debt"]) * fx
            captive_row.update(multiple=round(ptbv, 2), value=captive_value,
                               rationale=(f"justified P/TBV {ptbv:.2f}x = (RoTE {rote:.1%} - g {growth:.1%}) / "
                                          f"(CoE {cost_of_equity:.1%} - g), CoE = the parent's firm CAPM cost of equity; RoTE = segment operating profit x "
                                          f"(1 - {_JP_TAX:.2%}) / tangible book {tbv / 1e9:,.0f}bn "
                                          f"({inp.get('source')}, {inp.get('as_of')})"))
            derivation.append({"segment": captive_row["name"], "basket": None, "field": P_TBV,
                               "median": round(ptbv, 4), "rote": round(rote, 4), "coe": round(cost_of_equity, 4),
                               "g": round(growth, 4), "tangible_equity": tbv, "source": inp.get("source"),
                               "coe_basis": "parent firm CAPM cost of equity (owner, 2026-12-02)"})

    # Owner, 2026-12-02 (accepted): a segment row is never negative -- a loss is carried at zero, not deducted.
    for r in rows:
        if not isinstance(r.get("value"), (int, float)) or r["value"] < 0:
            r["value"] = 0.0
    seg_value = sum(r["value"] for r in rows if r is not captive_row)
    # Owner rule (2026-11-25 auto SOTP): the industrial EV bridges on the industrial net debt only.
    nd_used = None if net_debt is None else (float(net_debt) - captive_nd)
    complete = not unpriced and shares and shares > 0 and (pe_basis or nd_used is not None)
    final = None
    if complete:
        adj = sum(a["amount"] for a in adjustments)
        if pe_basis:
            final = seg_value + adj
        else:
            final = seg_value + adj - nd_used - float(minority_interest or 0.0) - float(preferred_equity or 0.0) \
                + (captive_value or 0.0)
    per_share = (final / shares) if (final is not None and shares) else None

    for r in rows:
        r.pop("basket", None)
    tot = sum(r["value"] for r in rows if r["value"] > 0)
    for r in rows:
        r["value_split_pct"] = (r["value"] / tot) if tot > 0 and r["value"] > 0 else 0.0

    if footnote.get("equity_method_investments") and not pe_basis and t in ("7203.T", "7267.T"):
        flags.append(f"equity-method investments ({float(footnote['equity_method_investments']) * fx / 1e9:,.0f}bn "
                     f"carrying) are NOT added: segment operating profit excludes their income and a SOTP adds no "
                     f"stake on top (D2)")
    if unpriced:
        flags.append(f"unpriced: {', '.join(unpriced)} -- no SOTP total is published")
    reminders = list(flags)
    nav_bridge_cash = (-nd_used if (nd_used is not None and not pe_basis) else 0.0)
    if not pe_basis and float(minority_interest or 0.0):
        adjustments.append({"label": "Minority interest", "amount": -float(minority_interest)})
    if captive_value:
        adjustments.append({"label": "Captive finance (P/TBV, equity)", "amount": captive_value})

    vs_iv = None
    if per_share is not None and isinstance(intrinsic_value, (int, float)) and intrinsic_value > 0:
        vs_iv = per_share / intrinsic_value - 1.0
    ps_txt = f"{currency} {per_share:,.0f}" if per_share is not None else "no total (see the unpriced rows)"
    sentence = (f"Cross-check, not in the valuation: segment {'net income x P/E' if pe_basis else 'operating profit x EV/EBIT'} "
                f"from the {footnote.get('form') or 'annual report'} ({footnote.get('period_end')}) gives {ps_txt}"
                + (f", {vs_iv:+.0%} against the blended intrinsic value" if vs_iv is not None else "") + ".")
    return {
        "method": "SOTP (segment earnings)", "cross_check": True, "weight": 0.0,
        "reporting_currency": currency,
        "revenue_label": "Revenue (FY)", "earnings_label": "Net income" if pe_basis else "Op. profit",
        "sentence": sentence, "rows": rows, "segment_value": seg_value, "associates": 0.0,
        "net_cash": nav_bridge_cash, "adjustments": adjustments, "nav": final, "holdco_discount_pct": 0.0,
        "holdco_discount": 0.0, "final": final, "per_share": per_share, "per_share_reporting": per_share,
        "shares": shares, "fx_to_reporting": 1.0, "reminders": reminders,
        "basis_note": ("Each segment is valued on its own reported earnings at the screened median of a named peer "
                       "basket from the cross-market comps store (baskets and the segment table accepted by the owner "
                       "2026-12-02; outliers beyond 3x the median trimmed). No stake is added on top of the parts (D2)."),
        "sources": {"segments": f"EDINET {footnote.get('doc_id') or ''}".strip(), "multiples": "comps store (XMKT)"},
        "derivation": derivation, "vs_intrinsic_value": vs_iv, "complete": bool(complete),
        "flags": flags, "data_limitations": footnote.get("profit_label"),
    }


def flag_line(xc: Optional[dict]) -> Optional[str]:
    """One forward-flag line for the run log / report flags."""
    if not xc:
        return None
    parts = "; ".join(f"{d['segment']} {_LABEL.get(d['field'], d['field'])} {d['median']:.1f}x"
                      + (f" ({d['peer_count']} peers, {d['basket']})" if d.get("basket") else "")
                      for d in xc.get("derivation") or [])
    ps = xc.get("per_share")
    head = (f"Segment SOTP cross-check (not in the blend): {xc['reporting_currency']} {ps:,.0f}/share"
            + (f" ({xc['vs_intrinsic_value']:+.0%} vs IV)" if xc.get("vs_intrinsic_value") is not None else "")
            if ps is not None else "Segment SOTP cross-check (not in the blend): no total -- " +
            "; ".join(xc.get("flags") or []))
    return f"{head}. Multiples: {parts}" if parts else head
