# R06 — stable release qualification and physical device acceptance

The root module remains **v0.8.0 (versionCode 8)**: this milestone changes the host-side qualification and publication workflow, not the shipped ARM64 runtime or locked tool/plugin roster. A release candidate is not a stable release. The first public release still requires explicit owner approval and physical acceptance.

## 1. Build the exact candidate

After the R06 PR is merged and the exact master `Package ARM64 module` push run passes, manually dispatch `Stable ARM64 module release` with `operation=prepare`. This job has read-only repository permissions, installs all host test prerequisites (including real SQLite, jq and Zsh), performs `make check package` once, and runs the exact module ZIP verifier. The `ast-stable-release-candidate` artifact is bound to the commit, Git tree, workflow run, lock, verified ZIP SHA-256, and full installed runtime file roster. It contains:

- `arm64-static-tools-0.8.0.zip` and its checksum;
- `candidate.json`, `update.json`, `integrity.json`, `changelog.md`;
- `device-check.sh`, generated from the exact ZIP file inventory, with its hash in `candidate.json`.

Download this exact artifact from the successful preparation run. Verify the ZIP and checker digests against `candidate.json` before using them. Do not substitute an earlier PR ZIP, rebuild, or a newly fetched upstream binary. The candidate expires after 30 days; a new candidate must be requalified if its identity changes.

## 2. Verify the actual installed runtime and both boot environments

Use a test device and a root manager compatible with ARM64. Preserve a known working prior module and a recovery path. Install the reviewed ZIP in Magisk, KernelSU or APatch, reboot normally, verify Android completes boot and the recovery launcher is present. Put the verified `device-check.sh` on accessible storage. In a root terminal, run it in Android and save **only** its structured output:

```sh
su -c 'sh /sdcard/Download/device-check.sh android' > android-observation.json
```

A nonzero exit is failure, not acceptance. Boot into actual recovery, mount/decrypt `/data` manually, collect a fresh diagnostic report using `sh /data/local/tmp/ast bootdiag collect`. This is an explicitly requested private report; do not export raw logs. Use the printed report ID (the basename beginning `bootdiag-`) in the recovery terminal:

```sh
sh /sdcard/Download/device-check.sh recovery REPORT_ID
```

Save the successful JSON as `recovery-observation.json`. The checker refuses fake recovery/test flags, wrong architecture, wrong installed bytes, stale or staged installations, missing runtime executables, failed real SQLite or Zsh smoke, and recovery diagnostics not bound to the current recovery boot. It checks every runtime file from the ZIP (the manager may discard the installer-only `customize.sh`), including the 31 locked tool binaries and six offline plugin trees. It verifies the copied `/data/local/tmp/ast` launcher. It reports hashed boot identity and manifest identity, not raw logs, app lists, device IDs or personal identifiers. AST's existing doctor/inspection commands can initialize private state; no module disable, SQL edit, restore, flash, reboot or upload is automated. The observations are not signed hardware attestation.

## 3. Complete the physical acceptance matrix

In real recovery, with backup and recovery access, confirm these **separately**. Stop on any unexpected outcome. Use disposable test modules and a disposable Vector configuration/target; never test destructive operations against your only production copy. For a live production config, only read-only inspection and verified backups are appropriate.

| Manual confirmation key | Required observed behavior |
| --- | --- |
| `root_manager_install_and_android_reboot` | Install exact candidate; normal Android reboot completes and AST works. |
| `recovery_decryption_and_interactive_menu` | Real recovery, decrypted `/data`, interactive numbered menu and recovery shell usable. |
| `zsh_plugins_and_safe_shell` | Normal Zsh uses offline plugins; safe Zsh works independently. |
| `vector_backup_restore_disposable` | Verified WAL-consistent backup and restore, SELinux labels and complete rollback tree independently verified on disposable config. |
| `vector_scope_edit_and_rollback_disposable` | Reviewed Vector v5 enable/disable and scope edit, typed confirmation, verified pre-write backup; rollback tested with disposable scope/target. Unknown schema refuses. |
| `root_module_toggle_and_rollback_disposable` | Toggle only a disposable noncritical module, verify markers and restore original state; no emergency disable-all test on production. |
| `bootdiag_private_attribution_review` | Fresh report verifies; missing logs recorded, current recovery distinguished from retained previous/unknown boot logs, no logs leaked. |

Optional **separate** observations: PitchBlack font renderer and Py2Droid runtime. Record `PASS` only after actual physical testing; `NOT_TESTED` and `NOT_PRESENT` remain unqualified and are never presented as a pass. Only the selected root manager/device configuration is accepted; no claims about untested managers or hardware.

From a checkout of the candidate source, run `python3 scripts/release_candidate.py accept --help`. The `accept` route consumes candidate JSON plus both observation files and requires an explicit `--confirm` for **each** manual key above. Specify the actual `--manager`, optional results, and a new `--output` path for the combined acceptance JSON. It rejects partial, conflicting, mismatched, reused-boot or failed observations. Do not generate or submit this record from synthetic fixtures. The operator's explicit confirmations are the human attestation, not independently authenticated hardware evidence. Review the JSON before any submission. Keep the raw reports private.

## 4. Publish the reviewed candidate, not a rebuild

Only after the exact master push CI, the `prepare` run, device checks and actual manual confirmations pass, dispatch `Stable ARM64 module release` on `master` with `operation=publish`, the exact preparation run ID, the combined `device_acceptance` JSON and `confirmation=PUBLISH VERIFIED CANDIDATE`. The publisher reads these values from the dispatch event rather than evaluating them as shell code.

The publisher checks the original successful preparation workflow/run/artifact, the latest successful exact-head required package CI, the unchanged source/tree, all candidate file hashes and full ZIP verifier, the two distinct boot observations and manual scope. It refuses existing release tags or drafts and invalid/non-monotonic stable metadata; a failed network request cannot mean first release. It creates a draft against the exact commit, downloads and verifies every uploaded asset, then checks the target once more and makes the draft stable. The final tag and release identity are independently read back. A failed/interrupted draft or uncertain publication is retained, not overwritten or blindly recreated. Review its exact asset roster and digest before any separately authorized continuation. No release publication from PR CI or weekly scheduled checks is possible. The stable ZIP is the physically reviewed candidate; the standard `update.json` manager feed points to it.

The public release includes a compact qualification record (source, artifact, hosted IDs and operator-attested scope). It does not publish raw device observations or boot logs. No release or physical device acceptance is inferred from local test results.
