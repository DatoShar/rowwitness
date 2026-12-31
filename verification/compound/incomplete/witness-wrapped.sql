-- RowWitness SQL case v1
-- Run only on a fresh, disposable in-memory database. Contains project SQL.
-- Runner mode: wrapped. A failing final CHECK reproduces the finding.
PRAGMA trusted_schema=OFF;
PRAGMA foreign_keys=ON;
CREATE TABLE orders(id INTEGER PRIMARY KEY, status TEXT NOT NULL, total INTEGER NOT NULL);
BEGIN;
PRAGMA defer_foreign_keys=ON;
INSERT INTO "orders" ("id", "status", "total") VALUES (101, 'cancelled', 0);
COMMIT;
-- The original typed row must be present before the upgrade.
SELECT (SELECT count(*) FROM main."orders" AS rw WHERE (typeof(rw."id") = 'integer' AND rw."id" COLLATE BINARY IS 101) AND (typeof(rw."status") = 'text' AND rw."status" COLLATE BINARY IS 'cancelled') AND (typeof(rw."total") = 'integer' AND rw."total" COLLATE BINARY IS 0)) >= 1 AS rowwitness_precondition;
-- BEGIN migration
BEGIN;
DELETE FROM orders WHERE status='cancelled' AND total=0;
UPDATE orders SET total=total WHERE id IS NULL;
COMMIT;
-- END migration
PRAGMA foreign_key_check;
SELECT (SELECT count(*) FROM main."orders" AS rw WHERE (typeof(rw."id") = 'integer' AND rw."id" COLLATE BINARY IS 101) AND (typeof(rw."status") = 'text' AND rw."status" COLLATE BINARY IS 'cancelled') AND (typeof(rw."total") = 'integer' AND rw."total" COLLATE BINARY IS 0)) AS after_copies;
CREATE TABLE "__rw_assertion" (
    ok INTEGER CONSTRAINT rowwitness_original_row_survives CHECK (ok = 1)
);
INSERT INTO "__rw_assertion" VALUES ((SELECT count(*) FROM main."orders" AS rw WHERE (typeof(rw."id") = 'integer' AND rw."id" COLLATE BINARY IS 101) AND (typeof(rw."status") = 'text' AND rw."status" COLLATE BINARY IS 'cancelled') AND (typeof(rw."total") = 'integer' AND rw."total" COLLATE BINARY IS 0)) >= 1);
