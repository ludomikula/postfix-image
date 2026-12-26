# Task
Create `images/postfix/`, containing a Dockerfile that builds a hardened Postfix
image, with its start-up program, default config, tests and README.

The work covers the Postfix image only. Dovecot, Rspamd, ClamAV, PostgreSQL, the
DNS resolver and the identity provider run in their own containers and are not
designed or configured here, apart from what Postfix needs to connect to them.

**The image must not contain any other service**: no other daemon, server, agent,
process supervisor or log daemon. If you think something must be added, ask me
first, saying what it is, why Postfix cannot do without it and what the
alternative is.

Approved exception (2026-12-25): one small static program of our own for
start-up and healthcheck. It renders and validates the configuration on every
start, then runs Postfix's `master`. It also has a `check` mode, which validates
and prints the configuration without starting Postfix. It is not a service.
Postfix's own `postconf` is approved too, so that this program can check mounted
overrides, which may change any parameter. Anything else still needs approval.

**Create a plan first. Do not write any code, Dockerfile or config until I
approve it.**

# Plan
Write one plan as local Markdown, `images/postfix/docs/postfix-plan.md`, short
enough to review in one sitting (about 500 lines at most).

- Files to create, image contents, ports, sockets, bind mounts, variables,
  acceptance tests with deliberate failures, decisions, risks, open questions.
- Look up versions, digests and product behaviour in official documentation or
  source code, and cite them. Mark anything unchecked as UNVERIFIED.
- Ask me about missing input that would change the design. For minor gaps, state
  your assumption and continue.
- If a requirement is impossible or unwise, say so and propose an alternative.
  Do not quietly drop or weaken it.

# Role of Postfix
The MTA of a mail server with virtual domains:
- receives mail from the internet (25)
- accepts authenticated submission (587 STARTTLS, 465 TLS)
- accepts mail from local services over TCP and a UNIX socket
- delivers local mailboxes over LMTP and sends outbound mail, directly or
  through an optional upstream relay

# Connections
| Peer | What Postfix does with it |
|---|---|
| PostgreSQL | lookups for domains, mailboxes, aliases, sender ownership |
| LMTP server (Dovecot) | delivery |
| SASL server (Dovecot) | authentication on submission; passes on OAUTHBEARER and XOAUTH2 |
| Milter (Rspamd) | hands every message over for filtering and signing |
| Policy service | optional, off unless configured |
| DNS resolver | MX lookups and DNSBL lookups in postscreen |
| Upstream relay | optional outbound delivery |
| Local services | hand mail to Postfix |

**Socket option.** Wherever a peer can communicate through a UNIX socket, the
image must offer that as an option besides TCP, chosen by configuration without
rebuilding. This applies in both directions. List the connections that can only
use TCP, with the reason.

- Define for each socket its path, owner, group and mode, and how a peer running
  under a different UID gets access without world-writable permissions. Handle
  chroot paths and stale sockets after a restart.
- Sockets are shared through bind-mounted directories and work only on one host.
- TCP connections to peers are for a private network only; document what is sent
  unencrypted.

# Behaviour
- Accounts are in PostgreSQL. The plan gives the queries and the minimum schema
  they need. Changes apply without a rebuild or restart.
- Reject unknown recipients during the SMTP session. A sender who is logged in
  may only use addresses they own.
- DNSBL lookups on client IPs happen in postscreen. Choose the default lists and
  state their usage terms. Do not send queries through a public resolver.
- If the database or the milter is down, defer with a 4xx. Never accept an
  unknown recipient or unfiltered mail. Queued mail may wait 7 days; after that
  it may be returned to the sender.

# Security
- Latest stable Postfix. Pin the base image by version and digest, never
  `latest`. Choose the base and justify it.
- Minimal base such as distroless or `scratch`: no shell, no package manager, no
  binary Postfix does not need. Build in a separate stage.
- List every executable in the image with the reason it is there.
- Postfix's master process needs root. Keep daemons unprivileged, drop all
  capabilities except those shown to be required, set `no-new-privileges`, and
  use a read-only root filesystem with named writable paths.
- Never an open relay with the image's own configuration. Anyone who can open a
  submission or local socket is a client, so its permissions are part of access
  control. Mounted overrides are free; what they change is the operator's
  responsibility, and weakened protections are reported as warnings.
- TLS 1.2 or later. No authentication without TLS on public ports. Certificates
  and secrets are mounted at runtime, none are in the image.
- Disable VRFY and unused services, protect against SMTP smuggling, and set
  message size and rate limits.
- Refuse to start on missing or invalid configuration.

# Operation
- Postfix in the foreground, logs to stdout, clean shutdown on SIGTERM.
- Settings through environment variables with safe defaults, plus mounted
  `main.cf`/`master.cf` overrides. Document the precedence.
- The queue persists on a local bind mount.
- Healthcheck that proves smtpd answers, not only that a process exists.

# Tests
A Compose file and script, with pinned images. Use real PostgreSQL, and small
stand-ins for the LMTP, login and milter peers (a stock Dovecot with fixed test
users will do for the first two). Check:
- mail is received, delivered over LMTP, submitted with a login, and relayed
- every connection works over TCP and, where offered, over a socket
- account changes take effect without a restart
- relay attempts, unknown recipients and forged senders are refused
- with the database or the milter stopped, mail is deferred
- a listed DNSBL test address is refused
- the queue survives a restart, and bad configuration stops startup
- the image contains no shell; a vulnerability scan, with findings reported

Show the output, including the refusals.

# Done when
The image builds, all tests pass, and the README covers every variable, port,
mount and permission. Mark anything untested as UNVERIFIED.
