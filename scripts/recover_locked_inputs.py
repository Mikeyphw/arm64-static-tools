#!/usr/bin/env python3
"""Explicit offline rebuild from an exact, previously qualified Actions artifact.

Normal CI still downloads and verifies every pinned original upstream input.
This path is deliberately bound to a particular successful hosted artifact,
not to an arbitrary ZIP, mutable GitHub URL, or self-asserted checksum. It
requalifies every executable against the current lock and copies only the
pinned offline plugin trees. It never reuses the historical module runtime.
"""
from __future__ import annotations

import argparse
import hashlib
import json
from pathlib import Path, PurePosixPath
import shutil
import stat
import tempfile
import zipfile

from fetch import qualify

ROOT = Path(__file__).resolve().parents[1]
MAX_MEMBER = 150 * 1024 * 1024
MAX_SELECTED_TOTAL = 512 * 1024 * 1024


def need(condition, message):
    if not condition:
        raise ValueError(message)


def digest(path):
    with path.open('rb') as stream:
        return hashlib.file_digest(stream, 'sha256').hexdigest()


def ordinary(path):
    return path.is_file() and not path.is_symlink() and path.stat().st_nlink == 1


def inventory(archive):
    found = {}
    need(len(archive.infolist()) <= 20000, 'Archive member count exceeds bound')
    for item in archive.infolist():
        raw = item.filename
        name = raw.rstrip('/')
        path = PurePosixPath(name)
        need(name and not raw.startswith('/') and '\\' not in raw and
             all(x not in ('', '.', '..') for x in name.split('/')) and
             not path.is_absolute() and name not in found,
             'Unsafe or duplicate artifact member')
        kind = stat.S_IFMT(item.external_attr >> 16)
        need(kind in (0, stat.S_IFDIR if item.is_dir() else stat.S_IFREG),
             'Unexpected artifact member type')
        found[name] = item
    for name in found:
        for parent in PurePosixPath(name).parents:
            key = str(parent)
            need(key not in found or found[key].is_dir(), 'Artifact member path collision')
    return found


def extract_exact(archive, item, destination, max_size=MAX_MEMBER):
    need(not item.is_dir() and item.file_size <= max_size, 'Invalid selected member size')
    destination.parent.mkdir(parents=True, exist_ok=True)
    need(not destination.exists() and not destination.is_symlink(), 'Output collision')
    with archive.open(item) as source, destination.open('xb') as target:
        shutil.copyfileobj(source, target, 1024 * 1024)
    need(destination.stat().st_size == item.file_size, 'Extracted member size differs')


def recover(artifact, stage, provenance, root=ROOT):
    artifact, stage, provenance = map(Path, (artifact, stage, provenance))
    need(ordinary(artifact), 'Artifact must be an ordinary, non-hardlinked file')
    need(stage.is_dir() and not stage.is_symlink(), 'Fresh staging directory required')
    pins = json.loads((root / 'manifest/verified-recovery-input.json').read_text())
    need(pins['schema'] == 'ast.verified-recovery-input.v1' and
         pins['repository'] == 'Mikeyphw/arm64-static-tools' and pins['conclusion'] == 'success',
         'Unknown recovery input profile')
    need(digest(artifact) == pins['artifact_sha256'], 'Hosted artifact SHA-256 mismatch')
    for name, key in (('lock.json', 'lock_sha256'), ('sources.json', 'sources_sha256'),
                      ('plugins.json', 'plugin_lock_sha256')):
        need(digest(root / 'manifest' / name) == pins[key], f'Current {name} differs from verified input')
    lock_raw = (root / 'manifest/lock.json').read_bytes()
    sources_raw = (root / 'manifest/sources.json').read_bytes()
    locked = json.loads(lock_raw)['tools']
    source_policy = {x['name']: x for x in json.loads(sources_raw)['tools']}
    need(len(locked) == 31 and len({x['name'] for x in locked}) == 31,
         'Recovery input requires exact 31-tool lock')
    plugins = json.loads((root / 'manifest/plugins.json').read_text())['plugins']
    with tempfile.TemporaryDirectory(prefix='ast-verified-input-') as td:
        old = Path(td) / 'old-module.zip'
        with zipfile.ZipFile(artifact) as outer:
            names = inventory(outer)
            expected = {pins['module_path'], pins['module_path'] + '.sha256',
                        'manifest/lock.json', 'build/provenance.json'}
            need(set(names) == expected, 'Unexpected hosted artifact inventory')
            need(outer.read('manifest/lock.json') == lock_raw, 'Artifact lock drift')
            old_provenance = outer.read('build/provenance.json')
            need(json.loads(old_provenance) == {'schema': 1, 'architecture': 'arm64', 'tools': locked},
                 'Historical binary qualification provenance drift')
            sidecar = outer.read(pins['module_path'] + '.sha256').decode().split()
            need(len(sidecar) == 2 and sidecar[0] == pins['module_sha256'], 'Historical ZIP sidecar drift')
            extract_exact(outer, names[pins['module_path']], old, 256 * 1024 * 1024)
        need(digest(old) == pins['module_sha256'], 'Historical module ZIP digest mismatch')
        with zipfile.ZipFile(old) as archive:
            names = inventory(archive)
            prefix = 'system/etc/arm64-static-tools/'
            need(archive.read(prefix + 'lock.json') == lock_raw and
                 archive.read(prefix + 'sources.json') == sources_raw and
                 archive.read(prefix + 'provenance.json') == old_provenance,
                 'Historical ZIP metadata differs from qualified inputs')
            expected_bins = {'system/bin/' + x['name'] for x in locked}
            need({name for name, info in names.items() if name.startswith('system/bin/') and
                  not info.is_dir()} == expected_bins, 'Historical binary inventory drift')
            for entry in locked:
                name = entry['name']
                member = 'system/bin/' + name
                target = stage / member
                need(names[member].file_size == entry['size'], f'{name}: locked size drift')
                extract_exact(archive, names[member], target)
                need(digest(target) == entry['sha256'], f'{name}: locked binary digest mismatch')
                observed = qualify(source_policy[name], target)
                need(all(observed[k] == entry[k] for k in ('static', 'needed', 'interpreter')),
                     f'{name}: ELF qualification drift')
                target.chmod(0o755)
            plugin_provenance = archive.read('ast/plugins-provenance.json')
            records = json.loads(plugin_provenance)
            need(len(records) == len(plugins), 'Offline plugin inventory drift')
            total = 0
            for pin, row in zip(plugins, records):
                need((row['name'], row['source'], row['commit'], row['tree']) ==
                     (pin['name'], pin['repo'], pin['commit'], pin['tree']), 'Offline plugin identity drift')
                plugin_root = 'ast/zinit/' if pin['name'] == 'zinit' else 'ast/plugins/' + pin['name'] + '/'
                members = [(n, i) for n, i in names.items() if n.startswith(plugin_root) and not i.is_dir()]
                need(len(members) == row['files'], 'Offline plugin member count drift')
                for n, info in members:
                    total += info.file_size
                    need(total <= MAX_SELECTED_TOTAL, 'Offline plugins exceed size bound')
                    extract_exact(archive, info, stage / n, 2_000_000)
            (stage / 'ast/plugins-provenance.json').write_bytes(plugin_provenance)
    provenance.parent.mkdir(parents=True, exist_ok=True)
    provenance.write_bytes(old_provenance)
    evidence = {'schema': 'ast.verified-recovery-receipt.v1',
                'input': pins, 'binary_count': len(locked), 'plugin_count': len(plugins),
                'mode': 'previously-verified-original-inputs-current-elf-requalification',
                'current_hosted_ci': 'NOT_ESTABLISHED'}
    (stage / 'system/etc/arm64-static-tools/recovered-input-provenance.json').write_text(
        json.dumps(evidence, indent=2, sort_keys=True) + '\n')
    print(f'AST_VERIFIED_RECOVERY_INPUT_PASS tools={len(locked)} plugins={len(plugins)}')


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument('--artifact', required=True, type=Path)
    p.add_argument('--stage', required=True, type=Path)
    p.add_argument('--provenance', required=True, type=Path)
    args = p.parse_args()
    try:
        recover(args.artifact, args.stage, args.provenance)
    except (OSError, ValueError, KeyError, RuntimeError, zipfile.BadZipFile) as exc:
        raise SystemExit('AST_VERIFIED_RECOVERY_INPUT_REFUSED ' + str(exc)) from exc


if __name__ == '__main__':
    main()
