#!/bin/sh
# Ends with an error unless the local image $1 has the id $2. An empty id or a
# missing image is an error too.
#   ci/same-image.sh nxmail-postfix:test sha256:...
set -eu
found=$(docker image inspect -f '{{.Id}}' "$1")
if [ -z "$2" ] || [ "$found" != "$2" ]; then echo "$1 is $found, expected '$2'" >&2; exit 1; fi
