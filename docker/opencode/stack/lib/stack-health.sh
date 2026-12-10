#!/usr/bin/env bash
# Read-only stack health check. Usage: stack_is_healthy COMPOSE_CMD...
# Healthy = the agent network exists and every service the compose command
# configures is running (and healthy when it has a health check). One-shot
# services (those another service waits on with service_completed_successfully,
# such as broker-state-init) are healthy once they have exited with code 0.
stack_is_healthy() {
  local -a compose=("$@")
  local want have oneshot
  docker network inspect opencode-agent >/dev/null 2>&1 || return 1
  want="$("${compose[@]}" config --services 2>/dev/null | sort)" || return 1
  [[ -n "$want" ]] || return 1
  oneshot="$("${compose[@]}" config --format json 2>/dev/null \
    | jq -c '[.services[]?.depends_on | objects | to_entries[]
        | select(.value.condition == "service_completed_successfully") | .key] | unique' \
      2>/dev/null)"
  [[ -n "$oneshot" ]] || oneshot='[]'
  have="$("${compose[@]}" ps --all --format json 2>/dev/null \
    | jq -rs --argjson oneshot "$oneshot" 'flatten | map(select(
        (.State == "running" and ((.Health // "") == "" or .Health == "healthy"))
        or (.State == "exited" and (.ExitCode // -1) == 0
            and (.Service as $s | $oneshot | index($s) != null))) | .Service) | .[]' \
      2>/dev/null \
    | sort)" || return 1
  [[ "$want" == "$have" ]]
}
