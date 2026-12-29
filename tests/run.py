"""Test driver: builds the image, starts the peers and checks Postfix.

Every check prints the SMTP dialogue it relies on. Controls remove one guard to
show that a test can fail. Secrets are searched for in all output at the end.
"""

import os
import re
import select
import shutil
import subprocess
import sys
import time
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path

from findings import BLOCKING_SEVERITIES, accepted_findings, blocking_findings

HERE = Path(__file__).resolve().parent
IMAGE_DIR = HERE.parent
WORK = HERE / "work"
HOST = WORK / "host"
OVERRIDE = WORK / "override"
SECRETS = WORK / "secrets"
CERTS = WORK / "certs"

IMAGE = "postfix-image:test"
TOOLS_IMAGE = "postfix-image:tools"
DOCKER_HOST = os.environ.get("DOCKER_HOST") or "unix:///var/run/docker.sock"
PREBUILT = os.environ.get("NXT_PREBUILT") == "1"  # test IMAGE and TOOLS_IMAGE as they are
PYTHON = "python:3.14.11-alpine3.25@sha256:9d944bbbe74e157fd2489f44c5217fdf29c5edde90a11f1a99626570ae0ce193"
BUSYBOX_FROM = "alpine:3.25.1@sha256:deacde40308b959536d03736c06b3d40e090189155a25fe244ec5c606cf9dc2e"
TRIVY = "aquasec/trivy:0.77.0@sha256:6c905f47039ccead7e05e9c452b9a880e02d5a410d7eb6b70fa71fd9f7f54a36"
POSTFIX = "nxt-postfix"

NET_INT, NET_SUBMIT, NET_EXT = "nxtest-int", "nxtest-submit", "nxtest-ext"
ADDR = {NET_INT: "10.231.61.10", NET_SUBMIT: "10.231.62.10", NET_EXT: "10.231.63.10"}
GATEWAY_SUBMIT = "10.231.62.1"
TRUSTED_CLIENT = "10.231.62.20"
UNTRUSTED_CLIENT = "10.231.62.21"
DNS_ADDR = "10.231.61.53"
DANE_ADDR = "10.231.61.54"  # compose.yml: the resolver of t35
NET_PUB, PUB_ADDR, PUB_DNS = "nxtest-pub", "203.0.113.10", "203.0.113.53"
SHELL_IMAGE = "postfix-image:busybox"

LOGIN_PASSWORD = "test-login-password"
DB_PASSWORD = "test-db-password"
RELAY_PASSWORD = "test-relay-password"
MARKER = "MARKERinlineSecret"
TOKEN = "good-token-SECRETVALUE"
MYSQL_PASSWORD, LDAP_PASSWORD = "test-mysql-password", "test-ldap-password"  # compose.yml, ldap/slapd.conf
MYSQL_RO_PASSWORD = "test-ro # pw's \"x\""  # mysql/01-accounts.sql; the characters must survive the lookup file
SQLITE_DIR = "/run/mail-sqlite"  # in the sqlite service
MASKED = "password = (value not shown)"
NO_SASL = "fatal: no SASL authentication mechanisms"
NO_ANSWER = 60  # seconds in which a lookup without a time limit must not answer


@dataclass(frozen=True)
class Database:
    """How the tests reach one account database."""
    type: str            # Postfix lookup type, the prefix of the lookup files
    service: str         # Compose service
    tcp: str             # POSTFIX_DB_URI for each transport
    unix: str            # empty: there is one way only
    client: tuple        # command in the service that takes a statement as last argument


def mysql_server(service, client):
    return Database("mysql", service, f"mysql://postfix_ro@{service}:3306/mail?ssl-ca=/run/secrets/{service}-ca.crt",
                    "mysql://postfix_ro@/mail?socket=/run/mail/mysql/mysql.sock",
                    (client, "--socket=/run/mail-mysql/mysql.sock", "-uroot", "-ptest-superuser-password", "mail", "-e"))


DATABASES = {
    "postgresql": Database("pgsql", "postgres", "postgresql://postfix_ro@postgres:5432/mail",
                           "postgresql://postfix_ro@/mail?host=/run/mail/pg",
                           ("env", "PGPASSWORD=test-superuser-password", "psql", "-q", "-U", "postgres", "-d", "mail",
                            "-v", "ON_ERROR_STOP=1", "-c")),
    "mysql": mysql_server("mysql", "mysql"),
    "mariadb": mysql_server("mariadb", "mariadb"),
    "sqlite": Database("sqlite", "sqlite", "sqlite:///run/mail/sqlite/mail.db", "", ("python3", "-I", "/sqlite/database.py")),
}
DATABASE = os.environ.get("NXT_DATABASE", "postgresql")


def database():
    return DATABASES[DATABASE]


def sql(statement):
    compose("exec", "-T", database().service, *database().client, statement)

ANN, BOB = "ann@example.test", "bob@example.test"
OUTSIDE = "someone@remote.test"
CLIENTS_GID, SUBMISSION_GID, STATS_GID = "10030", "10031", "10032"
LONG_LOG_NAME = 5000  # far longer than any real log name
HUNG = "neither started nor exited"
CAPABILITIES = ["SETUID", "SETGID", "DAC_OVERRIDE"]
PIDS_LIMIT, MEMORY_LIMIT = "1024", "1536m"  # as in the README's Compose example; t33 compares them
OOM_ATTEMPTS = 3  # Docker can report a container killed for memory without saying so
TMPFS_ETC = "/etc/postfix:size=1m,mode=755,noexec,nosuid,nodev"

# A complaint of Postfix itself, under any syslog_name. Text that a server or client sent is not at this place in the
# line. Not covered: lines without one of the four words, and those of postfix-init.
COMPLAINT = re.compile(r"^(?:\w{3} [ \d]\d [\d:]{8} \S+ )?((?!postfix-init: )\S+: (?:warning|error|fatal|panic): .*)$", re.M)

TEST_SECRETS = (LOGIN_PASSWORD, DB_PASSWORD, RELAY_PASSWORD, MYSQL_PASSWORD, MYSQL_RO_PASSWORD, LDAP_PASSWORD, TOKEN, MARKER)
FAILURES = []
TRANSCRIPT = []
COMPLAINTS = []  # of the running test, from all its containers
# What differs between complaints of one kind: numbers, and queue ids. A long id has no vowels, and a z
# before its last part, which has none; a short one is hexadecimal.
VARYING = re.compile(r"\b[0-9B-DF-HJ-NP-TV-Zb-df-hj-np-tv-z]{10,}z[0-9B-DF-HJ-NP-TV-Zb-df-hj-np-tv-y]+\b|\b[0-9A-F]{10,}\b|\d+")
NEXT_EXT_IP = [100]


def say(text=""):
    print(text, flush=True)
    TRANSCRIPT.append(str(text))


def sh(*args, check=True, quiet=True, stdin=None):
    done = subprocess.run(args, capture_output=True, text=True, input=stdin, timeout=900)
    TRANSCRIPT.append(done.stdout + done.stderr)
    if check and done.returncode != 0:
        raise RuntimeError(f"{' '.join(args)}\n{done.stdout}\n{done.stderr}")
    if not quiet:
        say((done.stdout + done.stderr).rstrip())
    return done


def expect(condition, message):
    if condition:
        say(f"  ok   {message}")
    else:
        say(f"  FAIL {message}")
        FAILURES.append(message)


def compose(*args, **kw):
    return sh("docker", "compose", "-f", str(HERE / "compose.yml"), *args, **kw)


def as_root(script, *mounts):
    """Runs a shell script as root in the builder image, for chown and clean-up."""
    args = ["docker", "run", "--rm", "--network", "none", "-v", f"{WORK}:/work", *mounts, TOOLS_IMAGE, "sh", "-c", script]
    return sh(*args)


def make_certificate(path, name, days=5):
    """Writes a self-signed key and certificate. days=-1 gives an expired one."""
    key, cert, request, names = (f"{path}.{ext}" for ext in ("key", "crt", "csr", "ext"))
    sh("openssl", "req", "-newkey", "ec", "-pkeyopt", "ec_paramgen_curve:prime256v1", "-nodes", "-keyout", key,
       "-out", request, "-subj", f"/CN={name}")
    Path(names).write_text(f"subjectAltName=DNS:{name}\n")
    # "x509 -req" accepts a negative number of days, "req -x509" does not.
    sh("openssl", "x509", "-req", "-in", request, "-key", key, "-extfile", names, "-days", str(days), "-out", cert)
    Path(path).write_text(Path(key).read_text() + Path(cert).read_text())
    os.unlink(key)
    return cert


# ----- the Postfix container -------------------------------------------------

def base_env(transport):
    unix = transport == "unix"
    env = {
        "POSTFIX_HOSTNAME": "mx.example.test",
        "POSTFIX_POSTMASTER": ANN,
        "POSTFIX_DB_URI": database().unix if unix and database().unix else database().tcp,
        "POSTFIX_LMTP_TARGET": "unix:/run/mail/lmtp/lmtp.sock" if unix else "inet:dovecot:3124",
        "POSTFIX_MILTER_TARGET": "unix:/run/mail/milter/milter.sock" if unix else "inet:peers:9001",
        "POSTFIX_SASL_TARGET": "unix:/run/mail/sasl/auth.sock" if unix else "inet:dovecot:3659",
        "POSTFIX_POLICY_TARGET": "unix:/run/mail/policy/policy.sock" if unix else "inet:peers:9002",
        "POSTFIX_SERVICE_SOCKET": "on",
        "POSTFIX_SUBMISSION_SOCKET": "on",
        "POSTFIX_SERVICE_ADDR": ADDR[NET_SUBMIT],
        "POSTFIX_SERVICE_CLIENTS": TRUSTED_CLIENT,
        "POSTFIX_SERVICE_NETWORK": NET_SUBMIT,
        "POSTFIX_DNSBL_SITES": "dnsbl.test=127.0.0.[2..11]*3",
        # Many tests share a client address; t16 checks the limits themselves.
        "POSTFIX_RATE_CONN_PER_MIN": "1000",
        "POSTFIX_RATE_MSG_PER_MIN": "1000",
        "POSTFIX_RATE_RCPT_PER_MIN": "1000",
        "POSTFIX_RATE_AUTH_PER_MIN": "1000",
    }
    return env


TUNING = "minimal_backoff_time = 2s\nmaximal_backoff_time = 2s\nqueue_run_delay = 2s\n"


def set_override(main="", master=""):
    OVERRIDE.mkdir(exist_ok=True)
    (OVERRIDE / "main.cf").write_text(TUNING + main)
    target = OVERRIDE / "master.cf"
    if master:
        target.write_text(master)
    elif target.exists():
        target.unlink()


def run_args(env, mounts=None, caps=None, dns=DNS_ADDR, extra=(), etc=None, pids=PIDS_LIMIT, memory=MEMORY_LIMIT):
    args = ["--read-only", "--security-opt", "no-new-privileges", "--cap-drop", "ALL"]
    for cap in CAPABILITIES if caps is None else caps:
        args += ["--cap-add", cap]
    args += ["-v", f"{etc}:/etc/postfix"] if etc else ["--tmpfs", TMPFS_ETC]
    args += ["--pids-limit", pids, "--memory", memory, "--memory-swap", memory]
    args += ["--health-interval", "3s", "--health-retries", "2",
             "--health-start-period", "2s"]
    if dns:
        args += ["--dns", dns]
    default_mounts = {
        "/var/spool/postfix": f"{HOST}/queue",
        "/var/lib/postfix": f"{HOST}/data",
        "/override": f"{OVERRIDE}:ro",
        "/run/secrets": f"{SECRETS}:ro",
        "/run/mail/pg": f"{HOST}/run/pg:ro",
        "/run/mail/lmtp": f"{HOST}/run/lmtp:ro",
        "/run/mail/sasl": f"{HOST}/run/sasl:ro",
        "/run/mail/milter": f"{HOST}/run/milter:ro",
        "/run/mail/policy": f"{HOST}/run/policy:ro",
        "/run/mail/mysql": f"{HOST}/run/mysql:ro",
        "/run/mail/sqlite": f"{HOST}/run/sqlite:ro",
    }
    default_mounts.update(mounts or {})
    for inside, outside in default_mounts.items():
        if outside is not None:
            args += ["-v", outside.replace(":ro", "") + ":" + inside + (":ro" if outside.endswith(":ro") else "")]
    for name, value in env.items():
        args += ["-e", f"{name}={value}"]
    return args + list(extra)


def remove_postfix():
    sh("docker", "kill", POSTFIX, check=False)  # so that nothing is logged after the log was read
    if not stopped():
        expect(False, "Postfix stopped before its log was read")
    collect_complaints()
    sh("docker", "rm", "-f", POSTFIX, check=False)


def logs():
    done = sh("docker", "logs", POSTFIX, check=False)
    return done.stdout + done.stderr


def complaints(log, allowed=()):
    """Warnings, errors, fatal errors and panics of Postfix that no pattern allows."""
    return [line for line in COMPLAINT.findall(log) if not any(re.search(pattern, line) for pattern in allowed)]


def collect_complaints():
    """Reads the log of the container, if there is one. The log is also kept for the search for secrets."""
    found = sh("docker", "ps", "-aq", "--filter", f"name=^{POSTFIX}$", check=False)
    if found.returncode != 0:
        expect(False, f"the containers can be listed: docker ps ended with {found.returncode}")
    elif found.stdout.strip():
        done = sh("docker", "logs", POSTFIX, check=False)
        if done.returncode != 0:  # its output is not shown: it can hold what the log holds
            expect(False, f"the log of Postfix can be read: docker logs ended with {done.returncode}")
        else:
            COMPLAINTS.extend(complaints(done.stdout + done.stderr))


def judge_complaints(test):
    """Fails if the test made Postfix complain in a way that is not listed for it. Prints every kind once."""
    if os.environ.get("KEEP"):
        collect_complaints()
    else:
        remove_postfix()
    kinds = {}
    for line in complaints("\n".join(COMPLAINTS), EXPECTED_COMPLAINTS.get(test, ())):
        kinds.setdefault(VARYING.sub("N", line), []).append(line)
    for lines in kinds.values():
        shown = lines[0]
        for secret in TEST_SECRETS:
            shown = shown.replace(secret, "(secret)")
        say(f"    UNEXPECTED {test.__name__} {len(lines)} x {shown}")
    expect(not kinds, "nothing unexpected in Postfix's log")


def running():
    done = sh("docker", "inspect", "-f", "{{.State.Running}}", POSTFIX, check=False)
    return done.stdout.strip() == "true"


def stopped():
    """Whether docker says that Postfix does not run, or that there is no such container. A failed call says neither."""
    state = sh("docker", "inspect", "-f", "{{.State.Running}}", POSTFIX, check=False)
    if state.returncode == 0:
        return state.stdout.strip() == "false"
    found = sh("docker", "ps", "-aq", "--filter", f"name=^{POSTFIX}$", check=False)  # not right after a kill: ps lags
    return found.returncode == 0 and not found.stdout.strip()


def health():
    return sh("docker", "inspect", "-f", "{{.State.Health.Status}}", POSTFIX, check=False).stdout.strip()


def start_postfix(env, wait=True, image=IMAGE, command=(), **kw):
    remove_postfix()
    sh("docker", "create", "--name", POSTFIX, "--network", NET_INT, "--ip", ADDR[NET_INT],
       *run_args(env, **kw), image, *command)
    for network in (NET_SUBMIT, NET_EXT):
        sh("docker", "network", "connect", "--ip", ADDR[network], network, POSTFIX)
    sh("docker", "start", POSTFIX)
    if not wait:
        time.sleep(3)
        return
    deadline = time.time() + 40
    while time.time() < deadline:
        if "daemon started" in logs():
            time.sleep(0.5)
            return
        if not running():
            break
        time.sleep(0.3)
    raise RuntimeError("postfix did not start:\n" + logs())


def shell_image():
    """The image with busybox added, for checks that need a shell inside."""
    sh("docker", "build", "-q", "-t", SHELL_IMAGE, "-", stdin=f"FROM {BUSYBOX_FROM} AS b\nFROM {IMAGE}\n"
       "COPY --from=b /bin/busybox /bin/sh\nCOPY --from=b /bin/busybox /bin/busybox\n")
    return SHELL_IMAGE


def inside(script):
    """Runs a shell script in the running container, which must use SHELL_IMAGE."""
    return sh("docker", "exec", POSTFIX, "/bin/sh", "-c", script, check=False)


def restart_postfix(action=("restart",)):
    """Restarts the container and waits until master runs again."""
    before = logs().count("daemon started")
    sh("docker", *action, POSTFIX)
    if not wait_for(lambda: logs().count("daemon started") > before, 40):
        raise RuntimeError("postfix did not come back:\n" + logs()[-1500:])
    time.sleep(1)


def warnings_in_log():
    return [line for line in logs().splitlines() if "WARNING:" in line]


# ----- clients ----------------------------------------------------------------

class Dialogue:
    def __init__(self, text):
        self.text = text
        self.pairs = []
        command = "(greeting)"
        for line in text.splitlines():
            if line.startswith("C: "):
                command = line[3:]
            elif line.startswith("S: "):
                self.pairs.append((command, line[3:]))
                command = ""

    def replies(self, prefix):
        return [reply for command, reply in self.pairs if command.startswith(prefix)]

    def codes(self, prefix):
        return [reply.split(" | ")[-1][:3] for reply in self.replies(prefix)]

    def code(self, prefix):
        found = self.codes(prefix)
        return found[-1] if found else "none"

    def queued(self):
        return any(r.startswith("250") and "queued" in r for r in self.replies("<message>"))


def fresh_address():
    """postscreen remembers a client that passed, so new cases use new addresses."""
    NEXT_EXT_IP[0] = 101 + (NEXT_EXT_IP[0] - 100) % 27  # below the dynamic range
    return f"10.231.63.{NEXT_EXT_IP[0]}"


def client(network, target, *options, ip=None, name="nxt-client", docker=(), show=True):
    args = ["docker", "run", "--rm", "--name", name, "-v", f"{HERE}/client.py:/client.py:ro", *docker]
    if network:
        args += ["--network", network]
        if ip:
            args += ["--ip", ip]
    else:
        args += ["--network", "none"]
    for _ in range(5):
        done = sh(*args, PYTHON, "python3", "-I", "/client.py", target, *options, check=False)
        if "Address already in use" not in done.stderr:  # Docker still frees the address
            break
        time.sleep(1)
    text = done.stdout + done.stderr
    if show:
        say("\n".join("    " + line[:150] for line in text.splitlines()))
    return Dialogue(text)


def internet(*options, port=25, ip=None, **kw):
    return client(NET_EXT, f"{ADDR[NET_EXT]}:{port}", *options, ip=ip or fresh_address(), **kw)


def submit(port, user, *options, mechanism="plain", secret=None, **kw):
    secret = secret or (LOGIN_PASSWORD if mechanism == "plain" else TOKEN)
    tls = "wrap" if port == 465 else "start"
    return internet(f"tls={tls}", f"auth={mechanism}:{user}:{secret}", *options, port=port, **kw)


def submission_socket(*options, gid=SUBMISSION_GID, **kw):
    return client(None, "/sock/smtp.sock", *options,
                  docker=("--user", "2000:2000", "--group-add", gid, "-v", f"{HOST}/queue/public/submission:/sock"), **kw)


def services_socket(*options, gid=CLIENTS_GID, **kw):
    return client(None, "/sock/smtp.sock", *options,
                  docker=("--user", "2000:2000", "--group-add", gid, "-v", f"{HOST}/queue/public/clients:/sock"), **kw)


def service_tcp(*options, ip=TRUSTED_CLIENT, **kw):
    return client(NET_SUBMIT, f"{ADDR[NET_SUBMIT]}:2525", *options, ip=ip, **kw)


def hold(name, port, sender, *options):
    """Starts a client that holds SESSIONS sessions in the middle of DATA until it gets a line."""
    return subprocess.Popen(["docker", "run", "--rm", "-i", "--name", name, "--network", NET_EXT, "--ip", fresh_address(),
                             "-v", f"{HERE}/hold.py:/hold.py:ro", PYTHON, "python3", "-I", "/hold.py", f"{ADDR[NET_EXT]}:{port}",
                             str(SESSIONS), sender, BOB, *options],
                            stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)


def mailbox_text(user):
    done = sh("docker", "compose", "-f", str(HERE / "compose.yml"), "exec", "-T", "dovecot",
              "doveadm", "fetch", "-u", user, "text", "mailbox", "INBOX", "all", check=False)
    return done.stdout


def wait_for(predicate, seconds=40):
    deadline = time.time() + seconds
    while time.time() < deadline:
        if predicate():
            return True
        time.sleep(1)
    return False


def delivered(user, subject, seconds=40):
    return wait_for(lambda: f"Subject: {subject}" in mailbox_text(user), seconds)


def peer_log():
    return compose("logs", "--no-log-prefix", "peers").stdout


def received(recipient, seconds=30):
    return wait_for(lambda: any("RECEIVED" in line and f"<{recipient}>" in line for line in peer_log().splitlines()), seconds)


def queue_listing():
    args = ["docker", "run", "--rm", "--network", "none", "--volumes-from", POSTFIX, "-v", f"{OVERRIDE}:/o:ro",
            TOOLS_IMAGE, "sh", "-c", "postqueue -c /etc/postfix -j 2>/dev/null || find /var/spool/postfix/deferred /var/spool/postfix/active /var/spool/postfix/incoming -type f -exec basename {} \\;"]
    return sorted(sh(*args, check=False).stdout.split())


def queue_ids():
    done = as_root("find /work/host/queue/deferred /work/host/queue/active /work/host/queue/incoming -type f -exec basename {} \\;")
    return sorted(done.stdout.split())


def queued_for(recipient):
    """Whether a queue file still holds mail for this recipient."""
    done = as_root("cd /work/host/queue && grep -rl " + f"'{recipient}'" + " deferred active incoming || true")
    return bool(done.stdout.split())


def restart_stack(transport, **kw):
    set_override(kw.pop("main", ""), kw.pop("master", ""))
    env = base_env(transport)
    env.update(kw.pop("env", {}))
    for name in [n for n, v in env.items() if v is None]:
        del env[name]
    start_postfix(env, **kw)


# ----- tests ------------------------------------------------------------------

def t01(transport):
    """Internet mail reaches a mailbox and both targets of an alias, filtered."""
    restart_stack(transport)
    subject = f"t01-{transport}"
    d = internet(f"from={OUTSIDE}", f"to={ANN},info@other.test", f"body={subject}")
    expect(d.queued(), "accepted and queued")
    expect(re.search(r"queued as (?=\w*z)[0-9A-Za-z]{11,}", d.text), "with a long queue id")
    expect(delivered(ANN, subject) and delivered(BOB, subject), "delivered to the mailbox and both alias targets")
    text = mailbox_text(ANN)
    expect("X-Filtered: yes" in text, "milter header present")
    expect(f"\n{subject}\n" in text.replace("\r", ""), "body arrived unchanged")
    expect(f"\n{subject}-changed\n" not in text.replace("\r", ""), "control: a changed body does not match")


def t02(transport):
    """Login with PLAIN, OAUTHBEARER and XOAUTH2 on 587, 465 and the socket."""
    restart_stack(transport)

    def outside(listener, mechanism):
        return f"t02-{listener}-{mechanism}-{transport}@remote.test"
    for port in (587, 465):
        for mechanism in ("plain", "oauthbearer", "xoauth2"):
            d = submit(port, ANN, f"from={ANN}", f"to={BOB},{outside(port, mechanism)}", f"body=t02-{port}-{mechanism}-{transport}", mechanism=mechanism)
            expect(d.code("AUTH") == "235" and d.queued(), f"{port} {mechanism}: 235 and queued")
    for mechanism in ("plain", "oauthbearer", "xoauth2"):
        secret = LOGIN_PASSWORD if mechanism == "plain" else TOKEN
        d = submission_socket(f"auth={mechanism}:{ANN}:{secret}", f"from={ANN}", f"to={BOB},{outside('sock', mechanism)}", f"body=t02-sock-{mechanism}-{transport}")
        expect(d.code("AUTH") == "235" and d.queued(), f"submission socket {mechanism}: 235 and queued")
    expect(delivered(BOB, f"t02-587-plain-{transport}"), "local recipient got it")
    for listener, mechanism in [(p, m) for p in (587, 465) for m in ("plain", "oauthbearer", "xoauth2")] + [("sock", m) for m in ("plain", "oauthbearer", "xoauth2")]:
        expect(received(outside(listener, mechanism)), f"outside recipient of {listener} {mechanism} got it")
    d = submit(587, ANN, secret="wrong-password")
    expect(d.code("AUTH") in ("535", "454"), "wrong password refused")
    d = submit(465, ANN, mechanism="xoauth2", secret="bad-token")
    expect(d.code("AUTH") in ("535", "454") or d.code("<ack>") in ("535", "454"), "inactive token refused")
    restart_stack(transport, env={"POSTFIX_SUBMISSION": "off"})
    d = submission_socket(f"auth=plain:{ANN}:{LOGIN_PASSWORD}")
    expect(d.code("AUTH") == "235", "socket login works with POSTFIX_SUBMISSION=off")


def t03(transport):
    """Long OAuth tokens, inside AUTH and on a line of their own."""
    restart_stack(transport)
    for length in (3000, 8800):
        for ir in ("yes", "no"):
            d = submit(587, ANN, f"pad={length}", f"ir={ir}", mechanism="xoauth2")
            codes = d.codes("AUTH") + d.codes("<redacted>")
            expect("235" in codes, f"{length} byte token, initial response={ir}: 235")
    restart_stack(transport, master="587 inet n - n - - smtpd\n -o smtpd_tls_security_level=encrypt\n"
                  " -o smtpd_sasl_auth_enable=yes\n -o { smtpd_relay_restrictions = permit_sasl_authenticated, reject }\n")
    d = submit(587, ANN, "pad=3000", mechanism="xoauth2")
    expect("235" not in d.codes("AUTH"), "control: default line_length_limit refuses the token")


def t04(transport):
    """Services without a login: trusted TCP listener and the group socket."""
    restart_stack(transport)
    d = service_tcp("from=noreply@example.test", f"to={BOB},{OUTSIDE}", f"body=t04-tcp-{transport}")
    expect(d.queued(), "2525 from the listed address")
    d = services_socket("from=noreply@example.test", f"to={BOB},{OUTSIDE}", f"body=t04-sock-{transport}")
    expect(d.queued(), "services socket with the group")
    expect(delivered(BOB, f"t04-tcp-{transport}") and delivered(BOB, f"t04-sock-{transport}"), "delivered")
    d = service_tcp("from=noreply@example.test", f"to={BOB}", ip=UNTRUSTED_CLIENT)
    expect(d.code("RCPT") == "554", "unlisted address refused, even for a hosted recipient")
    d = services_socket(f"from=noreply@example.test", f"to={BOB}", gid="12345")
    expect("Permission denied" in d.text or "PermissionError" in d.text, "without the group: permission denied")


def t05(transport):
    """Relay without login is refused on every listener."""
    restart_stack(transport)
    d = internet("from=x@else.test", f"to={OUTSIDE}")
    expect(d.code("RCPT") == "554", "25: outside recipient refused")
    for port in (587, 465):
        for to in (OUTSIDE, BOB):
            d = internet("tls=" + ("wrap" if port == 465 else "start"), "from=x@else.test", f"to={to}", port=port)
            expect(d.code("RCPT") in ("554", "503", "530"), f"{port} without login: {to} refused ({d.code('RCPT')})")
    for to in (OUTSIDE, BOB):
        d = submission_socket("from=x@else.test", f"to={to}")
        expect(d.code("RCPT") in ("554", "503", "530"), f"submission socket without login: {to} refused")
    d = service_tcp("from=x@else.test", f"to={OUTSIDE}", ip=UNTRUSTED_CLIENT)
    expect(d.code("RCPT") == "554", "2525 from an unlisted address refused")
    restart_stack(transport, main="mynetworks = 0.0.0.0/0\nsmtpd_relay_restrictions = permit_mynetworks, reject_unauth_destination\n")
    d = internet("from=x@else.test", f"to={OUTSIDE}")
    expect(d.code("RCPT") == "250", "control: the override makes port 25 relay")
    expect(any("relay control" in w for w in warnings_in_log()), "control: the warning is printed")


def t06(transport):
    """Unknown, disabled and hostile recipients."""
    restart_stack(transport)
    cases = [(ANN, "250"), ("ANN@Example.TEST", "250"), ("nobody@example.test", "550"), ("gone@example.test", "550"),
             ("x@off.test", "554"), ("dead@other.test", "550"), ("x'OR'1'='1@example.test", "550"),
             ("josé@example.test", "550"), ('"ann "@example.test', "550"), ("jose@example.test", "250")]
    d = internet(f"from={OUTSIDE}", "to=" + ",".join(c[0] for c in cases))
    codes = d.codes("RCPT")
    for (recipient, want), got in zip(cases, codes):
        expect(got == want, f"{recipient}: {got}, expected {want}")
    expect(len(codes) == len(cases), "every recipient got a reply")


def t07(transport):
    """Who may use which sender address."""
    restart_stack(transport)
    for sender, want in ((ANN, "250"), (BOB, "553"), ("info@other.test", "250"), ("ungranted@other.test", "553"), ("", "554")):
        d = submit(587, ANN, f"from={sender}", f"to={BOB}")
        got = d.code("RCPT") if d.code("MAIL") == "250" else d.code("MAIL")
        expect(got == want, f"logged in as ann, sender <{sender}>: {got}, expected {want}")
    for sender, want in (("noreply@example.test", "250"), ("x@else.test", "554"), ("x@sub.example.test", "554"), ("", "554")):
        d = service_tcp(f"from={sender}", f"to={BOB}")
        expect(d.code("RCPT") == want, f"2525 sender <{sender}>: {d.code('RCPT')}, expected {want}")


def t07a(transport):
    """A forged From header is for the milter to refuse."""
    restart_stack(transport)
    for label, send in (("587", lambda *o: submit(587, ANN, *o)), ("465", lambda *o: submit(465, ANN, *o)),
                        ("socket", lambda *o: submission_socket(f"auth=plain:{ANN}:{LOGIN_PASSWORD}", *o))):
        d = send(f"from={ANN}", f"to={BOB}", f"hfrom={BOB}", "body=t07a-forged")
        expect(d.code("<message>") == "550", f"{label}: another user's From refused")
        d = send(f"from={ANN}", f"to={BOB}", "hfrom=info@other.test", "body=t07a-alias")
        expect(d.queued(), f"{label}: granted alias in From accepted")
        d = send(f"from={ANN}", f"to={BOB}", "hfrom=ungranted@other.test", "body=t07a-ungranted")
        expect(d.code("<message>") == "550", f"{label}: ungranted alias in From refused")
    (CERTS / "no-from-check").write_text("")
    try:
        d = submit(587, ANN, f"from={ANN}", f"to={BOB}", f"hfrom={BOB}", "body=t07a-control")
        expect(d.queued(), "control: without the milter's check Postfix alone accepts the forgery")
    finally:
        (CERTS / "no-from-check").unlink()


def t08(transport):
    """Account changes apply at the next recipient."""
    # One process per service: otherwise a second one may take the next client.
    restart_stack(transport, main="default_process_limit = 1\n"
                  "postscreen_pre_queue_limit = 100\npostscreen_post_queue_limit = 100\n")

    before = len(logs())

    def smtpd_pids():
        return set(re.findall(r"postfix/smtpd\[(\d+)\]: connect from [^\n]*\[10\.231\.63\.", logs()[before:]))

    def code(address):
        return internet(f"from={OUTSIDE}", f"to={address}", show=False).code("RCPT")

    sql("INSERT INTO mail.mailboxes (domain, local_part) VALUES ('example.test', 'new')")
    expect(code("new@example.test") == "250", "added mailbox accepted")
    sql("UPDATE mail.mailboxes SET active = false WHERE local_part = 'new'")
    expect(code("new@example.test") == "550", "disabled mailbox refused")
    sql("INSERT INTO mail.aliases (domain, local_part, mailbox_id) SELECT 'example.test', 'sales', id FROM mail.mailboxes WHERE local_part = 'ann'")
    expect(code("sales@example.test") == "250", "added alias accepted")
    sql("DELETE FROM mail.aliases WHERE local_part = 'sales'")
    expect(code("sales@example.test") == "550", "removed alias refused")
    expect(len(smtpd_pids()) == 1, f"all of it seen by one smtpd process {smtpd_pids()}")
    before_submit = len(logs())
    sql("DELETE FROM mail.mailboxes WHERE local_part = 'new'")
    sql("INSERT INTO mail.sender_grants SELECT 'example.test', 'sales', id FROM mail.mailboxes WHERE local_part = 'ann'")
    d = submit(587, ANN, "from=sales@example.test", f"to={BOB}")
    expect(d.code("RCPT") == "250", "added grant accepted")
    sql("DELETE FROM mail.sender_grants WHERE local_part = 'sales'")
    d = submit(587, ANN, "from=sales@example.test", f"to={BOB}")
    expect(d.code("RCPT") == "553", "removed grant refused")
    pids = set(re.findall(r"postfix/submission/smtpd\[(\d+)\]: connect from", logs()[before_submit:]))
    expect(len(pids) == 1, f"the grant changes seen by one submission process {pids}")


def t09(transport):
    """A new domain that was refused before needs a SIGHUP."""
    restart_stack(transport)
    sql("INSERT INTO mail.domains VALUES ('fresh.test', true)")
    sql("INSERT INTO mail.mailboxes (domain, local_part) VALUES ('fresh.test', 'new')")
    d = internet(f"from={OUTSIDE}", "to=new@fresh.test")
    expect(d.code("RCPT") == "250", "a domain never refused before works at once")
    sql("DELETE FROM mail.mailboxes WHERE domain = 'fresh.test'")
    sql("DELETE FROM mail.domains WHERE name = 'fresh.test'")
    address = "new@added.test"
    d = internet(f"from={OUTSIDE}", f"to={address}")
    expect(d.code("RCPT") == "554", "unknown domain refused")
    sql("INSERT INTO mail.domains VALUES ('added.test', true)")
    sql("INSERT INTO mail.mailboxes (domain, local_part) VALUES ('added.test', 'new')")
    before = sh("docker", "inspect", "-f", "{{.Id}} {{.State.StartedAt}}", POSTFIX).stdout
    sh("docker", "kill", "-s", "HUP", POSTFIX)
    time.sleep(2)
    d = internet(f"from={OUTSIDE}", f"to={address}")
    expect(d.code("RCPT") == "250", "accepted after SIGHUP")
    after = sh("docker", "inspect", "-f", "{{.Id}} {{.State.StartedAt}}", POSTFIX).stdout
    expect(before == after, "same container, not restarted")
    sql("DELETE FROM mail.mailboxes WHERE domain = 'added.test'")
    sql("DELETE FROM mail.domains WHERE name = 'added.test'")


def try_all(transport):
    return {
        "25": internet(f"from={OUTSIDE}", f"to={ANN}", f"body=t10-{transport}"),
        "2525": service_tcp("from=noreply@example.test", f"to={BOB}", "body=t10-service"),
        "socket": services_socket("from=noreply@example.test", f"to={BOB}", "body=t10-socket"),
    }


def t10a(transport):
    """The database stopped and started again: defer, never lose."""
    restart_stack(transport)
    compose("stop", database().service)
    d = try_all(transport)
    expect(d["25"].code("RCPT") == "451" and d["2525"].code("RCPT") == "451", "database down: 451 on 25 and 2525")
    compose("start", database().service)
    # Postfix waits up to 60 s before it connects again (dict_pgsql.c). Each
    # probe uses a new sender, because smtpd also remembers a failed address
    # resolution per sender and recipient (smtpd_resolve.c).
    seen = []

    def accepted():
        probe = internet(f"from=probe{len(seen)}@remote.test", f"to={ANN}", show=False)
        seen.append(probe.replies("RCPT") or probe.text[-200:])
        return probe.code("RCPT") == "250"

    back = wait_for(accepted, 90)
    expect(back, "recipients accepted again within 90 s of the database returning")
    if not back:
        say(f"    probes: {len(seen)}, last: {seen[-2:]}")
        say("\n".join(line[:250] for line in logs().splitlines() if database().type in line or "warning" in line)[-2000:])

    # The pair that was refused during the outage works again after a reload.
    sh("docker", "kill", "-s", "HUP", POSTFIX)
    time.sleep(2)
    d = internet(f"from={OUTSIDE}", f"to={ANN}", show=False)
    expect(d.code("RCPT") == "250", "a pair refused during the outage is accepted after SIGHUP")


def t10(transport):
    """Each peer stopped in turn: defer, never lose, deliver later."""
    restart_stack(transport)

    closed = {"tcp": "inet:peers:9999", "unix": "unix:/run/mail/milter/absent.sock"}[transport]
    for peer in ("POSTFIX_MILTER_TARGET", "POSTFIX_POLICY_TARGET"):
        restart_stack(transport, env={peer: closed})
        every = dict(try_all(transport))
        every["587"] = submit(587, ANN, f"from={ANN}", f"to={BOB}", "body=t10-587")
        every["465"] = submit(465, ANN, f"from={ANN}", f"to={BOB}", "body=t10-465")
        every["submission socket"] = submission_socket(f"auth=plain:{ANN}:{LOGIN_PASSWORD}", f"from={ANN}", f"to={BOB}", "body=t10-sub")
        for label, d in every.items():
            replies = [r for _, r in d.pairs]
            expect(any(r.startswith(("451", "454")) for r in replies) and not d.queued(),
                   f"{peer} alone unreachable, {label}: 4xx, nothing accepted")
    restart_stack(transport)

    compose("stop", "dovecot")
    time.sleep(1)
    for label, send in (("587", lambda: submit(587, ANN)), ("465", lambda: submit(465, ANN)),
                        ("submission socket", lambda: submission_socket(f"auth=plain:{ANN}:{LOGIN_PASSWORD}"))):
        d = send()
        expect(d.code("AUTH") != "235" and not d.queued(), f"login server down: {label} refuses")
    d = internet(f"from={OUTSIDE}", f"to={ANN}", f"body=t10-lmtp-{transport}")
    expect(d.queued(), "login and LMTP server down: port 25 accepts and queues")
    time.sleep(3)
    expect("status=bounced" not in logs(), "nothing bounced while the LMTP server was away")
    compose("start", "dovecot")
    back = delivered(ANN, f"t10-lmtp-{transport}", 90)
    expect(back, "delivered after the LMTP server returned")
    if not back:
        say("\n".join(line[:250] for line in logs().splitlines() if "lmtp" in line or "qmgr" in line))

    compose("stop", "dns")
    d = internet(f"from={OUTSIDE}", f"to={ANN}", f"body=t10-dns-{transport}")
    expect(d.queued(), "resolver down: inbound still accepted through the filter")
    if not d.queued():
        say("\n".join(line[:250] for line in logs().splitlines()[-25:]))
    away = f"t10-dnsout-{transport}@remote.test"
    d = services_socket("from=noreply@example.test", f"to={away}", "body=t10-dnsout")
    expect(d.queued() and not received(away, 5) and queued_for(away), "resolver down: outbound mail is deferred")
    compose("start", "dns")
    expect(received(away, 90), "delivered after the resolver returned")

    restart_stack(transport, main="milter_default_action = accept\n", env={"POSTFIX_MILTER_TARGET": "inet:peers:9999"})
    d = internet(f"from={OUTSIDE}", f"to={ANN}", "body=t10-unfiltered")
    expect(d.queued(), "control: milter_default_action=accept lets mail in unfiltered")
    expect(any("milter_default_action" in w for w in warnings_in_log()), "control: the warning is printed")


def t11(transport):
    """Refusals by the milter and the policy service reach the client."""
    restart_stack(transport)
    d = internet(f"from={OUTSIDE}", f"to={ANN}", "body=REJECT-ME")
    expect(d.code("<message>") == "550", "milter refusal")
    d = internet("from=policy-bad@remote.test", f"to={ANN}")
    expect(d.code("RCPT") == "550", "policy refusal")
    restart_stack(transport, env={"POSTFIX_POLICY_TARGET": None})
    d = internet("from=policy-bad@remote.test", f"to={ANN}")
    expect(d.code("RCPT") == "250", "no policy service configured: accepted")


def t12(transport):
    """Sockets come back after a restart of either side."""
    restart_stack(transport)
    for service in (database().service, "dovecot", "peers"):
        compose("restart", service)
    time.sleep(8)
    restart_postfix()
    subject = f"t12-{transport}"
    d = services_socket("from=noreply@example.test", f"to={BOB}", f"body={subject}")
    expect(d.queued() and delivered(BOB, subject, 90), "mail passes after restarting every side")
    d = submit(587, ANN)
    expect(d.code("AUTH") == "235", "login works")
    if transport == "unix":
        set_override()
        start_postfix(base_env(transport), mounts={"/run/mail/milter": None,
                      "/run/mail/milter/milter.sock": f"{HOST}/run/milter/milter.sock"})
        compose("restart", "peers")
        time.sleep(4)
        d = internet(f"from={OUTSIDE}", f"to={ANN}", "body=t12-filemount")
        expect(not d.queued(), "control: mounting the socket file breaks after the peer restarts")


def t13(transport):
    """postscreen: listed clients, refused lookups and early talkers."""
    restart_stack(transport)
    d = internet(f"from={OUTSIDE}", f"to={ANN}", ip="10.231.63.66")
    expect(d.code("RCPT") == "550" and "dnsbl.test" in d.text, "listed address refused, list named")
    d = internet("tls=start", f"from={OUTSIDE}", f"to={ANN}", ip="10.231.63.68")
    expect(d.code("RCPT") == "550", "listed address refused over STARTTLS too")
    d = internet(f"from={OUTSIDE}", f"to={ANN}", ip="10.231.63.67")
    expect(d.code("RCPT") == "250", "127.255.255.254 does not count as listed")
    # Its own address: a client that passed before is not checked again.
    d = internet("early=1", f"from={OUTSIDE}", f"to={ANN}", ip="10.231.63.69")
    expect(d.code("RCPT") != "250", "client that talks before the greeting refused")
    as_root("rm -f /work/host/data/*")
    restart_stack(transport, env={"POSTFIX_DNSBL_SITES": "dnsbl.test*3"})
    d = internet(f"from={OUTSIDE}", f"to={ANN}", ip="10.231.63.67")
    expect(d.code("RCPT") == "550", "control: without the filter the same answer refuses")
    as_root("rm -f /work/host/data/*")


def t14(transport):
    """Outbound: by MX, and through a relay with login and a checked certificate."""
    restart_stack(transport)
    d = services_socket("from=noreply@example.test", "to=mx-t14@remote.test", "body=t14")
    expect(d.queued() and received("mx-t14@remote.test"), "delivered by MX lookup")

    def relay(recipient, env=None, main="", password=RELAY_PASSWORD, ca="relay-ca.crt"):
        as_root(f"printf '%s\\n' '[peers]:2525 relayuser:{password}' '[peers]:2999 relayuser:{password}' > /work/secrets/relay && chown 10025 /work/secrets/relay && chmod 600 /work/secrets/relay")
        settings = {"POSTFIX_RELAYHOST": "[peers]:2525", "POSTFIX_RELAY_PASSWORD_FILE": "/run/secrets/relay",
                    "POSTFIX_RELAY_CA_FILE": f"/run/secrets/{ca}"}
        settings.update(env or {})
        restart_stack(transport, env=settings, main=main)
        d = services_socket("from=noreply@example.test", f"to={recipient}", "body=t14", show=False)
        expect(d.queued(), f"{recipient} queued")

    relay("ok@remote.test")
    expect(received("ok@remote.test"), "relayed")
    expect(re.search(r"postfix/smtp\[\d+\]: \w+ TLS connection established to \S+:2525: TLSv1\.\d with cipher ", logs()),
           "the outgoing TLS session is logged with protocol and cipher")
    expect(any("tls=TLSv1." in line and "auth=True" in line and "<ok@remote.test>" in line for line in peer_log().splitlines()),
           "that connection used TLS and logged in")
    relay("badpw@remote.test", password="wrong")
    expect(not received("badpw@remote.test", 8) and queued_for("badpw@remote.test"), "wrong relay password: stays queued")
    relay("badca@remote.test", ca="other-ca.crt")
    expect(not received("badca@remote.test", 8) and queued_for("badca@remote.test"), "wrong certificate: stays queued")
    before = peer_log().count("AUTH ")
    relay("enc@remote.test", main="smtp_tls_security_level = encrypt\n", ca="other-ca.crt")
    expect(not received("enc@remote.test", 8) and queued_for("enc@remote.test") and peer_log().count("AUTH ") == before,
           "encrypt by override: password not sent to an unverified relay")
    relay("down@remote.test", env={"POSTFIX_RELAYHOST": "[peers]:2999"})
    expect(not received("down@remote.test", 5) and queued_for("down@remote.test"), "relay unreachable: stays queued")
    restart_stack(transport, env={"POSTFIX_RELAYHOST": "[peers]:2525", "POSTFIX_RELAY_PASSWORD_FILE": "/run/secrets/relay",
                                  "POSTFIX_RELAY_CA_FILE": "/run/secrets/relay-ca.crt"})
    expect(received("down@remote.test", 60), "relay back: queued mail delivered")
    as_root("rm -rf /work/host/queue/deferred/* /work/host/queue/defer/*")


def t15(transport):
    """TLS: no login without it, and nothing older than 1.2."""
    restart_stack(transport)
    d = internet(f"auth=plain:{ANN}:{LOGIN_PASSWORD}", port=587)
    expect(d.code("AUTH") == "530", "587: AUTH before STARTTLS refused")
    d = internet("tls=start", f"auth=plain:{ANN}:{LOGIN_PASSWORD}")
    expect(d.code("AUTH") == "503", "25: AUTH not offered")
    for port, mode, ip in ((25, "start", None), (587, "start", None), (465, "wrap", None)):
        d = internet(f"tls={mode}", "maxtls=1.1", port=port, ip=ip)
        expect("TLS: TLSv1.1" not in d.text, f"{port}: no TLS 1.1 session")
        d = internet(f"tls={mode}", port=port, ip=ip)
        expect("TLS: TLSv1." in d.text and "TLS: TLSv1.1" not in d.text, f"{port}: TLS 1.2 or later succeeds")
    # A client postscreen has not seen yet is served by tlsproxy.
    d = internet("tls=start", "maxtls=1.1", ip="10.231.63.70")
    expect("TLS: TLSv1.1" not in d.text, "tlsproxy: no TLS 1.1 session")
    expect(re.search(r"smtpd\[\d+\]: Anonymous TLS connection established from \S+: TLSv1\.\d with cipher ", logs()),
           "an incoming TLS session is logged with protocol and cipher")
    restart_stack(transport, env={"POSTFIX_RELAYHOST": "[peers]:2526", "POSTFIX_RELAY_CA_FILE": "/run/secrets/relay-ca.crt"})
    services_socket("from=noreply@example.test", "to=oldtls@remote.test", "body=t15", show=False)
    expect(not received("oldtls@remote.test", 8), "receiver with TLS 1.1 only: not delivered")
    expect("TLS established port=2526" not in peer_log(), "no TLS 1.1 session outbound")
    restart_stack(transport, main="smtpd_tls_protocols = >=TLSv1\nsmtpd_tls_mandatory_protocols = >=TLSv1\ntls_medium_cipherlist = ALL:@SECLEVEL=0\n",
                  master="587 inet n - n - - smtpd\n -o smtpd_tls_security_level=encrypt\n")
    d = internet("tls=start", "maxtls=1.1", port=587)
    expect("TLS: TLSv1.1" in d.text, "control: with the floor lowered TLS 1.1 is negotiated")
    expect(any("TLS" in w for w in warnings_in_log()), "control: the warning is printed")
    as_root("rm -rf /work/host/queue/deferred/* /work/host/queue/defer/*")


def t16(transport):
    """VRFY, ETRN, size, rate limits and SMTP smuggling."""
    restart_stack(transport)
    d = internet("cmd=VRFY ann;ETRN example.test")
    expect(d.code("VRFY") in ("502", "503"), f"VRFY refused ({d.code('VRFY')})")
    expect(d.code("ETRN") in ("554", "500", "502"), f"ETRN refused ({d.code('ETRN')})")
    restart_stack(transport, env={"POSTFIX_MESSAGE_SIZE_LIMIT": "20000"})
    d = internet(f"from={OUTSIDE}", f"to={ANN}", "body=big", "size=40000")
    expect(d.code("<message>") == "552", "message over the limit refused")
    for name, variable, options, code in (
            ("messages", "POSTFIX_RATE_MSG_PER_MIN", ["from=" + OUTSIDE, "to=" + ANN, "repeat=4"], ("450",)),
            ("recipients", "POSTFIX_RATE_RCPT_PER_MIN", ["from=" + OUTSIDE, f"to={ANN},{BOB},{ANN},{BOB}"], ("450",))):
        restart_stack(transport, env={variable: "2"})
        d = internet(*options)
        codes = d.codes("MAIL") + d.codes("RCPT")
        expect(any(c.startswith("45") or c.startswith("42") for c in codes), f"{name} rate limit: {codes}")
    restart_stack(transport, env={"POSTFIX_RATE_CONN_PER_MIN": "2"})
    ip = fresh_address()
    greetings = [internet(ip=ip, show=False) for _ in range(5)]
    expect(any("421" in g.text or "450" in g.text for g in greetings), "connection rate limit")
    restart_stack(transport, env={"POSTFIX_RATE_AUTH_PER_MIN": "2"})
    ip = fresh_address()
    attempts = [submit(587, ANN, ip=ip, show=False) for _ in range(5)]
    expect(any("421" in a.text or "450" in a.text for a in attempts), "login rate limit")

    listeners = (("25", lambda *o: internet(*o)), ("2525", service_tcp), ("socket", services_socket))
    smuggle = ("from=noreply@example.test", f"to={BOB}", "body=smuggle", "bare=1")

    restart_stack(transport)
    for label, send in listeners:
        d = send(*smuggle)
        time.sleep(3)
        expect(not d.queued() and "from=<smuggled@remote.test>" not in logs(), f"{label}: bare newline refused, nothing smuggled")
    restart_stack(transport, main="smtpd_forbid_bare_newline = no\nsmtpd_forbid_unauth_pipelining = no\n")
    d = internet(*smuggle)
    expect(d.queued(), "control: with the checks off the message is accepted")
    expect(wait_for(lambda: "from=<smuggled@remote.test>" in logs(), 20), "control: and the smuggled second message too")
    restart_stack(transport, main="smtpd_forbid_bare_newline_exclusions = $mynetworks\n")
    for label, send in listeners[1:]:
        d = send(*smuggle)
        expect(d.queued(), f"control: with the default exclusions {label} accepts a bare newline")


def t17(transport):
    """The queue survives restart, recreation and a killed master."""
    restart_stack(transport, env={"POSTFIX_LMTP_TARGET": "inet:peers:9999"})
    env = base_env(transport)
    env["POSTFIX_LMTP_TARGET"] = "inet:peers:9999"
    for case in ("restart", "recreate", "kill master"):
        subject = f"t17-{case.split()[0]}-{transport}"
        services_socket("from=noreply@example.test", f"to={BOB}", f"body={subject}", show=False)
        time.sleep(2)
        ids = queue_ids()
        expect(bool(ids), f"{case}: a message is queued")
        if case == "restart":
            sh("docker", "restart", POSTFIX)
        elif case == "recreate":
            start_postfix(env)
        else:
            sh("docker", "kill", "-s", "KILL", POSTFIX)
            sh("docker", "start", POSTFIX)
        time.sleep(3)
        expect(set(ids) <= set(queue_ids()), f"{case}: same queue ids")
        restart_stack(transport)
        expect(delivered(BOB, subject, 60), f"{case}: delivered afterwards")
        restart_stack(transport, env={"POSTFIX_LMTP_TARGET": "inet:peers:9999"})
    # Control: with a queue that does not outlive the container the message is lost.
    scratch = f"{WORK}/scratch-queue"
    for case in ("first", "second"):
        remove_postfix()  # it may still run on that queue
        as_root("rm -rf /work/scratch-queue && mkdir /work/scratch-queue")
        sh("docker", "run", "--rm", "--network", "none", "-v", f"{scratch}:/base/queue", "-v", f"{IMAGE_DIR}/prepare-host.sh:/p.sh:ro",
           TOOLS_IMAGE, "sh", "/p.sh", "/base")
        set_override()
        start_postfix(env, mounts={"/var/spool/postfix": scratch})
        if case == "first":
            services_socket_dir = f"{scratch}/public/clients"
            client(None, "/sock/smtp.sock", "from=noreply@example.test", f"to={BOB}", "body=t17-lost", show=False,
                   docker=("--user", "2000:2000", "--group-add", CLIENTS_GID, "-v", f"{services_socket_dir}:/sock"))
            time.sleep(2)
            kept = as_root("find /work/scratch-queue/deferred /work/scratch-queue/active /work/scratch-queue/incoming -type f").stdout.split()
            expect(bool(kept), "control: a message is queued on the throwaway queue")
    left = as_root("find /work/scratch-queue/deferred /work/scratch-queue/active /work/scratch-queue/incoming -type f").stdout.split()
    expect(not left, "control: after recreation without the same queue the message is gone")
    if not os.environ.get("KEEP"):
        remove_postfix()
        as_root("rm -rf /work/scratch-queue")


def t18(transport):
    """Mail that cannot be delivered is returned after the queue lifetime."""
    down = {"POSTFIX_LMTP_TARGET": "inet:peers:9999"}
    restart_stack(transport, env=dict(down, POSTFIX_QUEUE_LIFETIME="8s"))
    sender = f"t18-{transport}@remote.test"
    d = internet(f"from={sender}", f"to={ANN}", "body=t18", show=False)
    expect(d.queued(), "queued")
    expect(received(sender, 90), "a notice reached the sender")
    expect("status=expired" in logs(), "because the message expired")
    restart_stack(transport, env=dict(down, POSTFIX_QUEUE_LIFETIME="1d"))
    subject = f"t18-back-{transport}"
    d = submit(587, ANN, f"from={ANN}", f"to={BOB}", f"body={subject}", show=False)
    expect(d.queued() and not delivered(BOB, subject, 5), "queued while LMTP is down")
    restart_stack(transport)
    expect(delivered(BOB, subject, 90), "the queued message is delivered when LMTP is back in time")


def exit_of(env, image=IMAGE, command=(), networks=True, public=False, **kw):
    """Starts the container. Returns its exit code, None once master runs, or HUNG."""
    remove_postfix()
    sh("docker", "create", "--name", POSTFIX, "--network", NET_INT, "--ip", ADDR[NET_INT], *run_args(env, **kw), image, *command)
    if networks:
        for network in (NET_SUBMIT, NET_EXT):
            sh("docker", "network", "connect", "--ip", ADDR[network], network, POSTFIX)
    if public:
        sh("docker", "network", "connect", "--ip", PUB_ADDR, NET_PUB, POSTFIX)
    sh("docker", "start", POSTFIX)
    for _ in range(30):
        time.sleep(1)
        if not running():
            return int(sh("docker", "inspect", "-f", "{{.State.ExitCode}}", POSTFIX).stdout)
        if "daemon started" in logs():
            return None
    return HUNG


def refused(label, code, env=None, main="", master="", **kw):
    set_override(main, master)
    settings = base_env("tcp")
    settings.update(env or {})
    for name in [n for n, v in settings.items() if v is None]:
        del settings[name]
    got = exit_of(settings, **kw)
    message = [line for line in logs().splitlines() if "postfix-init:" in line]
    say("    " + (message[-1][:200] if message else "(no message)"))
    expect(got == code, f"{label}: exit {got}, expected {code}")
    expect(bool(message), f"{label}: says why")
    d = client(NET_EXT, f"{ADDR[NET_EXT]}:25", ip=fresh_address(), show=False)
    expect("ERROR:" in d.text and not d.pairs, f"{label}: port 25 is closed")


def t19(_):
    """One case per exit code; port 25 is never opened."""
    refused("missing variable", 10, env={"POSTFIX_HOSTNAME": None})
    refused("submission socket without login server", 10, env={"POSTFIX_SUBMISSION": "off", "POSTFIX_SASL_TARGET": None})
    refused("password in the database URI", 11, env={"POSTFIX_DB_URI": "postgresql://postfix_ro:pw-in-uri@postgres/mail"})
    refused("password in a MySQL URI", 11, env={"POSTFIX_DB_URI": "mysql://postfix_ro:pw-in-uri@mysql/mail"})
    as_root("mv /work/secrets/mysql-password /work/mysql-password.aside")
    try:
        refused("MySQL password file missing", 14, env={"POSTFIX_DB_URI": "mysql://postfix_ro@mysql/mail"})
    finally:
        as_root("mv /work/mysql-password.aside /work/secrets/mysql-password")
    (WORK / "disk-etc").mkdir(exist_ok=True)
    start_postfix(base_env("tcp"), etc=WORK / "disk-etc")
    expect(running(), "control: with PostgreSQL /etc/postfix need not be a tmpfs")
    as_root("rm -rf /work/disk-etc")
    refused("address range as client", 11, env={"POSTFIX_SERVICE_CLIENTS": "10.231.62.0/24"})
    refused("misspelt parameter", 12, main="smtpd_tmeout = 30s\n")
    refused("bad value only smtpd reads", 12, main="smtpd_timeout = abc\n")
    refused("bad number for master", 12, main="default_process_limit = abc\n")
    expect("-" * 40 not in logs() and "default_process_limit" in logs(), "bad number for master: the message is readable")
    refused("bad master.cf field", 12, master="2599 inet n - n - x smtpd\n")
    refused("program not in the image", 12, master="loc unix - n n - - local\n")
    refused("Postfix itself as client", 13, env={"POSTFIX_SERVICE_CLIENTS": ADDR[NET_SUBMIT]})
    refused("client in another subnet", 13, env={"POSTFIX_SERVICE_CLIENTS": "10.231.63.20"})
    refused("certificate for another name", 14, env={"POSTFIX_HOSTNAME": "other.example.test"})
    refused("secret missing", 14, env={"POSTFIX_TLS_CHAIN_FILE": "/run/secrets/tls/none.pem"})
    refused("listener that cannot be bound", 15, master="10.99.99.99:2599 inet n - n - - smtpd\n")
    as_root("mkdir -p /work/broken-queue && chmod 755 /work/broken-queue")
    refused("queue directories missing", 15, mounts={"/var/spool/postfix": f"{WORK}/broken-queue"})
    refused("public resolver", 15, dns="1.1.1.1")
    say("  inline password in an override, right and misspelt name, start and check")
    for name, code in (("smtp_sasl_password_maps", None), ("smtp_sasl_pasword_maps", 12)):
        set_override(f"{name} = inline:{{ {{ relay = user:{MARKER} }} }}\n")
        for command in ((), ("check",)):
            got = exit_of(base_env("tcp"), command=command)
            want = 0 if command and code is None else code
            output = logs()
            expect(got == want, f"{name} {command or 'start'}: exit {got}, expected {want}")
            expect(name in output and MARKER not in output, f"{name}: named in the output, its value is not")

    say("  the trial run's placeholder keeps a very long log name intact")
    source = (IMAGE_DIR / "init" / "postfix.go").read_text()
    number, shift = re.search(r"logTagLength\s*=\s*(\d+)(?: << (\d+))?\n", source).groups()
    length = int(number) << int(shift or 0)
    name = "n" * LONG_LOG_NAME
    probe = (f'export MAIL_LOGTAG=$(head -c {length} /dev/zero | tr "\\0" -); d=$(mktemp -d); : >$d/main.cf; '
             f'cp /etc/postfix/master.cf $d; MAIL_CONFIG=$d /usr/libexec/postfix/smtpd -n 25 -o syslog_name={name} -V')
    done = sh("docker", "run", "--rm", "--network", "none", TOOLS_IMAGE, "sh", "-c", probe, check=False)
    printed = done.stdout + done.stderr
    expect(printed.startswith(name) and "no transport type specified" in printed,
           f"placeholder of {length}: a name of {LONG_LOG_NAME} characters is printed whole, got {printed[:80]!r}")
    COMPLAINTS.extend(complaints(printed, (rf"^{name}/smtpd(\[\d+\])?: fatal: no transport type specified$",)))

    say("  control: the same broken input given to master directly")
    etc = WORK / "broken-etc"
    as_root("rm -rf /work/broken-etc")
    etc.mkdir()
    set_override()
    start_postfix(base_env("tcp"), image=shell_image())
    for name in inside("/bin/busybox ls /etc/postfix").stdout.split():
        (etc / name).write_text(inside(f"/bin/busybox cat /etc/postfix/{name}").stdout)

    def direct(extra):
        (WORK / "broken-main.cf").write_text(good + extra)  # copied by root: with rootless Docker the ids differ
        as_root("cp /work/broken-main.cf /work/broken-etc/main.cf && chown -R 0:0 /work/broken-etc && chmod 644 /work/broken-etc/main.cf")
        remove_postfix()
        # The same networks as at start: the configuration binds addresses on them.
        sh("docker", "create", "--name", POSTFIX, "--network", NET_INT, "--ip", ADDR[NET_INT], *run_args({}, etc=etc),
           "--entrypoint", "/usr/libexec/postfix/master", IMAGE, "-i")
        for network in (NET_SUBMIT, NET_EXT):
            sh("docker", "network", "connect", "--ip", ADDR[network], network, POSTFIX)
        sh("docker", "start", POSTFIX)
        time.sleep(5)
        return running(), logs().strip()

    good = (etc / "main.cf").read_text()
    up, _ = direct("")
    expect(up, "control of the control: master alone runs with the unchanged configuration")
    up, output = direct("default_process_limit = abc\n")
    say("    " + (output[-200:] or "(no output)"))
    expect(not up or "fatal" in output, "master alone exits or fails without saying which setting")


def t19a(_):
    """Blocklists with a resolver that is not private: no query leaves."""
    def queries():
        return compose("logs", "--no-log-prefix", "dns-public").stdout.count("dnsbl.test.")

    def forget_clients():
        remove_postfix()
        as_root("rm -f /work/host/data/*")

    def connect_listed():
        client(NET_EXT, f"{ADDR[NET_EXT]}:25", f"from={OUTSIDE}", f"to={ANN}", ip=fresh_address())
        time.sleep(3)

    before = queries()
    refused("public resolver", 15, dns=PUB_DNS, public=True)
    refused("no dns: setting", 15, dns=None)
    expect(queries() == before, "no blocklist query was sent")
    set_override("")
    env = base_env("tcp")
    env["POSTFIX_DNSBL_SITES"] = ""
    got = exit_of(env, dns=PUB_DNS, public=True)
    expect(got is None, "empty list: starts with any resolver")
    connect_listed()
    expect(queries() == before, "empty list: a client causes no query")
    forget_clients()
    set_override("postscreen_dnsbl_sites =\n")
    got = exit_of(base_env("tcp"), dns=PUB_DNS, public=True)
    expect(got is None, "list cleared by override: starts with any resolver")
    connect_listed()
    expect(queries() == before, "list cleared by override: a client causes no query")
    forget_clients()
    set_override("postscreen_dnsbl_sites = dnsbl.test=127.0.0.2*3\n")
    got = exit_of(env, dns=PUB_DNS, public=True)
    expect(got is None and any("postscreen_dnsbl_sites" in w for w in warnings_in_log()),
           "lists set by override: starts with a warning")
    connect_listed()
    expect(queries() > before, "control: that resolver does log the queries of a client")


def t20(transport):
    """Overrides that weaken a default start, warn, and really weaken it."""
    def old_tls():
        d = internet("tls=start", "maxtls=1.1", port=587)
        return "TLS: TLSv1.1" in d.text

    def login_in_clear():
        return internet(f"auth=plain:{ANN}:{LOGIN_PASSWORD}", port=587).code("AUTH") == "235"

    def unfiltered():
        return internet(f"from={OUTSIDE}", f"to={ANN}", "body=REJECT-ME").queued()

    def vrfy():
        return internet(f"cmd=VRFY {ANN}").code("VRFY") == "252"

    def bare_newline():
        return internet("from=noreply@example.test", f"to={BOB}", "body=t20-bare", "bare=1").queued()

    cases = [
        ("main.cf", "smtpd_tls_mandatory_protocols = >=TLSv1\ntls_medium_cipherlist = ALL:@SECLEVEL=0\n", "",
         "smtpd_tls_mandatory_protocols may weaken TLS", old_tls),
        ("-o on a service", "", "587 inet n - n - - smtpd\n -o smtpd_tls_security_level=may\n -o smtpd_sasl_auth_enable=yes\n",
         "587/inet", login_in_clear),
        ("replaced service", "", "smtpd pass - - n - - smtpd\n -o { smtpd_milters = }\n",
         "smtpd_milters may weaken filtering", unfiltered),
        ("VRFY", "disable_vrfy_command = no\n", "", "VRFY", vrfy),
        ("smuggling", "smtpd_forbid_bare_newline = no\n", "", "smuggling", bare_newline),
    ]
    for label, main, master, want, weakened in cases:
        restart_stack(transport)
        expect(not weakened(), f"{label}: the default refuses")
        restart_stack(transport, main=main, master=master)
        found = [w for w in warnings_in_log() if want in w]
        say("    " + (found[0][:200] if found else "(no warning)"))
        expect(bool(found), f"{label}: warning")
        expect(weakened(), f"{label}: the override really weakens it")
    restart_stack(transport, main="smtpd_tls_protocols = >=TLSv1.3\nsmtpd_timeout = 60s\n")
    expect(not warnings_in_log(), f"a stricter or harmless override: no warning {warnings_in_log()}")
    restart_stack(transport)
    expect(not warnings_in_log(), "no override: no warning")


def t21(_):
    """The trusted listener cannot be widened by accident."""
    refused("range", 11, env={"POSTFIX_SERVICE_CLIENTS": "10.231.62.0/24"})
    refused("own address", 13, env={"POSTFIX_SERVICE_CLIENTS": ADDR[NET_SUBMIT]})
    refused("another subnet", 13, env={"POSTFIX_SERVICE_CLIENTS": "10.231.61.20"})
    set_override()
    env = base_env("tcp")
    env["POSTFIX_SERVICE_CLIENTS"] = f"{TRUSTED_CLIENT},{GATEWAY_SUBMIT}"
    start_postfix(env)

    def from_host():
        script = HERE / "client.py"
        done = sh("python3", "-I", str(script), f"{ADDR[NET_SUBMIT]}:2525", "from=noreply@example.test", f"to={OUTSIDE}", check=False)
        say("\n".join("    " + line[:150] for line in done.stdout.splitlines()))
        return Dialogue(done.stdout)

    d = from_host()
    if "ERROR" in d.text and not d.pairs:
        say("  UNVERIFIED: the host cannot reach the container network")
    else:
        expect(d.code("RCPT") == "554", "host refused although the gateway address is listed")
    d = service_tcp("from=noreply@example.test", f"to={OUTSIDE}")
    expect(d.code("RCPT") == "250", "listed container accepted")
    env["POSTFIX_SERVICE_NETWORK"] = "wrong-name"
    start_postfix(env)
    d = service_tcp("from=noreply@example.test", f"to={OUTSIDE}")
    expect(d.code("RCPT") == "554", "wrong network name refuses everyone")
    env["POSTFIX_SERVICE_NETWORK"] = NET_SUBMIT
    set_override(master=f"{ADDR[NET_SUBMIT]}:2525 inet n - n - - smtpd\n -o {{ mynetworks = {GATEWAY_SUBMIT} }}\n"
                        " -o { smtpd_relay_restrictions = permit_mynetworks, reject }\n")
    start_postfix(env)
    d = from_host()
    if d.pairs:
        expect(d.code("RCPT") == "250", "control: without the client rule the listed gateway relays")
        expect(any("relay control" in w for w in warnings_in_log()), "control: the warning is printed")


def t22(_):
    """The healthcheck fails when port 25 cannot really serve."""
    def becomes(state, seconds=45):
        return wait_for(lambda: health() == state, seconds)

    def output():
        return sh("docker", "inspect", "-f", "{{range .State.Health.Log}}{{.Output}}{{end}}", POSTFIX).stdout.strip()

    def reason():
        out = output()
        say("    " + out.splitlines()[-1][:200] if out else "    (no output)")

    restart_stack("tcp")
    expect(becomes("healthy"), "normal start: healthy")
    # Over sockets: the stand-in peers have no IPv6 address.
    restart_stack("unix", main="inet_protocols = ipv6\n", env={"POSTFIX_SERVICE_ADDR": None, "POSTFIX_SERVICE_CLIENTS": None,
                  "POSTFIX_SERVICE_NETWORK": None}, extra=["--sysctl", "net.ipv6.conf.lo.disable_ipv6=0"], wait=False)
    six = becomes("healthy")
    expect(six, "IPv6 only: healthy")
    if not six:
        say("\n".join(line[:250] for line in logs().splitlines()[-25:]))
        reason()
    restart_stack("tcp", main=f"inet_interfaces = {ADDR[NET_INT]}\n")
    expect(becomes("healthy"), "port 25 bound to one address: healthy")
    restart_stack("tcp")
    expect(becomes("healthy"), "healthy before the certificate expires")
    make_certificate(CERTS / "expired.pem", "mx.example.test", days=-1)
    as_root("cp /work/secrets/tls/chain.pem /work/chain.good && cat /work/certs/expired.pem > /work/secrets/tls/chain.pem")
    sh("docker", "kill", "-s", "HUP", POSTFIX)
    try:
        expect(becomes("unhealthy"), "expired certificate after SIGHUP: unhealthy")
        reason()
        expect(running(), "master still runs")
    finally:
        as_root("cat /work/chain.good > /work/secrets/tls/chain.pem")
    restart_stack("tcp")
    expect(becomes("healthy"), "healthy before the damage")
    as_root("cp /work/secrets/tls/chain.pem /work/chain.good && head -c 200 /work/chain.good > /work/secrets/tls/chain.pem")
    sh("docker", "kill", "-s", "HUP", POSTFIX)
    try:
        expect(becomes("unhealthy"), "damaged key after SIGHUP: unhealthy")
        reason()
        expect(running(), "master still runs")
    finally:
        # cat keeps the owner; BusyBox cp would recreate the file as root.
        as_root("cat /work/chain.good > /work/secrets/tls/chain.pem")
    restart_stack("tcp", env={"POSTFIX_SASL_TARGET": "inet:peers:9999"},
                  master="smtpd pass - - n - - smtpd\n -o smtpd_sasl_auth_enable=yes\n")
    # Unhealthy is also a container that is still starting. The reason tells that smtpd was asked, its log that it died.
    expect(wait_for(lambda: health() == "unhealthy" and "waiting for 220" in output() and NO_SASL in logs(), 45),
           "smtpd that dies at connect: unhealthy")
    reason()


def t23(transport):
    """postmaster without a domain goes to the configured mailbox."""
    restart_stack(transport)
    d = internet(f"from={OUTSIDE}", "to=postmaster", "body=t23")
    expect(d.queued() and delivered(ANN, "t23"), "delivered to POSTFIX_POSTMASTER")
    kind = database().type
    restart_stack(transport, main=f"virtual_alias_maps = proxy:{kind}:/etc/postfix/{kind}-aliases.cf\n")
    d = internet(f"from={OUTSIDE}", "to=postmaster", "body=t23-lost")
    expect(not delivered(ANN, "t23-lost", 8), "control: without the alias it is never delivered")
    as_root("rm -rf /work/host/queue/deferred/* /work/host/queue/defer/*")


def t24(transport):
    """Each capability is needed; sockets and the file system are closed."""
    for cap in CAPABILITIES:
        set_override()
        start_postfix(base_env(transport), caps=[c for c in CAPABILITIES if c != cap], wait=False)
        time.sleep(4)
        broken = not running() or "Permission denied" in logs() or "fatal" in logs() or "Operation not permitted" in logs()
        expect(broken, f"without {cap}: fails")
        if not broken:
            say("\n".join(line[:250] for line in logs().splitlines()[-15:]))
    restart_stack(transport)
    expect(running(), "with all three: works")
    d = submission_socket(gid=CLIENTS_GID)
    expect("PermissionError" in d.text, "submission socket: wrong group denied")
    d = services_socket(gid=SUBMISSION_GID)
    expect("PermissionError" in d.text, "services socket: wrong group denied")
    set_override()
    start_postfix(base_env(transport), image=shell_image())
    for path in ("/usr/libexec/postfix/added", "/etc/added", "/added"):
        done = inside(f": > {path}")
        expect(done.returncode != 0 and "Read-only file system" in done.stderr, f"write to {path}: read-only error")
    expect(inside(": > /var/lib/postfix/probe").returncode == 0, "control: a named writable mount accepts a write")
    modes = inside("/bin/busybox stat -c '%a %g' /etc/postfix/main.cf /etc/postfix/master.cf").stdout.split()
    expect(modes == ["640", "10025"] * 2, f"the configuration is for root and Postfix only {modes}")


def executables(image):
    """Every file of the image with an execute bit or an ELF header."""
    sh("docker", "rm", "-f", "nxt-export", check=False)
    sh("docker", "create", "--name", "nxt-export", image)
    sh("docker", "export", "-o", str(WORK / "image.tar"), "nxt-export")
    sh("docker", "rm", "nxt-export")
    import tarfile
    found = []
    with tarfile.open(WORK / "image.tar") as tar:
        for member in tar.getmembers():
            # Docker adds these to every container; they are not in the image.
            if member.name in (".dockerenv", "etc/hosts", "etc/hostname", "etc/resolv.conf") or member.name.startswith(("dev/", "proc/", "sys/")):
                continue
            if not member.isfile():
                continue
            head = tar.extractfile(member).read(4)
            if member.mode & 0o111 or head == b"\x7fELF":
                found.append(member.name)
    return sorted(found)


EXECUTABLES = ["postfix-init", "usr/sbin/postconf"] + [
    f"usr/libexec/postfix/{d}" for d in ("anvil", "bounce", "cleanup", "dnsblog", "error", "lmtp", "master", "postlogd",
                                        "postscreen", "proxymap", "qmgr", "scache", "showq", "smtp", "smtpd", "tlsmgr",
                                        "tlsproxy", "trivial-rewrite")]
LIBRARY = re.compile(r"^(lib|usr/lib)/.*\.so(\.[0-9]+)*$")
LIBRARIES = ["lib/ld-musl-x86_64.so"] + [f"usr/lib/{n}.so" for n in (
    "libcrypto", "libgcc_s", "libicudata", "libicuuc", "liblber", "libldap", "liblmdb", "libmariadb", "libpcre2-8", "libpq",
    "libsasl2", "libsqlite3", "libssl", "libstdc++", "libz")] + [f"usr/lib/mariadb/plugin/{n}.so" for n in (
    "caching_sha2_password", "client_ed25519", "parsec", "sha256_password")] + [
    f"usr/lib/postfix/{n}.so" for n in ("libpostfix-dns", "libpostfix-global", "libpostfix-master", "libpostfix-tls",
                                        "libpostfix-util", "postfix-ldap", "postfix-lmdb", "postfix-mysql", "postfix-pcre",
                                        "postfix-pgsql", "postfix-sqlite")] + ["usr/lib/sasl2/libplain.so"]


def inventory(image):
    """The executables and libraries of an image, library versions removed."""
    found = executables(image)
    return sorted(re.sub(r"\.so(\.[0-9]+)*$", ".so", f) if LIBRARY.match(f) else f for f in found)


def t25(_):
    """The image holds the reviewed executables and libraries, and no shell."""
    reviewed = sorted(EXECUTABLES + LIBRARIES)
    found = inventory(IMAGE)
    say("    " + "\n    ".join(found))
    expect(found == reviewed, f"files equal the reviewed list; extra {set(found) - set(reviewed)}, missing {set(reviewed) - set(found)}")
    done = sh("docker", "run", "--rm", "--network", "none", "--entrypoint", "/bin/sh", IMAGE, "-c", "true", check=False)
    expect(done.returncode != 0 and "no such file" in done.stderr.lower(), "/bin/sh: no such file")
    expect("bin/sh" in inventory(shell_image()), "control: with busybox added the list differs")
    sh("docker", "build", "-q", "-t", "postfix-image:extra", "-", stdin=f"FROM {BUSYBOX_FROM} AS b\nFROM {IMAGE}\nCOPY --from=b /bin/busybox /usr/lib/added.so\n")
    expect("usr/lib/added.so" in inventory("postfix-image:extra"), "control: a program named like a library shows up")
    sh("docker", "rmi", "postfix-image:extra")
    remove_postfix()  # it may still run from the image
    sh("docker", "rmi", SHELL_IMAGE)


def t26(_):
    """Vulnerability scan with a database downloaded beforehand; critical and high findings fail unless accepted."""
    if not DOCKER_HOST.startswith("unix://"):  # the scanner gets the socket, and where another host has it is not known
        raise RuntimeError(f"the scan needs an engine on this host, not {DOCKER_HOST}")
    valid, expired = accepted_findings((HERE / "accepted-findings.json").read_text(), datetime.now(timezone.utc).date())
    cache = WORK / "trivy"
    cache.mkdir(exist_ok=True)
    base = ["docker", "run", "--rm", "-v", f"{cache}:/root/.cache/trivy", "-v", f"{DOCKER_HOST.removeprefix('unix://')}:/var/run/docker.sock"]
    sh(*base, TRIVY, "image", "--download-db-only", "--quiet")
    scan = sh(*base, "--network", "none", TRIVY, "image", "--skip-db-update", "--list-all-pkgs", "--format", "json", "--quiet", IMAGE)
    import json
    report = json.loads(scan.stdout)
    meta = sh(*base, TRIVY, "version").stdout
    say("    " + meta.strip().replace("\n", "\n    "))
    packages, findings, secrets = {}, [], []
    for result in report.get("Results", []):
        packages[result.get("Type")] = len(result.get("Packages", []))
        findings += result.get("Vulnerabilities") or []
        secrets += result.get("Secrets") or []
    say(f"    packages: {packages}")
    for f in findings:
        say(f"    FINDING {f['VulnerabilityID']} {f['PkgName']} {f['InstalledVersion']} -> {f.get('FixedVersion', '-')} {f['Severity']}")
    say(f"    findings: {len(findings)}")
    for s in secrets:
        say(f"    SECRET {s['RuleID']} {s['Severity']}")
    found = {(f["VulnerabilityID"], f["PkgName"]) for f in findings}
    for (name, package), entry in valid.items():
        if (name, package) in found:
            say(f"    ACCEPTED {name} {package} until {entry['expires']}: {entry['reason']}")
        else:
            say(f"    UNUSED {name} {package}: the scan no longer reports it, remove the entry")
    for entry in expired:
        say(f"    EXPIRED {entry['id']} {entry['package']} since {entry['expires']}")
    blocking = blocking_findings(findings + secrets, valid)
    expect(not blocking, f"no critical or high finding that is not accepted: {blocking}")
    sample = [{"VulnerabilityID": s, "Severity": s} for s in ("CRITICAL", "HIGH", "MEDIUM", "LOW", "UNKNOWN")]
    expect(blocking_findings(sample, {}) == list(BLOCKING_SEVERITIES), "control: exactly critical and high findings block")
    expect(blocking_findings([{"RuleID": "key", "Severity": "HIGH"}], {}) == ["key"], "control: a high secret blocks")
    expect(packages.get("alpine", 0) > 0, "Alpine packages detected")
    expect(packages.get("gobinary", 0) > 0, "the Go program detected")
    sh("docker", "build", "-q", "-t", "postfix-image:nodb", "-", stdin=f"FROM {BUSYBOX_FROM} AS b\nRUN mkdir /empty && : > /empty/installed\nFROM {IMAGE}\nCOPY --from=b /empty/installed /lib/apk/db/installed\n")
    scan = sh(*base, "--network", "none", TRIVY, "image", "--skip-db-update", "--list-all-pkgs", "--format", "json", "--quiet", "postfix-image:nodb")
    report = json.loads(scan.stdout)
    control = {r.get("Type"): len(r.get("Packages", [])) for r in report.get("Results", [])}
    expect(control.get("alpine", 0) == 0 and control.get("gobinary", 0) > 0, f"control: without the package database {control}")
    sh("docker", "rmi", "postfix-image:nodb")


def t28(_):
    """PCRE, SQLite, MySQL and LDAP lookup tables give real answers."""
    import sqlite3
    OVERRIDE.mkdir(exist_ok=True)
    (OVERRIDE / "access.pcre").write_text("/^pcre-bad@/ REJECT pcre table\n")
    (OVERRIDE / "access.db").unlink(missing_ok=True)
    database = sqlite3.connect(OVERRIDE / "access.db")
    with database:
        database.execute("CREATE TABLE access (address TEXT PRIMARY KEY, action TEXT)")
        database.execute("INSERT INTO access VALUES ('sqlite-bad@remote.test', 'REJECT sqlite table')")
    database.close()
    (OVERRIDE / "sqlite.cf").write_text("dbpath = /override/access.db\nquery = SELECT action FROM access WHERE address = '%s'\n")
    tables = {"pcre": "pcre:/override/access.pcre", "sqlite": "sqlite:/override/sqlite.cf",
              "mysql": "mysql:/run/secrets/mysql.cf", "ldap": "ldap:/run/secrets/ldap.cf"}
    restart_stack("tcp", main="smtpd_sender_restrictions = " + ", ".join(f"check_sender_access {t}" for t in tables.values()) + "\n")
    known = sh("docker", "exec", POSTFIX, "/usr/sbin/postconf", "-c", "/etc/postfix", "-m").stdout.split()
    for kind in tables:
        expect(kind in known, f"{kind}: postconf -m lists the type")
        d = internet(f"from={kind}-bad@remote.test", f"to={ANN}")
        refusal = " ".join(d.replies("RCPT"))
        expect(d.code("RCPT") == "554" and f"{kind} table" in refusal, f"{kind}: the entry in the table refuses the sender")
    d = internet(f"from={OUTSIDE}", f"to={ANN}")
    expect(d.code("RCPT") == "250", "control: a sender in no table is accepted")
    if FAILURES:
        say("\n".join(line[:300] for line in logs().splitlines() if "warning" in line or "error" in line)[-3000:])


def t29(transport):
    """The statistics socket lists the queue, for its group only, and takes no commands."""
    def listing(gid=STATS_GID, send=""):
        script = ("import socket,sys\ns=socket.socket(socket.AF_UNIX)\ns.settimeout(20)\ns.connect('/sock/showq')\n"
                  f"s.sendall({send.encode()!r})\n"
                  "while True:\n    b=s.recv(65536)\n    if not b: break\n    sys.stdout.write(b.decode(errors='replace'))")
        return sh("docker", "run", "--rm", "--name", "nxt-client", "--network", "none", "--user", "2000:2000", "--group-add", gid,
                  "-v", f"{HOST}/queue/public/stats:/sock:ro", PYTHON, "python3", "-I", "-c", script, check=False)

    restart_stack(transport, env={"POSTFIX_STATS_SOCKET": "on", "POSTFIX_LMTP_TARGET": "inet:peers:9999"})
    d = services_socket("from=noreply@example.test", f"to={BOB}", "body=t29-queued")
    expect(d.queued() and wait_for(lambda: queued_for(BOB), 10), "a message waits in the queue")
    done = listing()
    say("    " + done.stdout.replace("\0", " ")[:200])
    expect(done.returncode == 0 and BOB in done.stdout, "group 10032 reads the queue listing")
    before = queue_ids()
    # A whole transaction: a server that obeyed it would answer and queue a message.
    again = listing(send=f"EHLO x\r\nMAIL FROM:<x@remote.test>\r\nRCPT TO:<{BOB}>\r\nDATA\r\nx\r\n.\r\n")
    # The listing has no line breaks, and sh() reads CRLF as "\n".
    expect(BOB in again.stdout and "\n" not in again.stdout and queue_ids() == before,
           "what a client sends changes nothing")
    done = listing(gid="12345")
    expect(done.returncode != 0 and "PermissionError" in done.stderr, "without the group: permission denied")
    seen = sh("docker", "run", "--rm", "--network", "none", "-v", f"{HOST}/queue/public/stats:/sock:ro", BUSYBOX_FROM, "ls", "/sock").stdout.split()
    expect(seen == ["showq"], f"the mounted directory holds nothing else {seen}")
    restart_stack(transport)
    off = listing()
    expect("FileNotFoundError" in off.stderr or "ConnectionRefusedError" in off.stderr,
           "control: without the setting nothing listens there")
    as_root("rm -rf /work/host/queue/deferred/* /work/host/queue/defer/*")


def codes_for(recipient, seconds=60):
    """The reply to one recipient from outside, or none, within the given time."""
    before = time.time()
    d = internet(f"from={OUTSIDE}", f"to={recipient}", show=False)
    return d.code("RCPT"), time.time() - before <= seconds


def unanswered(dialogue):
    """The client got as far as MAIL FROM and then waited in vain, at that command or a later one."""
    return "C: MAIL FROM" in dialogue.text and "ERROR: TimeoutError" in dialogue.text and dialogue.code("RCPT") == "none"


def loose_lookup(name, query, option_file=True):
    """A lookup file for an override, over the socket."""
    lines = ["hosts = unix:/run/mail/mysql/mysql.sock", "user = postfix_ro", f"password = {MYSQL_RO_PASSWORD}",
             "dbname = mail", "tls_verify_cert = no"] + (["option_file = /etc/postfix/mysql-client.cnf"] if option_file else [])
    (OVERRIDE / name).write_text("\n".join(lines + [f"query = {query}"]) + "\n")
    return f"proxy:mysql:/override/{name}"


def t30(_):
    """MySQL: the server certificate, a dead server, the password, the tmpfs."""
    service = database().service

    def uri(host, ca):
        return {"POSTFIX_DB_URI": f"mysql://postfix_ro@{host}:3306/mail?ssl-ca=/run/secrets/{ca}"}

    def answer(env, word, message):
        restart_stack("tcp", env=env)
        code, _ = codes_for(ANN)
        found = [line for line in logs().splitlines() if word in line]
        expect(code == "451" and found, f"{message}: {code}, {(found or ['no ' + word])[0][-150:]}")

    restart_stack("tcp")
    expect(codes_for(ANN)[0] == "250", "over TCP with the right CA")
    answer(uri(service, "other-ca.crt"), "self-signed certificate", "another CA")
    answer(uri(f"db-alias-{service}", f"{service}-ca.crt"), "Hostname verification failed", "a name that is not in the certificate")

    def recreate():
        """Starts the server anew. A leftover socket lock file would keep it from starting."""
        compose("stop", "-t", "60", service)
        as_root("rm -f /work/host/run/mysql/mysql.sock*")
        done = compose("up", "-d", "--wait", service, check=False)
        if done.returncode != 0:
            say(compose("logs", "--no-log-prefix", "--tail", "30", service, check=False).stdout[-2500:])
            raise RuntimeError(f"{service} did not start again")

    # A running server cannot switch TLS off on MariaDB: recreate it without.
    os.environ["NXT_SERVER_ARG"] = {"mysql": "--tls-version=", "mariadb": "--skip-ssl"}[service]
    try:
        recreate()
        answer(uri(service, f"{service}-ca.crt"), "SSL is required", "a server without TLS")
        restart_stack("unix")
        expect(codes_for(ANN)[0] == "250", "over the UNIX socket no TLS is needed")
    finally:
        del os.environ["NXT_SERVER_ARG"]
        recreate()

    restart_stack("tcp")
    compose("pause", service)
    try:
        code, in_time = codes_for(ANN)
        expect(code == "451" and in_time, f"a server that does not answer: {code} within 60 s")
    finally:
        compose("unpause", service)

    set_override()
    remove_postfix()
    done = sh("docker", "run", "--rm", "--network", NET_INT, *run_args(base_env("tcp")), IMAGE, "check", check=False)
    text = done.stdout + done.stderr
    COMPLAINTS.extend(complaints(text))  # this container has no name and is gone
    expect(done.returncode == 0 and MASKED in text and MYSQL_RO_PASSWORD not in text, "check masks the password")

    disk = WORK / "disk"
    disk.mkdir(exist_ok=True)
    for inside_dir, command in (("/etc/postfix", ()), ("/etc/postfix", ("check",)), ("/etc/postfix/check", ("check",)),
                                ("/etc/postfix/check/preflight", ("check",)), ("/etc/postfix/baseline", ())):
        where = {"etc": disk} if inside_dir == "/etc/postfix" else {"mounts": {inside_dir: str(disk)}}
        got = exit_of(base_env("tcp"), command=command, **where)
        written = as_root("find /work/disk -type f").stdout.split()
        expect(got == 15 and not written, f"{inside_dir} on disk, {command or 'start'}: exit {got}, {len(written)} files written")
    as_root("rm -rf /work/disk")

    exact = "SELECT 1 FROM mailboxes WHERE domain = '%d' AND local_part = '%u' AND active"
    restart_stack("tcp", main=f"virtual_mailbox_maps = {loose_lookup('loose.cf', exact)}\n")
    expect(codes_for("josé@example.test")[0] == "250", "control: without the exact comparison josé is jose")
    if service == "mariadb":
        expect(codes_for('"ann "@example.test')[0] == "250", "control: and MariaDB ignores a trailing space")

    plain = loose_lookup("no-timeout.cf", "SELECT 1 FROM domains WHERE name = '%s' AND active", option_file=False)
    restart_stack("tcp", main=f"virtual_mailbox_domains = {plain}\n")
    compose("pause", service)
    try:
        d = internet(f"from={OUTSIDE}", f"to={ANN}", f"timeout={NO_ANSWER}")
        expect(unanswered(d), f"control: without the connect time limit no answer within {NO_ANSWER} s ({d.code('RCPT')})")
    finally:
        compose("unpause", service)
    set_override()


def in_sqlite(script, detach=False):
    """Runs Python in the sqlite service, with the directory of the databases as D."""
    compose("exec", "-T", *(["-d"] if detach else []), database().service, "python3", "-I", "-c",
            f"import os, sqlite3, time\nos.umask(0o027)\nD = '{SQLITE_DIR}/'\n{script}")


def t31(transport):
    """SQLite: writes during lookups, journal modes, a replaced file, unusable files."""
    def use(name):
        return {"POSTFIX_DB_URI": f"sqlite:///run/mail/sqlite/{name}"}

    def make(name, mode):
        in_sqlite(f"for f in (D + '{name}', D + '{name}-wal', D + '{name}-shm'):\n"
                  "    if os.path.exists(f): os.remove(f)\n"
                  f"s = sqlite3.connect(':memory:', isolation_level=None)\ns.execute('ATTACH ? AS mail', (D + '{name}',))\n"
                  f"s.execute('PRAGMA mail.journal_mode = {mode}')\ns.executescript(open('/sqlite/00-schema.sql').read())\ns.close()")

    restart_stack(transport)
    in_sqlite("s = sqlite3.connect(D + 'mail.db', timeout=30)\nwith s:\n    s.execute('CREATE TABLE IF NOT EXISTS tick (n INTEGER)')\n"
              "    s.execute('DELETE FROM tick')\n    s.execute('INSERT INTO tick VALUES (0)')")

    def commits():
        done = compose("exec", "-T", database().service, "python3", "-I", "-c",
                       f"import sqlite3; print(sqlite3.connect('{SQLITE_DIR}/mail.db').execute('SELECT n FROM tick').fetchone()[0])")
        return int(done.stdout)

    in_sqlite("s = sqlite3.connect(D + 'mail.db', timeout=30)\nend = time.time() + 30\n"
              "while time.time() < end:\n    with s: s.execute('UPDATE tick SET n = n + 1')", detach=True)
    time.sleep(1)
    before = commits()
    codes = internet(f"from={OUTSIDE}", "to=" + ",".join([ANN] * 50), show=False).codes("RCPT")
    written = commits() - before
    expect(codes == ["250"] * 50 and "is locked" not in logs() and written > 0,
           f"WAL: {codes.count('250')} of 50 recipients accepted during {written} commits")
    time.sleep(30)

    make("journal.db", "DELETE")
    restart_stack(transport, env=use("journal.db"))
    expect(any("not in WAL mode" in w for w in warnings_in_log()), "rollback journal: starts, with the warning")
    in_sqlite("s = sqlite3.connect(D + 'journal.db', isolation_level=None)\ns.execute('BEGIN EXCLUSIVE')\ntime.sleep(40)", detach=True)
    time.sleep(1)
    code, _ = codes_for(ANN)
    expect(code != "250" and "is locked" in logs(), f"control: a rollback journal and a write lock, {code}")
    time.sleep(40)  # until the lock is gone

    make("new.db", "DELETE")
    in_sqlite("s = sqlite3.connect(D + 'new.db')\nwith s: s.execute(\"INSERT INTO mailboxes (domain, local_part) VALUES ('example.test', 'moved')\")")
    restart_stack(transport, env=use("journal.db"))
    expect(codes_for("moved@example.test")[0] == "550", "published file: the old answer")
    in_sqlite("os.rename(D + 'new.db', D + 'journal.db')")
    sh("docker", "kill", "-s", "HUP", POSTFIX)
    time.sleep(2)
    expect(codes_for("moved@example.test")[0] == "250", "after rename and SIGHUP the new one")

    make("wal.db", "WAL")
    restart_stack(transport, env=use("wal.db"))
    expect(any("-shm is not there" in w for w in warnings_in_log()), "WAL without a writer: starts, with the warning")
    d = internet(f"from={OUTSIDE}", f"to={ANN}")
    expect(unanswered(d) or d.code("RCPT") == "451",
           f"while no program has it open the recipient is neither accepted nor refused ({d.code('RCPT')})")
    in_sqlite("s = sqlite3.connect(D + 'wal.db')\ns.execute('SELECT count(*) FROM domains').fetchone()\ntime.sleep(300)", detach=True)
    opened = time.time()
    wait_for(lambda: codes_for(ANN)[0] == "250", 90)
    took = time.time() - opened
    expect(took <= 90, f"accepted within 90 s once a program has the database open ({took:.0f} s)")

    in_sqlite("open(D + 'text.db', 'w').write('not a database, only some text')\n"
              "open(D + 'closed.db', 'wb').write(open(D + 'mail.db', 'rb').read())\nos.chmod(D + 'closed.db', 0o600)")
    for name, what in (("none.db", "a missing file"), ("text.db", "a text file"), ("closed.db", "a file of mode 0600")):
        refused(f"SQLite: {what}", 14, env=use(name))


def t32(transport):
    """The check of Postfix's log finds complaints, and only those."""
    stamp = "Dec 27 10:14:18 mx "
    for line in (stamp + "postfix/smtp[101]: panic: x", "postfix/master: fatal: x", "Dec  7 10:14:18 mx postfix/submission/smtpd[7]: error: x",
                 stamp + "mx1/smtpd[9]: warning: x", "mx1/smtpd: fatal: x"):  # the last two: syslog_name = mx1
        expect(len(complaints(line)) == 1 and not complaints(line, (": x$",)), f"found, unless it is allowed: {line}")
    for line in (stamp + "postfix/smtp[101]: A1: to=<a@b>, status=deferred (host said: 451 warning: fatal: x)", "postfix-init: fatal: x",
                 "postfix-init: service smtpd/pass: trial run failed: postfix/smtpd: fatal: x", "postfix-init: WARNING: x may weaken y"):
        expect(not complaints(line), f"not a complaint of Postfix: {line}")
    one, other = (f"postfix/cleanup[{pid}]: warning: {queue}: x" for pid, queue in ((7, "4YGzLx0p3tz1yZl"), (81, "4YH0b2Kq9fz2Rw")))
    expect(VARYING.sub("N", one) == VARYING.sub("N", other), "two messages give one kind of complaint")
    expect(VARYING.sub("N", "A1B2C3D4E5: x") == VARYING.sub("N", "F6E7D8C9B0: x"), "also with short queue ids")
    expect(VARYING.sub("N", "smtp1mxprxy") != VARYING.sub("N", "smtp1mxgwyy"), "control: a host name is not a queue id")
    expect(VARYING.sub("N", "mxA1B2C3D4E5") != VARYING.sub("N", "mxF6E7D8C9B0"), "control: nor is one that ends in hexadecimal")
    expect(VARYING.sub("N", "authentication") == "authentication", "control: a long word is not a queue id")
    line = stamp + "postfix/postscreen[9]: warning: cannot connect to service private/smtpd: No such file or directory"
    expect(complaints(line, EXPECTED_COMPLAINTS[t10]), "what t10 allows for smtpd is not allowed for postscreen")
    restart_stack(transport, env={"POSTFIX_RATE_MSG_PER_MIN": "2"})
    internet(f"from={OUTSIDE}", f"to={ANN}", "repeat=4")
    expect(complaints(logs()), "control: a rate limit is a complaint when nothing is allowed")
    expect(not complaints(logs(), EXPECTED_COMPLAINTS[t16]), "and none with the patterns of t16")


HOLDERS = [f"nxt-hold-{number}" for number in range(6)]
READY = 120  # seconds in which all sessions of all holders must be in the middle of DATA
SESSIONS = 47  # of each of two clients: with the healthcheck just below the 100 processes of a listener


def t33(transport):
    """The limits of the README's example carry 282 sessions at once. With much lower ones Postfix does not start."""
    readme = (IMAGE_DIR / "README.md").read_text()
    example = re.search(r"^## Configuration$.*?^```yaml$\n(.*?)^```$", readme, re.M | re.S).group(1)  # the Compose service
    found = re.findall(r"^    (\w+_limit): (\S+)", example, re.M)
    expect(found == [("pids_limit", PIDS_LIMIT), ("mem_limit", MEMORY_LIMIT), ("memswap_limit", MEMORY_LIMIT)], f"the README has the limits of the tests {found}")
    expect(re.search(rf'^    tmpfs: \["{re.escape(TMPFS_ETC)}"\]$', example, re.M), "and the options of the tmpfs")

    def limits():
        return sh("docker", "inspect", "-f", "{{.HostConfig.PidsLimit}} {{.HostConfig.Memory}} {{.HostConfig.MemorySwap}}", POSTFIX).stdout.strip()

    restart_stack(transport)
    expect(limits() == f"1024 {1536 << 20} {1536 << 20}", f"the container has them: {limits()}")
    login = f"auth={ANN}:{LOGIN_PASSWORD}"
    listeners = [(25, OUTSIDE, "tls=start"), (587, ANN, "tls=start", login), (465, ANN, "tls=wrap", login)] * 2
    clients = [hold(name, port, *options) for name, (port, *options) in zip(HOLDERS, listeners)]
    held, deadline = [], time.time() + READY
    for client in clients:  # no client goes on before all are ready
        ready, _, _ = select.select([client.stdout], [], [], max(0, deadline - time.time()))
        held.append(client.stdout.readline().strip() if ready else "not ready")
    for client in clients:  # all end their messages now, none waits for another's replies
        try:
            client.stdin.write("\n")
            client.stdin.flush()
        except BrokenPipeError:  # it has ended; what it printed shows why
            pass
    ended = []  # the replies to the end of each message
    for name, client in zip(HOLDERS, clients):
        try:
            ended.append(client.communicate(timeout=300)[0].strip())
        except subprocess.TimeoutExpired:  # its text would hold the command, with the password
            client.kill()
            ended.append(f"{name} did not end")
    say("\n".join(f"    {listener[0]}: {first}, {last}" for listener, first, last in zip(listeners, held, ended)))
    expect(set(held) == {f"held {{'354': {SESSIONS}}}"} and set(ended) == {f"end {{'250': {SESSIONS}}}"}, f"{6 * SESSIONS} sessions at once: all accepted")
    expect(running(), "and Postfix runs on")
    set_override()
    got = exit_of(base_env(transport), pids="20")
    expect(got == 2 and "failed to create new OS thread" in logs() and limits().startswith("20 "), f"control: 20 processes are too few to start: exit {got}")
    for attempt in range(1, OOM_ATTEMPTS + 1):
        got = exit_of(base_env(transport), memory="24m")
        killed = sh("docker", "inspect", "-f", "{{.State.OOMKilled}}", POSTFIX).stdout.strip()
        say(f"    start {attempt} with 24 MB: exit {got}, OOMKilled {killed}")
        if got != 137 or killed == "true":
            break
    expect(got == 137 and killed == "true", f"control: 24 MB are too little to start: exit {got}, killed for memory: {killed}")


QUEUE_VOLUMES = {"nxtest-queue": "/var/spool/postfix", "nxtest-data": "/var/lib/postfix"}


def remove_queue_volumes():
    sh("docker", "rm", "-f", "nxt-keep", check=False)
    sh("docker", "volume", "rm", "-f", *QUEUE_VOLUMES, check=False)


def t34(transport):
    """With queue and data on noexec file systems mail flows, and a program written there does not run."""
    def run_copied(directory):
        """Copies a program there and starts it. Its exit code: 126 if it may not run."""
        done = inside(f"/bin/busybox cp /bin/busybox {directory}/sh && {directory}/sh -c 'exit 7'; code=$?; /bin/busybox rm -f {directory}/sh; exit $code")
        return done.returncode, done.stderr.strip()

    def start_on(option):
        """Starts Postfix with queue and data on new file systems that are mounted with this option."""
        remove_postfix()
        remove_queue_volumes()
        for volume in QUEUE_VOLUMES:
            sh("docker", "volume", "create", volume, "-o", "type=tmpfs", "-o", "device=tmpfs", "-o", f"o=size=64m,{option},nosuid,nodev")
        # A tmpfs is empty again when nobody uses it, so one container keeps it.
        sh("docker", "run", "-d", "--name", "nxt-keep", "--network", "none", "-v", "nxtest-queue:/base/queue", "-v", "nxtest-data:/base/data",
           TOOLS_IMAGE, "sleep", "600")
        sh("docker", "exec", "-i", "nxt-keep", "sh", "-s", "/base", stdin=(IMAGE_DIR / "prepare-host.sh").read_text())
        # nocopy: otherwise Docker gives the volume the owner of the image's empty directory.
        volumes = [arg for volume, path in QUEUE_VOLUMES.items() for arg in ("-v", f"{volume}:{path}:nocopy")]
        restart_stack(transport, image=shell_image(), mounts=dict.fromkeys(QUEUE_VOLUMES.values()), extra=volumes)

    start_on("noexec")
    subject = "t34-noexec"
    expect(internet(f"from={OUTSIDE}", f"to={ANN}", f"body={subject}").queued() and delivered(ANN, subject), "noexec: mail is delivered")
    for directory in (*QUEUE_VOLUMES.values(), "/etc/postfix"):
        code, error = run_copied(directory)
        expect(code == 126 and "Permission denied" in error, f"a program copied to {directory} does not run: {code} {error[-80:]}")
    start_on("exec")
    for directory in QUEUE_VOLUMES.values():
        expect(run_copied(directory)[0] == 7, f"control: without noexec it runs in {directory}")


def t35(transport):
    """With POSTFIX_DANE=on mail reaches only a server that matches its signed TLSA record."""
    domains = ("good.dane.test", "plain.dane.test", "unusable.dane.test", "bad.dane.test", "good.bogus.test")

    def status(address):
        return next((line for line in logs().splitlines() if f"to=<{address}>" in line and "status=" in line), "")

    def deliver(run, **env):
        restart_stack(transport, env={"POSTFIX_DNSBL_SITES": "", **env}, dns=DANE_ADDR)
        to = {domain: f"{run}@{domain}" for domain in domains}
        d = submit(587, ANN, f"from={ANN}", "to=" + ",".join(to.values()), f"body=t35-{run}")
        expect(d.queued(), f"{run}: accepted and queued")
        expect(wait_for(lambda: all(status(address) for address in to.values())), f"{run}: every recipient has a result")
        got = {domain: status(address) for domain, address in to.items()}
        say("\n".join("    " + line.partition("postfix/")[2][:200] for line in got.values()))
        return got

    def asked(*options):
        return compose("exec", "-T", "dane", "drill", *options, "@127.0.0.1", "good.bogus.test", "MX").stdout

    expect("rcode: SERVFAIL" in asked() and "rcode: NOERROR" in asked("-o", "CD") and "mx-good.bogus.test." in asked("-o", "CD"),
           "the bogus record is there, and only validation refuses it")
    got = deliver("on", POSTFIX_DANE="on")
    expect("tls=dane," in got["good.dane.test"] and "status=sent" in got["good.dane.test"], "a matching TLSA record: verified and sent")
    expect("tls=may," in got["plain.dane.test"] and "status=sent" in got["plain.dane.test"], "no TLSA record: opportunistic TLS as without DANE")
    unusable = got["unusable.dane.test"]
    expect("tls=encrypt," in unusable and "status=sent" in unusable, "only unusable TLSA records: TLS without a certificate check")
    expect("status=deferred (Server certificate not verified)" in got["bad.dane.test"], "a wrong TLSA record: deferred")
    bogus = got["good.bogus.test"]
    expect("status=deferred" in bogus and "Name service error" in bogus, "a signature that does not validate: deferred")
    got = deliver("off")
    expect(all("tls=may," in got[d] and "status=sent" in got[d] for d in domains if d != "good.bogus.test"),
           "control: without DANE the wrong record does not count")


# How the complaints of one daemon begin; smtpd is also that of the submission ports and sockets.
SMTPD = r"^postfix/([\w-]+/)?smtpd\[\d+\]: warning: "
MASTER = r"^postfix/master\[\d+\]: warning: "
OLD_TLS = SMTPD + r"TLS library problem: .*unsupported protocol"  # a client with TLS 1.1
RATE_LIMIT = SMTPD + r"[\w ]+ rate limit exceeded: "
LOGIN_SERVER_GONE = (SMTPD + r"SASL: Connect to Dovecot auth socket '\S+' failed: ",
                     r"^postfix/([\w-]+/)?smtpd\[\d+\]: " + NO_SASL,
                     MASTER + r"process \S+/smtpd pid \d+ exit status 1$", MASTER + r"\S+/smtpd: bad command startup")
CONNECT = r"^postfix/proxymap\[\d+\]: warning: connect to "
LOOKUP_FAILED = r"^postfix/trivial-rewrite\[\d+\]: warning: virtual_mailbox_domains.* (table lookup problem|lookup failure)$"
DATABASE_GONE = (LOOKUP_FAILED,  # no address, no socket
                 CONNECT + r'pgsql server \S+: (could not translate host name "postgres"|connection to server on socket "/run/mail/pg/\.s\.PGSQL\.5432" failed: No such file)',
                 CONNECT + r"mysql server (inet:(mysql|mariadb):3306: Unknown server host|unix:/run/mail/mysql/mysql\.sock: "
                           r"Can't connect to local server through socket '/run/mail/mysql/mysql\.sock' \(2\))")
DATABASE_REFUSED = (LOOKUP_FAILED,  # wrong certificate or name, no TLS, no answer
                    CONNECT + r"mysql server inet:(db-alias-)?(mysql|mariadb):3306: (TLS/SSL error: (Hostname verification failed|"
                    r"self-signed certificate|SSL is required, but the server does not support it)|Lost connection to server at 'handshake: )")
# What each test makes Postfix complain about on purpose. Anything else fails the test. Each pattern names the daemon, the
# severity and the failure. A complaint that no test causes on purpose is not added here without the owner's decision.
EXPECTED_COMPLAINTS = {
    t02: (SMTPD + r"\S+: SASL \S+ authentication failed: ",),  # wrong password, inactive token
    t03: (SMTPD + r"\S+: request longer than \d+: AUTH XOAUTH2 ",  # the control
          SMTPD + r"\S+: SASL XOAUTH2 authentication failed: Invalid base64 data"),
    t10: (*LOGIN_SERVER_GONE, SMTPD + r"host or service (peers|dovecot):\d+ not found: ",
          SMTPD + r"(connect to|connect to Milter service|problem talking to server) \S*(peers:\d+|/absent\.sock)\S*: ",
          r"^postfix/dnsblog\[\d+\]: warning: dnsblog_query: lookup error for DNS query \S*dnsbl\.test"),
    t10a: DATABASE_GONE,
    t12: (SMTPD + r"connect to Milter service \S*(peers:\d+|/milter\.sock): ", SMTPD + r"host or service peers:\d+ not found: "),
    t14: (r"^postfix/smtp\[\d+\]: warning: SASL authentication failure: No worthy mechs found",),  # an unverified relay gets no password
    t15: (OLD_TLS, r"^postfix/smtp\[\d+\]: warning: TLS library problem: .*alert protocol version"),  # a server with TLS 1.1
    t16: (RATE_LIMIT, r"^postfix/(cleanup|smtpd)\[\d+\]: warning: \w+: queue file size limit exceeded",
          r"^postfix/cleanup\[\d+\]: warning: mail_stream_cleanup: close error"),
    # A stop while the container holds a process with another AppArmor label.
    t17: (r"^postfix/master\[1\]: fatal: master_sigdeath: kill process group: Permission denied$",),
    t20: (OLD_TLS,),
    t22: (SMTPD + r"SASL: Connect to Dovecot auth socket 'inet:peers:9999' failed: Connection refused",  # smtpd that dies
          *LOGIN_SERVER_GONE[1:],  # at connect
          SMTPD + r"TLS library problem: .*PEM routines", SMTPD + r"error loading private keys and certificates from: "),  # damaged key
    t30: DATABASE_REFUSED,
    t31: (r"^postfix/proxymap\[\d+\]: fatal: dict_sqlite_lookup: \S+: SQL prepare failed: (database is locked|unable to open database file)",
          # what follows when proxymap dies: the write lock on a rollback journal, and WAL without a writer
          MASTER + r"(process )?/usr/libexec/postfix/proxymap(: bad command startup -- throttling| pid \d+ exit status 1)$",
          r"^postfix/trivial-rewrite\[\d+\]: warning: dict_proxy_lookup: service proxymap: Application error"),
    t32: (RATE_LIMIT,),
    t35: (r"^postfix/smtp\[\d+\]: warning: _25\._tcp\.mx-unusable\.dane\.test unsupported TLSA certificate usage: ",),
}

ACCOUNT_TESTS = [t01, t06, t07, t08, t09, t10a, t12, t23]
ONLY_FOR = {t30: ("mysql", "mariadb"), t31: ("sqlite",)}
BOTH_TRANSPORTS = [t01, t02, t03, t04, t05, t06, t07, t07a, t08, t09, t10a, t10, t11, t12]
ONCE = [t13, t14, t15, t16, t17, t18, t19, t19a, t20, t21, t22, t23, t24, t25, t26, t28, t29, t30, t31, t32, t33, t34, t35]


def plan_for(name):
    """The tests of one database with their transports."""
    def runs(test):
        if name not in ONLY_FOR.get(test, (name,)):
            return False
        if name == "postgresql":
            return True
        return test in ONLY_FOR or (test in ACCOUNT_TESTS and not (test is t10a and name == "sqlite"))
    transports = ("tcp", "unix") if DATABASES[name].unix else ("tcp",)
    return ([(t, transport) for transport in transports for t in BOTH_TRANSPORTS if runs(t)]
            + [(t, "tcp") for t in ONCE if runs(t)])


def image_id(name):
    return sh("docker", "image", "inspect", "-f", "{{.Id}}", name).stdout.strip()


def setup(fixtures=True, wanted=()):
    """Builds the images and, with fixtures, prepares host directories, secrets and the peers."""
    say("== setup")
    if not PREBUILT:
        sh("docker", "build", "-q", "-t", IMAGE, str(IMAGE_DIR))
        sh("docker", "build", "-q", "--target", "builder", "-t", TOOLS_IMAGE, str(IMAGE_DIR))
    for image in (IMAGE, TOOLS_IMAGE):
        say(f"  {image} {image_id(image)}")
    teardown()
    if not fixtures:
        WORK.mkdir(exist_ok=True)
        return
    for d in (HOST, OVERRIDE, SECRETS / "tls", CERTS):
        d.mkdir(parents=True, exist_ok=True)
    sh("docker", "run", "--rm", "--network", "none", "-v", f"{HOST}:/base", "-v", f"{IMAGE_DIR}/prepare-host.sh:/p.sh:ro",
       TOOLS_IMAGE, "env", "SQLITE_UID=1500", "sh", "/p.sh", "/base")
    make_certificate(SECRETS / "tls" / "chain.pem", "mx.example.test")
    relay_ca = make_certificate(CERTS / "relay.pem", "peers")
    other_ca = make_certificate(CERTS / "other.pem", "peers")
    shutil.copy(relay_ca, SECRETS / "relay-ca.crt")
    shutil.copy(other_ca, SECRETS / "other-ca.crt")
    (SECRETS / "pgpass").write_text(f"*:*:mail:postfix_ro:{DB_PASSWORD}\n")
    (SECRETS / "mysql-password").write_text(MYSQL_RO_PASSWORD + "\n")
    os.chmod(CERTS / "relay.pem", 0o644)
    shutil.copy(make_certificate(CERTS / "mysql.pem", "mysql"), SECRETS / "mysql-ca.crt")
    os.chmod(CERTS / "mysql.pem", 0o644)
    shutil.copy(make_certificate(CERTS / "mariadb.pem", "mariadb"), SECRETS / "mariadb-ca.crt")
    os.chmod(CERTS / "mariadb.pem", 0o644)
    (SECRETS / "mysql.cf").write_text("tls_CAfile = /run/secrets/mysql-ca.crt\n"
                                      f"hosts = mysql\nuser = postfix\npassword = {MYSQL_PASSWORD}\ndbname = mail\n"
                                      "query = SELECT action FROM access WHERE address = '%s'\n")
    (SECRETS / "ldap.cf").write_text("server_host = ldap://ldap:389\nversion = 3\nsearch_base = dc=example,dc=test\nbind = yes\n"
                                     f"bind_dn = cn=admin,dc=example,dc=test\nbind_pw = {LDAP_PASSWORD}\n"
                                     "query_filter = (mail=%s)\nresult_attribute = description\n")
    as_root("chmod 600 /work/secrets/mysql.cf /work/secrets/ldap.cf")
    as_root("chown -R 10025 /work/secrets && chmod 600 /work/secrets/pgpass /work/secrets/mysql-password /work/secrets/tls/chain.pem && chmod 755 /work/secrets /work/secrets/tls && chmod 644 /work/secrets/*.crt")
    set_override()
    services = ["dovecot", "peers", "dns", "dns-public", database().service]
    if DATABASE == "postgresql":
        services += ["mysql", "ldap"]  # lookup tables of t28
        if not wanted or t35.__name__ in wanted:
            services.append("dane")  # its resolver
    compose("up", "-d", "--wait", *services)
    time.sleep(10)


def teardown():
    logs()  # kept for the search for secrets
    sh("docker", "rm", "-f", POSTFIX, check=False)
    sh("docker", "rm", "-f", "nxt-client", "nxt-export", *HOLDERS, check=False)
    remove_queue_volumes()
    compose("down", "-v", "--remove-orphans", check=False)
    if WORK.exists():
        sh("docker", "run", "--rm", "--network", "none", "-v", f"{HERE}:/t", BUSYBOX_FROM, "rm", "-rf", "/t/work", check=False)


def check_secrets_not_printed():
    say("== no secrets in output or logs")
    text = "\n".join(TRANSCRIPT) + compose("logs", "--no-log-prefix", check=False).stdout
    for secret in TEST_SECRETS:
        lines = [line for line in text.splitlines() if secret in line]
        expect(not lines, f"secret not printed ({len(lines)} lines)")


def main():
    wanted = sys.argv[1:]
    os.environ["NXT_WORK"] = str(WORK)
    if DATABASE not in DATABASES:
        say(f"NXT_DATABASE={DATABASE}: known are {', '.join(DATABASES)}")
        return 1
    plan = plan_for(DATABASE)
    missing = sorted(set(wanted) - {test.__name__ for test, _ in plan})
    if missing:
        say(f"not run for {DATABASE}: {', '.join(missing)}")
        return 1
    started, spent = time.time(), {}
    setup(fixtures=wanted != [t26.__name__], wanted=wanted)  # the scan needs only the image
    try:
        for test, transport in plan:
            if wanted and test.__name__ not in wanted:
                continue
            begun = time.time()
            say(f"\n== {test.__name__} [{transport}] {test.__doc__.strip().splitlines()[0]} (+{begun - started:.0f} s)")
            try:
                try:
                    remove_postfix()  # what setup or KEEP left does not count for this test
                finally:
                    COMPLAINTS.clear()
                test(transport)
            except Exception as error:  # a broken test must not hide the others
                expect(False, f"{test.__name__} [{transport}] raised {type(error).__name__}: {str(error)[-1500:]}")
            try:
                judge_complaints(test)
            except Exception as error:
                expect(False, f"the log of {test.__name__} can be judged: {type(error).__name__}")
            spent[test.__name__] = spent.get(test.__name__, 0) + time.time() - begun
        check_secrets_not_printed()
    finally:
        if not os.environ.get("KEEP"):
            teardown()
    say("\nseconds per test: " + " ".join(f"{name}={seconds:.0f}" for name, seconds in spent.items()))
    say(f"{DATABASE}: {time.time() - started:.0f} s")
    say(f"\n{len(FAILURES)} failed check(s)")
    for failure in FAILURES:
        say(f"  - {failure[:300]}")
    return 1 if FAILURES else 0


if __name__ == "__main__":
    sys.exit(main())
