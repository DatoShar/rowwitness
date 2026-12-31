"""Black-box checks against either the source checkout or the release executable."""
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

from rowwitness.__main__ import example
from rowwitness.report import save

ROOT = Path(__file__).resolve().parents[1]
APP = os.environ.get("ROWWITNESS_TEST_APP")
RUN = [sys.executable, "-m", "rowwitness"]
if APP:
    RUN = [sys.executable, "-I", APP] if APP.endswith(".pyz") else [APP]


class Commands(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.schema = self.root / "საწყისი schema.sql"
        self.change = self.root / "change.sql"
        self.folder = self.root / "proof"
        self.schema.write_text(example("before"), encoding="utf-8-sig")
        self.change.write_text(example("rebuild"), encoding="utf-8")

    def command(self, *args, code):
        result = subprocess.run([*RUN, *map(str, args)], cwd=self.root if APP else ROOT,
                                timeout=15, capture_output=True, text=True, encoding="utf-8")
        self.assertEqual(result.returncode, code, (result.stdout, result.stderr))
        self.assertNotIn("Traceback", result.stderr)
        return result

    def check(self, *extra, code):
        return self.command("check", self.schema, self.change, *extra, code=code)

    def test_demo_and_help(self):
        res = self.command("demo", code=0)
        self.assertIn("Demo complete", res.stdout)
        self.assertIn("relinked", res.stdout)
        self.assertIn("migration line 9 (DROP)", res.stdout)
        self.assertIn("SQLite", self.command("--help", code=0).stdout)
        self.assertIn("RowWitness", self.command("--version", code=0).stdout)

    def test_saved_reports_reproduce_and_input_unchanged(self):
        original = [p.read_bytes() for p in (self.schema, self.change)]
        cmd = self.check("--json", "--out", self.folder, code=1)
        self.assertFalse(cmd.stderr)
        report = json.loads(cmd.stdout)
        self.assertEqual(report["status"], "review")
        self.assertEqual(json.loads((self.folder/"report.json").read_text()), report)
        proof, = report["witnesses"]
        file = self.folder / proof["file"]
        self.assertIn("REPRODUCED", self.command("replay", file, code=1).stdout)
        self.assertEqual(original, [p.read_bytes() for p in (self.schema, self.change)])
        self.assertEqual(len(list(self.folder.iterdir())), 2)

    def test_omitting_output_writes_nothing(self):
        paths = set(self.root.iterdir())
        result = self.check("--mode", "wrapped", code=1)
        self.assertIn("stayed ON",result.stdout)
        self.assertIn("missing keys", result.stdout)
        self.assertEqual(set(self.root.iterdir()), paths)
        self.assertIn("NO LOSS OBSERVED", self.check("--mode", "direct", code=0).stdout)

    def test_fixed_with_no_failing_artifact(self):
        self.change.write_text(example("add-column"))
        res = self.check("--out", self.folder, "--json", code=0)
        self.assertEqual(json.loads(res.stdout)["witnesses"], [])
        self.assertEqual([p.name for p in self.folder.iterdir()], ["report.json"])

    def test_no_clobber_or_partial_report(self):
        self.folder.mkdir()
        sentinel = self.folder / "report.json"
        sentinel.write_text("precious")
        self.assertIn("already exists", self.check("--out", self.folder, code=2).stderr)
        self.assertEqual(sentinel.read_text(),"precious")
        self.assertEqual(list(self.folder.iterdir()), [sentinel])
        # Simulate a write failure with a real filesystem path beyond NAME_MAX.
        partial = self.root / "incomplete"
        with self.assertRaises(OSError):
            save(partial, {}, {"first.sql": "hi", "x"*320: "test"})
        self.assertFalse(partial.exists())

    def test_output_parent_error(self):
        missing = self.root / "no" / "such"
        res = self.check("--out", missing, "--json", code=2)
        self.assertEqual(json.loads(res.stdout)["status"], "inconclusive")
        self.assertFalse(missing.exists())

    def test_missing_bad_and_huge_inputs(self):
        self.check("--mode", "automatic", code=2)
        self.command("replay", self.schema, code=2)
        self.command("check", self.root/"absent.sql", self.change, code=2)
        for content in (b"", b"SELECT '\xff';", b"\x00", b"CREATE TABLE oops (",
                        b"SELECT 1;" + b" " * (1024*1024)):
            self.change.write_bytes(content)
            result = self.check("--json", "--out", self.folder, code=2)
            self.assertEqual(json.loads(result.stdout)["status"], "inconclusive")
            self.assertFalse(self.folder.exists())

    def test_filesystem_sql_is_blocked(self):
        other = self.root / "other.db"
        for statement in (f"ATTACH DATABASE '{other}' AS aux;",
                          f"VACUUM INTO '{other}';", "PRAGMA temp_store_directory = '.';"):
            with self.subTest(sql=statement):
                self.change.write_text(statement)
                self.check("--json", code=2)
                self.assertFalse(other.exists())

    def test_optional_values_file(self):
        self.schema.write_text(example("before") + "CREATE TABLE state(s TEXT CHECK (s IN ('new','old')));")
        self.change.write_text(example("add-column"))
        self.assertIn("--values", self.check(code=2).stderr)
        values = self.root / "values.json"
        values.write_text('{"state":{"s":["new","old"]}}')
        self.check("--values", values, code=0)
        values.write_text('{"bad":')
        self.check("--values", values, code=2)

    def test_inconclusive_output_keeps_concrete_witness(self):
        self.schema.write_text("CREATE TABLE orders(id INTEGER PRIMARY KEY,status TEXT NOT NULL,total INTEGER NOT NULL);")
        self.change.write_text("DELETE FROM orders WHERE status='cancelled' AND total=0; UPDATE orders SET total=total WHERE id IS NULL;")
        result = self.check("--json", "--out", self.folder, code=2)
        report = json.loads(result.stdout)
        self.assertEqual(report["status"], "inconclusive")
        self.assertTrue(report["coverage"]["blocking_conditions"])
        self.assertTrue(report["witnesses"])
        self.assertEqual(json.loads((self.folder/"report.json").read_text()), report)
        for proof in report["witnesses"]:
            self.command("replay", self.folder/proof["file"], code=1)
        human = self.check(code=2).stdout
        self.assertTrue(human.startswith("INCONCLUSIVE (exit 2)"))
        self.assertIn("NOT EXERCISED", human)

    def test_returning_case_is_unmeasured(self):
        self.schema.write_text("CREATE TABLE t(id INTEGER PRIMARY KEY, n INTEGER NOT NULL);")
        self.change.write_text("UPDATE t SET n=n RETURNING CASE WHEN n=2 THEN 1 ELSE 0 END;")
        report = json.loads(self.check("--json", code=2).stdout)
        self.assertEqual(report["status"], "inconclusive")
        self.assertTrue(report["coverage"]["blocking_conditions"])

    def test_unsupported_is_never_a_pass(self):
        self.change.write_text("BEGIN; SELECT 1; COMMIT;")
        result = self.check("--json", code=2)
        self.assertIn("--mode direct", result.stderr)
        self.assertEqual(json.loads(result.stdout)["status"], "inconclusive")
        self.check("--mode", "direct", code=0)


if __name__ == "__main__":
    unittest.main()
