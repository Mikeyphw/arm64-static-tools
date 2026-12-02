#!/usr/bin/env python3
"""Verify the exact installation ZIP against the current tracked source/locks.

No ARM64 binary is executed on a cross-build host. Architecture/linkage are
independently checked during input materialization; this gate binds every final
byte to the locked executable or exact reviewed source, and reads every member
through the ZIP CRC verifier.
"""
from __future__ import annotations

import argparse
import hashlib
import json
from pathlib import PurePosixPath, Path
import re
import stat
import zipfile

ROOT = Path(__file__).resolve().parents[1]
LOCK = ROOT / 'manifest/lock.json'
META = 'system/etc/arm64-static-tools/'
LOCKED = json.loads(LOCK.read_text())
REQUIRED = {
    'module.prop', 'customize.sh', 'post-fs-data.sh', 'service.sh', 'uninstall.sh',
    'ast/entrypoint.sh', 'ast/install-entrypoint.sh', 'ast/zshrc',
    'ast/shell/frontend.sh', 'ast/shell/common.sh', 'ast/shell/modules.sh',
    'ast/shell/vector.sh', 'ast/shell/backups.sh', 'ast/shell/bootdiag.sh',
    'ast/themes/ast-compact.omp.json', 'ast/themes/ast-minimal.omp.json', 'ast/themes/ast-modern.omp.json',
    'ast/plugins/zsh-autosuggestions/zsh-autosuggestions.zsh', 'ast/zinit/zinit.zsh',
    'ast/plugins-provenance.json', META + 'lock.json', META + 'sources.json', META + 'provenance.json',
}
REQUIRED.update('system/bin/' + x['name'] for x in LOCKED['tools'])
MAX_TOTAL = 1024 * 1024 * 1024
MAX_MEMBER = 150 * 1024 * 1024


class Refused(RuntimeError):
    pass


def need(condition, message):
    if not condition:
        raise Refused(message)


def inventory(archive):
    total = 0
    seen = {}
    files = {}
    need(len(archive.infolist()) <= 20000, 'Too many ZIP entries')
    for item in archive.infolist():
        raw = item.filename
        name = raw.rstrip('/')
        need(name and '\\' not in raw and not raw.startswith('/') and
             all(x not in ('', '.', '..') for x in name.split('/')), 'Unsafe ZIP entry ' + repr(raw))
        need(name not in seen, 'Duplicate ZIP entry ' + name)
        seen[name] = item
        kind = stat.S_IFMT(item.external_attr >> 16)
        need(kind != stat.S_IFLNK, 'Symlink in module ZIP ' + name)
        need(kind in (0, stat.S_IFDIR if item.is_dir() else stat.S_IFREG), 'Special file in module ZIP ' + name)
        if item.is_dir():
            continue
        need(item.file_size <= MAX_MEMBER, 'Oversized ZIP member ' + name)
        total += item.file_size
        need(total <= MAX_TOTAL, 'Oversized module ZIP')
        need(not name.endswith(('.pyc', '.pyo')) and '/__pycache__/' not in name, 'Host Python bytecode in recovery module ' + name)
        need(not name.startswith(('ast/runtime/', 'ast/manager/')), 'Obsolete Python runtime/manager included in shell ZIP')
        files[name] = item
    for name in seen:
        for parent in PurePosixPath(name).parents:
            key = str(parent)
            need(key not in seen or seen[key].is_dir(), 'Conflicting ZIP paths')
    return files, total


def verify(path: Path, *, root=ROOT):
    # The executable CLI always supplies ROOT; an isolated synthetic root is used
    # only by unit tests, not by the package or installer command.
    path, root = Path(path), Path(root)
    need(path.is_file() and not path.is_symlink(), 'Missing or linked module ZIP')
    need(path.stat().st_size <= 80 * 1024 * 1024, 'Shell module exceeds 80 MiB compressed size ceiling')
    lock_raw = (root / 'manifest/lock.json').read_bytes()
    source_raw = (root / 'manifest/sources.json').read_bytes()
    tools = json.loads(lock_raw)['tools']
    expected_bins = {'system/bin/' + row['name']: row for row in tools}
    need(len(tools) == len(expected_bins) == 31, 'Current release requires all 31 distinct locked tools')
    required = (REQUIRED - {'system/bin/' + row['name'] for row in LOCKED['tools']}) | set(expected_bins)
    plugin_raw = (root / 'manifest/plugins.json').read_bytes()
    plugin_pins = json.loads(plugin_raw)['plugins']
    plugin_inventory = json.loads((root / 'manifest/plugin-files.json').read_text())
    need(plugin_inventory['schema'] == 'ast.plugin-file-digests.v1' and
         plugin_inventory['plugins_sha256'] == hashlib.sha256(plugin_raw).hexdigest(), 'Plugin file digest inventory binding mismatch')
    plugin_digests = plugin_inventory['files']
    source_files = {}
    for source in (root / 'module').rglob('*'):
        name = source.relative_to(root / 'module').as_posix()
        if name.startswith(('ast/runtime/', 'ast/manager/')) or '__pycache__' in source.parts or source.suffix in ('.pyc', '.pyo'):
            continue
        if source.is_file():
            need(not source.is_symlink(), 'Linked source member ' + name)
            source_files[name] = source
    with zipfile.ZipFile(path) as archive:
        files, total = inventory(archive)
        missing = (required | set(source_files)) - set(files)
        need(not missing, 'Missing required runtime/module files: ' + ', '.join(sorted(missing)))
        actual_bins = {name for name in files if name.startswith('system/bin/')}
        need(actual_bins == set(expected_bins), 'Unexpected embedded Python executable or other unlocked binary')
        expected_meta = {META + 'lock.json', META + 'sources.json', META + 'provenance.json'}
        recovered_meta = META + 'recovered-input-provenance.json'
        if recovered_meta in files:
            pin = json.loads((root / 'manifest/verified-recovery-input.json').read_text())
            recovered = json.loads(archive.read(recovered_meta))
            need(recovered['schema'] == 'ast.verified-recovery-receipt.v1' and recovered['input'] == pin and
                 recovered['binary_count'] == 31 and recovered['plugin_count'] == len(plugin_pins) and
                 recovered['current_hosted_ci'] == 'NOT_ESTABLISHED', 'Recovery source provenance mismatch')
            expected_meta.add(recovered_meta)
        need(archive.read(META + 'lock.json') == lock_raw and archive.read(META + 'sources.json') == source_raw,
             'Embedded source/lock metadata mismatch')
        need(json.loads(archive.read(META + 'provenance.json')) == {'schema': 1, 'architecture': 'arm64', 'tools': tools},
             'Embedded binary provenance mismatch')
        plugin_rows = json.loads(archive.read('ast/plugins-provenance.json'))
        need(len(plugin_rows) == len(plugin_pins), 'Offline plugin inventory mismatch')
        plugin_files = {'ast/plugins-provenance.json'}
        for row, pin in zip(plugin_rows, plugin_pins):
            need((row['name'], row['source'], row['commit'], row['tree']) ==
                 (pin['name'], pin['repo'], pin['commit'], pin['tree']), 'Offline plugin pin mismatch')
            prefix = 'ast/zinit/' if pin['name'] == 'zinit' else 'ast/plugins/' + pin['name'] + '/'
            selected = {name for name in files if name.startswith(prefix)}
            need(len(selected) == row['files'] and re.fullmatch('[0-9a-f]{64}', row['archiveSha256']), 'Offline plugin member inventory mismatch')
            plugin_files.update(selected)
        need(plugin_files - {'ast/plugins-provenance.json'} == set(plugin_digests), 'Exact plugin file digest inventory mismatch')
        allowed = set(source_files) | set(expected_bins) | expected_meta | plugin_files
        need(set(files) == allowed, 'Unexpected module ZIP member: ' + ', '.join(sorted(set(files) - allowed)[:5]))
        for name, item in files.items():
            mode = (item.external_attr >> 16) & 0o7777
            need(mode in (0o644, 0o755), 'Unsafe runtime mode: ' + name)
            digest = hashlib.sha256()
            with archive.open(item) as stream:
                for block in iter(lambda: stream.read(1024 * 1024), b''):
                    digest.update(block)
            if name in expected_bins:
                entry = expected_bins[name]
                need(mode == 0o755 and item.file_size == entry['size'] and digest.hexdigest() == entry['sha256'],
                     'Locked executable bytes/mode mismatch: ' + name)
            elif name in plugin_digests:
                need(digest.hexdigest() == plugin_digests[name], 'Pinned plugin file bytes mismatch: ' + name)
            elif name in source_files and name != 'module.prop':
                need(digest.hexdigest() == hashlib.sha256(source_files[name].read_bytes()).hexdigest(), 'Packaged source drift: ' + name)
                if name.endswith('.sh'):
                    need(mode == 0o755, 'Runtime executable bit missing ' + name)
        prop = archive.read('module.prop').decode('utf-8', 'strict')
        source_prop = source_files['module.prop'].read_text()
        need('id=arm64_static_tools\n' in prop + '\n', 'Wrong module ID')
        suffix = prop.removeprefix(source_prop)
        need(prop.startswith(source_prop) and (not suffix or bool(re.fullmatch(
            r'updateJson=https://github\.com/[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+/releases/latest/download/update\.json\n', suffix))),
             'Module metadata differs from tracked version or contains invalid update URL')
    return {'files': len(files), 'uncompressed_bytes': total, 'tools': len(expected_bins), 'plugins': len(plugin_pins)}


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('path', type=Path)
    args = ap.parse_args()
    result = verify(args.path)
    print(f'AST_PACKAGE_ZIP_VERIFIED files={result["files"]} bytes={result["uncompressed_bytes"]} tools={result["tools"]} plugins={result["plugins"]}')


if __name__ == '__main__':
    try:
        main()
    except (Refused, OSError, ValueError, KeyError, TypeError, zipfile.BadZipFile) as exc:
        raise SystemExit('AST_PACKAGE_ZIP_REFUSED ' + str(exc)) from exc
