"""Discover leaf tables populated by INSERT triggers using SQLite's authorizer."""
import sqlite3
from .db import ident, quote

def trigger_owned(db,tables):
    incoming={e.parent for t in tables.values() for e in t.edges}
    result={}
    for key,table in tables.items():
        targets=set()
        def authorize(action,first,second,database,trigger):
            if action==sqlite3.SQLITE_INSERT and trigger and database=="main" and first:
                target=ident(first)
                if target in tables and target!=key and target not in incoming:
                    targets.add(target)
            return sqlite3.SQLITE_OK
        db.set_authorizer(authorize)
        try:
            db.execute(f"EXPLAIN INSERT INTO {quote(table.name)} DEFAULT VALUES").fetchall()
        except sqlite3.Error:
            targets.clear()
        finally:
            db.set_authorizer(None)
        for target in targets:
            result.setdefault(target,set()).add(key)
    # A table that is itself a producer is ambiguous. Avoid skipping it.
    producers={source for owners in result.values() for source in owners}
    return {target:tuple(sorted(owners)) for target,owners in sorted(result.items()) if target not in producers}
