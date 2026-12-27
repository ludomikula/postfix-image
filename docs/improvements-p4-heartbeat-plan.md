# Improvements, phase 4: an alarm when the daily run stops

[Index](improvements-plan.md), item 6. Adds `ci/heartbeat.sh`, one job in `release.yml`, tests and texts. Independent of every other phase.

**Goal:** healthchecks.io hears from the daily run and raises the alarm when it no longer does. The address of the monitor is an optional repository secret; without it nothing is sent.

## Today

- A red run is reported by GitHub to the person who last changed the `cron` line. **No run at all is reported by nobody.** GitHub switches schedules off after 60 days without repository activity
  (`README.md:103-105`), and the user decided not to keep them alive artificially ([release-workflow-plan](release-workflow-plan.md), decision 3). This phase does not change that decision, it makes the effect visible.
- It is not only a theory. `release.yml` is active on `main` since 2026-12-26 18:57 UTC. On 2026-12-27, a Sunday, both schedules passed (04:17 and 05:47 UTC) and at 10:11 UTC there was no scheduled run
  [probe, `gh run list`]:

  ```
  workflow_dispatch	2026-12-27T09:11:13Z	completed	success	f0d6dd4
  workflow_dispatch	2026-12-26T18:58:17Z	completed	success	15eef9d
  ```

  The reason is unknown. GitHub may delay or drop scheduled runs; if none has appeared by 2026-12-28, look into it before this phase.

## `ci/heartbeat.sh`, executable

```sh
#!/bin/sh
# Pings the monitor named in HEARTBEAT_URL. Sends no data. Without the variable it does nothing.
#   HEARTBEAT_URL=https://... ci/heartbeat.sh
set -eu
[ -n "${HEARTBEAT_URL:-}" ] || { echo "HEARTBEAT_URL is not set, nothing to ping"; exit 0; }
answer=$(curl -sS --fail --proto '=https' --max-time 15 --retry 4 --retry-all-errors --user-agent heartbeat "$HEARTBEAT_URL")
# healthchecks.io answers 200 for an address it does not know.
case $answer in *"not found"*) echo "the monitor does not know this address" >&2; exit 1 ;; esac
echo "pinged"
```

- **What is sent:** a GET without a body, the user agent `heartbeat`, and nothing else. The monitor sees the time and the address of the GitHub runner. No repository name, no run number, no person.
- The address is a secret because whoever knows it can keep the monitor quiet. GitHub masks secrets in the log. Redirects are not followed.
- Only `https`.

## The job, at the end of `release.yml`

```yaml
  # Tells a monitor that the daily run went well. The monitor raises the alarm when this stops.
  heartbeat:
    needs: release
    if: github.event.schedule == '17 4 * * *'
    runs-on: ubuntu-24.04
    timeout-minutes: 5
    steps:
      - uses: actions/checkout@3d3c42e5aac5ba805825da76410c181273ba90b1 # v7.0.1
        with:
          persist-credentials: false
      - run: ci/heartbeat.sh
        env:
          HEARTBEAT_URL: ${{ secrets.HEARTBEAT_URL }}
```

| Run | Ping |
|---|---|
| daily, nothing to do, or published | yes |
| daily, any job red | no: `needs: release` skips the job |
| weekly, or started by hand | no. A run by hand must not hide a dead schedule |
| schedule switched off, GitHub down, repository gone | no, and this is the point |

It is in `release.yml` and not in the reusable workflow, because the schedule belongs to the caller. The secret goes to this job only.

**A failed ping makes the run red.** The image is published by then, nothing depends on this job. If it were only a warning, a mistyped address would stay unnoticed: a check at healthchecks.io that has never
been pinged is in the state "new" ([doc](https://healthchecks.io/docs/)), and that such a check never alerts is what I assume, the page does not say it.

## Setting it up (goes into the README)

1. Create a check at [healthchecks.io](https://healthchecks.io) with a period of one day and a grace time of 6 hours, and an alert that reaches you. The grace time is that long because GitHub may start a scheduled run late, and a run that
   publishes takes 30 minutes (measured: 29 to 31).
2. `gh secret set HEARTBEAT_URL` and paste the ping address of the check (`https://hc-ping.com/…`).
3. After the next daily run the check must show a ping. Until then it is not known to work.

## Tests

`ci/test_scripts.py`, new cases with a stand-in for `curl` on `PATH`, which records its arguments and answers what the case asks for:

| Case | Expected |
|---|---|
| no variable; empty variable | exit 0, `curl` is not called |
| answer `OK` | exit 0, exactly one call, with this address and `--proto =https`, and without `--data` |
| answer `OK (not found)` | exit 1 |
| `curl` fails | exit 1 |
| every case | the address does not appear in the output of the script |

## Verify

Ran with the prototype, real `curl`:

```
- unset
HEARTBEAT_URL is not set, nothing to ping
exit 0
- http
curl: (1) Protocol "http" not supported or disabled in libcurl      (five times)
exit 1
- unknown check, https://hc-ping.com/00000000-0000-4000-8000-000000000000
the monitor does not know this address
exit 1
```

The changed `release.yml` passes actionlint (`exit 0`). The two places with the daily `cron` text must stay equal, like those of the weekly one:

```sh
test "$(grep -cF '17 4 * * *' .github/workflows/release.yml)" -eq 2; echo "exit $?"    # exit 0; today it is 1, exit 1
```

If only one is changed, the job never runs and the monitor alerts, so this mistake is noticed in any case. **Not run:** a ping that arrives, and the job on GitHub.

## Texts

`README.md`, "Release schedule": the four lines of the setup, and at `:103` "with `HEARTBEAT_URL` set, a monitor reports this". The secret is optional and only for whoever runs the workflow. `CLAUDE.md`: the
script in the list of `ci/`.

## Limits

- Says that the daily run ended well, not that the image is good. A weekly run that is red because of a vulnerability finding does not stop the pings; GitHub's own mail reports it.
- Tells nothing about why.
- If the monitoring service itself is down, nobody notices anything, and a red heartbeat job appears here.

## Decisions

1. Decided by the user on 2026-12-27. **The service is healthchecks.io.** The script itself takes any `https` address that answers a GET, so another service needs only another secret. What an account costs or includes today is UNVERIFIED.
2. **A red weekly run does not stop the pings.** Not asked separately; this is the plan's own proposal, kept. The pings come from the daily run alone, and GitHub mails about red runs. If you want an alarm for the weekly run
   too, it takes a second check with a period of a week and a second secret.
