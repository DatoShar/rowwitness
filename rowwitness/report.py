"""JSON for CI, concise explanations for the terminal and replayable SQL."""
from __future__ import annotations

import json
import sqlite3
from pathlib import Path

from . import __version__
from .db import Unsupported
from .fixtures import SHAPES
from .witness import witnesses
from .sqlcoverage import conditions, tokens, name


def check(exp, modes):
    attempts = exp.matrix(modes)
    results = [run.record for run, _ in attempts]
    edges = sum(len(t.edges) for t in exp.tables.values())
    cases=[]
    witness_errors=[]
    for mode in modes:
        try:
            cases.extend(witnesses(exp, attempts, (mode,)))
        except (Unsupported,ValueError,sqlite3.Error) as exc:
            witness_errors.append({"mode":mode,"reason":str(exc)})
    coverage = exp.coverage
    coverage["conditions"] = []
    coverage["unexercised"] = []
    for ordinal, st in enumerate(exp.migration):
        for cond in conditions(st, ordinal):
            for mode in modes:
                counts = dict(true=0,false=0,null=0)
                measured=False
                for r in results:
                    observation=r["conditions"].get(cond.key)
                    if r["mode"]==mode and observation is not None:
                        measured=True
                        for k,v in observation.items(): counts[k]+=v
                item={"line":cond.line,"condition":cond.expression,"mode":mode,
                      "observed":counts if measured else None}
                coverage["conditions"].append(item)
                missing=[k for k in ("true","false") if not measured or counts[k]==0]
                if missing:
                    coverage["unexercised"].append(dict(item,missing=missing,reason="no populated observation" if not measured else "outcome absent in sampled rows"))
    for ordinal,st in enumerate(exp.schema):
        ts=[m[0] for m in tokens(st.text)]
        if not ts or ts[0].upper()!="CREATE" or "TRIGGER" not in [t.upper() for t in ts[:5]]:
            continue
        pos=next(i for i,t in enumerate(ts) if t.upper()=="TRIGGER")+1
        if [t.upper() for t in ts[pos:pos+3]]==["IF","NOT","EXISTS"]:
            pos+=3
        if pos>=len(ts):
            continue
        trigger=name(ts[pos])
        for mode in modes:
            if any(r["mode"]==mode and trigger in r.get("triggers",[]) for r in results):
                for cond in conditions(st,ordinal):
                    coverage["unexercised"].append({"line":cond.line,"condition":f"trigger {trigger}: {cond.expression}",
                        "mode":mode,"observed":None,"missing":["trigger path"],"reason":"conditional trigger may execute; not instrumented"})
    coverage["blocking_conditions"] = list(coverage["unexercised"])
    coverage["witness_errors"]=witness_errors
    coverage["schema_conditions"] = [c.expression for ordinal,st in enumerate(exp.schema)
                                     for c in conditions(st,ordinal)]

    for item in coverage["probes"]:
        item["observed"] = next((r["probe_values_observed"] for r in results if r["shape"]==item["shape"]),[])
        absent=[v for v in item["requested"] if v not in item["observed"]]
        if absent:
            coverage["unexercised"].append(dict(item,missing=absent,reason="seed values not observed with requested storage type"))
    coverage["unexercised"].extend(coverage["skipped_probes"])
    coverage["scope"] = "Finite sampled rows; conditions are pre-statement evaluations, including narrow Boolean operands, not execution-path coverage. SQL semantics outside analyzed scopes, trigger logic, other combinations, constraints and larger datasets remain unproven. Application invariants, production runners, file-backed WAL and concurrency are not tested."

    failed = any(r["status"] != "preserved" for r in results)
    report = {"format": 3, "tool": __version__, "sqlite": sqlite3.sqlite_version,
              "status": "inconclusive" if coverage["blocking_conditions"] or witness_errors else "review" if failed else "no_loss_observed",
              "tables": len(exp.tables), "declared_foreign_keys": edges,
              "generated_shapes": list(SHAPES), "runs": results, "coverage": coverage,
              "witnesses": [meta for meta, _ in cases]}
    return report, {meta["file"]: text for meta, text in cases}


def save(path: Path, report, scripts):
    """Reserve a new directory. Write report.json last as the completion marker."""
    try:
        path.mkdir(mode=0o700)
    except FileExistsError as exc:
        raise Unsupported(f"output already exists: {path}. Choose a new directory.") from exc
    created = []
    try:
        files = {**scripts, "report.json": json.dumps(report, indent=2, ensure_ascii=True) + "\n"}
        for name, text in files.items():
            target = path / name
            with target.open("x", encoding="utf-8", newline="\n") as handle:
                created.append(target)
                handle.write(text)
    except BaseException:
        for file in created:
            file.unlink(missing_ok=True)
        path.rmdir()
        raise


def display(name):
    return json.dumps(name, ensure_ascii=False)


def explain(report):
    rows = report["runs"]
    if report["status"]=="inconclusive":
        yield "INCONCLUSIVE (exit 2): condition or witness verification incomplete. Any concrete findings below still apply."

    yield (f"SQLite {report['sqlite']}   |   {report['tables']} tables   |   "
           f"{report['declared_foreign_keys']} foreign keys")
    modes = list(dict.fromkeys(r["mode"] for r in rows))
    yield "Fixture       " + "".join(f"{mode:<17}" for mode in modes).rstrip()
    for shape in ["empty", *report["generated_shapes"]]:
        labels = [next((r["status"] for r in rows if r["mode"]==mode and r["shape"]==shape),"not run") for mode in modes]
        yield f"{shape:<14}" + "".join(f"{label:<17}" for label in labels).rstrip()

    edge_runs=[r for r in rows if r["shape"].startswith("edge-")]
    yield f"Compound probes: {report['coverage']['compound_attempts']} attempts."
    yield f"Edge probes: {len(edge_runs)} runs, {sum(r['status']!='preserved' for r in edge_runs)} findings/rejections."
    printed = set()
    displayed = set()
    for r in rows:
        for req in r["pragmas"]:
            if req["name"] in ("journal_mode","locking_mode","synchronous","busy_timeout","cache_size"):
                note=f"{r['mode']} line {req['line']} PRAGMA {req['name']} requested {req['value']} effective {req.get('effective','unknown')} on in-memory SQLite."
                if note not in printed:
                    yield note
                    printed.add(note)
            if req.get("inside_transaction") and req["effective"] == 1 and (
                    req["value"].lower() in ("off", "0", "no", "false")):
                note = (f"{r['mode']} line {req['line']} requested foreign_keys=OFF "
                        "inside a transaction. Enforcement stayed ON.")
                if note not in printed:
                    yield note
                    printed.add(note)
        if r["status"] in ("invalid_result", "rejected"):
            at = f" line {r['line']}" if r.get("line") else ""
            yield f"{r['mode']}/{r['shape']}{at}  {r['status']}  {display(r['error'])}"
            continue
        if r["status"] != "violation":
            continue
        # The grid above covers all runs. Show the first example of each
        # distinct problem here, keeping per-run counts in report.json.
        profile = (r["mode"], r["foreign_keys"], bool(r["fk_violations"]), r["integrity_ok"],
                   tuple((x["table"], x["kind"], tuple(x.get("columns", [])),
                          tuple(k for k in ("missing_keys", "relinked", "changed", "unmatched")
                                if k in x)) for x in r["findings"]))
        if profile in displayed:
            continue
        displayed.add(profile)
        issue = (f"{r['mode']}/{r['shape']}  FK violations {r['fk_violations']}  "
                 f"integrity {'ok' if r['integrity_ok'] else 'failed'}  "
                 f"FK enforcement {'on' if r['foreign_keys'] else 'off'}")
        yield issue
        for finding in r["findings"]:
            route = " -> ".join(display(name) for name in finding["path"])
            label = finding["kind"]
            if label == "rows":
                label = ", ".join(f"{finding[k]} {k.replace('_',' ')}"
                                  for k in ("missing_keys", "relinked", "changed", "unmatched")
                                  if k in finding)
            if finding.get("columns"):
                label += " in " + ", ".join(map(display, finding["columns"]))
            yield f"  {route}   {finding['before']} -> {finding['after']} rows   {label}"
    for proof in report["witnesses"]:
        yield (f"{proof['mode']} witness for {display(proof['target'])}   "
               f"{proof['initial_inserts']} -> {proof['reduced_inserts']} inserts")
        for item in proof["trace"][1:]:
            count = item["copies"] if item["copies"] is not None else "not queryable"
            yield (f"  migration line {item['line']} ({item['operation']})"
                   f"   matching copies {count}")
    cov=report["coverage"]
    yield "Coverage — sampled observations only"
    for item in cov["conditions"]:
        counts=item["observed"]
        note=("unmeasured" if counts is None else
              ", ".join(f"{k}={v}" for k,v in counts.items()))
        yield f"  {item['mode']} line {item['line']} {item['condition']}: {note}"
    for gap in cov["unexercised"]:
        if "condition" in gap:
            yield f"  NOT EXERCISED: {gap['mode']} line {gap['line']} {gap['condition']} — {', '.join(gap['missing'])}"
        else:
            yield f"  SKIPPED/UNOBSERVED: {gap['table']}.{gap['column']} {', '.join(gap.get('missing',gap['requested']))} ({gap['reason']})"
    for err in cov["witness_errors"]:
        yield f"  UNCONFIRMED WITNESS: {err['mode']} {err['reason']}"
    if cov["trigger_populated_tables"]:
        yield "Trigger-populated tables seeded through real inserts: "+str(cov["trigger_populated_tables"])
    if cov["schema_conditions"]:
        yield "Existing schema conditions (not instrumented): "+str(cov["schema_conditions"])
    for kind, values in cov["omitted_sql_hints"].items():
        if values: yield f"  SQL {kind} outside hint budget: "+", ".join(values)
    yield cov["scope"]
    if report["status"] == "inconclusive":
        yield "INCONCLUSIVE   Coverage incomplete. Do not interpret this result as preservation."
    elif report["status"] == "review":
        yield "REVIEW   At least one run violated the preservation contract or failed to run."
    else:
        yield "NO LOSS OBSERVED   Only the executed fixtures were checked. Untested data and branches remain unknown."
