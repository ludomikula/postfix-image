#!/bin/sh
# Pushes a local image under each tag, in the given order, and checks after each
# push that the registry serves that very image. Stops at the first failure, so
# the last tag (latest) moves only after all the others. Prints, for each tag, the
# digest of the manifest that this push named.
#   ci/push.sh postfix-image:test ludomikula/postfix 3.11.8-r0 3.11.8 latest
set -eu
SOURCE=$1
REPOSITORY=$2
shift 2
[ $# -gt 0 ] || { echo "no tags given" >&2; exit 1; }

# With Docker's overlay2 store the image id is the digest of its configuration.
id=$(docker image inspect -f '{{.Id}}' "$SOURCE")
for tag in "$@"; do
  docker tag "$SOURCE" "$REPOSITORY:$tag"
  pushed=$(docker push "$REPOSITORY:$tag")
  digest=$(printf '%s\n' "$pushed" | sed -n "s/^$tag: digest: \(sha256:[^ ]*\) size: [0-9]*\$/\1/p")
  [ -n "$digest" ] || { echo "docker push named no digest for $REPOSITORY:$tag" >&2; exit 1; }
  "$(dirname "$0")/served.sh" "$REPOSITORY" "$id" "$tag"
  echo "$digest"
done
