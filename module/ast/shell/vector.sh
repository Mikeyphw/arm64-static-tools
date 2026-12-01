#!/system/bin/sh
# Reviewed Vector DB_VERSION=5 offline SQLite operations, no Python runtime.
AST_VECTOR_DB=${AST_CONFIG}/modules_config.db
ast_sql_ro() { "$AST_SQLITE" -readonly -json "$AST_VECTOR_DB" "$1"; }
ast_sql_value() { "$AST_SQLITE" -readonly "$AST_VECTOR_DB" "$1"; }
ast_vector_preflight() {
  ast_tools || return 2
  ast_chain_safe "$AST_CONFIG" || return 2
  ast_private_dir "$AST_CONFIG" || return 2
  ast_chain_safe "$AST_VECTOR_DB" || return 2
  ast_regular "$AST_VECTOR_DB" || return 2
  [ "$(stat -c %s "$AST_VECTOR_DB")" -le 536870912 ] || { ast_fail 'Oversized Vector database'; return 2; }
  for suffix in -wal -shm -journal; do
    file=$AST_VECTOR_DB$suffix
    [ ! -e "$file" ] || ast_regular "$file" || return 2
    [ ! -L "$file" ] || { ast_fail 'SQLite sidecar symlink'; return 2; }
  done
}
ast_vector_qualify() {
  ast_vector_preflight || return 2
  ver=$(ast_sql_value 'PRAGMA user_version;' 2>/dev/null) || { ast_fail 'Unreadable Vector database'; return 2; }
  [ "$ver" = 5 ] || { ast_fail "Vector schema $ver is read-only (only v5 qualified)"; return 2; }
  tables=$(ast_sql_ro "SELECT name,type FROM sqlite_master WHERE name NOT LIKE 'sqlite_%' ORDER BY name" 2>/dev/null) || return 2
  printf '%s\n' "$tables" | "$AST_JQ" -e '
    (map(select(.type == "table") | .name) | sort) == ["auto_include","configs","modules","scope"] or
    (map(select(.type == "table") | .name) | sort) == ["android_metadata","auto_include","configs","modules","scope"]
  ' >/dev/null || { ast_fail 'Unexpected Vector table inventory'; return 2; }
  printf '%s\n' "$tables" | "$AST_JQ" -e 'all(.[]; .type == "table")' >/dev/null || {
    ast_fail 'Vector triggers/views not permitted'; return 2;
  }
  # Exact columns, types, NOT NULL and primary key. SQLite emits JSON records.
  for entry in 'modules|mid,module_pkg_name,apk_path,enabled,auto_include|INTEGER,TEXT,TEXT,BOOLEAN,BOOLEAN|1,0,0,0,0|0,1,1,0,0' \
               'scope|mid,app_pkg_name,user_id|INTEGER,TEXT,INTEGER|1,2,3|0,1,1' \
               'auto_include|mid,user_id|INTEGER,INTEGER|1,2|1,1' \
               'configs|module_pkg_name,user_id,group,key,data|TEXT,INTEGER,TEXT,TEXT,BLOB|1,2,3,4,0|1,1,1,1,1'; do
    table=${entry%%|*}; spec=${entry#*|}; names=${spec%%|*}; spec=${spec#*|}
    types=${spec%%|*}; spec=${spec#*|}; pks=${spec%%|*}; notnull=${spec#*|}
    cols=$(ast_sql_ro "PRAGMA table_info(\"$table\");") || return 2
    # shellcheck disable=SC2016 # jq variables are literal.
    printf '%s\n' "$cols" | "$AST_JQ" -e --arg n "$names" --arg t "$types" --arg p "$pks" --arg nn "$notnull" '
      (map(.name)|join(",")) == $n and
      (map(.type|ascii_upcase)|join(",")) == $t and
      (map(.pk|tostring)|join(",")) == $p and
      ([.[]|.notnull|tostring]|join(",")) == $nn
    ' >/dev/null || { ast_fail "Vector schema mismatch: $table"; return 2; }
  done
  ddl=$(ast_sql_ro "SELECT sql FROM sqlite_master WHERE type='table' AND name='modules'" ) || return 2
  printf '%s\n' "$ddl" | "$AST_JQ" -e '
    length==1 and
    (.[0].sql|ascii_downcase|gsub("\\s";"")|
      contains("check(enabledin(0,1))") and contains("check(auto_includein(0,1))"))
  ' >/dev/null || { ast_fail 'Vector Boolean constraints missing'; return 2; }
  indexes=$(ast_sql_ro 'PRAGMA index_list("modules");') || return 2
  found=0
  idxlist=$(printf '%s\n' "$indexes" | "$AST_JQ" -r '.[]|select(.unique==1)|.name') || return 2
  while IFS= read -r idx; do
    [ -n "$idx" ] || continue
    case "$idx" in *[!a-zA-Z0-9_]*) continue;; esac
    cols=$(ast_sql_ro "PRAGMA index_info(\"$idx\");") || return 2
    if printf '%s\n' "$cols" | "$AST_JQ" -e '[.[]|.name] == ["module_pkg_name"]' >/dev/null; then found=1; fi
  done <<EOF
$idxlist
EOF
  [ "$found" = 1 ] || { ast_fail 'Unique module package index missing'; return 2; }
  for entry in 'scope|mid|mid' 'auto_include|mid|mid' 'configs|module_pkg_name|module_pkg_name'; do
    table=${entry%%|*}; item=${entry#*|}; from=${item%%|*}; to=${item#*|}
    fk=$(ast_sql_ro "PRAGMA foreign_key_list(\"$table\");") || return 2
    # shellcheck disable=SC2016 # jq variables are literal.
    printf '%s\n' "$fk" | "$AST_JQ" -e --arg f "$from" --arg t "$to" \
      'any(.[]; .table=="modules" and .from==$f and .to==$t and .on_delete=="CASCADE")' >/dev/null || {
      ast_fail "Vector foreign key mismatch: $table"; return 2;
    }
  done
  violations=$(ast_sql_ro 'PRAGMA foreign_key_check;') || return 2
  [ -z "$violations" ] || [ "$violations" = '[]' ] || { ast_fail 'Vector foreign key violation'; return 2; }
  check=$(ast_sql_value 'PRAGMA quick_check;') || return 2
  [ "$check" = ok ] || { ast_fail 'Vector integrity failure'; return 2; }
  invalid=$(ast_sql_value 'SELECT count(*) FROM modules WHERE enabled IS NULL OR enabled NOT IN (0,1);') || return 2
  [ "$invalid" = 0 ] || { ast_fail 'Invalid Vector enabled state'; return 2; }
  return 0
}
ast_vector_inspect() {
  ast_vector_preflight || return 2
  ver=$(ast_sql_value 'PRAGMA user_version;') || return 2
  printf 'Vector schema version: %s\n' "$ver"
  if ! ast_vector_qualify; then
    ast_info 'Read-only: schema/constraints not qualified for modification'
    # Partial read-only inspection is permitted only if these exact observed
    # columns exist. Never use this weak check to authorize SQLite writes.
    info=$(ast_sql_ro 'PRAGMA table_info("modules");' 2>/dev/null) || return 0
    if printf '%s\n' "$info" | "$AST_JQ" -e       '([.[].name]|index("module_pkg_name")) != null and ([.[].name]|index("enabled")) != null' >/dev/null; then
      rows=$(ast_sql_ro 'SELECT module_pkg_name AS package, enabled FROM modules ORDER BY module_pkg_name LIMIT 2000;' 2>/dev/null) || return 0
      printf '%s\n' "$rows" | "$AST_JQ" -r '.[] | "\(.package)\t" + (if .enabled == 1 then "enabled" else "disabled" end)'
    fi
    return 0
  fi
  ast_info 'Schema: reviewed v5 (write-qualified after recovery and backup gates)'
  rows=$(ast_sql_ro 'SELECT module_pkg_name AS package, enabled FROM modules ORDER BY module_pkg_name LIMIT 2000;') || return 2
  printf '%s\n' "$rows" | "$AST_JQ" -r '.[] | "\(.package)\t" + (if .enabled == 1 then "enabled" else "disabled" end)'
  if [ "${1:-}" = scopes ]; then
    ast_sql_ro 'SELECT m.module_pkg_name AS package,s.app_pkg_name AS target,s.user_id FROM scope s JOIN modules m ON s.mid=m.mid ORDER BY package,s.user_id,s.app_pkg_name LIMIT 5000;' | \
      "$AST_JQ" -r '.[] | "\(.package)\t\(.target)\tuser=\(.user_id)"'
  fi
}
ast_vector_signature() {
  for suffix in '' -wal; do
    file=$AST_VECTOR_DB$suffix
    if [ -f "$file" ]; then
      ast_regular "$file" || return 2
      stat -c '%i:%s:%Y' "$file" || return 2
      sha256sum "$file" | cut -d' ' -f1 || return 2
    else printf 'missing\n'; fi
  done
}
ast_vector_mutate() {
  action=${1:-}; package=${2:-}; target=${3:-}; uid=${4:-0}
  case "$action" in enable|disable|scope-add|scope-remove|scope-set) :;; *) ast_fail 'Unsupported Vector action'; return 2;; esac
  ast_pkg "$package" || { ast_fail 'Invalid Xposed module identifier'; return 2; }
  ast_user "$uid" || { ast_fail 'Invalid Android user ID'; return 2; }
  case "$action" in
    scope-add|scope-remove) ast_target "$target" || { ast_fail 'Invalid target package'; return 2; } ;;
    scope-set)
      [ -n "$target" ] || { ast_fail 'scope-set requires targets or NONE'; return 2; }
      desired_count=0; desired_items=''
      if [ "$target" != NONE ]; then
        for item in $target; do
          ast_target "$item" || { ast_fail 'Invalid scope-set target'; return 2; }
          case " $desired_items " in *" $item "*) ast_fail 'Duplicate scope-set target'; return 2;; esac
          desired_items="$desired_items $item"
          desired_count=$((desired_count+1))
          [ "$desired_count" -le 1000 ] || { ast_fail 'Too many scope targets'; return 2; }
        done
      fi;;
    *) [ -z "$target" ] || { ast_fail 'Unexpected scope target'; return 2; } ;;
  esac
  ast_root_recovery || return 2
  ast_vector_qualify || return 2
  ast_private_dir "$AST_CONFIG" || return 2
  [ "$(id -u)" != 0 ] || { [ "$(stat -c %u "$AST_CONFIG")" = 0 ] && [ "$(stat -c %u "$AST_VECTOR_DB")" = 0 ]; } || {
    ast_fail 'Vector configuration must be owned by root'; return 2;
  }
  mode=$(stat -c %a "$AST_VECTOR_DB") || return 2
  [ $((0$mode & 022)) -eq 0 ] || { ast_fail 'Writable database mode refused'; return 2; }
  exists=$(ast_sql_value "SELECT COUNT(*) FROM modules WHERE module_pkg_name='$package';") || return 2
  [ "$exists" = 1 ] || { ast_fail 'Unregistered Vector module'; return 2; }
  if [ "$action" = enable ] || [ "$action" = disable ]; then
    desired=0; [ "$action" = enable ] && desired=1
    current=$(ast_sql_value "SELECT enabled FROM modules WHERE module_pkg_name='$package';") || return 2
    [ "$current" != "$desired" ] || { ast_fail 'Already in requested state; no snapshot created'; return 2; }
  fi
  if [ "$action" = scope-add ] || [ "$action" = scope-remove ]; then
    current=$(ast_sql_value "SELECT COUNT(*) FROM scope WHERE mid=(SELECT mid FROM modules WHERE module_pkg_name='$package') AND app_pkg_name='$target' AND user_id=$uid;") || return 2
    if [ "$action" = scope-add ]; then [ "$current" = 0 ] || { ast_fail 'Scope already present'; return 2; }
    else [ "$current" = 1 ] || { ast_fail 'Scope not present'; return 2; }; fi
  fi
  if [ "$action" = scope-set ]; then
    old=$(ast_sql_value "SELECT app_pkg_name FROM scope WHERE mid=(SELECT mid FROM modules WHERE module_pkg_name='$package') AND user_id=$uid ORDER BY app_pkg_name;") || return 2
    desired=''
    if [ "$target" != NONE ]; then
      # Identifiers were validated; sort only after validation for deterministic no-op detection.
      desired=$(for item in $target; do printf '%s\n' "$item"; done | LC_ALL=C sort) || return 2
    fi
    [ "$old" != "$desired" ] || { ast_fail 'Scope already equals requested selection'; return 2; }
  fi
  before=$(ast_vector_signature) || return 2
  # The caller MUST supply the full typed phrase in a real TTY.
  phrase='VECTOR WRITE'; [ "$action" = scope-set ] && phrase='SCOPE SET'
  ast_info "Review: $action $package ${target:+target=$target} user=$uid"
  ast_confirm "$phrase" || return 2
  ast_backup_create 0 || { ast_fail 'Verified pre-write snapshot failed; no database mutation'; return 2; }
  backup=$AST_LAST_BACKUP
  after=$(ast_vector_signature) || return 2
  [ "$after" = "$before" ] || { ast_fail 'Vector source changed during backup'; return 2; }
  ast_vector_qualify || return 2
  # Bind the verified v5 schema to the eventual IMMEDIATE transaction.
  # SQLite increments schema_version on DDL; recheck under the write lock.
  schema_cookie=$(ast_sql_value 'PRAGMA schema_version;') || return 2
  case "$schema_cookie" in ''|*[!0-9]*) ast_fail 'Invalid SQLite schema cookie'; return 2;; esac
  [ -d "$AST_TMP" ] && [ ! -L "$AST_TMP" ] || return 2
  query=$(mktemp "$AST_TMP/.ast-vector-sql.XXXXXXXX") || return 2
  chmod 600 "$query" || { rm -f "$query"; return 2; }
  {
    printf '%s\n' '.bail on' 'PRAGMA foreign_keys=ON;' 'PRAGMA busy_timeout=2000;' 'BEGIN IMMEDIATE;'
    # This guard is evaluated within the write transaction, after BEGIN IMMEDIATE.
    printf '%s\n' "SELECT CASE WHEN
      (SELECT user_version FROM pragma_user_version)=5
      AND (SELECT schema_version FROM pragma_schema_version)=$schema_cookie
      AND (SELECT COUNT(*) FROM sqlite_master WHERE name NOT LIKE 'sqlite_%' AND type IN ('trigger','view'))=0
      AND (SELECT COUNT(*) FROM sqlite_master WHERE name NOT LIKE 'sqlite_%' AND type='table' AND name NOT IN ('modules','scope','auto_include','configs','android_metadata'))=0
      AND (SELECT COUNT(*) FROM modules WHERE module_pkg_name='$package')=1
      AND (SELECT COUNT(*) FROM pragma_foreign_key_check)=0
      THEN 1 ELSE json('AST_V5_RECHECK_FAILED') END;"
    case "$action" in
      enable|disable)
        printf '%s\n' "UPDATE modules SET enabled=$desired WHERE module_pkg_name='$package' AND enabled != $desired;"
        printf '%s\n' "SELECT CASE WHEN changes()=1 THEN 1 ELSE json('AST_ROW_CHANGED') END;";;
      scope-add)
        printf '%s\n' "INSERT INTO scope(mid,app_pkg_name,user_id) SELECT mid,'$target',$uid FROM modules WHERE module_pkg_name='$package' AND NOT EXISTS (SELECT 1 FROM scope WHERE mid=modules.mid AND app_pkg_name='$target' AND user_id=$uid);"
        printf '%s\n' "SELECT CASE WHEN changes()=1 THEN 1 ELSE json('AST_SCOPE_CONFLICT') END;";;
      scope-remove)
        printf '%s\n' "DELETE FROM scope WHERE mid=(SELECT mid FROM modules WHERE module_pkg_name='$package') AND app_pkg_name='$target' AND user_id=$uid;"
        printf '%s\n' "SELECT CASE WHEN changes()=1 THEN 1 ELSE json('AST_SCOPE_CONFLICT') END;";;
      scope-set)
        printf '%s\n' "DELETE FROM scope WHERE mid=(SELECT mid FROM modules WHERE module_pkg_name='$package') AND user_id=$uid;"
        if [ "$target" != NONE ]; then
          for item in $target; do
            printf '%s\n' "INSERT INTO scope(mid,app_pkg_name,user_id) SELECT mid,'$item',$uid FROM modules WHERE module_pkg_name='$package';"
          done
        fi
        printf '%s\n' "SELECT CASE WHEN (SELECT COUNT(*) FROM scope WHERE mid=(SELECT mid FROM modules WHERE module_pkg_name='$package') AND user_id=$uid)=$desired_count THEN 1 ELSE json('AST_SCOPE_CONFLICT') END;";;
    esac
    printf '%s\n' 'PRAGMA foreign_key_check;' 'COMMIT;'
  } > "$query"
  if ! "$AST_SQLITE" -batch "$AST_VECTOR_DB" < "$query"; then
    rm -f "$query"; ast_fail "SQLite transaction refused; verified backup retained $backup"; return 2;
  fi
  rm -f "$query"
  ast_vector_qualify || { ast_fail "Post-write schema failed; backup retained: $backup"; return 2; }
  ast_backup_prune || ast_err 'Backup retention cleanup incomplete; committed edit not retried'
  ast_info "Vector $action committed; verified backup: $backup"
}
