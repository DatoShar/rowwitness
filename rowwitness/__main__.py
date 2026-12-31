"""RowWitness command line. Only trusted project SQL is supported."""
from __future__ import annotations

import argparse
import json
import pkgutil
import sqlite3
import sys
from pathlib import Path

from . import __version__
from .db import MAX_BYTES, Rejected, Unsupported
from .report import check, explain, save
from .runner import Experiment, MODES
from .witness import replay


def load(path: Path):
    with path.open("rb") as f:
        data = f.read(MAX_BYTES + 1)
    if len(data) > MAX_BYTES:
        raise Unsupported(f"{path}: input exceeds {MAX_BYTES} bytes")
    return data.decode("utf-8-sig").replace("\r\n", "\n")


def example(name):
    data = pkgutil.get_data("rowwitness", "examples/" + name + ".sql")
    if not data:
        raise Unsupported("missing packaged example " + name)
    return data.decode("utf-8")


def demo():
    before = example("before")
    for script, expected, title in (
        ("rebuild", "review", "Parent table rebuild"),
        ("reassign", "review", "A backfill that keeps every row count"),
        ("add-column", "no_loss_observed", "Add the same column without rebuilding"),
    ):
        print(f"\n{title}")
        print("-" * len(title))
        report, _ = check(Experiment.read(before, example(script)), MODES)
        print("\n".join(explain(report)))
        if report["status"] != expected:
            raise Unsupported(f"unexpected outcome for {script}. Check the SQLite version.")
    print("\nDemo complete. All examples used disposable in-memory databases.")
    return 0


def parser():
    p = argparse.ArgumentParser(prog="rowwitness", allow_abbrev=False,
        description="Check SQLite migrations for observed changes to generated records.",
        epilog="Only run trusted SQL. No production database is needed.")
    p.add_argument("--version", action="version", version=f"RowWitness {__version__}")
    sub = p.add_subparsers(dest="command", required=True)
    sub.add_parser("demo", help="run a real failing upgrade, a faulty backfill and a fix")
    verify = sub.add_parser("check", allow_abbrev=False, help="test a schema and a migration")
    verify.add_argument("schema", type=Path, help="initial, empty schema SQL")
    verify.add_argument("migration", type=Path, help="upgrade SQL")
    verify.add_argument("--values", type=Path, help="optional value lists in JSON")
    verify.add_argument("--mode", choices=(*MODES, "both"), default="both",
                        help="direct SQL, outer transaction or both (default)")
    verify.add_argument("--out", type=Path, help="new directory for JSON and SQL examples")
    verify.add_argument("--json", action="store_true", help="write JSON to stdout")
    repro = sub.add_parser("replay", help="run a trusted witness SQL file in memory")
    repro.add_argument("case", type=Path)
    return p


def main(argv=None):
    if sys.version_info < (3, 11):
        print("rowwitness requires Python 3.11 or later", file=sys.stderr)
        return 2
    args = parser().parse_args(argv)
    machine = getattr(args, "json", False)
    try:
        if args.command == "demo":
            return demo()
        if args.command == "replay":
            code = replay(load(args.case))
            print("REPRODUCED   Original row assertion failed." if code else
                  "PRESERVED   This one row assertion passed.")
            return code
        exp = Experiment.read(load(args.schema), load(args.migration),
                              load(args.values) if args.values else "{}")
        modes = MODES if args.mode == "both" else (args.mode,)
        report, cases = check(exp, modes)
        if args.out:
            save(args.out, report, cases)
        if machine:
            print(json.dumps(report, ensure_ascii=True, sort_keys=True))
        else:
            print("\n".join(explain(report)))
            if args.out:
                print(f"Report directory   {args.out}")
            elif cases:
                print("Use --out NEW_DIRECTORY to save runnable SQL and the JSON report.")
        return {"no_loss_observed":0,"review":1,"inconclusive":2}[report["status"]]
    except (OSError, ValueError, sqlite3.Error, Rejected, OverflowError, RecursionError) as exc:
        if machine:
            print(json.dumps({"format": 3, "status": "inconclusive", "error": str(exc)}))
        print(f"rowwitness: INCONCLUSIVE (exit 2): {exc}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    sys.exit(main())
