# RowWitness 1.2.0 — verification report

## Regression first

Before making implementation changes, the new test reproduced the exact 1.1.0 miss:

```sql
CREATE TABLE orders(id INTEGER PRIMARY KEY, status TEXT NOT NULL, total INTEGER NOT NULL);
DELETE FROM orders WHERE status='cancelled' AND total=0;
```

Expected `review`; actual `no_loss_observed`. The failing trace is in `verification/development/rw12_baseline_regression.log`. In 1.2.0 the test passes in both transaction modes and the reduced native SQLite row-loss assertion replays. The packaged example in `verification/compound/` shows the exact CLI check and reproduction.

The new implementation proposes joint values and observes compound predicates with SQLite, including narrow Boolean operand outcomes, SQL NULL, range and pattern expressions, common subqueries and joins, first-match CASE guards and basic CTEs. Where a recognized condition cannot be evaluated or lacks a TRUE or FALSE sample, the check returns 2. It retains concrete findings and SQL witnesses. Compatibility is maintained for prior edge-value and rename tests; tests asserting obsolete clean outcomes were updated to expect inconclusive. Two new CLI tests cover the status/witness combination and explicitly unmeasured RETURNING CASE.

## Final clean installs

| Linux runtime | SQLite | Installed suite | Zipapp CLI suite |
|---|---|---:|---:|
| Python 3.12.16 | 3.55.0 | 87/87 | 12/12 |
| Python 3.13.5 | 3.46.1 | 87/87 | 12/12 |

Both clean environments had no preinstalled RowWitness. The zipapp ran before install, the wheel installed offline with no dependencies, and pip check passed. Installed and zipapp synthetic comparisons matched. Demo, saved failure, native witness replay and fixed migration ran; the final example exit codes were 1, 1, 0. The earlier 1,440-combination FK/runner matrix is part of the installed suites. Logs and reproducible evidence are in `verification/linux312` and `verification/linux313`.

## Differential testing

The oracle in `evaluation/reference.py` independently runs actual SQLite with explicit typed reference rows, snapshots, integrity and FK checks, and known mappings for the frozen rename. It shares no RowWitness implementation. The evaluator verifies all emitted row-loss witnesses in native SQLite. A generated rejection can also be checked independently from its seed. The generator's label is cross-checked with the oracle rather than accepted on faith. The randomized workload varies SQL literals, quoted identifiers, nullable columns, STRICT, WITHOUT ROWID, keys, numeric affinity, CHECK constraints, generated columns, indexes and linked tables across 18 predicate families. These are structured randomized cases, not arbitrary SQL fuzzing.

### Development iterations

| Corpus and seed | Cases | Concrete detections | Clean preservation | Other outcomes |
|---|---:|---:|---:|---|
| Original random families, 283451, first | 2,000 | 1,104 | 669 | 97 uncovered inconclusive damage; 130 inconclusive harmless |
| Same seed, after general alias-role and layout changes | 2,000 | 1,201 | 799 | 0 |
| Expanded families, 993128, first | 2,500 | 1,405 | 955 | 81 uncovered inconclusive damage; 59 inconclusive harmless |
| Same seed, after allowing correlated aliases to share a parent | 2,500 | 1,486 | 1,014 | 0 |

The first frozen run found two uncovered inconclusive outcomes involving CTEs; basic nonrecursive CTE coverage was added as a general feature. Development summary JSON, per-case JSONL, progress logs, and earlier failed unit logs are included in `verification/development/`. Those are chronological snapshots from before the final fixes, not final test failures. Early versions of the evaluator called an additional verified alert `extra_alert`.

### Frozen independently authored corpus (60 migrations)

The 60 cases were written and hashed before the 1.2.0 implementation changes. The original frozen corpus SHA-256 is
`7a7d3654bf7545be08e9756c14403f0813aaa9a4bd449fef679aae7c077dfc4e`.
The evaluator checks this hash. Results informed general fixes, so this is a frozen development evaluation, not an untouched holdout after tuning.

Each runtime ran all 60 migrations in both modes (120 checks):

| Outcome | Per runtime |
|---|---:|
| Reference damage/rejection with concrete RowWitness finding | 62 |
| Reference preservation, clean RowWitness verdict | 44 |
| Reference preservation, explicit inconclusive coverage | 12 |
| Extra independently verified alert | 2 |
| False clean | 0 |
| Uncovered inconclusive damage | 0 |
| Unverified false positive | 0 |

The six harmless/inconclusive migrations include forced NOT NULL predicates, contradictory conditions and a volatile random expression. They are deliberately not treated as passes. The two additional alerts are one migration in two modes: the reference seed did not exercise the minimum signed 64-bit integer; a RowWitness seed caused native SQLite `abs()` integer overflow. The rejection was independently reproduced, so it is a valid additional alert, not a false positive under the preservation/rejection contract.

### Fresh clean-install random evaluation

The following two seeds were new after development fixes. No implementation change followed these runs.

| Runtime / seed | Cases | Native reference damage detected | Native reference preservation clean | Disagreements |
|---|---:|---:|---:|---:|
| 3.12 / 669921 | 2,500 | 1,456 | 1,044 | 0 |
| 3.13 / 669922 | 2,500 | 1,499 | 1,001 | 0 |
| Total | 5,000 | 2,955 | 2,045 | 0 |

All 2,955 row witnesses replayed with the independent native SQLite checker. Across these fresh cases: zero observed false cleans, uncovered inconclusive damage, harmless inconclusive results, invalid random fixtures, or false positives. These counts apply only to the generated distributions, not arbitrary SQL or production migrations. Logs contain every result and can regenerate each case using the recorded seed/index. The two evaluation runs used distinct seeds, so this is not 2,500 cases merely repeated on two engines.

## Original comparison benchmark

Each runtime ran nine damaging scenarios and four preserving controls. Empty-database testing found 0/9, native integrity/FK checks alone 0/9, row-count comparisons 6/9, and RowWitness 9/9. All four controls were clean. Both packaged forms matched. The comparison is synthetic and not a general measurement of accuracy.

## Unchanged upstream migration benchmark

19 pinned migration files/revisions across Atuin, Vaultwarden and Syncthing, 38 mode runs per engine.

| Outcome relative to application intent | Per runtime |
|---|---:|
| Reference succeeds, no RowWitness loss observed | 28 |
| Intentional change flagged (false positive relative to intent) | 6 |
| Reference rejects, inconclusive with concrete findings | 2 |
| Application-invariant miss, generic preservation alert | 2 |
| False clean | 0 |
| Total | 38 |

Atuin's deliberate table removal, Vaultwarden's deliberate TOTP move, and Syncthing's later corrected size migration account for the six intent false positives. The historic Vaultwarden rebuild rejects with the benchmark's FK-on configuration; this is not a claim about its actual deployment runner.

Syncthing's triggers now populate counts and indexids in RowWitness's fixtures, eliminating the old UNIQUE seeding error. RowWitness alerts on changed rows. The independent application-shaped fixture reproduces a stale cached aggregate in the original migration and verifies its later correction. The generic RowWitness alert does not diagnose cached-count consistency, so the original is explicitly classified as an uncovered semantic invariant rather than a successful specific diagnosis. See [upstream evaluation](docs/UPSTREAM.md) and the raw per-runtime outputs. Third-party SQL and licenses remain unchanged.

## Reproduce

From the extracted release folder:

```sh
python3 rowwitness-1.2.0.pyz demo
python3 -m unittest discover -v
python3 tools/comparison.py rowwitness-1.2.0.pyz
python3 tools/upstream_benchmark.py rowwitness-1.2.0.pyz
PYTHONPATH=. python3 evaluation/differential.py --frozen --out frozen.jsonl
PYTHONPATH=. python3 evaluation/differential.py --varied --seed 669921 --count 2500 --out random.jsonl
```

For the full offline clean install and evaluation (requires pip supporting --python and venv):

```sh
python3 tools/verify_release.py rowwitness-1.2.0.pyz rowwitness-1.2.0-py3-none-any.whl new-verification --random-seed 669923
```

Verify packaged file hashes with `sha256sum -c SHA256SUMS`. The wheel and zipapp include the top-level MIT license. The README explicitly discloses AI generation.

## Limitations and assumptions

- Finite synthetic fixtures, not a proof; coverage only for recognized predicates, and observations are pre-statement SQLite queries rather than actual path instrumentation. Nested branch reachability and SQL outside the bounded lexical subset may be missed. The tool prints this scope and recognized gaps; it cannot report each condition it fails to recognize.
- Joint search is bounded. Unsatisfied or unsupported recognized migration conditions return 2, even if the condition is unreachable or some other finding already demonstrates damage. Skipped edge values are visible; not every skip independently blocks a result. User-provided overrides can constrain search.
- A read-only predicate observation can differ from actual evaluation order, limits and trigger paths. Conditional triggers and certain advanced SQL constructs yield explicit inconclusive coverage. Trigger-generated table support is intentionally limited to discoverable leaf targets.
- Strict preservation deliberately treats intended deletions/changes as reportable. Separate tests are required for application invariants, transformed data, new-column contents, and actual deployment behavior. SQL must be trusted. No production database is accessed.
- Linux Python 3.12/3.13 and two SQLite versions tested; Windows/macOS, minimum declared Python/SQLite versions, actual project migration runners, cloud and ORM integration, file-backed WAL, production distributions, concurrency, and hosted GitHub Actions were not tested. CI configuration is provided but not claimed as executed.
- The root MIT license covers RowWitness-generated code, not vendored upstream inputs. Their licenses remain separate. This is AI-generated code, no claim of independent human audit.
