# CLAUDE.md

This file provides guidance to Claude Code (claude.ai/code) when working with code in this repository.

A hardened Postfix image on `scratch`, plus `postfix-init`, the Go program that is its entrypoint.

Read `README.md` for behaviour (variables, listeners, mounts, exit codes, overrides).

## Commands

Go is run in a container, not on the host.

```sh
docker pull alpine:latest && docker build --no-cache-filter builder -t postfix-image:dev .    # gofmt check, go vet, unit tests, image

python3 ci/test_release.py && python3 ci/test_scripts.py    # release tooling (on the host, needs jq)
python3 tests/test_findings.py                              # the list of accepted scan findings

# unit tests and lint without building the image
docker run --rm --user $(id -u):$(id -g) -e HOME=/tmp -e CGO_ENABLED=0 -e GOTOOLCHAIN=local \
  -v "$PWD/init:/src" -w /src \
  golang:1.27.5-alpine3.25@sha256:8a75a689dd0c842764e6df05ff6d8a06fd2c2824f3668352f747bef28e6b39fa \
  sh -c 'gofmt -l . && go vet ./... && go test -cover ./...'

# one unit test
docker run --rm --user $(id -u):$(id -g) -e HOME=/tmp -e CGO_ENABLED=0 -e GOTOOLCHAIN=local \
  -v "$PWD/init:/src" -w /src \
  golang:1.27.5-alpine3.25@sha256:8a75a689dd0c842764e6df05ff6d8a06fd2c2824f3668352f747bef28e6b39fa \
  go test -v -run '^TestMasterFields$' ./...

tests/run.sh               # integration suite, about 48 minutes: run in the background
tests/run.sh t08 t29       # selected tests
NXT_DATABASE=mysql tests/run.sh   # account tests on another database: mysql, mariadb, sqlite
NXT_PREBUILT=1 tests/run.sh   # test the existing :test and :tools images
KEEP=1 tests/run.sh t08    # leave the containers up
tests/rootless.sh          # the suite on a rootless Docker of its own (same arguments, without KEEP and NXT_PREBUILT)

sudo ./prepare-host.sh /srv/mail    # host directories of a deployment
```

Integration suite:

- Watch the log for lines starting `  FAIL` and for `failed check`.
- `tests/run.sh t26` alone prepares nothing and starts no peers.
- Test names are matched exactly (`t07` does not run `t07a`). A name that does not run for the chosen database is an error.
- Only one run at a time: container names, the Compose project `nxtest`, subnets and `postfix-image:*` tags are fixed.
- `tests/rootless.sh` uses its own Docker daemon, but the same `tests/work`: not beside `run.sh` in one checkout.

## Architecture

`Dockerfile` has four stages: `init-build` (the Go program), `builder` (Alpine with Postfix; also the tools image for queue commands and tests), `rootfs` (`assemble.sh` copies the runtime files one by one) and `runtime` (`scratch`). A file is in the image only if `assemble.sh` copies it; daemons are named in its `DAEMONS` list, libraries are found with `ldd`, and run-time plugins that `ldd` cannot see are listed explicitly. `.dockerignore` is an allowlist (`init/`, `assemble.sh`), so a new build input must be added there.

### Releases (`.github/workflows/`, `ci/`)

`release.yml` (daily, weekly refresh, manual) calls `release-image.yml`: check, build, test, then publish or repair. A refresh publishes only if `ci/release.py compare` finds the built image different from the published one; otherwise only the scan (t26) runs. `ci/served.sh` lets a re-run `publish` finish without pushing. `publish` pushes the build tag, signs origin and list of contents (`ci/sbom.sh`) for the digest the push named, and only then sets the other tags with `ci/repair.sh`; `repair` first checks both signatures with `ci/signed.sh`. After a good scheduled daily run (first attempt only, and only with the secret `HEARTBEAT_URL`), `release.yml` pings the monitor with `ci/heartbeat.sh`. The permanent build tag (also the name of the GitHub release) is chosen in `build`, and `publish` never writes it twice. Decisions are in `ci/release.py`; `ci/push.sh`, `ci/repair.sh` and `ci/same-image.sh` move and compare images; `ci/release.py github-release` then creates the GitHub release of a pushed image. The workflow runs both of these unit test files and `tests/test_findings.py` before anything else. A commit that changes the image is published by the next weekly run; `force` publishes at once.

### `postfix-init` (`init/`)

`prepare()` in `main.go` is the single pipeline behind both `start` and `check`:

1. `settings.go` and `database.go`: read and validate the `POSTFIX_*` environment; the scheme of `POSTFIX_DB_URI` selects the database.
2. `overrides.go`: parse `/override/main.cf` and `master.cf`.
3. `render.go`: execute the embedded `config/*.tmpl`, once plain and once with overrides merged.
4. `postfix.go`: read the *effective* configuration back with `postconf`; later checks use that, not the settings, so overrides are covered.
5. `checks.go`: programs, secrets, certificates; only when starting, also directory layout, trusted clients, resolver and port binding.
6. `postfix.go`: trial-run every daemon, then `master -t` (in `check` mode against an empty queue, so a running Postfix is not disturbed).
7. `warnings.go`: compare the plain and overridden effective configurations.

`start` then `exec`s `master`; `healthcheck` (`health.go`) is a separate mode. Everything external (environment, command runner, listen, clock, paths in `layout`) comes in through the `system` struct so that unit tests replace it.

Failures are `fail(ExitXxx, ...)` with the codes in `errors.go`. Messages must not show override values: they pass through `redactor`.

### Changes that span files

- New database: scheme and type in `database.go`, a `define` in `config/connection.tmpl`, five query files, `prepare-host.sh`, `DATABASES` in `tests/run.py`, a service in `tests/compose.yml`, the matrix in `release-image.yml`, README.
- New variable: constant, `Settings` field, `allVariables()` and `loadSettings` in `settings.go`; `renderData` in `render.go` and the template; README table; unit and integration tests.
- New socket or host directory: also `prepare-host.sh`, `layout` and its check in `checks.go`, group ids in the `Dockerfile` and `assemble.sh`.
- A new executable or library in the image: also `EXECUTABLES` or `LIBRARIES` in `tests/run.py`, which test t25 compares with the image.
- A limit of the container (processes, memory, the tmpfs options): in the README's Compose example and in `tests/run.py`; test t33 compares them.
- A parameter that guards something: add it to the lists in `warnings.go`, which also decide what `postconf -x` is asked for.
- The Alpine base and its packages follow the latest stable release and are not pinned. The other image digests stay pinned and are repeated in `Dockerfile`, `tests/run.py`, `tests/compose.yml`, `ci/sbom.sh` and this file.

### Tests (`tests/`)

`run.py` builds the image, starts the peers from `compose.yml` on internal networks and drives Postfix with `client.py`. `peers/peers.py` stands in for the milter, policy service, token introspection and outside mail servers. `t01` to `t12` run over TCP and again over UNIX sockets (the `transport` argument). Controls remove one guard, mostly through an override, to prove a test can fail. New tests go into `BOTH_TRANSPORTS` or `ONCE`; one that depends on accounts also into `ACCOUNT_TESTS`, so that it runs for every database. A warning that a test causes on purpose gets an entry in `EXPECTED_COMPLAINTS`: daemon, severity and failure. Any other warning, also a harmless one, is shown to the user, who decides each one.

## Constraints

- Only the user adds, extends or changes an entry in `tests/accepted-findings.json`, in a commit of its own. Propose the text; never write it into the file.
- The image holds no other service and no shell. Ask before adding anything to it.
- Port numbers are not configurable.
- The build fails on unformatted Go and on any function with 0 % coverage except `main` and `execMaster`.
- Do not remove the long `MAIL_LOGTAG` preset for the trial run (`init/postfix.go`): without it start-up fails intermittently.
