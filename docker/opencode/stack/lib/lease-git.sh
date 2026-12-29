#!/usr/bin/env bash
# Git/GitHub lease helpers shared by the stack launchers.
#
# The broker mints GitHub installation tokens only when the lease:
#   - has service "all" or "github" (agent_app.py rejects litellm-only leases);
#   - names at least one repository (otherwise: "lease has no repositories");
#   - asks for an action that maps to a GitHub permission, e.g. contents:write.
# Defaults to the current repository and push-capable actions. Override with
# OPENCODE_LEASE_REPO and OPENCODE_LEASE_ACTIONS.

# Print OWNER/REPO for a GitHub origin, or nothing.
detect_lease_repo() {
  local root="${REPO_ROOT:-$PWD}" url
  url="$(git -C "$root" config --get remote.origin.url 2>/dev/null || true)"
  case "$url" in
    https://*@github.com/*) url="${url#https://*@github.com/}" ;;
    https://github.com/*)   url="${url#https://github.com/}" ;;
    ssh://git@github.com/*) url="${url#ssh://git@github.com/}" ;;
    git@github.com:*)       url="${url#git@github.com:}" ;;
    *) return 0 ;;
  esac
  url="${url%.git}"
  [[ "$url" == */* ]] || return 0
  printf '%s\n' "$url"
}
