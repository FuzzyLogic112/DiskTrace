"""只读磁盘分析、快照差异引擎、异常增长检测、大小文件筛选与跨盘精确查重（含硬链接识别与取消机制）"""

from __future__ import annotations

import hashlib
import os
import threading
import time
import uuid
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Tuple

from .rules import FILE_EXT_TYPE_GROUPS, classify_file
from .sysinfo import get_file_hardlink_info, is_reparse_or_symlink


class ScanTaskHandle:
    """支持前端实时轮询进度与随时安全取消只读扫描"""

    def __init__(self, task_id: str, volume_id: str):
        self.task_id = task_id
        self.volume_id = volume_id
        self.cancel_event = threading.Event()
        self.status = "running"  # running | paused | completed | partial | cancelled | failed
        self._resume_event = threading.Event()
        self._resume_event.set()
        self.scanned_files = 0
        self.scanned_dirs = 0
        self.scanned_bytes = 0
        self.skipped_count = 0
        self.current_path = ""
        self.snapshot_id: Optional[str] = None
        self.error: Optional[str] = None
        self.started_at = time.time()
        self.finished_at: Optional[float] = None

    def cancel(self) -> None:
        self.cancel_event.set()
        self._resume_event.set()

    def pause(self) -> bool:
        if self.status != "running" or self.cancel_event.is_set():
            return False
        self.status = "paused"
        self._resume_event.clear()
        return True

    def resume(self) -> bool:
        if self.status != "paused" or self.cancel_event.is_set():
            return False
        self.status = "running"
        self._resume_event.set()
        return True

    def wait_until_running(self) -> bool:
        while not self.cancel_event.is_set():
            if self._resume_event.wait(0.1):
                return not self.cancel_event.is_set()
        return False

    def to_dict(self) -> Dict[str, Any]:
        elapsed = max((self.finished_at or time.time()) - self.started_at, 0.001)
        return {
            "task_id": self.task_id,
            "volume_id": self.volume_id,
            "status": self.status,
            "scanned_files": self.scanned_files,
            "scanned_dirs": self.scanned_dirs,
            "scanned_bytes": self.scanned_bytes,
            "skipped_count": self.skipped_count,
            "current_path": self.current_path,
            "snapshot_id": self.snapshot_id,
            "error": self.error,
            "elapsed_ms": int(((self.finished_at or time.time()) - self.started_at) * 1000),
            "files_per_second": round(self.scanned_files / elapsed, 1),
            "bytes_per_second": round(self.scanned_bytes / elapsed, 1),
        }


def compute_quick_fingerprint(path: Path, size_bytes: int) -> str:
    """首尾各 16KB 快速采样指纹，用于大范围查重初筛"""
    h = hashlib.blake2b(digest_size=16)
    h.update(str(size_bytes).encode("ascii"))
    chunk_len = 16384
    with open(path, "rb") as fp:
        head = fp.read(chunk_len)
        h.update(head)
        if size_bytes > chunk_len * 2:
            fp.seek(max(0, size_bytes - chunk_len))
            h.update(fp.read(chunk_len))
    return h.hexdigest()


def compute_full_sha256(path: Path, cancel_event: Optional[threading.Event] = None) -> str:
    """完整内容 SHA-256 校验，绝不仅凭文件名或大小判定重复"""
    h = hashlib.sha256()
    with open(path, "rb") as fp:
        while True:
            if cancel_event and cancel_event.is_set():
                raise InterruptedError("扫描或校验已被用户取消")
            buf = fp.read(1024 * 1024)
            if not buf:
                break
            h.update(buf)
    return h.hexdigest()


def scan_volume_readonly(
    volume: Dict[str, Any],
    db: Any,
    backup_root_dir: Optional[Path] = None,
    handle: Optional[ScanTaskHandle] = None,
    max_files_limit: int = 250000,
    note: str = "",
) -> Dict[str, Any]:
    """对指定卷或目录执行 100% 只读扫描，生成快照并记录跳过的无权限/重解析点遗漏项"""
    t0 = time.time()
    root_path = Path(volume["mount_point"])
    volume_id = volume["volume_id"]
    snapshot_id = f"snap-{int(t0 * 1000)}-{uuid.uuid4().hex[:6]}"

    if not volume.get("is_supported", True) or not root_path.exists() or is_reparse_or_symlink(root_path):
        raise FileNotFoundError(f"目标卷或目录不可访问或已离线：{root_path}")
    if max_files_limit < 1:
        raise ValueError("max_files_limit must be positive")

    custom_protected = db.list_protected_paths()
    files_collected: List[Dict[str, Any]] = []
    skipped_reasons: List[Dict[str, str]] = []
    skipped_count = 0
    total_dirs = 0
    scanned_bytes = 0

    dir_bytes: Dict[str, int] = {}
    dir_counts: Dict[str, int] = {}
    app_bytes: Dict[str, Dict[str, Any]] = {}
    type_bytes: Dict[str, Dict[str, Any]] = {}

    status = "completed"

    def record_skip(p: str, reason: str) -> None:
        nonlocal skipped_count
        skipped_count += 1
        if handle:
            handle.skipped_count = skipped_count
        if len(skipped_reasons) < 200:
            skipped_reasons.append({"path": p, "reason": reason})

    def walk_dir(current_dir: Path, rel_prefix: str) -> None:
        nonlocal total_dirs, scanned_bytes, status
        if handle and not handle.wait_until_running():
            status = "cancelled"
            return
        if len(files_collected) >= max_files_limit:
            status = "partial"
            record_skip(str(current_dir), f"达到单次快照文件数安全上限 ({max_files_limit})")
            return

        if handle:
            handle.current_path = str(current_dir)

        if is_reparse_or_symlink(current_dir):
            record_skip(str(current_dir), "重解析点或离线目录，已安全跳过")
            return

        try:
            with os.scandir(current_dir) as entries:
                for entry in entries:
                    if handle and not handle.wait_until_running():
                        status = "cancelled"
                        return
                    if len(files_collected) >= max_files_limit:
                        status = "partial"
                        record_skip(str(current_dir), f"达到单次快照文件数安全上限 ({max_files_limit})")
                        return

                    epath = Path(entry.path)
                    rel_path = f"{rel_prefix}/{entry.name}".lstrip("/") if rel_prefix else entry.name

                    # 严禁跟随符号链接、目录联接点 (Junction) 或重解析点越界
                    if is_reparse_or_symlink(epath):
                        record_skip(str(epath), "符号链接或目录联接点 (Reparse Point)，防越界不跟随")
                        continue

                    try:
                        st = entry.stat(follow_symlinks=False)
                    except PermissionError:
                        record_skip(str(epath), "无权限读取文件属性，已跳过")
                        continue
                    except OSError as exc:
                        record_skip(str(epath), f"属性读取异常 ({exc.strerror or exc})")
                        continue

                    if entry.is_dir(follow_symlinks=False):
                        total_dirs += 1
                        if handle:
                            handle.scanned_dirs = total_dirs
                        pending_dirs.append((epath, rel_path))
                    elif entry.is_file(follow_symlinks=False):
                        fsize = int(st.st_size)
                        mtime = float(st.st_mtime)
                        atime = float(getattr(st, "st_atime", mtime))
                        ino, nlink = get_file_hardlink_info(epath, st)
                        ext = epath.suffix.lower()
                        top_dir = rel_path.split("/", 1)[0] if "/" in rel_path else "(根目录文件)"

                        app_owner, app_cat, safety_class, rule_id, _ = classify_file(
                            str(epath), rel_path, ext, custom_protected, backup_root_dir,
                            real=not volume.get("is_virtual_test", False),
                        )

                        files_collected.append(
                            {
                                "rel_path": rel_path,
                                "abs_path": str(epath),
                                "top_dir": top_dir,
                                "ext": ext,
                                "size_bytes": fsize,
                                "mtime": mtime,
                                "atime": atime,
                                "inode": ino,
                                "nlink": nlink,
                                "app_owner": app_owner,
                                "app_category": app_cat,
                                "safety_class": safety_class,
                                "rule_id": rule_id,
                                "quick_hash": "",
                                "sha256": "",
                            }
                        )

                        scanned_bytes += fsize
                        dir_bytes[top_dir] = dir_bytes.get(top_dir, 0) + fsize
                        dir_counts[top_dir] = dir_counts.get(top_dir, 0) + 1

                        a_rec = app_bytes.setdefault(
                            app_owner,
                            {
                                "app_owner": app_owner,
                                "category": app_cat,
                                "is_unknown": app_owner.startswith("归属不明"),
                                "bytes": 0,
                                "file_count": 0,
                            },
                        )
                        a_rec["bytes"] += fsize
                        a_rec["file_count"] += 1

                        t_group = FILE_EXT_TYPE_GROUPS.get(ext, "其他/数据文件")
                        t_rec = type_bytes.setdefault(t_group, {"type_group": t_group, "bytes": 0, "file_count": 0})
                        t_rec["bytes"] += fsize
                        t_rec["file_count"] += 1

                        if handle:
                            handle.scanned_files = len(files_collected)
                            handle.scanned_bytes = scanned_bytes
        except PermissionError:
            record_skip(str(current_dir), "无访问权限 (PermissionDenied)，已安全跳过")
            return
        except OSError as exc:
            record_skip(str(current_dir), f"系统读取受限 ({exc.strerror or exc})，已跳过")
            return

    pending_dirs: List[Tuple[Path, str]] = [(root_path, "")]
    while pending_dirs and status == "completed":
        current_dir, prefix = pending_dirs.pop()
        walk_dir(current_dir, prefix)

    duration_ms = int((time.time() - t0) * 1000)
    dir_rank = [
        {
            "dir_name": k,
            "bytes": v,
            "file_count": dir_counts.get(k, 0),
            "ratio": round(v / scanned_bytes, 4) if scanned_bytes > 0 else 0.0,
        }
        for k, v in sorted(dir_bytes.items(), key=lambda kv: kv[1], reverse=True)[:30]
    ]
    app_rank = sorted(app_bytes.values(), key=lambda x: x["bytes"], reverse=True)
    type_breakdown = sorted(type_bytes.values(), key=lambda x: x["bytes"], reverse=True)

    meta = {
        "snapshot_id": snapshot_id,
        "volume_id": volume_id,
        "mount_point": str(root_path),
        "drive_letter": volume["drive_letter"],
        "created_at": time.time(),
        "duration_ms": duration_ms,
        "status": status,
        "total_files": len(files_collected),
        "total_dirs": total_dirs,
        "scanned_bytes": scanned_bytes,
        "skipped_count": skipped_count,
        "skipped_reasons": skipped_reasons,
        "dir_rank": dir_rank,
        "app_rank": app_rank,
        "type_breakdown": type_breakdown,
        "note": note,
    }

    db.save_snapshot(meta, files_collected)
    summary_msg = (
        f"只读扫描 [{volume['label']}] ({status})：{len(files_collected)} 个文件，"
        f"共 {scanned_bytes} 字节，跳过遗漏 {skipped_count} 项。"
    )
    db.add_log("scan", "ok" if status == "completed" else "warning", summary_msg, volume_id=volume_id, details={"snapshot_id": snapshot_id, "skipped_count": skipped_count})

    if handle:
        handle.snapshot_id = snapshot_id
        handle.status = status
        handle.finished_at = time.time()

    return meta


def compare_snapshots_diff(
    db: Any,
    newer_snapshot_id: str,
    older_snapshot_id: str,
    anomaly_threshold_bytes: int = 10 * 1024 * 1024,
    anomaly_ratio_threshold: float = 0.25,
) -> Dict[str, Any]:
    """对比同一卷的两个快照（支持盘符漂移后的前后快照），输出目录与软件增量、新增/删除/膨胀文件及异常增长告警"""
    newer = db.get_snapshot(newer_snapshot_id)
    older = db.get_snapshot(older_snapshot_id)
    if not newer or not older:
        raise ValueError("待对比的快照不存在")

    new_files = {f["rel_path"]: f for f in db.get_snapshot_files(newer_snapshot_id, limit=200000)}
    old_files = {f["rel_path"]: f for f in db.get_snapshot_files(older_snapshot_id, limit=200000)}

    added_files: List[Dict[str, Any]] = []
    removed_files: List[Dict[str, Any]] = []
    grown_files: List[Dict[str, Any]] = []
    shrunk_files: List[Dict[str, Any]] = []

    for rp, nf in new_files.items():
        if rp not in old_files:
            added_files.append(nf)
        else:
            delta = int(nf["size_bytes"]) - int(old_files[rp]["size_bytes"])
            if delta > 0:
                item = dict(nf)
                item["delta_bytes"] = delta
                item["old_bytes"] = int(old_files[rp]["size_bytes"])
                grown_files.append(item)
            elif delta < 0:
                item = dict(nf)
                item["delta_bytes"] = delta
                item["old_bytes"] = int(old_files[rp]["size_bytes"])
                shrunk_files.append(item)

    for rp, of in old_files.items():
        if rp not in new_files:
            removed_files.append(of)

    # 目录级差异与异常增长识别
    old_dirs = {d["dir_name"]: int(d["bytes"]) for d in older.get("dir_rank", [])}
    new_dirs = {d["dir_name"]: int(d["bytes"]) for d in newer.get("dir_rank", [])}
    all_dir_names = set(old_dirs.keys()) | set(new_dirs.keys())
    dir_diffs: List[Dict[str, Any]] = []
    anomalies: List[Dict[str, Any]] = []

    for dname in all_dir_names:
        ob = old_dirs.get(dname, 0)
        nb = new_dirs.get(dname, 0)
        delta = nb - ob
        if delta == 0:
            continue
        growth_ratio = (delta / ob) if ob > 0 else (1.0 if delta > 0 else 0.0)
        is_anomaly = delta >= anomaly_threshold_bytes or (delta >= 1024 * 1024 and (ob == 0 or growth_ratio >= anomaly_ratio_threshold))
        entry = {
            "dir_name": dname,
            "old_bytes": ob,
            "new_bytes": nb,
            "delta_bytes": delta,
            "growth_ratio": round(growth_ratio, 3),
            "is_anomaly": is_anomaly,
        }
        dir_diffs.append(entry)
        if is_anomaly and delta > 0:
            anomalies.append(
                {
                    "dir_name": dname,
                    "delta_bytes": delta,
                    "old_bytes": ob,
                    "new_bytes": nb,
                    "reason": (
                        f"目录 [{dname}] 净增长 {delta} 字节"
                        + (f"（增幅 {growth_ratio * 100:.1f}%）" if ob > 0 else "（全新高占用目录）")
                    ),
                }
            )

    dir_diffs.sort(key=lambda x: abs(x["delta_bytes"]), reverse=True)
    anomalies.sort(key=lambda x: x["delta_bytes"], reverse=True)
    added_files.sort(key=lambda x: x["size_bytes"], reverse=True)
    grown_files.sort(key=lambda x: x["delta_bytes"], reverse=True)
    removed_files.sort(key=lambda x: x["size_bytes"], reverse=True)

    return {
        "newer_snapshot_id": newer_snapshot_id,
        "older_snapshot_id": older_snapshot_id,
        "newer_time": newer["created_at"],
        "older_time": older["created_at"],
        "total_delta_bytes": int(newer["scanned_bytes"]) - int(older["scanned_bytes"]),
        "total_delta_files": int(newer["total_files"]) - int(older["total_files"]),
        "added_count": len(added_files),
        "removed_count": len(removed_files),
        "grown_count": len(grown_files),
        "shrunk_count": len(shrunk_files),
        "added_bytes": sum(int(f["size_bytes"]) for f in added_files),
        "removed_bytes": sum(int(f["size_bytes"]) for f in removed_files),
        "anomalies": anomalies,
        "dir_diffs": dir_diffs[:30],
        "top_added_files": added_files[:40],
        "top_grown_files": grown_files[:40],
        "top_removed_files": removed_files[:40],
    }


def find_exact_duplicates(
    db: Any,
    volume_ids: List[str],
    min_size_bytes: int = 1024,
    cancel_event: Optional[threading.Event] = None,
) -> Dict[str, Any]:
    """跨盘 / 单盘精确内容查重引擎：
    1. 先取所选各卷的最新快照，过滤 >0 且 >= min_size_bytes 的文件；
    2. 第一级按精确字节大小分组（不同大小绝不可能是重复文件）；
    3. 第二级识别同卷 NTFS 硬链接 (`(volume_id, inode)` 相同且 inode != 0)：标记为硬链接共享同一数据块，不可当作独立重复占用重复扣减！
    4. 第三级计算首尾快速采样指纹 `quick_hash`；
    5. 第四级对 `quick_hash` 相同的候选实时核验源文件存在并计算**全文件 SHA-256**；
    6. 输出每个重复文件簇的可回收净空间、跨盘分布、保护状态及「必须人工单独确认保留哪一份」安全锁。"""
    candidate_rows: List[Dict[str, Any]] = []
    volume_labels: Dict[str, str] = {}

    for vid in volume_ids:
        reg = db.get_registered_volume(vid)
        volume_labels[vid] = f"{reg['drive_letter']} {reg['label']}" if reg else vid
        snap = db.get_latest_snapshot(vid)
        if not snap:
            continue
        rows = db.get_snapshot_files(snap["snapshot_id"], min_size=max(1, min_size_bytes), limit=100000)
        for r in rows:
            r["volume_display"] = volume_labels[vid]
            candidate_rows.append(r)

    # 1. 按精确字节大小初筛
    by_size: Dict[int, List[Dict[str, Any]]] = {}
    for r in candidate_rows:
        by_size.setdefault(int(r["size_bytes"]), []).append(r)

    hash_updates: List[Tuple[str, str, int]] = []
    duplicate_groups: List[Dict[str, Any]] = []
    hardlink_clusters_detected = 0

    for fsize, group in by_size.items():
        if len(group) < 2:
            continue
        if cancel_event and cancel_event.is_set():
            break

        # 2. 快速采样指纹分组
        by_qhash: Dict[str, List[Dict[str, Any]]] = {}
        for item in group:
            p = Path(item["abs_path"])
            if not p.exists() or is_reparse_or_symlink(p):
                continue
            try:
                st = p.lstat()
                if int(st.st_size) != fsize:
                    continue
                ino, nlink = get_file_hardlink_info(p, st)
                item["inode"] = ino
                item["nlink"] = nlink
                item["device"] = int(st.st_dev)
                item["scan_stamp"] = (st.st_dev, st.st_ino, st.st_size, st.st_mtime_ns, st.st_ctime_ns)
                # A cached fingerprint belongs to a historical snapshot, not the live file.
                qh = compute_quick_fingerprint(p, fsize)
                item["quick_hash"] = qh
                by_qhash.setdefault(qh, []).append(item)
            except OSError:
                continue

        # 3. 对采样指纹一致的文件执行完整内容 SHA-256 校验
        for qh, qitems in by_qhash.items():
            if len(qitems) < 2:
                continue
            by_sha: Dict[str, List[Dict[str, Any]]] = {}
            for item in qitems:
                p = Path(item["abs_path"])
                try:
                    if is_reparse_or_symlink(p):
                        continue
                    full_sha = compute_full_sha256(p, cancel_event=cancel_event)
                    st = p.lstat()
                    if (st.st_dev, st.st_ino, st.st_size, st.st_mtime_ns, st.st_ctime_ns) != item["scan_stamp"]:
                        continue
                    item["sha256"] = full_sha
                    hash_updates.append((qh, full_sha, int(item["id"])))
                    by_sha.setdefault(full_sha, []).append(item)
                except (OSError, InterruptedError):
                    continue

            for sha_val, sitems in by_sha.items():
                if len(sitems) < 2:
                    continue

                # 区分真正的独立物理副本 vs 同一卷上的 NTFS 硬链接
                distinct_physical_blocks = set()
                hardlink_keys_seen: Dict[Tuple[str, int], str] = {}
                enriched_members: List[Dict[str, Any]] = []

                for idx, m in enumerate(sitems):
                    ino = int(m.get("inode") or 0)
                    # A custom folder and a disk-root scan can point to the same underlying file.
                    hl_key = (str(m.get("device", m["volume_id"])), ino) if ino != 0 else (m["volume_id"], -idx - 1)
                    is_hl_peer = hl_key in hardlink_keys_seen
                    if is_hl_peer:
                        hardlink_clusters_detected += 1
                    else:
                        hardlink_keys_seen[hl_key] = m["abs_path"]
                        distinct_physical_blocks.add(hl_key)

                    enriched_members.append(
                        {
                            "file_id": m["id"],
                            "volume_id": m["volume_id"],
                            "volume_display": m["volume_display"],
                            "abs_path": m["abs_path"],
                            "rel_path": m["rel_path"],
                            "size_bytes": fsize,
                            "mtime": m["mtime"],
                            "inode": ino,
                            "nlink": m.get("nlink", 1),
                            "is_hardlink_sibling": is_hl_peer,
                            "hardlink_of": hardlink_keys_seen[hl_key] if is_hl_peer else None,
                            "safety_class": m["safety_class"],
                            "app_owner": m["app_owner"],
                        }
                    )

                distinct_block_count = len(distinct_physical_blocks)
                # 如果全部成员其实是同一个 NTFS 文件的硬链接，删除其中一个并不会释放任何物理磁盘空间！
                reclaimable_bytes = max(0, (distinct_block_count - 1) * fsize)
                cross_volume = len({m["volume_id"] for m in enriched_members}) > 1

                duplicate_groups.append(
                    {
                        "sha256": sha_val,
                        "size_bytes": fsize,
                        "member_count": len(enriched_members),
                        "distinct_physical_copies": distinct_block_count,
                        "only_hardlinks": distinct_block_count <= 1,
                        "reclaimable_bytes": reclaimable_bytes,
                        "cross_volume": cross_volume,
                        "requires_manual_confirm": True,
                        "members": enriched_members,
                    }
                )

    if hash_updates:
        db.update_file_hashes(hash_updates)

    duplicate_groups.sort(key=lambda g: (g["reclaimable_bytes"], g["size_bytes"]), reverse=True)
    total_reclaimable = sum(g["reclaimable_bytes"] for g in duplicate_groups)

    return {
        "volume_ids": volume_ids,
        "group_count": len(duplicate_groups),
        "hardlink_siblings_detected": hardlink_clusters_detected,
        "total_reclaimable_bytes": total_reclaimable,
        "groups": duplicate_groups[:200],
    }
