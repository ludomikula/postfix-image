"""Tests of the shell scripts with stand-ins for docker, curl and gh. Needs jq."""

import json
import os
import re
import subprocess
import tempfile
import unittest
from pathlib import Path

HERE = Path(__file__).resolve().parent
REPOSITORY = "example/postfix"
LOCAL = "sha256:local"
OLD, NEW, FOREIGN = "sha256:old", "sha256:new", "sha256:foreign"
TAGS = ["3.11.8-r0-20261227", "3.11.8-r0", "3.11.8", "latest"]

# The registry is a directory: one file for each tag, holding the digest of its manifest. The image in it (its
# configuration) is the part before a "+": sha256:new and sha256:new+2 are two manifests of one image.
# REFUSE names a tag that cannot be written, SERVE replaces what gets stored.
DOCKER = r"""#!/bin/sh
tag_of() { echo "${1##*:}"; }
case "$1 $2" in
  "image inspect") [ -n "${IMAGE_ID:-}" ] || { echo "No such image" >&2; exit 1; }; echo "$IMAGE_ID" ;;
  "tag "*) ;;
  "save -o") echo "$*" >> "$STORE/../calls.docker" ;;
  "run --rm") echo "$*" >> "$STORE/../calls.docker"; [ -z "${RUN_FAILS:-}" ] || exit 1; printf '%s' "$LISTED" ;;
  "push "*) t=$(tag_of "$2"); [ "$t" != "${REFUSE:-}" ] || exit 1; echo "${SERVE:-$IMAGE_ID}" > "$STORE/$t"
    echo "The push refers to repository [x]"; [ -n "${NO_DIGEST:-}" ] || echo "$t: digest: ${SERVE:-$IMAGE_ID}+pushed size: 1" ;;
  "buildx imagetools")
    case "$3 $4" in
      "create --prefer-index=false") t=$(tag_of "$6"); [ "$t" != "${REFUSE:-}" ] || exit 1; echo "${SERVE:-${7##*@}}" > "$STORE/$t" ;;
      "inspect --raw")
        case $5 in *:@*) echo "invalid reference: $5" >&2; exit 1 ;; *@*) d=${5##*@} ;; *) d=$(cat "$STORE/$(tag_of "$5")") ;; esac
        printf '{"config":{"digest":"%s"}}\n' "${d%%+*}" ;;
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

    def test_push_prints_the_digest_it_was_named(self):
        done = subprocess.run([str(HERE / "push.sh"), "i", REPOSITORY, *TAGS], env=self.env, capture_output=True, text=True)
        self.assertEqual((done.returncode, done.stdout.splitlines()), (0, [f"{LOCAL}+pushed"] * len(TAGS)))
        self.publish_old()
        self.assertNotEqual(self.script("push.sh", "i", REPOSITORY, *TAGS, NO_DIGEST="1"), 0)
        self.assertEqual(self.served()["latest"], OLD)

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

    def test_served_by_digest(self):
        self.publish_old()
        self.assertEqual(self.script("served.sh", REPOSITORY, NEW, f"@{NEW}"), 0)
        self.assertEqual(self.script("served.sh", REPOSITORY, NEW, f"@{NEW}+2"), 0)
        self.assertNotEqual(self.script("served.sh", REPOSITORY, NEW, f"@{FOREIGN}"), 0)
        self.assertNotEqual(self.script("served.sh", REPOSITORY, NEW, "@"), 0)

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

    def test_repair_stops_at_a_refused_tag(self):
        moving = TAGS[1:]
        for index, refused in enumerate(moving):
            self.publish_old()
            self.assertNotEqual(self.script("repair.sh", REPOSITORY, NEW, *moving, REFUSE=refused), 0)
            self.assertEqual(self.served(), {TAGS[0]: OLD, **{t: NEW if i < index else OLD for i, t in enumerate(moving)}})

    def test_sbom(self):
        out = self.store / "sbom.json"
        def sbom(names, **env):
            listed = names if isinstance(names, str) else json.dumps({"packages": [{"name": n} for n in names]})
            return self.script("sbom.sh", "i", str(out), LISTED=listed, **env)
        names = ["postfix", "postfix-init", "stdlib", "musl"]
        self.assertEqual(sbom(names), 0)
        saved, scanned = (self.store.parent / "calls.docker").read_text().splitlines()
        archive = re.fullmatch(r"save -o (.+)/postfix-image\.tar i", saved)
        self.assertTrue(archive, saved)
        for part in (" --network none ", f" -v {archive[1]}:/image:ro ", " image --input /image/postfix-image.tar --format spdx-json "):
            self.assertIn(part, scanned)
        self.assertNotIn("docker.sock", scanned)
        self.assertEqual([p["name"] for p in json.loads(out.read_text())["packages"]], names)
        for missing in names[:3]:
            self.assertNotEqual(sbom([n for n in names if n != missing]), 0)
        for text in ("", "no json", "{}"):
            self.assertNotEqual(sbom(text), 0)
        self.assertNotEqual(sbom(names, RUN_FAILS="1"), 0)

    def test_signed(self):
        gh, calls = self.store.parent / "gh", self.store.parent / "calls"
        gh.write_text('#!/bin/sh\necho "$*" >> "$CALLS"\ncase "$*" in *"$UNSIGNED"*) exit 1 ;; esac\n')
        gh.chmod(0o755)
        def signed(unsigned):
            calls.write_text("")
            code = self.script("signed.sh", REPOSITORY, NEW, "o/r", "w/r", CALLS=str(calls), UNSIGNED=unsigned)
            return code, calls.read_text().splitlines()
        code, asked = signed("nothing")
        self.assertEqual((code, len(asked)), (0, 2))
        for call, kind in zip(asked, ("https://slsa.dev/provenance/v1", "https://spdx.dev/Document/v2.3")):
            for part in (f"attestation verify oci://docker.io/{REPOSITORY}@{NEW} ", "--repo o/r ", f"--predicate-type {kind} ",
                         "--source-ref refs/heads/main ", "--cert-identity https://github.com/w/r/.github/workflows/release-image.yml@refs/heads/main"):
                self.assertIn(part, call)
        for kind in ("slsa.dev", "spdx.dev"):
            self.assertEqual(signed(kind)[0], 1)

    def test_one_trivy(self):
        used = [re.search(r"^TRIVY ?= ?\"?(aquasec/trivy:[\w.]+@sha256:[0-9a-f]{64})\"?$", (HERE.parent / f).read_text(), re.M)[1]
                for f in ("ci/sbom.sh", "tests/run.py")]
        self.assertEqual(*used)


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
