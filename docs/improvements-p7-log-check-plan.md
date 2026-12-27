# Improvements, phase 7: unexpected complaints in Postfix's log fail the tests

[Index](improvements-plan.md), item 4. Changes `tests/run.py` only, and texts. The image does not change. Independent, but best before phase 8.

**Goal:** the suite fails when Postfix logs a warning, an error, a fatal error or a panic that no test expects.

## Today

| What | Where |
|---|---|
| the log of each container is read before it is removed, but only to look for test passwords later | `tests/run.py:218-220`, `:1634-1639` |
| `warnings_in_log()` finds the lines with `WARNING:` that `postfix-init` prints about overrides, nothing from Postfix | `:279-280` |
| single tests look for one message each: "is locked", "status=bounced", "Hostname verification failed" | `:1523`, `:670`, `:1428` |

A daemon that dies and is started again by `master` is invisible, as long as the client gets its answer.

## What the log really holds

I ran 19 of the 33 tests, in two parts and with a copy of the suite that saved the log of every container (93 containers, PostgreSQL; missing are t04, t06, t07a, t08, t09, t19, t19a, t21, t23, t25, t26, t29, t30 and
t31) [probe]. The patterns of the table below gave:

```
allowed lines 302
allowances never used []
UNEXPECTED t17 {'postfix/qmgr[N]: fatal: scan_dir_push: open directory deferred: No such file or directory': 1,
                'postfix/master[N]: warning: process /usr/libexec/postfix/qmgr pid N exit status N': 1,
                'postfix/postscreen[N]: warning: cannot connect to service private/smtpd: No such file or directory': 1}
```

- 302 complaints were caused on purpose. Only t10 has fatal ones among them: `no SASL authentication mechanisms` while the login server is stopped.
- t01, t05, t07, t11, t13, t18, t24 and t28 had none at all.
- **The three lines of t17 are a mistake of the test, not of Postfix.** Its control deletes the queue directory while Postfix still runs on it (`tests/run.py:878`, second round). The suite never noticed. Fix: `remove_postfix()`
  before that line, and before the last clean-up (`:892`), which has the same order.

## The check

One pattern for the lines of Postfix, with or without the time stamp (before `postlogd` runs there is none):

```python
# A complaint of Postfix itself. Text that a server or client sent is not at this place in the line.
COMPLAINT = re.compile(r"^(?:\w{3} [ \d]\d [\d:]{8} \S+ )?(postfix\S*: (?:warning|error|fatal|panic): .*)$", re.M)


def complaints(log, allowed):
    """Warnings, errors, fatal errors and panics of Postfix that no pattern allows."""
    return [line for line in COMPLAINT.findall(log) if not any(re.search(pattern, line) for pattern in allowed)]
```

The expected complaints are in one table beside `ACCOUNT_TESTS` (`:1563`), with a comment for each:

```python
OLD_TLS = r"TLS library problem: .*(unsupported protocol|alert protocol version)"  # a client or server with TLS 1.1
EXPECTED_COMPLAINTS = {
    t02: (r"SASL \S+ authentication failed",),                                 # wrong password, inactive token
    t03: (r"request longer than \d+", r"SASL XOAUTH2 authentication failed: Invalid base64 data"),  # the control
    t10: (r"(connect to|problem talking to server|host or service) .*(Connection refused|No such file or directory"
          r"|Address not available|not found: Name does not resolve)",         # milter, policy service, names
          r"SASL: Connect to Dovecot auth socket .* failed", r"fatal: no SASL authentication mechanisms",
          r"smtpd pid \d+ exit status 1|smtpd: bad command startup", r"dnsblog_query: lookup error"),
    t10a: (r"connect to \w+ server", r"virtual_mailbox_domains.* (table lookup problem|lookup failure)"),
    t12: (r"connect to Milter service .*(Address not available|Connection refused)", r"host or service peers:\d+ not found"),
    t14: (r"SASL authentication failure: No worthy mechs found",),             # no password to an unverified relay
    t15: (OLD_TLS,),
    t16: (r"rate limit exceeded", r"queue file size limit exceeded", r"mail_stream_cleanup: close error"),
    t20: (OLD_TLS,),
    t22: (r"TLS library problem: .*PEM routines", r"error loading private keys and certificates"),
    # and what the full runs of step 2 show
}
```

- **When:** `judge_log(allowed)` collects the complaints of the current container. It is called from `remove_postfix()`, through which every start goes, and at the end of each test in `main()` (`:1656-1665`). It remembers the
  container id, so none is counted twice; a container that was restarted is judged once, with its whole log.
- At the end of each test one check: `nothing unexpected in Postfix's log`, or `FAIL` with the number and the first three lines. One line per test, not per container.
- One place goes around `remove_postfix()`: the `docker rm` in t30 (`:1459`). It becomes `remove_postfix()`.
- **An expected complaint that does not appear is only printed** ("not seen: …"), it does not fail the test. Several depend on timing. Tests that rely on a message check it themselves, as today.
- Lines of `postfix-init` are not covered. It repeats messages of a trial run behind its own name (`postfix-init: … trial run failed: postfix/smtpd: fatal: …`), which t19 provokes; t20 checks that it prints no
  warning without an override (`:1106-1107`).

## Showing that it can fail

| Control | Where | Expected |
|---|---|---|
| made-up lines: panic with a time stamp, fatal without one, error of `submission/smtpd` | new test t32 | found, all three |
| a server's reply that contains "warning: fatal:", a line of `postfix-init`, `status=deferred` | t32 | not found |
| a real one: `POSTFIX_RATE_MSG_PER_MIN=2` and four messages, as in t16, nothing allowed | t32 | at least one complaint is found |
| the same with the pattern of t16 | t32 | none is left |
| by hand, once: remove the entry of t16 from the table, `tests/run.sh t16` | shell | `FAIL nothing unexpected in Postfix's log: …`, exit 1 |

The first two rows ran with the prototype:

```
1 Dec 27 10:14:18 mx postfix/smtp[101]: panic: x
1 postfix/master: fatal: x
1 Dec  7 10:14:18 mx postfix/submission/smtpd[7]: error: x
0 Dec 27 10:14:18 mx postfix/smtp[101]: A1: to=<a@b>, status=deferred (host said: 451 warning: fatal: x)
0 postfix-init: service smtpd/pass: trial run failed: postfix/smtpd: fatal: x
0 postfix-init: WARNING: x may weaken y
```

## Found on the way: a check in t22 that can pass for the wrong reason

The last check of t22, "smtpd that dies at connect: unhealthy" (`:1190-1193`), waits for the state `unhealthy`. The tests ask for the health every 3 seconds with a start period of 2 (`:192-193`), and a start takes 8 to 10
seconds on this host. So the container is "unhealthy" while it is still starting, and the check is satisfied before `smtpd` was ever asked. The reason it prints tells:

```
this host, 2026-12-27:   postfix-init: no port 25 listener was configured
GitHub, 2026-12-26:      postfix-init: 127.0.0.1:25: waiting for 220: EOF
```

Only the second one is the case that the test means. Change: wait until the health output contains `waiting for 220`. Then this container also logs `smtpd`'s fatal error and `master`'s "bad command startup", which go into
the table. The product is not affected: the image itself checks every 30 seconds and allows 20 for the start (`Dockerfile:45`).

## Steps

1. The changes in t22 and t17.
2. `COMPLAINT`, `complaints`, `judge_log` and t32, with an empty table. One full run per database (`NXT_DATABASE=…`), in the background. It fails, and its output is the inventory.
3. Each complaint: is it caused by the test on purpose? Then an entry with a comment. If not, it is a **finding**: stop, show it to the user and let them decide (see the decision).
4. All four databases again. Then the controls above.

## Verify

`NXT_PREBUILT=1 tests/run.sh t16 t32` after step 3: `0 failed check(s)`. The full suite of every database: the same, and no "not seen" that appears on every run. **Not run:** anything of the changed suite; the numbers above come
from saved logs and a separate script.

## Texts

- `README.md`, "What is tested before a release": "every line of Postfix's log is checked: a warning that no test expects fails the run".
- `CLAUDE.md`, "Tests": a new test that causes warnings needs an entry in `EXPECTED_COMPLAINTS`.

## Limits

- An entry counts for the whole test, also for the parts where the complaint would be wrong. An entry for each start would be more exact and spread over 33 tests.
- What Postfix logs without one of the four words is not seen, for example `status=bounced` or `lost connection`.
- A new Postfix version that words a warning differently, or adds one, stops the release until somebody has read it. That is the purpose, and it will cost time now and then.
- A rare complaint that depends on the speed of the runner makes a run red for no good reason. The log names the line.

## Decision

Decided by the user on 2026-12-27. **A warning that is neither wanted nor harmful is decided with the user, each one by itself.** There is no list of warnings that are allowed in every test, and nobody adds an entry for such a line to `EXPECTED_COMPLAINTS` alone:
users see the same line in their logs. The possible answers are to change the configuration until it is gone, or to allow it with a comment that says why. The same holds later, when a new Postfix version brings a new warning.
