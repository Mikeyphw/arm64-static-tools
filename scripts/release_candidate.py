#!/usr/bin/env python3
"""Immutable AST release candidate and device-evidence binding.

No network, publication, install, or device mutation. The generated device
checker observes the installed package and runs bounded read-only probes. The
operator supplies separate physical/interactive acceptance, never inferred
from CI or from a fixture. Only the reviewed publisher uses these records.
"""
from __future__ import annotations

import argparse
import hashlib
import json
from pathlib import Path
import re
import shlex
import shutil
import subprocess
import tempfile
from zipfile import ZipFile

import release_metadata as metadata
import verify_module_zip as module_zip

ROOT = Path(__file__).resolve().parents[1]
REPO = 'Mikeyphw/arm64-static-tools'
SCHEMA = 'ast.release-candidate.v1'
DEVICE_SCHEMA = 'ast.device-observation.v1'
ACCEPT_SCHEMA = 'ast.device-acceptance.v1'
HEX = re.compile(r'[0-9a-f]{64}\Z')
GIT = re.compile(r'[0-9a-f]{40}\Z')
MANUAL = ('root_manager_install_and_android_reboot', 'recovery_decryption_and_interactive_menu',
          'zsh_plugins_and_safe_shell', 'vector_backup_restore_disposable',
          'vector_scope_edit_and_rollback_disposable', 'root_module_toggle_and_rollback_disposable',
          'bootdiag_private_attribution_review')
OPTIONAL = ('pitchblack_font_visual', 'py2droid_runtime')
COMMON_PROBES = ('installed_bytes', 'entrypoint', 'doctor', 'sqlite_memory', 'zsh_safe')
RECOVERY_PROBES = ('module_list', 'vector_list', 'vector_scopes', 'backup_list', 'bootdiag_verify')


def need(ok, why):
    if not ok:
        raise ValueError(why)


def canonical(value):
    return (json.dumps(value, sort_keys=True, indent=2, allow_nan=False) + '\n').encode()


def digest(data):
    return hashlib.sha256(data).hexdigest()


def strict_json(raw):
    def pairs(items):
        out = {}
        for k, v in items:
            need(k not in out, 'Duplicate JSON key')
            out[k] = v
        return out
    def invalid(_):
        raise ValueError('Invalid JSON constant')
    return json.loads(raw, object_pairs_hook=pairs, parse_constant=invalid)


def read_json(path, limit=65536):
    need(path.is_file() and not path.is_symlink() and path.stat().st_size <= limit,
         'Missing, linked or oversized JSON')
    return strict_json(path.read_bytes())


def write_new(path, raw):
    with path.open('xb') as stream:
        stream.write(raw)


def git(root, *args):
    return subprocess.check_output(['git', '-C', str(root), *args], text=True, timeout=30).strip()


def bind_source(root, commit, tree):
    need(GIT.fullmatch(commit) and GIT.fullmatch(tree), 'Exact source identity required')
    need(git(root, 'rev-parse', 'HEAD') == commit and git(root, 'rev-parse', 'HEAD^{tree}') == tree,
         'Source commit/tree mismatch')
    need(not git(root, 'status', '--porcelain', '--untracked-files=all'), 'Source checkout dirty')


def candidate_identity(root, zip_path, *, repository, commit, tree, run_id):
    need(repository == REPO and type(run_id) is int and run_id > 0, 'Invalid candidate repository/run')
    bind_source(root, commit, tree)
    qualified = module_zip.verify(zip_path, root=root)
    prop = metadata.verify_prop(metadata.zip_module_prop(zip_path), repository)
    need(zip_path.name == f'arm64-static-tools-{prop["version"]}.zip', 'Unexpected ZIP name')
    return {'schema': SCHEMA, 'repository': repository, 'source_commit': commit, 'source_tree': tree,
            'candidate_run_id': run_id, 'version': prop['version'], 'version_code': int(prop['versionCode']),
            'zip_name': zip_path.name, 'zip_sha256': metadata.digest(zip_path), 'zip_size': zip_path.stat().st_size,
            'lock_sha256': metadata.digest(root / 'manifest/lock.json'), 'zip_qualification': qualified}


def runtime_roster(zip_path):
    # A manager may discard customize.sh after installing. Everything needed
    # at runtime (including all locked binaries, plugins, metadata and scripts)
    # must survive byte-for-byte. Manager-added marker files are not ZIP inputs.
    rows = []
    with ZipFile(zip_path) as z:
        for item in sorted(z.infolist(), key=lambda i: i.filename):
            name = item.filename
            if item.is_dir() or name == 'customize.sh':
                continue
            need(re.fullmatch(r'[A-Za-z0-9_./+@() ,!\[\]#=-]+', name) and
                 all(p not in ('', '.', '..') for p in name.split('/')), 'Unsafe installed member name')
            need(name.startswith(('ast/', 'system/')) or name in ('module.prop', 'post-fs-data.sh', 'service.sh', 'uninstall.sh'),
                 'Unexpected install member')
            h = hashlib.sha256()
            with z.open(item) as stream:
                for block in iter(lambda: stream.read(1024 * 1024), b''):
                    h.update(block)
            rows.append({'path': name, 'sha256': h.hexdigest(),
                         'executable': name.startswith('system/bin/') or
                         (name.endswith('.sh') and (name.startswith('ast/shell/') or '/' not in name or name.startswith('ast/entrypoint') or name.startswith('ast/install-entrypoint')))})
    need(any(row['path'] == 'ast/entrypoint.sh' for row in rows), 'Missing launcher')
    return rows


def device_script(identity, rows):
    # All dynamic shell text is generated from a verified archive and quoted;
    # the checker takes no installation root override, never sources arbitrary
    # files, and never runs a test-only AST recovery marker in production.
    roster_digest = digest(canonical(rows))
    entry = next(x['sha256'] for x in rows if x['path'] == 'ast/entrypoint.sh')
    binding = {k: identity[k] for k in ('repository', 'source_commit', 'source_tree', 'candidate_run_id',
                                        'version', 'version_code', 'zip_sha256')}
    static = json.dumps(binding, sort_keys=True, separators=(',', ':'))
    lines = [
        '#!/system/bin/sh', '# AST R06 exact-candidate device observation; no install or mutation',
        'set -u', 'umask 077', 'PATH=/sbin:/system/bin:/system/xbin:/bin:/usr/bin', 'export PATH',
        'unset AST_UNIT_FIXTURE AST_TEST_HOME AST_TEST_ROOT AST_TEST_STATE AST_TEST_PRINT_ENV AST_FORCE_RECOVERY AST_BACKUPS AST_ROOT AST_STATE AST_TEST_PY2DROID_ROOT',
        'AST_SAFE=1; export AST_SAFE',
        'fail() { printf "AST_DEVICE_REFUSED: %s\\n" "$1" >&2; exit 2; }',
        'safe() { local_node=$1; while [ "$local_node" != / ]; do [ ! -L "$local_node" ] || return 1; local_node=${local_node%/*}; [ -n "$local_node" ] || local_node=/; done; }',
        'hash_file() { safe "$1" && [ -f "$1" ] && [ ! -L "$1" ] || return 1; value=$(sha256sum "$1") || return 1; printf "%s\\n" "${value%% *}"; }',
        '[ "$(id -u)" = 0 ] || fail root_required',
        'case "$(uname -m)" in aarch64|arm64) :;; *) fail arm64_required;; esac',
        'command -v sha256sum >/dev/null 2>&1 || fail trusted_recovery_sha256sum_unavailable',
        'root=/data/adb/modules/arm64_static_tools', 'launcher=/data/local/tmp/ast',
        'safe "$root" && [ -d "$root" ] || fail installed_module_unavailable',
        '[ ! -e "$root/disable" ] && [ ! -L "$root/disable" ] && [ ! -e "$root/remove" ] && [ ! -L "$root/remove" ] || fail module_disabled_or_removed',
        '[ ! -e /data/adb/modules_update/arm64_static_tools ] && [ ! -L /data/adb/modules_update/arm64_static_tools ] || fail pending_module_update',
        'mode=${1:-}; report=${2:-}',
        'recovery=0; if [ -e /sbin/recovery ] || [ -e /twres ] || [ -e /etc/recovery.fstab ]; then recovery=1; fi',
        'case "$mode" in android) [ "$#" = 1 ] && [ "$recovery" = 0 ] && [ "$(getprop sys.boot_completed 2>/dev/null)" = 1 ] || fail android_boot_not_proven;; recovery) [ "$#" = 2 ] && [ "$recovery" = 1 ] || fail real_recovery_and_report_required; case "$report" in bootdiag-*) :;; *) fail invalid_report_id;; esac; case "$report" in *[!a-zA-Z0-9_-]*) fail invalid_report_id;; esac;; *) fail usage_android_or_recovery_REPORT_ID;; esac',
        'check() { current=$(hash_file "$root/$1") || fail "unreadable_installed_member:$1"; [ "$current" = "$2" ] || fail "installed_bytes_differ:$1"; if [ "$3" = 1 ]; then [ -x "$root/$1" ] || fail "executable_bit_missing:$1"; fi; }',
    ]
    for row in rows:
        lines.append('check ' + ' '.join(shlex.quote(s) for s in (row['path'], row['sha256'], '1' if row['executable'] else '0')))
    # Exclude unexpected executable/configuration content in the runtime roots.
    expected = '\n'.join(sorted(row['path'] for row in rows if row['path'].startswith(('ast/', 'system/'))))
    lines += [
        'LC_ALL=C; export LC_ALL',
        'actual=$(cd "$root" && find ast system ! -type d ! -type f -print) || fail runtime_walk_failed',
        '[ -z "$actual" ] || fail unexpected_runtime_node',
        'actual=$(cd "$root" && find ast system -type f -print) || fail runtime_walk_failed',
        'actual=$(printf "%s\\n" "$actual" | sort) || fail runtime_sort_failed',
        '[ "$actual" = ' + shlex.quote(expected) + ' ] || fail runtime_roster_mismatch',
    ]
    lines += [
        f'[ "$(hash_file "$launcher")" = {entry} ] && [ -x "$launcher" ] || fail launcher_mismatch',
        'boot=$(hash_file /proc/sys/kernel/random/boot_id) || fail boot_identity_unavailable',
        'jq="$root/system/bin/jq"',
        'doctor=$(sh "$launcher" doctor --json) || fail doctor_failed',
        'printf "%s\\n" "$doctor" | "$jq" -e --arg mode "$mode" --arg root "$root" \' .mode==$mode and .root==$root and .offline==true and .shell_only==true \' >/dev/null || fail doctor_identity_failed',
        '[ "$(sh "$launcher" -- "$root/system/bin/sqlite3" :memory: "SELECT 1;")" = 1 ] || fail sqlite_memory_failed',
        '[ "$(sh "$launcher" -- "$root/system/bin/zsh" -f -c "printf AST_ZSH_OK")" = AST_ZSH_OK ] || fail zsh_safe_failed',
        'bootdiag=null; checks=' + shlex.quote(json.dumps({k: 'PASS' for k in COMMON_PROBES}, separators=(',', ':'))),
        'if [ "$mode" = recovery ]; then',
        '  sh "$launcher" modules list >/dev/null || fail module_list_failed',
        '  sh "$launcher" vector list >/dev/null || fail vector_list_failed',
        '  sh "$launcher" vector scopes >/dev/null || fail vector_scopes_failed',
        '  sh "$launcher" backups list >/dev/null || fail backup_list_failed',
        '  sh "$launcher" bootdiag verify "$report" >/dev/null || fail bootdiag_verify_failed',
        '  manifest=/data/adb/arm64-static-tools/diagnostics/$report/manifest.json',
        '  bootdiag_hash=$(hash_file "$manifest") || fail bootdiag_manifest_unavailable',
        # Bind the report to the *same* recovery boot; no earlier boot ID is disclosed.
        '  raw_boot=$(cat /proc/sys/kernel/random/boot_id) || fail boot_identity_unavailable',
        '  "$jq" -e --arg boot "$raw_boot" \' .mode=="recovery" and .current_recovery_boot_id==$boot and .historical_boot_identity=="UNATTRIBUTED" and .raw_private_logs==true \' "$manifest" >/dev/null || fail report_not_bound_to_current_recovery',
        '  bootdiag=$("$jq" -nc --arg hash "$bootdiag_hash" \'{manifest_sha256:$hash,current_recovery_bound:true}\') || fail json_failed',
        '  checks=' + shlex.quote(json.dumps({k: 'PASS' for k in COMMON_PROBES + RECOVERY_PROBES}, separators=(',', ':'))),
        'fi',
        '"$jq" -n --argjson candidate ' + shlex.quote(static) + ' --arg schema ' + shlex.quote(DEVICE_SCHEMA) +
        ' --arg mode "$mode" --arg boot "$boot" --arg roster ' + shlex.quote(roster_digest) +
        ' --argjson checks "$checks" --argjson bootdiag "$bootdiag" \'{schema:$schema,candidate:$candidate,mode:$mode,boot_sha256:$boot,installed_roster_sha256:$roster,checks:$checks,bootdiag:$bootdiag}\' || fail json_failed',
    ]
    return ('\n'.join(lines) + '\n').encode()


def asset_names(identity):
    name = identity['zip_name']
    return [name, name + '.sha256', 'update.json', 'changelog.md', 'integrity.json', 'device-check.sh']


def generate(root, zip_path, out, *, repository, commit, tree, run_id):
    identity = candidate_identity(root, zip_path, repository=repository, commit=commit, tree=tree, run_id=run_id)
    rows = runtime_roster(zip_path)
    need(not out.exists() and not out.is_symlink(), 'Candidate output already exists')
    out.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix='.ast-candidate-', dir=out.parent) as directory:
        stage = Path(directory) / 'candidate'
        stage.mkdir()
        shutil.copyfile(zip_path, stage / zip_path.name)
        metadata.make(repository, stage / zip_path.name, root / 'updates/CHANGELOG.md', stage)
        write_new(stage / 'device-check.sh', device_script(identity, rows))
        identity['installed_roster_sha256'] = digest(canonical(rows))
        identity['installed_file_count'] = len(rows)
        identity['assets'] = {name: metadata.digest(stage / name) for name in asset_names(identity)}
        write_new(stage / 'candidate.json', canonical(identity))
        # Recheck every materialized byte before atomically exposing the candidate.
        verify(root, stage, repository=repository, commit=commit, tree=tree, run_id=run_id)
        stage.rename(out)
    return identity


def verify(root, candidate, *, repository, commit, tree, run_id):
    need(candidate.is_dir() and not candidate.is_symlink(), 'Candidate directory unavailable')
    actual = read_json(candidate / 'candidate.json')
    name = actual.get('zip_name', '')
    need(re.fullmatch(r'arm64-static-tools-[0-9]+(?:\.[0-9]+){1,3}\.zip', name), 'Unsafe candidate name')
    z = candidate / name
    identity = candidate_identity(root, z, repository=repository, commit=commit, tree=tree, run_id=run_id)
    rows = runtime_roster(z)
    identity['installed_roster_sha256'] = digest(canonical(rows))
    identity['installed_file_count'] = len(rows)
    names = set(asset_names(identity)) | {'candidate.json'}
    need({p.name for p in candidate.iterdir()} == names and all(p.is_file() and not p.is_symlink() for p in candidate.iterdir()),
         'Candidate file roster differs')
    with tempfile.TemporaryDirectory(prefix='ast-metadata-') as tmp:
        expected = Path(tmp)
        metadata.make(repository, z, root / 'updates/CHANGELOG.md', expected)
        for file in ('update.json', 'changelog.md', 'integrity.json', name + '.sha256'):
            need((expected / file).read_bytes() == (candidate / file).read_bytes(), 'Release metadata differs: ' + file)
    need((candidate / 'device-check.sh').read_bytes() == device_script(identity, rows), 'Device checker differs')
    identity['assets'] = {file: metadata.digest(candidate / file) for file in asset_names(identity)}
    need(canonical(actual) == canonical(identity), 'Candidate binding or asset digest differs')
    return identity


def verify_observation(candidate, value, mode):
    binding = {k: candidate[k] for k in ('repository', 'source_commit', 'source_tree', 'candidate_run_id',
                                        'version', 'version_code', 'zip_sha256')}
    need(isinstance(value, dict) and set(value) == {'schema', 'candidate', 'mode', 'boot_sha256', 'installed_roster_sha256', 'checks', 'bootdiag'},
         'Invalid device observation shape')
    need(value['schema'] == DEVICE_SCHEMA and value['mode'] == mode and canonical(value['candidate']) == canonical(binding) and
         value['installed_roster_sha256'] == candidate['installed_roster_sha256'], 'Device observation source/ZIP/mode differs')
    need(isinstance(value['boot_sha256'], str) and HEX.fullmatch(value['boot_sha256']), 'Invalid hashed boot identity')
    probes = COMMON_PROBES + (RECOVERY_PROBES if mode == 'recovery' else ())
    need(value['checks'] == {k: 'PASS' for k in probes}, 'Incomplete or failed device probes')
    if mode == 'android':
        need(value['bootdiag'] is None, 'Android report cannot prove recovery diagnostic')
    else:
        diag = value['bootdiag']
        need(isinstance(diag, dict) and set(diag) == {'manifest_sha256', 'current_recovery_bound'} and
             diag['current_recovery_bound'] is True and isinstance(diag['manifest_sha256'], str) and HEX.fullmatch(diag['manifest_sha256']),
             'Missing current-recovery bootdiag proof')


def validate_acceptance(candidate, value):
    need(isinstance(value, dict) and set(value) == {'schema', 'candidate_sha256', 'android', 'recovery', 'manual', 'optional', 'manager'},
         'Invalid acceptance record shape')
    need(value['schema'] == ACCEPT_SCHEMA and value['candidate_sha256'] == digest(canonical(candidate)), 'Acceptance belongs to another candidate')
    verify_observation(candidate, value['android'], 'android')
    verify_observation(candidate, value['recovery'], 'recovery')
    need(value['android']['boot_sha256'] != value['recovery']['boot_sha256'], 'Android and recovery require distinct boots')
    need(isinstance(value['manual'], dict) and set(value['manual']) == set(MANUAL) and all(x is True for x in value['manual'].values()),
         'Physical/interactive acceptance incomplete')
    need(isinstance(value['optional'], dict) and set(value['optional']) == set(OPTIONAL) and
         all(x in ('PASS', 'NOT_TESTED', 'NOT_PRESENT') for x in value['optional'].values()), 'Invalid optional acceptance')
    need(value['manager'] in ('Magisk', 'KernelSU', 'APatch'), 'Unreviewed root manager')
    return {'scope': 'operator-attested physical Android/recovery observations; not cryptographic device attestation',
            'manager': value['manager'], 'optional': value['optional'], 'candidate_sha256': value['candidate_sha256'],
            'acceptance_sha256': digest(canonical(value))}


def assemble(candidate, android, recovery, manager, manual, optional):
    value = {'schema': ACCEPT_SCHEMA, 'candidate_sha256': digest(canonical(candidate)), 'android': android,
             'recovery': recovery, 'manager': manager, 'manual': manual, 'optional': optional}
    validate_acceptance(candidate, value)
    return value


def main(argv=None):
    p = argparse.ArgumentParser(description=__doc__)
    sub = p.add_subparsers(dest='action', required=True)
    for route in ('prepare', 'verify'):
        q = sub.add_parser(route)
        q.add_argument('--repository', default=REPO)
        q.add_argument('--commit', required=True); q.add_argument('--tree', required=True)
        q.add_argument('--run-id', required=True, type=int); q.add_argument('--candidate', required=True, type=Path)
        if route == 'prepare': q.add_argument('--zip', required=True, type=Path)
    a = sub.add_parser('accept')
    a.add_argument('--candidate', required=True, type=Path); a.add_argument('--android', required=True, type=Path)
    a.add_argument('--recovery', required=True, type=Path); a.add_argument('--manager', required=True, choices=('Magisk', 'KernelSU', 'APatch'))
    a.add_argument('--confirm', action='append', choices=MANUAL, default=[])
    for key in OPTIONAL:
        a.add_argument('--' + key.replace('_', '-'), choices=('PASS', 'NOT_TESTED', 'NOT_PRESENT'), default='NOT_TESTED')
    a.add_argument('--output', required=True, type=Path)
    a = p.parse_args(argv)
    if a.action == 'accept':
        candidate = read_json(a.candidate / 'candidate.json')
        need(len(set(a.confirm)) == len(a.confirm), 'Duplicate manual confirmation')
        value = assemble(candidate, read_json(a.android), read_json(a.recovery), a.manager,
                         {k: k in a.confirm for k in MANUAL}, {k: getattr(a, k) for k in OPTIONAL})
        write_new(a.output, canonical(value))
        print(json.dumps(validate_acceptance(candidate, value), sort_keys=True))
    else:
        kwargs = dict(repository=a.repository, commit=a.commit, tree=a.tree, run_id=a.run_id)
        identity = generate(ROOT, a.zip, a.candidate, **kwargs) if a.action == 'prepare' else verify(ROOT, a.candidate, **kwargs)
        print(json.dumps(identity, sort_keys=True))


if __name__ == '__main__':
    try:
        main()
    except (OSError, ValueError, KeyError, TypeError, RuntimeError, subprocess.SubprocessError) as exc:
        raise SystemExit('AST_RELEASE_CANDIDATE_REFUSED: ' + str(exc)) from exc
