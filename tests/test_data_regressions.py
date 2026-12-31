"""Independent cases supplied by the outside review."""
import unittest
from tests.test_engine import verify, BASIC
from rowwitness.witness import replay

DDL = BASIC + "CREATE TABLE notes(id INTEGER PRIMARY KEY, body TEXT, score INTEGER, ratio REAL);"
SINGLE = "CREATE TABLE notes(id INTEGER PRIMARY KEY, body TEXT, score INTEGER);"

class DataRegressions(unittest.TestCase):
    def assert_damage(self, sql, ddl=DDL, values="{}"):
        report, cases = verify(ddl, sql, values)
        self.assertEqual(report["status"], "review")
        self.assertTrue(cases)
        for case in cases.values():
            self.assertEqual(replay(case), 1)

    def test_null_drop(self):
        self.assert_damage("DELETE FROM notes WHERE body IS NULL;")

    def test_lowercase(self):
        self.assert_damage("UPDATE notes SET body=lower(body);")

    def test_trim(self):
        self.assert_damage("UPDATE notes SET body=trim(body);")

    def test_truncate(self):
        self.assert_damage("UPDATE notes SET body=substr(body,1,32);")

    def test_conditional_delete(self):
        self.assert_damage("DELETE FROM notes WHERE body='archived';")

    def test_conditional_update(self):
        self.assert_damage("UPDATE notes SET body='lost' WHERE score BETWEEN -900 AND -800;")

    def test_case_insensitive_dedupe(self):
        self.assert_damage("DELETE FROM notes WHERE id NOT IN (SELECT min(id) FROM notes GROUP BY lower(body));")

    def test_numeric_edges(self):
        for expr in ("score=0", "score<0", "score>2147483647", "ratio<0"):
            with self.subTest(expr=expr):
                self.assert_damage("DELETE FROM notes WHERE "+expr)

    def test_null_override(self):
        self.assert_damage("DELETE FROM notes WHERE body IS NULL;", values='{"notes":{"body":[null,"ok"]}}')

    def test_single_table(self):
        self.assert_damage("UPDATE notes SET body=lower(body);", SINGLE)

    def test_pragmas(self):
        report, _ = verify(DDL, "PRAGMA busy_timeout=5000; PRAGMA journal_mode=WAL; PRAGMA synchronous=NORMAL; ALTER TABLE notes ADD COLUMN extra TEXT;", modes=("direct",))
        self.assertEqual(report["status"], "no_loss_observed")

    def test_column_rename(self):
        report, _ = verify(DDL, "ALTER TABLE notes RENAME COLUMN body TO content; ALTER TABLE c RENAME COLUMN owner TO parent_id; ALTER TABLE p RENAME COLUMN id TO key;")
        self.assertEqual(report["status"], "no_loss_observed")

    def test_rename_does_not_hide_damage(self):
        self.assert_damage("ALTER TABLE notes RENAME COLUMN body TO content; UPDATE notes SET content=lower(content);")

    def test_unexercised_condition_reported(self):
        report, _ = verify(DDL, "DELETE FROM notes WHERE length(body)=12345 AND score=17001;")
        self.assertIn("coverage", report)
        self.assertTrue(report["coverage"]["unexercised"])

    def test_null_fk_override(self):
        report, cases = verify(BASIC, "DELETE FROM c WHERE owner IS NULL;", '{"c":{"owner":[null]}}')
        self.assertEqual(report["status"],"inconclusive")
        self.assertTrue(cases)
        self.assertTrue(all(replay(case)==1 for case in cases.values()))

    def test_quoted_chained_and_fk_renames(self):
        sql='ALTER TABLE main."p" RENAME "id" TO "key 1"; ALTER TABLE c RENAME COLUMN "owner" TO "owner 2"; ALTER TABLE c RENAME "owner 2" TO "last";'
        report,_=verify(BASIC,sql)
        self.assertEqual(report["status"],"no_loss_observed")
        report,cases=verify(BASIC,sql+'DELETE FROM c WHERE "last" IS NULL;')
        self.assertEqual(report["status"],"review")
        self.assertTrue(all(replay(case)==1 for case in cases.values()))

    def test_literal_boundaries_and_insert_conflict(self):
        for sql in ("DELETE FROM notes WHERE score=0x1000;",
                    "DELETE FROM notes WHERE ratio<0.00001 AND ratio>0;",
                    "DELETE FROM notes WHERE score>17001 AND score<17003;",
                    "UPDATE notes SET body='mismatch' WHERE body LIKE 'OLD-%';",
                    "INSERT OR REPLACE INTO notes(id,body) VALUES(123456,'new');"):
            with self.subTest(sql=sql):
                self.assert_damage(sql)

    def test_compound_gap_and_values_followup(self):
        sql="DELETE FROM notes WHERE score=700001 AND body='archive-unique';"
        report,_=verify(DDL,sql)
        self.assertEqual(report["status"],"review")
        self.assertFalse(report["coverage"]["blocking_conditions"])
        r,cases=verify(DDL,sql,'{"notes":{"score":[700001],"body":["archive-unique"]}}')
        self.assertEqual(r["status"],"inconclusive")
        self.assertTrue(cases)
        self.assertTrue(all(replay(case)==1 for case in cases.values()))

    def test_condition_observation_true_false_nested_unknown(self):
        sql="UPDATE notes SET body=body WHERE score=700001; DELETE FROM notes WHERE id IN (SELECT id FROM notes WHERE score=700001 AND body='a') AND 0;"
        r,_=verify(DDL,sql)
        self.assertEqual(r["status"],"inconclusive")
        measured=[c for c in r["coverage"]["conditions"] if c["condition"]=="WHERE score = 700001"]
        self.assertTrue(all(c["observed"]["true"] and c["observed"]["false"] for c in measured))
        self.assertTrue(measured)
        self.assertTrue(any(c["observed"] is not None for c in r["coverage"]["conditions"] if "SELECT" in c["condition"]))
        self.assertTrue(r["coverage"]["blocking_conditions"])

    def test_invalid_batch_retries_and_lists_gap(self):
        ddl="CREATE TABLE notes(id INTEGER PRIMARY KEY, body TEXT UNIQUE COLLATE NOCASE CHECK(length(body)<=24));"
        r,_=verify(ddl,"SELECT 1")
        self.assertEqual(r["status"],"no_loss_observed")
        self.assertTrue(r["coverage"]["skipped_probes"])
        observed=[v for p in r["coverage"]["probes"] for v in p["observed"]]
        self.assertIn("'RwCase'",observed)
        self.assertIn("'rwcase'",observed)

    def test_pragma_mode_mismatch_is_visible(self):
        r,_=verify(SINGLE,"PRAGMA synchronous=NORMAL; ALTER TABLE notes ADD COLUMN extra TEXT;")
        self.assertEqual(r["status"],"review")
        self.assertTrue(any(x["mode"]=="wrapped" and x["status"]=="rejected" for x in r["runs"]))
        self.assertTrue(any(x["mode"]=="direct" and x["shape"].startswith("edge-") for x in r["runs"]))

    def test_schema_pragma_and_empty_schema(self):
        r,_=verify("PRAGMA user_version=4;"+SINGLE,"PRAGMA user_version=5;")
        self.assertEqual(r["status"],"no_loss_observed")

    def test_common_pragmas_no_silent_storage_claim(self):
        r,_=verify(SINGLE,"PRAGMA journal_mode=WAL; PRAGMA busy_timeout=100; PRAGMA cache_size=-128; PRAGMA temp_store=MEMORY; PRAGMA optimize; PRAGMA read_uncommitted=0; PRAGMA application_id=123;")
        self.assertEqual(r["status"],"no_loss_observed")
        self.assertTrue(all(x["effective"]=="memory" for run in r["runs"] for x in run["pragmas"] if x["name"]=="journal_mode"))

    def test_case_and_text_matrix(self):
        """Independent populated SQLite oracle across declaration/nullability/mutation."""
        import sqlite3
        from contextlib import closing
        from itertools import product
        for typ,required,operation in product(("TEXT","VARCHAR(255)"),(""," NOT NULL"),
              ("lower(value)","trim(value)","substr(value,1,12)")):
            with self.subTest(typ=typ,required=required,operation=operation):
                ddl=f"CREATE TABLE t(id INTEGER PRIMARY KEY,value {typ}{required});"
                sql=f"UPDATE t SET value={operation};"
                with closing(sqlite3.connect(":memory:")) as db:
                    db.execute(ddl)
                    before=[(1,"  MiXeD  "),(2,"A"*1024),(3,"a"*1024)]
                    if not required: before.append((4,None))
                    db.executemany("INSERT INTO t VALUES(?,?)",before)
                    db.execute(sql)
                    self.assertNotEqual(db.execute("SELECT * FROM t ORDER BY id").fetchall(),before)
                self.assert_damage(sql,ddl)
