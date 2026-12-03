"""Quality against price (P1-6, owner approved 2026-12-03).

Two compact visuals on the report's Valuation tab that say "cheap or expensive for its quality":

  1. a scatter of the company and its valuation peers, x = one quality measure, y = one valuation multiple;
  2. the company's multiple against its own five-year history (average, +/-1 sd, range).

Owner rules this module keeps:

* The peers are the SAME peers the valuation priced on: the members and values frozen into the run under
  ``dcf_range[ticker].multiples_used.fields[<field>].members_used`` (plan EN8). The peer median quoted in the
  sentence is the engine's own median for that field, never a second figure computed for display.
* No multiple is picked silently: every axis carries its definition, basis, source, peer count and as-of date.
* A point without both values is omitted, and the omission is counted and named.

The axis pairing per profile is defined in ONE place: ``AXIS_PAIRS`` + ``axis_pair_for``.

Quality measures are derived from the fields the comps store already measures, on the same FMP TTM reads
as the multiples (no second source):

    ROE            = P/B / P/E          (price cancels: E/B on the trailing twelve months)
    ROIC           = FMP returnOnInvestedCapitalTTM (the comps store's ``roic`` field)
    revenue growth = mean of the last three annual revenue growth rates (the store's ``growth_avg``)

Pure functions; the only I/O is ``fetch_multiple_history`` (FMP, injectable) and the optional
``load_members`` fallback for runs that predate the member freeze.
"""
from __future__ import annotations

import math
import statistics
from datetime import date
from typing import Callable, Optional

# ── Axis pairing (the one place) ────────────────────────────────────────────

#: quality measure -> definition
QUALITY_DEFS: dict[str, dict] = {
    "roe": {"label": "ROE", "format": "pct",
            "definition": "Return on equity, trailing twelve months, derived as P/B ÷ P/E (FMP TTM ratios)"},
    "roic": {"label": "ROIC", "format": "pct",
             "definition": "Return on invested capital, trailing twelve months (FMP key metrics TTM)"},
    "growth_avg": {"label": "Revenue growth", "format": "pct",
                   "definition": "Mean annual revenue growth over the last three fiscal years (FMP financial growth)"},
}

#: multiple field -> definition
MULTIPLE_DEFS: dict[str, dict] = {
    "pe": {"label": "P/E", "format": "x", "basis": "trailing twelve months",
           "definition": "Price ÷ trailing twelve-month EPS (FMP ratios TTM)"},
    "pb": {"label": "P/B", "format": "x", "basis": "latest reported book",
           "definition": "Price ÷ book value per share, latest reported (FMP ratios TTM)"},
    "ev_ebitda": {"label": "EV/EBITDA", "format": "x", "basis": "trailing twelve months",
                  "definition": "Enterprise value ÷ trailing twelve-month EBITDA (FMP key metrics TTM)"},
    "ev_revenue": {"label": "EV/Revenue", "format": "x", "basis": "trailing twelve months",
                   "definition": "Enterprise value ÷ trailing twelve-month revenue (FMP key metrics TTM)"},
}

#: The pairs a report can show. The subject's own-history chart uses the same multiple.
AXIS_PAIRS: dict[str, dict] = {
    "pe_roe": {"multiple": "pe", "quality": "roe",
               "why": "earnings multiple against the return on the equity those earnings come from"},
    "pb_roe": {"multiple": "pb", "quality": "roe",
               "why": "balance-sheet businesses: book multiple against the return on that book"},
    "ev_ebitda_roic": {"multiple": "ev_ebitda", "quality": "roic",
                       "why": "capital-heavy businesses: enterprise multiple against the return on capital employed"},
    "ev_revenue_growth": {"multiple": "ev_revenue", "quality": "growth_avg",
                          "why": "priced on revenue: sales multiple against how fast the revenue grows"},
}

#: report family (src/data/report_families.py) -> pair. Families not listed follow the profile's anchor field.
_FAMILY_PAIR: dict[str, str] = {
    "Banks": "pb_roe",
    "Insurance": "pb_roe",
    "Property, REITs and holdcos": "pb_roe",
    "Industrials, materials and transport": "ev_ebitda_roic",
    "Energy and resources": "ev_ebitda_roic",
}

#: profile anchor comps field -> pair (families above win)
_ANCHOR_PAIR: dict[str, str] = {
    "pb": "pb_roe",
    "ev_ebitda": "ev_ebitda_roic",
    "ev_ebit": "ev_ebitda_roic",
    "ev_ocf": "ev_ebitda_roic",
    "ev_revenue": "ev_revenue_growth",
}

DEFAULT_PAIR = "pe_roe"

#: A peer regression needs this many peers with both values; fewer and only the medians are compared.
MIN_PEERS_FOR_LINE = 3
#: Within this fraction of the peer line the subject is "on" it.
ON_LINE_BAND = 0.10

#: own-history window, fiscal year-ends
HISTORY_YEARS = 5
#: fewer valid year-ends than this and no average is stated
MIN_HISTORY_POINTS = 3


def axis_pair_for(profile: Optional[str], *, family: Optional[str] = None,
                  anchor_field: Optional[str] = None) -> str:
    """The pair key for a profile: its report family first, then its anchor multiple, else P/E vs ROE."""
    if family is None and profile:
        try:
            from src.data.report_families import report_family_for
            family = report_family_for(profile)
        except Exception:                                  # noqa: BLE001
            family = None
    if family in _FAMILY_PAIR:
        return _FAMILY_PAIR[family]
    if anchor_field is None and profile:
        try:
            from src.data.sector_profiles import profile_anchor_field
            anchor_field = profile_anchor_field(profile)
        except Exception:                                  # noqa: BLE001
            anchor_field = None
    return _ANCHOR_PAIR.get(anchor_field or "", DEFAULT_PAIR)


# ── Small helpers ───────────────────────────────────────────────────────────

def _f(v) -> Optional[float]:
    try:
        x = float(v)
    except (TypeError, ValueError):
        return None
    return x if math.isfinite(x) else None


def _band(field: str) -> tuple[float, float]:
    """The comps store's plausibility band for a field, so the subject is screened like its peers."""
    try:
        from src.data.regional_comps import _BANDS
        if field in _BANDS:
            return _BANDS[field]
    except Exception:                                      # noqa: BLE001
        pass
    return {"roe": (-1.0, 2.0)}.get(field, (-math.inf, math.inf))


def _in_band(field: str, v: Optional[float]) -> Optional[float]:
    if v is None:
        return None
    lo, hi = _band(field)
    return v if lo <= v <= hi else None


def _quality_of(q: str, vals: dict) -> Optional[float]:
    """The quality measure from one name's field values (None when an input is missing)."""
    if q == "roe":
        pe, pb = vals.get("pe"), vals.get("pb")
        if pe is None or pb is None or pe <= 0:
            return None
        return _in_band("roe", pb / pe)
    return vals.get(q)


def _needed_fields(pair: dict) -> list[str]:
    q = pair["quality"]
    fields = [pair["multiple"]] + (["pe", "pb"] if q == "roe" else [q])
    return list(dict.fromkeys(fields))


def fit_line(points: list[tuple[float, float]]) -> Optional[dict]:
    """Ordinary least squares y = a + b x over the peers. None below MIN_PEERS_FOR_LINE or with no x spread."""
    if len(points) < MIN_PEERS_FOR_LINE:
        return None
    xs = [p[0] for p in points]
    ys = [p[1] for p in points]
    mx, my = statistics.fmean(xs), statistics.fmean(ys)
    sxx = sum((x - mx) ** 2 for x in xs)
    if sxx <= 1e-12 * len(xs) * (1.0 + mx * mx):          # no spread in quality (float noise included)
        return None
    b = sum((x - mx) * (y - my) for x, y in points) / sxx
    a = my - b * mx
    ss_tot = sum((y - my) ** 2 for y in ys)
    ss_res = sum((y - (a + b * x)) ** 2 for x, y in points)
    r2 = 1.0 - ss_res / ss_tot if ss_tot > 0 else None
    return {"intercept": a, "slope": b, "r2": r2, "n": len(points)}


def _fmt(v: Optional[float], kind: str) -> str:
    if v is None:
        return "n/a"
    if kind == "pct":
        return f"{v * 100:.0f}%"
    return f"{v:.1f}x"


# ── Peer map ────────────────────────────────────────────────────────────────

def _subject_values(data: dict, ticker: str) -> tuple[dict, dict]:
    """The subject's own field values on the peers' basis (FMP TTM), screened by the same bands; and notes."""
    notes: dict = {}
    pc = (data.get("peer_comparison") or {}).get(ticker) or {}
    row = pc.get(ticker) if isinstance(pc, dict) else None
    row = row if isinstance(row, dict) else {}
    raw = {"pe": _f(row.get("pe_ratio")), "pb": _f(row.get("pb_ratio")), "ev_ebitda": _f(row.get("ev_ebitda")),
           "ev_revenue": _f(row.get("ev_revenue")), "roic": _f(row.get("roic"))}
    g = _three_year_growth(data.get("raw_financials"))
    if g is not None:
        raw["growth_avg"] = g
        notes["growth_avg"] = "subject: mean of its last three annual revenue growth rates (reported financials)"
    vals = {}
    for k, v in raw.items():
        kept = _in_band(k, v)
        if v is not None and kept is None:
            notes[k] = f"subject {k} {v:.4g} is outside the comps plausibility band (not comparable)"
        vals[k] = kept
    return vals, notes


def _three_year_growth(raw_financials) -> Optional[float]:
    """Mean of the last three annual revenue growth rates, the same definition as the store's growth_avg."""
    if not isinstance(raw_financials, dict):
        return None
    rows = []
    for k, v in raw_financials.items():
        if not isinstance(v, dict) or _f(v.get("revenue")) is None:
            continue
        ks = str(k)
        key = ks.split("Ending ")[-1].rstrip(")") if "Ending " in ks else ks
        rows.append((key, _f(v.get("revenue"))))
    rows.sort()
    revs = [r for _, r in rows][-4:]
    if len(revs) < 4:
        return None
    gs = [(b / a - 1.0) for a, b in zip(revs, revs[1:]) if a and a > 0]
    return statistics.fmean(gs) if len(gs) == 3 else None


def _frozen_members(fields_info: dict, field: str) -> list[dict]:
    return [m for m in ((fields_info.get(field) or {}).get("members_used") or []) if isinstance(m, dict)]


def build_peer_map(data: dict, ticker: str, *, run_at: Optional[str] = None,
                   load_members: Optional[Callable] = None) -> Optional[dict]:
    """The quality-vs-price scatter for one ticker of a stored run. None when the run has no valuation.

    Returns {pair, x_axis, y_axis, points: [{ticker, name, quality, multiple, is_subject}], line, subject,
    peer_median, dropped: [{ticker, reason}], dropped_count, sentence, status}.
    """
    dr = (data.get("dcf_range") or {}).get(ticker)
    if not isinstance(dr, dict):
        return None
    profile = dr.get("profile") or (data.get("profile_names") or {}).get(ticker) or data.get("profile_name")
    pair_key = axis_pair_for(profile)
    pair = AXIS_PAIRS[pair_key]
    y_field, q = pair["multiple"], pair["quality"]
    mu = dr.get("multiples_used") or {}
    fields_info = mu.get("fields") or {}
    y_info = fields_info.get(y_field) or {}

    as_of = str(run_at or data.get("end_date") or "")[:10] or None
    members_basis = "frozen with the run"
    # The members and their values per field, as the valuation took them.
    per_field: dict[str, dict[str, float]] = {}
    names: dict[str, str] = {}
    for f in _needed_fields(pair):
        mem = _frozen_members(fields_info, f)
        for m in mem:
            sym = str(m.get("symbol") or "")
            v = _f(m.get("value"))
            if sym and v is not None:
                per_field.setdefault(f, {})[sym] = v
                names.setdefault(sym, m.get("name") or sym)
    # Runs that predate the freeze record the basket key only; read its latest members (said so).
    if not per_field.get(y_field) and y_info.get("key") and load_members is not None:
        try:
            live = load_members(y_info.get("exchange"), y_info.get("basis"), y_info.get("key"),
                                y_info.get("cohort") or "all") or []
        except Exception:                                  # noqa: BLE001
            live = []
        if live:
            from src.data.regional_comps import subject_symbol
            me = subject_symbol(ticker)
            for m in live:
                sym = str(m.get("symbol") or "")
                if not sym or subject_symbol(sym) == me:
                    continue
                for f in _needed_fields(pair):
                    cell = (m.get("metrics") or {}).get(f) or {}
                    v = _f(cell.get("value"))
                    if v is not None and cell.get("in_band"):
                        per_field.setdefault(f, {})[sym] = v
                names.setdefault(sym, m.get("name") or sym)
            members_basis = "latest weekly comps refresh (this run predates the member freeze)"
            as_of = max((str(m.get("computed_at") or "")[:10] for m in live), default=as_of) or as_of

    x_def, y_def = QUALITY_DEFS[q], MULTIPLE_DEFS[y_field]
    engine_median = _f(y_info.get("value"))
    y_axis = {"field": y_field, "label": y_def["label"], "format": y_def["format"], "basis": y_def["basis"],
              "definition": y_def["definition"], "source": "FMP",
              "peer_basket": {"basis": y_info.get("basis"), "key": y_info.get("key"),
                              "exchange": y_info.get("exchange"), "cohort": y_info.get("cohort"),
                              "peer_count": y_info.get("peer_count")},
              "engine_median": engine_median}
    x_axis = {"field": q, "label": x_def["label"], "format": x_def["format"], "definition": x_def["definition"],
              "source": "FMP"}
    out: dict = {"pair": pair_key, "pair_why": pair["why"], "profile": profile, "x_axis": x_axis, "y_axis": y_axis,
                 "as_of": as_of, "members_basis": members_basis, "points": [], "dropped": [], "dropped_count": 0,
                 "line": None, "subject": None, "peer_median": {"multiple": engine_median, "quality": None},
                 "sentence": None, "status": "ok"}

    subj_vals, subj_notes = _subject_values(data, ticker)
    subj_notes = {k: v for k, v in subj_notes.items() if k in _needed_fields(pair)}
    s_y = subj_vals.get(y_field)
    s_q = _quality_of(q, subj_vals)
    subject = {"ticker": ticker, "name": _subject_name(data, ticker) or ticker,
               "quality": round(s_q, 6) if s_q is not None else None,
               "multiple": round(s_y, 4) if s_y is not None else None,
               "is_subject": True, "notes": subj_notes or None}
    if s_y is None or s_q is None:
        subject["missing"] = [lab for lab, v in ((x_def["label"], s_q), (y_def["label"], s_y)) if v is None]
    out["subject"] = subject

    peers = per_field.get(y_field) or {}
    if not peers:
        if not y_info:
            out["status"] = "no_peer_basket"
            out["sentence"] = (f"The valuation did not price a {y_def['label']} off a peer basket, so there is no "
                               "peer set to plot.")
        elif y_info.get("basis") in ("static", "dynamic", "unknown", None):
            out["status"] = "static"
            out["sentence"] = (f"No measured peer basket priced the {y_def['label']}: the valuation used a "
                               f"{y_info.get('basis') or 'default'} figure of {_fmt(engine_median, 'x')}, so there "
                               "is no peer set to plot.")
        else:
            out["status"] = "no_members"
            out["sentence"] = (f"The {y_def['label']} basket's named members were not recorded with this run, so "
                               "there is no peer set to plot.")
        return out

    from src.data.regional_comps import subject_symbol
    me = subject_symbol(ticker)
    pts: list[dict] = []
    for sym, yv in peers.items():
        if subject_symbol(sym) == me:
            continue
        vals = {f: (per_field.get(f) or {}).get(sym) for f in _needed_fields(pair)}
        qv = _quality_of(q, vals)
        if qv is None:
            why = (f"no {x_def['label']} in the valuation's baskets"
                   if q != "roe" else "no ROE (needs both P/E and P/B in the valuation's baskets)")
            out["dropped"].append({"ticker": sym, "name": names.get(sym), "reason": why})
            continue
        pts.append({"ticker": sym, "name": names.get(sym), "quality": round(qv, 6), "multiple": round(yv, 4),
                    "is_subject": False})
    pts.sort(key=lambda p: p["quality"])

    if s_y is not None and s_q is not None:
        out["points"] = pts + [{k: subject[k] for k in ("ticker", "name", "quality", "multiple", "is_subject")}]
    else:
        out["points"] = pts
    out["dropped_count"] = len(out["dropped"])
    out["peer_count_plotted"] = len(pts)
    if pts:
        out["peer_median"]["quality"] = round(statistics.median(p["quality"] for p in pts), 6)

    line = fit_line([(p["quality"], p["multiple"]) for p in pts])
    if line:
        line = {k: (round(v, 6) if isinstance(v, float) else v) for k, v in line.items()}
        if subject.get("quality") is not None and subject.get("multiple") is not None:
            fitted = line["intercept"] + line["slope"] * subject["quality"]
            line["subject_fitted"] = round(fitted, 4)
            line["subject_residual"] = round(subject["multiple"] - fitted, 4)
            line["subject_residual_pct"] = round(subject["multiple"] / fitted - 1.0, 4) if fitted > 0 else None
    out["line"] = line
    out["sentence"] = peer_sentence(out)
    return out


def _subject_name(data: dict, ticker: str) -> Optional[str]:
    pc = ((data.get("peer_comparison") or {}).get(ticker) or {}).get(ticker) or {}
    return pc.get("name") if isinstance(pc, dict) else None


def peer_sentence(pm: dict) -> str:
    """One plain sentence, deterministic, from the map's own numbers."""
    ya, xa = pm["y_axis"], pm["x_axis"]
    s = pm.get("subject") or {}
    med_y = (pm.get("peer_median") or {}).get("multiple")
    med_q = (pm.get("peer_median") or {}).get("quality")
    if s.get("multiple") is None or s.get("quality") is None:
        return (f"The company has no comparable {' or '.join(s.get('missing') or [])} on the peers' basis, so it is "
                f"not placed; the valuation's peer median {ya['label']} is {_fmt(med_y, 'x')}.")
    head = (f"Trades at {_fmt(s['multiple'], 'x')} {ya['label']} vs the valuation's peer median {_fmt(med_y, 'x')}, "
            f"with {xa['label']} {_fmt(s['quality'], xa['format'])} vs {_fmt(med_q, xa['format'])}")
    line = pm.get("line") or {}
    rp = line.get("subject_residual_pct")
    if rp is None:
        if line:
            return head + "."
        return head + f" (too few peers with both values for a peer line: {pm.get('peer_count_plotted', 0)})."
    if abs(rp) <= ON_LINE_BAND:
        where = "on the peer line (priced in line with its quality)"
    elif rp > 0:
        where = f"{abs(rp) * 100:.0f}% above the peer line (expensive for its quality)"
    else:
        where = f"{abs(rp) * 100:.0f}% below the peer line (cheap for its quality)"
    return f"{head}: {where}."


# ── Own history ─────────────────────────────────────────────────────────────

#: multiple field -> (FMP endpoint, row key(s))
_HISTORY_SOURCE: dict[str, tuple[str, tuple[str, ...]]] = {
    "pe": ("ratios", ("priceToEarningsRatio", "priceEarningsRatio")),
    "pb": ("ratios", ("priceToBookRatio", "priceBookValueRatio")),
    "ev_ebitda": ("key-metrics", ("evToEBITDA", "enterpriseValueOverEBITDA")),
    "ev_revenue": ("key-metrics", ("evToSales",)),
}


def history_from_rows(rows, field: str) -> dict:
    """FMP annual rows -> {series (oldest first), excluded}: in-band fiscal year-end readings only."""
    endpoint, keys = _HISTORY_SOURCE[field]
    series, excluded = [], []
    for r in rows if isinstance(rows, list) else []:
        if not isinstance(r, dict):
            continue
        v = next((_f(r.get(k)) for k in keys if _f(r.get(k)) is not None), None)
        d = str(r.get("date") or "")[:10]
        fy = r.get("fiscalYear") or r.get("calendarYear") or (d[:4] if d else None)
        if v is None:
            continue
        if _in_band(field, v) is None:
            excluded.append({"date": d, "fiscal_year": fy, "value": round(v, 4),
                             "reason": "outside the plausibility band (e.g. a loss year)"})
            continue
        series.append({"date": d, "fiscal_year": str(fy) if fy is not None else None, "value": round(v, 4)})
    series.sort(key=lambda p: p["date"])
    return {"series": series[-HISTORY_YEARS:], "excluded": excluded}


def history_stats(series: list[dict], current: Optional[float], field: str) -> dict:
    """avg / sd / min / max over the year-end readings, and where today's multiple sits against them."""
    vals = [p["value"] for p in series if _f(p.get("value")) is not None]
    d = MULTIPLE_DEFS[field]
    out = {"field": field, "label": d["label"], "n": len(vals), "current": current,
           "avg_5y": None, "sd_5y": None, "min": None, "max": None, "z": None, "sentence": None}
    if len(vals) < MIN_HISTORY_POINTS:
        out["sentence"] = (f"Fewer than {MIN_HISTORY_POINTS} usable fiscal year-end {d['label']} readings "
                           f"({len(vals)}), so no five-year average is stated.")
        return out
    avg = statistics.fmean(vals)
    sd = statistics.stdev(vals) if len(vals) > 1 else 0.0
    out.update(avg_5y=round(avg, 4), sd_5y=round(sd, 4), min=round(min(vals), 4), max=round(max(vals), 4))
    rng = f"range {_fmt(min(vals), 'x')}–{_fmt(max(vals), 'x')}"
    if current is None:
        out["sentence"] = (f"Five-year average {d['label']} {_fmt(avg, 'x')} ({rng}); no current reading "
                           "on the same basis.")
        return out
    z = (current - avg) / sd if sd > 0 else None
    out["z"] = round(z, 2) if z is not None else None
    if z is None:
        pos = "level with its average"
    elif abs(z) < 0.5:
        pos = "close to its average"
    else:
        pos = f"{abs(z):.1f} sd {'above' if z > 0 else 'below'} its average"
    out["sentence"] = (f"{d['label']} {_fmt(current, 'x')} against its own {len(vals)}-year average "
                       f"{_fmt(avg, 'x')} ({rng}): {pos}.")
    return out


_HISTORY_CACHE: dict[tuple, dict] = {}


def fetch_multiple_history(ticker: str, field: str, *, current: Optional[float] = None,
                           fetch: Optional[Callable] = None, today: Optional[date] = None) -> dict:
    """The company's own fiscal year-end multiple over the last five years, cached per ticker/field/day.

    `fetch(endpoint, symbol)` returns FMP annual rows; defaults to FMP stable. Never raises.
    """
    if field not in _HISTORY_SOURCE:
        raise ValueError(f"unsupported field {field!r}")
    day = (today or date.today()).isoformat()
    key = (str(ticker).upper(), field, day)
    cached = _HISTORY_CACHE.get(key)
    if cached is None:
        endpoint = _HISTORY_SOURCE[field][0]
        try:
            rows = (fetch or _fmp_annual)(endpoint, _fmp_symbol(ticker))
        except Exception:                                  # noqa: BLE001
            rows = None
        cached = {**history_from_rows(rows, field), "fetched": rows is not None}
        if rows is not None:                                # a failed read is retried, not cached for a day
            if len(_HISTORY_CACHE) > 2000:
                _HISTORY_CACHE.clear()
            _HISTORY_CACHE[key] = cached
    stats = history_stats(cached["series"], current, field)
    d = MULTIPLE_DEFS[field]
    return {"ticker": ticker, **stats, "series": cached["series"], "excluded": cached["excluded"],
            "basis": f"fiscal year-end {d['label']} (FMP {_HISTORY_SOURCE[field][0]}, annual)",
            "current_basis": d["basis"], "as_of": day, "available": bool(cached["series"]),
            "fetch_ok": cached["fetched"]}


def _fmp_symbol(ticker: str) -> str:
    t = str(ticker or "").upper()
    if t.endswith(".HK"):
        return (t.split(".")[0].lstrip("0") or "0").zfill(4) + ".HK"
    return t


def _fmp_annual(endpoint: str, symbol: str):
    from src.tools.api import _STABLE, _fmp_get
    return _fmp_get(f"{_STABLE}/{endpoint}", {"symbol": symbol, "period": "annual", "limit": HISTORY_YEARS}, None)


# ── On-read attachment ──────────────────────────────────────────────────────

def attach_to_payload(payload: dict, *, load_members: Optional[Callable] = None) -> None:
    """data.quality_price[ticker] for every valued ticker of a stored run. Idempotent; never raises; no network."""
    try:
        data = payload.get("data")
        if not isinstance(data, dict):
            return
        tickers = list(data.get("tickers") or []) or ([payload["ticker"]] if payload.get("ticker") else [])
        out = dict(data.get("quality_price") or {}) if isinstance(data.get("quality_price"), dict) else {}
        for t in tickers:
            if t in out:
                continue
            try:
                pm = build_peer_map(data, t, run_at=payload.get("run_at"), load_members=load_members)
            except Exception:                              # noqa: BLE001
                pm = None
            if pm:
                out[t] = pm
        if out:
            data["quality_price"] = out
    except Exception:                                      # noqa: BLE001
        return


__all__ = ["AXIS_PAIRS", "QUALITY_DEFS", "MULTIPLE_DEFS", "axis_pair_for", "build_peer_map", "fit_line",
           "peer_sentence", "history_from_rows", "history_stats", "fetch_multiple_history", "attach_to_payload",
           "_three_year_growth"]
