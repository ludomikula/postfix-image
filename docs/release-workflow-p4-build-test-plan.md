# Release workflow, phase 4: build and test on GitHub

[Index](release-workflow-plan.md). Adds two workflow files, `ci/same-image.sh` and its test. Nothing is published and no secret is used. Needs phases 1 to 3 on `main`, because GitHub offers
`workflow_dispatch` only for a workflow that is on the default branch.

This phase answers one question before anything depends on it: does the suite pass on a GitHub runner?

## `ci/same-image.sh`, executable

```sh
#!/bin/sh
# Ends with an error unless the local image $1 has the id $2. An empty id or a
# missing image is an error too.
#   ci/same-image.sh nxmail-postfix:test sha256:...
set -eu
found=$(docker image inspect -f '{{.Id}}' "$1")
if [ -z "$2" ] || [ "$found" != "$2" ]; then echo "$1 is $found, expected '$2'" >&2; exit 1; fi
```

It is a script so that it can be tested, and because the short form `test "$(docker image inspect …)" = "$IMAGE_ID"` passes when both sides are empty. `ci/test_scripts.py` starts here with
the case `test_same_image` (phase 5 adds the others).

## `.github/workflows/release-image.yml` (reusable)

```yaml
# Builds and tests the image when Alpine offers a newer Postfix package.
# It always uses this repository at the commit of this file, whoever calls it.
name: Release image

on:
  workflow_call:
    inputs:
      image:
        description: Docker Hub repository
        type: string
        default: ludomikula/postfix
      force:
        description: Build and publish even if this version is already published
        type: boolean
        default: false

permissions:
  contents: read

concurrency:
  group: release-${{ inputs.image }}
  cancel-in-progress: false

env:
  IMAGE: ${{ inputs.image }}
  TEST_IMAGE: nxmail-postfix:test
  TOOLS_IMAGE: nxmail-postfix:tools
  ARCHIVE: images.tar

jobs:
  check:
    runs-on: ubuntu-24.04
    timeout-minutes: 10
    outputs:
      alpine_image: ${{ steps.alpine.outputs.alpine_image }}
      version: ${{ steps.alpine.outputs.version }}
      action: ${{ steps.decide.outputs.action }}
    steps:
      - uses: actions/checkout@3d3c42e5aac5ba805825da76410c181273ba90b1 # v7.0.1
        with:
          repository: ${{ job.workflow_repository }}
          ref: ${{ job.workflow_sha }}
          persist-credentials: false
      - run: python3 ci/test_release.py && python3 ci/test_scripts.py
      - id: alpine
        run: python3 ci/release.py alpine
      - id: decide
        run: python3 ci/release.py decide --image "$IMAGE" --version "$VERSION" ${FORCE:+--force}
        env:
          VERSION: ${{ steps.alpine.outputs.version }}
          FORCE: ${{ inputs.force && '1' || '' }}
      - run: echo "$IMAGE $VERSION, action=$ACTION ($REASON)" >> "$GITHUB_STEP_SUMMARY"
        env:
          VERSION: ${{ steps.alpine.outputs.version }}
          ACTION: ${{ steps.decide.outputs.action }}
          REASON: ${{ steps.decide.outputs.reason }}

  build:
    needs: check
    if: needs.check.outputs.action == 'publish'
    runs-on: ubuntu-24.04
    timeout-minutes: 30
    outputs:
      image_id: ${{ steps.build.outputs.image_id }}
    steps:
      - uses: actions/checkout@3d3c42e5aac5ba805825da76410c181273ba90b1 # v7.0.1
        with:
          repository: ${{ job.workflow_repository }}
          ref: ${{ job.workflow_sha }}
          persist-credentials: false
      - id: build
        name: Build, with the unit tests
        run: |
          docker build --build-arg ALPINE_IMAGE="$ALPINE_IMAGE" -t "$TEST_IMAGE" .
          docker build --build-arg ALPINE_IMAGE="$ALPINE_IMAGE" --target builder -t "$TOOLS_IMAGE" .
          id=$(docker image inspect -f '{{.Id}}' "$TEST_IMAGE")
          echo "image_id=$id" >> "$GITHUB_OUTPUT"
        env:
          ALPINE_IMAGE: ${{ needs.check.outputs.alpine_image }}
      - name: The image holds the version that was found
        run: python3 ci/release.py verify --image "$TEST_IMAGE" --version "$VERSION"
        env:
          VERSION: ${{ needs.check.outputs.version }}
      - run: docker save -o "$ARCHIVE" "$TEST_IMAGE" "$TOOLS_IMAGE"
      - uses: actions/upload-artifact@cf430e030ddbb5b0abf93d22962f4752f3646cd9 # v7.0.2
        with:
          name: images
          path: ${{ env.ARCHIVE }}
          if-no-files-found: error
          retention-days: 3

  test:
    needs: [check, build]
    runs-on: ubuntu-24.04
    timeout-minutes: 150
    env:
      IMAGE_ID: ${{ needs.build.outputs.image_id }}
    steps:
      - uses: actions/checkout@3d3c42e5aac5ba805825da76410c181273ba90b1 # v7.0.1
        with:
          repository: ${{ job.workflow_repository }}
          ref: ${{ job.workflow_sha }}
          persist-credentials: false
      - uses: actions/download-artifact@9000827ccba6bdab643e8b6fd33ac0654aef8333 # v8.0.2
        with:
          name: images
      - run: docker load -i "$ARCHIVE"
      - run: ci/same-image.sh "$TEST_IMAGE" "$IMAGE_ID"
      - run: tests/run.sh
        env:
          NXT_PREBUILT: "1"
      - run: ci/same-image.sh "$TEST_IMAGE" "$IMAGE_ID"
```

## `.github/workflows/release.yml` (caller)

```yaml
# Builds and tests the image on request. See release-image.yml.
name: Release

on:
  workflow_dispatch:
    inputs:
      force:
        description: Rebuild even if this version is already published
        type: boolean
        default: false

permissions:
  contents: read

jobs:
  release:
    uses: ./.github/workflows/release-image.yml
    with:
      force: ${{ inputs.force || false }}
```

## Why it is built this way

- **`ubuntu-24.04`, not `ubuntu-latest`.** `ubuntu-latest` is Ubuntu 26.04 since November 2026, with Docker 29.4.2 and its containerd image store.
  That version can produce incomplete images, for which `docker save` and `docker push` fail ([runner-images#15330](https://github.com/actions/runner-images/issues/15330), open). This workflow
  uses both commands. In that store the image id is also another digest, which breaks the push check of phase 5. Ubuntu 24.04 has Docker 28.0.4.
- **No `docker/setup-buildx-action`.** Its builder runs in a container and cannot see local images, but the suite builds `FROM nxmail-postfix:test` (`tests/run.py:216`).
- **`docker build` runs the Go unit tests.** They are a step of the `init-build` stage (`Dockerfile:10-14`). A runner starts without a build cache, so they really run.
- **Two builds, one Alpine.** The tools image is the `builder` stage of the first build and comes from its cache.
- **`job.workflow_repository` and `job.workflow_sha`.** In a reusable workflow `actions/checkout` takes the *caller's* repository by default. With these two values
  another repository that calls the workflow still builds this one, at the commit of the workflow file ([contexts](https://docs.github.com/en/actions/reference/workflows-and-actions/contexts#job-context)).
- **`concurrency` is in the reusable workflow only.** GitHub warns that the same group in both files makes a run cancel itself.
- **Values reach the scripts through `env`,** not by pasting expressions into shell text.
- **Artifacts** are checked: `download-artifact` fails when the digest differs (`digest-mismatch: error` is its default), and the job compares the image id again.
  They are kept for 3 days so that a failed job can be run again without a new build.
- **Actions are pinned by commit**, read on 2026-12-26 with `gh api repos/<action>/commits/<tag>`. The comment names the version.

With nothing published yet, every run of this phase builds and tests. The action `repair` does nothing until phase 5.

## Can a GitHub runner run the suite?

| Need | Runner `ubuntu-24.04` | Verdict |
|---|---|---|
| about 48 minutes here | 6 hours a job; `timeout-minutes: 150` | fits; its speed is UNVERIFIED |
| Docker, Compose with `up --wait` | 28.0.4, 2.38.2 | fits |
| Python 3 with `sqlite3`, `openssl` | 3.12.3, 3.0.13 | fits; the host here also runs Python 3.12 |
| root | the suite uses containers for `chown`, no `sudo` | fits |
| subnets `10.231.61-63.0/24` and `203.0.113.0/24` (`tests/compose.yml:8-20`) | must not overlap the runner's network | UNVERIFIED |
| IPv6 loopback in a container (t22, `tests/run.py:1104`) | kernel setting of the runner | UNVERIFIED |
| internet: images from Docker Hub, vulnerability database (t26) | open; no Docker Hub limit for public images | a failed download fails the run, which is right |
| time limits in the tests (40 s to start, `tests/run.py:203`) | shared machine, 4 CPUs | UNVERIFIED: may give false failures |

If single tests fail only on the runner, stop and look at them one by one. Do not skip a test to get a green run. A false failure costs a day: the next scheduled run tries again.

## Verify

Before merging, from the repository root:

```sh
python3 ci/test_scripts.py &&
shellcheck ci/*.sh &&
docker run --rm -v "$PWD:/repo:ro" -w /repo rhysd/actionlint:1.7.12 -no-color \
  -ignore 'property "workflow_(repository|sha)" is not defined' \
  .github/workflows/release-image.yml .github/workflows/release.yml; echo "exit $?"
```

Expected: `OK` from the tests, no complaint, `exit 0`. actionlint 1.7.12 does not know the two new `job` properties, hence `-ignore`; GitHub's documentation lists them.

After the user has pushed to `main`:

```sh
( set -eu
  newest() { gh run list --workflow release.yml --event workflow_dispatch --limit 1 --json databaseId --jq '.[0].databaseId // 0'; }
  old=$(newest)
  gh workflow run release.yml
  run=$old
  for _ in 1 2 3 4 5 6; do
    sleep 10
    run=$(newest)
    if [ "$run" != "$old" ]; then break; fi
  done
  test "$run" != "$old"
  gh run watch --exit-status "$run"
); echo "exit $?"
```

It waits for the new run and so cannot report an older one; without `--exit-status` a red run would end with 0.

Expected: `exit 0`; `check`, `build` and `test` are green, and the image id in the log of `tests/run.sh` equals the output of `build`.

## Show that the guards fail

Local, before the push. The last two rows are offline tests; the first three need Docker, which may download public images:

| Guard | Check | Expected |
|---|---|---|
| wrong version in the image | `ci/release.py verify` with another `--version` (phase 3) | exit 1 |
| a failing unit test | change one expectation in `init/settings_test.go`, `docker build .`, restore | the build stops in `go test` |
| a failing integration test | the changed image of phase 2 | exit 1 |
| another image, or none, at the hand-over | `python3 ci/test_scripts.py` | exit 1 for a different id, an empty id and a missing image |
| Docker Hub not reachable | `python3 ci/test_release.py` | an error, never "not published" |

On GitHub, to see the same through the jobs. Each on its own branch, never merged, only if the user pushes it; start with `gh workflow run release.yml --ref <branch>`:

| Change on the branch | Expected | Time |
|---|---|---|
| `Dockerfile`: `FROM alpine:3.23 AS builder` | `build` fails at "The image holds the version that was found"; `test` is skipped | minutes |
| job `test`: `docker tag "$TOOLS_IMAGE" "$TEST_IMAGE"` after `docker load` | `test` fails at `ci/same-image.sh`, before the suite | minutes |
| `tests/run.py`: remove one entry of `EXECUTABLES` | `test` fails in t25, after the full suite | about an hour |

## Checked while planning

actionlint 1.7.12 accepted both files, and reported a misspelt job name in `needs` when one was put in. For the second round it ran inside a build step instead of the command above, to avoid
a container. The test of `ci/same-image.sh` passed. `docker save` of both images gave a 55 MB file whose `manifest.json` names the image id as configuration. Not run: anything on GitHub, and the changed
expectation in `init/settings_test.go`.
