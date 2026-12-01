#!/usr/bin/env bash
# Git/GitHub lease arguments shared by the stack launchers.
#
# The broker mints GitHub installation tokens only when the lease:
#   - has service "all" or "github" (agent_app.py: if lease["service"] not in
#     {"github", "all"}), so a litellm-only lease cannot serve git or gh;
#   - names at least one repository (otherwise: "lease has no repositories");
#   - asks for an action that maps to a GitHub permission, e.g. contents:write.
# Defaults to the current repository and push-capable actions. Override with
# OPENCODE_LEASE_REPO and OPENCODE_LEASE_ACTIONS.

# Print OWNER/REPO for a github.com origin, or nothing.
detect_lease_repo() {
  local root="${REPO_ROOT:-$PWD}" url
  url="$(git -C "$root" config --get remote.origin.url 2>/dev/null || true)"
  case "$url" in
    git@github.com:*)       url="${url#git@github.com:}" ;;
    ssh://git@github.com/*) url="${url#ssh://git@github.com/}" ;;
    https://github.com/*)   url="${url#https://github.com/}" ;;
    *) return 0 ;;
  esac
  url="${url%.git}"
  [[ "$url" == */* ]] || return 0
  printf '%s\n' "$url"
}

# Append --repo and --action to the array named by $1.
add_git_lease_args() {
  local -n lease_argv="$1"
  local repo actions
  repo="${OPENCODE_LEASE_REPO:-$(detect_lease_repo)}"
  actions="${OPENCODE_LEASE_ACTIONS:-contents:write,pull_requests:write,issues:write}"
  if [[ -z "$repo" ]]; then
    echo "warning: no GitHub origin detected; the lease has no repositories," >&2
    echo "         so git and gh cannot mint tokens. Set OPENCODE_LEASE_REPO=OWNER/REPO." >&2
    return 0
  fi
  lease_argv+=(--repo "$repo" --action "$actions")
}

# ---- per-repo lease naming (shared by stack scripts and run.sh) -----------------
# Session:    ${USER}-<owner>-<repo>, or ${USER}-model-only without a GitHub repo.
# Token file: $STATE_DIR/lease-token.<owner>__<repo> (lease-token.model-only).
# Both are limited to [A-Za-z0-9._-]. The old global lease-token file is only a
# read fallback in run.sh; it needs no migration.

lease_sanitize() { printf '%s' "$1" | tr -c 'A-Za-z0-9._-' '_'; }

# Print OWNER/REPO (OPENCODE_LEASE_REPO wins), or nothing.
lease_repo() {
  if [[ -n "${OPENCODE_LEASE_REPO:-}" ]]; then
    printf '%s\n' "$OPENCODE_LEASE_REPO"
  else
    detect_lease_repo
  fi
}

lease_state_dir() { printf '%s\n' "${XDG_STATE_HOME:-$HOME/.local/state}/opencode"; }

lease_session_for_repo() {
  local repo="$1" user="${USER:-agent}"
  if [[ -z "$repo" ]]; then
    lease_sanitize "$user-model-only"
  else
    lease_sanitize "$user-${repo//\//-}"
  fi
  echo
}

lease_token_file_for_repo() {
  local repo="$1" key
  if [[ -z "$repo" ]]; then key="model-only"; else key="${repo//\//__}"; fi
  printf '%s/lease-token.%s\n' "$(lease_state_dir)" "$(lease_sanitize "$key")"
}
