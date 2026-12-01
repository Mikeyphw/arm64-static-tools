#!/system/bin/sh
# AST_RECOVERY_ENTRYPOINT_V1
# Run using `sh /data/local/tmp/ast` if recovery has no /system/bin/sh.
set -u
umask 077

ast_err() { printf 'AST: %s\n' "$*" >&2; }
ast_die() { ast_err "$*"; exit 1; }

# No eval, environment sourcing or execution from /data/local/tmp beyond this file.
# AST_ROOT is only honored for non-root test mode.
AST_ROOT=/data/adb/modules/arm64_static_tools
if [ "$(id -u 2>/dev/null)" != 0 ] && [ -n "${AST_TEST_ROOT:-}" ]; then
  AST_ROOT=$AST_TEST_ROOT
fi
if [ ! -f "$AST_ROOT/module.prop" ] && [ -f /data/adb/modules_update/arm64_static_tools/module.prop ]; then
  AST_ROOT=/data/adb/modules_update/arm64_static_tools
fi
[ -f "$AST_ROOT/module.prop" ] || ast_die "Module files unavailable: mount and decrypt /data first."
[ -d "$AST_ROOT/system/bin" ] || ast_die "Module binary directory missing."
if [ -L "$AST_ROOT" ] || [ -L "$AST_ROOT/system/bin" ]; then ast_die "Unsafe module symlink refused"; fi

AST_MODE=android
if [ "${AST_FORCE_RECOVERY:-0}" = 1 ] || [ -e /sbin/recovery ] || [ -e /twres ] || [ -e /etc/recovery.fstab ]; then AST_MODE=recovery; fi
AST_STATE=/data/adb/arm64-static-tools
if [ "$(id -u 2>/dev/null)" != 0 ] && [ -n "${AST_TEST_STATE:-}" ]; then AST_STATE=$AST_TEST_STATE; fi
if [ -L "$AST_STATE" ]; then ast_die "Unsafe state symlink refused"; fi
if [ ! -d "$AST_STATE" ]; then mkdir -p "$AST_STATE" 2>/dev/null || ast_die "Cannot initialize writable state at $AST_STATE"; fi
chmod 700 "$AST_STATE" 2>/dev/null || :
AST_HOME=$AST_STATE/home
AST_ZDOTDIR=$AST_STATE/zsh
AST_CACHE=$AST_STATE/cache
AST_TMP=$AST_STATE/tmp
for p in "$AST_HOME" "$AST_ZDOTDIR" "$AST_CACHE" "$AST_TMP"; do
  [ ! -L "$p" ] || ast_die "Unsafe state symlink $p"
  if [ ! -d "$p" ]; then mkdir -p "$p" || ast_die "Cannot create $p"; fi
  chmod 700 "$p" 2>/dev/null || :
done
# The AST toolchain remains primary; verified Py2Droid paths are supplemental.
PATH="$AST_ROOT/system/bin:/sbin:/system/bin:/system/xbin:/bin:/usr/bin"
HOME=$AST_HOME
ZDOTDIR=$AST_ZDOTDIR
XDG_CONFIG_HOME=$AST_STATE/config
XDG_CACHE_HOME=$AST_CACHE
XDG_DATA_HOME=$AST_STATE/share
TMPDIR=$AST_TMP
export AST_ROOT AST_STATE AST_HOME AST_ZDOTDIR AST_CACHE AST_MODE PATH HOME ZDOTDIR XDG_CONFIG_HOME XDG_CACHE_HOME XDG_DATA_HOME TMPDIR
if [ -z "${TERM:-}" ]; then TERM=vt100; export TERM; fi

# Py2Droid is an optional *external* Android CPython environment. Read its
# canonical layout but NEVER source env.sh: upstream's loader also sources
# user-controlled .shrc and changes HOME, XDG and TMPDIR as root. Preserve
# the recovery state and primary static utilities. Activation does not execute
# Python (ABI/linker qualification is an explicit diagnostic/device gate).
ast_py2droid_activate() {
  # Do not inherit unrelated host Python configuration into the root shell.
  unset PYTHONHOME PYTHONUSERBASE PYTHONPATH PYTHONSTARTUP
  AST_PY2DROID_STATUS=absent
  AST_PY2DROID_ROOT=/data/adb/py2droid
  # Isolated host fixtures only. Root cannot redirect trusted Py2Droid paths.
  if [ "$(id -u 2>/dev/null)" != 0 ] && [ -n "${AST_TEST_ROOT:-}" ] && [ -n "${AST_TEST_PY2DROID_ROOT:-}" ]; then
    AST_PY2DROID_ROOT=$AST_TEST_PY2DROID_ROOT
  fi
  export AST_PY2DROID_STATUS AST_PY2DROID_ROOT
  if [ "${AST_SAFE:-0}" = 1 ] || [ "${1:-}" = safe ] || [ "${1:-}" = --safe ]; then
    AST_PY2DROID_STATUS=safe-disabled
    return 0
  fi
  [ -e "$AST_PY2DROID_ROOT" ] || return 0
  for dir in "$AST_PY2DROID_ROOT" "$AST_PY2DROID_ROOT/usr" "$AST_PY2DROID_ROOT/usr/bin" "$AST_PY2DROID_ROOT/usr/lib"; do
    [ -d "$dir" ] && [ ! -L "$dir" ] || { AST_PY2DROID_STATUS=unsafe-layout; return 0; }
  done
  [ -x "$AST_PY2DROID_ROOT/usr/bin/python3" ] || { AST_PY2DROID_STATUS=incomplete; return 0; }
  # Some upstream Python installations use python3 -> python3.x aliases;
  # allow those only when a trusted shipped BusyBox resolves them in-tree.
  if [ -L "$AST_PY2DROID_ROOT/usr/bin/python3" ]; then
    [ -x "$AST_ROOT/system/bin/busybox" ] && [ ! -L "$AST_ROOT/system/bin/busybox" ] || { AST_PY2DROID_STATUS=unsafe-alias; return 0; }
    resolved=$("$AST_ROOT/system/bin/busybox" readlink -f "$AST_PY2DROID_ROOT/usr/bin/python3" 2>/dev/null) || { AST_PY2DROID_STATUS=unsafe-alias; return 0; }
    case "$resolved" in "$AST_PY2DROID_ROOT"/usr/bin/python3*)
      [ -f "$resolved" ] && [ ! -L "$resolved" ] && [ -x "$resolved" ] || { AST_PY2DROID_STATUS=unsafe-alias; return 0; } ;;
      *) AST_PY2DROID_STATUS=unsafe-alias; return 0;;
    esac
  fi
  if [ -e "$AST_PY2DROID_ROOT/.local" ] && [ -L "$AST_PY2DROID_ROOT/.local" ]; then
    AST_PY2DROID_STATUS=unsafe-layout; return 0
  fi
  if [ -e "$AST_PY2DROID_ROOT/.local/bin" ] && [ ! -d "$AST_PY2DROID_ROOT/.local/bin" ]; then
    AST_PY2DROID_STATUS=unsafe-layout; return 0
  fi
  if [ -L "$AST_PY2DROID_ROOT/.local/bin" ]; then
    AST_PY2DROID_STATUS=unsafe-layout; return 0
  fi
  PYTHONHOME="$AST_PY2DROID_ROOT/usr"
  PYTHONUSERBASE="$AST_PY2DROID_ROOT/.local"
  XDG_BIN_HOME="$AST_PY2DROID_ROOT/.local/bin"
  PIP_ROOT_USER_ACTION=ignore
  if [ -f "$PYTHONHOME/etc/ssl/cacert.pem" ] && [ ! -L "$PYTHONHOME/etc/ssl/cacert.pem" ]; then
    SSL_CERT_FILE="$PYTHONHOME/etc/ssl/cacert.pem"
    export SSL_CERT_FILE
  fi
  # AST system/bin remains ahead of Py2Droid, including in recovery.
  PATH="$AST_ROOT/system/bin:$PYTHONHOME/bin:$XDG_BIN_HOME:/sbin:/system/bin:/system/xbin:/bin:/usr/bin"
  LD_LIBRARY_PATH="$PYTHONHOME/lib${LD_LIBRARY_PATH:+:$LD_LIBRARY_PATH}"
  AST_PY2DROID_STATUS=available-unprobed
  export PATH LD_LIBRARY_PATH PYTHONHOME PYTHONUSERBASE XDG_BIN_HOME PIP_ROOT_USER_ACTION AST_PY2DROID_STATUS
}
ast_py2droid_activate "${1:-}"
# Explicit test probe, never used in installed module.
if [ "${AST_TEST_PRINT_ENV:-0}" = 1 ]; then
  printf 'AST_ROOT=%s\nAST_MODE=%s\nHOME=%s\nZDOTDIR=%s\nPATH=%s\nPY2DROID=%s\nPYTHONHOME=%s\nPYTHONUSERBASE=%s\nTMPDIR=%s\n' "$AST_ROOT" "$AST_MODE" "$HOME" "$ZDOTDIR" "$PATH" "$AST_PY2DROID_STATUS" "${PYTHONHOME:-}" "${PYTHONUSERBASE:-}" "$TMPDIR"
  exit 0
fi

ast_doctor() {
  printf 'AST Recovery doctor\nmode=%s\nroot=%s\nstate=%s\nterm=%s\n' "$AST_MODE" "$AST_ROOT" "$AST_STATE" "$TERM"
  echo "OK   shell-only AST Recovery (no embedded Python)"
  printf 'Py2Droid: %s\n' "$AST_PY2DROID_STATUS"
  for tool in zsh busybox fzf jq lsd bat oh-my-posh; do
    if [ -x "$AST_ROOT/system/bin/$tool" ]; then printf 'OK   %s\n' "$tool"; else printf 'MISS %s\n' "$tool"; fi
  done
  if [ -r "$AST_ROOT/ast/zinit/zinit.zsh" ]; then echo 'OK   zinit offline'; else echo 'MISS zinit offline (shell remains usable)'; fi
  if [ -f "$AST_ROOT/ast/themes/ast-compact.omp.json" ]; then echo 'OK   prompt themes'; fi
  if [ -w "$AST_STATE" ]; then echo 'OK   state writable'; else echo 'WARN state not writable'; fi
}

ast_shell() {
  if [ -x "$AST_ROOT/system/bin/zsh" ]; then
    # Avoid importing arbitrary profile from writable HOME.
    if [ "${AST_SAFE:-0}" = 1 ]; then exec "$AST_ROOT/system/bin/zsh" -f -i; fi
    if [ -L "$AST_ZDOTDIR/.zshrc" ]; then ast_die "Unsafe Zsh profile symlink"; fi
    if [ ! -f "$AST_ZDOTDIR/.zshrc" ]; then
      # shellcheck disable=SC2016 # Write Zsh source, not current values.
      ( umask 077; printf '%s\n' '[[ -r "$AST_ROOT/ast/zshrc" ]] && source "$AST_ROOT/ast/zshrc"' > "$AST_ZDOTDIR/.zshrc" ) || ast_die "Cannot initialize Zsh profile"
      chmod 600 "$AST_ZDOTDIR/.zshrc" 2>/dev/null || :
    fi
    exec "$AST_ROOT/system/bin/zsh" -i
  fi
  ast_err 'Zsh unavailable; falling back to recovery sh'
  if [ -x "$AST_ROOT/system/bin/busybox" ]; then exec "$AST_ROOT/system/bin/busybox" sh; fi
  exec sh
}

ast_frontend() {
  script="$AST_ROOT/ast/shell/frontend.sh"
  [ -f "$script" ] && [ ! -L "$script" ] && [ ! -L "$AST_ROOT/ast/shell" ] || {
    ast_err 'Trusted shell frontend unavailable; Zsh and safe shell remain functional'
    return 127
  }
  # Never source a writable profile; the frontend imports only installed AST shell files.
  exec sh "$script" "$@"
}

if [ "$#" -eq 0 ]; then ast_shell; fi
case "$1" in
  shell|--shell) shift; [ "$#" -eq 0 ] || ast_die 'shell takes no arguments'; ast_shell ;;
  --safe|safe) AST_SAFE=1; export AST_SAFE; shift; [ "$#" -eq 0 ] || ast_die 'safe takes no arguments'; ast_shell ;;
  doctor|--doctor)
    shift
    ast_frontend doctor "$@" ;;
  theme)
    shift
    case "${1:-list}" in
      list) printf 'modern\ncompact\nminimal\n';;
      show) if [ -f "$AST_STATE/theme" ]; then cat "$AST_STATE/theme"; else echo compact; fi;;
      set)
        case "${2:-}" in modern|compact|minimal) : ;; *) ast_die 'Theme must be modern, compact or minimal' ;; esac
        [ ! -L "$AST_STATE/theme" ] || ast_die 'Unsafe theme state symlink'
        ( umask 077; printf '%s\n' "$2" > "$AST_STATE/theme.new.$$" ) || ast_die 'Cannot save theme'
        mv -f "$AST_STATE/theme.new.$$" "$AST_STATE/theme" || ast_die 'Cannot activate theme'
        printf 'AST theme selected: %s (restart Zsh to apply)\n' "$2" ;;
      *) ast_die 'Usage: ast theme [list|show|set modern|compact|minimal]' ;;
    esac ;;
  font)
    shift
    case "${1:-doctor}" in
      doctor|status)
        printf 'AST PitchBlack terminal font: recovery theme-controlled, not shell-controlled\n'
        printf 'Mode: %s | TERM: %s\n' "$AST_MODE" "$TERM"
        if [ -L "$AST_STATE/nerd-font-verified" ]; then
          ast_err 'Unsafe font approval marker symlink; approval ignored'
        elif [ -f "$AST_STATE/nerd-font-verified" ]; then
          printf 'Font: manually confirmed in recovery (not automatically tested)\n'
        else
          printf 'Font: unverified; ASCII/compact prompt is safe\n'
        fi
        printf 'Use: ast font sample | ast font confirm | ast font reset\n' ;;
      sample)
        [ -t 1 ] || ast_die 'Font sample requires a real terminal'
        [ "${TERM:-dumb}" != dumb ] || ast_die 'TERM=dumb cannot qualify glyph rendering'
        printf 'ASCII baseline : [AST:ROOT] | /data/adb | 12345\n'
        printf 'Nerd glyphs    : [\356\202\260] [\357\200\223] | /data/adb | 12345\n'
        printf 'Check: visible symbols, equal cell width, wrapping and cursor placement.\n'
        printf 'This sample cannot prove the renderer uses the selected TTF.\n' ;;
      confirm)
        [ "$AST_MODE" = recovery ] || ast_die 'Font confirmation is recovery-only'
        [ -t 0 ] && [ -t 1 ] || ast_die 'Font confirmation needs a real terminal'
        [ "${TERM:-dumb}" != dumb ] || ast_die 'TERM=dumb cannot confirm font rendering'
        [ ! -L "$AST_STATE/nerd-font-verified" ] || ast_die 'Unsafe font marker symlink'
        [ ! -e "$AST_STATE/nerd-font-verified" ] || ast_die 'Font already confirmed; use ast font reset first'
        printf 'Only after installing a compatible PitchBlack theme and visually verifying ast font sample.\n'
        printf 'Type NERD_FONT_RENDERED_OK to enable modern prompt: '
        IFS= read -r answer || ast_die 'Confirmation interrupted'
        [ "$answer" = NERD_FONT_RENDERED_OK ] || ast_die 'Font remains unverified'
        ( umask 077; printf '%s\n' 'confirmed-visually' > "$AST_STATE/nerd-font-verified.new.$$" ) || ast_die 'Unable to write font marker'
        mv -f "$AST_STATE/nerd-font-verified.new.$$" "$AST_STATE/nerd-font-verified" || ast_die 'Unable to save marker'
        printf 'Manual font confirmation stored; restart Zsh to apply selected modern theme.\n' ;;
      reset)
        [ ! -L "$AST_STATE/nerd-font-verified" ] || ast_die 'Unsafe marker symlink'
        [ ! -d "$AST_STATE/nerd-font-verified" ] || ast_die 'Font marker is a directory'
        rm -f "$AST_STATE/nerd-font-verified" || ast_die 'Unable to reset font approval'
        printf 'Font confirmation cleared; next Zsh uses compact prompt.\n' ;;
      *) ast_die 'Usage: ast font [doctor|sample|confirm|reset]' ;;
    esac ;;
  plugins)
    shift
    case "${1:-list}" in
      list)
        for plug in zsh-autosuggestions zsh-syntax-highlighting zsh-completions zsh-history-substring-search fzf-tab; do
          if [ -d "$AST_ROOT/ast/plugins/$plug" ]; then
            if [ -f "$AST_STATE/disabled-plugins" ] && grep -Fxq "$plug" "$AST_STATE/disabled-plugins"; then
              printf '[off] %s\n' "$plug"
            else printf '[on]  %s\n' "$plug"; fi
          else printf '[missing] %s\n' "$plug"; fi
        done ;;
      enable|disable)
        action=$1; plug=${2:-}
        case "$plug" in zsh-autosuggestions|zsh-syntax-highlighting|zsh-completions|zsh-history-substring-search|fzf-tab) : ;; *) ast_die 'Unknown plugin' ;; esac
        [ ! -L "$AST_STATE/disabled-plugins" ] || ast_die 'Unsafe disabled-plugins symlink'
        if [ -f "$AST_STATE/disabled-plugins" ]; then
          grep -Fxv "$plug" "$AST_STATE/disabled-plugins" > "$AST_STATE/disabled-plugins.new.$$" || :
        else : > "$AST_STATE/disabled-plugins.new.$$"; fi
        if [ "$action" = disable ]; then printf '%s\n' "$plug" >> "$AST_STATE/disabled-plugins.new.$$"; fi
        chmod 600 "$AST_STATE/disabled-plugins.new.$$" || :
        mv -f "$AST_STATE/disabled-plugins.new.$$" "$AST_STATE/disabled-plugins" || ast_die 'Unable to save plugin settings'
        printf 'AST: %sd %s (restart shell)\n' "$action" "$plug" ;;
      *) ast_die 'Usage: ast plugins [list|enable NAME|disable NAME]' ;;
    esac ;;
  menu|modules|vector|backups|bootdiag) cmd=$1; shift; ast_frontend "$cmd" "$@" ;;
  python)
    shift
    [ "$AST_PY2DROID_STATUS" = available-unprobed ] || ast_die "Py2Droid unavailable ($AST_PY2DROID_STATUS); no embedded Python bundled"
    exec "$PYTHONHOME/bin/python3" "$@" ;;
  py2droid)
    shift
    case "${1:-status}" in
      status) [ "$#" -le 1 ] || ast_die 'py2droid status takes no arguments'
        printf 'Py2Droid: %s\n' "$AST_PY2DROID_STATUS"
        [ "$AST_PY2DROID_STATUS" != available-unprobed ] || printf 'Python prefix: %s (runtime unprobed)\n' "$PYTHONHOME" ;;
      doctor)
        [ "$#" -eq 1 ] || ast_die 'py2droid doctor takes no arguments'
        [ "$AST_PY2DROID_STATUS" = available-unprobed ] || ast_die 'Py2Droid unavailable or unsafe'
        "$PYTHONHOME/bin/python3" -I -c 'import ssl, sqlite3, zlib, sys; print("AST_PY2DROID_RUNTIME_PASS",sys.version.split()[0])' || ast_die 'Py2Droid runtime not compatible in this environment' ;;
      *) ast_die 'Usage: ast py2droid [status|doctor]' ;;
    esac ;;
  --) shift; [ "$#" -gt 0 ] || ast_die 'Missing command after --'; exec "$@" ;;
  *) ast_die 'Usage: ast [shell|safe|doctor|theme|font|plugins|menu|modules|vector|backups|bootdiag|python|py2droid|-- command...]' ;;
esac
