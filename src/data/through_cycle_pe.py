"""Through-cycle P/E for the memory profiles (owner decision D-new-5, approved 2026-12-01).

The memory profiles' `P/E (norm)` leg multiplies the subject's normalised EPS by a peer P/E. That peer P/E used to be
price / current (or forward) EPS: at the top of the memory cycle 2-6x forward, 4-9x trailing, applied to a
mid-cycle EPS -- a basis mismatch (SK hynix's leg priced ~179k against a 1.26m spot; Kioxia's ¥110 against ¥7,410
on its own EV/EBITDA (norm)).

Here both sides are on ONE definition:

    cycle-average EPS  = mean of the reported diluted EPS over the last WINDOW_YEARS fiscal years on file
                         (basic EPS where diluted is missing), restated into the listing currency at today's rate
    through-cycle P/E  = current price / cycle-average EPS                              (each basket member)
    basket multiple    = median over the members, the valued company excluded
    the leg            = the subject's own cycle-average EPS x the basket multiple

Window: ten fiscal years. The DRAM/NAND cycle in the members' own statements runs about four years peak to peak
(Micron EBIT margin peaks FY2014-15, FY2018, FY2022, FY2026; SK hynix 2014, 2018, 2021, 2025; troughs 2012, 2016,
2019, 2023), so ten years spans two and a half cycles and, for the December filers, three troughs and three peaks.
Eight years would start and end on a peak (2018 and 2025 for SK hynix) and over-weight the up-cycle.

A member needs at least MIN_YEARS of the window with a reported EPS (a year with no diluted share count -- a pre-listing
carve-out year -- carries no per-share figure), and a positive average; otherwise it is excluded and named with the
reason. Kioxia's FMP history (Toshiba Memory carve-out and the Bain LBO years) has seven such years in the window.

Kill switch: MEMORY_TC_PE=off restores the trailing peer P/E on the leg.
"""
from __future__ import annotations

import os
import statistics
from typing import Callable, Optional

WINDOW_YEARS = 10
MIN_YEARS = 8
#: the profiles whose `P/E (norm)` leg prices on the through-cycle P/E
PROFILES: frozenset[str] = frozenset({"Memory / DRAM-NAND", "Memory-led Tech Conglomerate (SOTP)"})
#: cross-market baskets whose members carry a through-cycle reading in the comps store (the memory basket, and the
#: Korean Tech Hardware basket Samsung's group P/E blends with it: regional_comps.TICKER_BASKET_BLENDS)
BASKETS: tuple[str, ...] = ("Memory / DRAM-NAND", "Korean Tech Hardware")
FIELD = "pe_tc"


def enabled() -> bool:
    """MEMORY_TC_PE=off (or 0/false/no) restores the trailing peer P/E on the memory `P/E (norm)` leg."""
    return os.environ.get("MEMORY_TC_PE", "on").strip().lower() not in ("0", "false", "no", "off")


def _f(v) -> Optional[float]:
    try:
        f = float(v) if v is not None else None
    except (TypeError, ValueError):
        return None
    return f if f is not None and f == f else None


def statement_rows(raw) -> list[dict]:
    """FMP annual income statements -> [{fiscal_year, period, eps, eps_diluted, shares_diluted, net_income,
    reported_currency}], oldest first."""
    out = []
    for r in raw if isinstance(raw, list) else []:
        if not isinstance(r, dict):
            continue
        out.append({"fiscal_year": str(r.get("fiscalYear") or str(r.get("date") or "")[:4]),
                    "period": str(r.get("date") or ""),
                    "eps": _f(r.get("eps")), "eps_diluted": _f(r.get("epsDiluted") or r.get("epsdiluted")),
                    "shares_diluted": _f(r.get("weightedAverageShsOutDil")),
                    "net_income": _f(r.get("netIncome")),
                    "reported_currency": r.get("reportedCurrency")})
    return sorted(out, key=lambda x: x["period"])


def cycle_average_eps(rows: list, *, listing_ccy: Optional[str] = None, fx: Optional[float] = None,
                      fx_lookup: Optional[Callable[[str, str], Optional[float]]] = None,
                      window: int = WINDOW_YEARS, min_years: int = MIN_YEARS) -> dict:
    """The cycle-average EPS over the last `window` fiscal years on file, in the listing currency.

    `rows` are statement_rows() (or any rows carrying fiscal_year / eps / eps_diluted / shares_diluted /
    reported_currency). `fx` converts the reporting currency into the listing currency when they differ (the
    engine passes its own rate for the subject); otherwise `fx_lookup(rep, listing)` is asked. Returns
    {ok, eps, years: [[fy, eps]], fy_first, fy_last, n, window, eps_currency, currency, fx, reason}."""
    tail = [r for r in (rows or []) if isinstance(r, dict)][-window:]
    years = []
    for r in tail:
        sh = _f(r.get("shares_diluted"))
        e = _f(r.get("eps_diluted"))
        if e is None:
            e = _f(r.get("eps"))
        if sh and sh > 0 and e is not None:
            years.append([str(r.get("fiscal_year") or str(r.get("period") or "")[:4]), e])
    rep = next((str(r.get("reported_currency")).upper() for r in reversed(tail) if r.get("reported_currency")), None)
    out = {"ok": False, "eps": None, "years": years, "n": len(years), "window": window, "min_years": min_years,
           "fy_first": years[0][0] if years else None, "fy_last": years[-1][0] if years else None,
           "eps_currency": rep, "currency": listing_ccy or rep, "fx": 1.0, "reason": None}
    if len(years) < min_years:
        out["reason"] = (f"{len(years)} of the last {window} fiscal years carry a reported EPS "
                         f"(minimum {min_years})")
        return out
    mean = statistics.mean(e for _, e in years)
    rate = 1.0
    if rep and listing_ccy and rep != str(listing_ccy).upper():
        rate = fx if (isinstance(fx, (int, float)) and fx > 0) else (fx_lookup(rep, listing_ccy) if fx_lookup else None)
        if not isinstance(rate, (int, float)) or rate <= 0:
            out["reason"] = f"no {rep}->{listing_ccy} rate to restate the EPS in the listing currency"
            return out
    out["fx"] = float(rate)
    out["eps"] = mean * float(rate)
    if out["eps"] <= 0:
        out["reason"] = "cycle-average EPS is not positive"
        return out
    out["ok"] = True
    return out


def listing_currency(symbol: str) -> Optional[str]:
    """The venue currency of a listing (USD for an unsuffixed US symbol), None when unknown."""
    try:
        from src.tools.api import _KNOWN_USD_QUOTED, _VENUE_CCY
    except Exception:                                      # noqa: BLE001
        return None
    s = str(symbol or "").upper()
    if s in _KNOWN_USD_QUOTED:
        return "USD"
    return next((c for suf, c in _VENUE_CCY.items() if s.endswith(suf)), "USD" if "." not in s else None)


def peer_reading(symbol: str, rows: list, price: Optional[float], as_of: Optional[str] = None,
                 fx_lookup: Optional[Callable[[str, str], Optional[float]]] = None,
                 listing_ccy: Optional[str] = None) -> dict:
    """One basket member's through-cycle P/E as a comps-store metric cell, with its inputs:
    {value, in_band, price, currency, eps (cycle average, listing currency), eps_currency, fx, years, n, fy_first,
    fy_last, window, as_of, excluded}. value None (in_band False) with `excluded` naming why."""
    ccy = listing_ccy or listing_currency(symbol)
    c = cycle_average_eps(rows, listing_ccy=ccy, fx_lookup=fx_lookup)
    cell = {"value": None, "in_band": False, "price": _f(price), "currency": ccy, "eps": c.get("eps"),
            "eps_currency": c.get("eps_currency"), "fx": c.get("fx"), "years": c.get("years"), "n": c.get("n"),
            "fy_first": c.get("fy_first"), "fy_last": c.get("fy_last"), "window": c.get("window"),
            "min_years": c.get("min_years"), "as_of": as_of, "excluded": None}
    if not c.get("ok"):
        cell["excluded"] = c.get("reason")
        return cell
    if not (cell["price"] and cell["price"] > 0):
        cell["excluded"] = "no price"
        return cell
    cell["value"] = round(cell["price"] / float(c["eps"]), 6)
    cell["in_band"] = True
    return cell


def fetch_statements(symbol: str, api_key: Optional[str] = None, years: int = 15) -> list[dict]:
    """Up to `years` annual income statements as statement_rows(); [] on any failure."""
    try:
        from src.tools.api import _STABLE, _fmp_get
        raw = _fmp_get(f"{_STABLE}/income-statement", {"symbol": symbol, "period": "annual", "limit": years},
                       api_key, uncap=True) or []
    except Exception:                                      # noqa: BLE001
        return []
    return statement_rows(raw)


def fetch_price(symbol: str, api_key: Optional[str] = None) -> Optional[float]:
    try:
        from src.tools.api import _STABLE, _fmp_get
        q = _fmp_get(f"{_STABLE}/quote", {"symbol": symbol}, api_key) or []
    except Exception:                                      # noqa: BLE001
        return None
    return _f(q[0].get("price")) if isinstance(q, list) and q and isinstance(q[0], dict) else None


def fetch_peer_reading(symbol: str, as_of: Optional[str] = None) -> dict:
    """Live: statements + quote -> peer_reading (the weekly XMKT refresh calls this)."""
    try:
        from src.tools.api import get_fx_rate
    except Exception:                                      # noqa: BLE001
        get_fx_rate = None
    return peer_reading(symbol, fetch_statements(symbol), fetch_price(symbol), as_of=as_of,
                        fx_lookup=(lambda a, b: get_fx_rate(a, b)) if get_fx_rate else None)


def leg_note(basket: dict, subject: dict) -> str:
    """The P/E (norm) row's disclosure: what the leg priced on, in the words every surface shows."""
    eps_span = f"cycle-average EPS FY{subject.get('fy_first')}–FY{subject.get('fy_last')}"
    parts = basket.get("blend")
    if parts:
        names = "; ".join(f"{p.get('part')} {float(p.get('weight') or 0):.0%} at {float(p.get('value') or 0):.1f}x, "
                          f"median of {', '.join(str(m) for m in p.get('members') or [])}" for p in parts)
        return f"through-cycle P/E {float(basket['value']):.1f}x (blend of {names}; {eps_span})"
    names = ", ".join(str(m.get("symbol")) for m in (basket.get("members_used") or []))
    return f"through-cycle P/E {float(basket['value']):.1f}x (median of {names}, {eps_span})"
