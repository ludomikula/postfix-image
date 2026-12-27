#!/bin/sh
# Writes the list of contents (SBOM, SPDX JSON) of a local image. The scanner gets a file, no network and no Docker socket.
#   ci/sbom.sh postfix-image:test sbom.spdx.json
set -eu
# The same Trivy as in tests/run.py; ci/test_scripts.py compares the two.
TRIVY=aquasec/trivy:0.77.0@sha256:6c905f47039ccead7e05e9c452b9a880e02d5a410d7eb6b70fa71fd9f7f54a36
work=$(mktemp -d)
trap 'rm -rf "$work"' EXIT
docker save -o "$work/postfix-image.tar" "$1"
docker run --rm --network none -v "$work:/image:ro" "$TRIVY" image --input /image/postfix-image.tar --format spdx-json --quiet > "$2"
jq -e '["postfix", "postfix-init", "stdlib"] - [.packages[].name] == []' "$2" > /dev/null || { echo "$2 does not list the image" >&2; exit 1; }
