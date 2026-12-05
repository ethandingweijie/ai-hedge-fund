"""Review (2026-12-05): is LOSSMAKER_VALUATION=off byte-identical to main WITHOUT the feature?

    python scripts/review_lossmaker_flagoff_identity.py OLD_SRC_ROOT [fixture_dir ...]

OLD_SRC_ROOT is `git archive ca4473f4 src app scripts` (main immediately before the loss-maker merge 16fd6ae7)
extracted somewhere. Every fixture is replayed in a fresh interpreter twice: on the old code, and on this checkout
with the flag pinned off (and, for reference, on). The FULL dcf_range entry is serialised (sorted keys) and compared;
the first differing paths are printed. Offline: the replay serves every call from the fixture.
"""
from __future__ import annotations

import hashlib
import json
import os
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]

_CHILD = r"""
import json, sys
from pathlib import Path
sys.path.insert(0, {code!r})
from src.memory import golden_capture as gc
gc.GOLDEN_ROOT = Path({fx!r})
gc.PINNED_ENV["LOSSMAKER_VALUATION"] = {flag!r}
gc.PINNED_ENV["CONSENSUS_SBC_RESTATE"] = "on"   # loss-maker replays assume gap 9 has shipped (it flips first)
from src.memory.golden_replay import replay_fixture
patch = {{}}
web = gc.GOLDEN_ROOT / {name!r} / "web_run.json"
if web.exists() and {arch!r}:
    w = json.loads(web.read_text(encoding="utf-8")); m = json.loads((gc.GOLDEN_ROOT / {name!r} / "meta.json").read_text(encoding="utf-8"))
    ge = (((w.get("data") or {{}}).get("dcf_range") or {{}}).get(m["ticker"]) or {{}}).get("guidance_estimates")
    if isinstance(ge, dict) and ge: patch["guidance_estimates"] = {{m["ticker"]: ge}}
sp = gc.GOLDEN_ROOT / {name!r} / "state_patch.json"
if sp.exists(): patch.update(json.loads(sp.read_text(encoding="utf-8")))
r = replay_fixture({name!r}, state_patch=patch or None)
print("@@" + json.dumps({{"entry": r.get("entry"), "skip": r.get("skip_reason"), "misses": len(r["diagnostics"]["misses"])}},
                        sort_keys=True, default=str))
"""


def _run(code_root: Path, fx: Path, name: str, flag: str, arch: bool) -> dict:
    p = subprocess.run([sys.executable, "-c", _CHILD.format(code=str(code_root), fx=str(fx), name=name, flag=flag,
                                                            arch=arch)],
                       capture_output=True, text=True, cwd=str(code_root), env={**os.environ, "PYTHONUTF8": "1"},
                       timeout=900)
    ln = [x for x in p.stdout.splitlines() if x.startswith("@@")]
    return json.loads(ln[-1][2:]) if ln else {"error": (p.stderr or "")[-600:]}


def _flat(o, pre=""):
    if isinstance(o, dict):
        for k, v in o.items():
            yield from _flat(v, f"{pre}.{k}")
    elif isinstance(o, list):
        for i, v in enumerate(o):
            yield from _flat(v, f"{pre}[{i}]")
    else:
        yield pre, o


def main() -> int:
    old = Path(sys.argv[1])
    dirs = [Path(d).resolve() for d in sys.argv[2:]] or [ROOT / "tests" / "fixtures" / "golden"]
    bad = 0
    for fx in dirs:
        arch = fx.name != "golden"          # the loss-maker harnesses re-inject the archived guidance block
        for name in sorted(p.name for p in fx.iterdir() if (p / "raw" / "calls.json").exists()):
            a = _run(old, fx, name, "off", arch)
            b = _run(ROOT, fx, name, "off", arch)
            ha, hb = (hashlib.sha256(json.dumps(x, sort_keys=True, default=str).encode()).hexdigest()[:12] for x in (a, b))
            same = ha == hb
            line = f"{fx.name}/{name}: old={ha} new_off={hb} {'IDENTICAL' if same else 'DIFFERENT'} misses={a.get('misses')}/{b.get('misses')}"
            if not same:
                bad += 1
                fa, fb = dict(_flat(a)), dict(_flat(b))
                diffs = [k for k in sorted(set(fa) | set(fb)) if fa.get(k) != fb.get(k)]
                line += f" ndiff={len(diffs)} first: " + "; ".join(f"{k}: {fa.get(k)!r} -> {fb.get(k)!r}"[:200] for k in diffs[:6])
            print(line, flush=True)
    print("DIFFERENT:", bad)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
