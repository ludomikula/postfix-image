#!/bin/sh
# Ends with 0 only if the registry already serves the image with the id $2 under every tag given.
# "@sha256:..." in place of a tag asks for that manifest.
#   ci/served.sh ludomikula/postfix sha256:... 3.11.8-r0 3.11.8 latest
set -eu
REPOSITORY=$1
ID=$2
shift 2
if [ -z "$ID" ] || [ $# -eq 0 ]; then echo "an image id and at least one tag are needed" >&2; exit 1; fi

for tag in "$@"; do
  case $tag in @*) reference=$REPOSITORY$tag ;; *) reference=$REPOSITORY:$tag ;; esac
  served=$(docker buildx imagetools inspect --raw "$reference" | jq -r '.config.digest')
  [ "$served" = "$ID" ] || { echo "$reference is $served, expected $ID" >&2; exit 1; }
done
