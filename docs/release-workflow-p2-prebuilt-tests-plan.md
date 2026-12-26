# Release workflow, phase 2: test an image that already exists, and fail on vulnerabilities

[Index](release-workflow-plan.md). Changes `tests/run.py` and texts. No workflow. Two changes, independent of each other: the prebuilt mode and the scan.

## Why

`setup()` builds `nxmail-postfix:test` and `nxmail-postfix:tools` itself (`tests/run.py:1328-1329`). The tests use these two names everywhere, and also
derive three images from the first (`:216`, `:1227`, `:1255`). In a workflow the second build would run on another machine at another time, so it could hold other packages than the
image that gets published. The suite must be able to take the two images as they are.

## Change

`tests/run.py`, next to the image names:

```python
PREBUILT = os.environ.get("NXT_PREBUILT") == "1"  # test IMAGE and TOOLS_IMAGE as they are
```

before `shell_image()`:

```python
def image_id(name):
    return sh("docker", "image", "inspect", "-f", "{{.Id}}", name).stdout.strip()
```

and in `setup()`:

```python
    say("== setup")
    if not PREBUILT:
        sh("docker", "build", "-q", "-t", IMAGE, str(IMAGE_DIR))
        sh("docker", "build", "-q", "--target", "builder", "-t", TOOLS_IMAGE, str(IMAGE_DIR))
    for image in (IMAGE, TOOLS_IMAGE):
        say(f"  {image} {image_id(image)}")
```

- The image names stay fixed; `CLAUDE.md` says so and the Compose project relies on fixed names too. The workflow tags its build with these names.
- A missing image raises in `image_id`, before `teardown()` and before any container starts. Nothing is built as a substitute.
- The ids in the log connect a test run to an image, also for a developer.
- The suite never changes the tag `nxmail-postfix:test` when it does not build: the derived images have their own names.

Texts: the header of `tests/run.sh` and `README.md`, section "Tests", get one line about `NXT_PREBUILT=1`; `CLAUDE.md` gets it in "Commands".

`t19` reads `init/postfix.go` from the checkout (`tests/run.py:931`) and t19 and the helpers use the tools image. So the checkout, both images and the tests must be from the same commit.
The workflow guarantees it by checking out one commit in all jobs.

## Change: t26 fails on a critical or high finding

Decision 5 of the index. Today t26 prints the findings and checks only that the scan recognises the packages (`tests/run.py:1250-1254`). Beside the other constants:

```python
BLOCKING = ("CRITICAL", "HIGH")  # findings of these severities fail t26
```

before `t26`:

```python
def blocking(findings):
    """The findings that stop a release, whether or not a fixed version exists."""
    return [f for f in findings if f["Severity"] in BLOCKING]
```

and in `t26`, after the line that prints the number of findings:

```python
    stop = [f"{f['VulnerabilityID']} {f['PkgName']} {f['Severity']}" for f in blocking(findings)]
    expect(not stop, f"no critical or high finding {stop}")
    made_up = [{"Severity": s} for s in ("CRITICAL", "HIGH", "MEDIUM", "LOW", "UNKNOWN")]
    expect(blocking(made_up) == made_up[:2], "control: critical and high findings stop a release, others do not")
```

The other findings are printed as before. No `--ignore-unfixed` and no ignore list: either would be an exception that you did not ask for.

**What this means:**

- One such finding stops all publications: a new Postfix version, the weekly rebuild and a forced run. The workflow has no way around it other than a commit that changes this test. The `repair` job of phase 5 is not affected: it builds nothing new.
- If no fixed version exists, this lasts until there is one. Even a new Postfix that fixes another hole waits.
- A plain `tests/run.sh` of a developer fails as well, without a change in the code, because the vulnerability data is new every day.
- A finding in the Go standard library is not fixed by a weekly rebuild. It needs a newer Go image, by hand.
- Trivy does not report Alpine packages for which no fix exists yet (index, "Facts"), so for them "no finding" does not mean "not vulnerable". A severity that is still `UNKNOWN` does not block.

Texts: `README.md`, section "Tests", says that a critical or high finding fails the suite.

## Verify

```sh
( set -eu
  work=$(mktemp -d)
  trap 'rm -rf "$work"' EXIT
  docker build -q -t nxmail-postfix:test .
  docker build -q --target builder -t nxmail-postfix:tools .
  before=$(docker image inspect -f '{{.Id}}' nxmail-postfix:test)
  NXT_PREBUILT=1 tests/run.sh t01 t25 > "$work/log" 2>&1 || { cat "$work/log"; exit 1; }
  after=$(docker image inspect -f '{{.Id}}' nxmail-postfix:test)
  test -n "$before"
  test "$before" = "$after"
  grep -F "nxmail-postfix:test $before" "$work/log"
  test "$(grep -cE '^== t(01|25) ' "$work/log")" -eq 3
  grep -Fx '0 failed check(s)' "$work/log"
  tests/run.sh t25
); echo "exit $?"
```

Expected: the line with the image id, `0 failed check(s)`, then the output of t25 with the suite building as today, and `exit 0`. Every step needs the one before. The count of three
(t01 twice, t25 once) catches a name that ran nothing. The log is not piped through `tee`, because the exit code would then be the one of `tee`.
Then `tests/run.sh t26`; expected today: `findings: 0`, both new lines `ok`, exit 0. Before merging, one full run with `NXT_PREBUILT=1` (about 48 minutes).

## Show that it can fail

| Break | Expected |
|---|---|
| `docker rmi nxmail-postfix:tools`, then `NXT_PREBUILT=1 tests/run.sh t25` | "No such image", exit 1, nothing started |
| tag another image as `nxmail-postfix:test` (`FROM nxmail-postfix:test` plus one executable), then `NXT_PREBUILT=1 tests/run.sh t25` | `FAIL files equal the reviewed list; extra {…}`, exit 1. This shows that the suite tests the given image and does not build its own |
| the same without `NXT_PREBUILT` | passes, because the suite builds the image again |
| tag as `nxmail-postfix:test` an image whose `/lib/apk/db/installed` names an old OpenSSL with known high findings, then `NXT_PREBUILT=1 tests/run.sh t26` | `FAIL no critical or high finding [...]`, exit 1. It shows the real scan and not only the made-up list. Which version has such a finding is to be looked up then |

The second case also shows what blocks a publication in phase 5: `main()` returns 1 as soon as one check failed (`tests/run.py:1394`).

## Limits

- A wrong test name runs nothing and reports `0 failed check(s)`. The workflow therefore gives no names.
- `NXT_PREBUILT` accepts any image under that name. That it is the right one is checked by the workflow (phase 4), not by the suite.

## Probed while planning

On a copy of the repository with other image names, `NXT_PREBUILT=1 tests/run.sh t01 t22 t25 t26 t28` tested the given image: 43 checks passed, among them
all of t01, t22, t25 and t28 that compare something. Two entries failed in `docker rmi` of derived images (t25, t26): image removal hung on this host, blocked by a locked container
of another session, and I cancelled it. The missing image case ended with exit 1. In that run t26, still without the new check, reported `findings: 0`.
Not run: the full suite in this mode, the breaks except the first, and the changed t26.
