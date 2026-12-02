# AST Recovery — Vector v5 / backup manager

The R03 Python implementation has been superseded in the installed ZIP by
`module/ast/shell/vector.sh`, `backups.sh` and `frontend.sh`.

- `sqlite3` provides schema introspection, WAL-safe `.backup` snapshots and
  transactional changes; `jq` validates structured schema records.
- The schema must be exactly Vector `DB_VERSION=5`. Trigger, view, column,
  declared-type, constraint, FK and index drift fails closed.
- No write occurs before recovery confirmation, pre-write verified snapshot and
  source-signature recheck. Unknown schema remains strictly read-only.
- Atomic SQLite writes are checked before and after the transaction. An
  abnormal result retains the snapshot; edits are not retried automatically.
- Restore checks complete manifest, file checksums, ownership, mode and SELinux
  labels, atomically renames configuration and retains the original as rollback.
- `scope-set` supports an explicit list of validated targets or clearing an individual Android user's scope
  (`NONE`), not arbitrary multi-target replacement. This limitation is explicit.

See `docs/SHELL_RECOVERY.md` for recovery/runtime qualification limitations.
