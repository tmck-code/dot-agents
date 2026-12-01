#!/usr/bin/env bash
# github_ssh_to_https: GitHub SSH origin -> HTTPS for the session clone.
# Extracts the pure function from run.sh; needs no Docker, stack or network.
set -euo pipefail
cd "$(dirname "${BASH_SOURCE[0]}")/.."

fail() { echo "origin-url: $*" >&2; exit 1; }

sed -n '/^# BEGIN github_ssh_to_https$/,/^# END github_ssh_to_https$/p' run.sh > /tmp/origin-url.$$.sh
trap 'rm -f /tmp/origin-url.$$.sh' EXIT
# shellcheck disable=SC1090
. /tmp/origin-url.$$.sh
declare -F github_ssh_to_https >/dev/null || fail "function not found in run.sh"

want='https://github.com/acme/repo.git'
accept=(
  'git@github.com:acme/repo'
  'git@github.com:acme/repo.git'
  'ssh://git@github.com/acme/repo'
  'ssh://git@github.com/acme/repo.git'
  'ssh://git@github.com:22/acme/repo'
  'ssh://git@github.com:22/acme/repo.git'
  'ssh://github.com/acme/repo.git'
  'git@GitHub.COM:acme/repo.git'
)
for u in "${accept[@]}"; do
  got="$(github_ssh_to_https "$u")"
  [[ "$got" == "$want" ]] || fail "accept '$u': got '$got', want '$want'"
done

got="$(github_ssh_to_https 'git@github.com:a.b_c-d/r.e_p-o.git')"
[[ "$got" == 'https://github.com/a.b_c-d/r.e_p-o.git' ]] || fail "allowed chars: got '$got'"

reject=(
  ''
  'https://github.com/acme/repo.git'
  'git@github.com.evil.example:acme/repo.git'
  'git@evilgithub.com:acme/repo.git'
  'ssh://git@github.com.evil.example/acme/repo.git'
  'ssh://git@evilgithub.com/acme/repo'
  'git@gitlab.com:acme/repo.git'
  'ssh://git@gitlab.com/acme/repo.git'
  'other@github.com:acme/repo.git'
  'ssh://other@github.com/acme/repo.git'
  'ssh://git@github.com:2222/acme/repo.git'
  'git@github.com:acme/repo/extra.git'
  'git@github.com:acme'
  'git@github.com:/repo'
  'git@github.com:-acme/repo'
  'git@github.com:acme/-repo'
  'git@github.com:../repo'
  'git@github.com:./repo'
  'git@github.com:acme/.git'
  'git@github.com:acme/re..po'
  'git@github.com:acme/repo.git.git/x'
  'git@github.com:ac me/repo'
  'git@github.com:acme/re$po'
  'git@github.com:acme/repo;rm'
  'ssh://git@github.com/acme/repo/extra'
  '/srv/git/repo.git'
)
for u in "${reject[@]}"; do
  got="$(github_ssh_to_https "$u")"
  [[ -z "$got" ]] || fail "reject '$u': got '$got'"
done

echo "origin-url: ok"
