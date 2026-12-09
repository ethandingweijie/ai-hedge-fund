"""Web process for the local load test (readiness item 5): the real FastAPI app under uvicorn, unchanged -- except,
when LOAD_POLL_PROGRESS=1, the progress bus reads a run's events by polling its Redis buffer instead of pub/sub.

Why: fakeredis's TCP server accepts SUBSCRIBE but never pushes a PUBLISH to other connections, so with it the web
process would never hear the worker. The buffer (progress_buf:<run_id>) holds the same events in the same order; the
poll adds at most LOAD_POLL_S (default 0.25 s) of delivery delay. Against a real Redis (run_load.py --redis-url) the
harness leaves LOAD_POLL_PROGRESS unset and the production pub/sub path runs.

    python tests/load/stub_web.py --port 18733
"""
from __future__ import annotations

import argparse
import asyncio
import os
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))


def _install_buffer_poll() -> None:
    from app.backend.services import progress_bus as pb
    from app.backend.services.redis_client import get_redis
    poll_s = float(os.environ.get("LOAD_POLL_S", "0.25"))

    async def _iter_buffer(run_id: str):
        r = await get_redis()
        seen = 0
        while True:
            raw = await r.lrange(pb._BUFFER_PREFIX + run_id, seen, -1)
            for item in raw:
                seen += 1
                ev = pb._decode(item)
                if ev is not None:
                    yield ev
            await asyncio.sleep(poll_s)

    pb._iter_redis = _iter_buffer


def main(argv=None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--port", type=int, required=True)
    a = ap.parse_args(argv)
    if not os.environ.get("REDIS_URL", "").startswith("redis://127.0.0.1:"):
        raise SystemExit("stub_web: REDIS_URL must be the harness's local Redis")
    if os.environ.get("LOAD_POLL_PROGRESS") == "1":
        _install_buffer_poll()
    import uvicorn
    from app.backend.main import app
    uvicorn.run(app, host="127.0.0.1", port=a.port, log_level="warning")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
