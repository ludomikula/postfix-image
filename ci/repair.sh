#!/bin/sh
# Points tags of a repository at an image it already holds. Copies the manifest
# inside the registry: nothing is built, and the digest stays the same.
#   ci/repair.sh ludomikula/postfix sha256:... 3.11.8 latest
set -eu
REPOSITORY=$1
DIGEST=$2
shift 2
if [ -z "$DIGEST" ] || [ $# -eq 0 ]; then echo "a digest and at least one tag are needed" >&2; exit 1; fi

for tag in "$@"; do
  docker buildx imagetools create --prefer-index=false -t "$REPOSITORY:$tag" "$REPOSITORY@$DIGEST"
  served=$(docker buildx imagetools inspect --format '{{.Manifest.Digest}}' "$REPOSITORY:$tag")
  [ "$served" = "$DIGEST" ] || { echo "$REPOSITORY:$tag is $served, expected $DIGEST" >&2; exit 1; }
done
