# Release workflow: index plan

Status: the open questions were answered on 2026-12-26 and are recorded under "Decisions". All look-ups and probes: 2026-12-26.

**Outcome:** every day GitHub Actions looks at the postfix package of the latest stable Alpine. If that version is not on Docker Hub
yet, it builds the image, tests it, and publishes that same image as `ludomikula/postfix`. Once a week it builds, tests and publishes in any case, so that fixes in the other packages arrive too.
A critical or high vulnerability finding stops every publication. Until the first push of a run, a failure leaves every published tag
as it was; between the pushes it cannot (decision 8).

Labels: **[probe]** run while planning, on this host or against the public service; **[doc]** official documentation;
**UNVERIFIED** not checked. Line numbers are those of commit `ce99ef9`, before the implementation, and for `CLAUDE.md` those of the same day. The scripts and workflow files in the plans were run as prototypes outside the repository.

## Phases

| Phase | Plan | Ships | Needs |
|---|---|---|---|
| 1 | [unpin](release-workflow-p1-unpin-plan.md) | the Dockerfile follows the latest stable Alpine, its postfix and its package fixes | - |
| 2 | [prebuilt tests and scan](release-workflow-p2-prebuilt-tests-plan.md) | `tests/run.sh` can test an image that already exists; test t26 fails on a critical or high finding | - |
| 3 | [version check](release-workflow-p3-version-check-plan.md) | `ci/release.py`: finds the version, decides the tags, checks the image | - |
| 4 | [build and test](release-workflow-p4-build-test-plan.md) | the workflow without publishing, started by hand | 1, 2, 3 |
| 5 | [publish](release-workflow-p5-publish-plan.md) | push to Docker Hub, daily check and weekly rebuild | 4 |

Phases 1 to 3 change no published thing and can be merged in any order. Phase 4 shows whether a GitHub runner can run the suite at all
before anything depends on it.

## How a run works

```
check    reads Alpine's postfix version and the published tags; stops here if there is nothing to do, except in the weekly run
build    builds from the Alpine digest that check read; runs the Go unit tests; compares the version; saves the image as a file
test     loads that file, compares the image id, runs the whole integration suite on it, with the vulnerability scan
publish  loads the same file, compares the image id, reads the tags again, pushes
repair   only if a push of the version Alpine offers now stopped half-way: points the other tags at the image already published; no build
```

**The tested image is the pushed image.** Today `tests/run.py:1328` always builds its own image, so a workflow that pushes some other build would
publish an untested one. Phase 2 lets the suite use an existing image. The image is built once, travels between jobs as one artifact, and its id (the
SHA-256 of its configuration, which lists the digests of all layers) is compared after each load and again on Docker Hub after each push.

Only `publish`, `repair` and one step of `check` see the Docker Hub token. The test job does not: it runs third-party containers, and one of them
(Trivy, `tests/run.py:1238`) gets the Docker socket.

## Facts the plans rely on

| Fact | Source |
|---|---|
| latest stable Alpine is 3.25.1; `alpine:latest`, `alpine:3.25.1` and the digest pinned now are the same image | [probe] `docker buildx imagetools inspect` |
| it offers `postfix` 3.11.8-r0 and `libsasl` 2.1.28-r9, exactly the pinned versions | [probe] `apk policy` |
| the unpinned Dockerfile gives the same image id as the current `postfix-image:test` (`sha256:57c64b6a4cc6…`) | [probe] with `apk upgrade` too, so phase 1 changes nothing today |
| the vulnerability scan of today's image has no finding at all | [probe] t26 on 2026-12-26; it can change any day without a change here |
| Trivy does not report Alpine vulnerabilities that have no fixed package yet | [doc] [Trivy 0.77.0, Alpine](https://github.com/aquasecurity/trivy/blob/v0.77.0/docs/guide/coverage/os/alpine.md) |
| `ludomikula/postfix` exists on Docker Hub, is public and has no tags | [probe] Hub API |
| the repository secrets `DOCKER_LOGIN` and `DOCKER_TOKEN` exist; their values and scope are UNVERIFIED | [probe] names only, `gh api …/actions/secrets` |
| the GitHub repository is public: 4 CPUs, 16 GB, 14 GB disk, 6 hours a job | [doc] [runners](https://docs.github.com/en/actions/reference/runners/github-hosted-runners), [limits](https://docs.github.com/en/actions/reference/limits) |
| Docker Hub's pull limit is not applied to public pulls from GitHub-hosted runners | [doc] same limits page |

## Risks of unpinning

| Risk | Handling |
|---|---|
| the same commit builds different images on different days | the check resolves `alpine:latest` to a digest and builds from that; the published image records its Alpine release in `/etc/os-release` and every package version in `/lib/apk/db/installed`. A rebuild of an old version is **not** possible in general: Alpine keeps only the current version of a package, so the pins did not give this either |
| a new Alpine release breaks the build (paths in `assemble.sh`, package names) | the build job fails, nothing is pushed, the published tags stay |
| `ALPINE_IMAGE` points to edge or a pre-release | refused twice: by the Dockerfile itself (phase 1) and by the check before the build (phase 3) |
| it breaks the tests: t25 compares the files with a fixed list (`tests/run.py:1198-1209`), so an added or renamed library fails it | intended: someone reviews the new file, changes the list, commits. No new version is published until then |
| Postfix 3.12 changes what a daemon prints | `init/postfix.go:328-346` treats every unexpected line of the trial run as a wrong configuration, so the container would not start and the suite fails. `compatibility_level = 3.11` stays as it is and must be reviewed for each new minor version |
| Alpine takes a version back, or a mirror is behind | the daily run does not publish a version lower than the newest published one. The weekly run is forced: it does build it and sets its version tags, but never `latest`. Before `latest` or a short tag moves, the package version inside the image it shows now is read as well, so a missing or wrong version tag does not matter |
| the package index changes between check and build | the version in the finished image is compared with the version found; different means failure, and the next daily run starts again |
| Docker Hub or Alpine cannot be reached | every error stops the run; none is read as "tag absent" |
| a developer builds with an old `alpine:latest` from the local cache | seen on this host: the cached `alpine:latest` was 3.24.4. The README gets a command that refreshes both |

## Risks of the decisions

| Risk | Handling |
|---|---|
| **a finding stops everything.** One critical or high finding in t26 blocks new Postfix versions, weekly rebuilds and forced runs alike, also when no fixed version exists and also when the blocked release would fix something else | accepted (decision 5). Every run is red until the finding is gone. Images already on Docker Hub stay there, with the same finding |
| **a developer run fails too.** `tests/run.sh` ends with exit 1 for the same finding, without any change in the code | accepted. The log names each finding; `tests/run.sh` with other test names leaves t26 out |
| the Go version is pinned and updated by hand (decision 6), and Trivy checks the Go standard library in `postfix-init` | sooner or later the first blocking finding will be one that a weekly rebuild cannot fix. Then someone raises the Go image in `Dockerfile:4` and `CLAUDE.md` |
| the weekly run replaces the image behind `3.11.8-r0`, `3.11.8` and `latest`, with other package versions | intended (decision 1). **No tag is fixed**; who needs the same image every time pins the digest |
| whatever is on `main` is published by the next weekly run | keep `main` releasable |

**What the workflow does not cover.** The daily run looks at the postfix version only. A fix in OpenSSL, musl or libpq, a new Alpine release with the same postfix, and a change to this
repository's own code wait for the weekly run, so up to a week, or for a run started by hand with `force`. The scan sees only what Trivy knows on that day: it does not report Alpine
packages for which no fix exists yet, and nothing scans the published image again between two runs.

**Condition: one writer.** Only this workflow, called from this repository, may write to `ludomikula/postfix`. GitHub's `concurrency` keeps two of its runs apart, but not a push by hand,
another tool, or a run called from another repository. Docker Hub has no "set only if unchanged", so a write between the last read and the push can be overwritten, and
"never moves down" holds only under this condition.

## arm64

Not in scope; the images are linux/amd64. It would take:

- a second build and test job on `ubuntu-24.04-arm`, then one manifest list made with `docker buildx imagetools create`, and a push check per platform;
- `tests/run.py:1203`, which names `lib/ld-musl-x86_64.so`, made to follow the platform;
- a check that both Alpine architectures offer the same postfix version, because they are built separately.

All eight pinned images of the Dockerfile and the tests have an arm64 variant [probe]. The Dockerfile and `assemble.sh` name no architecture. Whether the suite passes on arm64 is UNVERIFIED.

## Decisions

Answered by the user on 2026-12-26. No question is open.

1. **Rebuild every week, without a new postfix version** (phase 5). A second schedule runs with `force`; the daily one stays without. It replaces the image behind the version tag too, not only behind `3.11.8` and `latest`.
2. **`apk upgrade` in the `builder` stage** (phase 1). `apk add` leaves the packages of the Alpine image as they are, so without it OpenSSL or musl could stay older than what Alpine offers until
   the next base image, and the weekly rebuild would not pick them up.
3. **The schedules are not kept alive.** In a public repository GitHub switches scheduled workflows off after 60 days without repository activity
   ([doc](https://docs.github.com/en/actions/reference/workflows-and-actions/events-that-trigger-workflows#schedule)). Then no run fails, there simply are none, daily or weekly. The README says so.
4. **The tools image is not published.** The README says how to compare its Postfix version with the running one (`README.md:259`).
5. **Any critical or high finding of the scan stops the publication**, with or without a fixed version (phase 2, test t26). See "Risks of the decisions".
6. **Images and actions that stay pinned are updated by hand** (Go, Python, the test servers, Trivy, the actions).
7. **No throwaway Docker Hub repository.** The first real push is the trial. What would need a second repository is shown with local tests only.
8. **A partly finished push is accepted and repaired later.** Docker Hub sets one tag at a time. If a run stops between the pushes, `3.11.8-r1` can be new while `3.11.8` and `latest` still show the
   version before. So "a failed run leaves published tags untouched" holds until the first push, not after it. `latest` is set last. The next daily run repairs the other tags without a
   build, **but only while Alpine still offers that version**. If Alpine has moved on to 3.12.0-r0 by then, that version is published and `latest` is right again, but `3.11.8` can stay on the older
   revision for good, until somebody sets it by hand. Publishing the exact version tag only would not be strict either, because the digest is compared after the push.

## Done when

- A scheduled run has published an image whose id equals the tested one, and a second run stopped at `check`.
- The checks of each phase gave the expected result. They are of four kinds and do not all prove the same:

  | Kind | Which | Needs | Shows |
  |---|---|---|---|
  | offline tests | `ci/test_release.py`, `ci/test_scripts.py` | nothing | the guard fails when it should, against stand-ins |
  | local Docker checks | edge refused, wrong version, failing unit or integration test, a high finding, missing image | Docker; may download public images | the guard fails with real images |
  | read-only probes | 404 for a missing repository, 401 without a login | Docker Hub and its login service; they change nothing there | the real service answers as assumed |
  | static checks | `needs` of `publish`, actionlint | the files (actionlint: its image) | only that the lines are there, **not** that a red test stops the push |

- That a red job really skips `publish` is seen only on a test branch (phase 5), and a real push only with the first release (decision 7).
- A weekly run has replaced the image under the same three tags. The result names whatever was not done.

## Differences found during implementation

The code in `ci/`, `.github/` and `tests/` is authoritative where it differs from the listings in the phase plans (code review, 2026-12-26):

- `verify` requires all six postfix packages, not only `postfix`.
- A tag without a digest and a Docker time-out or launch failure stop the run with an error.
- The `repair` job reads Alpine and the tags again before it writes, instead of using the outputs of `check`.
- t26 also blocks on critical and high secret findings.
- Since [improvements phase 1](improvements-p1-skip-unchanged-plan.md), decision 1 holds only for changed images: the weekly run builds every time and publishes only if the image differs.
