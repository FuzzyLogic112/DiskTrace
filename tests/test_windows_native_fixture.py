"""Windows disposable-fixture verification of the owned-file cleanup primitive."""
import os
from pathlib import Path
import tempfile
import unittest
import zipfile

from disktrace.safety import file_state, safe_delete_batch


@unittest.skipUnless(os.name == "nt", "requires Windows native file handles")
class WindowsNativeFixture(unittest.TestCase):
    def test_verified_backup_and_cleanup_of_generated_file(self):
        with tempfile.TemporaryDirectory(prefix="disktrace-native-fixture-") as tmp:
            parent = Path(tmp).resolve()
            source_dir = parent / "source"
            source_dir.mkdir()
            source = source_dir / "made-for-this-test.txt"
            content = b"Disposable DiskTrace Windows integration fixture"
            source.write_bytes(content)
            archive = parent / "fixture-backup.zip"
            with zipfile.ZipFile(archive, "x", compression=zipfile.ZIP_DEFLATED) as zf:
                zf.writestr(source.name, content)
            def verify_archive():
                with zipfile.ZipFile(archive, "r") as zf:
                    self.assertIsNone(zf.testzip())
                    self.assertEqual(zf.read(source.name), content)
            verify_archive()
            entry = {"orig_abs_path": str(source), **file_state(source, source_dir, destructive=True)}
            deleted, failed = safe_delete_batch([entry], source_dir, real=True, pre_commit=verify_archive)
            self.assertEqual(failed, [])
            self.assertEqual(deleted, [str(source)])
            self.assertFalse(source.exists())
            verify_archive()
