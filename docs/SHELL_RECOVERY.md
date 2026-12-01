# AST Recovery shell-only v0.8 (R05)

- Runtime: `/system/bin/sh`, static `sqlite3` and `jq`, optional fzf; no
  CPython, Rich, full-screen Textual host or clipboard auto-copying.
- Menus: numbered by default, fzf automatically for 12+ items, explicitly forced with `AST_USE_FZF=1` or disabled with `AST_USE_FZF=0`.
- Vector: read-only inspection for unsupported schemas; mutations limited to
  reviewed v5 schema, strongly validated packages/targets, recovery-only TTY,
  verified pre-write snapshot, source-signature recheck and SQLite transaction.
- Snapshot: preserve the full config tree with `cp -a`, replace SQLite files
  via SQLite's `.backup` API for WAL consistency, compare metadata and SHA256.
- Restore: independent manifest and metadata checks, atomic rename and
  preservation of the complete former config as an explicit rollback tree.
- Important: runtime native CLI and SELinux label behavior MUST be qualified
  in physical recovery before release or unrestricted restore use. If the
  available `stat` cannot independently verify SELinux labels, writes refuse.
- Scope-set: accepts a validated list of package names, or `NONE` to clear
  an Android user's scope. Scope add/remove, enable/disable and read-only scopes
  remain supported.
- Historical Python sources remain tracked but are omitted from packaging.
  The audited v0.7 handoff retained these files because its historical
  launcher did not support deletion. R05 keeps that source history intact;
  neither the legacy launcher nor the Python runtime is shipped to recovery.
- Do not claim local, hosted, native, device or release gates as equivalent.

## Optional Py2Droid automatic environment

If a safe `/data/adb/py2droid/usr/bin/python3` installation exists, AST
automatically includes its `usr/bin`, `.local/bin`, `usr/lib`, `PYTHONHOME`,
`PYTHONUSERBASE`, `XDG_BIN_HOME` and (when present) its CA bundle. AST core
binaries remain first in `PATH`; its private `HOME`, XDG cache/config/data and
`TMPDIR` are preserved. Neither Py2Droid `env.sh` nor `.shrc` is sourced as
root, because upstream's loader executes user-profile commands. No Python
executes automatically. `ast py2droid status` shows detection and
`ast py2droid doctor` explicitly tests `ssl`, `sqlite3`, and `zlib` after boot;
`ast python ...` invokes the optional external interpreter. Safe mode skips
Py2Droid activation. Running in recovery remains device ABI/linker dependent.

The rescue option `ast modules rescue` requires typed `DISABLE ALL`, and
`ast doctor --json` prints structured diagnostics; `ast doctor --export NEW_ABSOLUTE_PATH` writes a new private report.

Validation deliberately uses the real `sqlite3` CLI, not a substitute Python
CLI shim. GitHub Actions installs SQLite through apt; Termux operators should
install `sqlite` when `sqlite3` is missing. Host-only Python still drives tests
and source packaging, but is never shipped to recovery.

Boot diagnostics: see [R05 recovery evidence collection](RECOVERY_R05.md).
