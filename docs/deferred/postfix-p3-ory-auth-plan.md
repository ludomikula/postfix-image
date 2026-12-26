# Phase 3: submission with Ory authentication and MFA

Index: [postfix-plan.md](postfix-plan.md). Evidence labels and pinned digests are defined there.

**Outcome:** users submit mail on 587 and 465 with an OAuth2 token that can only be obtained with a second factor. No password reaches Postfix or Dovecot. Incoming mail
does not depend on Ory.

**Needs first:** phase 1 approved, Q4 (bridge), Q5 (other mail programs), Q6 (existing Ory, proxy, host names). Tests 9 and 14 also need phase 2.

## 1. How it works

```
 mail program --(1) browser: authorize + PKCE--> Hydra public (TLS proxy)
                     |                              |
                     v                              v
               Kratos login page: password + second factor
                     |                              |
                     v                              v
                auth-bridge /consent: is this session aal2? is the mailbox active?
                     |  yes: grant scope mail.submission, audience "mail"
 mail program <--(2) access token + refresh token --+
      |
      +--(3) AUTH OAUTHBEARER over TLS--> Postfix --> Dovecot --> auth-bridge /introspect --> Hydra admin
                                                        |                              \--> mail DB, Kratos admin
                                   (4) user = mailbox address <--------------------------+
```

## 2. Why Dovecot does not ask Hydra directly

Found by running Dovecot 2.4.5 and Hydra v26.2.0 and reading their source:

| Need | Dovecot directly to Hydra | Evidence |
|---|---|---|
| expiry, revocation | works: Hydra answers `{"active": false}` for revoked and unknown tokens | [probe] |
| scope | works, `scope` is a string | [probe] |
| refresh token used as access token | Hydra calls it active; caught by `active_attribute = token_use`, `active_value = access_token` | `oauth2/introspector.go:69`; [probe] with a stand-in server |
| **audience** | **fails**: Hydra sends `"aud": ["mail"]`; Dovecot drops arrays and logs `Token audience(s): (none)`, so correct tokens are refused too | `oauth2-request.c:103`; [probe] |
| **mailbox name** | only through `sub`. Extra claims arrive nested in `ext`, which Dovecot drops as well | [probe] |
| admin API kept away | Dovecot would need access to Hydra's whole admin API, which has no login | Hydra's public port answered 404 for introspection [probe] |

The Dovecot manual also describes local JWT validation followed by an online check. The 2.4.5 code returns after local validation (`src/auth/db-oauth2.c:872`), so it does not do that.

**Proposal (Q4): `auth-bridge`**, a small service in its own container with two listeners:

- **public, behind the TLS proxy: `/consent`.** Accepts a Hydra consent request only if the browser's Kratos session is `aal2` and belongs to the same identity.
- **private, reachable by Dovecot only: `POST /introspect`.** Asks Hydra, then checks `active`, `token_use`, issuer, audience and scope; finds the active mailbox for the identity;
  checks with Kratos that the identity is active; and answers with scalar fields `active`, `token_use`, `scope`, `aud`, `username`. Any other case answers `{"active": false}`.

Dovecot still checks `token_use`, `scope`, `aud` and the user name on that answer. So **the audience decision is made by the bridge and repeated by Dovecot**, not made by Dovecot alone as
PROMPT.md asks. A bug in the bridge is a login bug; it gets its own unit tests and needs review.

Alternative without the bridge's introspection: `introspection_mode = local` with 5-minute JWTs. Dovecot then checks signature, expiry, audience and scope itself, and logins survive a short Hydra outage,
but a revoked token works until it expires. That misses the revocation requirement.

## 3. MFA is enforced in the bridge, not only in Kratos

Kratos can act as Hydra's login provider (`oauth2_provider.url`) and checks the assurance level before accepting the login (`selfservice/flow/login/hook.go:89`). Its strictest setting,
`highest_available`, **accepts a password-only session if the user has not enrolled a second factor** (`session/manager_http.go:385`). So:

- Kratos: `session.whoami.required_aal` and `selfservice.flows.settings.required_aal` are `highest_available`; TOTP, WebAuthn and lookup secrets are enabled ([MFA overview](https://www.ory.com/docs/kratos/mfa/overview)).
- Bridge: `/consent` rejects anything below `aal2` with `access_denied` and shows how to enrol. It never trusts Hydra's `skip` flag, and does not ask Hydra to remember a consent.
- Only registered clients get the scope `mail.submission` and the audience `mail`: authorization code with PKCE, no password or implicit grant.

**What MFA does not cover:** the second factor is asked when the token is issued, not for each message or refresh. A stolen refresh token works until it is revoked or expires.
Defaults: access token 15 minutes, refresh token 30 days with rotation. A recovery flow that bypasses the factor would weaken all of this, so account recovery is reviewed in this phase.

## 4. Linking mailboxes and identities

`mailboxes.kratos_identity_id` (phase 1) holds the Kratos identity id, one to one. Hydra's subject is that id. It is set with the new administration function `set_mailbox_identity`. The bridge reads the link with its own read-only role and never reads Ory's tables.

**The e-mail trait in Kratos is never used to choose the mailbox**, since users may be able to change it.

| Event | Order | Effect |
|---|---|---|
| new user | create identity through the Kratos admin API, then the mailbox, then `set_mailbox_identity` | no access until all three are done |
| disable mailbox | database only | next login refused by the bridge; next message refused as sender not owned; incoming mail refused |
| disable identity | Kratos | next login refused by the bridge |
| delete | disable the mailbox, revoke Hydra sessions, delete the identity, remove the mailbox | the address stays reserved until it is released (phase 1, section 6) |

A command `reconcile` in the bridge lists mailboxes whose identity is missing or inactive, and identities without a mailbox. It reports and changes nothing. Sessions already open in Postfix or Dovecot are not cut by any of these steps.

## 5. Files, services and variables

```
images/postfix/init/                             + 587 and 465, variables below, unit tests
images/postfix/db/bootstrap.sql                  + role bridge_ro
images/postfix/db/migrations/0004_identity.sql
images/postfix/deploy/compose.yml                + the services and networks below
images/postfix/tests/compose.p3.yml, run-p3.sh, lib/oauth_browser.py
images/postfix/tests/dovecot/dovecot.conf        + auth service, oauth2, IMAP
images/postfix/tests/ory/kratos.yml, identity.schema.json, hydra.yml
images/postfix/tests/rspamd/local.d/settings.conf, force_actions.conf
auth-bridge/   (location is your choice)         Go as in phase 1, standard library where possible, own image
```

| Service | Networks | Exposed |
|---|---|---|
| `hydra` public 4444 | `ory-public` | through the TLS proxy only |
| `hydra` admin 4445 | `ory-admin` (internal) | bridge and Kratos only |
| `kratos` public 4433, admin 4434 | `ory-public`; `ory-admin` | public through the proxy; admin never |
| `kratos-ui` | `ory-public` | through the proxy; [v26.2.0](https://hub.docker.com/v2/repositories/oryd/kratos-selfservice-ui-node/tags/v26.2.0), `oryd/kratos-selfservice-ui-node:v26.2.0@sha256:46a7bac1ad0c67c692b37d0380613fd4618fd751afac2c5314aa8d3ae77ef1f0` in tests |
| `auth-bridge` | `ory-public`, `ory-admin`, `mail-auth`, `mail-db` | `/consent` through the proxy; `/introspect` is bound to its address on `mail-auth` only |
| `dovecot` | + `mail-auth`, + `imap-ext` | 993 (IMAP over TLS, own certificate) through `imap-ext`; never on `ory-admin` |
| `postfix` | unchanged | 587, 465 through `mail-ext`; on no Ory network |

`mail-auth` and `ory-admin` are internal, like the phase 1 networks. `imap-ext` is a normal network that holds only Dovecot, which cannot publish a port from internal networks. Hydra and Kratos have their own databases on a network of
their own.

| Postfix variable | Default |
|---|---|
| `POSTFIX_SUBMISSION` | `off` until this phase is configured |
| `POSTFIX_SUBMISSION_PUBLISH_ADDR` | `127.0.0.1`; read by Compose only, for 587 and 465 |
| `POSTFIX_SASL_TARGET` | `unix:/run/mail/dovecot/auth.sock`, in the phase 1 directory; or `inet:dovecot:3659` |
| `POSTFIX_SUBMISSION_RATE_MSG_PER_MIN` | `30` |

SASL over TCP carries bearer tokens unencrypted, which is why the UNIX socket is the default. Dovecot's requests to the bridge cross `mail-auth` unencrypted too, unless the bridge gets a certificate. Dovecot's `auth_debug` stays off: debug output is not reviewed for token content (UNVERIFIED).

Dovecot 2.4 syntax, as accepted by 2.4.5 in the probe:

```
auth_mechanisms = oauthbearer xoauth2
oauth2 {
  introspection_mode = post
  introspection_url = http://auth-bridge:8081/introspect
  active_attribute = token_use
  active_value = access_token
  username_attribute = username
  scope {
    mail.submission = yes
  }
  audience {
    mail = yes
  }
}
```

`audience` exists in the 2.4.5 source (`src/auth/db-oauth2.c:36`) and worked with a scalar value, but is missing from the
[manual page](https://doc.dovecot.org/2.4.5/core/config/auth/databases/oauth2.html). With `auth_mechanisms { ... }`, as the manual shows, the default `plain` stayed on and the auth service failed to start; the
assignment form above fixed it [probe]. IMAP needs a scope of its own (`mail.imap`) under a protocol filter; that filter syntax is UNVERIFIED.

### Postfix submission services

- 587: `smtpd_tls_security_level=encrypt`; 465: `smtpd_tls_wrappermode=yes`; both `smtpd_tls_auth_only=yes`.
- These settings join the protective defaults of phase 1: an override that weakens them, or adds SASL to another listener, prints a warning.
- `smtpd_sasl_auth_enable=yes` here only (index D6); `mynetworks` empty; `smtpd_relay_restrictions=permit_sasl_authenticated,reject`.
- Envelope sender: `reject_sender_login_mismatch` with `v_sender_owners`. An address of another user got `553 ... not owned by user` [probe].
- **Empty sender:** Postfix skips the ownership check for `MAIL FROM:<>` (`src/smtpd/smtpd_check.c:4584` onward). It is refused by an extra sender rule. Cost: read receipts sent with an empty sender fail.
- The start-up checks of phase 1 (trial run, TLS files) cover both listeners. The healthcheck does not: it uses port 25, so submission that fails with Dovecot or Ory does not make the container unhealthy.
- **Header `From`:** Postfix does not compare it with the login. Rspamd refuses mail from logged-in users whose header `From` differs from the envelope sender, using its symbol
  `FROM_NEQ_ENVFROM` limited to authenticated mail. The exact settings rule is UNVERIFIED. If phase 2 is not running, this gap is open.

## 6. Mail programs (to be completed and reported before building)

| Program | Custom OAuth2 provider for IMAP and SMTP | Source |
|---|---|---|
| Thunderbird desktop 155 and later | yes, IMAP and SMTP, with PKCE and external browser; the 156 notes list issuer ID and client secret for IMAP and POP3 only | [155](https://www.thunderbird.net/en-US/thunderbird/155.0/releasenotes/), [156](https://www.thunderbird.net/en-US/thunderbird/156.0/releasenotes/) release notes |
| Thunderbird for Android | reported as not supported | third-party [wiki](https://www.esup-portail.org/wiki/spaces/DOC/pages/1719074852/SASL+OAUTHBEARER+MFA+pour+IMAP+SMTP); UNVERIFIED |
| FairEmail | reported as possible by importing settings | same wiki; UNVERIFIED |
| Apple Mail (iOS, macOS) | managed Mail profiles offer only none, password, CRAM-MD5, NTLM and digest | [Apple Mail payload](https://developer.apple.com/documentation/devicemanagement/mail); manual setup UNVERIFIED |
| Outlook (classic, new, mobile) | no way found | no official statement found; UNVERIFIED |
| mutt, neomutt, msmtp | reported through external token scripts | UNVERIFIED |

Before building, each program is tried against a test Hydra and the table is replaced by results.

**Options for the others (Q5):**

| Option | MFA | Comment |
|---|---|---|
| A. no access; use Thunderbird or a webmail | at sign-in | safest; default until you decide |
| B. app passwords: random, one per device, separate for IMAP and SMTP, stored hashed, revocable, created only in an `aal2` session | **only when created** | a leaked one works until revoked; needs a password mechanism in Dovecot |
| C. a local OAuth proxy on the user's computer, for example [email-oauth2-proxy](https://github.com/simonrob/email-oauth2-proxy) | at sign-in | support burden; not on phones |

Recommendation: A, and B only for named users if Apple Mail or Outlook is unavoidable. **Nothing for B is built without approval.**

## 7. Services without a user

They keep the phase 1 methods: port 2525 for the addresses in `POSTFIX_SERVICE_CLIENTS`, or the UNIX socket with group `mail-clients`, both limited to senders in active hosted domains. OAuth2 client credentials are possible (Hydra issued and revoked such a token [probe]),
but a client credential has no second factor and no mailbox, so it stays out unless you ask for it.

## 8. When something is down

| Down | New logins | Open sessions | Incoming mail |
|---|---|---|---|
| Kratos or the login page | no new tokens; the bridge cannot confirm the identity, so logins are refused | continue | unaffected |
| Hydra or bridge | refused | continue | unaffected |
| Dovecot auth | submission closes the connection | continue | accepted and queued [probe] |
| PostgreSQL | refused | sending deferred | deferred with 451 |

There is no cached or fallback login. **The reply is not always a 4xx:** a 503 from introspection gave the client `535`, a permanent failure; an unreachable introspection server gave `454` [probe]. Some mail programs may
ask the user to sign in again after a 535. The bridge could hold its answer beyond Postfix's 10 s limit to force a 454; this is tested before it is chosen.

## 9. Versions and licences

Hydra and Kratos v26.2.0 are the newest open-source releases (2026-03-20). Older versions must not be used: v26.2.0 is the patched release for a high-severity SQL injection in both
([Hydra](https://github.com/ory/hydra/security/advisories/GHSA-r9w3-57w2-gch2), [Kratos](https://github.com/ory/kratos/security/advisories/GHSA-hgx2-28f8-6g2r)).
According to [Ory](https://www.ory.com/docs/self-hosted/oel), the resource-owner-password grant, organisations and faster patches need the paid licence. This plan uses none of them: MFA, consent, introspection and revocation are
used from the open-source build. Kratos MFA in the open-source build is taken from its source, and tested here.

Hydra: own `secrets.system`, never `--dev` outside tests, database migrated by a one-shot job, and stale records cleaned by a scheduled `hydra janitor` run on the host.

## 10. Database change

The role `bridge_ro` is created in `bootstrap.sql`, because `mail_owner`, who runs the migrations, may not create roles. An existing deployment therefore runs `bootstrap.sql` once more before this phase. `0004_identity.sql` adds the view `v_identity_mailboxes` (`kratos_identity_id`, `address`, active only), grants
`bridge_ro` `USAGE` on the schema and `SELECT` on that view, and adds `set_mailbox_identity` with the rights of the other administration functions. The bridge has its own password file, as Dovecot has. If option B is approved: a separate migration and a separate plan.

## 11. Tests

Real Kratos, Hydra, bridge, Dovecot and Postfix. A scripted browser enrols TOTP and runs the whole flow. The rules for test projects, controls and warnings are those of phase 1.

| # | Test | Expected | Control or deliberate failure |
|---|---|---|---|
| 1 | password + TOTP, then submit on 587 and 465 with OAUTHBEARER and XOAUTH2, SASL over TCP and UNIX | delivered | - |
| 2 | password only, no factor enrolled | consent denied, no token | bridge check removed: a token is issued, which proves Kratos alone is not enough |
| 3 | password only, factor enrolled | sent to the second step, no token | - |
| 4 | expired token | 535 | same token accepted before expiry |
| 5 | revoked token | 535 at the next login | accepted before revocation |
| 6 | wrong audience; missing scope; refresh token as access token | 535 each | each accepted by a bridge with that one check disabled, then refused by Dovecot's own check where it has one |
| 7 | valid token with another user's name in SASL | 535 | - |
| 8 | envelope sender of another user; alias with and without a sender grant; empty sender | 553 / 553 / 250 / refused | - |
| 9 | own envelope sender, forged header `From` | refused by Rspamd | rule removed: accepted |
| 10 | AUTH before STARTTLS on 587; AUTH on 25 | not offered and refused | offered after STARTTLS on 587; SASL on port 25 by override: warning, and AUTH is offered there |
| 11 | disable the mailbox; then only the identity | next login refused in both cases | re-enabled works |
| 12 | stop Hydra, Kratos, bridge and Dovecot in turn | section 8, and port 25 accepts mail every time | - |
| 13 | reach Hydra admin from `postfix`, `dovecot`, and the host's public address; reach `/introspect` from `ory-public` | no connection | the bridge reaches Hydra admin; Dovecot reaches `/introspect` |
| 14 | phase 1 and 2 suites | pass | - |
| 15 | search all logs for the test tokens and secrets | none | a planted token is found by the search |
| 16 | `reconcile` with an orphan on each side | both reported | clean data reports none |
| 17 | IMAP login with the same user, and with a token lacking `mail.imap` | accepted / refused | - |
| 18 | Trivy scan of the bridge, Hydra and Kratos images, as in phase 1 test 22 | findings reported | - |

Repeated failures from one address slow Dovecot's answers until Postfix reports 454 (index, risks). Tests use a fresh client address per case, and one test shows the 454.

## 12. Done when

All tests pass with their output shown, the mail-program table contains results, the README covers setup, user lifecycle and outages, and the citations here are re-checked. Then stop for approval.
