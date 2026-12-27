package main

import (
	"embed"
	"errors"
	"io/fs"
	"net/netip"
	"os"
	"path/filepath"
	"slices"
	"strings"
	"syscall"
	"text/template"
)

//go:embed config/*.tmpl
var templates embed.FS

// Names of the rendered files. Overrides can hold credentials, so only root and
// Postfix's group read them.
const (
	configMode = 0o640

	fileMain   = "main.cf"
	fileMaster = "master.cf"
)

// The connection settings of every database type, used by the lookup templates.
const connectionTemplate = "connection.tmpl"

// Loopback addresses are let through postscreen at once, for the healthcheck.
const loopbackAccess = "cidr:{ { 127.0.0.1/32 permit }, { ::1/128 permit } }"

type renderData struct {
	S                                     *Settings
	ConfigDir, QueueDir, DataDir          string
	InetProtocols, AccessList, DNSBLSites string
	ServiceAddr, ServiceClients           string
	ServiceSocket, SubmissionSocket       string
	StatsSocket                           string
	DatabaseTimeout                       string
}

// Socket services. master puts a public unix service below public/.
const (
	serviceSocketService    = "clients/smtp.sock"
	submissionSocketService = "submission/smtp.sock"
	statsSocketService      = "stats/showq"
)

// postfixAddr writes an address the way main.cf and master.cf expect it.
func postfixAddr(a netip.Addr) string {
	if a.Is6() {
		return "[" + a.String() + "]"
	}
	return a.String()
}

func newRenderData(s *Settings, l layout, configDir string) renderData {
	d := renderData{
		S: s, ConfigDir: configDir, QueueDir: l.queueDir, DataDir: l.dataDir,
		InetProtocols: strings.Join(s.InetProtocols, ", "),
		AccessList:    loopbackAccess,
		DNSBLSites:    strings.Join(s.DNSBLSites, " "),
		ServiceSocket: serviceSocketService, SubmissionSocket: submissionSocketService,
		StatsSocket: statsSocketService, DatabaseTimeout: databaseTimeout,
	}
	if s.AccessFile != "" {
		d.AccessList += " cidr:" + s.AccessFile
	}
	if s.ServiceListener() {
		d.ServiceAddr = postfixAddr(s.ServiceAddr)
		var list []string
		for _, c := range s.ServiceClients {
			list = append(list, postfixAddr(c))
		}
		d.ServiceClients = strings.Join(list, ", ")
	}
	return d
}

func expand(name string, data renderData) (string, error) {
	t, err := template.ParseFS(templates, "config/"+name+".tmpl", "config/"+connectionTemplate)
	if err != nil {
		return "", fail(ExitRuntimeLayout, "template %s: %v", name, err)
	}
	var b strings.Builder
	if err := t.Execute(&b, data); err != nil {
		return "", fail(ExitRuntimeLayout, "template %s: %v", name, err)
	}
	return b.String(), nil
}

// renderAll returns every configuration file, with the overrides merged in.
func renderAll(s *Settings, l layout, configDir string, o overrides) (map[string]string, error) {
	data := newRenderData(s, l, configDir)
	files := map[string]string{}
	for _, name := range append([]string{fileMain, fileMaster}, s.DB.files()...) {
		text, err := expand(name, data)
		if err != nil {
			return nil, err
		}
		files[name] = text
	}
	if len(o.main) > 0 {
		defaults, err := parseMain(files[fileMain])
		if err != nil {
			return nil, err
		}
		files[fileMain] = merge(defaults, o.main)
	}
	if len(o.master) > 0 {
		defaults, err := parseMaster(files[fileMaster])
		if err != nil {
			return nil, err
		}
		files[fileMaster] = merge(defaults, o.master)
	}
	return files, nil
}

// writeFiles writes the rendered files for the group gid. With MySQL the lookup
// files hold the database password: see checkPasswordTarget.
func writeFiles(dir string, files map[string]string, gid int) (err error) {
	if err := os.MkdirAll(dir, 0o755); err != nil {
		return fail(ExitRuntimeLayout, "create %s: %v", dir, err)
	}
	names := make([]string, 0, len(files))
	for n := range files {
		names = append(names, n)
	}
	slices.Sort(names)
	// The files are created with Postfix's group. Root has no right to change a
	// group afterwards (no CHOWN capability), so it takes the group first.
	old := syscall.Getegid()
	if old != gid {
		if err := syscall.Setegid(gid); err != nil {
			return fail(ExitRuntimeLayout, "take group %d: %v", gid, err)
		}
		defer func() {
			if back := syscall.Setegid(old); back != nil && err == nil {
				err = fail(ExitRuntimeLayout, "return to group %d: %v", old, back)
			}
		}()
	}
	for _, n := range names {
		path := filepath.Join(dir, n)
		// A file that exists would keep its old group and mode.
		if err := os.Remove(path); err != nil && !errors.Is(err, fs.ErrNotExist) {
			return fail(ExitRuntimeLayout, "replace %s: %v", n, err)
		}
		if err := os.WriteFile(path, []byte(files[n]), configMode); err != nil {
			return fail(ExitRuntimeLayout, "write %s: %v", n, err)
		}
	}
	return nil
}
