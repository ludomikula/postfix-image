package main

import (
	"fmt"
	"slices"
	"strings"
)

// What a protective parameter guards.
const (
	guardRelay     = "relay control"
	guardTLS       = "TLS"
	guardLogin     = "login"
	guardFilter    = "filtering"
	guardSmuggling = "smuggling protection"
	guardVRFY      = "VRFY protection"
	guardLocal     = "the block on local delivery"
)

type protective struct{ name, guard string }

// Parameters checked on every service that accepts mail.
var serverProtective = []protective{
	{"smtpd_relay_restrictions", guardRelay}, {"mynetworks", guardRelay}, {"smtpd_client_restrictions", guardRelay},
	{"smtpd_recipient_restrictions", guardRelay}, {"relay_domains", guardRelay},
	{"smtpd_reject_unlisted_recipient", guardRelay}, {"parent_domain_matches_subdomains", guardRelay},
	{"smtpd_sasl_auth_enable", guardLogin}, {"smtpd_sender_restrictions", guardLogin}, {"smtpd_sender_login_maps", guardLogin},
	{"smtpd_tls_auth_only", guardTLS}, {"smtpd_tls_security_level", guardTLS}, {"smtpd_tls_wrappermode", guardTLS},
	{"smtpd_tls_protocols", guardTLS}, {"smtpd_tls_mandatory_protocols", guardTLS},
	{"smtpd_milters", guardFilter}, {"milter_default_action", guardFilter},
	{"smtpd_forbid_bare_newline", guardSmuggling}, {"smtpd_forbid_bare_newline_exclusions", guardSmuggling},
	{"smtpd_forbid_unauth_pipelining", guardSmuggling},
	{"disable_vrfy_command", guardVRFY},
	{"mydestination", guardLocal}, {"local_transport", guardLocal},
}

// Parameters checked on every service that sends mail.
var clientProtective = []protective{
	{"smtp_tls_security_level", guardTLS}, {"smtp_dns_support_level", guardTLS}, {"smtp_tls_protocols", guardTLS}, {"smtp_tls_mandatory_protocols", guardTLS},
	{"lmtp_tls_protocols", guardTLS}, {"lmtp_tls_mandatory_protocols", guardTLS},
	{"smtp_sasl_security_options", guardTLS}, {"smtp_sasl_tls_security_options", guardTLS},
	{"smtp_sasl_tls_verified_security_options", guardTLS},
}

var proxyProtective = []protective{{"tlsproxy_tls_protocols", guardTLS}, {"tlsproxy_tls_mandatory_protocols", guardTLS}}

// Parameters that are read for certificates and the healthcheck.
var otherParameters = []string{
	"myhostname", "postscreen_dnsbl_sites", "inet_protocols", "inet_interfaces", "queue_directory", "data_directory",
	"smtpd_tls_chain_files", "smtpd_tls_cert_file", "smtpd_tls_key_file", "smtpd_tls_eccert_file", "smtpd_tls_eckey_file",
	"tlsproxy_tls_chain_files", "tlsproxy_tls_cert_file", "tlsproxy_tls_key_file", "tlsproxy_tls_eccert_file", "tlsproxy_tls_eckey_file",
	"tlsproxy_tls_security_level",
}

func wantedParameters() []string {
	var names []string
	for _, list := range [][]protective{serverProtective, clientProtective, proxyProtective} {
		for _, p := range list {
			names = append(names, p.name)
		}
	}
	return append(names, otherParameters...)
}

var harmlessSuffixes = []string{"_timeout", "_time_limit", "_delay", "_loglevel", "_log_level", "_backoff_time", "_process_limit", "_concurrency_limit"}

var harmlessNames = []string{"debug_peer_level", "debug_peer_list", "smtpd_banner", "syslog_name", "milter_macro_daemon_name"}

func harmless(name string) bool {
	return slices.Contains(harmlessNames, name) || slices.ContainsFunc(harmlessSuffixes, func(s string) bool { return strings.HasSuffix(name, s) })
}

func isProtective(name string) bool {
	return slices.ContainsFunc(slices.Concat(serverProtective, clientProtective, proxyProtective),
		func(p protective) bool { return p.name == name })
}

// stricter reports the changes that are known to tighten a default.
func stricter(name, base, value string) bool {
	switch {
	case strings.HasSuffix(name, "_protocols"):
		return value == ">=TLSv1.3" || value == "TLSv1.3"
	case name == "smtpd_tls_security_level":
		return value == "encrypt"
	case name == "smtp_tls_security_level":
		if base == "dane" { // secure would trust a certificate authority instead of the TLSA record
			return value == "dane-only"
		}
		return value == "secure" || (base == "may" && (value == "encrypt" || value == "verify" || value == "dane-only"))
	case name == "smtp_dns_support_level":
		return value == "dnssec"
	case name == "milter_default_action":
		return value == "reject"
	case name == "smtpd_tls_auth_only", name == "disable_vrfy_command", name == "smtpd_forbid_unauth_pipelining", name == "smtpd_reject_unlisted_recipient":
		return value == "yes"
	case name == "smtpd_sasl_auth_enable":
		return value == "no"
	case name == "mynetworks":
		return value == ""
	}
	return false
}

func protectiveFor(s service) []protective {
	switch s.command {
	case "smtpd":
		return serverProtective
	case "smtp", "lmtp":
		return clientProtective
	case "tlsproxy":
		return proxyProtective
	}
	return nil
}

// protectionWarnings compares the effective settings of every listener with what
// the image would have used without overrides.
func protectionWarnings(base, got effective) []string {
	var out []string
	find := func(id string) (service, bool) {
		for _, s := range base.services {
			if s.id() == id {
				return s, true
			}
		}
		return service{}, false
	}
	for _, s := range got.services {
		ref, known := find(s.id())
		if known && ref.command != s.command {
			out = append(out, fmt.Sprintf("%s: program changed by override, effect not checked", s.id()))
		}
		if !known {
			out = append(out, fmt.Sprintf("%s: added service, protection not guaranteed", s.id()))
			// An added listener is held to what port 25 does.
			if ref, known = find("smtpd/pass"); !known || s.command != "smtpd" {
				continue
			}
		}
		for _, p := range protectiveFor(s) {
			was, now := base.get(ref, p.name), got.get(s, p.name)
			if was != now && !stricter(p.name, was, now) {
				out = append(out, fmt.Sprintf("%s: %s may weaken %s", s.id(), p.name, p.guard))
			}
		}
	}
	for _, s := range base.services {
		if !slices.ContainsFunc(got.services, func(g service) bool { return g.id() == s.id() }) {
			out = append(out, fmt.Sprintf("%s: service removed by override", s.id()))
		}
	}
	return out
}

// uncheckedWarnings names every other overridden setting. Values are not shown.
func uncheckedWarnings(o overrides) []string {
	var names []string
	for _, e := range o.main {
		names = append(names, e.key)
	}
	for _, e := range o.master {
		f := fields(strings.ReplaceAll(e.text, "\n", " "))
		for i := 8; i+1 < len(f); i++ {
			if f[i] == "-o" {
				name, _, _ := strings.Cut(ungroup(f[i+1]), "=")
				names = append(names, strings.TrimSpace(name))
			}
		}
	}
	slices.Sort(names)
	var out []string
	for _, n := range slices.Compact(names) {
		if !isProtective(n) && !harmless(n) {
			out = append(out, n+" changed by override, effect not checked")
		}
	}
	return out
}
