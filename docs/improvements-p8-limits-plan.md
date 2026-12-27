# Improvements, phase 8: tested limits for processes, memory and mounts

[Index](improvements-plan.md), item 8. Changes the README's Compose example, `tests/run.py`, one new file for the tests, and a comment in `prepare-host.sh`. The image does not change. Better after phase 7, which makes the warnings
of a limit that is too low visible in every test.

**Goal:** the README recommends a process limit, a memory limit and mount options, and the whole suite runs with exactly these.

## Today

- The Compose example (`README.md:182-205`) and `run_args` (`tests/run.py:187-215`) have the same hardening: read-only root, no new privileges, three capabilities, a tmpfs of 1 MB. Neither has a limit for processes or memory, so a flood
  of connections can take the memory of the host.
- `/etc/postfix` is **already** mounted `noexec,nosuid,nodev`, because Docker adds these to every tmpfs [probe]:

  ```
  $ docker run --rm --tmpfs /etc/postfix:size=1m,mode=755 alpine:3.25.1 grep /etc/postfix /proc/mounts
  tmpfs /etc/postfix tmpfs rw,nosuid,nodev,noexec,relatime,size=1024k,mode=755,inode64 0 0
  ```

- The queue and data directories are bind mounts. They take the options of the host's file system, usually without `noexec`, and are the only places in the container where a file can be written and run.

## What Postfix needs

Measured on this host with Postfix 3.11.8-r0 [probe]. "Session" is a client that is held in the middle of `DATA`; 100 of them on port 2525 and 100 on the services socket, which is the limit of 100 processes for each.

| Limits | Load | Processes (peak) | Memory (peak) | Result |
|---|---|---|---|---|
| none | start only | 62 | 46 MB | runs. The peak is the trial run of every daemon; afterwards 3 processes and 4 MB |
| none | 200 sessions of 1 MB | 423 | 825 MB, of it 545 MB held by processes | all accepted but one (`421`) |
| **1024 processes, 1 GB** | 200 sessions of 5 MB | 425 | 1024 MB, of it 547 MB held by processes | the same, nothing killed: the kernel gives file cache back |
| 80 processes | 120 sessions of 16 kB | 86 | 123 MB | 94 accepted, 26 timed out. `master_spawn: fork: Resource temporarily unavailable -- throttling` |
| 48 MB | the same | 67 | 48 MB | 10, later 24 processes killed; 21 accepted, the rest failed. `bad command startup -- throttling` |
| 40 processes | start only | - | - | does not start; `postfix-init` ends with a Go stack trace |
| 24 MB | start only | - | - | does not start **and logs nothing** |

In 60 containers of the ordinary suite the peaks were 75 processes and 50 MB.

So a session costs about **2 processes and 2.7 MB**. The three public listeners can hold 100 sessions each: about 620 processes and 820 MB. The deliveries come on top, up to 100 `lmtp` and 100 `smtp`. If all six listeners are full, 1200 processes.
When a limit is reached, Postfix waits a while and tries again (`master_spawn.c:175-178` [source]), so mail is delayed, not lost; a killed process of an open session costs that session.

## Changes

**README, Compose example** and `run_args`, the same values:

```yaml
    tmpfs: ["/etc/postfix:size=1m,mode=755,noexec,nosuid,nodev"]
    pids_limit: 1024
    mem_limit: 1g
    memswap_limit: 1g                 # no swap: a slow mail server is worse than a refused client
```

The tmpfs options change nothing with Docker. They are written out for other runtimes and for the reader.

In `tests/run.py`, constants beside `CAPABILITIES` (`:94`):

```python
PIDS_LIMIT, MEMORY_LIMIT = "1024", "1g"  # as in the README's Compose example; t33 compares them
TMPFS_ETC = "/etc/postfix:size=1m,mode=755,noexec,nosuid,nodev"
```

and in `run_args`: `--pids-limit`, `--memory`, `--memory-swap`. Every container of every test then runs with them.

**Below the example**, a paragraph: what the limits allow, what the log says when one is reached (the two messages above), that `default_process_limit` in an override is the way to lower the need, and that a container which ends without any log line had too little memory.

**Host directories: `noexec` is a matter of the host.** Compose cannot do it. A `volumes:` entry has no such option, and the known way around it, a named volume with `o: bind,noexec,nosuid,nodev`, is accepted
and **silently ignored** [probe]:

```
$ docker volume create v --driver local -o type=none -o device=/some/dir -o o=bind,noexec,nosuid,nodev
$ docker run --rm -v v:/b alpine:3.25.1 sh -c 'grep " /b " /proc/mounts; /b/x'
/dev/sdf2 /b ext4 rw,relatime 0 0
executed
```

What works is a mount on the host, which every bind mount made from it inherits [probe, in a user namespace: `Permission denied` for a program in the directory and in a second bind mount of it]. So the README gets, as an optional step after `prepare-host.sh`:

```
# /etc/fstab
/srv/mail/queue /srv/mail/queue none bind,noexec,nosuid,nodev 0 0
/srv/mail/data  /srv/mail/data  none bind,noexec,nosuid,nodev 0 0
```

`prepare-host.sh` only creates directories and keeps doing only that; its header comment names the option. Mounting, or editing `/etc/fstab`, from a script that people run as root once is more than it promises.

Postfix works that way. With queue and data on `noexec` volumes, on this host [probe]:

```
/var/spool/postfix exit 126 /bin/sh: line 0: /var/spool/postfix/x: Permission denied
/var/lib/postfix exit 126 /bin/sh: line 0: /var/lib/postfix/x: Permission denied
/etc/postfix exit 126 /bin/sh: line 0: /etc/postfix/x: Permission denied
queued True delivered True          no warning in the log
control, plain bind mount: exit 127 x: applet not found          the copied BusyBox ran and did not know its name
```

What it is worth: the image has no shell, the root file system is read-only and `no-new-privileges` is set. With `noexec` on these two, nothing that can be written in the container can be run.

## Tests

New test **t33**, in `ONCE`, with a small client `tests/hold.py` that opens N sessions, stops in the middle of `DATA`, and finishes on time. The counters are read inside the container (`shell_image()`), from `/sys/fs/cgroup/memory.events`
and `pids.events`; both files are there [probe].

| Case | Expected |
|---|---|
| the values in the README's YAML block and the constants | equal. Control: another number in the text is noticed |
| 100 sessions on 2525 and 100 on the socket, with the limits of the example | at least 198 accepted, `oom_kill 0`, `pids.events max 0`, `master` runs |
| control: `--pids-limit 80`, 120 sessions | `pids.events` above 0 and the `fork` message |
| control: `--memory 48m`, 120 sessions | `oom_kill` above 0 |
| queue and data on `noexec` volumes | a message goes in and is delivered; a program copied to each of the three writable places does not run: "Permission denied" |
| control: queue and data as in the other tests | the copied program runs |

The `noexec` volumes are of the type tmpfs with `o=noexec,nosuid,nodev`, which Docker does respect [probe]. They must be mounted with `:nocopy`: otherwise Docker copies the owner of the image's empty
directory onto them, and `postfix-init` refuses `/var/lib/postfix` with "has owner 0:0, expected 10025" [probe]. The suite cannot mount on the host, so the two lines of `/etc/fstab` stay untested there.

`EXPECTED_COMPLAINTS` (phase 7) gets an entry for t33: `has reached its process limit`, `STRESS_README`, `to avoid this condition`, `fork: Resource temporarily unavailable`, `bad command startup`, `cleanup socket: unexpected EOF`.

## Verify

`tests/run.sh t33 t01 t24`, then a full run of every database, because every container changes. On a host with the two mounts: `grep /srv/mail /proc/mounts` and one delivered message. **Not run:** t33 itself. The numbers above come from a
script that used the helpers of `tests/run.py`.

## Texts

`README.md`: the example, the paragraph, the optional step, `:471` in the table of mounts. `CLAUDE.md`, "Changes that span files": a limit is in the README and in `tests/run.py`.

## Limits

- Measured on one host with Docker 29 and cgroups 2. Without cgroups 2 the limits work, but the counters that the test reads have other names.
- The memory of a session was measured without TLS and with one recipient. TLS costs more; how much is not measured. t33 should print it once for port 587.
- The healthcheck runs inside the same limits: at the process limit it can fail, and the container becomes "unhealthy" while it still takes mail. Compose does not restart a container for that.
- A deployment that raises `default_process_limit` must raise both limits.
- The limits protect the host, not Postfix: a client with enough addresses can still use up all 100 processes of port 25.

## Decisions

Decided by the user on 2026-12-27.

1. **1024 processes and 1 GB** in the example and in the tests. That covers the three public listeners at their limit with little to spare. The README gives the numbers per session beside it, for whoever needs more or less.
2. **`noexec` on the host is an optional step** in the README. The image starts and works without it, and neither `prepare-host.sh` nor `postfix-init` asks for it.
