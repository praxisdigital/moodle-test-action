#!/usr/bin/env bash
# Manage one job-owned service while PHP and Moodle setup proceed.
set -euo pipefail
root=${BEHAT_RUN_DIR:?}
service=$1
state="$root/$service"
name="$service-${root##*/}"

ready() {
  if [[ $service == db ]]; then
    bash "$GITHUB_ACTION_PATH/database.sh" check
    return
  fi
  # A Grid can advertise slots for several browsers that share one session cap.
  curl -fsS --max-time 2 http://127.0.0.1:4444/status 2>/dev/null |
    jq -e --argjson count "$BEHAT_WORKERS" '
      .value.ready == true and ([
        .value.nodes[] | select(.availability == "UP") |
        ([.slots[] | select(.session != null)] | length) as $busy |
        ([.slots[] | select(.session == null and .stereotype.browserName == "chrome")] | length) as $free |
        [$free, ([0, .maxSessions - $busy] | max)] | min
      ] | add >= $count)' >/dev/null
}

case "$2" in
  start)
    setsid bash "$0" "$service" prepare </dev/null >"$state.log" 2>&1 &
    echo "$!" > "$state.pid"
    ;;
  prepare)
    trap 'touch "$state.finished"' EXIT
    case "$service" in
      selenium) image=selenium/standalone-chrome:latest ;;
      db)
        if [[ $DBTYPE == mysqli ]]; then image=mysql:$DB_IMAGE_VERSION; else image=postgres:$DB_IMAGE_VERSION; fi
        ;;
      *) exit 2 ;;
    esac
    docker image inspect "$image" >/dev/null 2>&1 || timeout 5m docker pull "$image"
    # Serialize creation with cleanup if the job is cancelled during the pull.
    (
      flock -x 9
      [[ ! -e "$root/stopping" ]]
      if [[ $service == db ]]; then
        bash "$GITHUB_ACTION_PATH/database.sh" create "$name" "$image"
      else
        docker run -d --pull=never --name "$name" --cidfile "$state.cid" \
          --network host --shm-size=2g -e SE_NODE_MAX_SESSIONS="$BEHAT_WORKERS" \
          -e SE_NODE_OVERRIDE_MAX_SESSIONS=true "$image"
      fi
    ) 9>"$state.lock"
    if [[ $service == db ]]; then
      bash "$GITHUB_ACTION_PATH/database.sh" init
    else
      for ((attempt=0; attempt<30; attempt++)); do
        if ready; then break; fi
        [[ $(docker inspect -f '{{.State.Running}}' "$name") == true ]] || exit 1
        sleep 2
      done
      if (( attempt == 30 )); then
        echo "Selenium did not provide $BEHAT_WORKERS free Chrome slots."
        exit 1
      fi
    fi
    touch "$state.ready"
    ;;
  wait)
    # Allow for an in-progress image pull as well as service startup.
    until [[ -e "$state.finished" ]] || ! kill -0 "$(cat "$state.pid")" 2>/dev/null || (( SECONDS >= 450 )); do
      sleep 0.25
    done
    if [[ ! -e "$state.ready" ]] || ! ready; then
      cat "$state.log" >&2
      docker logs --tail 60 "$name" >&2 || true
      echo "::error::$service failed to start or is no longer ready."
      exit 1
    fi
    ;;
  stop)
    touch "$root/stopping"
    exec 9>"$state.lock"
    flock -x 9
    if [[ ! -e "$state.finished" && -s "$state.pid" ]]; then
      kill -TERM -- "-$(cat "$state.pid")" 2>/dev/null || true
    fi
    # Never remove another job's container if docker run failed on a name collision.
    if [[ -s "$state.cid" ]]; then
      cid=$(cat "$state.cid")
      [[ $cid =~ ^[0-9a-f]{64}$ ]] || exit 1
      # Only a successful, empty lookup proves the container is already gone.
      found=$(docker container ls -a --no-trunc --filter "id=$cid" --format '{{.ID}}')
      if [[ -z "$found" ]]; then exit 0; fi
      [[ "$found" == "$cid" ]] || exit 1
      # Let the database remove its own socket and lock files on the runner.
      if [[ $service == db ]]; then docker stop -t 5 "$cid" >/dev/null || true; fi
      docker rm -fv "$cid"
    fi
    ;;
  *) exit 2 ;;
esac
