#!/usr/bin/env bash
# Start in a separate process group; PHP and Moodle setup can proceed during the image pull.
set -euo pipefail
state=${BEHAT_OBSERVATIONS:?}
name="selenium-${state##*/}"
image=selenium/standalone-chrome:latest

mark() { python3 "$GITHUB_ACTION_PATH/capacity.py" mark "$1"; }
ready() {
  curl -fsS --max-time 2 http://127.0.0.1:4444/status 2>/dev/null |
    jq -e --argjson count "$BEHAT_WORKERS" '.value.ready and ([.value.nodes[].slots[]] | length >= $count)' >/dev/null
}

case "$1" in
  start)
    mark selenium-start
    setsid bash "$0" prepare </dev/null >"$state/selenium.log" 2>&1 &
    echo "$!" > "$state/launcher.pid"
    ;;
  prepare)
    trap 'touch "$state/finished"' EXIT
    docker image inspect "$image" >/dev/null 2>&1 || timeout 5m docker pull "$image"
    # Serialize creation with cleanup if the job is cancelled during the pull.
    (
      flock -x 9
      [[ ! -e "$state/stopping" ]]
      docker run -d --pull=never --name "$name" --cidfile "$state/selenium.cid" \
        --network host --shm-size=2g -e SE_NODE_MAX_SESSIONS="$BEHAT_WORKERS" \
        -e SE_NODE_OVERRIDE_MAX_SESSIONS=true "$image"
    ) 9>"$state/create.lock"
    for ((attempt=0; attempt<30; attempt++)); do
      if ready; then
        mark selenium-ready
        touch "$state/ready"
        exit 0
      fi
      [[ $(docker inspect -f '{{.State.Running}}' "$name") == true ]] || break
      sleep 2
    done
    echo "Selenium did not advertise $BEHAT_WORKERS slots."
    exit 1
    ;;
  wait)
    mark selenium-wait
    # Allow for an in-progress image pull as well as Grid startup.
    until [[ -e "$state/finished" ]] || ! kill -0 "$(cat "$state/launcher.pid")" 2>/dev/null || (( SECONDS >= 450 )); do
      sleep 0.25
    done
    if [[ -e "$state/ready" ]] && ready; then
      mark selenium-available
    else
      cat "$state/selenium.log" >&2
      docker logs --tail 60 "$name" >&2 || true
      echo "::error::Selenium failed to start or is no longer ready for $BEHAT_WORKERS workers."
      exit 1
    fi
    ;;
  stop)
    touch "$state/stopping"
    exec 9>"$state/create.lock"
    flock -x 9
    if [[ ! -e "$state/finished" && -s "$state/launcher.pid" ]]; then
      kill -TERM -- "-$(cat "$state/launcher.pid")" 2>/dev/null || true
    fi
    if docker container inspect "$name" >/dev/null 2>&1; then docker rm -fv "$name"; fi
    ;;
  *) exit 2 ;;
esac
