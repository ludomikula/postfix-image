package main

import (
	"net"
	"net/netip"
	"net/url"
	"path"
	"regexp"
	"slices"
	"strconv"
	"strings"
)

// Environment variable names.
const (
	envHostname         = "POSTFIX_HOSTNAME"
	envPostmaster       = "POSTFIX_POSTMASTER"
	envDBURI            = "POSTFIX_DB_URI"
	envLMTPTarget       = "POSTFIX_LMTP_TARGET"
	envMilterTarget     = "POSTFIX_MILTER_TARGET"
	envSubmission       = "POSTFIX_SUBMISSION"
	envSASLTarget       = "POSTFIX_SASL_TARGET"
	envPolicyTarget     = "POSTFIX_POLICY_TARGET"
	envSubmissionSocket = "POSTFIX_SUBMISSION_SOCKET"
	envServiceSocket    = "POSTFIX_SERVICE_SOCKET"
	envStatsSocket      = "POSTFIX_STATS_SOCKET"
	envServiceAddr      = "POSTFIX_SERVICE_ADDR"
	envServiceClients   = "POSTFIX_SERVICE_CLIENTS"
	envServiceNetwork   = "POSTFIX_SERVICE_NETWORK"
	envRelayhost        = "POSTFIX_RELAYHOST"
	envRelayTLSLevel    = "POSTFIX_RELAY_TLS_LEVEL"
	envRelayPassword    = "POSTFIX_RELAY_PASSWORD_FILE"
	envRelayCA          = "POSTFIX_RELAY_CA_FILE"
	envTLSChain         = "POSTFIX_TLS_CHAIN_FILE"
	envDNSBLSites       = "POSTFIX_DNSBL_SITES"
	envDNSBLThreshold   = "POSTFIX_DNSBL_THRESHOLD"
	envAccessFile       = "POSTFIX_POSTSCREEN_ACCESS_FILE"
	envQueueLifetime    = "POSTFIX_QUEUE_LIFETIME"
	envSizeLimit        = "POSTFIX_MESSAGE_SIZE_LIMIT"
	envRateConn         = "POSTFIX_RATE_CONN_PER_MIN"
	envRateMsg          = "POSTFIX_RATE_MSG_PER_MIN"
	envRateRcpt         = "POSTFIX_RATE_RCPT_PER_MIN"
	envRateAuth         = "POSTFIX_RATE_AUTH_PER_MIN"
	envInetProtocols    = "POSTFIX_INET_PROTOCOLS"
)

// Defaults.
const (
	defaultDNSBLSites     = "psbl.surriel.com=127.0.0.2*2 bl.spamcop.net=127.0.0.2*2"
	defaultDNSBLThreshold = "3"
	defaultRelayTLSLevel  = "verify"
	defaultTLSChain       = "/run/secrets/tls/chain.pem"
	defaultCAFile         = "/etc/ssl/certs/ca-certificates.crt"
	defaultQueueLifetime  = "7d"
	defaultSizeLimit      = "26214400"
	defaultRateConn       = "30"
	defaultRateMsg        = "60"
	defaultRateRcpt       = "120"
	defaultRateAuth       = "10"
	defaultInetProtocols  = "ipv4"
	databasePassfile      = "/run/secrets/pgpass"
	databaseTimeout       = "5"
	switchOn              = "on"
	switchOff             = "off"
)

// Settings holds the validated environment.
type Settings struct {
	Hostname         string
	Postmaster       string
	DBURI            string // as used in the lookup files, with passfile added
	LMTPTarget       string
	MilterTarget     string
	Submission       bool
	SASLTarget       string
	PolicyTarget     string
	SubmissionSocket bool
	ServiceSocket    bool
	StatsSocket      bool
	ServiceAddr      netip.Addr
	ServiceClients   []netip.Addr
	ServiceNetwork   string
	Relayhost        string
	RelayTLSLevel    string
	RelayPassword    string
	RelayCA          string
	TLSChain         string
	DNSBLSites       []string
	DNSBLThreshold   int
	AccessFile       string
	QueueLifetime    string
	SizeLimit        int
	RateConn         int
	RateMsg          int
	RateRcpt         int
	RateAuth         int
	InetProtocols    []string
}

// ServiceListener reports whether the trusted TCP listener on port 2525 is configured.
func (s *Settings) ServiceListener() bool { return s.ServiceAddr.IsValid() }

// LookupEnv is os.LookupEnv, replaceable in tests.
type LookupEnv func(string) (string, bool)

var (
	hostnamePattern = regexp.MustCompile(`^([A-Za-z0-9]([A-Za-z0-9-]{0,61}[A-Za-z0-9])?\.)+[A-Za-z0-9]([A-Za-z0-9-]{0,61}[A-Za-z0-9])?$`)
	addressPattern  = regexp.MustCompile(`^[a-z0-9._+=-]+@([a-z0-9]([a-z0-9-]{0,61}[a-z0-9])?\.)+[a-z0-9]([a-z0-9-]{0,61}[a-z0-9])?$`)
	networkPattern  = regexp.MustCompile(`^[a-z0-9][a-z0-9_.-]*$`)
	hostPattern     = regexp.MustCompile(`^[A-Za-z0-9_.-]+$`)
	filePattern     = regexp.MustCompile(`^/[A-Za-z0-9_./-]+$`)
	durationPattern = regexp.MustCompile(`^[1-9][0-9]*[smhdw]$`)
	dnsblPattern    = regexp.MustCompile(`^[A-Za-z0-9.-]+(=[0-9.\[\];]+)?(\*[0-9]+)?$`)
)

// loadSettings reads and validates every variable. The first problem is returned.
func loadSettings(lookup LookupEnv) (*Settings, error) {
	get := func(name string) string { v, _ := lookup(name); return v }
	withDefault := func(name, def string) string {
		if v := get(name); v != "" {
			return v
		}
		return def
	}
	s := &Settings{}

	for _, name := range allVariables() {
		if v, ok := lookup(name); ok && strings.ContainsAny(v, "\r\n$\x00") {
			return nil, fail(ExitInvalidValue, "%s: line breaks and '$' are not allowed", name)
		}
	}
	for _, name := range []string{envHostname, envPostmaster, envDBURI, envLMTPTarget, envMilterTarget} {
		if get(name) == "" {
			return nil, fail(ExitMissingVariable, "%s is required", name)
		}
	}

	s.Hostname = get(envHostname)
	if !hostnamePattern.MatchString(s.Hostname) {
		return nil, fail(ExitInvalidValue, "%s: not a full host name", envHostname)
	}
	s.Postmaster = get(envPostmaster)
	if !addressPattern.MatchString(s.Postmaster) {
		return nil, fail(ExitInvalidValue, "%s: not a lower-case mail address", envPostmaster)
	}
	var err error
	if s.DBURI, err = databaseURI(get(envDBURI)); err != nil {
		return nil, err
	}

	switches := []struct {
		name, def string
		dest      *bool
	}{
		{envSubmission, switchOn, &s.Submission},
		{envSubmissionSocket, switchOff, &s.SubmissionSocket},
		{envServiceSocket, switchOff, &s.ServiceSocket},
		{envStatsSocket, switchOff, &s.StatsSocket},
	}
	for _, sw := range switches {
		switch withDefault(sw.name, sw.def) {
		case switchOn:
			*sw.dest = true
		case switchOff:
			*sw.dest = false
		default:
			return nil, fail(ExitInvalidValue, "%s: must be on or off", sw.name)
		}
	}
	if (s.Submission || s.SubmissionSocket) && get(envSASLTarget) == "" {
		return nil, fail(ExitMissingVariable, "%s is required when a submission listener is on", envSASLTarget)
	}

	targets := []struct {
		name string
		dest *string
	}{
		{envLMTPTarget, &s.LMTPTarget},
		{envMilterTarget, &s.MilterTarget},
		{envSASLTarget, &s.SASLTarget},
		{envPolicyTarget, &s.PolicyTarget},
	}
	for _, t := range targets {
		v := get(t.name)
		if v != "" && !validTarget(v) {
			return nil, fail(ExitInvalidValue, "%s: must be inet:host:port or unix:/absolute/path", t.name)
		}
		*t.dest = v
	}

	if err := loadServiceGroup(s, get); err != nil {
		return nil, err
	}

	s.Relayhost = get(envRelayhost)
	if s.Relayhost != "" && !validRelayhost(s.Relayhost) {
		return nil, fail(ExitInvalidValue, "%s: must be [host]:port or host:port", envRelayhost)
	}
	s.RelayTLSLevel = withDefault(envRelayTLSLevel, defaultRelayTLSLevel)
	if s.RelayTLSLevel != "verify" && s.RelayTLSLevel != "secure" {
		return nil, fail(ExitInvalidValue, "%s: must be verify or secure", envRelayTLSLevel)
	}
	files := []struct {
		name, def string
		dest      *string
	}{
		{envRelayPassword, "", &s.RelayPassword},
		{envRelayCA, defaultCAFile, &s.RelayCA},
		{envTLSChain, defaultTLSChain, &s.TLSChain},
		{envAccessFile, "", &s.AccessFile},
	}
	for _, f := range files {
		v := withDefault(f.name, f.def)
		if v != "" && !filePattern.MatchString(v) {
			return nil, fail(ExitInvalidValue, "%s: must be an absolute path without spaces", f.name)
		}
		*f.dest = v
	}
	if s.RelayPassword != "" && s.Relayhost == "" {
		return nil, fail(ExitMissingVariable, "%s is required with %s", envRelayhost, envRelayPassword)
	}

	// An explicitly empty list means no blocklists; an unset one means the default.
	sites, set := lookup(envDNSBLSites)
	if !set {
		sites = defaultDNSBLSites
	}
	s.DNSBLSites = strings.Fields(strings.ReplaceAll(sites, ",", " "))
	for _, site := range s.DNSBLSites {
		if !dnsblPattern.MatchString(site) {
			return nil, fail(ExitInvalidValue, "%s: %q is not domain[=filter][*weight]", envDNSBLSites, site)
		}
	}

	numbers := []struct {
		name, def string
		min       int
		dest      *int
	}{
		{envDNSBLThreshold, defaultDNSBLThreshold, 1, &s.DNSBLThreshold},
		{envSizeLimit, defaultSizeLimit, 1, &s.SizeLimit},
		{envRateConn, defaultRateConn, 0, &s.RateConn},
		{envRateMsg, defaultRateMsg, 0, &s.RateMsg},
		{envRateRcpt, defaultRateRcpt, 0, &s.RateRcpt},
		{envRateAuth, defaultRateAuth, 0, &s.RateAuth},
	}
	for _, n := range numbers {
		v, err := strconv.Atoi(withDefault(n.name, n.def))
		if err != nil || v < n.min {
			return nil, fail(ExitInvalidValue, "%s: must be a whole number, at least %d", n.name, n.min)
		}
		*n.dest = v
	}
	s.QueueLifetime = withDefault(envQueueLifetime, defaultQueueLifetime)
	if !durationPattern.MatchString(s.QueueLifetime) {
		return nil, fail(ExitInvalidValue, "%s: must be a number followed by s, m, h, d or w", envQueueLifetime)
	}

	s.InetProtocols = strings.Fields(strings.ReplaceAll(withDefault(envInetProtocols, defaultInetProtocols), ",", " "))
	for _, p := range s.InetProtocols {
		if p != "ipv4" && p != "ipv6" && !(p == "all" && len(s.InetProtocols) == 1) {
			return nil, fail(ExitInvalidValue, "%s: must be ipv4, ipv6, both, or all", envInetProtocols)
		}
	}
	if len(s.InetProtocols) == 0 {
		return nil, fail(ExitInvalidValue, "%s: is empty", envInetProtocols)
	}
	return s, nil
}

func allVariables() []string {
	return []string{envHostname, envPostmaster, envDBURI, envLMTPTarget, envMilterTarget, envSubmission,
		envSASLTarget, envPolicyTarget, envSubmissionSocket, envServiceSocket, envStatsSocket, envServiceAddr,
		envServiceClients, envServiceNetwork, envRelayhost, envRelayTLSLevel, envRelayPassword, envRelayCA,
		envTLSChain, envDNSBLSites, envDNSBLThreshold, envAccessFile, envQueueLifetime, envSizeLimit,
		envRateConn, envRateMsg, envRateRcpt, envRateAuth, envInetProtocols}
}

// loadServiceGroup reads the three variables of the trusted listener. All or none.
func loadServiceGroup(s *Settings, get func(string) string) error {
	addr, clients, network := get(envServiceAddr), get(envServiceClients), get(envServiceNetwork)
	if addr == "" && clients == "" && network == "" {
		return nil
	}
	if addr == "" || clients == "" || network == "" {
		return fail(ExitMissingVariable, "set all of %s, %s and %s, or none", envServiceAddr, envServiceClients, envServiceNetwork)
	}
	a, err := netip.ParseAddr(addr)
	if err != nil || a.Zone() != "" || !a.IsPrivate() {
		return fail(ExitInvalidValue, "%s: must be one private IP address of this container", envServiceAddr)
	}
	s.ServiceAddr = a
	for _, c := range strings.Fields(strings.ReplaceAll(clients, ",", " ")) {
		ca, err := netip.ParseAddr(c)
		if err != nil || ca.Zone() != "" || ca.IsUnspecified() {
			return fail(ExitInvalidValue, "%s: only single addresses are allowed, no ranges or names", envServiceClients)
		}
		if !slices.Contains(s.ServiceClients, ca) {
			s.ServiceClients = append(s.ServiceClients, ca)
		}
	}
	if len(s.ServiceClients) == 0 {
		return fail(ExitMissingVariable, "%s holds no address", envServiceClients)
	}
	if !networkPattern.MatchString(network) {
		return fail(ExitInvalidValue, "%s: must be a lower-case Docker network name", envServiceNetwork)
	}
	s.ServiceNetwork = network
	return nil
}

// databaseURI refuses a password in the URI, which Postfix would log, and adds
// the password file and a connect timeout.
func databaseURI(raw string) (string, error) {
	u, err := url.Parse(raw)
	// The parse error is not shown: it can quote the whole URI.
	if err != nil || (u.Scheme != "postgresql" && u.Scheme != "postgres") || strings.ContainsAny(raw, " \t{}#") {
		return "", fail(ExitInvalidValue, "%s: not a postgresql:// URI", envDBURI)
	}
	if u.User == nil || u.User.Username() == "" {
		return "", fail(ExitInvalidValue, "%s: must name the database user", envDBURI)
	}
	if _, has := u.User.Password(); has {
		return "", fail(ExitInvalidValue, "%s: must not hold a password; use %s", envDBURI, databasePassfile)
	}
	q, err := url.ParseQuery(u.RawQuery)
	if err != nil {
		return "", fail(ExitInvalidValue, "%s: bad query part", envDBURI)
	}
	for key := range q {
		if k := strings.ToLower(key); k == "password" || k == "passfile" || k == "sslpassword" {
			return "", fail(ExitInvalidValue, "%s: %s is not allowed in the URI", envDBURI, k)
		}
	}
	if len(strings.Trim(u.Path, "/")) == 0 {
		return "", fail(ExitInvalidValue, "%s: must name the database", envDBURI)
	}
	extra := "passfile=" + databasePassfile
	if q.Get("connect_timeout") == "" {
		extra += "&connect_timeout=" + databaseTimeout
	}
	if u.RawQuery == "" {
		return raw + "?" + extra, nil
	}
	return raw + "&" + extra, nil
}

// validTarget accepts inet:host:port and unix:/absolute/path.
func validTarget(v string) bool {
	if rest, ok := strings.CutPrefix(v, "unix:"); ok {
		return filePattern.MatchString(rest) && path.Clean(rest) == rest
	}
	rest, ok := strings.CutPrefix(v, "inet:")
	if !ok {
		return false
	}
	return validHostPort(rest)
}

func validRelayhost(v string) bool { return validHostPort(v) }

func validHostPort(v string) bool {
	host, port, err := net.SplitHostPort(v)
	if err != nil {
		return false
	}
	n, err := strconv.Atoi(port)
	if err != nil || n < 1 || n > 65535 {
		return false
	}
	if _, err := netip.ParseAddr(host); err == nil {
		return true
	}
	return hostPattern.MatchString(host)
}
