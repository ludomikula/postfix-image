# Security policy

## Report a vulnerability

Please do not open a public issue. Use
[Report a vulnerability](https://github.com/ludomikula/postfix-image/security/advisories/new):
the report is private, not shown to the public. You need a GitHub account.

Helpful: the digest of the image that is affected, the output of `check`, the
parts of your overrides that matter, and what happens compared with what should
happen. Remove passwords and addresses from everything you send, also from
overrides and lookup files. For the digest, in the directory of your Compose
file:

```sh
docker image inspect --format '{{index .RepoDigests 0}}' "$(docker inspect --format '{{.Image}}' "$(docker compose ps -aq postfix)")"
```

This project is maintained by one person in their spare time. There is no
guaranteed response time.

## What belongs here

- the start-up program `postfix-init` in `init/`
- the configuration it writes, for example an open relay, a login without TLS, or
  a check that can be passed by
- what is in the image and with which rights it runs (`Dockerfile`,
  `assemble.sh`, `prepare-host.sh`)
- the release workflow in `.github/` and `ci/`
- a vulnerability that [`tests/accepted-findings.json`](tests/accepted-findings.json)
  wrongly lists as not affecting this image

## What belongs elsewhere

- **Postfix, OpenSSL and the other programs and libraries that come from Alpine
  Linux:** to the project that writes them. The image takes them unchanged and has
  no patches of its own.
- **A package for which the latest stable Alpine release already has a fix:** the
  next weekly run picks it up. If that did not happen after a week, an issue is
  fine that names only the package and the version with the fix. How the image
  can be attacked belongs in a private report.
- **What an override of yours changes:** see
  [What you take over](README.md#what-you-take-over) in the README.

## Supported versions

Only the image that `latest` shows. Fixes come with a new build; older builds are
not updated.
