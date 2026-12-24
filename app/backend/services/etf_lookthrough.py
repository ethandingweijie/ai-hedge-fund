"""ETF look-through page (owner, 2026-12-09).

An ETF typed into the landing search opens this page instead of a dead end. It says what the fund is (issuer, fee,
AUM, holdings, sector and country weights), and -- for a fund in the launch scope (src/data/etf_lookthrough_universe.json)
with enough of its weight covered by current Equitable reports -- one look-through value:

    r_i      = IV_i / P_i   for a holding with a current Equitable report (base intrinsic value and the spot that
                            report priced against, both in that report's listing currency, so the ratio is unitless)
             = IV'_i / P'_i for a holding whose SAME company has a report on another listing (owner, 2026-12-09:
                            GOOG via GOOGL, BABA via 09988.HK and the reverse; src/data/dual_listings): IV' is the
                            report's IV x FX(report ccy -> holding ccy, src.tools.api.get_fx_rate_detail) x
                            report-listing shares per holding share (ADS ratio); P' is the report's spot converted
                            the same way, so r_i equals the report's own IV / spot (one basis for every row). An
                            unknown ADS ratio is never guessed: the holding stays at 1.0 and says why. A missing FX
                            rate does not block the value; the figures stay in the report's currency
             = 1.0          for every other holding (held at market price)
    w_i      = the holding's fund weight; the sum runs over the fund's whole reported holdings list
    gross    = sum(w_i * r_i) / sum(w_i) - 1
    upside   = gross - expense_ratio          (one year of the fund's fee, as a fraction)

Each holding's contribution w_i / sum(w) * (r_i - 1) is shown on its row; the rows plus the fee add up to the headline
(owner rule: no display-only valuation). The headline is published only when the covered weight
sum(w_i, covered) / sum(w_i) reaches COVERAGE_THRESHOLD; below it the page shows the holdings and coverage but no
value, and no IV-vs-price figures (they would be valuation not part of any headline).

Scope: only funds listed `scope: in` in the universe file are valued. Everything else -- bond, commodity, leveraged,
inverse, funds whose holdings are listed outside our seven markets, or simply not on the launch list -- is shown free
with its holdings and a plain sentence why there is no number. Holdings are never fabricated: a fund whose holdings
feed is empty is "holdings unavailable" (free, no number).

Signals: the latest STORED Fund Flow and Momentum readings for the fund, when it is in those screens. Nothing here
starts a screen run or a pipeline run.

Pure functions (`classify`, `look_through`, `signals_for`) take their inputs; `build_page` wires FMP (via
etf_metadata_service, cached 24 h per fund), the covered universe and the stored screens. Blocking: call it through
asyncio.to_thread.
"""
from __future__ import annotations

import json
import logging
import re
import threading
from pathlib import Path
from typing import Callable, Optional

logger = logging.getLogger(__name__)

UNIVERSE_PATH = Path(__file__).resolve().parents[3] / "src" / "data" / "etf_lookthrough_universe.json"

#: Owner, 2026-12-09: below this share of the fund's weight valued by Equitable, no headline value is shown.
COVERAGE_THRESHOLD = 0.60
#: A launch-list fund whose holdings turn out mostly listed outside our markets is treated as out of scope.
MIN_ON_MARKET_SHARE = 0.50
#: Rows returned to the page; the rest are folded into one "other holdings" row (still part of the headline).
MAX_ROWS = 100
TOP_N = 10

MARKET_LABELS = {"US": "United States", "HK": "Hong Kong", "SG": "Singapore", "CN": "China A-shares",
                 "JP": "Japan", "KR": "Korea"}

_SUFFIX_MARKET = (
    (".HK", "HK"), (".SI", "SG"), (".SS", "CN"), (".SZ", "CN"), (".T", "JP"), (".KS", "KR"), (".KQ", "KR"),
)
_US_SYMBOL = re.compile(r"^[A-Z][A-Z0-9]{0,5}([.\-][A-Z])?$")
_TICKER_OK = re.compile(r"^[A-Z0-9][A-Z0-9.\-]{0,14}$")

_LEVERAGED = re.compile(r"\b(2x|3x|-2x|-3x|ultra|ultrapro|leveraged|daily bull|bull 2x|bull 3x)\b", re.I)
_INVERSE = re.compile(r"\b(short|inverse|bear)\b", re.I)


# ── universe file ──────────────────────────────────────────────────────────

_LOCK = threading.Lock()
_CACHE: dict = {"v": None}


def fund_key(ticker: Optional[str]) -> str:
    """Lookup key for a fund code: upper-case; HK numeric codes in FMP's four-digit form ("02800.HK", "2800" with an
    .HK suffix -> "2800.HK")."""
    t = str(ticker or "").strip().upper()
    m = re.fullmatch(r"0*(\d{1,5})\.HK", t)
    if m:
        return f"{int(m.group(1)):04d}.HK"
    return t


def load_universe(path: Optional[Path] = None) -> list[dict]:
    if path is not None:
        return _read(path)
    with _LOCK:
        if _CACHE["v"] is None:
            _CACHE["v"] = _read(UNIVERSE_PATH)
        return [dict(e) for e in _CACHE["v"]]


def _read(path: Path) -> list[dict]:
    raw = json.loads(Path(path).read_text(encoding="utf-8"))
    out, seen = [], set()
    for e in raw.get("funds") or []:
        k = fund_key(e.get("ticker"))
        if not k or k in seen:
            continue
        seen.add(k)
        out.append({"ticker": k, "name": str(e.get("name") or k), "listing": str(e.get("listing") or ""),
                    "kind": str(e.get("kind") or ""), "scope": "in" if e.get("scope") == "in" else "out",
                    "holdings": "unavailable" if e.get("holdings") == "unavailable" else "fmp",
                    "holdings_from": _sibling(e),
                    "reason": str(e.get("reason") or "")})
    return out


def _sibling(e: dict) -> Optional[dict]:
    """Owner, 2026-12-10: a fund FMP has no holdings for may borrow the holdings of a sibling fund that fully
    replicates the SAME index ({"ticker": "1306.T", "index": "TOPIX"}). Never a merely similar fund; the page says
    whose holdings it shows. Fee, AUM and price stay the fund's own."""
    hf = e.get("holdings_from")
    if not isinstance(hf, dict) or not hf.get("index"):
        return None
    if hf.get("index_code"):                               # the index's own published weights (index_weights.py)
        return {"index_code": str(hf["index_code"]), "index": str(hf["index"])}
    if not hf.get("ticker"):
        return None
    k = fund_key(hf["ticker"])
    if k == fund_key(e.get("ticker")):
        return None
    return {"ticker": k, "index": str(hf["index"])}


def fund_entry(ticker: Optional[str], universe: Optional[list[dict]] = None) -> Optional[dict]:
    k = fund_key(ticker)
    for e in (universe if universe is not None else load_universe()):
        if e["ticker"] == k:
            return e
    return None


def valid_ticker(ticker: Optional[str]) -> bool:
    return bool(_TICKER_OK.match(str(ticker or "").strip().upper()))


# ── holdings: market of each listing ───────────────────────────────────────

def holding_market(asset: Optional[str]) -> Optional[str]:
    """US / HK / SG / CN / JP / KR from the listing symbol FMP reports, None for any other venue (.TW, .BR, .L ...)."""
    t = str(asset or "").strip().upper()
    if not t:
        return None
    for suf, mkt in _SUFFIX_MARKET:
        if t.endswith(suf):
            return mkt
    if _US_SYMBOL.match(t):
        return "US"
    return None


def on_market_share(holdings: list[dict]) -> float:
    total = sum(_w(h) for h in holdings)
    if total <= 0:
        return 0.0
    return sum(_w(h) for h in holdings if holding_market(h.get("asset"))) / total


def _w(h: dict) -> float:
    try:
        v = float(h.get("weightPercentage") or 0)
    except (TypeError, ValueError):
        return 0.0
    return v if v > 0 else 0.0


# ── scope ──────────────────────────────────────────────────────────────────

def _auto_kind(detail: dict) -> Optional[str]:
    """bond / commodity / leveraged / inverse from FMP's asset class and the fund name, else None."""
    ac = str(detail.get("assetClass") or "").lower()
    name = str(detail.get("name") or "")
    if _LEVERAGED.search(name):
        return "inverse" if _INVERSE.search(name) else "leveraged"
    if _INVERSE.search(name) and ("proshares" in name.lower() or "direxion" in name.lower() or "inverse" in name.lower()):
        return "inverse"
    if ac and ac not in ("equity", "equities"):
        if "fixed" in ac or "bond" in ac:
            return "bond"
        if "commod" in ac:
            return "commodity"
        return ac
    return None


_OUT_SENTENCE = {
    "bond": "it is a bond fund",
    "commodity": "it is a commodity fund",
    "leveraged": "it is a leveraged fund; its daily reset means its value is not the value of its holdings",
    "inverse": "it is an inverse fund; it profits when its holdings fall",
    "off_market": "most of its holdings are listed outside the markets we cover (US, Hong Kong, Singapore, "
                  "China A-shares, Japan and Korea)",
    "not_listed": "it is not on our ETF list yet",
    "not_found": "we could not find this fund's details",
}


def classify(ticker: str, detail: dict, entry: Optional[dict]) -> dict:
    """{in_scope, code, kind, sentence}. code: in | holdings_unavailable | bond | commodity | leveraged | inverse |
    off_market | not_listed | not_found. Only `in` is valued (and charged)."""
    holdings = detail.get("holdings") or []
    found = bool(detail.get("name") or holdings)
    kind = (entry or {}).get("kind") or _auto_kind(detail)
    if entry and entry["scope"] == "in":
        if entry["holdings"] == "unavailable" or not holdings:
            return {"in_scope": False, "code": "holdings_unavailable", "kind": entry["kind"],
                    "sentence": "we do not have this fund's holdings, so there is no look-through value"}
        if on_market_share(holdings) < MIN_ON_MARKET_SHARE:
            return {"in_scope": False, "code": "off_market", "kind": entry["kind"],
                    "sentence": _OUT_SENTENCE["off_market"]}
        return {"in_scope": True, "code": "in", "kind": entry["kind"], "sentence": None}
    if not found:
        return {"in_scope": False, "code": "not_found", "kind": kind, "sentence": _OUT_SENTENCE["not_found"]}
    if kind in ("bond", "commodity", "leveraged", "inverse"):
        return {"in_scope": False, "code": kind, "kind": kind, "sentence": _OUT_SENTENCE[kind]}
    if holdings and on_market_share(holdings) < MIN_ON_MARKET_SHARE:
        return {"in_scope": False, "code": "off_market", "kind": kind, "sentence": _OUT_SENTENCE["off_market"]}
    if entry:                                              # listed out for a reason the file states
        return {"in_scope": False, "code": "off_market" if "outside" in entry["reason"] or "not one of our" in
                entry["reason"] else "not_listed", "kind": kind, "sentence": entry["reason"]}
    if not holdings:
        return {"in_scope": False, "code": "holdings_unavailable", "kind": kind,
                "sentence": "we do not have this fund's holdings, so there is no look-through value"}
    return {"in_scope": False, "code": "not_listed", "kind": kind, "sentence": _OUT_SENTENCE["not_listed"]}


# ── coverage: which holdings have a current Equitable report ───────────────

def coverage_index(rows: list[dict]) -> dict[str, dict]:
    """{canonical ticker: covered row} for every READY covered report (the frontend's readyCovered rule)."""
    return {str(r["ticker"]).upper(): r for r in rows if r.get("status") == "ready" and r.get("run_id")}


def _covered_for(asset: str, index: dict[str, dict]) -> Optional[dict]:
    """The report kept on this exact listing (any spelling), or None."""
    t = str(asset or "").strip().upper()
    if not t:
        return None
    if t in index:
        return index[t]
    if "." in t:
        m = re.fullmatch(r"0*(\d{1,5})\.HK", t)
        if m:
            hk = f"{int(m.group(1)):05d}.HK"
            if hk in index:
                return index[hk]
        try:
            from src.tools.ticker_canonical import canonical_ticker
            c = (canonical_ticker(t) or t).upper()
        except Exception:                                  # noqa: BLE001
            c = t
        return index.get(c)
    return None


_LISTING_CCY = {"US": "USD", "HK": "HKD", "SG": "SGD", "CN": "CNY", "JP": "JPY", "KR": "KRW"}


def listing_currency(asset: str) -> Optional[str]:
    return _LISTING_CCY.get(holding_market(asset) or "")


def resolve_report(asset: str, index: dict[str, dict]) -> tuple[Optional[dict], Optional[dict]]:
    """(covered row, link) for a holding. link None: the report is on this listing. Otherwise the same company's
    report on another listing (owner, 2026-12-09), from the repo's one cross-listing table (src/data/dual_listings):
      {kind: share_class | dual_listing, report_ticker, shares: report-listing shares per holding share, or None
       when the ADS ratio is unknown -- never guessed}."""
    cov = _covered_for(asset, index)
    if cov is not None:
        return cov, None
    from src.data import dual_listings as dl
    t = str(asset or "").strip().upper()
    twin = dl.share_class_twin(t)
    if twin and twin[0] in index:
        return index[twin[0]], {"kind": "share_class", "report_ticker": twin[0], "shares": twin[1]}
    try:
        listings = dl.listings_for(t)
    except Exception:                                      # noqa: BLE001
        listings = [t]
    hk_self = dl._canonical(t)
    for other in listings:
        if other in (t, hk_self):
            continue
        rep = _covered_for(other, index)
        if rep is None:
            continue
        ratio = dl.ads_ratio(t) or dl.ads_ratio(other)
        if not ratio:
            shares = None
        elif dl.hk_for(t):                                  # the holding is the ADR, the report is on the HK line
            shares = float(ratio)                           # one ADS = `ratio` HK shares
        else:                                               # the holding is the HK line, the report is on the ADR
            shares = 1.0 / float(ratio)
        return rep, {"kind": "dual_listing", "report_ticker": rep.get("ticker"), "shares": shares}
    return None, None


def _default_fx(frm: str, to: str) -> dict:
    from src.tools.api import get_fx_rate_detail
    return get_fx_rate_detail(frm, to)


def convert_report(cov: dict, link: dict, asset: str, fx_fn: Callable[[str, str], dict]) -> dict:
    """The report's IV and spot shown in the holding's own listing terms (coordinator decision 2026-12-09).

    Every row uses the same basis: the report's own IV over the report's own spot at the report date. Both are
    multiplied by the same k = FX(report ccy -> holding ccy) x shares (report-listing shares per holding share), so
    the ratio is exactly the report's; the conversion only expresses the figures in the holding's units.
    No share ratio -> not valued (never guessed). No FX rate -> still valued (the ratio is unitless), figures shown in
    the report's currency per report-listing share, reason "no_fx_display".
    Returns {ok, iv, price, currency, fx, fx_pair, fx_source, shares, reason}."""
    h_ccy = listing_currency(asset) or cov.get("currency")
    r_ccy = cov.get("currency") or h_ccy
    out = {"ok": False, "iv": None, "price": None, "currency": h_ccy, "fx": None, "fx_pair": f"{r_ccy}/{h_ccy}",
           "fx_source": None, "shares": link.get("shares"), "reason": None}
    if link.get("shares") is None:
        out["reason"] = "no_ratio"
        return out
    iv, spot = cov.get("iv"), cov.get("spot")
    if not isinstance(iv, (int, float)) or not isinstance(spot, (int, float)) or spot <= 0 or iv < 0:
        out["reason"] = "no_value"
        return out
    if r_ccy == h_ccy:
        fx, src = 1.0, "identity"
    else:
        try:
            d = fx_fn(r_ccy, h_ccy) or {}
        except Exception:                                  # noqa: BLE001
            d = {}
        fx, src = d.get("rate"), d.get("source") or ("fallback" if d.get("fallback") else None)
    if not isinstance(fx, (int, float)) or fx <= 0:
        out.update({"ok": True, "iv": float(iv), "price": float(spot), "currency": r_ccy, "reason": "no_fx_display"})
        return out
    k = float(fx) * float(link["shares"])
    out.update({"ok": True, "iv": float(iv) * k, "price": float(spot) * k, "fx": float(fx), "fx_source": src})
    return out


# ── the look-through ───────────────────────────────────────────────────────

def _fee_fraction(expense_ratio) -> Optional[float]:
    """FMP's expenseRatio is in percent (0.49 = 0.49%). None / negative / implausible (> 5%) -> None."""
    try:
        v = float(expense_ratio)
    except (TypeError, ValueError):
        return None
    if v < 0 or v > 5:
        return None
    return v / 100.0


def look_through(holdings: list[dict], index: dict[str, dict], expense_ratio=None,
                 threshold: float = COVERAGE_THRESHOLD, max_rows: int = MAX_ROWS,
                 fx_fn: Optional[Callable[[str, str], dict]] = None) -> dict:
    """The look-through over a fund's holdings. See the module docstring for the formula.

    Returns {rows, other, covered_weight, coverage_threshold, gross_upside, fee, upside, publishable, reason,
    holdings_count}. Fractions, not percents. `upside` is None unless publishable. A holding valued through the
    same company's report on another listing carries `via` (the report, the share ratio and the FX used)."""
    fx_fn = fx_fn or _default_fx
    fx_cache: dict = {}

    def _fx(a: str, b: str) -> dict:
        if (a, b) not in fx_cache:
            try:
                fx_cache[(a, b)] = fx_fn(a, b) or {}
            except Exception as exc:                       # noqa: BLE001
                logger.info("etf_lookthrough: fx %s/%s failed: %s", a, b, exc)
                fx_cache[(a, b)] = {}
        return fx_cache[(a, b)]

    clean = [h for h in holdings if _w(h) > 0 and h.get("asset")]
    clean.sort(key=_w, reverse=True)
    total = sum(_w(h) for h in clean)
    fee = _fee_fraction(expense_ratio)
    if total <= 0:
        return {"rows": [], "other": None, "covered_weight": 0.0, "coverage_threshold": threshold,
                "gross_upside": None, "fee": fee, "upside": None, "publishable": False, "reason": "no_holdings",
                "holdings_count": 0}
    rows, covered_w, acc = [], 0.0, 0.0
    for h in clean:
        nw = _w(h) / total
        cov, link = resolve_report(h["asset"], index)
        via = None
        if cov is not None and link is not None and not cov.get("under_review"):
            conv = convert_report(cov, link, h["asset"], _fx)
            via = {**link, **{k: conv[k] for k in ("fx", "fx_pair", "fx_source", "reason")}}
            iv, spot, ccy = conv["iv"], conv["price"], conv["currency"]
            valued = conv["ok"]
        else:
            iv = cov.get("iv") if cov else None
            spot = cov.get("spot") if cov else None
            ccy = cov.get("currency") if cov else None
            valued = bool(cov and isinstance(iv, (int, float)) and isinstance(spot, (int, float))
                          and spot > 0 and iv >= 0)
            if link is not None:
                via = dict(link)
        ratio = (float(iv) / float(spot)) if valued else 1.0
        if valued:
            covered_w += nw
        contrib = nw * (ratio - 1.0)
        acc += contrib
        if cov is None:
            basis = "no_report"
        elif cov.get("under_review"):
            basis = "under_review"
        elif via and via.get("reason") == "no_ratio":
            basis = via["reason"]
        elif not valued:
            basis = "no_value"
        else:
            basis = "valued"
        rows.append({
            "ticker": h["asset"], "name": h.get("name"), "market": holding_market(h["asset"]),
            "weight": round(_w(h) / 100.0, 6), "norm_weight": round(nw, 6),
            "basis": basis, "ratio": round(ratio, 6), "contribution": round(contrib, 6),
            "report_ticker": cov.get("ticker") if cov else None,
            "run_id": cov.get("run_id") if cov else None, "run_at": cov.get("run_at") if cov else None,
            "rating": cov.get("rating") if cov else None, "rating_code": cov.get("rating_code") if cov else None,
            "under_review": bool(cov.get("under_review")) if cov else False,
            "iv": float(iv) if valued else None, "price": float(spot) if valued else None,
            "currency": ccy,
            "via": via,
        })
    publishable = covered_w >= threshold
    gross = acc
    upside = (gross - (fee or 0.0)) if publishable else None
    shown, rest = rows[:max_rows], rows[max_rows:]
    other = None
    if rest:
        other = {"count": len(rest), "weight": round(sum(r["weight"] for r in rest), 6),
                 "norm_weight": round(sum(r["norm_weight"] for r in rest), 6),
                 "valued_count": sum(1 for r in rest if r["basis"] == "valued"),
                 "contribution": round(sum(r["contribution"] for r in rest), 6)}
    return {"rows": shown, "other": other, "covered_weight": round(covered_w, 6), "coverage_threshold": threshold,
            "gross_upside": round(gross, 6) if publishable else None, "fee": fee,
            "upside": round(upside, 6) if upside is not None else None, "publishable": publishable,
            "reason": None if publishable else "below_threshold", "holdings_count": len(rows)}


def strip_values(lt: dict) -> dict:
    """Below the threshold: no IV, price, ratio or contribution leaves the server (no display-only valuation)."""
    out = dict(lt)
    out["rows"] = [{**r, "iv": None, "price": None, "ratio": None, "contribution": None} for r in lt["rows"]]
    if lt.get("other"):
        out["other"] = {**lt["other"], "contribution": None}
    return out


# ── stored signals ─────────────────────────────────────────────────────────

def signals_for(ticker: str, fundflow_run: Optional[dict], momentum_run: Optional[dict]) -> dict:
    """The latest stored Fund Flow and Momentum readings that mention this fund. Reads only."""
    t = fund_key(ticker)
    out: dict = {"fundflow": None, "momentum": None}
    if fundflow_run:
        for reg in list(fundflow_run.get("regions") or []) + list(fundflow_run.get("benchmarks") or []):
            basket = [fund_key(x) for x in (reg.get("basket") or [])]
            primary = fund_key(reg.get("etf")) == t
            if primary or t in basket:
                out["fundflow"] = {
                    "region": reg.get("region"), "label": reg.get("label"), "etf": reg.get("etf"),
                    "primary": primary, "verdict": reg.get("verdict"), "direction": reg.get("direction"),
                    "composite": reg.get("composite"), "justification": reg.get("justification"),
                    "as_of": fundflow_run.get("as_of"), "created_at": fundflow_run.get("created_at"),
                }
                if primary:
                    break
    if momentum_run:
        hit = next((s for s in momentum_run.get("sectors") or [] if fund_key(s.get("etf")) == t), None)
        src = "sector"
        if hit is None:
            hit = next((r for r in momentum_run.get("results") or [] if fund_key(r.get("ticker")) == t), None)
            src = "ticker"
        if hit is not None:
            out["momentum"] = {
                "source": src, "label": hit.get("label") or hit.get("sector") or hit.get("name"),
                "verdict": hit.get("verdict"), "direction": hit.get("direction"), "composite": hit.get("composite"),
                "justification": hit.get("justification"),
                "as_of": momentum_run.get("as_of"), "created_at": momentum_run.get("created_at"),
            }
    return out


def _stored_signals(ticker: str) -> dict:
    ff = mo = None
    try:
        from app.backend.services import fundflow_storage
        ff = fundflow_storage.get_latest_fundflow_run()
    except Exception as exc:                               # noqa: BLE001
        logger.info("etf_lookthrough: fund flow unreadable: %s", exc)
    try:
        from app.backend.services import momentum_storage
        mo = momentum_storage.get_latest_momentum_run()
    except Exception as exc:                               # noqa: BLE001
        logger.info("etf_lookthrough: momentum unreadable: %s", exc)
    return signals_for(ticker, ff, mo)


# ── page ───────────────────────────────────────────────────────────────────

def _headline(lt: dict) -> Optional[str]:
    if not lt.get("publishable") or lt.get("upside") is None:
        return None
    up = lt["upside"] * 100
    cov = lt["covered_weight"] * 100
    return (f"Look-through upside {up:+.0f}% — {cov:.0f}% of the fund by weight valued by Equitable; "
            f"the rest held at market price.")


def _index_weights(code: str) -> Optional[dict]:
    from app.backend.services.index_weights import get_index
    return get_index(code)


def build_page(ticker: str, *, detail_fn: Optional[Callable[[str], dict]] = None,
               coverage_fn: Optional[Callable[[], list[dict]]] = None,
               signals_fn: Optional[Callable[[str], dict]] = None,
               universe: Optional[list[dict]] = None,
               index_fn: Optional[Callable[[str], Optional[dict]]] = None) -> dict:
    """Everything the ETF page renders, before billing. Injectable sources for tests."""
    if detail_fn is None:
        from app.backend.services.etf_metadata_service import get_fund_detail as detail_fn
    if coverage_fn is None:
        from app.backend.services.covered_universe import coverage_list as coverage_fn
    signals_fn = signals_fn or _stored_signals
    key = fund_key(ticker)
    entry = fund_entry(key, universe)
    detail = detail_fn(key) or {}
    sibling = (entry or {}).get("holdings_from")
    holdings_source = None
    if sibling and sibling.get("index_code"):
        idx = (index_fn or _index_weights)(sibling["index_code"])
        # A feed can also be partial (ASHR: 70 of about 300 names, scaled to 100%), which overstates coverage. The
        # index's own list wins whenever the feed names fewer companies than the index has.
        if idx and len(detail.get("holdings") or []) < len(idx.get("constituents") or []):
            detail = {**detail, "holdings": idx["constituents"], "holdingsCount": len(idx["constituents"])}
            if not detail.get("name"):
                detail["name"] = (entry or {}).get("name")
            holdings_source = {"index": idx.get("index") or sibling["index"], "index_code": sibling["index_code"],
                               "provider": idx.get("provider"), "as_of": idx.get("as_of")}
    elif sibling and sibling.get("ticker") and not (detail.get("holdings") or []):
        sib = detail_fn(sibling["ticker"]) or {}
        if sib.get("holdings"):
            detail = {**detail, "holdings": sib["holdings"],
                      "holdingsCount": sib.get("holdingsCount") or len(sib["holdings"]),
                      "sectorWeights": detail.get("sectorWeights") or sib.get("sectorWeights"),
                      "countryWeights": detail.get("countryWeights") or sib.get("countryWeights")}
            if not detail.get("name"):
                detail["name"] = (entry or {}).get("name")
            holdings_source = {"ticker": sibling["ticker"], "index": sibling["index"],
                               "name": sib.get("name"), "fetched_at": sib.get("fetchedAt")}
            entry = {**entry, "holdings": "fmp"}
    scope = classify(key, detail, entry)
    holdings = detail.get("holdings") or []
    total = sum(_w(h) for h in holdings) or 1.0
    top = [{"ticker": h["asset"], "name": h.get("name"), "weight": round(_w(h) / 100.0, 6),
            "market": holding_market(h.get("asset"))}
           for h in sorted(holdings, key=_w, reverse=True)[:TOP_N]]
    sectors = sorted(({"sector": k, "weight": round(float(v) / 100.0, 6)}
                      for k, v in (detail.get("sectorWeights") or {}).items() if isinstance(v, (int, float)) and v > 0),
                     key=lambda x: -x["weight"])
    countries = [{"country": c["country"], "weight": round(float(c["pct"]) / 100.0, 6)}
                 for c in (detail.get("countryWeights") or []) if c.get("pct")]
    markets: dict[str, float] = {}
    for h in holdings:
        m = holding_market(h.get("asset")) or "other"
        markets[m] = markets.get(m, 0.0) + _w(h) / total
    page = {
        "ticker": key,
        "name": detail.get("name") or (entry or {}).get("name") or key,
        "issuer": detail.get("issuer"),
        "asset_class": detail.get("assetClass"),
        "expense_ratio": _fee_fraction(detail.get("expenseRatio")),
        "aum": detail.get("assetsUnderManagement"),
        "aum_currency": detail.get("navCurrency"),
        "price": detail.get("price"),
        "holdings_count": detail.get("holdingsCount") or len(holdings),
        "top_holdings": top,
        "sector_weights": sectors,
        "country_weights": countries,
        "market_weights": {k: round(v, 6) for k, v in sorted(markets.items(), key=lambda kv: -kv[1])},
        "fetched_at": detail.get("fetchedAt"),
        "holdings_source": holdings_source,
        "scope": {**scope, "listed": bool(entry), "reason": (entry or {}).get("reason")},
        "coverage_threshold": COVERAGE_THRESHOLD,
        "look_through": None,
        "headline": None,
        "signals": {"fundflow": None, "momentum": None},
    }
    if scope["in_scope"]:
        rows = coverage_fn() or []
        lt = look_through(holdings, coverage_index(rows), detail.get("expenseRatio"))
        page["look_through"] = lt if lt["publishable"] else strip_values(lt)
        page["headline"] = _headline(lt)
    try:
        page["signals"] = signals_fn(key)
    except Exception as exc:                               # noqa: BLE001
        logger.info("etf_lookthrough: signals failed for %s: %s", key, exc)
    return page


def chargeable(page: dict) -> bool:
    """A page is charged only when it publishes a look-through value (owner: never charge for a page with no
    look-through; a below-threshold page has no value either -- the D3 rule that a run publishing no single valuation
    is not charged)."""
    lt = page.get("look_through") or {}
    return bool(page.get("scope", {}).get("in_scope") and lt.get("publishable") and page.get("headline"))


def public_list() -> list[dict]:
    """GET /etf/list: the launch list for the landing search (no user data, no FMP call)."""
    return [{"ticker": e["ticker"], "name": e["name"], "listing": e["listing"], "kind": e["kind"],
             "scope": e["scope"], "holdings": e["holdings"]} for e in load_universe()]
