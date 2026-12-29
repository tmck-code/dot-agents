#!/usr/bin/env bash
# OPENCODE_DOCKER_ARGS must not widen isolation. Each rejected flag is tried in
# every accepted form. A fake docker records calls, so the test can assert that
# a rejection happens before any docker command. OPENCODE_I_ACCEPT_UNSAFE=1
# turns a rejection into a warning and an audit line.
set -euo pipefail
cd "$(dirname "${BASH_SOURCE[0]}")/.."

tmp="$(mktemp -d /tmp/opencode-docker-args.XXXXXX)"
cleanup() { rm -rf "$tmp"; }
trap cleanup EXIT

fakebin="$tmp/bin"
mkdir -p "$fakebin"
cat > "$fakebin/docker" <<'FAKE'
#!/usr/bin/env bash
set -euo pipefail
printf '%s\n' "$*" >> "$FAKE_LOG"
case "$1" in
  image)
    if [[ "${2:-}" == "inspect" && "${3:-}" == "--format" ]]; then
      echo 60917
    fi
    exit 0
    ;;
  info)
    case "$*" in
      *OperatingSystem*) printf '%s\n' "${FAKE_OS:-Fake Linux}" ;;
      *SecurityOptions*) printf '%s\n' "${FAKE_SECURITY:-[\"name=seccomp,profile=builtin\",\"name=rootless\"]}" ;;
    esac
    exit 0
    ;;
  network)
    if [[ -n "${FAKE_NO_STACK:-}" ]]; then exit 1; fi
    exit 0
    ;;
  inspect)
    echo healthy
    exit 0
    ;;
  exec)
    printf '%s\n' '{"lease_id":"L1","key":"sk-test-virtual","base_url":"http://litellm:4000"}'
    exit 0
    ;;
  run)
    printf 'RUN %s\n' "$*"
    exit 0
    ;;
  *)
    exit 0
    ;;
esac
FAKE
chmod +x "$fakebin/docker"

home="$tmp/home"
repo="$tmp/repo"
mkdir -p "$home/.ssh" "$home/.config/gh" "$repo" "$tmp/state" "$tmp/claude"
printf 'private key placeholder\n' > "$home/.ssh/id_rsa"
printf 'hosts: {}\n' > "$home/.config/gh/hosts.yml"
git -C "$repo" init -q -b main
git -C "$repo" config user.name "Test"
git -C "$repo" config user.email "test@example.invalid"
git -C "$repo" commit -q --allow-empty -m init
audit="$tmp/state/opencode/audit.jsonl"

# Runs a command with the fake docker first on PATH and temporary state.
run() {
  PATH="$fakebin:$PATH" FAKE_LOG="$tmp/log" HOME="$home" REPO_ROOT="$repo" \
    XDG_STATE_HOME="$tmp/state" CLAUDE_CONFIG_DIR="$tmp/claude" \
    LEASE_TOKEN="lst_test.abc" "$@"
}

# Runs ./run.sh and records its exit status in $status without stopping.
launch() {
  : > "$tmp/log"
  set +e
  run "$@" >"$tmp/out" 2>"$tmp/err" </dev/null
  status=$?
  set -e
}

fail() { echo "docker-args: $*" >&2; exit 1; }

# Each entry is one OPENCODE_DOCKER_ARGS value that must be rejected.
rejected=(
  '--privileged' '--privileged=true'
  '--network host' '--network=host' '--net host' '--net=host'
  '--pid host' '--pid=host' '--ipc host' '--ipc=host' '--uts host' '--uts=host'
  '--userns host' '--userns=host' '--cgroupns host' '--cgroupns=host'
  '--cap-add ALL' '--cap-add=SYS_ADMIN'
  '--security-opt seccomp=unconfined' '--security-opt=apparmor=unconfined'
  '--device /dev/kmsg' '--device=/dev/kmsg'
  '--user 0' '--user=0:0' '-u 0' '-u0' '-itu0'
  '--volume /:/h' '--volume=/:/h' '-v /:/h' '-v/:/h' '-itv /:/x' '-dv /:/x'
  '--mount type=bind,src=/,dst=/h' '--mount=type=bind,src=/,dst=/h'
  '--volumes-from other'
  '--env FOO=bar --network=host'
)

for value in "${rejected[@]}"; do
  launch env OPENCODE_DOCKER_ARGS="$value" ./run.sh --shell -c true
  [[ $status -eq 2 ]] || fail "'$value' exited $status, expected 2"
  grep -q 'OPENCODE_DOCKER_ARGS' "$tmp/err" || fail "'$value' gave no explanation"
  [[ ! -s "$tmp/log" ]] || fail "'$value' reached docker: $(head -1 "$tmp/log")"
done

# --- harmless flags are accepted and passed through ---------------------------------
for value in '--env FOO=bar' '-e FOO=bar' '--name hoi-test-args' '--env FOO=bar --env BAZ=1'; do
  launch env OPENCODE_DOCKER_ARGS="$value" ./run.sh --shell -c true
  [[ $status -eq 0 ]] || { cat "$tmp/err" >&2; fail "'$value' exited $status, expected 0"; }
  grep -q '^run --rm --init' "$tmp/log" || fail "'$value' did not start the container"
  run_line="$(grep '^run --rm --init' "$tmp/log")"
  [[ "$run_line" == *"$value"* ]] || fail "'$value' was not passed to docker run"
done

# --- --share mounts only the named paths read-only ----------------------------------
share_name='bundle file.zip'
share_file="$repo/$share_name"
work="$tmp/state/opencode/sessions/20260101T120000-abc123/work"
printf 'zip placeholder\n' > "$share_file"
chmod 0644 "$share_file"
launch env OPENCODE_SESSION_ID=20260101T120000-abc123 \
  ./run.sh --share "$share_file" --shell -c true
[[ $status -eq 0 ]] || { cat "$tmp/err" >&2; fail "--share exited $status, expected 0"; }
grep -q -- "-v $share_file:$work/$share_name:ro" "$tmp/log" \
  || fail "--share did not mount the in-repo file into the session clone"
grep -q "OPENCODE_SHARED_FILES=$work/$share_name" "$tmp/log" \
  || fail "--share did not list the clone path in OPENCODE_SHARED_FILES"

work2="$tmp/state/opencode/sessions/20260101T120002-abc124/work"
launch env OPENCODE_SESSION_ID=20260101T120002-abc124 \
  ./run.sh --share="$share_file" --shell -c true
[[ $status -eq 0 ]] || { cat "$tmp/err" >&2; fail "--share=VALUE exited $status, expected 0"; }
grep -q -- "-v $share_file:$work2/$share_name:ro" "$tmp/log" \
  || fail "--share=VALUE did not mount the file read-only"

outside="$tmp/outside.zip"
printf 'outside\n' > "$outside"
chmod 0644 "$outside"
launch env OPENCODE_SESSION_ID=20260101T120001-def456 \
  ./run.sh --share "$outside" --shell -c true
[[ $status -eq 0 ]] || { cat "$tmp/err" >&2; fail "--share outside exited $status, expected 0"; }
grep -q -- "-v $outside:$outside:ro" "$tmp/log" \
  || fail "--share outside did not keep its absolute path"
grep -q "OPENCODE_SHARED_FILES=$outside" "$tmp/log" \
  || fail "--share outside was not listed in OPENCODE_SHARED_FILES"

launch ./run.sh --share "$repo/missing.zip" --shell -c true
[[ $status -eq 2 ]] || fail "--share missing exited $status, expected 2"
[[ ! -s "$tmp/log" ]] || fail "--share missing reached docker: $(head -1 "$tmp/log")"

printf 'private\n' > "$repo/secret.zip"
chmod 0600 "$repo/secret.zip"
launch ./run.sh --share "$repo/secret.zip" --shell -c true
[[ $status -eq 1 ]] || fail "--share unreadable exited $status, expected 1"
grep -q 'not readable by other users' "$tmp/err" \
  || fail "--share unreadable gave no permission explanation"
! grep -q 'secret.zip' "$tmp/log" || fail "--share unreadable started the container"

# --- override path ------------------------------------------------------------------
: > "$audit" 2>/dev/null || true
launch env OPENCODE_DOCKER_ARGS='--network=host' OPENCODE_I_ACCEPT_UNSAFE=1 \
  ./run.sh --shell -c true
[[ $status -eq 0 ]] || { cat "$tmp/err" >&2; fail "override exited $status, expected 0"; }
grep -q 'WARNING: OPENCODE_DOCKER_ARGS' "$tmp/err" || fail "override printed no warning"
grep -q -- '--network=host' "$tmp/log" || fail "overridden flag was not passed to docker run"
jq -e 'select(.event == "docker_args.override" and .outcome == "warn"
              and .detail.flag == "--network=host")' "$audit" >/dev/null \
  || fail "no docker_args.override audit line"

echo "docker-args: ok"
