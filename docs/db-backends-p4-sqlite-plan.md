# Database backends, phase 4: SQLite

[Index](db-backends-plan.md). Needs phases 1 and 2. Follows decision 4 of the index. Independent of phase 3, except that whichever comes first adds `config/connection.tmpl`.

## What the operator must do

Postfix opens the file read-only and never waits for a lock: a locked database ends the lookup process (`dict_sqlite.c:212-216`, `:252-255` [source]), and after two such ends `master` holds it back for a minute. So there are two ways to run it:

| Way | Conditions |
|---|---|
| **live database** | WAL mode (`PRAGMA journal_mode=WAL`, once; it is stored in the file), and the program that manages the accounts keeps a connection open as long as it runs |
| **published file** | built elsewhere without WAL, moved over the old one with `rename`, then SIGHUP. Nothing ever writes to the file in place |

For both: mount the **directory**, read-only, for example `/srv/mail/run/sqlite:/run/mail/sqlite:ro`. The `-wal` and `-shm` files are beside the database, and a mounted file would still be the old one after `rename`.
Directory `<writer uid>:10025` 2750, file readable by group 10025 (writer with `umask 027`). Both containers on the same host: WAL needs shared memory, so no network file system
([SQLite](https://www.sqlite.org/wal.html)).

Observed: with WAL and an open writer 1.1 million lookups during 4653 commits had no error; the other combinations failed as listed in the index [probe]. While Postfix itself has the file open, `-shm` stays even if the writer
leaves, so the failure can come later, when `proxymap` has ended [probe: lookups still worked after one such case].

## The URI

`sqlite:///run/mail/sqlite/mail.db`. Refused with exit code 11: a host (`sqlite://mail.db`), a user, a password, a query part, a relative path, `..`, and characters outside the file pattern of `settings.go:111`.

## Start-up check

`checkSQLite(file, uid, gid)` in `database.go`, called from `prepare` after `checkCertificates` (`main.go:90-92`), so in `check` and `start`. No password file is required.

| State | Result |
|---|---|
| missing, not a regular file, not readable for user and group 10025, or a directory above it cannot be entered | exit code 14, with `readableBy` and `checkPath` (`checks.go:150-184`) |
| does not start with `SQLite format 3\0` | exit code 14, "is not an SQLite database" |
| header byte 18 is not 2: no WAL | `WARNING: … is not in WAL mode: a write to it stops lookups for a minute or more; replace the file instead and send SIGHUP` |
| WAL, but no `-shm` beside it | `WARNING: … is in WAL mode but mail.db-shm is not there: lookups fail until a program opens the database, or the directory is not what is mounted` |

```go
// SQLite file header: https://www.sqlite.org/fileformat.html#the_database_header
const (
	sqliteMagic     = "SQLite format 3\x00"
	sqliteWALOffset = 18 // "file format write version": 1 rollback journal, 2 WAL
	sqliteWAL       = 2
	sqliteShmSuffix = "-shm"
)
```

```go
func sqlite(raw string, u *url.URL) (Database, error) {
	if u.Host != "" || u.User != nil || raw != "sqlite://"+u.Path || !filePattern.MatchString(u.Path) || path.Clean(u.Path) != u.Path {
		return Database{}, fail(ExitInvalidValue, "%s: must be sqlite:///absolute/path", envDBURI)
	}
	return Database{Type: typeSQLite, Path: u.Path}, nil
}

const (
	noteNotWAL        = "%s is not in WAL mode: a write to it stops lookups for a minute or more; replace the file instead and send SIGHUP"
	noteWALIncomplete = "%s is in WAL mode but %s is not there: lookups fail until a program opens the database, or the directory is not what is mounted"
)

// checkSQLite requires a readable database file. It returns a warning if the
// journal mode does not fit the way Postfix reads it: without waiting for a lock
// and without writing beside it. It cannot see whether anything writes to it.
func checkSQLite(file string, uid, gid int) (string, error) {
	info, err := os.Stat(file)
	if err != nil || !info.Mode().IsRegular() || !readableBy(info, uid, gid) {
		return "", fail(ExitSecretUnusable, "database %s is missing or not readable by user %d", file, uid)
	}
	if err := checkPath(file, uid, gid); err != nil {
		return "", err
	}
	f, err := os.Open(file)
	if err != nil {
		return "", fail(ExitSecretUnusable, "database %s cannot be read", file)
	}
	defer f.Close()
	header := make([]byte, sqliteWALOffset+1)
	if _, err := io.ReadFull(f, header); err != nil || !strings.HasPrefix(string(header), sqliteMagic) {
		return "", fail(ExitSecretUnusable, "%s is not an SQLite database", file)
	}
	if header[sqliteWALOffset] != sqliteWAL {
		return fmt.Sprintf(noteNotWAL, file), nil
	}
	if _, err := os.Stat(file + sqliteShmSuffix); err != nil {
		return fmt.Sprintf(noteWALIncomplete, file, filepath.Base(file)+sqliteShmSuffix), nil
	}
	return "", nil
}
```

In `prepare`, after `checkCertificates` (`main.go:90-92`):

```go
	if s.DB.Type == typeSQLite {
		note, err := checkSQLite(s.DB.Path, l.postfixUID, l.postfixGID)
		if err != nil {
			return s, eff, files, o, err
		}
		if note != "" {
			sys.say("%s%s", warningPrefix, note)
		}
	}
```

`typeSQLite = "sqlite"`; `databaseSchemes` gets `"sqlite": sqlite`, `Database` the field `Path`. The message of `parseDatabase` names `sqlite:///` too. `checkSecrets` asks for no password file for this type.

It reads 19 bytes, not the whole file. The doc comment states the limits: it does not see whether anything writes, whether a leftover `-shm` belongs to a running program, or whether the tables exist.

The warning is a message of its own. `README.md:225-229` describes `WARNING:` lines for overrides only and gets one sentence.

## Queries

Five files `config/sqlite-*.cf.tmpl`: those of PostgreSQL without the prefix `mail.`. `connection.tmpl` gets `{{- define "sqlite"}}dbpath = {{.S.DB.Path}}{{end}}`. 

```sql
# sqlite-domains
SELECT 1 FROM domains WHERE name = '%s' AND active
# sqlite-sender-domains
SELECT 'OK' FROM domains WHERE name = '%s' AND active
# sqlite-mailboxes
SELECT 1 FROM mailboxes m JOIN domains d ON d.name = m.domain WHERE m.domain = '%d' AND m.local_part = '%u' AND m.active AND d.active
# sqlite-aliases
SELECT m.local_part || '@' || m.domain FROM aliases a JOIN domains ad ON ad.name = a.domain JOIN mailboxes m ON m.id = a.mailbox_id JOIN domains md ON md.name = m.domain WHERE a.domain = '%d' AND a.local_part = '%u' AND a.active AND ad.active AND m.active AND md.active
# sqlite-sender-owners
SELECT m.local_part || '@' || m.domain FROM mailboxes m JOIN domains d ON d.name = m.domain WHERE m.domain = '%d' AND m.local_part = '%u' AND m.active AND d.active UNION SELECT m.local_part || '@' || m.domain FROM sender_grants g JOIN domains gd ON gd.name = g.domain JOIN mailboxes m ON m.id = g.mailbox_id JOIN domains d ON d.name = m.domain WHERE g.domain = '%d' AND g.local_part = '%u' AND gd.active AND m.active AND d.active
```

All 35 keys gave the answers of PostgreSQL [probe]; SQLite
compares byte by byte unless a column says `COLLATE NOCASE`. `'%s'` stays in single quotes: Postfix warns otherwise (`dict_sqlite.c:263-291` [source]). `active` must be 0 or 1; the text `'true'` counts as 0.

## Files

| File | Change |
|---|---|
| `init/database.go` | `typeSQLite`, `Path`, `sqlite()`, `checkSQLite()` |
| `init/main.go` | the call; `checkSecrets` requires no password file for this type |
| `init/config/` | five query files, one `define` |
| `prepare-host.sh` | `dir "${SQLITE_UID:-1000}" "$POSTFIX_GID" 2750 "$RUN/sqlite"` and the comment at `:5` |
| `README.md` | introduction, `POSTFIX_DB_URI`, exit code 14 ("secret, certificate or database file"), mounts, a section with the two ways above and a schema, "Limits", "Other lookup tables" |
| `tests/` | see below |

Not changed: `assemble.sh`, `Dockerfile`, `warnings.go`, the lists of t25.

## Tests

Unit tests: each URI form, and `sqlite://u:secretpw@x:bad/a.db`, whose message must not repeat the password; `TestDatabaseFiles` for this type; `checkSQLite` for every line of the table above, with a hand-made header; `check` without any password file succeeds.

Integration:

- Service `sqlite` in `compose.yml` with the Python image and digest of `peers`, `user: "1500:1500"`, `./sqlite:/sqlite:ro`, `${NXT_WORK}/host/run/sqlite:/run/mail-sqlite`, the command
  `["python3", "-I", "-u", "/sqlite/database.py"]` and a health check that looks for `mail.db-shm`. `prepare-host.sh` runs with `SQLITE_UID=1500` in `setup()`; Postfix gets the directory as `/run/mail/sqlite`, read-only.
- `tests/sqlite/database.py`, tried while planning [probe]:

  ```python
  """The account database of the SQLite tests. Without an argument: creates it and keeps it open.
  With one: runs that statement. It is attached as "mail", so that statements read as on the servers."""

  import os
  import sqlite3
  import sys
  import time

  PATH, SCHEMA = "/run/mail-sqlite/mail.db", "/sqlite/00-schema.sql"
  os.umask(0o027)
  new = not os.path.exists(PATH)
  database = sqlite3.connect(":memory:", timeout=30, isolation_level=None)
  database.execute("ATTACH ? AS mail", (PATH,))
  if len(sys.argv) > 1:
      database.execute(sys.argv[1])
      sys.exit()
  if new:
      database.execute("PRAGMA mail.journal_mode = WAL")
      with open(SCHEMA) as schema:
          database.executescript(schema.read())
  database.execute("SELECT count(*) FROM mail.domains").fetchone()  # opens the file, which creates -shm
  print("ready", flush=True)
  while True:
      time.sleep(3600)
  ```
- `tests/sqlite/00-schema.sql`, followed by the `INSERT` statements of `tests/postgres/00-schema.sql` with the columns named in those for `mail.aliases`:

  ```sql
  CREATE TABLE mail.domains (
    name TEXT PRIMARY KEY CHECK (name = lower(name)), active BOOLEAN NOT NULL DEFAULT 1);
  CREATE TABLE mail.mailboxes (
    id INTEGER PRIMARY KEY, domain TEXT NOT NULL REFERENCES domains, local_part TEXT NOT NULL CHECK (local_part = lower(local_part)),
    active BOOLEAN NOT NULL DEFAULT 1, UNIQUE (domain, local_part));
  CREATE TABLE mail.aliases (
    domain TEXT NOT NULL REFERENCES domains, local_part TEXT NOT NULL CHECK (local_part = lower(local_part)),
    mailbox_id INTEGER NOT NULL REFERENCES mailboxes ON DELETE CASCADE,
    active BOOLEAN NOT NULL DEFAULT 1, PRIMARY KEY (domain, local_part, mailbox_id));
  CREATE TABLE mail.sender_grants (
    domain TEXT NOT NULL REFERENCES domains, local_part TEXT NOT NULL CHECK (local_part = lower(local_part)),
    mailbox_id INTEGER NOT NULL REFERENCES mailboxes ON DELETE CASCADE, PRIMARY KEY (domain, local_part, mailbox_id));
  ```
- Entry in `DATABASES`: type `sqlite`, service `sqlite`, `tcp="sqlite:///run/mail/sqlite/mail.db"`, `unix=None`, `client=("python3", "-I", "/sqlite/database.py")`.
- It has no transports, so each account test runs once. `main()` runs an entry without a `unix` URI over TCP only.
- t10a does not run: there is no server that can be down. Stopping the writer would give no stable result, because `-shm` stays while Postfix has the file open. t31 starts Postfix without a writer instead.
- t12 restarts it with the others.
- **t31** (entry `sqlite` only):

| Case | Expected |
|---|---|
| a writer commits back to back for 20 s, 50 recipients meanwhile | `250` every time, no `is locked` in the log |
| control: the same with a rollback journal and an exclusive lock of 10 s | no `250` during the lock, `is locked` in the log |
| control: rollback journal at start | starts, with the warning |
| WAL without a writer at start | starts, with the warning; a writer opens the file: `250` within 90 s |
| file replaced by `rename` | old answer; after SIGHUP the new one |
| file missing; a text file; mode 0600 of another user | exit code 14 each |

- `sqlite` in the matrix of the workflow.

## Verify

```sh
NXT_DATABASE=sqlite tests/run.sh
tests/run.sh t19 t25 t28
```

Each run must exit with 0 and show the header of every account test except t10a, and of t31.

While planning, the prototype behaved as the table of start-up states says: with WAL and nobody connected, `check` accepted the configuration with the warning, and then every recipient on port 25, `postmaster` too, waited more than 40 s
without an answer [probe]. The mail waits at the sender; nothing is refused for good. t31 has to show this for the real code.

## Show that the checks fail when they should

| Break | Expected |
|---|---|
| exchange two of the query files | t06 and t07 fail. `TestDatabaseFiles` does not see it: it checks names, not queries |
| remove `PRAGMA journal_mode=WAL` from the test service | the first case of t31 fails |
| the test service closes its connection after each statement | t06 and the others fail, `unable to open database file` in the log |
| mount the file instead of the directory | the warning about `-shm` |
| swap the constants 1 and 2 of the header byte | the unit test and two cases of t31 fail |
| remove the `checkSQLite` call | the exit code 14 cases start instead, then `451` |

## Limits

- An operator who ignores the warning about WAL gets mail that stalls now and then. The image cannot wait for a lock: Postfix has no setting for it.
- Whether SQLite's "persistent WAL" option would make the permanent connection unnecessary is UNVERIFIED.
- Postfix writes the query into its log when a step fails (`dict_sqlite.c:241-243` [source]), with the address looked up, never with a password.
