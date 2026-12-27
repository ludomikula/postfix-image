package main

import (
	"os"
	"regexp"
	"slices"
	"strings"
	"testing"
)

const testSecret = "secretpw"

func TestParseDatabase(t *testing.T) {
	ca := defaultCAFile
	good := map[string]Database{
		"postgresql://postfix_ro@/mail?host=/run/mail/pg": {Type: typePostgreSQL, URI: "postgresql://postfix_ro@/mail?host=/run/mail/pg&passfile=/run/secrets/pgpass&connect_timeout=5"},
		"postgres://postfix_ro@db/mail?connect_timeout=9": {Type: typePostgreSQL, URI: "postgres://postfix_ro@db/mail?connect_timeout=9&passfile=/run/secrets/pgpass"},
		"postgresql://postfix_ro@db/mail":                 {Type: typePostgreSQL, URI: "postgresql://postfix_ro@db/mail?passfile=/run/secrets/pgpass&connect_timeout=5"},
		"mysql://postfix_ro@db/mail":                      {Type: typeMySQL, User: "postfix_ro", Name: "mail", Host: "inet:db:3306", CAFile: ca},
		"mysql://u@10.0.0.5:3307/mail?ssl-ca=/run/c.crt":  {Type: typeMySQL, User: "u", Name: "mail", Host: "inet:10.0.0.5:3307", CAFile: "/run/c.crt"},
		"mysql://u@/mail?socket=/run/mail/mysql/m.sock":   {Type: typeMySQL, User: "u", Name: "mail", Host: "unix:/run/mail/mysql/m.sock"},
		"sqlite:///run/mail/sqlite/mail.db":               {Type: typeSQLite, Path: "/run/mail/sqlite/mail.db"},
	}
	for raw, want := range good {
		got, err := parseDatabase(raw)
		requireCode(t, err, ExitOK)
		if got != want {
			t.Errorf("%s: got %+v, want %+v", raw, got, want)
		}
	}
	for _, bad := range []string{
		"://", "http://u@db/mail", "postgresql://u@db/mail {x}",
		"postgresql://postfix_ro:secretpw@db/mail", "postgresql://postfix_ro@db/mail?password=secretpw",
		"postgresql://postfix_ro@db/mail?PassFile=/tmp/x", "postgresql://db/mail", "postgresql://postfix_ro@db",
		"postgresql://postfix_ro@db/mail?a=%zz", "postgresql://u:secretpw@db:bad/mail",
		"mysql://x", "mysql://u:secretpw@db/mail", "mysql://u:secretpw@db:bad/mail", "mysql://u@db", "mysql://u@db/a/b",
		"mysql://u@db/mail?password=secretpw", "mysql://u@db/mail?sslca=/c", "mysql://u@db/mail?ssl-ca=c",
		"mysql://u@db/mail?ssl-ca=/a&ssl-ca=/b", "mysql://u@db/mail?a=%zz", "mysql://u@db/mail?socket=/s",
		"mysql://u@/mail?socket=/s&ssl-ca=/c", "mysql://u@localhost/mail", "mysql://u@[::1]/mail",
		"mysql://u@/mail", "mysql://u@db:70000/mail",
		"sqlite://mail.db", "sqlite://u@/a.db", "sqlite:///a.db?x=1", "sqlite:///a/../b.db", "sqlite:a.db",
		"sqlite:///a b.db", "sqlite://u:secretpw@x:bad/a.db",
	} {
		_, err := parseDatabase(bad)
		if exitCode(err) != ExitInvalidValue {
			t.Errorf("%s: exit code %d (%v)", bad, exitCode(err), err)
		} else if strings.Contains(err.Error(), testSecret) {
			t.Errorf("%s: the message repeats the password: %v", bad, err)
		}
	}
	// The user is checked before the password and the query syntax.
	for _, raw := range []string{"postgresql://db/mail?a=%zz", "postgresql://:pw@db/mail"} {
		if _, err := parseDatabase(raw); err == nil || !strings.Contains(err.Error(), "must name the database user") {
			t.Errorf("%s: %v", raw, err)
		}
	}
}

// testDatabase is a parsed database of each supported type.
func testDatabases(t *testing.T) []Database {
	t.Helper()
	var all []Database
	for _, raw := range []string{"postgresql://u@db/mail", "mysql://u@db/mail", "sqlite:///run/mail.db"} {
		d, err := parseDatabase(raw)
		requireCode(t, err, ExitOK)
		all = append(all, d)
	}
	return all
}

func checkTables(t *testing.T, mainCF, kind string) {
	t.Helper()
	entries, err := parseMain(mainCF)
	if err != nil {
		t.Fatal(err)
	}
	values := map[string]string{}
	for _, e := range entries {
		_, v, _ := strings.Cut(e.text, "=")
		values[e.key] = strings.TrimSpace(v)
	}
	table := func(name string) string { return "proxy:" + kind + ":/etc/postfix/" + kind + "-" + name + ".cf" }
	for parameter, want := range map[string]string{
		"virtual_mailbox_domains": table("domains"),
		"virtual_mailbox_maps":    table("mailboxes"),
		"virtual_alias_maps":      "inline:{ { postmaster = admin@example.test } }, " + table("aliases"),
		"smtpd_sender_login_maps": table("sender-owners"),
		"service_sender_domains":  table("sender-domains"),
	} {
		if values[parameter] != want {
			t.Errorf("%s: %s = %q, want %q", kind, parameter, values[parameter], want)
		}
	}
}

func TestDatabaseFiles(t *testing.T) {
	for _, d := range testDatabases(t) {
		s := &Settings{DB: d, Postmaster: "admin@example.test"}
		files, err := renderAll(s, defaultLayout(), "/etc/postfix", overrides{})
		if err != nil {
			t.Fatal(err)
		}
		// Written out here, not taken from files(), so that a lost lookup shows.
		want := []string{fileMain, fileMaster}
		for _, l := range []string{"domains", "sender-domains", "mailboxes", "aliases", "sender-owners"} {
			name := d.Type + "-" + l + ".cf"
			want = append(want, name)
			if !strings.Contains(files[name], "\nquery = SELECT") {
				t.Errorf("%s: no query", name)
			}
			// MySQL joins names with a collation that ignores case and accents.
			if d.Type == typeMySQL {
				for _, branch := range strings.Split(files[name], " UNION ") {
					for _, join := range regexp.MustCompile(`(\w+)\.name = (\w+)\.domain`).FindAllStringSubmatch(branch, -1) {
						if !strings.Contains(branch, "CAST("+join[1]+".name AS BINARY) = CAST("+join[2]+".domain AS BINARY)") {
							t.Errorf("%s: the join %s is not exact", name, join[0])
						}
					}
				}
			}
			if d.Type == typeMySQL && strings.Count(files[name], "CAST('%") != strings.Count(files[name], "= '%") {
				t.Errorf("%s: a comparison is not exact", name)
			}
		}
		if d.Type == typeMySQL {
			want = append(want, mysqlClientFile)
		}
		var got []string
		for name := range files {
			got = append(got, name)
		}
		slices.Sort(got)
		slices.Sort(want)
		if !slices.Equal(got, want) {
			t.Errorf("rendered %v, want %v", got, want)
		}
		checkTables(t, files[fileMain], d.Type)
	}
	// With a made-up type a type name left in the template cannot pass.
	s := &Settings{DB: Database{Type: "made"}, Postmaster: "admin@example.test"}
	text, err := expand(fileMain, newRenderData(s, defaultLayout(), "/etc/postfix"))
	if err != nil {
		t.Fatal(err)
	}
	checkTables(t, text, "made")
}

func TestPasswordFile(t *testing.T) {
	d := Database{Type: typeMySQL}
	l := testLayout(t)
	file := d.secretFile(l)
	for content, code := range map[string]int{
		"pa ss#\"$%{w\n": ExitOK, "plain": ExitOK, "": ExitSecretUnusable, "\n": ExitSecretUnusable,
		"MARK1\nMARK2\n": ExitSecretUnusable, "MARK3\r\n": ExitSecretUnusable, " MARK4\n": ExitSecretUnusable,
	} {
		write(t, file, []byte(content), 0o600)
		got := d
		err := got.readPassword(l)
		requireCode(t, err, code)
		if code == ExitOK && got.Password != strings.TrimSuffix(content, "\n") {
			t.Errorf("password %q", got.Password)
		}
		if err != nil && content != "" && strings.TrimSpace(content) != "" && strings.Contains(err.Error(), strings.TrimSpace(content)) {
			t.Errorf("the message shows the content: %v", err)
		}
	}
	write(t, file, []byte("x\n"), 0o644)
	requireCode(t, d.readPassword(l), ExitSecretUnusable)
	if err := os.Remove(file); err != nil {
		t.Fatal(err)
	}
	requireCode(t, d.readPassword(l), ExitSecretUnusable)
	other := Database{Type: typeSQLite}
	requireCode(t, other.readPassword(l), ExitOK)
	if other.secretFile(l) != "" {
		t.Error("SQLite has no password file")
	}
}

func TestPasswordTarget(t *testing.T) {
	const target = "/etc/postfix"
	mysql := Database{Type: typeMySQL}
	for _, disk := range []string{target, target + "/" + preflight, target + "/" + baselineDir} {
		tmpfs := func(dir string) bool { return dir != disk }
		requireCode(t, checkPasswordTarget(mysql, target, tmpfs), ExitRuntimeLayout)
		requireCode(t, checkPasswordTarget(Database{Type: typePostgreSQL}, target, tmpfs), ExitOK)
	}
	requireCode(t, checkPasswordTarget(mysql, target, func(string) bool { return true }), ExitOK)
	if !onTmpfs("/dev/shm") || !onTmpfs("/dev/shm/does/not/exist") || onTmpfs("/proc") {
		t.Error("onTmpfs misjudges /dev/shm or /proc")
	}
}

func mysqlSystem(t *testing.T, uri string) (system, func() string) {
	t.Helper()
	env := baseEnv()
	env[envDBURI] = uri
	sys, _, out := testSystem(t, env)
	write(t, sys.layout.secretsDir+"/mysql-password", []byte("MARKERpassword\n"), 0o600)
	return sys, out.String
}

func TestMySQLPasswordIsRenderedAndNotPrinted(t *testing.T) {
	sys, out := mysqlSystem(t, "mysql://u@/mail?socket=/run/m.sock")
	code, _ := run(sys, []string{modeCheck})
	text := out()
	t.Log(text)
	if code != ExitOK || strings.Contains(text, "MARKERpassword") || !strings.Contains(text, "password = "+overrideValueRedacted) {
		t.Fatalf("code %d, or the password is shown", code)
	}
	rendered, err := os.ReadFile(sys.layout.configDir + "/check/mysql-domains.cf")
	if err != nil || !strings.Contains(string(rendered), "password = MARKERpassword\n") {
		t.Fatalf("the lookup file has no password: %v", err)
	}
}

func TestMySQLRefusals(t *testing.T) {
	sys, out := mysqlSystem(t, "mysql://u@db/mail?ssl-ca=/no/such/ca")
	if code, _ := run(sys, []string{modeCheck}); code != ExitSecretUnusable {
		t.Fatalf("missing CA file: code %d %s", code, out())
	}
	for _, mode := range []string{modeStart, modeCheck} {
		sys, out := mysqlSystem(t, "mysql://u@/mail?socket=/run/m.sock")
		sys.onTmpfs = func(string) bool { return false }
		code, _ := run(sys, []string{mode})
		if entries, _ := os.ReadDir(sys.layout.configDir); code != ExitRuntimeLayout || len(entries) != 0 {
			t.Fatalf("%s: code %d, %d files written: %s", mode, code, len(entries), out())
		}
	}
}

// sqliteHeader is the start of a database file with the given journal version.
func sqliteHeader(version byte) []byte {
	header := make([]byte, sqliteWALOffset+1)
	copy(header, sqliteMagic)
	header[sqliteWALOffset] = version
	return header
}

func TestCheckSQLite(t *testing.T) {
	uid, gid := os.Getuid(), os.Getgid()
	file := t.TempDir() + "/mail.db"
	check := func(code int, note string) {
		t.Helper()
		got, err := checkSQLite(file, uid, gid)
		requireCode(t, err, code)
		if (note == "") != (got == "") || !strings.Contains(got, note) {
			t.Errorf("warning %q, want %q", got, note)
		}
	}
	check(ExitSecretUnusable, "")
	write(t, file, []byte("just a text file, long enough"), 0o640)
	check(ExitSecretUnusable, "")
	write(t, file, []byte("short"), 0o640)
	check(ExitSecretUnusable, "")
	write(t, file, sqliteHeader(1), 0o640)
	check(ExitOK, "not in WAL mode")
	write(t, file, sqliteHeader(sqliteWAL), 0o640)
	check(ExitOK, "-shm is not there")
	write(t, file+sqliteShmSuffix, nil, 0o640)
	check(ExitOK, "")
	write(t, file+sqliteShmSuffix, nil, 0o000)
	check(ExitOK, "-shm is not readable")
	write(t, file, sqliteHeader(sqliteWAL), 0o000)
	check(ExitSecretUnusable, "")
}

func TestSQLiteStartNeedsNoPassword(t *testing.T) {
	env := baseEnv()
	sys, _, out := testSystem(t, env)
	file := sys.layout.secretsDir + "/mail.db"
	env[envDBURI] = "sqlite://" + file
	if err := os.Remove(sys.layout.secretsDir + "/pgpass"); err != nil {
		t.Fatal(err)
	}
	if code, _ := run(sys, []string{modeCheck}); code != ExitSecretUnusable {
		t.Fatalf("missing database: code %d %s", code, out.String())
	}
	write(t, file, sqliteHeader(1), 0o600)
	out.Reset()
	code, _ := run(sys, []string{modeCheck})
	t.Log(out.String())
	if code != ExitOK || !strings.Contains(out.String(), warningPrefix+file+" is not in WAL mode") {
		t.Fatalf("code %d", code)
	}
}
