"""Look-through SOTP for conglomerate holding companies.

CITIC, CK Hutchison and Swire Pacific route to `Financials/Holding Company`,
whose anchor `SOTP / NAV` carries 0.70 weight and is `implementable: False` --
so 70% of the valuation was a proxy. Bottom-up segment modelling cannot fix
that: their filings publish segment revenue and profit but no segment BALANCE
SHEET, so there is no basis for a per-division equity bridge.

What practitioners do instead, and what this implements:

  * every LISTED stake is marked at MARKET -- shares x price x ownership,
    never balance-sheet carrying value, which for a long-held stake understates
    by an order of magnitude;
  * unlisted operating divisions are valued on peer EV/EBITDA;
  * the parts are summed and a HOLDING-COMPANY DISCOUNT is applied once, at
    the total, never smeared into the individual multiples where it would be
    invisible.

Missing ownership percentages are refused, not guessed. A wrong stake on a
listed subsidiary moves the answer further than any multiple choice, so a
division whose `stake_pct` is unsourced is skipped and the result is marked
incomplete.

Behind FEATURE_RESOURCE_HOLDCO_MAP_V2, default off.
"""
from __future__ import annotations

import json
import os
from pathlib import Path
from typing import Any, Optional

_PATH = Path(__file__).resolve().parents[2] / "data" / "holdco_sotp_templates.json"
_CACHE: Optional[dict] = None

FLAG = "FEATURE_RESOURCE_HOLDCO_MAP_V2"


#: Bases that produce an EQUITY value (debt already inside it), so they never
#: call for consolidated net debt to be deducted.
EQUITY_BASES = frozenset({"market_stake", "pe_range", "fixed_value", "nil"})


def enabled() -> bool:
    return os.getenv(FLAG, "").strip().lower() in ("1", "true", "yes", "on")


#: Comma-separated canonical tickers the look-through may value live. Unset
#: means every holdco with a template. Set on 2026-09-15 to the four names whose
#: parent-debt NAV sat within 30% of price (Jardine C&C, Kingboard, ThaiBev,
#: Wilmar); PCRD, GenScript, SingPost and Olam stay off until their templates
#: are reviewed, and CITIC / Swire until their division EBITDA completes.
TICKERS_ENV = "FEATURE_RESOURCE_HOLDCO_TICKERS"


def enabled_for(ticker: str) -> bool:
    """The flag is on AND, when an allowlist is set, this ticker is on it.

    A template marked `"stage": "staging"` is never live, allowlist or not:
    an unset allowlist means every template, so the hold has to live on the
    template itself (Baidu, pending the Kunlunxin filing)."""
    if not enabled() or is_staging(ticker):
        return False
    raw = os.getenv(TICKERS_ENV, "").strip()
    if not raw:
        return True
    from src.tools.ticker_canonical import canonical_ticker
    allowed = {canonical_ticker(t.strip()) for t in raw.split(",") if t.strip()}
    return canonical_ticker(ticker or "") in allowed


def is_staging(ticker: str) -> bool:
    """True for a template held in staging / internal research only."""
    return ((template_for(ticker) or {}).get("stage") or "").lower() == "staging"


def _load() -> dict:
    global _CACHE
    if _CACHE is None:
        try:
            _CACHE = json.loads(_PATH.read_text(encoding="utf-8"))
        except Exception:                                  # noqa: BLE001
            _CACHE = {"templates": {}}
    return _CACHE


def template_for(ticker: str) -> Optional[dict]:
    """The look-through template for a holdco, or None.

    A dual-listed company has ONE template under its company key (the ADR):
    09888.HK resolves to BIDU. The template values the company; each listing
    then converts to its own currency and divides by its own share count, so
    the HK line and the ADR evaluate identical SOTP maths (ADS ratio parity
    falls out of the share counts)."""
    from src.tools.ticker_canonical import canonical_ticker
    templates = _load().get("templates") or {}
    # Owner, 2026-12-02: the latest ACCEPTED database version (src/data/holdco_template_store.py) supersedes the repo
    # file's entry. HOLDCO_TEMPLATE_OVERLAY=off reads the file only (golden replay, the test suite).
    try:
        from src.data import holdco_template_store as _store
        _ov = _store.accepted_overlays()
        if _ov:
            templates = {**templates, **_ov}
    except Exception:                                      # noqa: BLE001
        pass
    hit = templates.get(canonical_ticker(ticker))
    if hit is None:
        try:
            from src.data.dual_listings import company_key
            hit = templates.get(company_key(ticker))
        except Exception:                                  # noqa: BLE001
            hit = None
    return hit


#: Listing suffix -> the currency that listing's market cap is quoted in.
#: A look-through sums parts from several exchanges, so every part has to be
#: converted before it is added. Jardine Cycle & Carriage reports in SGD while
#: Astra is quoted in IDR at ~190 TRILLION rupiah -- added unconverted, that
#: one line would be the entire valuation.
_SUFFIX_CCY = {".HK": "HKD", ".SI": "SGD", ".JK": "IDR", ".SS": "CNY",
               ".SZ": "CNY", ".TW": "TWD", ".T": "JPY", ".L": "GBP",
               ".AX": "AUD", ".KS": "KRW", ".KQ": "KRW", ".NS": "INR", ".BO": "INR",
               ".BK": "THB", ".PS": "PHP"}


def currency_of(listed: str) -> str:
    for suf, ccy in _SUFFIX_CCY.items():
        if (listed or "").upper().endswith(suf):
            return ccy
    return "USD"


def _market_value(listed: str, end_date: str) -> Optional[float]:
    """Market capitalisation of a listed subsidiary, in its own currency."""
    try:
        from src.tools.api import get_market_cap
        from src.tools.fmp_transcripts import to_fmp_symbol
        return get_market_cap(to_fmp_symbol(listed), end_date)
    except Exception:                                      # noqa: BLE001
        return None


#: Owner, 2026-12-02 (Korean holdcos): a stake recorded as the SHARE COUNT a filing reports (`shares_held`, DART
#: 타법인출자현황) is priced as shares x the line's last close, not as a percentage of a market cap. FMP's Korean
#: marketCap is not one basis -- Samsung's is common price x common+preferred, LG Chem's is the common only -- so a
#: percentage times that figure moves with whichever basis FMP chose, while the filed share count does not.
#: The price read is a network call, so it has a kill switch, pinned off in golden replay.
SHARES_PRICING_ENV = "HOLDCO_SHARES_HELD_PRICING"


def shares_pricing_enabled() -> bool:
    return os.getenv(SHARES_PRICING_ENV, "on").strip().lower() not in ("0", "false", "no", "off")


def _share_price(listed: str, end_date: str) -> Optional[float]:
    """The listing's last close on or before `end_date` (14-day lookback), in its own currency, or None."""
    if not shares_pricing_enabled() or not listed:
        return None
    try:
        from datetime import date, timedelta
        from src.tools.api import get_prices
        from src.tools.fmp_transcripts import to_fmp_symbol
        end = date.fromisoformat(str(end_date)[:10])
        rows = get_prices(to_fmp_symbol(listed), (end - timedelta(days=14)).isoformat(), end.isoformat()) or []
        rows = [r for r in rows if isinstance(getattr(r, "close", None), (int, float)) and r.close > 0
                and str(getattr(r, "time", ""))[:10] <= end.isoformat()]
        if not rows:
            return None
        return float(max(rows, key=lambda r: str(r.time)).close)
    except Exception:                                      # noqa: BLE001
        return None


def _fx(from_ccy: str, to_ccy: str) -> Optional[float]:
    """Rate from_ccy -> to_ccy, or None when it cannot be resolved.

    None is a refusal, never a 1.0: the caller excludes the part. A pair that
    resolved only from the static fallback table is recorded in
    _FX_FALLBACK_SEEN so the result can say its conversion is not live.
    """
    if not from_ccy or not to_ccy or from_ccy == to_ccy:
        return 1.0
    try:
        from src.tools.api import fx_rate_source, get_fx_rate
        rate = get_fx_rate(from_ccy, to_ccy)
        if not isinstance(rate, (int, float)) or rate <= 0:
            return None
        if fx_rate_source(from_ccy, to_ccy) == "fallback":
            _FX_FALLBACK_SEEN.add(f"{from_ccy.upper()}->{to_ccy.upper()}")
        return float(rate)
    except Exception:                                      # noqa: BLE001
        return None


#: Pairs converted at a static fallback rate during the current look-through.
_FX_FALLBACK_SEEN: set[str] = set()


def _ebitda_of(ticker: str, end_date: str) -> Optional[tuple[float, str]]:
    """(EBITDA, currency) for a ticker, or None."""
    try:
        from src.tools.api import search_line_items
        rows = search_line_items(ticker, ["ebitda"], end_date, limit=1)
        if not rows:
            return None
        v = getattr(rows[0], "ebitda", None)
        c = getattr(rows[0], "currency", None) or "USD"
        return (float(v), c) if isinstance(v, (int, float)) and v else None
    except Exception:                                      # noqa: BLE001
        return None


def _net_debt_of(ticker: str, end_date: str) -> Optional[tuple[float, str]]:
    """(total debt - cash, currency) for a ticker, or None."""
    try:
        from src.tools.api import search_line_items
        rows = search_line_items(ticker, ["total_debt", "cash_and_equivalents"], end_date, limit=1)
        if not rows:
            return None
        debt = getattr(rows[0], "total_debt", None)
        cash = getattr(rows[0], "cash_and_equivalents", None)
        if not isinstance(debt, (int, float)) or not isinstance(cash, (int, float)):
            return None
        return float(debt) - float(cash), getattr(rows[0], "currency", None) or "USD"
    except Exception:                                      # noqa: BLE001
        return None


def listed_minority_at_market(ticker: str, end_date: str, to_ccy: str) -> Optional[dict]:
    """Owner, 2026-10-04 (decision D3): the outside holders' share of majority-owned LISTED
    subsidiaries at market value, in `to_ccy`; None when the name has no such stake on record.

    Sources: the owner-set `listed_subsidiaries` registry in valuation_constants.json, then the holdco
    template's market_stake divisions (stake >= 50%). Book minority interest prices a listed
    subsidiary at its accounting equity (JD Logistics and JD Health carry RMB63bn of minorities on
    JD's balance sheet); the claim the market prices is the minority's share of the subsidiary's
    market capitalisation. A stake whose market value or FX cannot be fetched voids the figure:
    a partial sum would understate the claim.
    """
    stakes: list[tuple[str, float]] = []
    _held_by: dict[str, float] = {}
    try:
        from src.data import valuation_constants as _vc
        for e in (((_vc.load().get("listed_subsidiaries") or {}).get("entries") or {}).get(ticker.upper()) or []):
            if str(e.get("status") or "").upper() != "ACCEPTED":   # owner-set: a PROPOSED stake prices nothing
                continue
            # Owner, 2026-10-07 (IHH review): a subsidiary consolidated on de facto control below 50% (IHH holds
            # 31% of Fortis and 33% of Parkway Life REIT, both consolidated) carries an owner-set
            # `consolidated: true` -- its outside holders' claim sits in the consolidated figures all the same.
            _st = e.get("stake_pct")
            _lo = 0.0 if e.get("consolidated") is True else 0.5
            if e.get("listed") and isinstance(_st, (int, float)) and 0.0 < float(_st) < 1.0 and float(_st) >= _lo:
                stakes.append((str(e["listed"]), float(_st)))
    except Exception:                                      # noqa: BLE001
        pass
    if not stakes:
        tpl = template_for(ticker) or {}
        for d in tpl.get("divisions") or []:
            st = d.get("stake_pct")
            if d.get("basis") == "market_stake" and d.get("listed") and isinstance(st, (int, float)) and 0.5 <= st < 1.0:
                stakes.append((str(d["listed"]), float(st)))
                if isinstance(d.get("shares_held"), (int, float)) and d["shares_held"] > 0:
                    _held_by[str(d["listed"])] = float(d["shares_held"])
    if not stakes:
        return None
    total, parts = 0.0, []
    for listed, stake in stakes:
        if listed in _held_by:
            # A filed share count: the subsidiary's value on the same basis the look-through prices it.
            _px = _share_price(listed, end_date)
            mv = (_held_by[listed] * _px / stake) if _px else None
        else:
            mv = _market_value(listed, end_date)
        rate = _fx(currency_of(listed), to_ccy)
        if mv is None or rate is None:
            return None
        claim = (1.0 - stake) * float(mv) * rate
        total += claim
        parts.append({"listed": listed, "stake_pct": stake, "market_cap": float(mv), "fx": rate, "minority_claim": claim})
    return {"value": total, "parts": parts, "currency": to_ccy}


def parent_net_debt(ticker: str, end_date: str, consolidated_net_debt: Optional[float],
                    to_ccy: str, *, template: Optional[dict] = None) -> Optional[float]:
    """Consolidated net debt less the net debt of majority-owned LISTED stakes.

    `template` values a candidate template (the steward's holdco refresh, before -> after) instead of the live one.

    Consolidated accounts carry 100% of a majority-owned subsidiary's
    borrowings, but the look-through marks that stake at MARKET, where its own
    debt is already netted inside the market cap. Subtracting consolidated net
    debt therefore counted it twice: Jardine C&C's NAV came out at 49% below
    price with Astra's borrowings taken off an Astra stake valued at market.
    The whole subsidiary figure is removed, not the parent's share, because the
    consolidated number holds all of it (the same rule as residual_ebitda).

    Minority stakes are equity-accounted -- their debt was never consolidated
    -- so nothing is removed for them. Returns None when any majority stake's
    net debt cannot be fetched or converted: an unverifiable subtraction is
    refused, and the caller declines the look-through rather than guess.
    `consolidated_net_debt` is already in `to_ccy` (the engine's FX block).
    """
    tpl = template if template is not None else template_for(ticker)
    if not tpl:
        return None
    # A template may state its own dated parent-level net debt when the feed's
    # balance sheet lags a transaction that changed it: Olam's FMP figure
    # (S$13.83bn) predates the US$1.88bn Olam Agri Tranche 1 proceeds (net
    # debt S$8,880.6m at 30 Jun 2026); SingPost's predates the Australia sale.
    override = tpl.get("net_debt_override")
    if isinstance(override, dict) and isinstance(override.get("value"), (int, float)):
        scale = override.get("units_multiplier")
        scale = float(scale) if isinstance(scale, (int, float)) and scale > 0 else 1.0
        rate = _fx((override.get("currency") or tpl.get("currency") or to_ccy).upper(), to_ccy)
        return None if rate is None else float(override["value"]) * scale * rate
    if not isinstance(consolidated_net_debt, (int, float)):
        return None
    consolidated = float(consolidated_net_debt)
    removed = 0.0
    for d in tpl.get("divisions") or []:
        stake = d.get("stake_pct")
        if d.get("basis") != "market_stake" or stake is None or stake < 0.5:
            continue
        sub = _net_debt_of(d.get("listed") or "", end_date)
        if sub is None:
            return None
        rate = _fx(sub[1], to_ccy)
        if rate is None:
            return None
        removed += sub[0] * rate
    # Removing more than the consolidated figure is not a parent with net
    # cash, it is a subsidiary whose "debt" is not corporate leverage: CITIC
    # Bank's borrowings turned CITIC's HKD 1,989bn consolidated net debt into
    # HKD -1,142bn. A bank's funding is its business, so the subtraction is
    # refused rather than published.
    if consolidated > 0 and removed > consolidated:
        return None
    return consolidated - removed


def residual_ebitda(ticker: str, end_date: str, to_ccy: str) -> Optional[float]:
    """Group EBITDA less the EBITDA of the subsidiaries it CONSOLIDATES.

    Consolidated accounts carry 100% of a majority-owned subsidiary's EBITDA
    (the part that is not the parent's appears as minority interest, not as a
    smaller EBITDA), so the whole of it is removed -- not the parent's share.
    What remains is the operating earnings of everything the template values
    on a multiple rather than at market.

    Deliberately narrow: it is only returned when the template has exactly ONE
    division awaiting EBITDA. With two or more, a single residual pool cannot
    be split between them without inventing the split, and CK Hutchison's
    divisions carry multiples from 4.5x to 10x -- the allocation would drive
    the answer. Those stay declined.
    """
    tpl = template_for(ticker)
    if not tpl:
        return None
    divs = tpl.get("divisions") or []
    _SELF_VALUING = {"market_stake", "transaction_anchor", "cap_rate",
                     "ev_ebit_range", "nil", "pe_range", "fixed_value", "revenue_multiple"}
    pending = [d for d in divs if d.get("basis") not in _SELF_VALUING]
    if len(pending) != 1:
        return None
    grp = _ebitda_of(ticker, end_date)
    if not grp:
        return None
    total, gccy = grp
    for d in divs:
        if d.get("basis") != "market_stake":
            continue
        stake = d.get("stake_pct")
        if stake is None or stake < 0.5:
            continue                      # associate: equity-accounted, not in EBITDA
        sub = _ebitda_of(d.get("listed") or "", end_date)
        if not sub:
            return None                   # cannot verify the subtraction -- refuse
        rate = _fx(sub[1], gccy)
        if rate is None:
            return None
        total -= sub[0] * rate
    if total <= 0:
        return None                       # nothing left to value
    # No guard on "nothing was removed": when every listed stake is an
    # associate the group EBITDA IS the unlisted operations, and refusing
    # there would decline a holdco the look-through can value exactly. A
    # subsidiary whose EBITDA could not be fetched already returned above.
    rate = _fx(gccy, to_ccy)
    if rate is None:
        return None
    return total * rate


def _stated_division_value(div: dict, to_ccy: str
                          ) -> Optional[tuple[float, dict]]:
    """Value a division from a figure recorded in the template.

    Four bases, each answering a question a multiple cannot:

      transaction_anchor  a real transaction priced the division -- SALIC paid
                          US$1.24bn for 35.4% of Olam Agri, marking it at
                          ~US$3.5bn. A completed deal outranks a comp set.
      cap_rate            an income-producing property is worth its net income
                          over a yield, not a multiple of it. SingPost Centre
                          at S$42.1m and 4.0-4.5% is S$0.94-1.05bn.
      ev_ebit_range       a stated segment EBIT against a peer EV/EBIT band.
      nil                 an explicit, reasoned zero -- NOT the same as a
                          missing division. A stub being wound down is worth
                          about nothing and saying so is a judgement; failing
                          to value it is an omission. The distinction matters
                          because one is a number and the other is a gap.

    Returns (value in `to_ccy`, detail) or None when the inputs are unusable.
    """
    basis = div.get("basis")
    src_ccy = (div.get("currency") or to_ccy or "USD").upper()
    rate = _fx(src_ccy, to_ccy)
    if rate is None:
        return None
    # Segment tables are published in MILLIONS and market caps and net debt
    # are absolute, so a template that records "785.4" against a net debt of
    # 13,831,993,000 subtracts thirteen billion from twelve thousand. The
    # scale is declared per division rather than inferred, because inferring
    # it from magnitude is exactly how that error survives.
    scale = div.get("units_multiplier")
    scale = float(scale) if isinstance(scale, (int, float)) and scale > 0 else 1.0
    rate = rate * scale

    if basis == "nil":
        return 0.0, {"rationale": div.get("source") or "explicit zero"}

    if basis == "fixed_value":
        # A dated, sourced amount: a monetisation pathway after a haircut
        # (Keppel's legacy rigs), or a claim ahead of ordinary shareholders
        # (perpetual securities) recorded as a negative with negative_ok.
        amount_ = div.get("amount")
        if not isinstance(amount_, (int, float)):
            return None
        if amount_ < 0 and not div.get("negative_ok"):
            return None
        return float(amount_) * rate, {"amount": float(amount_), "currency": src_ccy}

    if basis == "revenue_multiple":
        # ENTERPRISE value on revenue x EV/Sales band -- for growth units
        # valued on sales (Baidu AI Cloud at 4.6-5x). Not an equity basis:
        # a template using it takes a parent-level net debt figure.
        revenue = div.get("revenue")
        lo, hi = (div.get("multiple_range") or [None, None])
        if not isinstance(revenue, (int, float)) or revenue <= 0 or lo is None or hi is None:
            return None
        return revenue * (lo + hi) / 2.0 * rate, {
            "revenue": revenue, "multiple_range": [lo, hi], "currency": src_ccy,
            "value_low": revenue * lo * rate, "value_high": revenue * hi * rate}

    if basis == "pe_range":
        # EQUITY value: segment net profit x P/E. The segment's own project
        # and operating-company debt is already inside that profit (its
        # interest is deducted), which is how Keppel's and Sembcorp's brokers
        # value them -- so group net debt must not be taken off again.
        profit = div.get("net_profit")
        lo, hi = (div.get("multiple_range") or [None, None])
        if not isinstance(profit, (int, float)) or lo is None or hi is None:
            return None
        if profit <= 0 and not div.get("negative_ok"):
            return None
        return profit * (lo + hi) / 2.0 * rate, {
            "net_profit": profit, "multiple_range": [lo, hi], "currency": src_ccy,
            "equity_value": True,
            "value_low": profit * lo * rate, "value_high": profit * hi * rate}

    if basis == "transaction_anchor":
        ev = div.get("enterprise_value")
        if not isinstance(ev, (int, float)) or ev <= 0:
            return None
        return float(ev) * rate, {"enterprise_value": float(ev),
                                  "currency": src_ccy}

    earnings = div.get("ebit")
    if not isinstance(earnings, (int, float)):
        return None

    if basis == "cap_rate":
        lo, hi = (div.get("cap_rate_range") or [None, None])
        if not lo or not hi or lo <= 0 or hi <= 0:
            return None
        # A LOWER cap rate is a HIGHER value, so the midpoint is taken on the
        # rate and not on the two values it implies.
        mid = (lo + hi) / 2.0
        if earnings <= 0:
            return None
        return (earnings / mid) * rate, {
            "ebit": earnings, "cap_rate_range": [lo, hi], "currency": src_ccy,
            "value_low": (earnings / hi) * rate,
            "value_high": (earnings / lo) * rate}

    # ev_ebit_range
    lo, hi = (div.get("multiple_range") or [None, None])
    if lo is None or hi is None:
        return None
    if earnings <= 0:
        # A negative EBIT times a positive multiple is a negative value, which
        # is right for a central-cost line and wrong for an operating stub.
        # Only `negative_ok` divisions are allowed to subtract.
        if not div.get("negative_ok"):
            return None
    mid = earnings * (lo + hi) / 2.0
    return mid * rate, {"ebit": earnings, "multiple_range": [lo, hi],
                        "currency": src_ccy,
                        "value_low": earnings * lo * rate,
                        "value_high": earnings * hi * rate}


def _apply_toggles(tpl: dict, overrides: Optional[dict]) -> tuple[list[dict], dict]:
    """Divisions with any switched-on scenario toggle applied, and the toggles.

    A toggle is declared on the template (`scenario_toggles`, all defaulting to
    False) and a division opts in with `toggle` + `toggle_override`. Only an
    explicit True from the caller or the template switches it on -- so a
    speculative case (Kunlunxin at a US$50bn unfiled IPO target, +US$79/ADS
    on Baidu) can be stress-tested but never becomes the baseline by default."""
    toggles = {k: bool(v) for k, v in (tpl.get("scenario_toggles") or {}).items()}
    for k, v in (overrides or {}).items():
        if k in toggles:
            toggles[k] = bool(v)
    divisions = []
    for div in tpl.get("divisions") or []:
        name = div.get("toggle")
        if name and toggles.get(name) and isinstance(div.get("toggle_override"), dict):
            div = {**div, **div["toggle_override"], "scenario": name}
        divisions.append(div)
    return divisions, toggles


def look_through_value(ticker: str, end_date: str, *,
                       ebitda_by_division: Optional[dict] = None,
                       discount: Optional[float] = None,
                       net_debt: Optional[float] = None,
                       scenario_toggles: Optional[dict] = None,
                       template: Optional[dict] = None) -> Optional[dict]:
    """Sum the parts and apply the holding-company discount. `template` values a candidate template instead of the
    live one (the steward's holdco refresh compares before and after on the same prices).

    Discounts compose in one direction only: a division's own `discount_pct`
    is applied to that part, and the template's `holdco_discount` is applied
    once to the total afterwards. A name discounted at the stake therefore
    carries a group discount of zero -- otherwise the same haircut would be
    taken twice and nobody reading the output could tell.

    `ebitda_by_division` supplies EBITDA for the unlisted operating divisions;
    divisions without it are skipped and reported, never assumed to be zero --
    a missing division silently valued at nil is the failure mode that makes a
    SOTP look conservative while being wrong.
    """
    tpl = template if template is not None else template_for(ticker)
    if not tpl:
        return None
    _FX_FALLBACK_SEEN.clear()
    ebitda_by_division = ebitda_by_division or {}
    ccy = tpl.get("currency") or currency_of(ticker)
    divisions, toggles = _apply_toggles(tpl, scenario_toggles)

    parts, skipped = [], []
    for div in divisions:
        name, basis = div.get("name"), div.get("basis")
        if basis == "market_stake":
            stake = div.get("stake_pct")
            if stake is None:
                skipped.append({"division": name,
                                "reason": "ownership percentage not sourced"})
                continue
            listed = div.get("listed") or ""
            _held = div.get("shares_held")
            _px = None
            if isinstance(_held, (int, float)) and _held > 0:
                # A filed share count: shares x last close. `stake_pct` stays as the filed ratio for the
                # report, but the value never depends on which share basis the feed's market cap used.
                _px = _share_price(listed, end_date)
                if not _px:
                    skipped.append({"division": name,
                                    "reason": f"no share price for {listed}"})
                    continue
                stake_value = float(_held) * _px
            else:
                mcap = _market_value(listed, end_date)
                if not mcap:
                    skipped.append({"division": name,
                                    "reason": f"no market cap for {listed}"})
                    continue
                stake_value = float(mcap) * float(stake)
            src_ccy = currency_of(listed)
            rate = _fx(src_ccy, ccy)
            if rate is None:
                skipped.append({"division": name,
                                "reason": f"no {src_ccy}->{ccy} exchange rate -- division excluded"})
                continue
            # A discount can belong to a SINGLE STAKE rather than to the
            # group. Kingboard's haircut is on the Laminates holding, because
            # it monetises tranches through placements at 9-12% below last
            # close, which caps how far the holdco gap can narrow; GenScript's
            # is on the Legend mark, for Nasdaq biotech beta and the Carvykti
            # execution overhang. Neither is a statement about the parent's
            # other businesses, and applying it at group level would say it
            # was.
            _d = div.get("discount_pct")
            _d = float(_d) if isinstance(_d, (int, float)) else 0.0
            parts.append({"division": name, "basis": "market_stake",
                          "listed": listed, "stake_pct": stake,
                          "currency": src_ccy, "fx_to_reporting": rate,
                          "discount_pct": _d,
                          **({"shares_held": float(_held), "share_price": _px} if _px else {}),
                          "gross_value": stake_value * rate,
                          "value": stake_value * rate * (1.0 - _d)})
            continue
        # ── bases that carry their own figure ────────────────────────────
        # SGX publishes no machine-readable segment note, so for Olam and
        # SingPost the segment economics are recorded in the template with the
        # fiscal year and currency they were reported in. That makes them
        # STALE-ABLE in a way a parsed figure is not, which is why every such
        # division states its own `fiscal_year` and the result reports it.
        if basis in ("transaction_anchor", "cap_rate", "ev_ebit_range", "nil", "pe_range", "fixed_value",
                     "revenue_multiple"):
            _r = _stated_division_value(div, ccy)
            if _r is None:
                _src = (div.get("currency") or ccy or "USD").upper()
                if _fx(_src, ccy) is None:
                    # Excluded, not converted at 1.0: a PHP figure read as SGD is 60x too big.
                    skipped.append({"division": name,
                                    "reason": f"no {_src}->{ccy} exchange rate -- division excluded"})
                else:
                    skipped.append({"division": name,
                                    "reason": f"{basis}: figure missing or unusable"})
                continue
            _val, _detail = _r
            _d = div.get("discount_pct")
            _d = float(_d) if isinstance(_d, (int, float)) else 0.0
            parts.append({"division": name, "basis": basis,
                          "discount_pct": _d,
                          "gross_value": _val,
                          "value": _val * (1.0 - _d),
                          "fiscal_year": div.get("fiscal_year"),
                          **({"scenario": div["scenario"]} if div.get("scenario") else {}),
                          **_detail})
            continue

        ebitda = ebitda_by_division.get(name)
        if ebitda is None:
            ebitda = residual_ebitda(ticker, end_date, ccy)
        if ebitda is None:
            skipped.append({"division": name, "reason": "no EBITDA supplied"})
            continue
        lo, hi = (div.get("multiple_range") or [None, None])
        if lo is None:
            skipped.append({"division": name, "reason": "no multiple range"})
            continue
        _d = div.get("discount_pct")
        _d = float(_d) if isinstance(_d, (int, float)) else 0.0
        _mid = ebitda * (lo + hi) / 2.0
        parts.append({"division": name, "basis": basis,
                      "multiple_range": [lo, hi], "ebitda": ebitda,
                      "discount_pct": _d,
                      "value_low": ebitda * lo * (1.0 - _d),
                      "value_high": ebitda * hi * (1.0 - _d),
                      "gross_value": _mid,
                      "value": _mid * (1.0 - _d)})

    if not parts:
        return None
    gross = sum(p["value"] for p in parts)
    d_lo, d_hi = tpl.get("holdco_discount") or [0.0, 0.0]
    disc = discount if discount is not None else (d_lo + d_hi) / 2.0
    # Only PARENT-level net debt belongs here. A listed stake marked at market
    # has already netted that subsidiary's own borrowings inside its market
    # capitalisation, so subtracting consolidated net debt would count the
    # subsidiaries' debt twice. For a holdco that equity-accounts its stakes
    # the consolidated figure IS parent-level; where it is not, the caller
    # passes None and the bridge is stated without it.
    nd = float(net_debt) if isinstance(net_debt, (int, float)) else 0.0
    nav_pre_discount = gross - nd
    return {
        "ticker": ticker,
        "name": tpl.get("name"),
        "parts": parts,
        "skipped": skipped,
        "reporting_currency": ccy,
        "gross_asset_value": gross,
        "parent_net_debt": nd,
        "holdco_discount": disc,
        "holdco_discount_range": [d_lo, d_hi],
        "net_asset_value": nav_pre_discount * (1.0 - disc),
        "scenario_toggles": toggles,
        # A SOTP missing a division is not conservative, it is wrong. The
        # consumer must be able to see that before using the number.
        "complete": not skipped,
        # Conversions that used the static fallback table (live FX unavailable).
        "fx_fallback_pairs": sorted(_FX_FALLBACK_SEEN),
    }


def value_per_share(ticker: str, end_date: str, shares: float, *,
                    to_currency: Optional[str] = None,
                    ebitda_by_division: Optional[dict] = None,
                    net_debt: Optional[float] = None,
                    scenario_toggles: Optional[dict] = None,
                    detail: Optional[dict] = None,
                    template: Optional[dict] = None) -> Optional[float]:
    """Look-through NAV per share, or None when the SOTP does not complete.

    A partial look-through is NOT returned. Skipping a division does not make
    the answer conservative, it makes it wrong -- and this value is the 0.70
    anchor of the Holding Company profile, so a silently-short NAV would drag
    the whole valuation down while looking like a considered number. When a
    division cannot be valued the method returns None, the blender drops it
    and renormalises, and `decline_reason` says exactly what is missing.
    """
    tpl = (template if template is not None else template_for(ticker)) or {}
    # 2026-12-09 (Hanwha 000880.KS): a template may carry the FILED share count its discount was measured on. FMP's
    # shares-float gave Hanwha's first preferred line 153m shares (6.5tn at its price, above the issuer's market cap),
    # so the issuer count read 220m against DART's 88.8m and the look-through per share came out 60% low. A discount
    # measured on one count and applied on another is not the same number.
    _so = tpl.get("shares_override") if isinstance(tpl.get("shares_override"), dict) else None
    shares_source = None
    if _so and isinstance(_so.get("value"), (int, float)) and _so["value"] > 0:
        shares_source = {"replaced": shares, **_so}
        shares = float(_so["value"])
    if not shares or shares <= 0:
        return None
    # `net_debt` comes in `to_currency` (the listing's), but the parts sum in
    # the TEMPLATE currency. They only differ for a dual-listed company on one
    # template -- 09888.HK trades in HKD against Baidu's USD template -- where
    # subtracting HKD from USD overstated the HK line's NAV 3.6x.
    rep_ccy = (tpl.get("currency") or currency_of(ticker)).upper()
    if isinstance(net_debt, (int, float)) and to_currency and to_currency.upper() != rep_ccy:
        _nd_rate = _fx(to_currency.upper(), rep_ccy)
        if _nd_rate is None:
            return None
        net_debt = net_debt * _nd_rate
    res = look_through_value(ticker, end_date,
                             ebitda_by_division=ebitda_by_division,
                             net_debt=net_debt,
                             scenario_toggles=scenario_toggles,
                             template=template)
    if not res or not res.get("complete"):
        return None
    nav = res.get("net_asset_value")
    if not isinstance(nav, (int, float)) or nav <= 0:
        return None
    rate = 1.0
    if to_currency:
        rate = _fx(res.get("reporting_currency") or "", to_currency)
        if rate is None:
            return None
        nav = nav * rate
    if detail is not None:
        # The table behind the number, for the leg trace and the report (owner, 2026-10-03: every
        # SOTP leg shows its parts in one format).
        detail.update(res)
        detail["fx_to_listing"] = rate
        detail["listing_currency"] = (to_currency or res.get("reporting_currency") or "").upper()
        detail["shares"] = shares
        detail["per_share"] = nav / shares
        if shares_source:
            detail["shares_source"] = shares_source
    return nav / shares


def decline_reason(ticker: str, end_date: str, *,
                   ebitda_by_division: Optional[dict] = None) -> Optional[str]:
    """Why the look-through cannot be used for this ticker, or None if it can.

    Stated per division so the gap is actionable -- a missing ownership
    percentage is a question for a filing, a missing division EBITDA is a
    question for the segment note, and they are not the same problem.
    """
    if not template_for(ticker):
        return "no look-through template"
    res = look_through_value(ticker, end_date,
                             ebitda_by_division=ebitda_by_division)
    if not res:
        return "no division could be valued"
    if res.get("complete"):
        return None
    return "; ".join(f"{s['division']}: {s['reason']}"
                     for s in (res.get("skipped") or []))


def can_value(ticker: str, end_date: str, *,
              ebitda_by_division: Optional[dict] = None) -> bool:
    """True when a COMPLETE look-through exists for this ticker."""
    return decline_reason(
        ticker, end_date, ebitda_by_division=ebitda_by_division) is None
