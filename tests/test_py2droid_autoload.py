"""Optional Py2Droid environment contract: never run user profiles as root."""
from __future__ import annotations
import os
from pathlib import Path
import subprocess
import tempfile
import unittest
from shell_test_support import ROOT, ShellFixture

ENTRY=(ROOT/'module/ast/entrypoint.sh').read_text()
ACTIVATION='ast_py2droid_activate() {' + ENTRY.split('ast_py2droid_activate() {',1)[1].split('\nast_py2droid_activate "${1:-}"',1)[0]

class Py2DroidActivationTests(unittest.TestCase):
    def setUp(self):
        self.t=tempfile.TemporaryDirectory(prefix='ast-py2droid-')
        self.addCleanup(self.t.cleanup)
        self.root=Path(self.t.name)
        self.py=self.root/'external'
        (self.py/'usr/bin').mkdir(parents=True)
        (self.py/'usr/lib').mkdir()
        (self.py/'.local/bin').mkdir(parents=True)
        (self.py/'usr/etc/ssl').mkdir(parents=True)
        (self.py/'usr/etc/ssl/cacert.pem').write_text('fixture')
        (self.py/'usr/bin/python3').write_text('#!/bin/sh\nexit 0\n')
        (self.py/'usr/bin/python3').chmod(0o755)
        (self.py/'.shrc').write_text('touch '+str(self.root/'UNTRUSTED_EXECUTED')+'\n')
        (self.py/'env.sh').write_text('. '+str(self.py/'.shrc')+'\n')
        (self.root/'ast/system/bin').mkdir(parents=True)

    def run_probe(self,argument='',extra=None):
        shell='''id() { printf 1000; }
AST_ROOT="$AST_TEST_ROOT"
PATH="/sbin:/system/bin:/bin:/usr/bin"
HOME="$AST_TEST_ROOT/home"
TMPDIR="$AST_TEST_ROOT/tmp"
XDG_CACHE_HOME="$AST_TEST_ROOT/cache"
AST_STATE="$AST_TEST_ROOT"
'''+ACTIVATION+'''
ast_py2droid_activate "$1"
printf 'state=%s\\npy=%s\\nbase=%s\\nhome=%s\\ntmp=%s\\ncache=%s\\npath=%s\\n' "$AST_PY2DROID_STATUS" "${PYTHONHOME:-}" "${PYTHONUSERBASE:-}" "$HOME" "$TMPDIR" "$XDG_CACHE_HOME" "$PATH"
'''
        env={**os.environ,'AST_TEST_ROOT':str(self.root/'ast'),
             'AST_TEST_PY2DROID_ROOT':str(self.py),'AST_UNIT_FIXTURE':'1'}
        for x in ('PYTHONHOME','PYTHONUSERBASE','AST_SAFE'):
            env.pop(x,None)
        env.update(extra or {})
        return subprocess.run(['sh','-c',shell,'ast_py2droid_test',argument],
                              env=env,capture_output=True,text=True,timeout=10)

    def test_automatic_export_preserves_ast_home_and_no_profile_source(self):
        r=self.run_probe()
        self.assertEqual(r.returncode,0,r.stderr)
        self.assertIn('state=available-unprobed',r.stdout)
        self.assertIn('py='+str(self.py/'usr'),r.stdout)
        self.assertIn('base='+str(self.py/'.local'),r.stdout)
        self.assertIn('home='+str(self.root/'ast/home'),r.stdout)
        self.assertIn('tmp='+str(self.root/'ast/tmp'),r.stdout)
        self.assertIn('cache='+str(self.root/'ast/cache'),r.stdout)
        self.assertIn(str(self.py/'usr/bin'),r.stdout)
        self.assertFalse((self.root/'UNTRUSTED_EXECUTED').exists())

    def test_missing_or_symlinked_install_is_not_activated(self):
        (self.py/'usr/bin/python3').unlink()
        r=self.run_probe()
        self.assertIn('state=incomplete',r.stdout)
        self.assertIn('py=\n',r.stdout)
        (self.py/'usr/bin').rename(self.py/'usr/real-bin')
        (self.py/'usr/bin').symlink_to(self.py/'usr/real-bin')
        r=self.run_probe()
        self.assertIn('state=unsafe-layout',r.stdout)
        self.assertFalse((self.root/'UNTRUSTED_EXECUTED').exists())

    def test_safe_mode_explicitly_disables_external_runtime(self):
        r=self.run_probe('safe')
        self.assertIn('state=safe-disabled',r.stdout)
        self.assertIn('py=\n',r.stdout)

    def test_source_does_not_import_upstream_environment_scripts(self):
        self.assertNotIn('. "$AST_PY2DROID_ROOT/env.sh"',ENTRY)
        self.assertNotIn('. "$AST_PY2DROID_ROOT/.shrc"',ENTRY)
        self.assertIn('ast_py2droid_activate "${1:-}"',ENTRY)
        self.assertIn('exec "$PYTHONHOME/bin/python3" "$@"',ENTRY)
        self.assertIn('py2droid doctor',ENTRY)

class PromisedShellFeatureTests(ShellFixture):
    def test_unknown_version_can_still_read_known_module_columns(self):
        import sqlite3
        with sqlite3.connect(self.db) as c:c.execute('PRAGMA user_version=6')
        r=self.cli('vector','list',timeout=25)
        self.assertEqual(r.returncode,0,r.stderr)
        self.assertIn('Read-only:',r.stdout)
        self.assertIn('com.example.one',r.stdout)

    def test_plain_diagnostics_json_and_private_export(self):
        output=self.root/'tmp/report.json'
        r=self.cli('doctor','--json','--export',str(output))
        self.assertEqual(r.returncode,0,r.stderr)
        import json
        content=json.loads(r.stdout)
        self.assertTrue(content['shell_only'])
        self.assertEqual(content,json.loads(output.read_text()))
        self.assertEqual(output.stat().st_mode&0o777,0o600)
        r=self.cli('doctor','--export',str(output))
        self.assertEqual(r.returncode,2,r.stderr)

    def test_recovery_rescue_disables_all_installed_modules(self):
        rc,out,sent=self.tty(['modules','rescue'],'DISABLE ALL',timeout=25)
        self.assertEqual(rc,0,out)
        self.assertTrue(sent)
        self.assertTrue((self.root/'modules/example/disable').exists())

    def test_rescue_noninteractive_refused(self):
        r=self.cli('modules','rescue')
        self.assertEqual(r.returncode,2,r.stderr)
        self.assertFalse((self.root/'modules/example/disable').exists())

    def test_snapshot_ownership_mode_drift_refused_before_restore(self):
        rc,out,sent=self.tty(['backups','create'],'BACKUP CONFIG',timeout=25)
        self.assertEqual(rc,0,out)
        saved=next((self.root/'backups').glob('vector-*'))
        (saved/'config/modules_config.db').chmod(0o644)
        r=self.cli('backups','restore',saved.name)
        self.assertEqual(r.returncode,2,r.stderr)
        self.assertFalse(list(self.root.glob('config.ast-rollback-*')))

    def test_snapshot_metadata_manifest_tamper_refused(self):
        rc,out,sent=self.tty(['backups','create'],'BACKUP CONFIG',timeout=25)
        self.assertEqual(rc,0,out)
        saved=next((self.root/'backups').glob('vector-*'))
        (saved/'metadata.tsv').write_text('attacker\n')
        r=self.cli('backups','restore',saved.name)
        self.assertEqual(r.returncode,2,r.stderr)

    def test_backup_list_marks_verified_and_corrupted_snapshots(self):
        rc,out,sent=self.tty(['backups','create'],'BACKUP CONFIG',timeout=25)
        self.assertEqual(rc,0,out)
        saved=next((self.root/'backups').glob('vector-*'))
        good=self.cli('backups','list')
        self.assertEqual(good.returncode,0,good.stderr)
        self.assertIn(saved.name+'\tVERIFIED',good.stdout)
        (saved/'config/modules_config.db').write_bytes(b'corrupted')
        bad=self.cli('backups','list')
        self.assertEqual(bad.returncode,0,bad.stderr)
        self.assertIn(saved.name+'\tINVALID',bad.stdout)
        attempt=self.cli('backups','restore',saved.name)
        self.assertEqual(attempt.returncode,2,attempt.stderr)

if __name__=='__main__':unittest.main()
