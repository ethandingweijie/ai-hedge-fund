"""Review (2026-12-05): replay the review fixtures (tests/fixtures/lossmaker_review) flag off and on, offline.

    python scripts/review_lossmaker_replay.py [NAME ...] [--json OUT]

One fresh interpreter per fixture per flag (process-lifetime caches), the builders' `summarise` plus the scenario
detail a reviewer needs (per-scenario legs, targets, rating, path, runway, flags). No network, no database.
"""
from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
REVIEW_ROOT = ROOT / "tests" / "fixtures" / "lossmaker_review"

_CHILD = r"""
import json, sys
from pathlib import Path
sys.path.insert(0, {root!r})
from src.memory import golden_capture as gc
gc.GOLDEN_ROOT = Path({fx!r})
gc.PINNED_ENV["LOSSMAKER_VALUATION"] = {flag!r}
gc.PINNED_ENV["CONSENSUS_SBC_RESTATE"] = "on"   # loss-maker replays assume gap 9 has shipped (it flips first)
from scripts.lossmaker_before_after import summarise, archived_state_patch
from src.memory.golden_replay import replay_fixture
_sp = gc.GOLDEN_ROOT / {name!r} / "state_patch.json"
_patch = {{**archived_state_patch(gc.GOLDEN_ROOT / {name!r}), **(json.loads(_sp.read_text(encoding="utf-8")) if _sp.exists() else {{}})}}
r = replay_fixture({name!r}, state_patch=_patch)
e = r.get("entry")
if not e:
    print("@@" + json.dumps({{"skip": r.get("skip_reason"), "misses": len(r["diagnostics"]["misses"])}})); raise SystemExit
s = summarise(e)
s["spot"] = (e.get("pt_bridge") or {{}}).get("spot")
s["sector"] = e.get("sector")
s["currency"] = {{k: e.get(k) for k in ("reported_currency", "listing_currency", "currency", "price_currency") if k in e}}
s["scen"] = {{}}
for sc in ("bear", "base", "bull"):
    b = e.get(sc) or {{}}
    s["scen"][sc] = {{"iv": b.get("intrinsic_value"), "weight_dcf": b.get("weight_dcf"), "iv_dcf": b.get("iv_dcf"),
                    "mv": b.get("method_values"), "mw": b.get("method_weights")}}
s["all_flags"] = (e.get("base") or {{}}).get("forward_flags")
s["replay_misses"] = len(r["diagnostics"]["misses"])
s["miss_keys"] = r["diagnostics"]["misses"][:3]
print("@@" + json.dumps(s, default=str))
"""


def replay(name: str, flag: str, root: Path = REVIEW_ROOT) -> dict:
    code = _CHILD.format(root=str(ROOT), fx=str(root), flag=flag, name=name)
    p = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, cwd=str(ROOT),
                       env={**os.environ, "PYTHONUTF8": "1"}, timeout=900)
    ln = [x for x in p.stdout.splitlines() if x.startswith("@@")]
    return json.loads(ln[-1][2:]) if ln else {"error": (p.stderr or "")[-800:]}


def main() -> int:
    args = [a for a in sys.argv[1:] if not a.startswith("--")]
    out_path = None
    if "--json" in sys.argv:
        out_path = sys.argv[sys.argv.index("--json") + 1]
        args = [a for a in args if a != out_path]
    root = REVIEW_ROOT
    if "--real" in sys.argv:
        root = ROOT / "tests" / "fixtures" / "lossmaker_real"
    names = args or sorted(p.name for p in root.iterdir() if (p / "raw" / "calls.json").exists())
    res = {}
    for n in names:
        res[n] = {"off": replay(n, "off", root), "on": replay(n, "on", root)}
        print(n, json.dumps({f: {k: res[n][f].get(k) for k in ("iv", "rating_state", "replay_misses", "skip", "error")}
                             for f in ("off", "on")}, default=str), flush=True)
    if out_path:
        Path(out_path).write_text(json.dumps(res, indent=1, default=str), encoding="utf-8")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
