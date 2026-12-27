"""SMTP client for TCP and UNIX sockets. Prints the dialogue; AUTH data is
never printed. Usage: client.py <host:port|/socket/path> [key=value ...]

tls=start|wrap  maxtls=1.1  auth=plain|xoauth2|oauthbearer:user:secret
pad=N (make the token N bytes)  ir=no (token on its own line)
from=  to=a,b  hfrom=  body=  size=N  bare=1 (smuggling)  cmd=VRFY x;ETRN y
early=1 (talk before the greeting)  repeat=N (mail transactions)
timeout=N (seconds to wait for a reply)
"""

import base64
import socket
import ssl
import sys
import warnings

TIMEOUT = 40


class Session:
    def __init__(self, target, timeout):
        if target.startswith("/"):
            self.sock = socket.socket(socket.AF_UNIX)
            self.sock.settimeout(timeout)
            self.sock.connect(target)
        else:
            host, port = target.rsplit(":", 1)
            self.sock = socket.create_connection((host, int(port)), timeout)
        self.file = self.sock.makefile("rb")

    def wrap(self, maxtls):
        context = ssl.create_default_context()
        context.check_hostname = False
        context.verify_mode = ssl.CERT_NONE
        if maxtls == "1.1":
            warnings.simplefilter("ignore", DeprecationWarning)
            context.set_ciphers("ALL:@SECLEVEL=0")
            context.minimum_version = ssl.TLSVersion.TLSv1_1
            context.maximum_version = ssl.TLSVersion.TLSv1_1
        self.sock = context.wrap_socket(self.sock)
        self.file = self.sock.makefile("rb")
        print("TLS:", self.sock.version(), flush=True)

    def reply(self):
        lines = []
        while True:
            line = self.file.readline().decode(errors="replace").rstrip("\r\n")
            if not line:
                lines.append("<closed>")
                break
            lines.append(line)
            if line[3:4] != "-":
                break
        print("S:", " | ".join(lines), flush=True)
        return lines[-1]

    def send(self, data):
        self.sock.sendall(data)

    def command(self, text, shown=None):
        print("C:", shown or text, flush=True)
        self.send(text.encode() + b"\r\n")
        return self.reply()


def login(session, spec, options):
    mechanism, user, secret = spec.split(":", 2)
    if "pad" in options:
        secret += "x" * (int(options["pad"]) - len(secret))
    raw = {
        "plain": f"\0{user}\0{secret}",
        "xoauth2": f"user={user}\x01auth=Bearer {secret}\x01\x01",
        "oauthbearer": f"n,a={user},\x01auth=Bearer {secret}\x01\x01",
    }[mechanism]
    encoded = base64.b64encode(raw.encode()).decode()
    name = mechanism.upper()
    if options.get("ir") == "no":
        reply = session.command(f"AUTH {name}")
        if reply.startswith("334"):
            reply = session.command(encoded, "<redacted>")
    else:
        reply = session.command(f"AUTH {name} {encoded}", f"AUTH {name} <redacted>")
    if reply.startswith("334"):  # OAuth error detail: acknowledge it
        reply = session.command("AQ==", "<ack>")
    return reply.startswith("235")


def transaction(session, options):
    session.command(f"MAIL FROM:<{options['from']}>")
    accepted = False
    for recipient in options.get("to", "").split(","):
        accepted |= session.command(f"RCPT TO:<{recipient}>").startswith("250")
    if not accepted or "body" not in options:
        return
    if not session.command("DATA").startswith("354"):
        return
    body = options["body"]
    header = f"From: {options.get('hfrom', options['from'])}\r\nSubject: {body}\r\n\r\n"
    text = header + body + "\r\n"
    if "size" in options:
        text += ("y" * 70 + "\r\n") * (int(options["size"]) // 72 + 1)
    if "bare" in options:
        # The smuggling sequence: a bare newline ends the data for a lax server.
        text += "\n.\nMAIL FROM:<smuggled@remote.test>\r\nRCPT TO:<bob@example.test>\r\nDATA\r\nSubject: smuggled\r\n\r\nsmuggled\r\n"
    print("C: <message>", flush=True)
    session.send(text.encode() + b".\r\n")
    session.reply()


def main():
    target = sys.argv[1]
    options = dict(argument.split("=", 1) for argument in sys.argv[2:])
    session = Session(target, int(options.get("timeout", TIMEOUT)))
    if options.get("tls") == "wrap":
        session.wrap(options.get("maxtls"))
    if "early" in options:
        session.send(b"EHLO early.test\r\n")
    greeting = session.reply()
    if not greeting.startswith("220"):
        return
    session.command("EHLO client.test")
    if options.get("tls") == "start":
        if not session.command("STARTTLS").startswith("220"):
            return
        session.wrap(options.get("maxtls"))
        session.command("EHLO client.test")
    if "auth" in options:
        login(session, options["auth"], options)
    for extra in filter(None, options.get("cmd", "").split(";")):
        session.command(extra)
    if "from" in options:
        for _ in range(int(options.get("repeat", "1"))):
            transaction(session, options)
            if int(options.get("repeat", "1")) > 1:
                session.command("RSET")
    session.command("QUIT")


if __name__ == "__main__":
    try:
        main()
    except (OSError, ssl.SSLError) as error:
        print("ERROR:", type(error).__name__, error, flush=True)
