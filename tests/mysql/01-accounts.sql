-- Accounts of the MySQL and MariaDB test runs. The character set is utf8mb4 with its
-- default collation, which ignores case and accents: the queries must cope with that.
CREATE TABLE mail.domains (
  name VARCHAR(255) PRIMARY KEY, active BOOLEAN NOT NULL DEFAULT true) CHARACTER SET utf8mb4;
CREATE TABLE mail.mailboxes (
  id BIGINT AUTO_INCREMENT PRIMARY KEY,
  domain VARCHAR(255) NOT NULL, local_part VARCHAR(64) NOT NULL,
  active BOOLEAN NOT NULL DEFAULT true, UNIQUE (domain, local_part),
  FOREIGN KEY (domain) REFERENCES mail.domains (name)) CHARACTER SET utf8mb4;
CREATE TABLE mail.aliases (
  domain VARCHAR(255) NOT NULL, local_part VARCHAR(64) NOT NULL, mailbox_id BIGINT NOT NULL,
  active BOOLEAN NOT NULL DEFAULT true, PRIMARY KEY (domain, local_part, mailbox_id),
  FOREIGN KEY (domain) REFERENCES mail.domains (name),
  FOREIGN KEY (mailbox_id) REFERENCES mail.mailboxes (id) ON DELETE CASCADE) CHARACTER SET utf8mb4;
CREATE TABLE mail.sender_grants (
  domain VARCHAR(255) NOT NULL, local_part VARCHAR(64) NOT NULL, mailbox_id BIGINT NOT NULL,
  PRIMARY KEY (domain, local_part, mailbox_id),
  FOREIGN KEY (domain) REFERENCES mail.domains (name),
  FOREIGN KEY (mailbox_id) REFERENCES mail.mailboxes (id) ON DELETE CASCADE) CHARACTER SET utf8mb4;
CREATE USER 'postfix_ro'@'%' IDENTIFIED BY 'test-ro # pw''s "x"';
GRANT SELECT ON mail.* TO 'postfix_ro'@'%';

INSERT INTO mail.domains VALUES ('example.test', true), ('other.test', true), ('off.test', false);
INSERT INTO mail.mailboxes (domain, local_part, active) VALUES
  ('example.test', 'ann', true), ('example.test', 'bob', true), ('example.test', 'gone', false), ('off.test', 'x', true), ('example.test', 'jose', true);
INSERT INTO mail.aliases (domain, local_part, mailbox_id) SELECT 'other.test', 'info', id FROM mail.mailboxes WHERE local_part IN ('ann', 'bob');
INSERT INTO mail.aliases (domain, local_part, mailbox_id) SELECT 'other.test', 'dead', id FROM mail.mailboxes WHERE local_part = 'gone';
INSERT INTO mail.aliases (domain, local_part, mailbox_id) SELECT 'other.test', 'ungranted', id FROM mail.mailboxes WHERE local_part = 'bob';
INSERT INTO mail.sender_grants SELECT 'other.test', 'info', id FROM mail.mailboxes WHERE local_part = 'ann';
