#!/bin/sh
# Runs the integration tests against the real image.
#   ./run.sh                 everything
#   ./run.sh t01 t05         only these tests
#   KEEP=1 ./run.sh t01      leave the containers running for inspection
set -eu
cd "$(dirname "$0")"
exec python3 run.py "$@"
