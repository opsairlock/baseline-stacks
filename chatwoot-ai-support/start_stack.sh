#!/usr/bin/env bash
# OpsAirlock Open-Source Stack: Chatwoot CE + Default Single-Process n8n
# Usage:
#   ./start_stack.sh up [chatwoot_port] [n8n_port]
#   ./start_stack.sh smoke
#   ./start_stack.sh bench [tickets] [concurrency]
#   ./start_stack.sh kill-test [tickets] [concurrency]
#   ./start_stack.sh status | stop | reset

set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
cd "${SCRIPT_DIR}"

CMD="${1:-up}"

detect_public_ip() {
  curl -fsS --max-time 3 https://api.ipify.org 2>/dev/null || hostname -I | awk '{print $1}'
}

ensure_env() {
  local cw_port="${1:-3000}"
  local n8n_port="${2:-8080}"
  if [ ! -f .env ]; then
    echo "==> Generating .env with random cryptographic secrets..."
    cp .env.example .env
    local pub_ip
    pub_ip="$(detect_public_ip)"
    sed -i       -e "s|^CHATWOOT_PORT=.*|CHATWOOT_PORT=${cw_port}|"       -e "s|^N8N_PORT=.*|N8N_PORT=${n8n_port}|"       -e "s|^FRONTEND_URL=.*|FRONTEND_URL=http://${pub_ip}:${cw_port}|"       -e "s|^SECRET_KEY_BASE=.*|SECRET_KEY_BASE=$(openssl rand -hex 64)|"       -e "s|^POSTGRES_PASSWORD=.*|POSTGRES_PASSWORD=$(openssl rand -hex 20)|"       -e "s|^REDIS_PASSWORD=.*|REDIS_PASSWORD=$(openssl rand -hex 20)|"       .env
    chmod 600 .env
  else
    echo "==> Using existing .env"
  fi
}

wait_http() {
  local name="$1"
  local url="$2"
  local max_tries="${3:-45}"
  printf "==> Waiting for %s (%s)" "${name}" "${url}"
  for _ in $(seq 1 "${max_tries}"); do
    if curl -fsS -o /dev/null "${url}" 2>/dev/null; then
      echo " [OK]"
      return 0
    fi
    printf "."
    sleep 2
  done
  echo " [TIMEOUT]"
  return 1
}

load_creds() {
  if [ ! -f .lab_credentials.env ]; then
    echo "ERROR: .lab_credentials.env not found. Run './start_stack.sh up' first." >&2
    exit 2
  fi
  # shellcheck disable=SC1091
  source .lab_credentials.env
  CW_PORT="$(grep '^CHATWOOT_PORT=' .env 2>/dev/null | cut -d= -f2 || echo 3000)"
}

case "${CMD}" in
  up)
    ensure_env "${2:-3000}" "${3:-8080}"
    CW_PORT="$(grep '^CHATWOOT_PORT=' .env | cut -d= -f2 || echo 3000)"
    N8N_PORT="$(grep '^N8N_PORT=' .env | cut -d= -f2 || echo 8080)"
    CW_URL="$(grep '^FRONTEND_URL=' .env | cut -d= -f2)"
    PUB_HOST="$(echo "${CW_URL}" | sed -E 's|^https?://([^:/]+).*|\1|')"

    echo "==> Starting Chatwoot Postgres & Redis..."
    docker compose up -d postgres redis
    echo "==> Preparing Chatwoot database (idempotent)..."
    docker compose run --rm chatwoot bundle exec rails db:chatwoot_prepare
    echo "==> Starting Chatwoot, Sidekiq, Mock LLM & Default n8n..."
    docker compose up -d chatwoot sidekiq mock-llm n8n

    wait_http "Mock LLM" "http://127.0.0.1:8090/health" 15 || true
    wait_http "n8n" "http://127.0.0.1:${N8N_PORT}/healthz" 45 || true
    wait_http "Chatwoot API" "http://127.0.0.1:${CW_PORT}/api" 60 || true

    LAB_CHATWOOT_CONTAINER="cw-rails"     LAB_N8N_CONTAINER="cw-n8n"     LAB_N8N_URL="http://127.0.0.1:${N8N_PORT}"     LAB_WEBHOOK_URL="http://${PUB_HOST}:${N8N_PORT}/webhook/chatwoot-ai"       python3 ./auto_setup.py

    echo ""
    echo "Stack READY -> Chatwoot: http://${PUB_HOST}:${CW_PORT} | n8n: http://${PUB_HOST}:${N8N_PORT}"
    echo "Next: ./start_stack.sh smoke | ./start_stack.sh bench | ./start_stack.sh kill-test"
    ;;
  smoke)
    load_creds
    python3 ./bench_support_load.py       --label "default-smoke-5t"       --chatwoot-url "http://127.0.0.1:${CW_PORT}"       --account-id "${CHATWOOT_ACCOUNT_ID}"       --inbox-id "${CHATWOOT_INBOX_ID}"       --api-token "${CHATWOOT_API_TOKEN}"       --tickets 5 --concurrency 2       --watch-containers "cw-n8n"
    ;;
  bench)
    load_creds
    TICKETS="${2:-30}"
    CONC="${3:-10}"
    python3 ./bench_support_load.py       --label "default-${TICKETS}t"       --chatwoot-url "http://127.0.0.1:${CW_PORT}"       --account-id "${CHATWOOT_ACCOUNT_ID}"       --inbox-id "${CHATWOOT_INBOX_ID}"       --api-token "${CHATWOOT_API_TOKEN}"       --tickets "${TICKETS}" --concurrency "${CONC}"       --watch-containers "cw-n8n"
    ;;
  kill-test)
    load_creds
    TICKETS="${2:-30}"
    CONC="${3:-10}"
    python3 ./bench_support_load.py       --label "default-${TICKETS}t-kill"       --chatwoot-url "http://127.0.0.1:${CW_PORT}"       --account-id "${CHATWOOT_ACCOUNT_ID}"       --inbox-id "${CHATWOOT_INBOX_ID}"       --api-token "${CHATWOOT_API_TOKEN}"       --tickets "${TICKETS}" --concurrency "${CONC}"       --watch-containers "cw-n8n"       --kill-container "cw-n8n" --kill-after 4
    ;;
  status)
    CW_PORT="$(grep '^CHATWOOT_PORT=' .env 2>/dev/null | cut -d= -f2 || echo 3000)"
    N8N_PORT="$(grep '^N8N_PORT=' .env 2>/dev/null | cut -d= -f2 || echo 8080)"
    docker compose ps
    echo ""
    curl -sS -o /dev/null -w "Chatwoot (:${CW_PORT}/api): HTTP %{http_code}\n" "http://127.0.0.1:${CW_PORT}/api" || true
    curl -sS -o /dev/null -w "n8n      (:${N8N_PORT}/healthz): HTTP %{http_code}\n" "http://127.0.0.1:${N8N_PORT}/healthz" || true
    curl -sS -o /dev/null -w "Mock LLM (:8090/health): HTTP %{http_code}\n" http://127.0.0.1:8090/health || true
    ;;
  stop)
    docker compose stop
    echo "==> Stopped stack containers (volumes preserved)."
    ;;
  reset)
    read -r -p "This will DELETE all volumes and .lab_credentials.env. Continue? [y/N] " ans
    if [[ "${ans}" =~ ^[Yy]$ ]]; then
      docker compose down -v
      rm -f .lab_credentials.env
      echo "==> Volumes wiped."
    else
      echo "Aborted."
    fi
    ;;
  *)
    echo "Usage: ./start_stack.sh {up|smoke|bench|kill-test|status|stop|reset}" >&2
    exit 2
    ;;
esac
