"""系统环境检测、防越界重解析点检测、空闲/电池/游戏暂停条件检测、物理盘与卷身份识别"""

from __future__ import annotations

import ctypes
import hashlib
import json
import os
import stat
import subprocess
import threading
import time
from functools import lru_cache
from ctypes import wintypes
from dataclasses import dataclass, asdict
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

DRIVE_TYPES = {
    0: ("unknown", "未知设备"),
    1: ("no_root", "未挂载根目录"),
    2: ("removable", "移动存储 (U盘 / SD卡)"),
    3: ("fixed", "本地固定磁盘"),
    4: ("network", "网络盘 / NAS (后续支持)"),
    5: ("cdrom", "光驱 / 镜像卷"),
    6: ("ramdisk", "内存虚拟盘"),
}

COMMON_GAME_PROCESSES = {
    "cs2.exe",
    "valorant.exe",
    "valorant-win64-shipping.exe",
    "dota2.exe",
    "league of legends.exe",
    "genshinimpact.exe",
    "yuanshen.exe",
    "starrail.exe",
    "eldenring.exe",
    "cyberpunk2077.exe",
    "blackmythwukong.exe",
    "b1-win64-shipping.exe",
    "overwatch.exe",
    "apex_legends.exe",
    "r5apex.exe",
    "pubg.exe",
    "tslgame.exe",
    "minecraft.exe",
    "javaw.exe",
}


@dataclass
class VolumeIdentity:
    volume_id: str  # 唯一稳定卷身份（VolumeGUID + SerialHex，或隔离虚拟卷标识）
    mount_point: str  # 例如 "C:\\" 或隔离测试卷目录路径
    drive_letter: str  # 例如 "C:" 或 "V_TEST_A:"
    label: str
    fs_type: str
    serial_hex: str
    volume_guid: str
    drive_type: str  # fixed | removable | usb_hdd | custom_dir | virtual_volume | network
    drive_type_label: str
    is_removable: bool
    is_supported: bool
    physical_disk_id: str  # 例如 "disk-0"
    physical_disk_model: str
    physical_bus_type: str
    physical_media_type: str
    total_bytes: int
    free_bytes: int
    used_bytes: int
    is_virtual_test: bool = False
    drift_notice: Optional[str] = None
    identity_verified: bool = False

    def to_dict(self) -> Dict[str, Any]:
        return asdict(self)


def is_reparse_or_symlink(path: Path | str) -> bool:
    """检测符号链接、目录联接点 (Junction) 或任意 Windows Reparse Point，防止越界遍历与误删"""
    p = str(path)
    try:
        st = os.lstat(p)
        if stat.S_ISLNK(st.st_mode):
            return True
        file_attrs = getattr(st, "st_file_attributes", 0)
        # FILE_ATTRIBUTE_REPARSE_POINT = 0x400
        if file_attrs & 0x400:
            return True
    except OSError:
        return True
    return False


def is_file_locked(path: Path | str) -> bool:
    """检测文件是否被其他进程独占锁定（不强关进程，若占用则跳过）"""
    p = str(path)
    if os.name != "nt":
        return False
    if not os.path.exists(p) or os.path.isdir(p):
        return False
    GENERIC_READ = 0x80000000
    GENERIC_WRITE = 0x40000000
    OPEN_EXISTING = 3
    # 尝试以无共享方式打开（0 share mode），若其他程序已打开该文件则会返回句柄无效
    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel32.CreateFileW.restype = ctypes.c_void_p
    kernel32.CreateFileW.argtypes = [
        wintypes.LPCWSTR,
        wintypes.DWORD,
        wintypes.DWORD,
        ctypes.c_void_p,
        wintypes.DWORD,
        wintypes.DWORD,
        ctypes.c_void_p,
    ]
    kernel32.CloseHandle.argtypes = [ctypes.c_void_p]
    h = kernel32.CreateFileW(p, GENERIC_READ, 0, None, OPEN_EXISTING, 0x00200000, None)
    if h is None or h == ctypes.c_void_p(-1).value or h == 0xFFFFFFFFFFFFFFFF:
        err = ctypes.get_last_error()
        # ERROR_SHARING_VIOLATION = 32, ERROR_LOCK_VIOLATION = 33
        return True
    kernel32.CloseHandle(h)
    return False


def get_file_hardlink_info(path: Path | str, st: Optional[os.stat_result] = None) -> Tuple[int, int]:
    """返回 (st_ino, st_nlink)，用于识别同一卷上的 NTFS 硬链接，避免把硬链接误判为可双倍释放空间的重复文件"""
    try:
        # CPython's Windows DirEntry.stat() always reports zero inode/device/
        # link-count fields. A real no-follow stat is needed before deciding
        # that a regular file has exactly one link (Python 3.12 os documentation).
        s = st if st is not None else os.lstat(path)
        if os.name == "nt" and st is not None and (
            not getattr(s, "st_ino", 0) or not getattr(s, "st_nlink", 0)
        ):
            s = os.stat(path, follow_symlinks=False)
        ino, links = int(getattr(s, "st_ino", 0)), int(getattr(s, "st_nlink", 0))
        if ino <= 0 or links < 1:
            return 0, 0
        if os.name == "nt":
            # Preserve the entire unsigned NTFS file index in SQLite's signed
            # 64-bit INTEGER. Do not truncate 128-bit filesystem IDs: treating
            # such an identity as unknown is conservative and avoids aliases.
            if ino >= 1 << 64:
                return 0, 0
            if ino >= 1 << 63:
                ino -= 1 << 64
        return ino, links
    except OSError:
        # A failed identity lookup is not evidence of a single link.
        return 0, 0


def _query_windows_physical_disks() -> Tuple[Dict[str, Dict[str, Any]], Dict[str, Dict[str, Any]]]:
    """查询 Windows 分区 -> 物理磁盘映射，以区分物理硬盘与同盘多卷，并识别 USB 移动硬盘"""
    letter_to_part: Dict[str, Dict[str, Any]] = {}
    disk_map: Dict[str, Dict[str, Any]] = {}
    if os.name != "nt":
        return letter_to_part, disk_map
    ps_cmd = (
        "[Console]::OutputEncoding = [System.Text.Encoding]::UTF8; "
        "$p = Get-Partition -ErrorAction SilentlyContinue | "
        "Select-Object DiskNumber, PartitionNumber, DriveLetter, Guid, Size; "
        "$d = Get-Disk -ErrorAction SilentlyContinue | "
        "Select-Object Number, FriendlyName, MediaType, BusType, Size, SerialNumber; "
        "@{partitions=$p; disks=$d} | ConvertTo-Json -Compress -Depth 4"
    )
    try:
        proc = subprocess.run(
            [str(Path(os.environ["SystemRoot"]) / "System32/WindowsPowerShell/v1.0/powershell.exe"),
             "-NoLogo", "-NoProfile", "-NonInteractive", "-Command", ps_cmd],
            creationflags=subprocess.CREATE_NO_WINDOW,
            capture_output=True,
            text=True,
            timeout=6,
            encoding="utf-8",
            errors="replace",
        )
        if proc.returncode == 0 and proc.stdout.strip():
            data = json.loads(proc.stdout.strip())
            disks = data.get("disks") or []
            if isinstance(disks, dict):
                disks = [disks]
            for d in disks:
                did = str(d.get("Number", ""))
                disk_map[did] = d
            parts = data.get("partitions") or []
            if isinstance(parts, dict):
                parts = [parts]
            for p in parts:
                dl = p.get("DriveLetter")
                if dl:
                    letter_to_part[str(dl).upper()] = p
    except Exception:
        pass
    return letter_to_part, disk_map


def _get_win32_volume_info(root: str) -> Tuple[str, str, str, str, int]:
    """返回 (volume_guid, label, fs_type, serial_hex, drive_type_code)"""
    if os.name != "nt":
        return "", "LocalVolume", "NTFS", "00000000", 3
    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel32.GetVolumeNameForVolumeMountPointW.argtypes=[wintypes.LPCWSTR,wintypes.LPWSTR,wintypes.DWORD]
    kernel32.GetVolumeNameForVolumeMountPointW.restype=wintypes.BOOL
    kernel32.GetVolumeInformationW.argtypes=[wintypes.LPCWSTR,wintypes.LPWSTR,wintypes.DWORD,
        ctypes.POINTER(wintypes.DWORD),ctypes.POINTER(wintypes.DWORD),ctypes.POINTER(wintypes.DWORD),
        wintypes.LPWSTR,wintypes.DWORD]
    kernel32.GetVolumeInformationW.restype=wintypes.BOOL
    kernel32.GetDriveTypeW.argtypes=[wintypes.LPCWSTR]
    kernel32.GetDriveTypeW.restype=wintypes.UINT
    guid_buf = ctypes.create_unicode_buffer(260)
    ok_guid = kernel32.GetVolumeNameForVolumeMountPointW(root, guid_buf, 260)
    vol_guid = guid_buf.value.strip() if ok_guid else ""

    vname = ctypes.create_unicode_buffer(260)
    fsname = ctypes.create_unicode_buffer(64)
    serial = wintypes.DWORD(0)
    maxlen = wintypes.DWORD(0)
    flags = wintypes.DWORD(0)
    ok_info = kernel32.GetVolumeInformationW(
        root,
        vname,
        260,
        ctypes.byref(serial),
        ctypes.byref(maxlen),
        ctypes.byref(flags),
        fsname,
        64,
    )
    dtype = int(kernel32.GetDriveTypeW(root))
    serial_hex = f"{serial.value:08X}" if ok_info else ""
    return vol_guid, vname.value.strip(), fsname.value.strip() or "UNKNOWN", serial_hex, dtype


def live_volume_guid_serial(path: Path) -> Tuple[str, str]:
    """Resolve a local path to the current volume mount root, then query identity."""
    if os.name != "nt":
        return "", ""
    k = ctypes.WinDLL("kernel32", use_last_error=True)
    buf = ctypes.create_unicode_buffer(32768)
    k.GetVolumePathNameW.argtypes = [wintypes.LPCWSTR, wintypes.LPWSTR, wintypes.DWORD]
    k.GetVolumePathNameW.restype = wintypes.BOOL
    if not k.GetVolumePathNameW(str(path), buf, len(buf)):
        return "", ""
    guid, _, _, serial, dtype = _get_win32_volume_info(buf.value)
    return (guid, serial) if dtype in (2, 3) else ("", "")


_disk_map_lock = threading.Lock()


@lru_cache(maxsize=1)
def _disk_map_for_topology(identities: tuple, interval: int):
    # Only cache the slow PowerShell partition/model lookup. Live mount
    # identity, free space, authorization and write checks are never cached.
    return _query_windows_physical_disks()


def discover_system_volumes(
    virtual_volumes: Optional[List[Dict[str, Any]]] = None,
    custom_dirs: Optional[List[Dict[str, Any]]] = None,
    include_real: bool = True,
) -> List[VolumeIdentity]:
    """枚举全部本机卷（只读枚举）+ 注册的隔离测试卷 + 指定自选目录"""
    results: List[VolumeIdentity] = []
    letter_to_part, disk_map = {}, {}

    if include_real and os.name == "nt":
        bitmask = ctypes.windll.kernel32.GetLogicalDrives()
        mounted = {chr(65 + i): _get_win32_volume_info(chr(65 + i) + ":\\")
                   for i in range(26) if bitmask & (1 << i)}
        identities = tuple((letter, info[0], info[3], info[4]) for letter, info in mounted.items())
        with _disk_map_lock:
            letter_to_part, disk_map = _disk_map_for_topology(identities, int(time.monotonic() // 30))
        for letter, info in mounted.items():
            root = f"{letter}:\\"
            vol_guid, label, fs_type, serial_hex, dtype_code = info
            dtype_key, dtype_label = DRIVE_TYPES.get(dtype_code, ("unknown", "未知设备"))

            part = letter_to_part.get(letter, {})
            disk_num = str(part.get("DiskNumber", f"unknown-{letter}"))
            disk_info = disk_map.get(disk_num, {})
            bus_type = str(disk_info.get("BusType") or "Unknown")
            media_type = str(disk_info.get("MediaType") or "Unknown")
            model = str(disk_info.get("FriendlyName") or "Windows 本地物理磁盘")

            # USB 连接的外置移动硬盘在 Win32 DriveType 中常为 3 (Fixed)，通过 BusType == USB 精准识别为移动硬盘
            is_usb_hdd = dtype_code == 3 and bus_type.upper() in ("USB", "SD", "MMC")
            if is_usb_hdd:
                dtype_key = "usb_hdd"
                dtype_label = "USB 移动硬盘 / 外置存储"

            is_removable = dtype_code == 2 or is_usb_hdd
            is_supported = dtype_code in (2, 3)

            total_b, free_b, used_b = 0, 0, 0
            try:
                usage = os.statvfs(root) if hasattr(os, "statvfs") else None
                if usage:
                    total_b = usage.f_frsize * usage.f_blocks
                    free_b = usage.f_frsize * usage.f_bavail
                    used_b = max(0, total_b - free_b)
                else:
                    import shutil

                    du = shutil.disk_usage(root)
                    total_b, used_b, free_b = du.total, du.used, du.free
            except OSError:
                is_supported = False

            clean_guid = vol_guid.strip("\\?").replace("Volume", "").strip("{}\\")
            verified = bool(vol_guid and serial_hex and serial_hex != "00000000")
            stable_id = (f"vol-{clean_guid}-{serial_hex}" if verified else f"vol-unverified-{letter}").lower()

            results.append(
                VolumeIdentity(
                    volume_id=stable_id,
                    mount_point=root,
                    drive_letter=f"{letter}:",
                    label=label or (f"本地磁盘 ({letter}:)" if not is_removable else f"移动存储 ({letter}:)"),
                    fs_type=fs_type,
                    serial_hex=serial_hex,
                    volume_guid=vol_guid,
                    drive_type=dtype_key,
                    drive_type_label=dtype_label,
                    is_removable=is_removable,
                    is_supported=is_supported,
                    physical_disk_id=f"phys-disk-{disk_num}",
                    physical_disk_model=model,
                    physical_bus_type=bus_type,
                    physical_media_type=media_type,
                    total_bytes=total_b,
                    free_bytes=free_b,
                    used_bytes=used_b,
                    is_virtual_test=False,
                    identity_verified=verified,
                )
            )

    # 附加隔离测试虚拟卷（支持模拟移动硬盘、拔盘、盘符漂移、低空间等完整验收场景，不触碰真实盘清理）
    for vv in virtual_volumes or []:
        vpath = Path(vv["mount_point"])
        online = bool(vv.get("online", True)) and vpath.is_dir() and not is_reparse_or_symlink(vpath)
        used_b = 0
        if online:
            for dirpath, dirnames, filenames in os.walk(vpath, followlinks=False):
                dirnames[:] = [d for d in dirnames if not is_reparse_or_symlink(Path(dirpath) / d)]
                for fn in filenames:
                    fp = Path(dirpath) / fn
                    if not is_reparse_or_symlink(fp):
                        try:
                            used_b += fp.lstat().st_size
                        except OSError:
                            pass
        quota_total = int(vv.get("quota_bytes") or 500 * 1024 * 1024)
        sim_free_override = vv.get("free_bytes_override")
        free_b = int(sim_free_override) if sim_free_override is not None else max(0, quota_total - used_b)
        is_rem = bool(vv.get("is_removable", False))
        results.append(
            VolumeIdentity(
                volume_id=str(vv["volume_id"]),
                mount_point=str(vpath),
                drive_letter=str(vv.get("drive_letter", "V:")),
                label=str(vv.get("label", "隔离测试卷")),
                fs_type=str(vv.get("fs_type", "NTFS-Isolated")),
                serial_hex=str(vv.get("serial_hex", "TEST0001")),
                volume_guid=str(vv.get("volume_guid", f"Volume{{{vv['volume_id']}}}")),
                drive_type="removable" if is_rem else "virtual_volume",
                drive_type_label=("隔离测试移动盘 (U盘/移动硬盘)" if is_rem else "隔离测试固定卷")
                + ("" if online else " [已掉线/拔出]"),
                is_removable=is_rem,
                is_supported=online,
                physical_disk_id=str(vv.get("physical_disk_id", "phys-virtual-0")),
                physical_disk_model=str(vv.get("physical_disk_model", "DiskTrace Isolated Virtual SSD")),
                physical_bus_type="USB" if is_rem else "NVMe-Virtual",
                physical_media_type="SSD",
                total_bytes=quota_total,
                free_bytes=free_b if online else 0,
                used_bytes=used_b,
                is_virtual_test=True,
                identity_verified=True,
            )
        )

    # 附加用户指定的自选目录
    for cd in custom_dirs or []:
        cpath = Path(cd["path"])
        virtual = bool(cd.get("is_virtual_test", False))
        try:
            from .safety import directory_identity, safe_path
            safe_path(cpath)
            exists = cpath.is_dir()
            dir_identity = directory_identity(cpath)
        except (OSError, RuntimeError):
            exists, dir_identity = False, ""
        if not include_real and not virtual:
            continue
        guid, serial = live_volume_guid_serial(cpath) if exists and not virtual else ("", "")
        verified = virtual or bool(guid and serial and serial != "00000000" and dir_identity)
        # Replaced/recreated folders and remounted foreign volumes must not
        # inherit the old folder's ID or write permission.
        stable_dir_id = str(cd["dir_id"]) if virtual else (
            str(cd["dir_id"]) + "-" + hashlib.sha256(
                (guid.casefold()+"|"+serial+"|"+dir_identity).encode("utf-8")
            ).hexdigest()[:16]
        )
        total_b, free_b, used_b = 0, 0, 0
        phys_id = "phys-unknown-custom"
        if exists:
            try:
                import shutil

                du = shutil.disk_usage(cpath)
                total_b, used_b, free_b = du.total, du.used, du.free
                drive_prefix = cpath.drive.rstrip(":").upper()
                if drive_prefix in letter_to_part:
                    phys_id = f"phys-disk-{letter_to_part[drive_prefix].get('DiskNumber', '0')}"
            except OSError:
                pass
        results.append(
            VolumeIdentity(
                volume_id=stable_dir_id,
                mount_point=str(cpath),
                drive_letter=str(cd.get("alias") or cpath.name or "自选目录"),
                label=str(cd.get("label") or f"指定目录 · {cpath.name}"),
                fs_type="DIR-SCOPE",
                serial_hex=serial or ("CUSTOMDIR" if virtual else ""),
                volume_guid=guid or (str(cd["dir_id"]) if virtual else ""),
                drive_type="custom_dir",
                drive_type_label="指定目录分析范围",
                is_removable=False,
                is_supported=exists,
                physical_disk_id=phys_id,
                physical_disk_model="所属磁盘目录映射",
                physical_bus_type="Directory",
                physical_media_type="Folder",
                total_bytes=total_b,
                free_bytes=free_b,
                used_bytes=used_b,
                is_virtual_test=virtual,
                identity_verified=verified,
            )
        )

    return results


def get_system_runtime_conditions(overrides: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
    """检测当前系统的电源/电池状态、用户鼠标键盘空闲秒数、以及是否有游戏进程正在运行。
    支持在隔离测试中传入 overrides 模拟电池供电、非闲置或游戏运行场景。"""
    state = {
        "on_battery": False,
        "battery_percent": 100,
        "idle_seconds": 600,
        "game_running": False,
        "active_games": [],
    }
    if os.name == "nt":
        # 1. 电源状态 GetSystemPowerStatus
        class SYSTEM_POWER_STATUS(ctypes.Structure):
            _fields_ = [
                ("ACLineStatus", ctypes.c_byte),
                ("BatteryFlag", ctypes.c_byte),
                ("BatteryLifePercent", ctypes.c_byte),
                ("SystemStatusFlag", ctypes.c_byte),
                ("BatteryLifeTime", wintypes.DWORD),
                ("BatteryFullLifeTime", wintypes.DWORD),
            ]

        sps = SYSTEM_POWER_STATUS()
        if ctypes.windll.kernel32.GetSystemPowerStatus(ctypes.byref(sps)):
            # ACLineStatus == 0 表示正在使用电池供电
            state["on_battery"] = sps.ACLineStatus == 0
            if 0 <= sps.BatteryLifePercent <= 100:
                state["battery_percent"] = int(sps.BatteryLifePercent)

        # 2. 闲置时间 GetLastInputInfo
        class LASTINPUTINFO(ctypes.Structure):
            _fields_ = [("cbSize", wintypes.UINT), ("dwTime", wintypes.DWORD)]

        lii = LASTINPUTINFO()
        lii.cbSize = ctypes.sizeof(LASTINPUTINFO)
        if ctypes.windll.user32.GetLastInputInfo(ctypes.byref(lii)):
            tick_now = ctypes.windll.kernel32.GetTickCount()
            elapsed_ms = (tick_now - lii.dwTime) & 0xFFFFFFFF
            state["idle_seconds"] = int(elapsed_ms // 1000)

        # 3. 轻量检查进程列表是否含常见全屏游戏
        try:
            proc = subprocess.run(
                [str(Path(os.environ["SystemRoot"]) / "System32/tasklist.exe"), "/NH", "/FO", "CSV"],
                creationflags=subprocess.CREATE_NO_WINDOW,
                capture_output=True,
                text=True,
                timeout=3,
                encoding="utf-8",
                errors="ignore",
            )
            if proc.returncode == 0:
                found_games = set()
                for line in proc.stdout.splitlines():
                    if not line:
                        continue
                    first_col = line.split(",", 1)[0].strip('"').lower()
                    if first_col in COMMON_GAME_PROCESSES:
                        found_games.add(first_col)
                if found_games:
                    state["game_running"] = True
                    state["active_games"] = sorted(found_games)
        except Exception:
            pass

    if overrides:
        state.update(overrides)
    return state


def find_7zip_binary(bundled_dir: Optional[Path] = None) -> Optional[str]:
    """优先查找随包携带的 7z.exe，其次查找系统安装的 7-Zip"""
    candidates: List[Path] = []
    if bundled_dir:
        candidates.append(bundled_dir / "7z.exe")
        candidates.append(bundled_dir / "vendor" / "7zip" / "7z.exe")
    candidates.extend(
        [
            Path(r"C:\Program Files\7-Zip\7z.exe"),
            Path(r"C:\Program Files (x86)\7-Zip\7z.exe"),
        ]
    )
    for c in candidates:
        if c.exists():
            return str(c)
    import shutil

    which_7z = shutil.which("7z") or shutil.which("7za")
    return which_7z
