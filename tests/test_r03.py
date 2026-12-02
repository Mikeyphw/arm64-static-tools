"""Current R03 compatibility: Vector v5 immutable/schema tests and shell backup
safety. Host SQLite is real on GitHub; isolated adapter only for local previews.
"""
from __future__ import annotations
import os
import sqlite3
from pathlib import Path
import unittest
from shell_test_support import ShellFixture

class ShellVectorTests(ShellFixture):
    def test_v5_read_only_listing(self):
        before=self.db.read_bytes()
        r=self.cli('vector','list')
        self.assertEqual(r.returncode,0,r.stderr)
        self.assertIn('reviewed v5',r.stdout)
        self.assertIn('com.example.one\tenabled',r.stdout)
        self.assertEqual(before,self.db.read_bytes())

    def test_scopes_are_listed(self):
        r=self.cli('vector','scopes')
        self.assertEqual(r.returncode,0,r.stderr)
        self.assertIn('com.example.target',r.stdout)

    def test_unknown_schema_read_only(self):
        with sqlite3.connect(self.db) as c:c.execute('PRAGMA user_version=4')
        before=self.db.read_bytes()
        r=self.cli('vector','list')
        self.assertEqual(r.returncode,0,r.stderr)
        self.assertIn('Read-only',r.stdout)
        self.assertEqual(self.db.read_bytes(),before)

    def test_lookalike_v5_schema_read_only(self):
        with sqlite3.connect(self.db) as c:
            c.execute('ALTER TABLE modules ADD COLUMN extra INTEGER')
        r=self.cli('vector','list')
        self.assertEqual(r.returncode,0,r.stderr)
        self.assertIn('Read-only',r.stdout)

    def test_mutation_requires_tty_and_no_backup(self):
        before=self.state()
        r=self.cli('vector','disable','com.example.one')
        self.assertEqual(r.returncode,2,r.stderr)
        self.assertEqual(self.state(),before)
        self.assertEqual(list((self.root/'backups').iterdir()),[])

    def test_sql_injection_is_refused(self):
        before=self.state()
        r=self.cli('vector','disable',"com.example.one';DROP TABLE modules;--")
        self.assertEqual(r.returncode,2,r.stderr)
        self.assertEqual(self.state(),before)

    def test_symlink_vector_database_refused(self):
        original=self.root/'config/db-real'
        self.db.rename(original)
        self.db.symlink_to(original)
        r=self.cli('vector','list')
        self.assertEqual(r.returncode,2,r.stderr)

    def test_verified_backup_then_wal_snapshot(self):
        # Actual WAL mode and data become part of the SQLite .backup snapshot.
        c=sqlite3.connect(self.db)
        c.execute('PRAGMA journal_mode=WAL')
        c.execute("INSERT INTO modules(module_pkg_name,apk_path,enabled) VALUES('com.example.wal','/app/wal.apk',1)")
        c.commit()
        rc,out,sent=self.tty(['backups','create'],'BACKUP CONFIG')
        self.assertEqual(rc,0,out)
        self.assertTrue(sent)
        snapshots=list((self.root/'backups').glob('vector-*'))
        self.assertEqual(len(snapshots),1)
        self.assertFalse((snapshots[0]/'config/modules_config.db-wal').exists())
        with sqlite3.connect(snapshots[0]/'config/modules_config.db') as saved:
            self.assertEqual(saved.execute('SELECT enabled FROM modules WHERE module_pkg_name="com.example.wal"').fetchone()[0],1)
        c.close()

    def test_backup_manifest_tamper_refused_before_restore(self):
        rc,out,sent=self.tty(['backups','create'],'BACKUP CONFIG')
        self.assertEqual(rc,0,out)
        saved=next((self.root/'backups').glob('vector-*'))
        (saved/'config/modules_config.db').write_bytes(b'corrupted')
        rc,out,sent=self.tty(['backups','restore',saved.name],f'RESTORE {saved.name}')
        self.assertEqual(rc,2,out)
        self.assertFalse(sent)
        self.assertEqual(self.state()[0][0],('com.example.one',1))

    def test_recovery_gate_cannot_be_bypassed_by_env_alone(self):
        (self.root/'recovery-marker').unlink()
        r=self.cli('vector','disable','com.example.one')
        self.assertEqual(r.returncode,2,r.stderr)
        self.assertIn('recovery',r.stderr.lower())

if __name__=='__main__':unittest.main()

class ShellVectorMutationAndRestoreTests(ShellFixture):
    def test_disable_enable_roundtrip_verified_backups(self):
        original=self.state()
        for action,expected in [('disable',0),('enable',1)]:
            rc,output,sent=self.tty(['vector',action,'com.example.one'],'VECTOR WRITE',timeout=25)
            self.assertEqual(rc,0,output)
            self.assertTrue(sent)
            self.assertEqual(self.state()[0][0][1],expected)
        self.assertEqual(self.state(),original)
        snapshots=list((self.root/'backups').glob('vector-*'))
        self.assertEqual(len(snapshots),2)

    def test_scope_add_remove_and_multiple_targets(self):
        rc,out,_=self.tty(['vector','scope-add','com.example.one','com.example.work','--user','10'],'VECTOR WRITE',timeout=25)
        self.assertEqual(rc,0,out)
        self.assertIn((1,'com.example.work',10),self.state()[1])
        rc,out,_=self.tty(['vector','scope-set','com.example.one','com.example.x','com.example.y'],'SCOPE SET',timeout=25)
        self.assertEqual(rc,0,out)
        self.assertEqual(self.state()[1],[(1,'com.example.work',10),(1,'com.example.x',0),(1,'com.example.y',0)])
        rc,out,_=self.tty(['vector','scope-remove','com.example.one','com.example.work','--user','10'],'VECTOR WRITE',timeout=25)
        self.assertEqual(rc,0,out)
        self.assertEqual(self.state()[1],[(1,'com.example.x',0),(1,'com.example.y',0)])
        rc,out,_=self.tty(['vector','scope-set','com.example.one','NONE'],'SCOPE SET',timeout=25)
        self.assertEqual(rc,0,out)
        self.assertEqual(self.state()[1],[])

    def test_scope_set_repeated_target_refused(self):
        before=self.state()
        r=self.cli('vector','scope-set','com.example.one','com.example.x','com.example.x')
        self.assertEqual(r.returncode,2,r.stderr)
        self.assertEqual(self.state(),before)
        self.assertEqual(list((self.root/'backups').iterdir()),[])

    def test_scope_set_no_target_refused(self):
        r=self.cli('vector','scope-set','com.example.one')
        self.assertEqual(r.returncode,2,r.stderr)

    def test_extra_unexpected_cli_arguments_refused(self):
        r=self.cli('vector','disable','com.example.one','EXTRA')
        self.assertEqual(r.returncode,2,r.stderr)

    def test_injected_sql_target_refused_before_backup(self):
        r=self.cli('vector','scope-add','com.example.one',"a'; DELETE FROM scope; --")
        self.assertEqual(r.returncode,2,r.stderr)
        self.assertEqual(list((self.root/'backups').iterdir()),[])

    def test_restore_requires_real_tty(self):
        rc,out,_=self.tty(['backups','create'],'BACKUP CONFIG',timeout=25)
        self.assertEqual(rc,0,out)
        name=next((self.root/'backups').glob('vector-*')).name
        result=self.cli('backups','restore',name)
        self.assertEqual(result.returncode,2,result.stderr)
        self.assertFalse(list(self.root.parent.glob('config.ast-rollback-*')))

    def test_verified_restore_retains_original_tree(self):
        rc,out,_=self.tty(['backups','create'],'BACKUP CONFIG',timeout=25)
        self.assertEqual(rc,0,out)
        name=next((self.root/'backups').glob('vector-*')).name
        # Simulate a later config edit, then restore the original snapshot.
        with sqlite3.connect(self.db) as c:c.execute("UPDATE modules SET enabled=0 WHERE module_pkg_name='com.example.one'")
        self.assertEqual(self.state()[0][0][1],0)
        rc,out,sent=self.tty(['backups','restore',name],'RESTORE '+name,timeout=25)
        self.assertEqual(rc,0,out)
        self.assertTrue(sent)
        self.assertEqual(self.state()[0][0][1],1)
        rollbacks=list((self.root).glob('config.ast-rollback-*'))
        self.assertEqual(len(rollbacks),1)
        with sqlite3.connect(rollbacks[0]/'modules_config.db') as c:
            self.assertEqual(c.execute('SELECT enabled FROM modules WHERE module_pkg_name="com.example.one"').fetchone()[0],0)

    def test_wrong_confirmation_refuses_write(self):
        before=self.state()
        rc,out,sent=self.tty(['vector','disable','com.example.one'],'NOT APPROVED',timeout=25)
        self.assertEqual(rc,2,out)
        self.assertTrue(sent)
        self.assertEqual(self.state(),before)
        self.assertEqual(list((self.root/'backups').iterdir()),[])

    def test_noop_rejected_before_snapshot(self):
        rc,out,sent=self.tty(['vector','enable','com.example.one'],'VECTOR WRITE',timeout=25)
        self.assertEqual(rc,2,out)
        self.assertFalse(sent)
        self.assertEqual(list((self.root/'backups').iterdir()),[])

    def test_group_writable_config_refused(self):
        (self.root/'config').chmod(0o770)
        r=self.cli('vector','disable','com.example.one')
        self.assertEqual(r.returncode,2)

    def test_symlink_in_backup_config_refused(self):
        (self.root/'config/evil').symlink_to('/etc/passwd')
        rc,out,_=self.tty(['backups','create'],'BACKUP CONFIG',timeout=25)
        self.assertEqual(rc,2,out)
        self.assertFalse(list((self.root/'backups').glob('vector-*')))

    def test_backup_snapshot_checksum_tamper_refused(self):
        rc,out,_=self.tty(['backups','create'],'BACKUP CONFIG',timeout=25)
        self.assertEqual(rc,0,out)
        saved=next((self.root/'backups').glob('vector-*'))
        (saved/'manifest.sha256').write_text('0'*64+'  ./modules_config.db\n')
        rc,out,sent=self.tty(['backups','restore',saved.name],'RESTORE '+saved.name,timeout=25)
        self.assertEqual(rc,2,out)
        self.assertFalse(sent)

    def test_backup_dir_traversal_refused(self):
        r=self.cli('backups','restore','../../etc/passwd')
        self.assertEqual(r.returncode,2)

    def test_unknown_schema_refuses_vector_write_even_with_tty(self):
        with sqlite3.connect(self.db) as c:c.execute('PRAGMA user_version=6')
        rc,out,sent=self.tty(['vector','disable','com.example.one'],'VECTOR WRITE',timeout=25)
        self.assertEqual(rc,2,out)
        self.assertFalse(sent)

    def test_trigger_in_v5_refuses_write(self):
        with sqlite3.connect(self.db) as c:
            c.execute('CREATE TRIGGER unwanted AFTER UPDATE ON modules BEGIN DELETE FROM scope; END')
        rc,out,sent=self.tty(['vector','disable','com.example.one'],'VECTOR WRITE',timeout=25)
        self.assertEqual(rc,2,out)
        self.assertFalse(sent)
        self.assertEqual(self.state()[0][0][1],1)

    def test_foreign_key_violation_blocks_writes(self):
        with sqlite3.connect(self.db) as c:
            c.execute('PRAGMA foreign_keys=OFF')
            c.execute("INSERT INTO scope(mid,app_pkg_name,user_id) VALUES(9999,'com.example.orphan',0)")
        rc,out,sent=self.tty(['vector','disable','com.example.one'],'VECTOR WRITE',timeout=25)
        self.assertEqual(rc,2,out)
        self.assertFalse(sent)

    def test_corrupt_database_readonly_refuses(self):
        self.db.write_bytes(b'not a valid sqlite database')
        r=self.cli('vector','list')
        self.assertEqual(r.returncode,2)

    def test_module_disable_typed_confirmation_and_marker(self):
        rc,out,sent=self.tty(['modules','disable','example'],'MODULE WRITE',timeout=25)
        self.assertEqual(rc,0,out)
        self.assertTrue((self.root/'modules/example/disable').is_file())
        rc,out,sent=self.tty(['modules','enable','example'],'MODULE WRITE',timeout=25)
        self.assertEqual(rc,0,out)
        self.assertFalse((self.root/'modules/example/disable').exists())

    def test_symlink_marker_cannot_be_removed(self):
        marker=self.root/'modules/example/disable';marker.symlink_to(self.db)
        rc,out,sent=self.tty(['modules','enable','example'],'MODULE WRITE',timeout=25)
        self.assertEqual(rc,2,out)
        self.assertFalse(sent)
        self.assertTrue(marker.is_symlink())
