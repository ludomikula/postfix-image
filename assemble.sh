#!/bin/sh
# Copies into $1 exactly what the runtime image holds. Runs in the build only.
set -eu
ROOT=$1

# Postfix daemons. local, virtual, pipe, spawn, pickup, flush, verify, discard,
# qmqpd and every script are left out on purpose.
DAEMONS="master smtpd postscreen tlsproxy dnsblog cleanup qmgr tlsmgr trivial-rewrite
         bounce proxymap smtp lmtp showq error anvil scache postlogd"

mkdir -p "$ROOT"/etc/postfix "$ROOT"/etc/ssl/certs "$ROOT"/usr/sbin "$ROOT"/usr/libexec/postfix \
  "$ROOT"/usr/lib/postfix "$ROOT"/usr/lib/sasl2 "$ROOT"/usr/lib/mariadb/plugin "$ROOT"/usr/share/postfix-meta "$ROOT"/usr/share/icu \
  "$ROOT"/var/spool/postfix "$ROOT"/var/lib/postfix "$ROOT"/run/secrets "$ROOT"/override \
  "$ROOT"/lib/apk/db

for d in $DAEMONS; do cp -a /usr/libexec/postfix/"$d" "$ROOT"/usr/libexec/postfix/; done
cp -a /usr/sbin/postconf "$ROOT"/usr/sbin/
cp -a /usr/lib/postfix/*.so* "$ROOT"/usr/lib/postfix/
cp -a /etc/postfix/dynamicmaps.cf "$ROOT"/usr/share/postfix-meta/
if [ -d /etc/postfix/dynamicmaps.cf.d ]; then cp -a /etc/postfix/dynamicmaps.cf.d "$ROOT"/usr/share/postfix-meta/; fi
# Loaded at run time for the relay login, so ldd does not list it.
cp -a /usr/lib/sasl2/libplain.so* "$ROOT"/usr/lib/sasl2/

# MySQL login methods, also loaded at run time. mysql_clear_password and dialog,
# which hand the server the password as it is, are left out on purpose.
for p in caching_sha2_password sha256_password client_ed25519 parsec; do
  cp -a /usr/lib/mariadb/plugin/"$p".so "$ROOT"/usr/lib/mariadb/plugin/
done

# Every shared library the copied binaries need, at the path it is loaded from.
for f in "$ROOT"/usr/sbin/postconf "$ROOT"/usr/libexec/postfix/* "$ROOT"/usr/lib/postfix/*.so* "$ROOT"/usr/lib/sasl2/*.so* "$ROOT"/usr/lib/mariadb/plugin/*.so; do
  ldd "$f" 2>/dev/null | grep -oE '/[^ ]+' || true
done | sort -u | while read -r lib; do
  case "$lib" in "$ROOT"/*|/usr/lib/postfix/*) continue ;; esac
  mkdir -p "$ROOT$(dirname "$lib")"
  cp -L "$lib" "$ROOT$lib"
done

cp -a /usr/share/icu/. "$ROOT"/usr/share/icu/
find "$ROOT"/usr/share "$ROOT"/etc -type f -exec chmod 0644 {} +
cp /etc/ssl/certs/ca-certificates.crt "$ROOT"/etc/ssl/certs/
cp /etc/os-release "$ROOT"/etc/os-release
grep -E '^(root|postfix|nobody):' /etc/passwd > "$ROOT"/etc/passwd
grep -E '^(root|postfix|postdrop|mail-clients|mail-submission|mail-stats|nobody|nogroup):' /etc/group > "$ROOT"/etc/group

# The package database, pruned to the packages whose files were copied, so that a
# scanner sees what is in the image.
find "$ROOT" -type f -o -type l | sed "s|^$ROOT||" | while read -r p; do
  apk info --who-owns "$p" 2>/dev/null | sed -n 's/.* is owned by //p'
done | sort -u > /tmp/owners
awk 'NR==FNR { want[$0]=1; next }
     /^P:/ { name=substr($0,3) } /^V:/ { ver=substr($0,3) }
     /^$/ { if ((name "-" ver) in want) print rec; rec=""; next }
     { rec = rec $0 "\n" }' /tmp/owners /lib/apk/db/installed > "$ROOT"/lib/apk/db/installed
