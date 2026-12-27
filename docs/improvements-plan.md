# Nine improvements: index plan

Status: plans only, written on 2026-12-27. Nothing is implemented. All open questions are answered, see "Decisions".

**Outcome:** releases appear only when something changed, have permanent names, are signed and lead to their sources; an unexpected complaint in Postfix's log fails the tests; a stopped schedule raises an alarm; the documented limits of
the container are tested ones; and there is a private way to report a hole.

The ideas come from a comparison with [grepular/docker-postfix](https://gitlab.com/grepular/docker-postfix). That project is under EPL-2.0 and this one under MIT, so **ideas only: no code or text was copied, and none may be**.

Labels: **[probe]** run on 2026-12-27 on this host or against the public service; **[doc]** official documentation; **[source]** read in the source of Postfix 3.11.8; **UNVERIFIED** not checked. Line numbers are those of commit
`fb6efba`. Code in the plans ran as prototypes outside the repository, unless a plan says otherwise.

## State on that day

- `main` is `fb6efba` and holds the GitHub release job. It has **never run**: both runs so far built older commits (`15eef9d`, `f0d6dd4`), and the repository has no release and no git tag.
- Docker Hub has three tags, all on the image built from `f0d6dd4`, without labels. Its content is the same as a build of `fb6efba`.
- While these plans were written, a change to `init/` and `README.md:415` appeared in the working tree, not committed (a start message). It is not part of the plans. With it, line numbers in `README.md` from 416 on
  are one higher, and the image will differ from the published one.
- Both schedules of 2026-12-27 passed without a run. See phase 4.

## Phases

| Phase | Item | Plan | Ships | Needs |
|---|---|---|---|---|
| 1 | 1 | [no release without a change](improvements-p1-skip-unchanged-plan.md) | the weekly run publishes only if the image differs, and scans it otherwise | - |
| 2 | 2 | [permanent build tag](improvements-p2-build-tag-plan.md) | `3.11.8-r0-20261227` on Docker Hub, same name as the GitHub release | - |
| 3 | 3 | [source links](improvements-p3-sources-plan.md) | release notes link the source of each package | - |
| 4 | 6 | [heartbeat](improvements-p4-heartbeat-plan.md) | an alarm when the daily run stops | - |
| 5 | 5 | [signatures](improvements-p5-signatures-plan.md) | signed origin and list of contents | 2 |
| 6 | 7 | [accepted findings](improvements-p6-accepted-findings-plan.md) | a reviewed vulnerability can stop blocking until a date | - |
| 7 | 4 | [log check](improvements-p7-log-check-plan.md) | the suite fails on any unexpected warning, error, fatal or panic of Postfix | - |
| 8 | 8 | [limits](improvements-p8-limits-plan.md) | process and memory limits and mount options, tested | better after 7 |
| 9 | 9 | [security policy](improvements-p9-security-policy-plan.md) | `SECURITY.md` | - |

- **Order:** value first, then what others build on. Phases 1 to 3 change what every release looks like. Phase 4 comes early because of the missing runs, and because phase 1 makes a quiet repository quieter. Phase 9 is a text and can go at any time.
- **One concern each.** 1, 2, 3 and 5 all edit `ci/release.py` or `release-image.yml`, so do them one after the other. 7 and 8 change the shared test harness (`tests/run.py`) and nothing else at the same time;
  phase 1 touches a few lines of it, so that the scan alone needs no test setup.
- **Nothing is added to the image** by any phase.
- After phases 1, 2 and 5: start **one forced run**, `gh workflow run release.yml -f force=true`. Without it the current image stays as it is, with no permanent tag, release or signature, until a package changes.

## Earlier decisions that these plans touch

| Decision ([release workflow](release-workflow-plan.md)) | Changed by |
|---|---|
| 1: rebuild every week and replace the version tag | phase 1: builds every week, replaces only if the image differs |
| 3: schedules are not kept alive | not changed; phase 4 reports it |
| 5: any critical or high finding stops the publication | **phase 6 allows exceptions that the user reviewed, for at most 30 days**; the list is empty at first |
| 6: pinned images and actions are updated by hand | not changed; phase 5 adds one pinned action and a second copy of Trivy's digest |

## Decisions

The user answered all open questions on 2026-12-27. Each plan has the details at its end.

| Phase | Decision |
|---|---|
| 1 | a week without a change: build and vulnerability scan only |
| 2 | build tags become immutable on Docker Hub, after the first good release |
| 3 | source links only for now; no license texts and no source archive |
| 4 | healthchecks.io. A red weekly run does not stop the pings (the plan's proposal, not asked separately) |
| 5 | signatures on Docker Hub too; `main` protected against force pushes and deletion |
| 6 | reviewed exceptions are allowed, for at most 30 days, added only by the user |
| 7 | a warning that is neither wanted nor harmful is decided with the user, each one |
| 8 | 1024 processes and 1 GB; `noexec` on the host as an optional step |
| 9 | no promised response time; GitHub's private reporting is the only way |

**Settings that only the user can make:**

| Phase | Setting | When |
|---|---|---|
| 4 | a check at healthchecks.io and the secret `HEARTBEAT_URL` | with the phase; without the secret nothing is sent |
| 5 | the ruleset for `main` | before the first signed release |
| 2 | immutable build tags on Docker Hub | after the first good release |
| 9 | private vulnerability reporting on GitHub | before `SECURITY.md` is pushed |

## Done when

- Each phase met its own "Verify", and each of its guards was seen failing on purpose.
- A Sunday run without a change published nothing and scanned the image. A forced run published one image under a permanent tag, with a release of that name and signatures that a stranger can check.
- `README.md` and `CLAUDE.md` describe what is there. The plans keep their text, differences found later go into a section at the end of this file.

## Differences found during implementation

- Phase 1 (code review, 2026-12-27): `publish` checks `ci/served.sh` against the tags of a fresh `decide --force`, not against a `tags` output of `check`, which can be out of date when the job is started again. `ci/push.sh` uses `ci/served.sh` for its own check.
