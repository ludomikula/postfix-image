# Release workflow, phase 3: version check and tag decisions

[Index](release-workflow-plan.md). Adds `ci/release.py` and `ci/test_release.py`. No workflow; everything can be run by hand.

Python, standard library only, because the tests already need Python on the machine. `ci/` is not in the image: `.dockerignore` lists what is allowed.

## Commands

| Command | Does | Fails when |
|---|---|---|
| `alpine` | pulls `alpine:latest`, prints its digest, release and the postfix version it offers | no network, not a stable release (`3.25.0_alpha…` is edge), no package, another version form |
| `decide --image R --version V [--force]` | reads all tags of `R` from Docker Hub, prints `action` (`none`, `publish` or `repair`), `tags`, `digest` of the published version, `reason`. Before a tag would move it pulls the image behind that tag and reads its postfix version | any answer that is not complete and valid; an image without a readable postfix version |
| `verify --image I --version V` | reads the package list inside image `I` | a postfix package is missing or has another version |
| `check-push --image R` | asks Docker for a push token, with `DOCKER_LOGIN` and `DOCKER_TOKEN` from the environment; pushes nothing | wrong login, or a token that may only read |

Results go to standard output and, in a workflow, to `GITHUB_OUTPUT`. Every failure is a `ReleaseError`, printed as `::error::…`, exit code 1.

## Decisions

`3.11.8-r0` is compared as numbers, `((3, 11, 8), 0)`: 3.11.10 is higher than 3.11.9, and r10 higher than r9. `apk version -t` gives the same order [probe]. Any other form, for
example `3.12_pre1-r0`, is an error, because its order and its short tag would be a guess.

| Published | Alpine offers | `force` | Action | Tags |
|---|---|---|---|---|
| nothing | 3.11.8-r0 | no | publish | `3.11.8-r0 3.11.8 latest` |
| 3.11.8-r0, all three tags on the same image | 3.11.8-r0 | no | **none** | |
| the same | 3.11.8-r0 | yes | publish | all three |
| 3.11.8-r0 | 3.11.8-r1 | no | publish | `3.11.8-r1 3.11.8 latest` |
| 3.12.0-r0 | 3.11.9-r0 | no | **none**, "lower than the newest" | |
| 3.12.0-r0 | 3.11.9-r0 | yes | publish | `3.11.9-r0 3.11.9`, never `latest` |
| 3.11.8-r2 | 3.11.8-r1 | yes | publish | `3.11.8-r1` only |
| only `latest`, which holds 3.12.0-r0 | 3.11.9-r0 | no / yes | none / publish | - / `3.11.9-r0 3.11.9` |
| 3.11.8-r0, but `latest` or `3.11.8` shows another image that is not newer | 3.11.8-r0 | no | **repair** | the tags that differ |

**Tags never move down.** Two conditions must both hold before `latest` or the short tag moves: no published version tag is higher, and the postfix package *inside* the image behind that tag
is not higher. The names alone are not enough: a version tag can be deleted or wrong. This assumes that nobody else writes to the repository between the check and the push (index, "one writer").

**Repair, not rebuild.** Three tags cannot be set in one step. If a push stops after the first, "the tag exists" alone would end every later run and `latest` would stay behind for good.
The version tag then already holds a tested image, so the other tags are pointed at its digest. A rebuild would replace the exact version tag with a different image,
which only `force` may do. Before a repair the version inside that image is compared with its tag. **Only the version that Alpine offers at that moment is repaired.** If Alpine moves on first,
the new version is published and sets `latest`, and the short tag of the old version stays where it was (decision 8 of the index).

**`force` is not only used by hand:** the weekly run sets it (decision 1). So the rows with `force` "yes" apply every week. That includes the unusual case that Alpine offers a lower version than
the newest published one: it is then built and gets its version tags, but never `latest`.

## Docker Hub answers

`GET https://hub.docker.com/v2/namespaces/ludomikula/repositories/postfix/tags`, no login needed. Seen on 2026-12-26:

| Case | Answer |
|---|---|
| repository without tags (ours today) | 200, `count: 0` |
| repository missing **or private** | 404 "object not found" |
| tag missing, on the single-tag address | also 404, only the text differs |
| rate limit | 180 requests a minute for each address (`x-ratelimit-limit`) |

So a 404 must never be read as "not published yet". The script reads the tag list instead of asking for one tag: a missing tag is then a complete
list without it, and 404 is always an error. The list also gives the newest version and the digests. It must hold as many tags as `count` says, otherwise the run stops. 429 and 5xx answers,
time-outs and answers that are not JSON are tried four times, 15 seconds apart, then stop the run.
The registry's own list (`registry-1.docker.io/v2/…/tags/list`) was not chosen: it answers 404 for our existing, empty repository.

`apk query` ends with 0 even when no index could be loaded, `apk update` with 2 [probe]. That is why the script runs both, joined by `&&`, and refuses an empty result.

## `ci/release.py`

```python
"""Version check and tag decisions for the release workflow. Python standard library only."""

import argparse
import base64
import io
import json
import os
import re
import subprocess
import sys
import tarfile
import time
import urllib.error
import urllib.parse
import urllib.request

STATUS_OK, STATUS_FAILED = 0, 1
HTTP_NOT_FOUND = 404
HTTP_RETRY = {429, 500, 502, 503, 504}
HTTP_TIMEOUT, HTTP_ATTEMPTS, HTTP_PAUSE = 20, 4, 15  # seconds, tries, seconds
HUB_TAGS = "https://hub.docker.com/v2/namespaces/{}/repositories/{}/tags?page_size=100"
HUB_TOKEN = "https://auth.docker.io/token?service=registry.docker.io&scope=repository:{}:pull,push"
ALPINE = "alpine:latest"
PACKAGE = "postfix"
LATEST = "latest"
NONE, PUBLISH, REPAIR = "none", "publish", "repair"
VERSION = re.compile(r"(\d+(?:\.\d+)+)-r(\d+)")
STABLE_ALPINE = re.compile(r"\d+\.\d+\.\d+")
PACKAGE_DB = "/lib/apk/db/installed"


class ReleaseError(Exception):
    """A reason to stop. Nothing may be published after it."""


def run(*args):
    done = subprocess.run(args, capture_output=True, timeout=600)
    if done.returncode != STATUS_OK:
        raise ReleaseError(f"{' '.join(args[:3])}: exit {done.returncode}: {done.stderr.decode(errors='replace').strip()}")
    return done.stdout


def parse(version):
    """3.11.8-r0 as ((3, 11, 8), 0)."""
    found = VERSION.fullmatch(version)
    if not found:
        raise ReleaseError(f"unexpected package version {version!r}")
    return tuple(int(n) for n in found[1].split(".")), int(found[2])


def fetch(url, headers=None):
    """GET that retries temporary errors and raises on every other answer than 200."""
    for attempt in range(1, HTTP_ATTEMPTS + 1):
        try:
            with urllib.request.urlopen(urllib.request.Request(url, headers=headers or {}), timeout=HTTP_TIMEOUT) as answer:
                return json.load(answer)
        except urllib.error.HTTPError as error:
            if error.code == HTTP_NOT_FOUND:
                raise ReleaseError(f"{url}: 404, the repository is missing or private") from error
            if error.code not in HTTP_RETRY or attempt == HTTP_ATTEMPTS:
                raise ReleaseError(f"{url}: HTTP {error.code}") from error
        except (OSError, ValueError) as error:  # no connection, timeout, not JSON
            if attempt == HTTP_ATTEMPTS:
                raise ReleaseError(f"{url}: {error}") from error
        time.sleep(HTTP_PAUSE)


def published_tags(repository, get=fetch):
    """Every tag of a Docker Hub repository with its digest."""
    url, tags = HUB_TAGS.format(*repository.split("/")), {}
    while url:
        page = get(url)
        try:
            tags.update({t["name"]: t["digest"] for t in page["results"]})
            url, count = page["next"], page["count"]
        except (KeyError, TypeError) as error:
            raise ReleaseError(f"unexpected answer from Docker Hub: {error!r}") from error
    if len(tags) != count:
        raise ReleaseError(f"incomplete tag list: {len(tags)} of {count}")
    return tags


def decide(tags, version, force, version_behind):
    """Returns (action, tags to set, reason). version_behind(digest) reads the version inside a published image."""
    current = parse(version)
    published = [parse(t) for t in tags if VERSION.fullmatch(t)]
    short = version.rsplit("-r", 1)[0]
    rivals = {short: [p for p in published if p[0] == current[0]], LATEST: published}
    aliases = [a for a, others in rivals.items() if all(p <= current for p in others)]
    if not force and version in tags and all(tags.get(a) == tags[version] for a in aliases):
        return NONE, [], "already published"
    # A tag name can be wrong or missing, so the image an alias shows now decides too.
    aliases = [a for a in aliases if a not in tags or parse(version_behind(tags[a])) <= current]
    if force:
        return PUBLISH, [version, *aliases], "forced"
    if version not in tags:
        if LATEST not in aliases:
            return NONE, [], f"{version} is lower than the newest published version"
        return PUBLISH, [version, *aliases], "new version"
    behind = [a for a in aliases if tags.get(a) != tags[version]]
    if not behind:
        return NONE, [], "already published"
    if version_behind(tags[version]) != version:
        raise ReleaseError(f"the published tag {version} holds another version")
    return REPAIR, behind, "an earlier run did not set every tag"


def alpine_version(image=ALPINE, execute=run):
    """The digest reference of the stable Alpine image and its postfix version."""
    execute("docker", "pull", "-q", image)
    reference = execute("docker", "image", "inspect", "-f", "{{index .RepoDigests 0}}", image).decode().strip()
    # apk query ends with 0 even without an index, apk update does not.
    script = f"cat /etc/alpine-release && apk update -q && apk query --format json --match name --fields name,version {PACKAGE}"
    release, _, found = execute("docker", "run", "--rm", reference, "sh", "-c", script).decode().partition("\n")
    if not STABLE_ALPINE.fullmatch(release):
        raise ReleaseError(f"{image} is not a stable release: {release!r}")
    try:
        versions = [p["version"] for p in json.loads(found)]
    except (ValueError, KeyError, TypeError) as error:
        raise ReleaseError(f"unexpected answer from apk: {found!r}") from error
    if not versions:
        raise ReleaseError(f"Alpine {release} offers no {PACKAGE}")
    return reference, max(versions, key=parse), release


def installed_versions(image, execute=run):
    """The Postfix packages recorded in the runtime image."""
    container = execute("docker", "create", image).decode().strip()
    try:
        archive = execute("docker", "cp", f"{container}:{PACKAGE_DB}", "-")
    finally:
        execute("docker", "rm", container)
    with tarfile.open(fileobj=io.BytesIO(archive)) as tar:
        text = tar.extractfile(tar.next()).read().decode()
    records = [dict(line.split(":", 1) for line in r.splitlines() if ":" in line) for r in text.split("\n\n") if r.strip()]
    return {r["P"]: r["V"] for r in records if r["P"] == PACKAGE or r["P"].startswith(PACKAGE + "-")}


def verify(image, version, execute=run):
    found = installed_versions(image, execute)
    if PACKAGE not in found or set(found.values()) != {version}:
        raise ReleaseError(f"{image} holds {found}, expected {version}")
    return found


def published_version(repository, digest, execute=run):
    """The Postfix version inside a published image."""
    reference = f"{repository}@{digest}"
    execute("docker", "pull", "-q", reference)
    found = installed_versions(reference, execute)
    if PACKAGE not in found:
        raise ReleaseError(f"{reference} holds no {PACKAGE} package")
    return found[PACKAGE]


def check_push(repository, login, token, get=fetch):
    """Asks for a push token without pushing. Docker Hub leaves out what the login may not do."""
    basic = base64.b64encode(f"{login}:{token}".encode()).decode()
    answer = get(HUB_TOKEN.format(urllib.parse.quote(repository)), {"Authorization": f"Basic {basic}"})
    try:
        claims = answer["token"].split(".")[1]
        access = json.loads(base64.urlsafe_b64decode(claims + "=" * (-len(claims) % 4)))["access"]
        allowed = any(a["name"] == repository and "push" in a["actions"] for a in access)
    except (KeyError, IndexError, TypeError, ValueError) as error:
        raise ReleaseError(f"unexpected answer to the token request: {error!r}") from error
    if not allowed:
        raise ReleaseError(f"the login may not push to {repository}")


def output(**values):
    lines = "".join(f"{k}={v}\n" for k, v in values.items())
    print(lines, end="")
    if "GITHUB_OUTPUT" in os.environ:
        with open(os.environ["GITHUB_OUTPUT"], "a") as file:
            file.write(lines)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    commands.add_parser("alpine")
    for name in ("decide", "verify", "check-push"):
        commands.add_parser(name).add_argument("--image", required=True)
    for name in ("decide", "verify"):
        commands.choices[name].add_argument("--version", required=True)
    commands.choices["decide"].add_argument("--force", action="store_true")
    args = parser.parse_args()
    try:
        if args.command == "alpine":
            reference, version, release = alpine_version()
            output(alpine_image=reference, version=version, alpine_release=release)
        elif args.command == "decide":
            published = published_tags(args.image)
            action, tags, reason = decide(published, args.version, args.force, lambda d: published_version(args.image, d))
            output(action=action, tags=" ".join(tags), digest=published.get(args.version, ""), reason=reason)
        elif args.command == "verify":
            print(verify(args.image, args.version))
        else:
            check_push(args.image, os.environ.get("DOCKER_LOGIN", ""), os.environ.get("DOCKER_TOKEN", ""))
    except ReleaseError as error:
        print(f"::error::{error}", file=sys.stderr)
        return STATUS_FAILED
    return STATUS_OK


if __name__ == "__main__":
    sys.exit(main())
```

## Tests: `ci/test_release.py`

`unittest`, no network and no Docker: `get` and `execute` are replaced, `urlopen` and `sleep` are patched. It prints each decision.

| Class | Cases |
|---|---|
| `Decide` | the decision table; numeric order (r9/r10, 3.11.9/3.11.10); a version tag whose image is newer than its name; the repair source holds another version; "already published" downloads nothing; four malformed versions |
| `Published` | two pages joined; fewer tags than `count`; answers without the expected fields |
| `Fetch` | 404 and 401 tried once, 429, 503 and a time-out four times, an HTML page; all end as an error |
| `Alpine` | stable release; edge, empty package list, no output |
| `Verify` | all packages equal; postfix differs; one plug-in package differs; no database; the container is removed; `published_version` with and without a postfix package |
| `CheckPush` | pull and push; pull only; answers without a readable token |
| `Command` | `run` with a failing program; `main` writes `GITHUB_OUTPUT`, and writes nothing and returns 1 after an error |

`CLAUDE.md`: the command `python3 ci/test_release.py`, and `ci/` in the architecture section.

## Verify

```sh
python3 ci/test_release.py &&
python3 ci/release.py alpine &&
python3 ci/release.py decide --image ludomikula/postfix --version 3.11.8-r0 &&
python3 ci/release.py verify --image nxmail-postfix:test --version 3.11.8-r0; echo "exit $?"
```

The first is an offline test. `alpine` and `verify` need Docker, `alpine` and `decide` the network; none changes anything on Docker Hub.

Expected today: `OK`; `version=3.11.8-r0` and `alpine_release=3.25.1`; `action=publish` with the three tags; the six postfix packages.

## Show that it can fail

| Command or change | Seen while planning |
|---|---|
| `decide --image ludomikula/no-such-repo --version 3.11.8-r0` | "404, the repository is missing or private", exit 1 |
| `verify --image nxmail-postfix:test --version 3.11.8-r1` | "holds {'postfix': '3.11.8-r0', …}, expected 3.11.8-r1", exit 1 |
| `verify` on an image built with `ALPINE_IMAGE=alpine:3.23` | "holds {'postfix': '3.10.15-r0', …}", exit 1 |
| `check-push --image ludomikula/postfix` without a login | "HTTP 401", exit 1 |
| 404 returned as an empty list; higher version tags ignored; the version behind a tag ignored; the repair source not checked; an unfinished push ignored; `count` not compared; versions compared as text; `verify` always true; edge accepted | each of these nine changes to the script made the unit tests fail; restored, they pass |

## Limits

- `verify` trusts the package list in the image. `assemble.sh` writes it from the packages whose files were copied, so it covers the postfix files, not a file
  that somebody adds by hand; test t25 covers those.
- `check-push` shows what Docker's token service grants. The positive case needs the real token and is UNVERIFIED until phase 5.
- `published_version` was tested with stand-ins only: `ludomikula/postfix` has no image yet.
- Tags that do not look like a version (`dev`, `test`) are ignored.
