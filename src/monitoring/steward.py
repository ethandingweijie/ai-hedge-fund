"""Valuation steward (owner, 2026-12-02): the daily pass that keeps inputs fresh, remembers what it found, and queues
the value-changing fixes for the owner.

It sits on top of what already watches accuracy instead of repeating it:

  * the 23:30 UTC health report (src/monitoring/prod_health.py), which also carries the 22:30 canary
    (golden replay on the deployed code + unexplained live IV moves): every warn / fail check becomes a ledger issue;
  * the latest published run of every ticker (web_runs): the per-report defects a customer would see.

Three tiers, decided by the owner on 2026-12-01:

1. **Data hygiene -- automatic.** Keeps inputs fresh; never changes a method or a published value.
     tdnet_capture   save each covered Tokyo name's 決算短信 forecast + filed facts before TDnet's ~31-day window drops it
     comps_refresh   re-run a market's comps refresh when it is older than the health report's warn age (8 days)
     xmkt_refresh    refresh the cross-market baskets when they are stale, or when no through-cycle basket member
                     carries its through-cycle P/E yet (the memory P/E (norm) leg needs it: D-new-5)
2. **Memory.** `steward_issues` is the ledger: one row per finding, keyed by a fingerprint. A finding seen before is
   not new; one that was resolved and comes back is a REGRESSION; one the owner settled is never raised again
   (`settle()`, or a rule in src/data/steward_settled.json).
3. **Value-changing fixes -- owner approval.** When a published report was priced on an input that has since been
   cleared (static multiples while that market's comps were stale and are fresh now, the macro regime's LLM fallback,
   a run with no valuation, a high-severity material filing since the report (the filing watcher), or a shipped fix
   declared in src/data/steward_revalue_scopes.json), the steward queues a
   re-valuation proposal with the published numbers as "before". Nothing runs until the owner approves; an approved
   proposal enqueues the standard pipeline (no new method, every gate still applies), and the next pass records the
   new run as "after" and flags a target move beyond 20% for review.

4. **Holdco templates** (src/monitoring/holdco_refresh.py, nightly): review-due issues, a monthly re-measurement of
   every look-through template's holdco discount, and Korean rebuilds from DART; changes are `template_update`
   proposals whose approval accepts a versioned overlay (src/data/holdco_template_store.py), never a file edit.

5. **Captive finance inputs** (src/monitoring/captive_refresh.py, nightly): a newer fiscal year of the Toyota / Honda
   captive balance sheet behind the segment SOTP's captive row is read, validated and raised as a
   `captive_input_update` proposal whose approval accepts a versioned overlay (src/data/captive_input_store.py); a
   parse / validation failure is an issue, and an input more than 300 days older than the segment note is a
   `captive_input_stale` issue (the engine leaves that row unpriced).

Kill switches: STEWARD=off (everything), STEWARD_HYGIENE=off, STEWARD_PROPOSALS=off, STEWARD_HOLDCO_REFRESH=off,
STEWARD_CAPTIVE_REFRESH=off. Never raises from run_steward():
an action or detector that fails is recorded as a finding, so the steward cannot become a silent failure itself.
"""
from __future__ import annotations

import hashlib
import json
import logging
import os
import re
import uuid
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Callable, Optional

from src.monitoring.prod_health import FAIL, OK, UNKNOWN, WARN, _now, _parse_ts, _row_get

logger = logging.getLogger(__name__)

ROOT = Path(__file__).resolve().parents[2]
SETTLED_PATH = ROOT / "src" / "data" / "steward_settled.json"
SCOPES_PATH = ROOT / "src" / "data" / "steward_revalue_scopes.json"

#: latest published run per ticker inside this window is what the per-report detectors read.
RUN_WINDOW_DAYS = 30
MAX_TICKERS = 400
#: TDnet capture: tickers per day (each is one TDnet listing lookup plus at most one XBRL zip).
MAX_TDNET_CAPTURE = 150
#: approvals beyond this many re-runs per UTC day are refused (cost guard).
MAX_RERUNS_PER_DAY = int(os.environ.get("STEWARD_MAX_RERUNS_PER_DAY", "10") or 10)
#: a re-valuation that moves the base target more than this is flagged for the owner.
REVIEW_MOVE = 0.20
#: outlier: base IV more than 3x, or less than 1/3, of the price (the pre-launch sweep's test).
OUTLIER_HI, OUTLIER_LO = 2.0, -0.667

SEV_REGRESSION, SEV_FAIL, SEV_WARN, SEV_INFO = "regression", "fail", "warn", "info"
_SEV_RANK = {SEV_INFO: 0, SEV_WARN: 1, SEV_FAIL: 2, SEV_REGRESSION: 3}


def _flag(name: str, default: str = "on") -> bool:
    return os.environ.get(name, default).strip().lower() not in ("0", "off", "false", "no")


def enabled() -> bool:
    return _flag("STEWARD")


def hygiene_enabled() -> bool:
    return enabled() and _flag("STEWARD_HYGIENE")


def proposals_enabled() -> bool:
    return enabled() and _flag("STEWARD_PROPOSALS")


def _iso(dt: Optional[datetime] = None) -> str:
    return (dt or _now()).isoformat(timespec="seconds")


# ── tables ─────────────────────────────────────────────────────────────────

def _ddl() -> list[str]:
    from src.data import db
    pk = "BIGSERIAL PRIMARY KEY" if db.is_postgres() else "INTEGER PRIMARY KEY AUTOINCREMENT"
    return [
        "CREATE TABLE IF NOT EXISTS steward_issues (fingerprint TEXT PRIMARY KEY, kind TEXT NOT NULL, ticker TEXT, "
        "title TEXT NOT NULL, severity TEXT NOT NULL, status TEXT NOT NULL, evidence_json TEXT, first_seen TEXT NOT NULL, "
        "last_seen TEXT NOT NULL, seen_count INTEGER NOT NULL DEFAULT 1, regressions INTEGER NOT NULL DEFAULT 0, "
        "resolved_at TEXT, note TEXT)",
        f"CREATE TABLE IF NOT EXISTS steward_actions (id {pk}, at TEXT NOT NULL, action TEXT NOT NULL, "
        "target TEXT, outcome TEXT NOT NULL, detail_json TEXT)",
        "CREATE TABLE IF NOT EXISTS steward_proposals (id TEXT PRIMARY KEY, created_at TEXT NOT NULL, ticker TEXT NOT NULL, "
        "kind TEXT NOT NULL, status TEXT NOT NULL, causes_json TEXT NOT NULL, before_json TEXT, after_json TEXT, "
        "decided_at TEXT, decided_by TEXT, note TEXT, run_id TEXT)",
        f"CREATE TABLE IF NOT EXISTS steward_digests (id {pk}, generated_at TEXT NOT NULL, status TEXT NOT NULL, "
        "digest_json TEXT NOT NULL)",
    ]


def ensure_tables() -> None:
    from src.data import db
    for ddl in _ddl():
        db.ensure_table(ddl)


def _log_action(action: str, target: Optional[str], outcome: str, detail: Optional[dict] = None) -> dict:
    from src.data import db
    rec = {"at": _iso(), "action": action, "target": target, "outcome": outcome, "detail": detail or {}}
    try:
        db.execute("INSERT INTO steward_actions (at, action, target, outcome, detail_json) VALUES (?, ?, ?, ?, ?)",
                   [rec["at"], action, target, outcome, json.dumps(detail or {}, default=str)])
    except Exception as exc:                               # noqa: BLE001
        logger.warning("steward: action log failed: %s", exc)
    return rec


# ── findings ───────────────────────────────────────────────────────────────

def finding(kind: str, title: str, *, ticker: Optional[str] = None, key: Optional[str] = None,
            severity: str = SEV_WARN, evidence: Optional[dict] = None) -> dict:
    """One detector result. The fingerprint is kind + ticker + key, so the same defect on the same name is one issue
    however many nights it is seen; the evidence (numbers, run ids) is refreshed on each sighting."""
    raw = "|".join([kind, (ticker or "").upper(), key or ""])
    return {"fingerprint": hashlib.sha1(raw.encode("utf-8")).hexdigest()[:20], "kind": kind,
            "ticker": (ticker or None) and ticker.upper(), "key": key, "title": title, "severity": severity,
            "evidence": evidence or {}}


def _exchange_of(ticker: str) -> str:
    t = (ticker or "").upper()
    for suf, ex in ((".HK", "HKSE"), (".SI", "SES"), (".T", "JPX"), (".KS", "KSC"), (".KQ", "KSC"),
                    (".SS", "SHH"), (".SZ", "SHZ")):
        if t.endswith(suf):
            return ex
    return "US"


def _num(v) -> Optional[float]:
    try:
        f = float(v)
    except (TypeError, ValueError):
        return None
    return f if f == f else None


def run_view(run_id: str, ticker: str, run_at: str, payload: dict) -> dict:
    """The numbers a customer sees on one published run, plus the traces of the inputs it was priced on."""
    data = (payload or {}).get("data", payload or {}) or {}
    dr = (data.get("dcf_range") or {}).get(ticker) or (data.get("dcf_range") or {}).get(ticker.upper())
    view = {"run_id": run_id, "ticker": ticker.upper(), "run_at": run_at, "valued": False}
    if not isinstance(dr, dict):
        return view
    base = dr.get("base") or {}
    pb = dr.get("pt_bridge") or {}
    iv = _num(base.get("intrinsic_value"))
    spot = _num(pb.get("spot"))
    rs = dr.get("rating_state") or {}
    mu = dr.get("multiples_used") or {}
    static = sorted(f for f, m in (mu.get("fields") or {}).items() if isinstance(m, dict) and m.get("basis") == "static")
    flags = [str(f) for f in (base.get("forward_flags") or [])]
    regime = data.get("macro_regime") or {}
    view.update({
        "valued": iv is not None,
        "iv": iv, "spot": spot,
        "target": _num((dr.get("12m_targets") or {}).get("base")) or _num(((pb.get("scenarios") or {}).get("base") or {}).get("target")),
        "currency": dr.get("reported_currency") or (dr.get("financials_used") or {}).get("currency"),
        "profile": dr.get("profile"),
        "rating_state": rs.get("state"), "rating_code": rs.get("code"), "rating_reason": rs.get("reason"),
        "dispersion": _num((base.get("leg_dispersion") or {}).get("ratio")),
        "static_fields": static or (["all fields"] if mu.get("no_peer_multiples") else []),
        "filing_flags": [f for f in flags if f.startswith("Filed-figure check")],
        "macro_fallback": "LLM fallback" in str(regime.get("regime_notes") or ""),
        "flags": flags[:40],
    })
    return view


def run_findings(v: dict, range_cap: float) -> list[dict]:
    """Per-report defects on the latest published run of one ticker."""
    t, ev = v["ticker"], {"run_id": v["run_id"], "run_at": v["run_at"]}
    if not v.get("valued"):
        return [finding("no_valuation", f"{t}: the latest report has no valuation", ticker=t, severity=SEV_FAIL, evidence=ev)]
    out = []
    withheld = v.get("rating_state") == "unrated"
    if withheld:
        out.append(finding("withheld", f"{t}: valuation withheld ({v.get('rating_code')})", ticker=t, key=v.get("rating_code"),
                           severity=SEV_INFO, evidence={**ev, "reason": str(v.get("rating_reason") or "")[:300]}))
    if v.get("dispersion") is not None and v["dispersion"] > range_cap and not withheld:
        out.append(finding("range_only", f"{t}: methods disagree {v['dispersion']:.1f}x, published as a range",
                           ticker=t, severity=SEV_INFO, evidence={**ev, "dispersion": v["dispersion"], "profile": v.get("profile")}))
    if v.get("iv") and v.get("spot") and not withheld:
        gap = v["iv"] / v["spot"] - 1.0
        if gap > OUTLIER_HI or gap < OUTLIER_LO:
            out.append(finding("outlier", f"{t}: base IV {gap:+.0%} vs price ({v.get('profile')})", ticker=t,
                               severity=SEV_WARN, evidence={**ev, "iv": v["iv"], "spot": v["spot"], "profile": v.get("profile")}))
    if v.get("static_fields"):
        out.append(finding("static_multiples", f"{t}: priced {', '.join(v['static_fields'])} on the static table",
                           ticker=t, severity=SEV_WARN, evidence={**ev, "fields": v["static_fields"]}))
    if v.get("macro_fallback"):
        out.append(finding("macro_fallback", f"{t}: macro regime was the LLM fallback default", ticker=t,
                           severity=SEV_WARN, evidence=ev))
    for f in v.get("filing_flags") or []:
        field = (re.search(r"\(([^)]+)\)", f) or [None, "field"])[1]
        out.append(finding("filing_check", f"{t}: {f[:160]}", ticker=t, key=field, severity=SEV_WARN, evidence={**ev, "flag": f}))
    return out


_DRIFT_ITEM = re.compile(r"^([A-Z0-9][A-Z0-9.\-]{0,14}): IV ")


def health_findings(report: Optional[dict]) -> list[dict]:
    """The latest health report's warn / fail checks (it already carries the canary). Unexplained live IV moves
    become one issue per ticker; everything else one issue per check."""
    if not report:
        return [finding("health_missing", "no production health report in the last 30h", severity=SEV_WARN)]
    out = []
    for c in report.get("checks") or []:
        st = c.get("status")
        if st not in (WARN, FAIL):
            continue
        if c.get("id") == "canary_live_drift":
            for it in c.get("items") or []:
                m = _DRIFT_ITEM.match(str(it))
                if m:
                    out.append(finding("unexplained_drift", f"unexplained IV move: {it[:160]}", ticker=m.group(1),
                                       key=str(it)[len(m.group(0)):].split("(")[0].strip()[:40],
                                       severity=SEV_WARN, evidence={"item": it}))
            continue
        if c.get("id") in ("static_multiples", "runs_window"):
            continue                                         # per-report detectors cover these per ticker
        out.append(finding(f"health:{c.get('id')}", f"{c.get('id')}: {c.get('summary')}", key=st,
                           severity=SEV_FAIL if st == FAIL else SEV_WARN,
                           evidence={"items": (c.get("items") or [])[:10]}))
    return out


def latest_health_report(max_age_h: float = 30.0) -> Optional[dict]:
    from src.data import db
    try:
        row = db.query_one("SELECT generated_at, report_json FROM prod_health_reports ORDER BY id DESC LIMIT 1")
    except Exception:                                      # noqa: BLE001 -- the table exists after the first report
        return None
    if not row:
        return None
    at = _parse_ts(_row_get(row, "generated_at", 0))
    if at is None or (_now() - at).total_seconds() > max_age_h * 3600:
        return None
    try:
        return json.loads(_row_get(row, "report_json", 1) or "{}")
    except (TypeError, ValueError):
        return None


# ── settled decisions ──────────────────────────────────────────────────────

def load_settled_rules(path: Path = SETTLED_PATH) -> list[dict]:
    try:
        return list((json.loads(path.read_text(encoding="utf-8")) or {}).get("rules") or [])
    except Exception:                                      # noqa: BLE001
        return []


def settled_by_rule(f: dict, rules: list[dict]) -> Optional[dict]:
    """A rule matches on every field it names (kind, ticker, key); a rule naming only a kind settles it everywhere."""
    for r in rules:
        m = r.get("match") or {}
        if not m:
            continue
        if all(str(f.get(k) or "").upper() == str(v or "").upper() for k, v in m.items()):
            return r
    return None


# ── the ledger ─────────────────────────────────────────────────────────────

def reconcile_ledger(findings: list[dict], *, covered: Callable[[dict], bool], rules: Optional[list] = None,
                     now: Optional[str] = None) -> dict:
    """Upsert this pass's findings into steward_issues.

    new          never seen before (and not settled by a rule)
    regression   seen before, resolved, and back
    resolved     open before, not seen now, and `covered(issue)` says this pass looked (a ticker with no run in the
                 window is not evidence that its defect went away)
    settled      matched a settled row or rule: recorded, never raised"""
    from src.data import db
    now = now or _iso()
    rules = load_settled_rules() if rules is None else rules
    seen: set[str] = set()
    new, regressions, settled, still = [], [], [], []
    for f in findings:
        fp = f["fingerprint"]
        if fp in seen:
            continue
        seen.add(fp)
        row = db.query_one("SELECT status, seen_count, regressions FROM steward_issues WHERE fingerprint = ?", [fp])
        rule = settled_by_rule(f, rules)
        ev = json.dumps(f.get("evidence") or {}, default=str)
        if row is None:
            status = "settled" if rule else "open"
            db.execute("INSERT INTO steward_issues (fingerprint, kind, ticker, title, severity, status, evidence_json, "
                       "first_seen, last_seen, seen_count, regressions, note) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, 1, 0, ?)",
                       [fp, f["kind"], f.get("ticker"), f["title"][:400], f["severity"], status, ev, now, now,
                        (rule or {}).get("note")])
            (settled if rule else new).append(f)
            continue
        status = _row_get(row, "status", 0)
        if status == "settled" or rule:
            db.execute("UPDATE steward_issues SET last_seen = ?, seen_count = seen_count + 1, evidence_json = ?, "
                       "status = 'settled' WHERE fingerprint = ?", [now, ev, fp])
            settled.append(f)
        elif status == "resolved":
            db.execute("UPDATE steward_issues SET last_seen = ?, seen_count = seen_count + 1, regressions = regressions + 1, "
                       "status = 'open', resolved_at = NULL, evidence_json = ?, title = ?, severity = ? WHERE fingerprint = ?",
                       [now, ev, f["title"][:400], f["severity"], fp])
            regressions.append({**f, "severity": SEV_REGRESSION})
        else:
            db.execute("UPDATE steward_issues SET last_seen = ?, seen_count = seen_count + 1, evidence_json = ?, title = ?, "
                       "severity = ? WHERE fingerprint = ?", [now, ev, f["title"][:400], f["severity"], fp])
            still.append(f)
    resolved = []
    for r in db.query("SELECT fingerprint, kind, ticker, title FROM steward_issues WHERE status = 'open'") or []:
        fp = _row_get(r, "fingerprint", 0)
        if fp in seen:
            continue
        issue = {"fingerprint": fp, "kind": _row_get(r, "kind", 1), "ticker": _row_get(r, "ticker", 2),
                 "title": _row_get(r, "title", 3)}
        if covered(issue):
            db.execute("UPDATE steward_issues SET status = 'resolved', resolved_at = ? WHERE fingerprint = ?", [now, fp])
            resolved.append(issue)
    return {"new": new, "regressions": regressions, "resolved": resolved, "settled": settled, "open": still}


def settle(fingerprint: str, note: str, by: str = "owner") -> bool:
    """The owner's decision: this issue is known and accepted; it is recorded and never raised again."""
    from src.data import db
    ensure_tables()
    n = db.execute("UPDATE steward_issues SET status = 'settled', note = ? WHERE fingerprint = ?",
                   [f"{by} {_iso()[:10]}: {note}"[:1000], fingerprint])
    return bool(n)


def reopen(fingerprint: str) -> bool:
    from src.data import db
    ensure_tables()
    return bool(db.execute("UPDATE steward_issues SET status = 'open', resolved_at = NULL WHERE fingerprint = ?", [fingerprint]))


# ── published runs ─────────────────────────────────────────────────────────

def latest_runs(days: int = RUN_WINDOW_DAYS, limit: int = MAX_TICKERS) -> list[dict]:
    """The newest non-checkpoint run per ticker inside the window (ids only; payloads load one at a time)."""
    from src.data import db
    lo = (_now() - timedelta(days=days + 1)).replace(tzinfo=None).isoformat()
    rows = db.query("SELECT run_id, ticker, run_at FROM web_runs WHERE is_checkpoint = 0 AND run_at >= ? "
                    "ORDER BY run_at DESC", [lo]) or []
    out, seen = [], set()
    for r in rows:
        t = str(_row_get(r, "ticker", 1) or "").upper()
        if not t or t in seen:
            continue
        seen.add(t)
        out.append({"run_id": _row_get(r, "run_id", 0), "ticker": t, "run_at": str(_row_get(r, "run_at", 2))})
        if len(out) >= limit:
            break
    return out


def load_payload(run_id: str) -> dict:
    from src.data import db
    row = db.query_one("SELECT full_result_json FROM web_runs WHERE run_id = ?", [run_id])
    try:
        return json.loads(_row_get(row, "full_result_json", 0) or "{}") if row else {}
    except (TypeError, ValueError):
        return {}


# ── tier 1: data hygiene (automatic) ───────────────────────────────────────

def covered_jp_tickers(days: int = 180) -> list[str]:
    from src.markets import japan
    names: set[str] = set()
    try:
        pins = json.loads((ROOT / "src" / "markets" / "japan_profile_pins.json").read_text(encoding="utf-8"))
        names.update(k for k in (pins.get("pins") or pins) if isinstance(k, str) and not k.startswith("_"))
    except Exception:                                      # noqa: BLE001
        pass
    try:
        names.update(r["ticker"] for r in latest_runs(days=days, limit=2000))
    except Exception as exc:                               # noqa: BLE001 -- the pins alone still get captured
        logger.info("steward: covered tickers from runs unavailable: %s", exc)
    out = []
    for t in sorted(names):
        try:
            if japan.is_jp_ticker(t):
                out.append(japan.to_canonical(t))
        except Exception:                                  # noqa: BLE001
            continue
    return sorted(set(out))[:MAX_TDNET_CAPTURE]


def hygiene_tdnet(tickers: Optional[list[str]] = None, *, forecast_fn=None, facts_fn=None) -> dict:
    """Save each covered Tokyo name's latest 決算短信 forecast and filed facts (both stores skip a filing they hold)."""
    from src.filings import phase, tdnet_forecast
    if forecast_fn is None:
        forecast_fn = lambda t: tdnet_forecast.latest_forecast(t, use_memory=False, timeout_s=25.0)  # noqa: E731
    if facts_fn is None:
        facts_fn = lambda t: phase.facts_for_jp(t, None) if phase.enabled() else None  # noqa: E731
    tickers = covered_jp_tickers() if tickers is None else tickers
    got_fc, got_facts, failed = [], [], []
    for t in tickers:
        try:
            fc = forecast_fn(t)
            if fc:
                got_fc.append(f"{t} FY{str(fc.get('fy_end') or '')[:7]} {fc.get('filing_date') or ''}".strip())
            rec = facts_fn(t)
            if rec:
                got_facts.append(f"{t} {rec.get('period_end') or ''} ({rec.get('cache')})")
        except Exception as exc:                           # noqa: BLE001
            failed.append(f"{t}: {type(exc).__name__}: {str(exc)[:120]}")
    res = {"tickers": len(tickers), "forecasts": len(got_fc), "facts": len(got_facts), "failed": failed[:20],
           "sample": got_fc[:10]}
    _log_action("tdnet_capture", None, "fail" if failed and not got_fc else "ok", res)
    return res


def _xmkt_needs_tc() -> bool:
    """True when the through-cycle P/E is on and no member of a through-cycle basket carries pe_tc yet."""
    from src.data import db, through_cycle_pe as tc
    from src.data.regional_comps import CROSS_MARKET_EXCHANGE
    if not tc.enabled():
        return False
    rows = db.query("SELECT key, metrics_json FROM regional_comps_members WHERE exchange = ?", [CROSS_MARKET_EXCHANGE]) or []
    tc_rows = [r for r in rows if _row_get(r, "key", 0) in tc.BASKETS]
    if not tc_rows:
        return True
    for r in tc_rows:
        try:
            if tc.FIELD in (json.loads(_row_get(r, "metrics_json", 1) or "{}") or {}):
                return False
        except (TypeError, ValueError):
            continue
    return True


def _xmkt_missing_baskets() -> list[str]:
    """Cross-market baskets defined in code with a member that has no row in the store under that basket: a new
    basket before any fetch, or (connector sweep 2026-12-04) a basket whose membership changed in code -- its new
    members are otherwise unpriced until the weekly refresh, and a basket under its floor falls back silently."""
    from src.data import db
    from src.data import regional_comps as rc
    try:
        rc._ensure_table()
        rows = db.query("SELECT DISTINCT key, symbol FROM regional_comps_members WHERE exchange = ? AND level = 'profile'",
                        [rc.CROSS_MARKET_EXCHANGE]) or []
    except Exception:                                      # noqa: BLE001
        return []
    have = {(str(_row_get(r, "key", 0)), str(_row_get(r, "symbol", 1)).upper()) for r in rows}
    return sorted(b for b, spec in rc.CROSS_MARKET_BASKETS.items() if (spec or {}).get("symbols")
                  and any((b, str(s).upper()) not in have for s in spec["symbols"]))


def hygiene_comps(*, refresh_market=None, refresh_xmkt=None, age_fn=None, xmkt_age_fn=None,
                  needs_tc=None, missing_fn=None, warn_days: Optional[float] = None) -> list[dict]:
    """Re-run a stale market's comps refresh (older than the health report's warn age) and the cross-market baskets."""
    from src.data import regional_comps as rc
    from src.monitoring.prod_health import COMPS_WARN_DAYS
    warn_days = COMPS_WARN_DAYS if warn_days is None else warn_days
    refresh_market = refresh_market or rc.refresh_regional_comps
    refresh_xmkt = refresh_xmkt or rc.refresh_cross_market_baskets
    age_fn = age_fn or rc.latest_refresh_age_days
    needs_tc = needs_tc or _xmkt_needs_tc
    out = []
    for ex in rc.EXCHANGES:                                  # HKSE before SES: the SES pass excludes HK primaries
        try:
            age = age_fn(ex)
        except Exception:                                  # noqa: BLE001
            age = None
        if age is not None and age <= warn_days:
            continue
        try:
            res = refresh_market(ex)
            ok = isinstance(res, dict) and not res.get("error")
            out.append(_log_action("comps_refresh", ex, "ok" if ok else "fail",
                                   {"age_days": age, "result": {k: res.get(k) for k in list(res)[:8]} if isinstance(res, dict) else str(res)}))
        except Exception as exc:                           # noqa: BLE001
            out.append(_log_action("comps_refresh", ex, "fail", {"age_days": age, "error": f"{type(exc).__name__}: {exc}"[:300]}))
    try:
        if xmkt_age_fn is None:
            from src.data import db
            row = db.query_one("SELECT MAX(computed_at) AS newest FROM regional_comps_members WHERE exchange = ?",
                               [rc.CROSS_MARKET_EXCHANGE])
            xt = _parse_ts(_row_get(row, "newest", 0)) if row else None
            xage = (_now() - xt).total_seconds() / 86400 if xt else None
        else:
            xage = xmkt_age_fn()
        missing = (missing_fn or _xmkt_missing_baskets)()
        why = (("stale" if (xage is None or xage > warn_days) else None)
               or ("through-cycle P/E missing" if needs_tc() else None)
               # Owner, 2026-12-02 (Mitsui segment SOTP read JPY 0 on every row): a basket added in code has no rows
               # until the weekly refresh; fetch it the next night instead.
               or (f"basket(s) not in the store: {', '.join(missing[:5])}" if missing else None))
        if why:
            n = refresh_xmkt()
            out.append(_log_action("xmkt_refresh", rc.CROSS_MARKET_EXCHANGE, "ok" if n else "fail",
                                   {"why": why, "age_days": xage, "rows": n}))
    except Exception as exc:                               # noqa: BLE001
        out.append(_log_action("xmkt_refresh", "XMKT", "fail", {"error": f"{type(exc).__name__}: {exc}"[:300]}))
    return out


def run_hygiene(*, tdnet=hygiene_tdnet, comps=hygiene_comps) -> dict:
    res: dict = {"enabled": hygiene_enabled()}
    if not res["enabled"]:
        return res
    try:
        res["comps"] = comps()
    except Exception as exc:                               # noqa: BLE001
        res["comps"] = [{"action": "comps", "outcome": "fail", "detail": {"error": str(exc)[:300]}}]
    try:
        res["tdnet"] = tdnet()
    except Exception as exc:                               # noqa: BLE001
        res["tdnet"] = {"failed": [f"{type(exc).__name__}: {exc}"[:300]]}
    return res


def hygiene_findings(h: dict) -> list[dict]:
    out = []
    for a in h.get("comps") or []:
        if a.get("outcome") == "fail":
            out.append(finding("hygiene_failed", f"hygiene {a.get('action')} {a.get('target') or ''} failed",
                               key=f"{a.get('action')}:{a.get('target')}", severity=SEV_WARN, evidence=a.get("detail") or {}))
    td = h.get("tdnet") or {}
    if td.get("failed"):
        out.append(finding("hygiene_failed", f"TDnet capture failed for {len(td['failed'])} name(s)", key="tdnet_capture",
                           severity=SEV_WARN, evidence={"failed": td["failed"]}))
    return out


# ── tier 3: value-changing fixes (owner approval) ──────────────────────────

def load_revalue_scopes(path: Path = SCOPES_PATH) -> list[dict]:
    try:
        return list((json.loads(path.read_text(encoding="utf-8")) or {}).get("scopes") or [])
    except Exception:                                      # noqa: BLE001
        return []


def _scope_ready(scope: dict, ready: dict) -> bool:
    req = scope.get("requires")
    return not req or bool(ready.get(req))


def material_filings_after(ticker: str, run_at: Optional[str], severity: str = "high") -> list[dict]:
    """High-severity material filings (src/filings/events.py, filing_events) made after a published run."""
    from src.data import db
    if not run_at:
        return []
    try:
        rows = db.query("SELECT source, form, title, filed_at, why FROM filing_events WHERE ticker = ? AND material = 1 "
                        "AND severity = ? AND filed_at > ? ORDER BY filed_at DESC LIMIT 5",
                        [ticker.upper(), severity, str(run_at)[:19]]) or []
    except Exception:                                      # noqa: BLE001 -- no watcher table yet
        rows = []
    cols = ("source", "form", "title", "filed_at", "why")
    out = [{c: _row_get(r, c, i) for i, c in enumerate(cols)} for r in rows]
    # Owner, 2026-12-05: a high-severity material NEWS event (news_event_watcher, news_events) proposes too.
    try:
        if os.environ.get("NEWS_EVENT_WATCH", "on").strip().lower() not in ("0", "off", "false", "no"):
            nrows = db.query("SELECT headline, filed_at, why FROM news_events WHERE ticker = ? AND material = 1 "
                             "AND severity = ? AND filed_at > ? ORDER BY filed_at DESC LIMIT 5",
                             [ticker.upper(), severity, str(run_at)[:19].replace(" ", "T")]) or []
            out += [{"source": "News event", "form": "", "title": _row_get(r, "headline", 0),
                     "filed_at": _row_get(r, "filed_at", 1), "why": _row_get(r, "why", 2), "kind": "news"} for r in nrows]
    except Exception:                                      # noqa: BLE001 -- no news-event table yet
        pass
    return sorted(out, key=lambda f: str(f.get("filed_at") or ""), reverse=True)[:5]


def rerun_causes(v: dict, *, comps_age: Callable[[str], Optional[float]], scopes: list[dict], ready: dict,
                 warn_days: float, filings: Optional[list[dict]] = None) -> list[dict]:
    """Why the published run should be re-valued now: each cause is an input that was degraded when the report ran
    and has been cleared since. A defect still present (comps still stale) is not a cause yet."""
    causes = []
    at = _parse_ts(v.get("run_at"))
    if not v.get("valued"):
        causes.append({"code": "no_valuation", "why": "the report has no valuation (engine failure)"})
    if v.get("static_fields"):
        age = comps_age(_exchange_of(v["ticker"]))
        if age is not None and age <= warn_days and at and (_now() - at).total_seconds() / 86400 > age:
            causes.append({"code": "static_multiples_cleared",
                           "why": f"priced {', '.join(v['static_fields'])} on the static table; {_exchange_of(v['ticker'])} "
                                  f"comps are fresh now ({age:.1f} days)"})
    if v.get("macro_fallback"):
        causes.append({"code": "macro_fallback", "why": "the macro regime was the LLM fallback default (parse fix a9c43fb4)"})
    regs = [f for f in filings or [] if f.get("kind") != "news"]
    news = [f for f in filings or [] if f.get("kind") == "news"]
    if regs:
        f0 = regs[0]
        causes.append({"code": "material_filing",
                       "why": f"{len(regs)} high-severity filing(s) since the report, latest {f0.get('source')} "
                              f"{str(f0.get('filed_at'))[:10]}: {str(f0.get('why') or f0.get('title'))[:160]}"})
    if news:
        n0 = news[0]
        causes.append({"code": "material_news_event",
                       "why": f"{len(news)} high-severity material news event(s) since the report, latest "
                              f"{str(n0.get('filed_at'))[:10]}: {str(n0.get('why') or n0.get('title'))[:160]}"})
    for s in scopes:
        shipped = _parse_ts(s.get("shipped_at"))
        if not shipped or not at or at >= shipped or not _scope_ready(s, ready):
            continue
        hit = (v["ticker"] in {str(x).upper() for x in s.get("tickers") or []}
               or (v.get("profile") and v["profile"] in (s.get("profiles") or [])))
        if hit:
            causes.append({"code": f"scope:{s.get('id')}", "why": f"{s.get('reason')} (shipped {s.get('commit')}, "
                                                                   f"{str(s.get('shipped_at'))[:10]})"})
    return causes


def _before(v: dict) -> dict:
    return {k: v.get(k) for k in ("run_id", "run_at", "iv", "target", "spot", "currency", "profile", "rating_state",
                                  "rating_code", "dispersion")}


def upsert_proposals(views: list[dict], causes_by_ticker: dict[str, list[dict]]) -> list[dict]:
    """One pending re-valuation proposal per ticker; a pending one is refreshed (its causes and 'before' follow the
    latest run), never duplicated."""
    from src.data import db
    created = []
    by_t = {v["ticker"]: v for v in views}
    for t, causes in causes_by_ticker.items():
        if not causes:
            continue
        v = by_t[t]
        row = db.query_one("SELECT id FROM steward_proposals WHERE ticker = ? AND kind = 'revalue' "
                           "AND status IN ('pending', 'running') ORDER BY created_at DESC LIMIT 1", [t])
        if row:
            db.execute("UPDATE steward_proposals SET causes_json = ?, before_json = ? WHERE id = ? AND status = 'pending'",
                       [json.dumps(causes), json.dumps(_before(v), default=str), _row_get(row, "id", 0)])
            continue
        if _decided_for_run(t, v.get("run_id")):
            continue                                         # the owner already decided on this very report
        pid = uuid.uuid4().hex[:12]
        db.execute("INSERT INTO steward_proposals (id, created_at, ticker, kind, status, causes_json, before_json) "
                   "VALUES (?, ?, ?, 'revalue', 'pending', ?, ?)",
                   [pid, _iso(), t, json.dumps(causes), json.dumps(_before(v), default=str)])
        created.append({"id": pid, "ticker": t, "causes": causes, "before": _before(v)})
    return created


def _decided_for_run(ticker: str, run_id: Optional[str]) -> bool:
    """A rejected / done / failed proposal on this same published run: the decision stands until a new run lands."""
    from src.data import db
    for r in db.query("SELECT before_json FROM steward_proposals WHERE ticker = ? AND status NOT IN ('pending', 'running')",
                      [ticker]) or []:
        try:
            if (json.loads(_row_get(r, "before_json", 0) or "{}") or {}).get("run_id") == run_id:
                return True
        except (TypeError, ValueError):
            continue
    return False


def _proposal(row) -> dict:
    cols = ("id", "created_at", "ticker", "kind", "status", "causes_json", "before_json", "after_json", "decided_at",
            "decided_by", "note", "run_id")
    p = {c: _row_get(row, c, i) for i, c in enumerate(cols)}
    for k in ("causes_json", "before_json", "after_json"):
        try:
            p[k[:-5]] = json.loads(p.pop(k) or "null")
        except (TypeError, ValueError):
            p[k[:-5]] = None
    return p


_PROPOSAL_COLS = ("id, created_at, ticker, kind, status, causes_json, before_json, after_json, decided_at, decided_by, "
                  "note, run_id")


def list_proposals(status: Optional[str] = None, limit: int = 100) -> list[dict]:
    from src.data import db
    ensure_tables()
    if status:
        rows = db.query(f"SELECT {_PROPOSAL_COLS} FROM steward_proposals WHERE status = ? ORDER BY created_at DESC LIMIT ?",
                        [status, limit])
    else:
        rows = db.query(f"SELECT {_PROPOSAL_COLS} FROM steward_proposals ORDER BY created_at DESC LIMIT ?", [limit])
    return [_proposal(r) for r in rows or []]


def get_proposal(pid: str) -> Optional[dict]:
    from src.data import db
    ensure_tables()
    row = db.query_one(f"SELECT {_PROPOSAL_COLS} FROM steward_proposals WHERE id = ?", [pid])
    return _proposal(row) if row else None


def reruns_today() -> int:
    from src.data import db
    day = _iso()[:10]
    row = db.query_one("SELECT COUNT(*) AS n FROM steward_proposals WHERE decided_at >= ? AND run_id IS NOT NULL", [day])
    return int(_row_get(row, "n", 0) or 0) if row else 0


def mark_approved(pid: str, run_id: str, by: str, note: Optional[str]) -> bool:
    from src.data import db
    return bool(db.execute("UPDATE steward_proposals SET status = 'running', decided_at = ?, decided_by = ?, note = ?, "
                           "run_id = ? WHERE id = ? AND status = 'pending'", [_iso(), by, note, run_id, pid]))


def mark_template_accepted(pid: str, by: str, note: Optional[str], after: dict, run_id: Optional[str] = None) -> bool:
    """A template_update proposal whose overlay version was accepted: 'done', or 'running' when a re-valuation was
    queued with it (the next pass records that run as 'after', as for a revalue proposal)."""
    from src.data import db
    status = "running" if run_id else "done"
    return bool(db.execute("UPDATE steward_proposals SET status = ?, decided_at = ?, decided_by = ?, note = ?, run_id = ?, "
                           "after_json = ? WHERE id = ? AND status = 'pending'",
                           [status, _iso(), by, note, run_id, json.dumps(after, default=str), pid]))


def reject(pid: str, note: str, by: str = "owner") -> bool:
    from src.data import db
    ensure_tables()
    p = get_proposal(pid)
    ok = bool(db.execute("UPDATE steward_proposals SET status = 'rejected', decided_at = ?, decided_by = ?, note = ? "
                         "WHERE id = ? AND status = 'pending'", [_iso(), by, note, pid]))
    if ok and p and p.get("kind") in ("template_update", "captive_input_update", "routing_update"):
        try:
            if p["kind"] == "template_update":
                from src.data import holdco_template_store as store
            elif p["kind"] == "routing_update":
                from src.data import routing_overlay_store as store
            else:
                from src.data import captive_input_store as store
            v = store.version_for_proposal(pid)
            if v and v.get("status") == "proposed":
                store.reject(p["ticker"], v["version"], by, note)
        except Exception as exc:                           # noqa: BLE001
            logger.warning("steward: overlay reject failed for %s: %s", pid, exc)
    return ok


def mark_failed(pid: str, why: str) -> None:
    from src.data import db
    db.execute("UPDATE steward_proposals SET status = 'pending', run_id = NULL, decided_at = NULL, note = ? WHERE id = ?",
               [f"enqueue failed: {why}"[:500], pid])


def complete_running(view_for: Callable[[str], Optional[dict]]) -> list[dict]:
    """An approved proposal is done when its run has landed: record the run as 'after', and flag a big move."""
    from src.data import db
    out = []
    for p in list_proposals("running"):
        v = view_for(p["run_id"]) if p.get("run_id") else None
        if v is None:
            dec = _parse_ts(p.get("decided_at"))
            if dec and (_now() - dec).total_seconds() > 6 * 3600:
                db.execute("UPDATE steward_proposals SET status = 'failed', note = ? WHERE id = ?",
                           [((p.get("note") or "") + " | the approved run did not land within 6h")[:1000], p["id"]])
                out.append({**p, "status": "failed"})
            continue
        after = {**(p.get("after") or {}), **_before(v)}     # a template_update keeps its accepted version
        b = p.get("before") or {}
        move = (after["target"] / b["target"] - 1.0) if (after.get("target") and b.get("target")) else None
        after["target_move"] = move
        after["review"] = bool(move is not None and abs(move) > REVIEW_MOVE)
        db.execute("UPDATE steward_proposals SET status = 'done', after_json = ? WHERE id = ?",
                   [json.dumps(after, default=str), p["id"]])
        out.append({**p, "status": "done", "after": after})
    return out


def _view_for_run(run_id: str) -> Optional[dict]:
    from src.data import db
    row = db.query_one("SELECT run_id, ticker, run_at, full_result_json FROM web_runs WHERE run_id = ? AND is_checkpoint = 0",
                       [run_id])
    if not row:
        return None
    try:
        payload = json.loads(_row_get(row, "full_result_json", 3) or "{}")
    except (TypeError, ValueError):
        payload = {}
    return run_view(_row_get(row, "run_id", 0), str(_row_get(row, "ticker", 1)), str(_row_get(row, "run_at", 2)), payload)


# ── the daily pass ─────────────────────────────────────────────────────────

def _ready_flags() -> dict:
    try:
        return {"xmkt_pe_tc": not _xmkt_needs_tc()}
    except Exception:                                      # noqa: BLE001
        return {"xmkt_pe_tc": False}


def run_steward(*, hygiene: bool = True, health: Optional[dict] = None,
                runs: Optional[list[dict]] = None, payload_fn: Callable[[str], dict] = load_payload,
                hygiene_fn: Callable[[], dict] = run_hygiene, comps_age: Optional[Callable] = None,
                ready: Optional[dict] = None, view_for: Callable[[str], Optional[dict]] = _view_for_run,
                filings_fn: Callable[[str, Optional[str]], list] = material_filings_after,
                holdco: Optional[bool] = None, holdco_fn: Optional[Callable[..., dict]] = None,
                captive: Optional[bool] = None, captive_fn: Optional[Callable[..., dict]] = None,
                coverage_fn: Optional[Callable[[], Optional[dict]]] = None,
                routing_fn: Optional[Callable[..., dict]] = None) -> dict:
    """One pass: hygiene, then detectors, ledger, proposals, digest. Never raises.

    holdco (default: same as hygiene, i.e. the nightly pass) runs the holdco template refresh
    (src/monitoring/holdco_refresh.py): review-due issues, the monthly discount re-measurement and Korean DART
    rebuilds, which raise template_update proposals. captive (same default) runs the captive-finance input refresh
    (src/monitoring/captive_refresh.py): staleness issues and captive_input_update proposals."""
    started = _iso()
    if not enabled():
        return {"generated_at": started, "status": "disabled"}
    ensure_tables()
    errors: list[str] = []
    hyg: dict = {}
    if hygiene:
        try:
            hyg = hygiene_fn()
        except Exception as exc:                           # noqa: BLE001
            errors.append(f"hygiene: {type(exc).__name__}: {exc}")
    from src.decisions.ratings import range_publication_ratio
    from src.monitoring.prod_health import COMPS_WARN_DAYS
    if comps_age is None:
        from src.data.regional_comps import latest_refresh_age_days as comps_age
    cap = range_publication_ratio()
    scopes = load_revalue_scopes()
    ready = _ready_flags() if ready is None else ready
    findings: list[dict] = []
    views: list[dict] = []
    causes: dict[str, list[dict]] = {}
    try:
        runs = latest_runs() if runs is None else runs
    except Exception as exc:                               # noqa: BLE001
        errors.append(f"runs: {type(exc).__name__}: {exc}")
        runs = []
    for r in runs:
        try:
            v = run_view(r["run_id"], r["ticker"], r["run_at"], payload_fn(r["run_id"]))
        except Exception as exc:                           # noqa: BLE001
            errors.append(f"{r['ticker']}: {type(exc).__name__}: {exc}")
            continue
        views.append(v)
        findings += run_findings(v, cap)
        if proposals_enabled():
            try:
                causes[v["ticker"]] = rerun_causes(v, comps_age=comps_age, scopes=scopes, ready=ready,
                                                   warn_days=COMPS_WARN_DAYS,
                                                   filings=filings_fn(v["ticker"], v.get("run_at")))
            except Exception as exc:                       # noqa: BLE001
                errors.append(f"{v['ticker']} causes: {exc}")
    hc: dict = {}
    if (hygiene if holdco is None else holdco):
        try:
            if holdco_fn is None:
                from src.monitoring.holdco_refresh import run as holdco_fn
            hc = holdco_fn(propose=proposals_enabled()) or {}
            findings += hc.get("findings") or []
            errors += [f"holdco: {e}" for e in (hc.get("errors") or [])][:10]
        except Exception as exc:                           # noqa: BLE001
            errors.append(f"holdco refresh: {type(exc).__name__}: {exc}")
    hc_ran = bool(hc) and not hc.get("disabled")
    hc_checked = set(hc.get("checked") or [])
    cr: dict = {}
    if (hygiene if captive is None else captive):
        try:
            if captive_fn is None:
                from src.monitoring.captive_refresh import run as captive_fn
            cr = captive_fn(propose=proposals_enabled()) or {}
            findings += cr.get("findings") or []
            errors += [f"captive: {e}" for e in (cr.get("errors") or [])][:10]
        except Exception as exc:                           # noqa: BLE001
            errors.append(f"captive refresh: {type(exc).__name__}: {exc}")
    cr_ran = bool(cr) and not cr.get("disabled")
    cr_checked = set(cr.get("checked") or [])
    cr_stale_checked = set(cr.get("stale_checked") or [])
    # Routing learning loop (owner, 2026-12-15): unpinned names users valued, checked against the routing lessons.
    rr: dict = {}
    try:
        if routing_fn is None:
            from src.monitoring.routing_review import run as routing_fn
        rr = routing_fn(views, payload_fn, propose_on=proposals_enabled()) or {}
        findings += rr.get("findings") or []
        errors += [f"routing: {e}" for e in (rr.get("errors") or [])][:10]
    except Exception as exc:                               # noqa: BLE001
        errors.append(f"routing review: {type(exc).__name__}: {exc}")
    rr_ran = bool(rr) and not rr.get("disabled")
    rr_checked = set(rr.get("checked") or [])
    hr = health if health is not None else latest_health_report()
    findings += health_findings(hr)
    findings += hygiene_findings(hyg)
    for e in errors:
        findings.append(finding("steward_error", f"steward: {e[:200]}", key=e[:60], severity=SEV_WARN))
    viewed = {v["ticker"] for v in views}
    run_kinds = {"no_valuation", "withheld", "range_only", "outlier", "static_multiples", "macro_fallback", "filing_check"}

    def covered(issue: dict) -> bool:
        k = issue.get("kind") or ""
        if k in run_kinds:
            return (issue.get("ticker") or "") in viewed
        if k.startswith("health:") or k == "unexplained_drift" or k == "health_missing":
            return hr is not None or k == "health_missing"
        if k == "holdco_discount_drift":                    # measured monthly: only a re-measurement resolves it
            return (issue.get("ticker") or "") in hc_checked
        if k.startswith("holdco_"):
            return hc_ran
        if k == "captive_input_stale":                      # only a read of the segment note's period end resolves it
            return (issue.get("ticker") or "") in cr_stale_checked
        if k.startswith("captive_"):
            return cr_ran and (issue.get("ticker") or "") in cr_checked
        if k == "routing_suspect":                          # resolved by a re-run that no longer fires, or a pin
            return rr_ran and ((issue.get("ticker") or "") in rr_checked or (issue.get("ticker") or "") in viewed)
        return True

    ledger = reconcile_ledger(findings, covered=covered)
    created, completed = [], []
    if proposals_enabled():
        try:
            created = upsert_proposals(views, causes)
            completed = complete_running(view_for)
        except Exception as exc:                           # noqa: BLE001
            errors.append(f"proposals: {exc}")
    pending = list_proposals("pending")
    open_rows = _open_issue_counts()
    # Covered universe (owner, 2026-12-03): one line on how many covered names have a ready report. Informational:
    # never a finding, and a failure here never touches the digest status.
    coverage = None
    try:
        if coverage_fn is None:
            from app.backend.services.covered_universe import status_counts as coverage_fn
        coverage = coverage_fn()
    except Exception as exc:                               # noqa: BLE001
        logger.warning("steward: coverage counts failed: %s", exc)
    status = (FAIL if any(f["severity"] in (SEV_FAIL, SEV_REGRESSION) for f in ledger["new"] + ledger["regressions"])
              else WARN if (ledger["new"] or ledger["regressions"] or pending) else OK)
    digest = {
        "generated_at": started, "status": status,
        "hygiene": hyg,
        "reports_read": len(views),
        "new": _brief(ledger["new"]), "regressions": _brief(ledger["regressions"]),
        "resolved": [i.get("title") for i in ledger["resolved"]][:50],
        "settled_seen": len(ledger["settled"]),
        "open_by_kind": open_rows,
        "proposals_created": created, "proposals_pending": pending, "proposals_completed": completed,
        "holdco": ({"checked": sorted(hc_checked), "proposals": hc.get("proposals") or [],
                    "rebuilds": {t: {k: r.get(k) for k in ("status", "why")} for t, r in (hc.get("rebuilds") or {}).items()},
                    "hygiene": (hc.get("hygiene") or [])[:40]} if hc_ran else None),
        "captive": ({"checked": sorted(cr_checked), "proposals": cr.get("proposals") or [],
                     "candidates": {t: {k: c.get(k) for k in ("status", "why")}
                                    for t, c in (cr.get("candidates") or {}).items()},
                     "hygiene": (cr.get("hygiene") or [])[:40]} if cr_ran else None),
        "routing": ({"checked": len(rr_checked), "proposals": rr.get("proposals") or [],
                     "promote": rr.get("promote") or []} if rr_ran else None),
        "coverage": coverage,
        "errors": errors[:20],
    }
    try:
        from src.data import db
        db.execute("INSERT INTO steward_digests (generated_at, status, digest_json) VALUES (?, ?, ?)",
                   [started, status, json.dumps(digest, default=str)])
    except Exception as exc:                               # noqa: BLE001
        logger.warning("steward: digest record failed: %s", exc)
    return digest


def _brief(fs: list[dict]) -> list[dict]:
    fs = sorted(fs, key=lambda f: -_SEV_RANK.get(f["severity"], 0))
    return [{"fingerprint": f["fingerprint"], "kind": f["kind"], "ticker": f.get("ticker"), "severity": f["severity"],
             "title": f["title"]} for f in fs[:100]]


def _open_issue_counts() -> dict:
    from src.data import db
    rows = db.query("SELECT kind, COUNT(*) AS n FROM steward_issues WHERE status = 'open' GROUP BY kind") or []
    return {str(_row_get(r, "kind", 0)): int(_row_get(r, "n", 1) or 0) for r in rows}


def latest_digest() -> Optional[dict]:
    from src.data import db
    ensure_tables()
    row = db.query_one("SELECT digest_json FROM steward_digests ORDER BY id DESC LIMIT 1")
    try:
        return json.loads(_row_get(row, "digest_json", 0) or "null") if row else None
    except (TypeError, ValueError):
        return None


def open_issues(limit: int = 200) -> list[dict]:
    from src.data import db
    ensure_tables()
    rows = db.query("SELECT fingerprint, kind, ticker, title, severity, first_seen, last_seen, seen_count, regressions "
                    "FROM steward_issues WHERE status = 'open' ORDER BY last_seen DESC LIMIT ?", [limit]) or []
    cols = ("fingerprint", "kind", "ticker", "title", "severity", "first_seen", "last_seen", "seen_count", "regressions")
    return [{c: _row_get(r, c, i) for i, c in enumerate(cols)} for r in rows]


# ── digest text + Slack ────────────────────────────────────────────────────

def _money(x, ccy) -> str:
    return "n/a" if x is None else f"{x:,.2f} {ccy or ''}".strip()


def _short_money(x) -> str:
    if not isinstance(x, (int, float)):
        return "n/a"
    for div, suf in ((1e12, "tn"), (1e9, "bn"), (1e6, "m")):
        if abs(x) >= div:
            return f"{x / div:,.2f}{suf}"
    return f"{x:,.0f}"


def _after_as_of(cause: dict) -> str:
    import re as _re
    m = _re.search(r"FY ended (\d{4}-\d{2}-\d{2})", str(cause.get("why") or ""))
    return m.group(1) if m else "?"


def format_text(d: dict) -> str:
    if d.get("status") == "disabled":
        return "Steward disabled (STEWARD=off)"
    lines = [f"Valuation steward {str(d['status']).upper()} -- {d['generated_at']} -- {d.get('reports_read', 0)} report(s) read"]
    if d.get("coverage"):
        try:
            from app.backend.services.covered_universe import format_line
            cl = format_line(d["coverage"])
            if cl:
                lines.append(cl)
        except Exception:                                  # noqa: BLE001
            pass
    h = d.get("hygiene") or {}
    if h.get("enabled"):
        acts = [f"{a.get('action')} {a.get('target')}: {a.get('outcome')}" for a in h.get("comps") or []]
        td = h.get("tdnet") or {}
        lines.append(f"Hygiene: TDnet {td.get('forecasts', 0)} forecast(s) + {td.get('facts', 0)} filing(s) saved for "
                     f"{td.get('tickers', 0)} Tokyo name(s)" + (f"; {'; '.join(acts)}" if acts else "; comps all fresh"))
    if d.get("regressions"):
        lines.append(f"REGRESSIONS ({len(d['regressions'])}):")
        lines += [f"  - {f['title']}" for f in d["regressions"][:15]]
    if d.get("new"):
        lines.append(f"New ({len(d['new'])}):")
        lines += [f"  - [{f['severity']}] {f['title']}" for f in d["new"][:20]]
    if d.get("resolved"):
        lines.append(f"Resolved: {len(d['resolved'])}")
    all_pend = d.get("proposals_pending") or []
    pend = [p for p in all_pend if (p.get("kind") or "revalue") == "revalue"]
    fresh = {str(x.get("id")) for sec in ("captive", "holdco") for x in ((d.get(sec) or {}).get("proposals") or [])
             if x.get("id")}
    inputs = [p for p in all_pend if p.get("kind") in ("captive_input_update", "template_update")]
    if inputs:
        lines.append(f"Input updates awaiting your approval ({len(inputs)}) -- Owner Console (Menu > Owner Console):")
        for p in inputs[:20]:
            tag = "NEW " if str(p.get("id")) in fresh else ""
            c = (p.get("causes") or [{}])[0]
            if p.get("kind") == "captive_input_update":
                rows = ((c.get("captive") or {}).get("rows") or [])
                moves = "; ".join(f"{r['label']} {_short_money(r.get('before'))} -> {_short_money(r.get('after'))}"
                                  + (f" ({r['change_pct']:+.1%})" if r.get("change_pct") is not None else "")
                                  for r in [r for r in rows if r.get("unit") == "money"][:2])
                lines.append(f"  - {tag}{p['ticker']} captive finance figures, FY ended "
                              f"{(c.get('captive') or {}).get('as_of_after') or _after_as_of(c)}: {moves or c.get('why', '')[:200]}")
            else:
                lines.append(f"  - {tag}{p['ticker']} holdco template update: {str(c.get('why') or '')[:220]}")
    if pend:
        lines.append(f"Re-valuations awaiting your approval ({len(pend)}):")
        for p in pend[:20]:
            b = p.get("before") or {}
            why = "; ".join(c.get("why", "") for c in p.get("causes") or [])
            lines.append(f"  - {p['id']} {p['ticker']}: now IV {_money(b.get('iv'), b.get('currency'))}, target "
                         f"{_money(b.get('target'), b.get('currency'))} -- {why[:220]}")
    for p in d.get("proposals_completed") or []:
        a, b = p.get("after") or {}, p.get("before") or {}
        mv = a.get("target_move")
        lines.append(f"  done {p['ticker']}: target {_money(b.get('target'), b.get('currency'))} -> "
                     f"{_money(a.get('target'), a.get('currency'))}" + (f" ({mv:+.0%})" if mv is not None else "")
                     + (" REVIEW" if a.get("review") else ""))
    if d.get("open_by_kind"):
        lines.append("Open: " + ", ".join(f"{k} {n}" for k, n in sorted(d["open_by_kind"].items())))
    return "\n".join(lines)


def post_to_slack(d: dict) -> bool:
    url = os.environ.get("STEWARD_SLACK_WEBHOOK_URL") or os.environ.get("SLACK_WEBHOOK_URL")
    if not url or d.get("status") in (OK, "disabled"):
        return False
    try:
        import requests
        r = requests.post(url, json={"text": format_text(d)}, timeout=10)
        return r.status_code < 300
    except Exception as exc:                               # noqa: BLE001
        logger.warning("steward slack post failed: %s", exc)
        return False
