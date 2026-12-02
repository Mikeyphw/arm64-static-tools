#!/system/bin/sh
# Recovery-only Vector config backups. CPython-free; WAL-consistent SQLite .backup.
ast_backup_name() {
  case "$1" in *[!A-Za-z0-9._-]*|'') return 2;; esac
  printf '%s' "$1" | grep -Eq '^vector-[0-9]{8}T[0-9]{6}Z(-[0-9]{2})?$'
}
ast_backup_inventory_safe() {
  folder=$1
  [ -d "$folder" ] && [ ! -L "$folder" ] || { ast_fail 'Missing/linked Vector configuration'; return 2; }
  ast_chain_safe "$folder" || return 2
  unsafe=$(find "$folder" \( -type l -o \( ! -type f ! -type d \) \) -print -quit) || return 2
  [ -z "$unsafe" ] || { ast_fail "Symlink/special file in configuration: $unsafe"; return 2; }
  # Bound paths to filename characters that POSIX read and checksum parsing can handle safely.
  # shellcheck disable=SC2016 # jq program uses literal jq variables.
  find "$folder" -print0 | "$AST_JQ" -eRs '
    (split("\u0000")|map(select(length>0))) as $p |
    length>0 and all($p[]; test("^[A-Za-z0-9_./-]+$") and (contains("/../")|not))
  ' >/dev/null || { ast_fail 'Unsupported config filename; refusing partial backup'; return 2; }
  total=$(find "$folder" -type f | wc -l) || return 2
  [ "$total" -le 4096 ] || { ast_fail 'Config file count exceeds limit'; return 2; }
  kb=$(du -sk "$folder" | awk '{print $1}') || return 2
  [ "$kb" -le 524288 ] || { ast_fail 'Config exceeds 512 MiB'; return 2; }
}
ast_backup_attrs_match() {
  one=$1; two=$2
  [ -e "$one" ] && [ -e "$two" ] && [ ! -L "$one" ] && [ ! -L "$two" ] || return 2
  src=$(stat -c '%u:%g:%a' "$one" 2>/dev/null) || return 2
  dst=$(stat -c '%u:%g:%a' "$two" 2>/dev/null) || return 2
  [ "$src" = "$dst" ] || { ast_fail "Ownership/mode metadata not preserved: $one"; return 2; }
  if context_one=$(stat -c '%C' "$one" 2>/dev/null) &&
     context_two=$(stat -c '%C' "$two" 2>/dev/null) &&
     [ "$context_one" != '?' ] && [ "$context_one" != '%C' ] &&
     [ -n "$context_one" ]; then
    [ "$context_one" = "$context_two" ] || { ast_fail 'SELinux context changed during copy'; return 2; }
  elif [ "${AST_UNIT_FIXTURE:-0}" != 1 ]; then
    # Android toybox `stat` may omit %C; use an independently labeled ls -Z
    # only if both output records expose a recognized SELinux object context.
    # shellcheck disable=SC2012 # SELinux context from a single validated path, not a filename list.
    label_one=$(ls -Zd "$one" 2>/dev/null | awk '{print $1}') || return 2
    # shellcheck disable=SC2012 # SELinux context from a single validated path.
    label_two=$(ls -Zd "$two" 2>/dev/null | awk '{print $1}') || return 2
    case "$label_one" in u:object_r:*:s[0-9]*) :;; *) ast_fail 'SELinux label unreadable'; return 2;; esac
    [ "$label_one" = "$label_two" ] || { ast_fail 'SELinux label changed during copy'; return 2; }
  fi
}
# Capture portable ownership/mode and independently verified SELinux labels
# for every file and directory, so changing snapshot metadata after creation
# cannot silently alter a later restore. Relative path inventory is bounded by
# ast_backup_inventory_safe (no whitespace/control/traversal names).
ast_backup_label() {
  metadata_label_path=$1
  if [ "${AST_UNIT_FIXTURE:-0}" = 1 ]; then
    printf '%s' fixture-unlabeled
    return 0
  fi
  metadata_label=$(stat -c '%C' "$metadata_label_path" 2>/dev/null) || metadata_label=
  case "$metadata_label" in u:object_r:*:s[0-9]*) printf '%s' "$metadata_label"; return 0;; esac
  # shellcheck disable=SC2012 # SELinux context from a single validated path.
  metadata_label=$(ls -Zd "$metadata_label_path" 2>/dev/null | awk '{print $1}') || return 2
  case "$metadata_label" in u:object_r:*:s[0-9]*) printf '%s' "$metadata_label";; *) return 2;; esac
}
ast_backup_metadata_inventory() {
  metadata_root=$1
  ast_backup_inventory_safe "$metadata_root" || return 2
  metadata_files=$(mktemp "$AST_TMP/.ast-metadata.XXXXXXXX") || return 2
  find "$metadata_root" -print | LC_ALL=C sort > "$metadata_files" || { rm -f "$metadata_files"; return 2; }
  metadata_rc=0
  while IFS= read -r metadata_entry; do
    metadata_name=${metadata_entry#"$metadata_root"}
    [ -n "$metadata_name" ] || metadata_name=/
    metadata_attrs=$(stat -c '%u:%g:%a' "$metadata_entry" 2>/dev/null) || { metadata_rc=2; break; }
    metadata_context=$(ast_backup_label "$metadata_entry") || { metadata_rc=2; break; }
    printf '%s\t%s\t%s\n' "$metadata_name" "$metadata_attrs" "$metadata_context"
  done < "$metadata_files"
  rm -f "$metadata_files"
  return "$metadata_rc"
}
ast_backup_check_metadata() {
  # Do not overwrite caller's `target`, `action`, `package` or `uid`: sourced
  # POSIX shell functions have shared variable scope (no `local` contract).
  metadata_source=$1; metadata_target=$2
  ast_backup_inventory_safe "$metadata_source" || return 2
  ast_backup_inventory_safe "$metadata_target" || return 2
  metadata_paths=$(mktemp "$AST_TMP/.ast-attrs.XXXXXXXX") || return 2
  find "$metadata_source" -print > "$metadata_paths" || { rm -f "$metadata_paths"; return 2; }
  metadata_result=0
  while IFS= read -r metadata_file; do
    metadata_relative=${metadata_file#"$metadata_source"}
    case "$metadata_file" in *-wal|*-shm|*-journal) continue ;; esac
    ast_backup_attrs_match "$metadata_file" "$metadata_target$metadata_relative" || { metadata_result=2; break; }
  done < "$metadata_paths"
  rm -f "$metadata_paths"
  return "$metadata_result"
}
ast_backup_verify() {
  snap=$1
  ast_backup_name "${snap##*/}" || { ast_fail 'Unexpected backup name'; return 2; }
  ast_chain_safe "$snap" || return 2
  [ -d "$snap/config" ] && [ ! -L "$snap" ] || { ast_fail 'Unsafe backup root'; return 2; }
  ast_regular "$snap/manifest.sha256" || return 2
  ast_regular "$snap/metadata.tsv" || return 2
  ast_regular "$snap/metadata.sha256" || return 2
  ast_backup_inventory_safe "$snap/config" || return 2
  # The metadata inventory is checksum-bound AND independently recomputed.
  (cd "$snap" && sha256sum -c metadata.sha256 >/dev/null 2>&1) || { ast_fail 'Metadata manifest checksum mismatch'; return 2; }
  attrs=$(mktemp "$AST_TMP/.ast-verify-attrs.XXXXXXXX") || return 2
  if ! ast_backup_metadata_inventory "$snap/config" > "$attrs" || ! cmp -s "$attrs" "$snap/metadata.tsv"; then
    rm -f "$attrs"
    ast_fail 'Backup ownership, mode, or SELinux label drift'; return 2
  fi
  rm -f "$attrs"
  # Check manifest grammar before invoking sha256sum -c; reject traversal and omissions.
  if grep -Ev '^[[:xdigit:]]{64}  \./[A-Za-z0-9_./-]+$' "$snap/manifest.sha256" | grep -q .; then
    ast_fail 'Unsafe backup checksum manifest'; return 2
  fi
  generated=$(mktemp "$AST_TMP/.ast-inventory.XXXXXXXX") || return 2
  declared=$(mktemp "$AST_TMP/.ast-declared.XXXXXXXX") || { rm -f "$generated"; return 2; }
  ( cd "$snap/config" && find . -type f | LC_ALL=C sort ) > "$generated" || { rm -f "$generated" "$declared"; return 2; }
  sed 's/^..................................................................//' "$snap/manifest.sha256" | LC_ALL=C sort > "$declared"
  if ! cmp -s "$generated" "$declared" || ! ( cd "$snap/config" && sha256sum -c "$snap/manifest.sha256" >/dev/null 2>&1 ); then
    rm -f "$generated" "$declared"
    ast_fail 'Backup manifest mismatched or file modified'; return 2
  fi
  rm -f "$generated" "$declared"
  ast_info 'AST_BACKUP_VERIFIED'
}
ast_backup_create() {
  prune=${1:-1}
  ast_tools || return 2
  ast_root_recovery || return 2
  ast_private_dir "$AST_CONFIG" || return 2
  ast_backup_inventory_safe "$AST_CONFIG" || return 2
  [ -d "$AST_TMP" ] && [ ! -L "$AST_TMP" ] || { ast_fail 'Unsafe temp state'; return 2; }
  if [ ! -e "$AST_BACKUPS" ]; then
    ast_chain_safe "${AST_BACKUPS%/*}" || return 2
    (umask 077; mkdir -p "$AST_BACKUPS") || return 2
  fi
  ast_private_dir "$AST_BACKUPS" || return 2
  stage=$(mktemp -d "$AST_BACKUPS/.ast-creating.XXXXXXXX") || return 2
  (umask 077; mkdir "$stage/config") || { rmdir "$stage"; return 2; }
  if ! cp -a "$AST_CONFIG/." "$stage/config/"; then
    rm -rf "$stage"; ast_fail 'Metadata-preserving copy failed'; return 2
  fi
  # Remove copied SQLite sidecars BEFORE opening destination for .backup;
  # copied WAL may be stale or inconsistent relative to the copied main DB.
  find "$stage/config" -type f \( -name '*-wal' -o -name '*-shm' -o -name '*-journal' \) -delete || {
    rm -rf "$stage"; ast_fail 'Cannot discard copied SQLite sidecars'; return 2;
  }
  # SQLite files are NOT backed up by file copy: .backup includes committed WAL.
  sourcefiles=$(mktemp "$AST_TMP/.ast-dbfiles.XXXXXXXX") || { rm -rf "$stage"; return 2; }
  find "$AST_CONFIG" -type f > "$sourcefiles"
  result=0
  while IFS= read -r src; do
    case "$src" in *-wal|*-shm|*-journal) continue ;; esac
    hdr=$(dd if="$src" bs=16 count=1 2>/dev/null || :)
    case "$src" in *.db|*.sqlite|*.sqlite3) sqlite=1;; *) sqlite=0;; esac
    [ "$hdr" = 'SQLite format 3' ] && sqlite=1
    if [ "$sqlite" = 1 ]; then
      dst=$stage/config/${src#"$AST_CONFIG"/}
      case "$dst" in *\'*) result=2; break;; esac
      # Copy existed before .backup: SQLite updates content while metadata remains.
      if ! "$AST_SQLITE" -readonly "$src" ".backup '$dst'" >/dev/null 2>&1 ||
         [ "$("$AST_SQLITE" -readonly "$dst" 'PRAGMA quick_check;' 2>/dev/null)" != ok ]; then
        result=2; break
      fi
    fi
  done < "$sourcefiles"
  rm -f "$sourcefiles"
  if [ "$result" != 0 ]; then rm -rf "$stage"; ast_fail 'WAL-consistent SQLite backup failed'; return 2; fi
  # Do not distribute WAL or shared memory; .backup already included WAL pages.
  find "$stage/config" -type f \( -name '*-wal' -o -name '*-shm' -o -name '*-journal' \) -delete
  ast_backup_check_metadata "$AST_CONFIG" "$stage/config" || {
    rm -rf "$stage"; ast_fail 'Backup metadata parity failed'; return 2;
  }
  if ! ( cd "$stage/config" && find . -type f | LC_ALL=C sort | while IFS= read -r path; do sha256sum "$path" || exit 2; done ) > "$stage/manifest.sha256"; then rm -rf "$stage"; return 2; fi
  if ! ast_backup_metadata_inventory "$stage/config" > "$stage/metadata.tsv"; then
    rm -rf "$stage"; ast_fail 'Cannot attest backup ownership/SELinux metadata'; return 2;
  fi
  (cd "$stage" && sha256sum metadata.tsv > metadata.sha256) || { rm -rf "$stage"; return 2; }
  chmod 600 "$stage/manifest.sha256" "$stage/metadata.tsv" "$stage/metadata.sha256"
  # Temporary stage has a nonce but final name is a bounded timestamp.
  stamp=$(date -u '+vector-%Y%m%dT%H%M%SZ') || { rm -rf "$stage"; return 2; }
  final=$AST_BACKUPS/$stamp; n=0
  while [ -e "$final" ] && [ "$n" -lt 99 ]; do
    n=$((n+1)); final=$(printf '%s/%s-%02d' "$AST_BACKUPS" "$stamp" "$n")
  done
  [ ! -e "$final" ] || { rm -rf "$stage"; return 2; }
  # Verify the stage as a named snapshot, not a loose directory.
  mv "$stage" "$final" || { rm -rf "$stage"; return 2; }
  if ! ast_backup_verify "$final"; then
    ast_fail 'New backup verification failed; inspect retained snapshot'; return 2
  fi
  AST_LAST_BACKUP=$final
  export AST_LAST_BACKUP
  if [ "$prune" = 1 ]; then ast_backup_prune || ast_err 'Snapshot verified, retention cleanup deferred'; fi
  ast_info "Created verified Vector backup: $final"
}
ast_backup_prune() {
  [ -d "$AST_BACKUPS" ] || return 0
  ast_private_dir "$AST_BACKUPS" || return 2
  list=$(mktemp "$AST_TMP/.ast-backups.XXXXXXXX") || return 2
  find "$AST_BACKUPS" -mindepth 1 -maxdepth 1 -type d -name 'vector-*' | LC_ALL=C sort -r > "$list"
  keep=0
  prune_result=0
  while IFS= read -r candidate; do
    ast_backup_name "${candidate##*/}" || continue
    keep=$((keep+1))
    if [ "$keep" -gt 5 ]; then
      ast_backup_verify "$candidate" >/dev/null || { prune_result=2; break; }
      rm -rf -- "$candidate" || { prune_result=2; break; }
    fi
  done < "$list"
  rm -f "$list" || return 2
  return "$prune_result"
}
ast_backup_list() {
  [ -d "$AST_BACKUPS" ] || { ast_info 'No snapshots'; return 0; }
  ast_private_dir "$AST_BACKUPS" || return 2
  list=$(mktemp "$AST_TMP/.ast-backup-list.XXXXXXXX") || return 2
  find "$AST_BACKUPS" -mindepth 1 -maxdepth 1 -type d -name 'vector-*' | LC_ALL=C sort -r > "$list" || { rm -f "$list"; return 2; }
  while IFS= read -r snapshot; do
    name=${snapshot##*/}
    if ast_backup_verify "$snapshot" >/dev/null 2>&1; then
      printf '%s\tVERIFIED\n' "$name"
    else
      printf '%s\tINVALID\n' "$name"
    fi
  done < "$list"
  rm -f "$list"
}
ast_backup_restore() {
  name=${1:-}
  ast_backup_name "$name" || { ast_fail 'Invalid backup identity'; return 2; }
  ast_tools || return 2
  ast_root_recovery || return 2
  snap=$AST_BACKUPS/$name
  ast_backup_verify "$snap" || return 2
  ast_private_dir "$AST_CONFIG" || return 2
  ast_backup_inventory_safe "$AST_CONFIG" || return 2
  ast_confirm "RESTORE $name" || return 2
  parent=${AST_CONFIG%/*}
  ast_chain_safe "$parent" || return 2
  stage=$(mktemp -d "$parent/.ast-restore.XXXXXXXX") || return 2
  rollback=$parent/config.ast-rollback-$(date -u +%Y%m%dT%H%M%SZ)
  [ ! -e "$rollback" ] && [ ! -L "$rollback" ] || { rmdir "$stage"; ast_fail 'Rollback name occupied'; return 2; }
  if ! cp -a "$snap/config/." "$stage/" || ! ast_backup_check_metadata "$snap/config" "$stage"; then
    rm -rf "$stage"; ast_fail 'Cannot restore full snapshot metadata'; return 2
  fi
  # Validate contents independently before touching the live configuration.
  if ! (cd "$stage" && sha256sum -c "$snap/manifest.sha256" >/dev/null 2>&1); then
    rm -rf "$stage"; ast_fail 'Staged restore checksum mismatch'; return 2
  fi
  metadata_stage=$(mktemp "$AST_TMP/.ast-restore-attrs.XXXXXXXX") || { rm -rf "$stage"; return 2; }
  if ! ast_backup_metadata_inventory "$stage" > "$metadata_stage" || ! cmp -s "$metadata_stage" "$snap/metadata.tsv"; then
    rm -f "$metadata_stage"; rm -rf "$stage"
    ast_fail 'Staged restore metadata mismatch'; return 2
  fi
  rm -f "$metadata_stage"
  if ! mv "$AST_CONFIG" "$rollback"; then rm -rf "$stage"; return 2; fi
  if ! mv "$stage" "$AST_CONFIG"; then
    mv "$rollback" "$AST_CONFIG" || ast_err "URGENT: manual rollback required from $rollback"
    rm -rf "$stage"; return 2
  fi
  ast_info "Restore committed; original config kept at: $rollback"
}
