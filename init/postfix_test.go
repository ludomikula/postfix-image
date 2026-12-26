package main

import (
	"errors"
	"slices"
	"strings"
	"testing"
	"time"
)

func TestMasterFields(t *testing.T) {
	got := fields("x unix n - n - - smtpd -o { a = b, c } -o d=e")
	if len(got) != 12 || got[9] != "{ a = b, c }" || ungroup(got[9]) != "a = b, c" || ungroup("d=e") != "d=e" {
		t.Fatalf("%q", got)
	}
	list, err := parseServices("25 inet n - n - 1 postscreen\n587 inet n - n - - smtpd -o { x = 1 2 }\n\n")
	requireCode(t, err, ExitOK)
	if len(list) != 2 || list[1].args[1] != "x = 1 2" || list[0].id() != "25/inet" {
		t.Fatalf("%+v", list)
	}
	_, err = parseServices("25 inet\n")
	requireCode(t, err, ExitPostfixRejected)

	addServiceParams(list, "587/inet/x = 1 2\nnoise\nx = 1\n")
	e := effective{services: list, main: map[string]string{"x": "main", "y": "a=b"}}
	if e.get(list[1], "x") != "1 2" || e.get(list[0], "x") != "main" {
		t.Fatalf("%+v", list)
	}
	sock := []service{{name: "clients/smtp.sock", typ: "unix", params: map[string]string{}}}
	addServiceParams(sock, "clients/smtp.sock/unix/mynetworks = 127.0.0.1\n")
	if sock[0].params["mynetworks"] != "127.0.0.1" {
		t.Fatal("a service name with a slash")
	}
	if m := parseAssignments("a = >=TLSv1.2\nb =\nnoise\n"); m["a"] != ">=TLSv1.2" || m["b"] != "" || len(m) != 2 {
		t.Fatalf("%v", m)
	}
}

func TestMasterFlags(t *testing.T) {
	for limit, want := range map[string]string{"1": "-l", "0": "-z", "-": "", "100": ""} {
		if got := strings.Join(masterFlags(limit), " "); got != want {
			t.Errorf("masterFlags(%s) = %q, want %q", limit, got, want)
		}
	}
}

func TestRedactor(t *testing.T) {
	o := overrides{
		main:   []entry{{key: "smtp_sasl_password_maps", text: "smtp_sasl_password_maps = inline:{ { relay = user:s3cretMARK } }"}},
		master: []entry{{key: "x unix", text: "x unix - - n - - smtpd\n  -o { smtpd_banner = hiddenBANNER value }"}},
	}
	r := newRedactor(o)
	for _, leak := range []string{"s3cretMARK", "hiddenBANNER"} {
		if got := r.clean("fatal: bad " + leak + " here"); strings.Contains(got, leak) {
			t.Errorf("leaked: %s", got)
		}
	}
	if got := r.clean("smtp_sasl_password_maps is bad"); got != "smtp_sasl_password_maps is bad" {
		t.Fatalf("parameter names must stay readable: %s", got)
	}
	// A value that reads like an overridden parameter name is still a value.
	named := newRedactor(overrides{main: []entry{
		{key: "smtpd_tls_chain_files", text: "smtpd_tls_chain_files = smtpd_timeout"},
		{key: "smtpd_timeout", text: "smtpd_timeout = 30s"},
	}})
	if got := named.clean("cannot read smtpd_timeout"); strings.Contains(got, "smtpd_timeout") {
		t.Errorf("leaked: %s", got)
	}
}

func TestPostconfRun(t *testing.T) {
	l := layout{postconf: "postconf"}
	reply := func(stderr string, err error) runner {
		return func(string, string, ...string) (string, string, error) { return "out", stderr, err }
	}
	out, notes, err := postconfRun(reply("", nil), l, nil, "/d", "-n")
	requireCode(t, err, ExitOK)
	if out != "out" || len(notes) != 0 {
		t.Fatal(out, notes)
	}
	_, _, err = postconfRun(reply("postconf: warning: /etc/postfix/main.cf: unused parameter: smtpd_tmeout=hiddenvalue\n", nil), l, nil, "/d", "-n")
	requireCode(t, err, ExitPostfixRejected)
	if !strings.Contains(err.Error(), "smtpd_tmeout") || strings.Contains(err.Error(), "hiddenvalue") {
		t.Fatal(err)
	}
	_, _, err = postconfRun(reply("postconf: fatal: bad line\n", nil), l, nil, "/d")
	requireCode(t, err, ExitPostfixRejected)
	_, _, err = postconfRun(reply("", errors.New("exit 1")), l, nil, "/d")
	requireCode(t, err, ExitPostfixRejected)
	_, notes, err = postconfRun(reply("postconf: warning: something\n", nil), l, nil, "/d")
	requireCode(t, err, ExitOK)
	if len(notes) != 1 {
		t.Fatal(notes)
	}
}

func TestReadEffectiveFailures(t *testing.T) {
	l := layout{postconf: "postconf"}
	for _, failing := range []string{"-n", "-M", "-Px", "-x", "bad master"} {
		run := func(_, _ string, args ...string) (string, string, error) {
			if args[2] == failing {
				return "", "", errors.New("exit 1")
			}
			if failing == "bad master" && args[2] == "-M" {
				return "short line", "", nil
			}
			return "", "", nil
		}
		_, _, err := readEffective(run, l, nil, "/d", []string{"a"})
		requireCode(t, err, ExitPostfixRejected)
	}
}

func TestProgramsAndTrialRun(t *testing.T) {
	l := testLayout(t)
	svc := []service{{name: "587", typ: "inet", command: "smtpd", args: []string{"-o", "x=1"}}}
	requireCode(t, checkPrograms(svc, l.daemonDir), ExitOK)
	for _, missing := range []string{"local", "../smtpd", "."} {
		requireCode(t, checkPrograms([]service{{command: missing}}, l.daemonDir), ExitPostfixRejected)
	}
	f := &fakePostfix{}
	requireCode(t, trialRun(f.run, l, nil, "/d", svc), ExitOK)
	if !slices.Contains(f.calls, "smtpd -n 587 -o x=1 -V") {
		t.Fatal(f.calls)
	}
	f = &fakePostfix{daemonOutput: map[string]string{"smtpd": "smtpd: fatal: bad numerical configuration: smtpd_timeout = abc"}}
	err := trialRun(f.run, l, redactor{"abc"}, "/d", svc)
	requireCode(t, err, ExitPostfixRejected)
	if strings.Contains(err.Error(), "abc") {
		t.Fatal("an override value was repeated")
	}
	f = &fakePostfix{daemonOutput: map[string]string{"smtpd": ""}}
	requireCode(t, trialRun(f.run, l, nil, "/d", svc), ExitPostfixRejected)

	f = &fakePostfix{}
	requireCode(t, masterCheck(f.run, l, nil, "/d"), ExitOK)
	f.masterError = errors.New("exit 1")
	requireCode(t, masterCheck(f.run, l, nil, "/d"), ExitPostfixRejected)

	files, err := preflightFiles(map[string]string{fileMain: "queue_directory = /var/spool/postfix\na = 1\n"}, "/tmp/q")
	requireCode(t, err, ExitOK)
	if files[fileMain] != "a = 1\nqueue_directory = /tmp/q\n" {
		t.Fatalf("%q", files[fileMain])
	}
	_, err = preflightFiles(map[string]string{fileMain: "broken"}, "/q")
	requireCode(t, err, ExitPostfixRejected)
}

func TestTrialRunIsParallelAndOrdered(t *testing.T) {
	var services []service
	for _, name := range []string{"a", "b", "c", "d", "e", "f", "g", "h"} {
		services = append(services, service{name: name, typ: "unix", command: "smtpd"})
	}
	const each = 200 * time.Millisecond
	run := func(_, _ string, args ...string) (string, string, error) {
		time.Sleep(each)
		if name := args[1]; name == "c" || name == "f" {
			return "", "fatal: broken", nil
		}
		return "", "fatal: " + trialMarker, nil
	}
	start := time.Now()
	err := trialRun(run, layout{}, nil, "/d", services)
	requireCode(t, err, ExitPostfixRejected)
	if !strings.Contains(err.Error(), "service c/unix") {
		t.Fatalf("the first failing service must be named: %v", err)
	}
	if spent := time.Since(start); spent > 4*each {
		t.Fatalf("services ran one after another: %v", spent)
	}
	requireCode(t, trialService(run, layout{}, nil, "/d", services[0]), ExitOK)
}

func TestExecRunner(t *testing.T) {
	out, _, err := execRunner("/some/dir", "/usr/bin/env")
	if err != nil {
		t.Fatal(err)
	}
	if !strings.Contains(out, "MAIL_CONFIG=/some/dir") || !strings.Contains(out, childPath) || strings.Contains(out, "HOME=") {
		t.Fatalf("the child environment must be minimal:\n%s", out)
	}
}

func TestTrialRunRefusesAnythingElse(t *testing.T) {
	svc := service{name: "a", typ: "unix", command: "smtpd"}
	for name, c := range map[string]struct {
		output string
		err    error
		want   int
	}{
		"marker only":  {"fatal: " + trialMarker + "\n\n", errors.New("exit 1"), ExitOK},
		"another line": {"something odd\nfatal: " + trialMarker, errors.New("exit 1"), ExitPostfixRejected},
		"hang":         {"fatal: " + trialMarker, errCommandHung, ExitPostfixRejected},
		"silence":      {"", nil, ExitPostfixRejected},
	} {
		run := func(_, _ string, _ ...string) (string, string, error) { return "", c.output, c.err }
		t.Run(name, func(t *testing.T) { requireCode(t, trialService(run, layout{}, nil, "/d", svc), c.want) })
	}
}

func TestRedactsBareOverrideArguments(t *testing.T) {
	r := newRedactor(overrides{master: []entry{{key: "x unix", text: "x unix - - n - - pipe\n  flags=R user=nobody argv=/opt/bin BAREsecret"}}})
	if got := r.clean("bad BAREsecret"); strings.Contains(got, "BAREsecret") {
		t.Fatal(got)
	}
}

func TestTrialRunsStartWithALongLogName(t *testing.T) {
	long := logTagVariable + "=" + logTagPlaceholder
	for args, want := range map[string]bool{trialFlag: true, "-t": false} {
		// The shell takes the last word as an argument of its script and ignores it.
		out, _, err := execRunner("/d", "/bin/sh", "-c", "/usr/bin/env", "sh", args)
		if err != nil || strings.Contains(out, long) != want {
			t.Errorf("%s: long log name %v, want %v (%v)", args, strings.Contains(out, long), want, err)
		}
	}
}

func TestTrialRunHidesThePlaceholderName(t *testing.T) {
	run := func(_, _ string, _ ...string) (string, string, error) {
		return "", logTagPlaceholder + "/postscreen: fatal: bad numerical configuration", nil
	}
	err := trialService(run, layout{}, nil, "/d", service{name: "25", typ: "inet", command: "postscreen"})
	requireCode(t, err, ExitPostfixRejected)
	if !strings.Contains(err.Error(), logTagShown+"/postscreen: fatal: bad numerical") || strings.Contains(err.Error(), "--") {
		t.Fatalf("the message must be readable: %.200s", err.Error())
	}
}

func TestPlaceholderInsideAValueStaysRedacted(t *testing.T) {
	secret := "s3cretMARK" + logTagPlaceholder + "tailMARK"
	run := func(_, _ string, _ ...string) (string, string, error) {
		return "", logTagPlaceholder + "/smtpd: fatal: bad value " + secret, nil
	}
	err := trialService(run, layout{}, redactor{secret}, "/d", service{name: "25", typ: "inet", command: "smtpd"})
	requireCode(t, err, ExitPostfixRejected)
	got := err.Error()
	if strings.Contains(got, "s3cretMARK") || strings.Contains(got, "tailMARK") {
		t.Fatal("an override value was repeated")
	}
	if !strings.Contains(got, logTagShown+"/smtpd: fatal: bad value "+overrideValueRedacted) {
		t.Fatalf("unexpected message: %.200s", got)
	}
}
