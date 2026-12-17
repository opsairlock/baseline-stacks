# Chatwoot CE + n8n AI Support (Baseline Stack)

One-click self-hosted AI customer support stack replacing per-resolution SaaS bots (e.g., Intercom Fin) using **Chatwoot CE** and the standard **single-process SQLite n8n** deployment.

Includes a zero-touch bootstrap script (`auto_setup.py`), a built-in Mock LLM server (so you can test without burning API credits—swap to OpenAI/Gemini in n8n anytime), and a burst + crash reproduction harness (`bench_support_load.py`).

## Prerequisites
- Linux VPS (ARM64 or AMD64) with Docker & Docker Compose v2, Python 3, `curl`, `openssl`
- Open TCP ports `3000` (Chatwoot) and `8080` (n8n) — required so Chatwoot v4's SSRF guard allows webhook delivery to your server's public IP

## Quick Start (3 Minutes, Zero Browser Clicks)
```bash
cd baseline-stacks/chatwoot-ai-support
./start_stack.sh up
```
This automatically:
1. Generates cryptographic secrets in `.env`
2. Boots Chatwoot CE, Postgres (`pgvector`), Redis, Mock LLM, and default SQLite n8n (`restart: always`)
3. Creates admin accounts (`admin@opsairlock.local` / `OpsAirlock2026!`), configures the Chatwoot API inbox + webhook, imports & publishes the n8n workflow, and verifies live webhook `HTTP 200`

## Run Smoke Test, Burst Load & Crash Reproduction
```bash
./start_stack.sh smoke      # 5-ticket end-to-end verification
./start_stack.sh bench      # 30-ticket burst (concurrency 10)
./start_stack.sh kill-test  # 30-ticket burst + mid-flight n8n container crash
```
Reports are saved under `results/` as Markdown + JSON.

## Moving to Production?
This stack intentionally uses the standard single-process SQLite n8n setup so anyone can spin it up fast and observe what happens to in-flight customer tickets when the n8n process restarts or hits memory pressure.

Need the zero-drop **production deployment** (`opsairlock/production-stacks`: hardened n8n Queue Mode on PostgreSQL + Redis + multi-worker pools, automated backups, and Slack-audited contractor access)? See **[opsairlock.com](https://opsairlock.com)**.
