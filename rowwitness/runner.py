"""Execute actual migrations on disposable databases and evaluate preservation."""
from __future__ import annotations

import sqlite3
from dataclasses import dataclass, field

from .compare import Change, compare, snapshot
from .db import (Rejected, Unsupported, catalog, execute, memory_db, prepare,
                 split_sql)
from .fixtures import SHAPES, domains, generate, seed
from .probes import MAX_PROBES, MAX_HINTS, plan, fill, tag
from .sqlcoverage import conditions, observe as observe_conditions, mappings, update_mapping, hints
from .targeted import MAX_COMPOUND_PROBES, domains_for_statement, combinations, focus_variants
from .derived import trigger_owned

MODES = ("direct", "wrapped")


@dataclass
class Outcome:
    record: dict
    changes: list[Change]


@dataclass
class Experiment:
    schema: list
    migration: list
    tables: dict
    values: dict
    coverage: dict | None = None
    derived: dict = field(default_factory=dict)

    @classmethod
    def read(cls, before_sql, upgrade_sql, values="{}"):
        schema = split_sql(before_sql, "schema")
        migration = split_sql(upgrade_sql, "migration")
        with memory_db() as db:
            try:
                tables = prepare(db, schema)
                derived = trigger_owned(db,tables)
            except (Rejected, sqlite3.Error) as exc:
                raise Unsupported(f"invalid schema: {exc}") from exc
        overrides=domains(values,tables)
        if any(k in derived for k,f in overrides):
            raise Unsupported("values overrides on trigger-populated tables are unsupported")
        return cls(schema, migration, tables, overrides, derived=derived)

    def run(self, mode, inserts, shape, *, full=False, observe=None, probe=None):
        with memory_db() as db:
            tables = prepare(db, self.schema)
            seed(db, inserts, tables, full, self.derived if inserts else ())
            before = snapshot(db, tables)
            record = {"mode": mode, "shape": shape, "inserts": len(inserts),
                      "pragmas": [], "findings": []}
            mapping = mappings(tables)
            record["conditions"] = {}
            record["probe_values_observed"] = []
            if probe:
                key, field, wanted = probe
                ix = list(tables[key].columns).index(field)
                actual = {(type(row[ix]),row[ix]) for row in before.rows[key]}
                record["probe_values_observed"] = [tag(v) for v in wanted if (type(v),v) in actual]
            if observe:
                observe(db, None)
            if mode == "wrapped":
                db.execute("BEGIN")
            try:
                for ordinal, st in enumerate(self.migration):
                    if full:
                        record["conditions"].update(observe_conditions(db, conditions(st, ordinal)))
                    in_transaction = db.in_transaction
                    trigger_names=set()
                    requests = execute(db, st, mode, trigger_names=trigger_names)
                    record.setdefault("triggers",[]).extend(sorted(trigger_names-set(record.get("triggers",[]))))
                    for name, requested in requests:
                        request = {"line": st.line, "name": name, "value": requested}
                        if name == "foreign_keys":
                            request["inside_transaction"] = in_transaction
                            request["effective"] = db.execute("PRAGMA foreign_keys").fetchone()[0]
                        elif name in ("journal_mode","synchronous","busy_timeout","cache_size","locking_mode","application_id","user_version","recursive_triggers"):
                            value = db.execute("PRAGMA "+name).fetchone()
                            request["effective"] = value[0] if value else None
                        record["pragmas"].append(request)
                    update_mapping(mapping, st)
                    if observe:
                        observe(db, st)
                if mode == "wrapped":
                    try:
                        db.execute("COMMIT")
                    except sqlite3.Error as exc:
                        raise Rejected(None, f"COMMIT: {exc}") from exc
                if db.in_transaction:
                    raise Unsupported("direct migration left an open transaction")
            except Rejected as exc:
                record.update(status="rejected", line=exc.line, error=exc.detail,
                              rejection_seed=[x.sql for x in inserts])
                return Outcome(record, [])
            # Validate even if the script turned off enforcement.
            try:
                post = catalog(db)
                after = snapshot(db, post)
                changes = compare(before, after, mapping)
                record["findings"] = [change.detail for change in changes]
                record["column_mapping"] = mapping
                record["foreign_keys"] = db.execute("PRAGMA foreign_keys").fetchone()[0]
                record["fk_violations"] = sum(1 for _ in db.execute("PRAGMA foreign_key_check"))
                record["integrity_ok"] = db.execute("PRAGMA integrity_check(1)").fetchone() == ("ok",)
            except sqlite3.Error as exc:
                record.update(status="invalid_result", error=str(exc))
                return Outcome(record, [])
            ok = (record["foreign_keys"] == 1 and not record["fk_violations"]
                  and record["integrity_ok"] and not changes)
            record["status"] = "preserved" if ok else "violation"
            return Outcome(record, changes)

    def matrix(self, modes):
        """The empty run is the comparison baseline, never sufficient for a pass."""
        attempts = []
        for mode in modes:
            empty = self.run(mode, [], "empty")
            attempts.append((empty, []))
        active = tuple(run.record["mode"] for run,_ in attempts if run.record["status"]!="rejected")
        if not active:
            rec=attempts[0][0].record
            line=f" line {rec['line']}" if rec.get("line") else ""
            raise Unsupported(f"empty migration{line}: {rec['error']}")

        for shape in SHAPES:
            inserts = generate(self.tables, self.values, shape, derived=self.derived)
            for mode in active:
                try:
                    outcome = self.run(mode, inserts, shape, full=True)
                except Unsupported as exc:
                    raise Unsupported(f"{shape}: {exc}") from exc
                attempts.append((outcome, inserts))
        # Probe one column at a time, maintaining real constraints. A skipped
        # fixture is explicit missing coverage, never an observed preservation.
        skipped, probes = [], []
        trial = 0
        def probe_run(probe):
            nonlocal trial
            key,field,values = probe
            trial += 1
            label=f"edge-{trial}"
            item={"shape":label,"table":key,"column":field,"requested":[tag(v) for v in values]}
            if trial > MAX_PROBES:
                skipped.append(dict(item,reason="probe budget"))
                return
            try:
                inserts=generate(self.tables,self.values,"crossed",probe=fill(self,probe),derived=self.derived)
                with memory_db() as db:
                    seed(db,inserts,prepare(db,self.schema),derived=self.derived)
            except (Unsupported,Rejected,sqlite3.Error,OverflowError) as exc:
                skipped.append(dict(item,reason=str(exc)))
                # Test individually if a combination is invalid. Keep evidence
                # of the rejected combination (e.g. UNIQUE NOCASE).
                if len(values)>1 and trial<MAX_PROBES:
                    for value in values:
                        probe_run((key,field,(value,)))
                return
            for mode in active:
                attempts.append((self.run(mode,inserts,label,full=True,probe=probe),inserts))
            probes.append(item)
        # Try multi-column candidate assignments before one-column probes.
        compound_count=0
        compound_failures=[]
        covered=set()
        def absorb(outcome):
            for key,states in outcome.record["conditions"].items():
                covered.update((outcome.record["mode"],key,k) for k in ("true","false") if states[k]>0)
        for outcome,_ in attempts:
            absorb(outcome)
        for ordinal,st in enumerate(self.migration):
            targets={(m,c.key,k) for m in active for c in conditions(st,ordinal)
                     if c.query for k in ("true","false")}
            ds=domains_for_statement(self,st,ordinal)
            if not ds or not (targets-covered):
                continue
            for focus in (variant for proposed in combinations(ds) for variant in focus_variants(proposed)):
                # Vary FK alignment as well as values: matching and narrowly
                # non-matching row pairs require different relational layouts.
                shapes=("paired","crossed") if all(row<2 for _,row,_ in focus) else ("crossed",)
                for shape in shapes:
                    if compound_count>=MAX_COMPOUND_PROBES:
                        break
                    compound_count+=1
                    label=f"compound-{compound_count}"
                    try:
                        inserts=generate(self.tables,self.values,shape,focus=focus,derived=self.derived)
                        with memory_db() as db:
                            seed(db,inserts,prepare(db,self.schema),derived=self.derived)
                    except (Unsupported,Rejected,sqlite3.Error,OverflowError) as exc:
                        compound_failures.append({"shape":label,"reason":str(exc)})
                        continue
                    for mode in active:
                        out=self.run(mode,inserts,label,full=True)
                        out.record["compound_focus"]=[{"table":k,"row":r,"column":f,"value":tag(v)}
                                                       for (k,r,f),v in focus.items()]
                        attempts.append((out,inserts));absorb(out)
                    if targets<=covered:
                        break
                if targets<=covered or compound_count>=MAX_COMPOUND_PROBES:
                    break
        for probe in plan(self):
            if probe[0] not in self.derived:
                probe_run(probe)
        strings,numbers=hints(self.migration)
        self.coverage={"probes":probes,"skipped_probes":skipped,
                       "compound_attempts":compound_count,"compound_seed_failures":compound_failures,
                       "trigger_populated_tables":self.derived,
                       "omitted_sql_hints":{"strings":[tag(v) for v in strings[MAX_HINTS:]],
                                            "numbers":[tag(v) for v in numbers[MAX_HINTS:]]}}
        return attempts
