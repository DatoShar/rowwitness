import sqlite3
import unittest

from rowwitness.__main__ import example
from rowwitness.db import (MAX_BYTES, MAX_STATEMENTS, Unsupported,
                           ident, memory_db, prepare, quote, split_sql)
from rowwitness.fixtures import domains, generate, seed, SHAPES
from rowwitness.report import check
from rowwitness.runner import Experiment, MODES
from rowwitness.witness import replay, ASSERTION


BASE = example("before")
REBUILD = example("rebuild")
ADD = example("add-column")
BASIC = """
CREATE TABLE p(id INTEGER PRIMARY KEY);
CREATE TABLE c(id INTEGER PRIMARY KEY, owner INTEGER REFERENCES p(id) ON DELETE CASCADE);
"""


def verify(schema, sql, values="{}", modes=MODES):
    return check(Experiment.read(schema, sql, values), modes)


def runs(report, shape):
    return {r["mode"]: r for r in report["runs"] if r["shape"] == shape}


class ScriptTests(unittest.TestCase):
    def test_trigger_boundaries_comments_and_quotes(self):
        sql = """ -- leading
/*before*/ CREATE TRIGGER trig AFTER UPDATE ON p
BEGIN
  UPDATE c SET owner = new.id WHERE owner = old.id;
  SELECT CASE WHEN 'a;b' = '' THEN RAISE(ABORT, 'a;b') END;
END; -- trailing ;
/* ; */ SELECT 'it''s ; here' -- a line comment
"""
        parts = split_sql(sql)
        self.assertEqual([s.line for s in parts], [2, 7])
        self.assertIn("END;", parts[0].text)
        self.assertEqual(verify(BASIC, sql)[0]["status"], "inconclusive")

    def test_multiple_same_line_and_final_statement(self):
        parts = split_sql(";; SELECT 1;SELECT 'x;';/* hi */SELECT 3")
        self.assertEqual(len(parts), 3)
        self.assertEqual([s.line for s in parts], [1, 1, 1])
        self.assertTrue(sqlite3.complete_statement(parts[-1].text))

    def test_malformed_and_bounds(self):
        for bad in ("", ";; -- empty", "/*", "SELECT '", "CREATE TRIGGER x BEGIN SELECT 1;",
                    "SELECT '\x00';", " " * (MAX_BYTES+1), "SELECT 1;" * (MAX_STATEMENTS+1),
                    "SELECT '" + ";"*20000 + "';"):
            with self.subTest(bad=bad[:30]), self.assertRaises(Unsupported):
                split_sql(bad)
        self.assertEqual(len(split_sql("SELECT 1;" * MAX_STATEMENTS)), MAX_STATEMENTS)
        self.assertEqual(len(split_sql("SELECT 1;" + " " * (MAX_BYTES-9))), 1)

    def test_invalid_schema(self):
        for bad in ("CREATE VIEW only_view AS SELECT 1;", "SELECT 1;", "CREATE TABL q(a)",
                    BASIC + "INSERT INTO p VALUES(1);",
                    BASIC + "CREATE TABLE z AS SELECT 1 AS i;",
                    "CREATE TABLE q(x REFERENCES absent(id));",
                    "CREATE TABLE p(x);CREATE TABLE q(y REFERENCES p);",
                    "CREATE TABLE p(id PRIMARY KEY); CREATE TABLE q(x REFERENCES p(z));",
                    "CREATE TABLE p(id PRIMARY KEY); CREATE TABLE q(id, f AS (id) REFERENCES p(id));"):
            with self.subTest(schema=bad), self.assertRaises(Unsupported):
                Experiment.read(bad, "SELECT 1")

    def test_quotes_and_implicit_composite(self):
        schema = '''
        CREATE TABLE "თანამშრომელი" ("k;1" TEXT, "k""2" INTEGER,
           PRIMARY KEY ("k;1","k""2")) WITHOUT ROWID;
        CREATE TABLE "line; item" (ID INT PRIMARY KEY, "order" TEXT, c INTEGER,
           FOREIGN KEY ("order", c) REFERENCES "თანამშრომელი" ON DELETE CASCADE) STRICT;
        '''
        self.assertEqual(ident("日ÀID"), "日Àid")
        self.assertEqual(quote('a"b'), '"a""b"')
        result, cases = verify(schema, 'DELETE FROM "თანამშრომელი"')
        self.assertEqual(len(cases), 2)
        self.assertEqual(runs(result, "paired")["wrapped"]["status"], "violation")
        self.assertTrue(all(replay(script) == 1 for script in cases.values()))

    def test_mode_with_own_transaction(self):
        sql = "BEGIN IMMEDIATE; ALTER TABLE p ADD COLUMN b; COMMIT;"
        self.assertEqual(verify(BASIC, sql, modes=("direct",))[0]["status"], "no_loss_observed")
        with self.assertRaisesRegex(Unsupported, "--mode direct"):
            verify(BASIC, sql)
        with self.assertRaisesRegex(Unsupported, "open transaction"):
            verify(BASIC, "BEGIN; SELECT 1;", modes=("direct",))

    def test_unavailable_extensions_and_pragma(self):
        for sql in ("CREATE VIRTUAL TABLE debug USING fts5(t);", "PRAGMA writable_schema=ON;",
                    "PRAGMA foreign_keys = maybe;", "PRAGMA writable_schema=ON;",
                    "SELECT load_extension('x');", "CREATE TEMP TABLE z(i);",
                    "DETACH disk;", "SELECT * FROM nonexistent;", "select ?;", ".read data.sql"):
            with self.subTest(sql=sql), self.assertRaises(Unsupported):
                verify(BASIC, sql)

    def test_runaway_statement_limit(self):
        sql = "WITH RECURSIVE series(x) AS (VALUES(1) UNION ALL SELECT x+1 FROM series) SELECT SUM(x) FROM series;"
        with self.assertRaisesRegex(Unsupported, "work limit"):
            verify(BASIC, sql)

    def test_result_limit(self):
        sql = """CREATE TABLE bulk(x);
        WITH RECURSIVE counter(i) AS (VALUES(1) UNION ALL SELECT i+1 FROM counter WHERE i<3001)
        INSERT INTO bulk SELECT * FROM counter;"""
        with self.assertRaisesRegex(Unsupported, "too large"):
            verify(BASIC, sql)


class GeneratorTests(unittest.TestCase):
    def test_fk_domains_and_three_graphs(self):
        exp = Experiment.read(BASIC, "SELECT 1")
        for shape, count in SHAPES.items():
            with self.subTest(shape=shape), memory_db() as db:
                tables = prepare(db, exp.schema)
                rows = generate(tables, {}, shape)
                seed(db, rows, tables)
                self.assertFalse(db.in_transaction)
                self.assertEqual(db.execute("PRAGMA defer_foreign_keys").fetchone(), (0,))
                self.assertEqual(db.execute("PRAGMA foreign_key_check").fetchall(), [])
                children = list(db.execute("SELECT owner FROM c ORDER BY id"))
                parents = list(db.execute("SELECT id FROM p ORDER BY id"))
                self.assertEqual(len(children), count)
                if shape == "paired":
                    self.assertEqual(children, parents)
                elif shape == "crossed":
                    self.assertEqual(children, parents[1:] + parents[:1])
                elif shape == "shared":
                    self.assertEqual(children, [parents[0], parents[0], parents[1]])
                else:
                    self.assertEqual(children, [(None,), *parents[1:]])

    def test_cycles_unique_foreign_key_and_self_reference(self):
        for schema in (
            "CREATE TABLE a(id INTEGER PRIMARY KEY, b TEXT NOT NULL REFERENCES b(id));"
            "CREATE TABLE b(id TEXT PRIMARY KEY, a INTEGER NOT NULL REFERENCES a(id));",
            "CREATE TABLE a(id INTEGER PRIMARY KEY, other INTEGER REFERENCES a(id) UNIQUE);",
            "CREATE TABLE a(id INTEGER PRIMARY KEY REFERENCES a(id));",
            "CREATE TABLE a(id TEXT PRIMARY KEY REFERENCES b(id));"
            "CREATE TABLE b(id TEXT PRIMARY KEY REFERENCES a(id));",
            "CREATE TABLE a(id INTEGER PRIMARY KEY, parent INTEGER REFERENCES a(id));",
        ):
            with self.subTest(schema=schema):
                report, _ = verify(schema, "ALTER TABLE a ADD COLUMN val TEXT;")
                self.assertEqual(report["status"], "no_loss_observed")

    def test_types_key_alternatives_and_generated_columns(self):
        schema = '''
            CREATE TABLE p (id INTEGER PRIMARY KEY, code TEXT COLLATE NOCASE UNIQUE, n REAL,
                payload BLOB, flag BOOLEAN, units NUMERIC, seen TEXT AS (upper(code)) STORED);
            CREATE TABLE c (id INTEGER PRIMARY KEY, name TEXT REFERENCES P(CODE)) STRICT;
        '''
        report, _ = verify(schema, "CREATE INDEX look ON c(name); CREATE VIEW v AS SELECT * FROM p")
        self.assertEqual(report["status"], "no_loss_observed")
        self.assertEqual(report["declared_foreign_keys"], 1)

    def test_value_override_and_single_quote(self):
        schema = BASIC + "CREATE TABLE labels(kind TEXT CHECK (kind IN ('A','B''s')));"
        with self.assertRaisesRegex(Unsupported, "--values"):
            verify(schema, "SELECT 1")
        report, cases = verify(schema, "DELETE FROM labels", '{"labels":{"kind":["A","B\'s"]}}')
        self.assertEqual(report["status"], "review")
        self.assertEqual(replay(cases["witness-wrapped.sql"]), 1)

    def test_invalid_overrides(self):
        spec = Experiment.read(BASIC, "SELECT 1")
        for bad in ["", '[]', '{"c":null}', '{"x":{"fk":[1]}}', '{"p":{"fake":[1]}}',
                    '{"p":{"id":[]}}', '{"p":{"id":[null]}}', '{"p":{"id":[true]}}',
                    '{"p":{"id":[9223372036854775808]}}', '{"p":{"id":[NaN]}}',
                    '{"p":{"id":[1],"ID":[2]}}', '{"p":{"id":["\\u0000"]}}']:
            with self.subTest(values=bad), self.assertRaises(Unsupported):
                domains(bad, spec.tables)
        with self.assertRaisesRegex(Unsupported, "conflicting overrides"):
            verify(BASIC, "SELECT 1", '{"p":{"id":[1,2,3]},"c":{"owner":[4,5,6]}}')

    def test_triggers_cannot_silently_discard_fixtures(self):
        sql = BASIC + "CREATE TRIGGER ignore_c BEFORE INSERT ON c BEGIN SELECT RAISE(IGNORE); END;"
        with self.assertRaisesRegex(Unsupported, "coverage"):
            verify(sql, "SELECT 1")

    def test_many_to_many_foreign_keys(self):
        sql = """CREATE TABLE l(id INT PRIMARY KEY);
            CREATE TABLE r(id INT PRIMARY KEY);
            CREATE TABLE bridge(a INT REFERENCES l(id), b INT REFERENCES r(id),
            PRIMARY KEY(a,b)) WITHOUT ROWID;"""
        self.assertEqual(verify(sql, "SELECT 1")[0]["status"], "no_loss_observed")


class PreservationTests(unittest.TestCase):
    def test_missed_by_empty_and_post_checks(self):
        report, cases = verify(BASE, REBUILD)
        self.assertEqual(len([r for r in report["runs"] if r["shape"] in ("empty", *SHAPES)]), 10)
        for mode, outcome in runs(report, "empty").items():
            self.assertEqual(outcome["status"], "preserved")
        for shape, n in SHAPES.items():
            pair = runs(report, shape)
            self.assertEqual(pair["direct"]["status"], "preserved")
            failed = pair["wrapped"]
            self.assertEqual(failed["fk_violations"], 0)
            self.assertTrue(failed["integrity_ok"])
            self.assertEqual([f["missing_keys"] for f in failed["findings"]], [n, n])
            self.assertEqual(failed["pragmas"][0]["effective"], 1)
        self.assertEqual(set(cases), {"witness-wrapped.sql"})
        proof = report["witnesses"][0]
        self.assertEqual((proof["initial_inserts"], proof["reduced_inserts"]), (8,3))
        self.assertEqual(proof["trace"][-1], {"line": 9, "operation": "DROP", "copies": 0})
        self.assertEqual(proof["control_preserved"], "direct")

    def test_independent_sql_replay_and_fix(self):
        _, cases = verify(BASE, REBUILD)
        case = cases["witness-wrapped.sql"]
        # The native SQLite script runner is independent of our statement splitter.
        db = sqlite3.connect(":memory:")
        self.addCleanup(db.close)
        with self.assertRaisesRegex(sqlite3.IntegrityError, ASSERTION):
            db.executescript(case)
        self.assertEqual(db.execute("SELECT count(*) FROM receipt").fetchone(), (0,))
        self.assertEqual(db.execute("PRAGMA foreign_key_check").fetchall(), [])
        prefix = case.split("-- BEGIN migration")[0]
        suffix = case.split("-- END migration")[1]
        with_fix = prefix + "BEGIN;\n" + ADD + "\nCOMMIT;\n" + suffix
        self.assertEqual(replay(with_fix), 0)
        for bad in ("", "SELECT 1;", prefix, case.replace("BEGIN;", "ERROR;", 1)):
            with self.assertRaises(Unsupported):
                replay(bad)

    def test_constant_count_and_valid_fk_is_still_a_defect(self):
        report, cases = verify(BASE, example("reassign"))
        self.assertEqual(len(cases), 2)
        for item in runs(report, "paired").values():
            f, = item["findings"]
            self.assertEqual((f["before"], f["after"], f["relinked"]), (2,2,1))
            self.assertEqual(f["columns"], ["customer_id"])
            self.assertEqual(item["fk_violations"], 0)
            self.assertTrue(item["integrity_ok"])

    def test_only_shared_exposes_sibling_loss(self):
        report, cases = verify(BASE, example("collapse"))
        for run in report["runs"]:
            if run["shape"] in ("empty", *SHAPES):
                self.assertEqual(run["status"] == "violation", run["shape"] == "shared")
        self.assertEqual(len(cases), 2)

    def test_only_crossed_exposes_swapped_links(self):
        schema = """CREATE TABLE user(id INT PRIMARY KEY);
            CREATE TABLE ticket(id INT PRIMARY KEY, creator INT REFERENCES user,
                           handler INT REFERENCES user);"""
        report, _ = verify(schema, "UPDATE ticket SET creator=handler;")
        for r in report["runs"]:
            if r["shape"] in ("empty", *SHAPES):
                self.assertEqual(r["status"] == "violation", r["shape"] == "crossed")

    def test_optional_catches_loss_of_unassigned_children(self):
        report, _ = verify(BASIC,"DELETE FROM c WHERE owner IS NULL;")
        for r in report["runs"]:
            if r["shape"] in ("empty", *SHAPES):
                self.assertEqual(r["status"] == "violation", r["shape"] == "optional")

    def test_old_columns_and_foreign_key_actions(self):
        for change, kind in [
            ("DROP TABLE c", "table_removed"),
            ("CREATE TABLE tmp(id INTEGER PRIMARY KEY);INSERT INTO tmp SELECT id FROM c; DROP TABLE c; ALTER TABLE tmp RENAME TO c;", "columns_removed"),
            ("CREATE TABLE tmp(id, owner);INSERT INTO tmp SELECT * FROM c;"
             "DROP TABLE c;ALTER TABLE tmp RENAME TO c;", "primary_key_changed"),
            ("CREATE TABLE tmp(id INTEGER PRIMARY KEY,owner INTEGER REFERENCES p(id));"
             "INSERT INTO tmp SELECT * FROM c; DROP TABLE c; ALTER TABLE tmp RENAME TO c;",
             "foreign_key_changed"),
        ]:
            with self.subTest(change=change):
                report, _ = verify(BASIC, change)
                self.assertIn(kind, {f["kind"] for f in runs(report, "paired")["wrapped"]["findings"]})

    def test_accepted_reorder_add_row_and_index(self):
        change = """CREATE TABLE tmp(owner INTEGER REFERENCES p ON DELETE CASCADE,
                    id INTEGER PRIMARY KEY, info TEXT DEFAULT 'extra');
                    INSERT INTO tmp (owner,id) SELECT owner,id FROM c;
                    DROP TABLE c; ALTER TABLE tmp RENAME TO c;
                    CREATE TABLE qlog(id INTEGER PRIMARY KEY); INSERT INTO qlog VALUES(999);CREATE INDEX q ON c(owner);"""
        self.assertEqual(verify(BASIC, change)[0]["status"], "no_loss_observed")
        self.assertEqual(verify(BASE, ADD)[0]["status"], "no_loss_observed")

    def test_keyless_duplicates_and_type_changes(self):
        schema = BASIC + "CREATE TABLE bag (value);"
        report, cases = verify(schema, "DELETE FROM bag WHERE rowid = 1;",
                               '{"bag":{"value":[1]}}')
        self.assertEqual(runs(report,"paired")["direct"]["findings"][0]["unmatched"], 1)
        self.assertEqual(replay(cases["witness-direct.sql"]), 1)
        typed, cases = verify(schema, "UPDATE bag SET value=CAST(value AS REAL);")
        self.assertEqual(typed["status"], "review")
        self.assertEqual(replay(cases["witness-direct.sql"]), 1)

    def test_non_relationship_value_changes(self):
        for stmt in ("UPDATE receipt SET body=X'00';", "UPDATE customer SET name=upper(name);",
                     "UPDATE customer SET name=char(65,0,66);"):
            report, _ = verify(BASE, stmt)
            self.assertEqual(runs(report, "paired")["wrapped"]["findings"][0]["changed"], 2)

    def test_disabled_fk_and_invalid_postcondition(self):
        a, _ = verify(BASIC, "PRAGMA foreign_keys=OFF;", modes=("direct",))
        self.assertEqual(a["status"], "review")
        b, _ = verify(BASIC, "PRAGMA foreign_keys=OFF; DELETE FROM p; PRAGMA foreign_keys=ON;",
                      modes=("direct",))
        self.assertEqual(runs(b, "paired")["direct"]["fk_violations"], 2)
        self.assertEqual(runs(b, "paired")["direct"]["foreign_keys"], 1)

    def test_seeded_rejection_is_not_presented_as_silent_loss(self):
        schema = BASIC.replace("CASCADE", "NO ACTION")
        for sql in ["DELETE FROM p;", "PRAGMA defer_foreign_keys=ON;DELETE FROM p;"]:
            result, cases = verify(schema, sql)
            failed = runs(result,"paired")["wrapped"]
            self.assertEqual(failed["status"], "rejected")
            self.assertEqual(cases, {})
            self.assertIn("FOREIGN KEY", failed["error"])

    def test_deterministic(self):
        self.assertEqual(verify(BASE, REBUILD), verify(BASE, REBUILD))


if __name__ == "__main__":
    unittest.main()
