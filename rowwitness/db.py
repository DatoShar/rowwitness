"""SQLite supplies the parser, catalog and execution engine for each experiment."""
from __future__ import annotations

import re
import sqlite3 as sql
from contextlib import contextmanager
from dataclasses import dataclass

MAX_BYTES = 1_048_576
MAX_ROWS = 3000
MAX_STATEMENTS = 400
MAX_CELLS = 40_000


class Unsupported(ValueError):
    """The checker cannot make a reliable observation."""


class Rejected(Exception):
    """The database rejected SQL under the selected execution mode."""

    def __init__(self, line, detail):
        self.line = line
        self.detail = str(detail)
        super().__init__(f"line {line}: {detail}" if line else str(detail))


def quote(s):
    return '"' + s.replace('"', '""') + '"'


def ident(s):
    # SQLite's built-in identifier folding is ASCII-only.
    return s.translate(_LOWER)


_LOWER = str.maketrans("ABCDEFGHIJKLMNOPQRSTUVWXYZ", "abcdefghijklmnopqrstuvwxyz")


@dataclass(frozen=True)
class Statement:
    text: str
    line: int


def split_sql(text: str, label="SQL", *, limit=MAX_STATEMENTS) -> list[Statement]:
    """Ask SQLite which semicolons end statements, including CREATE TRIGGER."""
    if "\0" in text or len(text.encode("utf-8")) > MAX_BYTES:
        raise Unsupported(f"{label}: NUL byte or input exceeds {MAX_BYTES} bytes")
    pos, out, budget = 0, [], 0
    while pos < len(text):
        if text[pos] in " \n\r\t\f;":
            pos += 1
        elif text.startswith("--", pos):
            nl = text.find("\n", pos)
            pos = len(text) if nl < 0 else nl + 1
        elif text.startswith("/*", pos):
            end = text.find("*/", pos + 2)
            if end < 0:
                raise Unsupported(f"{label}: unclosed block comment")
            pos = end + 2
        else:
            start = pos
            line = text.count("\n", 0, pos) + 1
            while True:
                end = text.find(";", pos)
                pos = len(text) if end < 0 else end + 1
                segment = text[start:pos] + ("\n;" if end < 0 else "")
                budget += len(segment)
                if budget > MAX_BYTES * 32:
                    raise Unsupported(f"{label}: too many embedded semicolons")
                if sql.complete_statement(segment):
                    break
                if end < 0:
                    raise Unsupported(f"{label} line {line}: incomplete SQL")
            out.append(Statement(segment, line))
            if len(out) > limit:
                raise Unsupported(f"{label}: over {limit} statements")
    if not out:
        raise Unsupported(f"{label}: expected at least one SQL statement")
    return out


@contextmanager
def memory_db():
    if sql.sqlite_version_info < (3, 37, 0):
        raise Unsupported("requires SQLite 3.37+ for PRAGMA table_list")
    # Pin legacy isolation control on Python versions that also offer
    # autocommit. Only the statements we issue may begin a transaction.
    settings = {"isolation_level": None, "cached_statements": 0}
    if hasattr(sql, "LEGACY_TRANSACTION_CONTROL"):
        settings["autocommit"] = sql.LEGACY_TRANSACTION_CONTROL
    db = sql.connect(":memory:", **settings)
    try:
        db.execute("PRAGMA temp_store=MEMORY")
        db.execute("PRAGMA trusted_schema=OFF")
        db.execute("PRAGMA foreign_keys=ON")
        if db.execute("PRAGMA foreign_keys").fetchone() != (1,):
            raise Unsupported("this SQLite runtime lacks foreign-key enforcement")
        db.execute("PRAGMA max_page_count=8192")
        db.setlimit(sql.SQLITE_LIMIT_ATTACHED, 0)
        db.setlimit(sql.SQLITE_LIMIT_LENGTH, 2 * MAX_BYTES)
        db.setlimit(sql.SQLITE_LIMIT_TRIGGER_DEPTH, 64)
        db.setlimit(sql.SQLITE_LIMIT_COLUMN, 512)
        db.setlimit(sql.SQLITE_LIMIT_EXPR_DEPTH, 250)
        yield db
    finally:
        db.close()


# These checks prevent accidental external effects. Only run trusted project SQL.
_DENIED = {
    sql.SQLITE_ATTACH: "ATTACH or VACUUM",
    sql.SQLITE_DETACH: "DETACH",
    sql.SQLITE_CREATE_VTABLE: "virtual tables",
    sql.SQLITE_DROP_VTABLE: "virtual tables",
    sql.SQLITE_CREATE_TEMP_TABLE: "temporary tables",
    sql.SQLITE_CREATE_TEMP_VIEW: "temporary views",
    sql.SQLITE_CREATE_TEMP_TRIGGER: "temporary triggers",
    sql.SQLITE_CREATE_TEMP_INDEX: "temporary indexes",
}
_PRAGMAS = {
    "foreign_keys", "defer_foreign_keys", "user_version", "legacy_alter_table",
    "foreign_key_check", "integrity_check", "recursive_triggers", "quick_check",
    "busy_timeout", "journal_mode", "synchronous", "cache_size", "locking_mode",
    "application_id", "temp_store", "encoding", "auto_vacuum", "optimize", "analysis_limit", "read_uncommitted", "schema_version", "table_info", "table_xinfo", "index_list", "index_info",
    "foreign_key_list", "table_list", "database_list", "compile_options",
}


def execute(db, st: Statement, phase: str, *, observe_first=None, trigger_names=None) -> list[tuple[str, str]]:
    """Run one user statement. Never use executescript inside an open transaction."""
    if phase == "schema" and not re.match(r"(CREATE|PRAGMA)\b", st.text, re.I):
        raise Unsupported(f"schema line {st.line}: supply empty CREATE statements only")
    if re.match(r"VACUUM\b", st.text, re.I):
        raise Unsupported(f"{phase} line {st.line}: VACUUM is outside in-memory checks")
    reason, requests = [], []
    ticks = 0

    def budget():
        nonlocal ticks
        ticks += 1
        if ticks > 5000:
            reason.append("statement exceeded work limit")
            return 1
        return 0

    def authorize(action, first, second, database, trigger):
        if trigger and trigger_names is not None:
            trigger_names.add(ident(trigger))
        problem = _DENIED.get(action)
        if phase == "coverage" and action not in (sql.SQLITE_SELECT,sql.SQLITE_READ,sql.SQLITE_FUNCTION,sql.SQLITE_RECURSIVE):
            problem = "non-read-only coverage query"
        if phase == "wrapped" and action in (sql.SQLITE_TRANSACTION, sql.SQLITE_SAVEPOINT):
            problem = "explicit transaction control in wrapped mode (use --mode direct)"
        if action == sql.SQLITE_FUNCTION and (second or "").lower() in {
            "load_extension", "readfile", "writefile", "edit", "eval",
        }:
            problem = f"function {second}"
        if action == sql.SQLITE_PRAGMA:
            name = ident(first or "")
            if name not in _PRAGMAS and not (
                    phase == "replay" and name == "trusted_schema" and ident(second or "") == "off"):
                problem = f"PRAGMA {first}"
            if name == "schema_version" and second is not None:
                problem = "writing schema_version"
            if name == "temp_store" and second is not None and ident(second) not in ("memory","2"):
                problem = "temp_store other than MEMORY"
            if name in ("foreign_keys", "defer_foreign_keys") and second is not None:
                if ident(second) not in {"1", "0", "yes", "no", "true", "false", "on", "off"}:
                    problem = f"unrecognised {name} value {second!r}"
            if second is not None:
                requests.append((name, second))
        if problem:
            reason.append(problem)
            return sql.SQLITE_DENY
        return sql.SQLITE_OK

    db.set_authorizer(authorize)
    db.set_progress_handler(budget, 1000)
    try:
        cursor = db.execute(st.text)
        # Drain RETURNING and SELECT results, but do not store or emit them.
        if observe_first is not None:
            observe_first(cursor.fetchone())
        for _ in cursor:
            pass
    except sql.Error as exc:
        if reason:
            raise Unsupported(f"{phase} line {st.line}: unsupported {reason[0]}") from exc
        if "no such module" in str(exc).lower():
            raise Unsupported(f"{phase} line {st.line}: extension unavailable: {exc}") from exc
        raise Rejected(st.line, exc) from exc
    finally:
        db.set_progress_handler(None, 0)
        db.set_authorizer(None)
    return requests


@dataclass(frozen=True)
class Column:
    name: str
    declared: str
    generated: bool
    required: bool


@dataclass(frozen=True, order=True)
class Edge:
    source: tuple[str, ...]
    parent: str
    target: tuple[str, ...]
    on_delete: str
    on_update: str


@dataclass(frozen=True)
class Table:
    name: str
    columns: dict[str, Column]
    pk: tuple[str, ...]
    unique: frozenset[str]
    edges: tuple[Edge, ...]


def pragma(db, cmd, table):
    return list(db.execute(f"PRAGMA main.{cmd}({quote(table)})"))


def catalog(db) -> dict[str, Table]:
    names = sorted(r[1] for r in db.execute("PRAGMA main.table_list")
                   if r[2] == "table" and not ident(r[1]).startswith("sqlite_"))
    if len(names) > 100:
        raise Unsupported("over 100 ordinary tables")
    meta = {ident(name): pragma(db, "table_xinfo", name) for name in names}
    primary = {key: tuple(ident(c[1]) for c in sorted(cols, key=lambda v: v[5]) if c[5])
               for key, cols in meta.items()}
    tables = {}
    for name in names:
        key = ident(name)
        columns = {ident(c[1]): Column(c[1], c[2], bool(c[6]), bool(c[3] or c[5])) for c in meta[key]}
        unique = set(primary[key])
        for idx in pragma(db, "index_list", name):
            if idx[2]:
                unique.update(ident(c[2]) for c in pragma(db, "index_info", idx[1])
                              if c[2] is not None)
        links = {}
        for row in pragma(db, "foreign_key_list", name):
            links.setdefault(row[0], []).append(row)
        edges = []
        for rows in links.values():
            rows.sort(key=lambda r: r[1])
            parent = ident(rows[0][2])
            source = tuple(ident(r[3]) for r in rows)
            target = (primary.get(parent, ()) if rows[0][4] is None else
                      tuple(ident(r[4]) for r in rows))
            edges.append(Edge(source, parent, target, rows[0][6], rows[0][5]))
        tables[key] = Table(name, columns, primary[key], frozenset(unique), tuple(sorted(edges)))
    return tables


def require_relations(tables):
    if not tables:
        raise Unsupported("no ordinary tables in the starting schema")
    for table in tables.values():
        for edge in table.edges:
            if edge.parent not in tables or len(edge.source) != len(edge.target):
                raise Unsupported(f"{table.name}: missing parent or incompatible primary key")
            for t, fields in [(table, edge.source), (tables[edge.parent], edge.target)]:
                for field in fields:
                    if field not in t.columns or t.columns[field].generated:
                        raise Unsupported(f"{t.name}.{field}: missing or generated foreign-key column")


def prepare(db, schema):
    for st in schema:
        execute(db, st, "schema")
    tables = catalog(db)
    require_relations(tables)
    if db.execute("PRAGMA foreign_keys").fetchone() != (1,):
        raise Unsupported("schema must finish with foreign keys enabled")
    for t in tables.values():
        if db.execute(f"SELECT 1 FROM main.{quote(t.name)} LIMIT 1").fetchone():
            raise Unsupported(f"{t.name}: starting schema must contain no rows")
    return tables
