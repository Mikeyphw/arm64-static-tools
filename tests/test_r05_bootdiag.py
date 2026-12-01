"""Real shell boot acquisition tests: private temporary recovery filesystem only."""
from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path
import shutil
import subprocess
import tempfile
import sys
import unittest

ROOT = Path(__file__).resolve().parents[1]
FRONT = ROOT / 'module/ast/shell/frontend.sh'


class BootDiagnosticTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(prefix='ast-r05-')
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.device = self.root / 'device'
        self.device.mkdir()
        (self.root / 'recovery-marker').touch()
        for directory in ('bin', 'tmp', 'config', 'modules', 'backups'):
            (self.root / directory).mkdir(mode=0o700)
        self.env = {**os.environ, 'AST_UNIT_FIXTURE': '1', 'AST_ROOT': str(ROOT / 'module'),
                    'AST_TEST_HOME': str(self.root), 'AST_MODE': 'recovery', 'TERM': 'dumb'}
        self.write('/proc/sys/kernel/random/boot_id', b'11111111-2222-3333-4444-555555555555\n')
        self.write('/proc/ast-fixture-dmesg', b'recovery kernel\n')
        self.write('/proc/last_kmsg', b'old kernel\n')
        self.write('/sys/fs/pstore/console-ramoops-0', b'pstore evidence\n')
        self.write('/tmp/recovery.log', b'current recovery\n')
        self.write('/cache/recovery/last_log', b'old recovery\n')
        self.write('/data/adb/lspd/log.old/modules.log', b'old modules\n')

    def write(self, source, data):
        p = self.device / source.lstrip('/')
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_bytes(data)
        return p

    def cli(self, *args, env=None):
        return subprocess.run(['sh', str(FRONT), 'bootdiag', *args], env=env or self.env,
                              input='', capture_output=True, text=True, timeout=25)

    def collect(self, *args, env=None):
        result = self.cli('collect', *args, env=env)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        reports = sorted((self.root / 'diagnostics').glob('bootdiag-*'))
        report = reports[-1]
        manifest = json.loads((report / 'manifest.json').read_text())
        self.assertEqual(report.stat().st_mode & 0o777, 0o700)
        self.assertEqual((report / 'manifest.json').stat().st_mode & 0o777, 0o600)
        self.assertFalse(list(report.parent.glob('.stage.*')))
        return report, manifest

    @staticmethod
    def row(manifest, source):
        return next(x for x in manifest['sources'] if x['source'] == source)

    def test_inherited_setgid_parent_is_normalized_on_new_report(self):
        self.root.chmod(0o2700)
        report, _ = self.collect()
        self.assertEqual((report.parent.stat().st_mode & 0o7777), 0o700)
        self.assertEqual((report.stat().st_mode & 0o7777), 0o700)

    def test_current_boot_id_never_assigned_to_old_evidence(self):
        report, m = self.collect()
        self.assertEqual(m['current_recovery_boot_id'], '11111111-2222-3333-4444-555555555555')
        self.assertEqual(m['historical_boot_identity'], 'UNATTRIBUTED')
        self.assertTrue(m['previous_kernel_evidence'])
        self.assertTrue(m['retained_android_evidence'])
        for src in ('/proc/last_kmsg', '/sys/fs/pstore/console-ramoops-0', '/data/adb/lspd/log.old/modules.log'):
            row = self.row(m, src)
            self.assertIsNone(row['historical_boot_id'])
            self.assertNotEqual(row['epoch_class'], 'CURRENT_RECOVERY')
            p = report / row['file']
            self.assertEqual(hashlib.sha256(p.read_bytes()).hexdigest(), row['sha256'])
            self.assertEqual(p.stat().st_mode & 0o777, 0o600)
        self.assertEqual(self.cli('verify', report.name).returncode, 0)
        self.assertIn('VERIFIED', self.cli('list').stdout)
        self.assertEqual(json.loads(self.cli('summary', report.name).stdout), m)
        self.assertNotIn('pstore evidence', self.cli('list').stdout)

    def test_no_previous_evidence_is_not_successful_attribution(self):
        for src in ('proc/last_kmsg', 'sys/fs/pstore/console-ramoops-0', 'data/adb/lspd/log.old/modules.log'):
            (self.device / src).unlink()
        _, m = self.collect()
        self.assertFalse(m['previous_kernel_evidence'])
        self.assertFalse(m['retained_android_evidence'])
        self.assertFalse(m['complete_source_coverage'])
        self.assertEqual(self.row(m, '/proc/last_kmsg')['status'], 'UNAVAILABLE')

    def test_tamper_is_refused(self):
        report, m = self.collect()
        row = self.row(m, '/proc/last_kmsg')
        (report / row['file']).write_bytes(b'changed')
        self.assertNotEqual(self.cli('verify', report.name).returncode, 0)
        self.assertIn('INVALID', self.cli('list').stdout)

    def test_unlisted_or_linked_members_are_refused(self):
        report, m = self.collect()
        (report / 'unexpected').write_text('foreign')
        self.assertNotEqual(self.cli('verify', report.name).returncode, 0)
        (report / 'unexpected').unlink()
        row = self.row(m, '/proc/last_kmsg')
        p = report / row['file']
        p.unlink()
        p.symlink_to(self.device / 'proc/last_kmsg')
        self.assertNotEqual(self.cli('verify', report.name).returncode, 0)

    def assert_unsafe_source(self, source, *, env=None):
        report, manifest = self.collect(env=env)
        row = self.row(manifest, source)
        self.assertEqual(row['status'], 'REFUSED_UNSAFE')
        self.assertIsNone(row['file'])
        self.assertNotIn(b'do not collect', b''.join(p.read_bytes() for p in report.glob('*.log')))

    def test_symlink_sources_not_read(self):
        path = self.device / 'proc/last_kmsg'
        path.unlink()
        secret = self.root / 'outside'
        secret.write_text('do not collect')
        path.symlink_to(secret)
        self.assert_unsafe_source('/proc/last_kmsg')

    @staticmethod
    def hardlink_denial_is_environmental(result, *, android, ci):
        # Only a verified Android runtime may lack this kernel/filesystem
        # capability. Linux/hosted CI always requires real hardlinks.
        return (android and not ci and result.returncode == 1 and
                result.stderr.rstrip().endswith((": Permission denied",
                    ": Operation not permitted", ": Operation not supported")))

    def test_hardlink_capability_policy(self):
        denied = subprocess.CompletedProcess([], 1, '', 'ln: fixture: Permission denied\n')
        self.assertTrue(self.hardlink_denial_is_environmental(denied, android=True, ci=False))
        for android, ci in ((False, False), (False, True), (True, True)):
            self.assertFalse(self.hardlink_denial_is_environmental(denied, android=android, ci=ci))
        for code, message in ((2, 'Permission denied'), (1, 'No such file or directory'),
                              (1, 'File exists'), (1, 'Invalid argument'), (0, 'Permission denied')):
            result = subprocess.CompletedProcess([], code, '', 'ln: fixture: '+message)
            self.assertFalse(self.hardlink_denial_is_environmental(result, android=True, ci=False))

    def test_hardlink_sources_not_read(self):
        secret = self.root / 'outside'
        secret.write_text('do not collect')
        path = self.device / 'sys/fs/pstore/dmesg-hardlink'
        original = secret.lstat()
        self.assertTrue(secret.is_file() and not secret.is_symlink())
        self.assertEqual(original.st_nlink, 1)
        self.assertEqual(original.st_dev, path.parent.stat().st_dev)
        self.assertFalse(path.exists() or path.is_symlink())
        # Actual ln, in the same private fixture filesystem. No privilege
        # escalation, root workaround, or fake hardlink is permitted.
        result = subprocess.run(['ln', str(secret), str(path)],
                                env={**os.environ, 'LC_ALL': 'C'},
                                capture_output=True, text=True, timeout=10)
        if result.returncode:
            android = sys.platform == 'android' or callable(getattr(sys, 'getandroidapilevel', None))
            ci = any(os.environ.get(key, '').lower() not in ('', '0', 'false')
                     for key in ('CI', 'GITHUB_ACTIONS'))
            self.assertFalse(path.exists() or path.is_symlink())
            self.assertEqual(secret.lstat().st_nlink, 1)
            if self.hardlink_denial_is_environmental(result, android=android, ci=ci):
                self.skipTest('PENDING_EXTERNAL_REAL_HARDLINK: Android denied native ln; '
                              'mandatory link-count fault tests remain independent')
            self.fail(result.stdout + result.stderr)
        linked = path.lstat()
        self.assertEqual((original.st_dev, original.st_ino),
                         (linked.st_dev, linked.st_ino))
        self.assertGreaterEqual(linked.st_nlink, 2)
        self.assertFalse(path.is_symlink())
        self.assert_unsafe_source('/sys/fs/pstore/dmesg-hardlink')

    def test_link_count_faults_refused_by_real_collector(self):
        source = '/sys/fs/pstore/dmesg-metadata'
        path = self.write(source, b'do not collect')
        self.assertEqual(path.stat().st_nlink, 1)
        # Positive control proves the source is readable and in the allowlist.
        report, manifest = self.collect()
        row = self.row(manifest, source)
        self.assertEqual(row['status'], 'COLLECTED')
        self.assertEqual((report / row['file']).read_bytes(), b'do not collect')
        real_stat = shutil.which('stat')
        self.assertTrue(real_stat)
        shim = self.root / 'bin' / 'stat'
        # Inject ONLY the link count result for this exact fixture path.
        # All other stat calls, actual collector logic and reads are real.
        shim.write_text("""#!/bin/sh
if [ "$#" = 3 ] && [ "$1" = -c ] && [ "$2" = %h ] && [ "$3" = "$AST_TEST_LINK_PATH" ]; then
  printf '%s\\n' "$AST_TEST_LINK_FAULT" >> "$AST_TEST_LINK_TRACE"
  case "$AST_TEST_LINK_FAULT" in
    unavailable) exit 1;;
    empty) exit 0;;
    *) printf '%s\\n' "$AST_TEST_LINK_FAULT"; exit 0;;
  esac
fi
exec "$AST_TEST_REAL_STAT" "$@"
""")
        # Termux cannot execute /bin/sh scripts directly; use the actual
        # running shell interpreter path in the fixture's shebang.
        shell = shutil.which('sh')
        self.assertTrue(shell)
        shim.write_text(shim.read_text().replace('#!/bin/sh', '#!'+shell, 1))
        shim.chmod(0o700)
        trace = self.root / 'link-fault.trace'
        for fault in ('2', '0', 'unknown', 'empty', 'unavailable'):
            with self.subTest(fault=fault):
                shutil.rmtree(report.parent)
                trace.unlink(missing_ok=True)
                self.assert_unsafe_source(source, env={**self.env,
                    'PATH': str(shim.parent)+os.pathsep+os.environ['PATH'],
                    'AST_TEST_LINK_PATH': str(path), 'AST_TEST_LINK_FAULT': fault,
                    'AST_TEST_LINK_TRACE': str(trace), 'AST_TEST_REAL_STAT': real_stat})
                self.assertEqual(trace.read_text().splitlines(), [fault])

    def test_bounded_tail_and_prefix(self):
        limit = 1048576
        self.write('/proc/last_kmsg', b'A' * limit + b'B')
        self.write('/tmp/recovery.log', b'A' + b'B' * limit)
        report, m = self.collect()
        for src, content in (('/proc/last_kmsg', b'A' * limit), ('/tmp/recovery.log', b'B' * limit)):
            row = self.row(m, src)
            self.assertEqual(row['status'], 'TRUNCATED')
            self.assertEqual(row['bytes'], limit)
            self.assertEqual((report / row['file']).read_bytes(), content)

    def test_explicit_android_log_opt_in(self):
        self.write('/data/misc/logd/logcat', b'logcat')
        self.write('/data/system/dropbox/SYSTEM_BOOT@1.txt', b'boot')
        _, m = self.collect()
        self.assertFalse(m['android_logs_requested'])
        self.assertNotIn('/data/misc/logd/logcat', [x['source'] for x in m['sources']])
        shutil.rmtree(self.root / 'diagnostics')
        _, m = self.collect('--android-logs')
        self.assertTrue(m['android_logs_requested'])
        self.assertEqual(self.row(m, '/data/misc/logd/logcat')['status'], 'COLLECTED')
        self.assertEqual(self.row(m, '/data/system/dropbox/SYSTEM_BOOT@1.txt')['epoch_class'], 'RETAINED_ANDROID_UNATTRIBUTED')

    def test_invalid_recovery_and_output_path_refused(self):
        result = self.cli('collect', env={**self.env, 'AST_MODE': 'android'})
        self.assertNotEqual(result.returncode, 0)
        self.assertFalse((self.root / 'diagnostics').exists())
        (self.root / 'diagnostics').symlink_to(self.device)
        self.assertNotEqual(self.cli('collect').returncode, 0)
        self.assertFalse(list(self.device.glob('bootdiag-*')))
        (self.root / 'diagnostics').unlink()
        self.assertNotEqual(self.cli('summary', '../outside').returncode, 0)

    def test_report_count_is_bounded_and_exposes_omissions(self):
        for i in range(36):
            self.write(f'/sys/fs/pstore/dmesg-ramoops-{i}', b'x')
        _, m = self.collect()
        self.assertGreater(m['omitted_by_limit'], 0)
        self.assertLessEqual(sum(x['file'] is not None for x in m['sources']), 32)
        self.assertFalse(m['complete_source_coverage'])

    def test_false_historical_attribution_refused(self):
        report, m = self.collect()
        row = self.row(m, '/proc/last_kmsg')
        row['epoch_class'] = 'CURRENT_RECOVERY'
        m['previous_kernel_evidence'] = True
        (report / 'manifest.json').write_text(json.dumps(m))
        self.assertNotEqual(self.cli('verify', report.name).returncode, 0)

    def test_missing_boot_id_stays_unknown(self):
        self.write('/proc/sys/kernel/random/boot_id', b'invalid')
        _, m = self.collect()
        self.assertIsNone(m['current_recovery_boot_id'])
        self.assertEqual(m['historical_boot_identity'], 'UNATTRIBUTED')


if __name__ == '__main__':
    unittest.main()
