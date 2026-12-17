#!/usr/bin/env python3
"""Zero-touch auto-bootstrap for OpsAirlock Stack: Chatwoot CE + Default Single-Process n8n.

Fixes baked in from real OCI ARM testing:
1. Chatwoot v4 SSRF guard rejects private Docker hostnames -> uses public VPS IP for webhook URL.
2. n8n 2.x/3.x separates Draft vs Published -> runs `n8n publish:workflow --id=<id>`, restarts n8n
   container, and verifies `POST /webhook/chatwoot-ai` returns HTTP 200 before exiting.
"""

from __future__ import annotations

import http.cookiejar
import json
import os
from pathlib import Path
import subprocess
import sys
import time
import urllib.error
import urllib.request
from typing import Any


ADMIN_EMAIL = os.environ.get("LAB_ADMIN_EMAIL", "admin@opsairlock.local")
ADMIN_PASSWORD = os.environ.get("LAB_ADMIN_PASSWORD", "OpsAirlock2026!")
ADMIN_NAME = os.environ.get("LAB_ADMIN_NAME", "OpsAirlock Admin")
COMPANY_NAME = os.environ.get("LAB_COMPANY_NAME", "OpsAirlock")
WEBHOOK_URL = os.environ.get("LAB_WEBHOOK_URL", "")
CHATWOOT_CONTAINER = os.environ.get("LAB_CHATWOOT_CONTAINER", "cw-rails")
N8N_CONTAINER = os.environ.get("LAB_N8N_CONTAINER", "cw-n8n")
N8N_BASE_URL = os.environ.get("LAB_N8N_URL", "http://127.0.0.1:8080").rstrip("/")
WORKFLOW_FILE = Path(__file__).resolve().parent / "n8n_workflow_chatwoot_ai_support.json"
CREDS_FILE = Path(__file__).resolve().parent / ".lab_credentials.env"


CHATWOOT_RUBY_SETUP = r"""
require 'json'

email = ENV.fetch('LAB_ADMIN_EMAIL')
password = ENV.fetch('LAB_ADMIN_PASSWORD')
name = ENV.fetch('LAB_ADMIN_NAME')
company = ENV.fetch('LAB_COMPANY_NAME')
webhook_url = ENV.fetch('LAB_WEBHOOK_URL')

user = User.find_by(email: email)
if user.nil?
  account = Account.first || Account.create!(name: company)
  user = User.new(
    email: email,
    name: name,
    display_name: name,
    password: password,
    password_confirmation: password
  )
  user.skip_confirmation! if user.respond_to?(:skip_confirmation!)
  user.save!
  AccountUser.find_or_create_by!(account: account, user: user) do |au|
    au.role = :administrator
  end
else
  account = user.accounts.first || Account.first || Account.create!(name: company)
  AccountUser.find_or_create_by!(account: account, user: user) do |au|
    au.role = :administrator
  end
end

begin
  Redis::Alfred.delete(Redis::Alfred::CHATWOOT_INSTALLATION_ONBOARDING)
rescue StandardError
end

inbox = account.inboxes.find_by(name: 'Support API')
if inbox.nil?
  channel = Channel::Api.create!(account: account, webhook_url: webhook_url)
  inbox = Inbox.create!(account: account, name: 'Support API', channel: channel)
else
  if inbox.channel.respond_to?(:webhook_url=) && inbox.channel.webhook_url != webhook_url
    inbox.channel.update!(webhook_url: webhook_url)
  end
end
InboxMember.find_or_create_by!(inbox: inbox, user: user)

token = user.access_token&.token
if token.nil? || token.empty?
  token = user.create_access_token!.token
end

puts "LAB_JSON:" + JSON.generate({
  account_id: account.id,
  inbox_id: inbox.id,
  api_access_token: token,
  email: user.email
})
"""


def setup_chatwoot(webhook_url: str) -> dict[str, Any]:
    print(f"==> [1/3] Auto-configuring Chatwoot (webhook -> {webhook_url})...", flush=True)
    cmd = [
        "docker",
        "exec",
        "-e",
        f"LAB_ADMIN_EMAIL={ADMIN_EMAIL}",
        "-e",
        f"LAB_ADMIN_PASSWORD={ADMIN_PASSWORD}",
        "-e",
        f"LAB_ADMIN_NAME={ADMIN_NAME}",
        "-e",
        f"LAB_COMPANY_NAME={COMPANY_NAME}",
        "-e",
        f"LAB_WEBHOOK_URL={webhook_url}",
        CHATWOOT_CONTAINER,
        "bundle",
        "exec",
        "rails",
        "runner",
        CHATWOOT_RUBY_SETUP,
    ]
    proc = subprocess.run(cmd, capture_output=True, text=True, timeout=90)
    if proc.returncode != 0:
        print(proc.stdout, file=sys.stderr)
        print(proc.stderr, file=sys.stderr)
        raise RuntimeError(f"Chatwoot rails runner failed (exit {proc.returncode})")

    for line in proc.stdout.splitlines():
        if line.startswith("LAB_JSON:"):
            data = json.loads(line[len("LAB_JSON:") :].strip())
            print(
                f"    Chatwoot ready: account_id={data['account_id']} inbox_id={data['inbox_id']} email={data['email']}",
                flush=True,
            )
            return data
    raise RuntimeError(f"Could not parse LAB_JSON from Chatwoot output:\n{proc.stdout}")


def _opener_request(
    opener: urllib.request.OpenerDirector,
    method: str,
    url: str,
    payload: dict[str, Any] | None = None,
) -> tuple[int, dict[str, Any]]:
    body = json.dumps(payload).encode("utf-8") if payload is not None else None
    headers = {"Content-Type": "application/json", "Accept": "application/json"}
    req = urllib.request.Request(url, data=body, headers=headers, method=method)
    try:
        with opener.open(req, timeout=20) as resp:
            raw = resp.read().decode("utf-8", errors="replace")
            return resp.status, json.loads(raw) if raw.strip() else {}
    except urllib.error.HTTPError as exc:
        raw = exc.read().decode("utf-8", errors="replace") if exc.fp else ""
        try:
            parsed = json.loads(raw) if raw.strip() else {}
        except json.JSONDecodeError:
            parsed = {"raw": raw[:300]}
        return exc.code, parsed


def _wait_webhook_200(url: str, timeout_s: int = 60) -> None:
    print(f"==> [3/3] Verifying live production webhook ({url})...", flush=True)
    deadline = time.monotonic() + timeout_s
    last_status = 0
    while time.monotonic() < deadline:
        req = urllib.request.Request(
            url,
            data=b'{"event":"ping"}',
            headers={"Content-Type": "application/json"},
            method="POST",
        )
        try:
            with urllib.request.urlopen(req, timeout=5) as resp:
                if resp.status == 200:
                    print("    Webhook verified: HTTP 200 OK", flush=True)
                    return
                last_status = resp.status
        except urllib.error.HTTPError as exc:
            last_status = exc.code
        except Exception:
            last_status = 0
        time.sleep(2)
    raise RuntimeError(f"Production webhook did not return HTTP 200 within {timeout_s}s (last status={last_status})")


def setup_n8n(chatwoot_token: str) -> str:
    print(f"==> [2/3] Auto-configuring n8n ({N8N_CONTAINER} @ {N8N_BASE_URL})...", flush=True)
    jar = http.cookiejar.CookieJar()
    opener = urllib.request.build_opener(urllib.request.HTTPCookieProcessor(jar))

    st, _ = _opener_request(
        opener,
        "POST",
        f"{N8N_BASE_URL}/rest/owner/setup",
        {
            "email": ADMIN_EMAIL,
            "firstName": "Ops",
            "lastName": "Airlock",
            "password": ADMIN_PASSWORD,
        },
    )
    if st in (200, 201):
        print(f"    Created n8n owner account: {ADMIN_EMAIL}", flush=True)
    else:
        print(f"    n8n owner already initialized (HTTP {st}), logging in...", flush=True)

    st, login_resp = _opener_request(
        opener,
        "POST",
        f"{N8N_BASE_URL}/rest/login",
        {"emailOrLdapLoginId": ADMIN_EMAIL, "password": ADMIN_PASSWORD},
    )
    if st not in (200, 201):
        st, login_resp = _opener_request(
            opener,
            "POST",
            f"{N8N_BASE_URL}/rest/login",
            {"email": ADMIN_EMAIL, "password": ADMIN_PASSWORD},
        )
    if st not in (200, 201):
        raise RuntimeError(f"n8n login failed (HTTP {st}): {login_resp}")

    wf_raw = WORKFLOW_FILE.read_text(encoding="utf-8").replace("REPLACE_WITH_CHATWOOT_API_TOKEN", chatwoot_token)
    wf_obj = json.loads(wf_raw)
    wf_name = wf_obj["name"]

    st, existing = _opener_request(opener, "GET", f"{N8N_BASE_URL}/rest/workflows")
    wf_list = existing.get("data") if isinstance(existing, dict) else []
    existing_id = None
    if isinstance(wf_list, list):
        for item in wf_list:
            if isinstance(item, dict) and item.get("name") == wf_name:
                existing_id = str(item.get("id"))
                break

    if existing_id:
        wf_obj["active"] = True
        st, _ = _opener_request(opener, "PATCH", f"{N8N_BASE_URL}/rest/workflows/{existing_id}", wf_obj)
        wf_id = existing_id
        print(f"    Updated existing workflow id={wf_id} (HTTP {st})", flush=True)
    else:
        wf_obj["active"] = False
        st, created = _opener_request(opener, "POST", f"{N8N_BASE_URL}/rest/workflows", wf_obj)
        if st not in (200, 201):
            raise RuntimeError(f"Failed to create n8n workflow (HTTP {st}): {created}")
        wf_id = str((created.get("data") or created).get("id"))
        print(f"    Imported workflow id={wf_id}", flush=True)

    # Publish workflow via n8n 2.x/3.x CLI and restart container so production webhook registers cleanly
    print(f"    Publishing workflow {wf_id} via n8n CLI...", flush=True)
    pub = subprocess.run(
        ["docker", "exec", N8N_CONTAINER, "n8n", "publish:workflow", f"--id={wf_id}"],
        capture_output=True,
        text=True,
        timeout=60,
    )
    if pub.returncode != 0:
        # Fallback for older 1.x images
        subprocess.run(
            ["docker", "exec", N8N_CONTAINER, "n8n", "update:workflow", f"--id={wf_id}", "--active=true"],
            capture_output=True,
            text=True,
            timeout=60,
        )
    print(f"    Restarting {N8N_CONTAINER} to register published production webhook...", flush=True)
    subprocess.run(["docker", "restart", N8N_CONTAINER], capture_output=True, text=True, timeout=60, check=True)
    _wait_webhook_200(f"{N8N_BASE_URL}/webhook/chatwoot-ai", timeout_s=75)
    return wf_id


def main() -> int:
    webhook_url = WEBHOOK_URL.strip()
    if not webhook_url:
        raise RuntimeError("LAB_WEBHOOK_URL must be set (public VPS IP required by Chatwoot v4 SSRF guard)")
    cw = setup_chatwoot(webhook_url)
    wf_id = setup_n8n(cw["api_access_token"])

    lines = [
        f"CHATWOOT_ACCOUNT_ID={cw['account_id']}",
        f"CHATWOOT_INBOX_ID={cw['inbox_id']}",
        f"CHATWOOT_API_TOKEN={cw['api_access_token']}",
        f"LAB_ADMIN_EMAIL={ADMIN_EMAIL}",
        f"LAB_ADMIN_PASSWORD={ADMIN_PASSWORD}",
        f"N8N_WORKFLOW_ID={wf_id}",
        f"N8N_ACTIVE_CONTAINER={N8N_CONTAINER}",
    ]
    CREDS_FILE.write_text("\n".join(lines) + "\n", encoding="utf-8")
    os.chmod(CREDS_FILE, 0o600)

    print("\n=== ZERO-TOUCH SETUP COMPLETE ===")
    print(f"Admin Login (Chatwoot & n8n): {ADMIN_EMAIL} / {ADMIN_PASSWORD}")
    print(f"Active n8n target: {N8N_CONTAINER} | Webhook: {webhook_url}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
