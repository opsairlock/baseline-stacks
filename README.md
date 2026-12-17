# opsairlock/baseline-stacks

Public engineering baselines for self-hosted SaaS replacements, built using standard community/default configurations plus reproducible burst and `SIGKILL` fault-injection harnesses.

> **Engineering Notice:** These stacks are intentionally **unhardened baselines** (e.g., single-process SQLite) designed for rapid evaluation and failure-mode benchmarking. They are **not** production-hardened deployments. For zero-drop production architectures (`opsairlock/production-stacks`), see **[opsairlock.com/n8n](https://opsairlock.com/n8n)**.

## Verified Benchmark: `chatwoot-ai-support` (Tested 2026-12-17)

**Environment:** OCI Ampere ARM64 · `Chatwoot CE v4.20.3-ce` · `n8n 3.6.5` · Mock LLM (`1.2s ± 0.4s`) · 30 tickets / concurrency 10 · `restart: always` on all n8n containers · In-container Node `SIGKILL` (Exit 137) at `t = 4s`.

| Scenario | Stack | Replied / Dropped | Success Rate | P50 / P95 | Wall Time | Post-Crash Container |
|---|---|---|---|---|---|---|
| Normal burst | `baseline-stacks` (SQLite) | 30 / 0 | 100.0% | 2.82s / 4.13s | 12.67s | `running` (`restarts: 0`) |
| Normal burst | `production-stacks` (Queue + 2 Workers) | 30 / 0 | 100.0% | 4.02s / 4.51s | 14.57s | `running` (`restarts: 0`) |
| **Mid-flight SIGKILL** | **`baseline-stacks`** (`cw-n8n`) | **20 / 10** | **66.7%** | 3.43s / 5.24s | **101.51s** | `running` (`restarts: 1`) |
| **Mid-flight SIGKILL** | **`production-stacks`** (`worker-1`) | **30 / 0** | **100.0%** | 4.92s / 6.86s | **20.49s** | `running` (`restarts: 1`) |

**Key Finding:** Even with `restart: always` immediately recovering the container (`restarts: 1`), single-process SQLite n8n silently drops **33.3% (10/30)** of in-flight customer tickets during a crash/restart window.

## Available Baselines
- [`chatwoot-ai-support/`](./chatwoot-ai-support/) — Chatwoot CE + default single-process SQLite n8n + Mock LLM + 30-ticket burst & `SIGKILL` crash reproduction harness.

## Reproduce in 3 Minutes
```bash
git clone --depth 1 https://github.com/opsairlock/baseline-stacks.git
cd baseline-stacks/chatwoot-ai-support
./start_stack.sh up
./start_stack.sh smoke
./start_stack.sh kill-test
```

## Moving to Production?
If your workflow volume is low or non-critical, a single-process setup or n8n Cloud may be all you need. If dropped customer tickets or midnight OOMs cost you revenue, book a turnkey zero-drop deployment (`opsairlock/production-stacks`) at **[opsairlock.com/n8n](https://opsairlock.com/n8n)**.
