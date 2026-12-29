package main

import (
	"bytes"
	"crypto/tls"
	"crypto/x509"
	"encoding/pem"
	"net"
	"net/netip"
	"os"
	"path/filepath"
	"slices"
	"strconv"
	"strings"
	"syscall"
	"time"
)

// layout is where things live and who must own them. Tests replace it.
type layout struct {
	configDir, overrideDir, secretsDir, queueDir, dataDir, daemonDir string
	postconf, resolvConf                                             string
	rootUID, postfixUID, postfixGID, postdropGID, clientsGID         int
	submissionGID, statsGID, unmappedID                              int
}

func defaultLayout() layout {
	return layout{
		configDir: "/etc/postfix", overrideDir: "/override", secretsDir: "/run/secrets",
		queueDir: "/var/spool/postfix", dataDir: "/var/lib/postfix", daemonDir: "/usr/libexec/postfix",
		postconf: "/usr/sbin/postconf", resolvConf: "/etc/resolv.conf",
		rootUID: 0, postfixUID: 10025, postfixGID: 10025, postdropGID: 10026, clientsGID: 10030, submissionGID: 10031, statsGID: 10032,
		// What the kernel shows for an id that the user namespace does not know.
		unmappedID: 65534,
	}
}

const (
	anyID           = -1
	otherPermBits   = 0o007
	dataDirMode     = 0o700
	socketDirMode   = 0o710
	embeddedDNS     = "127.0.0.11"
	extServersTag   = "# ExtServers:"
	pemKeySuffix    = "PRIVATE KEY"
	pemCertificate  = "CERTIFICATE"
	serviceTypeInet = "inet"
)

// Permission bits that a queue directory must not have, by the modes that
// prepare-host.sh sets: 0700 for the queues, 0710 public, 0730 maildrop, 0755 pid.
const (
	privateForbidden  = 0o077
	publicForbidden   = 0o067
	maildropForbidden = 0o047
	sharedForbidden   = 0o022
	groupTraverse     = 0o010
	ownerAll          = 0o700
	ownerRead         = 0o400
	secretMode        = 0o600
	ownerTraverse     = 0o100
	groupRead         = 0o040
	otherRead         = 0o004
	otherTraverse     = 0o001
)

var privateQueues = []string{"active", "bounce", "corrupt", "defer", "deferred", "hold", "incoming", "private", "saved", "trace"}

func ownerOf(info os.FileInfo) (uid, gid int) {
	if st, ok := info.Sys().(*syscall.Stat_t); ok {
		return int(st.Uid), int(st.Gid)
	}
	return anyID, anyID
}

// checkDir verifies a directory, its owner, that every required permission bit
// is set and that no forbidden one is.
func checkDir(path string, uid, gid int, required, forbidden os.FileMode) error {
	info, err := os.Stat(path)
	if err != nil || !info.IsDir() {
		return failAt(ExitRuntimeLayout, path, "directory %s is missing (run prepare-host.sh)", path)
	}
	u, g := ownerOf(info)
	if (uid != anyID && u != uid) || (gid != anyID && g != gid) {
		return failAt(ExitRuntimeLayout, path, "directory %s has owner %d:%d, expected %d:%d (-1 means any)", path, u, g, uid, gid)
	}
	if info.Mode().Perm()&forbidden != 0 {
		return fail(ExitRuntimeLayout, "directory %s has mode %04o, which gives too much access", path, info.Mode().Perm())
	}
	if info.Mode().Perm()&required != required {
		return fail(ExitRuntimeLayout, "directory %s has mode %04o, which gives too little access", path, info.Mode().Perm())
	}
	return nil
}

// checkLayout verifies the queue, data, lock and socket directories.
func checkLayout(s *Settings, l layout) error {
	type rule struct {
		name      string
		uid, gid  int
		required  os.FileMode
		forbidden os.FileMode
	}
	rules := []rule{
		// The daemons pass through the root without owning it.
		{".", l.rootUID, anyID, otherTraverse, sharedForbidden},
		{"public", l.postfixUID, l.postdropGID, ownerAll, publicForbidden},
		{"maildrop", l.postfixUID, l.postdropGID, ownerAll, maildropForbidden},
		{"pid", l.rootUID, anyID, 0, sharedForbidden},
	}
	for _, name := range privateQueues {
		rules = append(rules, rule{name, l.postfixUID, anyID, ownerAll, privateForbidden})
	}
	for _, r := range rules {
		if err := checkDir(filepath.Join(l.queueDir, r.name), r.uid, r.gid, r.required, r.forbidden); err != nil {
			return err
		}
	}
	if err := checkDir(l.dataDir, l.postfixUID, anyID, ownerAll, dataDirMode^0o777); err != nil {
		return err
	}
	sockets := []struct {
		on       bool
		dir, pid string
		gid      int
	}{
		{s.ServiceSocket, "public/clients", "pid/unix.clients", l.clientsGID},
		{s.StatsSocket, "public/stats", "pid/unix.stats", l.statsGID},
		{s.SubmissionSocket, "public/submission", "pid/unix.submission", l.submissionGID},
	}
	for _, so := range sockets {
		if !so.on {
			continue
		}
		// The directory is the access control: owner, the access group, nothing for others.
		dir := filepath.Join(l.queueDir, so.dir)
		if err := checkDir(dir, l.postfixUID, so.gid, ownerAll, (socketDirMode^0o777)&0o077); err != nil {
			return err
		}
		if info, err := os.Stat(dir); err != nil || info.Mode().Perm()&groupTraverse == 0 {
			return fail(ExitRuntimeLayout, "directory %s cannot be entered by its group, so no client could connect", dir)
		}
		if err := checkDir(filepath.Join(l.queueDir, so.pid), l.rootUID, anyID, 0, sharedForbidden); err != nil {
			return err
		}
	}
	return nil
}

// remapped says whether this container runs in a user namespace that knows only
// some of the host's ids: rootless Docker, or a Docker with userns-remap. uidMap is
// /proc/self/uid_map.
func remapped(uidMap string) bool {
	b, err := os.ReadFile(uidMap)
	return err == nil && !slices.Equal(strings.Fields(string(b)), []string{"0", "0", "4294967295"})
}

// unknownID says whether the owner or the group is the id that stands for the unmapped ones.
func unknownID(uid, gid, unmapped int) bool { return uid == unmapped || gid == unmapped }

// explainOwner adds a likely cause to an error about a path, if that path or a
// directory above it has an owner or group that the user namespace does not know.
// The kernel shows all such ids as one, which can also be a real id, and the owner
// need not be why the check failed. So this only adds to the message of a check that
// failed anyway, and says what it saw. It names neither a path that came from an
// override nor a directory above one: the redactor hides only the whole path.
func explainOwner(err error, unmapped int, hidden redactor) error {
	path := pathOf(err)
	if hidden.clean(path) != path {
		return err
	}
	for path != "" && !hidden.below(path) {
		if info, statErr := os.Stat(path); statErr == nil {
			if u, g := ownerOf(info); unknownID(u, g, unmapped) {
				return failAt(exitCode(err), path, "%v; note: %s has owner %d:%d, and in this container's user namespace %d usually stands for an id of the host that is not mapped, see \"Rootless Docker\" in the README", err, path, u, g, unmapped)
			}
		}
		if path == filepath.Dir(path) {
			break
		}
		path = filepath.Dir(path)
	}
	return err
}

// readableBy says whether a process with this user and group may read the file.
// It looks at the file only, not at the directories above it.
func readableBy(info os.FileInfo, uid, gid int) bool {
	u, g := ownerOf(info)
	bit := os.FileMode(otherRead)
	switch {
	case u == uid:
		bit = ownerRead
	case g == gid:
		bit = groupRead
	}
	return info.Mode().Perm()&bit != 0
}

// checkPath requires that the user can pass through every directory above path.
func checkPath(path string, uid, gid int) error {
	for dir := filepath.Dir(path); ; dir = filepath.Dir(dir) {
		info, err := os.Stat(dir)
		if err != nil {
			return failAt(ExitSecretUnusable, dir, "directory %s cannot be read", dir)
		}
		u, g := ownerOf(info)
		bit := os.FileMode(otherTraverse)
		switch {
		case u == uid:
			bit = ownerTraverse
		case g == gid:
			bit = groupTraverse
		}
		if info.Mode().Perm()&bit == 0 {
			return failAt(ExitSecretUnusable, dir, "directory %s cannot be entered by user %d, so %s cannot be read", dir, uid, filepath.Base(path))
		}
		if dir == filepath.Dir(dir) {
			return nil
		}
	}
}

// checkSecret requires a regular file of mode 0600 or 0400 that its owner, uid,
// can reach.
func checkSecret(path string, uid, gid int) error {
	info, err := os.Stat(path)
	if err != nil || !info.Mode().IsRegular() {
		return failAt(ExitSecretUnusable, path, "secret %s is missing", path)
	}
	if u, _ := ownerOf(info); u != uid {
		return failAt(ExitSecretUnusable, path, "secret %s has owner %d, expected %d", path, u, uid)
	}
	if mode := info.Mode().Perm(); mode != secretMode && mode != ownerRead {
		return fail(ExitSecretUnusable, "secret %s has mode %04o, expected 0600", path, mode)
	}
	return checkPath(path, uid, gid)
}

// checkLeaf verifies validity dates and the host name of a served certificate.
func checkLeaf(c *x509.Certificate, host string, now time.Time) error {
	if now.After(c.NotAfter) {
		return fail(ExitSecretUnusable, "certificate expired on %s", c.NotAfter.UTC().Format(time.RFC3339))
	}
	if now.Before(c.NotBefore) {
		return fail(ExitSecretUnusable, "certificate is not valid before %s", c.NotBefore.UTC().Format(time.RFC3339))
	}
	if err := c.VerifyHostname(host); err != nil {
		return fail(ExitSecretUnusable, "certificate is not for %s", host)
	}
	return nil
}

// checkPairs verifies every key with the certificates that follow or precede it.
// data holds PEM blocks in Postfix chain-file order: a key, then its chain.
func checkPairs(data []byte, keyFirst bool, host string, now time.Time) error {
	type pair struct{ key, certs []byte }
	var pairs []pair
	var pending []byte // certificates seen before any key
	for {
		var block *pem.Block
		block, data = pem.Decode(data)
		if block == nil {
			break
		}
		encoded := pem.EncodeToMemory(block)
		switch {
		case strings.HasSuffix(block.Type, pemKeySuffix):
			pairs = append(pairs, pair{key: encoded})
		case block.Type == pemCertificate && len(pairs) == 0:
			pending = append(pending, encoded...)
		case block.Type == pemCertificate:
			pairs[len(pairs)-1].certs = append(pairs[len(pairs)-1].certs, encoded...)
		}
	}
	if len(pairs) == 0 {
		return fail(ExitSecretUnusable, "no private key found")
	}
	if len(pending) > 0 && keyFirst {
		return fail(ExitSecretUnusable, "a chain file starts with a certificate, the private key must come first")
	}
	if len(pending) > 0 {
		pairs[0].certs = append(pending, pairs[0].certs...)
	}
	for _, p := range pairs {
		kp, err := tls.X509KeyPair(p.certs, p.key)
		if err != nil {
			return fail(ExitSecretUnusable, "key and certificate cannot be used: %v", err)
		}
		leaf, err := x509.ParseCertificate(kp.Certificate[0])
		if err != nil {
			return fail(ExitSecretUnusable, "certificate cannot be read: %v", err)
		}
		if err := checkLeaf(leaf, host, now); err != nil {
			return err
		}
	}
	return nil
}

// checkCertFiles reads the files Postfix would load for one key-and-chain set.
func checkCertFiles(files []string, keyFirst bool, l layout, host string, now time.Time) error {
	var data []byte
	for _, f := range files {
		// Reading a named pipe would never return.
		if info, err := os.Stat(f); err != nil || !info.Mode().IsRegular() {
			return failAt(ExitSecretUnusable, f, "certificate or key file is not a readable file: %s", f)
		}
		b, err := os.ReadFile(f)
		if err != nil {
			return failAt(ExitSecretUnusable, f, "certificate or key file cannot be read: %s", f)
		}
		// Wherever it lies, a file with a private key in it is a secret.
		if strings.HasPrefix(f, l.secretsDir+"/") || bytes.Contains(b, []byte(pemKeySuffix+"-----")) {
			if err := checkSecret(f, l.postfixUID, l.postfixGID); err != nil {
				return err
			}
		}
		data = append(data, append(b, '\n')...)
	}
	return checkPairs(data, keyFirst, host, now)
}

// checkClients keeps the trusted listener to single addresses of its own subnet.
func checkClients(s *Settings, local []netip.Prefix) error {
	if !s.ServiceListener() {
		return nil
	}
	var subnet netip.Prefix
	for _, p := range local {
		if p.Addr() == s.ServiceAddr {
			subnet = p.Masked()
		}
	}
	if !subnet.IsValid() {
		return fail(ExitRuntimeLayout, "%s is not an address of this container", envServiceAddr)
	}
	for _, c := range s.ServiceClients {
		if slices.ContainsFunc(local, func(p netip.Prefix) bool { return p.Addr() == c }) {
			return fail(ExitUnsafeClient, "%s: %s is Postfix itself", envServiceClients, c)
		}
		if !subnet.Contains(c) {
			return fail(ExitUnsafeClient, "%s: %s is outside the subnet %s", envServiceClients, c, subnet)
		}
	}
	return nil
}

// localPrefixes lists the addresses of this container's interfaces.
func localPrefixes() ([]netip.Prefix, error) {
	addrs, err := net.InterfaceAddrs()
	if err != nil {
		return nil, fail(ExitRuntimeLayout, "cannot read interfaces: %v", err)
	}
	var out []netip.Prefix
	for _, a := range addrs {
		if n, ok := a.(*net.IPNet); ok {
			ip, ok := netip.AddrFromSlice(n.IP)
			if !ok {
				continue
			}
			bits, _ := n.Mask.Size()
			out = append(out, netip.PrefixFrom(ip.Unmap(), bits))
		}
	}
	return out, nil
}

var servicePorts = map[string]string{"smtp": "25", "submission": "587", "submissions": "465", "smtps": "465"}

// splitListener reads the name of an inet service: port, host:port or [v6]:port.
func splitListener(name string) (host, port string, ok bool) {
	port = name
	if i := strings.LastIndex(name, ":"); i >= 0 {
		host, port = strings.Trim(name[:i], "[]"), name[i+1:]
	}
	if p, known := servicePorts[port]; known {
		port = p
	}
	n, err := strconv.Atoi(port)
	return host, port, err == nil && n > 0 && n <= 65535
}

type listenFunc func(network, address string) (net.Listener, error)

// unqualified lists what master binds for a service without an address: every
// address of inet_interfaces, which by default is the wildcard.
func unqualified(port string, protocols, interfaces []string) (tries [][2]string) {
	every := slices.Contains(protocols, "all")
	v4, v6 := every || slices.Contains(protocols, "ipv4"), every || slices.Contains(protocols, "ipv6")
	wildcard := len(interfaces) == 0 || slices.Contains(interfaces, "all")
	switch {
	case wildcard:
		interfaces = []string{"0.0.0.0", "::"}
	case slices.Contains(interfaces, "loopback-only"):
		interfaces = []string{"127.0.0.1", "::1"}
	}
	for _, address := range interfaces {
		address = strings.Trim(address, "[]")
		network := "tcp"
		if a, err := netip.ParseAddr(address); err == nil {
			if a.Is4() && !v4 || a.Is6() && !v6 {
				continue
			}
			network = "tcp4"
			if a.Is6() {
				network = "tcp6"
			}
		}
		tries = append(tries, [2]string{network, net.JoinHostPort(address, port)})
	}
	return tries
}

// checkBind opens every TCP listener once and keeps all of them open until the
// last one, so that two that overlap are found too. master exits without a
// message when it cannot bind.
func checkBind(services []service, protocols, interfaces []string, listen listenFunc) error {
	var open []net.Listener
	defer func() {
		for _, ln := range open {
			ln.Close()
		}
	}()
	for _, svc := range services {
		if svc.typ != serviceTypeInet {
			continue
		}
		host, port, ok := splitListener(svc.name)
		if !ok {
			return fail(ExitRuntimeLayout, "listener %s: the port is not known in this image, use a number", svc.name)
		}
		tries := [][2]string{{"tcp", net.JoinHostPort(host, port)}}
		if host == "" {
			tries = unqualified(port, protocols, interfaces)
		}
		for _, t := range tries {
			ln, err := listen(t[0], t[1])
			if err != nil {
				return fail(ExitRuntimeLayout, "listener %s: cannot bind: %v", svc.name, err)
			}
			open = append(open, ln)
		}
	}
	return nil
}

// privateResolvers refuses a public or unknown DNS resolver. With Docker's
// embedded resolver the real servers are in the ExtServers comment.
func privateResolvers(resolvConf string) error {
	var servers []string
	ext, found := "", false
	for _, line := range strings.Split(resolvConf, "\n") {
		line = strings.TrimSpace(line)
		if rest, ok := strings.CutPrefix(line, extServersTag); ok {
			ext, found = strings.Trim(strings.TrimSpace(rest), "[]"), true
		} else if f := strings.Fields(line); len(f) > 1 && f[0] == "nameserver" {
			servers = append(servers, f[1])
		}
	}
	var check []string
	for _, s := range servers {
		if s != embeddedDNS {
			check = append(check, s)
		} else if !found {
			return fail(ExitRuntimeLayout, "cannot tell which resolver Docker forwards to; set dns: to your own resolver")
		}
	}
	if found {
		check = append(check, strings.Fields(ext)...)
	}
	if len(check) == 0 {
		return fail(ExitRuntimeLayout, "no resolver found; set dns: to your own resolver")
	}
	for _, s := range check {
		a, err := netip.ParseAddr(s)
		// "host(...)" means the host's resolvers, which are not known here.
		if err != nil || !(a.IsPrivate() || a.IsLoopback() || a.IsLinkLocalUnicast()) {
			return fail(ExitRuntimeLayout, "resolver %s is public or unknown; blocklists need your own resolver (dns:), or empty %s", s, envDNSBLSites)
		}
	}
	return nil
}
