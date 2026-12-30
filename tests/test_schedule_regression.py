"""Exercise native enrollment and recovery against a disposable registry, never real tasks."""
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

from disktrace import native_schedule as native
from disktrace.safety import SafetyAbortError
from disktrace.scheduler import create_or_update_schedule
from disktrace.storage import StorageDB


class NativeScheduleRegistration(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory(prefix="disktrace-schedule-")
        self.addCleanup(tmp.cleanup)
        root = Path(tmp.name).resolve()
        self.db = StorageDB(root / "test.sqlite3")
        self.engine = SimpleNamespace(
            db=self.db, state_dir=root, mode="formal",
            get_backup_target_dir=lambda: root / "backup", list_all_volumes=lambda: [],
        )
        job = create_or_update_schedule(
            self.db, "generated", "backup", "daily", source_paths=[str(root / "source")]
        )
        self.sid = job["schedule_id"]
        self.backend = native.WindowsTasks()
        self.backend._ps = Mock(return_value="")
        self.backend.user_sid = Mock(return_value="S-1-5-21-123")
        self.enterContext(patch.object(native, "_available", return_value=True))
        self.enterContext(patch.object(native, "_snapshot", return_value={"schedule_id": self.sid}))

    def enable(self):
        return native.enable_native(self.engine, self.sid, confirmed=True, backend=self.backend)

    def test_access_denied_does_not_lock_the_saved_plan(self):
        self.db.set_setting(native.KEY, {"other": {"state": "active"}})
        self.backend._ps.return_value = "ACCESS_DENIED"
        with self.assertRaises(SafetyAbortError) as error:
            self.enable()
        self.assertEqual(error.exception.code, "WINDOWS_TASK_ACCESS_DENIED")
        self.assertEqual(self.db.get_setting(native.KEY), {"other": {"state": "active"}})
        self.assertIsNotNone(self.db.get_schedule(self.sid))
        self.backend._ps.return_value = ""
        self.assertEqual(self.enable()["state"], "active")

    def test_lost_reply_preserves_marker_but_never_licenses_execution(self):
        self.backend._ps.side_effect = SafetyAbortError("WINDOWS_TASK_ERROR", "timeout")
        with self.assertRaises(SafetyAbortError):
            self.enable()
        pending = self.db.get_setting(native.KEY)[self.sid]
        self.assertEqual(pending["state"], "pending")
        with self.assertRaises(SafetyAbortError) as error:
            native.run_native(self.engine, self.sid, backend=self.backend)
        self.assertEqual(error.exception.code, "NATIVE_CONSENT_REQUIRED")
        self.backend._ps.side_effect = None
        native.disable_native(self.engine, self.sid, backend=self.backend)
        self.assertEqual(self.backend._ps.call_args.args[1],
                         {"DT_NAME": pending["name"], "DT_MARK": pending["marker"]})
        self.assertEqual(native.native_status(self.engine, self.sid)["state"], "off")

    def test_unacknowledged_run_requires_review_and_never_replays(self):
        self.enable()
        records = self.db.get_setting(native.KEY)
        records[self.sid]["in_flight"] = 1
        self.db.set_setting(native.KEY, records)
        with patch.object(native, "evaluate_and_run_due_schedules") as dispatch:
            report = native.run_native(self.engine, self.sid, backend=self.backend)
        self.assertEqual(report[0]["action"], "needs_review")
        dispatch.assert_not_called()
