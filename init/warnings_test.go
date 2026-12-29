package main

import (
	"maps"
	"slices"
	"strings"
	"testing"
)

func TestParameterClasses(t *testing.T) {
	if !harmless("smtpd_timeout") || !harmless("smtpd_banner") || harmless("transport_maps") {
		t.Fatal("harmless list")
	}
	if !isProtective("mynetworks") || isProtective("smtpd_timeout") {
		t.Fatal("protective list")
	}
	if !slices.Contains(wantedParameters(), "smtpd_tls_chain_files") || !slices.Contains(wantedParameters(), "disable_vrfy_command") {
		t.Fatal("wanted parameters")
	}
	if len(protectiveFor(service{command: "smtp"})) != len(clientProtective) || protectiveFor(service{command: "qmgr"}) != nil ||
		len(protectiveFor(service{command: "tlsproxy"})) != 2 {
		t.Fatal("protective sets")
	}
}

func TestStricter(t *testing.T) {
	cases := []struct {
		name, base, value string
		want              bool
	}{
		{"smtpd_tls_protocols", ">=TLSv1.2", ">=TLSv1.3", true},
		{"smtpd_tls_protocols", ">=TLSv1.2", ">=TLSv1", false},
		{"smtpd_tls_security_level", "may", "encrypt", true},
		{"smtpd_tls_security_level", "encrypt", "may", false},
		{"smtp_tls_security_level", "may", "verify", true},
		{"smtp_tls_security_level", "verify", "encrypt", false},
		{"smtp_tls_security_level", "dane", "dane-only", true},
		{"smtp_tls_security_level", "dane", "may", false},
		{"smtp_tls_security_level", "dane", "secure", false},
		{"smtp_tls_security_level", "dane", "encrypt", false},
		{"smtp_dns_support_level", "", "dnssec", true},
		{"smtp_dns_support_level", "dnssec", "enabled", false},
		{"smtp_dns_support_level", "dnssec", "", false},
		{"milter_default_action", "tempfail", "reject", true},
		{"milter_default_action", "tempfail", "accept", false},
		{"disable_vrfy_command", "yes", "no", false},
		{"smtpd_sasl_auth_enable", "yes", "no", true},
		{"mynetworks", "10.0.0.1", "", true},
		{"mynetworks", "", "0.0.0.0/0", false},
		{"smtpd_relay_restrictions", "a", "b", false},
	}
	for _, c := range cases {
		if stricter(c.name, c.base, c.value) != c.want {
			t.Errorf("stricter(%s, %s, %s) = %v", c.name, c.base, c.value, !c.want)
		}
	}
}

func TestWarnings(t *testing.T) {
	smtpd := func(name, typ string, params map[string]string) service {
		return service{name: name, typ: typ, command: "smtpd", params: params}
	}
	main := map[string]string{"mynetworks": "", "milter_default_action": "tempfail"}
	base := effective{services: []service{smtpd("smtpd", "pass", nil), smtpd("587", "inet", nil)}, main: main}
	if w := protectionWarnings(base, base); len(w) != 0 {
		t.Fatalf("no change, no warning: %v", w)
	}
	got := effective{
		services: []service{
			smtpd("smtpd", "pass", map[string]string{"mynetworks": "0.0.0.0/0"}),
			smtpd("2526", "inet", map[string]string{"milter_default_action": "accept"}),
			{name: "x", typ: "unix", command: "pipe"},
		},
		main: main,
	}
	w := protectionWarnings(base, got)
	t.Log(strings.Join(w, "\n"))
	for _, want := range []string{
		"smtpd/pass: mynetworks may weaken relay control", "2526/inet: added service", "x/unix: added service",
		"2526/inet: milter_default_action may weaken filtering", "587/inet: service removed",
	} {
		if !slices.ContainsFunc(w, func(s string) bool { return strings.HasPrefix(s, want) }) {
			t.Errorf("missing warning %q", want)
		}
	}
	changed := effective{services: []service{{name: "smtpd", typ: "pass", command: "smtp"}}, main: main}
	if w := protectionWarnings(base, changed); !strings.Contains(w[0], "program changed") {
		t.Fatal(w)
	}
	o := overrides{
		main:   []entry{{key: "transport_maps"}, {key: "smtpd_timeout"}, {key: "mynetworks"}},
		master: []entry{{key: "x unix", text: "x unix - - n - - smtpd\n  -o content_filter=y\n  -o smtpd_timeout=1\n -v"}},
	}
	u := uncheckedWarnings(o)
	want := []string{"content_filter changed by override, effect not checked", "transport_maps changed by override, effect not checked"}
	if !slices.Equal(u, want) {
		t.Fatalf("%v", u)
	}
}

// The warnings about DANE need the two parameters in the list that is read back.
func TestWarningsWithDANE(t *testing.T) {
	smtp := service{name: "smtp", typ: "unix", command: "smtp"}
	base := effective{services: []service{smtp}, main: map[string]string{"smtp_tls_security_level": "dane", "smtp_dns_support_level": "dnssec"}}
	for name, value := range map[string]string{"smtp_dns_support_level": "enabled", "smtp_tls_security_level": "secure"} {
		if !slices.Contains(wantedParameters(), name) {
			t.Fatalf("%s is not read back", name)
		}
		got := effective{services: []service{smtp}, main: maps.Clone(base.main)}
		got.main[name] = value
		w := protectionWarnings(base, got)
		t.Logf("%s = %s: %v", name, value, w)
		if len(w) != 1 || !strings.Contains(w[0], name+" may weaken TLS") {
			t.Errorf("%s = %s: %v", name, value, w)
		}
	}
}
