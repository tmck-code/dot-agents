#!/usr/bin/env bash
# Stubbed checks for opencode-docker: DOCKER_HOST default, explicit value wins,
# --unsafe keeps the default daemon, and ensure replaces the old network error.
# docker, make and run.sh are stubs; nothing touches a real stack.
set -euo pipefail
cd "$(dirname "${BASH_SOURCE[0]}")/../../.."
WRAPPER="$PWD/home/general/bin/opencode-docker"

fail() { echo "launcher-ensure: $*" >&2; exit 1; }

tmp="$(mktemp -d)"
trap 'rm -rf "$tmp"' EXIT
mkdir -p "$tmp/bin" "$tmp/run" "$tmp/repo"
git init -q "$tmp/repo"

cat > "$tmp/bin/docker" <<'FAKE'
#!/usr/bin/env bash
echo "docker $*" >> "$FAKE_LOG"
exit 0
FAKE
cat > "$tmp/bin/make" <<'FAKE'
#!/usr/bin/env bash
echo "make $* DOCKER_HOST=${DOCKER_HOST:-}" >> "$FAKE_LOG"
FAKE
cat > "$tmp/run.sh" <<'FAKE'
#!/usr/bin/env bash
echo "run.sh $* DOCKER_HOST=${DOCKER_HOST:-} MODEL=${OPENCODE_MODEL:-}" >> "$FAKE_LOG"
FAKE
chmod +x "$tmp/bin/docker" "$tmp/bin/make" "$tmp/run.sh"
export FAKE_LOG="$tmp/log"

# $@ = extra env assignments, wrapper args follow "--"
launch() {
  local -a envs=()
  while [[ "$1" != -- ]]; do envs+=("$1"); shift; done
  shift
  : > "$FAKE_LOG"
  (cd "$tmp/repo" && env -i PATH="$tmp/bin:/usr/bin:/bin" HOME="$tmp" FAKE_LOG="$FAKE_LOG" OPENCODE_DOCKER_RUN_SH="$tmp/run.sh" \
     "${envs[@]}" "$WRAPPER" "$@") >"$tmp/out" 2>&1
}

touch "$tmp/run/docker.sock"
# A plain file is not a socket, so use a real one when python-free tooling allows.
if command -v socat >/dev/null 2>&1; then
  rm -f "$tmp/run/docker.sock"
  socat UNIX-LISTEN:"$tmp/run/docker.sock",fork /dev/null & sock_pid=$!
  trap 'kill $sock_pid 2>/dev/null; rm -rf "$tmp"' EXIT
  sleep 0.3
elif command -v nc >/dev/null 2>&1; then
  rm -f "$tmp/run/docker.sock"
  nc -lU "$tmp/run/docker.sock" >/dev/null 2>&1 & sock_pid=$!
  trap 'kill $sock_pid 2>/dev/null; rm -rf "$tmp"' EXIT
  sleep 0.3
fi
[[ -S "$tmp/run/docker.sock" ]] || { echo "launcher-ensure: skipped (no socat/nc to create a socket)"; exit 0; }

launch XDG_RUNTIME_DIR="$tmp/run" -- || fail "default launch failed: $(cat "$tmp/out")"
grep -q "make .*online-ensure DOCKER_HOST=unix://$tmp/run/docker.sock" "$FAKE_LOG" || fail "DOCKER_HOST default not applied: $(cat "$FAKE_LOG")"
grep -q "run.sh .*DOCKER_HOST=unix://$tmp/run/docker.sock" "$FAKE_LOG" || fail "run.sh missing DOCKER_HOST"

launch XDG_RUNTIME_DIR="$tmp/run" DOCKER_HOST=unix:///custom.sock -- || fail "explicit launch failed"
grep -q 'DOCKER_HOST=unix:///custom.sock' "$FAKE_LOG" || fail "explicit DOCKER_HOST overridden"
grep -q "docker.sock" "$FAKE_LOG" && fail "explicit DOCKER_HOST replaced"

launch XDG_RUNTIME_DIR="$tmp/run" -- --unsafe || fail "unsafe launch failed"
grep -q 'online-ensure' "$FAKE_LOG" && fail "--unsafe ran ensure"
grep -q 'run.sh --unsafe DOCKER_HOST= ' "$FAKE_LOG" || fail "--unsafe got a DOCKER_HOST default"

launch XDG_RUNTIME_DIR="$tmp/run" -- --stack || fail "--stack failed"
grep -q 'online-ensure' "$FAKE_LOG" || fail "--stack did not ensure"
launch XDG_RUNTIME_DIR="$tmp/run" -- --stack-local || fail "--stack-local failed"
grep -q 'llama-ensure' "$FAKE_LOG" || fail "--stack-local did not run llama-ensure"
grep -q 'MODEL=litellm/qwen-local' "$FAKE_LOG" || fail "--stack-local model not set"
grep -q 'run.sh --stack' "$FAKE_LOG" && fail "wrapper flag leaked to run.sh"

echo "launcher-ensure: ok"
