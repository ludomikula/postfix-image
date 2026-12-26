package main

import (
	"crypto/x509"
	"encoding/pem"
	"errors"
	"net"
	"net/netip"
	"os"
	"strings"
	"syscall"
	"testing"
	"time"
)

func TestDirectoryChecks(t *testing.T) {
	l := testLayout(t)
	s := &Settings{ServiceSocket: true, SubmissionSocket: true, StatsSocket: true}
	requireCode(t, checkLayout(s, l), ExitOK)
	requireCode(t, checkDir(l.queueDir, l.postfixUID+1, anyID, 0, 0), ExitRuntimeLayout)
	requireCode(t, checkDir(l.queueDir+"/none", anyID, anyID, 0, 0), ExitRuntimeLayout)

	broken := []struct {
		name   string
		damage func(l layout)
	}{
		{"queue directory missing", func(l layout) { os.Remove(l.queueDir + "/active") }},
		{"data directory open to others", func(l layout) { os.Chmod(l.dataDir, 0o755) }},
		{"socket directory open to others", func(l layout) { os.Chmod(l.queueDir+"/public/clients", 0o755) }},
		{"private queue writable by all", func(l layout) { os.Chmod(l.queueDir+"/private", 0o777) }},
		{"maildrop readable by all", func(l layout) { os.Chmod(l.queueDir+"/maildrop", 0o734) }},
		{"queue root writable by group", func(l layout) { os.Chmod(l.queueDir, 0o775) }},
		{"socket directory the group cannot enter", func(l layout) { os.Chmod(l.queueDir+"/public/clients", 0o700) }},
		{"statistics directory open to others", func(l layout) { os.Chmod(l.queueDir+"/public/stats", 0o755) }},
		{"lock directory writable by all", func(l layout) { os.Chmod(l.queueDir+"/pid/unix.clients", 0o777) }},
		{"queue its owner cannot write", func(l layout) { os.Chmod(l.queueDir+"/incoming", 0o500) }},
		{"queue root closed to the daemons", func(l layout) { os.Chmod(l.queueDir, 0o754) }},
		{"lock directory missing", func(l layout) { os.Remove(l.queueDir + "/pid/unix.submission") }},
	}
	for _, c := range broken {
		t.Run(c.name, func(t *testing.T) {
			l := testLayout(t)
			c.damage(l)
			requireCode(t, checkLayout(s, l), ExitRuntimeLayout)
		})
	}
	info, _ := os.Stat(l.queueDir)
	if uid, gid := ownerOf(info); uid != os.Getuid() || gid < 0 {
		t.Fatalf("owner %d:%d", uid, gid)
	}
	if d := defaultLayout(); d.postfixUID != 10025 || d.clientsGID != 10030 || d.submissionGID != 10031 || d.statsGID != 10032 {
		t.Fatal("fixed ids changed")
	}
}

func TestCheckSecret(t *testing.T) {
	l := testLayout(t)
	p := l.secretsDir + "/pgpass"
	requireCode(t, checkSecret(p, l.postfixUID, l.postfixGID), ExitOK)
	requireCode(t, checkSecret(p, l.postfixUID+1, l.postfixGID), ExitSecretUnusable)
	requireCode(t, checkSecret(p+"x", l.postfixUID, l.postfixGID), ExitSecretUnusable)
	for _, mode := range []os.FileMode{0o644, 0o000, 0o200, 0o500, 0o700, 0o640} {
		os.Chmod(p, mode)
		requireCode(t, checkSecret(p, l.postfixUID, l.postfixGID), ExitSecretUnusable)
	}
}

func TestSecretBelowAClosedDirectory(t *testing.T) {
	l := testLayout(t)
	p := l.secretsDir + "/pgpass"
	os.Chmod(p, 0o400)
	requireCode(t, checkSecret(p, l.postfixUID, l.postfixGID), ExitOK)
	os.Chmod(l.secretsDir, 0o600)
	defer os.Chmod(l.secretsDir, 0o700)
	requireCode(t, checkPath(p, l.postfixUID, l.postfixGID), ExitSecretUnusable)
	// Another user and group pass only with the bit for everyone.
	requireCode(t, checkPath(p, l.postfixUID+1, l.postfixGID+1), ExitSecretUnusable)
}

func TestCertificates(t *testing.T) {
	now := time.Now()
	good := goodCert(t)
	requireCode(t, checkPairs(good, true, testHost, now), ExitOK)
	// Certificate before the key, as in a separate cert file read first.
	keyBlock, rest := pem.Decode(good)
	certFirst := append(append([]byte{}, rest...), pem.EncodeToMemory(keyBlock)...)
	requireCode(t, checkPairs(certFirst, false, testHost, now), ExitOK)
	requireCode(t, checkPairs(certFirst, true, testHost, now), ExitSecretUnusable)
	requireCode(t, checkPairs(good, true, "other.example.test", now), ExitSecretUnusable)
	requireCode(t, checkPairs(testCert(t, testHost, now.Add(-2*time.Hour), now.Add(-time.Hour)), true, testHost, now), ExitSecretUnusable)
	requireCode(t, checkPairs(testCert(t, testHost, now.Add(time.Hour), now.Add(2*time.Hour)), true, testHost, now), ExitSecretUnusable)
	requireCode(t, checkPairs([]byte("junk"), true, testHost, now), ExitSecretUnusable)
	requireCode(t, checkPairs(rest, true, testHost, now), ExitSecretUnusable)
	_, otherCert := pem.Decode(goodCert(t))
	mismatch := append(pem.EncodeToMemory(keyBlock), otherCert...)
	requireCode(t, checkPairs(mismatch, true, testHost, now), ExitSecretUnusable)

	certBlock, _ := pem.Decode(rest)
	leaf, err := x509.ParseCertificate(certBlock.Bytes)
	if err != nil {
		t.Fatal(err)
	}
	requireCode(t, checkLeaf(leaf, testHost, now), ExitOK)
	requireCode(t, checkLeaf(leaf, testHost, now.Add(48*time.Hour)), ExitSecretUnusable)

	l := testLayout(t)
	chain := l.secretsDir + "/tls/chain.pem"
	requireCode(t, checkCertFiles([]string{chain}, false, l, testHost, now), ExitOK)
	requireCode(t, checkCertFiles([]string{chain + "x"}, false, l, testHost, now), ExitSecretUnusable)
	outside := t.TempDir() + "/c.pem"
	write(t, outside, good, 0o600)
	requireCode(t, checkCertFiles([]string{outside}, false, l, testHost, now), ExitOK)
	// A readable private key is refused wherever it lies; a certificate alone is not a secret.
	os.Chmod(outside, 0o644)
	requireCode(t, checkCertFiles([]string{outside}, false, l, testHost, now), ExitSecretUnusable)
	keyOnly, certOnly := pem.Decode(good)
	public, private := t.TempDir()+"/cert.pem", t.TempDir()+"/key.pem"
	write(t, public, certOnly, 0o644)
	write(t, private, pem.EncodeToMemory(keyOnly), 0o600)
	requireCode(t, checkCertFiles([]string{private, public}, false, l, testHost, now), ExitOK)
	os.Chmod(outside, 0o600)
	requireCode(t, checkCertFiles([]string{outside + "x"}, false, l, testHost, now), ExitSecretUnusable)
	os.Chmod(chain, 0o640)
	requireCode(t, checkCertFiles([]string{chain}, false, l, testHost, now), ExitSecretUnusable)
}

func TestCheckClients(t *testing.T) {
	local := []netip.Prefix{netip.MustParsePrefix("127.0.0.1/8"), netip.MustParsePrefix("10.5.0.2/24")}
	s := func(addr string, clients ...string) *Settings {
		out := &Settings{}
		if addr != "" {
			out.ServiceAddr = netip.MustParseAddr(addr)
		}
		for _, c := range clients {
			out.ServiceClients = append(out.ServiceClients, netip.MustParseAddr(c))
		}
		return out
	}
	requireCode(t, checkClients(s(""), local), ExitOK)
	requireCode(t, checkClients(s("10.5.0.2", "10.5.0.20"), local), ExitOK)
	requireCode(t, checkClients(s("10.5.0.3", "10.5.0.20"), local), ExitRuntimeLayout)
	requireCode(t, checkClients(s("10.5.0.2", "10.5.0.2"), local), ExitUnsafeClient)
	requireCode(t, checkClients(s("10.5.0.2", "10.6.0.20"), local), ExitUnsafeClient)
	got, err := localPrefixes()
	requireCode(t, err, ExitOK)
	if len(got) == 0 {
		t.Fatal("no interface found, not even loopback")
	}
	t.Logf("interfaces: %v", got)
}

func TestListeners(t *testing.T) {
	for name, want := range map[string]string{
		"25": "|25", "smtp": "|25", "submission": "|587", "10.0.0.1:2525": "10.0.0.1|2525", "[::1]:smtps": "::1|465",
	} {
		h, p, ok := splitListener(name)
		if !ok || h+"|"+p != want {
			t.Errorf("splitListener(%q) = %q %q %v", name, h, p, ok)
		}
	}
	if _, _, ok := splitListener("nosuchservice"); ok {
		t.Fatal("unknown names must be refused")
	}
	var tried []string
	ok := func(network, address string) (net.Listener, error) {
		tried = append(tried, network+" "+address)
		return nopListener{}, nil
	}
	services := []service{{name: "25", typ: "inet"}, {name: "10.0.0.1:2525", typ: "inet"}, {name: "x", typ: "unix"}}
	requireCode(t, checkBind(services, []string{"ipv4", "ipv6"}, nil, ok), ExitOK)
	if len(tried) != 3 {
		t.Fatalf("%v", tried)
	}
	tried = nil
	requireCode(t, checkBind(services[:1], []string{"all"}, nil, ok), ExitOK)
	if len(tried) != 2 {
		t.Fatalf("%v", tried)
	}
	busy := func(string, string) (net.Listener, error) { return nil, errors.New("address in use") }
	requireCode(t, checkBind(services, []string{"ipv4"}, nil, busy), ExitRuntimeLayout)
	requireCode(t, checkBind([]service{{name: "nosuch", typ: "inet"}}, []string{"ipv4"}, nil, ok), ExitRuntimeLayout)
	// Two listeners on one port collide with real sockets.
	free, err := net.Listen("tcp4", "127.0.0.1:0")
	if err != nil {
		t.Fatal(err)
	}
	_, port, _ := net.SplitHostPort(free.Addr().String())
	free.Close()
	twice := []service{{name: port, typ: "inet"}, {name: "127.0.0.1:" + port, typ: "inet"}}
	requireCode(t, checkBind(twice[:1], []string{"ipv4"}, nil, net.Listen), ExitOK)
	requireCode(t, checkBind(twice, []string{"ipv4"}, nil, net.Listen), ExitRuntimeLayout)
}

func TestPrivateResolvers(t *testing.T) {
	embedded := "nameserver 127.0.0.11\n"
	cases := []struct {
		name, conf string
		code       int
	}{
		{"private upstream", embedded + "# ExtServers: [10.9.9.9]\n", ExitOK},
		{"direct private", "nameserver 192.168.1.1\n", ExitOK},
		{"public among private", embedded + "# ExtServers: [10.9.9.9 1.1.1.1]\n", ExitRuntimeLayout},
		{"documentation range", embedded + "# ExtServers: [203.0.113.5]\n", ExitRuntimeLayout},
		{"host resolver", embedded + "# ExtServers: [host(127.0.0.53)]\n", ExitRuntimeLayout},
		{"no comment", embedded, ExitRuntimeLayout},
		{"empty comment", embedded + "# ExtServers: []\n", ExitRuntimeLayout},
		{"nothing", "search x\n", ExitRuntimeLayout},
		{"public behind a tab", "nameserver 10.0.0.1\nnameserver\t8.8.8.8\n", ExitRuntimeLayout},
	}
	for _, c := range cases {
		t.Run(c.name, func(t *testing.T) { requireCode(t, privateResolvers(c.conf), c.code) })
	}
}

func TestCertificatePathThatIsAPipeDoesNotBlock(t *testing.T) {
	l := testLayout(t)
	pipe := l.secretsDir + "/pipe.pem"
	if err := syscall.Mkfifo(pipe, 0o600); err != nil {
		t.Fatal(err)
	}
	done := make(chan error, 1)
	go func() { done <- checkCertFiles([]string{pipe}, false, l, testHost, time.Now()) }()
	select {
	case err := <-done:
		requireCode(t, err, ExitSecretUnusable)
	case <-time.After(5 * time.Second):
		t.Fatal("reading a named pipe blocked")
	}
}

func TestReadableBy(t *testing.T) {
	p := t.TempDir() + "/f"
	write(t, p, []byte("x"), 0o600)
	uid, gid := os.Getuid(), os.Getgid()
	for _, c := range []struct {
		mode     os.FileMode
		uid, gid int
		want     bool
	}{
		{0o400, uid, gid, true}, {0o000, uid, gid, false}, {0o044, uid, gid, false},
		{0o040, uid + 1, gid, true}, {0o004, uid + 1, gid, false},
		{0o004, uid + 1, gid + 1, true}, {0o640, uid + 1, gid + 1, false},
	} {
		os.Chmod(p, c.mode)
		info, err := os.Stat(p)
		if err != nil {
			t.Fatal(err)
		}
		if got := readableBy(info, c.uid, c.gid); got != c.want {
			t.Errorf("mode %04o as %d:%d: %v, want %v", c.mode, c.uid, c.gid, got, c.want)
		}
	}
}

func TestUnqualifiedListenersFollowInterfaces(t *testing.T) {
	for _, c := range []struct {
		protocols, interfaces []string
		want                  string
	}{
		{[]string{"ipv4"}, nil, "tcp4 0.0.0.0:25"},
		{[]string{"all"}, []string{"all"}, "tcp4 0.0.0.0:25,tcp6 [::]:25"},
		{[]string{"ipv4", "ipv6"}, []string{"loopback-only"}, "tcp4 127.0.0.1:25,tcp6 [::1]:25"},
		{[]string{"ipv4"}, []string{"10.0.0.1", "[::1]", "mx.example.test"}, "tcp4 10.0.0.1:25,tcp mx.example.test:25"},
	} {
		var got []string
		for _, try := range unqualified("25", c.protocols, c.interfaces) {
			got = append(got, try[0]+" "+try[1])
		}
		if strings.Join(got, ",") != c.want {
			t.Errorf("%v %v: %v, want %s", c.protocols, c.interfaces, got, c.want)
		}
	}
}

func TestTrustedListenerStaysPrivate(t *testing.T) {
	load := func(addr string) error {
		env := map[string]string{envServiceAddr: addr, envServiceClients: "10.0.0.9", envServiceNetwork: "n"}
		return loadServiceGroup(&Settings{}, func(k string) string { return env[k] })
	}
	requireCode(t, load("10.0.0.2"), ExitOK)
	for _, public := range []string{"8.8.8.8", "0.0.0.0", "127.0.0.1", "203.0.113.5"} {
		requireCode(t, load(public), ExitInvalidValue)
	}
	// A second address of this container is Postfix itself too.
	s := &Settings{ServiceAddr: netip.MustParseAddr("10.0.0.2"), ServiceClients: []netip.Addr{netip.MustParseAddr("10.0.0.3")}, ServiceNetwork: "n"}
	local := []netip.Prefix{netip.MustParsePrefix("10.0.0.2/24"), netip.MustParsePrefix("10.0.0.3/24")}
	requireCode(t, checkClients(s, local), ExitUnsafeClient)
	requireCode(t, checkClients(s, local[:1]), ExitOK)
}
