package main

import (
	"bufio"
	"crypto/tls"
	"fmt"
	"io"
	"net"
	"os"
	"slices"
	"strings"
	"time"
)

const (
	healthFile    = "health"
	healthTimeout = 12 * time.Second
	heloName      = "localhost"
)

// healthTarget picks the address of port 25 from the effective settings, and
// the host name that service serves its certificate for.
func healthTarget(e effective) (address, hostname string, ok bool) {
	protocols := list(e.main["inet_protocols"])
	ipv4 := slices.Contains(protocols, "ipv4") || slices.Contains(protocols, "all")
	for _, s := range e.services {
		if s.typ != serviceTypeInet || (s.command != "smtpd" && s.command != "postscreen") {
			continue
		}
		host, port, valid := splitListener(s.name)
		if !valid || port != "25" {
			continue
		}
		if host == "" {
			// A service without an address listens on inet_interfaces.
			if on := list(e.main["inet_interfaces"]); len(on) > 0 && on[0] != "all" && on[0] != "loopback-only" {
				host = strings.Trim(on[0], "[]")
			}
		}
		switch {
		case host == "::":
			host = "::1"
		case host == "0.0.0.0", host == "" && ipv4:
			host = "127.0.0.1"
		case host == "":
			host = "::1"
		}
		return net.JoinHostPort(host, port), e.get(e.speaker(s), "myhostname"), true
	}
	return "", "", false
}

// speaker is the service that answers EHLO and STARTTLS behind s. postscreen
// hands a client that passes on to the smtpd of type pass.
func (e effective) speaker(s service) service {
	if s.command == "postscreen" {
		for _, next := range e.services {
			if next.typ == "pass" && next.command == "smtpd" {
				return next
			}
		}
	}
	return s
}

// expectReply reads one SMTP reply, which may span lines, and requires its code.
func expectReply(r *bufio.Reader, code string) error {
	for {
		line, err := r.ReadString('\n')
		if err != nil {
			return fmt.Errorf("waiting for %s: %w", code, err)
		}
		if len(line) < 4 || !strings.HasPrefix(line, code) {
			return fmt.Errorf("expected %s, got %q", code, strings.TrimSpace(line))
		}
		if line[3] == ' ' {
			return nil
		}
	}
}

// probe greets the server, starts TLS and checks the served certificate.
func probe(conn net.Conn, host string, now time.Time) error {
	r := bufio.NewReader(conn)
	steps := []struct{ send, expect string }{{"", "220"}, {"EHLO " + heloName, "250"}, {"STARTTLS", "220"}}
	for _, s := range steps {
		if s.send != "" {
			if _, err := io.WriteString(conn, s.send+"\r\n"); err != nil {
				return err
			}
		}
		if err := expectReply(r, s.expect); err != nil {
			return err
		}
	}
	// The chain is not verified, because a private CA is allowed. Dates and name are.
	t := tls.Client(conn, &tls.Config{MinVersion: tls.VersionTLS12, ServerName: host, InsecureSkipVerify: true})
	if err := t.Handshake(); err != nil {
		return fmt.Errorf("TLS handshake: %w", err)
	}
	if err := checkLeaf(t.ConnectionState().PeerCertificates[0], host, now); err != nil {
		return err
	}
	_, err := io.WriteString(t, "QUIT\r\n")
	return err
}

// healthcheck reads the address noted at start and probes it.
func healthcheck(l layout) error {
	b, err := os.ReadFile(l.configDir + "/" + healthFile)
	if err != nil {
		return fail(ExitUnhealthy, "no port 25 listener was configured")
	}
	f := strings.Fields(string(b))
	if len(f) != 2 {
		return fail(ExitUnhealthy, "health file is damaged")
	}
	conn, err := net.DialTimeout("tcp", f[0], healthTimeout)
	if err != nil {
		return fail(ExitUnhealthy, "connect %s: %v", f[0], err)
	}
	defer conn.Close()
	if err := conn.SetDeadline(time.Now().Add(healthTimeout)); err != nil {
		return fail(ExitUnhealthy, "%v", err)
	}
	if err := probe(conn, f[1], time.Now()); err != nil {
		return fail(ExitUnhealthy, "%s: %v", f[0], err)
	}
	return nil
}
