"""Host-only fixture for active shell AST Recovery contracts.
Prefer native sqlite3 (hosted CI); only fall back to a test CLI adapter locally.
Never ships inside the Android module.
"""
from __future__ import annotations
import os
import pty
import select
import shutil
import sqlite3
import subprocess
import tempfile
import time
import unittest
from pathlib import Path

ROOT=Path(__file__).resolve().parents[1]
FRONT=ROOT/'module/ast/shell/frontend.sh'

class ShellFixture(unittest.TestCase):
    def setUp(self):
        self.temp=tempfile.TemporaryDirectory(prefix='ast-shell-')
        self.addCleanup(self.temp.cleanup)
        self.root=Path(self.temp.name)
        for d in ('config','backups','modules','tmp','bin'):
            (self.root/d).mkdir(mode=0o700)
        (self.root/'recovery-marker').touch()
        target=shutil.which('sqlite3')
        if not target:
            raise RuntimeError('Native SQLite CLI is required for AST security regressions: install sqlite3 (Termux: pkg install sqlite)')
        (self.root/'bin/sqlite3').symlink_to(target)
        self.db=self.root/'config/modules_config.db'
        conn=sqlite3.connect(self.db)
        conn.executescript('''
            PRAGMA foreign_keys=ON;
            CREATE TABLE modules (mid INTEGER PRIMARY KEY AUTOINCREMENT,
                module_pkg_name TEXT NOT NULL UNIQUE, apk_path TEXT NOT NULL,
                enabled BOOLEAN DEFAULT 0 CHECK(enabled IN (0,1)),
                auto_include BOOLEAN DEFAULT 0 CHECK(auto_include IN (0,1)));
            CREATE TABLE scope (mid INTEGER, app_pkg_name TEXT NOT NULL, user_id INTEGER NOT NULL,
                PRIMARY KEY(mid,app_pkg_name,user_id),
                CONSTRAINT scope_module_constraint FOREIGN KEY(mid) REFERENCES modules(mid) ON DELETE CASCADE);
            CREATE TABLE auto_include (mid INTEGER NOT NULL, user_id INTEGER NOT NULL,
                PRIMARY KEY(mid,user_id),
                CONSTRAINT auto_include_module_constraint FOREIGN KEY(mid) REFERENCES modules(mid) ON DELETE CASCADE);
            CREATE TABLE configs (module_pkg_name TEXT NOT NULL, user_id INTEGER NOT NULL,
                `group` TEXT NOT NULL, `key` TEXT NOT NULL, data BLOB NOT NULL,
                PRIMARY KEY(module_pkg_name,user_id,`group`,`key`),
                CONSTRAINT config_module_constraint FOREIGN KEY(module_pkg_name) REFERENCES modules(module_pkg_name) ON DELETE CASCADE);
            PRAGMA user_version=5;
            INSERT INTO modules (module_pkg_name,apk_path,enabled) VALUES ('com.example.one','/data/app/one.apk',1);
            INSERT INTO modules (module_pkg_name,apk_path,enabled) VALUES ('com.example.two','/data/app/two.apk',0);
            INSERT INTO scope(mid,app_pkg_name,user_id) VALUES (1,'com.example.target',0);
        ''')
        conn.commit();conn.close()
        p=self.root/'modules'/'example';p.mkdir()
        (p/'module.prop').write_text('id=example\nname=Example\nversion=1\n')
        self.env={**os.environ,'AST_UNIT_FIXTURE':'1',
            'AST_ROOT':str(ROOT/'module'),'AST_TEST_HOME':str(self.root),
            'AST_MODE':'recovery','TERM':'dumb','NO_COLOR':'1','AST_USE_FZF':'0'}

    def cli(self,*args,env=None,timeout=90):
        return subprocess.run(['sh',str(FRONT),*args],env=env or self.env,
             input='',stdout=subprocess.PIPE,stderr=subprocess.PIPE,text=True,timeout=timeout)

    def tty(self,args,phrase,timeout=110):
        master,slave=pty.openpty()
        p=subprocess.Popen(['sh',str(FRONT),*args],env=self.env,
           stdin=slave,stdout=slave,stderr=slave,start_new_session=True,close_fds=True)
        os.close(slave)
        out=bytearray();sent=False;deadline=time.monotonic()+timeout
        try:
            while time.monotonic()<deadline:
                rd,_,_=select.select([master],[],[],0.12)
                if rd:
                    try:part=os.read(master,32768)
                    except OSError:break
                    if not part:break
                    out.extend(part)
                    if not sent and b'to confirm:' in out:
                        os.write(master,(phrase+'\n').encode());sent=True
                if p.poll() is not None:
                    # Drain any remaining terminal output.
                    rd,_,_=select.select([master],[],[],0.12)
                    if not rd:break
            if p.poll() is None:p.kill()
            rc=p.wait(timeout=5)
        finally:
            os.close(master)
        return rc,out.decode(errors='replace'),sent

    def state(self):
        c=sqlite3.connect(self.db)
        try:return c.execute('SELECT module_pkg_name,enabled FROM modules ORDER BY module_pkg_name').fetchall(),\
                   c.execute('SELECT mid,app_pkg_name,user_id FROM scope ORDER BY mid,app_pkg_name,user_id').fetchall()
        finally:c.close()
