#!/usr/bin/env python3
"""Season 1 EP1 — Real Chatwoot -> n8n Customer Support Burst & Failover Benchmark.

Pure Python 3 standard library. Drives REAL Chatwoot conversations/messages via API,
waits for n8n outgoing bot replies, samples Docker container memory/restarts/OOMs,
and optionally kills a target container mid-burst to measure real failover / ticket loss.
"""

from __future__ import annotations

import argparse
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime, timezone
import json
from pathlib import Path
import statistics
import subprocess
import sys
import threading
import time
import urllib.error
import urllib.request
from typing import Any


def _http_json(
    method: str,
    url: str,
    token: str,
    payload: dict[str, Any] | None = None,
    timeout: float = 15.0,
) -> tuple[int, dict[str, Any]]:
    data = json.dumps(payload).encode("utf-8") if payload is not None else None
    headers = {"api_access_token": token, "Content-Type": "application/json"}
    req = urllib.request.Request(url, data=data, headers=headers, method=method)
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            raw = resp.read().decode("utf-8", errors="replace")
            return resp.status, json.loads(raw) if raw.strip() else {}
    except urllib.error.HTTPError as exc:
        raw = exc.read().decode("utf-8", errors="replace") if exc.fp else ""
        return exc.code, {"error": raw[:300]}
    except Exception as exc:
        return 0, {"error": str(exc)}


def _inspect_containers(names: list[str]) -> dict[str, dict[str, Any]]:
    out: dict[str, dict[str, Any]] = {}
    if not names:
        return out
    try:
        stats_proc = subprocess.run(
            ["docker", "stats", "--no-stream", "--format", "{{.Name}}|{{.MemUsage}}|{{.CPUPerc}}", *names],
            capture_output=True,
            text=True,
            timeout=10,
        )
        for line in stats_proc.stdout.splitlines():
            parts = line.strip().split("|")
            if len(parts) == 3:
                out[parts[0]] = {"mem": parts[1], "cpu": parts[2]}
    except Exception:
        pass
    for name in names:
        try:
            insp = subprocess.run(
                ["docker", "inspect", "--format", "{{.RestartCount}}|{{.State.OOMKilled}}|{{.State.Status}}", name],
                capture_output=True,
                text=True,
                timeout=5,
            )
            parts = insp.stdout.strip().split("|")
            if len(parts) == 3:
                out.setdefault(name, {}).update(
                    {
                        "restarts": int(parts[0]) if parts[0].isdigit() else parts[0],
                        "oom_killed": parts[1] == "true",
                        "status": parts[2],
                    }
                )
        except Exception:
            continue
    return out


def _run_single_ticket(
    idx: int,
    base_url: str,
    account_id: int,
    inbox_id: int,
    token: str,
    poll_timeout: float,
) -> dict[str, Any]:
    t0 = time.monotonic()
    uid = f"s1bench-{int(time.time())}-{idx}"
    # 1. Create contact
    st, contact = _http_json(
        "POST",
        f"{base_url}/api/v1/accounts/{account_id}/contacts",
        token,
        {"inbox_id": inbox_id, "name": f"Load User {idx}", "email": f"{uid}@example.test"},
    )
    contact_id = (contact.get("payload") or {}).get("contact", {}).get("id") or contact.get("id")
    if st not in (200, 201) or not contact_id:
        return {"idx": idx, "ok": False, "stage": "create_contact", "http_status": st, "latency_s": None}

    # 2. Create conversation
    st, conv = _http_json(
        "POST",
        f"{base_url}/api/v1/accounts/{account_id}/conversations",
        token,
        {"source_id": uid, "inbox_id": inbox_id, "contact_id": contact_id},
    )
    conv_id = conv.get("id")
    if st not in (200, 201) or not conv_id:
        return {"idx": idx, "ok": False, "stage": "create_conversation", "http_status": st, "latency_s": None}

    # 3. Send incoming customer message (triggers Chatwoot webhook -> n8n)
    msg_text = (
        f"Ticket #{idx}: Need refund help on invoice #INV-{idx}"
        if idx % 5 == 0
        else f"Ticket #{idx}: How do I rotate my webhook API key safely?"
    )
    t_msg = time.monotonic()
    st, _ = _http_json(
        "POST",
        f"{base_url}/api/v1/accounts/{account_id}/conversations/{conv_id}/messages",
        token,
        {"content": msg_text, "message_type": "incoming", "private": False},
    )
    if st not in (200, 201):
        return {"idx": idx, "ok": False, "stage": "send_message", "http_status": st, "latency_s": None}

    # 4. Poll for outgoing bot reply from n8n
    deadline = t_msg + poll_timeout
    while time.monotonic() < deadline:
        pst, msgs = _http_json(
            "GET",
            f"{base_url}/api/v1/accounts/{account_id}/conversations/{conv_id}/messages",
            token,
        )
        if pst == 200:
            payload = msgs.get("payload") or []
            for m in payload:
                # Chatwoot message_type: 1 == outgoing
                if m.get("message_type") in (1, "outgoing") and str(m.get("content") or "").strip():
                    return {
                        "idx": idx,
                        "conversation_id": conv_id,
                        "ok": True,
                        "stage": "replied",
                        "http_status": 200,
                        "latency_s": round(time.monotonic() - t_msg, 2),
                        "total_s": round(time.monotonic() - t0, 2),
                    }
        time.sleep(0.75)

    return {
        "idx": idx,
        "conversation_id": conv_id,
        "ok": False,
        "stage": "timeout_waiting_n8n_reply",
        "http_status": 504,
        "latency_s": None,
    }


def main() -> int:
    parser = argparse.ArgumentParser(description="OpsAirlock Chatwoot -> n8n burst & failover benchmark")
    parser.add_argument("--label", required=True, help="Run label, e.g. legacy-30t or hardened-30t-killworker")
    parser.add_argument("--chatwoot-url", default="http://127.0.0.1:3000", help="Chatwoot base URL")
    parser.add_argument("--account-id", type=int, default=1, help="Chatwoot account ID")
    parser.add_argument("--inbox-id", type=int, required=True, help="Chatwoot API inbox ID")
    parser.add_argument("--api-token", required=True, help="Chatwoot user/bot api_access_token")
    parser.add_argument("--tickets", type=int, default=30, help="Total customer tickets to fire")
    parser.add_argument("--concurrency", type=int, default=10, help="Concurrent ticket workers")
    parser.add_argument("--timeout", type=float, default=90.0, help="Seconds to wait for n8n reply per ticket")
    parser.add_argument(
        "--watch-containers",
        default="n8n-legacy",
        help="Comma-separated Docker container names to monitor",
    )
    parser.add_argument("--kill-container", default="", help="Optional container name to docker kill mid-burst")
    parser.add_argument("--kill-after", type=float, default=4.0, help="Seconds into burst before killing container")
    parser.add_argument("--output-dir", default="results", help="Directory to write JSON/MD reports")
    args = parser.parse_args()

    base_url = args.chatwoot_url.rstrip("/")
    watched = [c.strip() for c in args.watch_containers.split(",") if c.strip()]
    before_stats = _inspect_containers(watched)

    kill_event_log: dict[str, Any] = {}
    if args.kill_container:
        def _killer() -> None:
            time.sleep(max(0.5, args.kill_after))
            ts = datetime.now(timezone.utc).isoformat()
            print(f"\n[CHAOS] Killing container '{args.kill_container}' at {ts} ...", flush=True)
            kill_js = (
                r"const fs=require('fs');"
                r"for(const d of fs.readdirSync('/proc')){"
                r"if(!/^\d+$/.test(d))continue;"
                r"const p=Number(d);if(p<=1||p===process.pid)continue;"
                r"try{const c=fs.readFileSync('/proc/'+p+'/cmdline','utf8');"
                r"if(c.includes('n8n')||c.includes('node'))process.kill(p,'SIGKILL');}catch(_){}}"
            )
            proc = subprocess.run(["docker", "exec", args.kill_container, "node", "-e", kill_js], capture_output=True, text=True)
            kill_event_log["container"] = args.kill_container
            kill_event_log["killed_at_utc"] = ts
            kill_event_log["returncode"] = proc.returncode
            kill_event_log["stderr"] = proc.stderr.strip()

        threading.Thread(target=_killer, daemon=True).start()

    print(
        f"=== OpsAirlock Benchmark [{args.label}] | tickets={args.tickets} concurrency={args.concurrency} ===",
        flush=True,
    )
    started = time.monotonic()
    results: list[dict[str, Any]] = []
    with ThreadPoolExecutor(max_workers=args.concurrency) as pool:
        futs = [
            pool.submit(_run_single_ticket, i, base_url, args.account_id, args.inbox_id, args.api_token, args.timeout)
            for i in range(1, args.tickets + 1)
        ]
        for fut in as_completed(futs):
            r = fut.result()
            results.append(r)
            status_tag = f"OK ({r['latency_s']}s)" if r["ok"] else f"FAIL ({r['stage']})"
            print(f"  ticket #{r['idx']:02d} -> {status_tag}", flush=True)

    wall_s = round(time.monotonic() - started, 2)
    after_stats = _inspect_containers(watched)

    ok_rows = [r for r in results if r["ok"] and r["latency_s"] is not None]
    fail_rows = [r for r in results if not r["ok"]]
    latencies = sorted(r["latency_s"] for r in ok_rows)
    p50 = round(statistics.median(latencies), 2) if latencies else None
    p95 = round(latencies[min(len(latencies) - 1, int(len(latencies) * 0.95))], 2) if latencies else None

    summary = {
        "label": args.label,
        "run_utc": datetime.now(timezone.utc).isoformat(),
        "tickets": args.tickets,
        "concurrency": args.concurrency,
        "wall_seconds": wall_s,
        "replied_ok": len(ok_rows),
        "dropped_or_failed": len(fail_rows),
        "success_rate_pct": round(100.0 * len(ok_rows) / max(1, args.tickets), 1),
        "p50_reply_s": p50,
        "p95_reply_s": p95,
        "kill_event": kill_event_log or None,
        "containers_before": before_stats,
        "containers_after": after_stats,
        "results": sorted(results, key=lambda x: x["idx"]),
    }

    out_dir = Path(args.output_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    ts_slug = datetime.now(timezone.utc).strftime("%Y%m%d-%H%M%S")
    json_path = out_dir / f"{ts_slug}_{args.label}.json"
    md_path = out_dir / f"{ts_slug}_{args.label}.md"
    json_path.write_text(json.dumps(summary, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")

    md_lines = [
        f"# Benchmark Report: {args.label}",
        "",
        "|Metric|Value|",
        "|---|---|",
        f"|Tickets / Concurrency|{args.tickets} / {args.concurrency}|",
        f"|Replied OK / Dropped|{len(ok_rows)} / {len(fail_rows)} ({summary['success_rate_pct']}%)|",
        f"|P50 / P95 Reply Latency|{p50}s / {p95}s|",
        f"|Total Wall Time|{wall_s}s|",
        f"|Fault Injection|{kill_event_log.get('container', 'none')}|",
        "",
        "## Container Snapshot (After Burst)",
        "```json",
        json.dumps(after_stats, indent=2, ensure_ascii=False),
        "```",
    ]
    md_path.write_text("\n".join(md_lines) + "\n", encoding="utf-8")

    print("\n=== SUMMARY ===")
    print(f"OK: {len(ok_rows)}/{args.tickets} ({summary['success_rate_pct']}%) | Dropped: {len(fail_rows)} | P50: {p50}s | P95: {p95}s | Wall: {wall_s}s")
    print(f"Saved: {md_path} & {json_path}")
    return 0 if len(fail_rows) == 0 else 1


if __name__ == "__main__":
    raise SystemExit(main())
