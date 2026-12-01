#!/usr/bin/env bash
# One-command GitHub App setup for the OpenCode lease broker.
#
# Creates the App through GitHub's App Manifest flow, stores the credentials in
# KeePassXC, and writes the stack secrets. See scripts/github_app_setup.py.
set -euo pipefail

self="${BASH_SOURCE[0]}"
if command -v realpath >/dev/null 2>&1; then
  self="$(realpath "$self")"
fi
here="$(cd "$(dirname "$self")" && pwd -P)"
exec python3 "$here/github_app_setup.py" "$@"
