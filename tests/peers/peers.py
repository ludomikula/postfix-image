"""Stand-ins for the peers of Postfix: milter, policy service, token
introspection and SMTP receivers. Test code, not part of the image."""

import http.server
import json
import os
import socketserver
import ssl
import struct
import threading
from base64 import b64decode

MILTER_PORT = 9001
POLICY_PORT = 9002
INTROSPECT_PORT = 9003
MX_PORT = 25            # plain receiver for remote.test
RELAY_PORT = 2525       # relay: STARTTLS and PLAIN login required
OLD_TLS_PORT = 2526     # offers only TLS 1.1
RELAY_LOGIN = (b"relayuser", b"test-relay-password")
SOCKETS = {"milter": "/run/mail/milter/milter.sock", "policy": "/run/mail/policy/policy.sock"}
# Who may use which From address; matches postgres/00-schema.sql.
OWNERS = {"ann@example.test": {"ann@example.test", "info@other.test"}, "bob@example.test": {"bob@example.test"}}
# The control of the From test switches the ownership check off with this file.
NO_FROM_CHECK = "/certs/no-from-check"


def log(*parts):
    print(*parts, flush=True)


class Milter(socketserver.StreamRequestHandler):
    """Adds X-Filtered, refuses bodies with REJECT-ME and forged From headers."""

    def read_exact(self, count):
        data = self.rfile.read(count)
        if len(data) < count:
            raise EOFError
        return data

    def reply(self, code, data=b""):
        self.wfile.write(struct.pack(">I", len(data) + 1) + code + data)
        self.wfile.flush()

    def handle(self):
        macros, header_from, reject = {}, "", False
        try:
            while True:
                size = struct.unpack(">I", self.read_exact(4))[0]
                packet = self.read_exact(size)
                command, data = packet[:1], packet[1:]
                if command == b"O":
                    self.reply(b"O", struct.pack(">III", 6, 0x01, 0))
                elif command == b"D":
                    parts = data[1:].split(b"\0")
                    macros.update(zip(parts[0::2], parts[1::2]))
                elif command == b"Q":
                    return
                elif command == b"K":
                    continue
                elif command == b"A":
                    header_from, reject = "", False
                elif command == b"L":
                    name, value = data.split(b"\0")[:2]
                    if name.lower() == b"from":
                        header_from = value.decode().strip().split("<")[-1].rstrip(">").lower()
                    self.reply(b"c")
                elif command == b"B":
                    reject = reject or b"REJECT-ME" in data
                    self.reply(b"c")
                elif command == b"E":
                    user = macros.get(b"{auth_authen}", b"").decode()
                    daemon = macros.get(b"{daemon_name}", b"").decode()
                    checked = user and not os.path.exists(NO_FROM_CHECK)
                    if checked and header_from not in OWNERS.get(user, set()):
                        log("MILTER refused from", user, header_from, daemon)
                        self.reply(b"y", b"550 5.7.1 From header not owned\0")
                    elif reject:
                        log("MILTER refused body", daemon)
                        self.reply(b"y", b"550 5.7.1 stand-in milter refused\0")
                    else:
                        log("MILTER accepted", daemon, user or "-")
                        self.reply(b"h", b"X-Filtered\0yes\0")
                        self.reply(b"a")
                    header_from, reject = "", False
                else:
                    self.reply(b"c")
        except EOFError:
            return


class Policy(socketserver.StreamRequestHandler):
    """Refuses senders that start with policy-bad."""

    def handle(self):
        attributes = {}
        for raw in self.rfile:
            line = raw.decode().rstrip("\n")
            if line:
                name, _, value = line.partition("=")
                attributes[name] = value
                continue
            bad = attributes.get("sender", "").startswith("policy-bad")
            action = "550 5.7.1 stand-in policy refused" if bad else "DUNNO"
            log("POLICY", attributes.get("sender"), action)
            self.wfile.write(f"action={action}\n\n".encode())
            attributes = {}


class Introspection(http.server.BaseHTTPRequestHandler):
    """A token that starts with 'good' is active."""

    def do_POST(self):
        body = self.rfile.read(int(self.headers["content-length"])).decode()
        active = "token=good" in body
        answer = {"active": True, "username": "ann@example.test"} if active else {"active": False}
        data = json.dumps(answer).encode()
        self.send_response(200)
        self.send_header("content-type", "application/json")
        self.send_header("content-length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)
        log("INTROSPECT active=%s" % active)

    do_GET = do_POST

    def log_message(self, *args):
        pass


class Receiver(socketserver.BaseRequestHandler):
    """A minimal SMTP server that records what it got."""

    def handle(self):
        port = self.server.server_address[1]
        sock = self.request
        lines = sock.makefile("rb")
        tls = "none"
        envelope = []

        def send(text):
            sock.sendall((text + "\r\n").encode())

        send("220 receiver ESMTP")
        data_mode = False
        for raw in lines:
            line = raw.decode(errors="replace").rstrip("\r\n")
            if data_mode:
                if line == ".":
                    data_mode = False
                    log(f"RECEIVED port={port} tls={tls} auth=False {' '.join(envelope)}")
                    send("250 stored")
                continue
            verb = line.split(" ")[0].upper()
            if verb == "EHLO":
                offers = ["receiver"]
                if port != MX_PORT and tls == "none":
                    offers.append("STARTTLS")
                if port == RELAY_PORT and tls != "none":
                    offers.append("AUTH PLAIN")
                for offer in offers[:-1]:
                    send("250-" + offer)
                send("250 " + offers[-1])
            elif verb == "STARTTLS":
                send("220 go")
                context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
                context.load_cert_chain("/certs/relay.pem")
                if port == OLD_TLS_PORT:
                    context.set_ciphers("ALL:@SECLEVEL=0")
                    context.minimum_version = ssl.TLSVersion.TLSv1_1
                    context.maximum_version = ssl.TLSVersion.TLSv1_1
                try:
                    sock = context.wrap_socket(sock, server_side=True)
                except (ssl.SSLError, OSError) as error:
                    log(f"TLS failed port={port} {error}")
                    return
                lines = sock.makefile("rb")
                tls = sock.version()
                self.logged_in = False
                log(f"TLS established port={port} {tls}")
                for again in lines:
                    if self.command(again, send, envelope, port, tls, lines):
                        return
                return
            elif verb == "DATA":
                send("354 go")
                data_mode = True
            elif verb == "QUIT":
                send("221 bye")
                return
            elif port == RELAY_PORT and verb in ("MAIL", "RCPT", "DATA"):
                send("530 STARTTLS first")
            else:
                if verb in ("MAIL", "RCPT"):
                    envelope.append(line.split(":", 1)[1])
                send("250 ok")

    def command(self, raw, send, envelope, port, tls, lines):
        """One command after STARTTLS. Returns True when the session ends."""
        line = raw.decode(errors="replace").rstrip("\r\n")
        verb = line.split(" ")[0].upper()
        if verb == "EHLO":
            if port == RELAY_PORT:
                send("250-receiver")
                send("250 AUTH PLAIN")
            else:
                send("250 receiver")
        elif verb == "AUTH":
            _, user, password = b64decode(line.split(" ")[2]).split(b"\0")
            if (user, password) == RELAY_LOGIN:
                self.logged_in = True
                log("AUTH accepted")
                send("235 ok")
            else:
                log("AUTH refused")
                send("535 no")
        elif verb == "MAIL":
            if port == RELAY_PORT and not self.logged_in:
                send("530 login first")
            else:
                envelope.append(line.split(":", 1)[1])
                send("250 ok")
        elif verb == "RCPT":
            envelope.append(line.split(":", 1)[1])
            send("250 ok")
        elif verb == "DATA":
            send("354 go")
            for body in lines:
                if body.rstrip(b"\r\n") == b".":
                    break
            log(f"RECEIVED port={port} tls={tls} auth={self.logged_in} {' '.join(envelope)}")
            send("250 stored")
        elif verb == "QUIT":
            send("221 bye")
            return True
        else:
            send("250 ok")
        return False


class TCP(socketserver.ThreadingTCPServer):
    daemon_threads = True
    allow_reuse_address = True


class Unix(socketserver.ThreadingUnixStreamServer):
    daemon_threads = True


def main():
    os.umask(0o007)  # sockets 0660; the directory gives them the Postfix group
    servers = []
    for handler, name in ((Milter, "milter"), (Policy, "policy")):
        path = SOCKETS[name]
        if os.path.exists(path):
            os.unlink(path)
        servers.append(Unix(path, handler))
    servers += [TCP(("", MILTER_PORT), Milter), TCP(("", POLICY_PORT), Policy)]
    for port in (MX_PORT, RELAY_PORT, OLD_TLS_PORT):
        receiver = TCP(("", port), Receiver)
        servers.append(receiver)
    servers.append(http.server.ThreadingHTTPServer(("", INTROSPECT_PORT), Introspection))
    for server in servers:
        threading.Thread(target=server.serve_forever).start()
    log("peers up")


if __name__ == "__main__":
    main()
