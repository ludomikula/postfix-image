#!/bin/sh
# Runs the integration tests on a rootless Docker of its own: a second daemon that
# runs as this user and is removed at the end. Takes the arguments and variables of
# run.sh, except KEEP and NXT_PREBUILT. Not beside run.sh in one checkout: both use tests/work.
# Needs docker-ce-rootless-extras and this user in /etc/subuid and /etc/subgid.
set -eu
cd "$(dirname "$0")"
BRIDGE=198.18.0.1/24  # for benchmarks, so hardly ever a host's: a client in a network of Docker keeps no address
if [ "${NXT_PREBUILT:-}" = 1 ]; then echo "NXT_PREBUILT: the new daemon has no images yet"; exit 2; fi
if [ -n "$(ip -4 -o addr show to "$BRIDGE")" ]; then echo "this host has an address in $BRIDGE: choose another BRIDGE"; exit 2; fi
: "${XDG_RUNTIME_DIR:?}"
STATE= RUN= DAEMON= WORK=  # what there is to remove
stop() { [ -z "$DAEMON" ] || { kill "$DAEMON" 2> /dev/null && wait "$DAEMON"; } || true; }
cleanup() {
  stop
  # The data holds files of other ids, which only rootlesskit can remove. If it fails, remove the rest.
  [ -z "$STATE" ] || [ ! -e "$STATE/data" ] || rootlesskit rm -rf "$STATE/data" $WORK || true
  rm -rf "$STATE" "$RUN"
}
trap cleanup EXIT
trap 'exit 1' INT TERM
STATE=$(mktemp -d "$PWD/rootless.XXXXXX")                   # images: about 4 GB
RUN=$(mktemp -d "$XDG_RUNTIME_DIR/pf-rootless.XXXXXX")      # short, for the sockets
unset DOCKER_CONTEXT KEEP
export DOCKER_HOST="unix://$RUN/docker.sock"
PYTHON=$(sed -n 's/^PYTHON = "\(.*\)"$/\1/p' run.py)

start() { # userland-proxy: true or false
  echo "{\"userland-proxy\": $1, \"bip\": \"$BRIDGE\"}" > "$STATE/daemon.json"
  DBUS_SESSION_BUS_ADDRESS="unix:path=$XDG_RUNTIME_DIR/bus" HOME=$STATE XDG_RUNTIME_DIR=$RUN \
    dockerd-rootless.sh --config-file "$STATE/daemon.json" --data-root "$STATE/data" --exec-root "$RUN/exec" \
    --pidfile "$RUN/docker.pid" -H "$DOCKER_HOST" > "$STATE/log" 2>&1 &
  DAEMON=$!
  for _ in $(seq 60); do docker info > /dev/null 2>&1 && break; sleep 1; done
  # The tests remove containers and volumes by name, so be sure whose they are.
  [ "$(docker info -f '{{.DockerRootDir}}' 2>&1)" = "$STATE/data" ] || {
    tail "$STATE/log"; echo "FAIL $DOCKER_HOST is not the daemon started here"; exit 1; }
}

seen() { # prints the address that a container sees when the host connects to $ADDRESS
  docker run -d --name seen -p "$ADDRESS:12525:25" "$PYTHON" python3 -I -u -c \
    'import socket; print(socket.create_server(("", 25)).accept()[1][0])' > /dev/null
  sleep 2
  python3 -I -c 'import socket, sys; socket.create_connection((sys.argv[1], 12525), 10)' "$ADDRESS"
  # The server has printed when it is gone, and must have ended well.
  [ "$(timeout 30 docker wait seen)" = 0 ] || { docker logs seen >&2; echo "FAIL the server in the container failed" >&2; exit 1; }
  docker logs seen
  docker rm -f seen > /dev/null
}
ADDRESS=$(ip -4 route get 192.0.2.1 | sed -n 's/.* src \([0-9.]*\).*/\1/p')
start true; got=$(seen); stop
[ "$got" = "${BRIDGE%/*}" ] || { echo "FAIL control: with the userland proxy $ADDRESS is seen as '$got', not as the gateway"; exit 1; }
echo "ok   control: with the userland proxy $ADDRESS is seen as $got"
start false; got=$(seen)
[ "$got" = "$ADDRESS" ] || { echo "FAIL $ADDRESS is seen as $got"; exit 1; }
echo "ok   without the userland proxy $ADDRESS is seen as $got"
WORK=work
./run.sh "$@"
