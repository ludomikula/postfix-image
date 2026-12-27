# Improvements, phase 2: a permanent Docker tag for each build

[Index](improvements-plan.md), item 2. Changes `ci/release.py`, `ci/test_release.py`, `ci/test_scripts.py`, `release-image.yml` and texts. The image does not change. Independent of phase 1, but
without phase 1 every week adds a tag.

**Goal:** every pushed build gets a Docker tag that no later run moves, with the same name as its GitHub release: `ludomikula/postfix:3.11.8-r0-20261227`.

## Today

| What | Where |
|---|---|
| all three tags move: a weekly or forced run replaces the image behind `3.11.8-r0` too | `README.md:80-86`, `ci/release.py:109-110` |
| the GitHub release name is chosen **after** the push, from the releases and git tags on GitHub only | `ci/release.py:190-197`, `:225-227` |
| the day is that of the `release` job | `ci/release.py:273` |
| `push.sh` pushes the tags in the given order and stops at the first failure | `ci/push.sh:14-19` |
| `decide()` looks only at names that match `VERSION` completely | `ci/release.py:101`, `:31` |

## Order and names

The name is chosen **before** the push and handed to the release job, so that both sides use the same one:

```
publish:  decide  ->  build-tag (free on Docker Hub and on GitHub)  ->  push  3.11.8-r0-20261227, 3.11.8-r0, 3.11.8, latest
release:  creates the release with exactly that name, or stops
```

| Question | Answer |
|---|---|
| Why the permanent tag first? | A push that breaks later leaves the name of a tested image behind, which harms nobody. Pushed last, a broken push could leave `latest` on an image without a permanent name |
| A number for the second build of a day | as today (`-2`, `-3`), but now taken names on Docker Hub count too |
| Does `decide()` need a change? | No. `3.11.8-r0-20261227` does not match `VERSION` [probe], so it is neither a version nor a rival. A test pins this down |
| A repair | the image keeps the permanent tag it has: the one with the same digest. If it has none (pushed before this phase), it gets one with today's date |
| A publish that failed half-way and is started again | the first permanent tag stays, the new build gets `-2`. The orphan has no GitHub release |

## Changes in `ci/release.py`

`RELEASE_TAG` becomes `BUILD_TAG`, with groups for the day and the number. `release_tag` becomes `free_tag`, otherwise unchanged. The two look-ups on GitHub move out of `github_release` into a function
of their own:

```python
BUILD_TAG = re.compile(r"(\d+(?:\.\d+)+-r\d+)-(\d{4})(\d{2})(\d{2})(?:-(\d+))?")

def github_tags(repository, version, execute=run):
    """The releases of a repository with their texts, and every tag name that starts with this version."""
    # lines 215-222 and 225-227 of today, returns (published, taken)

def build_tag(tags, version, day, taken, digest=None):
    """The permanent tag of a build and whether it must still be set. A digest that has one keeps it."""
    parse(version)
    if digest:
        own = [t for t, d in tags.items() if d == digest and (found := BUILD_TAG.fullmatch(t)) and found[1] == version]
        if own:
            return min(own, key=lambda t: tuple(int(n or 0) for n in BUILD_TAG.fullmatch(t).groups()[1:])), False
    return free_tag(version, day, {*tags, *taken}), True
```

New command `build-tag --image --version --repository [--digest]`. It writes `build_tag=<name>` and `missing=<name>`; `missing` is empty if the tag is already on Docker Hub.

`github_release` takes the tag instead of the day:

- a tag that is not a build tag of this version is an error;
- the digest is looked up first, as today, so running the job again is still harmless;
- **a taken name is now an error, no longer a reason to take the next number.** Otherwise the release and the Docker tag would get different names;
- the title takes the day from the tag. A run that crosses midnight no longer gets two days.

## Changes in `release-image.yml`

`publish`: after `test "…action…" = publish`:

```yaml
      - id: tag
        name: The permanent tag of this build
        run: python3 ci/release.py build-tag --image "$IMAGE" --version "$VERSION" --repository "$GITHUB_REPOSITORY"
        env:
          GH_TOKEN: ${{ github.token }}
          VERSION: ${{ needs.check.outputs.version }}
```

- the push becomes `ci/push.sh "$TEST_IMAGE" "$IMAGE" "$BUILD_TAG" $TAGS`;
- the digest is read from `"$IMAGE:$BUILD_TAG"`, the tag nobody moves, instead of `"$IMAGE:$VERSION"` (`release-image.yml:177`);
- a new job output `build_tag`.

`repair`: the same step after `decide`, only if the action is `repair`, with `--digest "$DIGEST"`. The tags to set become `${{ steps.tag.outputs.missing }} ${{ steps.decide.outputs.tags }}`. An existing
permanent tag is not written again, so a repair also works if Docker Hub refuses to change it (see the decision).

`release`: gets `--tag "$BUILD_TAG"` from whichever of the two jobs ran.

No new permission: listing releases and tags needs `contents: read`, which every job has (`release-image.yml:23-24`).

## Tests

| Class | Case | Expected |
|---|---|---|
| `BuildTag` (new) | nothing taken; taken on Docker Hub; on GitHub; on both; only a tag of another day | the first free name |
| | a digest with the permanent tags `…-10` and `…-2`, and one of another version | `…-2`, nothing to set |
| | a digest without a permanent tag | a new name, to be set |
| | `decide()` with permanent tags among the names, one of them of version 9.9.9 | as if they were not there, no image is read |
| `GitHubRelease` | tag taken by a release or by a git tag | `ReleaseError`, no `gh release create` |
| | tag of another version, or without a day | `ReleaseError` |
| | digest already released | nothing is created |
| `Command` | `build-tag` with and without `--digest` | both outputs |
| `test_scripts.py` | `TAGS` gets the permanent tag in front | every existing case, now with four tags: refused at each position, the ones behind it stay old |

Deliberate breaks of the prototype, all noticed:

```
Hub tags not asked -> FAIL: test_first_free_name
GitHub tags not asked -> FAIL: test_first_free_name
published build renamed -> FAIL: test_a_published_build_keeps_its_name
taken tag not refused -> FAIL: test_a_taken_tag_is_refused
```

## Verify

Ran with the prototype, reading the real Docker Hub and GitHub (both commands only read):

```
$ python3 ci/release.py build-tag --image ludomikula/postfix --version 3.11.8-r0 --repository ludomikula/postfix-image
build_tag=3.11.8-r0-20261227
missing=3.11.8-r0-20261227
```

With `--digest` of today's `latest` the output is the same, because that image has no permanent tag yet. `python3 ci/test_release.py`: 45 tests, `OK` (phases 1 to 3 together). actionlint: `exit 0`.

After the first real run:

```sh
v=3.11.8-r0-<day>
gh release view "$v" --json body --jq .body | grep -F "$(docker buildx imagetools inspect --format '{{.Manifest.Digest}}' ludomikula/postfix:$v)"
```

prints the `docker pull` line. **Not run:** a push of four tags to Docker Hub, and any repair on Docker Hub.

## Texts

- `README.md:80-86`: a fourth row, "build", example `3.11.8-r0-20261227`, moves "never". The sentence below becomes: "For an image that never changes use the build tag, or the digest if you do not want to
  rely on this workflow or on Docker Hub." `README.md:92-93`: the release has the same name as the build tag.
- `release_notes()` (`ci/release.py:204`): "`3.11.8-r0-20261227` and the digest name this image; the other tags move with later builds."
- `CLAUDE.md`, "Releases": the name is chosen in `publish`, before the push.

## Limits

- The tag is permanent because the workflow never writes it twice. Docker Hub enforces it only once the setting below is made. A digest needs no such promise.
- Between the choice of the name and the push another writer could take it. "One writer" stays the condition ([release-workflow-plan](release-workflow-plan.md)).
- Images from before this phase get no permanent tag, except in a repair.
- The number of tags grows. `published_tags` reads all pages (`ci/release.py:83-94`), 100 tags at a time.

## Decision

Decided by the user on 2026-12-27. **The build tags become immutable on Docker Hub, after the first good release.** It is a setting only you can make: on the page of the repository, Settings, General, "Tag mutability settings", "Specific tags are immutable", with

```
^[0-9.]+-r[0-9]+-[0-9]{8}(-[0-9]+)?$
```

Such a tag can then be neither overwritten nor deleted ([doc](https://docs.docker.com/docker-hub/repos/manage/hub-images/immutable-tags/)). The expression matches `3.11.8-r0-20261227` and `3.11.8-r0-20261227-2`, and not
`3.11.8-r0`, `3.11.8` or `latest` [probe, with Python; Docker Hub uses Go's syntax, which is the same for these characters].

- **Why after the first release:** a bad tag cannot be deleted while the setting is on, so look at the first one before.
- **To see that it holds:** the next publish goes through, with its new build tag and the three tags that move. If it does not, the expression catches too much.
- The workflow needs no change for it: it never writes a build tag twice, also not in a repair.
- Whether the setting is available in your Docker plan is UNVERIFIED, the page does not say. Without it the first limit above stays.
