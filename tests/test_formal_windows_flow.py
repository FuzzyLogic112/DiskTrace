"""Exercise the real local API on a disposable Windows directory, never a volume root."""
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from fastapi.testclient import TestClient

from disktrace import sysinfo
from disktrace.server import DiskTraceEngine, create_app
from disktrace.safety import SafetyAbortError


class VolumeTests(unittest.TestCase):
    def test_missing_drive_terminates(self):
        # Bound the mock too, so even a regression cannot hang CI.
        directory = Path.cwd().anchor
        with patch.object(Path, "exists", side_effect=[False, False]), self.assertRaises(SafetyAbortError) as ex:
            DiskTraceEngine.target_guard(None, Path(directory) / "missing", [])
        self.assertEqual(ex.exception.code, "TARGET_OFFLINE")

    def test_partition_map_refreshes_on_replacement_and_timeout(self):
        sysinfo._disk_map_for_topology.cache_clear()
        self.addCleanup(sysinfo._disk_map_for_topology.cache_clear)
        with patch.object(sysinfo, "_query_windows_physical_disks", return_value=({}, {})) as query:
            for generation in [("first", 10), ("first", 10), ("other", 10), ("other", 11)]:
                sysinfo._disk_map_for_topology(*generation)
        self.assertEqual(query.call_count, 3)


@unittest.skipUnless(os.name == "nt", "Windows file handles and volume identity")
class FormalWindowsFlow(unittest.TestCase):
    def test_preview_authorize_restore_and_revoke(self):
        # Stay out of the protected AppData tree even on hosted Windows runners.
        with tempfile.TemporaryDirectory(prefix="dt-formal-", dir=Path.cwd()) as workspace:
            root = Path(workspace).resolve()
            scope = root / "隔离 sample"
            scope.mkdir()
            file = scope / "缓存.tmp"
            original = b"generated disposable fixture" * 4096
            file.write_bytes(original)
            protected = scope / "保留.jpg"
            protected.write_bytes(b"sentinel")
            engine = DiskTraceEngine(root, state_dir=root / "state", mode="formal")
            with TestClient(create_app(engine), base_url="http://127.0.0.1") as client:
                self.assertEqual(client.get("/api/overview").status_code, 401)
                client.headers["x-disktrace-token"] = engine.access_token

                def post(route, **payload):
                    r = client.post("/api/" + route, json=payload)
                    self.assertEqual(r.status_code, 200, r.text[:500])
                    return r.json()

                result = post("custom-dirs", path=str(scope))
                vid = result["volume_id"]
                volume = next(v for v in result["volumes"] if v["volume_id"] == vid)
                self.assertEqual(volume["drive_type"], "custom_dir")
                self.assertEqual(Path(volume["mount_point"]), scope)
                self.assertFalse(volume["write_authorized"])
                self.assertTrue(volume["identity_verified"])
                post("scan/start", volume_id=vid, async_mode=False)
                data = dict(volume_id=vid, mode="manual_confirmed_items",
                            file_paths=[str(file)], target_dir=str(root / "DiskTrace_Backups"))
                preview = post("cleanup/preview", **data)
                self.assertEqual([f["abs_path"] for f in preview["files"]], [str(file)])
                token = preview["confirmation_token"]
                self.assertEqual(client.post("/api/cleanup/execute", json={
                    **data, "explicit_user_confirm": True,
                }).json()["code"], "PREVIEW_REQUIRED")
                self.assertTrue(file.is_file())
                post("volumes/authorize", volume_id=vid, authorized=True, preview_token=token)
                file.write_bytes(original + b"changed")
                rejected = client.post("/api/cleanup/execute", json={
                    **data, "explicit_user_confirm": True, "confirmation_token": token,
                })
                self.assertEqual(rejected.status_code, 400)
                self.assertEqual(file.read_bytes(), original + b"changed")
                file.write_bytes(original)
                token = post("cleanup/preview", **data)["confirmation_token"]
                cleaned = post("cleanup/execute", **data, confirmation_token=token, explicit_user_confirm=True)
                self.assertEqual(cleaned["deleted_count"], 1)
                self.assertFalse(file.exists())
                self.assertEqual(protected.read_bytes(), b"sentinel")
                rec = dict(backup_id=cleaned["backup_id"])
                token = post("backups/restore/preview", **rec)["confirmation_token"]
                restored = post("backups/restore", **rec, explicit_user_confirm=True, confirmation_token=token)
                self.assertEqual(restored["restored_count"], 1)
                self.assertEqual(file.read_bytes(), original)
                manual = {k: v for k, v in data.items() if k != "mode"}
                token = post("backups/preview", **manual)["confirmation_token"]
                post("backups/manual", **manual, confirmation_token=token, explicit_user_confirm=True)
                self.assertEqual(engine.db.get_cleanup_statistics(vid)["net_freed_bytes"],
                                 cleaned["net_freed_bytes"])
                token = post("cleanup/preview", **data)["confirmation_token"]
                post("volumes/authorize", volume_id=vid, authorized=False)
                self.assertEqual(client.post("/api/cleanup/execute", json={
                    **data, "explicit_user_confirm": True, "confirmation_token": token,
                }).status_code, 400)
                self.assertFalse(engine.db.get_registered_volume(vid)["write_authorized"])
                self.assertEqual(file.read_bytes(), original)
