"""Version check, tag decisions and GitHub releases for the release workflow. Python standard library only."""

import argparse
import base64
import datetime
import hashlib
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
# One build: its Docker tag, its GitHub release and that release's git tag. The package version, the day, and a
# number from the second one of a day on.
BUILD_TAG = re.compile(r"(\d+(?:\.\d+)+-r\d+)-(\d{4})(\d{2})(\d{2})(?:-(\d+))?")
HUB_PAGE = "https://hub.docker.com/r/{}/tags"
# The build recipe of a package at the commit it was built from. A package from "community", none today, gets a dead link.
APORTS = "https://gitlab.alpinelinux.org/alpine/aports/-/tree/{}/main/{}"
APORTS_COMMIT = re.compile(r"[0-9a-f]{40}")
DISTFILES = "https://distfiles.alpinelinux.org/distfiles/v{}/"  # Alpine's copies of the upstream archives
# The build sets these: the URL of the repository and the commit it was built from.
SOURCE_LABELS = ("org.opencontainers.image.source", "org.opencontainers.image.revision")
XATTR = "SCHILY.xattr."  # how a tar archive names an extended attribute, such as a file capability
SHOWN_CHANGES = 20  # names in the reason of a weekly release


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
    if len(tags) < count:  # more is no gap: Docker Hub's count lags behind a push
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


def installed_packages(image, execute=run):
    """The package records of the runtime image, each a dict of apk's one letter fields."""
    container = execute("docker", "create", image).decode().strip()
    try:
        archive = execute("docker", "cp", f"{container}:{PACKAGE_DB}", "-")
    finally:
        execute("docker", "rm", container)
    with tarfile.open(fileobj=io.BytesIO(archive)) as tar:
        text = tar.extractfile(tar.next()).read().decode()
    return [dict(line.split(":", 1) for line in r.splitlines() if ":" in line) for r in text.split("\n\n") if r.strip()]


def installed_versions(image, execute=run):
    """The Postfix packages recorded in the runtime image."""
    records = installed_packages(image, execute)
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
    parse(version)  # it goes into the reason, which must stay one line
    if version not in published:
        return f"{version} is not published"
    reference = f"{repository}@{published[version]}"
    execute("docker", "pull", "-q", reference)
    (old, old_settings), (new, new_settings) = image_content(reference, execute), image_content(candidate, execute)
    names = sorted(name for name in old.keys() | new.keys() if old.get(name) != new.get(name))
    if not names and old_settings == new_settings:
        return ""
    more = f" and {len(names) - SHOWN_CHANGES} more" if len(names) > SHOWN_CHANGES else ""
    settings = "same" if old_settings == new_settings else "changed"
    # ascii: the reason stays on one line, whatever a file is called.
    return f"files: {ascii(names[:SHOWN_CHANGES])}{more}, settings: {settings}"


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


def github_tags(repository, version, execute=run):
    """The releases of a repository with their texts, and every tag name in use that starts with this version."""
    def lines(path, query):
        return execute("gh", "api", "--paginate", f"repos/{repository}/{path}", "--jq", query).decode().splitlines()

    try:
        published = {name: body or "" for name, body in map(json.loads, lines("releases", ".[] | [.tag_name, .body] | @json"))}
    except (ValueError, TypeError) as error:
        raise ReleaseError(f"unexpected list of releases from GitHub: {error!r}") from error
    # A git tag without a release counts too: gh would reuse it and ignore the commit.
    refs = lines(f"git/matching-refs/tags/{version}-", ".[].ref")
    return published, {*published, *(r.removeprefix("refs/tags/") for r in refs)}


def build_tag(tags, version, day, taken, digest="", released=()):
    """The permanent tag of a build, and whether it must still be set. A published digest keeps the one it has, or
    takes the name of its release. released: the names of the releases of that digest."""
    parse(version)
    own = [t for t, d in tags.items() if d == digest]
    for names, new in ((own, False), ([t for t in released if t not in tags], True)):
        found = [f for f in map(BUILD_TAG.fullmatch, names) if f and f[1] == version]
        if found:
            return min(found, key=lambda f: tuple(int(n or 0) for n in f.groups()[1:]))[0], new
    return free_tag(version, day, {*tags, *taken}), True


def check_free(tags, tag):
    """Refuses a build tag that is on Docker Hub already: it is never written twice."""
    if not BUILD_TAG.fullmatch(tag):
        raise ReleaseError(f"{tag!r} is not a build tag")
    if tag in tags:
        raise ReleaseError(f"the build tag {tag} is already set")


def free_tag(version, day, taken):
    """The first free name for a build of this version on this day."""
    base = f"{version}-{day:%Y%m%d}"
    tag, number = base, 1
    while tag in taken:
        number += 1
        tag = f"{base}-{number}"
    return tag


def names_image(body, image, digest):
    """Whether a release is the one of this image: it has the whole pull line, not only a part that looks like it."""
    return f"docker pull {image}@{digest}" in body.splitlines()


def recipe(package):
    """A link to the build recipe of a package record, or nothing if the record does not name it."""
    origin, commit = package.get("o", ""), package.get("c", "")
    return f"[{origin}]({APORTS.format(commit, origin)})" if origin and APORTS_COMMIT.fullmatch(commit) else ""


def sources(packages):
    """Where the source code of the packages is, for the release notes."""
    release = next((STABLE_ALPINE.match(p["V"]) for p in packages if p["P"] == "alpine-release"), None)
    archives = f" Alpine keeps copies of those archives at {DISTFILES.format(release[0].rpartition('.')[0])}." if release else ""
    return ("The files of these packages come from Alpine. The last column leads to the recipe a package was built from, at the "
            f"commit of that build: `APKBUILD` names the upstream source archives and holds their checksums, and the patches are beside it.{archives}\n\n")


def release_notes(image, version, tag, digest, source, packages):
    rows = "".join(f"| `{p['P']}` | {p['V']} | {p.get('L', '')} | {recipe(p)} |\n" for p in sorted(packages, key=lambda p: p["P"]))
    return (f"Postfix {version}, linux/amd64.\n\n"
            f"```sh\ndocker pull {image}@{digest}\n```\n\n"
            f"`{tag}` and the digest name this image; the other tags on [Docker Hub]({HUB_PAGE.format(image)}) move with later builds.\n\n"
            + (f"Built from {source}.\n\n" if source else "") +
            f"## Packages in the image\n\n{sources(packages)}| Package | Version | License | Source |\n|---|---|---|---|\n{rows}")


def github_release(repository, image, version, digest, commit, tag, execute=run):
    """Creates the release of a pushed image under its build tag. Returns False if it is there already."""
    named = BUILD_TAG.fullmatch(tag)
    if not named or named[1] != version:
        raise ReleaseError(f"{tag!r} is not a build tag of {version}")
    if not DIGEST.fullmatch(digest):
        raise ReleaseError(f"unexpected image digest {digest!r}")
    published, taken = github_tags(repository, version, execute)
    if names_image(published.get(tag, ""), image, digest):
        return False
    if tag in taken:
        raise ReleaseError(f"{tag} already belongs to another release or git tag")
    others = [found[1] for found in map(BUILD_TAG.fullmatch, published) if found]
    latest = all(parse(other) <= parse(version) for other in others)
    reference = f"{image}@{digest}"
    execute("docker", "pull", "-q", reference)
    # An image built before these labels existed has none; the template prints nothing for a missing one.
    template = " ".join(f'{{{{index .Config.Labels "{label}"}}}}' for label in SOURCE_LABELS)
    labels = execute("docker", "image", "inspect", "-f", template, reference).decode().split()
    source = "{}/commit/{}".format(*labels) if len(labels) == len(SOURCE_LABELS) else ""
    notes = release_notes(image, version, tag, digest, source, installed_packages(reference, execute))
    execute("gh", "release", "create", tag, "--repo", repository, "--target", commit,
            "--title", f"Postfix {version} ({'-'.join(named.groups()[1:4])})", "--notes", notes, f"--latest={'true' if latest else 'false'}")
    return True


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
    for name in ("decide", "verify", "compare", "check-push", "build-tag", "check-free", "github-release"):
        commands.add_parser(name).add_argument("--image", required=True)
    for name in ("decide", "verify", "compare", "build-tag", "github-release"):
        commands.choices[name].add_argument("--version", required=True)
    for option in ("--repository", "--digest", "--commit", "--tag"):
        commands.choices["github-release"].add_argument(option, required=True)
    commands.choices["build-tag"].add_argument("--repository", required=True)
    commands.choices["build-tag"].add_argument("--digest", default="")
    commands.choices["check-free"].add_argument("--tag", required=True)
    commands.choices["decide"].add_argument("--force", action="store_true")
    commands.choices["compare"].add_argument("--candidate", required=True)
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
        elif args.command == "compare":
            published = published_tags(args.image)
            reason = difference(args.image, published, args.version, args.candidate)
            output(changed="true" if reason else "false", compared=published.get(args.version, ""),
                   reason=reason or "the published image has the same content")
        elif args.command == "github-release":
            created = github_release(args.repository, args.image, args.version, args.digest, args.commit, args.tag)
            print(f"created the release {args.tag}" if created else f"{args.digest} already has a release")
        elif args.command == "build-tag":
            today = datetime.datetime.now(datetime.timezone.utc).date()
            releases, taken = github_tags(args.repository, args.version)
            released = [name for name, body in releases.items() if args.digest and names_image(body, args.image, args.digest)]
            tag, new = build_tag(published_tags(args.image), args.version, today, taken, args.digest, released)
            output(build_tag=tag, missing=tag if new else "")
        elif args.command == "check-free":
            check_free(published_tags(args.image), args.tag)
        else:
            check_push(args.image, os.environ.get("DOCKER_LOGIN", ""), os.environ.get("DOCKER_TOKEN", ""))
    except ReleaseError as error:
        print(f"::error::{error}", file=sys.stderr)
        return STATUS_FAILED
    return STATUS_OK


if __name__ == "__main__":
    sys.exit(main())
