CREATE TABLE mail.domains (
  name TEXT PRIMARY KEY CHECK (name = lower(name)), active BOOLEAN NOT NULL DEFAULT 1);
CREATE TABLE mail.mailboxes (
  id INTEGER PRIMARY KEY, domain TEXT NOT NULL REFERENCES domains, local_part TEXT NOT NULL CHECK (local_part = lower(local_part)),
  active BOOLEAN NOT NULL DEFAULT 1, UNIQUE (domain, local_part));
CREATE TABLE mail.aliases (
  domain TEXT NOT NULL REFERENCES domains, local_part TEXT NOT NULL CHECK (local_part = lower(local_part)),
  mailbox_id INTEGER NOT NULL REFERENCES mailboxes ON DELETE CASCADE,
  active BOOLEAN NOT NULL DEFAULT 1, PRIMARY KEY (domain, local_part, mailbox_id));
CREATE TABLE mail.sender_grants (
  domain TEXT NOT NULL REFERENCES domains, local_part TEXT NOT NULL CHECK (local_part = lower(local_part)),
  mailbox_id INTEGER NOT NULL REFERENCES mailboxes ON DELETE CASCADE, PRIMARY KEY (domain, local_part, mailbox_id));

INSERT INTO mail.domains VALUES ('example.test', true), ('other.test', true), ('off.test', false);
INSERT INTO mail.mailboxes (domain, local_part, active) VALUES
  ('example.test', 'ann', true), ('example.test', 'bob', true), ('example.test', 'gone', false), ('off.test', 'x', true), ('example.test', 'jose', true);
INSERT INTO mail.aliases (domain, local_part, mailbox_id) SELECT 'other.test', 'info', id FROM mail.mailboxes WHERE local_part IN ('ann', 'bob');
INSERT INTO mail.aliases (domain, local_part, mailbox_id) SELECT 'other.test', 'dead', id FROM mail.mailboxes WHERE local_part = 'gone';
INSERT INTO mail.aliases (domain, local_part, mailbox_id) SELECT 'other.test', 'ungranted', id FROM mail.mailboxes WHERE local_part = 'bob';
INSERT INTO mail.sender_grants SELECT 'other.test', 'info', id FROM mail.mailboxes WHERE local_part = 'ann';
