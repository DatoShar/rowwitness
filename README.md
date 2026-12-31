# RowWitness 1.2.0

Generate small SQLite datasets and look for existing rows that disappear or change during a proposed migration. Supply an empty schema and the exact SQL you intend to run. RowWitness executes it on disposable in-memory SQLite databases, compares typed values and relationships, and can produce a reduced SQL reproduction of concrete row-level loss.

**A zero exit code means only that no loss was observed in the tested fixtures and no recognized migration condition remained unmeasured. It does not establish migration safety.** The tool does not know application intent or production data. It uses bounded heuristics, not symbolic execution or an exhaustive SQL parser.

This code was AI-generated. Review it before relying on it. RowWitness's own code is MIT-licensed; the independent upstream test inputs retain their respective licenses.

Requires Python 3.11+ with SQLite 3.37+ and foreign keys. No runtime packages or network access.

## Run

From the release folder:

```sh
python3 rowwitness-1.2.0.pyz demo
python3 rowwitness-1.2.0.pyz check before.sql migration.sql --out evidence
```

Or install locally using the included wheel:

```sh
python3 -m pip install --no-index --no-deps rowwitness-1.2.0-py3-none-any.whl
rowwitness check before.sql migration.sql --out evidence
```

By default, RowWitness generates ordinary related graphs, edge values (NULL, case, whitespace, long strings, numeric extremes) and candidate combinations informed by SQL literals and boundaries. It asks SQLite to evaluate recognized WHERE, CASE and JOIN ON expressions and individual AND/OR operands with siblings held neutral, including common correlated subqueries and nonrecursive CTEs. It tries to produce both TRUE and FALSE outcomes for each recognized condition. NULL outcomes are recorded separately. When a condition cannot be measured or exercised, the aggregate verdict is inconclusive even if a separate concrete loss was found. Simple trigger-populated leaf tables can be seeded through their actual INSERT triggers.

| Exit | Meaning |
|---|---|
| 0 | `no_loss_observed`: tested fixtures preserved their old rows and recognized migration conditions had both outcomes. Other inputs and unrecognized semantics remain unknown. |
| 1 | `review`: concrete preservation violation or rejection, with no blocking recognized condition gap. |
| 2 | `inconclusive`: recognized condition coverage incomplete, unsupported SQL, invalid fixture, or execution/output error. Concrete findings and witnesses are retained when available. |

Use `--mode direct` for SQL with explicit transactions or configuration PRAGMAs requiring autocommit. The default runs direct and wrapped modes. Journal configuration is observed on in-memory SQLite; it does not reproduce WAL/file behavior. Native ALTER TABLE RENAME COLUMN maps existing values across the rename. Arbitrary rebuild mappings are unsupported.

To target special domains, supply `--values values.json`:

```json
{"orders":{"reference":["OLD-03",null],"amount":[0,-1,2000000000]}}
```

Each column must exist, and NULL is allowed only on supported nullable columns. Overrides replace that column's default probes; they can limit coverage and lead to exit 2. Select values that satisfy constraints. The output directory must be new.

Run a saved row-level witness:

```sh
python3 rowwitness-1.2.0.pyz replay evidence/witness-wrapped.sql
```

The expected final CHECK failure demonstrates a concrete preservation violation on disposable SQLite. A successful replay after a fix checks that specific assertion only.

## Testing and limits

See [observation contract](docs/CONTRACT.md), [upstream evaluation](docs/UPSTREAM.md), and [verification](VERIFICATION.md) for the actual results and raw logs. The bundled frozen corpus and randomized differential tester can run offline from source:

```sh
python3 -m unittest discover -v
PYTHONPATH=. python3 evaluation/differential.py --frozen --out frozen-run.jsonl
PYTHONPATH=. python3 evaluation/differential.py --varied --seed 669923 --count 2500 --out random-run.jsonl
```

Run only trusted deterministic SQL. Intentional deletes, transformations and schema removals are flagged. Recognized predicates are sampled, not proven; nested branch reachability, arbitrary SQL, schema constraints and trigger paths are not fully instrumented. New-table contents, business invariants (including cached aggregate consistency), large-data/concurrency behavior, the deployment runner and production data need separate testing. Even accurate observations on the evaluation corpus do not establish absence of other misses. RowWitness does not access a live database or act as a security sandbox.
