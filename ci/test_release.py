"""Unit tests of release.py. No network and no Docker."""

import base64
import contextlib
import datetime
import io
import json
import tarfile
import tempfile
import unittest
import urllib.error
from pathlib import Path
from unittest import mock

import release

OLD, NEW = ("sha256:" + c * 64 for c in "ab")
REPOSITORY = "example/postfix"
V = "3.11.8-r0"
ALL = [V, "3.11.8", "latest"]


def tags(*names, digest=OLD):
    return dict.fromkeys(names, digest)


class Decide(unittest.TestCase):
    def check(self, published, version, action, to_set, force=False, behind=None):
        behind = behind or {}
        result = release.decide(published, version, force, lambda d: behind.get(d, "3.0.0-r0"))
        print(f"  {sorted(published)} + {version} force={force} -> {result}")
        self.assertEqual(result[:2], (action, to_set))
        return result

    def test_nothing_published(self):
        self.check({}, V, "publish", ALL)

    def test_already_published_downloads_nothing(self):
        def never(_):
            self.fail("no image may be read")
        self.assertEqual(release.decide(tags(*ALL), V, False, never)[0], "none")

    def test_forced(self):
        self.check(tags(*ALL), V, "publish", ALL, force=True, behind={OLD: V})

    def test_new_revision(self):
        self.check(tags(*ALL), "3.11.8-r1", "publish", ["3.11.8-r1", "3.11.8", "latest"], behind={OLD: V})

    def test_lower_than_published(self):
        published = tags("3.12.0-r0", "3.12.0", "latest")
        self.assertIn("lower", self.check(published, "3.11.9-r0", "none", [])[2])
        self.check(published, "3.11.9-r0", "publish", ["3.11.9-r0", "3.11.9"], force=True)

    def test_lower_revision_forced(self):
        self.check(tags("3.11.8-r2", "3.11.8", "latest"), "3.11.8-r1", "publish", ["3.11.8-r1"], force=True)

    def test_latest_holds_a_newer_image_than_the_names_say(self):
        behind = {OLD: "3.12.0-r0"}
        self.check(tags("latest"), "3.11.9-r0", "none", [], behind=behind)
        self.check(tags("latest"), "3.11.9-r0", "publish", ["3.11.9-r0", "3.11.9"], force=True, behind=behind)

    def test_repair(self):
        published = {V: NEW, "3.11.8": OLD, "latest": OLD}
        self.check(published, V, "repair", ["3.11.8", "latest"], behind={OLD: "3.11.7-r0", NEW: V})
        self.check({V: NEW, "3.11.8": NEW}, V, "repair", ["latest"], behind={NEW: V})

    def test_repair_source_holds_another_version(self):
        with self.assertRaises(release.ReleaseError):
            release.decide({V: NEW}, V, False, lambda _: "3.11.7-r0")

    def test_numeric_order(self):
        self.check(tags("3.11.8-r9"), "3.11.8-r10", "publish", ["3.11.8-r10", "3.11.8", "latest"])
        self.check(tags("3.11.9-r0"), "3.11.10-r0", "publish", ["3.11.10-r0", "3.11.10", "latest"])

    def test_malformed_versions(self):
        for version in ("3.12_pre1-r0", "3.11.8", "3-r0", "latest"):
            with self.assertRaises(release.ReleaseError):
                release.decide({}, version, False, None)


class Published(unittest.TestCase):
    def pages(self, *pages):
        answers = list(pages)
        return release.published_tags(REPOSITORY, lambda _: answers.pop(0))

    def test_two_pages(self):
        first = {"results": [{"name": "a", "digest": OLD}], "next": "page2", "count": 2}
        second = {"results": [{"name": "b", "digest": NEW}], "next": None, "count": 2}
        self.assertEqual(self.pages(first, second), {"a": OLD, "b": NEW})

    def test_incomplete_list(self):
        with self.assertRaisesRegex(release.ReleaseError, "incomplete"):
            self.pages({"results": [], "next": None, "count": 1})

    def test_tag_without_digest(self):
        for digest in (None, "", 1, "sha256:", "sha256:" + "a" * 63, "sha256:" + "G" * 64):
            with self.assertRaisesRegex(release.ReleaseError, "digest"):
                self.pages({"results": [{"name": V, "digest": digest}], "next": None, "count": 1})

    def test_unexpected_answers(self):
        for page in ({}, [], {"results": [{}], "next": None, "count": 1}):
            with self.assertRaises(release.ReleaseError):
                self.pages(page)


class Fetch(unittest.TestCase):
    def attempts(self, error=None, body=None):
        effect = error if error else lambda *a, **k: io.BytesIO(body)
        with mock.patch("urllib.request.urlopen", side_effect=effect) as urlopen, mock.patch("time.sleep"):
            with self.assertRaises(release.ReleaseError) as caught:
                release.fetch("https://example.invalid/x")
        print(f"  {caught.exception} after {urlopen.call_count}")
        return urlopen.call_count

    def http(self, code):
        return urllib.error.HTTPError("u", code, "m", {}, None)

    def test_errors(self):
        for code in (404, 401):
            self.assertEqual(self.attempts(self.http(code)), 1)
        for error in (self.http(429), self.http(503), TimeoutError("slow")):
            self.assertEqual(self.attempts(error), release.HTTP_ATTEMPTS)
        self.assertEqual(self.attempts(body=b"<html>"), release.HTTP_ATTEMPTS)

    def test_answer(self):
        with mock.patch("urllib.request.urlopen", return_value=io.BytesIO(b'{"a": 1}')):
            self.assertEqual(release.fetch("https://example.invalid/x"), {"a": 1})


class Alpine(unittest.TestCase):
    def ask(self, output):
        def execute(*args):
            return {"pull": b"", "image": b"alpine@sha256:abc\n", "run": output}[args[1]]
        return release.alpine_version(execute=execute)

    def test_stable(self):
        found = json.dumps([{"name": "postfix", "version": V}]).encode()
        self.assertEqual(self.ask(b"3.25.1\n" + found), ("alpine@sha256:abc", V, "3.25.1"))

    def test_refused(self):
        for output in (b"3.25.0_alpha20261128\n[]", b"3.25.1\n[]", b"3.25.1\n", b""):
            with self.assertRaises(release.ReleaseError):
                self.ask(output)


def database(**packages):
    text = "".join(f"C:x\nP:{name}\nV:{version}\n\n" for name, version in packages.items()).encode()
    data = io.BytesIO()
    with tarfile.open(fileobj=data, mode="w") as tar:
        info = tarfile.TarInfo("installed")
        info.size = len(text)
        tar.addfile(info, io.BytesIO(text))
    return data.getvalue()


class Verify(unittest.TestCase):
    def execute(self, archive):
        self.calls = []

        def execute(*args):
            self.calls.append(args[1])
            if args[1] == "cp" and archive is None:
                raise release.ReleaseError("no such file")
            return {"create": b"c1\n", "cp": archive, "rm": b"", "pull": b""}[args[1]]
        return execute

    def all_packages(self, **changes):
        return {**dict.fromkeys(release.PACKAGES, V), **changes}

    def test_equal(self):
        archive = database(**self.all_packages(musl="1-r0"))
        self.assertEqual(set(release.verify("i", V, self.execute(archive))), release.PACKAGES)

    def test_missing_plug_in(self):
        for missing in release.PACKAGES:
            packages = self.all_packages()
            del packages[missing]
            with self.assertRaises(release.ReleaseError):
                release.verify("i", V, self.execute(database(**packages)))

    def test_differs(self):
        for packages in (self.all_packages(postfix="3.11.7-r0"), self.all_packages(**{"postfix-pcre": "3.11.7-r0"}), {"musl": V}):
            with self.assertRaises(release.ReleaseError):
                release.verify("i", V, self.execute(database(**packages)))

    def test_no_database_removes_the_container(self):
        with self.assertRaises(release.ReleaseError):
            release.verify("i", V, self.execute(None))
        self.assertEqual(self.calls[-1], "rm")

    def test_published_version(self):
        self.assertEqual(release.published_version(REPOSITORY, OLD, self.execute(database(postfix=V))), V)
        with self.assertRaises(release.ReleaseError):
            release.published_version(REPOSITORY, OLD, self.execute(database(musl=V)))


DAY = datetime.date(2026, 12, 27)
TAG = f"{V}-20261227"
COMMIT = "c" * 40
REPO_URL, REVISION = "https://github.com/build/repository", "d" * 40
SOURCE = f"{REPO_URL}/commit/{REVISION}"
PULL = f"docker pull {REPOSITORY}@{NEW}"


class GitHubRelease(unittest.TestCase):
    def create(self, releases=(), refs=(), version=V, digest=NEW, listing=None, labels=f"{REPO_URL} {REVISION}"):
        """Runs github_release against stand-ins for gh and docker. Returns the tag and the create call."""
        text = b"P:postfix\nV:3.11.8-r0\nL:IPL-1.0 EPL-2.0\n\nP:musl\nV:1.2.6-r7\nL:MIT\n\n"
        archive = io.BytesIO()
        with tarfile.open(fileobj=archive, mode="w") as tar:
            info = tarfile.TarInfo("installed")
            info.size = len(text)
            tar.addfile(info, io.BytesIO(text))
        self.calls = []

        def execute(*args):
            self.calls.append(args)
            if args[:2] == ("gh", "api"):
                if args[3].endswith("/releases"):
                    return listing if listing is not None else "".join(json.dumps(r) + "\n" for r in releases).encode()
                return "".join(f"refs/tags/{r}\n" for r in refs).encode()
            return {"create": b"c1\n", "cp": archive.getvalue(), "image": f"{labels}\n".encode()}.get(args[1], b"")

        tag = release.github_release("o/r", REPOSITORY, version, digest, COMMIT, DAY, execute)
        created = [c for c in self.calls if c[:3] == ("gh", "release", "create")]
        print(f"  releases={[r[0] for r in releases]} refs={list(refs)} {version} -> {tag}")
        self.assertEqual(len(created), 0 if tag is None else 1)
        return tag, dict(zip(created[0][4::2], created[0][5::2])) if created else {}, created

    def test_first_release(self):
        tag, options, created = self.create()
        self.assertEqual(tag, TAG)
        self.assertEqual(options["--repo"], "o/r")
        self.assertEqual(options["--target"], COMMIT)
        self.assertEqual(options["--title"], f"Postfix {V} (2026-12-27)")
        self.assertEqual(created[0][-1], "--latest=true")
        notes = options["--notes"]
        for part in (PULL, f"Built from {SOURCE}.", "hub.docker.com/r/example/postfix/tags", "| `musl` | 1.2.6-r7 | MIT |"):
            self.assertIn(part, notes)
        self.assertLess(notes.index("| `musl`"), notes.index("| `postfix`"))
        self.assertIn(("docker", "pull", "-q", f"{REPOSITORY}@{NEW}"), self.calls)

    def test_the_source_is_the_one_in_the_image(self):
        notes = self.create()[1]["--notes"]
        self.assertNotIn(COMMIT, notes)
        for labels in (" ", f"{REPO_URL} ", f" {REVISION}"):
            self.assertNotIn("Built from", self.create(labels=labels)[1]["--notes"])

    def test_a_digest_gets_one_release(self):
        self.assertIsNone(self.create(releases=[(TAG, f"x\n{PULL}\n")])[0])
        self.assertEqual(self.create(releases=[(TAG, f"docker pull {REPOSITORY}@{OLD}")])[0], f"{TAG}-2")

    def test_taken_tags_are_skipped(self):
        self.assertEqual(self.create(releases=[(TAG, None)], refs=[f"{TAG}-2"])[0], f"{TAG}-3")
        self.assertEqual(self.create(refs=[TAG])[0], f"{TAG}-2")

    def test_latest_is_never_a_lower_version(self):
        newer = [("3.11.10-r0-20261201", ""), ("not-a-release-tag", "")]
        self.assertEqual(self.create(releases=newer)[2][0][-1], "--latest=false")
        older = [("3.11.7-r3-20261201-2", ""), ("v9", "")]
        self.assertEqual(self.create(releases=older)[2][0][-1], "--latest=true")

    def test_refused(self):
        for changes in ({"version": "3.11"}, {"digest": ""}, {"digest": "sha256:abc"},
                        {"listing": b"not json\n"}, {"listing": b'["one"]\n'}):
            with self.assertRaises(release.ReleaseError):
                self.create(**changes)
            self.assertNotIn(("gh", "release"), [c[:2] for c in self.calls])


def archive_of(members):
    """A tar archive as docker export writes it. members: name -> TarInfo changes and the content."""
    data = io.BytesIO()
    with tarfile.open(fileobj=data, mode="w", format=tarfile.PAX_FORMAT) as tar:
        for name, changes in members.items():
            info = tarfile.TarInfo(name)
            content = changes.get("content", b"")
            for field, value in changes.items():
                if field != "content":
                    setattr(info, field, value)
            info.size = len(content) if info.isreg() else 0
            tar.addfile(info, io.BytesIO(content) if info.size else None)
    return data.getvalue()


class Compare(unittest.TestCase):
    FILES = {"bin/a": {"content": b"one", "mode": 0o755}, "link": {"type": tarfile.SYMTYPE, "linkname": "bin/a"},
             "dev/x": {"type": tarfile.CHRTYPE, "devmajor": 1, "devminor": 3}, "empty": {"type": tarfile.DIRTYPE}}
    SETTINGS = {"Entrypoint": ["/init"], "Labels": {"revision": "one"}}
    CANDIDATE = "candidate:1"

    def execute(self, files=None, settings=None):
        """A stand-in for docker: the published image holds FILES and SETTINGS, the candidate what is given."""
        files = self.FILES if files is None else files
        settings = self.SETTINGS if settings is None else settings
        self.calls = []

        def run(*args):
            self.calls.append(args)
            candidate = args[-1] == self.CANDIDATE
            if args[1] == "create":
                return b"new\n" if candidate else b"old\n"
            if args[1] == "export":
                return archive_of(files if args[2] == "new" else self.FILES)
            if args[1] == "image":
                return json.dumps(settings if candidate else self.SETTINGS).encode()
            return b""
        return run

    def reason(self, files=None, settings=None, version=V):
        execute = self.execute(files, settings)
        reason = release.difference(REPOSITORY, tags(V), version, self.CANDIDATE, execute)
        print(f"  -> {reason!r}")
        done = [c[1] for c in self.calls]
        self.assertEqual(done.count("create"), done.count("rm"))
        return reason

    def changed(self, name, **changes):
        return {**self.FILES, name: {**self.FILES[name], **changes}}

    def test_same(self):
        files = {name: {**member, "mtime": 12345} for name, member in self.FILES.items()}
        self.assertEqual(self.reason(files, {**self.SETTINGS, "Labels": {"revision": "two"}}), "")

    def test_every_difference_counts(self):
        cases = [("bin/a", self.changed("bin/a", content=b"two")),
                 ("bin/a", self.changed("bin/a", mode=0o700)),
                 ("bin/a", self.changed("bin/a", uid=7)),
                 ("bin/a", self.changed("bin/a", gid=7)),
                 ("bin/a", self.changed("bin/a", type=tarfile.SYMTYPE, linkname="b")),
                 ("link", self.changed("link", linkname="bin/b")),
                 ("empty", self.changed("empty", type=tarfile.FIFOTYPE)),
                 ("dev/x", self.changed("dev/x", devmajor=2)),
                 ("dev/x", self.changed("dev/x", devminor=5)),
                 ("bin/a", self.changed("bin/a", pax_headers={"SCHILY.xattr.security.capability": "c"})),
                 ("link", {name: member for name, member in self.FILES.items() if name != "link"}),
                 ("new", {**self.FILES, "new": {}})]
        for name, files in cases:
            self.assertEqual(self.reason(files), f"files: ['{name}'], settings: same")

    def test_settings(self):
        self.assertEqual(self.reason(settings={**self.SETTINGS, "StopSignal": "SIGINT"}), "files: [], settings: changed")

    def test_the_reason_is_one_line(self):
        reason = self.reason({**self.FILES, "x\nchanged=false": {}})
        self.assertNotIn("\n", reason)
        self.assertIn(r"x\nchanged=false", reason)

    def test_long_lists_are_cut(self):
        reason = self.reason({**self.FILES, **{f"f{n:02}": {} for n in range(25)}})
        self.assertEqual(reason.count("'f"), release.SHOWN_CHANGES)
        self.assertIn(" and 5 more, settings: same", reason)

    def test_version_not_published_reads_no_image(self):
        self.assertEqual(self.reason(version="3.11.9-r0"), "3.11.9-r0 is not published")
        self.assertEqual(self.calls, [])

    def test_unexpected_version_reads_no_image(self):
        with self.assertRaises(release.ReleaseError):
            self.reason(version="3.11.8-r0\nchanged=false")
        self.assertEqual(self.calls, [])

    def test_unexpected_settings(self):
        for settings in (["no"], "no", 7):
            with self.assertRaises(release.ReleaseError):
                release.image_content(self.CANDIDATE, self.execute(settings=settings))
            self.assertIn("rm", [c[1] for c in self.calls])

    def test_a_failed_export_removes_the_container(self):
        def execute(*args):
            self.calls.append(args)
            if args[1] == "export":
                raise release.ReleaseError("no")
            return b"c1\n"
        self.calls = []
        with self.assertRaises(release.ReleaseError):
            release.image_content(self.CANDIDATE, execute)
        self.assertEqual(self.calls[-1][1], "rm")


class CheckPush(unittest.TestCase):
    def answer(self, actions):
        claims = json.dumps({"access": [{"name": REPOSITORY, "actions": actions}]}).encode()
        return {"token": "h." + base64.urlsafe_b64encode(claims).decode().rstrip("=") + ".s"}

    def test_push_allowed(self):
        release.check_push(REPOSITORY, "u", "t", lambda *_: self.answer(["pull", "push"]))

    def test_refused(self):
        for answer in (self.answer(["pull"]), {}, {"token": "x"}):
            with self.assertRaises(release.ReleaseError):
                release.check_push(REPOSITORY, "u", "t", lambda *_: answer)


class Command(unittest.TestCase):
    def main(self, result):
        with tempfile.TemporaryDirectory() as folder:
            out = Path(folder) / "out"
            argv = ["release.py", "alpine"]
            with mock.patch("sys.argv", argv), mock.patch.dict("os.environ", GITHUB_OUTPUT=str(out)), \
                    mock.patch.object(release, "alpine_version", side_effect=result), \
                    contextlib.redirect_stderr(io.StringIO()):
                code = release.main()
            return code, out.read_text() if out.exists() else ""

    def test_output(self):
        code, written = self.main([("a@sha256:1", V, "3.25.1")])
        self.assertEqual(code, 0)
        self.assertIn(f"version={V}\n", written)

    def test_error_writes_nothing(self):
        self.assertEqual(self.main(release.ReleaseError("no")), (1, ""))

    def compare(self, result):
        argv = ["release.py", "compare", "--image", REPOSITORY, "--version", V, "--candidate", "c"]
        with tempfile.TemporaryDirectory() as folder:
            out = Path(folder) / "out"
            with mock.patch("sys.argv", argv), mock.patch.dict("os.environ", GITHUB_OUTPUT=str(out)), \
                    mock.patch.object(release, "published_tags", return_value=tags(V)), \
                    mock.patch.object(release, "difference", side_effect=result), \
                    contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()):
                code = release.main()
            return code, out.read_text() if out.exists() else ""

    def test_compare_command(self):
        self.assertEqual(self.compare([""]), (0, f"changed=false\ncompared={OLD}\nreason=the published image has the same content\n"))
        self.assertEqual(self.compare(["why"]), (0, f"changed=true\ncompared={OLD}\nreason=why\n"))
        self.assertEqual(self.compare(release.ReleaseError("no")), (1, ""))

    def test_github_release_command(self):
        argv = ["release.py", "github-release", "--image", REPOSITORY, "--version", V, "--repository", "o/r",
                "--digest", NEW, "--commit", COMMIT]
        for result, said in ((TAG, f"created the release {TAG}"), (None, "already has a release")):
            with mock.patch("sys.argv", argv), mock.patch.object(release, "github_release", return_value=result) as create, \
                    contextlib.redirect_stdout(io.StringIO()) as out:
                self.assertEqual(release.main(), 0)
            self.assertIn(said, out.getvalue())
            self.assertEqual(create.call_args.args[:5], ("o/r", REPOSITORY, V, NEW, COMMIT))

    def test_run(self):
        self.assertEqual(release.run("true"), b"")
        with self.assertRaises(release.ReleaseError):
            release.run("false")
        with self.assertRaises(release.ReleaseError):
            release.run("/no/such/program")
        with mock.patch("subprocess.run", side_effect=release.subprocess.TimeoutExpired("docker", 600)):
            with self.assertRaises(release.ReleaseError):
                release.run("docker", "pull")


if __name__ == "__main__":
    unittest.main(verbosity=2)
