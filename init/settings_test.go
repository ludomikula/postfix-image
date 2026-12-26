package main

import (
	"errors"
	"maps"
	"slices"
	"strings"
	"testing"
)

func TestLoadSettings(t *testing.T) {
	cases := []struct {
		name string
		set  map[string]string
		code int
	}{
		{"defaults", nil, ExitOK},
		{"missing host name", map[string]string{envHostname: ""}, ExitMissingVariable},
		{"missing milter", map[string]string{envMilterTarget: ""}, ExitMissingVariable},
		{"short host name", map[string]string{envHostname: "mx"}, ExitInvalidValue},
		{"upper-case postmaster", map[string]string{envPostmaster: "Admin@example.test"}, ExitInvalidValue},
		{"dollar adds a setting", map[string]string{envHostname: "a.$x.test"}, ExitInvalidValue},
		{"line break adds a setting", map[string]string{envRateConn: "1\nmynetworks=0/0"}, ExitInvalidValue},
		{"submission without login server", map[string]string{envSASLTarget: ""}, ExitMissingVariable},
		{"socket submission only needs login server", map[string]string{envSubmission: "off", envSubmissionSocket: "on", envSASLTarget: ""}, ExitMissingVariable},
		{"no submission, no login server", map[string]string{envSubmission: "off", envSASLTarget: ""}, ExitOK},
		{"bad switch", map[string]string{envServiceSocket: "yes"}, ExitInvalidValue},
		{"bad target", map[string]string{envLMTPTarget: "dovecot:24"}, ExitInvalidValue},
		{"relative socket", map[string]string{envPolicyTarget: "unix:run/p.sock"}, ExitInvalidValue},
		{"unix targets", map[string]string{envLMTPTarget: "unix:/run/mail/lmtp/lmtp.sock"}, ExitOK},
		{"relay", map[string]string{envRelayhost: "[relay.example.test]:587", envRelayTLSLevel: "secure", envRelayPassword: "/run/secrets/relay"}, ExitOK},
		{"relay without port", map[string]string{envRelayhost: "relay.example.test"}, ExitInvalidValue},
		{"relay password without relay", map[string]string{envRelayPassword: "/run/secrets/relay"}, ExitMissingVariable},
		{"unsafe relay level", map[string]string{envRelayTLSLevel: "encrypt"}, ExitInvalidValue},
		{"relative file", map[string]string{envTLSChain: "chain.pem"}, ExitInvalidValue},
		{"bad blocklist", map[string]string{envDNSBLSites: "zen;rm"}, ExitInvalidValue},
		{"bad number", map[string]string{envSizeLimit: "25M"}, ExitInvalidValue},
		{"zero threshold", map[string]string{envDNSBLThreshold: "0"}, ExitInvalidValue},
		{"bad lifetime", map[string]string{envQueueLifetime: "0d"}, ExitInvalidValue},
		{"bad protocol", map[string]string{envInetProtocols: "ipv5"}, ExitInvalidValue},
		{"all plus ipv4", map[string]string{envInetProtocols: "all,ipv4"}, ExitInvalidValue},
		{"empty protocol list", map[string]string{envInetProtocols: " , "}, ExitInvalidValue},
		{"bad database URI", map[string]string{envDBURI: "mysql://x"}, ExitInvalidValue},
		{"partial service group", map[string]string{envServiceAddr: "10.5.0.2"}, ExitMissingVariable},
	}
	for _, c := range cases {
		t.Run(c.name, func(t *testing.T) {
			env := baseEnv()
			maps.Copy(env, c.set)
			s, err := loadSettings(lookupIn(env))
			requireCode(t, err, c.code)
			if err == nil && s.Hostname != testHost {
				t.Fatalf("host name %q", s.Hostname)
			}
		})
	}
}

func TestLoadSettingsDefaultsAndEmptyBlocklists(t *testing.T) {
	s, err := loadSettings(lookupIn(baseEnv()))
	requireCode(t, err, ExitOK)
	if len(s.DNSBLSites) != 2 || s.QueueLifetime != defaultQueueLifetime || !s.Submission || s.ServiceSocket || s.RelayTLSLevel != "verify" {
		t.Fatalf("unexpected defaults: %+v", s)
	}
	if s.ServiceListener() {
		t.Fatal("trusted listener must be off by default")
	}
	env := baseEnv()
	env[envDNSBLSites] = ""
	s, err = loadSettings(lookupIn(env))
	requireCode(t, err, ExitOK)
	if len(s.DNSBLSites) != 0 {
		t.Fatalf("an empty list must disable the blocklists: %v", s.DNSBLSites)
	}
	if !slices.Contains(allVariables(), envDNSBLSites) || len(allVariables()) != 29 {
		t.Fatalf("variable list: %d", len(allVariables()))
	}
}

func TestLoadServiceGroup(t *testing.T) {
	cases := []struct {
		name, addr, clients, network string
		code                         int
	}{
		{"off", "", "", "", ExitOK},
		{"good", "10.5.0.2", "10.5.0.20, 10.5.0.21 10.5.0.20", "mail-submit", ExitOK},
		{"range", "10.5.0.2", "10.5.0.0/24", "mail-submit", ExitInvalidValue},
		{"name as client", "10.5.0.2", "app", "mail-submit", ExitInvalidValue},
		{"unspecified address", "0.0.0.0", "10.5.0.20", "mail-submit", ExitInvalidValue},
		{"bad network", "10.5.0.2", "10.5.0.20", "Mail Submit", ExitInvalidValue},
		{"no client", "10.5.0.2", " , ", "mail-submit", ExitMissingVariable},
		{"one missing", "10.5.0.2", "10.5.0.20", "", ExitMissingVariable},
	}
	for _, c := range cases {
		t.Run(c.name, func(t *testing.T) {
			env := map[string]string{envServiceAddr: c.addr, envServiceClients: c.clients, envServiceNetwork: c.network}
			s := &Settings{}
			requireCode(t, loadServiceGroup(s, func(n string) string { return env[n] }), c.code)
			if c.name == "good" && len(s.ServiceClients) != 2 {
				t.Fatalf("duplicates must be removed: %v", s.ServiceClients)
			}
		})
	}
}

func TestDatabaseURI(t *testing.T) {
	got, err := databaseURI("postgresql://postfix_ro@/mail?host=/run/mail/pg")
	requireCode(t, err, ExitOK)
	want := "postgresql://postfix_ro@/mail?host=/run/mail/pg&passfile=/run/secrets/pgpass&connect_timeout=5"
	if got != want {
		t.Fatalf("got %s", got)
	}
	got, err = databaseURI("postgres://postfix_ro@db/mail?connect_timeout=9")
	requireCode(t, err, ExitOK)
	if !strings.HasSuffix(got, "connect_timeout=9&passfile=/run/secrets/pgpass") {
		t.Fatalf("got %s", got)
	}
	got, err = databaseURI("postgresql://postfix_ro@db/mail")
	requireCode(t, err, ExitOK)
	if !strings.Contains(got, "/mail?passfile=") {
		t.Fatalf("got %s", got)
	}
	for _, bad := range []string{
		"postgresql://postfix_ro:secretpw@db/mail", "postgresql://postfix_ro@db/mail?password=secretpw",
		"postgresql://postfix_ro@db/mail?PassFile=/tmp/x", "postgresql://db/mail", "postgresql://postfix_ro@db",
		"postgresql://postfix_ro@db/mail?a=%zz", "postgresql://postfix_ro@db/mail {x}", "http://u@db/mail", "://",
	} {
		_, err := databaseURI(bad)
		requireCode(t, err, ExitInvalidValue)
		if strings.Contains(err.Error(), "secretpw") {
			t.Fatalf("the message repeats the password: %v", err)
		}
	}
}

func TestValidTargetAndHostPort(t *testing.T) {
	for v, want := range map[string]bool{
		"inet:dovecot:24": true, "inet:[::1]:24": true, "inet:10.0.0.1:24": true, "unix:/run/a.sock": true,
		"unix:/run/../a": false, "unix:a.sock": false, "inet:dovecot": false, "inet:a b:24": false,
		"inet:host:0": false, "inet:host:70000": false, "tcp:host:1": false,
	} {
		if validTarget(v) != want {
			t.Errorf("validTarget(%q) = %v", v, !want)
		}
	}
	if !validRelayhost("[10.0.0.1]:25") || validRelayhost("host") || validHostPort("host:x") {
		t.Fatal("relay host validation")
	}
}

func TestErrors(t *testing.T) {
	err := fail(ExitUnsafeClient, "client %s", "x")
	if err.Error() != "client x" || exitCode(err) != ExitUnsafeClient {
		t.Fatalf("%v", err)
	}
	if exitCode(nil) != ExitOK || exitCode(errors.New("disk")) != ExitRuntimeLayout {
		t.Fatal("exit codes")
	}
}
