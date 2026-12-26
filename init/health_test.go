package main

import (
	"bufio"
	"crypto/tls"
	"net"
	"strings"
	"testing"
	"time"
)

var goodScript = []string{"220 mx ESMTP\r\n", "250-mx\r\n250 STARTTLS\r\n", "220 ready\r\n"}

func TestHealthTarget(t *testing.T) {
	svc := func(name, command string, main ...string) effective {
		e := effective{services: []service{{name: name, typ: "inet", command: command}}, main: map[string]string{"inet_protocols": "ipv4", "myhostname": testHost}}
		for i := 0; i+1 < len(main); i += 2 {
			e.main[main[i]] = main[i+1]
		}
		return e
	}
	for _, c := range []struct {
		e    effective
		want string
	}{
		{svc("25", "postscreen"), "127.0.0.1:25"},
		{svc("10.0.0.1:25", "postscreen"), "10.0.0.1:25"},
		{svc("0.0.0.0:smtp", "postscreen"), "127.0.0.1:25"},
		{svc("25", "smtpd", "inet_protocols", "ipv6"), "[::1]:25"},
		{svc("[::]:25", "smtpd", "inet_protocols", "ipv4, ipv6"), "[::1]:25"},
		{svc("25", "postscreen", "inet_interfaces", "10.1.2.3"), "10.1.2.3:25"},
		{svc("25", "postscreen", "inet_interfaces", "all"), "127.0.0.1:25"},
		{svc("25", "postscreen", "inet_interfaces", "loopback-only"), "127.0.0.1:25"},
	} {
		if got, host, ok := healthTarget(c.e); !ok || got != c.want || host != testHost {
			t.Errorf("%+v: %s %s %v, want %s", c.e, got, host, ok, c.want)
		}
	}
	own := svc("25", "postscreen")
	own.services[0].params = map[string]string{"myhostname": "other.example.test"}
	if _, host, _ := healthTarget(own); host != "other.example.test" {
		t.Errorf("the service's own host name must be checked: %s", host)
	}
	// Behind postscreen the smtpd of type pass presents the certificate.
	behind := svc("25", "postscreen")
	behind.services = append(behind.services, service{name: "smtpd", typ: "pass", command: "smtpd", params: map[string]string{"myhostname": "pass.example.test"}})
	if _, host, _ := healthTarget(behind); host != "pass.example.test" {
		t.Errorf("the smtpd behind postscreen must be checked: %s", host)
	}
	for _, e := range []effective{svc("587", "smtpd"), svc("25", "qmgr"), svc("bad", "smtpd")} {
		if _, _, ok := healthTarget(e); ok {
			t.Errorf("%+v has no port 25 listener", e.services)
		}
	}
}

func TestExpectReply(t *testing.T) {
	read := func(s string) error { return expectReply(bufio.NewReader(strings.NewReader(s)), "220") }
	if err := read("220-a\r\n220 b\r\n"); err != nil {
		t.Fatal(err)
	}
	for _, bad := range []string{"", "421 no\r\n", "220\n", "220-a\r\n"} {
		if err := read(bad); err == nil {
			t.Errorf("%q accepted", bad)
		}
	}
}

func TestProbeAndHealthcheck(t *testing.T) {
	now := time.Now()
	expired := testCert(t, testHost, now.Add(-2*time.Hour), now.Add(-time.Hour))
	cases := []struct {
		name    string
		chain   []byte
		max     uint16
		script  []string
		healthy bool
	}{
		{"healthy", goodCert(t), 0, goodScript, true},
		{"expired certificate", expired, 0, goodScript, false},
		{"only TLS 1.1", goodCert(t), tls.VersionTLS11, goodScript, false},
		{"busy", goodCert(t), 0, []string{"421 4.3.2 no\r\n"}, false},
		{"TLS not available", goodCert(t), 0, []string{goodScript[0], goodScript[1], "454 4.7.0 TLS not available\r\n"}, false},
		{"silent close", goodCert(t), 0, nil, false},
	}
	for _, c := range cases {
		t.Run(c.name, func(t *testing.T) {
			addr := tlsServer(t, c.chain, c.max, c.script)
			conn, err := net.Dial("tcp", addr)
			if err != nil {
				t.Fatal(err)
			}
			defer conn.Close()
			conn.SetDeadline(time.Now().Add(2 * time.Second))
			err = probe(conn, testHost, now)
			t.Log(err)
			if (err == nil) != c.healthy {
				t.Fatalf("healthy=%v, want %v: %v", err == nil, c.healthy, err)
			}
		})
	}

	l := testLayout(t)
	mkdir(t, l.configDir, 0o755)
	requireCode(t, healthcheck(l), ExitUnhealthy)
	write(t, l.configDir+"/health", []byte("junk"), 0o644)
	requireCode(t, healthcheck(l), ExitUnhealthy)
	write(t, l.configDir+"/health", []byte("127.0.0.1:1\n"+testHost+"\n"), 0o644)
	requireCode(t, healthcheck(l), ExitUnhealthy)
	write(t, l.configDir+"/health", []byte(tlsServer(t, goodCert(t), 0, goodScript)+"\n"+testHost+"\n"), 0o644)
	requireCode(t, healthcheck(l), ExitOK)
	write(t, l.configDir+"/health", []byte(tlsServer(t, expired, 0, goodScript)+"\n"+testHost+"\n"), 0o644)
	requireCode(t, healthcheck(l), ExitUnhealthy)
}
