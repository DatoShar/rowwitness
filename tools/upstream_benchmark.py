"""Replay unchanged upstream history and check application-intended invariants.
Reference engine uses SQLite directly and independent explicit rows.
Historical setup disables foreign keys and enables legacy ALTER behavior to
reproduce old migrations. Evaluation enables foreign keys in both modes,
which is RowWitness's documented starting configuration.
"""
import argparse
from collections import Counter
import hashlib
import json
from pathlib import Path
import sqlite3
import subprocess
import sys
import tempfile

ROOT=Path(__file__).resolve().parents[1]
CORPUS=ROOT/"upstream"

def q(s): return '"'+s.replace('"','""')+'"'
def rows(db,table,cols):
    return Counter(tuple((type(v).__name__,v) for v in r) for r in db.execute(
        "SELECT "+",".join(map(q,cols))+" FROM "+q(table)))

def catalog(db):
    return {t:[r[1] for r in db.execute("PRAGMA table_info("+q(t)+")")]
            for t, in db.execute("SELECT name FROM sqlite_schema WHERE type='table' AND name NOT LIKE 'sqlite_%'")}

def ddl(db):
    return "\n".join(s.rstrip(";")+";" for s, in db.execute(
        "SELECT sql FROM sqlite_schema WHERE sql IS NOT NULL AND name NOT LIKE 'sqlite_%' ORDER BY rowid"))

def history_seed(db,name,index):
    if name=="atuin":
        if index==0:
            db.executemany("INSERT INTO history VALUES(?,?,?,?,?,?,?,?)", [
                ("h1",1000,10,0,"git status","/tmp","s1","host"),
                ("h2",1001,99,1," Git STATUS ","/tmp","s1","HOST"),
                ("h3",1002,0,0,"echo "+("x"*4096),"/home","s2","host2")])
        if index==1:
            db.execute("INSERT INTO events VALUES ('e1',1003,'host','copy','h1')")
    if name=="vaultwarden":
        if index==0:
            for i in (1,2):
                u=f"u{i}"
                db.execute("INSERT INTO users VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                    (u,"2018-01-01","2018-01-02",f"user{i}@example.test",f" User {i} ",b"hash",b"salt",100000,None,
                     "key",None,None,"SECRET" if i==1 else None,None,"stamp","[]","[]"))
                db.execute("INSERT INTO devices VALUES(?,?,?,?,?,?,?,?)",
                    (f"d{i}","2018-01-01","2018-01-02",u,"device",0,None,"token"))
                db.execute("INSERT INTO folders VALUES(?,?,?,?,?)",
                    (f"f{i}","2018-01-01","2018-01-02",u,"Folder"))
                db.execute("INSERT INTO ciphers VALUES(?,?,?,?,?,?,?,?,?,?,?,?)",
                    (f"c{i}","2018-01-01","2018-01-02",u,f"f{i}" if i==1 else None,None,1,
                    f" Cipher {i} ",None,None,"{}",i%2))
                db.execute("INSERT INTO attachments VALUES(?,?,?,?)",(f"a{i}",f"c{i}","long name",100))
        if index==1:
            db.execute("INSERT INTO organizations VALUES('org1','Org','org@example.test')")
            db.execute("UPDATE ciphers SET organization_uuid='org1' WHERE uuid='c2'")

def intended(name,path,db):
    """Explicitly documented changes allowed by the original author's SQL.
    Returns renamed fields, moved fields, dropped tables, and independent
    assertions for the new representations.
    """
    renames={}; drops=set(); moved={}; new_checks=[]
    if name=="atuin" and "drop-events" in path:
        drops.add("events")
    if name=="vaultwarden":
        if "create_users_ciphers" in path:
            moved["ciphers"]={"folder_uuid"}
            new_checks.append(("SELECT cipher_uuid,folder_uuid FROM folders_ciphers",
                               list(db.execute("SELECT uuid,folder_uuid FROM ciphers WHERE folder_uuid IS NOT NULL"))))
        if "create_u2f_twofactor" in path:
            moved["users"]={"totp_secret"}
            new_checks.append(("SELECT user_uuid,type,enabled,data FROM twofactor",
                               list(db.execute("SELECT uuid,0,1,totp_secret FROM users WHERE totp_secret IS NOT NULL"))))
            new_checks.append(("SELECT uuid FROM users WHERE totp_secret IS NOT NULL",[]))
        if "rename_key_and_type_columns" in path:
            renames={"attachments":{"key":"akey"},"ciphers":{"type":"atype"},
                     "devices":{"type":"atype"},"twofactor":{"type":"atype"},
                     "users":{"key":"akey"},"users_organizations":{"key":"akey","type":"atype"}}
    if name=="syncthing":
        for t,keys in [("files","sequence"),("counts","device_idx, type, local_flags, deleted")]:
            moved[t]={"size"}
            new_checks.append((f"SELECT {keys},size FROM {t}",
                               [( *r[:-2], r[-1] if r[-2]==0 else 0)
                                for r in db.execute(f"SELECT {keys},type,size FROM {t}")]))
    return renames,drops,moved,new_checks

def native(history,name,path,migration,mode):
    db=sqlite3.connect(":memory:",isolation_level=None)
    try:
        history.backup(db)
        db.execute("PRAGMA foreign_keys=ON")
        old=catalog(db)
        renames,drops,moved,checks=intended(name,path,db)
        strict={t:rows(db,t,cols) for t,cols in old.items()}
        wanted={t:([c for c in cols if c not in moved.get(t,set())],None)
                for t,cols in old.items() if t not in drops}
        wanted={t:(cols,rows(db,t,cols)) for t,(cols,_) in wanted.items()}
        try:
            db.executescript(("BEGIN;\n"+migration+"\nCOMMIT;") if mode=="wrapped" else migration)
        except sqlite3.Error as e:
            return {"outcome":"rejected","error":str(e),"intent_ok":False,"strict_loss":None}
        post=catalog(db); issues=[]
        for t,(cols,expected) in wanted.items():
            actual_cols=[renames.get(t,{}).get(c,c) for c in cols]
            if t not in post or any(c not in post[t] for c in actual_cols):
                issues.append(t+": missing expected columns")
            elif expected-rows(db,t,actual_cols):
                issues.append(t+": missing or changed intended values")
        for sql,expected in checks:
            if Counter(db.execute(sql))!=Counter(expected):
                issues.append("new representation: "+sql)
        try:
            if list(db.execute("PRAGMA foreign_key_check")): issues.append("foreign key check")
        except sqlite3.Error as e: issues.append(str(e))
        strict_loss=any(t not in post or any(c not in post[t] for c in cols) or
                        bool(strict[t]-rows(db,t,cols)) for t,cols in old.items())
        return {"outcome":"completed","intent_ok":not issues,"strict_loss":strict_loss,
                "issues":issues,"intentional_change":bool(renames or drops or moved)}
    finally:
        db.close()

def tool(app, root, schema, migration, mode):
    (root/"before.sql").write_text(schema,encoding="utf8")
    (root/"migration.sql").write_text(migration,encoding="utf8")
    r=subprocess.run([*app,"check","before.sql","migration.sql","--mode",mode,"--json"],cwd=root,capture_output=True,timeout=180)
    try: report=json.loads(r.stdout)
    except ValueError: raise RuntimeError(r.stderr.decode(errors="replace"))
    if r.returncode not in (0,1,2): raise RuntimeError(r.returncode)
    result={"exit":r.returncode,"status":report["status"],"error":report.get("error")}
    if "coverage" in report:
        result["executed_runs"]=len(report["runs"])
        result["unexercised_conditions"]=[x for x in report["coverage"]["unexercised"] if "condition" in x]
        result["skipped_value_probes"]=len(report["coverage"]["skipped_probes"])
        result["concrete"]=any(r["status"] in ("violation","rejected","invalid_result") for r in report["runs"])
        result["witness_count"]=len(report["witnesses"])
        result["trigger_populated_tables"]=report["coverage"].get("trigger_populated_tables",{})
        result["finding_kinds"]=sorted({f["kind"] for r in report["runs"] for f in r["findings"]})
        result["rejected_runs"]=sum(r["status"]=="rejected" for r in report["runs"])
    return result

def main():
    p=argparse.ArgumentParser()
    p.add_argument("app",type=Path)
    p.add_argument("--original",type=Path)
    args=p.parse_args()
    app=[sys.executable,str(args.app.resolve())] if args.app.suffix==".pyz" else [str(args.app.resolve())]
    original=[sys.executable,str(args.original.resolve())] if args.original else None
    manifest=json.loads((CORPUS/"manifest.json").read_text())
    result=[]
    with tempfile.TemporaryDirectory() as td:
        work=Path(td)
        for name,project in manifest.items():
            hist=sqlite3.connect(":memory:",isolation_level=None)
            hist.execute("PRAGMA foreign_keys=OFF")
            hist.execute("PRAGMA legacy_alter_table=ON")
            try:
                if name=="syncthing":
                    for source in project["schema_files"]:
                        raw=(CORPUS/name/source["path"]).read_bytes()
                        assert hashlib.sha256(raw).hexdigest()==source["sha256"]
                        hist.executescript(raw.decode())
                    hist.execute("INSERT INTO devices VALUES(1,'device')")
                    hist.executemany("INSERT INTO file_names VALUES(?,?)",[(1,"file"),(2,"dir")])
                    hist.execute("INSERT INTO file_versions VALUES(1,'v')")
                    hist.executemany("INSERT INTO files VALUES(?,?,?,?,?,?,?,?,?,?,?)",[
                        (1,1,None,1,0,100,512,1,0,0,None),
                        (1,2,None,2,1,100,128,1,0,0,None)])
                for index,file in enumerate(project["files"]):
                    path=file["path"]
                    raw=(CORPUS/name/path).read_bytes()
                    assert hashlib.sha256(raw).hexdigest()==file["sha256"]
                    sql=raw.decode()
                    if index or name=="syncthing":
                        schema=ddl(hist)
                        for mode in ("direct","wrapped"):
                            reference=native(hist,name,path,sql,mode)
                            checked=tool(app,work,schema,sql,mode)
                            # Report misses and false positives relative to actual
                            # intended representation, independently checked above.
                            classification=("inconclusive_with_findings" if checked["exit"]==2 and checked.get("concrete") else
                                            "inconclusive" if checked["exit"]==2 else
                                            "miss" if checked["exit"]==0 and not reference["intent_ok"] else
                                            "false_positive_intent" if checked["exit"]==1 and reference["intent_ok"] else
                                            "agrees_no_issue" if checked["exit"]==0 else "agrees_issue")
                            # An alert about files.size is not a diagnosis of the
                            # stale counts.size application invariant.
                            if name=="syncthing" and not reference["intent_ok"] and checked.get("concrete"):
                                classification="uncovered_intent_with_alert"
                            item={"project":name,"commit":file.get("commit",project["commit"]),"path":file.get("upstream_path",path),"variant":"later revision" if "commit" in file else "original","mode":mode,
                                  "reference":reference,"rowwitness":checked,"classification":classification}
                            if original: item["original"]=tool(original,work,schema,sql,mode)
                            result.append(item)
                            print(name,path.split("/")[-2 if name=="vaultwarden" else -1],mode,classification,file=sys.stderr,flush=True)
                    if name!="syncthing":
                        hist.executescript(sql)
                        history_seed(hist,name,index)
                    assert hist.execute("PRAGMA foreign_key_check").fetchall()==[],(name,path)
            finally: hist.close()
    print(json.dumps({"sqlite":sqlite3.sqlite_version,"results":result,
                      "counts":dict(Counter(x["classification"] for x in result))},indent=2))

if __name__=="__main__": main()
