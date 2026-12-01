"""Owner CLI for the valuation steward (src/monitoring/steward.py) against production.

    python scripts/steward.py digest                     # latest digest, pending proposals, open issues
    python scripts/steward.py run                        # a detection pass now (no hygiene)
    python scripts/steward.py approve <proposal_id> [--note "..."]
    python scripts/steward.py reject  <proposal_id> --note "why"
    python scripts/steward.py settle  <fingerprint> --note "the decision"
    python scripts/steward.py reopen  <fingerprint>

Reads the admin secret from DB_UPLOAD_SECRET (env or .env.local) and sends it as the X-Admin-Secret header only.
STEWARD_BASE_URL overrides the production URL (e.g. http://localhost:8001).
"""
from __future__ import annotations

import argparse
import json
import os
import sys
from pathlib import Path

import requests

ROOT = Path(__file__).resolve().parent.parent
PROD = "https://ai-hedge-fund-production-7131.up.railway.app"


def _secret() -> str:
    s = os.environ.get("DB_UPLOAD_SECRET")
    if not s:
        try:
            from dotenv import dotenv_values
            s = dotenv_values(ROOT / ".env.local").get("DB_UPLOAD_SECRET")
        except Exception:                                  # noqa: BLE001
            s = None
    if not s:
        sys.exit("DB_UPLOAD_SECRET is not set (env or .env.local)")
    return s


def _call(method: str, path: str, **params) -> dict:
    base = os.environ.get("STEWARD_BASE_URL", PROD).rstrip("/")
    r = requests.request(method, base + path, headers={"X-Admin-Secret": _secret()},
                         params={k: v for k, v in params.items() if v is not None}, timeout=300)
    if r.status_code >= 300:
        sys.exit(f"{r.status_code}: {r.text[:500]}")
    return r.json()


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("cmd", choices=("digest", "run", "approve", "reject", "settle", "reopen"))
    ap.add_argument("target", nargs="?")
    ap.add_argument("--note")
    ap.add_argument("--json", action="store_true")
    a = ap.parse_args()
    if a.cmd in ("approve", "reject", "settle", "reopen") and not a.target:
        sys.exit(f"{a.cmd} needs an id")
    if a.cmd in ("reject", "settle") and not a.note:
        sys.exit(f"{a.cmd} needs --note")
    if a.cmd == "digest":
        out = _call("GET", "/admin/steward")
        if a.json:
            print(json.dumps(out, indent=2, ensure_ascii=False, default=str))
            return 0
        print(out.get("text") or "no digest yet")
        for i in out.get("open_issues") or []:
            print(f"  {i['fingerprint']}  [{i['severity']}] {i['title']}  (seen {i['seen_count']}x since {str(i['first_seen'])[:10]})")
        return 0
    if a.cmd == "run":
        out = _call("POST", "/admin/steward/run")
        print(json.dumps(out, indent=2, ensure_ascii=False, default=str) if a.json else out.get("text"))
        return 0
    path = {"approve": f"/admin/steward/proposals/{a.target}/approve", "reject": f"/admin/steward/proposals/{a.target}/reject",
            "settle": f"/admin/steward/issues/{a.target}/settle", "reopen": f"/admin/steward/issues/{a.target}/reopen"}[a.cmd]
    print(json.dumps(_call("POST", path, note=a.note), indent=2, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
