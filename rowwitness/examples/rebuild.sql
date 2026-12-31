-- Some runners start a transaction before reading this first line.
PRAGMA foreign_keys = OFF;
CREATE TABLE customer_new (
  id INTEGER PRIMARY KEY,
  name TEXT NOT NULL,
  preferred_language TEXT NOT NULL DEFAULT 'ka'
);
INSERT INTO customer_new (id, name) SELECT id, name FROM customer;
DROP TABLE customer;
ALTER TABLE customer_new RENAME TO customer;
PRAGMA foreign_keys = ON;
