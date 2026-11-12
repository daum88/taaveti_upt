#!/usr/bin/env bash
#
# Set up the Ollama LLM backend for the AI agents; local inference has no API charges.
#
# Supports two modes:
#   local (default) — runs Qwen3.5 9B GGUF locally, no account or API charges
#   cloud           — uses Ollama Cloud (gpt-oss:20b-cloud); needs sign-in and usage credits
#
# Usage:
#   scripts/setup-ollama.sh              # local qwen3.5:9b-q4_K_M
#   scripts/setup-ollama.sh local        # local qwen3.5:9b-q4_K_M
#   MODEL=qwen3:8b scripts/setup-ollama.sh local
#   MODEL=gpt-oss:20b-cloud scripts/setup-ollama.sh cloud
#
set -euo pipefail

MODE="${1:-local}"
[[ "$MODE" == local || "$MODE" == cloud ]] || { printf 'Usage: %s [local|cloud]\n' "$0" >&2; exit 2; }
OLLAMA_SESSION="ollama"
OLLAMA_CONTEXT_LENGTH="${OLLAMA_CONTEXT_LENGTH:-131072}"

if [ "$MODE" = "cloud" ]; then
  MODEL="${MODEL:-gpt-oss:20b-cloud}"
else
  MODEL="${MODEL:-qwen3.5:9b-q4_K_M}"
fi

if [[ "$MODE" == local && "$MODEL" == *cloud* ]]; then
  printf 'Cloud models require explicit cloud mode and usage credits.\n' >&2
  exit 2
fi

log() { printf '\033[1;34m[setup-ollama]\033[0m %s\n' "$*"; }
die() { printf '\033[1;31m[setup-ollama] ERROR:\033[0m %s\n' "$*" >&2; exit 1; }

if [[ "$MODE" == local ]]; then
  [[ "$OLLAMA_CONTEXT_LENGTH" =~ ^[1-9][0-9]*$ ]] || die "OLLAMA_CONTEXT_LENGTH must be a positive integer"
fi

# 1. Install ollama if missing
if ! command -v ollama >/dev/null 2>&1; then
  log "Installing ollama via Homebrew..."
  command -v brew >/dev/null 2>&1 || die "Homebrew not found. Install from https://brew.sh"
  brew install ollama
fi
log "ollama: $(ollama --version 2>/dev/null | head -1)"

# 2. Start the ollama server in tmux
if ! curl -sf http://localhost:11434/api/tags >/dev/null 2>&1; then
  command -v tmux >/dev/null 2>&1 || die "tmux is required"
  log "Starting ollama server in tmux session '$OLLAMA_SESSION'..."
  tmux has-session -t "$OLLAMA_SESSION" 2>/dev/null && die "Session '$OLLAMA_SESSION' already exists; inspect it first."
  if [[ "$MODE" == local ]]; then
    tmux new-session -d -s "$OLLAMA_SESSION" -n serve "exec env OLLAMA_NO_CLOUD=1 OLLAMA_CONTEXT_LENGTH=$OLLAMA_CONTEXT_LENGTH ollama serve"
  else
    tmux new-session -d -s "$OLLAMA_SESSION" -n serve 'exec ollama serve'
  fi
  for _ in $(seq 1 20); do
    curl -sf http://localhost:11434/api/tags >/dev/null 2>&1 && break
    sleep 1
  done
fi
curl -sf http://localhost:11434/api/tags >/dev/null 2>&1 || die "ollama server did not come up on :11434"
log "ollama server is up."

# 3. Cloud sign-in / local model pull
if [[ "$MODEL" == *cloud ]]; then
  log "Cloud model requested ($MODEL). Verifying access..."
  if ! ollama run "$MODEL" "say ok" >/dev/null 2>&1; then
    log "Not signed in or no access. Launching sign-in (authenticate in your browser)..."
    ollama signin || true
    ollama run "$MODEL" "say ok" >/dev/null 2>&1 \
      || die "Cannot run '$MODEL'. It may require a paid Ollama subscription, or sign-in failed. Try scripts/setup-ollama.sh local instead."
  fi
else
  log "Pulling local model $MODEL (first time may take a few minutes)..."
  ollama pull "$MODEL"
fi
log "Model '$MODEL' is ready."

# 4. Point .env at ollama + this model
ENV_FILE=".env"
[ -f "$ENV_FILE" ] || { [ -f .env.example ] && cp .env.example "$ENV_FILE"; }
[ -f "$ENV_FILE" ] || die "No .env and no .env.example to seed it from."

set_env() {  # key value
  local key="$1" val="$2"
  if grep -qE "^${key}=" "$ENV_FILE"; then
    # portable in-place edit (macOS/BSD + GNU sed)
    sed -i.bak -E "s|^${key}=.*|${key}=${val}|" "$ENV_FILE" && rm -f "${ENV_FILE}.bak"
  else
    printf '%s=%s\n' "$key" "$val" >> "$ENV_FILE"
  fi
}
set_env LLM_PROVIDER ollama
set_env OLLAMA_MODEL "$MODEL"
if [[ "$MODE" == local ]]; then
  if ! grep -qE '^LLM_REQUEST_TIMEOUT_SECONDS=' "$ENV_FILE"; then
    set_env LLM_REQUEST_TIMEOUT_SECONDS 600
  fi
  if ! grep -qE '^OLLAMA_REASONING_EFFORT=' "$ENV_FILE"; then
    set_env OLLAMA_REASONING_EFFORT none
  fi
fi
log "Updated $ENV_FILE: LLM_PROVIDER=ollama, OLLAMA_MODEL=$MODEL"

cat <<EOF

Done. Next:
  1. Restart the app server so it picks up .env (see the tmux skill / AGENTS.md).
  2. Health check:  curl -s http://localhost:8080/api/health | python3 -m json.tool
     -> expect provider.reachable = true
EOF
