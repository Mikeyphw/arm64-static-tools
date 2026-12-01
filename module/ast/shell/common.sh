#!/system/bin/sh
# AST shell recovery library. Source only from the trusted module tree.
# Never import user profiles or eval source-controlled data.
ast_err() { printf 'AST_REFUSED: %s\n' "$*" >&2; }
ast_fail() { ast_err "$*"; return 2; }
ast_info() { printf '%s\n' "$*"; }

ast_paths() {
  : "${AST_ROOT:=/data/adb/modules/arm64_static_tools}"
  : "${AST_STATE:=/data/adb/arm64-static-tools}"
  AST_BIN=$AST_ROOT/system/bin
  AST_SQLITE=$AST_BIN/sqlite3
  AST_JQ=$AST_BIN/jq
  AST_FZF=$AST_BIN/fzf
  AST_CONFIG=/data/adb/lspd/config
  AST_BACKUPS=${AST_BACKUPS:-$AST_STATE/backups}
  AST_MODULES=/data/adb/modules
  if [ "${AST_UNIT_FIXTURE:-0}" = 1 ]; then
    [ -n "${AST_TEST_HOME:-}" ] && [ -d "$AST_TEST_HOME" ] || return 2
    AST_CONFIG=$AST_TEST_HOME/config
    AST_BACKUPS=$AST_TEST_HOME/backups
    AST_MODULES=$AST_TEST_HOME/modules
    AST_SQLITE=$AST_TEST_HOME/bin/sqlite3
    AST_JQ=$(command -v jq)
    AST_FZF=$AST_TEST_HOME/bin/fzf
    AST_TMP=$AST_TEST_HOME/tmp
  else
    AST_TMP=$AST_STATE/tmp
  fi
  export AST_BIN AST_SQLITE AST_JQ AST_FZF AST_CONFIG AST_BACKUPS AST_MODULES AST_TMP
}

# Recovery /system may not be mounted. Bind required core POSIX applets to
# the module's own pinned static BusyBox, not to uncertain host PATH symlinks.
# Unit tests intentionally keep host commands, while installed root scripts
# require their exact shipped applet provider.
# shellcheck disable=SC2329 # Applets are called by the dynamically sourced frontend.
ast_recovery_applets() {
  [ "${AST_UNIT_FIXTURE:-0}" = 1 ] && return 0
  [ -f "$AST_BIN/busybox" ] && [ ! -L "$AST_BIN/busybox" ] && [ -x "$AST_BIN/busybox" ] || {
    ast_fail 'Trusted static BusyBox missing; offline recovery shell unavailable'; return 2;
  }
  stat() { "$AST_BIN/busybox" stat "$@"; }
  find() { "$AST_BIN/busybox" find "$@"; }
  cp() { "$AST_BIN/busybox" cp "$@"; }
  cmp() { "$AST_BIN/busybox" cmp "$@"; }
  rm() { "$AST_BIN/busybox" rm "$@"; }
  mv() { "$AST_BIN/busybox" mv "$@"; }
  du() { "$AST_BIN/busybox" du "$@"; }
  dd() { "$AST_BIN/busybox" dd "$@"; }
  date() { "$AST_BIN/busybox" date "$@"; }
  id() { "$AST_BIN/busybox" id "$@"; }
  awk() { "$AST_BIN/busybox" awk "$@"; }
  grep() { "$AST_BIN/busybox" grep "$@"; }
  sed() { "$AST_BIN/busybox" sed "$@"; }
  cut() { "$AST_BIN/busybox" cut "$@"; }
  sort() { "$AST_BIN/busybox" sort "$@"; }
  wc() { "$AST_BIN/busybox" wc "$@"; }
  mktemp() { "$AST_BIN/busybox" mktemp "$@"; }
  mkdir() { "$AST_BIN/busybox" mkdir "$@"; }
  rmdir() { "$AST_BIN/busybox" rmdir "$@"; }
  sha256sum() { "$AST_BIN/busybox" sha256sum "$@"; }
  chmod() { "$AST_BIN/busybox" chmod "$@"; }
  chown() { "$AST_BIN/busybox" chown "$@"; }
  ls() { "$AST_BIN/busybox" ls "$@"; }
  head() { "$AST_BIN/busybox" head "$@"; }
  tail() { "$AST_BIN/busybox" tail "$@"; }
  cat() { "$AST_BIN/busybox" cat "$@"; }
  tr() { "$AST_BIN/busybox" tr "$@"; }
}

ast_tools() {
  [ -x "$AST_SQLITE" ] || { ast_fail 'Pinned SQLite executable unavailable'; return 2; }
  [ -x "$AST_JQ" ] || { ast_fail 'Pinned jq executable unavailable'; return 2; }
}

ast_regular() {
  [ -f "$1" ] && [ ! -L "$1" ] && [ "$(stat -c %h "$1" 2>/dev/null)" = 1 ] || {
    ast_fail "Unsafe/non-regular/hardlinked file: $1"; return 2;
  }
}
ast_private_dir() {
  [ -d "$1" ] && [ ! -L "$1" ] || { ast_fail "Unsafe/missing directory: $1"; return 2; }
  case "$(stat -c %a "$1" 2>/dev/null)" in
    ''|*[!0-7]*) ast_fail 'Directory mode could not be checked'; return 2 ;;
  esac
  mode=$(stat -c %a "$1") || return 2
  # Decimal input here is deliberately interpreted as octal by test(1) via shell arithmetic.
  if [ $((0$mode & 022)) -ne 0 ]; then ast_fail "Writable by group/other: $1"; return 2; fi
}
ast_chain_safe() {
  node=$1
  [ -n "$node" ] || return 2
  while :; do
    [ ! -L "$node" ] || { ast_fail "Symlink in path: $node"; return 2; }
    [ "$node" = / ] && return 0
    next=${node%/*}
    [ "$next" = "$node" ] && return 2
    [ -n "$next" ] || next=/
    node=$next
  done
}
ast_root_recovery() {
  # Only test fixtures substitute isolated paths and a synthetic recovery
  # marker. Installed recovery operations always require real UID 0.
  if [ "${AST_UNIT_FIXTURE:-0}" = 1 ]; then
    [ -n "${AST_TEST_HOME:-}" ] && [ -d "$AST_TEST_HOME" ] &&
      [ "${AST_MODE:-}" = recovery ] && [ -f "$AST_TEST_HOME/recovery-marker" ] || {
      ast_fail 'Fixture recovery marker missing'; return 2;
    }
    return 0
  fi
  [ "$(id -u)" = 0 ] || { ast_fail 'Recovery writes require root'; return 2; }
  [ "${AST_MODE:-}" = recovery ] || { ast_fail 'Not in recovery'; return 2; }
  [ -e /sbin/recovery ] || [ -e /twres ] || [ -e /etc/recovery.fstab ] || [ -e /tmp/recovery.log ] || {
    ast_fail 'Recovery environment not independently verified'; return 2;
  }
}
ast_pkg() {
  # No SQL metacharacters, whitespace, or truncated names.
  case "$1" in ''|lspd|*[!a-zA-Z0-9_.]*|.*|*..*|*.) return 2;; esac
  [ "${#1}" -le 240 ] && printf '%s' "$1" | grep -Eq '^[A-Za-z_][A-Za-z0-9_]*(\.[A-Za-z_][A-Za-z0-9_]*)+$'
}
ast_target() {
  [ "$1" = system ] || ast_pkg "$1"
}
ast_user() {
  case "$1" in ''|*[!0-9]*) return 2;; esac
  [ "${#1}" -le 6 ] && [ "$1" -le 100000 ]
}
ast_confirm() {
  [ -t 0 ] && [ -t 1 ] || { ast_fail 'Real interactive TTY required'; return 2; }
  printf 'Type %s to confirm: ' "$1"
  IFS= read -r answer || return 2
  [ "$answer" = "$1" ] || { ast_fail 'Confirmation mismatch'; return 2; }
}
ast_choose() {
  # Small lists use numbered prompts. Larger selections use fzf if safely
  # available, unless AST_USE_FZF=0 explicitly disables it (1 forces fzf).
  list=$1; title=$2
  [ -s "$list" ] || return 1
  items=$(wc -l < "$list") || return 2
  use_fzf=0
  case "${AST_USE_FZF:-auto}" in
    1) use_fzf=1;;
    auto) [ "$items" -ge 12 ] && use_fzf=1;;
    0) :;;
    *) return 2;;
  esac
  if [ "$use_fzf" = 1 ] && [ -f "$AST_FZF" ] && [ ! -L "$AST_FZF" ] && [ -x "$AST_FZF" ] && [ -t 0 ] && [ -t 1 ]; then
    choice=$($AST_FZF --border --height=50% --layout=reverse --prompt="$title > " < "$list") || return 1
    printf '%s\n' "$choice"
    return 0
  fi
  [ -t 0 ] && [ -t 1 ] || return 2
  printf '%s\n' "$title"
  i=0
  while IFS= read -r item; do i=$((i+1)); printf ' %2s) %s\n' "$i" "$item"; done < "$list"
  printf '  0) Cancel\nSelect > '
  IFS= read -r n || return 1
  case "$n" in ''|0|*[!0-9]*) return 1;; esac
  sed -n "${n}p" "$list" | head -n 1
}
