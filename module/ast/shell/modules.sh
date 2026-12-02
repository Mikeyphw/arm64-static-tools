#!/system/bin/sh
# KernelSU / Magisk / APatch recovery markers and verified native ksud operations.
ast_module_id() {
  case "$1" in ''|.|..|*[!A-Za-z0-9_.-]*|.*) return 2;; esac
  [ "${#1}" -le 128 ]
}
ast_modules_list() {
  ast_chain_safe "$AST_MODULES" || return 2
  [ -d "$AST_MODULES" ] || { ast_info 'No installed root modules'; return 0; }
  for mod in "$AST_MODULES"/*; do
    [ -d "$mod" ] && [ ! -L "$mod" ] || continue
    id=${mod##*/}
    ast_module_id "$id" || continue
    props=$mod/module.prop
    [ -f "$props" ] && [ ! -L "$props" ] || continue
    [ "$(stat -c %s "$props")" -le 1048576 ] || continue
    declared=$(sed -n 's/^id=//p' "$props" | head -n 1)
    [ "$declared" = "$id" ] || continue
    [ ! -L "$mod/disable" ] && [ ! -L "$mod/remove" ] || continue
    state=enabled
    [ -e "$mod/disable" ] && state=disabled
    [ -e "$mod/remove" ] && state=removal-pending
    printf '%s\t%s\n' "$id" "$state"
  done
}
ast_module_mutate() {
  action=${1:-}; id=${2:-}
  ast_module_id "$id" || { ast_fail 'Invalid root module ID'; return 2; }
  case "$action" in enable|disable|remove|undo-remove) :;; *) ast_fail 'Unsupported root module operation'; return 2;; esac
  ast_root_recovery || return 2
  mod=$AST_MODULES/$id
  ast_chain_safe "$mod" || return 2
  [ -d "$mod" ] && [ -f "$mod/module.prop" ] && [ ! -L "$mod/module.prop" ] || {
    ast_fail 'Root module not registered'; return 2;
  }
  [ "$(sed -n 's/^id=//p' "$mod/module.prop" | head -n 1)" = "$id" ] || {
    ast_fail 'Root module identity mismatch'; return 2;
  }
  for x in disable remove; do
    [ ! -L "$mod/$x" ] || { ast_fail 'Unsafe state marker'; return 2; }
    [ ! -e "$mod/$x" ] || [ -f "$mod/$x" ] || { ast_fail 'Nonregular state marker'; return 2; }
  done
  phrase='MODULE WRITE'; [ "$action" = remove ] && phrase='REMOVE MODULE'
  ast_info "Root module $id: $action"
  [ "${3:-}" = rescue-confirmed ] || ast_confirm "$phrase" || return 2
  if [ -x /data/adb/ksud ] && [ ! -L /data/adb/ksud ] && [ "$action" != undo-remove ] && [ "${AST_UNIT_FIXTURE:-0}" != 1 ]; then
    command=$action; [ "$action" = remove ] && command=uninstall
    /data/adb/ksud module "$command" "$id" || { ast_fail 'Native ksud operation failed; no marker fallback'; return 2; }
    ast_info "ksud module $command $id: completed"
    return 0
  fi
  case "$action" in enable|disable) marker=disable;; *) marker=remove;; esac
  path=$mod/$marker
  if [ "$action" = disable ] || [ "$action" = remove ]; then
    if [ ! -e "$path" ]; then
      (umask 077; set -C; : > "$path") || { ast_fail 'Marker atomic create refused'; return 2; }
    fi
  else
    [ ! -e "$path" ] || rm -f -- "$path" || return 2
  fi
  ast_info "Recovery state marker updated: $id ($action)"
}

# Recovery-wide rescue, authorized by one explicit typed confirmation.
# Each module still passes the same trusted identity/path and native ksud gates.
ast_modules_rescue() {
  ast_root_recovery || return 2
  list=$(mktemp "$AST_TMP/.ast-rescue.XXXXXXXX") || return 2
  ast_modules_list | cut -f1 > "$list" || { rm -f "$list"; return 2; }
  [ -s "$list" ] || { rm -f "$list"; ast_info 'No installed root modules'; return 0; }
  ast_info 'EMERGENCY: disable every installed root module:'
  cat "$list"
  ast_confirm 'DISABLE ALL' || { rm -f "$list"; return 2; }
  rescue_result=0
  while IFS= read -r rescue_id; do
    ast_module_id "$rescue_id" || { rescue_result=2; break; }
    [ ! -e "$AST_MODULES/$rescue_id/disable" ] || continue
    ast_module_mutate disable "$rescue_id" rescue-confirmed || { rescue_result=2; break; }
  done < "$list"
  rm -f "$list"
  [ "$rescue_result" = 0 ] || { ast_fail 'Partial rescue; inspect module states before retry'; return 2; }
}
