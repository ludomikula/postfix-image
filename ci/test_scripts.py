"""Tests of the shell scripts with stand-ins for docker and curl. Needs jq."""

import os
import subprocess
import tempfile
import unittest
from pathlib import Path

HERE = Path(__file__).resolve().parent
REPOSITORY = "example/postfix"
LOCAL = "sha256:local"
OLD, NEW, FOREIGN = "sha256:old", "sha256:new", "sha256:foreign"
TAGS = ["3.11.8-r0-20261227", "3.11.8-r0", "3.11.8", "latest"]

# The registry is a directory: one file for each tag, holding what the tag serves.
# REFUSE names a tag that cannot be written, SERVE replaces what gets stored.
DOCKER = r"""#!/bin/sh
tag_of() { echo "${1##*:}"; }
case "$1 $2" in
  "image inspect") [ -n "${IMAGE_ID:-}" ] || { echo "No such image" >&2; exit 1; }; echo "$IMAGE_ID" ;;
  "tag "*) ;;
  "push -q") t=$(tag_of "$3"); [ "$t" != "${REFUSE:-}" ] || exit 1; echo "${SERVE:-$IMAGE_ID}" > "$STORE/$t" ;;
  "buildx imagetools")
    case "$3 $4" in
      "create --prefer-index=false") t=$(tag_of "$6"); [ "$t" != "${REFUSE:-}" ] || exit 1; echo "${SERVE:-${7##*@}}" > "$STORE/$t" ;;
      "inspect --raw") printf '{"config":{"digest":"%s"}}\n' "$(cat "$STORE/$(tag_of "$5")")" ;;
      "inspect --format") cat "$STORE/$(tag_of "$6")" ;;
      *) echo "unexpected: $*" >&2; exit 2 ;;
    esac ;;
  *) echo "unexpected: $*" >&2; exit 2 ;;
esac
"""


class Scripts(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.store = Path(folder.name) / "store"
        self.store.mkdir()
        docker = Path(folder.name) / "docker"
        docker.write_text(DOCKER)
        docker.chmod(0o755)
        self.env = {**os.environ, "PATH": f"{folder.name}:{os.environ['PATH']}", "STORE": str(self.store), "IMAGE_ID": LOCAL}

    def script(self, name, *args, **env):
        done = subprocess.run([str(HERE / name), *args], env={**self.env, **env}, capture_output=True, text=True)
        print(f"  {name} {' '.join(args)} {env} -> {done.returncode} {done.stderr.strip()}")
        return done.returncode

    def served(self):
        return {f.name: f.read_text().strip() for f in self.store.iterdir()}

    def publish_old(self):
        for tag in TAGS:
            (self.store / tag).write_text(OLD)

    def test_same_image(self):
        self.assertEqual(self.script("same-image.sh", "i", LOCAL), 0)
        self.assertNotEqual(self.script("same-image.sh", "i", NEW), 0)
        self.assertNotEqual(self.script("same-image.sh", "i", ""), 0)
        self.assertNotEqual(self.script("same-image.sh", "i", "", IMAGE_ID=""), 0)

    def test_push(self):
        self.publish_old()
        self.assertEqual(self.script("push.sh", "i", REPOSITORY, *TAGS), 0)
        self.assertEqual(self.served(), dict.fromkeys(TAGS, LOCAL))

    def test_push_stops_at_a_refused_tag(self):
        for index, refused in enumerate(TAGS):
            self.publish_old()
            self.assertNotEqual(self.script("push.sh", "i", REPOSITORY, *TAGS, REFUSE=refused), 0)
            self.assertEqual(self.served(), {t: LOCAL if i < index else OLD for i, t in enumerate(TAGS)})

    def test_push_stops_when_another_image_is_served(self):
        self.publish_old()
        self.assertNotEqual(self.script("push.sh", "i", REPOSITORY, *TAGS, SERVE=FOREIGN), 0)
        self.assertEqual(self.served()["latest"], OLD)

    def test_push_needs_tags_and_an_image(self):
        self.assertNotEqual(self.script("push.sh", "i", REPOSITORY), 0)
        self.assertNotEqual(self.script("push.sh", "i", REPOSITORY, *TAGS, IMAGE_ID=""), 0)
        self.assertEqual(self.served(), {})

    def test_served(self):
        for tag in TAGS:
            (self.store / tag).write_text(NEW)
        self.assertEqual(self.script("served.sh", REPOSITORY, NEW, *TAGS), 0)
        for other in TAGS:
            (self.store / other).write_text(OLD)
            self.assertNotEqual(self.script("served.sh", REPOSITORY, NEW, *TAGS), 0)
            (self.store / other).unlink()
            self.assertNotEqual(self.script("served.sh", REPOSITORY, NEW, *TAGS), 0)
            (self.store / other).write_text(NEW)
        self.assertNotEqual(self.script("served.sh", REPOSITORY, NEW), 0)
        self.assertNotEqual(self.script("served.sh", REPOSITORY, "", *TAGS), 0)

    def test_repair(self):
        build, version, *moving = TAGS
        self.publish_old()
        (self.store / build).unlink()
        (self.store / version).write_text(NEW)
        self.assertEqual(self.script("repair.sh", REPOSITORY, NEW, build, *moving), 0)
        self.assertEqual(self.served(), dict.fromkeys(TAGS, NEW))
        # A build tag that is set is not among the tags to repair, so a refusal to change it does not matter.
        self.publish_old()
        for tag in (build, version):
            (self.store / tag).write_text(NEW)
        self.assertEqual(self.script("repair.sh", REPOSITORY, NEW, *moving, REFUSE=build), 0)
        self.assertEqual(self.served(), dict.fromkeys(TAGS, NEW))

    def test_repair_failures(self):
        self.publish_old()
        for args, env in (((NEW, "latest"), {"REFUSE": "latest"}), ((NEW, "latest"), {"SERVE": FOREIGN}),
                          (("", "latest"), {}), ((NEW,), {})):
            self.assertNotEqual(self.script("repair.sh", REPOSITORY, *args, **env), 0)


# Records its arguments, one on each line, and answers what the case asks for.
CURL = r"""#!/bin/sh
printf '%s\n' "$@" --call-- >> "$CALLS"
echo "curl: about $HEARTBEAT_URL" >&2 # as the real one does for some addresses
# ANSWER is the body and the status, as "OK 200": the body goes where --output says, the status to stdout.
while [ $# -gt 0 ]; do
  [ "$1" != --output ] || out=$2
  shift
done
printf '%s' "${ANSWER% *}" > "$out"
printf '%s' "${ANSWER##* }"
exit "$CODE"
"""
ADDRESS = "https://monitor.example/secret-address"


class Heartbeat(unittest.TestCase):
    def ping(self, answer="OK 200", code=0, **env):
        """Runs heartbeat.sh. Returns its exit code and the arguments of each call of curl."""
        with tempfile.TemporaryDirectory() as folder:
            curl, calls = Path(folder) / "curl", Path(folder) / "calls"
            curl.write_text(CURL)
            curl.chmod(0o755)
            calls.touch()
            clean = {k: v for k, v in os.environ.items() if k != "HEARTBEAT_URL"}
            env = {**clean, "PATH": f"{folder}:{os.environ['PATH']}", "CALLS": str(calls), "ANSWER": answer, "CODE": str(code), **env}
            done = subprocess.run([str(HERE / "heartbeat.sh")], env=env, capture_output=True, text=True)
            print(f"  heartbeat.sh answer={answer!r} code={code} -> {done.returncode} {(done.stdout + done.stderr).strip()}")
            self.assertNotIn("secret-address", done.stdout + done.stderr)
            return done.returncode, [c.splitlines() for c in calls.read_text().split("--call--\n") if c]

    def test_without_an_address_nothing_is_sent(self):
        self.assertEqual(self.ping(), (0, []))
        self.assertEqual(self.ping(HEARTBEAT_URL=""), (0, []))

    def test_ping(self):
        code, calls = self.ping(HEARTBEAT_URL=ADDRESS)
        self.assertEqual((code, len(calls)), (0, 1))
        self.assertEqual(calls[0][-1], ADDRESS)
        self.assertEqual(calls[0][calls[0].index("--proto") + 1], "=https")
        self.assertIn("--fail", calls[0])
        self.assertEqual(calls[0][calls[0].index("--write-out") + 1], "%{http_code}")
        self.assertIn("--output", calls[0])
        self.assertFalse([a for a in calls[0] if a.startswith(("--data", "-d", "-L", "--location"))])

    def test_a_newline_after_ok_is_accepted(self):
        self.assertEqual(self.ping("OK\n 200", HEARTBEAT_URL=ADDRESS)[0], 0)

    def test_a_ping_that_did_not_count(self):
        for answer in ("OK (not found) 200", "OK (rate limited) 200", "OK 302", "<html>OK</html> 200", " 200", ""):
            self.assertEqual(self.ping(answer, HEARTBEAT_URL=ADDRESS)[0], 1)
        for answer in ("", "OK 200"):
            self.assertEqual(self.ping(answer, 22, HEARTBEAT_URL=ADDRESS)[0], 1)


if __name__ == "__main__":
    unittest.main(verbosity=2)
