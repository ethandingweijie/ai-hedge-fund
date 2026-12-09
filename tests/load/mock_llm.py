"""Mock LLM provider for the local load test (readiness item 5). No real model, no cost.

    python tests/load/mock_llm.py --port 18731 --capacity-rps 8 --latency 0.4

OpenAI-compatible POST /v1/chat/completions (and /chat/completions) with a HIDDEN capacity -- more than
`capacity_rps` requests in any 1-second window get HTTP 429 + Retry-After, the way DashScope's dynamic RPM behaves. The
limiter under test is never told the capacity; it has to learn it. Each accepted call sleeps `latency` seconds (±jitter)
and reports usage tokens. GET /stats returns the counters; POST /reset clears them.
"""
from __future__ import annotations

import argparse
import json
import random
import threading
import time
from collections import deque
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer


class Provider:
    def __init__(self, capacity_rps: float, latency: float, jitter: float, tokens: int):
        self.capacity_rps, self.latency, self.jitter, self.tokens = capacity_rps, latency, jitter, tokens
        self.lock = threading.Lock()
        self.window: deque = deque()
        self.reset()

    def reset(self) -> None:
        with self.lock:
            self.window.clear()
            self.ok = 0
            self.rejected = 0
            self.inflight = 0
            self.peak_inflight = 0
            self.started = time.time()

    def admit(self) -> bool:
        now = time.monotonic()
        with self.lock:
            while self.window and now - self.window[0] > 1.0:
                self.window.popleft()
            if len(self.window) >= self.capacity_rps:
                self.rejected += 1
                return False
            self.window.append(now)
            self.inflight += 1
            self.peak_inflight = max(self.peak_inflight, self.inflight)
            return True

    def done(self) -> None:
        with self.lock:
            self.inflight -= 1
            self.ok += 1

    def stats(self) -> dict:
        with self.lock:
            total = self.ok + self.rejected
            el = max(1e-6, time.time() - self.started)
            return {"ok": self.ok, "rejected_429": self.rejected, "rate_429": (self.rejected / total) if total else 0.0,
                    "ok_per_s": self.ok / el, "peak_inflight": self.peak_inflight,
                    "capacity_rps": self.capacity_rps, "elapsed_s": el}


def make_handler(p: Provider):
    class H(BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"

        def _send(self, code: int, body: dict, headers: dict | None = None) -> None:
            b = json.dumps(body).encode()
            self.send_response(code)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(b)))
            for k, v in (headers or {}).items():
                self.send_header(k, v)
            self.end_headers()
            self.wfile.write(b)

        def do_GET(self):
            if self.path.startswith("/stats"):
                return self._send(200, p.stats())
            return self._send(404, {"error": "not found"})

        def do_POST(self):
            n = int(self.headers.get("Content-Length") or 0)
            if n:
                self.rfile.read(n)
            if self.path.startswith("/reset"):
                p.reset()
                return self._send(200, {"ok": True})
            if not self.path.rstrip("/").endswith("chat/completions"):
                return self._send(404, {"error": "not found"})
            if not p.admit():
                return self._send(429, {"error": {"message": "Requests rate limit exceeded", "type": "throttling"}},
                                  {"Retry-After": "1"})
            try:
                time.sleep(max(0.0, p.latency + random.uniform(-p.jitter, p.jitter)))
            finally:
                p.done()
            return self._send(200, {
                "id": "mock", "object": "chat.completion", "model": "mock-qwen",
                "choices": [{"index": 0, "finish_reason": "stop",
                             "message": {"role": "assistant", "content": "{\"ok\": true}"}}],
                "usage": {"prompt_tokens": int(p.tokens * 0.8), "completion_tokens": int(p.tokens * 0.2),
                          "total_tokens": p.tokens}})

        def log_message(self, *a):
            pass
    return H


def serve(port: int, capacity_rps: float, latency: float, jitter: float = 0.1, tokens: int = 2000):
    p = Provider(capacity_rps, latency, jitter, tokens)
    srv = ThreadingHTTPServer(("127.0.0.1", port), make_handler(p))
    srv.daemon_threads = True
    return srv, p


def main(argv=None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--port", type=int, required=True)
    ap.add_argument("--capacity-rps", type=float, default=8.0)
    ap.add_argument("--latency", type=float, default=0.4)
    ap.add_argument("--jitter", type=float, default=0.1)
    ap.add_argument("--tokens", type=int, default=2000)
    a = ap.parse_args(argv)
    srv, _ = serve(a.port, a.capacity_rps, a.latency, a.jitter, a.tokens)
    print(f"mock LLM on 127.0.0.1:{a.port} (hidden capacity {a.capacity_rps} req/s)", flush=True)
    srv.serve_forever()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
