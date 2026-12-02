# R05 recovery-native evidence collection

Use the installed recovery entrypoint from a root recovery terminal after mounting/decrypting data yourself:

```
sh /data/local/tmp/ast bootdiag collect
sh /data/local/tmp/ast bootdiag list
sh /data/local/tmp/ast bootdiag verify REPORT_ID
sh /data/local/tmp/ast bootdiag summary REPORT_ID
```

The diagnostics submenu also exposes these operations. `collect --android-logs`
explicitly includes retained logd and selected uncompressed Android DropBox
boot/watchdog/crash logs. No live Android service is required. It never runs
logcat, resets dmesg, mounts filesystems, mutates modules, deletes original
logs, or uploads evidence. Files are stored under the AST private state
`diagnostics` directory (0700), with 0600 raw logs and a JSON manifest.

| Evidence | Attribution |
| --- | --- |
| dmesg and /tmp/recovery.log | current recovery only |
| /proc/last_kmsg, /cache/recovery/last_kmsg and pstore | previous kernel, exact boot unknown |
| retained recovery logs | retained recovery, exact boot unknown |
| LSPosed and optional Android logs | retained Android, exact boot unknown |

The recovery kernel boot ID, when available, never labels an earlier Android
boot. File mtimes and the recovery wall clock may be inaccurate. A missing,
empty, unreadable, unsafe, timed-out, truncated or omitted source is recorded
rather than treated as complete evidence. Maximum 32 attempted file/command
sources, 1 MiB per collected source; missing families are separately recorded.
Kernel logs use a bounded prefix, retained ordinary logs a bounded tail.
Compressed files are omitted rather than decompressed. Symlinks and hard links
are refused. A same-filesystem rename publishes only a verified report.

Raw logs may contain personal identifiers, package names and paths. Review
and redact locally before sharing. The manifest proves local integrity against
its recorded digests, not authenticity against a malicious root actor. Reports
are never exported to shared storage automatically.

## Qualification boundaries

The source gate checks real shell behavior and real SQLite; no Python recovery
runtime is shipped. Host emulation of locked ARM64 tools is not physical-device
acceptance. After installing on a compatible test device, verify launcher,
menu, actual recovery detection and each available boot evidence family;
confirm missing evidence is accurately reported; confirm read-only operation.
Vector/SELinux restore, root-manager integration and PitchBlack font appearance
require their existing physical-device checks. Native source delivery, current
hosted package CI, device acceptance and release publication are separate.
