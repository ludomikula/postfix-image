# Database backends, phase 3: MySQL and MariaDB

[Index](db-backends-plan.md). Needs phases 1 and 2. Follows decisions 1 to 3 of the index.

## The URI

| Form | Meaning |
|---|---|
| `mysql://user@host[:3306]/db[?ssl-ca=/file]` | TCP. TLS is required, chain and host name are verified. CA: `ssl-ca`, otherwise the system bundle |
| `mysql://user@/db?socket=/path` | UNIX socket, without TLS |

Refused with exit code 11: a password, an unknown option (so a misspelt `ssl-ca` is not ignored), an option given twice, `socket` together with a host or `ssl-ca`, a relative path, `localhost` (Postfix turns it into the client library's
default socket, `dict_mysql.c:872-877` [source]), an IPv6 literal (the brackets stay in the name, `:865-871` [source]) and names outside `[A-Za-z0-9_.-]`. MariaDB uses the same `mysql://`.

## Password

`/run/secrets/mysql-password`: one line, mode 0600 or 0400, owner 10025, checked by `checkSecret` (`checks.go:188-200`) like `pgpass`. Then `postfix-init` reads it and writes it into the lookup files, because Postfix
cannot take it from a file (index, "Where the agreed direction does not hold").

- **First the destination.** `prepare` writes the files (`main.go:72`) before it checks secrets (`:87`), and `check` writes them too, below `/etc/postfix/check` (`:330`). So for MySQL two steps go between `main.go:62` and `:64`, for both modes:
  1. Every directory that gets a copy must be on a tmpfs: the target (`/etc/postfix` for `start`, `/etc/postfix/check` for `check`), and below it `preflight` (`main.go:142`, `:151`) and `baseline` (`:162-163`).
     Otherwise exit code 15 and `<directory> must be on a tmpfs: the database password is written there`; nothing has been read or written. A directory that does not exist yet counts as what is above it.
  2. The password file is checked and read; exit code 14.

  Consequence: with two faults, MySQL reports these before a value that Postfix rejects. For PostgreSQL the order stays.
- `statfs` tells: it returns the type `0x01021994` (`TMPFS_MAGIC`) for a tmpfs, another one for the image layer and for a bind mount [probe]. A mount on each of the three directories was refused [probe]. `system` gets the function as a field `onTmpfs`, next to `now` (`main.go:28-36`), so that unit tests can replace it.
- Refused: empty, more than one line, a carriage return, white space at either end. Postfix would drop outer white space, and a line break would start a new setting. The message does not show the content.
  `#`, `"`, `$`, `%`, `{` and blanks inside arrive unchanged [probe].
- `describe` prints lookup files as they are today (`main.go:294-296`), so `check` would print the password. It has to replace the value of every `password = …` line by `(value not shown)`. A unit test and t30 check this.
- The comment at `render.go:120-121`, "They hold no secret of their own", becomes wrong and is rewritten.
- **Who can read it.** The secret is 0600 and owned by 10025: root and user 10025. The rendered files are 0640 `root:10025` (`render.go:22`): root and every process with **group** 10025, so the circle is wider by rule. Inside this container only user
  10025 has that group, and the tmpfs is not shared with the peers. A tighter mode is not possible: a file 0600 owned by 10025 would do for `proxymap`, but `postfix-init` has no `CHOWN` capability, and as user 10025 it may not create files in
  `/etc/postfix` [probe: both refused].

## Rendered files

New `config/connection.tmpl` with one `define` per type, so that the settings are not repeated in five files. `expand` (`render.go:80-90`) parses it together with the file it renders.

```
{{define "pgsql"}}hosts = {{.S.DB.URI}}{{end}}
{{- define "mysql"}}hosts = {{.S.DB.Host}}
user = {{.S.DB.User}}
password = {{.S.DB.Password}}
dbname = {{.S.DB.Name}}
option_file = {{.ConfigDir}}/mysql-client.cnf
{{- if .S.DB.CAFile}}
tls_CAfile = {{.S.DB.CAFile}}
tls_verify_cert = yes
{{- else}}
# "no" means no TLS at all. The UNIX socket does not leave the host.
tls_verify_cert = no
{{- end}}{{end}}
```

New `config/mysql-client.cnf.tmpl`:

```
# Postfix has no setting for this. Without it a server that does not answer blocks a lookup for good.
[client]
connect-timeout = {{.DatabaseTimeout}}
```

`DatabaseTimeout` is a new field of `renderData`, set to `databaseTimeout` (`settings.go:62`), which PostgreSQL uses too.

Five new files `config/mysql-*.cf.tmpl`: `{{template "mysql" .}}` and the query. Three differences from PostgreSQL:

1. No `mail.` prefix: `dbname` selects the database.
2. `CONCAT(m.local_part, '@', m.domain)` instead of `||`, which means "or" on MySQL.
3. Every comparison with the key is also made byte by byte:

```sql
SELECT 1 FROM mailboxes m JOIN domains d ON d.name = m.domain
WHERE m.domain = '%d' AND CAST(m.domain AS BINARY) = CAST('%d' AS BINARY)
  AND m.local_part = '%u' AND CAST(m.local_part AS BINARY) = CAST('%u' AS BINARY) AND m.active AND d.active
```

The five queries in full:

```sql
# mysql-domains
SELECT 1 FROM domains WHERE name = '%s' AND CAST(name AS BINARY) = CAST('%s' AS BINARY) AND active
# mysql-sender-domains
SELECT 'OK' FROM domains WHERE name = '%s' AND CAST(name AS BINARY) = CAST('%s' AS BINARY) AND active
# mysql-mailboxes
SELECT 1 FROM mailboxes m JOIN domains d ON d.name = m.domain WHERE m.domain = '%d' AND CAST(m.domain AS BINARY) = CAST('%d' AS BINARY) AND m.local_part = '%u' AND CAST(m.local_part AS BINARY) = CAST('%u' AS BINARY) AND m.active AND d.active
# mysql-aliases
SELECT CONCAT(m.local_part, '@', m.domain) FROM aliases a JOIN domains ad ON ad.name = a.domain JOIN mailboxes m ON m.id = a.mailbox_id JOIN domains md ON md.name = m.domain WHERE a.domain = '%d' AND CAST(a.domain AS BINARY) = CAST('%d' AS BINARY) AND a.local_part = '%u' AND CAST(a.local_part AS BINARY) = CAST('%u' AS BINARY) AND a.active AND ad.active AND m.active AND md.active
# mysql-sender-owners
SELECT CONCAT(m.local_part, '@', m.domain) FROM mailboxes m JOIN domains d ON d.name = m.domain WHERE m.domain = '%d' AND CAST(m.domain AS BINARY) = CAST('%d' AS BINARY) AND m.local_part = '%u' AND CAST(m.local_part AS BINARY) = CAST('%u' AS BINARY) AND m.active AND d.active UNION SELECT CONCAT(m.local_part, '@', m.domain) FROM sender_grants g JOIN domains gd ON gd.name = g.domain JOIN mailboxes m ON m.id = g.mailbox_id JOIN domains d ON d.name = m.domain WHERE g.domain = '%d' AND CAST(g.domain AS BINARY) = CAST('%d' AS BINARY) AND g.local_part = '%u' AND CAST(g.local_part AS BINARY) = CAST('%u' AS BINARY) AND gd.active AND m.active AND d.active
```

The first comparison uses the index, the second makes it exact. A collation such as `utf8mb4_bin` in the schema would not do: nobody checks the operator's tables, and `utf8mb4_bin` still
ignores trailing spaces, on both servers [probe]. A column in another character set than `utf8mb4` finds ASCII names only; the README says so.

## Code

These functions compiled and passed the unit tests listed below while planning. `Database` gets the fields `Host`, `User`, `Name`, `Password`, `CAFile` (strings), and `databaseSchemes` the entry `"mysql": mySQL`; the message of
`parseDatabase` becomes `must start with postgresql:// or mysql://`.

```go
const (
	typeMySQL         = "mysql"
	mysqlPort         = "3306"
	mysqlPasswordFile = "/run/secrets/mysql-password"
	mysqlClientFile   = "mysql-client.cnf"
	mysqlKeySocket    = "socket"
	mysqlKeyCA        = "ssl-ca"
	tmpfsMagic        = 0x01021994 // TMPFS_MAGIC of linux/magic.h
)

var sqlNamePattern = regexp.MustCompile(`^[A-Za-z0-9_.-]+$`)

// mySQL accepts mysql://user@host[:port]/name[?ssl-ca=/file] and
// mysql://user@/name?socket=/path. Over TCP the server certificate is always
// verified; a UNIX socket is used without TLS.
func mySQL(_ string, u *url.URL) (Database, error) {
	d := Database{Type: typeMySQL, User: u.User.Username(), Name: strings.TrimPrefix(u.Path, "/")}
	if !sqlNamePattern.MatchString(d.User) || !sqlNamePattern.MatchString(d.Name) {
		return Database{}, fail(ExitInvalidValue, "%s: must be mysql://user@host/database", envDBURI)
	}
	q, err := uriQuery(u, mysqlPasswordFile)
	if err != nil {
		return Database{}, err
	}
	for key, values := range q {
		if key != mysqlKeySocket && key != mysqlKeyCA {
			return Database{}, fail(ExitInvalidValue, "%s: %q is not a known option", envDBURI, key)
		}
		if len(values) != 1 || !filePattern.MatchString(values[0]) || path.Clean(values[0]) != values[0] {
			return Database{}, fail(ExitInvalidValue, "%s: %s must be one absolute path", envDBURI, key)
		}
	}
	if socket := q.Get(mysqlKeySocket); socket != "" {
		if u.Host != "" || q.Has(mysqlKeyCA) {
			return Database{}, fail(ExitInvalidValue, "%s: %s excludes a host and %s", envDBURI, mysqlKeySocket, mysqlKeyCA)
		}
		d.Host = "unix:" + socket
		return d, nil
	}
	port := u.Port()
	if port == "" {
		port = mysqlPort
	}
	// Postfix turns "localhost" into the default socket, which is not in the
	// image, and does not understand [v6] addresses here.
	if !hostPattern.MatchString(u.Hostname()) || strings.EqualFold(u.Hostname(), "localhost") || !validHostPort(u.Hostname()+":"+port) {
		return Database{}, fail(ExitInvalidValue, "%s: needs a host name or IPv4 address, or ?%s=", envDBURI, mysqlKeySocket)
	}
	d.Host = "inet:" + u.Hostname() + ":" + port
	d.CAFile = defaultCAFile
	if ca := q.Get(mysqlKeyCA); ca != "" {
		d.CAFile = ca
	}
	return d, nil
}

// secretFile is the password file of the database, or empty.
func (d Database) secretFile(l layout) string {
	switch d.Type {
	case typePostgreSQL:
		return filepath.Join(l.secretsDir, filepath.Base(databasePassfile))
	case typeMySQL:
		return filepath.Join(l.secretsDir, filepath.Base(mysqlPasswordFile))
	}
	return ""
}

// readPassword fills in the MySQL password. Postfix cannot take it from a file:
// it passes an empty password to the client library, and the library reads
// its option file only for one that is absent (dict_mysql.c, mariadb_lib.c).
func (d *Database) readPassword(l layout) error {
	if d.Type != typeMySQL {
		return nil
	}
	file := d.secretFile(l)
	if err := checkSecret(file, l.postfixUID, l.postfixGID); err != nil {
		return err
	}
	b, err := os.ReadFile(file)
	if err != nil {
		return fail(ExitSecretUnusable, "secret %s cannot be read", file)
	}
	password := strings.TrimSuffix(string(b), "\n")
	// Postfix would drop outer white space and end the value at a line break.
	if password == "" || strings.TrimSpace(password) != password || strings.ContainsAny(password, "\r\n\x00") {
		return fail(ExitSecretUnusable, "secret %s must hold one line without outer white space", file)
	}
	d.Password = password
	return nil
}

// onTmpfs says whether dir is on a tmpfs. A directory that does not exist yet will
// be created on the file system of the nearest one above it.
func onTmpfs(dir string) bool {
	var st syscall.Statfs_t
	err := syscall.Statfs(dir, &st)
	for errors.Is(err, fs.ErrNotExist) && dir != filepath.Dir(dir) {
		dir = filepath.Dir(dir)
		err = syscall.Statfs(dir, &st)
	}
	return err == nil && st.Type == tmpfsMagic
}

// checkPasswordTarget refuses to write the lookup files with the MySQL password
// anywhere but to a tmpfs. target gets the files, and the two directories below it
// get copies. It does not cover swap.
func checkPasswordTarget(d Database, target string, onTmpfs func(string) bool) error {
	if d.Type != typeMySQL {
		return nil
	}
	for _, dir := range []string{target, filepath.Join(target, preflight), filepath.Join(target, baselineDir)} {
		if !onTmpfs(dir) {
			return fail(ExitRuntimeLayout, "%s must be on a tmpfs: the database password is written there", dir)
		}
	}
	return nil
}
```

In `prepare`, before the first `renderAll` (`main.go:64`):

```go
	if err := checkPasswordTarget(s.DB, target, sys.onTmpfs); err != nil {
		return s, none, nil, o, err
	}
	if err := s.DB.readPassword(l); err != nil {
		return s, none, nil, o, err
	}
```

In `checkSecrets`, in place of the fixed `pgpass` (`main.go:177-179`) and in the loop (`:185-186`):

```go
	if file := s.DB.secretFile(l); file != "" {
		if err := checkSecret(file, l.postfixUID, l.postfixGID); err != nil {
			return err
		}
	}
	…
	for _, f := range []string{s.AccessFile, s.relayCA(), s.DB.CAFile} {
		if f == "" {
			continue
		}
```

`relayCA()` in `settings.go` returns an empty string if there is no relay host and the CA file is the default, otherwise `s.RelayCA`; that is the condition of today. In `describe` (`main.go:295`):

```go
var passwordSetting = regexp.MustCompile(`(?m)^password = .*$`)
…
			fmt.Fprint(out, passwordSetting.ReplaceAllString(files[n], "password = "+overrideValueRedacted))
```

`expand` calls `template.ParseFS(templates, "config/"+name+".tmpl", "config/"+connectionTemplate)` with `connectionTemplate = "connection.tmpl"`. The five `pgsql-*.cf.tmpl` start with `{{template "pgsql" .}}` then; the comparison of phase 1 shows
that their output stays the same. `files()` appends `mysqlClientFile` for `typeMySQL`.

## Files

| File | Change |
|---|---|
| `init/database.go` | `onTmpfs()`, `checkPasswordTarget()`; `typeMySQL`; `Host`, `User`, `Name`, `Password`, `CAFile` in `Database`; `mySQL()`, `secretFile()`, `readPassword()`; `files()` adds `mysql-client.cnf` |
| `init/main.go` | the field `onTmpfs` in `system`; the two steps in `prepare`; `checkSecrets` takes `s.DB.secretFile(l)` and adds `s.DB.CAFile` to the readable files (`:185`); `describe` masks |
| `init/settings.go` | `relayCA()`: the exception for the default bundle (`main.go:186`) belongs to the relay only |
| `init/render.go`, `init/config/` | as above |
| `prepare-host.sh` | `dir "${MYSQL_UID:-999}" "$POSTFIX_GID" 2750 "$RUN/mysql"`, and the comment at `:5` |
| `README.md` | introduction, `POSTFIX_DB_URI`, secrets, exit codes 14 and 15, `/etc/postfix` and what is below it must be a tmpfs, both Compose examples, "What the peers must do", "Database" with a MySQL schema, "Other lookup tables" (its first sentence becomes wrong) |
| `CLAUDE.md` | "New database": scheme and type in `database.go`, `connection.tmpl`, five queries, `prepare-host.sh`, `DATABASES` in `tests/run.py`, `compose.yml`, the matrix |

`checks.go`, `warnings.go`, `assemble.sh`, `Dockerfile` and the lists of t25 stay as they are.

## Tests

Unit tests, in `database_test.go`:

- each accepted form with its result, each refused form, and no message repeats a password;
- the password file: good, empty, only a line break, two lines, carriage return, outer blank, mode 0644, missing;
- `check` with `MARKERpassword`: it is in the rendered file and not in the output; a missing CA file gives exit code 14;
- no tmpfs, in `start` and in `check`: exit code 15, and the configuration directory is empty afterwards; `checkPasswordTarget` with each of the three directories alone not on a tmpfs, and no refusal for PostgreSQL; `onTmpfs` with
  `/dev/shm`, with a directory below it that does not exist, and with a directory that is not on a tmpfs;
- `mysql://u:secretpw@db:bad/mail`: the message does not repeat the password;
- `TestDatabaseFiles` from phase 1 for each type. It also requires the exact comparison: in the MySQL queries as many `CAST('%` as `= '%`.

Integration, `tests/run.py` and `tests/compose.yml`:

- Entries `mysql` and `mariadb`; `mariadb:11.8` pinned by digest. Accounts in `tests/mysql/01-accounts.sql`, used by both: the four tables of
  `tests/postgres/00-schema.sql` without the prefix, `VARCHAR(255)` for `domain` and `name`, `VARCHAR(64)` for `local_part`, `BIGINT AUTO_INCREMENT PRIMARY KEY` for `id`, `BOOLEAN`, the character set `utf8mb4` with the
  default collation (the case the queries must cope with), and the same rows. t28 keeps its table and its login; the accounts use a second login, `postfix_ro` with `SELECT` only.
- `DATABASES`: type `mysql`, service `mysql` or `mariadb`, `tcp="mysql://postfix_ro@<service>:3306/mail?ssl-ca=/run/secrets/mysql-ca.crt"`, `unix="mysql://postfix_ro@/mail?socket=/run/mail/mysql/mysql.sock"`,
  `client=("mysql" or "mariadb", "-uroot", "-ptest-superuser-password", "mail", "-e")`. Both servers use the directory `run/mysql`, so only the chosen one is started; t28 in the PostgreSQL job starts `mysql`.
- Both servers get `--socket=/run/mail-mysql/mysql.sock` on `${NXT_WORK}/host/run/mysql`, a certificate from the test CA and `--innodb-flush-method=nosync`: the first start took 28 s instead of 3 min 20 s on this
  host [probe, one run each, different load]; the health check allows 5 minutes. Not a tmpfs: it loses the data when t10a stops the server.
- `setup()` writes `mysql-password` with `#`, a blank and quotes in it, and adds it to the search for printed secrets (`tests/run.py:1390`).
- **t30** (database entries `mysql` and `mariadb` only):

| Case | Expected |
|---|---|
| right CA; then `ssl-ca` of another CA; then the server under a second network name | `250`; `451` and `certificate` in the log; `451` and `Hostname` in the log |
| server started without TLS | `451` and `SSL is required` in the log |
| UNIX socket, server without TLS | `250` |
| server frozen (`docker compose pause`) | `451` within 60 s |
| `check` | exit code 0; the output holds `password = (value not shown)` and not the password |
| bind mount on `/etc/postfix`, `start` and `check`; with the tmpfs in place, on `/etc/postfix/check` and `/etc/postfix/check/preflight` for `check` and on `/etc/postfix/baseline` for `start` | exit code 15 each; nothing was written to the mount |
| control: `/etc/postfix` as a bind mount with PostgreSQL | starts |
| control: `virtual_mailbox_maps` by override with the query without `CAST` | `josé@example.test` gets `250`, on MariaDB `"ann "@example.test` too |
| control: `mysql-domains.cf` by override without `option_file`, server frozen | no answer within 60 s |

- t19, which runs in the PostgreSQL job: a `mysql` URI with a password: 11; `mysql-password` missing: 14.
- `database: [postgresql, mysql, mariadb]` in the workflow.

## Verify

```sh
NXT_DATABASE=mysql tests/run.sh
NXT_DATABASE=mariadb tests/run.sh
tests/run.sh t19 t25 t28
```

Each run must exit with 0 and show the header of every account test and of t30. The prototype named in the index proves nothing about the code to be written; t06, t07, t12, t23 and t30 do. Login and the sender check on 587 are
covered by t07; while planning they were tried as lookups only.

## Show that the checks fail when they should

| Break | Expected |
|---|---|
| leave out the mask in `describe` | the unit test with `MARKERpassword`, t30 and the search for secrets fail |
| leave out the tmpfs check, or move it behind `writeFiles` | the unit test and the bind mount cases of t30 fail |
| leave out one of the three directories | the unit test for that directory and its case of t30 fail |
| leave out `CAST` in one query | `TestDatabaseFiles` fails; t06 fails for josé |
| `tls_verify_cert = no` for TCP | t30: wrong CA and wrong name get `250` |
| omit `tls_CAfile` | the right CA gets `451` |
| move `password` from the lookup file into `mysql-client.cnf` | every account test gets `451`, `using password: NO` in the log |

## Limits

- The kernel can move a tmpfs to swap, so the password can reach a disk that way. A single lookup file that is a mount of its own is not looked at; `writeFiles` removes a file before it writes it (`render.go:147`), which fails for a mount.
- A changed password needs a new start; SIGHUP is not enough, because `postfix-init` reads it.
- `connect-timeout` covers connecting. A query that hangs is not ended: `read-timeout = 5` in the same file did not stop one of 20 s [probe].
- Login methods: the four in the image (`README.md:252`). Only `caching_sha2_password` (MySQL) and the default of MariaDB were tried.
