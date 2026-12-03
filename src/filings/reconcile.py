"""FMP's figures against the filed ones (filing value plan section 5; owner D3, 2026-12-01).

Compared, for the SAME period and basis only: revenue, net income to the parent, the parent's equity (the
statement row the valuation reads, in the reporting currency, before any FX conversion) and the share count the
valuation divides by. A figure from another period, another currency or a non-consolidated basis is
`not_comparable`, with the reason; it is never forced into a comparison.

Statuses: ok | flag | unit_defect | withhold | override | not_comparable | not_run.

  * Revenue: ok <= 0.5%; flag above (an override candidate above 2%).
  * Net income: ok <= 1%; flag above (override candidate above 3%); a sign flip is flagged as such.
  * Equity: ok <= 1%; flag above (override candidate above 3%).
  * Shares (the per-share divisor against the filed OUTSTANDING count -- never the FY weighted average, which
    measures something else: Toyota's FY average was 10.7% above its outstanding count after buybacks): ok <= 1%,
    flag above, and WITHHOLD the per-share figures above 15% unless the gap has a known explanation (A+H total
    shares, Korean common + preferred, an ADR ratio, an owner-accepted as-converted count, a multi-class cover
    page whose conversion ratios companyfacts does not carry).
  * A ratio of 1e3 / 1e6 / 1e8 / 1e12 between the two is a unit defect (the Innovent 亿 class), its own status.

D3: flag-only for revenue, net income and equity. RECONCILE_OVERRIDE=on (default off; the owner turns it on after
two weeks of flags) lets an aligned figure past its override threshold, or a unit defect, be replaced by the
filed figure (`overrides`). The share withhold is on from the start.

Owner, 2026-12-04: the filing is the default. With RECONCILE_OVERRIDE on (now the default; =off restores the D3
behaviour exactly):
  * revenue / net income / equity: a gap above tolerance and up to OVERRIDE_MAX (25%), or a unit defect, takes the
    filed figure. A larger gap means the filed line is most likely a different measure (FUTU: brokerage income
    against total revenue), so the provider's figure stays and the check is `concept_suspect` -- an internal
    item for the steward, not a reader-facing limitation.
  * shares: an unexplained gap up to the 15% withhold takes the filed cover-page count. A gap with a known
    explanation (ADR ratio, A+H, Korean preferred, multi-class, owner as-converted) or a whole-number split ratio
    (SNDK 8.00x: a split after the cover date -- the quote and the street are on the provider's basis, and the
    filed count would put IV at 5x consensus) passes as `explained`. An unexplained gap past 15% still withholds:
    neither count can be trusted to divide by.
  * when equity takes the filed figure, book value per share moves with it, so the BVPS x shares check agrees.
A corrected figure is disclosed in the sources, never as a data limitation.
"""
from __future__ import annotations

import os
from datetime import date
from typing import Any, Optional

TOL = {"revenue": 0.005, "net_income": 0.01, "equity": 0.01, "shares": 0.01}
OVERRIDE_AT = {"revenue": 0.02, "net_income": 0.03, "equity": 0.03, "shares": 0.03}
SHARES_WITHHOLD = 0.15
#: Above this gap a money field's filed line is treated as a different measure, not a better number.
OVERRIDE_MAX = 0.25
UNIT_RATIOS = (1e3, 1e6, 1e8, 1e12)
UNIT_TOL = 0.02
PERIOD_TOL_DAYS = 10

#: Share-count sources whose gap to the filed outstanding count has a known, deliberate explanation.
_EXPLAINED_SOURCES = {
    "common_plus_preferred": "Korean common + preferred count",
    "owner_as_converted": "owner-accepted as-converted count",
}

_SEVERITY = ("not_run", "not_comparable", "ok", "explained", "concept_suspect", "override", "flag", "unit_defect",
             "withhold")
_LABELS = {"revenue": "Revenue", "net_income": "Net income", "equity": "Shareholders' equity",
           "shares": "Shares outstanding"}


def override_enabled() -> bool:
    return os.environ.get("RECONCILE_OVERRIDE", "on").strip().lower() in ("1", "on", "true", "yes")


def _f(x: Any) -> Optional[float]:
    try:
        v = float(x)
    except (TypeError, ValueError):
        return None
    return v if v == v else None


def _d(s: Any) -> Optional[date]:
    try:
        return date.fromisoformat(str(s)[:10])
    except (TypeError, ValueError):
        return None


def unit_defect(a: float, b: float) -> Optional[str]:
    """'x1000' when a/b sits on a power-of-ten scale error (either direction), else None."""
    if not a or not b:
        return None
    r = abs(a / b)
    for k in UNIT_RATIOS:
        for v, tag in ((r / k, f"x{k:,.0f}"), (r * k, f"/{k:,.0f}")):
            if abs(v - 1.0) <= UNIT_TOL:
                return tag
    return None


SPLIT_TOL = 0.005
_SPLIT_RATIOS = (2, 3, 4, 5, 6, 8, 10, 12, 15, 20, 25, 30, 40, 50, 100, 1.5, 2.5)


def split_ratio(provider: float, filed: float) -> Optional[str]:
    """'8:1' when provider/filed sits within 0.5% of a common split ratio (or its reverse), else None."""
    if not provider or not filed:
        return None
    r = abs(provider / filed)
    for k in _SPLIT_RATIOS:
        if abs(r / k - 1.0) <= SPLIT_TOL:
            return f"{k:g}:1"
        if abs(r * k - 1.0) <= SPLIT_TOL:
            return f"1:{k:g}"
    return None


def _filed_for(filed: dict, field: str, period: Optional[date], flow: bool) -> tuple[Optional[dict], str]:
    rows = ((filed or {}).get("facts") or {}).get(field) or []
    if not rows:
        return None, "no filed figure"
    if period is None:
        return None, "FMP period unknown"
    cands = [r for r in rows if _d(r.get("period_end")) and abs((_d(r["period_end"]) - period).days) <= PERIOD_TOL_DAYS
             and (not flow or r.get("months") == 12)]
    cands = [r for r in cands if r.get("consolidated", True)] or cands
    if cands:
        return cands[0], ""
    have = ", ".join(sorted({f"{str(r.get('period_end'))[:10]}" + (f" ({r.get('months')}m)" if r.get("months") else "")
                             for r in rows})[:3])
    return None, f"filed figures are for {have}, not the FMP period {period.isoformat()}"


def _status_money(field: str, fmp: float, filed: float, aligned_note: str) -> dict:
    diff = abs(fmp - filed) / max(abs(filed), 1e-12)
    out = {"fmp": fmp, "filed": filed, "diff_pct": round(diff * 100, 4), "status": "ok", "note": aligned_note}
    u = unit_defect(fmp, filed)
    if u and diff > TOL[field]:
        out.update(status="unit_defect", note=f"FMP is the filed figure {u}: a unit error in the feed",
                   unit=u)
        return out
    if field == "net_income" and fmp and filed and (fmp > 0) != (filed > 0):
        out.update(status="flag", note="the sign differs from the filing")
        return out
    if diff > TOL[field]:
        if override_enabled():
            if diff > OVERRIDE_MAX:
                out["status"] = "concept_suspect"
                out["note"] = (f"{diff:.2%} from the filing: too far apart to be the same measure (the filed line is "
                               f"most likely a different item); the provider's figure is kept")
            else:
                out["status"] = "flag"
                out["override_candidate"] = True
                out["note"] = f"{diff:.2%} from the filing"
            return out
        out["status"] = "flag"
        out["override_candidate"] = diff > OVERRIDE_AT[field]
        out["note"] = (f"{diff:.2%} from the filing"
                       + (" (above the override threshold; overrides are off)" if out["override_candidate"] else ""))
    return out


def _shares(filed: dict, shares: Optional[float], source: Optional[str], dilution: Optional[float],
            ticker: str, fmp_period: Optional[date]) -> dict:
    fs = (filed or {}).get("shares") or {}
    eng = _f(shares)
    if not fs or fs.get("stale") or not _f(fs.get("outstanding")):
        return {"fmp": eng, "filed": None, "diff_pct": None, "status": "not_run",
                "note": fs.get("note") or "no filed outstanding count"}
    if not eng or eng <= 0:
        return {"fmp": eng, "filed": _f(fs.get("outstanding")), "diff_pct": None, "status": "not_run",
                "note": "no valuation share count"}
    filed_n = float(fs["outstanding"])
    notes = []
    # The engine's divisor, on the filed count's basis
    cmp = eng
    if source == "quote_current_diluted" and dilution and dilution > 1.0:
        cmp = eng / dilution
        notes.append(f"divisor {eng / 1e6:,.1f}m is diluted (x{dilution:.4f}); compared on basic")
    # An ADR line divides by ADS; the filing counts ordinary shares
    try:
        from src.data.dual_listings import ads_ratio
        ratio = ads_ratio(ticker)
    except Exception:                                      # noqa: BLE001
        ratio = None
    _form = str((filed or {}).get("form") or "")
    is_foreign_filer = (filed or {}).get("source") == "sec_companyfacts" and (
        _form.startswith(("20-F", "40-F")) or str((filed or {}).get("currency") or "USD").upper() != "USD")
    if ratio and ratio > 1:
        filed_n = filed_n / ratio
        notes.append(f"filed ordinary shares / ADR ratio {ratio}")
    elif is_foreign_filer:
        return {"fmp": eng, "filed": filed_n, "diff_pct": None, "status": "not_comparable",
                "note": "a foreign filer's ordinary-share count; the ADR ratio is not on record"}
    diff = abs(cmp - filed_n) / filed_n
    out = {"fmp": eng, "fmp_compared": cmp, "filed": filed_n, "diff_pct": round(diff * 100, 4),
           "status": "ok", "as_of": fs.get("as_of"), "source": source}
    u = unit_defect(cmp, filed_n)
    explained = None
    try:
        from src.markets.china import AH_SHARES_SOURCE
        if source == AH_SHARES_SOURCE:
            explained = "A+H total shares"
    except Exception:                                      # noqa: BLE001
        pass
    explained = explained or _EXPLAINED_SOURCES.get(source or "")
    if not explained and (fs.get("classes") or 1) > 1:
        explained = f"multi-class cover page ({fs.get('classes')} classes summed; conversion ratios not filed here)"
    if u and diff > TOL["shares"]:
        out.update(status="unit_defect", unit=u)
        notes.append(f"the divisor is the filed count {u}: a unit error")
        if not explained and not override_enabled():
            out["withhold"] = True
    elif diff > SHARES_WITHHOLD:
        split = split_ratio(cmp, filed_n)
        if explained or (split and override_enabled()):
            # A whole-number ratio is a split (or reverse split) between the cover date and the quote: the price
            # this valuation is compared against, and the street's targets, are on the provider's basis, so the
            # filed count would mis-state every per-share figure by the ratio (SNDK: 8.00x, owner 2026-12-04).
            why = explained or f"a {split} ratio: a share split between the filing's cover date and the quote"
            out["status"] = "explained" if override_enabled() else "flag"
            notes.append(f"{diff:.1%} from the filed count, explained: {why}")
        else:
            out["status"] = "withhold"
            out["withhold"] = True
            notes.append(f"{diff:.1%} from the filed outstanding count with no known explanation")
    elif diff > TOL["shares"]:
        out["status"] = "flag"
        notes.append(f"{diff:.1%} from the filed outstanding count" + (f" ({explained})" if explained else ""))
        as_of = _d(fs.get("as_of"))
        if override_enabled():
            if explained:
                out["status"] = "explained"
            else:
                out["override_candidate"] = True
        else:
            out["override_candidate"] = bool(diff > OVERRIDE_AT["shares"] and source == "line_items" and as_of
                                             and fmp_period and as_of > fmp_period)
    out["note"] = "; ".join(notes)
    return out


def reconcile(fmp_row: dict, filed: Optional[dict], *, ticker: str, reported_currency: Optional[str],
              shares: Optional[float] = None, shares_source: Optional[str] = None,
              shares_dilution: Optional[float] = None) -> dict:
    """{status, source, doc_id, url, form, filed_date, fields: {field: {fmp, filed, diff_pct, status, note}},
    flags: [...], withhold: verdict | None, override_enabled, overrides: {field: filed value}}"""
    base = {"status": "not_run", "fields": {}, "flags": [], "withhold": None,
            "override_enabled": override_enabled(), "overrides": {}}
    if not filed:
        base["note"] = "no filed facts for this run"
        return base
    rec = {**base, "source": filed.get("source"), "doc_id": filed.get("doc_id"), "url": filed.get("url"),
           "form": filed.get("form"), "filed_date": filed.get("filed"), "basis": filed.get("basis"),
           "currency": filed.get("currency"), "cache": filed.get("cache")}
    row = fmp_row or {}
    period = _d(row.get("period") or row.get("report_period") or row.get("date"))
    ccy_ok = not reported_currency or not filed.get("currency") or \
        str(reported_currency).upper() == str(filed.get("currency")).upper()
    fields: dict[str, dict] = {}
    for field, keys, flow in (("revenue", ("revenue",), True), ("net_income", ("net_income",), True),
                              ("equity", ("shareholders_equity", "total_equity"), False)):
        fmp = next((_f(row.get(k)) for k in keys if _f(row.get(k)) is not None), None)
        if fmp is None:
            fields[field] = {"fmp": None, "filed": None, "diff_pct": None, "status": "not_run",
                             "note": "no FMP figure"}
            continue
        if not ccy_ok:
            fields[field] = {"fmp": fmp, "filed": None, "diff_pct": None, "status": "not_comparable",
                             "note": f"FMP reports in {reported_currency}, the filing in {filed.get('currency')}"}
            continue
        fr, why = _filed_for(filed, field, period, flow)
        if not fr:
            fields[field] = {"fmp": fmp, "filed": None, "diff_pct": None,
                             "status": "not_run" if why == "no filed figure" else "not_comparable", "note": why}
            continue
        res = _status_money(field, fmp, float(fr["value"]), "")
        res["period_end"] = fr.get("period_end")
        res["concept"] = fr.get("concept")
        fields[field] = res
    fields["shares"] = _shares(filed, shares, shares_source, shares_dilution, ticker, period)
    rec["fields"] = fields

    on = rec["override_enabled"]
    for field, r in fields.items():
        st = r.get("status")
        if on and (st == "unit_defect" or (st == "flag" and r.get("override_candidate"))) and not r.get("withhold"):
            r["status"] = "override"
            rec["overrides"][field] = r["filed"]
            r["note"] = (r.get("note") or "") + "; the filed figure replaces FMP's (RECONCILE_OVERRIDE on)"
        if r.get("status") in ("flag", "unit_defect", "withhold", "override", "concept_suspect"):
            rec["flags"].append(f"Filed-figure check ({_LABELS[field]}): FMP {_fmt(r.get('fmp'), field)} vs "
                                f"filed {_fmt(r.get('filed'), field)} "
                                f"[{filed.get('form') or filed.get('source')}"
                                + (f" {r.get('period_end') or r.get('as_of') or ''}".rstrip()) + "]"
                                + (f" -- {r['note']}" if r.get("note") else ""))
    sh = fields["shares"]
    if sh.get("withhold"):
        rec["withhold"] = {
            "code": "filing_reconciliation_failed", "label": "Valuation withheld",
            "reason": (f"the share count it divides by ({_fmt(sh.get('fmp_compared') or sh.get('fmp'), 'shares')}) "
                       f"is {sh.get('diff_pct', 0):.1f}% from the {_fmt(sh.get('filed'), 'shares')} shares outstanding "
                       f"in the company's filing ({filed.get('form') or filed.get('source')}, as of "
                       f"{sh.get('as_of') or 'n/a'}) with no known explanation; the per-share figures are withheld "
                       f"until the count is checked")}
    statuses = [r.get("status") for r in fields.values()]
    rec["status"] = max(statuses, key=_SEVERITY.index) if statuses else "not_run"
    return rec


def _fmt(v: Any, field: str) -> str:
    x = _f(v)
    if x is None:
        return "n/a"
    if field == "shares":
        return f"{x / 1e6:,.1f}m"
    a = abs(x)
    if a >= 1e9:
        return f"{x / 1e9:,.2f}bn"
    if a >= 1e6:
        return f"{x / 1e6:,.1f}m"
    return f"{x:,.0f}"
