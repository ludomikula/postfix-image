# Postfix image

A hardened Postfix on `scratch`, published as
[`ludomikula/postfix`](https://hub.docker.com/r/ludomikula/postfix).

## Contents

- [About](#about)
- [Quick start](#quick-start)
- [Release schedule](#release-schedule)
- [What is tested before a release](#what-is-tested-before-a-release)
- [Image internals](#image-internals)
- [Configuration](#configuration)
  - [PostgreSQL](#postgresql)
  - [MySQL and MariaDB](#mysql-and-mariadb)
  - [SQLite](#sqlite)
  - [The other peers](#the-other-peers)
- [Environment variables](#environment-variables)
- [Startup checks and health checks](#startup-checks-and-health-checks)
- [Ports, sockets and mounts](#ports-sockets-and-mounts)
- [Rootless Docker](#rootless-docker)
- [Overrides](#overrides)
- [DNS records and blocklists](#dns-records-and-blocklists)
- [Operation](#operation)
- [Limits](#limits)
- [Developing](#developing)
- [License](#license)

## About

A mail server container that does one thing: it runs Postfix, with no shell, no
package manager and no other service in the image.

- Receives internet mail on 25 and takes logged-in submission on 587 and 465.
- Looks accounts, aliases and sender permissions up in PostgreSQL, MySQL, MariaDB
  or SQLite.
- Needs a login server (Dovecot protocol), a milter that checks every received
  message, and an LMTP server for delivery. These are separate containers.
- Sends outbound mail directly or through a relay.
- Optionally takes mail from local services without a login, over TCP or a UNIX
  socket. Those listeners are off by default.
- Is configured with environment variables, and checks the whole configuration
  before Postfix starts.

It does not store mailboxes, filter spam or sign mail: the LMTP server and the
milter do that.

## Quick start

A default start needs:

| What | Details |
|---|---|
| variables | `POSTFIX_HOSTNAME`, `POSTFIX_POSTMASTER`, `POSTFIX_DB_URI`, `POSTFIX_LMTP_TARGET`, `POSTFIX_MILTER_TARGET`, `POSTFIX_SASL_TARGET` |
| secrets | the TLS key and chain, and the database password file (none for SQLite) |
| resolver | your own, private, set with `dns:`, because blocklists are on |
| host directories | created once by `prepare-host.sh` |

With [rootless Docker](#rootless-docker), do the three steps there first. They
replace `sudo ./prepare-host.sh /srv/mail` below.

```sh
docker pull ludomikula/postfix
sudo ./prepare-host.sh /srv/mail
docker compose run --rm --no-deps -T postfix check    # before every change
docker compose up -d
```

The Compose file is in [Configuration](#configuration).

Optionally, make the queue and data directories `noexec`, so that a program
written there cannot be started from there. Compose cannot do this; it is a mount
on the host:

```
# /etc/fstab
/srv/mail/queue /srv/mail/queue none bind,noexec,nosuid,nodev 0 0
/srv/mail/data  /srv/mail/data  none bind,noexec,nosuid,nodev 0 0
```

The lines alone do nothing yet, and a running container does not see a mount that
is made later. To switch it on, for a new or an existing deployment:

```sh
docker compose rm -sf postfix &&
  sudo mount /srv/mail/queue &&
  sudo mount /srv/mail/data &&
  docker compose up -d
```

If a mount fails, Postfix stays stopped and `mount` says why. Then check that both
lines contain `noexec`; the command looks into the container from the host,
because the image has no shell:

```sh
sudo grep -E ' /var/(spool|lib)/postfix ' "/proc/$(docker inspect -f '{{.State.Pid}}' "$(docker compose ps -q postfix)")/mounts"
```

## Release schedule

The workflow [`Release`](.github/workflows/release.yml) publishes linux/amd64
images from the `main` branch.

| When (UTC) | What happens |
|---|---|
| every day, 04:17 | publishes if the latest stable Alpine offers a Postfix package newer than every published one; otherwise stops after the check |
| every Sunday, 05:47 | rebuilds, and publishes if a file or setting of the image differs from the published one, which picks up fixes in the other packages; scans the image for vulnerabilities either way |
| on request | `gh workflow run release.yml -f force=true` rebuilds and publishes now |

The version is the one of Alpine's `postfix` package, not of postfix.org.

| Tag | Example | Moves when |
|---|---|---|
| build: version, revision and day | `3.11.8-r0-20261227` (`-2` for a second build of a day) | never |
| version with package revision | `3.11.8-r0` | a weekly run with changes, or a forced run, rebuilds that version |
| version | `3.11.8` | a new package revision or a rebuild |
| `latest` | | a newer version or a rebuild of the newest one; never to a lower version |

For an image that never changes use the build tag, or the digest if you do not want to
rely on this workflow or on Docker Hub.

Each newly pushed image also gets a
[GitHub release](https://github.com/ludomikula/postfix-image/releases) with its
digest, the commit it was built from (also in the image's
`org.opencontainers.image.source` and `.revision` labels) and the packages in it with their licenses and, where a package's record
names it, a link to its build recipe.
The release has the same name as the build tag.

- A commit that changes the image is published by the next run that builds: the
  weekly one, a forced one, or the daily one if Alpine has a newer Postfix that day.
- Docker Hub sets one tag at a time. If a push stops after the version tag
  has moved, the next daily run sets the tags still behind, as long as Alpine
  still offers that version and the published image is signed by this workflow.
- If only the `release` job fails, re-run it. A release missed for any other
  reason after the tags were set is not created by later runs.
- Nothing but this workflow may write to the repository on Docker Hub. It needs the
  repository secrets `DOCKER_LOGIN` and `DOCKER_TOKEN`.
- GitHub switches scheduled workflows off after 60 days without repository
  activity, and no run fails then. Turn it on again with
  `gh workflow enable release.yml`. A week without changes makes no release, and
  whether a release counts as such activity is not verified. With `HEARTBEAT_URL`
  set, a monitor reports a schedule that stopped.

## What is tested before a release

The image is built once. That very image is tested and then pushed; its id is
compared at every hand-over and again on Docker Hub. Any failure stops the
release.

| Step | What is checked |
|---|---|
| release scripts | unit tests of the version and tag decisions and of the push and repair scripts; the login may push |
| build | `gofmt`, `go vet` and the unit tests of the start-up program; a function without a test fails the build; a base image that is not a stable Alpine is refused |
| version | every Postfix package inside the image has the detected version |
| integration, PostgreSQL | the whole suite |
| integration, MySQL, MariaDB, SQLite | the tests that depend on accounts, one job each |
| vulnerability scan | a critical or high finding blocks the release, also when no fixed package exists yet, unless it is listed in [`tests/accepted-findings.json`](tests/accepted-findings.json) as not affecting this image: with a reason, and for at most 30 days |

The integration suite drives a running container with real clients and stand-ins
for the peers. Delivery, login and the other core cases run over TCP and again
over UNIX sockets. Among other things it covers:

- delivery, aliases, unknown and disabled recipients, and hostile addresses;
- login with a password and with OAuth tokens, and who may use which sender;
- refusal to relay, TLS 1.2 as a floor, no login without TLS, rate and size
  limits, SMTP smuggling;
- outbound DANE against signed zones: a matching record, a wrong one, none, and a
  signature that does not validate;
- every peer stopped in turn (mail is deferred, not lost) and the queue across
  restarts;
- one case for every exit code, and overrides that weaken a protection;
- the exact list of programs and libraries in the image, each capability, and that
  no test password appears in any output;
- per database: account changes at run time; for the database servers an outage;
  for MySQL the server certificate and the handling of the password; for SQLite
  writes during lookups, journal modes and a replaced file;
- 282 sessions at once on the three public ports, within the limits of the
  Compose example;
- every line of Postfix's log is checked: a warning that no test expects fails
  the run.

Where a protection is tested, a control usually removes it and expects the
opposite result, so that a test that cannot fail is noticed.

The whole suite also passed on rootless Docker 29.10.1, run by hand with
[`tests/rootless.sh`](tests/rootless.sh); it is not part of a release. There,
with the userland proxy off, a client on another machine of the local network also
kept its address through a published port (checked by hand).

The release tests use PostgreSQL 18, MySQL 8.4 and MariaDB 11.8. The account
tests have also passed, by hand, on PostgreSQL 14 and 19, MySQL 9.7, and MariaDB
10.11 and 12.3.

**Not tested:** the address of a client from the internet, or of one on another
machine with normal Docker, real blocklists and certificates, IPv6 to the
internet, other versions of the database servers, and arm64.

## Image internals

The image is about 27 MB and starts from `scratch`. The
[`Dockerfile`](Dockerfile) has four stages:

| Stage | Base | Does |
|---|---|---|
| `init-build` | `golang`, pinned by digest | builds and tests `postfix-init`, a static Go program |
| `builder` | latest stable Alpine | upgrades the base packages and installs Postfix and its lookup packages; also used as the tools image |
| `rootfs` | `builder` | [`assemble.sh`](assemble.sh) copies the runtime files one by one |
| `runtime` | `scratch` | the copied files and `postfix-init` |

A file is in the image only if `assemble.sh` copies it:

- **Postfix programs:** `master`, `smtpd`, `postscreen`, `tlsproxy`, `dnsblog`,
  `cleanup`, `qmgr`, `tlsmgr`, `trivial-rewrite`, `bounce`, `proxymap`, `smtp`,
  `lmtp`, `showq`, `error`, `anvil`, `scache`, `postlogd`, and `postconf`.
- **Lookup types:** PostgreSQL, MySQL/MariaDB, SQLite, LDAP and PCRE, besides
  those built into Postfix.
- **Libraries:** what those programs need, the SASL plugin for the relay login and
  four MySQL login plugins.
- **Data:** CA certificates, ICU data, and the package database reduced to the
  packages whose files were copied, so that a scanner sees what is there.

Not in the image: a shell, a package manager, `local`, `virtual`, `pipe`,
`pickup` and the other delivery agents, and the queue commands.

`postfix-init` is the entrypoint. It writes `/etc/postfix` from the variables,
checks it and replaces itself with `master`; it does not stay running. Fixed
ids: `postfix` 10025:10025, `postdrop` 10026, `mail-clients` 10030,
`mail-submission` 10031, `mail-stats` 10032.

## Configuration

One Compose service, with the database chosen by `POSTFIX_DB_URI`:

```yaml
services:
  postfix:
    image: ludomikula/postfix
    read_only: true
    security_opt: ["no-new-privileges"]
    cap_drop: [ALL]
    cap_add: [SETUID, SETGID, DAC_OVERRIDE]
    tmpfs: ["/etc/postfix:size=1m,mode=755,noexec,nosuid,nodev"]
    pids_limit: 1024
    mem_limit: 1536m
    memswap_limit: 1536m              # no swap
    dns: [10.0.0.53]                  # your own resolver, needed for blocklists
    ports: ["25:25", "587:587", "465:465"]
    environment:
      POSTFIX_HOSTNAME: mx.example.com
      POSTFIX_POSTMASTER: admin@example.com
      POSTFIX_DB_URI: postgresql://postfix_ro@postgres:5432/mail
      POSTFIX_LMTP_TARGET: inet:dovecot:24
      POSTFIX_SASL_TARGET: inet:dovecot:12345
      POSTFIX_MILTER_TARGET: inet:rspamd:11332
    volumes:
      - /srv/mail/queue:/var/spool/postfix
      - /srv/mail/data:/var/lib/postfix
      - /srv/mail/secrets:/run/secrets:ro
    restart: unless-stopped
```

The TLS key and chain go into `/srv/mail/secrets/tls/chain.pem`. Every secret is
mode 0600 (or 0400), owned by 10025, in directories that user can enter.

The limits keep a flood of connections from taking the memory of the host. A
listener takes 100 sessions at most, and a session needs 2 processes and about
3 MB. Measured with 94 sessions on each: ports 25, 587 and 465 together need
about 610 processes and 900 MB; with port 2525 and the services socket as well
990 processes and 1.45 GB. With 47 sessions on the submission socket on top the
process limit is reached. If you need all of them full, raise both limits, or lower the need with
`default_process_limit` in an override. When a limit is reached, mail is delayed
or a session breaks, and the log says
`fork: Resource temporarily unavailable` (processes) or `killed by signal 9`
(memory). If the container ends at start with code 137 and an empty log,
`docker inspect -f '{{.State.OOMKilled}}' <container>` tells whether memory was
the reason (`true`). Docker sometimes misses the kill, so `false` does not rule
memory out.

Each database section below shows the lines that change, over a port and over a
UNIX socket. All databases use the same four tables:

| Table | Columns used |
|---|---|
| `domains` | `name`, `active` |
| `mailboxes` | `id`, `domain`, `local_part`, `active` |
| `aliases` | `domain`, `local_part`, `mailbox_id`, `active` (one row per target) |
| `sender_grants` | `domain`, `local_part`, `mailbox_id` |

A mailbox may always send as itself; `sender_grants` adds addresses. Store names in
lower case. The queries are in [`init/config/`](init/config) (`pgsql-`, `mysql-`
and `sqlite-*.cf.tmpl`). Give Postfix a read-only account.

### PostgreSQL

The tables are in the schema `mail`. Example:
[tests/postgres/00-schema.sql](tests/postgres/00-schema.sql).

The password is in `/srv/mail/secrets/pgpass`, one line:

```
*:*:mail:postfix_ro:the-password
```

**Over a port**

```yaml
      POSTFIX_DB_URI: postgresql://postfix_ro@postgres:5432/mail
```

**Over a socket.** The server creates its socket in `/srv/mail/run/pg`:

```yaml
services:
  postfix:
    environment:
      POSTFIX_DB_URI: postgresql://postfix_ro@/mail?host=/run/mail/pg
    volumes:
      - /srv/mail/run/pg:/run/mail/pg:ro
  postgres:
    command: ["-c", "unix_socket_directories=/var/run/postgresql,/run/mail-pg",
              "-c", "unix_socket_permissions=0770"]
    environment:
      POSTGRES_INITDB_ARGS: --auth=scram-sha-256   # otherwise every local client is trusted
    volumes:
      - /srv/mail/run/pg:/run/mail-pg
```

The URI takes libpq options such as `sslmode=verify-full`. A password in the URI
is refused.

### MySQL and MariaDB

Both use the `mysql://` scheme. The tables are in the database named in the URI,
without the `mail.` prefix. Use the character set `utf8mb4`; the queries compare
byte by byte, so the collation does not matter. A column in another character set
finds ASCII names only. Example:
[tests/mysql/01-accounts.sql](tests/mysql/01-accounts.sql).

```sql
CREATE USER 'postfix_ro'@'%' IDENTIFIED BY 'the-password';
GRANT SELECT ON mail.* TO 'postfix_ro'@'%';
```

The password is in `/srv/mail/secrets/mysql-password`, one line. Postfix cannot
read a MySQL password from a file, so `postfix-init` writes it into the lookup
files in `/etc/postfix`. That directory, and everything below it, must be a tmpfs,
otherwise the start is refused. Root and processes with group 10025 can read
those files. A changed password needs a new start; SIGHUP is not enough.

**Over a port.** TLS is required and cannot be switched off. The server's
certificate must be **issued for the host name in the URI**; the certificate that a
stock MySQL image creates for itself is not. `ssl-ca` names a private CA; without
it the system's CA certificates are used.

```yaml
services:
  postfix:
    environment:
      POSTFIX_DB_URI: mysql://postfix_ro@mysql:3306/mail?ssl-ca=/run/secrets/mysql-ca.crt
  mysql:
    command: ["--ssl-ca=/certs/ca.crt", "--ssl-cert=/certs/server.crt", "--ssl-key=/certs/server.key"]
    volumes:
      - /srv/mail/mysql-certs:/certs:ro
```

**Over a socket.** No TLS and no certificate needed.

```yaml
services:
  postfix:
    environment:
      POSTFIX_DB_URI: mysql://postfix_ro@/mail?socket=/run/mail/mysql/mysql.sock
    volumes:
      - /srv/mail/run/mysql:/run/mail/mysql:ro
  mysql:
    command: ["--socket=/run/mail-mysql/mysql.sock"]
    volumes:
      - /srv/mail/run/mysql:/run/mail-mysql
```

`prepare-host.sh` gives that directory to user 999, the server's user in the
`mysql` and `mariadb` images; set `MYSQL_UID` for another one.

### SQLite

SQLite is a file: there is no port, no socket and no password. The tables have no
prefix. Example: [tests/sqlite/00-schema.sql](tests/sqlite/00-schema.sql) (it is
written for a file attached as `mail`). `active` must be 0 or 1.

```yaml
services:
  postfix:
    environment:
      POSTFIX_DB_URI: sqlite:///run/mail/sqlite/mail.db
    volumes:
      - /srv/mail/run/sqlite:/run/mail/sqlite:ro    # the directory, never the file
```

The file must be readable by group 10025. `prepare-host.sh` gives the directory to
user 1000; set `SQLITE_UID` to the user of the program that writes the accounts,
and let that program use `umask 027`.

Postfix never waits for a lock, so choose one of two ways:

| Way | Conditions |
|---|---|
| **live database** | WAL mode (`PRAGMA journal_mode=WAL`, once), and the program that manages the accounts keeps a connection open as long as it runs |
| **published file** | built elsewhere without WAL, moved over the old one with `rename`, then `docker compose kill -s HUP postfix`; nothing writes to the file in place |

In any other case lookups stall for a minute or more, or hang. Start-up warns if
the file is not in WAL mode or its `-shm` file is missing or unreadable. WAL needs
both containers on one host, not a network file system.

### The other peers

With every peer on a UNIX socket, the peers create their sockets in the same host
directories:

```yaml
services:
  postfix:
    environment:
      POSTFIX_LMTP_TARGET: unix:/run/mail/lmtp/lmtp.sock
      POSTFIX_SASL_TARGET: unix:/run/mail/sasl/auth.sock
      POSTFIX_MILTER_TARGET: unix:/run/mail/milter/milter.sock
    volumes:
      - /srv/mail/run/lmtp:/run/mail/lmtp:ro
      - /srv/mail/run/sasl:/run/mail/sasl:ro
      - /srv/mail/run/milter:/run/mail/milter:ro
```

A policy service is optional: `POSTFIX_POLICY_TARGET`, as `inet:host:port` or
`unix:/run/mail/policy/policy.sock` with `/run/mail/policy` mounted.

What the peers must do:

- Create their socket with mode 0660 in the shared directory. The directory's
  setgid bit gives it group 10025, the only group Postfix's daemons keep.
- The login server returns the **full mail address** as the user name.
- The milter refuses mail whose `From:` address the user in `{auth_authen}` does
  not own. Postfix checks only the envelope sender.

Sent unencrypted over TCP, so for private networks only: LMTP and milter (whole
messages), policy (addresses), the login protocol (**passwords and tokens: prefer
the socket**) and port 2525 without STARTTLS.

## Environment variables

A `TARGET` is `inet:host:port` or `unix:/absolute/path`. Line breaks and `$` are
refused in every value.

| Variable | Default | Meaning |
|---|---|---|
| `POSTFIX_HOSTNAME` | required | full host name; must match reverse DNS and the certificate |
| `POSTFIX_POSTMASTER` | required | hosted mailbox that receives `postmaster` without a domain |
| `POSTFIX_DB_URI` | required | `postgresql://…`, `mysql://…` or `sqlite:///…`, see [Configuration](#configuration) |
| `POSTFIX_LMTP_TARGET` | required | delivery |
| `POSTFIX_MILTER_TARGET` | required | filter for every received message |
| `POSTFIX_SUBMISSION` | `on` | ports 587 and 465 |
| `POSTFIX_SASL_TARGET` | required with any submission listener | login server, Dovecot protocol |
| `POSTFIX_POLICY_TARGET` | off | policy service |
| `POSTFIX_SUBMISSION_SOCKET` | `off` | submission with login over a UNIX socket |
| `POSTFIX_SERVICE_SOCKET` | `off` | local services without login over a UNIX socket |
| `POSTFIX_STATS_SOCKET` | `off` | the queue listing over a UNIX socket, for monitoring |
| `POSTFIX_SERVICE_ADDR`, `_CLIENTS`, `_NETWORK` | off | all three or none: see [Local services](#local-services-over-tcp-port-2525) |
| `POSTFIX_RELAYHOST` | none | `[host]:port` |
| `POSTFIX_RELAY_TLS_LEVEL` | `verify` | `verify` or `secure` |
| `POSTFIX_RELAY_PASSWORD_FILE` | none | `texthash:` file: `[host]:port user:password` |
| `POSTFIX_RELAY_CA_FILE` | system bundle | CA of the relay |
| `POSTFIX_TLS_CHAIN_FILE` | `/run/secrets/tls/chain.pem` | private key first, then the chain |
| `POSTFIX_DNSBL_SITES` | `psbl.surriel.com=127.0.0.2*2 bl.spamcop.net=127.0.0.2*2` | empty disables blocklists |
| `POSTFIX_DNSBL_THRESHOLD` | `3` | score that refuses a client |
| `POSTFIX_POSTSCREEN_ACCESS_FILE` | none | CIDR table of clients to permit or reject |
| `POSTFIX_QUEUE_LIFETIME` | `7d` | how long undelivered mail is kept |
| `POSTFIX_MESSAGE_SIZE_LIMIT` | `26214400` | bytes |
| `POSTFIX_RATE_CONN_PER_MIN`, `_MSG_`, `_RCPT_`, `_AUTH_` | `30`, `60`, `120`, `10` | per client address |
| `POSTFIX_INET_PROTOCOLS` | `ipv4` | `ipv4`, `ipv6`, both, or `all` |
| `POSTFIX_DANE` | `off` | `on` checks outbound TLS against TLSA records; see below |

With `POSTFIX_DANE: "on"` a mail server (MX host) with at least one usable,
DNSSEC-validated TLSA record gets mail only over TLS with a matching certificate;
otherwise the mail is not sent to it. If none of its validated records is usable,
mail goes over TLS without a certificate check. Servers without such records are
used as before, also when another server of the same domain has them. The resolver given with
`dns:` must validate DNSSEC, and the way to it must be trusted, because Postfix believes its
answer. With a resolver that does not validate, mail goes out without these
checks, and Postfix may log `DNSSEC validation may be unavailable`. A broken
signature keeps mail deferred. It cannot be combined with `POSTFIX_RELAYHOST`.

## Startup checks and health checks

`/postfix-init` runs at every start. `check` does the same without starting
anything, prints the configuration and the result, and does not disturb a running
Postfix. Run it before every change, because a wrong configuration keeps Postfix
down. A start takes about 5 to 9 seconds. When every check has passed it writes
`postfix-init: starting Postfix`, and Postfix's own lines follow.

```sh
docker compose run --rm --no-deps -T postfix check
```

In this order:

1. The variables are present and well formed; the override files parse.
2. With MySQL: `/etc/postfix` is a tmpfs and the password file is usable.
3. Postfix reads the configuration back: unknown parameters and programs that are
   not in the image are refused.
4. Secrets have the right owner and mode; certificates match their keys, are
   valid today and name the host.
5. With SQLite: the file is a readable database (with a warning about its journal
   mode if needed).
6. At start only: queue, data and socket directories, trusted clients, a private
   resolver when blocklists are on, and that every port can be bound.
7. Every daemon is tried once, then `master` checks its own settings.
8. With overrides: warnings about what they change.

**No check connects to the database server, the login server, the milter or the
LMTP server.** Postfix starts without them and defers mail until they answer.

| Exit code | Meaning |
|---|---|
| 1 | healthcheck failed |
| 2 | wrong arguments |
| 10 | a required variable is missing |
| 11 | a value has the wrong form |
| 12 | Postfix rejects the configuration (unknown parameter, bad value, program not in the image) |
| 13 | a trusted client is Postfix itself or outside the subnet of `POSTFIX_SERVICE_ADDR` |
| 14 | a secret, certificate or database file is missing, too open, damaged, expired or for another name |
| 15 | a directory, listener or resolver is not as required, or `/etc/postfix` is not a tmpfs with MySQL |

The **healthcheck** (every 30 s) connects to port 25, completes a TLS 1.2+
handshake and checks the dates and name of the served certificate. It does not
test 587, 465, lookups or delivery.

## Ports, sockets and mounts

| Listener | Default | Who may send |
|---|---|---|
| 25/tcp | on | anyone, hosted recipients only |
| 587/tcp (STARTTLS), 465/tcp (TLS) | on | logged-in users |
| `public/submission/smtp.sock` | off | logged-in users in a container with group 10031 |
| 2525/tcp on one private address | off | the listed container addresses |
| `public/clients/smtp.sock` | off | any process with group 10030 |
| `public/stats/showq` | off | any process with group 10032; queue listing only |

Publish 25, 587 and 465 only. Port numbers are not configurable.

| Path in the container | Mount | Owner, mode on the host |
|---|---|---|
| `/var/spool/postfix` | read-write, persistent, may be `noexec` | root 0755, subdirectories from `prepare-host.sh` |
| `/var/lib/postfix` | read-write, may be `noexec` | 10025, 0700 |
| `/etc/postfix` | tmpfs, 1 MB | written at every start |
| `/run/secrets` | read-only | files owned by 10025, keys and passwords 0600 |
| `/override` | read-only, optional | `main.cf`, `master.cf` |
| `/run/mail/*` | read-only | socket and database directories, `<peer uid>:10025` 2750 |

Capabilities: `SETUID`, `SETGID`, `DAC_OVERRIDE`, everything else dropped.
`DAC_OVERRIDE` lets the container's root ignore file permissions on every mount,
so mount only what is listed.

A container that uses the local-services socket needs `group_add: ["10030"]` and
`/srv/mail/queue/public/clients` mounted; for submission use `10031` and
`public/submission`. Always mount the directory, never the socket file: a mounted
file keeps pointing at the old socket after a restart.

### Local services over TCP (port 2525)

Set `POSTFIX_SERVICE_ADDR` to Postfix's address on a user-defined, internal
network, `POSTFIX_SERVICE_CLIENTS` to single client addresses on it, and
`POSTFIX_SERVICE_NETWORK` to the network's full Docker name (set `name:` in
Compose, lower case). A client needs a listed address **and** a Docker DNS name on
that network, so the gateway, which is the Docker host, is refused even if listed.

### Queue listing for monitoring

With `POSTFIX_STATS_SOCKET: "on"` a monitoring container needs `group_add:
["10032"]` and `/srv/mail/queue/public/stats` mounted read-only (`:ro`), nothing
else. Never mount `public` itself: it holds Postfix's internal sockets.

On connecting to `showq` it receives the whole queue in Postfix's own attribute
format (names and values ended by a zero byte) and the connection closes. Nothing
it sends is read. The listing holds **sender and recipient addresses**, no message
text. Each request opens every queue file, so ask every 30 to 60 seconds.

## Rootless Docker

The Docker engine can run as an ordinary user
([Docker's guide](https://docs.docker.com/engine/security/rootless/)). Whoever
breaks out of the container is then that user and not root. The image and the
Compose example stay as they are; the host needs three steps. Run the commands
without `sudo` as the user of the engine.

**1. Keep the client addresses.** Without this, every client looks like Docker's
own gateway. Nothing fails visibly, but all clients share one rate limit,
blocklists find nobody, and the milter judges the wrong address. In
`~/.config/docker/daemon.json`:

```json
{"userland-proxy": false}
```

Then `systemctl --user restart docker`. It needs RootlessKit 3.0 or later
(`rootlesskit --version`). If Docker then complains about bridge filtering, load
the kernel module `br_netfilter`.

**Check it once Postfix runs:** connect to port 25 from another machine and
compare the address in the log with that machine's. `127.0.0.1` is the healthcheck.

```sh
docker compose logs postfix | grep 'CONNECT from'
```

A client whose address lies in one of this Docker's own networks, such as
`172.17.0.0/16`, shows as the gateway even so.

**2. Allow the ports.** An ordinary user may not open ports below 1024. This allows
25 and above to **every** user of the host:

```sh
echo 'net.ipv4.ip_unprivileged_port_start=25' | sudo tee /etc/sysctl.d/90-mail-ports.conf
sudo sysctl --system
```

**3. Create the directories in a container.** This replaces
`sudo ./prepare-host.sh /srv/mail`: user ids in the container are other ids on the
host, and only Docker knows which.

```sh
sudo install -d -o "$USER" /srv/mail
docker run --rm --network none -v /srv/mail:/m -v "$PWD/prepare-host.sh:/p.sh:ro" alpine sh /p.sh /m
(umask 077 && mkdir -p /srv/mail/secrets/tls)
```

Put the secrets there:

- key and chain: `/srv/mail/secrets/tls/chain.pem`
- database password: `/srv/mail/secrets/pgpass` for PostgreSQL,
  `/srv/mail/secrets/mysql-password` for MySQL and MariaDB, none for SQLite
- a private CA or a relay password, if you use one: directly in
  `/srv/mail/secrets`

Then hand them over:

```sh
docker run --rm --network none -v /srv/mail/secrets:/s alpine sh -c 'chown -R 10025 /s && chmod -R u=rwX,go= /s'
```

They now belong to an id that is not yours. To replace the certificate with a new
`chain.pem`:

```sh
docker run --rm --network none -v /srv/mail/secrets:/s --mount "type=bind,src=$PWD/chain.pem,dst=/new,readonly" alpine \
  sh -c 't=$(mktemp -p /s/tls) && trap "rm -f $t" EXIT && cat /new > $t && chown 10025 $t && mv $t /s/tls/chain.pem' &&
  docker compose kill -s HUP postfix
```

**Also:**

- The limits of the Compose example need cgroup v2 and systemd, or Docker ignores
  them. `docker info --format '{{.CgroupDriver}} {{.CgroupVersion}}'` must print
  `systemd 2`.
- Other user ids for the peers are passed with `-e`, for example `-e LMTP_UID=1001`
  before `alpine` in the command that runs `prepare-host.sh`.
- Run all peers in the same engine. Shared sockets and the groups 10030 to 10032
  work as described, because all ids shift alike.
- To start at boot: `systemctl --user enable docker` and
  `sudo loginctl enable-linger "$USER"`.
- Docker's AppArmor profile does not apply to rootless containers.
- Not tested: moving a running deployment here from normal Docker.
- Not tested: normal Docker with `userns-remap`.

## Overrides

What the variables do not cover is set in two files, mounted read-only:

```yaml
    volumes:
      - ./override:/override:ro
```

- `/override/main.cf`: `name = value` lines. Each replaces that parameter.
- `/override/master.cf`: service entries. An entry replaces the service of the same
  name and type **completely**, or adds a new one.

A line that starts with white space continues the one before; a line that starts
with `#` is a comment. After a change, run `check`, then recreate the container:

```sh
docker compose run --rm --no-deps -T postfix check
docker compose up -d --force-recreate postfix
```

`check` prints the configuration as it will be. Entries from your files are named
there, and their values are not shown.

### Change a parameter

`/override/main.cf`:

```
smtpd_helo_restrictions = reject_invalid_helo_hostname, reject_non_fqdn_helo_hostname
smtpd_client_connection_count_limit = 10
```

### Change or add a service

An entry must be complete. Take it from the output of `check` and edit it.
`/override/master.cf`, here the outbound client with its own limits:

```
smtp unix - - n - 5 smtp
  -o smtp_connect_timeout=15s
```

### Use your own queries or schema

Put a table file under `/override` (or `/run/secrets` if it holds a password) and
point the parameter at it. `/override/main.cf`:

```
virtual_mailbox_maps = proxy:pgsql:/override/mailboxes.cf
```

`/override/mailboxes.cf`:

```
hosts = postgresql://postfix_ro@postgres:5432/mail?passfile=/run/secrets/pgpass
query = SELECT 1 FROM mail.mailboxes m WHERE m.local_part = '%u' AND m.domain = '%d' AND m.active
```

The five parameters are `virtual_mailbox_domains`, `virtual_mailbox_maps`,
`virtual_alias_maps`, `smtpd_sender_login_maps` and `service_sender_domains`.
`POSTFIX_DB_URI` stays required.

### Other lookup tables

For your overrides the image has `pcre:`, `sqlite:`, `mysql:`, `pgsql:`, `ldap:`
and the types built into Postfix, such as `texthash:`, `cidr:` and `regexp:`.

```
smtpd_sender_restrictions = check_sender_access mysql:/run/secrets/mysql.cf
```

- Put a table file that holds a password in `/run/secrets`, mode 0600, owned by
  10025. `postfix-init` does not check files that only your override names.
- The MySQL client verifies the server certificate. A private CA needs
  `tls_CAfile = /run/secrets/mysql-ca.crt` in the table file.
- MySQL logins work with `mysql_native_password`, `caching_sha2_password`,
  `sha256_password`, `client_ed25519` and `parsec`. The plugins that send the
  password as it is are not included.
- An `sqlite:` database must be on a mount.

### What you take over

Any parameter may be changed. `start` and `check` print

- `WARNING: <service>: <parameter> may weaken <guard>` for a protective default, and
- `WARNING: <name> changed by override, effect not checked` for anything else but
  timeouts, delays, limits on processes and log levels.

**With an override in place the image no longer promises what you changed**: no
open relay, TLS 1.2, no login without TLS, filtering, smuggling and VRFY
protection become your responsibility. The warnings do not look into lookup tables
and do not judge combinations. Values from `/override` are never printed by
`postfix-init` (except values shorter than four characters); Postfix's own log at
run time is not covered, so keep credentials in `/run/secrets`.

## DNS records and blocklists

For each hosted domain: `MX` to the host name; `A`/`AAAA` for the host name;
reverse DNS of the sending address equal to the host name; `TXT` for SPF, the DKIM
key of your signer, and `_dmarc`. Postfix itself neither signs nor checks these;
the milter does.

Default blocklists: PSBL and SpamCop, and an address must be on both. Spamhaus ZEN
is more effective but free only for **non-commercial** use
([terms](https://www.spamhaus.org/blocklists/dnsbl-fair-use-policy/)); if that
applies, add `zen.spamhaus.org=127.0.0.[2..11]*3`. With blocklists on, the start is
refused unless every resolver is a private address set through `dns:`. The image
cannot see where that resolver forwards to.

## Operation

| Task | Command |
|---|---|
| new domain, renewed certificate, replaced SQLite file | `docker compose kill -s HUP postfix` |
| change a variable, an override or a database password | `check`, then recreate the container |
| list or delete queued mail | `docker build --target builder -t postfix-tools .`, then `docker run --rm -it -v /srv/mail/queue:/var/spool/postfix postfix-tools postqueue -p` or `postsuper -d <id>` |

Account changes apply at the next `RCPT TO`, except a **new domain**: send SIGHUP
before publishing its MX record. An address given to a new person can receive mail
still queued for the old one, so wait for the queue lifetime (7 days) before
reusing it.

The tools image has a shell and is not part of the Postfix image. It must hold the
same Postfix version as the running one. Compare them with their package revision
(`postconf mail_version` does not show the `-r0`):

```sh
docker compose cp postfix:/lib/apk/db/installed - | tar -xO | grep -A1 '^P:postfix$'
docker run --rm postfix-tools apk list --installed postfix
```

Logs go to stdout. Every TLS session is logged with its protocol and cipher, and
newly accepted mail gets a long queue id that is not used again
(`enable_long_queue_ids`), so one message can be followed through the log.
Stopping cuts open sessions; accepted mail stays in the queue.

A stop can end with `master_sigdeath: kill process group: Permission denied` and
exit code 1. `master` is the first process of the container, so it signals every
process in it, and AppArmor can refuse one that does not carry the container's
label. The container stops all the same.

## Limits

- Postfix's own bounces are not handed to the milter and are not signed.
- A misspelt word in a restriction list or a broken lookup table shows on first
  use as `451`, not at start.
- Postfix creates its sockets as 0666. The directory is the access control.
- Socket clients have no address, so no rate limits apply to them.
- After a database outage, recipients can get `451` for up to 60 more seconds,
  until Postfix connects again. A sender and recipient pair that was first seen
  during the outage can get `451` longer, until that `smtpd` process retires
  (100 s idle or 100 connections). Mail is deferred, not lost. After an outage run
  `docker compose kill -s HUP postfix` to clear it at once.
- With MySQL a query that hangs on the server is not ended; only connecting has a
  time limit.
- A name lookup failure towards the LMTP server or the relay is retried, not
  bounced: a stopped container disappears from Docker's DNS.
- A queued message is returned after the queue lifetime; the age is checked after
  a failed attempt.

## Developing

```sh
docker pull alpine:latest && docker build --no-cache-filter builder -t postfix-image .
tests/run.sh                          # the whole suite, PostgreSQL
NXT_DATABASE=sqlite tests/run.sh      # account tests: mysql, mariadb, sqlite
tests/rootless.sh                     # the suite on a rootless Docker of its own
python3 ci/test_release.py && python3 ci/test_scripts.py
python3 tests/test_findings.py
```

Without the `docker pull` a build takes the `alpine:latest` that is already there,
and without `--no-cache-filter builder` it reuses the packages of the last build.

`tests/run.sh` builds the image and starts the peers on internal networks: nothing
is published and no test mail leaves the host. Only the vulnerability scan goes to
the internet, to download its database. `tests/run.sh t05 t07` runs some tests,
`KEEP=1` leaves the containers up, and `NXT_PREBUILT=1` tests the existing
`postfix-image:test` and `postfix-image:tools` without rebuilding them.

Report a vulnerability privately: see [SECURITY.md](SECURITY.md).

## License

The files in this repository are under the [MIT License](LICENSE).

That license does not cover the software packaged in the image, such as Postfix,
OpenSSL and the database client libraries. Each package keeps its own license,
some of them GPL or LGPL; the image lists them in `/lib/apk/db/installed`, on the
lines starting with `L:`. For each package whose record names one, the release
notes link the Alpine build recipe it was built from; the `APKBUILD` there names
the upstream source archives. `postfix-init` is built from this repository with the
Go version in the `Dockerfile`.
