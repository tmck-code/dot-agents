#!/usr/bin/env bash
# Stubbed checks for stack/lib/lease-ensure.sh, per-repo naming, stack health and
# bin/lease permission-error passthrough. No stack, broker, docker or network.
set -euo pipefail
cd "$(dirname "${BASH_SOURCE[0]}")/.."
ROOT="$PWD"

fail() { echo "lease-ensure: $*" >&2; exit 1; }

tmp="$(mktemp -d)"
trap 'rm -rf "$tmp"' EXIT
export HOME="$tmp/home" XDG_STATE_HOME="$tmp/state" USER=tester
mkdir -p "$HOME" "$XDG_STATE_HOME/opencode" "$tmp/bin"

# Fake lease CLI: list prints $FAKE_LIST, approve logs and writes the token file
# named by LEASE_TOKEN_FILE, revoke logs.
cat > "$tmp/bin/lease" <<'FAKE'
#!/usr/bin/env bash
case "$1" in
  list) cat "$FAKE_LIST" ;;
  approve)
    shift; echo "approve $*" >> "$FAKE_LOG"
    echo "tokfile $LEASE_TOKEN_FILE" >> "$FAKE_LOG"
    printf 'secret-token\n' > "$LEASE_TOKEN_FILE"
    echo '{"lease_id":"lease_new","expires_at":"2099-01-01T00:00:00Z","lease_token":"secret-token"}' ;;
  revoke) echo "revoke $2" >> "$FAKE_LOG"; echo '{}' ;;
esac
FAKE
chmod +x "$tmp/bin/lease"
export LEASE_BIN="$tmp/bin/lease" FAKE_LIST="$tmp/list.json" FAKE_LOG="$tmp/log"

# shellcheck disable=SC1091
. stack/lib/lease-git.sh
# shellcheck disable=SC1091
. stack/lib/lease-ensure.sh

mkrepo() { # $1 dir, $2 origin url (empty = none)
  git init -q "$1"
  [[ -z "$2" ]] || git -C "$1" remote add origin "$2"
}
mkrepo "$tmp/repo" git@github.com:acme/widget.git
mkrepo "$tmp/plain" ""
export REPO_ROOT="$tmp/repo"
unset OPENCODE_LEASE_REPO OPENCODE_LEASE_ACTIONS OPENCODE_LEASE_SERVICE OPENCODE_SESSION_ID LEASE_SESSION_NAME LEASE_FORCE_NEW || true

future() { date -u -d "+${1} seconds" +%Y-%m-%dT%H:%M:%SZ; }
ACTIONS='["contents:write","issues:write","pull_requests:write"]'
# lease JSON: id session service repos-json actions-json model expires
lease_json() {
  jq -n --arg id "$1" --arg s "$2" --arg svc "$3" --argjson r "$4" --argjson a "$5" \
    --arg m "$6" --arg e "$7" \
    '{lease_id:$id,session:$s,service:$svc,resources:$r,actions:$a,models:[$m],expires_at:$e,status:"active"}'
}
run() { : > "$FAKE_LOG"; ensure_lease deepseek-chat 8h > "$tmp/out" 2>&1; }
tok="$XDG_STATE_HOME/opencode/lease-token.acme__widget"

[[ "$(lease_session_for_repo acme/widget)" == tester-acme-widget ]] || fail "session name"
[[ "$(lease_token_file_for_repo acme/widget)" == "$tok" ]] || fail "token file name"
[[ "$(lease_session_for_repo '')" == tester-model-only ]] || fail "model-only session"

# --- reuse when everything matches ---
printf 'x\n' > "$tok"
echo "[$(lease_json lease_ok tester-acme-widget all '["acme/widget"]' "$ACTIONS" deepseek-chat "$(future 7200)")]" > "$FAKE_LIST"
run || fail "reuse run failed"
grep -q '^approve' "$FAKE_LOG" && fail "approved although a valid lease exists"
grep -q 'reusing lease_ok' "$tmp/out" || fail "no reuse message"

# --- new lease: near expiry, old same-session lease revoked, other repo untouched ---
echo "[$(lease_json lease_old tester-acme-widget all '["acme/widget"]' "$ACTIONS" deepseek-chat "$(future 300)"),
$(lease_json lease_other tester-acme-other all '["acme/other"]' "$ACTIONS" deepseek-chat "$(future 300)")]" | jq -s 'add // .' > "$tmp/l.json" 2>/dev/null \
  || echo "[$(lease_json lease_old tester-acme-widget all '["acme/widget"]' "$ACTIONS" deepseek-chat "$(future 300)"),$(lease_json lease_other tester-acme-other all '["acme/other"]' "$ACTIONS" deepseek-chat "$(future 300)")]" > "$tmp/l.json"
cp "$tmp/l.json" "$FAKE_LIST"
run || fail "near-expiry run failed"
grep -q '^approve' "$FAKE_LOG" || fail "no new lease near expiry"
grep -q "^tokfile $tok\$" "$FAKE_LOG" || fail "token not routed to the per-repo file"
grep -q '^revoke lease_old$' "$FAKE_LOG" || fail "old same-session lease not revoked"
grep -q 'lease_other' "$FAKE_LOG" && fail "another repo's lease was revoked"
grep -q 'secret-token' "$tmp/out" && fail "token printed"

# --- different actions / missing token file / forced / different model ---
echo "[$(lease_json lease_a tester-acme-widget all '["acme/widget"]' '["contents:read"]' deepseek-chat "$(future 7200)")]" > "$FAKE_LIST"
run; grep -q '^approve' "$FAKE_LOG" || fail "different actions must approve a new lease"
grep -q '^revoke lease_a$' "$FAKE_LOG" || fail "lease_a not revoked"

echo "[$(lease_json lease_ok tester-acme-widget all '["acme/widget"]' "$ACTIONS" deepseek-chat "$(future 7200)")]" > "$FAKE_LIST"
rm -f "$tok"; run; grep -q '^approve' "$FAKE_LOG" || fail "missing token file must approve"
LEASE_FORCE_NEW=1 run; grep -q '^approve' "$FAKE_LOG" || fail "--new-lease must approve"
ensure_lease claude-sonnet 8h >/dev/null 2>&1; grep -q 'approve.*claude-sonnet' "$FAKE_LOG" || fail "different model must approve"

# --- OPENCODE_LEASE_ACTIONS override changes the request ---
OPENCODE_LEASE_ACTIONS=contents:read run; grep -q 'approve.*--action contents:read' "$FAKE_LOG" || fail "actions override ignored"

# --- different repo: new session + token file ---
export REPO_ROOT="$tmp/repo2"; mkrepo "$REPO_ROOT" https://github.com/acme/gadget.git
run; grep -q 'session tester-acme-gadget' "$FAKE_LOG" || grep -q 'approve --session tester-acme-gadget' "$FAKE_LOG" || fail "other repo session"
grep -q "lease-token.acme__gadget" "$FAKE_LOG" || fail "other repo token file"
grep -q 'revoke lease_ok' "$FAKE_LOG" && fail "other repo revoked widget lease"

# --- no GitHub origin: model-only ---
export REPO_ROOT="$tmp/plain"
run || fail "model-only run failed"
grep -q 'approve --session tester-model-only --model deepseek-chat --ttl 8h --service litellm$' "$FAKE_LOG" || fail "model-only args: $(cat "$FAKE_LOG")"
grep -q 'GitHub access is off for this repo (no GitHub origin)' "$tmp/out" || fail "no model-only message"
grep -q -- '--repo' "$FAKE_LOG" && fail "model-only lease names a repo"

# --- stack health: healthy stack is not touched ---
cat > "$tmp/bin/docker" <<'FAKE'
#!/usr/bin/env bash
echo "$*" >> "$FAKE_DOCKER_LOG"
case "$*" in
  "network inspect"*) exit "${FAKE_NET_RC:-0}" ;;
  *"config --services"*) printf 'broker\nsquid\ninit\n' ;;
  *"config --format json"*)
    echo '{"services":{"broker":{"depends_on":{"init":{"condition":"service_completed_successfully"},"squid":{"condition":"service_healthy"}}},"squid":{},"init":{}}}' ;;
  *" ps "*) printf '%s\n' "$FAKE_PS" ;;
  *" up "*) echo UP-CALLED >> "$FAKE_DOCKER_LOG" ;;
esac
FAKE
chmod +x "$tmp/bin/docker"
export FAKE_DOCKER_LOG="$tmp/dlog"; : > "$FAKE_DOCKER_LOG"
# shellcheck disable=SC1091
. stack/lib/stack-health.sh
(
  PATH="$tmp/bin:$PATH"
  INIT_OK='{"Service":"init","State":"exited","ExitCode":0}'
  export FAKE_PS='[{"Service":"broker","State":"running","Health":"healthy"},{"Service":"squid","State":"running","Health":""},'"$INIT_OK"']'
  stack_is_healthy docker compose || fail "healthy stack (one-shot exited 0) reported unhealthy"
  export FAKE_PS='[{"Service":"broker","State":"running","Health":"unhealthy"},{"Service":"squid","State":"running"},'"$INIT_OK"']'
  ! stack_is_healthy docker compose || fail "unhealthy stack reported healthy"
  export FAKE_PS='[{"Service":"squid","State":"running"},'"$INIT_OK"']'
  ! stack_is_healthy docker compose || fail "partial stack reported healthy"
  export FAKE_PS='[{"Service":"broker","State":"running"},{"Service":"squid","State":"running"},{"Service":"init","State":"exited","ExitCode":1}]'
  ! stack_is_healthy docker compose || fail "failed one-shot reported healthy"
  export FAKE_PS='[{"Service":"broker","State":"exited","ExitCode":0},{"Service":"squid","State":"running"},'"$INIT_OK"']'
  ! stack_is_healthy docker compose || fail "exited long-running service reported healthy"
  FAKE_NET_RC=1 FAKE_PS='[{"Service":"broker","State":"running"},{"Service":"squid","State":"running"},'"$INIT_OK"']'
  export FAKE_NET_RC=1
  ! stack_is_healthy docker compose || fail "missing network reported healthy"
)
grep -q 'UP-CALLED' "$FAKE_DOCKER_LOG" && fail "health check started containers"

# --- bin/lease prints the broker detail verbatim on 422 / 502 ---
cat > "$tmp/bin/curl" <<'FAKE'
#!/usr/bin/env bash
out=""; while (($#)); do [[ "$1" == -o ]] && out="$2"; shift; done
printf '%s' "$FAKE_BODY" > "$out"; printf '%s' "$FAKE_CODE"
FAKE
chmod +x "$tmp/bin/curl"
detail='App is not installed on acme/widget; missing contents:write. Fix: grant it or set OPENCODE_LEASE_ACTIONS.'
for code in 422 502; do
  set +e
  err="$(PATH="$tmp/bin:$PATH" LEASE_ADMIN_TOKEN=t FAKE_CODE=$code \
    FAKE_BODY="$(jq -nc --arg d "$detail" '{detail:$d}')" \
    "$ROOT/bin/lease" approve --session s --repo acme/widget 2>&1 >/dev/null)"
  rc=$?
  set -e
  [[ $rc -ne 0 ]] || fail "approve $code exited 0"
  [[ "$err" == "$detail" ]] || fail "detail not verbatim for $code: $err"
done

echo "lease-ensure: ok"
