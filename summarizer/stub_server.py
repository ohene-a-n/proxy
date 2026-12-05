#!/usr/bin/env python3
"""Stand-in summarizer for testing the proxy. Not the real summarizer.

Speaks the proxy <-> summarizer protocol described in llm.h:
  POST /compress, body = the client's LLM request body,
  X-LLM-Host / X-LLM-Path say where it is going.
  Reply 200 + new body to replace it, or 204 to leave it unchanged.

Modes:
  --mode passthrough   always 204 (proxy forwards the original)
  --mode trim          keeps system messages and the last --keep messages,
                       replacing the rest with a placeholder note. A crude
                       stand-in for real summarization, just to see the
                       proxy swap bodies.
  --delay SECONDS      sleep before replying (to test the proxy's timeout)
"""
import argparse
import json
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

ARGS = None


def trim(body: dict) -> dict | None:
    messages = body.get("messages")
    if not isinstance(messages, list) or len(messages) <= ARGS.keep + 1:
        return None
    system = [m for m in messages if m.get("role") == "system"]
    rest = [m for m in messages if m.get("role") != "system"]
    dropped, kept = rest[:-ARGS.keep], rest[-ARGS.keep:]
    if not dropped:
        return None
    note = {"role": "user",
            "content": f"[{len(dropped)} earlier messages omitted by stub summarizer]"}
    # Anthropic requires user/assistant to alternate; don't put two user turns
    # in a row.
    if kept and kept[0].get("role") == "user":
        kept = kept[1:]
    return {**body, "messages": system + [note] + kept}


class Handler(BaseHTTPRequestHandler):
    def do_POST(self):
        length = int(self.headers.get("Content-Length", 0))
        raw = self.rfile.read(length)
        host = self.headers.get("X-LLM-Host")
        path = self.headers.get("X-LLM-Path")
        if ARGS.delay:
            time.sleep(ARGS.delay)

        new = None
        if self.path == "/compress" and ARGS.mode == "trim":
            try:
                new = trim(json.loads(raw))
            except (ValueError, AttributeError):
                new = None

        if new is None:
            print(f"{host}{path}: {length} bytes, unchanged")
            self.send_response(204)
            self.end_headers()
            return
        out = json.dumps(new).encode()
        print(f"{host}{path}: {length} -> {len(out)} bytes")
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(out)))
        self.end_headers()
        self.wfile.write(out)

    def log_message(self, *a):  # quiet the default per-request log
        pass


if __name__ == "__main__":
    p = argparse.ArgumentParser()
    p.add_argument("--port", type=int, default=8090)
    p.add_argument("--mode", choices=["passthrough", "trim"], default="passthrough")
    p.add_argument("--keep", type=int, default=4)
    p.add_argument("--delay", type=float, default=0)
    ARGS = p.parse_args()
    print(f"stub summarizer on 127.0.0.1:{ARGS.port}, mode={ARGS.mode}")
    ThreadingHTTPServer(("127.0.0.1", ARGS.port), Handler).serve_forever()
