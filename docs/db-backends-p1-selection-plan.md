# Database backends, phase 1: select the lookup files by database type

[Index](db-backends-plan.md). Changes `init/` and `CLAUDE.md`. PostgreSQL is still the only database. The seven rendered files stay byte for byte the same, and so do the exit codes, the messages and the order of the checks.

## Today

- `settings.go:312-346`: `databaseURI` accepts `postgresql://` and `postgres://`, refuses a password in the URI, and appends `passfile` and `connect_timeout`. The result is the string `Settings.DBURI` (`:71`).
- `render.go:28`: `lookupFiles` lists five names that start with `pgsql-`. `renderAll` (`:93-118`) executes them with `main.cf` and `master.cf`, twice: plain and with overrides (`main.go:64-68`).
- `config/main.cf.tmpl:24-29`: five references `proxy:pgsql:{{.ConfigDir}}/pgsql-….cf`. `proxy_read_maps` (`:30`) refers to the parameters, so it follows by itself.
- `main.go:176-179`: `checkSecrets` always requires `pgpass`.

Not affected, read and confirmed:

- `warnings.go`: compares the plain with the overridden configuration (`:113-148`). Both come from the same database, so a type in `smtpd_sender_login_maps` causes no warning. No parameter is added.
- `overrides.go`: works on `main.cf` and `master.cf` only.
- `postfix.go`: `postconf` and the trial run do not open lookup tables, so a wrong query shows at the first lookup, as `README.md:296` says.
- `checks.go`, `health.go`, `Dockerfile`, `assemble.sh`, `prepare-host.sh`.

## Change

New file `init/database.go`. `databaseURI` moves there from `settings.go` and is split into the part common to all schemes and the PostgreSQL part.

```go
// Lookup table types of Postfix. The lookup files are named after them.
const typePostgreSQL = "pgsql"

// Database says where the accounts are, in the words of the lookup files.
type Database struct {
	Type string
	URI  string // PostgreSQL: with password file and time limit
}

// The five lookups. Each has one query file for every type.
var lookups = []string{"domains", "sender-domains", "mailboxes", "aliases", "sender-owners"}

// files lists the rendered files of the database.
func (d Database) files() []string {
	var names []string
	for _, l := range lookups {
		names = append(names, d.Type+"-"+l+".cf")
	}
	return names
}

var databaseSchemes = map[string]func(raw string, u *url.URL) (Database, error){
	"postgresql": postgreSQL, "postgres": postgreSQL,
}

// parseDatabase reads the URI and leaves everything but its form to the scheme.
func parseDatabase(raw string) (Database, error) {
	u, err := url.Parse(raw)
	// The parse error is not shown: it can quote the whole URI.
	if err != nil || strings.ContainsAny(raw, " \t{}#") || databaseSchemes[u.Scheme] == nil {
		return Database{}, fail(ExitInvalidValue, "%s: not a postgresql:// URI", envDBURI)
	}
	return databaseSchemes[u.Scheme](raw, u)
}

// uriQuery refuses a password in the URI, which Postfix would log, then parses the
// query part.
func uriQuery(u *url.URL, passwordFile string) (url.Values, error) {
	if _, has := u.User.Password(); has {
		return nil, fail(ExitInvalidValue, "%s: must not hold a password; use %s", envDBURI, passwordFile)
	}
	q, err := url.ParseQuery(u.RawQuery)
	if err != nil {
		return nil, fail(ExitInvalidValue, "%s: bad query part", envDBURI)
	}
	return q, nil
}

func postgreSQL(raw string, u *url.URL) (Database, error) {
	if u.User.Username() == "" {
		return Database{}, fail(ExitInvalidValue, "%s: must name the database user", envDBURI)
	}
	q, err := uriQuery(u, databasePassfile)
	if err != nil {
		return Database{}, err
	}
	for key := range q {
		if k := strings.ToLower(key); k == "password" || k == "passfile" || k == "sslpassword" {
			return Database{}, fail(ExitInvalidValue, "%s: %s is not allowed in the URI", envDBURI, k)
		}
	}
	if len(strings.Trim(u.Path, "/")) == 0 {
		return Database{}, fail(ExitInvalidValue, "%s: must name the database", envDBURI)
	}
	extra := "passfile=" + databasePassfile
	if q.Get("connect_timeout") == "" {
		extra += "&connect_timeout=" + databaseTimeout
	}
	separator := "&"
	if u.RawQuery == "" {
		separator = "?"
	}
	return Database{Type: typePostgreSQL, URI: raw + separator + extra}, nil
}
```

The order of today (`settings.go:315-337`) stays, because it decides which message a URI with two faults gets: form, scheme and forbidden characters in one check with one message, without the parse error, which can hold
the whole URI; then the user; then the password and the query syntax; then the three forbidden keys; then the database name.

| File | Change |
|---|---|
| `init/settings.go` | `DBURI string` becomes `DB Database`; `:147` calls `parseDatabase`; `databaseURI` goes away. `allVariables()` keeps its 29 names |
| `init/render.go` | `lookupFiles` goes away; `renderAll` ranges over `s.DB.files()` |
| `init/config/main.cf.tmpl` | `proxy:{{.S.DB.Type}}:{{.ConfigDir}}/{{.S.DB.Type}}-domains.cf`, and the other four alike |
| `init/config/pgsql-*.cf.tmpl` | `{{.S.DBURI}}` becomes `{{.S.DB.URI}}`; the queries stay |
| `init/settings_test.go` | `TestDatabaseURI` (`:106-134`) becomes `TestParseDatabase` in `database_test.go`, with the same inputs and results |
| `init/render_test.go` | `:172` sets `DB: Database{Type: typePostgreSQL}`, otherwise the file names have no type |
| `CLAUDE.md` | "`postfix-init`": `settings.go` also uses `database.go`. "Changes that span files", new entry "New database", with the list from phase 3 |

`checkSecrets` does not change in this phase. A choice between password files would have only one outcome until phase 3.

## Tests

- `TestParseDatabase`: today's cases, and three new ones:
  - `postgresql://u:secretpw@db:bad/mail`. Its port makes `url.Parse` fail with an error that quotes the password. None of today's inputs does that, so nothing tests that the parse error is withheld;
  - `postgresql://db/mail?a=%zz` and `postgresql://:pw@db/mail`: the message is still "must name the database user".
- `mysql://x` in `settings_test.go:43` stays invalid until phase 3.
- `TestDatabaseFiles`, on the parsed `main.cf`: each parameter has exactly its own table, driver and path included.

  | Parameter | Value for type `T` |
  |---|---|
  | `virtual_mailbox_domains` | `proxy:T:/etc/postfix/T-domains.cf` |
  | `virtual_mailbox_maps` | `proxy:T:/etc/postfix/T-mailboxes.cf` |
  | `virtual_alias_maps` | `inline:{ { postmaster = … } }, proxy:T:/etc/postfix/T-aliases.cf` |
  | `smtpd_sender_login_maps` | `proxy:T:/etc/postfix/T-sender-owners.cf` |
  | `service_sender_domains` | `proxy:T:/etc/postfix/T-sender-domains.cf` |

  It also asserts that the names `renderAll` returns are exactly `main.cf`, `master.cf` and the five files above, written out in the test and not taken from `files()`, and that each of the five has a `query = SELECT` line.
  It runs for each supported type. For `main.cf` alone it also runs with a made-up type, through `expand`: with PostgreSQL as the only type, a `pgsql` left in the
  template would otherwise pass.

## Verify

1. The unit tests, with the container command from `CLAUDE.md`, section "Commands".
2. The seven rendered files are the same. Build `postfix-image:before` from the commit before the change and `postfix-image:after` from the change, then:

   ```sh
   ( set -eu
     w=$(mktemp -d)
     mkdir "$w/before" "$w/after"
     openssl req -x509 -newkey ec -pkeyopt ec_paramgen_curve:prime256v1 -nodes -keyout "$w/k" -out "$w/c" -days 2 \
       -subj /CN=mx.example.test -addext subjectAltName=DNS:mx.example.test 2>/dev/null
     docker run --rm --network none -v "$w:/w" alpine:3.25.1 sh -euc \
       'mkdir -p /w/s/tls; cat /w/k /w/c > /w/s/tls/chain.pem; echo "*:*:mail:postfix_ro:x" > /w/s/pgpass
        chmod 755 /w; chmod 600 /w/s/pgpass /w/s/tls/chain.pem; chown -R 10025 /w/s'
     for t in before after; do
       docker run --rm --network none -v "$w/$t:/etc/postfix" -v "$w/s:/run/secrets:ro" \
         -e POSTFIX_HOSTNAME=mx.example.test -e POSTFIX_POSTMASTER=ann@example.test -e POSTFIX_LMTP_TARGET=inet:d:24 \
         -e POSTFIX_MILTER_TARGET=inet:p:1 -e POSTFIX_SUBMISSION=off \
         -e POSTFIX_DB_URI=postgresql://postfix_ro@postgres:5432/mail "postfix-image:$t" check > /dev/null
     done
     docker run --rm --network none -v "$w:/w:ro" alpine:3.25.1 sh -euc \
       'cd /w; for t in before after; do test "$(ls $t/check/*.cf | wc -l)" = 7; done
        for f in before/check/*.cf; do cmp "$f" "after/check/${f##*/}"; done; echo "7 files are the same"'
   )
   ```

   Expected: `7 files are the same` and exit code 0. Any failure ends the block with a code other than 0. Tried while planning with stand-ins for the two images: equal files gave that; a missing image 125; one more blank in a query `differ` and 1.
   The files can be read afterwards because `/etc/postfix` is a mount here instead of a tmpfs. Root removes the temporary directory.
3. `tests/run.sh t01 t06 t07 t19 t23`: exit code 0, and the header of each test in the log.

## Show that the checks fail when they should

| Break | Expected |
|---|---|
| rename `pgsql-aliases.cf.tmpl` | `TestDatabaseFiles` fails and names the file |
| take `sender-owners` out of `lookups` | `TestDatabaseFiles` fails: "rendered …, want …" |
| write `pgsql` instead of `{{.S.DB.Type}}` for one table in `main.cf.tmpl` | `TestDatabaseFiles` fails for the made-up type |
| exchange `mailboxes` and `aliases` in `main.cf.tmpl` | `TestDatabaseFiles` fails for both parameters |
| put the parse error into the message | `TestParseDatabase` fails: "the message repeats the password" |
| check the query before the user | `TestParseDatabase` fails for `?a=%zz` |
| one more blank in a query | step 2 stops with `differ` |

## Limits

The parser checks the form of the URI. That the server exists, knows the user and has the tables is not checked at start, as today.
