"""隔离测试沙箱样本生成器（100% 虚构测试数据，严格位于 DiskTrace/isolated_sandbox 内，绝不触碰用户真实文件）：
一键构建用于 UI 演示与独立验收的 3 块隔离测试卷：
  1) V_SYS: (物理盘 0 · 隔离系统盘卷)：含 Windows Temp 过期缓存、浏览器纯静态缓存、受保护的浏览器 Cookie/Login Data/微信聊天附件/照片/私人文档/游戏存档、大体积测试包、同卷 NTFS 硬链接；
  2) V_DATA: (物理盘 1 · 隔离数据与备份第二物理盘卷)：含开发构建缓存、崩溃日志、与 V_SYS 跨盘精确重复的文件、归属不明大文件，以及推荐跨物理盘备份仓；
  3) V_USB: (USB 物理盘 2 · 隔离移动 U 盘卷)：默认只读未授权，支持一键演练「拔盘掉线」「盘符漂移 (U: -> W:)」「陌生新 U 盘复用旧盘符 U:」。"""

from __future__ import annotations

import os
import shutil
import subprocess
import time
from pathlib import Path
from typing import Any, Dict


def _write_dated_file(path: Path, content: bytes, age_days: float) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(content)
    ts = time.time() - age_days * 86400.0
    os.utime(path, (ts, ts))


def provision_isolated_sandbox(sandbox_root: Path, db: Any, reset: bool = False) -> Dict[str, Any]:
    sandbox_root = Path(sandbox_root).resolve()
    if reset and sandbox_root.exists():
        # 先安全移除可能创建的测试目录联接点 (Junction)，再清理隔离目录，防止跟随联接点
        junc = sandbox_root / "vol_sys" / "AppData" / "Local" / "Temp" / "junction_to_outside"
        if junc.exists() or os.path.lexists(junc):
            if os.name == "nt":
                subprocess.run(["cmd", "/c", "rmdir", str(junc)], capture_output=True)
            else:
                junc.unlink(missing_ok=True)
        shutil.rmtree(sandbox_root, ignore_errors=True)

    vol_sys_dir = sandbox_root / "vol_sys"
    vol_data_dir = sandbox_root / "vol_data"
    vol_usb_dir = sandbox_root / "vol_usb"
    outside_secret_dir = sandbox_root / "outside_protected_zone"
    backup_vault_dir = vol_data_dir / "DiskTrace_Backups"

    for d in (vol_sys_dir, vol_data_dir, vol_usb_dir, outside_secret_dir, backup_vault_dir):
        d.mkdir(parents=True, exist_ok=True)

    # 外部敏感锚点（用于验证联接点/符号链接绝不越界扫描或越界删除）
    outside_file = outside_secret_dir / "do_not_touch_outside.txt"
    _write_dated_file(outside_file, b"OUTSIDE_BOUNDARY_GUARD_PAYLOAD_" * 64, age_days=30)

    # ---------------- 1. V_SYS 隔离主测试卷文件样本 ----------------
    # (a) 可清理白名单：系统临时文件（12 天前，可清理）与刚创建的活跃临时文件（0.2 天，应保留）
    _write_dated_file(
        vol_sys_dir / "AppData" / "Local" / "Temp" / "installer_unpack_old.tmp",
        b"TEMP_CACHE_BLOCK_A_" * 16384,  # ~311 KB
        age_days=12,
    )
    _write_dated_file(
        vol_sys_dir / "AppData" / "Local" / "Temp" / "render_preview_stale.tmp",
        b"TEMP_RENDER_BLOCK_B_" * 20480,  # ~409 KB
        age_days=9,
    )
    _write_dated_file(
        vol_sys_dir / "AppData" / "Local" / "Temp" / "active_session_today.tmp",
        b"ACTIVE_TODAY_DO_NOT_CLEAN_" * 1024,
        age_days=0.1,
    )

    # (b) 可清理白名单：Edge 浏览器纯静态缓存 vs 严禁清理的受保护会话/密码/书签
    _write_dated_file(
        vol_sys_dir / "AppData" / "Local" / "Microsoft" / "Edge" / "Cache" / "Cache_Data" / "f_0001a9",
        b"EDGE_HTTP_STATIC_ASSET_" * 18000,
        age_days=10,
    )
    _write_dated_file(
        vol_sys_dir / "AppData" / "Local" / "Microsoft" / "Edge" / "Code Cache" / "js_bytecode_v8.bin",
        b"V8_COMPILED_SCRIPT_CACHE_" * 12000,
        age_days=8,
    )
    # 受保护红线：绝不可被规则误伤！
    _write_dated_file(
        vol_sys_dir / "AppData" / "Local" / "Microsoft" / "Edge" / "User Data" / "Default" / "Cookies",
        b"PROTECTED_BROWSER_SESSION_COOKIES_DO_NOT_DELETE",
        age_days=45,
    )
    _write_dated_file(
        vol_sys_dir / "AppData" / "Local" / "Microsoft" / "Edge" / "User Data" / "Default" / "Login Data",
        b"PROTECTED_SAVED_PASSWORDS_SQLITE_MOCK",
        age_days=60,
    )

    # (c) 受保护红线：私人文档、微信聊天附件、家庭照片、游戏存档、SSH 私钥
    _write_dated_file(
        vol_sys_dir / "Users" / "DemoUser" / "Documents" / "年度财务预算表_虚构样本.xlsx",
        b"PROTECTED_PRIVATE_DOCUMENT_" * 4096,
        age_days=120,
    )
    _write_dated_file(
        vol_sys_dir / "Users" / "DemoUser" / "WeChat Files" / "wxid_demo" / "FileStorage" / "客户合同扫描件_样本.pdf",
        b"PROTECTED_WECHAT_ATTACHMENT_" * 5000,
        age_days=90,
    )
    _write_dated_file(
        vol_sys_dir / "Users" / "DemoUser" / "Pictures" / "DCIM" / "家庭旅行合影_样本.raw",
        b"PROTECTED_FAMILY_PHOTO_RAW_" * 15000,
        age_days=365,
    )
    _write_dated_file(
        vol_sys_dir / "Users" / "DemoUser" / "Saved Games" / "BlackMyth" / "slot_01.sav",
        b"PROTECTED_GAME_SAVE_PROGRESS_" * 2048,
        age_days=40,
    )
    _write_dated_file(
        vol_sys_dir / "Users" / "DemoUser" / ".ssh" / "id_ed25519.key",
        b"MOCK_TEST_SSH_KEY_NOT_REAL_CREDENTIAL",
        age_days=200,
    )

    # (d) 跨盘重复文件样本 + 同大小但内容不同的干扰文件（验证绝不按同名或同大小盲删！）+ 同卷 NTFS 硬链接
    dup_payload = b"EXACT_DUPLICATE_MEDIA_ARCHIVE_PAYLOAD_2026_" * 16384  # ~704 KB
    diff_same_size_payload = b"DIFFERENT_CONTENT_SAME_LENGTH_PAYLOAD_2026_" * 16384  # 完全等长但内容不同！

    sys_dup_orig = vol_sys_dir / "Downloads" / "studio_driver_installer_dup.exe"
    _write_dated_file(sys_dup_orig, dup_payload, age_days=25)

    # 同名同大小但内容不同！查重必须将其区分开
    _write_dated_file(
        vol_sys_dir / "Workspace" / "studio_driver_installer_dup.exe",
        diff_same_size_payload,
        age_days=25,
    )

    # 同卷 NTFS 硬链接（共享同一 inode，不应算作双倍可释放空间）
    hardlink_peer = vol_sys_dir / "Downloads" / "studio_driver_hardlink_mirror.exe"
    if not hardlink_peer.exists():
        try:
            os.link(sys_dup_orig, hardlink_peer)
        except OSError:
            pass

    # 创建指向沙箱外部的目录联接点 (Windows Junction)，验证扫描与清理均严格跳过不越界
    junc_path = vol_sys_dir / "AppData" / "Local" / "Temp" / "junction_to_outside"
    if os.name == "nt" and not os.path.lexists(junc_path):
        subprocess.run(
            ["cmd", "/c", "mklink", "/J", str(junc_path), str(outside_secret_dir)],
            capture_output=True,
        )

    # ---------------- 2. V_DATA 第二物理盘测试卷文件样本 ----------------
    # 与 V_SYS 完全相同的跨盘重复文件副本
    _write_dated_file(
        vol_data_dir / "ArchiveDownloads" / "studio_driver_backup_copy.exe",
        dup_payload,
        age_days=20,
    )
    # 开发者缓存与历史崩溃转储日志（白名单可清理）
    _write_dated_file(
        vol_data_dir / "DevCache" / "pip" / "cache" / "wheel_torch_mock_cache.whl",
        b"PIP_HTTP_WHEEL_CACHE_DATA_" * 24000,
        age_days=30,
    )
    _write_dated_file(
        vol_data_dir / "AppDiagnostics" / "CrashDumps" / "app_crash_20261101.dmp",
        b"CRASH_MINIDUMP_DIAGNOSTIC_" * 18000,
        age_days=18,
    )
    # 归属不明的大文件（测试明确标出「归属不明」且默认排除自动清理，必须单独确认）
    _write_dated_file(
        vol_data_dir / "MysteryVendorApp" / "unidentified_dataset_blob.dat",
        b"UNKNOWN_VENDOR_LARGE_BLOB_" * 36000,  # ~936 KB
        age_days=180,
    )

    # ---------------- 3. V_USB 隔离移动 U 盘样本（默认只读，单独授权） ----------------
    _write_dated_file(
        vol_usb_dir / "Temp" / "usb_transfer_stale.tmp",
        b"USB_TEMP_TRANSFER_CHUNK_" * 8192,
        age_days=15,
    )
    _write_dated_file(
        vol_usb_dir / "DCIM" / "相机直出照片_受保护.arw",
        b"USB_CAMERA_RAW_PROTECTED_" * 10000,
        age_days=50,
    )

    # 注册三块虚拟测试卷到数据库（分属 3 块不同模拟物理磁盘）
    db.upsert_virtual_volume(
        {
            "volume_id": "vvol-isolated-sys-01",
            "mount_point": str(vol_sys_dir),
            "drive_letter": "S:",
            "label": "隔离测试系统卷 (沙箱)",
            "serial_hex": "A100B201",
            "volume_guid": "Volume{isolated-sys-0001-a100b201}",
            "physical_disk_id": "phys-sandbox-nvme0",
            "physical_disk_model": "DiskTrace Sandbox NVMe SSD #0",
            "is_removable": False,
            "quota_bytes": 120 * 1024 * 1024,
            "online": True,
        }
    )
    db.upsert_virtual_volume(
        {
            "volume_id": "vvol-isolated-data-02",
            "mount_point": str(vol_data_dir),
            "drive_letter": "T:",
            "label": "隔离测试数据与备份卷 (第二物理盘)",
            "serial_hex": "C300D402",
            "volume_guid": "Volume{isolated-data-0002-c300d402}",
            "physical_disk_id": "phys-sandbox-sata1",
            "physical_disk_model": "DiskTrace Sandbox SATA SSD #1",
            "is_removable": False,
            "quota_bytes": 200 * 1024 * 1024,
            "online": True,
        }
    )
    db.upsert_virtual_volume(
        {
            "volume_id": "vvol-isolated-usb-03",
            "mount_point": str(vol_usb_dir),
            "drive_letter": "U:",
            "label": "隔离测试随身 U 盘",
            "serial_hex": "E500F603",
            "volume_guid": "Volume{isolated-usb-0003-e500f603}",
            "physical_disk_id": "phys-sandbox-usb2",
            "physical_disk_model": "DiskTrace Sandbox USB Flash #2",
            "is_removable": True,
            "quota_bytes": 64 * 1024 * 1024,
            "online": True,
        }
    )

    db.set_setting("backup_target_dir", str(backup_vault_dir))
    return {
        "sandbox_root": str(sandbox_root),
        "vol_sys_dir": str(vol_sys_dir),
        "vol_data_dir": str(vol_data_dir),
        "vol_usb_dir": str(vol_usb_dir),
        "backup_vault_dir": str(backup_vault_dir),
        "outside_file": str(outside_file),
    }
