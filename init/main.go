// Command postfix-init renders and checks the Postfix configuration at every
// container start and then replaces itself with master. It does not stay
// resident.
package main

import (
	"fmt"
	"io"
	"net"
	"net/netip"
	"os"
	"path/filepath"
	"regexp"
	"slices"
	"strings"
	"syscall"
	"time"
)

const (
	modeStart       = "start"
	modeCheck       = "check"
	modeHealthcheck = "healthcheck"
	baselineDir     = "baseline"
	checkDirName    = "check"
	uidMapFile      = "/proc/self/uid_map"
)

// system is everything run needs from outside, so that tests can replace it.
type system struct {
	layout   layout
	lookup   LookupEnv
	run      runner
	listen   listenFunc
	prefixes func() ([]netip.Prefix, error)
	now      func() time.Time
	onTmpfs  func(string) bool
	remapped func() bool
	out      io.Writer
}

func (s system) say(format string, args ...any) {
	fmt.Fprintf(s.out, messagePrefix+format+"\n", args...)
}

// redactError removes override values from a message of our own checks.
func redactError(err error, r redactor) error {
	if err == nil {
		return nil
	}
	return &initError{code: exitCode(err), msg: r.clean(err.Error())}
}

// prepare renders the configuration into target and checks it. It returns the
// settings and the effective configuration.
func prepare(sys system, target string, starting bool) (s *Settings, eff effective, files map[string]string, o overrides, err error) {
	var none effective
	l := sys.layout
	if s, err = loadSettings(sys.lookup); err != nil {
		return nil, none, nil, overrides{}, err
	}
	if o, err = loadOverrides(l.overrideDir); err != nil {
		return s, none, nil, o, err
	}
	redact := newRedactor(o)
	defer func() {
		if err != nil && sys.remapped() {
			err = explainOwner(err, l.unmappedID, redact)
		}
		err = redactError(err, redact)
	}()

	// Before anything is rendered: with MySQL the files carry the password.
	if err := checkPasswordTarget(s.DB, target, sys.onTmpfs); err != nil {
		return s, none, nil, o, err
	}
	if err := s.DB.readPassword(l); err != nil {
		return s, none, nil, o, err
	}

	plain, err := renderAll(s, l, target, overrides{})
	if err != nil {
		return s, none, nil, o, err
	}
	files, err = renderAll(s, l, target, o)
	if err != nil {
		return s, none, nil, o, err
	}
	if err := writeFiles(target, files, l.postfixGID); err != nil {
		return s, none, nil, o, err
	}
	var notes []string
	eff, notes, err = readEffective(sys.run, l, redact, target, wantedParameters())
	for _, n := range notes {
		sys.say("%s", n)
	}
	if err != nil {
		return s, none, files, o, err
	}
	if err := checkPrograms(eff.services, l.daemonDir); err != nil {
		return s, eff, files, o, err
	}

	if err := checkSecrets(s, l); err != nil {
		return s, eff, files, o, err
	}
	if err := checkCertificates(eff, l, sys.now()); err != nil {
		return s, eff, files, o, err
	}
	if s.DB.Type == typeSQLite {
		note, err := checkSQLite(s.DB.Path, l.postfixUID, l.postfixGID)
		if err != nil {
			return s, eff, files, o, err
		}
		if note != "" {
			sys.say("%s%s", warningPrefix, note)
		}
	}

	if starting {
		if err := checkLayout(s, effectiveLayout(l, eff)); err != nil {
			return s, eff, files, o, err
		}
		local, err := sys.prefixes()
		if err != nil {
			return s, eff, files, o, err
		}
		if err := checkClients(s, local); err != nil {
			return s, eff, files, o, err
		}
		if err := checkResolver(s, eff, l); err != nil {
			return s, eff, files, o, err
		}
		if err := checkBind(eff.services, list(eff.main["inet_protocols"]), list(eff.main["inet_interfaces"]), sys.listen); err != nil {
			return s, eff, files, o, err
		}
	}

	if err := trialRun(sys.run, l, redact, target, eff.services); err != nil {
		return s, eff, files, o, err
	}
	if err := runMasterCheck(sys, redact, target, files, starting); err != nil {
		return s, eff, files, o, err
	}
	if err := warn(sys, redact, target, plain, eff, o); err != nil {
		return s, eff, files, o, err
	}
	return s, eff, files, o, nil
}

// effectiveLayout is l with the directories Postfix will really use.
func effectiveLayout(l layout, e effective) layout {
	if dir := e.main["queue_directory"]; dir != "" {
		l.queueDir = dir
	}
	if dir := e.main["data_directory"]; dir != "" {
		l.dataDir = dir
	}
	return l
}

// runMasterCheck checks against the real queue at start, and against an empty
// one in check mode, where a running Postfix may hold the lock.
func runMasterCheck(sys system, r redactor, target string, files map[string]string, starting bool) error {
	if starting {
		return masterCheck(sys.run, sys.layout, r, target)
	}
	dir := filepath.Join(target, preflight)
	queue := filepath.Join(dir, "queue")
	if err := os.MkdirAll(filepath.Join(queue, "pid"), 0o755); err != nil {
		return fail(ExitRuntimeLayout, "create %s: %v", queue, err)
	}
	copyOf, err := preflightFiles(files, queue)
	if err != nil {
		return err
	}
	if err := writeFiles(dir, copyOf, sys.layout.postfixGID); err != nil {
		return err
	}
	return masterCheck(sys.run, sys.layout, r, dir)
}

// warn prints what the overrides change.
func warn(sys system, r redactor, target string, plain map[string]string, eff effective, o overrides) error {
	if len(o.main) == 0 && len(o.master) == 0 {
		return nil
	}
	dir := filepath.Join(target, baselineDir)
	if err := writeFiles(dir, plain, sys.layout.postfixGID); err != nil {
		return err
	}
	base, _, err := readEffective(sys.run, sys.layout, r, dir, wantedParameters())
	if err != nil {
		return err
	}
	for _, w := range append(protectionWarnings(base, eff), uncheckedWarnings(o)...) {
		sys.say("%s%s", warningPrefix, w)
	}
	return nil
}

func checkSecrets(s *Settings, l layout) error {
	if file := s.DB.secretFile(l); file != "" {
		if err := checkSecret(file, l.postfixUID, l.postfixGID); err != nil {
			return err
		}
	}
	if s.RelayPassword != "" {
		if err := checkSecret(s.RelayPassword, l.postfixUID, l.postfixGID); err != nil {
			return err
		}
	}
	for _, f := range []string{s.AccessFile, s.relayCA(), s.DB.CAFile} {
		if f == "" {
			continue
		}
		if info, err := os.Stat(f); err != nil || !info.Mode().IsRegular() || !readableBy(info, l.postfixUID, l.postfixGID) {
			return failAt(ExitSecretUnusable, f, "%s is not a readable file", f)
		}
		if err := checkPath(f, l.postfixUID, l.postfixGID); err != nil {
			return err
		}
	}
	return nil
}

func list(v string) []string { return strings.Fields(strings.ReplaceAll(v, ",", " ")) }

// certificateSets returns the files Postfix loads for one TLS service: the chain
// files, or if there are none, each certificate and key pair.
func certificateSets(e effective, s service, prefix string) [][]string {
	if chain := list(e.get(s, prefix+"chain_files")); len(chain) > 0 {
		return [][]string{chain}
	}
	var sets [][]string
	for _, pair := range [][2]string{{"cert_file", "key_file"}, {"eccert_file", "eckey_file"}} {
		cert := e.get(s, prefix+pair[0])
		if cert == "" || cert == "none" {
			continue
		}
		files := []string{cert}
		if key := e.get(s, prefix+pair[1]); key != "" && key != cert && key != "none" {
			files = []string{key, cert}
		}
		sets = append(sets, files)
	}
	return sets
}

// checkCertificates covers every file a listener or tlsproxy will load.
func checkCertificates(e effective, l layout, now time.Time) error {
	for _, s := range e.services {
		var prefix string
		switch s.command {
		case "smtpd":
			level := e.get(s, "smtpd_tls_security_level")
			if (level == "" || level == "none") && e.get(s, "smtpd_tls_wrappermode") != "yes" {
				continue
			}
			prefix = "smtpd_tls_"
		case "tlsproxy":
			if level := e.get(s, "tlsproxy_tls_security_level"); level == "" || level == "none" {
				continue
			}
			prefix = "tlsproxy_tls_"
		default:
			continue
		}
		sets := certificateSets(e, s, prefix)
		if len(sets) == 0 {
			return fail(ExitSecretUnusable, "service %s offers TLS but has no certificate", s.id())
		}
		// A chain file is read in order; a certificate and key pair is not.
		keyFirst := len(list(e.get(s, prefix+"chain_files"))) > 0
		for _, files := range sets {
			if err := checkCertFiles(files, keyFirst, l, e.get(s, "myhostname"), now); err != nil {
				return failAt(ExitSecretUnusable, pathOf(err), "service %s: %v", s.id(), err)
			}
		}
	}
	return nil
}

// checkResolver applies only while the lists from the variable are in effect.
func checkResolver(s *Settings, e effective, l layout) error {
	if len(s.DNSBLSites) == 0 {
		return nil
	}
	inEffect := slices.ContainsFunc(e.services, func(svc service) bool {
		return svc.command == "postscreen" && slices.Equal(list(e.get(svc, "postscreen_dnsbl_sites")), s.DNSBLSites)
	})
	if !inEffect {
		return nil
	}
	b, err := os.ReadFile(l.resolvConf)
	if err != nil {
		return fail(ExitRuntimeLayout, "cannot read %s: %v", l.resolvConf, err)
	}
	return privateResolvers(string(b))
}

// The database password in a lookup file, which describe must not print.
var passwordSetting = regexp.MustCompile(`(?m)^password = .*$`)

// describe prints the rendered files. Overridden entries and the database password
// are not shown.
func describe(out io.Writer, files map[string]string, o overrides) {
	hidden := map[string]bool{}
	for _, e := range append(slices.Clone(o.main), o.master...) {
		hidden[e.text] = true
	}
	names := make([]string, 0, len(files))
	for n := range files {
		names = append(names, n)
	}
	slices.Sort(names)
	for _, n := range names {
		fmt.Fprintf(out, "# ----- %s\n", n)
		var entries []entry
		var err error
		switch n {
		case fileMain:
			entries, err = parseMain(files[n])
		case fileMaster:
			entries, err = parseMaster(files[n])
		default:
			fmt.Fprint(out, passwordSetting.ReplaceAllString(files[n], "password = "+overrideValueRedacted))
			continue
		}
		if err != nil {
			fmt.Fprintf(out, "# cannot be shown\n")
			continue
		}
		for _, e := range entries {
			if hidden[e.text] {
				fmt.Fprintf(out, "# %s: from /override %s\n", e.key, overrideValueRedacted)
				continue
			}
			fmt.Fprintln(out, e.text)
		}
	}
}

func start(sys system) ([]string, error) {
	target := sys.layout.configDir
	_, eff, _, _, err := prepare(sys, target, true)
	if err != nil {
		return nil, err
	}
	note := filepath.Join(target, healthFile)
	if addr, host, ok := healthTarget(eff); ok {
		if err := os.WriteFile(note, []byte(addr+"\n"+host+"\n"), 0o644); err != nil {
			return nil, fail(ExitRuntimeLayout, "write %s: %v", note, err)
		}
	} else {
		sys.say("%sno port 25 listener: the container will be reported unhealthy", warningPrefix)
	}
	// Every check has passed: what follows in the log is Postfix itself.
	sys.say(startingMessage)
	return []string{filepath.Join(sys.layout.daemonDir, "master"), "-i"}, nil
}

func check(sys system) error {
	target := filepath.Join(sys.layout.configDir, checkDirName)
	_, _, files, o, err := prepare(sys, target, false)
	if err != nil {
		return err
	}
	describe(sys.out, files, o)
	sys.say("configuration accepted")
	return nil
}

// execMaster replaces this process. It returns only on failure.
func execMaster(argv []string) error {
	return fail(ExitRuntimeLayout, "cannot start master: %v", syscall.Exec(argv[0], argv, []string{childPath}))
}

// run carries out one mode and returns the exit code and, for start, the command
// that must replace this process.
func run(sys system, args []string) (int, []string) {
	mode := modeStart
	if len(args) > 0 {
		mode = args[0]
	}
	var err error
	var next []string
	switch {
	case len(args) > 1:
		err = fail(ExitUsage, "usage: postfix-init [start|check|healthcheck]")
	case mode == modeStart:
		next, err = start(sys)
	case mode == modeCheck:
		err = check(sys)
	case mode == modeHealthcheck:
		err = healthcheck(sys.layout)
	default:
		err = fail(ExitUsage, "usage: postfix-init [start|check|healthcheck]")
	}
	if err != nil {
		sys.say("%v", err)
	}
	return exitCode(err), next
}

func main() {
	syscall.Umask(0o022)
	sys := system{
		layout: defaultLayout(), lookup: os.LookupEnv, run: execRunner, listen: net.Listen,
		prefixes: localPrefixes, now: time.Now, onTmpfs: onTmpfs,
		remapped: func() bool { return remapped(uidMapFile) }, out: os.Stdout,
	}
	code, next := run(sys, os.Args[1:])
	if code == ExitOK && next != nil {
		err := execMaster(next)
		sys.say("%v", err)
		code = exitCode(err)
	}
	os.Exit(code)
}
