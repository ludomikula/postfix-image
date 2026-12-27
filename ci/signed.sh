#!/bin/sh
# Ends with 0 only if an image has both signatures, origin and list of contents, made by the release workflow
# on main: the signer must be the workflow file as it is on main, not only a run from main. A caller that names the
# workflow by another ref does not pass. Needs GH_TOKEN, and gh 2.106.0 or later.
#   ci/signed.sh IMAGE DIGEST REPOSITORY WORKFLOW_REPOSITORY
set -eu
for type in https://slsa.dev/provenance/v1 https://spdx.dev/Document/v2.3; do
  gh attestation verify "oci://docker.io/$1@$2" --repo "$3" --predicate-type "$type" --source-ref refs/heads/main \
    --cert-identity "https://github.com/$4/.github/workflows/release-image.yml@refs/heads/main" > /dev/null ||
    { echo "$1@$2: no signature verified for $type. If it has none, a forced run publishes a signed image." >&2; exit 1; }
done
