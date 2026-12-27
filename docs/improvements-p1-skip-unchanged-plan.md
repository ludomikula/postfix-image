# Improvements, phase 1: no weekly release when nothing changed

[Index](improvements-plan.md), item 1. Changes `ci/release.py`, both unit test files in `ci/`, both workflow files, a few lines of `tests/run.py`, and texts. Adds `ci/served.sh`. The image does not change.

**Goal:** the weekly run still builds, but publishes only if a container would get something else than from the image already published. "Something else" covers packages,
this repository's files and the pinned build images.

## Today

| What | Where |
|---|---|
| the Sunday cron sets `force` | `release.yml:7`, `:24` |
| `force` always ends in "publish", for every version | `ci/release.py:109-110` |
| the build takes the packages of that moment | `Dockerfile:30-32` |
| every image pushed under a digest without a release gets a GitHub release | `release-image.yml:223-245`, `ci/release.py:223-224` |

A rebuild usually gets a new digest even with the same content, because layers hold file times (measured below). So up to 52 releases a year can appear for an image that did not change.

## How "changed" is decided

**The finished build is compared with the published image**: every path with type, mode, owner, link target, device
numbers, extended attributes (file capabilities) and SHA-256, and the image settings (entry point, health check, ports, stop signal). Left out: file times, and the labels, because `revision` differs for every commit.

This needs the build to give the same content each time. It does [probe, 2026-12-27]:

```
plan9:a plan9:b 108 entries, 0 differ []                          two builds with --no-cache on this host
plan9:a ludomikula/postfix:latest 108 entries, 0 differ []        this host and the GitHub runner
plan9:a postfix-image:after 108 entries, 1 differ ['postfix-init']   control: an older start-up program
```

The layer digests differed in every pair, because layers contain file times. So comparing layers or image ids would report a change every week.

| Input | Seen through |
|---|---|
| packages | the copied files, and `/lib/apk/db/installed` with version, `aports` commit and checksum of each package |
| `init/`, `assemble.sh`, `Dockerfile` | the files and settings they produce |
| the pinned Go image | `postfix-init`; Go writes its own version into it |

A change without effect (a comment, a unit test, a new digest of the same Go version) is not a change. That is intended: there would be nothing to update.

**Rejected:** a checksum over the inputs, compared *before* the build. It would save the build of 40 s, but needs the full list of packages that `apk` would install and a label for the checksum on the
image, and would publish for a changed comment.

## Changes in `ci/release.py`

Constants:

```python
XATTR = "SCHILY.xattr."  # how a tar archive names an extended attribute, such as a file capability
SHOWN_CHANGES = 20  # names in the reason of a weekly release
```

Functions. All results in this plan are from a prototype outside the repository, so they cannot be checked from here; "Verify" lists what to repeat after the implementation:

```python
def image_content(image, execute=run):
    """What a container gets from an image: every path without its times, and apart from them the settings without labels."""
    container = execute("docker", "create", image).decode().strip()
    try:
        archive = execute("docker", "export", container)
    finally:
        execute("docker", "rm", container)
    files = {}
    with tarfile.open(fileobj=io.BytesIO(archive)) as tar:
        for member in tar:
            data = hashlib.sha256(tar.extractfile(member).read()).hexdigest() if member.isfile() else ""
            attributes = {k: v for k, v in member.pax_headers.items() if k.startswith(XATTR)}
            files[member.name] = (member.type, member.mode, member.uid, member.gid, member.linkname,
                                  member.devmajor, member.devminor, attributes, data)
    try:
        settings = json.loads(execute("docker", "image", "inspect", "-f", "{{json .Config}}", image))
        settings.pop("Labels", None)
    except (ValueError, TypeError, AttributeError) as error:
        raise ReleaseError(f"unexpected settings of {image}: {error!r}") from error
    return files, settings


def difference(repository, published, version, candidate, execute=run):
    """Why the candidate must replace the published image of this version. Empty: a container would get the same."""
    if version not in published:
        return f"{version} is not published"
    reference = f"{repository}@{published[version]}"
    execute("docker", "pull", "-q", reference)
    (old, old_settings), (new, new_settings) = image_content(reference, execute), image_content(candidate, execute)
    names = sorted(name for name in old.keys() | new.keys() if old.get(name) != new.get(name))
    if not names and old_settings == new_settings:
        return ""
    more = f" and {len(names) - SHOWN_CHANGES} more" if len(names) > SHOWN_CHANGES else ""
    # ascii: the reason stays on one line, whatever a file is called.
    return f"files: {ascii(names[:SHOWN_CHANGES])}{more}, settings: {'same' if old_settings == new_settings else 'changed'}"
```

A new command `compare --image --version --candidate` writes `changed=true|false`, `compared=<digest of the published image>` (empty if there is none) and
`reason=…`. Any error ends with 1, so a failed comparison is never read as "unchanged".
The start of `installed_packages` (`ci/release.py:143-147`) has the same create, copy, remove sequence; the two stay separate, because one uses `docker cp` and the other `docker export`.

## Changes in the workflows

`release.yml`: the weekly run no longer forces. It asks for a refresh:

```yaml
      force: ${{ inputs.force || false }}
      refresh: ${{ github.event.schedule == '47 5 * * 0' }}
```

`release-image.yml`:

- a second boolean input `refresh`: "Build even if this version is already published, but publish only if the image differs";
- both `decide` steps (`release-image.yml:59-62`, `:157-160`) get `FORCE: ${{ (inputs.force || inputs.refresh) && '1' || '' }}`. `decide()` itself does not change;
- `build` gets the comparison before `docker save`, and two outputs. `changed` is `true` only if the step was skipped or says so; a step that ran and wrote neither
  `true` nor `false` fails the build:

```yaml
      changed: ${{ steps.compare.outcome == 'skipped' && 'true' || steps.compare.outputs.changed }}
      compared: ${{ steps.compare.outputs.compared }}
...
      - id: compare
        name: Is it another image than the published one
        if: inputs.refresh && !inputs.force
        run: python3 ci/release.py compare --image "$IMAGE" --version "$VERSION" --candidate "$TEST_IMAGE"
        env:
          VERSION: ${{ needs.check.outputs.version }}
      - if: steps.compare.outcome == 'success'
        run: |
          case "$CHANGED" in true|false) echo "$REASON" >> "$GITHUB_STEP_SUMMARY" ;; *) exit 1 ;; esac
        env:
          CHANGED: ${{ steps.compare.outputs.changed }}
          REASON: ${{ steps.compare.outputs.reason }}
```

- `test` gets `if: needs.build.outputs.changed == 'true'`. A skipped `test` skips `publish`, and `release` needs a digest from `publish` or `repair` (`release-image.yml:226-228`);
- `publish` gets a step after `decide` and before the login. A failed `publish` can be started again as long as its artifact exists (3 days). If another run has published the version anew by then, the old comparison no longer counts:

```yaml
      - name: The published image is still the one that was compared
        if: inputs.refresh && !inputs.force && steps.served.outputs.served != 'true'
        run: test "$PUBLISHED" = "$COMPARED"
        env:
          PUBLISHED: ${{ steps.decide.outputs.digest }}
          COMPARED: ${{ needs.build.outputs.compared }}
```

- **`publish` can finish without pushing.** If all tags were set and only a later step failed, for example reading the digest (`release-image.yml:172-183`), the check above would refuse a second attempt, a daily run would find
  nothing to do (`ci/release.py:105-106`), and the image would never get its GitHub release. So the job asks first, before `decide`:

```yaml
      - id: served
        name: Did an earlier attempt of this job already set every tag
        run: |
          # shellcheck disable=SC2086 # one argument for each tag
          if ci/served.sh "$IMAGE" "$IMAGE_ID" $TAGS; then echo "served=true" >> "$GITHUB_OUTPUT"; fi
        env:
          TAGS: ${{ needs.check.outputs.tags }}
```

  `check` gets the output `tags: ${{ steps.decide.outputs.tags }}`, the tags this run set out to write. The steps `decide`, `test … = publish`, the check above, the login and the push get
  `if: steps.served.outputs.served != 'true'`. Reading the digest always runs, so `release` gets it. A registry that does not answer counts as "not served", which leads to the ordinary way with all its checks;

- a new job `scan` runs when the output is `false`: checkout, download, `docker load`, `same-image.sh`, then `NXT_PREBUILT=1 tests/run.sh t26`.

`ci/served.sh`, executable:

```sh
#!/bin/sh
# Ends with 0 only if the registry already serves the image with the id $2 under every tag given.
#   ci/served.sh ludomikula/postfix sha256:... 3.11.8-r0 3.11.8 latest
set -eu
REPOSITORY=$1
ID=$2
shift 2
if [ -z "$ID" ] || [ $# -eq 0 ]; then echo "an image id and at least one tag are needed" >&2; exit 1; fi

for tag in "$@"; do
  served=$(docker buildx imagetools inspect --raw "$REPOSITORY:$tag" | jq -r '.config.digest')
  [ "$served" = "$ID" ] || { echo "$REPOSITORY:$tag is not $ID"; exit 1; }
done
```

`tests/run.py`: before any test, `setup()` makes host directories, certificates and secrets and starts Dovecot, DNS and the databases (`:1594-1623`). The scan needs none of it, and a failure there would stop it. So `setup(fixtures=True)`
ends after `teardown()` (`:1593`) with `WORK.mkdir(exist_ok=True)` if `fixtures` is false, and `main()` (`:1654`) calls `setup(fixtures=wanted != [t26.__name__])`. Every other selection does what it does today.

**Why `scan`.** Today the weekly run is the only regular vulnerability scan: a daily run scans only when it has a new version to publish; with nothing to do, or only tags to repair, it does not. If the weekly run simply stopped, a finding in the Go standard library would never be seen, because
it changes no file. The build has the same content as the published image, so its scan is the scan of the published image.

## Tests

`ci/test_release.py`, new class `Compare`, with a stand-in for docker that makes the archives:

| Case | Expected |
|---|---|
| same files with other times; other label value | "" |
| content, mode, owner, group, file replaced by a link, link with another target, device numbers, extended attribute, file missing, file added | `files: ['<name>'], settings: same` |
| other setting | `files: [], settings: changed` |
| a file name with a line break and `changed=false` in it | one line, the break is escaped |
| 25 differences | 20 names and `and 5 more` |
| version not published | says so, no image is pulled |
| settings that are not an object | `ReleaseError` |
| after every case | as many `rm` as `create` |
| the command `compare` | writes the three outputs; an error writes nothing and ends with 1 |

`ci/test_scripts.py`, new case for `served.sh` with the stand-in for docker that is there: 0 with all three tags on the image; not 0 with any one of them on another image or missing, without a tag, and without an id. Without the
comparison in the script the case fails.

The prototype has these tests: `Ran 43 tests` and `Ran 8 tests`, both `OK`. Each line is one deliberate break of `release.py`:

```
times count -> FAIL: test_same
labels count -> FAIL: test_same (and 3 more)
mode ignored, link target ignored, device numbers ignored, attributes ignored, settings ignored -> FAIL: test_every_difference_counts (each)
names printed raw -> FAIL: test_the_reason_is_one_line (and 2 more)
```

That `docker export` hands over file capabilities was tried with two real images that differ only in `setcap cap_net_raw+ep /x`: the one difference found was `SCHILY.xattr.security.capability` of `x`.

## Verify

Ran with the prototype against the real Docker Hub image:

```sh
python3 ci/release.py compare --image ludomikula/postfix --version 3.11.8-r0 --candidate <image>
```

Where the comparison succeeds, the output also has `compared=sha256:c8ea8f85…`, the published digest; for `3.11.9-r0` it is empty. The last line writes no output.

| Candidate | Output |
|---|---|
| a fresh build of `fb6efba` | `changed=false`, `reason=the published image has the same content` |
| the same with another label | `changed=false` |
| the same with `STOPSIGNAL SIGINT` | `changed=true`, `reason=files: [], settings: changed` |
| the same with one empty file more | `changed=true`, `reason=files: ['usr/share/icu/added'], settings: same` |
| the same with `libcrypto3` at `-r1` in the package database | `changed=true`, `reason=files: ['lib/apk/db/installed'], settings: same` |
| an image with an older `postfix-init` | `changed=true`, `reason=files: ['postfix-init'], settings: same` |
| any, asked for version `3.11.9-r0` | `changed=true`, `reason=3.11.9-r0 is not published` |
| `no-such-image` | `::error::docker create no-such-image: exit 1: …`, exit 1 |

To repeat after the implementation: `python3 ci/test_release.py && python3 ci/test_scripts.py`, then actionlint as in
[release-workflow-p4](release-workflow-p4-build-test-plan.md) (the prototype's workflow files gave `exit 0`), then the check
that Sunday asks for a refresh and not for a force. It ends with 0 only if all three lines are there:

```sh
( set -e
  f=.github/workflows/release.yml
  grep -qE '^    - cron: "47 5 \* \* 0"( |$)' "$f"
  grep -qxF "      refresh: \${{ github.event.schedule == '47 5 * * 0' }}" "$f"
  grep -qxF '      force: ${{ inputs.force || false }}' "$f"
)
```

Ran: 0 with the prototype. 1 with the `cron` line commented out, with it moved to minute 48, with `refresh` commented out, with Sunday back in `force`, and with today's file.

The scan alone, with the prototype and an `openssl` that always fails: `NXT_PREBUILT=1 tests/run.sh t26` gave `0 failed check(s)`, exit 0, after 47 s. Control: `t25` in its place ends in `setup()` with exit 1.

`ci/served.sh` against the real Docker Hub (it only reads): 0 for the id behind `latest` with the three tags; 1 for the id of a local image; 1 with `no-such-tag` among the tags.

On GitHub, after a push by the user: the next Sunday run shows `check`, `build` and `scan` green, and `test`, `publish` and `release` skipped. **Not run:** anything on GitHub, so also not a second attempt of `publish`.

## Texts

- `README.md:75`: every Sunday "rebuilds; publishes if a file or setting of the image differs from the published one, and scans it otherwise". `:82`: "a weekly run with changes, or a forced run".
  `:95`: "a commit that changes the image". `:97-98`: "the next **daily** run sets the other tags", since an unchanged weekly run does not (see Limits). `:103`: see the next section.
- `CLAUDE.md`, "Releases": the weekly run is a refresh, not a force.
- `CLAUDE.md`, "Tests", and the header of `tests/run.sh`: `t26` alone prepares nothing and starts no peers. `CLAUDE.md`, "Releases": `ci/served.sh`.
- `release-image.yml:14` and the comment in `release.yml:1`.
- `docs/release-workflow-plan.md`: a line under "Differences" that decision 1 now holds only for changed images.

## Limits

- **The current image will get no GitHub release and none of the labels.** It was built from `f0d6dd4`, before both existed, and its content equals a build of `fb6efba`. After this phase the weekly run
  therefore publishes nothing, until a package or something in `init/` changes. Run `gh workflow run release.yml -f force=true` once, best after phase 5, so that the image gets its permanent tag, release and signatures together.
- A change of a label alone is not published.
- If the weekly run finds no change but `latest` or `3.11.8` was left behind by a broken push, the next daily run repairs it (`ci/release.py:115-120`), not the weekly one.
- A weekly `publish` that set the version tag but not all others cannot be completed by starting the job again: the published digest is no longer the compared one. The next daily run repairs the other tags and makes the release.
- If all tags were set and only the release is missing, start the failed jobs again within 3 days, while the artifact exists. Later no run makes that release.
- In quiet weeks the integration suite does not run at all, so a suite that broke by itself (an expired image, a runner change) is noticed later.
- Fewer releases may mean less "repository activity" for GitHub's 60-day rule (`README.md:103`). Whether a release counts as activity is UNVERIFIED. Phase 4 makes a silent stop visible.

## Decision

Decided by the user on 2026-12-27. **A week without a change gets the build and the vulnerability scan, nothing else.** Not the whole suite (about 30 minutes, it would notice a suite that broke by itself; see Limits), and not nothing, because then a new finding in
the published image would go unnoticed.
