import json
import sqlite3
import unittest

from rowwitness.db import Unsupported
from rowwitness.runner import Experiment
from rowwitness.witness import replay
from tests.test_engine import verify, runs, BASE, BASIC, REBUILD


class AdversarialCases(unittest.TestCase):
    def test_non_null_set_default(self):
        ddl = BASIC.replace("owner INTEGER", "owner INTEGER DEFAULT 0").replace("CASCADE", "SET DEFAULT")
        report, _ = verify(ddl, "DELETE FROM p WHERE id <> 0;",
                           '{"p":{"id":[0,1,2]}}')
        run = runs(report, "paired")["direct"]
        change, = [f for f in run["findings"] if f["table"] == "c"]
        self.assertEqual(change["relinked"], 1)
        self.assertEqual(run["fk_violations"], 0)

    def test_update_cascades_and_generated_trigger_reassignment(self):
        ddl = BASIC.replace("ON DELETE CASCADE", "ON UPDATE CASCADE")
        report, _ = verify(ddl, "UPDATE p SET id=id+1000;")
        f = runs(report,"paired")["wrapped"]["findings"]
        self.assertEqual(next(item for item in f if item["table"] == "c")["relinked"], 2)
        changes = """CREATE TRIGGER move AFTER UPDATE ON category BEGIN
           UPDATE orders SET customer_id=(SELECT min(id) FROM customer);
           SELECT 'this ; is one string';
        END;
        UPDATE category SET label=label;"""
        report, _ = verify(BASE, changes)
        self.assertEqual(report["witnesses"][0]["trace"][-1]["line"], 5)

    def test_foreign_key_column_is_also_a_primary_key(self):
        s = "CREATE TABLE p(key TEXT PRIMARY KEY); CREATE TABLE c(key TEXT PRIMARY KEY REFERENCES p ON DELETE CASCADE);"
        report, cases = verify(s, "DELETE FROM p;")
        self.assertEqual(len(cases), 2)
        self.assertTrue(all(c["target"] == "c" for c in report["witnesses"]))

    def test_same_pk_reinserted_changed_payload(self):
        change = "INSERT OR REPLACE INTO receipt SELECT order_id, version, X'FE' FROM receipt;"
        report, _ = verify(BASE, change)
        f, = runs(report,"paired")["wrapped"]["findings"]
        self.assertEqual((f["before"],f["after"],f["changed"]), (2,2,2))

    def test_nullable_identity_arm_against_keyless_copies(self):
        ddl = BASIC + "CREATE TABLE bag(v TEXT COLLATE NOCASE);"
        report, cases = verify(ddl, "UPDATE bag SET v=upper(v);", '{"bag":{"v":["test"]}}')
        self.assertEqual(runs(report,"paired")["direct"]["findings"][0]["unmatched"], 2)
        self.assertEqual(replay(cases["witness-direct.sql"]), 1)

    def test_indicator_must_not_be_a_false_reproduction(self):
        _, scripts = verify(BASE, REBUILD)
        case = scripts["witness-wrapped.sql"]
        # Drop exactly the reduced receipt insert. It was already missing
        # before the upgrade, so claiming reproduction would be wrong.
        altered = "\n".join(s for s in case.splitlines() if 'INSERT INTO "receipt"' not in s)
        with self.assertRaisesRegex(Unsupported, "before migration"):
            replay(altered)
        with self.assertRaisesRegex(Unsupported, "precondition"):
            replay(case.replace("rowwitness_precondition","absent"))

    def test_external_identifiers_and_string_literals_stay_quoted(self):
        ddl = ('CREATE TABLE "odd;name"(code TEXT PRIMARY KEY);'
               'CREATE TABLE "customer ""item"""('
               '"id" INTEGER PRIMARY KEY, "group" TEXT REFERENCES "odd;name"(code));')
        vals = json.dumps({"odd;name": {"code": ["m'; --", "ქართული", "a;b"]}})
        report, cases = verify(ddl, 'DELETE FROM "customer ""item""";', vals)
        self.assertTrue(all(p["target"] == 'customer "item"' for p in report["witnesses"]))
        self.assertTrue(all(replay(case) == 1 for case in cases.values()))

    def test_bounds_for_tables_columns_and_inserts(self):
        over = BASIC + "".join(f"CREATE TABLE q{i}(id);" for i in range(99))
        with self.assertRaisesRegex(Unsupported,"100 ordinary tables"):
            Experiment.read(over, "SELECT 1")
        cols = ",".join("c"+str(i) for i in range(501))
        large = BASIC + "".join(f"CREATE TABLE wide{i}({cols});" for i in range(8))
        with self.assertRaisesRegex(Unsupported,"12000 seed"):
            verify(large, "SELECT 1")
        too_many_cols = BASIC + "CREATE TABLE wide(" + cols + "," + ",".join("d"+str(i) for i in range(12)) + ");"
        with self.assertRaisesRegex(Unsupported,"too many columns"):
            Experiment.read(too_many_cols, "SELECT 1")

    def test_like_hint_and_explicit_values(self):
        sql = "DELETE FROM orders WHERE reference LIKE 'OLD-%';"
        baseline, _ = verify(BASE,sql)
        self.assertEqual(baseline["status"], "review")
        with_domain, _ = verify(BASE,sql,'{"orders":{"reference":["new","older","OLD-id"]}}')
        self.assertEqual(with_domain["status"], "review")

    def test_rows_with_opaque_bytes_quotes_and_numbers(self):
        schema = BASIC + "CREATE TABLE matrix(a REAL,b TEXT,c BLOB,extra TEXT GENERATED ALWAYS AS ('same') STORED);"
        vals = json.dumps({"matrix":{"a":[-1.125,1.0e100,0.05],
                                     "b":["''","სცენა","\n;--"]}})
        report, scripts = verify(schema, "UPDATE matrix SET c=X''", vals)
        self.assertEqual(report["status"],"review")
        db = sqlite3.connect(":memory:")
        self.addCleanup(db.close)
        with self.assertRaisesRegex(sqlite3.IntegrityError, "rowwitness_original"):
            db.executescript(scripts["witness-wrapped.sql"])
