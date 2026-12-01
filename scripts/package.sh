#!/usr/bin/env bash
set -euo pipefail
ROOT=$(cd "$(dirname "$0")/.." && pwd)
cd "$ROOT"

DIST_DIR=${DIST_DIR:-"$ROOT/dist"}
mkdir -p "$DIST_DIR" "$ROOT/build"
STAGE=$(mktemp -d "${TMPDIR:-/tmp}/arm64-static-tools-module.XXXXXX")
OUTPUT_STAGE=$(mktemp -d "$DIST_DIR/.ast-package.XXXXXX")
trap 'rm -rf "$STAGE" "$OUTPUT_STAGE"' EXIT
mkdir -p "$STAGE/system/bin" "$STAGE/system/etc/arm64-static-tools"

# Module source is text-only; binaries are materialized directly from the external
# cache into this temporary staging tree and disappear when packaging completes.
cp -a module/. "$STAGE/"
# Tests compile host bytecode; never leak host Python .pyc into ARM64 module.
# The recovery runtime is intentionally shell-only. The historical host-side
# Python implementation is NOT bundled or installed.
rm -rf "$STAGE/ast/runtime" "$STAGE/ast/manager"
find "$STAGE/ast" -type d -name __pycache__ -prune -exec rm -rf -- {} +
find "$STAGE/ast" -type f \( -name '*.pyc' -o -name '*.pyo' \) -delete
if [[ -n ${AST_VERIFIED_RECOVERY_ARTIFACT:-} ]]; then
  python3 scripts/recover_locked_inputs.py --artifact "$AST_VERIFIED_RECOVERY_ARTIFACT" \
    --stage "$STAGE" --provenance "$ROOT/build/provenance.json"
else
  python3 scripts/fetch.py \
    --mode locked \
    --export-dir "$STAGE/system/bin" \
    --provenance "$ROOT/build/provenance.json"
  python3 scripts/package_plugins.py --out "$STAGE/ast"
fi

cp build/provenance.json manifest/sources.json manifest/lock.json \
  "$STAGE/system/etc/arm64-static-tools/"
# No embedded Python, Rich wheels, or interpreter alias duplication.
# Native manager update URL is stamped from an explicitly provided or
# verified canonical GitHub origin. Never guess a module-release address.
RELEASE_REPO=${AST_RELEASE_REPOSITORY:-}
if [[ -z "$RELEASE_REPO" ]]; then
  origin=$(git remote get-url origin 2>/dev/null || true)
  if [[ "$origin" =~ ^git@github\.com:([A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+)(\.git)?$ ]]; then
    RELEASE_REPO=${BASH_REMATCH[1]%.git}
  elif [[ "$origin" =~ ^https://github\.com/([A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+)(\.git)?/?$ ]]; then
    RELEASE_REPO=${BASH_REMATCH[1]%.git}
  fi
fi
if [[ -n "$RELEASE_REPO" ]]; then
  [[ "$RELEASE_REPO" =~ ^[A-Za-z0-9][A-Za-z0-9_.-]*/[A-Za-z0-9][A-Za-z0-9_.-]*$ ]] || { echo 'Invalid release repository' >&2; exit 1; }
  printf 'updateJson=https://github.com/%s/releases/latest/download/update.json\n' "$RELEASE_REPO" >> "$STAGE/module.prop"
else
  echo 'WARN: no verified GitHub release origin; no updateJson stamped in this developer build' >&2
fi
chmod 0755 "$STAGE/customize.sh" "$STAGE/post-fs-data.sh" "$STAGE/service.sh" "$STAGE/uninstall.sh" "$STAGE/ast/entrypoint.sh" "$STAGE/ast/install-entrypoint.sh"
find "$STAGE/system/bin" -type f -exec chmod 0755 {} +
find "$STAGE/ast/shell" -maxdepth 1 -type f -name '*.sh' -exec chmod 0755 {} +

VERSION=$(awk -F= '$1=="version"{print $2}' module/module.prop)
OUT="$DIST_DIR/arm64-static-tools-${VERSION}.zip"
CANDIDATE="$OUTPUT_STAGE/$(basename "$OUT")"
python3 scripts/build_module_zip.py --stage "$STAGE" --output "$CANDIDATE"
python3 scripts/verify_module_zip.py "$CANDIDATE"
(cd "$OUTPUT_STAGE" && sha256sum "$(basename "$OUT")" > "$(basename "$OUT").sha256")
# Replace the prior output only after the new exact ZIP passes verification.
[[ ! -L "$OUT" && ! -L "$OUT.sha256" ]] || { echo 'Unsafe output symlink' >&2; exit 1; }
mv -f "$CANDIDATE" "$OUT"
mv -f "$CANDIDATE.sha256" "$OUT.sha256"
printf '%s\n' "$OUT"
