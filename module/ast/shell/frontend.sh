#!/system/bin/sh
# AST Recovery shell frontend; no Python, Rich, Textual or automatic clipboard.
set -u
# Invoked only from the trusted, verified AST entrypoint or isolated test fixture.
SHELL_ROOT=${AST_ROOT:-/data/adb/modules/arm64_static_tools}
for component in common backups vector modules bootdiag; do
  file=$SHELL_ROOT/ast/shell/$component.sh
  [ -f "$file" ] && [ ! -L "$file" ] || { printf 'AST_REFUSED: Missing trusted shell component %s\n' "$component" >&2; exit 2; }
  # shellcheck disable=SC1090 # Fixed component allowlist and verified ordinary file.
  . "$file" || exit 2
  if [ "$component" = common ]; then ast_paths || exit 2; ast_recovery_applets || exit 2; fi
done
ast_doctor_shell() {
  json=0; export_file=
  while [ "$#" -gt 0 ]; do
    case "$1" in
      --json) json=1; shift;;
      --export) [ "$#" -ge 2 ] || { ast_fail 'Missing diagnostic report path'; return 2; }
        export_file=$2; shift 2;;
      *) ast_fail 'Usage: ast doctor [--json] [--export NEW_PRIVATE_PATH]'; return 2;;
    esac
  done
  if [ "$json" = 0 ]; then
    printf 'AST Recovery shell (no Python)\nmode=%s\nroot=%s\n' "${AST_MODE:-unknown}" "$AST_ROOT"
    for bin in sqlite3 jq fzf zsh busybox; do
      if [ -x "$AST_BIN/$bin" ]; then printf 'OK   %s\n' "$bin"; else printf 'MISS %s\n' "$bin"; fi
    done
    printf 'Py2Droid: %s\n' "${AST_PY2DROID_STATUS:-absent}"
    if [ -d "$AST_CONFIG" ]; then printf 'OK   Vector config present\n'; else printf 'MISS Vector config unavailable\n'; fi
  fi
  if [ "$json" = 1 ] || [ -n "$export_file" ]; then
    ast_tools || return 2
    # shellcheck disable=SC2016 # jq variables are literal.
    report=$("$AST_JQ" -n --arg mode "${AST_MODE:-unknown}" --arg root "$AST_ROOT" \
      --arg py2droid "${AST_PY2DROID_STATUS:-absent}" --arg term "${TERM:-}" \
      --arg config "$AST_CONFIG" \
      '{mode:$mode,root:$root,terminal:$term,offline:true,shell_only:true,py2droid:$py2droid,vector_config:$config}') || return 2
    if [ "$json" = 1 ]; then printf '%s\n' "$report"; fi
    if [ -n "$export_file" ]; then
      case "$export_file" in /*) :;; *) ast_fail 'Diagnostic export needs absolute path'; return 2;; esac
      [ ! -e "$export_file" ] && [ ! -L "$export_file" ] || { ast_fail 'Refusing overwrite of diagnostic report'; return 2; }
      parent=${export_file%/*}; [ -n "$parent" ] || parent=/
      ast_chain_safe "$parent" || return 2
      [ -d "$parent" ] && [ ! -L "$parent" ] || { ast_fail 'Missing diagnostic export parent'; return 2; }
      (umask 077; set -C; printf '%s\n' "$report" > "$export_file") || { ast_fail 'Private diagnostic export refused'; return 2; }
    fi
  fi
}

ast_module_menu() {
  while :; do
    printf '\nRoot module manager\n1) List modules\n2) Enable\n3) Disable\n4) Mark removal\n5) Undo removal\n6) Emergency: disable ALL\n0) Back\nSelect > '
    IFS= read -r n || return
    case "$n" in
      1) ast_modules_list;;
      2|3|4|5)
        list=$(mktemp "$AST_TMP/.ast-root-list.XXXXXXXX") || return 2
        ast_modules_list | cut -f1 > "$list"
        sel=$(ast_choose "$list" 'Root modules') || { rm -f "$list"; continue; }
        rm -f "$list"
        case "$n" in 2) act=enable;;3) act=disable;;4) act=remove;;5) act=undo-remove;;esac
        ast_module_mutate "$act" "$sel" || :;;
      6) ast_modules_rescue || :;;
      0) return;; *) ast_info 'Invalid selection';;
    esac
  done
}
ast_vector_menu() {
  while :; do
    printf '\nVector / LSPosed (offline v5)\n1) List modules\n2) List scopes\n3) Enable\n4) Disable\n5) Add scope\n6) Remove scope\n7) Replace one user scope\n0) Back\nSelect > '
    IFS= read -r n || return
    case "$n" in
      1) ast_vector_inspect;; 2) ast_vector_inspect scopes;;
      3|4|5|6|7)
        ast_vector_qualify || continue
        list=$(mktemp "$AST_TMP/.ast-vector-list.XXXXXXXX") || return 2
        ast_sql_ro 'SELECT module_pkg_name AS package FROM modules WHERE module_pkg_name != "lspd" ORDER BY module_pkg_name LIMIT 2000;' |
          "$AST_JQ" -r '.[].package' > "$list"
        selected=$(ast_choose "$list" 'Vector modules') || { rm -f "$list"; continue; }
        rm -f "$list"
        case "$n" in
          3) act=enable;;4) act=disable;;5) act=scope-add;;6) act=scope-remove;;7) act=scope-set;;
        esac
        target=;uid=0
        case "$act" in scope-*)
          printf 'Android user ID (default 0): '; IFS= read -r uid || continue
          [ -n "$uid" ] || uid=0
          if [ "$act" = scope-set ]; then
            printf 'Target packages (space-separated, or NONE to clear): '
            IFS= read -r target || continue
          else printf 'Target package: '; IFS= read -r target || continue; fi
        esac
        ast_vector_mutate "$act" "$selected" "$target" "$uid" || :;;
      0) return;; *) ast_info 'Invalid selection';;
    esac
  done
}
ast_backup_menu() {
  while :; do
    printf '\nVector backup manager\n1) List backups\n2) Create verified backup\n3) Restore verified backup\n0) Back\nSelect > '
    IFS= read -r n || return
    case "$n" in
      1) ast_backup_list;;
      2) ast_confirm 'BACKUP CONFIG' && ast_backup_create 1 || :;;
      3)
        list=$(mktemp "$AST_TMP/.ast-backup-list.XXXXXXXX") || return 2
        ast_backup_list > "$list"
        sel=$(ast_choose "$list" 'Vector backups') || { rm -f "$list"; continue; }
        rm -f "$list"
        # Choices include a VERIFIED/INVALID suffix for operator visibility.
        tab=$(printf '\t')
        sel=${sel%%"$tab"*}
        ast_backup_restore "$sel" || :;;
      0) return;; *) ast_info 'Invalid selection';;
    esac
  done
}
ast_settings_menu() {
  while :; do
    printf '\nTools and settings\n1) List bundled tools\n2) fzf selection mode (currently %s)\n3) Py2Droid status\n4) Show prompt theme\n0) Back\nSelect > ' "${AST_USE_FZF:-auto}"
    IFS= read -r n || return
    case "$n" in
      1) for tool in "$AST_BIN"/*; do [ -f "$tool" ] && [ -x "$tool" ] && printf '%s\n' "${tool##*/}"; done;;
      2) printf 'fzf: 1=always when available, 0=never, auto=12+ items\nNew mode > '
        IFS= read -r mode || continue
        case "$mode" in 1|0|auto) AST_USE_FZF=$mode; export AST_USE_FZF;; *) ast_info 'Invalid fzf mode';; esac;;
      3) printf 'Py2Droid: %s\n' "${AST_PY2DROID_STATUS:-absent}";;
      4) if [ -f "$AST_STATE/theme" ] && [ ! -L "$AST_STATE/theme" ]; then cat "$AST_STATE/theme"; else ast_info 'compact (default)'; fi;;
      0) return;; *) ast_info 'Invalid selection';;
    esac
  done
}
ast_main_menu() {
  [ -t 0 ] && [ -t 1 ] || { ast_fail 'Interactive terminal required'; return 2; }
  while :; do
    printf '\nAST RECOVERY\n1) Recovery shell\n2) Root module manager\n3) Vector / LSPosed\n4) Backups and restore\n5) Diagnostics\n6) Tools and settings\n0) Exit\nSelect > '
    IFS= read -r n || return
    case "$n" in
      1)
        if [ -f "$AST_BIN/zsh" ] && [ -x "$AST_BIN/zsh" ] && [ ! -L "$AST_BIN/zsh" ]; then
          exec "$AST_BIN/zsh" -i
        elif [ -x "$AST_BIN/busybox" ] && [ ! -L "$AST_BIN/busybox" ]; then
          exec "$AST_BIN/busybox" sh
        else ast_fail 'No trusted shell found'; return 2; fi;;
      2) ast_module_menu;; 3) ast_vector_menu;; 4) ast_backup_menu;;
      5) ast_diag_menu;; 6) ast_settings_menu;;
      0) return;; *) ast_info 'Invalid selection';;
    esac
  done
}
case "${1:-menu}" in
  menu) ast_main_menu;;
  modules) shift; case "${1:-menu}" in
    menu) ast_module_menu;;
    list) [ "$#" -eq 1 ] || exit 2; ast_modules_list;;
    rescue) [ "$#" -eq 1 ] || exit 2; ast_modules_rescue;;
    enable|disable|remove|undo-remove) action=$1; shift; [ "$#" -eq 1 ] || exit 2; ast_module_mutate "$action" "$1";;
    *) ast_fail 'Unsupported module command'; exit 2;; esac;;
  vector)
    shift
    case "${1:-menu}" in
      menu) [ "$#" -eq 0 ] || [ "$#" -eq 1 ] || exit 2; ast_vector_menu;;
      list) [ "$#" -eq 1 ] || exit 2; ast_vector_inspect;;
      scopes) [ "$#" -eq 1 ] || exit 2; ast_vector_inspect scopes;;
      enable|disable)
        action=$1; shift
        [ "$#" -eq 1 ] || { ast_fail 'Specify exactly one module'; exit 2; }
        ast_vector_mutate "$action" "$1" '' 0;;
      scope-add|scope-remove|scope-set)
        action=$1; shift
        [ "$#" -ge 2 ] || { ast_fail 'Specify module and scope target'; exit 2; }
        package=$1; shift
        user=0
        # Optional trailing '--user N', with no silent ignored arguments.
        # For scope-add/remove, one target; for scope-set, one or more (or NONE).
        list='';count=0
        while [ "$#" -gt 0 ]; do
          if [ "$1" = --user ]; then
            shift
            [ "$#" -eq 1 ] || { ast_fail 'Invalid --user placement'; exit 2; }
            user=$1; shift
            break
          fi
          list="${list:+$list }$1"
          count=$((count+1)); shift
          [ "$count" -le 1000 ] || { ast_fail 'Too many target arguments'; exit 2; }
        done
        [ "$count" -gt 0 ] || { ast_fail 'Missing scope target'; exit 2; }
        case "$action" in scope-set) :;; *) [ "$count" = 1 ] || { ast_fail 'Exactly one scope target required'; exit 2; };; esac
        ast_vector_mutate "$action" "$package" "$list" "$user";;
      *) ast_fail 'Unsupported Vector command'; exit 2;;
    esac;;
  backups) shift; case "${1:-menu}" in menu) ast_backup_menu;;list) ast_backup_list;;create) ast_confirm 'BACKUP CONFIG' && ast_backup_create;;restore) ast_backup_restore "${2:-}";;*) ast_fail 'Unsupported backup command';exit 2;;esac;;
  doctor) shift; ast_doctor_shell "$@";;
  bootdiag) shift; ast_diag_command "$@";;
  *) ast_fail 'Usage: ast [menu|modules|vector|backups|doctor|bootdiag]'; exit 2;;
esac
