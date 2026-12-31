"""Regression from the independent 1.1 review."""
import unittest
from rowwitness.runner import Experiment, MODES
from rowwitness.report import check
from rowwitness.witness import replay

class CompoundRegression(unittest.TestCase):
    def test_cancelled_zero_total(self):
        ddl = "CREATE TABLE orders(id INTEGER PRIMARY KEY,status TEXT NOT NULL,total INTEGER NOT NULL);"
        migration = "DELETE FROM orders WHERE status='cancelled' AND total=0;"
        report, cases = check(Experiment.read(ddl, migration), MODES)
        self.assertEqual(report["status"], "review")
        self.assertTrue(cases)
        self.assertTrue(all(replay(sql)==1 for sql in cases.values()))


class PredicateCoverage(unittest.TestCase):
    DDL = "CREATE TABLE p(id INTEGER PRIMARY KEY, flag INTEGER NOT NULL, tag TEXT NOT NULL); CREATE TABLE t(id INTEGER PRIMARY KEY, owner INTEGER NOT NULL REFERENCES p, amount INTEGER NOT NULL, status TEXT NOT NULL, memo TEXT);"

    def run_case(self, sql, expected="review"):
        report,cases=check(Experiment.read(self.DDL,sql),MODES)
        self.assertEqual(report["status"],expected)
        if expected=="review":
            self.assertTrue(cases)
            self.assertFalse(report["coverage"]["blocking_conditions"])
            self.assertTrue(all(replay(w)==1 for w in cases.values()))
        return report,cases

    def test_case_and_between_in_not(self):
        self.run_case("UPDATE t SET memo=CASE WHEN NOT(status NOT IN ('retired','cancelled') OR amount NOT BETWEEN -8 AND -6) THEN 'changed' ELSE memo END;")

    def test_case_first_match_and_where(self):
        self.run_case("UPDATE t SET memo=CASE status WHEN 'retired' THEN 'lost' WHEN 'cancelled' THEN 'gone' ELSE memo END WHERE amount=12;")

    def test_self_join_distinct_alias_roles(self):
        self.run_case("UPDATE t SET memo='changed' WHERE EXISTS (SELECT 1 FROM p a JOIN p b ON a.id<>b.id WHERE a.id=t.owner AND a.flag=8 AND b.tag='match') AND amount=8;")

    def test_correlated_aliases_can_refer_to_same_parent(self):
        self.run_case("UPDATE t SET memo='changed' WHERE EXISTS (SELECT 1 FROM p a WHERE a.id=t.owner AND a.flag=8) AND EXISTS (SELECT 1 FROM p b WHERE b.id=t.owner AND b.tag='match') AND amount=8;")

    def test_update_from_narrow_join(self):
        self.run_case("UPDATE t SET memo='changed' FROM p AS a WHERE a.id=t.owner AND a.flag=8 AND t.amount=8;")

    def test_cte(self):
        self.run_case("WITH chosen AS (SELECT id FROM t WHERE status='retired' AND amount=12) UPDATE t SET memo='changed' WHERE id IN (SELECT id FROM chosen);")

    def test_impossible_and_unknown_are_inconclusive(self):
        for sql in ("DELETE FROM t WHERE amount=3 AND amount=4;",
                    "UPDATE t SET memo=memo WHERE random()=1;",
                    "UPDATE t SET memo=memo WHERE id IS NULL;",
                    "UPDATE t SET memo=memo WHERE EXISTS(SELECT id FROM p GROUP BY id HAVING count(*)>3);"):
            with self.subTest(sql=sql):
                report,_=self.run_case(sql,"inconclusive")
                self.assertTrue(report["coverage"]["blocking_conditions"])

    def test_incomplete_coverage_retains_proven_loss(self):
        r,w=check(Experiment.read(self.DDL,"DELETE FROM t WHERE memo IS NULL;",'{"t":{"memo":[null]}}'),MODES)
        self.assertEqual(r["status"],"inconclusive")
        self.assertTrue(w)
        self.assertTrue(all(replay(s)==1 for s in w.values()))

    def test_trigger_derived_tables(self):
        ddl="""CREATE TABLE t(id INTEGER PRIMARY KEY, n INTEGER NOT NULL);
        CREATE TABLE summary(id INTEGER PRIMARY KEY REFERENCES t, n INTEGER NOT NULL);
        CREATE TRIGGER t_i AFTER INSERT ON t BEGIN INSERT INTO summary VALUES(new.id,new.n); END;"""
        r,w=check(Experiment.read(ddl,"UPDATE summary SET n=0 WHERE n>0;"),MODES)
        self.assertEqual(r["status"],"review")
        self.assertIn("summary",r["coverage"]["trigger_populated_tables"])
        self.assertTrue(w)

    def test_trigger_conditional_path_visible(self):
        ddl="""CREATE TABLE t(id INTEGER PRIMARY KEY, n INTEGER NOT NULL);
        CREATE TRIGGER t_u AFTER UPDATE ON t WHEN new.n>0 BEGIN DELETE FROM t WHERE id=new.id; END;"""
        r,w=check(Experiment.read(ddl,"UPDATE t SET n=n;"),MODES)
        self.assertEqual(r["status"],"inconclusive")
        self.assertTrue(w)
        self.assertTrue(any("trigger t_u" in c["condition"] for c in r["coverage"]["blocking_conditions"]))


if __name__ == "__main__":
    unittest.main()
