package main

import (
	"errors"
	"fmt"
	"io"
	"io/fs"
	"net/url"
	"os"
	"path"
	"path/filepath"
	"regexp"
	"strings"
	"syscall"
)

// Lookup table types of Postfix. The lookup files are named after them.
const (
	typePostgreSQL = "pgsql"
	typeMySQL      = "mysql"
	typeSQLite     = "sqlite"
)

const (
	mysqlPort         = "3306"
	mysqlPasswordFile = "/run/secrets/mysql-password"
	mysqlClientFile   = "mysql-client.cnf"
	mysqlKeySocket    = "socket"
	mysqlKeyCA        = "ssl-ca"
	tmpfsMagic        = 0x01021994 // TMPFS_MAGIC of linux/magic.h
)

// SQLite file header: https://www.sqlite.org/fileformat.html#the_database_header
const (
	sqliteMagic     = "SQLite format 3\x00"
	sqliteWALOffset = 18 // "file format write version": 1 rollback journal, 2 WAL
	sqliteWAL       = 2
	sqliteShmSuffix = "-shm"

	noteNotWAL        = "%s is not in WAL mode: a write to it stops lookups for a minute or more; replace the file instead and send SIGHUP"
	noteWALUnreadable = "%s is in WAL mode but %s is not readable by user %d: lookups will fail"
	noteWALIncomplete = "%s is in WAL mode but %s is not there: lookups fail until a program opens the database, or the directory is not what is mounted"
)

// Database says where the accounts are, in the words of the lookup files.
type Database struct {
	Type     string
	URI      string // PostgreSQL: with password file and time limit
	Host     string // MySQL: inet:host:port or unix:/path
	User     string // MySQL
	Name     string // MySQL: database name
	Password string // MySQL: filled in by readPassword
	CAFile   string // MySQL over TCP
	Path     string // SQLite: the database file
}

// The five lookups. Each has one query file for every type.
var lookups = []string{"domains", "sender-domains", "mailboxes", "aliases", "sender-owners"}

// files lists the rendered files of the database.
func (d Database) files() []string {
	var names []string
	for _, l := range lookups {
		names = append(names, d.Type+"-"+l+".cf")
	}
	if d.Type == typeMySQL {
		names = append(names, mysqlClientFile)
	}
	return names
}

var databaseSchemes = map[string]func(raw string, u *url.URL) (Database, error){
	"postgresql": postgreSQL, "postgres": postgreSQL,
	"mysql":  mySQL,
	"sqlite": sqlite,
}

var sqlNamePattern = regexp.MustCompile(`^[A-Za-z0-9_.-]+$`)

// parseDatabase reads the URI and leaves everything but its form to the scheme.
func parseDatabase(raw string) (Database, error) {
	u, err := url.Parse(raw)
	// The parse error is not shown: it can quote the whole URI.
	if err != nil || strings.ContainsAny(raw, " \t{}#") || databaseSchemes[u.Scheme] == nil {
		return Database{}, fail(ExitInvalidValue, "%s: must start with postgresql://, mysql:// or sqlite:///", envDBURI)
	}
	return databaseSchemes[u.Scheme](raw, u)
}

// uriQuery refuses a password in the URI, which Postfix would log, then parses the
// query part.
func uriQuery(u *url.URL, passwordFile string) (url.Values, error) {
	if _, has := u.User.Password(); has {
		return nil, fail(ExitInvalidValue, "%s: must not hold a password; use %s", envDBURI, passwordFile)
	}
	q, err := url.ParseQuery(u.RawQuery)
	if err != nil {
		return nil, fail(ExitInvalidValue, "%s: bad query part", envDBURI)
	}
	return q, nil
}

// postgreSQL adds the password file and a connect timeout to the URI.
func postgreSQL(raw string, u *url.URL) (Database, error) {
	if u.User.Username() == "" {
		return Database{}, fail(ExitInvalidValue, "%s: must name the database user", envDBURI)
	}
	q, err := uriQuery(u, databasePassfile)
	if err != nil {
		return Database{}, err
	}
	for key := range q {
		if k := strings.ToLower(key); k == "password" || k == "passfile" || k == "sslpassword" {
			return Database{}, fail(ExitInvalidValue, "%s: %s is not allowed in the URI", envDBURI, k)
		}
	}
	if len(strings.Trim(u.Path, "/")) == 0 {
		return Database{}, fail(ExitInvalidValue, "%s: must name the database", envDBURI)
	}
	extra := "passfile=" + databasePassfile
	if q.Get("connect_timeout") == "" {
		extra += "&connect_timeout=" + databaseTimeout
	}
	separator := "&"
	if u.RawQuery == "" {
		separator = "?"
	}
	return Database{Type: typePostgreSQL, URI: raw + separator + extra}, nil
}

// mySQL accepts mysql://user@host[:port]/name[?ssl-ca=/file] and
// mysql://user@/name?socket=/path. Over TCP the server certificate is always
// verified; a UNIX socket is used without TLS.
func mySQL(_ string, u *url.URL) (Database, error) {
	d := Database{Type: typeMySQL, User: u.User.Username(), Name: strings.TrimPrefix(u.Path, "/")}
	if !sqlNamePattern.MatchString(d.User) || !sqlNamePattern.MatchString(d.Name) {
		return Database{}, fail(ExitInvalidValue, "%s: must be mysql://user@host/database", envDBURI)
	}
	q, err := uriQuery(u, mysqlPasswordFile)
	if err != nil {
		return Database{}, err
	}
	for key, values := range q {
		if key != mysqlKeySocket && key != mysqlKeyCA {
			return Database{}, fail(ExitInvalidValue, "%s: %q is not a known option", envDBURI, key)
		}
		if len(values) != 1 || !filePattern.MatchString(values[0]) || path.Clean(values[0]) != values[0] {
			return Database{}, fail(ExitInvalidValue, "%s: %s must be one absolute path", envDBURI, key)
		}
	}
	if socket := q.Get(mysqlKeySocket); socket != "" {
		if u.Host != "" || q.Has(mysqlKeyCA) {
			return Database{}, fail(ExitInvalidValue, "%s: %s excludes a host and %s", envDBURI, mysqlKeySocket, mysqlKeyCA)
		}
		d.Host = "unix:" + socket
		return d, nil
	}
	port := u.Port()
	if port == "" {
		port = mysqlPort
	}
	// Postfix turns "localhost" into the default socket, which is not in the
	// image, and does not understand [v6] addresses here.
	if !hostPattern.MatchString(u.Hostname()) || strings.EqualFold(u.Hostname(), "localhost") || !validHostPort(u.Hostname()+":"+port) {
		return Database{}, fail(ExitInvalidValue, "%s: needs a host name or IPv4 address, or ?%s=", envDBURI, mysqlKeySocket)
	}
	d.Host = "inet:" + u.Hostname() + ":" + port
	d.CAFile = defaultCAFile
	if ca := q.Get(mysqlKeyCA); ca != "" {
		d.CAFile = ca
	}
	return d, nil
}

// sqlite accepts sqlite:///absolute/path and nothing else.
func sqlite(raw string, u *url.URL) (Database, error) {
	if u.Host != "" || u.User != nil || raw != "sqlite://"+u.Path || !filePattern.MatchString(u.Path) || path.Clean(u.Path) != u.Path {
		return Database{}, fail(ExitInvalidValue, "%s: must be sqlite:///absolute/path", envDBURI)
	}
	return Database{Type: typeSQLite, Path: u.Path}, nil
}

// secretFile is the password file of the database, or empty.
func (d Database) secretFile(l layout) string {
	switch d.Type {
	case typePostgreSQL:
		return filepath.Join(l.secretsDir, filepath.Base(databasePassfile))
	case typeMySQL:
		return filepath.Join(l.secretsDir, filepath.Base(mysqlPasswordFile))
	}
	return ""
}

// readPassword fills in the MySQL password. Postfix cannot take it from a file:
// it passes an empty password to the client library, and the library reads its
// option file only for one that is absent (dict_mysql.c, mariadb_lib.c).
func (d *Database) readPassword(l layout) error {
	if d.Type != typeMySQL {
		return nil
	}
	file := d.secretFile(l)
	if err := checkSecret(file, l.postfixUID, l.postfixGID); err != nil {
		return err
	}
	b, err := os.ReadFile(file)
	if err != nil {
		return failAt(ExitSecretUnusable, file, "secret %s cannot be read", file)
	}
	password := strings.TrimSuffix(string(b), "\n")
	// Postfix would drop outer white space and end the value at a line break.
	if password == "" || strings.TrimSpace(password) != password || strings.ContainsAny(password, "\r\n\x00") {
		return fail(ExitSecretUnusable, "secret %s must hold one line without outer white space", file)
	}
	d.Password = password
	return nil
}

// onTmpfs says whether dir is on a tmpfs. A directory that does not exist yet will
// be created on the file system of the nearest one above it.
func onTmpfs(dir string) bool {
	var st syscall.Statfs_t
	err := syscall.Statfs(dir, &st)
	for errors.Is(err, fs.ErrNotExist) && dir != filepath.Dir(dir) {
		dir = filepath.Dir(dir)
		err = syscall.Statfs(dir, &st)
	}
	return err == nil && st.Type == tmpfsMagic
}

// checkPasswordTarget refuses to write the lookup files with the MySQL password
// anywhere but to a tmpfs. target gets the files, and the two directories below it
// get copies. It does not cover swap.
func checkPasswordTarget(d Database, target string, onTmpfs func(string) bool) error {
	if d.Type != typeMySQL {
		return nil
	}
	for _, dir := range []string{target, filepath.Join(target, preflight), filepath.Join(target, baselineDir)} {
		if !onTmpfs(dir) {
			return fail(ExitRuntimeLayout, "%s must be on a tmpfs: the database password is written there", dir)
		}
	}
	return nil
}

// checkSQLite requires a readable database file. It returns a warning if the
// journal mode does not fit the way Postfix reads it: without waiting for a lock
// and without writing beside it. It reads the file header only, so it cannot see
// whether anything writes to the file, whether a leftover -shm belongs to a
// running program, or whether the tables exist.
func checkSQLite(file string, uid, gid int) (string, error) {
	info, err := os.Stat(file)
	if err != nil || !info.Mode().IsRegular() || !readableBy(info, uid, gid) {
		return "", failAt(ExitSecretUnusable, file, "database %s is missing or not readable by user %d", file, uid)
	}
	if err := checkPath(file, uid, gid); err != nil {
		return "", err
	}
	f, err := os.Open(file)
	if err != nil {
		return "", failAt(ExitSecretUnusable, file, "database %s cannot be read", file)
	}
	defer f.Close()
	header := make([]byte, sqliteWALOffset+1)
	if _, err := io.ReadFull(f, header); err != nil || !strings.HasPrefix(string(header), sqliteMagic) {
		return "", fail(ExitSecretUnusable, "%s is not an SQLite database", file)
	}
	if header[sqliteWALOffset] != sqliteWAL {
		return fmt.Sprintf(noteNotWAL, file), nil
	}
	shm, err := os.Stat(file + sqliteShmSuffix)
	if err != nil {
		return fmt.Sprintf(noteWALIncomplete, file, filepath.Base(file)+sqliteShmSuffix), nil
	}
	if !readableBy(shm, uid, gid) {
		return fmt.Sprintf(noteWALUnreadable, file, filepath.Base(file)+sqliteShmSuffix, uid), nil
	}
	return "", nil
}
