#!/system/bin/sh
# Offline, read-only acquisition from recovery. Only the private report is written.
# Current boot ID belongs to recovery; never apply it to historical sources.
AST_BOOTDIAG_SCHEMA=ast.recovery.boot-diagnostics.v1
AST_BOOTDIAG_LIMIT=1048576
AST_BOOTDIAG_MAX_SOURCES=32

ast_diag_home() {
  ast_root_recovery || return 2
  if [ "${AST_UNIT_FIXTURE:-0}" = 1 ]; then
    AST_DIAG_PREFIX=$AST_TEST_HOME/device
    AST_DIAG_HOME=$AST_TEST_HOME/diagnostics
  else
    AST_DIAG_PREFIX=
    AST_DIAG_HOME=$AST_STATE/diagnostics
  fi
  [ -x "$AST_JQ" ] && [ -f "$AST_JQ" ] && [ ! -L "$AST_JQ" ] || {
    ast_fail 'Boot diagnostics requires the locked jq executable'; return 2;
  }
  ast_chain_safe "${AST_DIAG_HOME%/*}" || return 2
  [ ! -L "$AST_DIAG_HOME" ] || { ast_fail 'Unsafe diagnostic directory'; return 2; }
  if [ ! -e "$AST_DIAG_HOME" ]; then
    (umask 077; mkdir -m 700 "$AST_DIAG_HOME" && chmod u=rwx,go=,g-s "$AST_DIAG_HOME") || return 2
  fi
  ast_chain_safe "$AST_DIAG_HOME" || return 2
  [ -d "$AST_DIAG_HOME" ] && [ "$(stat -c %a "$AST_DIAG_HOME")" = 700 ] &&
    [ "$(stat -c %u "$AST_DIAG_HOME")" = "$(id -u)" ] || {
      ast_fail 'Diagnostic directory must be owned by the caller, mode 0700'; return 2;
    }
}

# JSONL is an internal staging journal, not a final report. File names are generated,
# never copied from kernel/Android metadata. No source contents reach stdout.
ast_diag_row() {
  # shellcheck disable=SC2016 # jq variables intentionally use literal $ names.
  "$AST_JQ" -cn --arg source "$1" --arg epoch "$2" --arg status "$3" \
    --arg file "$4" --arg digest "$5" --argjson bytes "$6" --arg mtime "$7" \
    --arg method "$8" '{source:$source,epoch_class:$epoch,status:$status,
       file:(if $file=="" then null else $file end),
       sha256:(if $digest=="" then null else $digest end),bytes:$bytes,
       source_mtime_epoch:(if $mtime=="" then null else $mtime end),method:$method,
       historical_boot_id:null}' >> "$AST_DIAG_STAGE/records.jsonl"
}

ast_diag_capture() (
  source=$1; epoch=$2; method=$3; seq=$4
  src=$AST_DIAG_PREFIX$source
  dst=$(printf 'source-%02d.log' "$seq")
  out=$AST_DIAG_STAGE/$dst
  if ! ast_chain_safe "$src" 2>/dev/null; then
    ast_diag_row "$source" "$epoch" REFUSED_UNSAFE '' '' 0 '' "$method"; exit $?
  fi
  if [ ! -e "$src" ]; then
    ast_diag_row "$source" "$epoch" UNAVAILABLE '' '' 0 '' "$method"; exit $?
  fi
  if ! ast_regular "$src" 2>/dev/null; then
    ast_diag_row "$source" "$epoch" REFUSED_UNSAFE '' '' 0 '' "$method"; exit $?
  fi
  if [ ! -r "$src" ]; then
    ast_diag_row "$source" "$epoch" READ_FAILED '' '' 0 '' "$method"; exit $?
  fi
  mtime=$(stat -c %Y "$src" 2>/dev/null) || mtime=
  case "$mtime" in ''|*[!0-9]*) mtime=;; esac
  original_size=$(stat -c %s "$src" 2>/dev/null) || original_size=0
  case "$original_size" in ''|*[!0-9]*) original_size=0;; esac
  rc=0
  # Virtual kernel sources report unreliable sizes: read an explicitly bounded
  # prefix. Ordinary retained text logs preserve the most recent bounded tail.
  if [ "$method" = tail ] && [ "$original_size" -gt "$AST_BOOTDIAG_LIMIT" ]; then
    if [ "${AST_UNIT_FIXTURE:-0}" = 1 ]; then
      timeout 8 tail -c "$AST_BOOTDIAG_LIMIT" "$src" > "$out" 2>/dev/null || rc=$?
    else
      "$AST_BIN/busybox" timeout 8 "$AST_BIN/busybox" tail -c "$AST_BOOTDIAG_LIMIT" "$src" > "$out" 2>/dev/null || rc=$?
    fi
  else
    if [ "${AST_UNIT_FIXTURE:-0}" = 1 ]; then
      timeout 8 head -c "$((AST_BOOTDIAG_LIMIT+1))" "$src" > "$out" 2>/dev/null || rc=$?
    else
      "$AST_BIN/busybox" timeout 8 "$AST_BIN/busybox" head -c "$((AST_BOOTDIAG_LIMIT+1))" "$src" > "$out" 2>/dev/null || rc=$?
    fi
  fi
  if [ "$rc" -ne 0 ]; then
    rm -f "$out" || exit 2
    status=READ_FAILED; case "$rc" in 124|137|143) status=TIMEOUT;; esac
    ast_diag_row "$source" "$epoch" "$status" '' '' 0 "$mtime" "$method"; exit $?
  fi
  size=$(stat -c %s "$out") || exit 2
  status=COLLECTED
  if [ "$size" -gt "$AST_BOOTDIAG_LIMIT" ]; then
    head -c "$AST_BOOTDIAG_LIMIT" "$out" > "$out.trim" && mv "$out.trim" "$out" || exit 2
    size=$AST_BOOTDIAG_LIMIT; status=TRUNCATED
  elif [ "$original_size" -gt "$AST_BOOTDIAG_LIMIT" ]; then
    status=TRUNCATED
  fi
  [ "$size" -gt 0 ] || status=EMPTY
  digest=$(sha256sum "$out") || exit 2
  digest=${digest%% *}
  ast_diag_row "$source" "$epoch" "$status" "$dst" "$digest" "$size" "$mtime" "$method"
)

# dmesg is from this recovery kernel ONLY. Never clear the kernel ring buffer.
# Bound runtime and output even on vendor kernels that ignore the buffer hint.
ast_diag_dmesg() (
  seq=$1
  if [ "${AST_UNIT_FIXTURE:-0}" = 1 ]; then
    ast_diag_capture /proc/ast-fixture-dmesg CURRENT_RECOVERY head "$seq"; exit $?
  fi
  dst=$(printf 'source-%02d.log' "$seq"); out=$AST_DIAG_STAGE/$dst
  rc=0
  (ulimit -f 4096 || exit 125
    "$AST_BIN/busybox" timeout 8 "$AST_BIN/busybox" dmesg -s "$AST_BOOTDIAG_LIMIT") > "$out" 2>/dev/null || rc=$?
  if [ "$rc" -ne 0 ]; then
    rm -f "$out" || exit 2
    status=READ_FAILED; case "$rc" in 124|137|143) status=TIMEOUT;; esac
    ast_diag_row 'command:dmesg' CURRENT_RECOVERY "$status" '' '' 0 '' bounded-dmesg; exit $?
  fi
  size=$(stat -c %s "$out") || exit 2
  status=COLLECTED
  if [ "$size" -gt "$AST_BOOTDIAG_LIMIT" ]; then
    head -c "$AST_BOOTDIAG_LIMIT" "$out" > "$out.trim" && mv "$out.trim" "$out" || exit 2
    size=$AST_BOOTDIAG_LIMIT; status=TRUNCATED
  fi
  [ "$size" -gt 0 ] || status=EMPTY
  digest=$(sha256sum "$out") || exit 2
  ast_diag_row 'command:dmesg' CURRENT_RECOVERY "$status" "$dst" "${digest%% *}" "$size" '' bounded-dmesg
)

ast_diag_add() {
  if [ "$AST_DIAG_COUNT" -ge "$AST_BOOTDIAG_MAX_SOURCES" ]; then
    AST_DIAG_OMITTED=$((AST_DIAG_OMITTED+1)); return 0
  fi
  AST_DIAG_COUNT=$((AST_DIAG_COUNT+1))
  ast_diag_capture "$1" "$2" "$3" "$AST_DIAG_COUNT"
}

# The fixed directory + glob family is an allowlist. Missing source families are
# recorded explicitly. Do not traverse arbitrary trees or follow symlink parents.
ast_diag_family() {
  family=$1; family_epoch=$2; family_method=$3; shift 3
  if ! ast_chain_safe "$AST_DIAG_PREFIX$family" 2>/dev/null; then
    ast_diag_row "$family" "$family_epoch" REFUSED_UNSAFE '' '' 0 '' "$family_method"; return $?
  fi
  family_seen=0
  for candidate in "$@"; do
    [ -e "$candidate" ] || [ -L "$candidate" ] || continue
    family_seen=1
    case "$candidate" in *.gz|*.xz|*.zst|*.zip|*.lz4) AST_DIAG_OMITTED=$((AST_DIAG_OMITTED+1)); continue;; esac
    ast_diag_add "${candidate#"$AST_DIAG_PREFIX"}" "$family_epoch" "$family_method" || return 2
  done
  if [ "$family_seen" = 0 ]; then
    ast_diag_row "$family" "$family_epoch" UNAVAILABLE '' '' 0 '' "$family_method"
  fi
}

ast_diag_collect() (
  umask 077
  extra=0
  case "$#" in 0) :;; 1) [ "$1" = --android-logs ] || { ast_fail 'Usage: ast bootdiag collect [--android-logs]'; exit 2; }; extra=1;; *) exit 2;; esac
  ast_diag_home || exit 2
  AST_DIAG_STAGE=$(mktemp -d "$AST_DIAG_HOME/.stage.XXXXXXXX") || exit 2
  trap 'rm -rf "$AST_DIAG_STAGE"' EXIT
  trap 'exit 130' INT; trap 'exit 143' TERM; trap 'exit 129' HUP
  : > "$AST_DIAG_STAGE/records.jsonl" || exit 2
  stamp=$(date -u +%Y%m%dT%H%M%SZ) || exit 2
  current_boot=
  boot_path=$AST_DIAG_PREFIX/proc/sys/kernel/random/boot_id
  if ast_chain_safe "$boot_path" 2>/dev/null && ast_regular "$boot_path" 2>/dev/null; then
    current_boot=$(head -c 64 "$boot_path" 2>/dev/null) || current_boot=
    printf '%s\n' "$current_boot" | grep -Eq '^[a-f0-9]{8}-[a-f0-9]{4}-[a-f0-9]{4}-[a-f0-9]{4}-[a-f0-9]{12}$' || current_boot=
  fi
  AST_DIAG_COUNT=1; AST_DIAG_OMITTED=0
  ast_diag_dmesg 1 || exit 2
  ast_diag_add /proc/last_kmsg PREVIOUS_KERNEL_UNATTRIBUTED head || exit 2
  ast_diag_add /tmp/recovery.log CURRENT_RECOVERY tail || exit 2
  ast_diag_add /cache/recovery/last_log RETAINED_RECOVERY_UNATTRIBUTED tail || exit 2
  ast_diag_add /cache/recovery/last_kmsg PREVIOUS_KERNEL_UNATTRIBUTED head || exit 2
  ast_diag_add /data/misc/recovery/last_log RETAINED_RECOVERY_UNATTRIBUTED tail || exit 2
  ast_diag_family /sys/fs/pstore PREVIOUS_KERNEL_UNATTRIBUTED head \
    "$AST_DIAG_PREFIX"/sys/fs/pstore/dmesg-* "$AST_DIAG_PREFIX"/sys/fs/pstore/console-* \
    "$AST_DIAG_PREFIX"/sys/fs/pstore/pmsg-* "$AST_DIAG_PREFIX"/sys/fs/pstore/ftrace-* || exit 2
  ast_diag_family /data/adb/lspd/log RETAINED_ANDROID_UNATTRIBUTED tail \
    "$AST_DIAG_PREFIX"/data/adb/lspd/log/*.log || exit 2
  ast_diag_family /data/adb/lspd/log.old RETAINED_ANDROID_UNATTRIBUTED tail \
    "$AST_DIAG_PREFIX"/data/adb/lspd/log.old/*.log || exit 2
  if [ "$extra" = 1 ]; then
    ast_diag_family /data/misc/logd RETAINED_ANDROID_UNATTRIBUTED tail \
      "$AST_DIAG_PREFIX"/data/misc/logd/logcat* || exit 2
    # Only uncompressed relevant boot/watchdog logs; never decompress a large
    # DropBox archive in recovery. Their absence is recorded, not guessed.
    ast_diag_family /data/system/dropbox RETAINED_ANDROID_UNATTRIBUTED tail \
      "$AST_DIAG_PREFIX"/data/system/dropbox/SYSTEM_BOOT@*.txt \
      "$AST_DIAG_PREFIX"/data/system/dropbox/SYSTEM_LAST_KMSG@*.txt \
      "$AST_DIAG_PREFIX"/data/system/dropbox/SYSTEM_SERVER_WATCHDOG@*.txt \
      "$AST_DIAG_PREFIX"/data/system/dropbox/system_server_crash@*.txt || exit 2
  fi
  # shellcheck disable=SC2016 # jq evaluates its own variables.
  "$AST_JQ" -s --arg schema "$AST_BOOTDIAG_SCHEMA" --arg at "$stamp" --arg id "$current_boot" \
    --argjson extra "$extra" --argjson omitted "$AST_DIAG_OMITTED" --argjson limit "$AST_BOOTDIAG_LIMIT" \
    '{schema:$schema,collection_utc:$at,mode:"recovery",current_recovery_boot_id:(if $id=="" then null else $id end),
      historical_boot_identity:"UNATTRIBUTED",clock_note:"Recovery wall clock and file mtimes may be inaccurate; neither identifies a previous Android boot",
      raw_private_logs:true,android_logs_requested:($extra==1),source_limit_bytes:$limit,omitted_by_limit:$omitted,
      previous_kernel_evidence: (any(.[]; .epoch_class=="PREVIOUS_KERNEL_UNATTRIBUTED" and .bytes>0)),
      retained_android_evidence: (any(.[]; .epoch_class=="RETAINED_ANDROID_UNATTRIBUTED" and .bytes>0)),
      complete_source_coverage: ($omitted==0 and all(.[]; .status=="COLLECTED" or .status=="EMPTY")),
      sources:.}' "$AST_DIAG_STAGE/records.jsonl" > "$AST_DIAG_STAGE/manifest.json" || exit 2
  rm -f "$AST_DIAG_STAGE/records.jsonl" || exit 2
  # Publish by same-filesystem rename only after manifest + contents verify.
  ast_diag_verify_dir "$AST_DIAG_STAGE" || exit 2
  nonce=${AST_DIAG_STAGE##*.}
  report=$AST_DIAG_HOME/bootdiag-$stamp-$nonce
  [ ! -e "$report" ] && [ ! -L "$report" ] || exit 2
  mv "$AST_DIAG_STAGE" "$report" || exit 2
  trap - EXIT
  printf 'Private boot diagnostic report: %s\n' "$report"
  printf 'Logs can contain personal information. No upload or historical boot attribution was performed.\n'
  "$AST_JQ" -c '{previous_kernel_evidence,retained_android_evidence,complete_source_coverage,omitted_by_limit}' "$report/manifest.json"
)

ast_diag_verify_dir() (
  report=$1
  ast_chain_safe "$report" && [ -d "$report" ] && [ "$(stat -c %a "$report")" = 700 ] &&
    [ "$(stat -c %u "$report")" = "$(id -u)" ] || { ast_fail 'Unsafe report directory'; exit 2; }
  manifest=$report/manifest.json
  ast_regular "$manifest" && [ "$(stat -c %a "$manifest")" = 600 ] && [ "$(stat -c %u "$manifest")" = "$(id -u)" ] || exit 2
  [ "$(stat -c %s "$manifest")" -le 131072 ] || exit 2
  # shellcheck disable=SC2016 # jq evaluates its own variables.
  "$AST_JQ" -e --arg schema "$AST_BOOTDIAG_SCHEMA" --argjson limit "$AST_BOOTDIAG_LIMIT" '
    .schema==$schema and .mode=="recovery" and .historical_boot_identity=="UNATTRIBUTED" and
    .raw_private_logs==true and .source_limit_bytes==$limit and (.sources|type)=="array" and
    (.collection_utc|type)=="string" and (.collection_utc|test("^[0-9]{8}T[0-9]{6}Z$")) and
    (.current_recovery_boot_id==null or ((.current_recovery_boot_id|type)=="string" and
       (.current_recovery_boot_id|test("^[a-f0-9]{8}-[a-f0-9]{4}-[a-f0-9]{4}-[a-f0-9]{4}-[a-f0-9]{12}$")))) and
    (.android_logs_requested|type)=="boolean" and (.omitted_by_limit|type)=="number" and .omitted_by_limit>=0 and
    (.omitted_by_limit|floor)==.omitted_by_limit and
    .previous_kernel_evidence==any(.sources[]; .epoch_class=="PREVIOUS_KERNEL_UNATTRIBUTED" and .bytes>0) and
    .retained_android_evidence==any(.sources[]; .epoch_class=="RETAINED_ANDROID_UNATTRIBUTED" and .bytes>0) and
    .complete_source_coverage==(.omitted_by_limit==0 and all(.sources[]; .status=="COLLECTED" or .status=="EMPTY")) and
    (.sources|length)<=48 and
    all(.sources[]; (.source|type)=="string" and .historical_boot_id==null and
      (.epoch_class=="CURRENT_RECOVERY" or .epoch_class=="PREVIOUS_KERNEL_UNATTRIBUTED" or
       .epoch_class=="RETAINED_RECOVERY_UNATTRIBUTED" or .epoch_class=="RETAINED_ANDROID_UNATTRIBUTED") and
      (if .source=="command:dmesg" or .source=="/proc/ast-fixture-dmesg" or .source=="/tmp/recovery.log"
       then .epoch_class=="CURRENT_RECOVERY"
       elif .source=="/proc/last_kmsg" or .source=="/cache/recovery/last_kmsg" or (.source|startswith("/sys/fs/pstore"))
       then .epoch_class=="PREVIOUS_KERNEL_UNATTRIBUTED"
       elif .source=="/cache/recovery/last_log" or .source=="/data/misc/recovery/last_log"
       then .epoch_class=="RETAINED_RECOVERY_UNATTRIBUTED"
       elif (.source|test("^/data/(adb/lspd/log(\\.old)?(/|$)|misc/logd(/|$)|system/dropbox(/|$))"))
       then .epoch_class=="RETAINED_ANDROID_UNATTRIBUTED" else false end) and
      (.bytes|type)=="number" and .bytes>=0 and .bytes<=$limit and (.bytes|floor)==.bytes and
      (if .file==null then .sha256==null and .bytes==0 and
         (.status=="UNAVAILABLE" or .status=="REFUSED_UNSAFE" or .status=="READ_FAILED" or .status=="TIMEOUT")
       else (.file|type)=="string" and (.file|test("^source-[0-9]{2}\\.log$")) and
         (.sha256|type)=="string" and (.sha256|test("^[a-f0-9]{64}$")) and
         (if .status=="EMPTY" then .bytes==0 elif .status=="TRUNCATED" then .bytes==$limit
          else .status=="COLLECTED" and .bytes>0 end) end)) and
    ([.sources[]|select(.file!=null)|.file]|length)==([.sources[]|select(.file!=null)|.file]|unique|length)' "$manifest" >/dev/null || {
      ast_fail 'Invalid diagnostic manifest'; exit 2;
    }
  expected=$("$AST_JQ" -r '.sources[]|select(.file!=null)|[.file,.sha256,(.bytes|tostring)]|@tsv' "$manifest") || exit 2
  # Verify every named raw file and refuse unlisted extra files (including links).
  tab=$(printf '\t')
  if [ -n "$expected" ]; then
    printf '%s\n' "$expected" | while IFS="$tab" read -r name digest size; do
      f=$report/$name
      ast_regular "$f" && [ "$(stat -c %a "$f")" = 600 ] && [ "$(stat -c %u "$f")" = "$(id -u)" ] || exit 2
      [ "$(stat -c %s "$f")" = "$size" ] || exit 2
      got=$(sha256sum "$f") || exit 2
      [ "${got%% *}" = "$digest" ] || exit 2
    done || { ast_fail 'Diagnostic source integrity mismatch'; exit 2; }
  fi
  for f in "$report"/* "$report"/.[!.]* "$report"/..?*; do
    [ -e "$f" ] || [ -L "$f" ] || continue
    [ "${f##*/}" = manifest.json ] && continue
    # shellcheck disable=SC2016 # jq evaluates its own variables.
    "$AST_JQ" -e --arg file "${f##*/}" 'any(.sources[]; .file==$file)' "$manifest" >/dev/null || { ast_fail 'Unexpected diagnostic report member'; exit 2; }
  done
)

ast_diag_report() {
  ast_diag_home || return 2
  case "$1" in bootdiag-*) :;; *) ast_fail 'Specify a report ID from ast bootdiag list'; return 2;; esac
  case "$1" in *[!a-zA-Z0-9_-]*) ast_fail 'Invalid report ID'; return 2;; esac
  AST_DIAG_REPORT=$AST_DIAG_HOME/$1
  ast_diag_verify_dir "$AST_DIAG_REPORT"
}

ast_diag_list() {
  ast_diag_home || return 2
  for report in "$AST_DIAG_HOME"/bootdiag-*; do
    [ -e "$report" ] || [ -L "$report" ] || continue
    if ast_diag_verify_dir "$report" 2>/dev/null; then
      printf '%s\tVERIFIED\n' "${report##*/}"
    else printf '%s\tINVALID\n' "${report##*/}"; fi
  done
}

ast_diag_command() {
  case "${1:-help}" in
    collect) shift; ast_diag_collect "$@";;
    list) [ "$#" -eq 1 ] || return 2; ast_diag_list;;
    verify) [ "$#" -eq 2 ] || return 2; ast_diag_report "$2" && printf 'AST_BOOTDIAG_VERIFIED %s\n' "$2";;
    summary) [ "$#" -eq 2 ] || return 2; ast_diag_report "$2" && cat "$AST_DIAG_REPORT/manifest.json";;
    help) [ "$#" -le 1 ] || return 2; printf 'ast bootdiag collect [--android-logs]\nast bootdiag list\nast bootdiag verify REPORT_ID\nast bootdiag summary REPORT_ID\nRecovery only. Raw files are private; previous boot identity is never inferred.\n';;
    *) ast_fail 'Unsupported boot diagnostics command'; return 2;;
  esac
}

ast_diag_menu() {
  [ -t 0 ] && [ -t 1 ] || { ast_fail 'Interactive terminal required'; return 2; }
  while :; do
    printf '\nDiagnostics\n1) Recovery environment doctor\n2) Collect private boot evidence\n3) Collect including retained Android logs\n4) List and verify reports\n5) Show report manifest\n0) Back\nSelect > '
    IFS= read -r selection || return
    case "$selection" in
      1) ast_doctor_shell;;
      2) ast_diag_collect;;
      3) printf 'Retained Android logs may contain personal data. Stored privately, never uploaded.\n'; ast_confirm 'COLLECT ANDROID LOGS' && ast_diag_collect --android-logs;;
      4) ast_diag_list;;
      5) ast_diag_list; printf 'Report ID > '; IFS= read -r report_id || continue; ast_diag_command summary "$report_id";;
      0) return 0;; *) ast_info 'Invalid selection';;
    esac
  done
}
