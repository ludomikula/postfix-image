# Improvements, phase 3: where the source code of each package is

[Index](improvements-plan.md), item 3. Changes the release notes (`ci/release.py`), its tests and the license section of the README. The image does not change. Independent of phases 1 and 2.

**Goal:** the release notes lead from each package in the image to its source code.

## Today

`release_notes()` lists package, version and license (`ci/release.py:200-206`). The records it gets from `installed_packages()` (`:141-150`) already hold two more fields that nothing uses:

| Field | Meaning | Example (`libcrypto3`) |
|---|---|---|
| `o:` | the Alpine source package it was built from | `openssl` |
| `c:` | the commit of Alpine's `aports` repository at the build | `50ad5d792191f346db948d0ca6614c561e3d3b4b` |

All 24 packages in today's image have both [probe].

## The link

```
https://gitlab.alpinelinux.org/alpine/aports/-/tree/<c>/main/<o>
```

That directory holds the `APKBUILD` (build script, addresses and checksums of the upstream archives) and Alpine's patches: with the upstream archive, what the package was built from.

- **Why `main` is right.** The package record does not say whether a package is from `main` or `community`. All 16 source packages of today's image exist under `main` at the recorded commit, and none under
  `community` [probe, `APKBUILD` fetched for each: 16 times 200 and 16 times 404]. That `main` never depends on `community` is Alpine's rule as I know it, UNVERIFIED. A new package from `community` in the
  `Dockerfile` would get a dead link; it is a link in a text, so nothing breaks.
- **The upstream archives.** Alpine keeps copies at `https://distfiles.alpinelinux.org/distfiles/v3.25/`. The archives of the 14 source packages that have one are there [probe, directory listing]; `alpine-base` has none and `alpine-baselayout` keeps its files beside the recipe.
  The directories go back to `v3.11`.
- A script gets HTTP 418 from the `/-/tree/` pages (a check against bots), a browser does not [probe for the script only]. So no automatic test of the links in the workflow: it would fail for the wrong reason.

## Changes in `ci/release.py`

```python
# The build recipe of a package at the commit it was built from. Every package here is in Alpine's "main".
APORTS = "https://gitlab.alpinelinux.org/alpine/aports/-/tree/{}/main/{}"
APORTS_COMMIT = re.compile(r"[0-9a-f]{40}")
DISTFILES = "https://distfiles.alpinelinux.org/distfiles/v{}/"  # Alpine's copies of the upstream archives


def recipe(package):
    """A link to the build recipe of a package record, or nothing if the record does not name it."""
    origin, commit = package.get("o", ""), package.get("c", "")
    return f"[{origin}]({APORTS.format(commit, origin)})" if origin and APORTS_COMMIT.fullmatch(commit) else ""


def sources(packages):
    """Where the source code of the packages is, for the release notes."""
    release = next((STABLE_ALPINE.match(p["V"]) for p in packages if p["P"] == "alpine-release"), None)
    archives = f" Alpine keeps copies of those archives at {DISTFILES.format(release[0].rpartition('.')[0])}." if release else ""
    return ("The packages are Alpine's, unchanged. The last column leads to the recipe of each one at the commit it was built "
            f"from: `APKBUILD` names the upstream source archives and holds their checksums, and the patches are beside it.{archives}\n\n")
```

`release_notes()` puts `sources(packages)` above the table and `recipe(p)` into a fourth column "Source". From today's image it makes 4708 characters, for example:

```
| `libcrypto3` | 3.5.10-r0 | Apache-2.0 | [openssl](https://gitlab.alpinelinux.org/alpine/aports/-/tree/50ad5d792191f346db948d0ca6614c561e3d3b4b/main/openssl) |
```

## Tests

Class `GitHubRelease`; the records of the stand-in get `o:` and `c:`:

| Case | Expected |
|---|---|
| both fields | the full link in the row of that package |
| none of them (`musl` in the stand-in) | an empty cell, the row stays |
| a commit that is not 40 hexadecimal digits | an empty cell, the text does not appear |
| `alpine-release` 3.25.1-r0; no such package | `distfiles/v3.25/`; no mention of the archives |

Deliberate break: without the check of the commit's form, `test_the_recipes_are_linked` fails [run with the prototype]. By hand, once after the first release: open three links of the notes in a browser, one of them `gcc`.

## Texts

`README.md:678-683`: "The release notes link the source of each package. `postfix-init` is built from this repository with the Go version in the `Dockerfile`."

## What this does for the licenses, and what not

This is a reading of the texts, not legal advice.

| Duty | Packages here | Links |
|---|---|---|
| **source code**, GPL version 3 or "or later" | `libgcc`, `libstdc++` ("GPL-2.0-or-later AND LGPL-2.1-or-later" in Alpine's record) | version 3, section 6(d), allows the source on another server, with clear directions, "as long as you distribute the object code" ([FSF](https://www.gnu.org/licenses/gpl-faq.html#SourceAndBinaryOnDifferentSites)). The links are such directions. That Alpine keeps the files that long is not in our hands |
| **source code**, GPL version 2 only | `alpine-baselayout-data`, of which the image holds lines of `/etc/passwd` and `/etc/group` (`assemble.sh:43-44`) | section 3 asks for the source with the binary, a written offer for three years, or access "from the same place". A link to another project's server is none of these word for word |
| **source code**, LGPL 2.1 | `mariadb-connector-c` | similar to version 2, plus rules about replacing the library, which it being a shared library helps with |
| **license text and copyright notices** with every copy | nearly all, `postfix-init` with the Go library too | **not touched.** The image holds no license file at all [probe: no path with "licen", "copying" or "notice"] |

So the links make the source easy to find, answer the most common question, and are more than most images offer. They do not make the image fully compliant. The larger gap is the last row.

## Limits

- The links point to servers of the Alpine project. If they move, old release notes keep the old address.
- Releases that exist already are not changed. There are none today.

## Decision

Decided by the user on 2026-12-27. **Links only for now.** So the last row of the table above stays open: the image and the releases hold no license texts, and no source archive of our own.

For a later phase, if there is one: the texts are not in Alpine's packages (`postfix-doc` and `cyrus-sasl-doc` have them, `gcc-doc`, `musl-doc` and `mariadb-connector-c-doc` do not [probe]), so they would have to come from the source
archives. They could go into the image, which needs the user's approval, or beside it into each GitHub release, together with an archive of recipes, patches and sources.
