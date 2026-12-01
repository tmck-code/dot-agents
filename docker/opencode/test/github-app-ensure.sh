#!/usr/bin/env bash
# On-demand GitHub App setup: configured detection, skip mode, the non-terminal
# warning, and a forced run that refreshes stack.env. No network, no docker.
set -euo pipefail
cd "$(dirname "${BASH_SOURCE[0]}")/.."

fail() { echo "github-app-ensure: $*" >&2; exit 1; }

tmp="$(mktemp -d)"
trap 'rm -rf "$tmp"' EXIT

mkdir -p "$tmp/repo/scripts"
cat > "$tmp/repo/scripts/github-app-setup.sh" <<'FAKE'
#!/usr/bin/env bash
set -eu
printf 'GITHUB_APP_ID=42\n' > "$FAKE_SECRETS/stack.env"
printf 'pem\n' > "$FAKE_SECRETS/github-app.pem"
FAKE
chmod +x "$tmp/repo/scripts/github-app-setup.sh"

lib="$PWD/stack/lib/github-app.sh"

# $1 = secrets dir, $2 = OPENCODE_GITHUB_SETUP mode. Prints the resulting id and
# whether the setup ran; stdin is /dev/null so the prompt path is never taken.
run() {
  local dir="$1" mode="$2"
  # shellcheck disable=SC2016  # $DIR and $LIB expand inside the child shell
  env -i PATH="$PATH" LIB="$lib" DIR="$dir" REPO_ROOT="$tmp/repo" \
    FAKE_SECRETS="$dir" OPENCODE_GITHUB_SETUP="$mode" bash -c '
      [[ -f "$DIR/stack.env" ]] && { set -a; . "$DIR/stack.env"; set +a; }
      . "$LIB"
      ensure_github_app "$DIR"
      printf "id=%s just=%s\n" "${GITHUB_APP_ID:-}" "${GITHUB_APP_JUST_CONFIGURED:-}"
    ' </dev/null
}

configured="$tmp/configured"
mkdir -p "$configured"
printf 'GITHUB_APP_ID=7\n' > "$configured/stack.env"
printf 'pem\n' > "$configured/github-app.pem"
got="$(run "$configured" auto)"
[[ "$got" == 'id=7 just=' ]] || fail "configured secrets must be left alone: $got"

unconfigured="$tmp/unconfigured"
mkdir -p "$unconfigured"
got="$(run "$unconfigured" skip)"
[[ "$got" == 'id= just=' ]] || fail "skip must not configure: $got"
[[ ! -e "$unconfigured/stack.env" ]] || fail "skip wrote stack.env"

err="$(run "$unconfigured" auto 2>&1 >/dev/null)"
[[ "$err" == *'no GitHub App configured'* ]] || fail "auto without a terminal must warn: $err"
[[ ! -e "$unconfigured/stack.env" ]] || fail "warning path wrote stack.env"

got="$(run "$unconfigured" force)"
[[ "$got" == 'id=42 just=1' ]] || fail "force must run the setup and export the id: $got"
[[ -s "$unconfigured/github-app.pem" ]] || fail "force did not write the PEM"

echo "github-app-ensure: ok"
