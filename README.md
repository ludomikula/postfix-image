# Postfix image

Postfix from the latest stable Alpine on `scratch`: no shell, no package manager, no other service. It
receives internet mail on 25, takes logged-in submission on 587 and 465, takes
mail from local services over TCP or a UNIX socket, looks accounts up in
PostgreSQL, hands every message to a milter, delivers over LMTP and sends
outbound mail directly or through a relay.

```sh
docker pull ludomikula/postfix          # the published image, see "Releases"
docker pull alpine:latest && docker build --no-cache-filter builder -t nxmail-postfix .
sudo ./prepare-host.sh /srv/mail        # host directories, once
tests/run.sh                            # integration tests
```

Without the `docker pull` a build takes the `alpine:latest` that is already there,
and without `--no-cache-filter builder` it reuses the packages of the last build.

The unit tests of the start-up program run during the build; a failing test or
an untested function (`main` and `execMaster` excepted) stops it.

## Start-up, check and healthcheck

`/postfix-init` runs at every container start. It renders `/etc/postfix`, checks
it, and replaces itself with `master`. `check` does the same without starting
anything and prints the result; run it before every change, because a wrong
configuration keeps Postfix down. A start takes about 5 to 9 seconds.

```sh
docker compose run --rm --no-deps -T postfix check
```

The healthcheck connects to port 25, completes a TLS 1.2+ handshake and checks
the dates and name of the served certificate. It does not test 587, 465,
lookups or delivery, and it reports unhealthy while the milter is down.

| Exit code | Meaning |
|---|---|
| 1 | healthcheck failed |
| 2 | wrong arguments |
| 10 | a required variable is missing |
| 11 | a value has the wrong form |
| 12 | Postfix rejects the configuration (unknown parameter, bad value, program not in the image) |
| 13 | a trusted client is Postfix itself or outside the submission subnet |
| 14 | a secret or certificate is missing, too open, damaged, expired or for another name |
| 15 | a directory, listener or resolver is not as required |

## Variables

A `TARGET` is `inet:host:port` or `unix:/absolute/path`. Line breaks and `$` are
refused in every value.

| Variable | Default | Meaning |
|---|---|---|
| `POSTFIX_HOSTNAME` | required | full host name; must match reverse DNS and the certificate |
| `POSTFIX_POSTMASTER` | required | hosted mailbox that receives `postmaster` without a domain |
| `POSTFIX_DB_URI` | required | `postgresql://user@host:5432/db` or `postgresql://user@/db?host=/run/mail/pg`; no password in it |
| `POSTFIX_LMTP_TARGET` | required | delivery |
| `POSTFIX_MILTER_TARGET` | required | filter for every received message |
| `POSTFIX_SUBMISSION` | `on` | ports 587 and 465 |
| `POSTFIX_SASL_TARGET` | required with any submission listener | login server, Dovecot protocol |
| `POSTFIX_POLICY_TARGET` | off | policy service |
| `POSTFIX_SUBMISSION_SOCKET` | `off` | submission with login over a UNIX socket |
| `POSTFIX_SERVICE_SOCKET` | `off` | local services without login over a UNIX socket |
| `POSTFIX_STATS_SOCKET` | `off` | the queue listing over a UNIX socket, for monitoring |
| `POSTFIX_SERVICE_ADDR`, `_CLIENTS`, `_NETWORK` | off | all three or none: see "Local services" |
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

## Ports, sockets and mounts

| Listener | Default | Who may send |
|---|---|---|
| 25/tcp | on | anyone, hosted recipients only |
| 587/tcp (STARTTLS), 465/tcp (TLS) | on | logged-in users |
| `public/submission/smtp.sock` | off | logged-in users in a container with group 10031 |
| 2525/tcp on one private address | off | the listed container addresses |
| `public/clients/smtp.sock` | off | any process with group 10030 |
| `public/stats/showq` | off | any process with group 10032; queue listing only |

Publish 25, 587 and 465 only.

| Path in the container | Mount | Owner, mode on the host |
|---|---|---|
| `/var/spool/postfix` | read-write, persistent | root 0755, subdirectories from `prepare-host.sh` |
| `/var/lib/postfix` | read-write | 10025, 0700 |
| `/etc/postfix` | tmpfs, 1 MB | written at every start |
| `/run/secrets` | read-only | files owned by 10025, keys and passwords 0600 |
| `/override` | read-only, optional | `main.cf`, `master.cf` |
| `/run/mail/*` | read-only | socket directories, `<peer uid>:10025` 2750 |

Secrets: `pgpass` (one line, `*:*:<db>:<user>:<password>`), the TLS chain, and
the relay password file if used. Each must be mode 0600 (or 0400), owned by 10025, in directories that user can
enter.

Capabilities: `SETUID`, `SETGID`, `DAC_OVERRIDE`, everything else dropped.
`DAC_OVERRIDE` lets the container's root ignore file permissions on every mount,
so mount only what is listed. Fixed ids: `postfix` 10025:10025, `postdrop`
10026, `mail-clients` 10030, `mail-submission` 10031, `mail-stats` 10032.

## Running it

```yaml
services:
  postfix:
    image: nxmail-postfix
    read_only: true
    security_opt: ["no-new-privileges"]
    cap_drop: [ALL]
    cap_add: [SETUID, SETGID, DAC_OVERRIDE]
    tmpfs: ["/etc/postfix:size=1m,mode=755"]
    dns: [10.0.0.53]                  # your own resolver, needed for blocklists
    ports: ["25:25", "587:587", "465:465"]
    environment:
      POSTFIX_HOSTNAME: mx.example.com
      POSTFIX_POSTMASTER: admin@example.com
      # TCP peers. The socket variant is the next block.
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

With every peer on a UNIX socket, save this as `compose.sockets.yaml` and start
with `docker compose -f compose.yaml -f compose.sockets.yaml up -d`. The peers
create their sockets in the same host directories.

```yaml
services:
  postfix:
    environment:
      POSTFIX_DB_URI: postgresql://postfix_ro@/mail?host=/run/mail/pg
      POSTFIX_LMTP_TARGET: unix:/run/mail/lmtp/lmtp.sock
      POSTFIX_SASL_TARGET: unix:/run/mail/sasl/auth.sock
      POSTFIX_MILTER_TARGET: unix:/run/mail/milter/milter.sock
    volumes:
      - /srv/mail/run/pg:/run/mail/pg:ro
      - /srv/mail/run/lmtp:/run/mail/lmtp:ro
      - /srv/mail/run/sasl:/run/mail/sasl:ro
      - /srv/mail/run/milter:/run/mail/milter:ro
```

A policy service is optional: `POSTFIX_POLICY_TARGET`, as `inet:host:port` or
`unix:/run/mail/policy/policy.sock` with `/run/mail/policy` mounted.

A container that uses the local-services socket needs `group_add: ["10030"]` and
`/srv/mail/queue/public/clients` mounted; for submission use `10031` and
`public/submission`. Always mount the directory, never the socket file: a mounted
file keeps pointing at the old socket after a restart.

### Queue listing for monitoring

With `POSTFIX_STATS_SOCKET: "on"` a monitoring container needs `group_add:
["10032"]` and `/srv/mail/queue/public/stats` mounted read-only (`:ro`), nothing else.
Connecting still works, and even a root process in that container cannot remove
the socket. Never mount `public` itself: it holds Postfix's internal sockets.

On connecting to `showq` it receives the whole queue in Postfix's own attribute
format (names and values ended by a zero byte) and the connection closes. Nothing
it sends is read. The listing holds **sender and recipient addresses**, no
message text. Each request opens every queue file, so ask every 30 to 60 seconds.
Run `prepare-host.sh` again on an existing installation to create the directories.

### What the peers must do

- Create their socket with mode 0660 in the shared directory. The directory's
  setgid bit gives it group 10025, the only group Postfix's daemons keep.
- The login server must return the **full mail address** as the user name.
- PostgreSQL must require a password on its socket too
  (`POSTGRES_INITDB_ARGS=--auth=scram-sha-256`); the stock image trusts every
  local client.
- The milter must refuse mail whose `From:` address the user in `{auth_authen}`
  does not own. Postfix checks only the envelope sender.

Sent unencrypted over TCP, so for private networks only: LMTP and milter (whole
messages), policy (addresses), the login protocol (**passwords and tokens: prefer
the socket**), and port 2525 without STARTTLS. Upstream SMTP and DNS can only use
TCP/UDP.

### Local services over TCP (port 2525)

Set `POSTFIX_SERVICE_ADDR` to Postfix's address on a user-defined, internal
network, `POSTFIX_SERVICE_CLIENTS` to single client addresses on it, and
`POSTFIX_SERVICE_NETWORK` to the network's full Docker name (set `name:` in
Compose, lower case). A client needs a listed address **and** a Docker DNS name on
that network, so the gateway, which is the Docker host, is refused even if listed.

## Database

Postfix reads these tables, or views with the same names and columns, with a
read-only role. The exact statements are in `init/config/pgsql-*.cf.tmpl` and a
working schema in [tests/postgres/00-schema.sql](tests/postgres/00-schema.sql).

| Table | Columns used |
|---|---|
| `mail.domains` | `name`, `active` |
| `mail.mailboxes` | `id`, `domain`, `local_part`, `active` |
| `mail.aliases` | `domain`, `local_part`, `mailbox_id`, `active` (one row per target) |
| `mail.sender_grants` | `domain`, `local_part`, `mailbox_id` |

Names are stored in lower case. Changes apply at the next `RCPT TO`, except a
**new domain**: send `docker compose kill -s HUP postfix` before publishing its MX
record. An address given to a new person can receive mail still queued for the old
one, so wait for the queue lifetime (7 days) before reusing it.

## Overrides

`/override/main.cf` replaces parameters; an entry in `/override/master.cf`
replaces the service of the same name and type completely, or adds one. Any
parameter may be changed. `start` and `check` then print

- `WARNING: <service>: <parameter> may weaken <guard>` for a protective default, and
- `WARNING: <name> changed by override, effect not checked` for anything else but
  timeouts, delays, limits on processes and log levels.

**With an override in place the image no longer promises what you changed**: no
open relay, TLS 1.2, no login without TLS, filtering, smuggling and VRFY
protection become your responsibility. The warnings do not look into lookup
tables and do not judge combinations. Values from `/override` are never printed by
`postfix-init` (except values shorter than four characters); Postfix's own log at run time is not covered, so keep credentials
in `/run/secrets`.

## Other lookup tables

The configuration the image writes uses PostgreSQL only. For your overrides the
image also has these types: `pcre:`, `sqlite:`, `mysql:` and `ldap:`.

```
smtpd_sender_restrictions = check_sender_access mysql:/run/secrets/mysql.cf
```

- Put a table file that holds a password in `/run/secrets`, mode 0600, owned by
  10025. `postfix-init` does not check files that only your override names.
- The MySQL client **verifies the server certificate**. A server with a private or
  self-signed CA needs `tls_CAfile = /run/secrets/mysql-ca.crt` in the table file;
  without it every lookup fails and mail is deferred with `451`.
- MySQL logins work with `mysql_native_password`, `caching_sha2_password`,
  `sha256_password`, `client_ed25519` and `parsec`. The plugins that send the
  password as it is (`mysql_clear_password`, `dialog`) are not included.
- An `sqlite:` database must be on a mount, for example under `/override`.

## Operation

| Task | Command |
|---|---|
| new domain or renewed certificate | `docker compose kill -s HUP postfix` |
| change a variable or override | `check`, then recreate the container |
| list or delete queued mail | `docker build --target builder -t postfix-tools .`, then `docker run --rm -it -v /srv/mail/queue:/var/spool/postfix postfix-tools postqueue -p` or `postsuper -d <id>` |

The tools image has a shell and is not part of the Postfix image. It must hold the
same Postfix version as the running one. Compare them with their package revision
(`postconf mail_version` does not show the `-r0`):

```sh
docker compose cp postfix:/lib/apk/db/installed - | tar -xO | grep -A1 '^P:postfix$'
docker run --rm postfix-tools apk list --installed postfix
```

Logs go to
stdout. Stopping cuts open sessions; accepted mail stays in the queue.

## Blocklists

Default: PSBL and SpamCop, and an address must be on both. Spamhaus ZEN is more
effective but free only for **non-commercial** use
([terms](https://www.spamhaus.org/blocklists/dnsbl-fair-use-policy/)); if that
applies, add `zen.spamhaus.org=127.0.0.[2..11]*3`. With blocklists on, the start is
refused unless every resolver is a private address set through `dns:`. The image
cannot see where that resolver forwards to.

## DNS records

For each hosted domain: `MX` to the host name; `A`/`AAAA` for the host name;
reverse DNS of the sending address equal to the host name; `TXT` for SPF, the
DKIM key of your signer, and `_dmarc`. Postfix itself neither signs nor checks
these; the milter does.

## Limits

- Postfix's own bounces are not handed to the milter and are not signed.
- A misspelt word in a restriction list or a broken lookup table shows on first
  use as `451`, not at start.
- Postfix creates its sockets as 0666. The directory is the access control.
- Outbound DANE is not offered (unverified on musl).
- Socket clients have no address, so no rate limits apply to them.
- After a database outage, recipients can get `451` for up to 60 more seconds,
  until Postfix connects again. A sender and recipient pair that was first seen
  during the outage can get `451` longer, until that `smtpd` process retires
  (100 s idle or 100 connections). Mail is deferred, not lost. After an outage
  run `docker compose kill -s HUP postfix` to clear it at once.
- A name lookup failure towards the LMTP server or the relay is retried, not
  bounced: a stopped container disappears from Docker's DNS.
- A queued message is returned after 7 days; the age is checked after a failed
  attempt.

## Releases

The workflow `Release` publishes `ludomikula/postfix` (linux/amd64) from the
`main` branch. It builds, runs the whole test suite on that image and pushes that
same image.

| Tag | Moves when |
|---|---|
| `3.11.8-r0` | a forced or weekly run rebuilds that version |
| `3.11.8` | a new package revision or a rebuild |
| `latest` | a newer version or a rebuild of the newest one; never to a lower version |

For an image that never changes, use its digest.

- Every day it publishes if Alpine offers a Postfix package newer than every
  published one. Every Sunday it rebuilds and replaces the current version, which picks
  up fixes in the other packages.
- A commit to this repository publishes nothing by itself before the next weekly
  run. To publish it now: `gh workflow run release.yml -f force=true`.
- A critical or high finding of the vulnerability scan (t26) stops publishing,
  also when no fixed package exists yet, and also fails `tests/run.sh`.
- Docker Hub sets one tag at a time. If a push stops half-way, the next run sets
  the other tags, as long as Alpine still offers that version.
- Nothing but this workflow may write to the repository on Docker Hub.
- It needs the repository secrets `DOCKER_LOGIN` and `DOCKER_TOKEN`.
- GitHub switches scheduled workflows off after 60 days without repository
  activity and no run fails then. Turn it on again with
  `gh workflow enable release.yml`.

## Tests

`tests/run.sh` builds the image, starts PostgreSQL, Dovecot, a resolver and small
stand-ins on internal networks (nothing is published, no mail or DNS query leaves
the host), runs the integration tests over TCP and over sockets, and
searches all output for the test passwords. `tests/run.sh t05 t07` runs some of
them; `KEEP=1` leaves the containers up. `NXT_PREBUILT=1` tests the existing
`nxmail-postfix:test` and `nxmail-postfix:tools` and rebuilds neither.

Not tested by it: the client address seen through a published port (publish 25 on
a private address, connect from a second machine and read the log), real
blocklists, real certificates, IPv6 to the internet, rootless Docker.
