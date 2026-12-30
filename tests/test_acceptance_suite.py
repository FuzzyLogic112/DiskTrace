"""盘迹 DiskTrace V1.0 隔离测试全场景自动化验证套件（100% 运行于临时隔离目录，绝不清理或改动宿主机真实数据）

逐项覆盖 DiskTrace-Acceptance.md 全部必验条目：
1. 物理盘与卷区分、只读扫描、无权限/符号链接跳过说明、扫描中途取消；
2. 快照及差异时间线、异常增长识别、软件归属排行与「归属不明」明确标注；
3. 跨盘内容 SHA-256 查重：同名同大小但内容不同绝不误判、同卷 NTFS 硬链接识别不虚报双倍释放空间；
4. 保护名单与安全红线：默认只读、未预览禁止授权、未授权禁止清理；系统关键/密码/Cookie会话/游戏存档/私人文档/微信聊天附件/RAW照片/保护名单/备份仓全部强制排除；大文件与重复项无单独确认禁止删除；
5. 拔盘离线、盘符漂移 (U: -> W: 继承卷历史)、设备更换与盘符复用 (新陌生 U 盘复用 U: 绝不继承旧盘清理授权！)；
6. ZIP 与 7z 压缩备份、AES-256 加密备份、跨物理盘推荐与同盘备份净释放量扣减、避免重复冗余备份；
7. 失败路径零误删验证：低空间中止、目标盘掉线中止、归档损坏中止、删前二次核对源文件变动中止、目录联接点 (Junction) 防越界拦截、文件被进程独占占用自动跳过不强关；
8. 备份中心：浏览清单、再次校验、单文件与整批恢复、重建缺失目录、默认不覆盖同名文件、阻止 `../` 路径越界、常规工具离线直接解压一致性、过期普通备份清理与永久锁定重要备份分治；
9. 日 / 周 / 月独立排期：执行时间、阈值、闲置/电池/游戏运行自动暂停、关机重启错过计划补跑与顺延策略、禁止静默新增清理授权。"""

from __future__ import annotations

import json
from contextlib import ExitStack
import os
import subprocess
import sys
import tempfile
import threading
import time
import unittest
import zipfile
from unittest.mock import patch
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parent.parent
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from disktrace.archiver import (
    SafetyAbortError,
    browse_backup_contents,
    create_verified_backup,
    execute_safe_cleanup,
    purge_expired_cleanup_backups,
    recommend_backup_directory,
    restore_from_backup,
    verify_backup_archive,
)
from disktrace.rules import BUILTIN_PROTECTED_PATTERNS, build_explainable_recommendations
from disktrace.sandbox import provision_isolated_sandbox
from disktrace.scheduler import create_or_update_schedule, evaluate_and_run_due_schedules
from disktrace.scanner import (
    ScanTaskHandle,
    compare_snapshots_diff,
    compute_full_sha256,
    find_exact_duplicates,
    scan_volume_readonly,
)
from disktrace.server import DiskTraceEngine
from disktrace.sysinfo import find_7zip_binary
from disktrace import sysinfo


class DiskTraceAcceptanceSuite(unittest.TestCase):
    def setUp(self) -> None:
        # Never enumerate Windows runner/host physical volumes during isolated tests.
        # Native Windows APIs are exercised separately against newly created test paths.
        if os.name == "nt":
            stack = ExitStack()
            self.addCleanup(stack.close)
            stack.enter_context(patch.object(sysinfo, "_query_windows_physical_disks", return_value=({}, {})))
            stack.enter_context(patch.object(sysinfo.ctypes.windll.kernel32, "GetLogicalDrives", return_value=0))
        self._tmp = tempfile.TemporaryDirectory(prefix="disktrace_isolated_test_")
        self.test_root = Path(self._tmp.name).resolve()
        self.engine = DiskTraceEngine(app_root=PROJECT_ROOT, state_dir=self.test_root / "state")
        self.db = self.engine.db
        self.sandbox_info = provision_isolated_sandbox(self.engine.sandbox_dir, self.db, reset=True)
        # Windows provisioner creates a junction; on POSIX create an equivalent
        # outside-of-volume symlink rather than silently skipping the same assertion.
        if os.name != "nt":
            link = Path(self.sandbox_info["vol_sys_dir"]) / "AppData" / "Local" / "Temp" / "junction_to_outside"
            if not os.path.lexists(link):
                link.symlink_to(self.engine.sandbox_dir / "outside_protected_zone", target_is_directory=True)

    def tearDown(self) -> None:
        # 安全卸载测试联接点后再移除临时目录
        junc = Path(self.sandbox_info["vol_sys_dir"]) / "AppData" / "Local" / "Temp" / "junction_to_outside"
        if os.name == "nt" and os.path.lexists(junc):
            subprocess.run(["cmd", "/c", "rmdir", str(junc)], capture_output=True)
        self._tmp.cleanup()

    def _get_vol(self, vid: str) -> dict:
        for v in self.engine.list_all_volumes():
            if v["volume_id"] == vid:
                return v
        raise KeyError(vid)

    def test_01_readonly_scan_diff_unknown_owner_and_junction_boundary(self) -> None:
        """测试只读扫描、联接点防越界跳过说明、未识别软件标出「归属不明」、快照差异与异常增长"""
        vol_sys = self._get_vol("vvol-isolated-sys-01")
        vol_data = self._get_vol("vvol-isolated-data-02")

        snap1 = scan_volume_readonly(vol_sys, self.db, backup_root_dir=self.engine.get_backup_target_dir())
        self.assertEqual(snap1["status"], "completed")
        # 验证指向外部目录的 Windows Junction 被识别并跳过，外部文件绝未被纳入快照
        self.assertGreaterEqual(snap1["skipped_count"], 1)
        snap1_files = self.db.get_snapshot_files(snap1["snapshot_id"])
        self.assertFalse(any("do_not_touch_outside" in f["abs_path"] for f in snap1_files))

        # 验证归属不明软件被明确标出
        snap_data = scan_volume_readonly(vol_data, self.db, backup_root_dir=self.engine.get_backup_target_dir())
        unknown_owners = [a for a in snap_data["app_rank"] if a["is_unknown"]]
        self.assertTrue(len(unknown_owners) >= 1, "未识别目录必须明确标出归属不明")

        # 注入突增崩溃转储样本并生成第二次快照，核验快照差异时间线与异常增长检测
        spike_file = Path(vol_sys["mount_point"]) / "AppData" / "Local" / "CrashDumps" / "growth_spike.dmp"
        spike_file.parent.mkdir(parents=True, exist_ok=True)
        spike_file.write_bytes(b"SPIKE_DATA_" * 40000)
        snap2 = scan_volume_readonly(vol_sys, self.db, backup_root_dir=self.engine.get_backup_target_dir())

        diff = compare_snapshots_diff(
            self.db, snap2["snapshot_id"], snap1["snapshot_id"], anomaly_threshold_bytes=128 * 1024
        )
        self.assertEqual(diff["added_count"], 1)
        self.assertGreater(diff["total_delta_bytes"], 400000)
        self.assertTrue(len(diff["anomalies"]) >= 1)

        # 验证扫描取消机制
        cancel_handle = ScanTaskHandle("scan-cancel-test", vol_sys["volume_id"])
        cancel_handle.cancel()
        snap_cancelled = scan_volume_readonly(vol_sys, self.db, handle=cancel_handle)
        self.assertEqual(snap_cancelled["status"], "cancelled")

    def test_02_cross_volume_duplicates_sha256_and_hardlink_detection(self) -> None:
        """测试跨盘查重：同名且完全同大小但内容不同的文件绝不误判为重复；同卷 NTFS 硬链接不虚报重复释放量"""
        vol_sys = self._get_vol("vvol-isolated-sys-01")
        vol_data = self._get_vol("vvol-isolated-data-02")
        scan_volume_readonly(vol_sys, self.db)
        scan_volume_readonly(vol_data, self.db)

        res = find_exact_duplicates(
            self.db, ["vvol-isolated-sys-01", "vvol-isolated-data-02"], min_size_bytes=1024
        )
        self.assertEqual(res["group_count"], 1)
        grp = res["groups"][0]
        self.assertTrue(grp["cross_volume"])
        # Workspace 下同名同大小但内容不同的干扰文件绝不能出现在该 SHA-256 重复簇中！
        member_paths = [m["rel_path"] for m in grp["members"]]
        self.assertFalse(any("Workspace" in mp for mp in member_paths))
        # S: 上有原件 + 硬链接镜像（共 1 份物理块），T: 上有 1 份跨盘副本 -> 合计 3 个路径成员，但物理独立副本只有 2 份！
        if len(grp["members"]) == 3:
            self.assertEqual(grp["distinct_physical_copies"], 2)
            self.assertEqual(grp["reclaimable_bytes"], grp["size_bytes"] * 1)
            self.assertEqual(res["hardlink_siblings_detected"], 1)

    def test_03_authorization_gates_protection_redlines_and_real_disk_guard(self) -> None:
        """测试三级安全锁：真实盘拒绝写操作、未授权卷拒绝、未预览禁止授权、保护名单与大文件无确认禁止删除"""
        all_vols = self.engine.list_all_volumes()
        # Exercise the non-virtual guard on a fabricated source in this test's
        # own TemporaryDirectory even when no real volumes are enumerated.
        ordinary = dict(self._get_vol("vvol-isolated-sys-01"), is_virtual_test=False)
        guard_file = Path(ordinary["mount_point"]) / "dummy.tmp"
        guard_file.write_bytes(b"TEST_GUARD")
        with self.assertRaises(SafetyAbortError) as ctx_real:
            execute_safe_cleanup(
                self.db,
                ordinary,
                all_vols,
                [{"abs_path": str(guard_file), "rel_path": "dummy.tmp"}],
                self.engine.get_backup_target_dir(),
                mode="manual_confirmed_items",
                explicit_user_confirm=True,
            )
        self.assertEqual(ctx_real.exception.code, "ISOLATION_GUARD_BLOCKED")
        self.assertEqual(guard_file.read_bytes(), b"TEST_GUARD")

        vol_sys = self._get_vol("vvol-isolated-sys-01")
        snap = scan_volume_readonly(vol_sys, self.db, backup_root_dir=self.engine.get_backup_target_dir())
        files = self.db.get_snapshot_files(snap["snapshot_id"])

        # 验证微信附件、浏览器 Cookies/Login Data、办公文档、RAW 照片、游戏存档、SSH 密钥全部被分级为 protected
        protected_rel_paths = [f["rel_path"] for f in files if f["safety_class"] == "protected"]
        for must_protect_kw in ("Cookies", "Login Data", "WeChat Files", "Documents", "DCIM", "Saved Games", ".ssh"):
            self.assertTrue(
                any(must_protect_kw.lower() in p.lower() for p in protected_rel_paths),
                f"关键个人资产 {must_protect_kw} 必须默认纳入保护名单",
            )

        temp_targets = [f for f in files if f["rule_id"] == "win_temp_files"]
        self.assertTrue(len(temp_targets) >= 2)

        # 1) 卷默认只读未授权 -> 拦截且原文件仍在
        with self.assertRaises(SafetyAbortError) as ctx1:
            execute_safe_cleanup(
                self.db, vol_sys, all_vols, temp_targets, self.engine.get_backup_target_dir(), rule_id="win_temp_files"
            )
        self.assertEqual(ctx1.exception.code, "VOLUME_UNAUTHORIZED")

        # 2) 开通卷授权，但规则未预览 -> 拦截
        self.db.set_volume_authorization(vol_sys["volume_id"], True)
        vol_sys = self._get_vol("vvol-isolated-sys-01")
        with self.assertRaises(SafetyAbortError) as ctx2:
            execute_safe_cleanup(
                self.db, vol_sys, all_vols, temp_targets, self.engine.get_backup_target_dir(), rule_id="win_temp_files"
            )
        self.assertEqual(ctx2.exception.code, "PREVIEW_REQUIRED")

        # 3) 大文件/重复文件未传 explicit_user_confirm -> 拦截
        with self.assertRaises(SafetyAbortError) as ctx3:
            execute_safe_cleanup(
                self.db,
                vol_sys,
                all_vols,
                temp_targets,
                self.engine.get_backup_target_dir(),
                mode="manual_confirmed_items",
                explicit_user_confirm=False,
            )
        self.assertEqual(ctx3.exception.code, "CONFIRM_REQUIRED")

    def test_04_usb_unplug_letter_drift_and_letter_reuse_isolation(self) -> None:
        """测试移动 U 盘默认只读、盘符漂移继承历史快照、陌生新 U 盘复用旧盘符绝不继承授权"""
        usb = self._get_vol("vvol-isolated-usb-03")
        self.assertFalse(usb["write_authorized"], "移动存储必须默认只读")
        snap_u = scan_volume_readonly(usb, self.db)

        # 单独授权该块 U 盘 (序列号 E500F603)
        self.db.set_volume_authorization("vvol-isolated-usb-03", True)

        # 场景 A：同一块 U 盘盘符从 U: 漂移到 W: -> 历史快照仍归属该卷且识别出漂移提醒
        vvols = {v["volume_id"]: v for v in self.db.list_virtual_volumes()}
        vvols["vvol-isolated-usb-03"]["drive_letter"] = "W:"
        self.db.upsert_virtual_volume(vvols["vvol-isolated-usb-03"])
        usb_drifted = self._get_vol("vvol-isolated-usb-03")
        self.assertEqual(usb_drifted["drive_letter"], "W:")
        self.assertIn("盘符漂移", usb_drifted.get("drift_notice") or "")
        self.assertEqual(usb_drifted["latest_snapshot"]["snapshot_id"], snap_u["snapshot_id"])

        # 场景 B：旧 U 盘拔出离线，另一块全新陌生 U 盘插入并复用盘符 U: -> 必须强制识别为新设备且只读未授权！
        vvols["vvol-isolated-usb-03"]["online"] = 0
        vvols["vvol-isolated-usb-03"]["drive_letter"] = "U:"
        self.db.upsert_virtual_volume(vvols["vvol-isolated-usb-03"])

        stranger_dir = self.engine.sandbox_dir / "vol_usb_stranger"
        stranger_dir.mkdir(parents=True, exist_ok=True)
        (stranger_dir / "Temp").mkdir(exist_ok=True)
        stranger_file = stranger_dir / "Temp" / "stranger.tmp"
        stranger_file.write_bytes(b"STRANGER_DEVICE_FILE_" * 512)

        self.db.upsert_virtual_volume(
            {
                "volume_id": "vvol-stranger-new-usb",
                "mount_point": str(stranger_dir),
                "drive_letter": "U:",
                "label": "陌生新U盘",
                "serial_hex": "NEW99999",
                "volume_guid": "Volume{stranger-new-99999}",
                "physical_disk_id": "phys-usb-new",
                "physical_disk_model": "New USB Flash",
                "is_removable": True,
                "online": True,
            }
        )
        stranger_vol = self._get_vol("vvol-stranger-new-usb")
        self.assertFalse(stranger_vol["write_authorized"], "复用旧盘符 U: 的新设备绝不能继承旧设备的写授权！")
        self.assertIn("设备更换/盘符复用", stranger_vol.get("drift_notice") or "")

        with self.assertRaises(SafetyAbortError) as ctx_stranger:
            execute_safe_cleanup(
                self.db,
                stranger_vol,
                self.engine.list_all_volumes(),
                [{"abs_path": str(stranger_file), "rel_path": "Temp/stranger.tmp", "size_bytes": stranger_file.stat().st_size}],
                self.engine.get_backup_target_dir(),
                mode="manual_confirmed_items",
                explicit_user_confirm=True,
            )
        self.assertEqual(ctx_stranger.exception.code, "VOLUME_UNAUTHORIZED")
        self.assertTrue(stranger_file.exists(), "未授权新设备上的原文件必须毫发无损")

    def test_05_failure_paths_never_delete_source_files(self) -> None:
        """测试全部异常失败路径 0 误删：低空间、备份盘掉线、归档损坏、删前源文件突变、文件被进程占用"""
        vol_sys = self._get_vol("vvol-isolated-sys-01")
        self.db.set_volume_authorization(vol_sys["volume_id"], True)
        self.db.upsert_rule_policy(vol_sys["volume_id"], "win_temp_files", {"previewed": True, "authorized": True})
        vol_sys = self._get_vol("vvol-isolated-sys-01")

        target_file = Path(vol_sys["mount_point"]) / "AppData" / "Local" / "Temp" / "installer_unpack_old.tmp"
        orig_sha = compute_full_sha256(target_file)
        cand = [
            {
                "abs_path": str(target_file),
                "rel_path": "AppData/Local/Temp/installer_unpack_old.tmp",
                "size_bytes": target_file.stat().st_size,
                "safety_class": "whitelist_regenerable",
            }
        ]

        # 失败路径 1：备份目标盘空间不足 (仅 512 B)
        vvols = {v["volume_id"]: v for v in self.db.list_virtual_volumes()}
        vvols["vvol-isolated-data-02"]["free_bytes_override"] = 512
        self.db.upsert_virtual_volume(vvols["vvol-isolated-data-02"])
        with self.assertRaises(SafetyAbortError) as ctx_low:
            execute_safe_cleanup(
                self.db,
                vol_sys,
                self.engine.list_all_volumes(),
                cand,
                self.engine.get_backup_target_dir(),
                rule_id="win_temp_files",
            )
        self.assertEqual(ctx_low.exception.code, "LOW_DISK_SPACE")
        self.assertTrue(target_file.exists())

        # 失败路径 2：备份目标盘突然拔出掉线
        vvols["vvol-isolated-data-02"]["free_bytes_override"] = None
        vvols["vvol-isolated-data-02"]["online"] = 0
        self.db.upsert_virtual_volume(vvols["vvol-isolated-data-02"])
        with self.assertRaises(SafetyAbortError) as ctx_off:
            execute_safe_cleanup(
                self.db,
                vol_sys,
                self.engine.list_all_volumes(),
                cand,
                self.engine.get_backup_target_dir(),
                rule_id="win_temp_files",
            )
        self.assertEqual(ctx_off.exception.code, "TARGET_OFFLINE")
        self.assertTrue(target_file.exists())
        vvols["vvol-isolated-data-02"]["online"] = 1
        self.db.upsert_virtual_volume(vvols["vvol-isolated-data-02"])

        # 失败路径 3：备份归档落盘后在删前复核时损坏 -> 立即中止并保留原文件
        def _corrupt_archive(apath: Path) -> None:
            raw = bytearray(apath.read_bytes())
            raw[-12:-2] = b"CORRUPTED!"
            apath.write_bytes(bytes(raw))

        with self.assertRaises(SafetyAbortError) as ctx_corrupt:
            execute_safe_cleanup(
                self.db,
                vol_sys,
                self.engine.list_all_volumes(),
                cand,
                self.engine.get_backup_target_dir(),
                rule_id="win_temp_files",
                corrupt_archive_hook=_corrupt_archive,
            )
        self.assertEqual(ctx_corrupt.exception.code, "ARCHIVE_CORRUPT_BEFORE_DELETE")
        self.assertTrue(target_file.exists())
        self.assertEqual(compute_full_sha256(target_file), orig_sha)

        # 失败路径 4：备份完成后、删除前最后一刻源文件发生内容变化 -> 立即中止并保留最新原文件！
        def _mutate_source_before_delete() -> None:
            with open(target_file, "ab") as fp:
                fp.write(b"_NEW_USER_APPENDED_BYTES")

        with self.assertRaises(SafetyAbortError) as ctx_mut:
            execute_safe_cleanup(
                self.db,
                vol_sys,
                self.engine.list_all_volumes(),
                cand,
                self.engine.get_backup_target_dir(),
                rule_id="win_temp_files",
                pre_delete_hook=_mutate_source_before_delete,
            )
        self.assertEqual(ctx_mut.exception.code, "SOURCE_CHANGED")
        self.assertTrue(target_file.exists())
        self.assertTrue(target_file.read_bytes().endswith(b"_NEW_USER_APPENDED_BYTES"))

        # 失败路径 5：Windows 下文件正被其他进程独占句柄占用 -> 自动跳过不强关进程、不崩溃
        if os.name == "nt":
            import msvcrt

            locked_file = Path(vol_sys["mount_point"]) / "AppData" / "Local" / "Temp" / "render_preview_stale.tmp"
            fp_lock = open(locked_file, "r+b")
            try:
                # 独占打开一个无共享 Win32 句柄模拟软件正在写入
                import ctypes
                from ctypes import wintypes

                k32 = ctypes.WinDLL("kernel32", use_last_error=True)
                k32.CreateFileW.restype = ctypes.c_void_p
                k32.CloseHandle.argtypes = [ctypes.c_void_p]
                fp_lock.close()
                h_excl = k32.CreateFileW(str(locked_file), 0x80000000 | 0x40000000, 0, None, 3, 0, None)
                try:
                    with self.assertRaises(SafetyAbortError) as ctx_lock:
                        execute_safe_cleanup(
                            self.db,
                            vol_sys,
                            self.engine.list_all_volumes(),
                            [
                                {
                                    "abs_path": str(locked_file),
                                    "rel_path": "AppData/Local/Temp/render_preview_stale.tmp",
                                    "size_bytes": 1024,
                                    "safety_class": "whitelist_regenerable",
                                }
                            ],
                            self.engine.get_backup_target_dir(),
                            rule_id="win_temp_files",
                        )
                    self.assertEqual(ctx_lock.exception.code, "NO_ELIGIBLE_FILES")
                finally:
                    if h_excl and h_excl != ctypes.c_void_p(-1).value:
                        k32.CloseHandle(h_excl)
            finally:
                if not fp_lock.closed:
                    fp_lock.close()
            self.assertTrue(locked_file.exists())

    def test_06_full_closed_loop_zip_7z_encrypted_cleanup_restore_and_offline_unpack(self) -> None:
        """测试完整闭环：预览 -> 授权 -> 7z AES 加密压缩备份与校验 -> 清理与同盘净释放扣减 -> 防覆盖/防越界还原 -> 外部标准工具离线直解 -> 过期与永久锁定分治"""
        vol_sys = self._get_vol("vvol-isolated-sys-01")
        all_vols = self.engine.list_all_volumes()
        self.db.set_volume_authorization(vol_sys["volume_id"], True)
        self.db.upsert_rule_policy(vol_sys["volume_id"], "win_temp_files", {"previewed": True, "authorized": True})
        vol_sys = self._get_vol("vvol-isolated-sys-01")

        f1 = Path(vol_sys["mount_point"]) / "AppData" / "Local" / "Temp" / "installer_unpack_old.tmp"
        f2 = Path(vol_sys["mount_point"]) / "AppData" / "Local" / "Temp" / "render_preview_stale.tmp"
        sha1 = compute_full_sha256(f1)
        sha2 = compute_full_sha256(f2)

        # 1) 测试同物理盘备份时，净释放量必须如实扣除备份包占用体积！
        same_disk_bkp_dir = Path(vol_sys["mount_point"]) / "DiskTrace_Backups_SameDisk"
        res_same = execute_safe_cleanup(
            db=self.db,
            source_volume=vol_sys,
            all_volumes=all_vols,
            candidate_files=[
                {
                    "abs_path": str(f1),
                    "rel_path": "AppData/Local/Temp/installer_unpack_old.tmp",
                    "size_bytes": f1.stat().st_size,
                    "safety_class": "whitelist_regenerable",
                }
            ],
            backup_target_dir=same_disk_bkp_dir,
            rule_id="win_temp_files",
            archive_format="zip",
        )
        self.assertTrue(res_same["same_physical_disk"])
        self.assertGreater(res_same["backup_occupied_bytes"], 0)
        self.assertEqual(
            res_same["net_freed_bytes"],
            res_same["gross_freed_bytes"] - res_same["backup_occupied_bytes"],
        )
        self.assertFalse(f1.exists())

        # 验证卸载产品后使用常规标准 zipfile 工具即可直接离线解压出与原文件 SHA-256 完全一致的数据
        offline_extract_dir = self.test_root / "offline_standard_unzip"
        with zipfile.ZipFile(res_same["archive_path"], "r") as zf:
            zf.extractall(offline_extract_dir)
        extracted_f1 = offline_extract_dir / "files" / "AppData" / "Local" / "Temp" / "installer_unpack_old.tmp"
        self.assertTrue(extracted_f1.exists())
        self.assertEqual(compute_full_sha256(extracted_f1), sha1)

        # 2) 测试 7z 格式 + AES-256 密码加密跨物理盘备份与清理（若环境具备 7-Zip）
        seven_zip = find_7zip_binary()
        fmt2 = "7z" if seven_zip else "zip"
        pwd2 = "DiskTraceSafe#2026" if seven_zip else None

        res_7z = execute_safe_cleanup(
            db=self.db,
            source_volume=vol_sys,
            all_volumes=all_vols,
            candidate_files=[
                {
                    "abs_path": str(f2),
                    "rel_path": "AppData/Local/Temp/render_preview_stale.tmp",
                    "size_bytes": f2.stat().st_size,
                    "safety_class": "whitelist_regenerable",
                }
            ],
            backup_target_dir=self.engine.get_backup_target_dir(),
            rule_id="win_temp_files",
            archive_format=fmt2,
            password=pwd2,
        )
        self.assertFalse(res_7z["same_physical_disk"], "跨物理盘备份到 T: 不应计为同盘")
        self.assertEqual(res_7z["backup_occupied_bytes"], 0)
        self.assertFalse(f2.exists())

        bkp_7z = self.db.get_backup(res_7z["backup_id"])
        if pwd2:
            # 无密码或错误密码校验必须拦截
            bad_v = verify_backup_archive(bkp_7z, password="WrongPassword")
            self.assertFalse(bad_v["ok"])

        # 删除父目录以验证恢复引擎自动重建目录 + 单文件精确恢复 + 内容 SHA-256 100% 一致
        restore_ok = restore_from_backup(
            db=self.db,
            backup_rec=bkp_7z,
            all_volumes=self.engine.list_all_volumes(),
            password=pwd2,
            conflict_policy="skip",
        )
        self.assertTrue(restore_ok["ok"])
        self.assertTrue(f2.exists())
        self.assertEqual(compute_full_sha256(f2), sha2)

        # 3) 验证恢复同名文件默认绝不覆盖已有新内容！
        f2.write_bytes(b"USER_NEW_MODIFIED_CONTENT_AFTER_RESTORE")
        restore_conflict = restore_from_backup(
            db=self.db,
            backup_rec=bkp_7z,
            all_volumes=self.engine.list_all_volumes(),
            password=pwd2,
            conflict_policy="skip",
        )
        self.assertEqual(restore_conflict["restored_count"], 0)
        self.assertEqual(len(restore_conflict["skipped_conflicts"]), 1)
        self.assertEqual(f2.read_bytes(), b"USER_NEW_MODIFIED_CONTENT_AFTER_RESTORE")

        # 4) 验证恶意篡改清单注入 `../../escape.txt` 时恢复引擎 100% 阻止路径越界！
        bkp_same = self.db.get_backup(res_same["backup_id"])
        mpath = Path(bkp_same["manifest_path"])
        original_manifest = mpath.read_bytes()
        mdoc = json.loads(original_manifest)
        mdoc["files"][0]["rel_path"] = "../../evil_traversal_escape.tmp"
        mpath.write_text(json.dumps(mdoc, ensure_ascii=False), encoding="utf-8")

        # V1.1 validates the entire archive and sidecar before any restoration.
        with self.assertRaises(SafetyAbortError) as invalid_archive:
            restore_from_backup(
                db=self.db,
                backup_rec=bkp_same,
                all_volumes=self.engine.list_all_volumes(),
                conflict_policy="skip",
            )
        self.assertEqual(invalid_archive.exception.code, "RESTORE_VERIFY_FAILED")
        self.assertFalse((self.engine.sandbox_dir.parent / "evil_traversal_escape.tmp").exists())
        # Restore the original fixture manifest before testing normal expiration.
        mpath.write_bytes(original_manifest)

        # 5) 验证重要锁定备份与过期普通备份分开管理
        self.db.update_backup(bkp_7z["backup_id"], {"important_locked": True})
        future_ts = time.time() + 90 * 86400
        purge_res = purge_expired_cleanup_backups(self.db, now_override=future_ts)
        self.assertIn(bkp_same["backup_id"], purge_res["purged"])
        self.assertIn(bkp_7z["backup_id"], purge_res["kept_important_locked"])
        self.assertTrue(Path(bkp_7z["archive_path"]).exists(), "重要永久锁定备份绝不可被过期清理误删")

    def test_07_daily_weekly_monthly_schedules_pause_conditions_and_missed_window(self) -> None:
        """测试日/周/月计划：禁止静默新增授权、电池/游戏/非闲置暂停、关机错过计划处理及正常到期执行"""
        vol_data = self._get_vol("vvol-isolated-data-02")

        # 1) 未授权卷创建自动清理计划 -> 必须拦截（禁止静默新增清理授权！）
        with self.assertRaises(SafetyAbortError) as ctx_unauth:
            create_or_update_schedule(
                self.db,
                volume_id=vol_data["volume_id"],
                task_kind="cleanup",
                cadence="daily",
                rule_ids=["dev_package_http_cache"],
            )
        self.assertEqual(ctx_unauth.exception.code, "SCHEDULE_VOLUME_UNAUTHORIZED")

        # 显式开通卷与规则授权后创建每日清理计划 + 每月独立备份计划
        self.db.set_volume_authorization(vol_data["volume_id"], True)
        self.db.upsert_rule_policy(
            vol_data["volume_id"], "dev_package_http_cache", {"previewed": True, "authorized": True}
        )
        base_now = time.time()
        sched_clean = create_or_update_schedule(
            self.db,
            volume_id=vol_data["volume_id"],
            task_kind="cleanup",
            cadence="daily",
            time_hhmm="03:00",
            rule_ids=["dev_package_http_cache"],
            min_reclaim_bytes=1024,
            require_idle_sec=300,
            pause_on_battery=True,
            pause_on_game=True,
            missed_policy="skip_to_next",
            now_ts=base_now,
        )
        sched_bkp = create_or_update_schedule(
            self.db,
            volume_id=vol_data["volume_id"],
            task_kind="backup",
            cadence="monthly",
            monthday=15,
            time_hhmm="04:00",
            source_paths=[str(Path(vol_data["mount_point"]) / "MysteryVendorApp")],
            missed_policy="run_on_next_check",
            now_ts=base_now,
        )

        # 2) 模拟到期但正在使用电池且运行游戏 -> 必须自动暂停延后，不删除文件
        due_time = float(sched_clean["next_run_at"]) + 60
        rep_deferred = evaluate_and_run_due_schedules(
            self.db,
            self.engine.list_all_volumes(),
            self.engine.get_backup_target_dir(),
            now_ts=due_time,
            condition_overrides={"on_battery": True, "game_running": True, "active_games": ["cs2.exe"], "idle_seconds": 10},
        )
        self.assertEqual(rep_deferred[0]["action"], "deferred")
        pip_cache_file = Path(vol_data["mount_point"]) / "DevCache" / "pip" / "cache" / "wheel_torch_mock_cache.whl"
        self.assertTrue(pip_cache_file.exists())

        # 3) 模拟关机错过计划窗口超过 5 小时且策略为 skip_to_next -> 自动顺延下一周期
        missed_time = float(sched_clean["next_run_at"]) + 5 * 3600
        rep_missed = evaluate_and_run_due_schedules(
            self.db,
            self.engine.list_all_volumes(),
            self.engine.get_backup_target_dir(),
            now_ts=missed_time,
            condition_overrides={"on_battery": False, "game_running": False, "idle_seconds": 600},
        )
        clean_rep = next(r for r in rep_missed if r["schedule_id"] == sched_clean["schedule_id"])
        self.assertEqual(clean_rep["action"], "missed_skipped")
        self.assertTrue(pip_cache_file.exists())

        # 4) 在下一个正常到期窗口且电源/闲置满足条件时 -> 自动完成前置备份与白名单清理，且月度定时备份逾期后按 run_on_next_check 正常补跑！
        updated_clean = self.db.get_schedule(sched_clean["schedule_id"])
        run_time = max(float(updated_clean["next_run_at"]) + 30, float(sched_bkp["next_run_at"]) + 7200)
        # 将清理计划调整为 run_on_next_check 验证正常到期执行
        updated_clean["missed_policy"] = "run_on_next_check"
        self.db.upsert_schedule(updated_clean)

        rep_exec = evaluate_and_run_due_schedules(
            self.db,
            self.engine.list_all_volumes(),
            self.engine.get_backup_target_dir(),
            now_ts=run_time,
            condition_overrides={"on_battery": False, "game_running": False, "idle_seconds": 900},
        )
        actions = {r["schedule_id"]: r["action"] for r in rep_exec}
        self.assertEqual(actions[sched_clean["schedule_id"]], "executed_cleanup")
        self.assertEqual(actions[sched_bkp["schedule_id"]], "executed_backup")
        self.assertFalse(pip_cache_file.exists(), "授权白名单缓存应在自动备份校验后被按期清理")

    def test_08_scan_pause_resume_and_file_limit(self) -> None:
        vol = self._get_vol("vvol-isolated-data-02")
        sample = Path(vol["mount_point"]) / "generated-scan-samples"
        sample.mkdir()
        for index in range(512):
            (sample / f"sample-{index:04d}.txt").write_text(f"fixture {index}", encoding="utf-8")
        handle = ScanTaskHandle("paused-fixture-scan", vol["volume_id"])
        self.assertTrue(handle.pause())
        result = []
        thread = threading.Thread(target=lambda: result.append(scan_volume_readonly(
            vol, self.db, handle=handle, max_files_limit=64)))
        thread.start()
        try:
            time.sleep(0.15)
            self.assertEqual(handle.status, "paused")
            self.assertEqual(handle.scanned_files, 0)
            self.assertTrue(handle.resume())
            thread.join(10)
            self.assertFalse(thread.is_alive())
            self.assertEqual(result[0]["status"], "partial")
            self.assertEqual(result[0]["total_files"], 64)
            self.assertGreater(handle.to_dict()["files_per_second"], 0)
        finally:
            handle.cancel()
            thread.join(10)
        self.assertEqual(len(list(sample.glob("*.txt"))), 512)

    def test_09_manual_aes_zip_retains_source_and_wrong_password_is_rejected(self) -> None:
        vol = self._get_vol("vvol-isolated-data-02")
        source = Path(vol["mount_point"]) / "manual-aes-fixture.txt"
        content = b"temporary fixture for AES backup"
        source.write_bytes(content)
        backup = create_verified_backup(
            db=self.db, source_volume=vol, all_volumes=self.engine.list_all_volumes(),
            file_entries=[{"abs_path": str(source), "rel_path": source.name}],
            target_dir=self.engine.get_backup_target_dir(), backup_kind="manual",
            archive_format="zip", password="fixture-password-123", retention_days=1,
        )
        record = self.db.get_backup(backup["backup_id"])
        self.assertTrue(verify_backup_archive(record, password="fixture-password-123")["ok"])
        self.assertFalse(verify_backup_archive(record, password="wrong-fixture-password")["ok"])
        self.assertEqual(source.read_bytes(), content)
        purge = purge_expired_cleanup_backups(self.db, now_override=time.time() + 86400 * 30)
        self.assertNotIn(backup["backup_id"], purge["purged"])
        self.assertTrue(Path(record["archive_path"]).exists())


if __name__ == "__main__":
    unittest.main(verbosity=2)
