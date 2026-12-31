# Independent differential evaluation

`frozen.json` contains 60 manually specified migrations, independently chosen before the 1.2.0 implementation changes. Its SHA-256 is pinned in `frozen.sha256`; `freeze_corpus.py` is the generator used to write it. It is a frozen development validation corpus, not an untouched final holdout: results informed fixes to general predicate, alias and CTE handling. Both modes are evaluated, for 120 runs per engine.

`reference.py` uses native sqlite3, explicit reference data or a deterministic Cartesian dataset, typed snapshots, integrity checks, and explicit rename mappings for frozen cases. It imports no RowWitness implementation. The randomized generator varies schemas and 18 predicate families rather than uniformly sampling all possible SQLite statements. Its intended mutation label is verified by the independent oracle before scoring.

`differential.py` compares concrete findings with this oracle. Each emitted row-level SQL witness is independently executed using SQLite's executescript and must fail at its named assertion. If RowWitness sees damage not seen by the independent input, its witness or rejection seed is independently checked. Only confirmed additional alerts are distinguished from unverified false positives. A concrete finding on the same migration need not be the identical row or business invariant. Status 2 with no concrete finding on a damaging reference case is counted as an uncovered inconclusive outcome, not a successful detection.

To run from source on Linux:
```sh
PYTHONPATH=. python3 evaluation/differential.py --frozen --out frozen.jsonl
PYTHONPATH=. python3 evaluation/differential.py --varied --seed 669923 --count 2500 --workers 4 --out random.jsonl
```

To reproduce an individual generated case:
```sh
python3 -c 'import sys,json;sys.path.insert(0,"evaluation");from reference import random_case;print(json.dumps(random_case(669921,0,True),indent=2))'
```

The evaluator never edits migration SQL and uses fresh database instances. Log records for ordinary outcomes have deterministic seed/index identifiers and can be regenerated; nonstandard outcomes include the complete schema, migration, seed SQL and gaps. No random run demonstrates completeness outside the generated families. See the release verification report for development and fresh run counts.
