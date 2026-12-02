"""R06: exercise real candidate/acceptance orchestration with isolated fixtures.

The fake remote and relocated device fixture never claim real hosted or device
acceptance. The hosted build independently verifies the real 31-tool ZIP.
"""
from __future__ import annotations
import copy
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch
from zipfile import ZipFile

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'scripts'))
import release_candidate as rc
import release_publish as rp

COMMIT = '1' * 40
TREE = '2' * 40
RUN = 2026
REPO = rc.REPO


class CandidateFixture:
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name) / 'source'; self.root.mkdir()
        (self.root / 'manifest').mkdir(); (self.root / 'manifest/lock.json').write_text('{}\n')
        (self.root / 'updates').mkdir(); (self.root / 'updates/CHANGELOG.md').write_text('# Reviewed notes\n')
        self.zip = Path(self.temp.name) / 'arm64-static-tools-0.8.0.zip'
        with ZipFile(self.zip, 'w') as z:
            z.writestr('module.prop', 'id=arm64_static_tools\nversion=0.8.0\nversionCode=8\nupdateJson=https://github.com/' + REPO + '/releases/latest/download/update.json\n')
            z.writestr('customize.sh', 'installer')
            z.writestr('ast/entrypoint.sh', 'entrypoint')
            z.writestr('system/bin/zsh', 'zsh')
            z.writestr('ast/plugins/example/file with spaces', 'plugin')
        self.out = Path(self.temp.name) / 'candidate'
        # Deliberately synthetic miniature archive: exercise candidate logic,
        # not the independent full ARM64 package gate or actual hardware.
        self.bind = patch.object(rc, 'bind_source'); self.bind.start(); self.addCleanup(self.bind.stop)
        self.zip_gate = patch.object(rc.module_zip, 'verify', return_value={'files': 5, 'tools': 1, 'plugins': 1, 'uncompressed_bytes': 200})
        self.zip_gate.start(); self.addCleanup(self.zip_gate.stop)
        self.identity = rc.generate(self.root, self.zip, self.out, repository=REPO, commit=COMMIT, tree=TREE, run_id=RUN)
        self.args = dict(repository=REPO, commit=COMMIT, tree=TREE, run_id=RUN)

    def observation(self, mode):
        x = {k: self.identity[k] for k in ('repository', 'source_commit', 'source_tree', 'candidate_run_id', 'version', 'version_code', 'zip_sha256')}
        return {'schema': rc.DEVICE_SCHEMA, 'candidate': x, 'mode': mode, 'boot_sha256': ('a' if mode == 'android' else 'b') * 64,
                'installed_roster_sha256': self.identity['installed_roster_sha256'],
                'checks': {k: 'PASS' for k in rc.COMMON_PROBES + (rc.RECOVERY_PROBES if mode == 'recovery' else ())},
                'bootdiag': None if mode == 'android' else {'manifest_sha256': 'c' * 64, 'current_recovery_bound': True}}

    def acceptance(self):
        return rc.assemble(self.identity, self.observation('android'), self.observation('recovery'), 'KernelSU',
                           {k: True for k in rc.MANUAL}, {k: 'NOT_TESTED' for k in rc.OPTIONAL})



class CandidateTests(CandidateFixture, unittest.TestCase):
    def test_candidate_roundtrip_reproducible_and_roster(self):
        self.assertEqual(rc.verify(self.root, self.out, **self.args), self.identity)
        self.assertEqual(self.identity['installed_file_count'], 4)
        second = self.out.with_name('second')
        rc.generate(self.root, self.zip, second, **self.args)
        for file in self.out.iterdir():
            self.assertEqual(file.read_bytes(), (second / file.name).read_bytes())
        subprocess.run(['sh', '-n', str(self.out / 'device-check.sh')], check=True)
        with self.assertRaisesRegex(ValueError, 'already exists'):
            rc.generate(self.root, self.zip, self.out, **self.args)

    def test_metadata_tamper_refused_even_if_digest_rewritten(self):
        (self.out / 'update.json').write_text('{}\n')
        identity = copy.deepcopy(self.identity)
        identity['assets']['update.json'] = rc.metadata.digest(self.out / 'update.json')
        (self.out / 'candidate.json').write_bytes(rc.canonical(identity))
        with self.assertRaisesRegex(ValueError, 'metadata differs'):
            rc.verify(self.root, self.out, **self.args)

    def test_checker_tamper_refused(self):
        (self.out / 'device-check.sh').write_text('exit 0\n')
        with self.assertRaisesRegex(ValueError, 'checker differs'):
            rc.verify(self.root, self.out, **self.args)

    def test_extra_asset_refused(self):
        (self.out / 'unexpected').touch()
        with self.assertRaisesRegex(ValueError, 'roster differs'):
            rc.verify(self.root, self.out, **self.args)

    def test_wrong_run_or_commit_refused(self):
        for field, bad in [('run_id', RUN + 1), ('commit', '3' * 40)]:
            with self.subTest(field=field):
                with self.assertRaises(ValueError):
                    rc.verify(self.root, self.out, **{**self.args, field: bad})

    def test_invalid_json_duplicate_and_nan(self):
        for raw in ('{"a":1,"a":2}', '{"a":NaN}'):
            with self.assertRaises(ValueError): rc.strict_json(raw)

    def test_acceptance_exact_and_optional_not_inferred(self):
        result = rc.validate_acceptance(self.identity, self.acceptance())
        self.assertEqual(result['manager'], 'KernelSU')
        self.assertEqual(set(result['optional'].values()), {'NOT_TESTED'})
        self.assertIn('operator-attested', result['scope'])

    def test_acceptance_rejects_false_missing_and_drift(self):
        controls = [lambda v: v['manual'].pop(rc.MANUAL[0]),
                    lambda v: v['manual'].__setitem__(rc.MANUAL[0], False),
                    lambda v: v['manual'].__setitem__(rc.MANUAL[0], 1),
                    lambda v: v['android']['candidate'].__setitem__('zip_sha256', 'd'*64),
                    lambda v: v['recovery']['candidate'].__setitem__('source_commit', 'd'*40),
                    lambda v: v['recovery'].__setitem__('boot_sha256', v['android']['boot_sha256']),
                    lambda v: v['android']['checks'].__setitem__('sqlite_memory','FAIL'),
                    lambda v: v['recovery']['checks'].pop('bootdiag_verify'),
                    lambda v: v['recovery']['bootdiag'].__setitem__('current_recovery_bound', False),
                    lambda v: v['android'].__setitem__('bootdiag', {}),
                    lambda v: v.__setitem__('candidate_sha256','e'*64),
                    lambda v: v.__setitem__('manager','unknown'),
                    lambda v: v['optional'].__setitem__('py2droid_runtime','SKIPPED_PASS')]
        for i, control in enumerate(controls):
            with self.subTest(control=i):
                v = self.acceptance(); control(v)
                with self.assertRaises(ValueError): rc.validate_acceptance(self.identity, v)


class FakeRemote:
    """Controlled GitHub transport, no network or repository mutations."""
    def __init__(self, source):
        self.source = source; self.head = COMMIT; self.draft = None; self.stable = None
        self.created = 0; self.published = 0; self.assets = {}; self.previous = []
        self.bad_run = False; self.bad_ci = False; self.expired = False; self.tamper_upload = False
        self.tag_conflict = False; self.inventory_fails = False; self.head_moves_after_draft = False
        self.run = {'id': RUN, 'head_sha': COMMIT, 'head_branch': 'master', 'workflow_id': 99, 'path': '.github/workflows/release.yml',
                    'event': 'workflow_dispatch', 'status': 'completed', 'conclusion': 'success',
                    'repository': {'full_name': REPO}, 'head_repository': {'full_name': REPO}}

    def api(self, suffix, *, paginate=False):
        if suffix == '/actions/workflows/release.yml': return {'id': 99}
        if suffix == f'/actions/runs/{RUN}': return {**self.run, 'head_sha': 'f'*40} if self.bad_run else self.run
        if suffix.startswith(f'/actions/runs/{RUN}/artifacts?'):
            return [{'artifacts': [{'id': 50, 'name': rp.ARTIFACT, 'expired': self.expired, 'size_in_bytes': 1234}]}]
        if suffix.startswith(f'/actions/workflows/{rp.PACKAGE_WORKFLOW_ID}/runs?'):
            return [{'workflow_runs': [{'id': 300, 'head_sha': COMMIT, 'head_branch': 'master', 'event': 'push',
                       'workflow_id': rp.PACKAGE_WORKFLOW_ID, 'repository': {'full_name': REPO}, 'status': 'completed',
                       'conclusion': 'failure' if self.bad_ci else 'success', 'run_number': 1, 'run_attempt': 1}]}]
        if suffix == '/releases/latest': return self.stable or self.previous[0]
        raise AssertionError(suffix)

    def branch_head(self): return 'f'*40 if self.head_moves_after_draft and self.draft else self.head
    def releases(self):
        if self.inventory_fails: raise subprocess.CalledProcessError(1, ['gh', 'api'])
        return self.previous + ([self.draft] if self.draft else [])
    def tag_refs(self, tag):
        if self.tag_conflict: return {'refs/tags/' + tag: 'f'*40}
        return {'refs/tags/' + tag: COMMIT} if self.stable else {}
    def fetch_candidate(self, run_id, target):
        for f in self.source.iterdir(): shutil.copyfile(f, target / f.name)
    def create_draft(self, tag, commit, folder, names):
        self.created += 1
        self.assets = {name: (folder / name).read_bytes() for name in names}
        self.draft = {'id': 75, 'tag_name': tag, 'target_commitish': commit, 'draft': True, 'prerelease': False,
                      'assets': [{'name': name} for name in names], 'html_url': 'https://example.invalid/fixture'}
    def download_release(self, tag, folder, pattern):
        for name, data in self.assets.items():
            if pattern == '*' or pattern == name:
                (folder / name).write_bytes(b'tampered' if self.tamper_upload and name == 'update.json' else data)
    def publish_draft(self, tag):
        self.published += 1; self.draft['draft'] = False; self.stable = self.draft


class PublicationTests(CandidateFixture, unittest.TestCase):
    def publish(self, remote, acceptance=None, approve='PUBLISH VERIFIED CANDIDATE'):
        return rp.publish(self.root, remote, commit=COMMIT, tree=TREE, run_id=RUN,
                          acceptance=acceptance if acceptance is not None else self.acceptance(), approve=approve)

    def test_publish_exact_candidate_and_no_raw_device_reports(self):
        remote = FakeRemote(self.out)
        result = self.publish(remote)
        self.assertTrue(result['published']); self.assertEqual(remote.published, 1)
        self.assertEqual(remote.assets[self.zip.name], self.zip.read_bytes())
        self.assertEqual(result['package_run_id'], 300)
        qualification = json.loads(remote.assets['qualification.json'])
        self.assertNotIn('boot_sha256', json.dumps(qualification))
        self.assertNotIn('manual', qualification['device'])
        with self.assertRaisesRegex(ValueError, 'already exists'):
            self.publish(remote)
        self.assertEqual(remote.created, 1)

    def test_prepublication_refusals_no_mutations(self):
        for field in ('bad_run','bad_ci','expired','tag_conflict','inventory_fails'):
            with self.subTest(field=field):
                remote = FakeRemote(self.out); setattr(remote, field, True)
                with self.assertRaises((ValueError,subprocess.CalledProcessError)): self.publish(remote)
                self.assertEqual((remote.created,remote.published),(0,0))
        remote=FakeRemote(self.out);remote.head='f'*40
        with self.assertRaisesRegex(ValueError, 'Master'): self.publish(remote)
        remote=FakeRemote(self.out)
        with self.assertRaisesRegex(ValueError, 'confirmation'): self.publish(remote,approve='')
        bad=self.acceptance();bad['manual'][rc.MANUAL[0]]=False
        with self.assertRaisesRegex(ValueError,'acceptance incomplete'): self.publish(remote,acceptance=bad)
        self.assertEqual((remote.created,remote.published),(0,0))

    def test_tampered_draft_retained_not_published(self):
        remote=FakeRemote(self.out);remote.tamper_upload=True
        with self.assertRaisesRegex(ValueError, 'Draft asset readback'): self.publish(remote)
        self.assertEqual((remote.created,remote.published),(1,0))
        self.assertTrue(remote.draft['draft'])
        with self.assertRaisesRegex(ValueError,'already exists'): self.publish(remote)
        self.assertEqual(remote.created,1)

    def test_branch_moves_before_publication(self):
        remote=FakeRemote(self.out);remote.head_moves_after_draft=True
        with self.assertRaisesRegex(ValueError,'Master changed before publication'): self.publish(remote)
        self.assertEqual((remote.created,remote.published),(1,0))

    def test_release_inventory_drift_after_draft(self):
        remote=FakeRemote(self.out)
        original=remote.create_draft
        def race(*args):
            original(*args)
            remote.previous.append({'id':91,'tag_name':'v9.0.0','draft':False,'prerelease':False,'assets':[]})
        remote.create_draft=race
        with self.assertRaisesRegex(ValueError,'Release inventory changed before publication'):
            self.publish(remote)
        self.assertEqual((remote.created,remote.published),(1,0))

    def test_previous_version_monotonic_and_missing_feed(self):
        for code, missing in [(8,False),(9,False),(7,True)]:
            remote=FakeRemote(self.out)
            tag='v0.7.0';prefix=f'https://github.com/{REPO}/releases/download/{tag}/'
            remote.previous=[{'id':10,'draft':False,'prerelease':False,'tag_name':tag,
                              'assets':[{'name':'update.json'}]+([] if missing else [{'name':'integrity.json'}])}]
            remote.assets={'update.json':rc.canonical({'version':'0.7.0','versionCode':code,'zipUrl':prefix+'arm64-static-tools-0.7.0.zip','changelog':prefix+'changelog.md'}),
                           'integrity.json':rc.canonical({'moduleId':'arm64_static_tools','version':'0.7.0','versionCode':code,'zipSha256':'a'*64})}
            with self.assertRaises(ValueError): self.publish(remote)
            self.assertEqual((remote.created,remote.published),(0,0))


class DeviceCheckerFixture(unittest.TestCase):
    """Relocated filesystem and command fixtures; never physical acceptance."""
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory();self.addCleanup(self.tmp.cleanup)
        self.base=Path(self.tmp.name);self.root=self.base/'modules/arm64_static_tools';self.root.mkdir(parents=True)
        self.bin=self.base/'commands';self.bin.mkdir()
        self.launcher=self.base/'ast';self.diag=self.base/'state/diagnostics/bootdiag-test';self.diag.mkdir(parents=True)
        self.boot=self.base/'boot_id';self.boot.write_text('fixture-android\n')
        self.marker=self.base/'recovery-marker'
        self.script('id','echo 0',directory=self.bin)
        self.script('uname','echo aarch64',directory=self.bin)
        self.script('getprop','echo 1',directory=self.bin)
        (self.root/'system/bin').mkdir(parents=True);(self.root/'ast').mkdir()
        shutil.copyfile(shutil.which('jq'),self.root/'system/bin/jq');(self.root/'system/bin/jq').chmod(0o755)
        self.script('sqlite3','echo 1',directory=self.root/'system/bin')
        self.script('zsh','printf AST_ZSH_OK',directory=self.root/'system/bin')
        self.script('entrypoint.sh',f'''case "$1" in
 doctor) printf '{{"mode":"%s","root":"{self.root}","offline":true,"shell_only":true}}\\n' "$FIX_MODE";;
 --) shift; exec "$@";;
 modules|vector|backups|bootdiag) :;;
 *) exit 2;;
esac''',directory=self.root/'ast')
        shutil.copyfile(self.root/'ast/entrypoint.sh',self.launcher);self.launcher.chmod(0o755)
        rows=[]
        for p in sorted(self.root.rglob('*')):
            if p.is_file(): rows.append({'path':p.relative_to(self.root).as_posix(),'sha256':rc.metadata.digest(p),'executable':True})
        self.identity={'repository':REPO,'source_commit':COMMIT,'source_tree':TREE,'candidate_run_id':RUN,'version':'0.8.0','version_code':8,'zip_sha256':'d'*64,'installed_roster_sha256':rc.digest(rc.canonical(rows))}
        source=rc.device_script(self.identity,rows).decode()
        # Only test copy relocates hardcoded paths and uses controlled hardware
        # probes. Production checker has no fixture route or root override.
        replacements={'PATH=/sbin:/system/bin:/system/xbin:/bin:/usr/bin':f'PATH={self.bin}:/bin:/usr/bin',
                      '/data/adb/modules/arm64_static_tools':str(self.root),'/data/local/tmp/ast':str(self.launcher),
                      '/data/adb/modules_update/arm64_static_tools':str(self.base/'staged'),
                      '/proc/sys/kernel/random/boot_id':str(self.boot),'/sbin/recovery':str(self.marker),
                      '/twres':str(self.base/'twres'),'/etc/recovery.fstab':str(self.base/'fstab'),
                      '/data/adb/arm64-static-tools/diagnostics':str(self.diag.parent)}
        for old,new in replacements.items(): source=source.replace(old,new)
        self.checker=self.base/'device-check.sh';self.checker.write_text(source)

    def script(self,name,body,*,directory):
        p=directory/name;p.write_text('#!/bin/sh\n'+body+'\n');p.chmod(0o755);return p
    def run_mode(self,mode,report=None):
        return subprocess.run(['sh',str(self.checker),mode]+([report] if report else []),capture_output=True,text=True,
                              env={**os.environ,'FIX_MODE':mode},timeout=20)
    def recovery(self):
        self.marker.touch();self.boot.write_text('fixture-recovery\n')
        (self.diag/'manifest.json').write_text(json.dumps({'mode':'recovery','current_recovery_boot_id':'fixture-recovery','historical_boot_identity':'UNATTRIBUTED','raw_private_logs':True}))
    def test_observations_and_distinct_boots(self):
        a=self.run_mode('android');self.assertEqual(a.returncode,0,a.stderr)
        rc.verify_observation(self.identity,json.loads(a.stdout),'android')
        self.recovery();b=self.run_mode('recovery','bootdiag-test');self.assertEqual(b.returncode,0,b.stderr)
        rc.verify_observation(self.identity,json.loads(b.stdout),'recovery')
        self.assertNotEqual(json.loads(a.stdout)['boot_sha256'],json.loads(b.stdout)['boot_sha256'])
    def test_missing_or_drifted_runtime_and_markers_refused(self):
        p=self.root/'system/bin/zsh';original=p.read_bytes()
        p.write_text('modified');self.assertNotEqual(self.run_mode('android').returncode,0)
        p.write_bytes(original);p.chmod(0o644);self.assertNotEqual(self.run_mode('android').returncode,0)
        p.chmod(0o755);(self.root/'disable').touch();self.assertNotEqual(self.run_mode('android').returncode,0)
        (self.root/'disable').unlink();self.launcher.write_text('wrong launcher');self.assertNotEqual(self.run_mode('android').returncode,0)
    def test_unexpected_runtime_file_and_symlink_refused(self):
        p=self.root/'system/bin/unreviewed'
        p.write_text('unexpected');r=self.run_mode('android')
        self.assertNotEqual(r.returncode,0);self.assertIn('runtime_roster_mismatch',r.stderr)
        p.unlink();p.symlink_to('jq');r=self.run_mode('android')
        self.assertNotEqual(r.returncode,0);self.assertIn('unexpected_runtime_node',r.stderr)
    def test_refuse_wrong_boot_or_stale_diagnostics(self):
        self.assertNotEqual(self.run_mode('recovery','bootdiag-test').returncode,0)
        self.recovery();self.assertNotEqual(self.run_mode('android').returncode,0)
        self.boot.write_text('other-boot\n');r=self.run_mode('recovery','bootdiag-test')
        self.assertNotEqual(r.returncode,0);self.assertIn('report_not_bound',r.stderr)
        self.assertNotEqual(self.run_mode('recovery','../../bad').returncode,0)
    def test_production_no_test_path_override(self):
        raw=rc.device_script(self.identity,[{'path':'ast/entrypoint.sh','sha256':'f'*64,'executable':True}])
        self.assertIn(b'unset AST_UNIT_FIXTURE',raw)
        self.assertIn(b'root=/data/adb/modules/arm64_static_tools',raw)


class WorkflowTests(unittest.TestCase):
    def test_workflow_guard_permissions_and_syntax(self):
        text=(ROOT/'.github/workflows/release.yml').read_text()
        event=text.split('\non:\n',1)[1].split('\npermissions:',1)[0]
        self.assertIn('  workflow_dispatch:',event)
        self.assertNotIn('  push:',event); self.assertNotIn('  pull_request:',event)
        guard=text.split('  dispatch-guard:\n',1)[1].split('  prepare:\n',1)[0]
        prepare=text.split('  prepare:\n',1)[1].split('  publish:\n',1)[0]
        publish=text.split('  publish:\n',1)[1]
        self.assertIn('contents: read',prepare);self.assertNotIn('contents: write',prepare)
        self.assertIn('contents: write',publish);self.assertIn('needs: dispatch-guard',publish)
        self.assertIn('cancel-in-progress: false',text)
        self.assertIn('AST_CONFIRMATION',guard);self.assertIn('|| exit 2',guard)
        # Inline and multiline run blocks are direct shell source; no workflow
        # expressions are interpolated into them. GitHub parses workflow YAML.
        lines=text.splitlines()
        for i,line in enumerate(lines):
            if line.startswith('        run: '):
                shell=line.split('run: ',1)[1]
                if shell=='|':
                    block=[]
                    for child in lines[i+1:]:
                        if not child.startswith('          '):break
                        block.append(child[10:])
                    shell='\n'.join(block)+'\n'
                self.assertNotIn('${{',shell)
                subprocess.run(['bash','-n'],input=shell,text=True,check=True)
        self.assertIn('sqlite3 jq zsh',text);self.assertEqual(text.count('make check package'),1)
        self.assertNotIn('make fetch',text)
        self.assertIn('inputs.confirmation',publish)
        self.assertIn('release.yml',(ROOT/'.github/workflows/package.yml').read_text())


if __name__=='__main__': unittest.main()
