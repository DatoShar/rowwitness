"""Independent SQLite oracle and random test generator. No RowWitness imports."""
import itertools
import random
import sqlite3
from collections import Counter

def q(s):
    return '"' + s.replace('"','""') + '"'

def literal(x):
    if x is None: return "NULL"
    if isinstance(x,str): return "'"+x.replace("'","''")+"'"
    return str(x)

def random_case(seed,index,varied=False):
    r=random.Random((seed<<32)+index)
    suffix=f"{index:x}_{r.randrange(100000):x}"
    table=q("records "+suffix if index%7==0 else "records_"+suffix)
    parent=q("groups_"+suffix)
    key=q("row id" if index%5==0 else "k")
    status=q("st atus" if index%3==0 else "state")
    total=q("total "+suffix if index%11==0 else "amount")
    note=q("payload")
    optional=q("reftext")
    flag=q("flag")
    rel=q("owner")
    label="kind_"+str(r.randrange(1000))
    other="else_"+str(r.randrange(1000))
    n=r.randrange(-20000,20000)
    lo=n-2;hi=n+2
    project=r.randrange(18 if varied else 12)
    damaging=r.random()<0.60
    nullable=(index%2==0)
    relational=project in (8,9,10,11,15,16,17)
    strict=" STRICT" if index%4==0 else ""
    keytype="TEXT" if varied and index%4==1 else "INTEGER"
    amounttype="REAL" if varied and index%6==2 else "INTEGER"
    cols=[(key,f"{key} {keytype} PRIMARY KEY"),(status,f"{status} TEXT NOT NULL"),
          (total,f"{total} {amounttype} NOT NULL"),(note,f"{note} TEXT NOT NULL"),
          (optional,f"{optional} TEXT"+("" if nullable else " NOT NULL"))]
    if varied and index%5==2:
        cols[2]=(total,cols[2][1]+f" CHECK ({total} BETWEEN -1000000 AND 1000000)")
    if relational:
        cols.append((rel,f"{rel} INTEGER NOT NULL REFERENCES {parent}(id)"))
    definition=",".join(x[1] for x in cols)
    if varied and index%5==1:
        definition+=f", derived_value GENERATED ALWAYS AS ({total}+1) STORED" if not strict else f", derived_value REAL GENERATED ALWAYS AS ({total}+1) STORED"
    table_opts=strict
    if varied and index%3==1:
        table_opts += ", WITHOUT ROWID" if strict else " WITHOUT ROWID"
    schema=(f"CREATE TABLE {parent}(id INTEGER PRIMARY KEY, {flag} INTEGER NOT NULL, tag TEXT NOT NULL){strict};" if relational else "")+f"CREATE TABLE {table}({definition}){table_opts};"
    if varied and index%7==3:
        schema+=f"CREATE INDEX ix ON {table}({status},{total});"
    rows=[]
    if relational:
        rows.append(f"INSERT INTO {parent} VALUES(1,{n},'nonempty'),(2,{n+1},'y'),(3,{n},'x');" if project==16 else f"INSERT INTO {parent} VALUES(1,{n},'x'),(2,{n+1},'y'),(3,{n},'z');")
    id_=0
    for a,b,c,d in itertools.product((label,other,"unrelated"),(lo,n,n+1,hi+1),(None,"nonempty") if nullable else ("nonempty",""),range(1,4) if relational else (0,)):
        id_+=1
        vals=[f"pk_{id_+100}" if keytype=="TEXT" else id_+100,a,b,"original",c]+([d] if relational else [])
        columns="("+",".join(x[0] for x in cols)+")" if varied else ""
        rows.append(f"INSERT INTO {table}{columns} VALUES("+",".join(map(literal,vals))+");")
    eq=f"{status}={literal(label)}"
    eq2=f"{total}={n}"
    predicates=[
        f"{eq} AND {eq2}",
        f"({eq} OR {status}={literal(other)}) AND {eq2}",
        f"NOT ({status}={literal(other)} OR {total}>{n})",
        f"{status} IN ({literal(label)},{literal(other)}) AND {total} BETWEEN {lo} AND {hi}",
        f"{status} LIKE {literal(label[:-1]+'%')} AND {eq2}",
        f"{eq} AND ({optional} IS NULL OR {eq2})" if nullable else f"{eq} AND ({total}<{n} OR {eq2})",
        f"({eq} AND {total}={n}) OR ({status}={literal(other)} AND {total}={n+1})",
        f"{eq} AND {total} BETWEEN {n} AND {n+1}",
        f"{eq} AND EXISTS (SELECT 1 FROM {parent} p WHERE p.id={table}.{rel} AND p.{flag}={n})",
        f"{eq2} AND {rel} IN (SELECT id FROM {parent} WHERE {flag}={n} AND tag='x')",
        f"EXISTS (SELECT 1 FROM {parent} p JOIN {parent} p2 ON p.id<>p2.id WHERE p.id={table}.{rel} AND p.{flag}={n} AND p2.tag='y') AND {eq2}",
        f"{eq} AND {total}={n}",
        f"NOT ({status} NOT IN ({literal(label)},{literal(other)}) OR {total} NOT BETWEEN {lo} AND {hi})",
        f"{eq} AND {eq2}",
        f"{eq} AND {eq2}",
        f"EXISTS (SELECT 1 FROM {parent} p WHERE p.id={table}.{rel} AND p.{flag}={n}) AND EXISTS (SELECT 1 FROM {parent} p2 WHERE p2.id={table}.{rel} AND p2.tag='x') AND {eq2}",
        f"EXISTS (SELECT 1 FROM {parent} p WHERE p.tag={table}.{optional} AND p.{flag}={n}) AND {eq2}",
        f"NOT EXISTS (SELECT 1 FROM {parent} p WHERE p.id={table}.{rel} AND p.{flag}={n}) AND {eq}"
    ]
    pred=predicates[project]
    if project==13:
        result="'changed'" if damaging else note
        migration=f"UPDATE {table} SET {note}=CASE WHEN {eq} AND {eq2} THEN {result} WHEN {status}={literal(other)} AND {total}={n+1} THEN {result} ELSE {note} END;"
    elif project==14:
        result="'changed'" if damaging else note
        migration=f"UPDATE {table} SET {note}=CASE {status} WHEN {literal(label)} THEN {result} WHEN {literal(other)} THEN {result} ELSE {note} END WHERE {eq2};"
    elif project==11:
        if damaging:
            migration=f"UPDATE {table} SET {note}='changed' FROM {parent} p WHERE p.id={table}.{rel} AND p.{flag}={n} AND {eq2};"
        else:
            migration=f"UPDATE {table} SET {note}={note} FROM {parent} p WHERE p.id={table}.{rel} AND p.{flag}={n} AND {eq2};"
    elif r.randrange(3)==0:
        result="'changed'" if damaging else note
        migration=f"UPDATE {table} SET {note}=CASE WHEN {pred} THEN {result} ELSE {note} END;"
    elif damaging and r.randrange(2)==0:
        migration=f"DELETE FROM {table} WHERE {pred};"
    elif damaging:
        migration=f"UPDATE {table} SET {note}='changed' WHERE {pred};"
    elif r.randrange(2)==0:
        migration=f"ALTER TABLE {table} ADD COLUMN extra TEXT; UPDATE {table} SET extra='new' WHERE {pred};"
    else:
        migration=f"UPDATE {table} SET {note}={note} WHERE {pred};"
    return {"id":f"R{seed}-{index}","schema":schema,"seed":"\n".join(rows),"migration":migration,
            "mode":r.choice(("direct","wrapped")),"family":project,"intended_damage":damaging}

def _snapshot(db, old=None):
    if old is None:
        old={t:tuple(r[1] for r in db.execute("PRAGMA table_xinfo("+q(t)+")"))
             for t, in db.execute("SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%'")}
    present={t for t, in db.execute("SELECT name FROM sqlite_master WHERE type='table'")}
    values={}
    for t,cols in old.items():
        if t not in present:
            values[t]=Counter();continue
        # Explicit separate Python storage type for each column. Qualify names
        # to prevent SQLite DQS fallback if an old column was dropped/renamed.
        projection=",".join("t."+q(c) for c in cols)
        try:
            values[t]=Counter(tuple((type(v).__name__,v) for v in row)
                              for row in db.execute("SELECT "+projection+" FROM "+q(t)+" AS t"))
        except sqlite3.Error:
            values[t]=Counter()
    return old,values

def oracle(case,mode):
    db=sqlite3.connect(":memory:",isolation_level=None)
    try:
        db.execute("PRAGMA foreign_keys=ON")
        db.executescript(case["schema"]+"\n"+case["seed"])
        old,before=_snapshot(db)
        migration=case["migration"]
        # Native rename semantics in the frozen suite are known in advance.
        # Compare the new column by its original position, no RW rename parser.
        if migration.strip()=="ALTER TABLE groups RENAME COLUMN name TO title;":
            old["groups"]=tuple("title" if c=="name" else c for c in old["groups"])
        try:
            db.executescript(("BEGIN;\n"+migration+"\nCOMMIT;") if mode=="wrapped" else migration)
        except sqlite3.Error as exc:
            return {"outcome":"rejected","error":str(exc)}
        _,after=_snapshot(db,old)
        missing={t:sum((before[t]-after[t]).values()) for t in before if before[t]-after[t]}
        invalid=bool(db.execute("PRAGMA foreign_key_check").fetchall()) or db.execute("PRAGMA integrity_check").fetchone()!=("ok",)
        return {"outcome":"damage" if missing or invalid else "preserved","missing":missing,"invalid":invalid}
    finally:
        db.close()
