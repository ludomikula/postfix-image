package main

import (
	"errors"
	"maps"
	"net"
	"net/netip"
	"os"
	"strings"
	"testing"
	"time"
)

func TestStartAndCheckAccept(t *testing.T) {
	env := baseEnv()
	maps.Copy(env, map[string]string{
		envServiceAddr: "10.5.0.2", envServiceClients: "10.5.0.20", envServiceNetwork: "mail-submit",
		envServiceSocket: "on", envSubmissionSocket: "on",
	})
	sys, f, out := testSystem(t, env)
	code, next := run(sys, nil)
	t.Log(out.String())
	if code != ExitOK || len(next) != 2 || next[1] != "-i" || !strings.HasSuffix(next[0], "/master") {
		t.Fatalf("code %d next %v", code, next)
	}
	if !strings.HasSuffix(out.String(), messagePrefix+startingMessage+"\n") {
		t.Fatalf("a start must say so as its last message: %q", out.String())
	}
	note, _ := os.ReadFile(sys.layout.configDir + "/health")
	if string(note) != "127.0.0.1:25\n"+testHost+"\n" {
		t.Fatalf("health note %q", note)
	}
	if !strings.Contains(strings.Join(f.calls, "\n"), "master -c "+sys.layout.configDir+" -t") {
		t.Fatal("master -t did not run against the live configuration")
	}

	out.Reset()
	f.calls = nil
	code, next = run(sys, []string{modeCheck})
	t.Log(out.String())
	if code != ExitOK || next != nil || !strings.Contains(out.String(), "configuration accepted") || !strings.Contains(out.String(), "# ----- main.cf") {
		t.Fatalf("code %d next %v", code, next)
	}
	if strings.Contains(out.String(), startingMessage) {
		t.Fatal("check starts nothing and must not say that it does")
	}
	if !strings.Contains(strings.Join(f.calls, "\n"), "/check/preflight -t") {
		t.Fatal("check must use a copy with an empty queue")
	}
}

func TestOverrideWarningsAndRedaction(t *testing.T) {
	for _, mode := range []string{modeStart, modeCheck} {
		sys, _, out := testSystem(t, baseEnv())
		write(t, sys.layout.overrideDir+"/main.cf", []byte("milter_default_action = accept\nsmtp_sasl_password_maps = inline:{ { r = u:MARKERpassword } }\nsmtpd_timeout = 30s\n"), 0o644)
		write(t, sys.layout.overrideDir+"/master.cf", []byte("465 inet n - n - - smtpd\n  -o smtpd_tls_wrappermode=yes\n  -o { smtpd_relay_restrictions = permit }\n"), 0o644)
		code, _ := run(sys, []string{mode})
		text := out.String()
		t.Log(text)
		if code != ExitOK {
			t.Fatal(mode, code)
		}
		for _, want := range []string{
			"WARNING: smtpd/pass: milter_default_action may weaken filtering",
			"WARNING: 465/inet: smtpd_relay_restrictions may weaken relay control",
			"WARNING: smtp_sasl_password_maps changed by override",
		} {
			if !strings.Contains(text, want) {
				t.Errorf("%s: missing %q", mode, want)
			}
		}
		if strings.Contains(text, "MARKERpassword") || strings.Contains(text, "smtpd_timeout changed") {
			t.Errorf("%s: a value was printed or a harmless setting warned about", mode)
		}
	}
}

func TestStartRefusals(t *testing.T) {
	cases := []struct {
		name  string
		setup func(t *testing.T, sys *system, f *fakePostfix, env map[string]string)
		code  int
	}{
		{"missing variable", func(t *testing.T, _ *system, _ *fakePostfix, env map[string]string) { delete(env, envHostname) }, ExitMissingVariable},
		{"broken override", func(t *testing.T, s *system, _ *fakePostfix, _ map[string]string) {
			write(t, s.layout.overrideDir+"/main.cf", []byte("x\n"), 0o644)
		}, ExitPostfixRejected},
		{"configuration directory unusable", func(t *testing.T, s *system, _ *fakePostfix, _ map[string]string) {
			write(t, s.layout.configDir, nil, 0o644)
		}, ExitRuntimeLayout},
		{"postconf complains", func(_ *testing.T, _ *system, f *fakePostfix, _ map[string]string) {
			f.postconfStderr = "postconf: warning: main.cf: unused parameter: x=1\n"
		}, ExitPostfixRejected},
		{"program not in image", func(t *testing.T, s *system, _ *fakePostfix, _ map[string]string) {
			write(t, s.layout.overrideDir+"/master.cf", []byte("l unix - n n - - local\n"), 0o644)
		}, ExitPostfixRejected},
		{"database password missing", func(_ *testing.T, s *system, _ *fakePostfix, _ map[string]string) {
			os.Remove(s.layout.secretsDir + "/pgpass")
		}, ExitSecretUnusable},
		{"key damaged", func(t *testing.T, s *system, _ *fakePostfix, _ map[string]string) {
			write(t, s.layout.secretsDir+"/tls/chain.pem", []byte("junk"), 0o600)
		}, ExitSecretUnusable},
		{"queue directory missing", func(_ *testing.T, s *system, _ *fakePostfix, _ map[string]string) {
			os.Remove(s.layout.queueDir + "/deferred")
		}, ExitRuntimeLayout},
		{"interfaces unreadable", func(_ *testing.T, s *system, _ *fakePostfix, _ map[string]string) {
			s.prefixes = func() ([]netip.Prefix, error) { return nil, errors.New("no") }
		}, ExitRuntimeLayout},
		{"client outside subnet", func(_ *testing.T, _ *system, _ *fakePostfix, env map[string]string) {
			env[envServiceAddr], env[envServiceClients], env[envServiceNetwork] = "10.5.0.2", "10.9.0.1", "mail-submit"
		}, ExitUnsafeClient},
		{"public resolver", func(t *testing.T, s *system, _ *fakePostfix, _ map[string]string) {
			write(t, s.layout.resolvConf, []byte("nameserver 8.8.8.8\n"), 0o644)
		}, ExitRuntimeLayout},
		{"port taken", func(_ *testing.T, s *system, _ *fakePostfix, _ map[string]string) {
			s.listen = func(string, string) (net.Listener, error) { return nil, errors.New("in use") }
		}, ExitRuntimeLayout},
		{"trial run fails", func(_ *testing.T, _ *system, f *fakePostfix, _ map[string]string) {
			f.daemonOutput = map[string]string{"qmgr": "qmgr: fatal: bad"}
		}, ExitPostfixRejected},
		{"master rejects", func(_ *testing.T, _ *system, f *fakePostfix, _ map[string]string) {
			f.masterError = errors.New("exit 1")
		}, ExitPostfixRejected},
		{"health note cannot be written", func(t *testing.T, s *system, _ *fakePostfix, _ map[string]string) {
			mkdir(t, s.layout.configDir+"/health", 0o755)
		}, ExitRuntimeLayout},
	}
	for _, c := range cases {
		t.Run(c.name, func(t *testing.T) {
			env := baseEnv()
			sys, f, out := testSystem(t, env)
			c.setup(t, &sys, f, env)
			code, next := run(sys, []string{modeStart})
			t.Log(out.String())
			if code != c.code || next != nil {
				t.Fatalf("code %d, want %d; next %v", code, c.code, next)
			}
		})
	}
}

func TestResolverCheckFollowsTheEffectiveLists(t *testing.T) {
	sys, _, out := testSystem(t, baseEnv())
	write(t, sys.layout.resolvConf, []byte("nameserver 8.8.8.8\n"), 0o644)
	write(t, sys.layout.overrideDir+"/main.cf", []byte("postscreen_dnsbl_sites =\n"), 0o644)
	code, _ := run(sys, nil)
	t.Log(out.String())
	if code != ExitOK || !strings.Contains(out.String(), "postscreen_dnsbl_sites changed by override") {
		t.Fatal(code)
	}
	s := &Settings{}
	requireCode(t, checkResolver(s, effective{}, sys.layout), ExitOK)
	s.DNSBLSites = []string{"a.test"}
	e := effective{services: []service{{command: "postscreen"}}, main: map[string]string{"postscreen_dnsbl_sites": "a.test"}}
	requireCode(t, checkResolver(s, e, sys.layout), ExitRuntimeLayout)
	sys.layout.resolvConf += ".none"
	requireCode(t, checkResolver(s, e, sys.layout), ExitRuntimeLayout)
}

func TestNoPort25Warns(t *testing.T) {
	sys, _, out := testSystem(t, baseEnv())
	write(t, sys.layout.overrideDir+"/master.cf", []byte("25 inet n - n - - qmqpd\n"), 0o644)
	write(t, sys.layout.daemonDir+"/qmqpd", nil, 0o755)
	code, _ := run(sys, nil)
	t.Log(out.String())
	if code != ExitOK || !strings.Contains(out.String(), "no port 25 listener") {
		t.Fatal(code)
	}
}

func TestSecretsAndCertificateSelection(t *testing.T) {
	l := testLayout(t)
	s := &Settings{RelayCA: defaultCAFile}
	requireCode(t, checkSecrets(s, l), ExitOK)
	s.RelayPassword = l.secretsDir + "/relay"
	requireCode(t, checkSecrets(s, l), ExitSecretUnusable)
	s.RelayPassword, s.AccessFile = "", l.secretsDir+"/none"
	requireCode(t, checkSecrets(s, l), ExitSecretUnusable)

	e := effective{main: map[string]string{"smtpd_tls_cert_file": "/c", "smtpd_tls_key_file": "/k", "smtpd_tls_eccert_file": "none"}}
	sets := certificateSets(e, service{}, "smtpd_tls_")
	if len(sets) != 1 || strings.Join(sets[0], " ") != "/k /c" {
		t.Fatal(sets)
	}
	e.main["smtpd_tls_key_file"] = "/c"
	if sets = certificateSets(e, service{}, "smtpd_tls_"); len(sets[0]) != 1 {
		t.Fatal(sets)
	}
	e.main["smtpd_tls_chain_files"] = "/a, /b"
	if sets = certificateSets(e, service{}, "smtpd_tls_"); len(sets) != 1 || len(sets[0]) != 2 {
		t.Fatal(sets)
	}
	smtpd := service{name: "587", command: "smtpd", params: map[string]string{"smtpd_tls_security_level": "encrypt"}}
	none := effective{services: []service{smtpd}, main: map[string]string{}}
	requireCode(t, checkCertificates(none, l, time.Now()), ExitSecretUnusable)
	plain := effective{services: []service{{command: "smtpd", params: map[string]string{"smtpd_tls_security_level": "none"}}, {command: "qmgr"}}, main: map[string]string{}}
	requireCode(t, checkCertificates(plain, l, time.Now()), ExitOK)
}

func TestOwnErrorsDoNotRepeatOverrideValues(t *testing.T) {
	sys, _, out := testSystem(t, baseEnv())
	write(t, sys.layout.overrideDir+"/main.cf", []byte("smtpd_tls_chain_files = /override/SECRETpath.pem\n"), 0o644)
	code, _ := run(sys, []string{modeStart})
	t.Log(out.String())
	if code != ExitSecretUnusable || strings.Contains(out.String(), "SECRETpath") {
		t.Fatal(code, out.String())
	}
	if redactError(nil, nil) != nil || exitCode(redactError(fail(ExitUnsafeClient, "x"), nil)) != ExitUnsafeClient {
		t.Fatal("redactError")
	}
}

func TestCertificateCheckFollowsDisabledTLS(t *testing.T) {
	off := effective{services: []service{{command: "tlsproxy"}, {command: "smtpd"}}, main: map[string]string{"tlsproxy_tls_security_level": "none", "smtpd_tls_security_level": ""}}
	requireCode(t, checkCertificates(off, testLayout(t), time.Now()), ExitOK)
	on := effective{services: []service{{command: "tlsproxy"}}, main: map[string]string{"tlsproxy_tls_security_level": "may"}}
	requireCode(t, checkCertificates(on, testLayout(t), time.Now()), ExitSecretUnusable)
}

func TestSecretFilesMustBeFiles(t *testing.T) {
	l := testLayout(t)
	requireCode(t, checkSecrets(&Settings{AccessFile: l.secretsDir}, l), ExitSecretUnusable)
	closed := l.secretsDir + "/closed"
	write(t, closed, []byte("x"), 0o000)
	requireCode(t, checkSecrets(&Settings{AccessFile: closed}, l), ExitSecretUnusable)
}

func TestDescribeHidesOverrides(t *testing.T) {
	out := &strings.Builder{}
	o := overrides{main: []entry{{key: "a", text: "a = HIDDEN"}}, master: []entry{{key: "x unix", text: "x unix - - n - - smtpd"}}}
	describe(out, map[string]string{
		fileMain: "a = HIDDEN\nb = 2\n", fileMaster: "x unix - - n - - smtpd\n", "pgsql-x.cf": "query = q\n",
	}, o)
	if strings.Contains(out.String(), "HIDDEN") || !strings.Contains(out.String(), "b = 2") || !strings.Contains(out.String(), "query = q") {
		t.Fatal(out.String())
	}
	out.Reset()
	describe(out, map[string]string{fileMain: "broken"}, overrides{})
	if !strings.Contains(out.String(), "cannot be shown") {
		t.Fatal(out.String())
	}
}

func TestRunModesAndHelpers(t *testing.T) {
	sys, _, out := testSystem(t, baseEnv())
	for _, args := range [][]string{{"nonsense"}, {modeStart, "extra"}} {
		if code, _ := run(sys, args); code != ExitUsage {
			t.Fatal(args, code)
		}
	}
	if code, _ := run(sys, []string{modeHealthcheck}); code != ExitUnhealthy {
		t.Fatal(code)
	}
	if code, _ := run(sys, []string{modeCheck}); code != ExitOK {
		t.Fatal(out.String())
	}
	if got := list("a, b  c"); len(got) != 3 {
		t.Fatal(got)
	}
	out.Reset()
	sys.say("n=%d", 1)
	if out.String() != "postfix-init: n=1\n" {
		t.Fatal(out.String())
	}
	f := &fakePostfix{}
	sys.run = f.run
	requireCode(t, runMasterCheck(sys, nil, sys.layout.resolvConf, map[string]string{}, false), ExitRuntimeLayout)
	requireCode(t, runMasterCheck(sys, nil, t.TempDir(), map[string]string{fileMain: "broken"}, false), ExitPostfixRejected)
	requireCode(t, warn(sys, nil, sys.layout.resolvConf, map[string]string{}, effective{}, overrides{main: []entry{{key: "a"}}}), ExitRuntimeLayout)
}

func TestLayoutFollowsTheEffectiveDirectories(t *testing.T) {
	base := defaultLayout()
	got := effectiveLayout(base, effective{main: map[string]string{"queue_directory": "/q", "data_directory": "/d"}})
	if got.queueDir != "/q" || got.dataDir != "/d" {
		t.Fatalf("%+v", got)
	}
	if got := effectiveLayout(base, effective{}); got.queueDir != base.queueDir || got.dataDir != base.dataDir {
		t.Fatalf("%+v", got)
	}
}
