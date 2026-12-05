"""Pre-fill review-gated industry inputs with a grounded Gemini call.

Energy and A&D profiles need figures FMP does not report (see
src/data/industry_inputs.py): PV-10 / standardized measure for upstream oil &
gas, contracted backlog for oilfield services and drillers, maintenance capex
for midstream. Each figure is taken exactly as the filing prints it, with its
URL and a verbatim quote, then checked in USD against what FMP reports for the
same company (market cap, revenue, D&A, operating cash flow). Results are
stored "pending"; nothing reaches a valuation until the owner accepts them on
the Model Accuracy page.

Resumable: an existing ticker/kind is skipped unless --force.

    .venv/Scripts/python.exe scripts/build_industry_inputs.py --kind pv10 --tickers COP,EOG
    .venv/Scripts/python.exe scripts/build_industry_inputs.py --wave 1
"""
from __future__ import annotations

import argparse
import json
import os
import sys
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Optional

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from dotenv import load_dotenv  # noqa: E402

load_dotenv(ROOT / ".env.local", override=True)
load_dotenv(ROOT / ".env")

from src.agents.industry import gemini_params as gp  # noqa: E402
from src.data import industry_inputs as ii  # noqa: E402

#: Wave 1 (oil, gas & coal): which input each FMP-covered name needs.
WAVE1 = {
    "pv10": ["COP", "EOG", "DVN", "OXY", "00883.HK", "5WH.SI"],
    "maintenance_capex": ["KMI", "WMB", "ET", "OKE"],
    "backlog": ["SLB", "HAL", "BKR", "RIG", "02883.HK", "03337.HK"],
}

#: Wave 2 (power & transition). Rate base for the regulated names, including the
#: two the owner pinned to Regulated Utility against their FMP label (00006.HK,
#: 01816.HK); contracted backlog for the fuel-cycle names and the turbine OEM.
WAVE2 = {
    "rate_base": ["NEE", "DUK", "SO", "00002.HK", "00006.HK", "01816.HK"],
    "backlog": ["CCJ", "LEU", "GEV", "BE"],
    # Owner, 2026-09-22: the FCF guidance overlay, faded (valuation_constants
    # `fcf_guidance_fade`). GE Vernova is the first name that needs it.
    "fcf_guidance": ["GEV"],
}

#: Wave 3 (owner framework, 2026-09-22). Backlog for the names whose order
#: book bounds the DCF; the Gemini SOTP inputs -- business segments with a
#: cited multiple range each -- for the SOTP-valued profiles.
WAVE3 = {
    "backlog": ["LMT", "NOC", "GD", "RTX", "LHX", "BA", "GE", "HWM", "TDG", "HEI",
                "KTOS", "AVAV", "RKLB", "02507.HK", "S63.SI"],
    "sotp": ["BA", "02357.HK", "S63.SI"],
}
#: Wave 5 (owner spec, 2026-09-26): the review-gated pipeline pre-fill for the
#: profiles whose rNPV leg is quarantined until accepted.
WAVE5 = {
    "pipeline": ["LLY", "AMGN", "PFE", "VRTX", "01801.HK", "01093.HK"],
}
#: Wave 6 (owner decisions, 2026-09-27): life insurers' embedded value, alt managers'
#: distributable earnings, and the Berkshire look-through (kind sotp; Holding Company
#: declares SOTP (analyst)).
WAVE6 = {
    "embedded_value": ["MET", "01299.HK", "02628.HK", "02318.HK", "G07.SI"],
    "alt_manager": ["BX", "KKR", "APO"],
    "sotp": ["BRK-B"],
}
#: Wave 8 (owner decisions, 2026-09-27): published NAV / RNAV for the REITs, landlords and
#: developers in the probe universe, and the fund-manager input for CapitaLand Investment.
WAVE8 = {
    "nav": ["WELL", "PLD", "EQIX", "AMT", "DLR", "SPG", "PSA", "O", "VTR", "IRM",
            "00016.HK", "01113.HK", "00688.HK", "01109.HK", "00083.HK", "02202.HK", "00960.HK",
            "01972.HK", "00004.HK", "00012.HK", "00823.HK", "C09.SI", "U06.SI",
            "H78.SI", "U14.SI"],   # Wave 8c verdict B2: the hybrids' published NAV is their anchor
    # CapitaLand Investment: the `sotp` kind, not `alt_manager` (owner, 2026-09-27, Option A): the company
    # reports fee income-related business earnings and an investment book, not US-style distributable
    # earnings, and the alt_manager pre-fill came back twice with no cited DE amount.
    "sotp": ["9CI.SI"],
}
#: Wave 10 renewables (owner methodology, 2026-10-03): the operating portfolio and its PPAs for the
#: names the Renewable Utilities row routes to IPP and the US renewable-owner sub-cohort.
WAVE10 = {
    "ppa": ["00916.HK", "BEPI", "ENLT", "BEPC", "CWEN", "XIFR", "ORA"],
}
#: Loss-maker gap 1 (2026-12-05): the pre-revenue names -- project NAV for the resource developers, the pipeline
#: pre-fill for the biotechs with none. Pending until the owner accepts; never auto-accepted.
WAVE_LM = {
    "project_nav": ["GMTL", "PPTA", "LAC"],
    "pipeline": ["VKTX", "SMMT", "CRSP"],
}
WAVES = {"1": WAVE1, "2": WAVE2, "3": WAVE3, "5": WAVE5, "6": WAVE6, "8": WAVE8, "10": WAVE10, "lm": WAVE_LM}


def sotp_profile_tickers() -> list[str]:
    """Owner, 2026-09-26: the SOTP pre-fill is driven by the registry, not a
    hand list -- every pinned ticker whose profile declares "SOTP (analyst)"."""
    from src.data import sector_profiles as sp
    out = []
    for lookup in (sp.TICKER_SECTOR_LOOKUP, sp.SGX_TICKER_SECTOR_LOOKUP):
        for t in lookup:
            try:
                sector, profile = sp.get_wacc_profile_for_ticker(t)
            except Exception:                              # noqa: BLE001
                continue
            key = "RealEstate" if sector == "REIT" else sector
            pd = (sp.INDUSTRY_VALUATION_PROFILES.get(key) or {}).get(profile) or {}
            if any(m.get("name") == "SOTP (analyst)" for m in pd.get("methods") or []):
                out.append(t)
    return sorted(set(out))


def _fmp(path: str, params: dict):
    from src.tools.api import _fmp_get
    return _fmp_get(f"https://financialmodelingprep.com/stable/{path}", params,
                    os.environ.get("FMP_API_KEY")) or []


def fmp_context(ticker: str) -> dict:
    """FMP figures for the checks, all in USD, plus the company name."""
    from src.tools.fmp_transcripts import to_fmp_symbol
    sym = to_fmp_symbol(ticker)
    usd = ii._fx("USD")
    prof = (_fmp("profile", {"symbol": sym}) or [{}])[0]
    inc = (_fmp("income-statement", {"symbol": sym, "limit": 1}) or [{}])[0]
    cf = (_fmp("cash-flow-statement", {"symbol": sym, "limit": 1}) or [{}])[0]
    bs = (_fmp("balance-sheet-statement", {"symbol": sym, "limit": 1}) or [{}])[0]
    rep = (inc.get("reportedCurrency") or cf.get("reportedCurrency") or "USD")
    r_rep, r_list = usd(rep), usd(prof.get("currency") or "USD")

    def conv(v, r):
        return float(v) * r if isinstance(v, (int, float)) and r else None
    return {
        "company": prof.get("companyName") or ticker,
        "period": inc.get("date"),
        "market_cap": conv(prof.get("marketCap"), r_list),
        # shares = market cap / price (both in the listing currency); the per-share inputs need it
        "shares": (float(prof["marketCap"]) / float(prof["price"])
                   if isinstance(prof.get("marketCap"), (int, float)) and isinstance(prof.get("price"), (int, float)) and prof["price"] > 0 else None),
        "revenue": conv(inc.get("revenue"), r_rep),
        "depreciation_and_amortization": conv(cf.get("depreciationAndAmortization")
                                              or inc.get("depreciationAndAmortization"), r_rep),
        "operating_cash_flow": conv(cf.get("operatingCashFlow"), r_rep),
        "net_ppe": conv(bs.get("propertyPlantEquipmentNet"), r_rep),
    }


def _sotp_anchors(ticker: str, ctx: dict) -> dict:
    """The FMP anchors sotp_prompt fixes: next-year consensus revenue, the
    reporting currency, latest revenue. Gemini must not contradict them."""
    from src.tools.fmp_transcripts import to_fmp_symbol
    from datetime import date
    sym = to_fmp_symbol(ticker)
    today = date.today().isoformat()
    est = [e for e in (_fmp("analyst-estimates", {"symbol": sym, "period": "annual", "limit": 10}) or [])
           if str(e.get("date", "")) > today]
    fwd = min(est, key=lambda e: e["date"]) if est else {}
    inc = (_fmp("income-statement", {"symbol": sym, "limit": 1}) or [{}])[0]
    return {"reported_currency": inc.get("reportedCurrency") or "USD",
            "revenue_latest_usd_bn": round((ctx.get("revenue") or 0) / 1e9, 2),
            "revenue_next_fy_usd_bn": (round(float(fwd["revenueAvg"]) * (ctx.get("revenue") or 0)
                                             / float(inc.get("revenue") or 1) / 1e9, 2)
                                       if fwd.get("revenueAvg") and inc.get("revenue") else None),
            "revenue_next_fy_period": fwd.get("date")}


def _url_check(mapping: dict) -> dict:
    """Every grounding wrapper resolved to a canonical source, or which did not."""
    bad = [w for w, c in mapping.items() if not c]
    return {"check": "sources resolve to canonical URLs", "ok": not bad,
            "detail": (f"{len(mapping) - len(bad)} of {len(mapping)} grounding wrapper(s) resolved"
                       + (f"; unresolved: {len(bad)}" if bad else "")) if mapping else "no grounding wrappers"}


def resolve_store_urls(doc: dict) -> dict:
    """Owner, 2026-09-24: existing entries keep their reviewed `data` (the
    content hash the owner accepted must not move), and gain `canonical_urls`
    {wrapper: terminal url} beside it. The gate and the engine read the map."""
    n = 0
    for key, kinds in (doc.get("tickers") or {}).items():
        for kind, e in (kinds or {}).items():
            if not isinstance(e, dict) or not isinstance(e.get("data"), dict):
                continue
            _, mapping = gp.canonicalize_citations(e["data"])
            if mapping:
                e["canonical_urls"] = {**(e.get("canonical_urls") or {}),
                                       **{w: c for w, c in mapping.items() if c}}
                unresolved = [w for w, c in mapping.items() if not c]
                print(f"  {key:<10} {kind:<18} {len(mapping) - len(unresolved)} of {len(mapping)} resolved"
                      + (f"; unresolved {len(unresolved)}" if unresolved else ""))
                n += 1
    print(f"resolved sources on {n} entries")
    return doc


def pipeline_entry(ticker: str, ctx: dict, data: dict, urls: Optional[dict] = None, *, model: str,
                   secs: Optional[float] = None, grounding_urls: Optional[list] = None) -> dict:
    """A pipeline entry from structured data -- a Gemini build or a verified research file go through the
    same path: registry dates, the engine conversion (R4 band), plausibility, then the rules (owner, 2026-10-05)."""
    from src.data import pipeline_rules as _pr
    anchors = {"reported_currency": (ctx.get("reported_currency") or "USD"),
               "revenue_latest_usd_bn": round((ctx.get("revenue") or 0) / 1e9, 2)}
    data, _date_notes = _pr.enrich_dates(data)
    assets, conv_checks = gp.pipeline_to_engine_assets(data)
    peak_sum = sum(a["peak_sales_usd"] for a in assets)
    checks = ii.reconcile("pipeline", peak_sum or None, ctx)
    if (ctx.get("revenue") or 0) < 100e6 or not assets:
        # Pre-revenue (Beam, Kymera) or an input that values nothing (Clover): a pipeline / revenue ratio and a
        # headline amount are not meaningful; reported, not failed.
        for c in checks:
            if c.get("ok") is False:
                c["ok"] = None
                c["detail"] = f"not meaningful pre-revenue / with no valued asset ({c.get('detail')})"
    checks.extend(_pr.score(data, ticker, ctx.get("company")))
    if _date_notes:
        checks.append({"check": "registry dates applied", "ok": True, "detail": "; ".join(_date_notes)})
    _phases = [a.get("phase") for a in data.get("assets") or []]
    checks.append({"check": "late-stage only", "ok": all(p in ("phase_2", "phase_3", "filed", "approved") for p in _phases),
                   "detail": f"phases: {', '.join(str(p) for p in _phases) or 'none'}"})
    # An APPROVED product is on the market already and its launch year is in
    # the past by construction (the spec asks for approved-but-pre-peak
    # assets); the window applies to the unapproved ones.
    _yrs = [(a.get("phase"), a.get("launch_year")) for a in data.get("assets") or [] if a.get("launch_year")]
    _bad_y = [y for ph, y in _yrs if ph != "approved" and not (2024 <= int(y) <= 2040)]
    checks.append({"check": "launch years plausible", "ok": (not _bad_y) if _yrs else None,
                   "detail": (", ".join(f"{y}{' (approved)' if ph == 'approved' else ''}" for ph, y in _yrs) or "none stated")
                             + (f"; out of window: {', '.join(str(y) for y in _bad_y)}" if _bad_y else "")})
    checks.append({"check": "PTRS cited and in range", "ok": not conv_checks.get("ptrs_ignored"),
                   "detail": (f"{len(assets) - len(conv_checks.get('ptrs_ignored') or [])} of {len(assets)} carry a usable PTRS"
                              + (f"; ignored: {', '.join(conv_checks['ptrs_ignored'])}" if conv_checks.get("ptrs_ignored") else "")
                              + (f"; banded: {'; '.join(conv_checks['ptrs_banded'])}" if conv_checks.get("ptrs_banded") else ""))})
    checks.append({"check": "assets with cited peak sales", "ok": (len(assets) >= 1) if (data.get("assets") or not data.get("excluded_assets")) else None,
                   "detail": f"{len(assets)} usable; dropped {conv_checks.get('dropped_assets') or 'none'}"
                             + ("; every programme excluded with a reason" if not data.get("assets") and data.get("excluded_assets") else "")})
    checks.append(_url_check(urls or {}))
    return {"basis": "estimate", "data": data, "company": ctx["company"], "fmp_context_usd": ctx,
            "anchors": anchors, "value_usd": peak_sum or None, "checks": checks,
            "engine_preview": {"assets": assets, "checks": conv_checks},
            "ok": all(c["ok"] is not False for c in checks),
            "grounding_urls": grounding_urls or [],
            "model": model, "secs": secs,
            "built_at": datetime.now(timezone.utc).isoformat(timespec="seconds")}


def build_one(ticker: str, kind: str) -> dict:
    ctx = fmp_context(ticker)
    schema = gp.INDUSTRY_INPUT_SCHEMAS[kind]
    t0 = time.time()
    if kind == "ppa":
        # Wave 10 renewables (owner methodology, 2026-10-03): the portfolio, the contract terms and the
        # project financing the PPA project-finance DCF runs on. Headline = contracted revenue for the
        # period (stated, or PPA price x contracted generation) against FMP revenue.
        anchors = {"reported_currency": (ctx.get("reported_currency") or "USD"),
                   "market_cap_usd_bn": round((ctx.get("market_cap") or 0) / 1e9, 2),
                   "revenue_latest_usd_bn": round((ctx.get("revenue") or 0) / 1e9, 2)}
        out = gp.generate(gp.ppa_prompt(ctx["company"], ticker, anchors), schema=schema, grounded=True, timeout=300.0)
        data = out.get("json")
        if not isinstance(data, dict):
            raise gp.GeminiParseError(f"{ticker}/{kind}: no structured answer")
        data, _urls = gp.canonicalize_citations(data)
        _fx_usd = ii._fx("USD")
        eng = gp.ppa_to_engine(data, _fx_usd)
        _gen_mwh = (eng.get("generation_gwh") or 0.0) * 1000.0
        headline = eng.get("contracted_revenue") or (
            (eng["avg_ppa_price"] * _gen_mwh * eng["contracted_pct"])
            if eng.get("avg_ppa_price") and _gen_mwh and eng.get("contracted_pct") else None)
        checks = ii.reconcile("ppa", headline, ctx, period=data.get("fiscal_year"))
        _cf = ((eng.get("generation_gwh") or 0.0) * 1000.0 / ((eng.get("capacity_mw") or 0.0) * 8760.0)
               if eng.get("capacity_mw") and eng.get("generation_gwh") else None)
        checks.append({"check": "capacity factor plausible", "ok": (0.08 <= _cf <= 0.65) if _cf is not None else None,
                       "detail": f"{_cf:.1%} = {eng.get('generation_gwh')} GWh / ({eng.get('capacity_mw')} MW x 8,760h)" if _cf is not None else "capacity or generation missing"})
        checks.append({"check": "contracted share cited", "ok": (0.0 < (eng.get("contracted_pct") or 0.0) <= 1.0) or None,
                       "detail": f"{eng.get('contracted_pct')}" if eng.get("contracted_pct") is not None else "missing"})
        checks.append({"check": "remaining PPA term plausible", "ok": (1.0 <= (eng.get("remaining_ppa_years") or 0.0) <= 35.0) or None,
                       "detail": f"{eng.get('remaining_ppa_years')} years" if eng.get("remaining_ppa_years") else "missing"})
        # A portfolio larger than the listed entity's economic share (BEPC carries a slice of Brookfield
        # Renewable; the pre-fill returned the whole fleet): contracted revenue above the market cap is the
        # tell. Informational -- the reviewer decides whose portfolio this is.
        _mc = ctx.get("market_cap") or 0.0
        checks.append({"check": "portfolio scale vs the listed entity", "ok": (None if (headline and _mc and headline > _mc) else True) if headline else None,
                       "detail": (f"contracted revenue {headline / 1e9:,.2f}bn vs market cap {_mc / 1e9:,.2f}bn -- "
                                  + ("larger than the entity's market value: confirm the figures are the LISTED entity's share of the portfolio"
                                     if (_mc and headline > _mc) else "within the entity's scale")) if headline and _mc else "no headline or market cap"})
        checks.append({"check": "contracted price available", "ok": bool(eng.get("avg_ppa_price")),
                       "detail": (f"{eng.get('avg_ppa_price'):,.2f} USD/MWh" + (" (derived from contracted revenue)" if eng.get("avg_ppa_price_derived") else ""))
                       if eng.get("avg_ppa_price") else "no PPA price and no contracted revenue: the leg cannot price"})
        checks.append(_url_check(_urls))
        preview = {k: eng.get(k) for k in ("capacity_mw", "generation_gwh", "contracted_pct", "remaining_ppa_years",
                                           "avg_ppa_price", "merchant_price", "project_debt", "project_debt_cost", "tax_equity")}
        return {"basis": "actual", "data": data, "company": ctx["company"],
                "fmp_context_usd": ctx, "anchors": anchors, "value_usd": headline, "checks": checks,
                "engine_preview": preview, "ok": all(c["ok"] is not False for c in checks),
                "grounding_urls": out.get("grounding_urls") or [],
                "model": out.get("model") or gp.model_name(), "secs": round(time.time() - t0, 1),
                "built_at": datetime.now(timezone.utc).isoformat(timespec="seconds")}
    if kind == "project_nav":
        # Loss-maker gap 1 (2026-12-05): each development project's latest filed study (after-tax NPV and its rate,
        # IRR, capex, life, stage, the company's interest). Headline = attributable after-tax NPV at the study rate.
        anchors = {"reported_currency": (ctx.get("reported_currency") or "USD"),
                   "market_cap_usd_bn": round((ctx.get("market_cap") or 0) / 1e9, 3),
                   "revenue_latest_usd_bn": round((ctx.get("revenue") or 0) / 1e9, 3)}
        out = gp.generate(gp.project_nav_prompt(ctx["company"], ticker, anchors), schema=schema, grounded=True,
                          timeout=300.0)
        data = out.get("json")
        if not isinstance(data, dict):
            raise gp.GeminiParseError(f"{ticker}/{kind}: no structured answer")
        data, _urls = gp.canonicalize_citations(data)
        eng = gp.project_nav_to_engine(data, ii._fx("USD"))
        headline = sum(p["npv"] * p["ownership"] for p in eng["projects"]) or None
        checks = ii.reconcile("project_nav", headline, ctx)
        checks.append({"check": "projects with a cited NPV and rate", "ok": bool(eng["projects"]),
                       "detail": f"{len(eng['projects'])} usable; dropped {eng['dropped'] or 'none'}"})
        _rates = [p["study_rate"] for p in eng["projects"]]
        checks.append({"check": "study discount rate in 5-12%", "ok": all(0.05 <= r <= 0.12 for r in _rates) if _rates else None,
                       "detail": ", ".join(f"{r:.1%}" for r in _rates) or "none"})
        _restatable = [p["project"] for p in eng["projects"] if p.get("irr") and p.get("capex") and p.get("life")]
        checks.append({"check": "IRR, capex and life stated (rate restatement)",
                       "ok": (len(_restatable) == len(eng["projects"])) if eng["projects"] else None,
                       "detail": f"{len(_restatable)} of {len(eng['projects'])} restatable"})
        checks.append(_url_check(_urls))
        preview = {"projects": [{k: p.get(k) for k in ("project", "study_type", "stage", "npv", "study_rate", "irr",
                                                         "capex", "life", "ownership")} for p in eng["projects"]],
                   "corporate_ga": eng.get("corporate_ga"), "committed_funding": eng.get("committed_funding")}
        return {"basis": "actual", "data": data, "company": ctx["company"],
                "fmp_context_usd": ctx, "anchors": anchors, "value_usd": headline, "checks": checks,
                "engine_preview": preview, "ok": all(c["ok"] is not False for c in checks),
                "grounding_urls": out.get("grounding_urls") or [],
                "model": out.get("model") or gp.model_name(), "secs": round(time.time() - t0, 1),
                "built_at": datetime.now(timezone.utc).isoformat(timespec="seconds")}
    if kind == "nav":
        # Wave 8 (owner, 2026-09-27): the published NAV / RNAV per share and the stated cap rate;
        # quarantined until accepted; prices ahead of the computed NAV when it is.
        anchors = {"reported_currency": (ctx.get("reported_currency") or "USD"),
                   "market_cap_usd_bn": round((ctx.get("market_cap") or 0) / 1e9, 2),
                   "revenue_latest_usd_bn": round((ctx.get("revenue") or 0) / 1e9, 2)}
        prompt = gp.nav_prompt(ctx["company"], ticker, anchors)
        out = gp.generate(prompt, schema=schema, grounded=True, timeout=300.0)
        data = out.get("json")
        if not isinstance(data, dict):
            raise gp.GeminiParseError(f"{ticker}/{kind}: no structured answer")
        data, _urls = gp.canonicalize_citations(data)
        _fx_usd = ii._fx("USD")
        eng = gp.nav_to_engine(data, _fx_usd)
        _sh = ctx.get("shares") or 0
        headline = (ii.amount(data.get("nav_total"), _fx_usd) if data.get("nav_total")
                    else ((eng.get("nav_per_share") or 0) * _sh if eng.get("nav_per_share") and _sh else None))
        checks = ii.reconcile("nav", headline, ctx, period=data.get("fiscal_year"))
        checks.append({"check": "NAV per share cited", "ok": bool(eng.get("nav_per_share")),
                       "detail": f"{eng.get('nav_per_share')} USD/share" if eng.get("nav_per_share") else "missing or uncited"})
        checks.append({"check": "NAV basis stated", "ok": bool(data.get("basis")), "detail": str(data.get("basis"))})
        checks.append({"check": "cap rate plausible", "ok": (0.02 <= eng["cap_rate"] <= 0.12) if eng.get("cap_rate") else None,
                       "detail": f"{eng['cap_rate']:.2%}" if eng.get("cap_rate") else "none stated"})
        checks.append(_url_check(_urls))
        preview = {"nav_per_share_usd": eng.get("nav_per_share"), "cap_rate": eng.get("cap_rate")}
        return {"basis": "actual", "data": data, "company": ctx["company"],
                "fmp_context_usd": ctx, "anchors": anchors, "value_usd": headline, "checks": checks,
                "engine_preview": preview, "ok": all(c["ok"] is not False for c in checks),
                "grounding_urls": out.get("grounding_urls") or [],
                "model": out.get("model") or gp.model_name(), "secs": round(time.time() - t0, 1),
                "built_at": datetime.now(timezone.utc).isoformat(timespec="seconds")}
    if kind in ("embedded_value", "alt_manager"):
        # Wave 6 (owner, 2026-09-27): cited life-insurer embedded value, or an alt manager's
        # forward FRE / DE with the sell side's cited multiple ranges; quarantined until accepted.
        anchors = {"reported_currency": (ctx.get("reported_currency") or "USD"),
                   "market_cap_usd_bn": round((ctx.get("market_cap") or 0) / 1e9, 2),
                   "revenue_latest_usd_bn": round((ctx.get("revenue") or 0) / 1e9, 2)}
        prompt = (gp.embedded_value_prompt if kind == "embedded_value" else gp.alt_manager_prompt)(ctx["company"], ticker, anchors)
        out = gp.generate(prompt, schema=schema, grounded=True, timeout=300.0)
        data = out.get("json")
        if not isinstance(data, dict):
            raise gp.GeminiParseError(f"{ticker}/{kind}: no structured answer")
        data, _urls = gp.canonicalize_citations(data)
        _fx_usd = ii._fx("USD")
        if kind == "embedded_value":
            headline = ii.amount(data.get("ev_total"), _fx_usd)
            eng = gp.embedded_value_to_engine(data, _fx_usd)
            checks = ii.reconcile("embedded_value", headline, ctx, period=data.get("fiscal_year"))
            checks.append({"check": "EV per share cited", "ok": bool(eng.get("ev_per_share")),
                           "detail": f"{eng.get('ev_per_share')} USD/share" if eng.get("ev_per_share") else "missing or uncited"})
            checks.append({"check": "EV basis stated", "ok": bool(data.get("basis")), "detail": str(data.get("basis"))})
            preview = {"ev_per_share_usd": eng.get("ev_per_share"), "vnb_margin": eng.get("vnb_margin")}
        else:
            eng = gp.alt_manager_to_engine(data, _fx_usd)
            _sh = ctx.get("shares") or 0
            headline = (eng.get("alt_de_fwd_total")
                        or ((eng.get("alt_de_ps_fwd") or 0) * _sh if eng.get("alt_de_ps_fwd") and _sh else None))
            _fre_total = (eng.get("alt_fre_fwd_total")
                          or ((eng.get("alt_fre_ps_fwd") or 0) * _sh if eng.get("alt_fre_ps_fwd") and _sh else None))
            checks = ii.reconcile("alt_manager", headline, ctx, period=data.get("fiscal_year"))
            checks.append({"check": "FRE is a full-year figure", "ok": (0.02 <= _fre_total / ctx["market_cap"] <= 0.15) if _fre_total and ctx.get("market_cap") else None,
                           "detail": f"FRE {_fre_total / 1e9:,.2f}bn = {_fre_total / ctx['market_cap']:.1%} of market cap" if _fre_total and ctx.get("market_cap") else "FRE missing"})
            checks.append({"check": "forward period", "ok": ("E" in str(data.get("fiscal_year") or "").upper()) or None,
                           "detail": f"stated for {data.get('fiscal_year')}"})
            checks.append({"check": "P/DE range cited and plausible", "ok": bool(eng.get("alt_pde_multiple")),
                           "detail": f"midpoint {eng.get('alt_pde_multiple')}x ({(data.get('pde_multiple') or {}).get('basis')})"})
            checks.append({"check": "P/FRE range cited and plausible", "ok": bool(eng.get("alt_pfre_multiple")),
                           "detail": f"midpoint {eng.get('alt_pfre_multiple')}x ({(data.get('pfre_multiple') or {}).get('basis')})"})
            checks.append({"check": "FRE below DE", "ok": (_fre_total <= headline * 1.05) if _fre_total and headline else None,
                           "detail": f"FRE {_fre_total} vs DE {headline} (USD, totals or per share x shares)"})
            preview = {k: eng.get(k) for k in ("alt_fre_fwd_total", "alt_de_fwd_total", "alt_fre_ps_fwd", "alt_de_ps_fwd",
                                               "alt_net_accrued_carry_total", "alt_pde_multiple", "alt_pfre_multiple")}
        checks.append(_url_check(_urls))
        return {"basis": "actual" if kind == "embedded_value" else "estimate", "data": data, "company": ctx["company"],
                "fmp_context_usd": ctx, "anchors": anchors, "value_usd": headline, "checks": checks,
                "engine_preview": preview, "ok": all(c["ok"] is not False for c in checks),
                "grounding_urls": out.get("grounding_urls") or [],
                "model": out.get("model") or gp.model_name(), "secs": round(time.time() - t0, 1),
                "built_at": datetime.now(timezone.utc).isoformat(timespec="seconds")}
    if kind == "pipeline":
        # Owner spec, 2026-09-26 (Wave 5): late-stage assets, consensus peak
        # sales, PTRS benchmarks; cited; quarantined until accepted.
        anchors = {"reported_currency": (ctx.get("reported_currency") or "USD"),
                   "revenue_latest_usd_bn": round((ctx.get("revenue") or 0) / 1e9, 2)}
        out = gp.generate(gp.pipeline_prompt(ctx["company"], ticker, anchors), schema=schema,
                          grounded=True, timeout=300.0)
        data = out.get("json")
        if not isinstance(data, dict):
            raise gp.GeminiParseError(f"{ticker}/pipeline: no structured answer")
        data, _urls = gp.canonicalize_citations(data)
        return pipeline_entry(ticker, ctx, data, _urls, model=out.get("model") or gp.model_name(),
                              secs=round(time.time() - t0, 1), grounding_urls=out.get("grounding_urls") or [])
    if kind == "sotp":
        # Owner, 2026-09-22: the SOTP-valued profiles take their segments and
        # the multiple range to adopt from Gemini, cited, then review-gated.
        anchors = _sotp_anchors(ticker, ctx)
        out = gp.generate(gp.sotp_prompt(ctx["company"], ticker, anchors), schema=schema,
                          grounded=True, timeout=300.0)
        data = out.get("json")
        if not isinstance(data, dict):
            raise gp.GeminiParseError(f"{ticker}/sotp: no structured answer")
        data, _urls = gp.canonicalize_citations(data)      # owner, 2026-09-24: no wrappers in the store
        conv, conv_checks = gp.to_engine_assumptions(data, fmp_revenue_fwd_usd=None)
        seg_sum = sum(s["revenue_fwd"] for s in conv.get("segments") or [])
        checks = ii.reconcile("sotp", seg_sum or None, ctx, period=data.get("fiscal_year"))
        # Owner, 2026-09-24 (item 4): segments may not sum to more than the
        # group. The comparison base is the FMP forward consensus revenue for
        # the same year when the anchors carry it, else the latest reported
        # revenue; both in USD like seg_sum. One-sided on purpose: segments
        # summing BELOW the group is eliminations and unallocated items.
        from src.data.valuation_constants import sotp_input_thresholds
        _tol = sotp_input_thresholds()["segment_sum_excess_tolerance"]
        _fwd_bn = anchors.get("revenue_next_fy_usd_bn")
        _group = (float(_fwd_bn) * 1e9 if isinstance(_fwd_bn, (int, float)) and _fwd_bn > 0
                  else (ctx.get("revenue") or None))
        _group_label = "FMP FY+1 consensus revenue" if isinstance(_fwd_bn, (int, float)) and _fwd_bn > 0 else "FMP latest revenue"
        if seg_sum and isinstance(_group, (int, float)) and _group > 0:
            _excess = seg_sum / _group - 1.0
            checks.append({"check": "segment revenue vs group revenue", "ok": _excess <= _tol,
                           "detail": (f"segments sum to {seg_sum / 1e9:.1f}bn USD vs {_group_label} "
                                      f"{_group / 1e9:.1f}bn ({_excess:+.1%}; may not exceed by more than {_tol:.0%})"),
                           "ratio": round(seg_sum / _group, 4)})
        else:
            checks.append({"check": "segment revenue vs group revenue", "ok": None,
                           "detail": "no group revenue to check against"})
        # Owner, 2026-09-24 (item 3): every segment figure must be stated for a
        # year AFTER the latest reported one; an actual standing in fails.
        _latest = ii._year(ctx.get("period"))
        _periods = sorted({str((s.get("revenue_fwd") or {}).get("period")) for s in data.get("segments") or []})
        _bad = [p for p in _periods if _latest and (ii._year(p) or 0) <= _latest]
        checks.append({"check": "segment revenue periods", "ok": (not _bad) if _latest else None,
                       "detail": (f"{', '.join(_periods)} (fiscal_year {data.get('fiscal_year')}); "
                                  + (f"latest reported year is {_latest}; not forward: {', '.join(_bad)}"
                                     if _bad else "all forward of the latest reported year"))})
        checks.append({"check": "segments with a cited multiple range", "ok": len(conv.get("segments") or []) >= 2,
                       "detail": (f"{len(conv.get('segments') or [])} usable; dropped "
                                  f"{conv_checks.get('dropped_segments') or 'none'}")})
        checks.append(_url_check(_urls))
        checks.append(ii.engine_preview_check(conv))
        return {"basis": "estimate", "data": data, "company": ctx["company"], "fmp_context_usd": ctx,
                "anchors": anchors, "value_usd": seg_sum or None, "checks": checks,
                "engine_preview": {"segments": conv.get("segments"), "checks": conv_checks},
                "ok": all(c["ok"] is not False for c in checks),
                "grounding_urls": out.get("grounding_urls") or [],
                "model": out.get("model") or gp.model_name(), "secs": round(time.time() - t0, 1),
                "built_at": datetime.now(timezone.utc).isoformat(timespec="seconds")}
    # Grounded reserve/backlog calls read long filings; 90s (the client default)
    # timed out repeatedly on EOG, Rex and Williams. Two attempts, longer each.
    for attempt, timeout in enumerate((180.0, 300.0)):
        try:
            out = gp.generate(gp.industry_input_prompt(kind, ctx["company"], ticker),
                              schema=schema, grounded=True, timeout=timeout)
            break
        except Exception:                                  # noqa: BLE001
            if attempt:
                raise
    data = out.get("json")
    if not isinstance(data, dict):
        raise gp.GeminiParseError(f"{ticker}/{kind}: no structured answer")
    data, _urls = gp.canonicalize_citations(data)          # owner, 2026-09-24: no wrappers in the store
    value_usd = gp.amount((data or {}).get("value"), ii._fx("USD"))
    period = (data.get("value") or {}).get("period")
    checks = ii.reconcile(kind, value_usd, ctx, period=period, data=data) + [_url_check(_urls)]
    return {
        # Audited actual unless a check says the period is not the latest
        # reported one -- a guidance figure must arrive as an overlay, not as
        # the baseline (owner, 2026-09-20).
        "basis": ("actual" if all(c["ok"] is not False for c in checks
                                  if c["check"] == "latest reported period") else "not_actual"),
        "data": data, "company": ctx["company"], "fmp_context_usd": ctx,
        "value_usd": value_usd, "checks": checks,
        "ok": all(c["ok"] is not False for c in checks),
        "grounding_urls": out.get("grounding_urls") or [],
        "model": out.get("model") or gp.model_name(), "secs": round(time.time() - t0, 1),
        "built_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
    }


def build_overlay(ticker: str, kind: str, base_entry: dict) -> dict:
    """Management guidance for the next year, stored as a delta on the actual."""
    v = (base_entry.get("data") or {}).get("value") or {}
    baseline_txt = f"{v.get('value')} {v.get('currency')} {v.get('scale')} for {v.get('period')}"
    out = gp.generate(gp.industry_overlay_prompt(kind, base_entry.get("company") or ticker,
                                                 ticker, baseline_txt),
                      schema=gp.INDUSTRY_INPUT_SCHEMAS[kind], grounded=True)
    data = out.get("json") or {}
    g = data.get("value") or {}
    usd = ii._fx("USD")
    g_usd, base_usd = gp.amount(g, usd), base_entry.get("value_usd")
    if not g_usd or not base_usd:
        raise ValueError("no cited guidance amount")
    return {"delta_pct": round(g_usd / base_usd - 1.0, 6),
            "guidance_value": g.get("value"), "currency": g.get("currency"), "scale": g.get("scale"),
            "period": g.get("period"), "source_url": g.get("source_url"), "quote": g.get("quote"),
            "note": f"guidance {g.get('period')} vs actual {v.get('period')}",
            "built_at": datetime.now(timezone.utc).isoformat(timespec="seconds")}


def main(argv=None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--kind", choices=ii.KINDS)
    ap.add_argument("--tickers", default="")
    ap.add_argument("--wave", choices=sorted(WAVES))
    ap.add_argument("--force", action="store_true")
    ap.add_argument("--overlay", action="store_true",
                    help="capture management guidance as a delta on the stored actual")
    ap.add_argument("--resolve-urls", action="store_true",
                    help="resolve grounding redirect wrappers on EXISTING entries into canonical_urls "
                         "(reviewed data untouched, acceptances survive)")
    ap.add_argument("--ingest", default="",
                    help="pipeline only: store a verified research file (JSON in the pipeline schema) for the one "
                         "ticker in --tickers as a PENDING entry; the old entry is kept under `previous`")
    ap.add_argument("--no-sources", action="store_true",
                    help="--ingest: skip the primary-source check (10-K, earnings 8-K, transcript)")
    ap.add_argument("--rescore", action="store_true",
                    help="re-run the pipeline rules on EXISTING pipeline entries (data untouched, acceptances survive)")
    ap.add_argument("--profile-sotp", action="store_true",
                    help="build the sotp kind for every pinned ticker whose profile declares SOTP (analyst)")
    a = ap.parse_args(argv)
    if a.ingest:
        t = a.tickers.strip()
        data = json.loads(Path(a.ingest).read_text(encoding="utf-8"))
        gp.PipelineInputs.model_validate(data)                  # the schema the Gemini build answers in
        doc = ii.load() or {"version": 1, "tickers": {}}
        key = ii._key(t)
        old = (doc["tickers"].get(key) or {}).get("pipeline")
        e = pipeline_entry(t, fmp_context(t), data, model="verified research (owner re-check, primary sources)")
        if old:
            e["previous"] = {"built_at": old.get("built_at"), "model": old.get("model"), "value_usd": old.get("value_usd"),
                             "assets": [{"name": x.get("name"), "phase": x.get("phase"), "launch_year": x.get("launch_year"),
                                         "peak": (x.get("peak_sales") or {}).get("value"),
                                         "ptrs": (x.get("ptrs") or {}).get("value")} for x in (old.get("data") or {}).get("assets") or []]}
        # Owner, 2026-10-07: the company's own documents (10-K, earnings 8-K, transcript) read against the input --
        # advisory, stored beside the rules for the reviewer.
        if not a.no_sources:
            try:
                from src.data import pipeline_sources as _ps
                _r = _ps.check(data, _ps.source_texts(t))
                e["primary_sources"] = {
                    "sources": _r["sources"],
                    "assets": [{"name": x["name"], "phase": x["phase"], "verdict": x["verdict"],
                                "stages": {k: v.get("stage") for k, v in x["sources"].items()},
                                "dates": {k: v.get("date") for k, v in x["sources"].items() if v.get("date")}}
                               for x in _r["assets"]],
                    "uncovered_late_stage": [{k: m[k] for k in ("identifier", "stage", "sources")} for m in _r["uncovered_late_stage"]]}
            except Exception as _ex:                       # noqa: BLE001
                e["primary_sources"] = {"error": str(_ex)[:200]}
        doc["tickers"].setdefault(key, {})["pipeline"] = e
        ii.save(doc)
        print(f"  {t:<10} pipeline ingested: ${(e['value_usd'] or 0) / 1e9:,.2f}bn peak, {'OK' if e['ok'] else 'CHECK FAILED'}")
        for c in e["checks"]:
            print(f"      {'PASS' if c['ok'] else ('n/a ' if c['ok'] is None else 'FAIL')} {c['check']}: {str(c['detail'])[:260]}")
        _psrc = e.get("primary_sources") or {}
        for _k, _v in (_psrc.get("sources") or {}).items():
            print(f"      source {_k:10} " + (f"{_v['date']} {_v['url']}" if _v else "not available"))
        for _x in _psrc.get("assets") or []:
            print(f"      source check {_x['name'][:44]:44} input {_x['phase']:9} -> {_x['verdict']}")
        for _m in (_psrc.get("uncovered_late_stage") or [])[:12]:
            print(f"      uncovered in the documents: {_m['identifier']} ({_m['stage']}, {', '.join(_m['sources'])})")
        return 0
    if a.rescore:
        from src.data import pipeline_rules as _pr
        doc = ii.load() or {"version": 1, "tickers": {}}
        want = {ii._key(t.strip()) for t in a.tickers.split(",") if t.strip()}
        for key, kinds in sorted(doc["tickers"].items()):
            e = kinds.get("pipeline")
            if not e or (want and key not in want):
                continue
            new = _pr.score(e.get("data") or {}, key, e.get("company"))
            names = {c["check"] for c in new}
            e["checks"] = [c for c in (e.get("checks") or []) if c.get("check") not in names] + new
            e["ok"] = all(c.get("ok") is not False for c in e["checks"])
            print(f"  {key:<10} pipeline " + " | ".join(f"{c['check']}: {'PASS' if c['ok'] else ('n/a' if c['ok'] is None else 'FAIL')}"
                                                     for c in new), flush=True)
            for c in new:
                if c["ok"] is False:
                    print(f"      - {c['check']}: {c['detail'][:300]}")
        ii.save(doc)
        return 0
    if a.resolve_urls:
        ii.save(resolve_store_urls(ii.load() or {"version": 1, "tickers": {}}))
        return 0
    if a.profile_sotp:
        jobs = [("sotp", t) for t in sotp_profile_tickers()]
        print(f"profiles declaring SOTP (analyst): {len(jobs)} pinned ticker(s): "
              + ", ".join(t for _, t in jobs))
    else:
        jobs = ([(k, t) for k, ts in WAVES[a.wave].items() for t in ts] if a.wave
                else [(a.kind, t.strip()) for t in a.tickers.split(",") if t.strip()])
    if not jobs or any(k is None for k, _ in jobs):
        ap.error("give --wave N, --profile-sotp, or --kind with --tickers")
    doc = ii.load() or {"version": 1, "tickers": {}}
    for kind, t in jobs:
        key = ii._key(t)
        if not a.force and not a.overlay and ((doc["tickers"].get(key) or {}).get(kind)):
            print(f"  {t:<10} {kind:<18} skip (present)")
            continue
        if a.overlay:
            base = (doc["tickers"].get(key) or {}).get(kind)
            if base and base.get("overlay") and not a.force:
                print(f"  {t:<10} {kind:<18} overlay present (use --force to rebuild)")
                continue
            if not base:
                print(f"  {t:<10} {kind:<18} no actual to overlay")
                continue
            if kind in ii.NO_OVERLAY:
                print(f"  {t:<10} {kind:<18} overlay refused (measure is defined by trailing prices)")
                continue
            try:
                base["overlay"] = build_overlay(t, kind, base)
            except Exception as exc:  # noqa: BLE001
                print(f"  {t:<10} {kind:<18} overlay FAILED {type(exc).__name__}: {str(exc)[:100]}")
                continue
            ii.save(doc)
            o = base["overlay"]
            print(f"  {t:<10} {kind:<18} overlay {o['delta_pct']:+.1%} ({o['note']})", flush=True)
            continue
        try:
            e = build_one(t, kind)
        except Exception as exc:  # noqa: BLE001
            print(f"  {t:<10} {kind:<18} FAILED {type(exc).__name__}: {str(exc)[:120]}")
            continue
        doc["tickers"].setdefault(key, {})[kind] = e
        ii.save(doc)
        v = e["data"].get("value") or {}
        print(f"  {t:<10} {kind:<18} {v.get('value')} {v.get('currency')} {v.get('scale')} "
              f"({v.get('period')}) -> ${(e['value_usd'] or 0) / 1e9:,.2f}bn "
              f"{'OK' if e['ok'] else 'CHECK FAILED'} "
              + "; ".join(c["detail"] for c in e["checks"]), flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
