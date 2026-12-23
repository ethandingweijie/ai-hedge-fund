"""Holdco template refresh (owner, 2026-12-02): keeps every look-through template in src/data/holdco_sotp_templates.json
(HK, SG, US/ADR, Korea; Japan when its templates arrive) from going stale, inside the nightly steward pass.

A template is a snapshot: listed-stake PRICES are live per run, but the stakes, the parent net debt and the holdco
discount are frozen when it was built. Three loops, every market:

1. **Review due** (a steward issue, kind ``holdco_template_review``): the template is older than REVIEW_AGE_DAYS
   (180), or the holdco has filed a periodic report since ``built_as_of`` -- SEC 10-K / 20-F / 40-F / 10-Q (and a 6-K
   carrying results), HKEXnews results / annual / interim report, DART 사업 / 반기 / 분기보고서, TDnet 決算短信,
   cninfo 定期报告 -- as recorded in the filing watcher's ``filing_events`` table.
2. **Discount re-measurement** (monthly per template): 1 - market cap / live look-through NAV before any discount
   (listed stakes at market, the template's other parts, less parent net debt). When the measured discount sits outside
   the template's range (or more than DRIFT_THRESHOLD from a single-value discount), it is first a steward ISSUE
   (``holdco_discount_drift``: measured vs template, and the count of consecutive drifted monthly readings). Only when
   the drift persists for DRIFT_STREAK_REQUIRED (3) consecutive monthly readings, all outside the range on the same side
   (owner, 2026-12-02), does a ``template_update`` proposal carry a candidate whose group discount is the median of
   those readings -- a review prompt that moves the discount toward the market (value toward price), never a verdict.
   A reading back inside the range, or on the other side, resets the streak.
3. **Korean rebuild** (src/markets/korea_holdco_builder.py): when DART shows a new periodic report for the holdco
   since ``built_as_of``, or the template is older than KR_REBUILD_DAYS (the quarterly clock), the template is rebuilt
   from DART. A material change (a stake moved more than 1pp or its share count changed, an affiliate added or
   removed, parent net debt moved more than 10%, the discount moved more than 2pp) becomes a ``template_update``
   proposal with the diff and the NAV before -> after on the same prices; an unchanged rebuild is only a hygiene line.
   US/ADR holdcos: SEC has no structured stake source (the 20-F's principal-subsidiaries list is prose, its
   associates note is in the financial statements without share counts), so BIDU stays on loops 1 + 2. HK / SG publish
   no structured stake filing at all: loops 1 + 2.

HELD templates (owner, 2026-12-02) -- ``stage: "staging"``, an owner discount window
(``discount_measurement.owner_window``) or a status recording an owner hold -- keep every finding and issue above but
never receive a ``template_update`` proposal, from drift or from a rebuild; a Korean rebuild that falls due on a held
template is an issue, not a DART fetch.

Nothing applies without the owner: a proposal writes a PROPOSED row in holdco_template_versions
(src/data/holdco_template_store.py); approving it accepts that version, and holdco_sotp.template_for() reads it from
then on. Kill switch STEWARD_HOLDCO_REFRESH=off; STEWARD_HOLDCO_MAX_REBUILDS caps Korean rebuilds per pass (default 2).
"""
from __future__ import annotations

import json
import logging
import os
import re
import statistics
import uuid
from datetime import date, datetime, timedelta, timezone
from typing import Callable, Optional

logger = logging.getLogger(__name__)

ENV = "STEWARD_HOLDCO_REFRESH"
REVIEW_AGE_DAYS = 180
DISCOUNT_CHECK_DAYS = 30
DRIFT_THRESHOLD = 0.10          # a single-value discount: drift beyond +/- 10pp of the template's effective discount
KR_REBUILD_DAYS = 92
STAKE_PP = 0.01
NET_DEBT_REL = 0.10
DISCOUNT_SHIFT = 0.02
HISTORY_MONTHS = 36
#: a measured discount outside this range is reported as implausible, never proposed (a 1,000% "premium" is a basis
#: mismatch between the template and the feed, not a market view).
PLAUSIBLE = (-0.5, 0.9)

KIND_REVIEW = "holdco_template_review"
KIND_DRIFT = "holdco_discount_drift"
KIND_ERROR = "holdco_refresh_error"
KIND_HELD_REBUILD = "holdco_rebuild_held"
#: consecutive monthly readings outside the range, same side, before a drift becomes a proposal (owner, 2026-12-02)
DRIFT_STREAK_REQUIRED = 3
PROPOSAL_KIND = "template_update"
CHECK_ACTION = "holdco_discount_check"


def enabled() -> bool:
    return os.environ.get(ENV, "on").strip().lower() not in ("0", "off", "false", "no")


def max_rebuilds() -> int:
    try:
        return max(0, int(os.environ.get("STEWARD_HOLDCO_MAX_REBUILDS", "2") or 2))
    except ValueError:
        return 2


def _today() -> date:
    return datetime.now(timezone.utc).date()


def _row(r, key, idx):
    try:
        return r[key]
    except Exception:                                      # noqa: BLE001
        return r[idx]


# ── templates and their dates ──────────────────────────────────────────────

def live_templates() -> dict[str, dict]:
    """Every template as the engine reads it: the repo file, with the latest accepted overlay version on top."""
    from src.agents.analysis import holdco_sotp as hs
    out = dict((hs._load().get("templates") or {}))
    try:
        from src.data import holdco_template_store as store
        out.update(store.accepted_overlays())
    except Exception:                                      # noqa: BLE001
        pass
    return out


def built_as_of(tpl: dict) -> Optional[date]:
    try:
        return date.fromisoformat(str(tpl.get("built_as_of") or "")[:10])
    except ValueError:
        return None


# ── periodic filings (filing_events) ───────────────────────────────────────

_PERIODIC = {
    "SEC": re.compile(r"^(10-K|10-Q|20-F|40-F)(/A)?$", re.I),
    "DART": re.compile(r"사업보고서|반기보고서|분기보고서"),
    "TDNET": re.compile(r"決算短信"),
    "CNINFO": re.compile(r"年度报告|半年度报告|季度报告|中期报告"),
    "HKEX": re.compile(r"(annual|interim|quarterly|final) results|annual report|interim report|half-year report|"
                       r"業績公告|年度業績|中期業績|年報|中期報告", re.I),
}
_SIX_K_RESULTS = re.compile(r"result|quarter|interim|annual report|half.year", re.I)


def is_periodic(source: str, form: str, title: str) -> bool:
    """An annual / interim / quarterly report, by source: the trigger for a template review (and a Korean rebuild)."""
    src = (source or "").upper()
    f = (form or "").upper().strip()
    if src.startswith("SEC") or src == "EDGAR":
        if _PERIODIC["SEC"].match(f):
            return True
        return f.startswith("6-K") and bool(_SIX_K_RESULTS.search(title or ""))
    for key in ("DART", "TDNET", "CNINFO"):
        if src.startswith(key):
            return bool(_PERIODIC[key].search(title or ""))
    if src.startswith("HK"):
        return bool(_PERIODIC["HKEX"].search(title or ""))
    return False


def periodic_filings_since(ticker: str, since: Optional[date]) -> list[dict]:
    """Periodic reports for the ticker in filing_events filed after `since` (newest first); [] when none or unreadable.
    The watcher only covers names with a report or a watchlist entry, so absence is not proof nothing was filed."""
    if since is None:
        return []
    try:
        from app.backend.services.filing_watcher import ensure_table
        from src.data import db
        ensure_table()
        # The watcher stores events under the canonical spelling (covered_tickers); a template key is matched in both.
        names = [ticker.upper()]
        try:
            from src.tools.ticker_canonical import canonical_ticker
            c = (canonical_ticker(ticker) or ticker).upper()
            if c not in names:
                names.append(c)
        except Exception:                                  # noqa: BLE001
            pass
        rows = db.query("SELECT event_id, source, form, title, url, filed_at FROM filing_events WHERE ticker IN ("
                        + ", ".join("?" for _ in names) + ") AND filed_at > ? ORDER BY filed_at DESC LIMIT 200",
                        names + [since.isoformat()]) or []
    except Exception as exc:                               # noqa: BLE001
        logger.info("holdco refresh: filing_events read failed for %s: %s", ticker, exc)
        return []
    out = []
    for r in rows:
        e = {c: _row(r, c, i) for i, c in enumerate(("event_id", "source", "form", "title", "url", "filed_at"))}
        if is_periodic(e["source"], e["form"], e["title"]):
            out.append(e)
    return out


# ── 1. review due ──────────────────────────────────────────────────────────

def review_findings(templates: dict[str, dict], today: date,
                    filings_fn: Callable[[str, Optional[date]], list] = periodic_filings_since) -> list[dict]:
    from src.monitoring.steward import SEV_INFO, SEV_WARN, finding
    out = []
    for t, tpl in sorted(templates.items()):
        built = built_as_of(tpl)
        why, ev = [], {"built_as_of": built.isoformat() if built else None,
                       "inferred": bool(tpl.get("built_as_of_inferred"))}
        if built is None:
            why.append("no build date recorded")
        else:
            age = (today - built).days
            ev["age_days"] = age
            if age > REVIEW_AGE_DAYS:
                why.append(f"built {built.isoformat()} ({age} days ago, over {REVIEW_AGE_DAYS})")
        filed = filings_fn(t, built) if built else []
        if filed:
            ev["filings"] = [{k: f.get(k) for k in ("source", "form", "title", "filed_at", "url")} for f in filed[:5]]
            why.append(f"{len(filed)} periodic report(s) filed since, latest {filed[0].get('title')!r} "
                       f"({str(filed[0].get('filed_at'))[:10]})")
        if why:
            out.append(finding(KIND_REVIEW, f"{t} holdco template review due: " + "; ".join(why), ticker=t,
                               key="review", severity=SEV_WARN if filed else SEV_INFO, evidence=ev))
    return out


# ── 2. discount re-measurement ─────────────────────────────────────────────

def _mid(rng) -> float:
    try:
        lo, hi = rng
        return (float(lo) + float(hi)) / 2.0
    except Exception:                                      # noqa: BLE001
        return 0.0


def needs_parent_debt(tpl: dict) -> bool:
    """The engine's rule (dcf_agent SOTP / NAV dispatch): all-associate templates, any enterprise-value part, or a
    stated net_debt_override take parent net debt."""
    from src.agents.analysis import holdco_sotp as hs
    divs = tpl.get("divisions") or []
    all_assoc = bool(divs) and all(d.get("basis") == "market_stake" and (d.get("stake_pct") or 1.0) < 0.5 for d in divs)
    any_ev = any(d.get("basis") not in hs.EQUITY_BASES for d in divs)
    return all_assoc or any_ev or isinstance(tpl.get("net_debt_override"), dict)


def _default_inputs(ticker: str, tpl: dict, end: str) -> dict:
    """Live inputs for one measurement: holdco market cap and consolidated net debt (template currency), division
    EBITDA. Network: FMP. Each piece is None when unavailable (the measurement then says why)."""
    from src.agents.analysis import holdco_sotp as hs
    ccy = (tpl.get("currency") or hs.currency_of(ticker)).upper()
    out: dict = {"currency": ccy, "market_cap": None, "consolidated_net_debt": None, "ebitda_by_division": None}
    try:
        from src.markets import korea
        if korea.is_korea_ticker(ticker):
            sc = korea.issuer_share_count(ticker) or {}
            shares = sc.get("total")
            if not shares:
                from src.tools.api import _STABLE, _fmp_get
                rows = _fmp_get(f"{_STABLE}/shares-float", {"symbol": ticker}, os.environ.get("FMP_API_KEY")) or []
                shares = (rows[0] or {}).get("outstandingShares") if rows else None
            px = hs._share_price(ticker, end)
            if shares and px:
                out["market_cap"] = float(shares) * px * (hs._fx("KRW", ccy) or 0.0)
                out["shares"] = float(shares)
        else:
            mc = hs._market_value(ticker, end)
            rate = hs._fx(hs.currency_of(ticker), ccy)
            if mc and rate:
                out["market_cap"] = float(mc) * rate
    except Exception as exc:                               # noqa: BLE001
        out["error"] = f"market cap: {exc}"
    try:
        nd = hs._net_debt_of(ticker, end)
        if nd:
            rate = hs._fx(nd[1], ccy)
            out["consolidated_net_debt"] = nd[0] * rate if rate else None
    except Exception:                                      # noqa: BLE001
        pass
    try:
        from src.data import segment_memory as sm
        out["ebitda_by_division"] = sm.division_ebitda_for(ticker, ccy)
    except Exception:                                      # noqa: BLE001
        pass
    return out


def measure(ticker: str, tpl: dict, end: str, *, inputs: Optional[dict] = None,
            lt_fn: Optional[Callable] = None) -> dict:
    """{status, measured, template_effective, band, nav_gross, nav_template, market_cap, derivation}.

    nav_gross    sum of every part before ANY discount (stake-level or group) less parent net debt
    measured     1 - market cap / nav_gross: the market's discount today
    template     the template's own effective discount on the same NAV (stake-level discounts included), so a name
                 discounted at the stake (Kingboard, GenScript, Anta: group 0) is compared like for like."""
    from src.agents.analysis import holdco_sotp as hs
    if tpl.get("bridge_equity_accounted_stakes") and all(
            dv.get("basis") in hs.EQUITY_BASES for dv in tpl.get("divisions") or []):
        # Stakes held by an operating company (China Mobile, Dawning): the template prices the stakes only, so
        # 1 - market cap / NAV compares the whole company with a part of it and is not a holding-company discount.
        return {"status": "unmeasurable", "why": "the template prices the stakes only, not the operating business"}
    inputs = inputs if inputs is not None else _default_inputs(ticker, tpl, end)
    lt_fn = lt_fn or hs.look_through_value
    ccy = inputs.get("currency") or tpl.get("currency")
    nd = None
    if needs_parent_debt(tpl):
        nd = hs.parent_net_debt(ticker, end, inputs.get("consolidated_net_debt"), ccy, template=tpl)
        if nd is None:
            return {"status": "unmeasurable", "why": "parent net debt cannot be verified (the engine declines too)"}
    res = lt_fn(ticker, end, ebitda_by_division=inputs.get("ebitda_by_division"), net_debt=nd, discount=0.0,
                template=tpl)
    if not res or not res.get("complete"):
        sk = "; ".join(f"{s.get('division')}: {s.get('reason')}" for s in (res or {}).get("skipped") or [])
        return {"status": "unmeasurable", "why": f"look-through incomplete ({sk or 'no part valued'})"}
    mcap = inputs.get("market_cap")
    if not mcap:
        return {"status": "unmeasurable", "why": inputs.get("error") or "no market cap for the holdco"}
    parts = res.get("parts") or []
    debt = float(res.get("parent_net_debt") or 0.0)
    nav_gross = sum(float(p.get("gross_value") or 0.0) for p in parts) - debt
    nav_after_stake = sum(float(p.get("value") or 0.0) for p in parts) - debt
    if nav_gross <= 0:
        return {"status": "unmeasurable", "why": "look-through NAV before discounts is not positive"}
    lo, hi = (tpl.get("holdco_discount") or [0.0, 0.0])
    eff = lambda g: 1.0 - nav_after_stake * (1.0 - g) / nav_gross        # noqa: E731
    e_lo, e_hi, e_mid = eff(float(lo)), eff(float(hi)), eff(_mid((lo, hi)))
    single = abs(float(hi) - float(lo)) < 0.02
    band = (e_mid - DRIFT_THRESHOLD, e_mid + DRIFT_THRESHOLD) if single else (e_lo, e_hi)
    m = 1.0 - float(mcap) / nav_gross
    if not (PLAUSIBLE[0] <= m <= PLAUSIBLE[1]):
        # A market cap many times the look-through NAV (or a sliver of it) is a measurement problem -- usually a net
        # debt or division-EBITDA basis the template does not share with the feed -- not a discount to propose.
        return {"status": "implausible", "measured": m,
                "why": (f"measured discount {m:.0%} is outside {PLAUSIBLE[0]:.0%}..{PLAUSIBLE[1]:.0%} (market cap "
                        f"{float(mcap):,.0f} vs NAV before discounts {nav_gross:,.0f} {ccy}): check the template's "
                        f"net debt / EBITDA basis before trusting a re-measurement")}
    return {"status": "ok", "measured": m, "template_effective": e_mid, "band": list(band), "single_value": single,
            "nav_gross": nav_gross, "nav_after_stake_discounts": nav_after_stake, "parent_net_debt": debt,
            "market_cap": float(mcap), "currency": ccy, "shares": inputs.get("shares"),
            "derivation": (f"market cap {float(mcap):,.0f} vs look-through NAV before discounts {nav_gross:,.0f} {ccy} "
                           f"(parts {nav_gross + debt:,.0f} less parent net debt {debt:,.0f}) -> measured discount "
                           f"{m:.1%}; template effective {e_mid:.1%}, "
                           + (f"single value, drift band +/-{DRIFT_THRESHOLD:.0%}" if single
                              else f"range {e_lo:.1%}-{e_hi:.1%}"))}


def drifted(meas: dict) -> bool:
    return meas.get("status") == "ok" and not (meas["band"][0] <= meas["measured"] <= meas["band"][1])


def drift_direction(measured, band) -> Optional[str]:
    """'wider' when the market's discount is above the template's range, 'narrower' when below, None when inside (or
    the reading is not comparable)."""
    try:
        m, lo, hi = float(measured), float(band[0]), float(band[1])
    except (TypeError, ValueError, IndexError, KeyError):
        return None
    return "wider" if m > hi else "narrower" if m < lo else None


def template_version_of(tpl: dict):
    return tpl.get("_overlay_version") or "repo"


def drift_streak(history: list[dict], meas: dict, version=None) -> list[float]:
    """The run of consecutive drifted monthly readings ending with today's `meas`, all on the same side of the range
    each was measured against (newest last). Empty when today's reading is inside the range. The run stops at the
    first earlier reading that is inside the range, on the other side, without a recorded band, or recorded against a
    different template version (an accepted update starts a new run)."""
    d = drift_direction(meas.get("measured"), meas.get("band"))
    if d is None:
        return []
    run = [float(meas["measured"])]
    for h in reversed(history or []):
        hv = h.get("template_version")
        if version is not None and hv is not None and hv != version:
            break
        if drift_direction(h.get("measured"), h.get("band")) != d:
            break
        run.insert(0, float(h["measured"]))
    return run


def held_reason(tpl: dict) -> Optional[str]:
    """Why a template is held by the owner (no template_update proposal of any kind), or None. Three spellings exist
    in holdco_sotp_templates.json: stage 'staging' (BIDU, 034730.KS, 402340.KS), an owner discount window under
    discount_measurement (402340.KS), and a status recording the hold ('PROPOSED (owner held ...')."""
    why = []
    if str(tpl.get("stage") or "").strip().lower() == "staging":
        why.append("stage: staging")
    if (tpl.get("discount_measurement") or {}).get("owner_window"):
        why.append("owner discount window")
    if re.search(r"owner held", str(tpl.get("status") or ""), re.I):
        why.append("status: owner held")
    return ", ".join(why) or None


def group_discount_for(meas: dict, target_effective: float) -> float:
    """The group holdco_discount that makes the template's effective discount equal `target_effective` on the measured
    NAV (stake-level discounts kept); floored at 0 (a premium is not proposed as a negative discount)."""
    after = meas["nav_after_stake_discounts"]
    if after <= 0:
        return 0.0
    g = 1.0 - meas["nav_gross"] * (1.0 - target_effective) / after
    return round(max(0.0, min(0.95, g)), 4)


def recorded_measurements(ticker: str, months: int = HISTORY_MONTHS) -> list[dict]:
    """The monthly measurements the steward recorded for the ticker (steward_actions), oldest first."""
    from src.data import db
    lo = (datetime.now(timezone.utc) - timedelta(days=31 * months)).replace(tzinfo=None).isoformat()
    try:
        rows = db.query("SELECT at, detail_json FROM steward_actions WHERE action = ? AND target = ? AND at >= ? "
                        "ORDER BY at", [CHECK_ACTION, ticker.upper(), lo]) or []
    except Exception:                                      # noqa: BLE001
        return []
    out = []
    for r in rows:
        try:
            d = json.loads(_row(r, "detail_json", 1) or "{}")
        except (TypeError, ValueError):
            continue
        if isinstance(d.get("measured"), (int, float)):
            out.append({"at": _row(r, "at", 0), **d})
    return out


def check_due(ticker: str, today: date, history: Optional[list] = None) -> bool:
    hist = recorded_measurements(ticker) if history is None else history
    if not hist:
        return True
    try:
        last = date.fromisoformat(str(hist[-1]["at"])[:10])
    except ValueError:
        return True
    return (today - last).days >= DISCOUNT_CHECK_DAYS


# ── 3. diffs and Korean rebuilds ───────────────────────────────────────────

def _stake_key(d: dict) -> str:
    return str(d.get("listed") or d.get("name") or "")


def template_diff(old: dict, new: dict, *, value_before: Optional[float] = None,
                  value_after: Optional[float] = None, currency: Optional[str] = None) -> dict:
    """What changes between two templates: stake rows (>1pp or a share-count change), affiliates added / removed,
    parent net debt (>10%), the group discount (>2pp), and the look-through value before -> after."""
    o = {_stake_key(d): d for d in old.get("divisions") or [] if d.get("basis") == "market_stake"}
    n = {_stake_key(d): d for d in new.get("divisions") or [] if d.get("basis") == "market_stake"}
    changed = []
    for k in sorted(set(o) & set(n)):
        a, b = o[k], n[k]
        dp = (b.get("stake_pct") or 0.0) - (a.get("stake_pct") or 0.0)
        sh_a, sh_b = a.get("shares_held"), b.get("shares_held")
        if abs(dp) > STAKE_PP or (sh_a is not None and sh_b is not None and float(sh_a) != float(sh_b)):
            changed.append({"stake": b.get("name") or k, "listed": k, "stake_pct_before": a.get("stake_pct"),
                            "stake_pct_after": b.get("stake_pct"), "shares_before": sh_a, "shares_after": sh_b})
    added = [{"stake": n[k].get("name") or k, "listed": k, "stake_pct": n[k].get("stake_pct"),
              "shares": n[k].get("shares_held")} for k in sorted(set(n) - set(o))]
    removed = [{"stake": o[k].get("name") or k, "listed": k, "stake_pct": o[k].get("stake_pct"),
                "shares": o[k].get("shares_held")} for k in sorted(set(o) - set(n))]
    nd_a = ((old.get("net_debt_override") or {}).get("value"))
    nd_b = ((new.get("net_debt_override") or {}).get("value"))
    nd = None
    if isinstance(nd_a, (int, float)) or isinstance(nd_b, (int, float)):
        rel = (abs(nd_b - nd_a) / abs(nd_a)) if (isinstance(nd_a, (int, float)) and isinstance(nd_b, (int, float))
                                                and nd_a) else None
        nd = {"before": nd_a, "after": nd_b, "as_of_before": (old.get("net_debt_override") or {}).get("as_of"),
              "as_of_after": (new.get("net_debt_override") or {}).get("as_of"),
              "change_pct": rel, "material": (rel is None and nd_a != nd_b) or (rel is not None and rel > NET_DEBT_REL)}
    d_a, d_b = _mid(old.get("holdco_discount") or (0, 0)), _mid(new.get("holdco_discount") or (0, 0))
    disc = {"before": old.get("holdco_discount"), "after": new.get("holdco_discount"), "shift": d_b - d_a,
            "material": abs(d_b - d_a) > DISCOUNT_SHIFT}
    val = None
    if value_before is not None or value_after is not None:
        val = {"before": value_before, "after": value_after, "currency": currency,
               "change_pct": (value_after / value_before - 1.0) if (value_before and value_after) else None}
    material = bool(changed or added or removed or (nd or {}).get("material") or disc["material"])
    return {"stakes_changed": changed, "added": added, "removed": removed, "net_debt": nd, "discount": disc,
            "value": val, "material": material}


def kr_rebuild_reason(ticker: str, tpl: dict, today: date,
                      filings_fn: Callable[[str, Optional[date]], list] = periodic_filings_since) -> Optional[str]:
    """Why a Korean holdco should be rebuilt from DART now, or None."""
    from src.markets import korea_holdco_builder as kb
    if ticker not in kb.HOLDCOS:
        return None
    built = built_as_of(tpl)
    if built is None:
        return "no build date"
    dart = [f for f in filings_fn(ticker, built) if str(f.get("source") or "").upper().startswith("DART")]
    if dart:
        return f"new DART periodic report {dart[0].get('title')!r} filed {str(dart[0].get('filed_at'))[:10]}"
    if (today - built).days >= KR_REBUILD_DAYS:
        return f"quarterly clock: built {built.isoformat()}, {(today - built).days} days ago"
    return None


def _default_kr_rebuild(ticker: str, today: date, current: dict) -> dict:
    """Rebuild one Korean holdco from DART (network: DART + FMP; DART responses cached on disk). The owner's discount
    window and staging hold on the current template carry over."""
    from src.markets import korea_holdco_builder as kb
    window = ((current.get("discount_measurement") or {}).get("owner_window") or {}).get("window_months")
    return kb.build_one(kb.Sources(), ticker, today, window_months=window)


def carry_owner_fields(current: dict, new: dict, today: date, why: str) -> dict:
    """The rebuilt template keeps what the owner decided on the current one (staging hold, discount window)."""
    out = dict(new)
    out["status"] = f"PROPOSED (steward rebuild {today.isoformat()}: {why})"[:300]
    if current.get("stage"):
        out["stage"] = current["stage"]
    ow = (current.get("discount_measurement") or {}).get("owner_window")
    if ow:
        out.setdefault("discount_measurement", {})["owner_window"] = {**ow, "carried_from": current.get("built_as_of")}
    return out


def _value_pair(ticker: str, old: dict, new: dict, end: str, inputs: dict, lt_fn=None) -> tuple:
    """Look-through NAV (after every discount) of the current and candidate templates on the same live prices."""
    from src.agents.analysis import holdco_sotp as hs
    lt_fn = lt_fn or hs.look_through_value
    vals = []
    for tpl in (old, new):
        nd = (hs.parent_net_debt(ticker, end, inputs.get("consolidated_net_debt"), inputs.get("currency"), template=tpl)
              if needs_parent_debt(tpl) else None)
        res = lt_fn(ticker, end, ebitda_by_division=inputs.get("ebitda_by_division"), net_debt=nd, template=tpl)
        v = (res or {}).get("net_asset_value") if (res or {}).get("complete") else None
        sh = inputs.get("shares")
        vals.append((v / sh) if (v and sh) else v)
    return tuple(vals)


# ── proposals ──────────────────────────────────────────────────────────────

def upsert_template_proposal(ticker: str, candidate: dict, *, diff: dict, causes: list[dict], before: dict,
                             source: str) -> dict:
    """One pending template_update proposal per ticker; a newer candidate replaces the pending one (its overlay
    version is superseded) rather than queueing beside it."""
    from src.data import db
    from src.data import holdco_template_store as store
    from src.monitoring import steward as sw
    t = ticker.upper()
    row = db.query_one("SELECT id FROM steward_proposals WHERE ticker = ? AND kind = ? AND status = 'pending' "
                       "ORDER BY created_at DESC LIMIT 1", [t, PROPOSAL_KIND])
    pid = _row(row, "id", 0) if row else uuid.uuid4().hex[:12]
    version = store.propose(t, candidate, source=source, diff=diff, proposal_id=pid)
    causes = [{**c, "template_version": version, "diff": diff} for c in causes]
    if row:
        db.execute("UPDATE steward_proposals SET causes_json = ?, before_json = ? WHERE id = ?",
                   [json.dumps(causes, default=str), json.dumps(before, default=str), pid])
        return {"id": pid, "ticker": t, "version": version, "refreshed": True}
    db.execute("INSERT INTO steward_proposals (id, created_at, ticker, kind, status, causes_json, before_json) "
               "VALUES (?, ?, ?, ?, 'pending', ?, ?)",
               [pid, sw._iso(), t, PROPOSAL_KIND, json.dumps(causes, default=str), json.dumps(before, default=str)])
    return {"id": pid, "ticker": t, "version": version, "refreshed": False}


# ── the pass ───────────────────────────────────────────────────────────────

def run(*, today: Optional[date] = None, write: bool = True, templates: Optional[dict] = None,
        filings_fn: Callable[[str, Optional[date]], list] = periodic_filings_since,
        inputs_fn: Optional[Callable[[str, dict, str], dict]] = None, lt_fn: Optional[Callable] = None,
        rebuild_fn: Optional[Callable[[str, date, dict], dict]] = None,
        history_fn: Callable[[str], list] = recorded_measurements, force_check: bool = False,
        propose: bool = True) -> dict:
    """One holdco refresh pass. write=False is the dry run: nothing is recorded, proposed or logged to the database.

    Returns {findings, checked, measurements, proposals, rebuilds, hygiene, errors}. Never raises."""
    from src.monitoring import steward as sw
    today = today or _today()
    end = today.isoformat()
    out: dict = {"findings": [], "checked": [], "measurements": {}, "proposals": [], "rebuilds": {}, "hygiene": [],
                 "errors": []}
    if not enabled():
        out["disabled"] = True
        return out
    try:
        templates = live_templates() if templates is None else templates
    except Exception as exc:                               # noqa: BLE001
        out["errors"].append(f"templates: {exc}")
        return out
    inputs_fn = inputs_fn or _default_inputs
    rebuild_fn = rebuild_fn or _default_kr_rebuild
    try:
        out["findings"] += review_findings(templates, today, filings_fn)
    except Exception as exc:                               # noqa: BLE001
        out["errors"].append(f"review: {exc}")
    rebuilds_left = max_rebuilds()
    for t, tpl in sorted(templates.items()):
        try:
            hist = history_fn(t) if write else []
            inputs = None
            held = held_reason(tpl)
            # ── Korean rebuild (before the discount check: a rebuild re-measures the discount itself) ──
            reason = kr_rebuild_reason(t, tpl, today, filings_fn)
            if reason and held:
                # Held by the owner: no rebuild, no proposal -- the due rebuild is an issue for the owner to lift.
                out["rebuilds"][t] = {"status": "held", "why": f"{reason}; template held ({held})"}
                out["findings"].append(sw.finding(
                    KIND_HELD_REBUILD, f"{t} DART rebuild due ({reason}) but the template is held ({held}): no "
                                       f"template_update proposal until the owner lifts the hold", ticker=t,
                    key="rebuild_held", severity=sw.SEV_INFO, evidence={"why": reason, "held": held}))
            elif reason:
                if rebuilds_left <= 0:
                    out["rebuilds"][t] = {"status": "deferred", "why": f"{reason}; rebuild cap reached this pass"}
                else:
                    rebuilds_left -= 1
                    res = rebuild_fn(t, today, tpl)
                    if res.get("error") or not res.get("template"):
                        out["rebuilds"][t] = {"status": "failed", "why": res.get("error") or "no template"}
                        out["findings"].append(sw.finding(KIND_ERROR, f"{t} DART rebuild failed: {res.get('error')}",
                                                          ticker=t, key="rebuild", severity=sw.SEV_WARN))
                    else:
                        cand = carry_owner_fields(tpl, res["template"], today, reason)
                        inputs = inputs_fn(t, tpl, end)
                        if res.get("shares") and not inputs.get("shares"):
                            inputs["shares"] = res["shares"]
                        vb, va = _value_pair(t, tpl, cand, end, inputs, lt_fn)
                        diff = template_diff(tpl, cand, value_before=vb, value_after=va, currency=tpl.get("currency"))
                        out["rebuilds"][t] = {"status": "changed" if diff["material"] else "unchanged", "why": reason,
                                              "diff": diff}
                        if diff["material"]:
                            before = {"iv": vb, "target": None, "spot": res.get("price"), "currency": tpl.get("currency"),
                                      "template_version": tpl.get("_overlay_version") or "repo",
                                      "built_as_of": tpl.get("built_as_of")}
                            cause = {"code": "kr_rebuild", "why": f"Rebuilt from DART ({reason}): " + _diff_line(diff)}
                            if write and propose:
                                out["proposals"].append(upsert_template_proposal(
                                    t, cand, diff=diff, causes=[cause], before=before, source=f"dart_rebuild:{reason}"))
                            else:
                                out["proposals"].append({"ticker": t, "dry_run": True, "cause": cause, "diff": diff})
                        else:
                            out["hygiene"].append(f"{t}: DART rebuild unchanged ({reason})")
                            if write:
                                sw._log_action("holdco_rebuild", t, "unchanged", {"why": reason})
            # ── monthly discount re-measurement ──
            if not (force_check or check_due(t, today, hist)):
                continue
            inputs = inputs if inputs is not None else inputs_fn(t, tpl, end)
            meas = measure(t, tpl, end, inputs=inputs, lt_fn=lt_fn)
            out["checked"].append(t)
            out["measurements"][t] = meas
            if meas.get("status") != "ok":
                out["hygiene"].append(f"{t}: discount not measurable ({meas.get('why')})")
                if meas.get("status") == "implausible":
                    out["findings"].append(sw.finding(KIND_DRIFT, f"{t} holdco discount re-measurement implausible: "
                                                      f"{meas.get('why')}", ticker=t, key="implausible",
                                                      severity=sw.SEV_INFO, evidence={"measured": meas.get("measured")}))
                continue
            version = template_version_of(tpl)
            if write:
                sw._log_action(CHECK_ACTION, t, "measured", {
                    "measured": round(meas["measured"], 4), "template_effective": round(meas["template_effective"], 4),
                    "band": [round(x, 4) for x in meas["band"]], "market_cap": meas["market_cap"],
                    "nav_gross": meas["nav_gross"], "currency": meas["currency"], "template_version": version})
            if not drifted(meas):
                continue
            # Drift is a review prompt (owner, 2026-12-02): an ISSUE from the first reading, a proposal only after
            # DRIFT_STREAK_REQUIRED consecutive monthly readings outside the range on the same side.
            streak = drift_streak(hist, meas, version)
            direction = drift_direction(meas["measured"], meas["band"])
            med = statistics.median(streak)
            g = group_discount_for(meas, med)
            persistent = len(streak) >= DRIFT_STREAK_REQUIRED
            side = "wider than" if direction == "wider" else "narrower than"
            derivation = (meas["derivation"] + f". Consecutive drifted monthly readings ({side} the range): "
                          f"{len(streak)} of {DRIFT_STREAK_REQUIRED} required "
                          f"({', '.join(f'{x:.1%}' for x in streak)}; median {med:.1%})")
            if persistent:
                derivation += (f"; a group discount of {g:.1%} reproduces that median on today's NAV, moving the "
                               f"template's discount toward the market's (value toward price)")
            evidence = {"derivation": derivation, "measured": meas["measured"],
                        "template_effective": meas["template_effective"], "band": meas["band"],
                        "direction": direction, "consecutive_drifted": len(streak),
                        "streak_required": DRIFT_STREAK_REQUIRED, "streak_readings": streak,
                        "template_version": version}
            if held:
                evidence["held"] = held
            out["findings"].append(sw.finding(
                KIND_DRIFT, f"{t} holdco discount drift: measured {meas['measured']:.1%} vs template "
                            f"{meas['band'][0]:.1%}-{meas['band'][1]:.1%} ({len(streak)} consecutive monthly "
                            f"reading{'s' if len(streak) != 1 else ''} {side} the range; a proposal needs "
                            f"{DRIFT_STREAK_REQUIRED})" + (f"; template held ({held}), no proposal" if held else ""),
                ticker=t, key="drift", severity=sw.SEV_WARN, evidence=evidence))
            if not persistent or held:
                continue
            if reason and out["rebuilds"].get(t, {}).get("status") == "changed":
                continue                      # the rebuild proposal already re-measures the discount
            derivation = ("REVIEW PROMPT, not a verdict: the market has priced this holdco's discount "
                          f"{side} the template's range for {len(streak)} consecutive monthly readings. Accepting "
                          f"moves the template's discount toward the market's, i.e. moves look-through value toward "
                          f"the price; reject it if the gap is the opportunity. " + derivation)
            cand = {**tpl, "holdco_discount": [g, g],
                    "discount_source": f"steward re-measurement {end}: {derivation}",
                    "status": f"PROPOSED (steward discount re-measurement {end})"}
            cand.pop("_overlay_version", None)
            vb, va = _value_pair(t, tpl, cand, end, inputs, lt_fn)
            diff = template_diff(tpl, cand, value_before=vb, value_after=va, currency=tpl.get("currency"))
            diff["derivation"] = derivation
            cause = {"code": "discount_drift", "why": f"Discount drift: {derivation}"}
            before = {"iv": vb, "target": None, "spot": None, "currency": tpl.get("currency"),
                      "template_version": tpl.get("_overlay_version") or "repo", "built_as_of": tpl.get("built_as_of")}
            if write and propose:
                out["proposals"].append(upsert_template_proposal(t, cand, diff=diff, causes=[cause], before=before,
                                                                 source="discount_remeasurement"))
            else:
                out["proposals"].append({"ticker": t, "dry_run": True, "cause": cause, "diff": diff})
        except Exception as exc:                           # noqa: BLE001
            out["errors"].append(f"{t}: {type(exc).__name__}: {exc}")
            out["findings"].append(sw.finding(KIND_ERROR, f"{t} holdco refresh error: {type(exc).__name__}",
                                              ticker=t, key="error", severity=sw.SEV_WARN, evidence={"error": str(exc)}))
    return out


def _diff_line(diff: dict) -> str:
    bits = []
    if diff.get("stakes_changed"):
        bits.append(f"{len(diff['stakes_changed'])} stake(s) changed")
    if diff.get("added"):
        bits.append("added " + ", ".join(a["listed"] for a in diff["added"]))
    if diff.get("removed"):
        bits.append("removed " + ", ".join(a["listed"] for a in diff["removed"]))
    nd = diff.get("net_debt") or {}
    if nd.get("material"):
        bits.append(f"parent net debt {nd.get('before'):,.0f} -> {nd.get('after'):,.0f}")
    d = diff.get("discount") or {}
    if d.get("material"):
        bits.append(f"discount {d.get('before')} -> {d.get('after')}")
    v = diff.get("value") or {}
    if v.get("change_pct") is not None:
        bits.append(f"look-through value {v['change_pct']:+.1%}")
    return "; ".join(bits) or "no material change"
