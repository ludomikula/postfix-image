# Improvements, phase 9: how to report a vulnerability

[Index](improvements-plan.md), item 9. Adds `SECURITY.md`, a link in the README, and one setting on GitHub that only you can make. No code. Independent; can go first.

**Goal:** somebody who finds a hole in this image has a private way to say so, and knows which reports belong elsewhere.

## Today

- The repository has no `SECURITY.md` [probe, community profile: license and README only].
- GitHub's private vulnerability reporting is off [probe, 2026-12-27]:

  ```
  $ gh api repos/ludomikula/postfix-image/private-vulnerability-reporting
  {"enabled":false}
  ```

- So the only way is a public issue.

## The setting (you, once)

Settings, "Advanced Security", "Private vulnerability reporting": Enable ([doc](https://docs.github.com/en/code-security/how-tos/report-and-fix-vulnerabilities/configure-vulnerability-reporting/configure-for-a-repository)). Or:

```sh
gh api -X PUT repos/ludomikula/postfix-image/private-vulnerability-reporting
```

**Before `SECURITY.md` is pushed**, because the link in it leads nowhere useful while the setting is off. GitHub tells you about a report only if you watch the repository for all activity or for security alerts and have
mail notifications on; check that at the same time.

## `SECURITY.md`

At the top level, where GitHub shows it under "Security". No name and no mail address in it. Proposed text:

```markdown
# Security policy

## Report a vulnerability

Please do not open a public issue. Use
[Report a vulnerability](https://github.com/ludomikula/postfix-image/security/advisories/new):
only the maintainer can read it. You need a GitHub account.

Helpful: the digest of the image (`docker image inspect --format '{{index .RepoDigests 0}}' ludomikula/postfix`),
the output of `check` **without** passwords and addresses, your overrides, and what happens
compared with what should happen.

This project is maintained by one person in their spare time. There is no guaranteed response time.

## What belongs here

- the start-up program `postfix-init` in `init/`
- the configuration it writes, for example an open relay, a login without TLS, or a check that can be passed by
- what is in the image and with which rights it runs (`Dockerfile`, `assemble.sh`, `prepare-host.sh`)
- the release workflow in `.github/` and `ci/`

## What belongs elsewhere

- **Postfix, OpenSSL and the other programs in the image:** to the project that writes them.
  The image takes them unchanged from Alpine Linux and has no patches of its own.
- **A package for which Alpine already has a fix:** the next weekly run picks it up. An issue is
  fine if that did not happen after a week.
- **What an override of yours changes:** see "What you take over" in the README.

## Supported versions

Only the image that `latest` shows. Fixes come with a new build; older builds are not updated.
```

## README

A line above "License": "Report a vulnerability privately: see [SECURITY.md](SECURITY.md)." If phase 6 is done, the policy also names `tests/accepted-findings.json`.

## Verify

| Check | Expected |
|---|---|
| `gh api repos/ludomikula/postfix-image/private-vulnerability-reporting` | `{"enabled":true}` |
| `grep -nE '[A-Za-z0-9._-]+@[A-Za-z0-9.-]+\.[a-z]+' SECURITY.md` | nothing, exit 1 |
| the "Report a vulnerability" link, opened with **another account** or signed out | the form, or the login page; not a 404. The page answers a script with 200 even today with the setting off [probe], so a script cannot tell |
| one test report, closed again | a notification arrives. This is the only proof that somebody is listening |
| the commands and links in the text | run and opened once |

There is nothing to test by program, and no guard that could fail: it is a text and a setting.

## Limits

- Reporters need a GitHub account. There is no other way, on purpose.
- The "weekly run" in the text must match phase 1, the last section the release tags of the README. Read both when either changes.
- If the setting is switched off later, the text is wrong and nothing notices.

## Decisions

Decided by the user on 2026-12-27.

1. **No response time is promised.** The text says so.
2. **GitHub's private reporting is the only way to report.** No mail address and no other contact in the file. You switch it on before `SECURITY.md` is pushed (see "The setting").
