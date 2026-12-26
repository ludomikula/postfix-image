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
# The packages the Dockerfile installs and assemble.sh records. All must be in the image.
PACKAGES = frozenset({PACKAGE, *(f"{PACKAGE}-{p}" for p in ("ldap", "mysql", "pcre", "pgsql", "sqlite"))})
DIGEST = re.compile(r"sha256:[0-9a-f]{64}")
LATEST = "latest"
NONE, PUBLISH, REPAIR = "none", "publish", "repair"
VERSION = re.compile(r"(\d+(?:\.\d+)+)-r(\d+)")
STABLE_ALPINE = re.compile(r"\d+\.\d+\.\d+")
PACKAGE_DB = "/lib/apk/db/installed"


class ReleaseError(Exception):
    """A reason to stop. Nothing may be published after it."""


def run(*args):
    try:
        done = subprocess.run(args, capture_output=True, timeout=600)
    except (OSError, subprocess.TimeoutExpired) as error:
        raise ReleaseError(f"{' '.join(args[:3])}: {error}") from error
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
    invalid = sorted(n for n, d in tags.items() if not isinstance(d, str) or not DIGEST.fullmatch(d))
    if invalid:
        raise ReleaseError(f"tags without a valid digest: {invalid}")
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
    if set(found) != PACKAGES or set(found.values()) != {version}:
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
