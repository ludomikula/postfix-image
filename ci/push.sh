#!/bin/sh
# Pushes a local image under each tag, in the given order, and checks after each
# push that the registry serves that very image. Stops at the first failure, so
# the last tag (latest) moves only after all the others.
#   ci/push.sh nxmail-postfix:test ludomikula/postfix 3.11.8-r0 3.11.8 latest
set -eu
SOURCE=$1
REPOSITORY=$2
shift 2
[ $# -gt 0 ] || { echo "no tags given" >&2; exit 1; }

# With Docker's overlay2 store the image id is the digest of its configuration.
id=$(docker image inspect -f '{{.Id}}' "$SOURCE")
for tag in "$@"; do
  docker tag "$SOURCE" "$REPOSITORY:$tag"
  docker push -q "$REPOSITORY:$tag"
  served=$(docker buildx imagetools inspect --raw "$REPOSITORY:$tag" | jq -r '.config.digest')
  [ "$served" = "$id" ] || { echo "$REPOSITORY:$tag is $served, expected $id" >&2; exit 1; }
done
