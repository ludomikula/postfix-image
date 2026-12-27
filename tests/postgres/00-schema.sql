-- Test database: the minimum schema Postfix needs plus test accounts.
CREATE ROLE postfix_ro LOGIN PASSWORD 'test-db-password';
CREATE DATABASE mail;
\c mail
CREATE SCHEMA mail;
CREATE TABLE mail.domains (
  name text PRIMARY KEY CHECK (name = lower(name)), active boolean NOT NULL DEFAULT true);
CREATE TABLE mail.mailboxes (
  id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
  domain text NOT NULL REFERENCES mail.domains, local_part text NOT NULL CHECK (local_part = lower(local_part)),
  active boolean NOT NULL DEFAULT true, UNIQUE (domain, local_part));
CREATE TABLE mail.aliases (
  domain text NOT NULL REFERENCES mail.domains, local_part text NOT NULL CHECK (local_part = lower(local_part)),
  mailbox_id bigint NOT NULL REFERENCES mail.mailboxes ON DELETE CASCADE,
  active boolean NOT NULL DEFAULT true, PRIMARY KEY (domain, local_part, mailbox_id));
CREATE TABLE mail.sender_grants (
  domain text NOT NULL REFERENCES mail.domains, local_part text NOT NULL CHECK (local_part = lower(local_part)),
  mailbox_id bigint NOT NULL REFERENCES mail.mailboxes ON DELETE CASCADE, PRIMARY KEY (domain, local_part, mailbox_id));
GRANT USAGE ON SCHEMA mail TO postfix_ro;
GRANT SELECT ON ALL TABLES IN SCHEMA mail TO postfix_ro;

INSERT INTO mail.domains VALUES ('example.test', true), ('other.test', true), ('off.test', false);
INSERT INTO mail.mailboxes (domain, local_part, active) VALUES
  ('example.test', 'ann', true), ('example.test', 'bob', true), ('example.test', 'gone', false), ('off.test', 'x', true), ('example.test', 'jose', true);
INSERT INTO mail.aliases (domain, local_part, mailbox_id) SELECT 'other.test', 'info', id FROM mail.mailboxes WHERE local_part IN ('ann', 'bob');
INSERT INTO mail.aliases (domain, local_part, mailbox_id) SELECT 'other.test', 'dead', id FROM mail.mailboxes WHERE local_part = 'gone';
INSERT INTO mail.aliases (domain, local_part, mailbox_id) SELECT 'other.test', 'ungranted', id FROM mail.mailboxes WHERE local_part = 'bob';
INSERT INTO mail.sender_grants SELECT 'other.test', 'info', id FROM mail.mailboxes WHERE local_part = 'ann';
