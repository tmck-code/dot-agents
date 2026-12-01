#!/usr/bin/env bash
# Rootless Docker detection, shared by run.sh and the stack launchers.

docker_security_options() {
  docker info --format '{{json .SecurityOptions}}' 2>/dev/null || true
}

docker_is_rootless() {
  [[ "$(docker_security_options)" == *name=rootless* ]]
}

# On a rootless daemon the host user is container uid 0, so services that read
# 0600 host-owned secrets must run as 0:0. Only unset variables are filled, so
# an explicit environment or stack.env value wins. Call after sourcing
# stack.env and before ensure_stack_secrets (which defaults to `id -u`).
default_rootless_ids() {
  docker_is_rootless || return 0
  export OPENCODE_UID="${OPENCODE_UID:-0}" OPENCODE_GID="${OPENCODE_GID:-0}"
  export LLAMA_UID="${LLAMA_UID:-0}" LLAMA_GID="${LLAMA_GID:-0}"
}
