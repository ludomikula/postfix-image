# Improvements, phase 5: signatures and a list of contents

[Index](improvements-plan.md), item 5. Changes both workflow files, adds `ci/sbom.sh` with tests, and texts. The image does not change. **Needs phase 2** (the permanent tag is pushed first).

**Goal:** anyone can check that an image on Docker Hub was built by this repository's workflow from a given commit, and can read a signed list of its contents (SBOM).

## Today

Nothing is signed. The only proof of origin is the text of the GitHub release and, from the next build on, two labels that anybody could set (`release-image.yml:85-86`). Whoever gets hold of
`DOCKER_TOKEN` can push another image under every tag, and nobody could tell.

## Choice of tool

Looked up on 2026-12-27:

| | GitHub attestations, `actions/attest` | `cosign` |
|---|---|---|
| Signing key | none; a certificate for this one workflow run, by Sigstore | the same |
| Origin and SBOM | both, one step each | both, with hand-made input for the origin |
| New third-party code in the job that holds the Docker token | one action by GitHub | a program from another project, or its installer action |
| Where the signature is | GitHub, and with `push-to-registry` beside the image on Docker Hub | Docker Hub |
| Checked with | `gh attestation verify`; needs a recent `gh` (2.45 on this host has no such command) and a GitHub login | `cosign verify…`, no login |

**Taken: `actions/attest`** v4.2.2, commit `1e69f48acb82d1966a394da916b4c1698aa569d6`. It does both jobs; GitHub's documentation now names it instead of `attest-build-provenance` and `attest-sbom`
([doc](https://docs.github.com/en/actions/how-tos/secure-your-work/use-artifact-attestations/use-artifact-attestations), [action](https://github.com/actions/attest)). Available for public repositories on every plan.

Docker Hub stores such signatures as "referrers", not as tags: `grepular/postfix` has signatures there and none of its 14 tags belongs to them [probe]. So `published_tags()` (`ci/release.py:80-95`)
is not disturbed.

## Order: nothing that people follow points to an unsigned image

```
push.sh    3.11.8-r0-20261227          the permanent tag, nobody follows it yet
attest     origin, then SBOM           for the digest of that tag
repair.sh  3.11.8-r0, 3.11.8, latest   the same digest under the other tags
```

- Signing after the last push would leave `latest` unsigned if that step fails.
- **The tags that move are set with `ci/repair.sh`**, not with a second `push.sh`. It copies the manifest inside the registry and compares the digest (`ci/repair.sh:12-14`), while `push.sh` compares only the
  configuration (`ci/push.sh:17-18`). The signature is for a digest, so the digest must be the same.
- **`repair` signs nothing.** It would claim that this run built the image, which is not true. It needs not to: a version tag exists only on an image that was signed before.

## Changes in `release-image.yml`

`build`, after `docker save`, where no secret is present: `ci/sbom.sh "$TEST_IMAGE" "$SBOM"`, with `SBOM: sbom.spdx.json` in the global `env`. The file joins the artifact `images`.

`publish`:

```yaml
    permissions:
      contents: read
      id-token: write # a signing certificate for this run
      attestations: write
...
      - name: Push the permanent tag
        run: ci/push.sh "$TEST_IMAGE" "$IMAGE" "$BUILD_TAG"
...   # the step "pushed" as today reads the digest
      - name: Sign where the image comes from
        uses: actions/attest@1e69f48acb82d1966a394da916b4c1698aa569d6 # v4.2.2
        with:
          subject-name: docker.io/${{ env.IMAGE }}
          subject-digest: ${{ steps.pushed.outputs.digest }}
          push-to-registry: true
          create-storage-record: false
      - name: Sign what is in it
        uses: actions/attest@1e69f48acb82d1966a394da916b4c1698aa569d6 # v4.2.2
        with:
          subject-name: docker.io/${{ env.IMAGE }}
          subject-digest: ${{ steps.pushed.outputs.digest }}
          sbom-path: ${{ env.SBOM }}
          push-to-registry: true
          create-storage-record: false
      # The same digest under the other tags, so that they too show the signed image.
      - name: Set the tags that move
        run: |
          # shellcheck disable=SC2086 # one argument for each tag
          ci/repair.sh "$IMAGE" "$DIGEST" $TAGS
        env:
          DIGEST: ${{ steps.pushed.outputs.digest }}
          TAGS: ${{ steps.decide.outputs.tags }}
```

`docker.io` is what the action asks for with Docker Hub. "Storage records" exist only for repositories of organisations, so they are off and `artifact-metadata: write` is not needed.

**The caller.** A reusable workflow can only reduce the permissions it was given ([doc](https://docs.github.com/en/actions/reference/workflows-and-actions/reusing-workflow-configurations)), so
`release.yml:21-22` gets `id-token: write` and `attestations: write` beside `contents: write`, and the comment in `release-image.yml:2` says so. Another caller without them fails when it starts, before a build.
`check`, `build`, `test` and `repair` stay with the global `contents: read`.

## `ci/sbom.sh`, executable

```sh
#!/bin/sh
# Writes the list of contents (SBOM, SPDX JSON) of a local image. Needs no network and no Docker socket.
#   ci/sbom.sh postfix-image:test sbom.spdx.json
set -eu
# The same Trivy as in tests/run.py; ci/test_scripts.py compares the two.
TRIVY=aquasec/trivy:0.77.0@sha256:6c905f47039ccead7e05e9c452b9a880e02d5a410d7eb6b70fa71fd9f7f54a36
work=$(mktemp -d)
trap 'rm -rf "$work"' EXIT
docker save -o "$work/postfix-image.tar" "$1"
docker run --rm --network none -v "$work:/image:ro" "$TRIVY" image --input /image/postfix-image.tar --format spdx-json --quiet > "$2"
jq -e '[.packages[].name] | contains(["postfix", "postfix-init", "stdlib"])' "$2" > /dev/null || { echo "$2 does not list the image" >&2; exit 1; }
```

No new tool: Trivy already scans the image in t26 (`tests/run.py:29`). Ran as a prototype: 59 kB, 29 packages with version, license and package URL, among them `stdlib v1.27.5` of the Go program. The action accepts 16 MB.
With `alpine:3.25.1` instead of our image: "other.json does not list the image", exit 1. An SBOM from the build itself (`docker build --sbom`) does not survive `docker save`, which the tests rely on.

## Tests

| Where | Case | Expected |
|---|---|---|
| `ci/test_scripts.py` | `sbom.sh` with a stand-in for docker that prints a list with the three names | file written, exit 0 |
| | a list without `postfix`; no JSON; docker fails | exit 1 |
| | the Trivy reference in `sbom.sh` and in `tests/run.py` | equal. Change one digit: the test fails |
| | `repair.sh` with three tags, the second refused | the third keeps the old image (new case) |
| on GitHub, by hand | the check below for the real digest | accepted |
| | the same with `--repo cli/cli`, and for the digest of an image from before this phase | refused, both. Without these two "accepted" proves nothing |

The order of the steps in `publish` has no automatic test. A static check: the line numbers of `push.sh`, the two `attest` and `repair.sh` in the file rise.

## Verify

The changed files pass actionlint (`exit 0`, prototype). **Not run:** signing itself, `repair.sh` against Docker Hub (against a local registry it ran in an earlier phase), and the command for users, because this host's `gh`
is too old. After the first signed release, with a current `gh`:

```sh
gh attestation verify "oci://docker.io/ludomikula/postfix:latest" --repo ludomikula/postfix-image \
  --signer-workflow ludomikula/postfix-image/.github/workflows/release-image.yml --source-ref refs/heads/main
gh attestation verify "oci://docker.io/ludomikula/postfix:latest" --repo ludomikula/postfix-image \
  --predicate-type https://spdx.dev/Document/v2.3 --format json --jq '.[].verificationResult.statement.predicate.packages[].name'
```

These go into the README only after they worked, with what they really printed. The same for a `cosign` command: my trial with `cosign` 3.1.7 on another project's signed image refused a wrong identity as it should, but
did not accept the right one either, so no such line without a test.

## Texts

- `README.md`: a section "Verify an image" with the commands, what they prove, and the first version that is signed. `README.md:101-102`: the caller's permissions.
- The release notes get one line that leads to that section. They do not claim "this image is signed", since a repair can release an image from before this phase.
- `CLAUDE.md`: Trivy's digest is now in two files; the order in `publish`.

## Limits

- The signature proves which workflow and commit built the image, not that the code is good. Who can write to `main` can have anything signed. `main` has no protection rules today [probe]; the rule below stops a rewritten history, not a bad commit.
- `publish` can now ask for certificates in the name of this workflow while it also holds the Docker token. Both are needed in one job for the order above.
- **Public and permanent:** a signature is written to Sigstore's public log: repository, workflow, commit, run number. No name or mail address of a person beyond the account name in the repository address.
- Only a user who runs the check is protected. `docker pull` does not check anything.
- A failure of Sigstore or GitHub stops the publication before the tags move. The orphaned permanent tag stays, and the next run builds again.
- Images from before are not signed.

## Decisions

Decided by the user on 2026-12-27.

1. **The signatures are stored on Docker Hub too** (`push-to-registry: true`, as above), so they can be copied together with the image, and tools other than `gh` can find them.
2. **`main` is protected against force pushes and deletion.** A setting only you can make, before the first signed release: Settings, Rules, Rulesets, New branch ruleset, active, for the default branch, with "Restrict deletions" and "Block
   force pushes". Or ([doc](https://docs.github.com/en/rest/repos/rules)):

   ```sh
   gh api -X POST repos/ludomikula/postfix-image/rulesets --input - <<'EOF'
   {"name": "protect-main", "target": "branch", "enforcement": "active",
    "conditions": {"ref_name": {"include": ["~DEFAULT_BRANCH"], "exclude": []}},
    "rules": [{"type": "deletion"}, {"type": "non_fast_forward"}]}
   EOF
   gh api repos/ludomikula/postfix-image/rules/branches/main --jq '[.[].type] | sort | join(",")'
   ```

   Expected from the last command: `deletion,non_fast_forward`. Today it prints an empty line [probe]. The first command writes and was not run. Ordinary pushes to `main` go on as before, and the workflow writes no branch.
