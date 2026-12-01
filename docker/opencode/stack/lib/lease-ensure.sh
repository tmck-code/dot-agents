#!/usr/bin/env bash
# Shared lease ensure for online.sh and llama.sh.
#
# ensure_lease MODEL_ALIAS TTL
#   Reuses the saved lease when it is active, belongs to this repo's session, has
#   the same service/repo/actions/model, its token file exists and more than
#   LEASE_MIN_REMAINING_SECONDS (default 900) remain. Otherwise approves a new
#   lease (token goes to the per-repo token file), then revokes only the previous
#   leases of the SAME session name. LEASE_FORCE_NEW=1 skips the reuse check.
#
# Expects lease-git.sh to be sourced. LEASE_BIN overrides ./bin/lease (tests).

# jq filter: active leases of session $s.
_LEASE_ACTIVE='(if type == "array" then . else (.leases // []) end)
  | map(select(.status == "active" and .session == $s))'

# jq filter: active session leases that match the wanted shape and have more
# than $min seconds left; prints the lease id that expires last.
_LEASE_REUSABLE="$_LEASE_ACTIVE"'
  | map(select(.service == $svc
      and ((.resources // [] | sort) == (if $repo == "" then [] else [$repo] end))
      and ($repo == "" or ((.actions // [] | sort)
            == ($actions | split(",") | map(gsub(" "; "")) | sort)))
      and ((.models // []) | index($model) != null)
      and (((.expires_at | sub("\\.[0-9]+"; "") | sub("\\+00:00$"; "Z")
             | fromdateiso8601) - now) > $min)))
  | sort_by(.expires_at) | last | .lease_id // empty'

ensure_lease() {
  local model="$1" ttl="$2"
  local lease_bin="${LEASE_BIN:-./bin/lease}"
  local repo service actions session tokfile min
  repo="$(lease_repo)"
  min="${LEASE_MIN_REMAINING_SECONDS:-900}"
  tokfile="$(lease_token_file_for_repo "$repo")"
  session="${OPENCODE_SESSION_ID:-${LEASE_SESSION_NAME:-$(lease_session_for_repo "$repo")}}"
  local -a args=(--session "$session" --model "$model" --ttl "$ttl")
  if [[ -z "$repo" ]]; then
    service=litellm
    actions=""
    echo "GitHub access is off for this repo (no GitHub origin)"
    args+=(--service litellm)
  else
    service="${OPENCODE_LEASE_SERVICE:-all}"
    actions="${OPENCODE_LEASE_ACTIONS:-contents:write,pull_requests:write,issues:write}"
    args+=(--service "$service" --repo "$repo" --action "$actions")
  fi

  local list="" old_ids="" reuse=""
  list="$("$lease_bin" list 2>/dev/null)" || list=""
  if [[ -n "$list" ]]; then
    old_ids="$(jq -r --arg s "$session" "$_LEASE_ACTIVE | .[].lease_id" <<<"$list" 2>/dev/null || true)"
    if [[ "${LEASE_FORCE_NEW:-0}" != 1 && -s "$tokfile" ]]; then
      reuse="$(jq -r --arg s "$session" --arg svc "$service" --arg repo "$repo" \
        --arg model "$model" --arg actions "$actions" --argjson min "$min" \
        "$_LEASE_REUSABLE" <<<"$list" 2>/dev/null || true)"
    fi
  fi
  if [[ -n "$reuse" ]]; then
    echo "lease: reusing $reuse (session=$session)"
    return 0
  fi

  mkdir -p "$(dirname "$tokfile")"
  local out new_id id
  echo "lease: approving a new lease (session=$session model=$model ttl=$ttl)"
  out="$(LEASE_TOKEN_FILE="$tokfile" "$lease_bin" approve "${args[@]}")" || return 1
  new_id="$(jq -r '.lease_id // empty' <<<"$out" 2>/dev/null || true)"
  jq -r '"lease: \(.lease_id) expires \(.expires_at)"' <<<"$out" 2>/dev/null || true
  for id in $old_ids; do
    [[ "$id" == "$new_id" ]] && continue
    "$lease_bin" revoke "$id" >/dev/null 2>&1 || echo "lease: could not revoke old lease $id" >&2
  done
}
