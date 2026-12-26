# Phase 2: filtering with Rspamd, ClamAV and DNSBL

Index: [postfix-plan.md](postfix-plan.md). Evidence labels and pinned digests are defined there.

**Outcome:** mail from the internet is refused at connection time when its address is blocklisted, scanned for spam and viruses before it is
accepted, and deferred with a 4xx when a scanner is missing. Outgoing mail is DKIM-signed.

**Needs first:** phase 1 approved; Q3 (which blocklists you may use). Q8 (encrypted attachments) has a default: refuse. Port 25 is published on a public address only after this phase is approved.

## 1. Who checks what

Each check has exactly one owner.

| Check | Owner | Switched off elsewhere |
|---|---|---|
| client address blocklists, early talkers | postscreen | client-address rules in Rspamd (section 4) |
| relay control, recipient exists, envelope syntax, size, rate | smtpd | Rspamd `ratelimit` stays off (needs Redis) |
| SPF, DKIM verification, DMARC | Rspamd | no policy daemon in Postfix |
| DKIM signing | Rspamd | - |
| content, URL and domain blocklists | Rspamd | no `header_checks` or `reject_rhsbl_*` in Postfix |
| viruses | ClamAV, called by Rspamd | no direct connection from Postfix |

## 2. Files to create or change

```
images/postfix/Dockerfile                 + postscreen, dnsblog, tlsproxy in the runtime list
images/postfix/init/                      + variables below, milter and postscreen defaults, unit tests
images/postfix/deploy/compose.yml         + the three services and their networks
images/postfix/deploy/prepare-host.sh     + run/rspamd and the ClamAV signature directory
images/postfix/tests/compose.p2.yml, run-p2.sh
images/postfix/tests/rspamd/local.d/  options.inc worker-proxy.inc worker-normal.inc worker-controller.inc
                                      antivirus.conf force_actions.conf rbl.conf dkim_signing.conf
                                      actions.conf fuzzy_check.conf
images/postfix/tests/clamav/clamd.conf
images/postfix/tests/unbound/Dockerfile, unbound.conf
images/postfix/tests/dovecot/sieve/spam-to-junk.sieve
```

The Rspamd, ClamAV and Unbound files are reference configuration for services outside the Postfix image.

## 3. Services, sockets and variables

| Service | Network | Listener |
|---|---|---|
| `rspamd` | `mail-int`, `mail-scan`, own outbound network (HTTPS) | milter 11332/tcp or `run/rspamd/milter.sock` |
| `clamav` | `mail-scan`, own outbound network (HTTPS for signature updates) | 3310/tcp |
| `unbound` | `mail-int` with a fixed address, own outbound network (DNS) | 53/udp, 53/tcp |

`run/rspamd` is `11333:10025`, mode 2750, socket 0660, mounted in Postfix at `/run/mail/rspamd`. Rspamd's image runs as uid 11333. The setgid
directory gave the socket Postfix's group, and mail was filtered through it [probe].

| Variable | Default | Notes |
|---|---|---|
| `POSTFIX_MILTER_TARGET` | `inet:rspamd:11332` | or `unix:/run/mail/rspamd/milter.sock`; empty is refused with `ERR_INVALID_VALUE` |
| `POSTFIX_DNSBL_SITES` | set after Q3 | postscreen syntax with weights |
| `POSTFIX_DNSBL_THRESHOLD` | `3` | |
| `POSTFIX_POSTSCREEN_ACCESS_FILE` | empty | CIDR allow and deny list; a missing file stops the start with `ERR_INVALID_VALUE` |

`mail-int` and `mail-scan` are internal networks, so each of the three has an outbound network of its own that no other container joins. `mail-int` holds backends only; submitting services are on `mail-submit`, where only the addresses in `POSTFIX_SERVICE_CLIENTS` may send (phase 1). Port 3310 has no login and is unencrypted, and message content crosses it. That is why ClamAV sits on a network that only Rspamd shares.

## 4. Configuration

### Postfix

- `smtpd_milters = <target>` for **all** listeners, including 2525 and the UNIX socket, `milter_default_action = tempfail`.
  Both join the protective defaults: an override that changes them prints a warning, and the operator is then responsible for "never accept mail unscanned".
- Bounces that Postfix writes itself are not filtered or signed (`non_smtpd_milters` is empty). Unsigned bounces have an empty sender, so DMARC
  rarely matters for them; this is an accepted gap.
- Port 25 becomes `postscreen`, with `smtpd pass`, `dnsblog` and `tlsproxy` services ([POSTSCREEN_README](https://www.postfix.org/POSTSCREEN_README.html)).
  The port 25 rules of phase 1 (listener table, protective defaults, warnings) then apply to the `smtpd pass` service. `tlsproxy` takes its certificate from the `smtpd` settings by default (`src/global/mail_params.h:4083`) and is part of the TLS file check.
  Overrides of the postscreen settings themselves print the second kind of warning.
  `postscreen_greet_action` and `postscreen_dnsbl_action` are `enforce`. The tests that need a reconnect after the greeting (pipelining, non-SMTP command, bare
  newline) stay off: they delay every new sender, and smtpd already enforces the last one.
- Submission listeners never go through postscreen.
- **Healthcheck:** `postscreen_access_list` starts with a permit for `127.0.0.1`, which skips the blocklist and the greeting delay and gives no relay rights. Without it the first check took 5.6 s, with it 0.1 s [probe].
  While Rspamd is down the healthcheck fails too, because `STARTTLS` is answered `454 4.3.0 Try again later` [probe]. The health output shows that text, and mail is deferred as intended.
- No capability is added for postscreen, dnsblog or the milter: they worked with the phase 1 set plus `KILL` [probe], and are tested again without it.

### DNS

Postfix and Rspamd use only Unbound, set through Compose `dns:`. Unbound resolves from the root servers, forwards to nobody, and answers only the mail networks.
Rspamd's default rules returned `DBL_BLOCKED_OPENRESOLVER` when it used the host's normal resolver [probe], which is what this avoids.

**If Unbound is down, the blocklist check fails open**: postscreen treats an unanswered query as "not listed". Mail is still scanned by Rspamd.

### Blocklists (decision needed: Q3)

| List | Terms found on 2026-12-25 | Proposal |
|---|---|---|
| Spamhaus ZEN | [Fair use policy](https://www.spamhaus.org/blocklists/dnsbl-fair-use-policy/): free for small and medium organisations in non-commercial use; volume must stay within that; queries must be attributable to your network; companies, ISPs and commercial filters need a paid feed. The page names no daily figure | weight 3 if you qualify |
| SpamCop | [Description](https://www.spamcop.net/bl.shtml): aggressive by its own account; [recommends](https://www.spamcop.net/fom-serve/cache/291.html) tagging over blocking. No charge or query limit found on those pages; terms UNVERIFIED | weight 1: never blocks alone |
| PSBL | [psbl.org](https://psbl.org/howto): "Anybody is free to use PSBL"; spamtrap-based, anyone can delist. Query limits UNVERIFIED | weight 1 |
| Barracuda | Registration of the querying address reported by third parties; the official page answered 403 | not used |

Proposed value if you qualify for Spamhaus:
`zen.spamhaus.org=127.0.0.[2..11]*3 bl.spamcop.net=127.0.0.2*1 psbl.surriel.com=127.0.0.2*1`, threshold 3.

- **The return-code filter is a safeguard.** Rspamd's own rules list `127.255.255.254` as "public resolver" and `127.255.255.255` as "blocked"
  (`conf/modules.d/rbl.conf:94`). Without the filter those error answers would count as "listed" and refuse all mail.
- **If a paid key is needed**, it is part of the DNS name. `postscreen_dnsbl_reply_map` hides it from SMTP replies, but `dnsblog` logs the queried domain
  (seen with the test list [probe]), so the key would reach the log. That conflicts with "secrets never in logs". It would need your decision before use.
- An IPv4 list in postscreen says nothing about IPv6 senders unless the list supports them. UNVERIFIED for SpamCop and PSBL.

### Rspamd

| Setting | Value | Why |
|---|---|---|
| `worker-proxy`: `milter`, `self_scan` | yes | scanning happens in the milter worker; the `normal` worker is off |
| `allow_file_and_shm_inputs` | **false** | the default is true (`conf/worker-proxy.inc:57`). Rspamd itself warns that any client reaching the TCP port could make it read local files; the warning went away with this setting [probe] |
| controller | `127.0.0.1` only | used by its healthcheck |
| `soft_reject_on_timeout` | **true** | default false (`conf/options.inc:77`): a scan that runs out of time would be passed with an incomplete verdict |
| `task_timeout` | 40 s | the default 8 s is shorter than one antivirus attempt with its retry |
| `max_message` | 50 MB (default) | above the Postfix limit of 25 MiB |
| antivirus `scan_mime_parts` | **false** | the default scans parts and **skips text and images** (`lualib/lua_scanners/clamav.lua:36-38`). False sends the whole message |
| antivirus `max_size` | not set | if set, larger messages are silently skipped |
| antivirus `timeout`, `retransmits`, `action` | 10 s, 1, `reject` | 20 s worst case |
| antivirus `symbol_fail` | `CLAM_VIRUS_FAIL` | see below |

**The rule that defers when ClamAV is missing.** `action = "reject"` deliberately does not apply to scanner failures (`lualib/lua_scanners/common.lua:124`), so
without an extra rule a dead scanner lets everything through. `force_actions.conf`:

```
rules {
  AV_UNAVAILABLE {
    action = "soft reject";
    expression = "CLAM_VIRUS_FAIL";
    message = "Virus scanner unavailable, try again later";
  }
}
```

| ClamAV | Rule | EICAR message | Clean message |
|---|---|---|---|
| running | present | 554 virus found | 250 |
| stopped | present | **451** | **451** |
| stopped | **removed (control)** | **250 accepted** | - |

All rows were observed with Rspamd 4.3.4 and ClamAV 1.5.5 [probe]. With Rspamd stopped, Postfix answered `451 4.7.1 Service unavailable` from the connection stage [probe].

**Duplicate checks off.** In `rbl.conf`, `enabled = false` for the rules that query the client address: `spamhaus`, `mailspike`, `sem`, `semIPv6`, `dnswl`, `virusfree`,
`blocklistde` (`senderscore*` are already off). This also drops their checks of addresses in `Received` headers. Rules about domains, URLs and DKIM domains stay;
they have terms of their own, under the same answer to Q3.

**Data sent out.** `fuzzy_check`, `RSPAMD_EMAILBL` and `MSBL_EBL` send hashes derived from messages or addresses to third parties, and are off by default here.
Rspamd still downloads rule maps over HTTPS.

**Actions:** reject at 15, add a spam header at 6, no greylisting (needs Redis). A global Sieve script files marked mail in Junk.

**DKIM signing:** one key per domain at `/run/secrets/dkim/<domain>.<selector>.key`, readable only by 11333. Rspamd's defaults refuse to sign when the header `From` domain differs
from the envelope or from the login's domain (`allow_hdrfrom_mismatch`, `allow_username_mismatch` false). Unsigned mail is still sent; phase 3 adds the refusal for logged-in users.
A new domain needs a key and a DNS record as well as the database row.

### ClamAV

`StreamMaxLength 30M` (above the message limit; if smaller, clamd answers with an error and the message is deferred until the sender gives up),
`AlertExceedsMax yes` (oversized or deeply nested content then reports `Heuristics.Limits.Exceeded`, which Rspamd treats as a scan failure and defers, `clamav.lua:160`),
`MaxScanSize` and `MaxFileSize` at least 100M. Signatures persist on a bind mount. Memory need is UNVERIFIED and measured in this phase.

**Encrypted content is refused (default for Q8).** `AlertEncrypted yes` makes clamd report encrypted archives and documents, and the antivirus rule's `reject` then applies. PGP mail is refused by a second
`force_actions` rule, `UNSCANNABLE`, on Rspamd's `ENCRYPTED_PGP` symbol.

| Message | With these settings | Control: `AlertEncrypted` off |
|---|---|---|
| encrypted ZIP; 7z with hidden names | reject | **not rejected** |
| ordinary ZIP | not rejected | not rejected |
| PGP/MIME | reject | reject |
| S/MIME encrypted, as the whole message | **not rejected** | not rejected |

All rows [probe]. The last row is a gap: `ENCRYPTED_SMIME` is only set for parts inside a multipart (`rules/misc.lua:822`), and it does not tell encrypted from signed content. An own rule that reads the S/MIME type is needed;
its form is UNVERIFIED. These refusals also apply to outgoing mail, so users cannot send encrypted mail unless you make an exception.

Consequence to accept: a harmless message that always exceeds a limit is deferred, then bounced by its sender. That follows from "never accept unscanned".

**Not covered:** encryption that neither program recognises (for example an unknown container format), viruses without a signature, and stale signatures if updates fail; a test shows the signature age, but Postfix does not act on it.

## 5. DNS records documented in the README

MX, A/AAAA with matching reverse DNS, SPF, one DKIM record per domain and selector, and DMARC starting at `p=none`. No DMARC reports are sent to others (needs Redis).

## 6. Database changes

None.

## 7. Tests

They run as in phase 1: own Compose project, internal networks, no published port, and controls that weaken a Postfix setting use `/override` and must show the warning. No container reaches the internet: the runner downloads ClamAV's signatures
into a cache directory first, as it does for Trivy.

Tests never query real blocklists: Unbound serves a local zone `dnsbl.example`, in which the test client's address is listed. That form was tried and refused at `RCPT TO` with
`550 5.7.1 Service unavailable; client [...] blocked using dnsbl.example` [probe].

| # | Test | Expected | Control or deliberate failure |
|---|---|---|---|
| 1 | clean message on 25, 2525 and the socket, milter over TCP and UNIX | delivered with Rspamd's header | - |
| 2 | GTUBE | 554 `Gtube pattern` | same message without the string is delivered |
| 3 | EICAR as attachment, inside a ZIP, and in the text body | 554 `virus found` | with default `scan_mime_parts`, record what the text body case does |
| 4 | listed client address | 550 naming the list | same client after removing the record: accepted |
| 5 | list answers `127.255.255.254` | accepted | without the return-code filter: refused |
| 6 | talking before the greeting | refused, logged as PREGREET | a polite client passes |
| 7 | ClamAV stopped | 451, delivered on retry after restart | rule removed: EICAR gets 250 |
| 8 | Rspamd stopped | 451, delivered on retry | `milter_default_action=accept` by override: warning, and 250 |
| 9 | ClamAV frozen (`docker pause`) | 451 within the task timeout | `soft_reject_on_timeout=false`: record the result |
| 10 | archive beyond the scan limits; message above `StreamMaxLength` | 451 | `AlertExceedsMax no`: accepted |
| 10a | encrypted ZIP, 7z, Office and PDF files; PGP/MIME, inline PGP; S/MIME encrypted and S/MIME signed | refused, except S/MIME signed | `AlertEncrypted no`: ZIP and 7z pass |
| 11 | Unbound stopped | inbound accepted and scanned; outbound deferred | shows the fail-open case |
| 12 | Unbound query log | each list asked once per connection, by Postfix; no client-address query from Rspamd | `spamhaus` rule on: the duplicate shows up |
| 13 | SPF fail with DMARC `p=reject` in a local test zone | refused | aligned mail accepted |
| 14 | outgoing message | DKIM signature verifies against the test zone | changed body fails |
| 15 | Rspamd's log at start | no `SECURITY:` warning for the proxy | default setting shows it |
| 16 | phase 1 suite, with scanners running | all pass | - |
| 17 | executables list and Trivy scan again, as in phase 1 test 22 | three added programs, findings reported | - |
| 18 | healthcheck through postscreen; then Rspamd stopped | healthy within a second; unhealthy with `454 4.3.0` | without the `127.0.0.1` permit: greeting delay |

A last manual check, run once and only after Q3: query the Spamhaus test address through Unbound and show the answer, to prove that the real list accepts this resolver.

## 8. Done when

All tests pass with their output shown, the README is updated, the pinned digests and list terms are looked up again, and the citations here are re-checked. Then stop for approval.
