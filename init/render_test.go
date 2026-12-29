package main

import (
	"maps"
	"net/netip"
	"os"
	"strings"
	"testing"
)

func TestLogicalEntriesAndParsers(t *testing.T) {
	got := logicalEntries("# c\na = 1\n  2\n\nb = 3\n")
	if len(got) != 2 || got[0].text != "a = 1\n  2" || got[1].line != 5 {
		t.Fatalf("%+v", got)
	}
	m, err := parseMain("a = 1\nb=2\na = 3\n")
	requireCode(t, err, ExitOK)
	if len(m) != 2 || m[1].text != "a = 3" {
		t.Fatalf("the last entry must win: %+v", m)
	}
	_, err = parseMain("secret-without-equals\n")
	requireCode(t, err, ExitPostfixRejected)
	if strings.Contains(err.Error(), "secret-without") {
		t.Fatal("the line must not be repeated")
	}
	_, err = parseMain("bad name = 1\n")
	requireCode(t, err, ExitPostfixRejected)
	ms, err := parseMaster("25 inet n - n - 1 postscreen\n  -o x=1\n")
	requireCode(t, err, ExitOK)
	if ms[0].key != "25 inet" {
		t.Fatalf("%q", ms[0].key)
	}
	_, err = parseMaster("25 inet n\n")
	requireCode(t, err, ExitPostfixRejected)
}

func TestMergeAndLastWins(t *testing.T) {
	def := []entry{{key: "a", text: "a = 1"}, {key: "b", text: "b = 1"}}
	out := merge(def, []entry{{key: "a", text: "a = 2"}, {key: "c", text: "c = 3"}})
	if out != "b = 1\na = 2\nc = 3\n" {
		t.Fatalf("%q", out)
	}
	if len(lastWins([]entry{{key: "a"}, {key: "a"}, {key: "b"}})) != 2 {
		t.Fatal("lastWins")
	}
}

func TestLoadOverrides(t *testing.T) {
	dir := t.TempDir()
	o, err := loadOverrides(dir)
	requireCode(t, err, ExitOK)
	if len(o.main)+len(o.master) != 0 {
		t.Fatal("no files means no overrides")
	}
	write(t, dir+"/main.cf", []byte("a = 1\n"), 0o644)
	write(t, dir+"/master.cf", []byte("x unix - - n - - smtpd\n"), 0o644)
	o, err = loadOverrides(dir)
	requireCode(t, err, ExitOK)
	if len(o.main) != 1 || o.main[0].key != "a" || len(o.master) != 1 {
		t.Fatalf("%+v", o)
	}
	write(t, dir+"/main.cf", []byte("nonsense\n"), 0o644)
	_, err = loadOverrides(dir)
	requireCode(t, err, ExitPostfixRejected)
	os.Remove(dir + "/main.cf")
	mkdir(t, dir+"/main.cf", 0o755)
	_, err = loadOverrides(dir)
	requireCode(t, err, ExitRuntimeLayout)
}

func TestRender(t *testing.T) {
	env := baseEnv()
	maps.Copy(env, map[string]string{
		envServiceAddr: "fd00::2", envServiceClients: "fd00::20 10.5.0.20", envServiceNetwork: "mail-submit",
		envServiceSocket: "on", envSubmissionSocket: "on", envPolicyTarget: "inet:policy:9002",
		envRelayhost: "[relay.example.test]:587", envRelayPassword: "/run/secrets/relay", envAccessFile: "/override/access",
	})
	s, err := loadSettings(lookupIn(env))
	requireCode(t, err, ExitOK)
	files, err := renderAll(s, defaultLayout(), "/etc/postfix", overrides{})
	requireCode(t, err, ExitOK)
	t.Logf("main.cf:\n%s\nmaster.cf:\n%s", files[fileMain], files[fileMaster])
	for file, wanted := range map[string][]string{
		fileMain: {
			"virtual_transport = lmtp:inet:dovecot:3124", "smtpd_sasl_type = dovecot", "smtpd_milters = inet:milter:9001",
			"milter_default_action = tempfail", "smtpd_forbid_bare_newline = reject", "smtpd_forbid_bare_newline_exclusions =\n",
			"smtp_tls_security_level = verify", "smtp_sasl_tls_verified_security_options = noanonymous",
			"check_policy_service inet:policy:9002", "cidr:/override/access", "maximal_queue_lifetime = 7d",
			"bounce_queue_lifetime = 7d", "virtual_alias_maps = inline:{ { postmaster = admin@example.test } }",
			"smtpd_tls_protocols = >=TLSv1.2", "lmtp_tls_protocols = >=TLSv1.2", "virtual_alias_domains =\n",
			`lmtp_delivery_status_filter = regexp:{ { /^5(\.4\.4 .*)/ 4$${1} } }`,
			"smtp_delivery_status_filter = $lmtp_delivery_status_filter",
			"\nenable_long_queue_ids = yes\n", "\nsmtpd_tls_loglevel = 1\n", "\nsmtp_tls_loglevel = 1\n", "\nlmtp_tls_loglevel = 1\n",
		},
		fileMaster: {
			"[fd00::2]:2525 inet", "{ mynetworks = [fd00::20], 10.5.0.20 }", ".mail-submit = permit_mynetworks",
			"clients/smtp.sock unix", "submission/smtp.sock unix", "line_length_limit=12288", "587 inet", "465 inet",
		},
		"pgsql-domains.cf": {"hosts = postgresql://postfix_ro@postgres:5432/mail?passfile=/run/secrets/pgpass&connect_timeout=5", "WHERE name = '%s'"},
	} {
		for _, w := range wanted {
			if !strings.Contains(files[file], w) {
				t.Errorf("%s misses %q", file, w)
			}
		}
	}
	plain, err := loadSettings(lookupIn(baseEnv()))
	requireCode(t, err, ExitOK)
	files, err = renderAll(plain, defaultLayout(), "/etc/postfix", overrides{
		main:   []entry{{key: "milter_default_action", text: "milter_default_action = accept"}},
		master: []entry{{key: "587 inet", text: "587 inet n - n - - smtpd"}},
	})
	requireCode(t, err, ExitOK)
	if strings.Count(files[fileMain], "milter_default_action") != 1 || strings.Count(files[fileMaster], "\n587 inet") != 1 {
		t.Fatal("an override must replace the default")
	}
	for _, absent := range []string{"2525", "clients/smtp.sock"} {
		if strings.Contains(files[fileMaster], absent) {
			t.Errorf("master.cf must not contain %q by default", absent)
		}
	}
	// Direct delivery to a domain that does not exist must still bounce.
	if strings.Contains(files[fileMain], "\nsmtp_delivery_status_filter") {
		t.Error("without a relay only LMTP keeps mail on a name error")
	}
	if !strings.Contains(files[fileMain], "smtp_tls_security_level = may") {
		t.Error("direct delivery uses opportunistic TLS")
	}
	if strings.Contains(files[fileMain], "smtp_dns_support_level") {
		t.Error("DNSSEC lookups are not asked for by default")
	}
	withDANE := baseEnv()
	withDANE[envDANE] = "on"
	dane, err := loadSettings(lookupIn(withDANE))
	requireCode(t, err, ExitOK)
	files, err = renderAll(dane, defaultLayout(), "/etc/postfix", overrides{})
	requireCode(t, err, ExitOK)
	for _, w := range []string{"\nsmtp_tls_security_level = dane\n", "\nsmtp_dns_support_level = dnssec\n"} {
		if !strings.Contains(files[fileMain], w) {
			t.Errorf("main.cf misses %q", w)
		}
	}
	if _, err := expand("missing", renderData{}); exitCode(err) != ExitRuntimeLayout {
		t.Fatal("a missing template must be reported")
	}
	if _, err := expand("main.cf", renderData{}); exitCode(err) != ExitRuntimeLayout {
		t.Fatal("a template that cannot be filled must be reported")
	}
}

func TestPostfixAddrAndWriteFiles(t *testing.T) {
	if postfixAddr(netip.MustParseAddr("::1")) != "[::1]" || postfixAddr(netip.MustParseAddr("10.0.0.1")) != "10.0.0.1" {
		t.Fatal("address form")
	}
	dir := t.TempDir() + "/a"
	requireCode(t, writeFiles(dir, map[string]string{"main.cf": "x = 1\n"}, os.Getgid()), ExitOK)
	if b, _ := os.ReadFile(dir + "/main.cf"); string(b) != "x = 1\n" {
		t.Fatalf("%q", b)
	}
	requireCode(t, writeFiles(dir+"/main.cf/b", nil, os.Getgid()), ExitRuntimeLayout)
	requireCode(t, writeFiles(dir, map[string]string{"no/such": ""}, os.Getgid()), ExitRuntimeLayout)
	// Nobody outside root and the group reads the configuration, also when the
	// file was there before.
	os.Chmod(dir+"/main.cf", 0o666)
	requireCode(t, writeFiles(dir, map[string]string{"main.cf": "x = 2\n"}, os.Getgid()), ExitOK)
	if info, err := os.Stat(dir + "/main.cf"); err != nil || info.Mode().Perm()&0o007 != 0 || info.Mode().Perm()&0o020 != 0 {
		t.Fatal(info.Mode(), err)
	}
	// A group this user is not in cannot be taken.
	if os.Geteuid() != 0 {
		requireCode(t, writeFiles(dir, nil, 54321), ExitRuntimeLayout)
	}
}

func TestMasterColumnsMayContinue(t *testing.T) {
	list, err := parseMaster("2599 inet n - n - -\n  smtpd\n  -o syslog_name=x\n")
	if err != nil || len(list) != 1 || list[0].key != "2599 inet" {
		t.Fatal(list, err)
	}
	_, err = parseMaster("2599 inet n - n\n  - -\n")
	requireCode(t, err, ExitPostfixRejected)
}

func TestStatsSocketIsOffByDefault(t *testing.T) {
	l := testLayout(t)
	for _, on := range []bool{false, true} {
		s := &Settings{StatsSocket: on, DB: Database{Type: typePostgreSQL}}
		files, err := renderAll(s, l, l.configDir, overrides{})
		if err != nil {
			t.Fatal(err)
		}
		if got := strings.Contains(files[fileMaster], statsSocketService+" unix n - n - - showq"); got != on {
			t.Errorf("setting %v: socket declared %v", on, got)
		}
	}
}
