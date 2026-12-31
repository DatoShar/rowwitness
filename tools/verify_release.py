"""Check a built wheel and zipapp in a clean offline environment. Run with Python 3.11+."""
import argparse
import hashlib
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile

ROOT = Path(__file__).resolve().parents[1]


def sha(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def main():
    p = argparse.ArgumentParser()
    p.add_argument("app", type=Path)
    p.add_argument("wheel", type=Path)
    p.add_argument("out", type=Path)
    p.add_argument("--interpreter", default=sys.executable)
    p.add_argument("--random-seed", type=int, required=True)
    p.add_argument("--random-count",type=int,default=2500)
    p.add_argument("--workers",type=int,default=5)
    args = p.parse_args()
    app = args.app.resolve(strict=True)
    wheel = args.wheel.resolve(strict=True)
    out = args.out.resolve()
    out.mkdir()
    env = {k:v for k,v in os.environ.items()
           if k not in {"PYTHONPATH", "PYTHONHOME", "VIRTUAL_ENV", "ROWWITNESS_TEST_APP", "PYTHONOPTIMIZE"}}
    env.update(PYTHONNOUSERSITE="1", PYTHONUTF8="1", PIP_NO_INDEX="1",
               PIP_DISABLE_PIP_VERSION_CHECK="1")
    with tempfile.TemporaryDirectory() as temporary:
        work = Path(temporary)
        isolated = work / "clean"
        folder = work / "Project with spaces"
        folder.mkdir()

        def run(*cmd, log=None, status=0, extra=None):
            r = subprocess.run([str(a) for a in cmd], cwd=folder, env={**env, **(extra or {})},
                               timeout=360, capture_output=True)
            if log:
                (out/log).write_bytes(r.stdout + r.stderr)
            if r.returncode != status:
                raise SystemExit(f"{cmd} failed, got {r.returncode}, expected {status}\n"
                                 f"{r.stdout.decode(errors='replace')}\n{r.stderr.decode(errors='replace')}")
            return r.stdout.decode()

        run(args.interpreter, "-m", "venv", "--without-pip", isolated)
        bin_dir = isolated / ("Scripts" if os.name == "nt" else "bin")
        python = bin_dir / ("python.exe" if os.name == "nt" else "python")
        command = bin_dir / ("rowwitness.exe" if os.name == "nt" else "rowwitness")
        run(python, "-I", "-c", "import importlib.util; assert importlib.util.find_spec('rowwitness') is None")
        exe = folder / app.name
        shutil.copyfile(app, exe)
        assert sha(exe) == sha(app)
        demo = run(python, app.name, "demo", log="demo.txt")
        assert "Demo complete" in demo
        checker = ROOT / "tools" / "comparison.py"
        zipped = json.loads(run(python, "-I", checker, exe, log="comparison.json"))
        run(sys.executable, "-m", "pip", "--python", python, "install",
            "--no-index", "--no-deps", "--no-cache-dir", wheel, log="install.txt")
        # Keep temporary paths out of the durable report.
        log = out/"install.txt"
        log.write_text(log.read_text().replace(str(wheel.parent), "<release>"), encoding="utf8")
        versions = json.loads(run(python, "-I", "-c",
            "import sqlite3,sys,platform,json,rowwitness,pathlib;"
            "assert pathlib.Path(rowwitness.__file__).is_relative_to(sys.prefix);"
            "print(json.dumps([platform.python_version(),sqlite3.sqlite_version,rowwitness.__version__]))"))
        assert run(command, "demo") == demo
        run(sys.executable, "-m", "pip", "--python", python, "check", log="dependencies.txt")
        shutil.copytree(ROOT/"tests",folder/"tests",ignore=shutil.ignore_patterns("__pycache__"))
        run(python, "-m", "unittest", "discover", "-v", log="tests.txt",
            extra={"ROWWITNESS_TEST_APP": str(command)})
        run(python, "-m", "unittest", "tests.test_cli", "-v",log="zipapp-cli.txt",
            extra={"ROWWITNESS_TEST_APP": str(exe)})
        installed = json.loads(run(python, "-I", checker, command))
        assert zipped == installed, "wheel and zipapp results differ"
        # Run evaluations against the installed package, outside the source tree.
        # Separate stdout JSON from combined raw stdout+stderr progress logs.
        def evaluation(logstem, *cmd):
            result = json.loads(run(*cmd, log=logstem+".log"))
            (out/(logstem+"-summary.json")).write_text(json.dumps(result,indent=2)+"\n")
            return result

        upstream = evaluation("upstream", python, "-I", ROOT/"tools"/"upstream_benchmark.py", command)
        assert len(upstream["results"]) == 38
        assert not upstream["counts"].get("miss"), upstream["counts"]
        evaluator = ROOT/"evaluation"/"differential.py"
        frozen = evaluation("frozen", python, evaluator, "--frozen", "--workers", args.workers,
                            "--out", out/"frozen.jsonl")
        assert frozen["cases"] == 120
        assert set(frozen["counts"]) <= {"detected","preserved","inconclusive_harmless","additional_verified_alert"}, frozen
        random = evaluation("random", python, evaluator, "--varied", "--seed", args.random_seed,
                            "--count", args.random_count, "--workers", args.workers,
                            "--out", out/"random.jsonl")
        assert random["cases"] == args.random_count
        assert set(random["counts"]) <= {"detected","preserved"}, random
        # Capture a complete diagnostic folder, then check the repaired migration.
        before = ROOT/"rowwitness"/"examples"/"before.sql"
        bad = before.with_name("rebuild.sql")
        fix = before.with_name("add-column.sql")
        run(command, "check", before, bad, "--out", out/"case", log="finding.txt",status=1)
        run(python, "-I", exe, "replay", out/"case"/"witness-wrapped.sql",
            log="replay.txt",status=1)
        run(command, "check", before, fix, log="fixed.txt")
        record = {"python":versions[0], "sqlite":versions[1], "rowwitness":versions[2],
                  "platform":sys.platform, "clean_wheel_install":True, "offline_install":True,
                  "zipapp_before_install":True, "packaged_comparisons_equal":True,
                  "upstream_counts":upstream["counts"], "frozen_counts":frozen["counts"],
                  "random_seed":args.random_seed,"random_counts":random["counts"],
                  "example_exit_codes":{"finding":1, "replay":1, "fixed":0},
                  "sha256":{app.name:sha(app), wheel.name:sha(wheel)}}
        (out/"environment.json").write_text(json.dumps(record,indent=2)+"\n",encoding="utf8")
        print(json.dumps(record,indent=2))


if __name__ == "__main__":
    main()
