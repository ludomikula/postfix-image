package main

import (
	"errors"
	"io/fs"
	"os"
	"path/filepath"
	"regexp"
	"slices"
	"strings"
)

// entry is one logical line of main.cf or master.cf with its continuation lines.
type entry struct {
	key  string // parameter name, or "service type"
	text string // the entry as written
	line int    // first line in the file it came from
}

var parameterName = regexp.MustCompile(`^[A-Za-z0-9_./-]+$`)

// logicalEntries splits a Postfix table file into entries. A line that starts
// with white space continues the previous one; blank and comment lines are
// skipped.
func logicalEntries(content string) []entry {
	var out []entry
	for i, line := range strings.Split(content, "\n") {
		trimmed := strings.TrimSpace(line)
		if trimmed == "" || strings.HasPrefix(trimmed, "#") {
			continue
		}
		if (line[0] == ' ' || line[0] == '\t') && len(out) > 0 {
			out[len(out)-1].text += "\n" + strings.TrimRight(line, " \t\r")
			continue
		}
		out = append(out, entry{text: strings.TrimRight(line, " \t\r"), line: i + 1})
	}
	return out
}

func parseMain(content string) ([]entry, error) {
	list := logicalEntries(content)
	for i := range list {
		name, _, found := strings.Cut(list[i].text, "=")
		name = strings.TrimSpace(name)
		if !found || !parameterName.MatchString(name) {
			// The text is not shown: it can hold a credential.
			return nil, fail(ExitPostfixRejected, "override main.cf line %d: not 'name = value'", list[i].line)
		}
		list[i].key = name
	}
	return lastWins(list), nil
}

func parseMaster(content string) ([]entry, error) {
	list := logicalEntries(content)
	for i := range list {
		// The columns may continue on indented lines.
		f := strings.Fields(list[i].text)
		if len(f) < 8 {
			return nil, fail(ExitPostfixRejected, "override master.cf line %d: a service line needs eight fields", list[i].line)
		}
		list[i].key = f[0] + " " + f[1]
	}
	return lastWins(list), nil
}

// lastWins drops all but the last entry of each key, as Postfix would.
func lastWins(list []entry) []entry {
	var out []entry
	for i, e := range list {
		if !slices.ContainsFunc(list[i+1:], func(o entry) bool { return o.key == e.key }) {
			out = append(out, e)
		}
	}
	return out
}

// merge returns the defaults without the overridden entries, followed by the overrides.
func merge(defaults, overrides []entry) string {
	var b strings.Builder
	for _, d := range defaults {
		if !slices.ContainsFunc(overrides, func(o entry) bool { return o.key == d.key }) {
			b.WriteString(d.text + "\n")
		}
	}
	for _, o := range overrides {
		b.WriteString(o.text + "\n")
	}
	return b.String()
}

// overrides are the mounted files. Either may be absent.
type overrides struct {
	main, master []entry
}

func loadOverrides(dir string) (overrides, error) {
	var o overrides
	read := func(name string, parse func(string) ([]entry, error)) ([]entry, error) {
		b, err := os.ReadFile(filepath.Join(dir, name))
		if errors.Is(err, fs.ErrNotExist) {
			return nil, nil
		}
		if err != nil {
			return nil, fail(ExitRuntimeLayout, "cannot read override %s: %v", name, err)
		}
		return parse(string(b))
	}
	var err error
	if o.main, err = read("main.cf", parseMain); err != nil {
		return o, err
	}
	o.master, err = read("master.cf", parseMaster)
	return o, err
}
