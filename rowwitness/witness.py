"""Shrink a failing generated graph and emit an independently executable SQL test."""
from __future__ import annotations

import re
import sqlite3

from .db import MAX_STATEMENTS, Rejected, Unsupported, execute, ident, memory_db, quote, split_sql
from .fixtures import literal
from .sqlcoverage import mappings, update_mapping

MARKER = "-- RowWitness SQL case v1"
ASSERTION = "rowwitness_original_row_survives"
MAX_TRIALS = 80


def _symptoms(detail):
    return frozenset(k for k in ("missing_keys", "relinked", "changed", "unmatched")
                     if detail.get(k))


def _target(outcome, table, symptoms):
    for change in outcome.changes:
        info = change.detail
        if (change.example is not None and info["table"] == table
                and _symptoms(info) == symptoms):
            return change
    return None


def _minimize(experiment, origin, rows, selected, compare_mode):
    """Bounded chunk reduction. A candidate must commit a valid baseline first."""
    mode = origin.record["mode"]
    table = selected.detail["table"]
    symptoms = _symptoms(selected.detail)
    keep, trials = rows[:], 0
    granularity = 2
    while len(keep) > 1 and trials < MAX_TRIALS:
        size = (len(keep) + granularity - 1) // granularity
        reduced = False
        for start in range(0, len(keep), size):
            if trials >= MAX_TRIALS:
                break
            subset = keep[:start] + keep[start + size:]
            trials += 1
            try:
                attempt = experiment.run(mode, subset, "reduced")
                smaller = _target(attempt, table, symptoms)
                if not smaller:
                    continue
                if compare_mode:
                    control = experiment.run(compare_mode, subset, "reduced")
                    if control.record["status"] != "preserved":
                        continue
            except (Unsupported, Rejected, sqlite3.Error):
                continue
            keep, selected, reduced = subset, smaller, True
            granularity = max(2, granularity - 1)
            break
        if not reduced:
            if granularity >= len(keep):
                break
            granularity = min(len(keep), granularity * 2)
    return keep, selected, trials


def _count_query(table, row, mapping=None):
    types = {int: "integer", str: "text", bytes: "blob", type(None): "null", float: "real"}
    checks = []
    for col, value in zip(table.columns.values(), row, strict=True):
        field = "rw." + quote((mapping or {}).get(ident(col.name), col.name))
        checks.append(f"(typeof({field}) = '{types[type(value)]}' "
                      f"AND {field} COLLATE BINARY IS {literal(value)})")
    return f"SELECT count(*) FROM main.{quote(table.name)} AS rw WHERE " + " AND ".join(checks)


def _diagnose(experiment, rows, mode, target, table):
    """A separate instrumented replay finds the last transition to absence."""
    trace = []
    mapping=mappings(experiment.tables)

    def observe(db, st):
        if st:
            update_mapping(mapping,st)
        query=_count_query(table,target.example,mapping[ident(table.name)])
        try:
            count = db.execute(query).fetchone()[0]
        except sqlite3.OperationalError:
            # The target itself can be absent briefly during a rebuild.
            count = None
        if not trace or trace[-1]["copies"] != count:
            trace.append({"line": st.line if st else 0,
                          "operation": st.text.split()[0].strip(";")[:24].upper() if st else "SEED",
                          "copies": count})

    outcome = experiment.run(mode, rows, "trace", observe=observe)
    if not _target(outcome, target.detail["table"], _symptoms(target.detail)):
        raise Unsupported("instrumented run disagreed with the original run")
    if (not trace or trace[0]["copies"] != target.copies or trace[-1]["copies"] is None
            or trace[-1]["copies"] >= target.copies):
        raise Unsupported("could not confirm the original row independently")
    return trace


def _script(exp, mode, rows, query, target, post_query):
    # Use a standalone SQLite assertion so the case still works outside Python.
    schema = "\n".join(s.text for s in exp.schema)
    migration = "\n".join(s.text for s in exp.migration)
    if mode == "wrapped":
        migration = "BEGIN;\n" + migration + "\nCOMMIT;"
    seeds = "\n".join(row.sql for row in rows)
    return f"""{MARKER}
-- Run only on a fresh, disposable in-memory database. Contains project SQL.
-- Runner mode: {mode}. A failing final CHECK reproduces the finding.
PRAGMA trusted_schema=OFF;
PRAGMA foreign_keys=ON;
{schema}
BEGIN;
PRAGMA defer_foreign_keys=ON;
{seeds}
COMMIT;
-- The original typed row must be present before the upgrade.
SELECT ({query}) >= {target.copies} AS rowwitness_precondition;
-- BEGIN migration
{migration}
-- END migration
PRAGMA foreign_key_check;
SELECT ({post_query}) AS after_copies;
CREATE TABLE "__rw_assertion" (
    ok INTEGER CONSTRAINT {ASSERTION} CHECK (ok = 1)
);
INSERT INTO "__rw_assertion" VALUES (({post_query}) >= {target.copies});
"""


def replay(text):
    """Replay trusted SQL without opening a physical database."""
    if not text.startswith(MARKER + "\n"):
        raise Unsupported("expected a RowWitness SQL case")
    stmts = split_sql(text, "witness", limit=3 * MAX_STATEMENTS)
    if not re.match(r'INSERT INTO "__rw_assertion" VALUES ', stmts[-1].text):
        raise Unsupported("witness has no final assertion")
    preconditions = [i for i, st in enumerate(stmts)
                     if st.text.endswith(" AS rowwitness_precondition;")]
    if len(preconditions) != 1:
        raise Unsupported("witness requires one original-row precondition")

    def require_present(row):
        if row != (1,):
            raise Unsupported("witness does not contain the required row before migration")

    with memory_db() as db:
        for i, stmt in enumerate(stmts):
            try:
                observe = require_present if i == preconditions[0] else None
                execute(db, stmt, "replay", observe_first=observe)
            except Rejected as exc:
                if i == len(stmts) - 1 and exc.detail == f"CHECK constraint failed: {ASSERTION}":
                    return 1
                raise Unsupported(f"witness failed before the expected assertion: {exc}") from exc
        if db.in_transaction:
            raise Unsupported("unclosed transaction in replay")
    return 0


def witnesses(experiment, attempts, modes):
    """One deep, reproducible row-level failure per mode, plus the full matrix."""
    for mode in modes:
        candidates = [(result, rows, change) for result, rows in attempts
                      if result.record["mode"] == mode for change in result.changes
                      if change.example is not None]
        if not candidates:
            continue
        origin, original, selected = max(
            candidates, key=lambda x: (len(x[2].detail["path"]), -len(x[1])))
        control = next((run.record["mode"] for run, _ in attempts
                        if run.record["mode"] != mode
                        and run.record["shape"] == origin.record["shape"]
                        and run.record["status"] == "preserved"), None)
        rows, target, trials = _minimize(experiment, origin, original, selected, control)
        table = experiment.tables[ident(target.detail["table"])]
        query = _count_query(table, target.example)
        trace = _diagnose(experiment, rows, mode, target, table)
        mapping=mappings(experiment.tables)
        for st in experiment.migration:
            update_mapping(mapping,st)
        post_query=_count_query(table,target.example,mapping[ident(table.name)])
        text = _script(experiment, mode, rows, query, target,post_query)
        if replay(text) != 1:
            raise Unsupported("independent SQL assertion did not reproduce the finding")
        yield ({"mode": mode, "shape": origin.record["shape"], "target": table.name,
                "initial_inserts": len(original), "reduced_inserts": len(rows),
                "reduction_trials": trials, "control_preserved": control,
                "trace": trace, "file": f"witness-{mode}.sql"}, text)
