"""Run frozen and randomized tests using an independent native SQLite oracle."""
import argparse
import concurrent.futures
import hashlib
import json
import sqlite3
import sys
import time
from collections import Counter
from pathlib import Path
from reference import oracle, random_case

def evaluate(task):
    case,mode=task
    reference=oracle(case,mode)
    from rowwitness.runner import Experiment
    from rowwitness.report import check
    from rowwitness.db import Unsupported,Rejected
    try:
        report,witnesses=check(Experiment.read(case["schema"],case["migration"]),(mode,))
    except (Unsupported,Rejected,sqlite3.Error,ValueError) as exc:
        report={"status":"inconclusive","error":str(exc)}
        witnesses={}
    concrete=any(r["status"] in ("violation","rejected","invalid_result") for r in report.get("runs",[]))
    # Validate every emitted row-loss witness against SQLite independently of
    # RowWitness's own replay routine.
    for script in witnesses.values():
        db=sqlite3.connect(":memory:",isolation_level=None)
        try:
            try:
                db.executescript(script)
            except sqlite3.IntegrityError as exc:
                if "rowwitness_original_row_survives" not in str(exc):
                    raise AssertionError(f"invalid witness: {exc}")
            else:
                raise AssertionError("witness did not reproduce")
        finally:
            db.close()
    expected=reference["outcome"]!="preserved"
    if expected and concrete:
        outcome="detected"
    elif expected and report["status"]=="inconclusive":
        outcome="uncovered_inconclusive"
    elif expected:
        outcome="false_clean"
    elif concrete:
        additional=bool(witnesses)
        if not additional:
            for run in report.get("runs",[]):
                if run["status"]=="rejected" and "rejection_seed" in run:
                    generated=dict(case,seed="\n".join(run["rejection_seed"]))
                    replayed=oracle(generated,mode)
                    if replayed["outcome"]!="preserved":
                        additional=True
                        break
        outcome="additional_verified_alert" if additional else "false_positive"
    elif report["status"]=="inconclusive":
        outcome="inconclusive_harmless"
    else:
        outcome="preserved"
    # Random cases are constructed to preserve or damage on reference data;
    # verify the independent oracle agrees rather than trusting the generator.
    if "intended_damage" in case and case["intended_damage"]!=expected:
        outcome="invalid_random_fixture"
    item={"id":case["id"],"mode":mode,"reference":reference,"status":report["status"],
          "concrete":concrete,"witnesses":len(witnesses),"outcome":outcome,
          "family":case.get("family")}
    if outcome not in ("detected","preserved"):
        item["case"]=case
        item["gaps"]=report.get("coverage",{}).get("blocking_conditions",[])
        item["error"]=report.get("error")
    return item

def main():
    p=argparse.ArgumentParser()
    p.add_argument("--seed",type=int,default=20431)
    p.add_argument("--count",type=int,default=2000)
    p.add_argument("--frozen",action="store_true")
    p.add_argument("--varied",action="store_true",help="expanded schema and predicate families")
    p.add_argument("--workers",type=int,default=6)
    p.add_argument("--out",type=Path,required=True)
    args=p.parse_args()
    if args.frozen:
        src=Path(__file__).with_name("frozen.json")
        raw=src.read_bytes()
        expected=src.with_suffix(".sha256").read_text().split()[0]
        assert hashlib.sha256(raw).hexdigest()==expected
        tasks=[(c,m) for c in json.loads(raw) for m in ("direct","wrapped")]
    else:
        tasks=[(c,c["mode"]) for i in range(args.count) for c in [random_case(args.seed,i,args.varied)]]
    counts=Counter()
    started=time.monotonic()
    with args.out.open("x",encoding="utf8") as handle:
        with concurrent.futures.ProcessPoolExecutor(max_workers=args.workers) as pool:
            for i,result in enumerate(pool.map(evaluate,tasks,chunksize=4),1):
                counts[result["outcome"]]+=1
                handle.write(json.dumps(result,ensure_ascii=True)+"\n")
                if i%100==0 or i==len(tasks):
                    handle.flush()
                    print(f"{i}/{len(tasks)} {dict(counts)}",file=sys.stderr,flush=True)
    print(json.dumps({"seed":args.seed,"cases":len(tasks),"sqlite":sqlite3.sqlite_version,
                      "varied":args.varied,"counts":dict(counts),"seconds":round(time.monotonic()-started,3)},indent=2))
if __name__=="__main__": main()
