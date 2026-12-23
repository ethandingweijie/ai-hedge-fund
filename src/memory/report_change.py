"""Since the last report: what moved, and why (trust item 2, owner 2026-12-16).

Built at save time from the two stored runs of one ticker -- no engine re-run, no fetch, no LLM -- and attached to
the report as ``dcf_range[T]["since_last_report"]``, with the run's own ``dcf_range[T]["model_stamp"]``.

Two answers, kept apart so a reader can tell whether the company changed or the model did:

  target bridge   the base 12-month target is spot + capture x (IV - spot), so its move splits exactly into
                  capture x dIV (the value moved), (1 - capture) x dSpot (the price moved) and the remainder
                  (the capture itself moved). Exact arithmetic on stored figures, no estimate.
  drivers         what changed between the runs, each tagged:
                    model    deployed build, owner-set constants, calibration, valuation profile, routing
                    company  the agent's FY+1 estimates, street consensus, management guidance
                    market   share price, peer multiples (comps refresh)
                  These say WHAT changed, not how much each contributed to the IV move: the engine is not re-run
                  per driver. The card says so.

Model changes link to the public changelog (src/data/public_changelog.json) for entries dated between the runs.
Kill switch: REPORT_CHANGE=off.
"""
from __future__ import annotations

import json
import logging
import os
from datetime import datetime, timezone
from pathlib import Path
from typing import Callable, Optional

logger = logging.getLogger(__name__)

CHANGELOG_FILE = Path(__file__).resolve().parents[1] / "data" / "public_changelog.json"

#: an estimate must move by at least this (absolute, e.g. 2pp of growth) to be named
EST_MOVE_ABS = 0.02
#: consensus EPS / price must move by at least this (relative) to be named
REL_MOVE = 0.03
#: a move this small in IV and target reads as unchanged
FLAT = 0.005


def enabled() -> bool:
    return (os.environ.get("REPORT_CHANGE", "on") or "on").strip().lower() not in ("0", "off", "false", "no")


# ── model stamp ──────────────────────────────────────────────────────────────

def model_stamp(dr: dict, commit: Optional[str] = None, *, now: Optional[str] = None) -> dict:
    """The versions that produced this run, in the words the report shows."""
    from src.memory.run_features import _pt_version, deployed_commit
    calib = dr.get("calibration") if isinstance(dr.get("calibration"), dict) else {}
    bridge = dr.get("pt_bridge") if isinstance(dr.get("pt_bridge"), dict) else {}
    return {
        "build": (commit or deployed_commit()),
        "engine": dr.get("_engine_cache_version"),
        "constants": dr.get("param_version"),
        "calibration": calib.get("version_id"),
        "pt_calibration": _pt_version(bridge, {}),
        "profile": dr.get("profile"),
        "routing": (dr.get("routing_trace") or {}).get("winner") if isinstance(dr.get("routing_trace"), dict) else None,
        "stamped_at": now or datetime.now(timezone.utc).isoformat(timespec="seconds"),
    }


# ── changelog ────────────────────────────────────────────────────────────────

def load_changelog(path: Path = CHANGELOG_FILE) -> list[dict]:
    try:
        doc = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return []
    rows = doc.get("entries") if isinstance(doc, dict) else doc
    return sorted([r for r in rows or [] if isinstance(r, dict) and r.get("id") and r.get("date")],
                  key=lambda r: (r["date"], r["id"]), reverse=True)


def _market_matches(entry: dict, market: Optional[str]) -> bool:
    scope = entry.get("markets") or ["all"]
    return "all" in scope or (market is not None and market in scope)


def changelog_between(after: str, upto: str, market: Optional[str], entries: Optional[list[dict]] = None,
                      ticker: Optional[str] = None) -> list[dict]:
    """Entries dated in (after, upto] that apply to the market, newest first. An entry that names tickers applies
    only to those companies."""
    a, b = str(after)[:10], str(upto)[:10]
    t = (ticker or "").upper()
    out = []
    for e in entries if entries is not None else load_changelog():
        names = [str(x).upper() for x in (e.get("tickers") or [])]
        if names and t not in names:
            continue
        if a < e["date"] <= b and _market_matches(e, market):
            out.append({"id": e["id"], "date": e["date"], "kind": e.get("kind", "method"), "title": e.get("title")})
    return out


# ── comparison ───────────────────────────────────────────────────────────────

def _num(v) -> Optional[float]:
    try:
        f = float(v)
    except (TypeError, ValueError):
        return None
    return f if f == f else None


def _pos(v) -> Optional[float]:
    f = _num(v)
    return f if f is not None and f > 0 else None


def _rel(a, b) -> Optional[float]:
    a, b = _pos(a), _pos(b)
    return (b / a - 1.0) if a and b else None


def _pct(v: float) -> str:
    return f"{v * 100:+.1f}%"


def target_bridge(prev: dict, cur: dict) -> Optional[dict]:
    """Split the base 12m target move into value, price and capture parts. None when a figure is missing."""
    t0, t1 = _pos(prev.get("pt_base")), _pos(cur.get("pt_base"))
    v0, v1 = _pos(prev.get("iv_base")), _pos(cur.get("iv_base"))
    s0, s1 = _pos(prev.get("spot")), _pos(cur.get("spot"))
    c = _num(cur.get("capture"))
    if None in (t0, t1, v0, v1, s0, s1) or c is None:
        return None
    from_value = c * (v1 - v0)
    from_price = (1.0 - c) * (s1 - s0)
    return {"target_prev": t0, "target_cur": t1, "change": t1 - t0,
            "from_value": from_value, "from_price": from_price,
            "from_capture": (t1 - t0) - from_value - from_price, "capture": c}


def drivers(prev: dict, cur: dict, prev_stamp: Optional[dict], cur_stamp: Optional[dict],
            comps_refreshed_at: Optional[str] = None) -> list[dict]:
    """What changed between the two runs, each {kind, label}. Model first, then company, then market."""
    out: list[dict] = []
    ps, cs = prev_stamp or {}, cur_stamp or {}

    def add(kind: str, label: str) -> None:
        out.append({"kind": kind, "label": label})

    # model
    if ps.get("build") and cs.get("build") and ps["build"] != cs["build"]:
        add("model", f"Model update deployed (build {ps['build']} → {cs['build']})")
    elif ps.get("engine") is not None and cs.get("engine") is not None and ps["engine"] != cs["engine"]:
        add("model", f"Valuation engine version {ps['engine']} → {cs['engine']}")
    for key, col, label in (("constants", "param_version", "Owner-set valuation constants"),
                            ("calibration", "calibration_version", "Model calibration"),
                            ("pt_calibration", "pt_calibration_version", "Target calibration")):
        a = ps.get(key) if key in ps else prev.get(col)
        b = cs.get(key) if key in cs else cur.get(col)
        if (a or None) != (b or None) and (a or b):
            if a and b:
                add("model", f"{label} {a} → {b}")
            elif b:
                add("model", f"{label} {b} (not recorded on the earlier report)")
            else:
                add("model", f"{label} {a} → none")
    if (prev.get("profile") or None) != (cur.get("profile") or None) and (prev.get("profile") or cur.get("profile")):
        add("model", f"Valuation profile {prev.get('profile') or 'none'} → {cur.get('profile') or 'none'}")

    # company
    for col, label in (("agent_rg_fy1_base", "Our FY+1 revenue growth estimate"),
                       ("agent_em_fy1_base", "Our FY+1 margin estimate"),
                       ("cons_rg_fy1", "Street FY+1 revenue growth"),
                       ("guid_rg_mid", "Management revenue guidance (midpoint)")):
        a, b = _num(prev.get(col)), _num(cur.get(col))
        if a is not None and b is not None and abs(b - a) >= EST_MOVE_ABS:
            add("company", f"{label} {a * 100:.1f}% → {b * 100:.1f}%")
        elif (a is None) != (b is None) and col == "guid_rg_mid":
            add("company", f"{label} {'published' if a is None else 'withdrawn'}")
    for col, label in (("agent_eps_fy1_base", "Our FY+1 EPS estimate"), ("cons_eps_fy1", "Street FY+1 EPS")):
        r = _rel(prev.get(col), cur.get(col))
        if r is not None and abs(r) >= REL_MOVE:
            add("company", f"{label} {_pct(r)}")

    # market
    r = _rel(prev.get("spot"), cur.get("spot"))
    if r is not None and abs(r) >= REL_MOVE:
        add("market", f"Share price {_pct(r)}")
    if comps_refreshed_at and str(prev.get("run_at") or "") < str(comps_refreshed_at) <= str(cur.get("run_at") or ""):
        add("market", f"Peer multiples refreshed {str(comps_refreshed_at)[:10]}")
    return out


def build(prev: dict, cur: dict, *, prev_stamp: Optional[dict], cur_stamp: Optional[dict],
          prev_run_id: Optional[str] = None, comps_refreshed_at: Optional[str] = None,
          changelog: Optional[list[dict]] = None) -> dict:
    """The card's payload. prev / cur are run_features-shaped rows (src.memory.run_features.extract)."""
    iv_move = _rel(prev.get("iv_base"), cur.get("iv_base"))
    bridge = target_bridge(prev, cur)
    tgt_move = _rel(prev.get("pt_base"), cur.get("pt_base"))
    drv = drivers(prev, cur, prev_stamp, cur_stamp, comps_refreshed_at)
    kinds = {d["kind"] for d in drv}
    unchanged = (iv_move is not None and abs(iv_move) < FLAT and (tgt_move is None or abs(tgt_move) < FLAT))
    if unchanged:
        headline = "unchanged"
    elif "model" in kinds and "company" not in kinds:
        headline = "model"
    elif "company" in kinds and "model" not in kinds:
        headline = "company"
    elif kinds >= {"model", "company"}:
        headline = "model_and_company"
    elif kinds == {"market"}:
        headline = "market"
    else:
        headline = "unexplained"
    return {
        "prev_run_id": prev_run_id,
        "prev_run_at": prev.get("run_at"),
        "cur_run_at": cur.get("run_at"),
        "iv_prev": _pos(prev.get("iv_base")), "iv_cur": _pos(cur.get("iv_base")), "iv_move": iv_move,
        "target_move": tgt_move,
        "target_bridge": bridge,
        "drivers": drv,
        "headline": headline,
        "changelog": changelog_between(prev.get("run_at") or "", cur.get("run_at") or "", cur.get("market"),
                                       changelog, ticker=cur.get("ticker")),
        "prev_model": prev_stamp,
        "note": ("Drivers list what changed between the two reports; the model is not re-run per driver, so "
                 "they are not individually sized. The target split is exact."),
    }


# ── save-time hook ───────────────────────────────────────────────────────────

def _features(run_id: str, ticker: str, payload: dict, run_at: str) -> Optional[dict]:
    from src.memory.run_features import extract
    data = payload.get("data") or {}
    dr = (data.get("dcf_range") or {}).get(ticker) or {}
    if not dr:
        return None
    scen = (data.get("scenario_analysis") or {}).get(ticker)
    try:
        return extract(run_id or "prev", ticker, dr, scen, run_at=run_at,
                       price_at_run=(data.get("current_prices") or {}).get(ticker))
    except Exception:                                   # noqa: BLE001
        return None


def _prev_stamp_from_ledger(ticker: str, prev_run_at: str) -> Optional[dict]:
    """Older reports carry no model_stamp: take the deployed build from the run_features row recorded with it
    (within an hour of the report)."""
    try:
        from src.data import db
        from src.monitoring.canary import _commit_of
        row = db.query_one("SELECT run_at, engine_version, param_version, calibration_version, "
                           "pt_calibration_version FROM run_features WHERE ticker = ? AND run_at <= ? "
                           "AND cache_copy = 0 ORDER BY run_at DESC LIMIT 1", [ticker, str(prev_run_at)])
    except Exception:                                   # noqa: BLE001
        return None
    if not row:
        return None
    get = (lambda k, i: row[k]) if hasattr(row, "keys") else (lambda k, i: row[i])
    try:
        lag = (datetime.fromisoformat(str(prev_run_at)[:19]) - datetime.fromisoformat(str(get("run_at", 0))[:19]))
        if abs(lag.total_seconds()) > 3600:
            return None
    except ValueError:
        return None
    return {"build": _commit_of(get("engine_version", 1)), "constants": get("param_version", 2),
            "calibration": get("calibration_version", 3), "pt_calibration": get("pt_calibration_version", 4)}


def attach(run_id: str, ticker: str, result: dict, prev_row: Optional[dict], *,
           run_at: Optional[str] = None,
           comps_at: Optional[Callable[[Optional[str]], Optional[str]]] = None) -> bool:
    """Stamp the current run and, when a previous report exists, attach since_last_report. Never raises."""
    if not enabled():
        return False
    try:
        t = ticker.upper()
        data = result.get("data") or {}
        dr = (data.get("dcf_range") or {}).get(t)
        if not isinstance(dr, dict) or not dr:
            return False
        now = run_at or datetime.now(timezone.utc).isoformat(timespec="seconds")
        dr["model_stamp"] = model_stamp(dr, now=now)
        if not prev_row:
            return True
        prev_payload = json.loads(prev_row.get("full_result_json") or "{}")
        prev_at = str(prev_row.get("run_at") or "")
        prev = _features(prev_row.get("run_id"), t, prev_payload, prev_at)
        cur = _features(run_id, t, result, now)
        if not prev or not cur:
            return True
        prev_dr = ((prev_payload.get("data") or {}).get("dcf_range") or {}).get(t) or {}
        prev_stamp = prev_dr.get("model_stamp") or _prev_stamp_from_ledger(t, prev_at)
        comps = None
        if comps_at is not None:
            try:
                comps = comps_at(cur.get("market"))
                comps = str(comps) if comps else None
            except Exception:                           # noqa: BLE001
                comps = None
        dr["since_last_report"] = build(prev, cur, prev_stamp=prev_stamp, cur_stamp=dr["model_stamp"],
                                        prev_run_id=prev_row.get("run_id"), comps_refreshed_at=comps)
        return True
    except Exception as exc:                            # noqa: BLE001
        logger.warning("[report-change] %s: skipped: %s", ticker, exc)
        return False
