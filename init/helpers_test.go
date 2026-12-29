package main

import (
	"bytes"
	"crypto/ecdsa"
	"crypto/elliptic"
	"crypto/rand"
	"crypto/tls"
	"crypto/x509"
	"crypto/x509/pkix"
	"encoding/pem"
	"errors"
	"math/big"
	"net"
	"net/netip"
	"os"
	"path/filepath"
	"strings"
	"sync"
	"testing"
	"time"
)

const testHost = "mx.example.test"

// requireCode fails the test unless err carries the wanted exit code.
func requireCode(t *testing.T, err error, code int) {
	t.Helper()
	if got := exitCode(err); got != code {
		t.Fatalf("exit code %d, want %d (error: %v)", got, code, err)
	}
	if err != nil {
		t.Logf("refused as expected: %v", err)
	}
}

func baseEnv() map[string]string {
	return map[string]string{
		envHostname:     testHost,
		envPostmaster:   "admin@example.test",
		envDBURI:        "postgresql://postfix_ro@postgres:5432/mail",
		envLMTPTarget:   "inet:dovecot:3124",
		envMilterTarget: "inet:milter:9001",
		envSASLTarget:   "inet:dovecot:3659",
	}
}

func lookupIn(env map[string]string) LookupEnv {
	return func(name string) (string, bool) { v, ok := env[name]; return v, ok }
}

// testCert returns a PEM chain file (key first) for the given names and dates.
func testCert(t *testing.T, host string, from, to time.Time) []byte {
	t.Helper()
	key, err := ecdsa.GenerateKey(elliptic.P256(), rand.Reader)
	if err != nil {
		t.Fatal(err)
	}
	tmpl := &x509.Certificate{SerialNumber: big.NewInt(1), Subject: pkix.Name{CommonName: host}, DNSNames: []string{host}, NotBefore: from, NotAfter: to}
	der, err := x509.CreateCertificate(rand.Reader, tmpl, tmpl, &key.PublicKey, key)
	if err != nil {
		t.Fatal(err)
	}
	kb, err := x509.MarshalPKCS8PrivateKey(key)
	if err != nil {
		t.Fatal(err)
	}
	out := pem.EncodeToMemory(&pem.Block{Type: "PRIVATE KEY", Bytes: kb})
	return append(out, pem.EncodeToMemory(&pem.Block{Type: "CERTIFICATE", Bytes: der})...)
}

func goodCert(t *testing.T) []byte {
	return testCert(t, testHost, time.Now().Add(-time.Hour), time.Now().Add(time.Hour))
}

func write(t *testing.T, path string, data []byte, mode os.FileMode) {
	t.Helper()
	if err := os.MkdirAll(filepath.Dir(path), 0o755); err != nil {
		t.Fatal(err)
	}
	if err := os.WriteFile(path, data, mode); err != nil {
		t.Fatal(err)
	}
	if err := os.Chmod(path, mode); err != nil {
		t.Fatal(err)
	}
}

func mkdir(t *testing.T, path string, mode os.FileMode) {
	t.Helper()
	if err := os.MkdirAll(path, 0o755); err != nil {
		t.Fatal(err)
	}
	if err := os.Chmod(path, mode); err != nil {
		t.Fatal(err)
	}
}

// testLayout builds a complete directory tree owned by the test user.
func testLayout(t *testing.T) layout {
	t.Helper()
	root := t.TempDir()
	uid, gid := os.Getuid(), os.Getgid()
	l := layout{
		configDir: root + "/etc", overrideDir: root + "/override", secretsDir: root + "/secrets",
		queueDir: root + "/queue", dataDir: root + "/data", daemonDir: root + "/daemons",
		postconf: "postconf", resolvConf: root + "/resolv.conf",
		rootUID: uid, postfixUID: uid, postfixGID: gid, postdropGID: gid, clientsGID: gid, submissionGID: gid, statsGID: gid, unmappedID: anyID - 1,
	}
	mkdir(t, l.queueDir, 0o755)
	for _, d := range privateQueues {
		mkdir(t, l.queueDir+"/"+d, 0o700)
	}
	for d, mode := range map[string]os.FileMode{"public": 0o710, "maildrop": 0o730, "pid": 0o755} {
		mkdir(t, l.queueDir+"/"+d, mode)
	}
	mkdir(t, l.dataDir, 0o700)
	for _, d := range []string{"public/clients", "public/submission", "public/stats"} {
		mkdir(t, l.queueDir+"/"+d, 0o710)
	}
	for _, d := range []string{"pid/unix.clients", "pid/unix.submission", "pid/unix.stats"} {
		mkdir(t, l.queueDir+"/"+d, 0o755)
	}
	for _, d := range []string{"master", "smtpd", "postscreen", "tlsproxy", "dnsblog", "cleanup", "qmgr", "tlsmgr", "trivial-rewrite", "bounce", "proxymap", "smtp", "lmtp", "showq", "error", "anvil", "scache", "postlogd"} {
		write(t, l.daemonDir+"/"+d, nil, 0o755)
	}
	write(t, l.secretsDir+"/pgpass", []byte("*:*:mail:postfix_ro:pw\n"), 0o600)
	write(t, l.secretsDir+"/tls/chain.pem", goodCert(t), 0o600)
	write(t, l.resolvConf, []byte("nameserver 127.0.0.11\n# ExtServers: [10.1.1.1]\n"), 0o644)
	return l
}

// fakePostfix answers postconf from the rendered files and plays the daemons.
type fakePostfix struct {
	postconfStderr string
	daemonOutput   map[string]string // program -> output instead of the trial marker
	masterError    error
	calls          []string
	mu             sync.Mutex // daemons are tried side by side
}

func (f *fakePostfix) run(dir, path string, args ...string) (string, string, error) {
	f.mu.Lock()
	f.calls = append(f.calls, filepath.Base(path)+" "+strings.Join(args, " "))
	f.mu.Unlock()
	switch filepath.Base(path) {
	case "postconf":
		out, err := fakePostconf(args)
		return out, f.postconfStderr, err
	case "master":
		if f.masterError != nil {
			return "", "master: fatal: bad value", f.masterError
		}
		return "", "", nil
	}
	if out, ok := f.daemonOutput[filepath.Base(path)]; ok {
		return "", out, errors.New("exit 1")
	}
	return "", filepath.Base(path) + ": fatal: " + trialMarker, errors.New("exit 1")
}

func fakePostconf(args []string) (string, error) {
	dir, args := args[1], args[2:]
	mainText, err := os.ReadFile(dir + "/main.cf")
	if err != nil {
		return "", err
	}
	masterText, err := os.ReadFile(dir + "/master.cf")
	if err != nil {
		return "", err
	}
	mainEntries, err := parseMain(string(mainText))
	if err != nil {
		return "", err
	}
	values := map[string]string{}
	for _, e := range mainEntries {
		_, v, _ := strings.Cut(e.text, "=")
		values[e.key] = strings.TrimSpace(v)
	}
	for _, p := range []string{"chain_files", "cert_file", "key_file", "security_level"} {
		if _, ok := values["tlsproxy_tls_"+p]; !ok {
			values["tlsproxy_tls_"+p] = values["smtpd_tls_"+p]
		}
	}
	entries, err := parseMaster(string(masterText))
	if err != nil {
		return "", err
	}
	var b strings.Builder
	switch args[0] {
	case "-n":
	case "-M":
		for _, e := range entries {
			b.WriteString(strings.ReplaceAll(e.text, "\n", " ") + "\n")
		}
	case "-Px":
		for _, e := range entries {
			f := fields(strings.ReplaceAll(e.text, "\n", " "))
			for i := 8; i+1 < len(f); i++ {
				if f[i] == "-o" {
					k, v, _ := strings.Cut(ungroup(f[i+1]), "=")
					b.WriteString(f[0] + "/" + f[1] + "/" + strings.TrimSpace(k) + " = " + strings.TrimSpace(v) + "\n")
				}
			}
		}
	case "-x":
		for _, name := range args[1:] {
			b.WriteString(name + " = " + values[name] + "\n")
		}
	}
	return b.String(), nil
}

type nopListener struct{ net.Listener }

func (nopListener) Close() error { return nil }

func testSystem(t *testing.T, env map[string]string) (system, *fakePostfix, *bytes.Buffer) {
	t.Helper()
	l := testLayout(t)
	env[envTLSChain] = l.secretsDir + "/tls/chain.pem"
	f := &fakePostfix{}
	out := &bytes.Buffer{}
	return system{
		layout: l, lookup: lookupIn(env), run: f.run, out: out, now: time.Now,
		onTmpfs:  func(string) bool { return true },
		remapped: func() bool { return false },
		listen:   func(string, string) (net.Listener, error) { return nopListener{}, nil },
		prefixes: func() ([]netip.Prefix, error) { return []netip.Prefix{netip.MustParsePrefix("10.5.0.2/24")}, nil },
	}, f, out
}

// tlsServer answers like smtpd up to the TLS handshake. script holds the replies
// to the greeting, EHLO and STARTTLS.
func tlsServer(t *testing.T, chain []byte, maxVersion uint16, script []string) string {
	t.Helper()
	ln, err := net.Listen("tcp", "127.0.0.1:0")
	if err != nil {
		t.Fatal(err)
	}
	t.Cleanup(func() { ln.Close() })
	cert, err := tls.X509KeyPair(chain, chain)
	if err != nil {
		t.Fatal(err)
	}
	go func() {
		for {
			c, err := ln.Accept()
			if err != nil {
				return
			}
			go func() {
				defer c.Close()
				buf := make([]byte, 512)
				for i, reply := range script {
					if i > 0 {
						if _, err := c.Read(buf); err != nil {
							return
						}
					}
					c.Write([]byte(reply))
				}
				s := tls.Server(c, &tls.Config{Certificates: []tls.Certificate{cert}, MinVersion: tls.VersionTLS10, MaxVersion: maxVersion})
				if s.Handshake() == nil {
					s.Read(buf)
				}
			}()
		}
	}()
	return ln.Addr().String()
}
