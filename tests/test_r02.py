"""Current R02 compatibility: shell-only root manager, noninteractive safety,
package inventory and no-Python runtime regression gates.
"""
from __future__ import annotations
import os
import tempfile
import unittest
import zipfile
from pathlib import Path
from shell_test_support import ShellFixture,ROOT
import importlib.util

SPEC=importlib.util.spec_from_file_location('verify_ast_shell_zip',ROOT/'scripts/verify_module_zip.py')
VERIFY=importlib.util.module_from_spec(SPEC);SPEC.loader.exec_module(VERIFY)

class ShellRootTests(ShellFixture):
    def test_module_list(self):
        r=self.cli('modules','list')
        self.assertEqual(r.returncode,0,r.stderr)
        self.assertIn('example\tenabled',r.stdout)

    def test_marker_writes_need_real_terminal(self):
        r=self.cli('modules','disable','example')
        self.assertEqual(r.returncode,2,r.stderr)
        self.assertFalse((self.root/'modules/example/disable').exists())

    def test_symlink_module_skipped(self):
        (self.root/'modules/evil').symlink_to(self.root/'modules/example')
        r=self.cli('modules','list')
        self.assertNotIn('evil',r.stdout)

    def test_module_name_traversal_refused(self):
        r=self.cli('modules','disable','../other')
        self.assertEqual(r.returncode,2)

    def test_bad_metadata_identity_skipped(self):
        (self.root/'modules/example/module.prop').write_text('id=incorrect\n')
        r=self.cli('modules','list')
        self.assertNotIn('example',r.stdout)

    def test_noninteractive_main_menu_refused(self):
        r=self.cli('menu')
        self.assertEqual(r.returncode,2)
        self.assertIn('Interactive terminal required',r.stderr)

    def test_plain_shell_doctor(self):
        r=self.cli('doctor')
        self.assertEqual(r.returncode,0)
        self.assertIn('no Python',r.stdout)

    def test_frontend_sources_only_trusted_shell_code(self):
        s=(ROOT/'module/ast/shell/frontend.sh').read_text()
        self.assertNotIn('eval ',s)
        self.assertIn('[ ! -L "$file" ]',s)
        self.assertIn('ast_paths',s)

    def test_recovery_entrypoint_is_python_free(self):
        s=(ROOT/'module/ast/entrypoint.sh').read_text()
        self.assertIn('ast_frontend()',s)
        self.assertNotIn('ast_python()',s)
        self.assertIn('PY2DROID',s)
        self.assertNotIn('ast/runtime/python',s)
        self.assertNotIn('curl ',s)
        self.assertNotIn('wget ',s)

    def test_offline_recovery_applets_are_pinned_to_busybox(self):
        common=(ROOT/'module/ast/shell/common.sh').read_text()
        front=(ROOT/'module/ast/shell/frontend.sh').read_text()
        self.assertIn('ast_recovery_applets()',common)
        for applet in ('stat','find','cp','sha256sum','mktemp','mkdir','rmdir','sort','date','id'):
            self.assertIn(f'{applet}() {{ "$AST_BIN/busybox" {applet} "$@"; }}',common)
        self.assertIn('ast_recovery_applets || exit 2',front)

    def test_packaging_excludes_python_and_rich(self):
        sh=(ROOT/'scripts/package.sh').read_text()
        self.assertNotIn('package_python_runtime.py --out',sh)
        self.assertIn('rm -rf "$STAGE/ast/runtime" "$STAGE/ast/manager"',sh)
        verify=(ROOT/'scripts/verify_module_zip.py').read_text()
        self.assertIn('Obsolete Python runtime/manager',verify)

    def test_zip_validator_rejects_legacy_runtime_and_missing_jq(self):
        # Exercise the production verifier with a separately authored tiny lock.
        # Never represent these synthetic fixture bytes as the ARM64 package.
        import hashlib
        import json
        import shutil
        with tempfile.TemporaryDirectory() as tmp:
            root=Path(tmp)/'source'; root.mkdir()
            shutil.copytree(ROOT/'module',root/'module')
            (root/'manifest').mkdir()
            tools=[{**row,'size':7,'sha256':hashlib.sha256(b'fixture').hexdigest()} for row in VERIFY.LOCKED['tools']]
            lock=json.dumps({**VERIFY.LOCKED,'tools':tools}).encode()
            (root/'manifest/lock.json').write_bytes(lock)
            sources=(ROOT/'manifest/sources.json').read_bytes()
            (root/'manifest/sources.json').write_bytes(sources)
            plugins=json.loads((ROOT/'manifest/plugins.json').read_text())
            (root/'manifest/plugins.json').write_text(json.dumps(plugins))
            required={p:b'fixture' for p in VERIFY.REQUIRED}
            for p in (root/'module').rglob('*'):
                if p.is_file() and 'manager' not in p.parts and 'runtime' not in p.parts:
                    required[p.relative_to(root/'module').as_posix()]=p.read_bytes()
            meta='system/etc/arm64-static-tools/'
            required[meta+'lock.json']=lock
            required[meta+'sources.json']=sources
            required[meta+'provenance.json']=json.dumps({'schema':1,'architecture':'arm64','tools':tools}).encode()
            plugin_records=[]
            for pin in plugins['plugins']:
                prefix='ast/zinit/' if pin['name']=='zinit' else 'ast/plugins/'+pin['name']+'/'
                if not any(n.startswith(prefix) for n in required):
                    required[prefix+'entry.zsh']=b'fixture'
                plugin_records.append({'name':pin['name'],'source':pin['repo'],'commit':pin['commit'],'tree':pin['tree'],'files':sum(n.startswith(prefix) for n in required),'archiveSha256':'a'*64})
            required['ast/plugins-provenance.json']=json.dumps(plugin_records).encode()
            plugin_files={n:hashlib.sha256(b).hexdigest() for n,b in required.items() if n.startswith(('ast/zinit/','ast/plugins/'))}
            (root/'manifest/plugin-files.json').write_text(json.dumps({'schema':'ast.plugin-file-digests.v1','plugins_sha256':hashlib.sha256((root/'manifest/plugins.json').read_bytes()).hexdigest(),'files':plugin_files}))
            path=Path(tmp)/'module.zip'
            def write(files):
                with zipfile.ZipFile(path,'w') as z:
                    for name,data in files.items():
                        info=zipfile.ZipInfo(name);info.create_system=3
                        info.external_attr=(0o100755<<16)
                        z.writestr(info,data)
            write(required)
            self.assertEqual(VERIFY.verify(path,root=root)['files'],len(required))
            write({**required, next(iter(plugin_files)): b'tampered plugin'})
            with self.assertRaisesRegex(VERIFY.Refused,'Pinned plugin file bytes mismatch'):
                VERIFY.verify(path,root=root)
            write({k:v for k,v in required.items() if k!='system/bin/jq'})
            with self.assertRaisesRegex(VERIFY.Refused,'Missing required'):
                VERIFY.verify(path,root=root)
            write({k:v for k,v in required.items() if k!='system/bin/aria2c'})
            with self.assertRaisesRegex(VERIFY.Refused,'Missing required'):
                VERIFY.verify(path,root=root)
            write({**required,'ast/runtime/python/bin/python3':b'bad'})
            with self.assertRaisesRegex(VERIFY.Refused,'Obsolete Python'):
                VERIFY.verify(path,root=root)
            write({**required,'system/bin/jq':b'changed'})
            with self.assertRaisesRegex(VERIFY.Refused,'Locked executable bytes/mode mismatch'):
                VERIFY.verify(path,root=root)
            write({**required,'ast/shell/bootdiag.sh':b'changed'})
            with self.assertRaisesRegex(VERIFY.Refused,'Packaged source drift'):
                VERIFY.verify(path,root=root)
            write({**required,'system/bin/python3':b'bad'})
            with self.assertRaisesRegex(VERIFY.Refused,'Unexpected embedded Python'):
                VERIFY.verify(path,root=root)

if __name__=='__main__':unittest.main()
