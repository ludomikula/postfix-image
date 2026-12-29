#!/bin/sh
# Creates the host directories of the Postfix container with the owners and modes
# it checks at start. Run once as root, or in a container
# with rootless Docker (README):  ./prepare-host.sh /srv/mail
# queue and data may be mounted noexec on the host; this script mounts nothing.
# The owners of the socket directories are the UIDs of the peers that create the
# sockets; override them with PG_UID, MYSQL_UID, SQLITE_UID (the
# writer of the database), LMTP_UID, SASL_UID, MILTER_UID, POLICY_UID.
set -eu

POSTFIX_UID=10025
POSTFIX_GID=10025
POSTDROP_GID=10026
CLIENTS_GID=10030
SUBMISSION_GID=10031
STATS_GID=10032

BASE=${1:?usage: prepare-host.sh <base directory>}
QUEUE=$BASE/queue
DATA=$BASE/data
RUN=$BASE/run

dir() { # owner group mode path
  mkdir -p "$4"
  chown "$1:$2" "$4"
  chmod "$3" "$4"
}

dir 0 0 0755 "$QUEUE"
for name in active bounce corrupt defer deferred flush hold incoming private saved trace; do
  dir "$POSTFIX_UID" 0 0700 "$QUEUE/$name"
done
dir "$POSTFIX_UID" "$POSTDROP_GID" 0710 "$QUEUE/public"
dir "$POSTFIX_UID" "$POSTDROP_GID" 0730 "$QUEUE/maildrop"
dir 0 0 0755 "$QUEUE/pid"
dir 0 0 0755 "$QUEUE/pid/unix.clients"
dir 0 0 0755 "$QUEUE/pid/unix.submission"
dir 0 0 0755 "$QUEUE/pid/unix.stats"
# Access to the sockets Postfix creates is controlled by these directories.
dir "$POSTFIX_UID" "$CLIENTS_GID" 2710 "$QUEUE/public/clients"
dir "$POSTFIX_UID" "$SUBMISSION_GID" 2710 "$QUEUE/public/submission"
dir "$POSTFIX_UID" "$STATS_GID" 2710 "$QUEUE/public/stats"

dir "$POSTFIX_UID" "$POSTFIX_GID" 0700 "$DATA"

dir 0 0 0755 "$RUN"
dir "${PG_UID:-999}" "$POSTFIX_GID" 2750 "$RUN/pg"
dir "${MYSQL_UID:-999}" "$POSTFIX_GID" 2750 "$RUN/mysql"
dir "${SQLITE_UID:-1000}" "$POSTFIX_GID" 2750 "$RUN/sqlite"
dir "${LMTP_UID:-1000}" "$POSTFIX_GID" 2750 "$RUN/lmtp"
dir "${SASL_UID:-1000}" "$POSTFIX_GID" 2750 "$RUN/sasl"
dir "${MILTER_UID:-1500}" "$POSTFIX_GID" 2750 "$RUN/milter"
dir "${POLICY_UID:-1500}" "$POSTFIX_GID" 2750 "$RUN/policy"
