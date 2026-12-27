# Improvements, phase 6: vulnerabilities that were reviewed and do not affect this image

[Index](improvements-plan.md), item 7. Adds `tests/findings.py`, its unit tests and an empty list, changes test t26, one line of the workflow, and texts. The image does not change. Independent of the other phases.

> **This changes an earlier decision of yours.** Decision 5 of the [release workflow](release-workflow-plan.md) says: any critical or high finding stops the publication, with or without a fixed
> version, and its phase 2 adds "no ignore list: either would be an exception that you did not ask for" ([p2](release-workflow-p2-prebuilt-tests-plan.md)). This phase adds such an exception, for single findings that you
> reviewed and committed. **With the empty list that it ships, everything blocks exactly as today.**

**Goal:** a finding that does not affect this image can be recorded with a reason and an end date. Until that date it no longer blocks.

## Today

| What | Where |
|---|---|
| critical and high findings and secrets fail t26 | `tests/run.py:30`, `:1291-1293`, `:1318-1319` |
| a failed check fails the run, and `publish` needs the tests | `tests/run.py:1675`, `release-image.yml:135` |
| the only ways out are a fixed package, or a commit that changes the test | decision 5 |

One such finding also holds back a new Postfix that fixes something worse.

## The list

`tests/accepted-findings.json`, shipped as `[]`. One entry:

```json
[
  {
    "id": "CVE-2026-12345",
    "package": "libcrypto3",
    "reason": "Only in the QUIC server. Nothing in the image opens a QUIC listener.",
    "expires": "2027-01-20"
  }
]
```

| Rule | Why |
|---|---|
| exactly these four fields, none empty | no entry without a reason or an end |
| matches **id and package** | the same CVE in another package needs its own look |
| no version | a new revision `-r1` of the package does not make the reason wrong, and would block a release for nothing. The end date brings the entry back for review |
| `expires` is the last day it counts, at most 30 days away | a permanent exception cannot be written. The scan of the day after blocks again |
| `id` must look like `CVE-…`, `GHSA-…`, `ALPINE-…` or `GO-…` | no wildcards; the id of a *secret* finding cannot be listed, and secrets always block |
| a file with a mistake counts as an error, not as an empty list | the test fails and names the entry |

**Why not Trivy's own ignore file or a VEX file?** Trivy's `.trivyignore.yaml` has the same fields (`id`, `purls`, `statement`, `expired_at`), but reason and end date are optional there, and the format is marked experimental
([doc](https://trivy.dev/docs/latest/guide/configuration/filtering/)). Checking both would need a YAML reader, which Python does not bring along. OpenVEX has no end date. The scan itself also stays complete this way: the findings
are printed, and only the decision changes.

## Changes

`tests/findings.py`, standard library only. `BLOCKING_SEVERITIES` and `blocking_findings` move there from `run.py`:

```python
BLOCKING_SEVERITIES = ("CRITICAL", "HIGH")
FIELDS = {"id", "package", "reason", "expires"}
MAX_DAYS = 30  # an acceptance has to be looked at again after this time
VULNERABILITY = re.compile(r"(CVE|GHSA|ALPINE|GO)-[A-Za-z0-9-]+")

class FindingsError(Exception):
    """The list of accepted findings is not usable. Nothing in it counts then."""

def accepted(text, today):
    """The acceptances in force, as {(id, package): entry}, and the expired entries."""

def blocking(findings, valid):
    """Ids of the critical and high findings nobody accepted. A secret has no VulnerabilityID and cannot be accepted."""
    return [f.get("VulnerabilityID") or f["RuleID"] for f in findings if f["Severity"] in BLOCKING_SEVERITIES
            and not (f.get("VulnerabilityID") and (f["VulnerabilityID"], f["PkgName"]) in valid)]
```

`t26` (`tests/run.py:1296-1322`) reads the list before the scan, with today's date in UTC, and prints after the findings:

```
    ACCEPTED CVE-2026-12345 libcrypto3 until 2027-01-20: Only in the QUIC server. …
    EXPIRED  CVE-2026-99999 musl since 2027-01-01
    UNUSED   CVE-2026-88888 zlib: the scan no longer reports it, remove the entry
```

`EXPIRED` and `UNUSED` are notes. An expired entry blocks only if the finding is still there.

`release-image.yml:50`: `python3 tests/test_findings.py` runs with the other two unit test files, so a broken list stops the run after seconds and not after the tests. The daily run sees it too.

## Tests

`tests/test_findings.py`. What the prototype printed on 2026-12-27 for CVE-2026-1 in `libcrypto3`, accepted until 2027-01-26, with the same CVE in `libssl3`, another critical one, a secret and a medium finding in the scan:

```
empty list       blocks ['CVE-2026-1', 'CVE-2026-1', 'CVE-2026-2', 'key'] expired 0
30 days away     blocks ['CVE-2026-1', 'CVE-2026-2', 'key'] expired 0
its last day     blocks ['CVE-2026-1', 'CVE-2026-2', 'key'] expired 0
the day after    blocks ['CVE-2026-1', 'CVE-2026-1', 'CVE-2026-2', 'key'] expired 1
too_long         refused: CVE-2026-1: 2027-01-27 is more than 30 days away
no_reason        refused: an entry needs exactly ['expires', 'id', 'package', 'reason'], none empty: …
no_expiry        refused: an entry needs exactly ['expires', 'id', 'package', 'reason'], none empty: …
bad_date         refused: CVE-2026-1: Invalid isoformat string: 'soon'
twice            refused: listed twice: ('CVE-2026-1', 'libcrypto3')
secret           refused: not a vulnerability id: key
wildcard         refused: not a vulnerability id: *
text             refused: not JSON: …
object           refused: not a list
```

Each line becomes a test, and one more reads the real `tests/accepted-findings.json` with today's date. The two controls in t26 (`tests/run.py:1320-1322`) stay and use the new function.

**The whole path, once by hand**, because today's image has no finding: tag as `postfix-image:test` an image whose `/lib/apk/db/installed` names an old OpenSSL, as in
[release-workflow-p2](release-workflow-p2-prebuilt-tests-plan.md), then `NXT_PREBUILT=1 tests/run.sh t26`:

| List | Expected |
|---|---|
| `[]` | FAIL, names the findings |
| an entry for each of them | `ACCEPTED` lines, 0 failed checks |
| the same with yesterday's date | FAIL again |

## Texts

- `README.md:120`: "a critical or high finding blocks the release, also when no fixed package exists yet, unless it is listed in `tests/accepted-findings.json` with a reason and an end date".
- `SECURITY.md` (phase 9), if it exists: a link to the list, for people whose scanner reports the same.
- `CLAUDE.md`: only the user adds, extends or changes an entry. Claude proposes the text and does not write it into the file.
- A line under "Differences" of `release-workflow-plan.md`, and one in its phase 2.

## Limits

- Whether a reason is right, and who wrote the entry, is not checked by anything. The commit and its author are the record. Today only one account can write to the repository [probe, one collaborator].
- A user's own scanner still reports the finding. Publishing the list as a signed VEX statement would help there; it is possible after phase 5 (`actions/attest` takes any statement type), and not planned.
- A finding that lasts needs a new look and a commit every 30 days. An entry that ends stops releases on a day when nobody changed anything. The heartbeat does not notice (phase 4), GitHub's mail for a red run does.
- `tests/run.sh` of a developer uses the same list.

## Decisions

Decided by the user on 2026-12-27.

1. **Exceptions are allowed**, as described. The list starts empty.
2. **An entry counts for at most 30 days** (`MAX_DAYS`). Extending it is a new commit with a new date.
3. **Only the user adds an entry**, in a commit of its own. Everybody else, Claude included, proposes the text.
