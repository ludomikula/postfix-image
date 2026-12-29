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

    def test_count_that_lags_behind_a_push(self):
        page = {"results": [{"name": "a", "digest": OLD}, {"name": "b", "digest": NEW}], "next": None, "count": 1}
        self.assertEqual(self.pages(page), {"a": OLD, "b": NEW})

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
APORTS = "https://gitlab.alpinelinux.org/alpine/aports/-/tree"
RECIPE = "50ad5d792191f346db948d0ca6614c561e3d3b4b"
RECORDS = ("P:postfix\nV:3.11.8-r0\nL:IPL-1.0 EPL-2.0\n\nP:musl\nV:1.2.6-r7\nL:MIT\n\n"
           f"P:libcrypto3\nV:3.5.10-r0\nL:Apache-2.0\no:openssl\nc:{RECIPE}\n\n")


class GitHubRelease(unittest.TestCase):
    def create(self, releases=(), refs=(), version=V, digest=NEW, tag=TAG, listing=None, labels=f"{REPO_URL} {REVISION}", records=RECORDS):
        """Runs github_release against stand-ins for gh and docker. Returns whether it created one, and the create call."""
        text = records.encode()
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

        new = release.github_release("o/r", REPOSITORY, version, digest, COMMIT, tag, execute)
        created = [c for c in self.calls if c[:3] == ("gh", "release", "create")]
        print(f"  releases={[r[0] for r in releases]} refs={list(refs)} {version} {tag} -> {new}")
        self.assertEqual(len(created), 1 if new else 0)
        return new, dict(zip(created[0][4::2], created[0][5::2])) if created else {}, created

    def test_first_release(self):
        new, options, created = self.create()
        self.assertTrue(new)
        self.assertEqual(created[0][3], TAG)
        self.assertEqual(options["--repo"], "o/r")
        self.assertEqual(options["--target"], COMMIT)
        self.assertEqual(options["--title"], f"Postfix {V} (2026-12-27)")
        self.assertEqual(created[0][-1], "--latest=true")
        notes = options["--notes"]
        for part in (PULL, f"`{TAG}` and the digest name this image", f"Built from {SOURCE}.", "hub.docker.com/r/example/postfix/tags", "\n| `musl` | 1.2.6-r7 | MIT |  |\n"):
            self.assertIn(part, notes)
        self.assertLess(notes.index("| `musl`"), notes.index("| `postfix`"))
        self.assertIn(("docker", "pull", "-q", f"{REPOSITORY}@{NEW}"), self.calls)

    def test_the_source_is_the_one_in_the_image(self):
        notes = self.create()[1]["--notes"]
        self.assertNotIn(COMMIT, notes)
        for labels in (" ", f"{REPO_URL} ", f" {REVISION}"):
            self.assertNotIn("Built from", self.create(labels=labels)[1]["--notes"])

    def test_the_recipes_are_linked(self):
        notes = self.create()[1]["--notes"]
        self.assertIn(f"\n| `libcrypto3` | 3.5.10-r0 | Apache-2.0 | [openssl]({APORTS}/{RECIPE}/main/openssl) |\n", notes)
        self.assertNotIn("distfiles.alpinelinux.org", notes)
        broken = self.create(records=RECORDS.replace(RECIPE, "../x") + "P:alpine-release\nV:3.25.1-r0\nL:MIT\n\n")[1]["--notes"]
        self.assertIn("\n| `libcrypto3` | 3.5.10-r0 | Apache-2.0 |  |\n", broken)
        self.assertNotIn("../x", broken)
        self.assertIn("https://distfiles.alpinelinux.org/distfiles/v3.25/.", broken)

    def test_a_build_tag_gets_one_release(self):
        self.assertFalse(self.create(releases=[(TAG, f"x\n{PULL}\n")])[0])
        self.assertTrue(self.create(releases=[(TAG, f"x\n{PULL}\n")], tag=f"{TAG}-2")[0])
        self.assertTrue(self.create(releases=[(TAG, f"docker pull {REPOSITORY}@{OLD}")], tag=f"{TAG}-2")[0])

    def test_only_the_whole_pull_line_names_an_image(self):
        self.assertTrue(release.names_image(f"x\r\n{PULL}\r\ny", REPOSITORY, NEW))
        for body in ("", f"docker pull other{REPOSITORY}@{NEW}", f"{REPOSITORY}@{NEW}", f"{PULL}0"):
            self.assertFalse(release.names_image(body, REPOSITORY, NEW))

    def test_a_taken_tag_is_refused(self):
        for taken in ({"releases": [(TAG, None)]}, {"refs": [TAG]}):
            with self.assertRaises(release.ReleaseError):
                self.create(**taken)
            self.assertNotIn(("gh", "release"), [c[:2] for c in self.calls])

    def test_the_title_has_the_day_of_the_tag(self):
        self.assertEqual(self.create(tag="3.11.8-r0-20270103-2")[1]["--title"], f"Postfix {V} (2027-01-03)")

    def test_latest_is_never_a_lower_version(self):
        newer = [("3.11.10-r0-20261201", ""), ("not-a-release-tag", "")]
        self.assertEqual(self.create(releases=newer)[2][0][-1], "--latest=false")
        older = [("3.11.7-r3-20261201-2", ""), ("v9", "")]
        self.assertEqual(self.create(releases=older)[2][0][-1], "--latest=true")

    def test_refused(self):
        for changes in ({"version": "3.11"}, {"digest": ""}, {"digest": "sha256:abc"},
                        {"tag": ""}, {"tag": V}, {"tag": "3.11.7-r0-20261227"},
                        {"listing": b"not json\n"}, {"listing": b'["one"]\n'}):
            with self.assertRaises(release.ReleaseError):
                self.create(**changes)
            self.assertNotIn(("gh", "release"), [c[:2] for c in self.calls])


class BuildTag(unittest.TestCase):
    def test_first_free_name(self):
        for published, taken, want in (({V: OLD}, (), TAG), ({TAG: OLD}, (), f"{TAG}-2"), ({}, (TAG,), f"{TAG}-2"),
                                       ({TAG: OLD}, (f"{TAG}-2",), f"{TAG}-3"), ({"3.11.8-r0-20261226": OLD}, (), TAG)):
            self.assertEqual(release.build_tag(published, V, DAY, taken), (want, True))
        with self.assertRaises(release.ReleaseError):
            release.build_tag({}, "3.11", DAY, ())

    def test_a_published_build_keeps_its_name(self):
        published = {V: NEW, TAG: OLD, "3.11.8-r0-20261201-10": NEW, "3.11.8-r0-20261201-2": NEW, "3.11.7-r0-20261101": NEW}
        self.assertEqual(release.build_tag(published, V, DAY, (), NEW), ("3.11.8-r0-20261201-2", False))
        self.assertEqual(release.build_tag({V: NEW}, V, DAY, (), NEW), (TAG, True))

    def test_a_published_build_takes_the_name_of_its_release(self):
        old = "3.11.8-r0-20261201"
        for published, released, want in (({V: NEW}, [f"{old}-2", old, "3.11.7-r0-20261101", "v9"], (old, True)),
                                          ({V: NEW, TAG: NEW}, [old], (TAG, False)), ({V: NEW, old: OLD}, [old], (TAG, True))):
            self.assertEqual(release.build_tag(published, V, DAY, (old,), NEW, released), want)

    def test_a_set_name_is_not_free(self):
        release.check_free({V: OLD}, TAG)
        for tag in (TAG, "", V):
            with self.assertRaises(release.ReleaseError):
                release.check_free({TAG: OLD}, tag)

    def test_decide_ignores_build_tags(self):
        def never(digest):
            self.fail(f"{digest} was read")
        self.assertEqual(release.decide({**tags(*ALL), TAG: NEW, "9.9.9-r0-20261227": NEW}, V, False, never)[0], "none")
        self.assertEqual(release.decide({TAG: NEW}, V, False, never)[:2], ("publish", ALL))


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
                "--digest", NEW, "--commit", COMMIT, "--tag", TAG]
        for result, said in ((True, f"created the release {TAG}"), (False, "already has a release")):
            with mock.patch("sys.argv", argv), mock.patch.object(release, "github_release", return_value=result) as create, \
                    contextlib.redirect_stdout(io.StringIO()) as out:
                self.assertEqual(release.main(), 0)
            self.assertIn(said, out.getvalue())
            self.assertEqual(create.call_args.args, ("o/r", REPOSITORY, V, NEW, COMMIT, TAG))

    def build_tag(self, *options, published, releases=()):
        argv = ["release.py", *options, "--image", REPOSITORY]
        with tempfile.TemporaryDirectory() as folder:
            out = Path(folder) / "out"
            with mock.patch("sys.argv", argv), mock.patch.dict("os.environ", GITHUB_OUTPUT=str(out)), \
                    mock.patch.object(release, "published_tags", return_value=published), \
                    mock.patch.object(release, "github_tags", return_value=(dict(releases), set(dict(releases)))), \
                    contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()):
                code = release.main()
            return code, out.read_text() if out.exists() else ""

    def test_build_tag_commands(self):
        command = ("build-tag", "--version", V, "--repository", "o/r")
        code, written = self.build_tag(*command, published={})
        self.assertRegex(written, rf"\Abuild_tag=({V}-\d{{8}})\nmissing=\1\n\Z")
        self.assertEqual(self.build_tag(*command, "--digest", NEW, published={TAG: NEW}), (0, f"build_tag={TAG}\nmissing=\n"))
        old = {"3.11.8-r0-20261201": f"x\n{PULL}\n"}
        self.assertEqual(self.build_tag(*command, "--digest", NEW, published={V: NEW}, releases=old),
                         (0, "build_tag=3.11.8-r0-20261201\nmissing=3.11.8-r0-20261201\n"))
        self.assertNotIn("20261201", self.build_tag(*command, published={V: NEW}, releases=old)[1])
        with mock.patch.object(release, "datetime") as clock:
            clock.datetime.now.return_value.date.return_value = DAY
            self.assertEqual(self.build_tag(*command, "--digest", OLD, published={V: OLD}, releases=old),
                             (0, f"build_tag={TAG}\nmissing={TAG}\n"))
        self.assertEqual(self.build_tag("check-free", "--tag", TAG, published={V: OLD}), (0, ""))
        self.assertEqual(self.build_tag("check-free", "--tag", TAG, published={TAG: OLD}), (1, ""))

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
