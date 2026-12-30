"""Disposable, scoped fixture. Never enumerate a host drive or use the user's DB."""
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from disktrace import archiver
from disktrace.safety import SafetyAbortError, capture_scope, file_state, fingerprint_volume
from disktrace.storage import StorageDB
from disktrace.sysinfo import find_7zip_binary, live_volume_guid_serial


class ArchiveRegression(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory(prefix="disktrace-archive-")
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name).resolve()
        self.db = StorageDB(self.root / "fixture.sqlite")
        self.source = self.root / "input" / "缓存.tmp"
        self.source.parent.mkdir()
        self.source.write_bytes(b"disposable fixture")
        self.vault = self.root / "vault"
        self.real = os.name == "nt"
        guid, serial = live_volume_guid_serial(self.root)
        self.vol = dict(
            volume_id="fixture-id", mount_point=str(self.root), drive_letter="fixture",
            label="fixture", fs_type="DIR-SCOPE", serial_hex=serial, volume_guid=guid,
            drive_type="custom_dir", is_removable=False, is_virtual_test=not self.real,
            is_supported=True, physical_disk_id="fixture", physical_disk_model="fixture",
            identity_verified=bool(guid and serial), free_bytes=1024**3,
        )
        self.db.sync_discovered_volumes([self.vol])
        self.db.set_authorization_scope(
            self.vol["volume_id"], fingerprint_volume(self.vol),
            capture_scope(self.vol, [str(self.source.parent)]),
        )

    def cleanup_fixture(self, **kwargs):
        entry = {"abs_path": str(self.source), **file_state(self.source, self.root)}
        return archiver.execute_safe_cleanup(
            self.db, self.vol, [self.vol], [entry], self.vault,
            mode="manual_confirmed_items", explicit_user_confirm=True,
            allow_real_volume_write=self.real, **kwargs,
        )

    def restore(self, record, **kwargs):
        return archiver.restore_from_backup(
            self.db, record, [self.vol], allow_real_volume_write=self.real, **kwargs,
        )

    def test_encrypted_cleanup_net_bytes_and_non_overwriting_restore(self):
        content = self.source.read_bytes()
        stamp = 1_750_000_000_000_000_100
        os.utime(self.source, ns=(stamp, stamp))
        original_mtime = self.source.stat().st_mtime_ns
        result = self.cleanup_fixture(password="fixture-pass")
        self.assertFalse(self.source.exists())
        occupied = sum(p.stat().st_size for p in self.vault.iterdir())
        self.assertEqual(result["net_freed_bytes"], len(content) - occupied)
        record = self.db.get_backup(result["backup_id"])
        with self.assertRaises(SafetyAbortError):
            self.restore(record, password="wrong")
        self.assertFalse(self.source.exists())
        self.assertEqual(self.restore(record, password="fixture-pass")["restored_count"], 1)
        self.assertEqual(self.source.read_bytes(), content)
        self.assertEqual(self.source.stat().st_mtime_ns, original_mtime)
        self.source.write_bytes(b"new contents")
        self.assertEqual(len(self.restore(record, password="fixture-pass")["skipped_conflicts"]), 1)
        renamed = self.restore(record, password="fixture-pass", conflict_policy="rename")
        self.assertEqual(Path(renamed["restored"][0]["restored_path"]).read_bytes(), content)
        self.assertEqual(self.source.read_bytes(), b"new contents")

    def test_corrupt_archive_before_delete_preserves_source(self):
        with self.assertRaises(SafetyAbortError) as caught:
            self.cleanup_fixture(corrupt_archive_hook=lambda path: path.write_bytes(b"damaged"))
        self.assertEqual(caught.exception.code, "ARCHIVE_CORRUPT_BEFORE_DELETE")
        self.assertEqual(self.source.read_bytes(), b"disposable fixture")

    def test_truncated_manifest_returns_actionable_error_and_keeps_archive(self):
        result = self.cleanup_fixture()
        record = self.db.get_backup(result["backup_id"])
        archive = Path(record["archive_path"])
        before = archive.read_bytes()
        manifest = Path(record["manifest_path"])
        original_manifest = manifest.read_bytes()
        for malformed in (b"{", b"[]", b'{"files":null}'):
            manifest.write_bytes(malformed)
            with self.assertRaises(SafetyAbortError) as error:
                archiver.browse_backup_contents(record)
            self.assertEqual(error.exception.code, "MANIFEST_CORRUPT")
            with self.assertRaises(SafetyAbortError):
                self.restore(record)
            self.assertFalse(self.source.exists())
            self.assertEqual(archive.read_bytes(), before)
        manifest.write_bytes(original_manifest)
        self.assertEqual(self.restore(record)["restored_count"], 1)

    def test_device_change_after_staging_prevents_restore_commit(self):
        record = self.db.get_backup(self.cleanup_fixture()["backup_id"])
        new_root = self.root / "restored"
        original_hash = archiver.compute_full_sha256
        changed = False

        def hash_then_swap(path):
            nonlocal changed
            digest = original_hash(path)
            changed = True
            return digest

        def fingerprint(vol):
            return "replacement" if changed else fingerprint_volume(vol)

        with patch.object(archiver, "compute_full_sha256", hash_then_swap), \
                patch.object(archiver, "fingerprint_volume", fingerprint):
            result = self.restore(record, custom_target_dir=new_root)
        self.assertTrue(result["partial_failure"])
        self.assertFalse((new_root / "input" / self.source.name).exists())
        self.assertTrue(archiver.verify_backup_archive(record)["ok"])

    @unittest.skipUnless(find_7zip_binary(), "requires 7-Zip")
    def test_plain_7z_ignores_stale_password_during_verify_and_restore(self):
        record = self.db.get_backup(self.cleanup_fixture(archive_format="7z")["backup_id"])
        with patch.object(archiver, "_sevenzip_read_member", wraps=archiver._sevenzip_read_member) as calls:
            result = self.restore(record, password="stale-field")
        self.assertEqual(result["restored_count"], 1)
        self.assertTrue(calls.called)
        self.assertTrue(all(call.args[3] is None for call in calls.call_args_list))
