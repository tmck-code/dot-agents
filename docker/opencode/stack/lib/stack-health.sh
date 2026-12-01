#!/usr/bin/env bash
# Read-only stack health check. Usage: stack_is_healthy COMPOSE_CMD...
# Healthy = the agent network exists and every service the compose command
# configures is running (and healthy when it has a health check).
stack_is_healthy() {
  local -a compose=("$@")
  local want have
  docker network inspect opencode-agent >/dev/null 2>&1 || return 1
  want="$("${compose[@]}" config --services 2>/dev/null | sort)" || return 1
  [[ -n "$want" ]] || return 1
  have="$("${compose[@]}" ps --format json 2>/dev/null \
    | jq -rs 'flatten | map(select(.State == "running"
        and ((.Health // "") == "" or .Health == "healthy")) | .Service) | .[]' 2>/dev/null \
    | sort)" || return 1
  [[ "$want" == "$have" ]]
}
