#!/usr/bin/env python3
"""Deterministic local Mock LLM server for zero-cost, zero-429 n8n burst & failover benchmarking.

Simulates realistic LLM inference latency (default 1.2s +/- 0.4s) and returns a realistic
customer-support JSON payload so burst load hits n8n/Postgres/Redis rather than upstream API rate limits.
"""

from __future__ import annotations

from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import os
import random
import time


DELAY_MS = int(os.environ.get("MOCK_LLM_DELAY_MS", "1200"))
JITTER_MS = int(os.environ.get("MOCK_LLM_JITTER_MS", "400"))
PORT = int(os.environ.get("PORT", "8090"))


class MockLLMHandler(BaseHTTPRequestHandler):
    def log_message(self, format: str, *args) -> None:
        return

    def do_GET(self) -> None:
        if self.path == "/health":
            body = json.dumps({"status": "ok", "delay_ms": DELAY_MS}).encode("utf-8")
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)
            return
        self.send_response(404)
        self.end_headers()

    def do_POST(self) -> None:
        length = int(self.headers.get("Content-Length", "0"))
        raw = self.rfile.read(length) if length > 0 else b"{}"
        try:
            payload = json.loads(raw.decode("utf-8", errors="replace"))
        except json.JSONDecodeError:
            payload = {}

        user_msg = str(payload.get("message") or payload.get("content") or "").strip()
        ticket_id = str(payload.get("ticket_id") or payload.get("conversation_id") or "unknown")

        sleep_ms = max(100, DELAY_MS + random.randint(-JITTER_MS, JITTER_MS))
        time.sleep(sleep_ms / 1000.0)

        lower = user_msg.lower()
        needs_human = any(k in lower for k in ("refund", "cancel", "chargeback", "human", "invoice dispute"))
        if needs_human:
            reply = (
                f"[Auto-Triage #{ticket_id}] I've flagged your billing/refund request for a human specialist. "
                "Your ticket is queued and you'll receive an update shortly."
            )
            action = "handoff_human"
        else:
            reply = (
                f"[AI Support #{ticket_id}] Thanks for reaching out! Based on our docs, you can reset your API key "
                "under Settings -> Integrations -> Rotate Token without interrupting active webhooks."
            )
            action = "auto_reply"

        body = json.dumps(
            {
                "reply": reply,
                "action": action,
                "needs_human": needs_human,
                "simulated_latency_ms": sleep_ms,
            }
        ).encode("utf-8")
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)


def main() -> None:
    server = ThreadingHTTPServer(("0.0.0.0", PORT), MockLLMHandler)
    print(f"s1-mock-llm listening on 0.0.0.0:{PORT} (delay={DELAY_MS}ms +/- {JITTER_MS}ms)", flush=True)
    server.serve_forever()


if __name__ == "__main__":
    main()
