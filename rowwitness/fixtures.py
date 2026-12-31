"""Build small, deterministic graphs by unifying cells across foreign keys."""
from __future__ import annotations

import json
import math
import sqlite3
from dataclasses import dataclass

from .db import Rejected, Statement, Table, Unsupported, execute, ident, quote

SHAPES = {"paired": 2, "crossed": 3, "shared": 3, "optional": 3}
Cell = tuple[str, int, str]


def _no_duplicates(pairs):
    result = {}
    for name, value in pairs:
        key = ident(name)
        if key in result:
            raise Unsupported(f"duplicate value override for {name!r}")
        result[key] = value
    return result


def domains(text, tables):
    """Resolve a small, explicit set of JSON value lists for application CHECKs."""
    try:
        obj = json.loads(text, object_pairs_hook=_no_duplicates)
    except (json.JSONDecodeError, RecursionError) as exc:
        raise Unsupported(f"invalid values JSON: {exc}") from exc
    if not isinstance(obj, dict):
        raise Unsupported("values JSON must map table names to column objects")
    result = {}
    for key, fields in obj.items():
        if key not in tables or not isinstance(fields, dict) or not fields:
            raise Unsupported(f"unknown table or empty column mapping: {key!r}")
        for col, options in fields.items():
            meta = tables[key].columns.get(col)
            if not meta or meta.generated or not isinstance(options, list) or not options:
                raise Unsupported(f"{key}.{col}: expected a nonempty list for a writable column")
            for value in options:
                if (value is None and meta.required or type(value) not in (str, int, float, type(None))
                        or isinstance(value, float) and not math.isfinite(value)
                        or isinstance(value, int) and not -(2**63) <= value < 2**63
                        or isinstance(value, str) and ('\x00' in value or len(value) > 4096)):
                    raise Unsupported(f"{key}.{col}: use finite numbers, short strings or NULL for nullable columns")
                if isinstance(value, str):
                    value.encode("utf-8")
            result[key, col] = options
    return result


class Unifier:
    def __init__(self):
        self.parent: dict[Cell, Cell] = {}

    def root(self, cell: Cell) -> Cell:
        trail = []
        while cell in self.parent:
            trail.append(cell)
            cell = self.parent[cell]
        for item in trail:
            self.parent[item] = cell
        return cell

    def link(self, child, parent):
        a, b = self.root(child), self.root(parent)
        if a != b:
            self.parent[a] = b


def _marker(kind, number):
    declared = kind.upper()
    if "INT" in declared:
        return number
    if any(token in declared for token in ("CHAR", "CLOB", "TEXT")):
        return f"rw_{number}"
    if "BLOB" in declared:
        return number.to_bytes(8, "big")
    if any(token in declared for token in ("REAL", "FLOA", "DOUB")):
        return number + 0.25
    if "BOOL" in declared:
        return number % 2
    return number


def _parent_row(table, edge, edge_no, row, shape, n):
    if shape in ("paired", "optional"):
        return row
    # Shared columns (e.g. tenant_id) must agree across both relationships.
    if any(set(edge.source) & set(other.source)
           for i, other in enumerate(table.edges) if i != edge_no):
        return row
    # Maps involving a key column stay one-to-one. This also preserves cycles
    # of shared primary keys, which cannot be arbitrarily rotated.
    if table.unique.intersection(edge.source):
        # Cross one side of junction tables, even with a composite PK.
        # Each side stays a permutation. Shared/cyclic single keys stay aligned.
        if not (shape == "crossed" and len(table.edges) > 1
                and edge.parent != ident(table.name)
                and not set(table.pk).issubset(edge.source)):
            return row
    if shape == "shared":
        return row // 2
    return (row + 1 + edge_no % (n - 1)) % n


@dataclass(frozen=True)
class Insert:
    table: str
    sql: str
    unlinked: tuple[str, ...] = ()


def literal(value):
    if isinstance(value, bytes):
        return "X'" + value.hex() + "'"
    if isinstance(value, str):
        if "\0" in value:
            return "CAST(X'" + value.encode("utf8").hex() + "' AS TEXT)"
        return "'" + value.replace("'", "''") + "'"
    if value is None:
        return "NULL"
    if isinstance(value, float) and not math.isfinite(value):
        raise Unsupported("non-finite SQLite values cannot be replayed")
    return repr(value)


def generate(tables: dict[str, Table], overrides, shape: str, *, probe=None, focus=None, derived=()) -> list[Insert]:
    n = SHAPES[shape]
    groups = Unifier()
    # A probe overlays selected values on one column in an otherwise valid graph.
    # Preserve user domain choices in other columns.
    overrides = dict(overrides)
    if probe:
        key, field, values = probe
        overrides[key, field] = values
    focus = focus or {}
    def override(cell):
        if cell in focus:
            return True, focus[cell]
        key, row, field = cell
        opts = overrides.get((key, field))
        return (True, opts[row % len(opts)]) if opts else (False, None)

    cells = [(key, r, field) for key, t in tables.items() for r in range(n)
             for field, c in t.columns.items() if not c.generated]
    if len(cells) > 12000:
        raise Unsupported("over 12000 seed cells")
    unlinked = set()
    for key, table in tables.items():
        for i, edge in enumerate(table.edges):
            for row in range(n):
                requested_nulls = {f for f in edge.source if override((key,row,f)) == (True,None)}
                if requested_nulls:
                    if any(table.columns[f].required for f in requested_nulls):
                        raise Unsupported(f"{key}: NULL requested on required foreign key")
                    if any(requested_nulls.intersection(other.source)
                           for j,other in enumerate(table.edges) if i != j):
                        raise Unsupported(f"{key}: NULL probe overlaps foreign keys")
                    unlinked.update((key,row,f) for f in requested_nulls)
                    continue
                if (shape == "optional" and row == 0
                        and not table.unique.intersection(edge.source)
                        and all(not table.columns[f].required and (key,f) not in overrides for f in edge.source)
                        and not any(set(edge.source).intersection(other.source)
                                    for j, other in enumerate(table.edges) if i != j)):
                    unlinked.update((key, row, f) for f in edge.source)
                    continue
                target = _parent_row(table, edge, i, row, shape, n)
                for child, parent in zip(edge.source, edge.target, strict=True):
                    groups.link((key, row, child), (edge.parent, target, parent))
    chosen = {cell: None for cell in unlinked}
    for cell in cells:
        key, row, field = cell
        has_value, value = override(cell)
        if has_value and cell not in unlinked:
            root = groups.root(cell)
            if root in chosen and literal(chosen[root]) != literal(value):
                raise Unsupported(f"{shape}: conflicting overrides linked to {key}.{field}")
            chosen[root] = value
    for i, cell in enumerate(cells):
        key, _, field = cell
        if groups.root(cell) == cell and cell not in chosen:
            chosen[cell] = _marker(tables[key].columns[field].declared, 101 + i)
    result = []
    for key, table in tables.items():
        if key in derived:
            continue
        cols = [field for field, c in table.columns.items() if not c.generated]
        names = ", ".join(quote(table.columns[f].name) for f in cols)
        for row in range(n):
            values = ", ".join(literal(chosen[groups.root((key, row, f))]) for f in cols)
            nulls = tuple(f for f in cols if chosen[groups.root((key,row,f))] is None)
            result.append(Insert(key, f"INSERT INTO {quote(table.name)} ({names}) VALUES ({values});", nulls))
    return result


def seed(db, inserts, tables, full=True, derived=()):
    """Allow cycles during seeding only. Commit and check real constraints."""
    place = "seed transaction"
    try:
        db.execute("BEGIN")
        db.execute("PRAGMA defer_foreign_keys=ON")
        for item in inserts:
            place = tables[item.table].name
            execute(db, Statement(item.sql, 0), "seed")
        place = "seed foreign keys"
        db.execute("COMMIT")
        if db.execute("PRAGMA foreign_key_check").fetchone():
            raise Unsupported("invalid seed relationship")
    except (sqlite3.Error, Rejected) as exc:
        raise Unsupported(f"{place}: cannot build valid data ({exc}). "
                          "Supply --values for application constraints or check the schema.") from exc
    if not full:
        return
    # IGNORE constraints or triggers must not silently erase coverage.
    for key, t in tables.items():
        if key in derived:
            if not db.execute(f"SELECT 1 FROM main.{quote(t.name)} LIMIT 1").fetchone():
                raise Unsupported(f"{t.name}: insert triggers produced no derived rows")
            continue
        expected = sum(i.table == key for i in inserts)
        tests = {f for e in t.edges for f in e.source}
        fields = [f"count({quote(f)})" for f in sorted(tests)]
        goals = [expected] + [expected - sum(item.table == key and f in item.unlinked
                                              for item in inserts) for f in sorted(tests)]
        cols = ", ".join(["count(*)", *fields])
        counts = db.execute(f"SELECT {cols} FROM main.{quote(t.name)}").fetchone()
        if list(counts) != goals:
            raise Unsupported(f"{t.name}: trigger, NULL or conflict changed fixture coverage")
