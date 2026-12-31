"""Measure ordinary post-upgrade checks and RowWitness on identical SQL scripts.

This fixture and the reference checks use the standard SQLite driver directly.
RowWitness receives only the starting DDL and migration, never these rows.
"""
import argparse
import json
from pathlib import Path
import sqlite3
import subprocess
import sys
import tempfile

ROOT = Path(__file__).resolve().parents[1]
EXAMPLES = ROOT / "rowwitness" / "examples"


def read(name):
    return (EXAMPLES / (name + ".sql")).read_text(encoding="utf8")


DDL = read("before")
LINKS = """CREATE TABLE member (id INTEGER PRIMARY KEY);
CREATE TABLE ticket (
    id INTEGER PRIMARY KEY,
    creator INTEGER REFERENCES member(id),
    assignee INTEGER REFERENCES member(id)
);"""
LINK_DATA = """
INSERT INTO member VALUES(11),(12);
INSERT INTO ticket VALUES(100,11,12),(200,12,11),(300,12,NULL);
"""
DATA = """
INSERT INTO customer VALUES (1,'Tamar'), (2,'Mariam');
INSERT INTO orders VALUES (10,1,'AZ-01'), (20,2,'AZ-02'), (30,2,'OLD-03');
INSERT INTO receipt VALUES (10,1,X'01'), (20,1,X'02'), (30,1,X'03');
INSERT INTO category VALUES (7,'stationery');
"""
REBUILD = read("rebuild")
SUBSET = "DELETE FROM orders WHERE reference LIKE 'OLD-%';"
VALUES = {"orders": {"reference": ["AZ-01", "AZ-02", "OLD-03"]}}

# "Expected" concerns the supplied hand-written data, independently checked below.
CASES = [
    ("Rebuild in an outer transaction", DDL, DATA, REBUILD, "wrapped", True, None),
    ("Same rebuild without a wrapper", DDL, DATA, REBUILD, "direct", False, None),
    ("Deferred checks during rebuild", DDL, DATA,
     REBUILD.replace("foreign_keys = OFF", "defer_foreign_keys = ON"), "wrapped", True, None),
    ("Additive ALTER", DDL, DATA, read("add-column"), "wrapped", False, None),
    ("Reassign to a valid customer", DDL, DATA, read("reassign"), "wrapped", True, None),
    ("Collapse sibling orders", DDL, DATA, read("collapse"), "wrapped", True, None),
    ("REPLACE an existing parent", DDL, DATA,
     "INSERT OR REPLACE INTO customer SELECT id,name FROM customer ORDER BY id LIMIT 1;",
     "wrapped", True, None),
    ("Remove one optional relationship", LINKS, LINK_DATA,
     "DELETE FROM ticket WHERE assignee IS NULL;", "wrapped", True, None),
    ("Copy creator into assignee", LINKS, LINK_DATA,
     "UPDATE ticket SET assignee=creator WHERE assignee IS NOT NULL;", "wrapped", True, None),
    ("Change a payload in place", DDL, DATA,
     "UPDATE receipt SET body=X'FF';", "wrapped", True, None),
    ("Add an index", DDL, DATA, "CREATE INDEX idx_owner ON orders(customer_id);",
     "wrapped", False, None),
    ("Backfill a new column only", DDL, DATA,
     "ALTER TABLE orders ADD COLUMN memo TEXT;UPDATE orders SET memo=upper(reference);",
     "wrapped", False, None),
    ("Domain condition without examples", DDL, DATA, SUBSET, "wrapped", True, None),
    ("Same condition with explicit values", DDL, DATA, SUBSET, "wrapped", True, VALUES),
]


def quote(name):
    return '"' + name.replace('"', '""') + '"'


def baseline(schema, inserts, migration, mode):
    db = sqlite3.connect(":memory:", isolation_level=None)
    try:
        db.executescript("PRAGMA foreign_keys=ON;\n" + schema + "\n" + inserts)
        tables = [r[0] for r in db.execute("SELECT name FROM sqlite_schema WHERE type='table'")]
        old_cols = {t: [x[1] for x in db.execute("PRAGMA table_info(" + quote(t) + ")")]
                    for t in tables}

        def rows(t):
            columns = ", ".join(quote(x) for x in old_cols[t])
            return sorted(db.execute("SELECT " + columns + " FROM " + quote(t)), key=repr)

        before = {t: rows(t) for t in tables}
        if mode == "wrapped":
            migration = "BEGIN;\n" + migration + "\nCOMMIT;"
        db.executescript(migration)
        after = {t: rows(t) for t in tables}
        fk = db.execute("PRAGMA foreign_key_check").fetchall()
        good = db.execute("PRAGMA integrity_check").fetchall() == [("ok",)]
        return {"integrity_and_fk_flagged": bool(fk) or not good,
                "counts_flagged": any(len(before[t]) != len(after[t]) for t in tables),
                "data_changed": before != after,
                "rows_before": {t: len(v) for t, v in before.items()},
                "rows_after": {t: len(v) for t, v in after.items()}}
    finally:
        db.close()


def measure(app):
    results = []
    with tempfile.TemporaryDirectory() as td:
        work = Path(td)
        for i, (name, schema, data, migration, mode, unsafe, overrides) in enumerate(CASES):
            empty = baseline(schema, "", migration, mode)
            ordinary = baseline(schema, data, migration, mode)
            assert ordinary["data_changed"] == unsafe, (name, ordinary)
            assert not empty["data_changed"] and not empty["integrity_and_fk_flagged"]
            (work/"before.sql").write_text(schema, encoding="utf8")
            (work/"change.sql").write_text(migration, encoding="utf8")
            folder = work / f"case-{i}"
            args = [*app, "check", "before.sql", "change.sql", "--mode", mode,
                    "--out", str(folder), "--json"]
            if overrides:
                (work/"values.json").write_text(json.dumps(overrides))
                args.extend(["--values", "values.json"])
            checked = subprocess.run(args, cwd=work, capture_output=True, timeout=30)
            assert checked.returncode in (0,1,2), (name, checked.stderr)
            report = json.loads(checked.stdout)
            assert json.loads((folder/"report.json").read_text()) == report
            # The tool must be honest about the specific value it cannot infer.
            expected_detection = unsafe
            observed=any(r["status"] != "preserved" for r in report.get("runs",[]))
            assert expected_detection == observed, (name, report)
            if expected_detection:
                witness, = report["witnesses"]
                result = subprocess.run([*app, "replay", str(folder/witness["file"])],
                                        cwd=work, capture_output=True, timeout=30)
                assert result.returncode == 1 and b"REPRODUCED" in result.stdout
                with_native_engine(folder/witness["file"])
            results.append(dict(name=name, mode=mode, **ordinary, empty_flagged=False,
                                rowwitness_flagged=observed, rowwitness_status=report["status"],
                                failing_shapes=[r["shape"] for r in report["runs"]
                                                if r["status"] != "preserved"]))
    trials = results[:-1]
    breaks = [r for r in trials if r["data_changed"]]
    controls = [r for r in trials if not r["data_changed"]]
    keys = ("empty_flagged","integrity_and_fk_flagged","counts_flagged","rowwitness_flagged")
    return {"sqlite":sqlite3.sqlite_version, "designed_cases":len(trials),
            "damaging_cases":len(breaks), "preserving_controls":len(controls),
            "caught_on_damaging": {k:sum(r[k] for r in breaks) for k in keys},
            "flagged_on_controls": {k:sum(r[k] for r in controls) for k in keys},
            "main_cases":trials, "domain_rerun":results[-1]}


def with_native_engine(path):
    db = sqlite3.connect(":memory:", isolation_level=None)
    try:
        try:
            db.executescript(path.read_text(encoding="utf-8"))
        except sqlite3.IntegrityError as exc:
            assert str(exc) == "CHECK constraint failed: rowwitness_original_row_survives"
        else:
            raise AssertionError("Native executescript did not confirm the failing assertion")
    finally:
        db.close()


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("executable", type=Path, help="path to rowwitness.pyz or installed CLI")
    file = parser.parse_args().executable.resolve()
    command = [sys.executable, "-I", str(file)] if file.suffix == ".pyz" else [str(file)]
    print(json.dumps(measure(command), indent=2))
