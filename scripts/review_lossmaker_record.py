"""Review (2026-12-05): record NEW real loss-maker fixtures for an independent test of LOSSMAKER_VALUATION.

    python scripts/review_lossmaker_record.py LMND OSCR 03896.HK ...

Each ticker is recorded in its own subprocess, the same way the builders' tests/fixtures/lossmaker_real fixtures were:
one golden_capture.Recorder around two run_dcf_agent runs (flag off, then on), live FMP, no LLM calls, the replay's
pinned environment (so record == replay), the comps the run resolved (with members_used) plus every comps-store reader
call frozen into comps.json. Fixtures go to tests/fixtures/lossmaker_review/ (never the goldens).

Environment the caller must give: RUN_ARCHIVE_PATH = a scratch copy of the run archive whose regional_comps /
regional_comps_members tables are a read-only SELECT copy of production's store. DATABASE_URL is removed in-process.
A production web_runs row (read-only SELECT) supplies LLM inputs where the ticker has one.
"""
from __future__ import annotations

import json
import os
import re
import subprocess
import sys
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
MAIN_ROOT = Path(os.environ.get("MAIN_REPO_ROOT", r"C:\Users\ethan\Documents\Projects\AI Hedge Fund"))
OUT = ROOT / "tests" / "fixtures" / "lossmaker_review"


def _dsn() -> str:
    raw = (Path.home() / ".railway_pg_url").read_text(encoding="utf-8").strip()
    return re.sub(r"@[^/]+/", "@shortline.proxy.rlwy.net:35487/", raw)


def _child(ticker: str) -> int:
    from dotenv import dotenv_values
    env = dotenv_values(MAIN_ROOT / ".env.local")
    live = {k: env.get(k) for k in ("FMP_API_KEY",) if env.get(k)}
    fred = dotenv_values(MAIN_ROOT / ".env").get("FRED_API_KEY")
    from src.memory import golden_capture as gc
    gc.GOLDEN_ROOT = OUT
    _orig_ks = gc.known_secrets
    gc.known_secrets = lambda root=None: _orig_ks(MAIN_ROOT)           # the worktree has no dotenv files
    import scripts.record_golden_fixtures as rgf
    rgf._prod_dsn = _dsn
    try:
        archived = rgf.fetch_web_run(ticker)
    except Exception as exc:                                        # noqa: BLE001
        print(f"  web_run fetch failed: {type(exc).__name__}", file=sys.stderr)
        archived = None
    from src.memory.golden_state import build_state, build_state_from_lookups
    from unittest import mock
    with gc.pinned_env():
        os.environ.update(live)
        if fred:
            os.environ["FRED_API_KEY"] = fred
        os.environ.pop("DATABASE_URL", None)
        api_key = live["FMP_API_KEY"]
        ed = datetime.now(timezone.utc).date().isoformat()
        if archived is not None and archived["meta"].get("end_date"):
            ed = archived["meta"]["end_date"]
            state_src = "prod_web_run"
        else:
            archived, state_src = None, "lookup_tables"
        from src.data import regional_comps as rc
        from src.data import credit_ratings as cr
        fields: dict = {}
        store: dict = {}
        age = {"v": None}
        orig_grm, orig_age = rc.get_regional_multiples, rc.latest_refresh_age_days

        def grm(*a, **k):
            out = orig_grm(*a, **k)
            for f, v in (out or {}).items():
                if isinstance(v, dict) and v.get("basis") in ("industry", "sector") and v.get("value") is not None:
                    fields.setdefault(f, json.loads(json.dumps(v, default=str)))
            return out

        def lra(*a, **k):
            v = orig_age(*a, **k)
            age["v"] = v if age["v"] is None else age["v"]
            return v

        def reader(fn, real):
            def f(*a, **k):
                out = real(*a, **k)
                store[gc._store_key(fn, a, k)] = json.loads(json.dumps(out, default=str))
                return out
            return f
        patches = [mock.patch.object(rc, "get_regional_multiples", grm),
                   mock.patch.object(rc, "latest_refresh_age_days", lra),
                   mock.patch.object(cr, "lookup", lambda *a, **k: {}),
                   mock.patch("app.backend.services.knowledge_graph.get_ttm_metrics_cached", lambda tickers: {})]
        patches += [mock.patch.object(rc, fn, reader(fn, getattr(rc, fn))) for fn in gc._STORE_READERS if hasattr(rc, fn)]
        results = {}
        # Build each mode's state BEFORE the recorder, then empty every process-lifetime cache the state build warmed
        # (industry, listing currency, classification ...): otherwise the run reads them and never issues the calls a
        # cold replay asks for (LMND: get_company_industry missed in replay, routed Tech instead of Insurance).
        states = {f: (build_state(ticker, archived["data"], ed, api_key=api_key) if archived
                      else build_state_from_lookups(ticker, ed, api_key=api_key)) for f in ("off", "on")}
        state_patch = {k: states["off"]["data"][k] for k in ("sector", "sectors", "profile_names")
                       if k in states["off"]["data"]}
        from src.tools import api as _api
        import src.data.cache as _cmod
        for _m in (_api, rc, _cmod):
            for _n, _v in list(vars(_m).items()):
                if "CACHE" in _n.upper() and hasattr(_v, "clear") and not callable(_v) or (
                        "CACHE" in _n.upper() and isinstance(_v, dict)):
                    _v.clear()
        _c = getattr(_cmod, "_cache", None)
        if _c is not None and hasattr(_c, "clear"):
            _c.clear()
        _origs = {t: getattr(*gc.resolve(t)) for t in gc.ALL_TARGETS}
        with gc.Recorder() as rec:
            # A module that bound a target BY VALUE before the recorder installed (regional_comps binds `_fmp_get` at
            # import) would bypass it: its calls are then never recorded and miss in replay. Rebind them all.
            _rebound = []
            for _t, _o in _origs.items():
                _w = getattr(*gc.resolve(_t))
                for _mn, _mod in list(sys.modules.items()):
                    if _mod is None or not (_mn.startswith("src.") or _mn.startswith("app.")):
                        continue
                    for _an, _av in list(vars(_mod).items()):
                        if _av is _o:
                            setattr(_mod, _an, _w)
                            _rebound.append((_mod, _an, _o))
            for p in patches:
                p.start()
            try:
                from src.agents.analysis.dcf_agent import run_dcf_agent
                for flag in ("off", "on"):
                    os.environ["LOSSMAKER_VALUATION"] = flag
                    st = states[flag]
                    out = run_dcf_agent(st)
                    e = (out["data"].get("dcf_range") or {}).get(ticker) or {}
                    results[flag] = {"base_iv": (e.get("base") or {}).get("intrinsic_value"), "profile": e.get("profile"),
                                     "skip": (out["data"].get("dcf_skip_reasons") or {}).get(ticker)}
            finally:
                for p in reversed(patches):
                    p.stop()
                for _mod, _an, _o in _rebound:
                    setattr(_mod, _an, _o)
        doc = {"ticker": ticker, "captured_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
               "commit": subprocess.check_output(["git", "rev-parse", "HEAD"], cwd=ROOT, text=True).strip(),
               "end_date": ed, "state_source": state_src,
               "source_run_id": archived["meta"]["run_id"] if archived else None,
               "source_run_at": archived["meta"]["run_at"] if archived else None,
               "archive_run_id": archived["meta"]["archive_run_id"] if archived else None,
               "targets_hit": dict(sorted(rec.hits.items())), "recorded_calls": len(rec.calls),
               "note": "review/lossmaker 2026-12-05: recorded flag off then on in one Recorder; comps from a read-only "
                       "SELECT copy of the production comps store (2026-11-28 refresh, no ev_gross_profit field: what "
                       "switching the flag on today would see); members_used kept",
               "replay": results, "calls": rec.calls}
        gc.write_fixture(ticker, doc)
        # The routing the recording ran on (build_state_from_lookups resolves it live, outside the replay window).
        (gc.fixture_dir(ticker) / "state_patch.json").write_text(json.dumps(state_patch, indent=1, default=str),
                                                                 encoding="utf-8")
        gc.write_comps(ticker, {"fields": fields, "comp_age_days": age["v"], "store_calls": store})
        written = [gc.fixture_dir(ticker) / "raw" / "calls.json", gc.fixture_dir(ticker) / "meta.json",
                   gc.fixture_dir(ticker) / "comps.json", gc.fixture_dir(ticker) / "state_patch.json"]
        if archived is not None:
            written.append(gc.write_web_run(ticker, {"data": archived["data"], "top": archived["top"],
                                                     "meta": archived["meta"]}))
        secrets = [s for s in _orig_ks(MAIN_ROOT) if s] + [live["FMP_API_KEY"]] + ([fred] if fred else [])
        for pth in written:
            txt = pth.read_text(encoding="utf-8")
            if any(s in txt for s in secrets):
                for q in written:
                    q.unlink(missing_ok=True)
                print(json.dumps({"ticker": ticker, "ok": False, "error": "secret leak; fixture deleted"}))
                return 1
    print("@@" + json.dumps({"ticker": ticker, "ok": True, "state": state_src, **results}, default=str))
    return 0


def main() -> int:
    if len(sys.argv) > 2 and sys.argv[1] == "--_child":
        return _child(sys.argv[2])
    for t in sys.argv[1:]:
        p = subprocess.run([sys.executable, __file__, "--_child", t], capture_output=True, text=True, cwd=str(ROOT),
                           env={**os.environ, "PYTHONUTF8": "1"}, timeout=1200)
        line = [ln for ln in p.stdout.splitlines() if ln.startswith("@@")]
        print(line[-1][2:] if line else json.dumps({"ticker": t, "ok": False, "err": (p.stderr or p.stdout)[-600:]}),
              flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
