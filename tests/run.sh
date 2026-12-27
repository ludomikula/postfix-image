#!/bin/sh
# Runs the integration tests against the real image.
#   ./run.sh                 everything
#   ./run.sh t01 t05         only these tests
#   ./run.sh t26             the scan alone: no host directories, secrets or peers
#   KEEP=1 ./run.sh t01      leave the containers running for inspection
#   NXT_DATABASE=mysql ./run.sh   account tests on another database: mysql, mariadb, sqlite
#   NXT_PREBUILT=1 ./run.sh  test the existing postfix-image:test and :tools, do not rebuild them
set -eu
cd "$(dirname "$0")"
exec python3 run.py "$@"
