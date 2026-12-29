package main

import (
	"fmt"
	"os"
	"strings"
	"testing"
)

const ownerHint = "user namespace"

func TestRemapped(t *testing.T) {
	for text, want := range map[string]bool{
		"         0          0 4294967295\n":                                   false, // no user namespace
		"         0       1000          1\n         1     165536      65536\n": true,  // rootless Docker
		"         0     100000      65536\n":                                   true,  // userns-remap
	} {
		file := t.TempDir() + "/uid_map"
		write(t, file, []byte(text), 0o600)
		if got := remapped(file); got != want {
			t.Errorf("%q: %v, want %v", text, got, want)
		}
	}
	if remapped(t.TempDir() + "/none") {
		t.Error("an unreadable map counts as a user namespace")
	}
}

// Owner and group differ here; a test process usually has one number for both.
func TestUnknownID(t *testing.T) {
	const unmapped = 65534
	for _, c := range []struct {
		uid, gid int
		want     bool
	}{{unmapped, 10025, true}, {10025, unmapped, true}, {unmapped, unmapped, true}, {10025, 10026, false}} {
		if got := unknownID(c.uid, c.gid, unmapped); got != c.want {
			t.Errorf("%d:%d: %v, want %v", c.uid, c.gid, got, c.want)
		}
	}
}

func TestExplainOwner(t *testing.T) {
	l := testLayout(t)
	me := os.Getuid()
	about := failAt(ExitSecretUnusable, l.secretsDir+"/none", "secret is missing") // its directory exists
	for _, c := range []struct {
		name     string
		err      error
		unmapped int
		want     bool
	}{
		{"unknown owner of the directory above", about, me, true},
		{"known owners", about, l.unmappedID, false},
		{"message without a path", fail(ExitSecretUnusable, "no path"), me, false},
	} {
		got := explainOwner(c.err, c.unmapped, nil)
		requireCode(t, got, ExitSecretUnusable)
		// The note is about the directory that exists, not about the missing file.
		if strings.Contains(got.Error(), "note: "+l.secretsDir+" has owner") != c.want {
			t.Errorf("%s: %v", c.name, got)
		}
	}
}

func TestExplainOwnerGroupOnly(t *testing.T) {
	const group = 12345
	l := testLayout(t)
	if err := os.Chown(l.secretsDir, -1, group); err != nil {
		t.Skipf("needs root, as in the image build: %v", err)
	}
	got := explainOwner(failAt(ExitSecretUnusable, l.secretsDir+"/none", "secret is missing"), group, nil)
	if want := fmt.Sprintf("note: %s has owner %d:%d,", l.secretsDir, os.Getuid(), group); !strings.Contains(got.Error(), want) {
		t.Errorf("want %q in: %v", want, got)
	}
}

// The redactor knows the whole path of an override, not the directories above it.
func TestExplainOwnerKeepsOverridesHidden(t *testing.T) {
	l := testLayout(t)
	path := l.secretsDir + "/none"
	err := failAt(ExitSecretUnusable, path, "%s is missing", path)
	if got := explainOwner(err, os.Getuid(), redactor{path}); got.Error() != err.Error() {
		t.Errorf("note about an override: %v", got)
	}
	// A check of the directories above a file reports one of them, not the file.
	above := failAt(ExitSecretUnusable, l.secretsDir, "directory %s cannot be entered", l.secretsDir)
	if got := explainOwner(above, os.Getuid(), redactor{path}); got.Error() != above.Error() {
		t.Errorf("note above an override: %v", got)
	}
	if got := explainOwner(err, os.Getuid(), redactor{"elsewhere"}); !strings.Contains(got.Error(), ownerHint) {
		t.Errorf("control: no note: %v", got)
	}
}

// Every check that an unknown owner can stop names the likely cause, and only in a
// user namespace.
func TestStartExplainsUnknownOwners(t *testing.T) {
	for _, c := range []struct {
		name   string
		code   int
		damage func(l *layout)
	}{
		{"queue", ExitRuntimeLayout, func(l *layout) { l.rootUID++ }},
		{"password file", ExitSecretUnusable, func(l *layout) { os.Remove(l.secretsDir + "/pgpass") }},
		{"certificate", ExitSecretUnusable, func(l *layout) { os.Remove(l.secretsDir + "/tls/chain.pem") }},
	} {
		for _, inside := range []bool{true, false} {
			sys, _, _ := testSystem(t, baseEnv())
			sys.layout.unmappedID = os.Getuid()
			sys.remapped = func() bool { return inside }
			c.damage(&sys.layout)
			_, err := start(sys)
			requireCode(t, err, c.code)
			if strings.Contains(err.Error(), ownerHint) != inside {
				t.Errorf("%s, in a user namespace %v: %v", c.name, inside, err)
			}
		}
	}
}
