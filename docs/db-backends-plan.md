# Account lookups in PostgreSQL, MySQL/MariaDB or SQLite: index plan

Status: decided on 2026-12-26 (see "Decisions"), revised after one external review of this index and phase 1. Nothing is implemented.

**Outcome:** the scheme of `POSTFIX_DB_URI` selects where accounts are looked up. The tables, columns and answers are the same everywhere.

```
postgresql://postfix_ro@postgres:5432/mail                          as today
mysql://postfix_ro@mysql:3306/mail?ssl-ca=/run/secrets/mysql-ca.crt
mysql://postfix_ro@/mail?socket=/run/mail/mysql/mysql.sock
sqlite:///run/mail/sqlite/mail.db
```

Not covered: LDAP and plain-file tables for accounts. They stay available to overrides only (`README.md:238`). No migration between databases and
no compatibility with older settings, because nothing is released yet.

Labels: **[probe]** run on 2026-12-26 on this host with the runtime image (Postfix 3.11.8-r0, mariadb-connector-c 3.4.9-r0, sqlite-libs 3.54.1-r1),
MySQL 8.4.13, MariaDB 11.8.10 and PostgreSQL 18; **[source]** read in the source of that release; **UNVERIFIED** not checked.
The scripts of the probes are not in the repository, so a **[probe] cannot be checked from here**. It is the reason for a design choice, not evidence for the finished code; that comes from the tests named beside it.
Line numbers are those of the working tree of that day, commit `15eef9d` plus the renaming to `postfix-image`.

## Phases

| Phase | Plan | Ships | Needs |
|---|---|---|---|
| 1 | [backend selection](db-backends-p1-selection-plan.md) | `postfix-init` picks its lookup files by database type; still PostgreSQL only, same behaviour | - |
| 2 | [tests per database](db-backends-p2-tests-plan.md) | the suite and the release workflow take the database as a parameter; still one entry | - |
| 3 | [MySQL and MariaDB](db-backends-p3-mysql-plan.md) | `mysql://` | 1, 2 |
| 4 | [SQLite](db-backends-p4-sqlite-plan.md) | `sqlite://` | 1, 2 |

Phases 3 and 4 do not depend on each other. Phases 2 to 4 correct the facts in `README.md`, phase 1 has none to correct; its new structure is a task of its own after phase 4. **Nothing is added to the image**: the three Postfix plugins, `libmariadb`, `libsqlite3` and four MySQL login
plugins are in it already (`Dockerfile:31-32`, `assemble.sh:24-28`, `tests/run.py:1205-1211`), and the probes ran with them. `assemble.sh` does not change.

## Where the agreed direction does not hold

1. **A MySQL password cannot come from an option file.** `option_file` works, but its password is ignored: the server reports `using password: NO`, for MySQL and MariaDB alike [probe].
   Postfix passes an empty string for a missing `password` (`dict_mysql.c:710`, `:654-657`) and the client library uses the file only if the password is absent, that is NULL
   (`mariadb_lib.c:1738-1740`) [source]. `user` and `ssl-ca` in the same file do take effect [probe], and `MYSQL_PWD` does not help either [probe]. So the password has to
   be in the rendered lookup file. Decision 1.
2. **"The file is mounted and readable" is not enough for SQLite.** With SQLite's default journal, a write by another process at the wrong moment stops mail for a minute or more. In WAL mode it does not,
   but then some program must keep the database open. See the table below and decision 4.
3. **The same query does not give the same answer on MySQL.** The default collations treat `josé` as `jose`, and MariaDB also `"ann "` as `ann`. Postfix would accept such mail and bounce it later.
   The MySQL queries need an exact comparison in addition.

The rest holds: one setting, the same tables and columns, one set of five queries per database, `pgpass` for PostgreSQL, a private CA through the URI.

## What the experiments showed

Tests that have to show it again: t06, t07, t10a and t30 (phase 3), t31 (phase 4), unless a row says "probe only".

| Question | Result |
|---|---|
| MySQL over TCP and over a UNIX socket | both work [probe] |
| server certificate | verified by default, chain **and** host name. Wrong CA, other host name, self-signed: refused [probe] |
| certificate that the stock MySQL image makes | refused over TCP **also with its own CA configured**: it is issued to `MySQL_Server_8.4.13_Auto_Generated_Server_Certificate`, without a host name [probe] |
| server without TLS | refused (`SSL is required`), so nobody can downgrade the connection [probe] |
| `tls_verify_cert = no` | switches TLS **off**, not only the check: the session has no cipher [probe]. On a UNIX socket that is what makes servers with a stock certificate and servers without TLS work, also with an empty `caching_sha2_password` cache |
| certificate file | the image has no `/etc/ssl/cert.pem`, the default of OpenSSL, so `tls_CAfile` must always be set over TCP [probe] |
| a MySQL server that accepts and never answers | a lookup blocks for good; Postfix has no setting for it. `connect-timeout = 5` in an `option_file` ends it: 17 s in all, PostgreSQL today 15 s [probe] |
| MySQL stopped and started | `451` while it is away; accepted again 22 s after it was back [probe, one run] |
| 35 keys on all four servers (upper case, `'`, `%`, `\`, injection attempts, inactive rows, two-target alias, sender-owner UNION) | the same, except the collation cases above; with the exact comparison all 35 agree, also under `NO_BACKSLASH_ESCAPES,ANSI_QUOTES` [probe] |
| boolean columns | `AND active` works unchanged: `boolean`, `TINYINT(1)`, 0/1 [probe] |
| index use of the exact comparison | unchanged: both servers still read one row through the unique key [probe, `EXPLAIN`]. **Probe only: no test asserts it**, and a server version could plan differently |
| `CONCAT()` | needed on MySQL; it also works on PostgreSQL and SQLite [probe] |

SQLite, database on a read-only mount, writer in another container under another user id [probe]:

| Journal | While another process writes | Writer not running |
|---|---|---|
| rollback (default) | commits back to back: every run of 5000 lookups ended in `fatal: … database is locked`. Exclusive lock of 25 s: `master` throttled `proxymap`, and addresses hung for 63 s | works |
| WAL | 1.1 million lookups during 4653 commits, no error | after the last connection has closed: every lookup hangs (`unable to open database file`), because the reader cannot create `-shm`. Works again when a writer opens the file |
| WAL, directory writable for Postfix | - | Postfix creates `-shm` and `-wal` as its own user and then **the writer** cannot open the database. So the mount stays read-only |
| rollback, file replaced by `rename` | the old content is served until SIGHUP, then the new | works |

The locks are fatal because `dict_sqlite.c:212-216` and `:252-255` end the process and nothing sets a waiting time [source].

A throwaway prototype of phases 1, 3 and 4 was used to try the code quoted in the phases. It is **not in the repository**, so nothing about it can be checked here and no phase relies on it: test coverage is
enforced by the build (`Dockerfile:12-15`), the replies on port 25 by t06, t07, t12 and t23 for each database, the masking of the password by a unit test and t30.

## Decisions

Answered by the user on 2026-12-26 (1, 2), or the proposed default was taken (3 to 5). No question is open.

1. **The MySQL password is in `/run/secrets/mysql-password`** and `postfix-init` copies it at start into the lookup files in `/etc/postfix`. Every directory that gets a copy must be on a tmpfs: `start` and `check` make sure of it before they write
   (phase 3). The secret can be read by root and user 10025, the copy by root and group 10025. `check` masks it.
2. **TLS to MySQL cannot be switched off.** Over TCP it is required, with a certificate from a CA that Postfix is given and for the host name in the URI. Without one, take the UNIX socket. So the stock MySQL and MariaDB images
   need a certificate of their own for TCP; giving Postfix the CA that the stock MySQL image makes is not enough.
3. **MariaDB is tested as its own entry**, because it differed from MySQL in the trailing-space case.
4. **SQLite that is not in WAL mode, or that nobody has open, causes a warning, not a refusal**, as with a PostgreSQL that is down. A file that is missing, unreadable or not SQLite is refused.
5. **A release needs PostgreSQL with the whole suite, and every other database with the tests that depend on accounts**, in parallel jobs. A plain `tests/run.sh` uses PostgreSQL; `NXT_DATABASE=mysql tests/run.sh` picks another.
   So a developer who runs only the default sees a broken MySQL query first in the release run.

## Done when

- `NXT_DATABASE=<each> tests/run.sh` passes for every entry with the expected tests in its log, and the workflow shows a green job for each before `publish`.
- The controls of each phase failed as described: a guard seen only passing does not count.
- `README.md` names three databases and says for each what the operator must provide.
