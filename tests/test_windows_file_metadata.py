"""Regression for Windows scandir identity/link counts. Only disposable text fixtures."""
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest.mock import Mock, patch
import os
import sqlite3
import unittest

from disktrace import sysinfo


class WindowsFileMetadataTests(unittest.TestCase):
    def test_live_fixture_direntry_reports_actual_link_count(self):
        with TemporaryDirectory(prefix="disktrace-metadata-") as tmp:
            fixture = Path(tmp) / "cache.txt"
            fixture.write_text("fictional fixture", encoding="utf-8")
            with os.scandir(tmp) as entries:
                entry = next(entries)
                inode, count = sysinfo.get_file_hardlink_info(entry.path, entry.stat(follow_symlinks=False))
                self.assertTrue(inode)
                self.assertEqual(count, 1)
            twin = Path(tmp) / "twin.txt"
            os.link(fixture, twin)
            identities = []
            with os.scandir(tmp) as entries:
                for entry in entries:
                    identities.append(sysinfo.get_file_hardlink_info(entry.path, entry.stat(follow_symlinks=False)))
            self.assertEqual(identities, [(inode, 2), (inode, 2)])

    def test_windows_zero_metadata_requires_nofollow_stat(self):
        with TemporaryDirectory(prefix="disktrace-metadata-") as tmp:
            fixture = Path(tmp) / "cache.txt"
            fixture.write_text("fictional fixture", encoding="utf-8")
            no_identity = SimpleNamespace(st_ino=0, st_dev=0, st_nlink=0)
            native = os.stat(fixture, follow_symlinks=False)
            # Limit host substitution to the helper's own module instead of
            # changing os.name globally and affecting pathlib or other tests.
            mocked_os = SimpleNamespace(name="nt", stat=Mock(return_value=native))
            with patch.object(sysinfo, "os", mocked_os):
                stored_id, count = sysinfo.get_file_hardlink_info(fixture, no_identity)
            mocked_os.stat.assert_called_once_with(fixture, follow_symlinks=False)
            self.assertEqual(stored_id % (1 << 64), native.st_ino)
            self.assertEqual(count, 1)

    def test_windows_identity_failure_is_not_one_link(self):
        no_identity = SimpleNamespace(st_ino=0, st_dev=0, st_nlink=0)
        mocked_os = SimpleNamespace(name="nt", stat=Mock(side_effect=PermissionError))
        with patch.object(sysinfo, "os", mocked_os):
            self.assertEqual(sysinfo.get_file_hardlink_info("fictional-path", no_identity), (0, 0))

    def test_windows_uint64_sqlite_mapping_and_unknown_wide_ids(self):
        no_identity = SimpleNamespace(st_ino=0, st_dev=0, st_nlink=0)
        mocked_os = SimpleNamespace(name="nt", stat=Mock())
        db = sqlite3.connect(":memory:")
        try:
            db.execute("create table fixtures (inode integer)")
            with patch.object(sysinfo, "os", mocked_os):
                for candidate in ((1 << 63) - 1, 1 << 63, (1 << 64) - 1):
                    mocked_os.stat.return_value = SimpleNamespace(st_ino=candidate, st_nlink=2)
                    stored, count = sysinfo.get_file_hardlink_info("fictional-path", no_identity)
                    db.execute("insert into fixtures values (?)", (stored,))
                    self.assertEqual(stored % (1 << 64), candidate)
                    self.assertEqual(count, 2)
                mocked_os.stat.return_value = SimpleNamespace(st_ino=(1 << 64) + 1, st_nlink=1)
                self.assertEqual(sysinfo.get_file_hardlink_info("fictional-path", no_identity), (0, 0))
            values = [row[0] for row in db.execute("select inode from fixtures")]
            self.assertEqual(len(set(values)), 3)
        finally:
            db.close()


if __name__ == "__main__":
    unittest.main()
