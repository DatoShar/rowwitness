"""A preservation contract for additive migrations, independent of row order."""
from collections import Counter, deque
from dataclasses import dataclass, replace

from .db import MAX_CELLS, MAX_ROWS, Unsupported, quote


@dataclass
class State:
    tables: dict
    rows: dict


def snapshot(db, tables):
    remaining, cells, rows = MAX_ROWS, MAX_CELLS, {}
    for key, t in tables.items():
        fields = ", ".join(quote(c.name) for c in t.columns.values())
        limit = min(remaining, cells // len(t.columns))
        values = list(db.execute(f"SELECT {fields} FROM main.{quote(t.name)} LIMIT {limit+1}"))
        if len(values) > limit:
            raise Unsupported("result too large for synthetic checks (3000 rows or 40000 cells)")
        remaining -= len(values)
        cells -= len(values) * len(t.columns)
        rows[key] = values
    return State(tables, rows)


def path_to(tables, target):
    """Return one schema path for orientation, never a claim of causality."""
    children = {key: set() for key in tables}
    roots = []
    for key, table in tables.items():
        if not table.edges:
            roots.append(key)
        for link in table.edges:
            children[link.parent].add(key)
    queue = deque((root, [root]) for root in roots)
    seen = set(roots)
    while queue:
        key, path = queue.popleft()
        if key == target:
            return [tables[k].name for k in path]
        for child in sorted(children[key] - seen):
            seen.add(child)
            queue.append((child, [*path, child]))
    return [tables[target].name]


def typed(row):
    # Python's 1 == 1.0. SQLite INTEGER -> REAL is still an observable change.
    return tuple((type(v), v) for v in row)


@dataclass
class Change:
    detail: dict
    # One concrete old row and its required multiplicity for independent replay.
    example: tuple | None = None
    copies: int = 0


def _row_changes(t, old, new, tip, same_pk):
    before = Counter(typed(row) for row in old)
    after = Counter(typed(row) for row in new)
    lost = before - after
    if not lost:
        return None
    columns = list(t.columns)
    indices = [columns.index(c) for c in t.pk]
    foreign = {c for link in t.edges for c in link.source}

    def pk(row):
        return tuple(row[i] for i in indices)

    # NULL primary keys in legacy SQLite tables are not guaranteed unique.
    keys = [pk(r) for r in after.elements()]
    keyed = bool(indices) and same_pk and len(keys) == len(set(keys)) and all(
        all(cell[1] is not None for cell in pk(r)) for r in before)
    lookup = {pk(r): r for r in after} if keyed else {}
    stats = Counter()
    fields = set()
    for row, count in lost.items():
        if not keyed:
            stats["unmatched"] += count
        elif pk(row) not in lookup:
            stats["missing_keys"] += count
        else:
            other = lookup[pk(row)]
            diff = {columns[i] for i in range(len(row)) if row[i] != other[i]}
            stats["relinked" if diff & foreign else "changed"] += count
            fields.update(t.columns[f].name for f in diff)
    first = next(iter(lost))
    info = dict(tip, kind="rows", lost=sum(lost.values()), **stats)
    if fields:
        info["columns"] = sorted(fields)
    return Change(info, tuple(x[1] for x in first), before[first])


def compare(old, new, mapping=None):
    if mapping:
        def mapped(key, cols):
            return tuple(mapping.get(key,{}).get(c,c) for c in cols)
        aligned={}
        for key,t in old.tables.items():
            cols={mapping[key][f]:replace(c,name=mapping[key][f] if mapping[key][f]!=f else c.name)
                  for f,c in t.columns.items()}
            edges=tuple(replace(e,source=mapped(key,e.source),target=mapped(e.parent,e.target)) for e in t.edges)
            aligned[key]=replace(t,columns=cols,pk=mapped(key,t.pk),edges=edges)
        old=State(aligned,old.rows)
    result = []
    for key, t in old.tables.items():
        after = new.tables.get(key)
        detail = {"table": t.name, "path": path_to(old.tables, key),
                  "before": len(old.rows[key]), "after": len(new.rows.get(key, ()))}
        if not after:
            result.append(Change(dict(detail, kind="table_removed")))
            continue
        removed = [col.name for f, col in t.columns.items() if f not in after.columns]
        if removed:
            result.append(Change(dict(detail, kind="columns_removed", columns=removed)))
        if t.pk and after.pk != t.pk:
            result.append(Change(dict(detail, kind="primary_key_changed")))
        for edge in (Counter(t.edges) - Counter(after.edges)).elements():
            result.append(Change(dict(detail, kind="foreign_key_changed",
                                      columns=list(edge.source), parent=edge.parent,
                                      target=list(edge.target), on_delete=edge.on_delete,
                                      on_update=edge.on_update)))
        if not removed:
            field_order = {col: i for i, col in enumerate(after.columns)}
            indexes = [field_order[c] for c in t.columns]
            projection = [tuple(row[i] for i in indexes) for row in new.rows[key]]
            difference = _row_changes(t, old.rows[key], projection, detail, t.pk == after.pk)
            if difference:
                result.append(difference)
    return result
