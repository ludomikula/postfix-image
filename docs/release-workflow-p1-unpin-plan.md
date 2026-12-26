# Release workflow, phase 1: follow the latest stable Alpine

[Index](release-workflow-plan.md). Changes the build only. No workflow, no test change.

## Change

`Dockerfile`, at the top and in the `builder` stage:

```dockerfile
# The latest stable Alpine, never edge. The release workflow passes name@digest.
ARG ALPINE_IMAGE=alpine:latest
```
```dockerfile
FROM ${ALPINE_IMAGE} AS builder
# Stable releases only: edge calls itself 3.25.0_alpha20261128 and uses the edge repositories.
RUN if ! grep -Eqx '[0-9]+\.[0-9]+\.[0-9]+' /etc/alpine-release || grep -q '/edge/' /etc/apk/repositories; then \
      echo "not a stable Alpine release: $(cat /etc/alpine-release)" >&2; exit 1; fi
RUN addgroup -g 10025 -S postfix \
...
 && apk upgrade --no-cache \
 && apk add --no-cache postfix postfix-pgsql postfix-ldap postfix-mysql \
      postfix-sqlite postfix-pcre libsasl ca-certificates
```

`apk upgrade` (decision 2 of the index) brings the packages that are already in the Alpine image to the current version, among them OpenSSL and musl, which end up in our image. `apk add` alone leaves them.
It stays within the Alpine release of the base image.

`ARG` stands before the first `FROM`, otherwise `FROM` cannot use it. `alpine:latest` is the newest stable release; edge has its own tag. The argument
exists so that the workflow can build from the exact digest it checked. Because it can name any image, the stage itself refuses edge and pre-releases. It does not refuse an
*older* stable release; the workflow never passes one.

## Every place that names Alpine 3.25 or Postfix 3.11

| Place | After this phase | Why |
|---|---|---|
| `Dockerfile:16` builder base | **follows** | the task |
| `Dockerfile:23-24` postfix packages, `libsasl` | **follow** | with `=version` the build would fail as soon as Alpine has a newer one |
| `Dockerfile:4` `golang:1.27.5-alpine3.25` | pinned | build stage only. The program is static (`CGO_ENABLED=0`, `Dockerfile:6`), so its Alpine does not have to match. Unpinned, a new Go version could break a Postfix release |
| `CLAUDE.md:19`, `CLAUDE.md:25` | pinned | the same Go image, used for the unit tests |
| `tests/run.py:25`, `tests/compose.yml:46` Python | pinned | test client and stand-in peers. Not in the image |
| `tests/run.py:26` `BUSYBOX_FROM` | pinned | clean-up helper, and source of one BusyBox binary for test controls. `:216-218` and `:1227` copy it into images derived for the test (`nxmail-postfix:busybox`, `:extra`), **never into the runtime image**; test t25 would report it there. In the derived image it runs with the musl of the image under test, and newer musl versions keep running older programs |
| `tests/ldap/Dockerfile:2` | pinned | LDAP server of test t28. Not in the image |
| `tests/run.py:1202-1215` library lists | not versioned | the comparison removes `.so` version numbers, so a new library version passes; a new library fails |
| `init/config/main.cf.tmpl:1` `compatibility_level = 3.11` | stays | it names the defaults the configuration was written for, not the installed version. Raise it by hand after reading the release notes of a new minor version |
| `init/postfix.go:24-35` texts and the `MAIL_LOGTAG` placeholder | stay | behaviour seen with 3.11.8; test t19 checks the placeholder against the installed version |
| `README.md:3` "Postfix 3.11.8" | reworded | see below |
| `README.md:10`, `README.md:259` build commands | changed | see below |
| `CLAUDE.md:67` "Pinned image digests are repeated in …" | reworded | the builder is no longer pinned |
| `docs/postfix-plan.md:36-37`, `:39` "the pinned builder", `:49`, `:423`, `:448`, and `docs/PROMPT.md:81-82` | one note in `postfix-plan.md` | they require a base pinned by digest, "never `latest`". Your new request replaces that; the note in section 15 says so |

Other test images (PostgreSQL, Dovecot, CoreDNS, MySQL, Trivy) do not depend on Alpine's version and stay pinned.

## Text changes

- `README.md:3`: "Postfix from the latest stable Alpine, on `scratch`: …".
- `README.md:10`: `docker pull alpine:latest && docker build --no-cache-filter builder -t nxmail-postfix .`, with one sentence: without the first Docker takes the
  `alpine:latest` it has, and without `--no-cache-filter builder` it reuses the packages of the last build.
- `README.md:259`: say that the tools image must hold the same Postfix version as the running one, and how to see both with their package revision (`postconf mail_version` shows 3.11.8 but not `-r0`):

  ```sh
  docker compose cp postfix:/lib/apk/db/installed - | tar -xO | grep -A1 '^P:postfix$'
  docker run --rm postfix-tools apk list --installed postfix
  ```
- `CLAUDE.md`: the constraint on digests names what stays pinned; the build command as in the README.

`tests/run.sh` keeps building by itself, from the `alpine:latest` and the build cache that are there. Phase 2 makes it print the image ids.

## Verify

One block, run from the repository root after the change. It is a subshell with `set -eu`: every step needs the one before, so an old `:before`, `:verified` or `:test` image of an
earlier run cannot make it pass. It writes only into its own new temporary directory and removes only that.

```sh
( set -eu
  work=$(mktemp -d)
  trap 'rm -rf "$work"' EXIT

  packages() { # image, name: lists the installed packages, fails without a postfix record
    mkdir "$work/$2"
    printf 'FROM scratch\nCOPY --from=%s /lib/apk/db/installed /\n' "$1" | docker build -q -o "$work/$2" - >/dev/null
    awk '/^P:/ { p = substr($0, 3) } /^V:/ { print p, substr($0, 3) }' "$work/$2/installed" | sort > "$work/$2.txt"
    grep -E '^postfix [0-9]' "$work/$2.txt" || { echo "no postfix record in $1" >&2; exit 1; }
  }

  git show ce99ef9:Dockerfile > "$work/Dockerfile"
  docker build -q -f "$work/Dockerfile" -t nxmail-postfix:before .
  docker pull -q alpine:latest
  docker build -q --no-cache-filter builder -t nxmail-postfix:verified .
  packages nxmail-postfix:before before
  packages nxmail-postfix:verified verified
  diff "$work/before.txt" "$work/verified.txt"
  echo "same packages"

  verified=$(docker image inspect -f '{{.Id}}' nxmail-postfix:verified)
  tests/run.sh
  tested=$(docker image inspect -f '{{.Id}}' nxmail-postfix:test)
  test -n "$verified"
  test "$tested" = "$verified"
  echo "same image: $tested"
); echo "exit $?"
```

Expected: `postfix 3.11.8-r0` twice, `same packages`, `0 failed check(s)`, `same image: …`, `exit 0`. Without the last two lines it did not pass.

- `ce99ef9` is the commit with the pinned Dockerfile. The function reads an image without starting a container.
- `docker pull` matters: `docker build --pull` alone may leave the local `alpine:latest` as it was (UNVERIFIED), and `tests/run.sh` builds its own image from that one (`tests/run.py:1328`). The last comparison would show it.
- If Alpine has moved on since, or `apk upgrade` brings a newer OpenSSL or musl than the pinned base has, the pinned build or `diff` stops the block. Read the difference, take out the lines about `before` and the `diff`, and run it again.
- The version must be the one that Alpine offers: `docker run --rm alpine:latest sh -c 'apk update -q && apk list -a postfix'`.

## Show that it can fail

| Break | Expected | Seen |
|---|---|---|
| `docker build --build-arg ALPINE_IMAGE=alpine:edge .` | stops with "not a stable Alpine release: 3.25.0_alpha20261128" | yes |
| `docker build --build-arg ALPINE_IMAGE=alpine:3.23 -t nxmail-postfix:old .`, then `packages` on it | `postfix 3.10.15-r0`: the argument selects the base, and `diff` would show it | yes, version read with the prototype of phase 3 |
| `packages` on an image that does not exist | error from `docker build`, exit 1 | yes |
| `packages` on `alpine:latest`, which has no postfix | "no postfix record in alpine:latest", exit 1 | yes |
| any single step of the block fails, while old and equal images of an earlier run are present | it stops at that step, no `same image`, exit not 0 | yes, each step, with stand-ins for `docker`, `git` and `tests/run.sh` |
| the old `postfix=3.11.7-r0` form | `apk`: "unable to select packages": why the pins cannot stay | yes |

## Probed while planning

On a copy of the repository, without containers:

- The changed Dockerfile, with the edge guard and `apk upgrade`, gave image id `sha256:57c64b6a4cc6…`, the same as the existing `nxmail-postfix:test`. The upgrade raised BusyBox, `ssl_client` and
  apk-tools, none of which is copied into our image.
- `packages` on `nxmail-postfix:test` and `nxmail-postfix:dev` printed `postfix 3.11.8-r0` twice and no difference (24 packages each).
- Not run: the block as a whole with the real Docker, the suite on the changed file, and `docker compose cp` of the README text.
