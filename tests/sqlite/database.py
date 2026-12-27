"""The account database of the SQLite tests. Without an argument: creates it and keeps it open.
With one: runs that statement. It is attached as "mail", so that statements read as on the servers."""

import os
import sqlite3
import sys
import time

PATH, SCHEMA = "/run/mail-sqlite/mail.db", "/sqlite/00-schema.sql"
os.umask(0o027)
new = not os.path.exists(PATH)
database = sqlite3.connect(":memory:", timeout=30, isolation_level=None)
database.execute("ATTACH ? AS mail", (PATH,))
if len(sys.argv) > 1:
    database.execute(sys.argv[1])
    sys.exit()
if new:
    database.execute("PRAGMA mail.journal_mode = WAL")
    with open(SCHEMA) as schema:
        database.executescript(schema.read())
database.execute("SELECT count(*) FROM mail.domains").fetchone()  # opens the file, which creates -shm
print("ready", flush=True)
while True:
    time.sleep(3600)
