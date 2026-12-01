#!/usr/bin/env bash
# One-command local-model workflow for the hardened OpenCode stack.
#
#   ./stack/llama.sh ensure    # start only if not healthy, reuse or approve a lease
#   ./stack/llama.sh up        # resolve model, start profile, approve qwen-local lease
#   ./stack/llama.sh lease     # approve another qwen-local lease
#   ./stack/llama.sh status    # show the container, health and context
#   ./stack/llama.sh logs      # follow llama.cpp logs
#   ./stack/llama.sh down      # stop only the llama service
#
# Environment:
#   LLAMA_MODEL_PATH  GGUF path. Defaults to the qwen3.5:4b Ollama blob.
#   LLAMA_GPU         auto (default), 1, or 0.
#   LLAMA_CTX_SIZE    65536 by default.
#   LLAMA_SESSION     Lease session name (default: $USER-llama).
#   LLAMA_TTL         Lease TTL (default: 1h).
#   LEASE_ADMIN_TOKEN_FILE  Set to stack/secrets/broker-admin.token by this script.
#   OPENCODE_SESSION_ID     Lease session id; used before LLAMA_SESSION when set.
#   OPENCODE_EGRESS_SUBNET  Egress network subnet; must be inside 10/8, 172.16/12
#                           or 192.168/16.
set -euo pipefail

cd "$(dirname "${BASH_SOURCE[0]}")/.."

# shellcheck source=stack/lib/lease-git.sh disable=SC1091
. stack/lib/lease-git.sh
# shellcheck source=stack/lib/github-app.sh disable=SC1091
. stack/lib/github-app.sh
# shellcheck source=stack/lib/lease-ensure.sh disable=SC1091
. stack/lib/lease-ensure.sh
# shellcheck source=stack/lib/stack-health.sh disable=SC1091
. stack/lib/stack-health.sh

BASE=(docker compose -f stack/docker-compose.yml)
GPU_OVERRIDE=(-f stack/docker-compose.llama-gpu.yml)
command_name="${1:-up}"
shift || true

die() { echo "llama: $*" >&2; exit 1; }

usage() {
  cat <<'EOF'
Usage: llama.sh <command> [options]

Commands:
  ensure           Start the llama profile only when not healthy; reuse or approve a lease
  up [--no-lease]  Resolve the model, start the llama profile, approve a lease
  lease            Approve a qwen-local lease against an already-running stack

Options (up/lease/ensure): --new-lease approves a new lease even when the saved one is valid.
  status           Show container state, health and model context
  logs             Follow llama.cpp logs
  down             Stop the llama service; leave the rest of the stack running

Environment:
  LLAMA_MODEL_PATH, LLAMA_GPU=auto|1|0, LLAMA_CTX_SIZE,
  LLAMA_SESSION, LLAMA_TTL, LEASE_ADMIN_TOKEN
EOF
}

detect_gpu() {
  case "${LLAMA_GPU:-auto}" in
    1|yes|true) echo 1 ;;
    0|no|false) echo 0 ;;
    auto)
      if command -v nvidia-smi >/dev/null 2>&1 && nvidia-smi -L >/dev/null 2>&1; then
        echo 1
      else
        echo 0
      fi
      ;;
    *) die "LLAMA_GPU must be auto, 1 or 0" ;;
  esac
}

compose_cmd() {
  local gpu
  gpu="$(detect_gpu)"
  local args=("${BASE[@]}" --profile llama)
  if ((gpu)); then
    args+=("${GPU_OVERRIDE[@]}")
  fi
  printf '%s\n' "${args[@]}"
}

resolve_model() {
  if [[ -z "${LLAMA_MODEL_PATH:-}" ]]; then
    LLAMA_MODEL_PATH="$(./stack/llama-model.sh)"
    export LLAMA_MODEL_PATH
  fi
  [[ -f "$LLAMA_MODEL_PATH" ]] || die "model file not found: $LLAMA_MODEL_PATH"
  [[ -r "$LLAMA_MODEL_PATH" ]] || die "model file is not readable: $LLAMA_MODEL_PATH"
  echo "llama: model $LLAMA_MODEL_PATH"
}

ensure_stack_env() {
  # shellcheck disable=SC1091
  . stack/lib/secrets.sh
  # shellcheck disable=SC1091
  . stack/lib/rootless.sh
  validate_egress_subnet || exit 1
  # stack.env is read before the defaults so explicit values win.
  if [[ -f stack/secrets/stack.env ]]; then
    set -a
    # shellcheck disable=SC1091
    . stack/secrets/stack.env
    set +a
  fi
  default_rootless_ids
  ensure_stack_secrets stack/secrets
  if [[ -f stack/secrets/stack.env ]]; then
    set -a
    # shellcheck disable=SC1091
    . stack/secrets/stack.env
    set +a
  fi
  export LEASE_ADMIN_TOKEN_FILE="$PWD/stack/secrets/broker-admin.token"
}

load_admin_token() {
  ensure_stack_env
}

approve_lease() {
  load_admin_token
  LEASE_SESSION_NAME="${LLAMA_SESSION:-}"
  ensure_lease qwen-local "${LLAMA_TTL:-1h}" || return 1
  cat <<MSG

llama: local model is ready.
  OpenCode model: litellm/qwen-local
  Launch with:    OPENCODE_MODEL=litellm/qwen-local make run
  Or switch in the TUI: /model litellm/qwen-local
MSG
}

# Start the llama profile only when the stack is not healthy.
cmd_ensure() {
  while (($#)); do
    case "$1" in
      --new-lease) LEASE_FORCE_NEW=1; shift ;;
      -h|--help) usage; exit 0 ;;
      *) die "unknown ensure option: $1" ;;
    esac
  done
  ensure_stack_env
  ensure_github_app
  local args
  mapfile -t args < <(compose_cmd)
  if stack_is_healthy "${args[@]}"; then
    echo "llama: stack is running"
  else
    resolve_model
    echo "llama: starting the stack with the llama profile (this can take a minute)"
    "${args[@]}" up -d --wait
    register_keygen_key stack/secrets/litellm-keygen.key
  fi
  LEASE_SESSION_NAME="${LLAMA_SESSION:-}"
  ensure_lease qwen-local "${LLAMA_TTL:-1h}"
}

cmd_up() {
  local no_lease=0
  while (($#)); do
    case "$1" in
      --no-lease) no_lease=1; shift ;;
      --new-lease) LEASE_FORCE_NEW=1; shift ;;
      -h|--help) usage; exit 0 ;;
      *) die "unknown up option: $1" ;;
    esac
  done

  local gpu
  gpu="$(detect_gpu)"
  resolve_model
  ensure_stack_env
  ensure_github_app
  echo "llama: starting with LLAMA_GPU=$gpu LLAMA_CTX_SIZE=${LLAMA_CTX_SIZE:-65536}"
  local args=("${BASE[@]}" --profile llama)
  ((gpu)) && args+=("${GPU_OVERRIDE[@]}")
  "${args[@]}" up -d --wait
  register_keygen_key stack/secrets/litellm-keygen.key
  if ((no_lease)); then
    echo "llama: started without a lease; run ./stack/llama.sh lease when ready"
    return 0
  fi
  approve_lease
}

cmd_lease() {
  [[ "${1:-}" == "--new-lease" ]] && LEASE_FORCE_NEW=1
  ensure_stack_env
  ensure_github_app
  if [[ "${GITHUB_APP_JUST_CONFIGURED:-}" == 1 ]]; then
    echo "llama: recreating the broker with the new App credentials"
    "${BASE[@]}" up -d --wait broker
  fi
  approve_lease
}

cmd_status() {
  local args
  mapfile -t args < <(compose_cmd)
  "${args[@]}" ps llama
  if ! docker inspect opencode-llama >/dev/null 2>&1; then
    echo "llama: opencode-llama does not exist"
    return 0
  fi
  local state health
  state="$(docker inspect --format '{{.State.Status}}' opencode-llama)"
  if [[ "$state" != "running" ]]; then
    echo "llama: opencode-llama is $state"
    return 0
  fi
  health="$(docker inspect --format '{{if .State.Health}}{{.State.Health.Status}}{{else}}{{.State.Status}}{{end}}' opencode-llama)"
  echo "llama: health=$health"
  if [[ "$health" == "healthy" ]]; then
    # The key is read from the secret file inside the container, so it is never
    # in the host argv.
    docker exec opencode-llama sh -c 'curl -fsS -H "Authorization: Bearer $(cat /run/secrets/llama_api_key)" http://127.0.0.1:8080/v1/models' \
      | jq -r '.data[0] | "llama: model=\(.id) context=\(.meta.n_ctx) train=\(.meta.n_ctx_train)"' 2>/dev/null \
      || true
    docker exec opencode-llama sh -c 'nvidia-smi --query-gpu=memory.used,memory.free --format=csv,noheader' 2>/dev/null \
      | sed 's/^/llama: gpu memory used,free = /' || true
  fi
}

cmd_logs() {
  local args
  mapfile -t args < <(compose_cmd)
  "${args[@]}" logs -f llama
}

cmd_down() {
  "${BASE[@]}" --profile llama stop llama
  echo "llama: stopped; the rest of the stack is unchanged"
}

case "$command_name" in
  ensure) cmd_ensure "$@" ;;
  up) cmd_up "$@" ;;
  lease) cmd_lease "$@" ;;
  status) cmd_status "$@" ;;
  logs) cmd_logs "$@" ;;
  down) cmd_down "$@" ;;
  -h|--help|help) usage ;;
  *) die "unknown command: $command_name (try --help)" ;;
esac
