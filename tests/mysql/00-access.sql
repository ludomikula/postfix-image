-- Lookup table of test t28. The account uses MySQL 8's default caching_sha2_password.
CREATE TABLE access (address VARCHAR(320) PRIMARY KEY, action VARCHAR(100) NOT NULL);
INSERT INTO access VALUES ('mysql-bad@remote.test', 'REJECT mysql table');
