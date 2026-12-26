# Release workflow, phase 5: publish to Docker Hub

[Index](release-workflow-plan.md). Adds the push, the secrets and the schedule. Needs a green run of phase 4.

Already there: the Docker Hub repository `ludomikula/postfix` (public, empty) and the repository secrets `DOCKER_LOGIN` and `DOCKER_TOKEN`. Whether the token may
push is UNVERIFIED; the first step below finds out without pushing.

## Changes to `release-image.yml`

Under `workflow_call`, after `inputs`:

```yaml
    secrets:
      DOCKER_LOGIN:
        required: true
      DOCKER_TOKEN:
        required: true
```

In `check`, after the unit tests. It runs every day, so an expired token is noticed on that day and not when a release is due:

```yaml
      - name: The login may push
        run: python3 ci/release.py check-push --image "$IMAGE"
        env:
          DOCKER_LOGIN: ${{ secrets.DOCKER_LOGIN }}
          DOCKER_TOKEN: ${{ secrets.DOCKER_TOKEN }}
```

In `check`, two more outputs, for `repair`:

```yaml
      tags: ${{ steps.decide.outputs.tags }}
      digest: ${{ steps.decide.outputs.digest }}
```

At the end:

```yaml
  publish:
    needs: [check, build, test]
    if: github.ref == 'refs/heads/main'
    runs-on: ubuntu-24.04
    timeout-minutes: 20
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
      - id: decide
        name: Read the published tags again
        run: python3 ci/release.py decide --image "$IMAGE" --version "$VERSION" ${FORCE:+--force}
        env:
          VERSION: ${{ needs.check.outputs.version }}
          FORCE: ${{ inputs.force && '1' || '' }}
      - run: test "${{ steps.decide.outputs.action }}" = publish
      - uses: docker/login-action@8aa5831fb8d48d8f76594c7ddde61ae58019f550 # v4.8.0
        with:
          username: ${{ secrets.DOCKER_LOGIN }}
          password: ${{ secrets.DOCKER_TOKEN }}
      - name: Push
        run: |
          # shellcheck disable=SC2086 # one argument for each tag
          ci/push.sh "$TEST_IMAGE" "$IMAGE" $TAGS
        env:
          TAGS: ${{ steps.decide.outputs.tags }}

  repair:
    needs: check
    if: needs.check.outputs.action == 'repair' && github.ref == 'refs/heads/main'
    runs-on: ubuntu-24.04
    timeout-minutes: 10
    steps:
      - uses: actions/checkout@3d3c42e5aac5ba805825da76410c181273ba90b1 # v7.0.1
        with:
          repository: ${{ job.workflow_repository }}
          ref: ${{ job.workflow_sha }}
          persist-credentials: false
      - uses: docker/login-action@8aa5831fb8d48d8f76594c7ddde61ae58019f550 # v4.8.0
        with:
          username: ${{ secrets.DOCKER_LOGIN }}
          password: ${{ secrets.DOCKER_TOKEN }}
      - name: Repair
        run: |
          # shellcheck disable=SC2086 # one argument for each tag
          ci/repair.sh "$IMAGE" "$DIGEST" $TAGS
        env:
          DIGEST: ${{ needs.check.outputs.digest }}
          TAGS: ${{ needs.check.outputs.tags }}
```

- A failed or skipped job in `needs` skips `publish`; an `if` without a status function keeps that rule. This is the guard that keeps an untested image out.
- `github.ref == 'refs/heads/main'` lets every branch build and test, and only `main` publish. It is the caller's branch, so another calling repository must use `main` too.
- `repair` builds nothing and needs no test job: it only copies the manifest of an image that this workflow tested and published before.
- The tags are read again, because about an hour has passed since `check`. If the version was published meanwhile by hand, a daily run fails instead of overwriting it. A forced run, so also the weekly one, overwrites it.
- `docker/login-action` logs out at the end of the job.

## `ci/push.sh`, executable

```sh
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
```

## `ci/repair.sh`, executable

```sh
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
```

`--prefer-index=false` is needed: otherwise buildx wraps the image in a new index and the tag gets another digest [probe].

## `release.yml`, complete

```yaml
# Looks for a new Postfix package every day and rebuilds the image every week, so
# that fixes in the other packages arrive too. See release-image.yml.
name: Release

on:
  schedule:
    - cron: "17 4 * * *"
    - cron: "47 5 * * 0" # weekly; the same text as in "force" below
  workflow_dispatch:
    inputs:
      force:
        description: Rebuild and publish even if this version is already published
        type: boolean
        default: false

permissions:
  contents: read

jobs:
  release:
    uses: ./.github/workflows/release-image.yml
    with:
      force: ${{ inputs.force || github.event.schedule == '47 5 * * 0' }}
    secrets:
      DOCKER_LOGIN: ${{ secrets.DOCKER_LOGIN }}
      DOCKER_TOKEN: ${{ secrets.DOCKER_TOKEN }}
```

The secrets are passed by name, not with `secrets: inherit`. The odd minutes avoid the start of the hour, when GitHub delays or drops scheduled runs.

**The two schedules** (decision 1 of the index, times in UTC):

| | daily, 04:17 | weekly, Sunday 05:47 |
|---|---|---|
| `force` | no | yes |
| nothing new | ends in `check` | builds, tests, publishes |
| replaces an existing version tag | never | yes: `3.11.8-r0`, `3.11.8` and `latest` get the new image |

- `github.event.schedule` holds the text of the `cron` line that started the run ([doc](https://docs.github.com/en/actions/reference/workflows-and-actions/events-that-trigger-workflows#schedule)). If somebody changes the weekly line and not the
  comparison, the weekly run is silently an ordinary daily one. The static check below looks for that.
- If the daily run of a Sunday is still busy, the weekly one waits for it (`concurrency`) and then builds once more.
- The replaced image stays reachable by its digest as long as Docker Hub keeps it; how long is UNVERIFIED.

## What a failed run leaves behind

| Fails in | Published tags |
|---|---|
| `check`, `build`, `test`, or `publish` before the push | untouched |
| the first push | untouched if Docker Hub refused it. The digest is compared after the push, so if that comparison or its look-up fails, the version tag is already set |
| the push of `3.11.8` or `latest` | the exact version tag is already set; `latest` is pushed last. If its own push was refused it still points to the old image; if only the comparison failed, it is already set |

After such a run the next daily run repairs the other tags without a build, **if Alpine still offers the same version**. If Alpine has moved on, the new version is published and sets `latest`, but
the short tag of the old version, for example `3.11.8`, can stay on the older revision until somebody sets it by hand.

**The condition "a failed run leaves published tags untouched" is met up to the first push and cannot be met after it**; this is accepted (decision 8 of the index). Docker Hub sets one tag at a time, and even a single
tag is compared only after it was pushed. Every tag still shows a tested image at each moment, as long as
this workflow is the only writer.

**Visible failure:** the run is red and GitHub writes to the person who last changed the `cron` line, if their notification settings allow it
([doc](https://docs.github.com/en/actions/concepts/workflows-and-actions/notifications-for-workflow-runs)). As long as the cause stays, every run that has something to publish fails again.
A vulnerability finding is seen at the latest in the weekly run: a daily run with nothing new ends before the scan.
**Not visible:** schedules that GitHub switched off after 60 days without repository activity (decision 3 of the index).

## Texts

- `README.md`: the image on Docker Hub, the three tags and which of them move; every week all three, `3.11.8-r0` too, get a newly built image, so pin by digest for a fixed one; what
  waits for the weekly run; `gh workflow run release.yml -f force=true` for a release at once; that a critical or high finding stops all releases; the 60 days and `gh workflow enable release.yml`.
- `CLAUDE.md`: `.github/`, `ci/push.sh`, and that whatever is on `main` is published by the next weekly run.

## Tests

`ci/test_scripts.py`, already run in `check`, gets the cases for the two new scripts. A small `docker` program in a temporary directory on `PATH` stores each tag in a file, can refuse one tag, and
can serve another image.

| Script | Case | Expected |
|---|---|---|
| `push.sh` | three tags | all three new, exit 0 |
| | first, second or third tag refused | the tags before it new, the rest old, exit 1 |
| | the registry serves another image | stops after the first tag, `latest` old, exit 1 |
| | no tags; no local image | exit 1, nothing pushed |
| `repair.sh` | two tags | both on the digest of the version tag, which itself is unchanged |
| | `latest` refused; another image served; no digest; no tags | exit 1 |

All of these passed while planning.

## Verify

1. `python3 ci/test_release.py`, then the first block of phase 4 (script tests, shellcheck, actionlint). Both must end with 0.
2. The user pushes to `main` and starts `gh workflow run release.yml`. Expected: four green jobs.
3. The published image is the tested one. On any machine, with the image id from the log of `test`:

   ```sh
   ( set -eu
     tested=sha256:...
     for tag in 3.11.8-r0 3.11.8 latest; do
       served=$(docker buildx imagetools inspect --raw "ludomikula/postfix:$tag" | jq -r .config.digest)
       test "$served" = "$tested"
       echo "$tag is the tested image"
     done
   ); echo "exit $?"
   ```

   Expected: three lines and `exit 0`. It stops at the first tag that differs or cannot be read.
4. Start it again. Expected: only `check` runs, "already published".
5. The next morning: a run with the event `schedule`, `gh run list --workflow release.yml`, that ended in `check`.
6. After the first Sunday: a scheduled run whose summary says "forced", and the block of step 3 with the id from *that* run passes for all three tags.

## Show that the guards fail

**Always, before the push.** The kinds are those of the index, "Done when":

| Guard | Check | Kind | Expected |
|---|---|---|---|
| no tag moves down; a repair does not rebuild | `python3 ci/test_release.py`, class `Decide` | offline test | the decisions of phase 3 |
| a push or repair that stops half-way | `python3 ci/test_scripts.py` | offline test | `latest` keeps the old image when its push is refused |
| no login | `python3 ci/release.py check-push --image ludomikula/postfix` without the two variables | read-only probe | HTTP 401, exit 1 |
| repository missing | `python3 ci/release.py decide --image ludomikula/no-such-repo --version 3.11.8-r0` | read-only probe | 404, exit 1 |
| `publish` waits for the tests | `grep -A2 '^  publish:' .github/workflows/release-image.yml \| grep -F 'needs: [check, build, test]'` | static check | prints the line. It does **not** show a red test stopping the push; only the test branch below does |
| the weekly schedule is the forced one | `test "$(grep -cF '47 5 * * 0' .github/workflows/release.yml)" -eq 2` | static check | exit 0. With only one of the two places changed it ends with 1 |

**If the user pushes a test branch**, on GitHub, without a second repository and without any write to Docker Hub. One commit on the branch makes a push impossible and lets the job start outside `main`: in `publish`, delete the
`docker/login-action` step, replace the last command with `echo "would push $TAGS"`, and change the line `if:` to `if: true`, which leaves the rule about `needs` in force.

| Further change | Expected |
|---|---|
| none | `publish` runs and prints "would push 3.11.8-r0 3.11.8 latest": the control, without which "skipped" proves nothing |
| `Dockerfile`: `FROM alpine:3.23 AS builder` | `build` red, `publish` skipped |
| one entry removed from `EXECUTABLES` | `test` red, `publish` skipped |

After the first real release the control needs `force`, otherwise `check` ends the run.

**Not shown on Docker Hub, because there is no throwaway repository** (decision 7): that `latest` is never moved down, and `repair`. For both there are the offline tests, and for `ci/repair.sh` the run against a local registry
below. The first real push and the first real repair are their trial.

## Checked while planning

- The complete files of this phase pass actionlint 1.7.12, the scripts pass shellcheck and their tests.
- `ci/repair.sh` ran with the real `docker buildx` against a small registry on 127.0.0.1: both tags got the digest of the version tag. Without `--prefer-index=false` the digest differed and the script stopped.
- The archive of `docker save` was pushed to a local registry with skopeo: the manifest there named the same image id as configuration. So comparing it with `config.digest` works for an image of Docker's overlay2 store.
- Not run: `docker push` itself (this host does not allow a registry without TLS), the positive case of `check-push`, the login, anything on GitHub or Docker Hub that writes.
