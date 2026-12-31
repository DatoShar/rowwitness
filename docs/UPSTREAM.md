# Evaluation on unchanged upstream migrations

Three projects, 19 migration files/revisions, two transaction modes, two SQLite versions. The upstream migration SQL is unchanged. The copies in `upstream/` have pinned commit IDs, SHA-256 hashes, and upstream licenses. They are test inputs only and are not embedded in the wheel or executable.

## Method
The reference driver in `tools/upstream_benchmark.py` independently uses native Python SQLite, explicit application-shaped rows, and explicit expected transformations. For Atuin and Vaultwarden, reconstruct starting schemas by applying the included earlier migrations in order in SQLite with foreign keys off and legacy ALTER semantics (for historical compatibility). For each test, clone that populated historical database, start with foreign keys on, and apply the exact next SQL, directly or wrapped. RowWitness receives only the starting schema and migration, no reference data or expected transforms. For Syncthing, use the full common/folder schema from the first migration's parent commit. The later revision is run against the same initial fixture to compare its correction. This is a controlled SQLite experiment, not a test of the projects' actual migration runners or all application invariants.

Sources (full exact paths in `upstream/manifest.json`):
- [Atuin history](https://github.com/atuinsh/atuin/tree/c25713e9ec7989a8ca4865cb1531d52198ff0cbb/crates/atuin-client/migrations), MIT. Six migrations after creation.
- [Vaultwarden SQLite history](https://github.com/dani-garcia/vaultwarden/tree/8c567d959512e6bd6aa7a90a06a1bba93afd5e40/migrations/sqlite), AGPL-3.0. Eleven migrations after creation.
- [Syncthing original size correction](https://github.com/syncthing/syncthing/blob/c9236b1adc5368d46c020d2df1b2698745a7dcf8/internal/db/sqlite/sql/migrations/folder/06-zero-size-dirs.sql), MPL-2.0. [Later revision](https://github.com/syncthing/syncthing/blob/522e0171184e370dd85feebee9b58508930052be/internal/db/sqlite/sql/migrations/folder/06-zero-size-dirs.sql).

## Results and interpretation

See the run-specific raw JSON and counts in [verification](../VERIFICATION.md). Classifications distinguish strict row preservation from project-specific intended behavior. A concrete alert does not establish that RowWitness diagnosed the particular invariant that failed.

- Vaultwarden's historical ciphers rebuild with child attachments and FK enforcement on produces a native FK rejection. RowWitness produces findings but reports incomplete recognized condition coverage (exit 2). The original historical setup was reconstructed with FK enforcement off; this does not allege a bug in Vaultwarden's deployed runner.
- Atuin deliberately drops its obsolete events table. Vaultwarden transfers TOTP secrets into twofactor and clears the old column. The reference checks the new representation. RowWitness flags both intentional changes. These are false positives relative to application intent and expected flags under the stricter preservation contract.
- Native column renames in Vaultwarden continue to work without an erroneous removal finding.

### Syncthing trigger-maintained tables

In 1.1.0, seeding failed with a UNIQUE violation: INSERT triggers on files populated indexids while independent synthetic inserts also tried to populate that table. In 1.2.0, RowWitness uses SQLite's authorizer during EXPLAIN INSERT to identify suitable trigger-populated leaf tables, omits conflicting manual inserts, and allows the native triggers to populate both indexids and counts. The original and later revisions can now execute.

The independent reference gives a directory a synthetic size of 128. The original migration changes files.size for non-file entries without correcting counts.size, so the reference finds a stale cached aggregate. The later revision updates both tables and satisfies the reference checks. RowWitness alerts on the original's existing files rows changing and the revised migration's files and counts changes. This **does not diagnose the stale cache itself**. The benchmark records the original as `uncovered_intent_with_alert` and the corrected revision as `false_positive_intent`. General business invariants and the ability to distinguish intentional corrections from damage remain out of scope.

Even when the reference and RowWitness agree, only these sample rows and the documented starting SQLite configuration were tested. The corpus is hand-selected, and many migrations are simple additions. No claim of real-world accuracy or guaranteed preservation follows.

Run offline from the extracted release:

```sh
python3 tools/upstream_benchmark.py rowwitness-1.2.0.pyz
```

Optional `--original path/to/rowwitness.pyz` reruns the prior tool for comparison. Raw results per environment are in `verification/linux312/upstream-summary.json` and `verification/linux313/upstream-summary.json`; accompanying logs contain benchmark progress and output. See [verification](../VERIFICATION.md) for synthetic regression cases and clean-install evidence.
