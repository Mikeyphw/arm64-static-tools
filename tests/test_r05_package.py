"""Exercise source-owned ZIP serialization and recovery input safety."""
from pathlib import Path
import sys
import tempfile
import unittest
import zipfile

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'scripts'))
from build_module_zip import build
from recover_locked_inputs import inventory, recover


class PackagingTests(unittest.TestCase):
    def test_deterministic_zip_and_modes(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            stage = root / 'stage'
            stage.mkdir()
            p = stage / 'tool'; p.write_bytes(b'tool'); p.chmod(0o755)
            (stage / 'metadata').write_text('metadata')
            a, b = root / 'a.zip', root / 'b.zip'
            build(stage, a)
            p.touch()
            build(stage, b)
            self.assertEqual(a.read_bytes(), b.read_bytes())
            with zipfile.ZipFile(a) as z:
                self.assertEqual(z.getinfo('tool').external_attr >> 16 & 0o777, 0o755)
                self.assertEqual(z.getinfo('metadata').external_attr >> 16 & 0o777, 0o644)

    def test_link_and_unsafe_archive_refusal(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td); stage = root / 'stage'; stage.mkdir()
            (stage / 'link').symlink_to('/etc/passwd')
            with self.assertRaisesRegex(ValueError, 'Unsafe staging entry'):
                build(stage, root / 'bad.zip')
            archive = root / 'unsafe.zip'
            with zipfile.ZipFile(archive, 'w') as z:
                z.writestr('../escape', b'unsafe')
            with zipfile.ZipFile(archive) as z:
                with self.assertRaisesRegex(ValueError, 'Unsafe or duplicate'):
                    inventory(z)

    def test_unpinned_input_rejected_before_extraction(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td); stage = root / 'stage'; stage.mkdir()
            fake = root / 'fake.zip'
            with zipfile.ZipFile(fake, 'w') as z:
                z.writestr('file', b'untrusted')
            with self.assertRaisesRegex(ValueError, 'Hosted artifact SHA-256 mismatch'):
                recover(fake, stage, root / 'provenance.json')
            self.assertFalse(list(stage.iterdir()))
            self.assertFalse((root / 'provenance.json').exists())
