#!/usr/bin/env bash
# Rootless uid defaults: detection and override order. docker is a PATH stub,
# so the test does not depend on the real daemon or DOCKER_HOST.
set -euo pipefail
cd "$(dirname "${BASH_SOURCE[0]}")/.."

fail() { echo "rootless-uid: $*" >&2; exit 1; }

tmp="$(mktemp -d)"
trap 'rm -rf "$tmp"' EXIT
mkdir "$tmp/bin"
cat > "$tmp/bin/docker" <<'FAKE'
#!/usr/bin/env bash
printf '%s\n' "${FAKE_SECURITY:-}"
FAKE
chmod +x "$tmp/bin/docker"

# Run in a clean subshell; print "OPENCODE_UID:OPENCODE_GID:LLAMA_UID:LLAMA_GID".
# $1 = FAKE_SECURITY, $2 = optional stack.env content (sourced first), rest = env.
run() {
  local sec="$1" envfile="$2"; shift 2
  env -i PATH="$tmp/bin:$PATH" FAKE_SECURITY="$sec" "$@" bash -c '
    . stack/lib/rootless.sh
    [[ -n "$1" ]] && { set -a; eval "$1"; set +a; }
    default_rootless_ids
    . stack/lib/secrets.sh
    echo "${OPENCODE_UID:-}:${OPENCODE_GID:-}:${LLAMA_UID:-}:${LLAMA_GID:-}"
  ' _ "$envfile"
}

rootless='["name=seccomp","name=rootless"]'
rootful='["name=seccomp"]'

got="$(run "$rootless" '')"
[[ "$got" == 0:0:0:0 ]] || fail "rootless default: $got"

# secrets.sh only defines functions; the id -u default is applied by
# ensure_stack_secrets, so check rootful leaves the vars unset here.
got="$(run "$rootful" '')"
[[ "$got" == ::: ]] || fail "rootful must not set ids: $got"

got="$(run "$rootless" '' OPENCODE_UID=1234 LLAMA_GID=77)"
[[ "$got" == 1234:0:0:77 ]] || fail "environment override: $got"

got="$(run "$rootless" 'OPENCODE_UID=555; LLAMA_UID=666')"
[[ "$got" == 555:0:666:0 ]] || fail "stack.env override: $got"

echo "rootless-uid: ok"
