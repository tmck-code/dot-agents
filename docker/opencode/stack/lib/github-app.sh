#!/usr/bin/env bash
# On-demand GitHub App setup for the stack launchers.
#
# Safe mode gets git/gh credentials from a GitHub App that a human must register
# once: GitHub has no API for creating an App without an owner consenting in a
# browser. This helper detects missing credentials on the first stack start,
# offers to run scripts/github-app-setup.sh, and re-reads stack.env so the
# broker starts with the new App id.
#
# OPENCODE_GITHUB_SETUP:
#   auto (default)  prompt when interactive, warn and continue otherwise
#   skip            never prompt
#   force           run the setup without prompting (still needs a terminal)

github_app_configured() {
  local dir="${1:-stack/secrets}" app_id
  [[ -f "$dir/stack.env" ]] || return 1
  app_id="$(sed -n 's/^GITHUB_APP_ID=//p' "$dir/stack.env" | tail -n 1)"
  [[ -n "$app_id" ]] || return 1
  [[ -s "$dir/github-app.pem" ]]
}

refresh_stack_env() {
  local dir="${1:-stack/secrets}"
  [[ -f "$dir/stack.env" ]] || return 0
  set -a
  # shellcheck disable=SC1090,SC1091
  . "$dir/stack.env"
  set +a
}

ensure_github_app() {
  local dir="${1:-stack/secrets}" mode="${OPENCODE_GITHUB_SETUP:-auto}" script answer root
  if github_app_configured "$dir"; then
    return 0
  fi
  [[ "$mode" == skip ]] && return 0
  root="${REPO_ROOT:-$(git rev-parse --show-toplevel 2>/dev/null || pwd)}"
  script="$root/scripts/github-app-setup.sh"
  if [[ "$mode" != force ]] && ! [[ -t 0 && -t 2 ]]; then
    echo "warning: no GitHub App configured; git and gh cannot mint tokens." >&2
    echo "         Run '$script' once from a terminal." >&2
    return 0
  fi
  if [[ "$mode" != force ]]; then
    printf 'GitHub App is not configured. Set it up now? [Y/n] ' >&2
    read -r answer || answer=n
    case "${answer:-y}" in
      [Nn]*)
        echo "warning: continuing without GitHub credentials" >&2
        return 0
        ;;
    esac
  fi
  if ! "$script"; then
    echo "warning: GitHub App setup did not finish; continuing without credentials" >&2
    return 0
  fi
  refresh_stack_env "$dir"
  export GITHUB_APP_JUST_CONFIGURED=1
}
