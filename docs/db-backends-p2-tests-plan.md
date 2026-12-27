# Database backends, phase 2: run the account tests per database

[Index](db-backends-plan.md). Changes `tests/`, one job of the release workflow, and texts in `README.md` and `CLAUDE.md`. `init/` and the image stay as they are. PostgreSQL is the only entry until phases 3 and 4 add theirs.

## Today

Line numbers without a file name are those of `tests/run.py`.

- Every test assumes PostgreSQL: the URI in `base_env` (`tests/run.py:113-114`), `psql()` (`:345-346`), `pgpass` in `setup()` (`:1362`, `:1373`), the service name in t10 (`:578`, `:581`) and t12 (`:665`), the table type in t23 (`:1147`).
- `main()` runs `BOTH_TRANSPORTS` over TCP and sockets and `ONCE` over TCP (`:1337-1338`, `:1400`). `setup()` starts every service of `compose.yml` (`:1375`).
- The suite takes about 48 minutes (`CLAUDE.md:30`). The log has no times, so how much of it the account tests need is unknown.
- The workflow has one test job with `timeout-minutes: 150` (`.github/workflows/release-image.yml:102-122`); `publish` needs it (`:125`).

## Which tests depend on accounts

Every test sends mail to accounts, but only these can fail because of a database: they cover all five lookups, changes at run time, an outage and a restart.

| Test | Lookups or property |
|---|---|
| t01 | mailbox, alias with two targets |
| t06 | domains, mailboxes, aliases; upper case, inactive rows, quoting |
| t07 | sender-owners with the UNION; sender-domains on 2525 |
| t08, t09 | added, disabled and removed rows; SIGHUP for a new domain |
| t10a (new) | database stopped and started again |
| t12 | database restarted together with the others |
| t23 | `postmaster`, and an override that names a lookup file |

`t10a` is the first part of t10, lines 578 to 602, moved into a function of its own with `accepted()`. `try_all()` (`:571-576`) becomes a module function, because t10 needs it too. t10 keeps the milter, policy, login, LMTP and resolver parts.
Without the split the longest test would run for every database although most of it has nothing to do with one.

## Change in `tests/run.py`

```python
DATABASE = os.environ.get("NXT_DATABASE", "postgresql")


@dataclass(frozen=True)
class Database:
    """How the tests reach one account database."""
    type: str        # Postfix lookup type, the prefix of the lookup files
    service: str     # Compose service
    tcp: str         # POSTFIX_DB_URI for each transport
    unix: str
    client: tuple    # command in the service that takes a statement as last argument


DATABASES = {
    "postgresql": Database("pgsql", "postgres", "postgresql://postfix_ro@postgres:5432/mail",
                           "postgresql://postfix_ro@/mail?host=/run/mail/pg",
                           ("env", "PGPASSWORD=test-superuser-password", "psql", "-q", "-U", "postgres", "-d", "mail",
                            "-v", "ON_ERROR_STOP=1", "-c")),
}


def database():
    return DATABASES[DATABASE]


def sql(statement):
    compose("exec", "-T", database().service, *database().client, statement)
```

- `psql(...)` becomes `sql(...)` in t08 and t09. The statements stay common to all databases. They keep the prefix `mail.`: MySQL reads it as the database name, and SQLite accepts it when the file is attached as `mail`.
  `INSERT INTO mail.aliases SELECT` gives three values for four columns (`:525`); only PostgreSQL accepts that, so the columns get named.
- `base_env` takes the URI from `database()`; t10a and t12 take the service; t23 takes the type for `proxy:<type>:/etc/postfix/<type>-aliases.cf`.
- An unknown `NXT_DATABASE` stops the run before `setup()`, with the known names. Otherwise a misspelt name in the workflow would fail late with a `KeyError`.
- `ACCOUNT_TESTS = [t01, t06, t07, t08, t09, t10a, t12, t23]`. With `postgresql` everything runs, otherwise only these, each over the transports it has today. Phase 4 leaves t10a out for SQLite. A test named on the command line that does not run for the chosen database is an error, not a silent "0 failed".
- `setup()` starts only what the run needs: `dovecot`, `peers`, `dns`, `dns-public`, the chosen database and, for the full run, `mysql` and `ldap` for t28.
- The line `== tNN` also gets the seconds since the start, and `main()` prints a table of the times at the end.

`t06` gets two cases, and `00-schema.sql` the mailbox `jose@example.test`:

```python
             ("josé@example.test", "550"), ('"ann "@example.test', "550"), ("jose@example.test", "250"),
```

They are expected to hold on PostgreSQL today; the first two were tried as lookups only [probe]. They matter in phase 3.

## Change in the release workflow

```yaml
  test:
    needs: [check, build]
    runs-on: ubuntu-24.04
    timeout-minutes: 150
    strategy:
      fail-fast: false
      matrix:
        database: [postgresql]
    …
      - run: tests/run.sh
        env:
          NXT_PREBUILT: "1"
          NXT_DATABASE: ${{ matrix.database }}
```

- The jobs run in parallel on machines of their own, so the time to a release is that of the slowest one, which stays PostgreSQL with the whole suite. The time-out holds for each job.
- `publish` has `needs: [check, build, test]`: it waits for all entries and is skipped if one fails.
- `fail-fast: false`, so that a failure in one database does not hide the result of another.
- The image is still built once; each job loads the same artifact and compares its id, as today.

## Texts

`tests/run.sh` (header), `README.md` section "Tests" and `CLAUDE.md` section "Commands": `NXT_DATABASE`. `CLAUDE.md`, "Tests": new tests that depend on accounts also go into `ACCOUNT_TESTS`.
Write the measured times into `CLAUDE.md` in place of "about 48 minutes".

## Verify

```sh
tests/run.sh t08 t09 t10 t10a t12 t23      # the changed tests
tests/run.sh                               # once completely, for the times
docker run --rm -v "$PWD:/repo" -w /repo rhysd/actionlint:latest -color
```

- Each run must end with exit code 0 **and** show the header `== tNN` of every test named; a run that starts no test also reports `0 failed check(s)`.
- Start the workflow by hand from a branch with `force`. Each entry of the matrix must appear as a job of its own, with the chosen database in its log. `publish` does not run there (`release-image.yml:126`).
- None of this was run while planning, because another suite could be running on this host.

## Show that the checks fail when they should

| Break | Expected |
|---|---|
| `NXT_DATABASE=postgres tests/run.sh t01` | an exit code other than 0 before any container starts; the known names are listed |
| remove `AND m.active` from `pgsql-mailboxes.cf.tmpl` | t06 fails for `gone@example.test` and t08 for the disabled mailbox |
| leave out the line that stops the database in t10a | the check for `451` fails |
| from phase 3 on: `NXT_DATABASE=mysql tests/run.sh t18` | an error: t18 does not run for this database |
| take a test out of `ACCOUNT_TESTS` | **nothing fails.** The list is reviewed by hand; the log shows which tests ran |
| on a branch: `database: [postgresql, nonsense]` | the job `nonsense` fails, `postgresql` runs to the end, `publish` is skipped |

## Limits

- The account tests run against one version of each server. Others are not tested.
- With databases other than PostgreSQL, tests such as t04 or t18 do not run. A fault that shows only in combination with them would be missed.
