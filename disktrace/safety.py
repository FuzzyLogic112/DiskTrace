"""Fail-closed filesystem and preview primitives.

No third-party code or dependencies. Windows mutations pin the path's parent
directories via Win32 handles without FILE_SHARE_DELETE. Cleanup also pins the
source file with DELETE access, checks its identity and content via that handle,
and marks that same handle for deletion. The isolated test mode uses temporary
fixture directories and does not claim this Windows protection.
"""
from __future__ import annotations

import contextlib
import ctypes
import hashlib
import os
import re
import stat
from pathlib import Path, PureWindowsPath
from typing import Any, Callable


class SafetyAbortError(RuntimeError):
    def __init__(self, code: str, message: str, details: dict[str, Any] | None = None):
        super().__init__(message)
        self.code, self.message, self.details = code, message, details or {}


_RESERVED = re.compile(r"^(CON|PRN|AUX|NUL|COM[1-9¹²³]|LPT[1-9¹²³])(?:\..*)?$", re.I)


def safe_rel_parts(value: str) -> tuple[str, ...]:
    # Validate using Windows rules on every platform. A portable archive must
    # not change names, collapse aliases or address NTFS alternate data streams.
    raw = str(value).replace("\\", "/")
    parts = tuple(raw.split("/"))
    if not raw or any(
        not p or p in (".", "..") or p[-1] in ". "
        or _RESERVED.match(p) or any(c in p for c in ':<>"|?*\x00')
        or any(ord(c) < 32 for c in p)
        for p in parts
    ):
        raise SafetyAbortError("UNSAFE_PATH", "路径包含无效组件、保留名或越界标记。")
    return parts


def safe_path(path: Path | str, root: Path | str | None = None, *, missing_ok: bool = False) -> Path:
    """Check raw lexical paths and every existing ancestor, never resolve links."""
    raw = str(path)
    if raw.startswith(("\\\\", "//")):
        raise SafetyAbortError("UNSAFE_PATH", "不允许网络路径、设备路径或扩展设备命名空间。")
    candidate = Path(raw)
    if not candidate.is_absolute():
        raise SafetyAbortError("UNSAFE_PATH", "必须使用完整绝对路径。")
    if os.name != "nt" and any("\\" in part for part in candidate.parts[1:]):
        raise SafetyAbortError("UNSAFE_PATH","文件名包含不可移植的反斜杠。")
    if len(candidate.parts)>1:
        safe_rel_parts("/".join(candidate.parts[1:]))
    if root is not None:
        boundary = safe_path(root)
        if candidate != boundary and not candidate.is_relative_to(boundary):
            raise SafetyAbortError("PATH_OUT_OF_BOUNDS", f"路径不在授权范围内：{candidate}")
    current = Path(candidate.anchor)
    for part in ("", *candidate.parts[1:]):
        if part:
            current = current / part
        try:
            st = current.lstat()
        except FileNotFoundError:
            if missing_ok:
                continue
            raise SafetyAbortError("SOURCE_CHANGED", f"路径不存在：{current}")
        except OSError as exc:
            raise SafetyAbortError("PATH_UNVERIFIED", f"无法核验路径：{current}") from exc
        if stat.S_ISLNK(st.st_mode) or getattr(st, "st_file_attributes", 0) & 0x400:
            raise SafetyAbortError("REPARSE_DETECTED", f"遇到符号链接或重解析点：{current}")
        if current != candidate and not stat.S_ISDIR(st.st_mode):
            raise SafetyAbortError("PATH_UNVERIFIED", f"父路径不是目录：{current}")
    return candidate


def file_state(path: Path | str, root: Path | str | None = None, *, destructive: bool = False,
               with_hash: bool = True) -> dict[str, Any]:
    p = safe_path(path, root)
    st = p.lstat()
    if not stat.S_ISREG(st.st_mode):
        raise SafetyAbortError("UNSAFE_SOURCE", f"只允许普通文件：{p}")
    if destructive and (st.st_nlink != 1 or not st.st_ino):
        raise SafetyAbortError("HARDLINK_PROTECTED", f"硬链接或无稳定文件标识，保留原文件：{p}")
    stamp = {"size_bytes": int(st.st_size), "mtime_ns": int(st.st_mtime_ns),
             "device": int(st.st_dev), "file_id": int(st.st_ino), "nlink": int(st.st_nlink),
             "ctime_ns": int(st.st_ctime_ns)}
    if with_hash:
        h = hashlib.sha256()
        with p.open("rb") as fp:
            for chunk in iter(lambda: fp.read(512 * 1024), b""):
                h.update(chunk)
        again = safe_path(p, root).lstat()
        if (st.st_dev, st.st_ino, st.st_size, st.st_mtime_ns, st.st_ctime_ns, st.st_nlink) != (
            again.st_dev, again.st_ino, again.st_size, again.st_mtime_ns, again.st_ctime_ns, again.st_nlink
        ):
            raise SafetyAbortError("SOURCE_CHANGED", f"读取期间文件状态已改变：{p}")
        stamp["sha256"] = h.hexdigest()
    return stamp


def check_stamp(current: dict[str, Any], expected: dict[str, Any]) -> None:
    if any(current.get(k) != expected[k] for k in
           ("device", "file_id", "nlink", "size_bytes", "mtime_ns", "ctime_ns", "sha256") if k in expected):
        raise SafetyAbortError("SOURCE_CHANGED", "文件标识、元数据或内容在预览/备份后发生变化。")


def directory_identity(path: Path | str) -> str:
    p = safe_path(path)
    st = p.lstat()
    if not stat.S_ISDIR(st.st_mode) or not st.st_ino:
        raise SafetyAbortError("IDENTITY_UNVERIFIED", f"目录没有稳定标识：{p}")
    return f"{int(st.st_dev)}:{int(st.st_ino)}"


def fingerprint_volume(volume: dict[str, Any]) -> str:
    from .sysinfo import live_volume_guid_serial
    root = safe_path(volume["mount_point"])
    identity = directory_identity(root)
    guid = str(volume.get("volume_guid") or "").casefold()
    serial = str(volume.get("serial_hex") or "").casefold()
    if not volume.get("is_virtual_test") and os.name == "nt":
        actual_guid, actual_serial = live_volume_guid_serial(root)
        if not actual_guid or not actual_serial:
            raise SafetyAbortError("IDENTITY_UNVERIFIED", "无法实时取得卷 GUID 和序列号。")
        if (actual_guid.casefold(), actual_serial.casefold()) != (guid, serial):
            raise SafetyAbortError("IDENTITY_CHANGED", "当前卷标识与已登记设备不一致。")
    return f"{volume['volume_id']}|{guid}|{serial}|{identity}"


def require_real_windows(volume: dict[str, Any]) -> None:
    if not volume.get("is_virtual_test") and (os.name != "nt" or not volume.get("identity_verified", False)):
        raise SafetyAbortError("REAL_WRITE_UNSUPPORTED", "正式写操作需要可实时验证的 Windows 卷身份。")


def _kernel():
    from ctypes import wintypes as w
    k = ctypes.WinDLL("kernel32", use_last_error=True)
    k.CreateFileW.argtypes = [w.LPCWSTR, w.DWORD, w.DWORD, ctypes.c_void_p, w.DWORD, w.DWORD, ctypes.c_void_p]
    k.CreateFileW.restype = ctypes.c_void_p
    k.CloseHandle.argtypes = [ctypes.c_void_p]
    k.CloseHandle.restype = w.BOOL
    return k


def _open_windows(path: Path, *, directory: bool) -> tuple[Any, int]:
    k = _kernel()
    # FILE_FLAG_BACKUP_SEMANTICS permits directory handles. OPEN_REPARSE_POINT
    # makes the final component itself visible instead of following an alias.
    access, share = (0x80, 3) if directory else (0x80000000 | 0x00010000, 0)
    h = k.CreateFileW(str(path), access, share, None, 3, 0x02000000 | 0x00200000, None)
    if h is None or h == ctypes.c_void_p(-1).value:
        raise SafetyAbortError("FILE_LOCKED" if not directory else "PATH_UNVERIFIED",
                               f"无法独占核验文件或固定父目录：{path} (Windows {ctypes.get_last_error()})")
    return k, h


def _handle_info(k: Any, handle: int) -> tuple[int, int, int, int]:
    from ctypes import wintypes as w
    class Info(ctypes.Structure):
        _fields_ = [
            ("attributes", w.DWORD), ("created", w.FILETIME), ("access", w.FILETIME),
            ("write", w.FILETIME), ("serial", w.DWORD), ("size_hi", w.DWORD),
            ("size_lo", w.DWORD), ("nlink", w.DWORD), ("file_hi", w.DWORD), ("file_lo", w.DWORD)
        ]
    info = Info()
    k.GetFileInformationByHandle.argtypes = [ctypes.c_void_p, ctypes.POINTER(Info)]
    k.GetFileInformationByHandle.restype = w.BOOL
    if not k.GetFileInformationByHandle(handle, ctypes.byref(info)):
        raise SafetyAbortError("IDENTITY_UNVERIFIED", "Win32 句柄文件标识不可读取。")
    if info.attributes & 0x400:
        raise SafetyAbortError("REPARSE_DETECTED", "Win32 句柄指向重解析点。")
    return ((int(info.file_hi) << 32) | int(info.file_lo), int(info.nlink),
            (int(info.size_hi) << 32) | int(info.size_lo),
            (((int(info.write.dwHighDateTime)<<32)|int(info.write.dwLowDateTime))-116444736000000000)*100)


@contextlib.contextmanager
def pin_directory(path: Path | str, *, real: bool) -> Any:
    """Hold every directory from the drive root to the selected directory."""
    p = safe_path(path)
    if not p.is_dir():
        raise SafetyAbortError("PATH_UNVERIFIED", "操作范围不是目录。")
    if not real:
        yield p
        return
    if os.name != "nt":
        raise SafetyAbortError("REAL_WRITE_UNSUPPORTED", "仅支持 Windows 正式写操作。")
    with contextlib.ExitStack() as stack:
        current = Path(p.anchor)
        for part in ("", *p.parts[1:]):
            if part:
                current /= part
            before = directory_identity(current)
            k, handle = _open_windows(current, directory=True)
            stack.callback(k.CloseHandle, handle)
            file_id, _, _, _ = _handle_info(k, handle)
            if not file_id or int(before.split(":")[1]) != file_id or directory_identity(current) != before:
                raise SafetyAbortError("IDENTITY_CHANGED", f"父目录在固定期间改变：{current}")
        yield p


def safe_delete_batch(items: list[dict[str, Any]], root: Path, *, real: bool,
                      pre_commit: Callable[[], None] | None = None) -> tuple[list[str], list[dict[str, str]]]:
    """Validate every item before deletion; Windows commits using pinned handles."""
    deleted: list[str] = []
    failed: list[dict[str, str]] = []
    if not real:
        for m in items:
            check_stamp(file_state(m["orig_abs_path"], root, destructive=True), m)
        if pre_commit:
            pre_commit()
        for m in items:
            p = safe_path(m["orig_abs_path"], root)
            check_stamp(file_state(p, root, destructive=True), m)
            try:
                p.unlink()
                deleted.append(str(p))
            except OSError as exc:
                failed.append({"path": str(p), "reason": str(exc)})
        return deleted, failed
    if os.name != "nt":
        raise SafetyAbortError("REAL_WRITE_UNSUPPORTED", "仅支持 Windows 正式写操作。")
    from ctypes import wintypes as w
    with contextlib.ExitStack() as stack:
        pinned = []
        for m in items:
            p = safe_path(m["orig_abs_path"], root)
            stack.enter_context(pin_directory(p.parent, real=True))
            # The path is pinned; hold a single no-share file handle for content
            # validation and deletion. A sharing conflict aborts before commit.
            k, handle = _open_windows(p, directory=False)
            stack.callback(k.CloseHandle, handle)
            fid, links, size, mtime_ns = _handle_info(k, handle)
            if fid != m["file_id"] or links != 1 or size != m["size_bytes"] or mtime_ns != m["mtime_ns"]:
                raise SafetyAbortError("SOURCE_CHANGED", f"文件句柄身份或大小不一致：{p}")
            k.ReadFile.argtypes = [ctypes.c_void_p, ctypes.c_void_p, w.DWORD, ctypes.POINTER(w.DWORD), ctypes.c_void_p]
            k.ReadFile.restype = w.BOOL
            buf = ctypes.create_string_buffer(512 * 1024)
            read = w.DWORD()
            h = hashlib.sha256()
            while True:
                if not k.ReadFile(handle, buf, len(buf), ctypes.byref(read), None):
                    raise SafetyAbortError("SOURCE_CHANGED", "Win32 文件读取失败，保留源文件。")
                if not read.value:
                    break
                h.update(buf.raw[:read.value])
            if h.hexdigest() != m["sha256"]:
                raise SafetyAbortError("SOURCE_CHANGED", f"文件内容在备份后改变：{p}")
            pinned.append((p, k, handle))
        if pre_commit:
            pre_commit()
        # No names are re-resolved for deletion, and all source handles remain
        # open until every candidate has completed preflight.
        for p, k, handle in pinned:
            k.SetFileInformationByHandle.argtypes = [ctypes.c_void_p, ctypes.c_int, ctypes.c_void_p, w.DWORD]
            k.SetFileInformationByHandle.restype = w.BOOL
            disposition = ctypes.c_ubyte(1)
            if k.SetFileInformationByHandle(handle, 4, ctypes.byref(disposition), ctypes.sizeof(disposition)):
                deleted.append(str(p))
            else:
                failed.append({"path": str(p), "reason": f"Windows 拒绝删除 ({ctypes.get_last_error()})"})
                break
    return deleted, failed


def capture_scope(volume: dict[str, Any], paths: list[str]) -> list[dict[str, str]]:
    root = safe_path(volume["mount_point"])
    result = []
    for raw in sorted(set(paths)):
        p = safe_path(raw, root)
        if not p.is_dir() or p == Path(p.anchor):
            raise SafetyAbortError("UNSAFE_SCOPE", "授权只能针对明确的目录，不允许整个盘根。")
        result.append({"path": str(p), "relative_path": p.relative_to(root).as_posix(), "identity": directory_identity(p)})
    if not result:
        raise SafetyAbortError("UNSAFE_SCOPE", "授权范围不能为空。")
    return result


def ensure_scope(db: Any, volume: dict[str, Any], paths: list[Path | str], rule_id: str = "") -> None:
    scope = db.get_authorization_scope(volume["volume_id"], rule_id)
    if not scope:
        raise SafetyAbortError("RULE_UNAUTHORIZED" if rule_id else "VOLUME_UNAUTHORIZED", "未明确预览并授权该目录范围。")
    if scope["fingerprint"] != fingerprint_volume(volume):
        raise SafetyAbortError("IDENTITY_CHANGED", "已授权卷或目录身份已发生变化，必须重新预览授权。")
    root = safe_path(volume["mount_point"])
    scopes = []
    for obj in scope["paths"]:
        rel = obj["relative_path"]
        p = safe_path(root if rel == "." else root / Path(*safe_rel_parts(rel)), root)
        if directory_identity(p) != obj["identity"]:
            raise SafetyAbortError("IDENTITY_CHANGED", f"已授权目录现已被替换：{p}")
        scopes.append(p)
    for raw in paths:
        p = safe_path(raw, root)
        if not any(p.is_relative_to(allowed) for allowed in scopes):
            raise SafetyAbortError("SCOPE_UNAUTHORIZED", f"路径不在明确授权的目录范围内：{p}")


@contextlib.contextmanager
def pin_read_file(path: Path, *, real: bool):
    """Preserve the verified archive/manifest while committing source deletion."""
    p=safe_path(path)
    if not real:
        yield p
        return
    with pin_directory(p.parent,real=True):
        k=_kernel()
        handle=k.CreateFileW(str(p),0x80000000,1,None,3,0x00200000,None)
        if handle is None or handle==ctypes.c_void_p(-1).value:
            raise SafetyAbortError("FILE_LOCKED","无法固定已校验的备份文件。")
        try:
            fid,_,_,_=_handle_info(k,handle)
            if not fid or p.lstat().st_ino!=fid:
                raise SafetyAbortError("IDENTITY_CHANGED","备份文件已被替换。")
            yield p
        finally:
            k.CloseHandle(handle)


def validate_write_target(path: Path | str, *, real: bool) -> Path:
    """Never write an archive or restored file into Windows/program system
    trees, device metadata, credentials, or credential/session folders."""
    p=safe_path(path,missing_ok=True)
    if real:
        low="/" + str(p).replace("\\","/").casefold().strip("/")+"/"
        forbidden=("/windows/","/program files/","/program files (x86)/","/programdata/",
                   "/system volume information/","/$recycle.bin/","/.ssh/","/.aws/","/gnupg/",
                   "/appdata/local/microsoft/credentials/","/appdata/local/microsoft/vault/",
                   "/sessions/","/indexeddb/","/local storage/")
        if any(x in low for x in forbidden):
            raise SafetyAbortError("UNSAFE_TARGET","目标涉及系统、程序、凭据或会话目录。")
    return p
