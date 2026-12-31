"""Compare against a separate driver, fixed hand-seeded data and native executescript."""
from itertools import product
import sqlite3
import unittest

from rowwitness.fixtures import generate, SHAPES
from rowwitness.runner import Experiment, MODES

ACTIONS = ("CASCADE", "SET NULL", "SET DEFAULT", "NO ACTION", "RESTRICT")
GUARDS = ("bare", "disable", "defer")
KINDS = ("INTEGER", "TEXT", "BLOB")
DIMENSIONS = (KINDS, (1, 2), (False, True), ACTIONS, GUARDS, MODES)


def inputs(kind, arity, without_rowid, action, guard):
    columns = ", ".join(f"k{i} {kind} NOT NULL" for i in range(arity))
    keys = ", ".join(f"k{i}" for i in range(arity))
    links = ", ".join(f"f{i} {kind} DEFAULT NULL" for i in range(arity))
    foreign = ", ".join(f"f{i}" for i in range(arity))
    suffix = " WITHOUT ROWID" if without_rowid else ""
    spec = f"({columns}, PRIMARY KEY ({keys})){suffix}"
    schema = f"""CREATE TABLE parent {spec};
        CREATE TABLE child (id INTEGER PRIMARY KEY, {links},
            FOREIGN KEY ({foreign}) REFERENCES parent ({keys}) ON DELETE {action}){suffix};"""
    prefix = {"bare": "", "disable": "PRAGMA foreign_keys=OFF;",
              "defer": "PRAGMA defer_foreign_keys=ON;"}[guard]
    migration = f"""{prefix}
        CREATE TABLE updated {spec};
        INSERT INTO updated SELECT * FROM parent;
        DROP TABLE parent;
        ALTER TABLE updated RENAME TO parent;
        PRAGMA foreign_keys=ON;"""
    return schema, migration


def native(schema, migration, kind, arity, mode):
    # The oracle uses no RowWitness SQL parsing, fixture logic or comparison code.
    db = sqlite3.connect(":memory:", isolation_level=None)
    try:
        db.executescript("PRAGMA foreign_keys=ON;\n" + schema)
        convert = {"TEXT": str, "INTEGER": int, "BLOB": lambda x: bytes([x])}[kind]
        link = [convert(71 + x) for x in range(arity)]
        params = ",".join("?" for _ in link)
        db.execute(f"INSERT INTO parent VALUES ({params})", link)
        db.execute(f"INSERT INTO child VALUES (1, {params})", link)
        if mode == "wrapped":
            migration = "BEGIN;\n" + migration + "\nCOMMIT;"
        try:
            db.executescript(migration)
        except sqlite3.IntegrityError:
            return "rejected"
        rows = list(db.execute("SELECT * FROM child"))
        if rows != [tuple([1] + link)]:
            return "violation"
        assert db.execute("PRAGMA foreign_key_check").fetchall() == []
        return "preserved"
    finally:
        db.close()


class EngineMatrix(unittest.TestCase):
    def test_native_driver_agreement(self):
        count = 0
        for params in product(*DIMENSIONS):
            with self.subTest(case=params):
                kind, arity, _, action, guard, mode = params
                schema, sql = inputs(*params[:-1])
                expected = native(schema, sql, kind, arity, mode)
                exp = Experiment.read(schema, sql)
                for shape in SHAPES:
                    rows = generate(exp.tables, {}, shape)
                    outcome = exp.run(mode, rows, shape, full=True)
                    actual = outcome.record
                    self.assertEqual(actual["status"], expected, (params, shape, actual))
                    if expected == "violation":
                        defect, = actual["findings"]
                        self.assertEqual(defect["table"], "child")
                        self.assertIn("missing_keys" if action == "CASCADE" else "relinked", defect)
                    count += 1
        self.assertEqual(count, 1440)
