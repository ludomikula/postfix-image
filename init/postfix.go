package main

import (
	"bytes"
	"context"
	"errors"
	"fmt"
	"os"
	"os/exec"
	"path/filepath"
	"regexp"
	"slices"
	"strings"
	"sync"
	"time"
)

const (
	commandTimeout = 20 * time.Second
	waitDelay      = 2 * time.Second
	childPath      = "PATH=/usr/libexec/postfix"
	// A daemon started without a transport reads and checks its settings, then
	// stops with this message before it touches the queue or a socket.
	trialMarker = "no transport type specified"
	trialFlag   = "-V" // log to stderr
	// Postfix keeps a pointer into the buffer that holds its log name and, with
	// -V, rewrites that buffer after reading the settings (single_server.c,
	// mail_task.c). A longer name moves it and the next message starts with
	// freed memory. A first name longer than any real one keeps it in place.
	// An override sets syslog_name freely, so the length is near the most one
	// environment variable can hold (128 KiB on Linux). A name longer than
	// this is not covered.
	logTagVariable = "MAIL_LOGTAG"
	logTagLength   = 64 << 10
	// What a message shows instead of the placeholder: errors found while the
	// settings are read are printed under the first name.
	logTagShown = "postfix"
	preflight   = "preflight"
)

var logTagPlaceholder = strings.Repeat("-", logTagLength)

// runner starts a program with MAIL_CONFIG set and returns both streams.
type runner func(configDir, path string, args ...string) (stdout, stderr string, err error)

// errCommandHung marks a command that did not end by itself.
var errCommandHung = errors.New("command did not end in time")

func execRunner(configDir, path string, args ...string) (string, string, error) {
	ctx, cancel := context.WithTimeout(context.Background(), commandTimeout)
	defer cancel()
	cmd := exec.CommandContext(ctx, path, args...)
	cmd.Env = []string{childPath, "MAIL_CONFIG=" + configDir}
	if slices.Contains(args, trialFlag) {
		cmd.Env = append(cmd.Env, logTagVariable+"="+logTagPlaceholder)
	}
	var so, se bytes.Buffer
	cmd.Stdout, cmd.Stderr = &so, &se
	// Never wait for a child that survived the kill or left a pipe open.
	cmd.WaitDelay = waitDelay
	err := cmd.Run()
	if ctx.Err() != nil || errors.Is(err, exec.ErrWaitDelay) {
		err = fmt.Errorf("%w: %s", errCommandHung, filepath.Base(path))
	}
	return so.String(), se.String(), err
}

// service is one line of master.cf as postconf understands it.
type service struct {
	name, typ, command string
	args               []string
	flags              []string          // what master derives from the other columns
	params             map[string]string // -o settings, expanded
}

func (s service) id() string { return s.name + "/" + s.typ }

// effective is the configuration as Postfix reads it.
type effective struct {
	services []service
	main     map[string]string
}

func (e effective) get(s service, name string) string {
	if v, ok := s.params[name]; ok {
		return v
	}
	return e.main[name]
}

// fields splits a master.cf line on white space, keeping { } groups together.
func fields(line string) []string {
	var out []string
	var cur strings.Builder
	depth := 0
	for _, r := range line {
		switch {
		case r == '{':
			depth++
		case r == '}':
			depth--
		}
		if (r == ' ' || r == '\t') && depth == 0 {
			if cur.Len() > 0 {
				out = append(out, cur.String())
				cur.Reset()
			}
			continue
		}
		cur.WriteRune(r)
	}
	if cur.Len() > 0 {
		out = append(out, cur.String())
	}
	return out
}

// ungroup removes one level of braces around an argument.
func ungroup(arg string) string {
	if strings.HasPrefix(arg, "{") && strings.HasSuffix(arg, "}") {
		return strings.TrimSpace(arg[1 : len(arg)-1])
	}
	return arg
}

// masterFlags returns the options master adds for the process limit column
// (master_ent.c); programs refuse to run with the wrong ones. master's -u is
// left out on purpose: validation needs no privilege change, and a child that
// changed user could not be stopped by us without CAP_KILL.
func masterFlags(maxProc string) []string {
	var flags []string
	switch maxProc {
	case "1":
		flags = append(flags, "-l")
	case "0":
		flags = append(flags, "-z")
	}
	return flags
}

// parseServices reads the output of postconf -M.
func parseServices(out string) ([]service, error) {
	var list []service
	for _, line := range strings.Split(out, "\n") {
		if strings.TrimSpace(line) == "" {
			continue
		}
		f := fields(line)
		if len(f) < 8 {
			return nil, fail(ExitPostfixRejected, "master.cf: a service line needs eight fields")
		}
		s := service{name: f[0], typ: f[1], command: f[7], params: map[string]string{}, flags: masterFlags(f[6])}
		for _, a := range f[8:] {
			s.args = append(s.args, ungroup(a))
		}
		list = append(list, s)
	}
	return list, nil
}

// parseAssignments reads "name = value" lines.
func parseAssignments(out string) map[string]string {
	m := map[string]string{}
	for _, line := range strings.Split(out, "\n") {
		if name, value, ok := strings.Cut(line, "="); ok {
			m[strings.TrimSpace(name)] = strings.TrimSpace(value)
		}
	}
	return m
}

// addServiceParams reads the output of postconf -Px: name/type/parameter = value.
func addServiceParams(list []service, out string) {
	for _, line := range strings.Split(out, "\n") {
		key, value, ok := strings.Cut(line, "=")
		if !ok {
			continue
		}
		parts := strings.Split(strings.TrimSpace(key), "/")
		if len(parts) < 3 {
			continue
		}
		param, typ, name := parts[len(parts)-1], parts[len(parts)-2], strings.Join(parts[:len(parts)-2], "/")
		for i := range list {
			if list[i].name == name && list[i].typ == typ {
				list[i].params[param] = strings.TrimSpace(value)
			}
		}
	}
}

// redactor removes anything that came from an override from a message.
type redactor []string

const shortestSecret = 4

func newRedactor(o overrides) redactor {
	var r redactor
	add := func(text string) {
		r = append(r, strings.TrimSpace(text))
		r = append(r, strings.FieldsFunc(text, func(c rune) bool { return strings.ContainsRune(" \t\n,{}=:@;", c) })...)
	}
	for _, e := range o.main {
		if _, v, ok := strings.Cut(e.text, "="); ok {
			add(v)
		}
	}
	for _, e := range o.master {
		f := fields(strings.ReplaceAll(e.text, "\n", " "))
		for i, a := range f {
			if i < 8 {
				continue
			}
			// Of "name=value" the name stays readable; anything else is hidden whole.
			if _, v, ok := strings.Cut(ungroup(a), "="); ok {
				add(v)
			} else {
				add(ungroup(a))
			}
		}
	}
	// Short words would mangle messages: a value shorter than shortestSecret is
	// therefore NOT hidden. A longer one is hidden even if it reads like a
	// parameter name.
	r = slices.DeleteFunc(r, func(s string) bool { return len(s) < shortestSecret })
	slices.SortFunc(r, func(a, b string) int { return len(b) - len(a) })
	return r
}

func (r redactor) clean(msg string) string {
	for _, s := range r {
		msg = strings.ReplaceAll(msg, s, overrideValueRedacted)
	}
	return msg
}

// below says whether a hidden value is a path under dir, so that naming dir would
// show a part of it.
func (r redactor) below(dir string) bool {
	return slices.ContainsFunc(r, func(value string) bool { return strings.HasPrefix(value, dir+"/") })
}

var unusedParameter = regexp.MustCompile(`([^\s:]+): unused parameter: ([^\s=]+)`)

// postconfRun calls postconf and turns its complaints into an error. Values are
// never repeated for unused parameters.
func postconfRun(run runner, l layout, r redactor, dir string, args ...string) (string, []string, error) {
	out, errOut, err := run(dir, l.postconf, append([]string{"-c", dir}, args...)...)
	var warnings, unused []string
	for _, line := range strings.Split(errOut, "\n") {
		if line == "" {
			continue
		}
		if m := unusedParameter.FindStringSubmatch(line); m != nil {
			unused = append(unused, filepath.Base(m[1])+": "+m[2])
			continue
		}
		warnings = append(warnings, r.clean(line))
	}
	if len(unused) > 0 {
		return out, warnings, fail(ExitPostfixRejected, "unknown (misspelt?) parameter: %s", strings.Join(unused, "; "))
	}
	if err != nil || slices.ContainsFunc(warnings, func(w string) bool { return strings.Contains(w, "fatal:") || strings.Contains(w, "error:") }) {
		return out, warnings, fail(ExitPostfixRejected, "postconf rejected the configuration: %s", strings.Join(warnings, "; "))
	}
	return out, warnings, nil
}

// readEffective asks postconf for services and the wanted parameters.
func readEffective(run runner, l layout, r redactor, dir string, params []string) (effective, []string, error) {
	var e effective
	var notes []string
	call := func(args ...string) (string, error) {
		out, w, err := postconfRun(run, l, r, dir, args...)
		notes = append(notes, w...)
		return out, err
	}
	// -n is what reports unused parameters.
	if _, err := call("-n"); err != nil {
		return e, notes, err
	}
	out, err := call("-M")
	if err != nil {
		return e, notes, err
	}
	if e.services, err = parseServices(out); err != nil {
		return e, notes, err
	}
	if out, err = call("-Px"); err != nil {
		return e, notes, err
	}
	addServiceParams(e.services, out)
	if out, err = call(append([]string{"-x"}, params...)...); err != nil {
		return e, notes, err
	}
	e.main = parseAssignments(out)
	slices.Sort(notes)
	return e, slices.Compact(notes), nil
}

// checkPrograms refuses a service whose program is not in the image.
func checkPrograms(services []service, daemonDir string) error {
	for _, s := range services {
		if info, err := os.Stat(filepath.Join(daemonDir, s.command)); err != nil || info.IsDir() || strings.Contains(s.command, "/") {
			// The column is not shown: it comes from an override.
			return fail(ExitPostfixRejected, "service %s: its program is not in this image", s.id())
		}
	}
	return nil
}

// trialRun starts each daemon with its arguments but no transport. It reports
// bad values that postconf and master -t accept. A daemon sleeps for a second
// after a fatal message, so the daemons run side by side.
func trialRun(run runner, l layout, r redactor, dir string, services []service) error {
	failures := make([]error, len(services))
	var wg sync.WaitGroup
	for i, s := range services {
		wg.Go(func() { failures[i] = trialService(run, l, r, dir, s) })
	}
	wg.Wait()
	// The first failure in master.cf order, so that the message is stable.
	for _, err := range failures {
		if err != nil {
			return err
		}
	}
	return nil
}

func trialService(run runner, l layout, r redactor, dir string, s service) error {
	args := slices.Concat(s.flags, []string{"-n", s.name}, s.args, []string{trialFlag})
	// A daemon ends with a non-zero status by design; only a hang counts.
	so, se, err := run(dir, filepath.Join(l.daemonDir, s.command), args...)
	marker := false
	var problems []string
	for _, line := range strings.Split(so+"\n"+se, "\n") {
		switch {
		case strings.Contains(line, trialMarker):
			marker = true
		case strings.TrimSpace(line) != "":
			// Only the leading name: a reported value must reach the redactor unchanged.
			if rest, ok := strings.CutPrefix(line, logTagPlaceholder); ok {
				line = logTagShown + rest
			}
			problems = append(problems, r.clean(line))
		}
	}
	if errors.Is(err, errCommandHung) {
		problems = append(problems, err.Error())
	}
	if len(problems) > 0 || !marker {
		return fail(ExitPostfixRejected, "service %s: trial run failed: %s", s.id(), strings.Join(problems, "; "))
	}
	return nil
}

// masterCheck runs master -t, which reads the numbers master itself needs.
func masterCheck(run runner, l layout, r redactor, dir string) error {
	so, se, err := run(dir, filepath.Join(l.daemonDir, "master"), "-c", dir, "-t")
	if err != nil {
		return fail(ExitPostfixRejected, "master -t failed (a bad value, or the queue is in use): %s", r.clean(strings.TrimSpace(so+" "+se)))
	}
	return nil
}

// preflightFiles is a copy of the configuration with an empty queue, so that the
// check does not collide with the lock of a running Postfix.
func preflightFiles(files map[string]string, queueDir string) (map[string]string, error) {
	entries, err := parseMain(files[fileMain])
	if err != nil {
		return nil, err
	}
	copyOf := map[string]string{}
	for k, v := range files {
		copyOf[k] = v
	}
	copyOf[fileMain] = merge(entries, []entry{{key: "queue_directory", text: "queue_directory = " + queueDir}})
	return copyOf, nil
}
