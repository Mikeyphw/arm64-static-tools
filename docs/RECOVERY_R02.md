# AST Recovery — shell frontend / module management

The R02 Python/Rich implementation is historical. The current installed runtime
is POSIX sh + static sqlite3/jq, with numbered menus and optional fzf. The
source-level Python code is not included in the recovery module.

## Current behavior

- `sh /data/local/tmp/ast` starts trusted Zsh, with a safe-shell fallback.
- `sh /data/local/tmp/ast menu` shows the compact numbered menu.
- `fzf` is automatic for 12+ items; use `AST_USE_FZF=1` to force it or `AST_USE_FZF=0` to disable it.
- Root module operations require actual recovery, root, a TTY, typed operator
  approval and verified module IDs. Trusted `ksud module` commands take priority
  when available; if they fail, no silent marker fallback is attempted.
- Vector modules and backups are managed through the separate, reviewed
  recovery shell backend. See `docs/SHELL_RECOVERY.md`.
- No Python, Rich or Textual runtime is installed. No automatic clipboard.

## Qualification

Host regression tests and hosted package CI do not prove support in the actual
recovery image. Device tests must verify shell, SQLite CLI and SELinux metadata
functions before accepting the update for installation or release.

Optional Py2Droid environment activation is documented in `SHELL_RECOVERY.md`; no Python is bundled.
