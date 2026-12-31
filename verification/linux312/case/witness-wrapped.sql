-- RowWitness SQL case v1
-- Run only on a fresh, disposable in-memory database. Contains project SQL.
-- Runner mode: wrapped. A failing final CHECK reproduces the finding.
PRAGMA trusted_schema=OFF;
PRAGMA foreign_keys=ON;
CREATE TABLE customer (
  id INTEGER PRIMARY KEY,
  name TEXT NOT NULL
);
CREATE TABLE orders (
  id INTEGER PRIMARY KEY,
  customer_id INTEGER NOT NULL REFERENCES customer(id) ON DELETE CASCADE,
  reference TEXT NOT NULL UNIQUE
);
CREATE TABLE receipt (
  order_id INTEGER NOT NULL REFERENCES orders(id) ON DELETE CASCADE,
  version INTEGER NOT NULL,
  body BLOB NOT NULL,
  PRIMARY KEY (order_id, version)
) WITHOUT ROWID;
CREATE TABLE category (id INTEGER PRIMARY KEY, label TEXT NOT NULL);
BEGIN;
PRAGMA defer_foreign_keys=ON;
INSERT INTO "customer" ("id", "name") VALUES (107, 'rw_108');
INSERT INTO "orders" ("id", "customer_id", "reference") VALUES (112, 107, 'rw_114');
INSERT INTO "receipt" ("order_id", "version", "body") VALUES (112, 119, X'0000000000000078');
COMMIT;
-- The original typed row must be present before the upgrade.
SELECT (SELECT count(*) FROM main."receipt" AS rw WHERE (typeof(rw."order_id") = 'integer' AND rw."order_id" COLLATE BINARY IS 112) AND (typeof(rw."version") = 'integer' AND rw."version" COLLATE BINARY IS 119) AND (typeof(rw."body") = 'blob' AND rw."body" COLLATE BINARY IS X'0000000000000078')) >= 1 AS rowwitness_precondition;
-- BEGIN migration
BEGIN;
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
COMMIT;
-- END migration
PRAGMA foreign_key_check;
SELECT (SELECT count(*) FROM main."receipt" AS rw WHERE (typeof(rw."order_id") = 'integer' AND rw."order_id" COLLATE BINARY IS 112) AND (typeof(rw."version") = 'integer' AND rw."version" COLLATE BINARY IS 119) AND (typeof(rw."body") = 'blob' AND rw."body" COLLATE BINARY IS X'0000000000000078')) AS after_copies;
CREATE TABLE "__rw_assertion" (
    ok INTEGER CONSTRAINT rowwitness_original_row_survives CHECK (ok = 1)
);
INSERT INTO "__rw_assertion" VALUES ((SELECT count(*) FROM main."receipt" AS rw WHERE (typeof(rw."order_id") = 'integer' AND rw."order_id" COLLATE BINARY IS 112) AND (typeof(rw."version") = 'integer' AND rw."version" COLLATE BINARY IS 119) AND (typeof(rw."body") = 'blob' AND rw."body" COLLATE BINARY IS X'0000000000000078')) >= 1);
