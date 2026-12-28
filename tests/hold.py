"""Holds many SMTP sessions in the middle of DATA. Usage: hold.py <host:port> <sessions> <sender> <recipient>
[tls=start|wrap] [auth=user:secret]
A login is only sent over TLS, so auth needs tls.

Prints "held {...}" when every session has got as far as it can, waits for a line on standard input, ends the
messages and prints "end {...}". Both count the last reply of each session. The secret is never printed.
"""

import base64
import collections
import socket
import ssl
import sys
import threading

TIMEOUT = 60
REPLIES = {"STARTTLS": "220", "AUTH": "235", "DATA": "354"}  # every other step: 250
BODY = (b"x" * 76 + b"\r\n") * 200

target, sessions, sender, recipient = sys.argv[1], int(sys.argv[2]), sys.argv[3], sys.argv[4]
options = dict(option.split("=", 1) for option in sys.argv[5:])
if "auth" in options and options.get("tls") not in ("start", "wrap"):
    sys.exit("auth needs tls=start or tls=wrap")
held, ended = [], []  # the last reply of each session
settled = threading.Barrier(sessions + 1)
go_on = threading.Event()
context = ssl.create_default_context()
context.check_hostname = False
context.verify_mode = ssl.CERT_NONE


class Session:
    def __init__(self):
        host, port = target.rsplit(":", 1)
        self.sock = socket.create_connection((host, int(port)), TIMEOUT)
        self.file = self.sock.makefile("rb")
        if options.get("tls") == "wrap":
            self.wrap()

    def wrap(self):
        self.sock = context.wrap_socket(self.sock)
        self.file = self.sock.makefile("rb")

    def command(self, text):
        self.sock.sendall(text.encode() + b"\r\n")
        return self.reply()

    def reply(self):
        while True:
            line = self.file.readline().decode()
            if line[3:4] != "-":
                return line[:3] or "closed"

    def until_data(self):
        """354 once the body is sent, or which reply stopped the session before that."""
        steps = ["EHLO client.test"]
        if options.get("tls") == "start":
            steps += ["STARTTLS", "EHLO client.test"]
        if "auth" in options:
            user, secret = options["auth"].split(":", 1)
            steps.append("AUTH PLAIN " + base64.b64encode(f"\0{user}\0{secret}".encode()).decode())
        code = self.reply()
        if code != "220":
            return f"{code} as greeting"
        for step in (*steps, f"MAIL FROM:<{sender}>", f"RCPT TO:<{recipient}>", "DATA"):
            code = self.command(step)
            # Nothing but the reply that the step asks for: no login without TLS, no session without its login.
            if code != REPLIES.get(step.split()[0], "250"):
                return f"{code} to {step.split()[0]}"  # never the bare 354 of a session that got its body
            if step == "STARTTLS":
                self.wrap()
        if code == "354":
            self.sock.sendall(f"From: {sender}\r\nSubject: held\r\n\r\n".encode() + BODY)
        return code


def hold():
    session, code = None, None
    try:
        session = Session()
        code = session.until_data()
    except (OSError, ValueError) as error:  # ValueError: a reply that is not text
        code = type(error).__name__
    held.append(code)
    settled.wait()
    go_on.wait()
    if code == "354":
        try:
            ended.append(session.command("."))
        except (OSError, ValueError) as error:
            ended.append(type(error).__name__)


threads = [threading.Thread(target=hold) for _ in range(sessions)]
for thread in threads:
    thread.start()
settled.wait()
print("held", dict(collections.Counter(held)), flush=True)
sys.stdin.readline()
go_on.set()
for thread in threads:
    thread.join()
print("end", dict(collections.Counter(ended)), flush=True)
