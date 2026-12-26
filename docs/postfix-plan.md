# Postfix image: plan

Status: approved and implemented; section 15 lists where the implementation differs. Date of all look-ups and probes: 2026-12-25.

**Outcome:** one hardened Postfix image without a shell. It receives internet mail on 25, takes logged-in submission on 587 and
465, takes mail from local services over TCP or a UNIX socket, looks accounts up in PostgreSQL, has every message filtered
by a milter, delivers over LMTP, and sends outbound mail directly or through a relay.

Evidence labels: **[src]** read in the Postfix 3.11.8 source, paths relative to `src/`; **[doc]** official documentation;
**[probe]** observed while planning, in throwaway containers with the versions below; **UNVERIFIED** not checked.
The probes used hand-written configuration and a draft of the start-up program, so they show that the design works, not that
the image is finished. The tests in section 9 repeat them on the real image.

## 1. Files to create

```
images/postfix/
  Dockerfile              stages: init-build, builder, runtime
  README.md
  prepare-host.sh         creates the host directories with owner and mode; run once as root
  init/                   the start-up program, Go standard library only
    go.mod  main.go  settings.go  overrides.go  render.go  checks.go  health.go  *_test.go
    config/               default main.cf, master.cf and pgsql/*.cf templates, compiled in
  tests/
    compose.yml           peers and three networks; run.sh switches between the TCP and the UNIX variant
    run.sh                runs section 9 and prints each SMTP dialogue
    peers/                one small Python file: milter, policy service, token introspection, SMTP receiver
    client.py             SMTP client for TCP and UNIX sockets; prints AUTH data as <redacted>
    postgres/schema.sql   dovecot/dovecot.conf   dns/ (test zones)
```

## 2. Image

| Component | Version | Digest |
|---|---|---|
| Postfix | 3.11.8, latest stable ([announcement](https://www.postfix.org/announcements.html)) | Alpine packages [`postfix`](https://pkgs.alpinelinux.org/package/v3.25/main/x86_64/postfix) `postfix-pgsql`, `-ldap`, `-mysql`, `-sqlite`, `-pcre` `3.11.8-r0`, `libsasl` `2.1.28-r9` |
| Build base | `alpine:3.25.1` | `sha256:deacde40308b959536d03736c06b3d40e090189155a25fe244ec5c606cf9dc2e` |
| Go, build stage only | `golang:1.27.5-alpine3.25` | `sha256:8a75a689dd0c842764e6df05ff6d8a06fd2c2824f3668352f747bef28e6b39fa` |
| Runtime base | `scratch` | has none; every file comes from the pinned builder |

Test images: `postgres:18.7-trixie@sha256:5bf055c7e002b432aea71501b03b09c53097f68e4456a87529efb48637fae579`,
`dovecot/dovecot:2.4.5@sha256:9d18926dae1304cc7daff288c62bb85dbb438375bfa52ee025c47d6eed1863bd`,
`coredns/coredns:1.15.0@sha256:0a9d8c8ddf34347eb59aad9a8784f0710de88d6d112726d11d271f9bc6daca26`,
`python:3.14.11-alpine3.25@sha256:9d944bbbe74e157fd2489f44c5217fdf29c5edde90a11f1a99626570ae0ce193`,
`axllent/mailpit:v1.35.1@sha256:1f1a10999bb1ff72519f4d2693b1e08d878dd90f3beeb6abb5ecf1889f960721`,
`aquasec/trivy:0.77.0@sha256:6c905f47039ccead7e05e9c452b9a880e02d5a410d7eb6b70fa71fd9f7f54a36`.
Each digest is the index digest that `docker buildx imagetools inspect <image:tag>` printed on 2026-12-25; all eight indexes contain linux/amd64. They are read again before building.

**Why `scratch` filled from Alpine 3.25.** It ships the current stable Postfix as a signed distribution package and has nothing
in it that we did not copy. Debian 13 ships 3.10.13 [probe], so a distroless-Debian image would need our own source build
and our own patching. The cost is musl: outbound DANE needs DNSSEC results from the C resolver and is UNVERIFIED there. DANE is not offered.

**Why Postfix runs without a shell.** Only `postfix start|check|reload` (it executes the shell script `postfix-script`,
`postfix/postfix.c:651`), the other `*-script` files, and the daemons `local`, `pipe` and `spawn` (`util/exec_command.c:92`)
need `/bin/sh`. None of them is in the image. `master -i` is made for PID 1 (`master/master.c:369`) and supervises its own children.

### Every executable, with its reason

| File | Reason |
|---|---|
| `/postfix-init` | our static program: start-up, `check`, `healthcheck` (approved) |
| `/usr/sbin/postconf` | checks the configuration, started by `postfix-init` (approved) |
| `master` | Postfix supervisor, PID 1 after start-up |
| `postscreen`, `dnsblog`, `tlsproxy` | port 25: blocklists and early talkers; DNS queries; STARTTLS for clients held in postscreen |
| `smtpd`, `cleanup`, `qmgr`, `trivial-rewrite`, `proxymap` | receive, queue, route, shared database connections |
| `lmtp`, `smtp` | delivery; outbound |
| `bounce`, `error` | delivery reports; the retry and error transports |
| `anvil`, `scache`, `tlsmgr`, `postlogd` | rate counters; connection cache; TLS sessions and random numbers; log to stdout |
| `showq` | lets a separate tools container list the queue (section 8) |
| `/lib/ld-musl-x86_64.so.1` | program loader; required, and able to start other programs |

All Postfix daemons are in `/usr/libexec/postfix`. Not executables but also copied: the libraries reported by `ldd`,
the `postfix-{pgsql,lmdb,ldap,mysql,sqlite,pcre}.so` plugins and their `dynamicmaps.cf`, `/usr/lib/sasl2/libplain.so*` (relay login; loaded at run time, so `ldd` does not show it),
ICU data, CA bundle, `/etc/passwd` and `/etc/group` (must include `nobody`, or `master` exits without a message [probe]),
`/etc/os-release`, and the apk database pruned to the copied packages so that a scanner sees them.
Left out: `sendmail`, `postdrop`, `pickup`, `postqueue`, `local`, `virtual`, `pipe`, `spawn`, `discard`, `flush`, `verify`, `qmqpd` and all scripts. A probe image of this shape was 22 MB and passed mail on every path below [probe].

### Ids, capabilities, writable paths

| Name | UID:GID | Use |
|---|---|---|
| `postfix` | 10025:10025 | daemons. Its **primary group is the access group for sockets that peers offer** |
| `postdrop` | gid 10026 | Postfix's `setgid_group`; needed by the configuration check |
| `mail-clients` | gid 10030 | may use the local-services socket, without login |
| `mail-stats` | gid 10032 | may read the queue listing (added after approval) |
| `mail-submission` | gid 10031 | may use the submission socket, with login |

`read_only: true`, `no-new-privileges`, `cap_drop: ALL`, then `SETUID`, `SETGID`, `DAC_OVERRIDE`. All listeners, postscreen and both socket
variants worked with exactly these three and no other [probe]. Without SETUID or SETGID `master` exits; without DAC_OVERRIDE the queue manager's
socket fails with "Permission denied" [probe]. Host networking would also need `NET_BIND_SERVICE`; on a Docker bridge it was not needed [probe].

| Path | Mount | Content |
|---|---|---|
| `/var/spool/postfix` | bind, persistent, root 0755 | queue; subdirectories created by `prepare-host.sh` |
| `/var/lib/postfix` | bind, 10025, 0700 | postscreen and TLS caches; may be lost |
| `/etc/postfix` | tmpfs, 1 MB | configuration, written at every start |
| `/override`, `/run/secrets` | bind, read-only | section 6 |
| socket directories | bind | section 4 |

No service is chrooted. That keeps socket paths absolute and the same for all daemons. It gives up a second barrier, which the shell-less, read-only image mostly replaces.

## 3. Listeners

| Listener | Default | Who may send | Where to |
|---|---|---|---|
| 25/tcp | on | everyone, after postscreen | hosted recipients only |
| 587/tcp, STARTTLS required | on | logged-in users | anywhere |
| 465/tcp, TLS from the first byte | on | logged-in users | anywhere |
| submission UNIX socket | off | logged-in users in a container with gid 10031 | anywhere |
| 2525/tcp, bound to one private address | off | the listed single addresses | anywhere |
| local-services UNIX socket | off | any process with gid 10030 | anywhere |

**Submission gets a socket too.** Internet mail programs can only use TCP, but a webmail container on the same host is also a submission client. The login and address
ownership rules are the same as on 587. There is no TLS on it, because the data stays inside the host's kernel. It has its own group, since
the other socket needs no login.

Only 25, 587 and 465 are published. 2525 is written into `master.cf` with its address, so it does not answer on other networks: from there
the connection was refused [probe].

**Trusted addresses.** On 2525 a client must have a listed address **and** a host name on that Docker network. Connections from the host arrive under the network's gateway address, which a container cannot reliably look up, so an address list
alone could trust the host by mistake. Docker's DNS names containers `<container>.<network>`, and Postfix accepts a name only if it leads back to the same address. The gateway has no such name, so it is refused **even when it is listed**; a wrong
`POSTFIX_SERVICE_NETWORK` refuses everyone [probe]. Only a resolver of yours that itself names the gateway under that network name would defeat this. `postfix-init` also refuses ranges, Postfix's own address and addresses outside the subnet of that interface. This needs a user-defined Docker network. The socket is the better choice on one host.

## 4. Connections: TCP or UNIX socket

`TARGET` variables take `inet:host:port` or `unix:/absolute/path`. Switching needs a new container, not a new image.
All rows marked "both" passed mail in both forms, in the shell-less image, with the three capabilities [probe].

| Connection | Direction | Offered | Variable | Socket path in the Postfix container | Directory owner:group, mode |
|---|---|---|---|---|---|
| PostgreSQL | out | both | `POSTFIX_DB_URI` | `/run/mail/pg/.s.PGSQL.5432` | `<peer uid>:10025` 2750 |
| LMTP | out | both | `POSTFIX_LMTP_TARGET` | `/run/mail/lmtp/lmtp.sock` | `<peer uid>:10025` 2750 |
| SASL (Dovecot protocol) | out | both | `POSTFIX_SASL_TARGET` | `/run/mail/sasl/auth.sock` | `<peer uid>:10025` 2750 |
| Milter | out | both | `POSTFIX_MILTER_TARGET` | `/run/mail/milter/milter.sock` | `<peer uid>:10025` 2750 |
| Policy service | out | both | `POSTFIX_POLICY_TARGET` | `/run/mail/policy/policy.sock` | `<peer uid>:10025` 2750 |
| Local services | in | both | `POSTFIX_SERVICE_ADDR` and its group; `POSTFIX_SERVICE_SOCKET` | `/var/spool/postfix/public/clients/smtp.sock` | `10025:10030` 2710 |
| Submission | in | both | `POSTFIX_SUBMISSION`; `POSTFIX_SUBMISSION_SOCKET` | `/var/spool/postfix/public/submission/smtp.sock` | `10025:10031` 2710 |

| TCP only | Reason |
|---|---|
| Upstream relay and outbound SMTP | the SMTP client passes every destination to `smtp_connect_inet`; a comment says `unix:` is left out on purpose (`smtp/smtp_connect.c:1421`) |
| Port 25 | internet senders are on other hosts; postscreen works on client IP addresses |
| DNS | the C resolver takes only IP addresses from [`resolv.conf`](https://man7.org/linux/man-pages/man5/resolv.conf.5.html) and uses UDP and TCP |

**Rules for sockets that a peer creates.** The host directory belongs to the peer's UID and to group 10025, with the setgid bit, so the socket gets
group 10025. The peer creates it with mode 0660 or 0770. Postfix mounts the directory read-only, which still allows connecting [probe]. The group must be Postfix's *primary*
one, because its daemons drop all other groups (`util/set_ugid.c:54`); `group_add` on the Postfix container has no effect.
The paths in the table are examples; the variable decides. A peer with two sockets, such as Dovecot, may use one directory for both.

**Rules for sockets that Postfix creates.**
- Postfix always sets them to 0666 (`util/unix_listen.c:99`) and this cannot be configured. **Access is controlled by the directory**, which
  gives others nothing. The client container gets `group_add: ["10030"]` or `["10031"]`. A client without the group got "Permission denied" [probe].
- They must lie below the queue directory. Only `public/clients` and `public/submission` are shared, never `public`, which holds Postfix's internal sockets.
- `master` binds them as user `postfix`, so that user must own the directory; a root-owned one failed [probe]. A lock directory `pid/unix.clients` or `pid/unix.submission` must also exist. `prepare-host.sh` creates all of these.

**Stale sockets.** Postfix removes its old socket before binding (`util/unix_listen.c:91`). Its services socket and PostgreSQL's socket worked again after a restart [probe]. Always mount the
*directory*. A mounted socket file keeps pointing at the deleted socket after the other side restarts.

**What a socket client looks like.** Postfix logs it as `localhost[127.0.0.1]`, or `[::1]` if only IPv6 is on [probe], and applies no rate limits, since these need a client address
(`smtpd/smtpd_peer.c:659`). A compromised service can therefore send at will within its sender rule. Each listener has its own
`syslog_name` and `milter_macro_daemon_name`, so logs and the milter can tell them apart.

**Sent unencrypted over TCP**, so for private networks only, never published: LMTP and milter (addresses, whole messages), policy (addresses), **SASL (passwords and tokens: prefer
the socket)**, port 2525 unless the client uses STARTTLS. PostgreSQL encrypts if the server offers it, without checking the server; add `sslmode=verify-full` and
`sslrootcert` to the URI for more.

**PostgreSQL's socket needs a password rule.** The stock image trusts every local socket client, so a process with only the group could log in as `postgres` [probe].
Initialise it with `POSTGRES_INITDB_ARGS=--auth=scram-sha-256`; an existing server needs the same in `pg_hba.conf`.

## 5. Accounts

Minimum schema. Your own tables may look different: provide views with these names and columns. Names are stored in lower case; Postfix lowers the lookup key itself (`ANN@Example.TEST` was found [probe]).

```sql
CREATE SCHEMA mail;
CREATE TABLE mail.domains (
  name text PRIMARY KEY CHECK (name = lower(name)), active boolean NOT NULL DEFAULT true);
CREATE TABLE mail.mailboxes (
  id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
  domain text NOT NULL REFERENCES mail.domains, local_part text NOT NULL CHECK (local_part = lower(local_part)),
  active boolean NOT NULL DEFAULT true, UNIQUE (domain, local_part));
CREATE TABLE mail.aliases (              -- one row per target
  domain text NOT NULL REFERENCES mail.domains, local_part text NOT NULL CHECK (local_part = lower(local_part)),
  mailbox_id bigint NOT NULL REFERENCES mail.mailboxes ON DELETE CASCADE,
  active boolean NOT NULL DEFAULT true, PRIMARY KEY (domain, local_part, mailbox_id));
CREATE TABLE mail.sender_grants (        -- further addresses a mailbox may send from
  domain text NOT NULL REFERENCES mail.domains, local_part text NOT NULL CHECK (local_part = lower(local_part)),
  mailbox_id bigint NOT NULL REFERENCES mail.mailboxes ON DELETE CASCADE, PRIMARY KEY (domain, local_part, mailbox_id));
```

The role `postfix_ro` has `USAGE` on the schema and `SELECT` on these four, nothing else.

```sql
-- virtual_mailbox_domains
SELECT 1 FROM mail.domains WHERE name = '%s' AND active
-- senders on 2525 and the services socket: an access table reads the result as an action
SELECT 'OK' FROM mail.domains WHERE name = '%s' AND active
-- virtual_mailbox_maps
SELECT 1 FROM mail.mailboxes m JOIN mail.domains d ON d.name = m.domain
 WHERE m.domain = '%d' AND m.local_part = '%u' AND m.active AND d.active
-- virtual_alias_maps
SELECT m.local_part || '@' || m.domain FROM mail.aliases a JOIN mail.domains ad ON ad.name = a.domain
  JOIN mail.mailboxes m ON m.id = a.mailbox_id JOIN mail.domains md ON md.name = m.domain
 WHERE a.domain = '%d' AND a.local_part = '%u' AND a.active AND ad.active AND m.active AND md.active
-- smtpd_sender_login_maps: the mailbox itself, and mailboxes with a grant
SELECT m.local_part || '@' || m.domain FROM mail.mailboxes m JOIN mail.domains d ON d.name = m.domain
 WHERE m.domain = '%d' AND m.local_part = '%u' AND m.active AND d.active
UNION
SELECT m.local_part || '@' || m.domain FROM mail.sender_grants g JOIN mail.domains gd ON gd.name = g.domain
  JOIN mail.mailboxes m ON m.id = g.mailbox_id JOIN mail.domains d ON d.name = m.domain
 WHERE g.domain = '%d' AND g.local_part = '%u' AND gd.active AND m.active AND d.active
```

In the image each query is one line. They gave the expected answers over TCP and the socket [probe]: known 250; unknown, disabled, and alias with only a disabled target 550; inactive domain 554;
own and granted sender accepted; another user's address and an ungranted alias `553 ... not owned by user`.

- **The SASL server must return the full mailbox address as the user name.** Ownership compares it with the query result.
- Aliases point to hosted mailboxes only, so an alias can never accept mail that has no destination. Forwarding to other servers is not offered: it breaks SPF without sender rewriting.
- If an address is both a mailbox and an alias, the alias wins. An alias row pointing to the mailbox itself keeps a copy there.
- Values are quoted and escaped with `PQescapeStringConn` (`global/dict_pgsql.c:233`). All lookups go through `proxy:` to share connections.

**When a change applies:**

| Change | Effective |
|---|---|
| add, disable or remove a mailbox, alias or sender grant; disable a domain | next `RCPT TO` |
| **add a domain** | an smtpd process that already refused it remembers this (`smtpd/smtpd_check.c:873`) until it retires, after 100 sessions or 100 s idle. A SIGHUP fixes it at once [probe]. This is a reload, not a restart; send it before publishing the MX record |

**An address that is given to a new person** within the queue lifetime can receive mail that was still queued for the old one, because the queue stores addresses. The README advises to wait 7 days.

**Database down:** known and unknown recipients both get `451 4.3.0 Temporary lookup failure` [probe]. Afterwards a process waits up to 60 s before it connects again (`global/dict_pgsql.c:635`).

## 6. Configuration

Precedence, lowest to highest: compiled-in defaults, environment variables, `/override/main.cf`, `/override/master.cf`.
A `main.cf` entry replaces that parameter. A `master.cf` entry with the name and type of a default service replaces it **completely, its protective `-o` settings included**; others are added.

| Variable | Default | Notes |
|---|---|---|
| `POSTFIX_HOSTNAME` | **required** | full name; must match reverse DNS and the certificate |
| `POSTFIX_POSTMASTER` | **required** | hosted address that receives `postmaster` mail, see below |
| `POSTFIX_DB_URI` | **required** | `postgresql://postfix_ro@postgres:5432/mail` or `postgresql://postfix_ro@/mail?host=/run/mail/pg`; `password` and `passfile` in it are refused |
| `POSTFIX_LMTP_TARGET`, `POSTFIX_MILTER_TARGET` | **required** | section 4. No default: a missing milter must not go unnoticed |
| `POSTFIX_SUBMISSION` | `on` | 587 and 465 |
| `POSTFIX_SASL_TARGET` | **required** if 587/465 or the submission socket is on | section 4 |
| `POSTFIX_POLICY_TARGET` | empty = off | section 4 |
| `POSTFIX_SUBMISSION_SOCKET`, `POSTFIX_SERVICE_SOCKET` | `off` | |
| `POSTFIX_SERVICE_ADDR`, `POSTFIX_SERVICE_CLIENTS`, `POSTFIX_SERVICE_NETWORK` | empty = off | set all three or none: Postfix's own address for 2525; list of single client addresses; full Docker name of the network, lower case (Compose: set `name:`) |
| `POSTFIX_RELAYHOST`, `POSTFIX_RELAY_TLS_LEVEL` | empty, `verify` | `[host]:port`; `verify` or `secure` |
| `POSTFIX_RELAY_PASSWORD_FILE`, `POSTFIX_RELAY_CA_FILE` | empty = no login; CA bundle of the image | `texthash:` file; own CA |
| `POSTFIX_TLS_CHAIN_FILE` | `/run/secrets/tls/chain.pem` | private key first, then the chain |
| `POSTFIX_DNSBL_SITES`, `POSTFIX_DNSBL_THRESHOLD` | section 7, `3` | needs your own resolver through `dns:`, or the start is refused; empty = no blocklists |
| `POSTFIX_POSTSCREEN_ACCESS_FILE` | empty | CIDR table of addresses to allow or refuse |
| `POSTFIX_QUEUE_LIFETIME` | `7d` | sets `maximal_queue_lifetime` and `bounce_queue_lifetime` |
| `POSTFIX_MESSAGE_SIZE_LIMIT` | `26214400` | bytes |
| `POSTFIX_RATE_CONN_PER_MIN`, `_MSG_`, `_RCPT_`, `_AUTH_` | `30`, `60`, `120`, `10` | per client address and listener; starting values. Sockets and trusted clients are exempt |
| `POSTFIX_INET_PROTOCOLS` | `ipv4` | |

Each variable has a strict format; line breaks and `$` are refused, so a value cannot add a second setting.

**Secrets** are files in `/run/secrets`, mode 0600, owner 10025. The database password is a libpq [password file](https://www.postgresql.org/docs/18/libpq-pgpass.html), `/run/secrets/pgpass`, with one line
`*:*:mail:postfix_ro:<password>` that serves both transports. `postfix-init` adds `passfile=/run/secrets/pgpass&connect_timeout=5` to the URI in every lookup file [probe]. The password itself must not be in the URI, because Postfix logs the whole URI when a connection fails [probe].

**Postmaster.** smtpd accepts `RCPT TO:<postmaster>` without a domain before any recipient check, as RFC 5321 requires (`smtpd/smtpd_check.c:5096`). Without an alias
such mail is routed to the server's own name and can never be delivered; with `virtual_alias_maps = inline:{{postmaster=...}}, <database>` it was routed to that mailbox [probe]. It should also get Postfix's own error notices (UNVERIFIED).
`postmaster@` of each hosted domain is an ordinary alias that you create.

### Protective defaults

| Listener | `mynetworks` | client | relay | sender |
|---|---|---|---|---|
| 25 (`smtpd pass` behind postscreen) | empty | - | `reject_unauth_destination` | - |
| 587, 465, submission socket | empty | - | `permit_sasl_authenticated, reject` | refuse `<>`, then `reject_sender_login_mismatch` |
| 2525 | the listed addresses | `check_client_access inline:{{.<network> = permit_mynetworks}}, reject` | `permit_mynetworks, reject` | `check_sender_access` on hosted domains, then `reject` |
| services socket | `127.0.0.1 [::1]` | `permit_mynetworks, reject` | the same | as 2525 |

- **Login:** `smtpd_sasl_type = dovecot` (the built-in type is `cyrus`) and `smtpd_sasl_path` from the variable. `smtpd_sasl_auth_enable` is on for the submission listeners **only**: an smtpd with SASL whose server is
  unreachable dies at connect (`smtpd/smtpd_sasl_glue.c:259`). With this split, port 25 kept accepting mail while the SASL server was stopped [probe]. 587 has `smtpd_tls_security_level=encrypt`, 465 `smtpd_tls_wrappermode=yes`, both `smtpd_tls_auth_only=yes`.
- **Long tokens.** Postfix cuts a command line at 2048 bytes, so a 3000-byte token sent within the `AUTH` command failed with 535. With `line_length_limit=12288` on the submission listeners it worked up to the SASL limit of 12288 bytes [probe], the size RFC 4954 requires a server
  to accept ([`smtpd_sasl_response_limit`](https://www.postfix.org/postconf.5.html#smtpd_sasl_response_limit)).
- **Empty sender** needs its own rule, because the ownership check skips it (`smtpd/smtpd_check.c:4585`). Cost: read receipts with an empty sender are refused on submission.
- **Services** may use any address in an active hosted domain, such as `noreply@`; other domains and the empty sender are refused.
- **Delivery:** `virtual_transport = lmtp:<POSTFIX_LMTP_TARGET>`, so `lmtp:inet:host:port` or `lmtp:unix:/path`. The built-in default, `virtual`, is not in the image.
- **Filtering:** `smtpd_milters` on every listener, `milter_default_action = tempfail`. The policy service sits in `smtpd_recipient_restrictions`; relay control is evaluated separately and first, so a policy answer cannot open a relay.
- `mydestination`, `local_recipient_maps`, `alias_maps`, `relay_domains`, `parent_domain_matches_subdomains` empty; `local_transport = error:...`.
- `disable_vrfy_command = yes`; ETRN hidden (`smtpd_discard_ehlo_keywords`) **and** refused (`smtpd_etrn_restrictions = reject`); `smtpd_helo_required = yes`.
- [SMTP smuggling](https://www.postfix.org/smtp-smuggling.html): `smtpd_forbid_bare_newline = reject`, stricter than the default `normalize`, and `smtpd_forbid_unauth_pipelining = yes`.
  `smtpd_forbid_bare_newline_exclusions` is empty: its default, `$mynetworks`, let a bare newline through on the services socket [probe]. A service that sends bare newlines is therefore refused.
- **TLS 1.2 floor in both directions:** `smtpd_tls_protocols`, `smtpd_tls_mandatory_protocols` and the `smtp_` and `lmtp_` pairs are `>=TLSv1.2`; the default is `>=TLSv1` [probe]. `tlsproxy` has its own `tlsproxy_tls_*` settings, which follow the
  `smtpd_tls_*` values **of `main.cf`**, not an `-o` on a listener. So certificate and TLS versions are set in `main.cf`.
- Port 25 and direct outbound delivery use TLS when offered (`may`); refusing plain text there would lose mail. The relay must present a valid certificate.
- **Relay login:** PLAIN, and only over verified TLS (`smtp_sasl_tls_verified_security_options = noanonymous`; the options for unverified connections keep forbidding PLAIN). With `verify` mail was sent; with `encrypt` the password was not sent and the mail stayed queued [probe].

### Overrides

Overrides are free (your decision). With one in place, the image no longer promises what the override changes. `start` and `check` print, without stopping:

- `WARNING: <listener>: <parameter> may weaken <relay, TLS, login, filtering, smuggling, VRFY>` when the effective value of a protective default above is neither the default nor known to be stricter. Checked per listener, using `postconf -x` and `postconf -Px`.
- `WARNING: <name> changed by override, effect not checked` for everything else, except a short list of harmless settings such as timeouts and log levels.

The warnings do not look into lookup tables and do not judge combinations.

**Values that come from `/override` are never printed**, since they can hold credentials. Warnings, `check` and messages passed on from Postfix programs show only the parameter, file and line; `postconf` by itself prints the
value of a misspelt parameter [probe]. Postfix's own log at run time is not covered, so credentials belong in `/run/secrets`.

### Start-up, `check` and healthcheck

`postfix-init` runs at every container start, renders the files into the tmpfs, checks them, and replaces itself with `master -i`. It is needed because `master` alone is not a safe start: with a missing `main.cf`, a bad number
or a listener address it cannot bind it exits 1 **without any message**, it ignores misspelt parameters, and with a damaged TLS key it runs and answers `454 TLS not available` [probe].

| Exit code | Checked |
|---|---|
| 10 `ERR_MISSING_VARIABLE` | required variables; only part of the 2525 group set |
| 11 `ERR_INVALID_VALUE` | formats; `password` or `passfile` in the database URI; address range in the client list |
| 12 `ERR_POSTFIX_REJECTED` | `postconf` reports an error or an unused (misspelt) parameter; a service names a program that is not in the image; a **trial run** finds an invalid value |
| 13 `ERR_UNSAFE_CLIENT` | trusted client is Postfix itself or outside the subnet |
| 14 `ERR_SECRET_UNUSABLE` | secret missing or with wrong owner or mode; key damaged or not matching; certificate expired, not yet valid or for another name. Covers every certificate file that a listener or `tlsproxy` will load, overrides included |
| 15 `ERR_RUNTIME_LAYOUT` | queue, lock or socket directory missing or with wrong owner or mode; a listener address that cannot be bound (tried once, before `master` starts); a public or unknown resolver while the lists from `POSTFIX_DNSBL_SITES` are in effect (section 7) |

- **Trial run:** each program in `master.cf` is started with its real arguments plus `-V`, but without `-t`. It reads and checks all its settings, then stops with "no transport type specified" (`master/single_server.c:695`) before it touches
  queue or sockets. Any other output is an error. All daemons of the image behaved this way, and `smtpd_timeout = abc` was caught [probe]. `postconf -M` checks the fields of
  `master.cf`. `master -t` adds only the numbers that `master` itself reads from `main.cf`; it also fails while another Postfix holds the same queue [probe].
- **Not found at start:** a misspelt word inside a restriction list and faults in lookup tables. Postfix reads these on first use and then answers `451 4.3.5 Server configuration error`, so mail is deferred, not let through [probe].
- An unreachable peer does not stop the start; section 7 shows what each listener then answers.
- `check` does the same without starting anything, prints the warnings and the rendered files (override entries by name only), and skips the queue, address, bind and resolver checks. It runs `master -t` on a copy of the
  configuration whose `queue_directory` is an empty directory in the tmpfs, because the live container holds the lock of the real queue; this passed with the live queue mounted and still caught a bad number [probe]. So it can run with `--network none` next to the live container. Run it before every change: a wrong
  configuration keeps Postfix down until it is corrected.
- **Healthcheck:** connects to port 25 on `127.0.0.1`, on `[::1]` if only IPv6 is on, or on the address an override binds it to; `postfix-init` works this out from the effective settings at start and notes it in the tmpfs. Without any port 25 listener, start warns that the
  container will be unhealthy. It reads the greeting, completes a TLS 1.2+ handshake and checks dates and name of the served certificate. `postscreen_access_list` permits both loopback addresses first, which skips the greeting delay (0.1 s instead of 5.6 s [probe]) and gives no
  relay rights. Another address waits for that delay, so Docker's timeout is 15 s. It also reports unhealthy while the milter is down (`454 4.3.0 Try again later` [probe]). It does not test 587, 465, lookups or delivery.
- `posttls-finger` cannot serve as healthcheck: it returns 0 even when the connection fails (`posttls-finger/posttls-finger.c:2314`).

Go is used because its standard library has the TLS client, certificate parsing and `execve`. Every function has a table test with accepted and refused input; a failing test or an untested function fails the image build.

## 7. Filtering at the door and failures

**postscreen** drops clients that talk before the greeting and clients on blocklists (`postscreen_greet_action` and `postscreen_dnsbl_action = enforce`). A new client waits about 6 s once; a passed test is remembered for a day (greeting)
or up to an hour (blocklists). The tests that need a reconnect stay off: they would delay every new sender.

| List | Terms, read on 2026-12-25 | Use |
|---|---|---|
| [PSBL](http://psbl.org/howto/) | "Anybody is free to use PSBL"; no limit stated | default, weight 2 |
| [SpamCop](https://www.spamcop.net/bl.shtml) | "as is"; calls itself aggressive and advises tagging over blocking; the page names no limit and says nothing on commercial use | default, weight 2: never blocks alone |
| [Spamhaus ZEN](https://www.spamhaus.org/blocklists/dnsbl-fair-use-policy/) | free only for **non-commercial** use by small and medium organisations at matching volume; others need a paid feed | off until you confirm (Q1); then weight 3, blocks alone |

Default: `psbl.surriel.com=127.0.0.2*2 bl.spamcop.net=127.0.0.2*2`, threshold 3, so an address must be on both. With Q1 answered "yes", add `zen.spamhaus.org=127.0.0.[2..11]*3`; this is clearly the more effective setting.
The part after `=` matters: list operators answer blocked or public resolvers with codes such as `127.255.255.254`, and without the filter that would count as "listed" and refuse all mail. With it the client was accepted [probe]. Whether PSBL and SpamCop cover IPv6 is UNVERIFIED.

**Resolver.** Give the container your own recursive resolver with Compose `dns:`. Docker hides it behind `127.0.0.11`, but writes the real address into a comment in `/etc/resolv.conf` (`ExtServers` [probe]). While the lists from `POSTFIX_DNSBL_SITES` are in effect for a postscreen service,
`postfix-init` **refuses to start**, so no query leaves, unless every resolver is a known private address. That includes a missing `dns:` setting, shown as `host(...)`: on this host it leads to a resolver list with a public one in it [probe].
It cannot see where a private resolver forwards to. An override that clears or replaces `postscreen_dnsbl_sites` ends this check and only prints a warning; use it if your own resolver has a public address.

| Down | Effect |
|---|---|
| PostgreSQL | 451 on 25 and 2525; queued mail waits |
| Milter | 451 or 454 on every listener, seen on 25 and both sockets [probe] |
| LMTP server | mail accepted and queued, delivered later [probe] |
| SASL server | 587, 465 and the submission socket close the connection, port 25 is unaffected [probe]. They recover up to 60 s after it returns (`global/mail_params.h:955`) |
| Policy service, if configured | `451 4.3.5` [probe] |
| Resolver | outbound mail deferred; **blocklist checks count as "not listed"**, and mail is still filtered by the milter [probe]. A resolver that wrongly answers "no such domain" makes outbound mail bounce at once |

Queued mail is returned to its sender after 7 days. This is a threshold, not a deadline: age is checked after a failed attempt (`qmgr/qmgr_active.c:457`).

## 8. Operation

| Task | How |
|---|---|
| reload after a new domain or a renewed certificate | `docker compose kill -s HUP postfix`. This re-reads the rendered files; it does not run the checks. The healthcheck then notices a broken certificate |
| change a variable or an override | `check` first, then recreate the container |
| stop | SIGTERM; exit 0 within about a second [probe]. Open sessions are cut; accepted mail is in the queue |
| list or delete queued mail | the `builder` stage, tagged separately and run with only the queue mounted: `postqueue -p`, `postsuper -d`. It has a shell and is **not** part of the Postfix image |

Logs go to stdout through Postfix's own `postlogd` (`maillog_file = /dev/stdout`, [MAILLOG_README](https://www.postfix.org/MAILLOG_README.html)).

The README lists every variable, port, mount, id, mode, capability and exit code, one Compose example per transport, the peer settings Postfix depends on (socket mode, user name format, password rule), DNS records, and the limits named in this plan.

## 9. Tests

`tests/run.sh` uses its own Compose project on `internal` networks, publishes no port and never queries a real blocklist or sends mail out. It runs **T1 to T12 twice**, with all peers over TCP and then over UNIX sockets.
**Controls** remove one guard, mostly through `/override`, to prove that the test can fail; the matching warning must then appear.

- **Clients and the postscreen cache:** a client that has passed once is not checked again for up to an hour. Each blocklist or greeting case therefore uses a client address not used before, or starts with an empty `/var/lib/postfix`; removing the cache needs a stopped container. The test zone has a TTL of 1 s.
- **No secrets in the output:** `client.py` prints `AUTH <mechanism> <redacted>`, and the runner searches all output and logs for the test passwords and tokens,
  and for a marker password in an inline relay password map in `/override`, once under the right and once under a misspelt parameter name, with `start` and `check`.

| # | Test | Expected | Control or deliberate failure |
|---|---|---|---|
| T1 | internet mail to a mailbox and to an alias with two targets; read back | delivered, body equal, milter header present | a changed body makes the comparison fail |
| T2 | login with PLAIN, OAUTHBEARER and XOAUTH2 on 587, 465 and the submission socket; one local and one outside recipient; the socket also with `POSTFIX_SUBMISSION=off` | 235; both delivered | wrong password, inactive token: 535 |
| T3 | tokens of 3000 and 8800 bytes, inside `AUTH` and as a separate line | 235 | default `line_length_limit`: 535 |
| T4 | services: 2525 from a listed address, services socket with gid 10030 | delivered inside and outside | unlisted address: 554 for hosted recipients too; no group: "Permission denied" |
| T5 | **relay attempt without login, on every listener**, sender unowned by anyone | 25: 554 outside; 587, 465, submission socket: 554 outside and inside; 2525 unlisted: 554 | `mynetworks=0.0.0.0/0` with `permit_mynetworks` on 25: relays, warning printed |
| T6 | unknown and disabled mailbox, inactive domain, alias with a disabled target, SQL injection string as recipient | 550, 550, 554, 550, 550 | a known address in the same session: 250 |
| T7 | sender rules: another user's address, granted and ungranted alias, `<>`; on 2525 a foreign domain, a subdomain, `<>` | 553, 250, 553, 554; 554 each | own address: 250 |
| T7a | logged in, own envelope sender, another user's `From:` header, on each submission listener | 550 from the stand-in milter, which checks the user in `{auth_authen}` against a fixed ownership list that matches `schema.sql` | own mailbox as envelope sender with a granted alias in `From:`: 250; an ungranted alias: 550; check in the stand-in off: the forgery gets 250, so Postfix alone does not catch it |
| T8 | add, disable and remove mailbox, alias and grant, same smtpd process | next command reflects it | - |
| T9 | add a domain that was refused before | 554; 250 after SIGHUP, same container | not refused before: 250 at once |
| T10 | stop PostgreSQL, milter, policy, SASL, LMTP, resolver in turn | table in section 7 for every listener; later delivery | `milter_default_action=accept`: 250 and a warning, unfiltered mail gets in |
| T11 | milter refuses; policy refuses; policy not configured | 550; 550; mail accepted | - |
| T12 | restart each socket peer, then Postfix | works again without cleaning up | mounting the socket file instead of the directory: fails |
| T13 | listed test address; the same with STARTTLS; address that answers `127.255.255.254`; talking early | 550 naming the list, twice; accepted; refused | without the `=127...` filter the third is refused |
| T14 | outbound: MX lookup; relay with login and valid certificate | arrives | relay stopped, wrong password, wrong certificate: stays queued; `encrypt` by override: password not sent |
| T15 | AUTH before STARTTLS on 587; AUTH on 25; TLS 1.1 on 25, 587, 465 and through `tlsproxy`; TLS 1.1 receiver | 530; 503; handshake fails; no TLS 1.1 session | TLS 1.2 succeeds; floor lowered: TLS 1.1 negotiated |
| T16 | VRFY, ETRN, message above the limit, each rate limit, smuggling sequence with bare newlines on 25, 2525 and the services socket | refused; at most one message | `smtpd_forbid_bare_newline=no`: two messages; default exclusions: not refused on 2525 and the services socket |
| T17 | queue with undelivered mail, three cases: restart, recreate, kill `master` | same queue ids, delivered, each time | queue on tmpfs: lost after a restart [probe] and after recreation |
| T18 | short queue lifetime with LMTP down | returned to the sender with a notice | LMTP back before that: delivered |
| T19 | one case per reason in the exit code table, among them an unbindable override listener, a bad `master.cf` field, a bad number for `master`, the submission socket without a SASL target | that code, a clear message, port 25 closed | the same input with `master` started directly: silent exit or broken service |
| T19a | blocklists on by variable, with a resolver on a public-range address (203.0.113.0/24, on an internal test network), and without `dns:` | code 15; **no query** in the test resolver's log | the lists set by override instead: starts with a warning, and the resolver logs the queries. Lists cleared by override: starts, no query |
| T20 | overrides that weaken each protective default: in `main.cf`, as `-o`, by replacing a service | starts; first kind of warning; the weakening is real | no override or a stricter value: no warning |
| T21 | 2525: client list with a range, Postfix's own address, another subnet; connection from the host **with the gateway address listed**; wrong network name | 11, 13, 13; 554; 554 for everyone | client rule replaced by `permit_mynetworks` through an override: the listed gateway relays, warning printed |
| T22 | healthcheck: normal; IPv6 only; port 25 bound to one address by override; damaged key after SIGHUP; expired certificate; smtpd that dies at connect | the first three healthy; the others unhealthy with a reason, while `master` still runs | - |
| T23 | `postmaster` without a domain | delivered to `POSTFIX_POSTMASTER` | alias removed: stays undeliverable |
| T24 | each capability removed; client with the wrong group on each socket; write outside the named paths | fails as in section 2; denied; read-only error | full set works |
| T25 | list all files of the exported image that have an execute bit or an ELF header; start `/bin/sh` | equals a reviewed list: the table in section 2 plus the libraries; "no such file" | with busybox added the test fails |
| T26 | Trivy scan with the database downloaded beforehand | findings and database date shown; Alpine packages and the Go program detected | without the apk database: 0 Alpine packages, Go program still detected, so the test fails |
| T27 | manual: publish 25 on a private address and connect from a second machine | log shows that machine's address | without a second machine the result stays UNVERIFIED |
| T28 | a sender listed in a PCRE, SQLite, MySQL and LDAP table (added after approval) | 554, naming the table | a sender in no table: 250 |

## 10. Decisions

| Decision | Reason |
|---|---|
| `scratch` from Alpine 3.25; `master -i` as PID 1 | section 2 |
| one Go program plus `postconf`; nothing else | your approval of 2026-12-25 |
| overrides may change anything and only warn; queue lifetime 7 days | your decisions |
| peers without defaults, start refused if missing | a forgotten milter or login server must be noticed |
| directories, not socket modes, control access | Postfix leaves no other way |
| submission over a socket is offered, off by default | webmail on the same host |
| SASL only on submission | port 25 survives a login outage |
| filter, tests and queries are written for any milter, LMTP and Dovecot-protocol login server | the image does not depend on Dovecot or Rspamd |

## 11. Requirements that cannot be met literally

| Requirement | Finding | Proposal |
|---|---|---|
| hand **every** message to the milter | Postfix's own bounces are excluded by default, and the manual calls filtering them "generally not safe" ([`internal_mail_filter_classes`](https://www.postfix.org/postconf.5.html#internal_mail_filter_classes)) | leave them out; they are unsigned (Q2) |
| a logged-in sender may only use own addresses | Postfix checks the envelope, not the `From:` header | when the macro `{auth_authen}` is set, the milter must refuse mail whose `From:` address that user does not own by the rule of section 5 (own mailbox or a grant). Postfix sent the macro, and a refusal based on it worked [probe]. Named in the README |
| no public resolver | the image refuses a public or unknown one, but cannot see where a private one forwards to (section 7) | your own recursive resolver, through `dns:` |
| refuse to start on invalid configuration | errors inside restriction lists and lookup tables show on first use | accepted as a limit: mail is deferred, not lost (section 6) |
| no world-writable permissions | Postfix's sockets are 0666 | closed directories (section 4) |
| changes without a restart | a new domain may need a SIGHUP | section 5 |

## 12. Risks

- **Client addresses.** If Docker's setup makes internet clients appear under the gateway address, blocklists and rate limits stop working. T27 checks this; behaviour on your host is UNVERIFIED.
- **`DAC_OVERRIDE`** lets the container's root ignore file permissions, on every mounted directory too. Mount only what is listed. `DAC_READ_SEARCH` also worked [probe] but is not safer, since it allows [`open_by_handle_at`](https://man7.org/linux/man-pages/man7/capabilities.7.html).
- **Repeated failed logins** can delay the SASL server beyond Postfix's fixed 10 s (`xsasl/xsasl_dovecot_server.c:95`); the client then sees 454 instead of 535 [probe].
- **Patching:** a fix in Postfix, OpenSSL, libpq or Go needs a new image. If Alpine removes the pinned package version, the build fails instead of taking another one.
- **Rootless Docker and user namespaces** change the ids on the host side. UNVERIFIED.

## 13. Open questions

None blocks the build; each has a default.

1. **Is the mail use non-commercial, and how many messages a day?** Only then may Spamhaus ZEN be used free of charge. Default: off.
2. **May Postfix's own bounces stay unfiltered and unsigned?** Default: yes.
3. **Is an upstream relay needed now, and with which login method?** Default: PLAIN over verified TLS; others need one more library file in the image.
4. **Is the separate tools image acceptable** for listing and deleting queued mail? Default: yes. Without it `showq` can be dropped too.

Assumptions: one Linux host with Docker Compose and root-run Docker; IPv4 unless switched on; x86-64 only; the certificate is issued outside and its tool can send the SIGHUP.

## 14. Done when

The image builds, all tests pass with their output shown, the README is complete, and digests, list terms and source references are looked up again. Anything untested is marked UNVERIFIED.

## 15. Differences found during implementation

| Planned | Built | Why |
|---|---|---|
| a name error is a resolver matter (section 7) | `lmtp_delivery_status_filter` (and `smtp_delivery_status_filter` with a relay) turns `5.4.4` into `4.4.4` | with the LMTP server's container stopped, Docker's DNS answered "host not found" and Postfix **bounced** the mail (seen in T10) |
| trial run "with its real arguments" | the arguments without `master`'s `-u`, all services side by side | a child that changed user could not be stopped and start-up hung; each program sleeps 1 s after the expected message, about 30 s in sequence |
| test receivers: Mailpit | a receiver in `tests/peers/peers.py` | one stand-in file covers plain, login and TLS 1.1 receivers |
| test driver in `run.sh` | `run.sh` starts `run.py` | |
| T17 control: queue on tmpfs | queue on a host directory that is recreated | an empty tmpfs is refused at start (code 15) |
| secrets are mode 0600 | 0600 or the stricter 0400 | a read-only secret store sets 0400 |
| configuration readable by all in the container | `main.cf` and `master.cf` are 0640, group `postfix` | overrides can hold credentials |
| trial run with the environment of master | it also sets `MAIL_LOGTAG` to a long placeholder | with `-V`, Postfix 3.11.8 can print freed memory as its log name once the settings rename it, which failed start-up in under 1 % of starts |
| no statistics interface | `POSTFIX_STATS_SOCKET` (default `off`): a `showq` socket in `public/stats` for group 10032 (test T29) | your decision of 2026-12-26 |
| T10 stops the milter and the policy service | each target in turn points where nothing listens | both stand-ins run in one container, so stopping it cannot tell them apart |
| T24 writes outside the named paths | it does so from the image with busybox added | the image has no program that writes a file |
| PostgreSQL lookups only | also `postfix-ldap`, `postfix-mysql`, `postfix-sqlite` and `postfix-pcre`, with their libraries and four MySQL login plugins (test T28) | your decision of 2026-12-25; the image grew from 24 to 27.4 MB |
| override values are never printed by `postfix-init` | values shorter than four characters are not hidden | replacing them would mangle every message |
| base and packages pinned, never `latest` (sections 2, 3, 14 and `PROMPT.md`) | the builder follows the latest stable Alpine and upgrades its packages | your decision of 2026-12-26: releases follow Alpine's Postfix (`release-workflow-plan.md`) |

Start-up takes about 5 to 9 seconds from container start to `daemon started`.
