"""压缩备份、归档完整性与逐项内容校验、原子安全清理与防覆盖防越界离线可解恢复引擎"""

from __future__ import annotations

import hashlib
import json
import os
import shutil
import subprocess
import tempfile
import time
import uuid
import zipfile
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

from .rules import check_protected_status, is_excluded
from .scanner import compute_full_sha256
from .sysinfo import find_7zip_binary, is_file_locked, is_reparse_or_symlink


class SafetyAbortError(RuntimeError):
    """触发安全红线时立即中止清理并保留全部原件"""

    def __init__(self, code: str, message: str, details: Optional[Dict[str, Any]] = None):
        super().__init__(message)
        self.code = code
        self.message = message
        self.details = details or {}


def _sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _safe_arcname(index: int, rel_path: str) -> str:
    """生成跨平台标准相对归档路径（卸载软件后直接用 Windows 资源管理器或 7-Zip 解压即可看到清晰目录结构，绝无 ../ 或盘符越界）"""
    cleaned_parts = []
    for part in rel_path.replace("\\", "/").split("/"):
        if not part or part in (".", ".."):
            continue
        cleaned_parts.append(part.replace(":", "_"))
    if not cleaned_parts:
        cleaned_parts = [f"file_{index}"]
    return "files/" + "/".join(cleaned_parts)


def _check_target_destination(
    target_dir: Path,
    source_volume: Dict[str, Any],
    all_volumes: List[Dict[str, Any]],
    required_bytes: int,
) -> Tuple[bool, str, int]:
    """核验备份目标目录是否在线、空间是否充足、是否与源卷位于同一物理硬盘。
    返回 (same_physical_disk, same_disk_warning, available_bytes)"""
    # 检查目标所在卷是否在虚拟测试卷中且被设为离线/低空间
    target = target_dir.resolve()
    matched_target_vol = max(
        (v for v in all_volumes if target.is_relative_to(Path(v["mount_point"]).resolve())),
        key=lambda v: len(Path(v["mount_point"]).parts), default=None,
    )

    if matched_target_vol and not matched_target_vol.get("is_supported", True):
        raise SafetyAbortError(
            "TARGET_OFFLINE",
            f"备份目标卷 [{matched_target_vol['label']}] 已掉线或不可访问，已中止操作并保留全部源文件。",
        )

    try:
        target_dir.mkdir(parents=True, exist_ok=True)
    except OSError as exc:
        raise SafetyAbortError("TARGET_OFFLINE", f"无法创建或写入备份目标目录 ({target_dir})：{exc}")

    if matched_target_vol and matched_target_vol.get("is_virtual_test"):
        avail = int(matched_target_vol["free_bytes"])
    else:
        try:
            avail = shutil.disk_usage(target_dir).free
        except OSError as exc:
            raise SafetyAbortError("TARGET_OFFLINE", f"备份目标位置不可读取容量：{exc}")

    # 预留至少 10% 余量 + 64KB 清单开销
    needed = int(required_bytes * 1.10) + 65536
    if avail < needed:
        raise SafetyAbortError(
            "LOW_DISK_SPACE",
            f"备份目标空间不足（可用 {avail} 字节，预计至少需要 {needed} 字节），已中止清理并完整保留原文件。",
            {"available_bytes": avail, "required_bytes": needed},
        )

    src_phys = source_volume.get("physical_disk_id") or ""
    tgt_phys = (matched_target_vol or {}).get("physical_disk_id") or ""
    same_phys = bool(src_phys and tgt_phys and src_phys == tgt_phys)
    warning = ""
    if same_phys:
        warning = (
            f"同物理盘提醒：当前备份目标与源卷同属物理磁盘 [{source_volume.get('physical_disk_model') or src_phys}]。"
            "可防止误删并支持完整还原，但无法防御该物理硬盘硬件损坏；且同盘备份体积会从本盘净释放空间中如实扣除。建议优先选择另一物理硬盘。"
        )
    return same_phys, warning, avail


def recommend_backup_directory(
    source_volume: Dict[str, Any],
    all_volumes: List[Dict[str, Any]],
    default_fallback_dir: Path,
) -> Dict[str, Any]:
    """优先推荐另一物理硬盘上已授权/可写且空间充足的目录；若仅有一块物理盘则回退并明确提示同盘局限"""
    src_phys = source_volume.get("physical_disk_id", "")
    candidates = []
    for v in all_volumes:
        if not v.get("is_supported", True):
            continue
        if v["volume_id"] == source_volume["volume_id"]:
            continue
        # 仅在虚拟测试环境推荐其他虚拟测试卷，避免污染真实盘
        if source_volume.get("is_virtual_test") and not v.get("is_virtual_test"):
            continue
        diff_phys = v.get("physical_disk_id", "") != src_phys
        candidates.append((diff_phys, int(v.get("free_bytes", 0)), v))

    candidates.sort(key=lambda item: (item[0], item[1]), reverse=True)
    if candidates and candidates[0][0]:
        best_v = candidates[0][2]
        rec_path = Path(best_v["mount_point"]) / "DiskTrace_Backups"
        return {
            "recommended_dir": str(rec_path),
            "target_volume_id": best_v["volume_id"],
            "same_physical_disk": False,
            "reason": f"已优先选择另一物理磁盘 [{best_v['label']}] ({best_v['drive_letter']})，物理隔离更安全且不占用源盘净释放空间。",
        }

    return {
        "recommended_dir": str(default_fallback_dir),
        "target_volume_id": source_volume["volume_id"],
        "same_physical_disk": True,
        "reason": "当前未检测到其他可用物理磁盘，使用默认备份目录（同物理盘可防误删恢复，但备份体积将从本机净释放空间扣除，且不防物理盘硬件故障）。",
    }


def create_verified_backup(
    db: Any,
    source_volume: Dict[str, Any],
    all_volumes: List[Dict[str, Any]],
    file_entries: List[Dict[str, Any]],
    target_dir: Path,
    backup_kind: str = "manual",  # pre_cleanup | manual | scheduled
    archive_format: str = "zip",  # zip | 7z
    compression_level: int = 5,
    password: Optional[str] = None,
    retention_days: int = 30,
    important_locked: bool = False,
    bundled_dir: Optional[Path] = None,
    avoid_duplicate_backup: bool = True,
    note: str = "",
) -> Dict[str, Any]:
    """创建可离线解压的 ZIP 或 7z 压缩备份包，写入完整元数据清单（原路径、卷身份、大小、mtime、SHA-256），
    并在创建后立即逐项开包重算校验值，确保归档 100% 完整且与待处理源文件字节级一致。"""
    fmt = archive_format.lower().strip()
    if fmt not in ("zip", "7z"):
        raise ValueError(f"不支持的归档格式：{archive_format}（仅支持 zip 或 7z）")

    seven_zip = find_7zip_binary(bundled_dir)
    if (fmt == "7z" or password) and not seven_zip:
        raise SafetyAbortError(
            "7ZIP_MISSING",
            "加密备份或 7z 格式需要 7-Zip 组件 (7z.exe)，当前环境未找到，已中止操作。",
        )

    if not source_volume.get("is_supported", True) or not Path(source_volume["mount_point"]).exists():
        raise SafetyAbortError("SOURCE_OFFLINE", f"源卷 [{source_volume['label']}] 已离线或拔出，已中止备份。")

    # 1. 采集并冻结源文件的实时状态（大小、mtime_ns、SHA-256），跳过占用与重解析点
    manifest_items: List[Dict[str, Any]] = []
    skipped_items: List[Dict[str, str]] = []
    used_arcnames: set[str] = set()
    total_source_bytes = 0

    for idx, item in enumerate(file_entries):
        src_path = Path(item["abs_path"])
        rel_path = item.get("rel_path") or src_path.name
        if not src_path.resolve().is_relative_to(Path(source_volume["mount_point"]).resolve()):
            raise SafetyAbortError("SOURCE_OUTSIDE_VOLUME", "备份源不属于所选卷。")
        if not src_path.exists():
            skipped_items.append({"path": str(src_path), "reason": "源文件已不存在"})
            continue
        if is_reparse_or_symlink(src_path):
            skipped_items.append({"path": str(src_path), "reason": "符号链接或联接点，防越界跳过"})
            continue
        if is_file_locked(src_path):
            skipped_items.append({"path": str(src_path), "reason": "文件正被其他程序占用，不强关程序，已安全跳过"})
            continue

        try:
            st = src_path.lstat()
            fsize = int(st.st_size)
            mtime = float(st.st_mtime)
            mtime_ns = int(st.st_mtime_ns)
            sha256_hex = compute_full_sha256(src_path)
        except OSError as exc:
            skipped_items.append({"path": str(src_path), "reason": f"读取失败: {exc}"})
            continue

        arcname = _safe_arcname(idx, rel_path)
        if arcname.lower() in used_arcnames:
            stem = Path(arcname).stem
            suf = Path(arcname).suffix
            parent = str(Path(arcname).parent).replace("\\", "/")
            arcname = f"{parent}/{stem}_{idx}{suf}"
        used_arcnames.add(arcname.lower())

        manifest_items.append(
            {
                "index": idx,
                "arcname": arcname,
                "orig_abs_path": str(src_path),
                "rel_path": rel_path,
                "volume_id": source_volume["volume_id"],
                "volume_guid": source_volume["volume_guid"],
                "volume_serial": source_volume["serial_hex"],
                "drive_letter_at_backup": source_volume["drive_letter"],
                "size_bytes": fsize,
                "mtime": mtime,
                "mtime_ns": mtime_ns,
                "sha256": sha256_hex,
            }
        )
        total_source_bytes += fsize

    if not manifest_items:
        raise SafetyAbortError(
            "NO_ELIGIBLE_FILES",
            "没有可备份的有效文件（全部被跳过或占用），已中止操作。",
            {"skipped": skipped_items},
        )

    # 计算本批次内容集合指纹，避免对完全相同的一批文件重复生成冗余备份（且绝不破坏已有备份点）
    content_sig = hashlib.sha256(
        json.dumps(
            sorted([(m["orig_abs_path"], m["size_bytes"], m["sha256"]) for m in manifest_items]),
            ensure_ascii=False,
        ).encode("utf-8")
    ).hexdigest()

    if avoid_duplicate_backup:
        for existing in db.list_backups(volume_id=source_volume["volume_id"]):
            if existing["status"] != "active" or bool(existing["encrypted"]) != bool(password):
                continue
            if existing["archive_format"] != fmt:
                continue
            mpath = Path(existing["manifest_path"])
            apath = Path(existing["archive_path"])
            if mpath.exists() and apath.exists():
                try:
                    old_m = json.loads(mpath.read_text(encoding="utf-8"))
                    if old_m.get("batch_content_signature") == content_sig:
                        # 再次验证已有归档完好才复用
                        verify_res = verify_backup_archive(existing, password=password, bundled_dir=bundled_dir)
                        if verify_res["ok"]:
                            reused = dict(existing)
                            reused["reused_existing"] = True
                            reused["skipped_items"] = skipped_items
                            reused["manifest_items"] = manifest_items
                            return reused
                except Exception:
                    pass

    same_phys, same_disk_warn, _ = _check_target_destination(
        target_dir, source_volume, all_volumes, total_source_bytes
    )

    now = time.time()
    ts_str = time.strftime("%Y%m%d_%H%M%S", time.localtime(now))
    backup_id = f"bkp-{ts_str}-{uuid.uuid4().hex[:6]}"
    archive_filename = f"{backup_id}.{fmt}"
    manifest_filename = f"{backup_id}.manifest.json"
    archive_path = target_dir / archive_filename
    manifest_path = target_dir / manifest_filename

    manifest_doc = {
        "schema": "disktrace.backup.manifest.v1",
        "app_version": "1.0.0",
        "backup_id": backup_id,
        "backup_kind": backup_kind,
        "created_at": now,
        "created_at_iso": time.strftime("%Y-%m-%dT%H:%M:%S%z", time.localtime(now)),
        "archive_filename": archive_filename,
        "archive_format": fmt,
        "encrypted": bool(password),
        "compression_level": int(compression_level),
        "batch_content_signature": content_sig,
        "volume": {
            "volume_id": source_volume["volume_id"],
            "label": source_volume["label"],
            "drive_letter": source_volume["drive_letter"],
            "volume_guid": source_volume["volume_guid"],
            "serial_hex": source_volume["serial_hex"],
            "physical_disk_id": source_volume.get("physical_disk_id", ""),
        },
        "file_count": len(manifest_items),
        "source_bytes": total_source_bytes,
        "offline_restore_guide": "即使卸载盘迹 DiskTrace，也可直接使用 Windows 资源管理器或 7-Zip 解压同名的压缩包，对照本清单中的 orig_abs_path 还原至原始路径。",
        "files": manifest_items,
    }
    manifest_bytes = json.dumps(manifest_doc, ensure_ascii=False, indent=2).encode("utf-8")

    # 2. 打包生成归档（内置 DISKTRACE_MANIFEST.json 以便单文件携带，也在旁侧保存一份便于快速浏览）
    clamped_level = max(0, min(9, int(compression_level)))
    try:
        if fmt == "zip" and not password:
            comp_method = zipfile.ZIP_STORED if clamped_level == 0 else zipfile.ZIP_DEFLATED
            with zipfile.ZipFile(
                archive_path,
                mode="w",
                compression=comp_method,
                compresslevel=clamped_level if comp_method == zipfile.ZIP_DEFLATED else None,
            ) as zf:
                zf.writestr("DISKTRACE_MANIFEST.json", manifest_bytes)
                for m in manifest_items:
                    zf.write(m["orig_abs_path"], arcname=m["arcname"])
        else:
            # 使用 7-Zip 构建标准 .7z 或 AES-256 加密 .zip / .7z（常规 7-Zip / WinRAR / Bandizip 均可直接离线打开）
            with tempfile.TemporaryDirectory(prefix="dt_stage_") as stage_tmp:
                stage_root = Path(stage_tmp)
                (stage_root / "DISKTRACE_MANIFEST.json").write_bytes(manifest_bytes)
                for m in manifest_items:
                    dest_f = stage_root / Path(m["arcname"])
                    dest_f.parent.mkdir(parents=True, exist_ok=True)
                    shutil.copy2(m["orig_abs_path"], dest_f)

                cmd = [
                    seven_zip,
                    "a",
                    f"-t{fmt}",
                    f"-mx={clamped_level}",
                    "-y",
                ]
                if password:
                    cmd.append(f"-p{password}")
                    if fmt == "zip":
                        cmd.append("-mem=AES256")
                    elif fmt == "7z":
                        cmd.append("-mhe=on")
                cmd.append(str(archive_path))
                cmd.append("*")

                proc = subprocess.run(
                    cmd,
                    cwd=str(stage_root),
                    capture_output=True,
                    text=True,
                    timeout=180,
                    encoding="utf-8",
                    errors="replace",
                )
                if proc.returncode != 0 or not archive_path.exists():
                    raise SafetyAbortError(
                        "ARCHIVE_CREATE_FAILED",
                        f"7-Zip 创建归档失败 (code={proc.returncode})：{proc.stderr or proc.stdout}",
                    )

        manifest_path.write_bytes(manifest_bytes)
    except SafetyAbortError:
        if archive_path.exists():
            archive_path.unlink(missing_ok=True)
        raise
    except Exception as exc:
        if archive_path.exists():
            archive_path.unlink(missing_ok=True)
        raise SafetyAbortError("ARCHIVE_CREATE_FAILED", f"创建备份归档异常：{exc}")

    archive_size = int(archive_path.stat().st_size)
    archive_sha256 = compute_full_sha256(archive_path)

    expires_at = None if important_locked or retention_days <= 0 else (now + retention_days * 86400.0)
    backup_rec = {
        "backup_id": backup_id,
        "backup_kind": backup_kind,
        "volume_id": source_volume["volume_id"],
        "volume_label": f"{source_volume['drive_letter']} {source_volume['label']}",
        "archive_path": str(archive_path),
        "manifest_path": str(manifest_path),
        "archive_format": fmt,
        "compression_level": clamped_level,
        "encrypted": bool(password),
        "important_locked": bool(important_locked),
        "retention_days": int(retention_days),
        "expires_at": expires_at,
        "file_count": len(manifest_items),
        "source_bytes": total_source_bytes,
        "archive_bytes": archive_size,
        "archive_sha256": archive_sha256,
        "same_physical_disk": same_phys,
        "same_disk_warning": same_disk_warn,
        "verified_status": "pending",
        "verified_at": now,
        "created_at": now,
        "status": "active",
        "note": note,
    }

    # 3. 强制执行创建后开包完整性与逐文件 SHA-256 一致性校验！不通过则立刻作废并抛出中止错误
    verify_res = verify_backup_archive(backup_rec, password=password, bundled_dir=bundled_dir)
    if not verify_res["ok"]:
        archive_path.unlink(missing_ok=True)
        manifest_path.unlink(missing_ok=True)
        raise SafetyAbortError(
            "ARCHIVE_VERIFY_FAILED",
            f"备份归档创建后校验未通过，已中止后续动作：{verify_res['error']}",
            verify_res,
        )

    backup_rec["verified_status"] = "verified"
    backup_rec["verified_at"] = time.time()
    db.save_backup(backup_rec)

    db.add_log(
        "backup",
        "ok",
        f"已完成可验证备份 [{backup_id}] ({fmt.upper()}{'·AES加密' if password else ''})：{len(manifest_items)} 个文件，包体 {archive_size} 字节。",
        volume_id=source_volume["volume_id"],
        backup_occupied_bytes=archive_size,
        details={"backup_id": backup_id, "same_physical_disk": same_phys, "skipped_count": len(skipped_items)},
    )

    out = dict(backup_rec)
    out["reused_existing"] = False
    out["skipped_items"] = skipped_items
    out["manifest_items"] = manifest_items
    return out


def verify_backup_archive(
    backup_rec: Dict[str, Any],
    password: Optional[str] = None,
    bundled_dir: Optional[Path] = None,
    db: Optional[Any] = None,
) -> Dict[str, Any]:
    """真正打开归档包读取每一个备份成员字节流并重算 SHA-256，与清单逐一比对，绝不走过场"""
    apath = Path(backup_rec["archive_path"])
    mpath = Path(backup_rec["manifest_path"])

    if not apath.exists():
        res = {"ok": False, "code": "ARCHIVE_MISSING", "error": f"归档文件不存在：{apath}"}
        if db:
            db.update_backup(backup_rec["backup_id"], {"verified_status": "missing", "status": "corrupted"})
        return res

    # 先校验整个归档包文件本身是否被篡改或截断损坏
    actual_archive_sha = compute_full_sha256(apath)
    expected_archive_sha = backup_rec.get("archive_sha256")
    if expected_archive_sha and actual_archive_sha != expected_archive_sha:
        res = {
            "ok": False,
            "code": "ARCHIVE_CORRUPTED",
            "error": f"归档包外层 SHA-256 不匹配（可能已损坏或被篡改）：期望 {expected_archive_sha[:12]}…，实际 {actual_archive_sha[:12]}…",
        }
        if db:
            db.update_backup(backup_rec["backup_id"], {"verified_status": "corrupted", "status": "corrupted"})
        return res

    if not mpath.exists():
        return {"ok": False, "code": "MANIFEST_MISSING", "error": f"备份元数据清单不存在：{mpath}"}

    try:
        manifest_doc = json.loads(mpath.read_text(encoding="utf-8"))
        expected_files: List[Dict[str, Any]] = manifest_doc.get("files", [])
    except Exception as exc:
        return {"ok": False, "code": "MANIFEST_CORRUPT", "error": f"备份清单解析失败：{exc}"}

    fmt = backup_rec["archive_format"].lower()
    encrypted = bool(backup_rec.get("encrypted"))

    if encrypted and not password:
        return {"ok": False, "code": "PASSWORD_REQUIRED", "error": "该备份已加密，校验或恢复需要提供正确的密码。"}

    try:
        if fmt == "zip" and not encrypted:
            with zipfile.ZipFile(apath, mode="r") as zf:
                bad_member = zf.testzip()
                if bad_member is not None:
                    raise RuntimeError(f"ZIP CRC 损坏成员：{bad_member}")
                names_in_zip = set(zf.namelist())
                for mf in expected_files:
                    arc = mf["arcname"]
                    if arc not in names_in_zip:
                        raise RuntimeError(f"归档内缺失预期文件：{arc}")
                    h = hashlib.sha256()
                    total_read = 0
                    with zf.open(arc, "r") as member_fp:
                        while True:
                            chunk = member_fp.read(512 * 1024)
                            if not chunk:
                                break
                            total_read += len(chunk)
                            h.update(chunk)
                    if total_read != int(mf["size_bytes"]) or h.hexdigest() != mf["sha256"]:
                        raise RuntimeError(f"归档内文件校验值不一致：{arc}")
        else:
            seven_zip = find_7zip_binary(bundled_dir)
            if not seven_zip:
                return {"ok": False, "code": "7ZIP_MISSING", "error": "未找到 7z.exe，无法校验 7z 或加密归档。"}
            with tempfile.TemporaryDirectory(prefix="dt_verify_") as tmp_dir:
                cmd = [seven_zip, "x", "-y", f"-o{tmp_dir}"]
                cmd.append(f"-p{password or ''}")
                cmd.append(str(apath))
                proc = subprocess.run(
                    cmd,
                    capture_output=True,
                    text=True,
                    timeout=180,
                    encoding="utf-8",
                    errors="replace",
                )
                if proc.returncode != 0:
                    raise RuntimeError(f"7-Zip 解包校验失败（密码错误或归档损坏）：{proc.stderr or proc.stdout}")
                tmp_root = Path(tmp_dir)
                for mf in expected_files:
                    extracted = tmp_root / Path(mf["arcname"])
                    if not extracted.exists():
                        raise RuntimeError(f"归档解包后缺失成员：{mf['arcname']}")
                    if int(extracted.stat().st_size) != int(mf["size_bytes"]):
                        raise RuntimeError(f"归档成员字节大小不一致：{mf['arcname']}")
                    if compute_full_sha256(extracted) != mf["sha256"]:
                        raise RuntimeError(f"归档成员 SHA-256 不一致：{mf['arcname']}")
    except Exception as exc:
        if db:
            db.update_backup(backup_rec["backup_id"], {"verified_status": "failed"})
        return {"ok": False, "code": "VERIFY_FAILED", "error": str(exc)}

    now = time.time()
    if db:
        db.update_backup(backup_rec["backup_id"], {"verified_status": "verified", "verified_at": now, "status": "active"})
    return {
        "ok": True,
        "backup_id": backup_rec["backup_id"],
        "verified_files": len(expected_files),
        "verified_bytes": sum(int(x["size_bytes"]) for x in expected_files),
        "archive_sha256": actual_archive_sha,
        "verified_at": now,
    }


def browse_backup_contents(backup_rec: Dict[str, Any]) -> Dict[str, Any]:
    """浏览备份内的文件树与元数据清单"""
    mpath = Path(backup_rec["manifest_path"])
    if not mpath.exists():
        raise FileNotFoundError(f"备份清单不存在：{mpath}")
    doc = json.loads(mpath.read_text(encoding="utf-8"))
    return {
        "backup": backup_rec,
        "manifest": doc,
    }


def execute_safe_cleanup(
    db: Any,
    source_volume: Dict[str, Any],
    all_volumes: List[Dict[str, Any]],
    candidate_files: List[Dict[str, Any]],
    backup_target_dir: Path,
    mode: str = "whitelist_rule",  # whitelist_rule | manual_confirmed_items
    rule_id: Optional[str] = None,
    explicit_user_confirm: bool = False,
    allow_real_volume_write: bool = False,
    archive_format: str = "zip",
    compression_level: int = 5,
    password: Optional[str] = None,
    retention_days: int = 30,
    max_abnormal_file_count: int = 10000,
    max_abnormal_bytes: int = 20 * 1024 * 1024 * 1024,
    pre_delete_hook: Optional[Any] = None,
    corrupt_archive_hook: Optional[Any] = None,
    bundled_dir: Optional[Path] = None,
) -> Dict[str, Any]:
    """严格闭环安全清理流程：
    1. 隔离护栏检查：开发与验收默认禁止对非虚拟隔离卷 (`is_virtual_test == False`) 执行真实删除；
    2. 授权检查：目标卷必须已由用户显式开通写授权（移动设备默认只读，盘符复用新设备绝不继承旧授权）；
       若是白名单规则清理，该规则必须已预览 (`previewed=True`) 且已授权 (`authorized=True`)；
       若是大文件或重复文件 (`mode == 'manual_confirmed_items'`)，必须 `explicit_user_confirm=True`；
    3. 保护红线与越界检查：任何命中保护名单、备份目录、重解析点或超出源卷挂载边界的路径一律拦截；
    4. 异常量熔断：待清理数量或总体积超出安全阈值时自动中止；
    5. 删除前强制创建压缩备份并通过归档完整性校验；
    6. 删除前二次核对源文件（大小、mtime_ns、SHA-256）：若备份后源文件发生任何变动、或备份归档损坏、或源卷掉线，立即中止清理并完整保留原件！
    7. 精确统计总释放空间、同盘备份占用空间与净释放空间 (`net_freed = gross_freed - same_disk_backup_bytes`)。"""

    # 护栏 1：隔离安全锁（防止在开发/验收中误删用户真实磁盘数据）
    if not source_volume.get("is_virtual_test", False) and not allow_real_volume_write:
        raise SafetyAbortError(
            "ISOLATION_GUARD_BLOCKED",
            f"安全隔离锁生效：卷 [{source_volume['label']}] ({source_volume['drive_letter']}) 为本机真实磁盘，当前处于隔离验收模式，仅允许只读分析，禁止执行清理改动。",
        )

    # 护栏 2：卷在线与卷级授权检查
    reg_vol = db.get_registered_volume(source_volume["volume_id"])
    if not source_volume.get("is_supported", True) or not Path(source_volume["mount_point"]).exists():
        raise SafetyAbortError("VOLUME_OFFLINE", f"源卷 [{source_volume['label']}] 不在线或已被拔出，已中止清理。")

    if not reg_vol or not bool(reg_vol.get("write_authorized")):
        raise SafetyAbortError(
            "VOLUME_UNAUTHORIZED",
            f"卷 [{source_volume['label']}] ({source_volume['drive_letter']}) 当前为默认只读保护状态，尚未开通清理授权。",
        )

    # 护栏 3：规则级预览+授权检查 或 大文件/重复项单独确认检查
    if mode == "whitelist_rule":
        if not rule_id:
            raise SafetyAbortError("RULE_REQUIRED", "白名单清理必须指定规则 ID。")
        policy = db.get_rule_policy(source_volume["volume_id"], rule_id)
        if not policy["previewed"]:
            raise SafetyAbortError("PREVIEW_REQUIRED", f"规则 [{rule_id}] 尚未执行首次预览，禁止直接开通或执行清理。")
        if not policy["authorized"] or not policy["enabled"]:
            raise SafetyAbortError("RULE_UNAUTHORIZED", f"规则 [{rule_id}] 未在当前卷授权启用，禁止静默清理。")
    elif mode == "manual_confirmed_items":
        if not explicit_user_confirm:
            raise SafetyAbortError("CONFIRM_REQUIRED", "大文件或重复文件不能自动删除，必须经过用户单独确认。")
    else:
        raise ValueError(f"未知的清理模式：{mode}")

    # 护栏 4：边界、保护红线与重解析点过滤
    vol_root = Path(source_volume["mount_point"]).resolve()
    custom_protected = db.list_protected_paths()
    approved_targets: List[Dict[str, Any]] = []
    blocked_protected: List[Dict[str, str]] = []

    for item in candidate_files:
        raw_p = Path(item["abs_path"])
        if is_reparse_or_symlink(raw_p):
            blocked_protected.append({"path": str(raw_p), "reason": "符号链接或目录联接点，禁止越界删除"})
            continue
        try:
            resolved_p = raw_p.resolve()
        except OSError:
            continue

        # 确认严格位于源卷根目录内部，杜绝路径穿越越界
        try:
            rel_to_vol = resolved_p.relative_to(vol_root)
        except ValueError:
            raise SafetyAbortError(
                "PATH_OUT_OF_BOUNDS",
                f"检测到越出当前卷边界的路径 ({resolved_p} 不在 {vol_root} 内)，已立即中止全部清理！",
            )

        if mode == "whitelist_rule" and is_excluded(str(resolved_p), policy["excluded_paths"]):
            blocked_protected.append({"path": str(resolved_p), "reason": "已排除该路径"})
            continue
        prot_reason = check_protected_status(str(resolved_p), str(rel_to_vol), custom_protected, backup_target_dir)
        if prot_reason:
            blocked_protected.append({"path": str(resolved_p), "reason": f"命中保护名单：{prot_reason}"})
            continue

        if mode == "whitelist_rule" and item.get("safety_class") != "whitelist_regenerable":
            blocked_protected.append({"path": str(resolved_p), "reason": "非白名单可再生文件，禁止自动清理"})
            continue

        approved_targets.append(
            {
                "abs_path": str(resolved_p),
                "rel_path": str(rel_to_vol).replace("\\", "/"),
                "size_bytes": int(item.get("size_bytes", 0)),
            }
        )

    if not approved_targets:
        raise SafetyAbortError(
            "NOTHING_TO_CLEAN",
            "过滤保护名单与越界项后，没有符合条件的可清理文件。",
            {"blocked_protected": blocked_protected},
        )

    # 护栏 5：异常清理量熔断检查
    est_total_bytes = sum(x["size_bytes"] for x in approved_targets)
    if len(approved_targets) > max_abnormal_file_count or est_total_bytes > max_abnormal_bytes:
        raise SafetyAbortError(
            "ABNORMAL_VOLUME_ABORT",
            f"本次待清理量触发异常阈值保护（{len(approved_targets)} 个文件 / {est_total_bytes} 字节），已自动中止并保留原件。",
        )

    # 步骤 6：清理前强制创建压缩备份并校验完整性
    backup_result = create_verified_backup(
        db=db,
        source_volume=source_volume,
        all_volumes=all_volumes,
        file_entries=approved_targets,
        target_dir=backup_target_dir,
        backup_kind="pre_cleanup",
        archive_format=archive_format,
        compression_level=compression_level,
        password=password,
        retention_days=retention_days,
        important_locked=False,
        bundled_dir=bundled_dir,
        avoid_duplicate_backup=True,
        note=f"清理前自动保护备份 ({rule_id or '人工确认项'})",
    )

    # 支持在测试中注入归档落地后损坏或删除前源文件突变的故障演练钩子
    if corrupt_archive_hook is not None:
        corrupt_archive_hook(Path(backup_result["archive_path"]))

    # 删前再次核验归档本身仍完好无损（防御刚写完归档即磁盘坏块或被外部篡改）
    reverify = verify_backup_archive(backup_result, password=password, bundled_dir=bundled_dir, db=db)
    if not reverify["ok"]:
        db.add_log(
            "cleanup",
            "aborted",
            f"清理中止：删前复核归档损坏 ({reverify['error']})，全部源文件已完好保留。",
            volume_id=source_volume["volume_id"],
        )
        raise SafetyAbortError(
            "ARCHIVE_CORRUPT_BEFORE_DELETE",
            f"删前复核发现备份归档异常 ({reverify['error']})，已立即中止清理并完整保留全部源文件！",
        )

    if pre_delete_hook is not None:
        pre_delete_hook()

    # 步骤 7：删前逐文件二次核对源文件在备份期间有无任何变化（体积、mtime_ns、内容 SHA-256、卷身份）
    backed_items: List[Dict[str, Any]] = backup_result["manifest_items"]
    for m in backed_items:
        p = Path(m["orig_abs_path"])
        if not p.exists():
            raise SafetyAbortError(
                "SOURCE_CHANGED",
                f"删前复核发现源文件状态已改变（文件消失：{p}），中止清理并保留其余原件。",
            )
        if is_reparse_or_symlink(p):
            raise SafetyAbortError("REPARSE_DETECTED", f"删前复核发现路径变为符号链接/联接点 ({p})，中止清理。")
        if is_file_locked(p):
            raise SafetyAbortError("FILE_LOCKED", f"删前复核发现文件刚被程序占用 ({p})，不强关程序，中止本次删除。")
        st = p.lstat()
        if int(st.st_size) != int(m["size_bytes"]) or int(st.st_mtime_ns) != int(m["mtime_ns"]):
            db.add_log(
                "cleanup",
                "aborted",
                f"清理中止：源文件 [{p.name}] 在备份后被修改，已保留全部原件。",
                volume_id=source_volume["volume_id"],
            )
            raise SafetyAbortError(
                "SOURCE_CHANGED",
                f"删前二次核对发现源文件在备份后发生变化 ({p.name})，为防丢失最新写入数据，已中止本次清理并保留全部原件！",
            )
        current_sha = compute_full_sha256(p)
        if current_sha != m["sha256"]:
            raise SafetyAbortError(
                "SOURCE_CHANGED",
                f"删前二次核对发现源文件内容哈希已变化 ({p.name})，已中止清理并保留原件！",
            )

    # 步骤 8：所有安全校验 100% 通过，执行受控文件清理
    deleted_files: List[str] = []
    skipped_at_delete: List[Dict[str, str]] = list(backup_result.get("skipped_items", []))
    gross_freed = 0

    for m in backed_items:
        p = Path(m["orig_abs_path"])
        try:
            p.unlink()
            deleted_files.append(str(p))
            gross_freed += int(m["size_bytes"])
        except OSError as exc:
            skipped_at_delete.append({"path": str(p), "reason": f"删除时被系统拒绝或占用：{exc}"})

    # 计算净释放空间：若备份存储在同一物理磁盘（且并非复用旧备份包），必须扣除备份归档占用！
    backup_deduction = 0
    if backup_result.get("same_physical_disk") and not backup_result.get("reused_existing"):
        backup_deduction = int(backup_result["archive_bytes"])
    net_freed = gross_freed - backup_deduction

    if rule_id and mode == "whitelist_rule":
        pol = db.get_rule_policy(source_volume["volume_id"], rule_id)
        db.upsert_rule_policy(
            source_volume["volume_id"],
            rule_id,
            {
                "total_cleaned_bytes": int(pol["total_cleaned_bytes"]) + gross_freed,
                "total_cleaned_count": int(pol["total_cleaned_count"]) + len(deleted_files),
                "last_cleaned_at": time.time(),
            },
        )

    summary = (
        f"安全清理完成：已清理 {len(deleted_files)} 项，原始释放 {gross_freed} 字节，"
        f"同盘备份占用扣除 {backup_deduction} 字节，净释放 {net_freed} 字节（关联验证备份 {backup_result['backup_id']}）。"
    )
    db.add_log(
        "cleanup",
        "ok",
        summary,
        volume_id=source_volume["volume_id"],
        gross_freed_bytes=gross_freed,
        backup_occupied_bytes=backup_deduction,
        net_freed_bytes=net_freed,
        details={
            "backup_id": backup_result["backup_id"],
            "deleted_count": len(deleted_files),
            "blocked_protected": blocked_protected,
            "skipped": skipped_at_delete,
        },
    )

    return {
        "ok": True,
        "backup_id": backup_result["backup_id"],
        "archive_path": backup_result["archive_path"],
        "same_physical_disk": backup_result["same_physical_disk"],
        "same_disk_warning": backup_result["same_disk_warning"],
        "deleted_count": len(deleted_files),
        "deleted_files": deleted_files,
        "blocked_protected": blocked_protected,
        "skipped": skipped_at_delete,
        "gross_freed_bytes": gross_freed,
        "backup_occupied_bytes": backup_deduction,
        "net_freed_bytes": net_freed,
    }


def restore_from_backup(
    db: Any,
    backup_rec: Dict[str, Any],
    all_volumes: List[Dict[str, Any]],
    selected_arcnames: Optional[List[str]] = None,  # None 表示整批恢复，否则为单文件/部分恢复与失败重试
    custom_target_dir: Optional[Path] = None,  # None 表示恢复到原位置（并核验卷身份防止盘符漂移写错盘！）
    conflict_policy: str = "skip",  # skip (默认不覆盖) | rename (保留两份) | overwrite (仅用户显式指定时)
    password: Optional[str] = None,
    allow_real_volume_write: bool = False,
    bundled_dir: Optional[Path] = None,
) -> Dict[str, Any]:
    """备份中心恢复引擎：
    - 恢复前先校验归档完整性与逐文件 SHA-256；
    - 支持整批恢复或勾选单文件恢复，支持恢复到原位置或指定新目录，自动重建缺失目录；
    - 原位置恢复时会核验当前卷身份 `volume_id`（若原盘符已漂移至新盘符，自动映射到该卷当前真实挂载点；若原盘符已被另一块陌生设备占用，拒绝往陌生设备写入！）；
    - 严格阻止 `..` 路径穿越或重解析点越界写入；
    - 默认不覆盖同名文件 (`conflict_policy='skip'`)，记录部分失败并支持仅对未恢复项安全重试。"""

    verify_res = verify_backup_archive(backup_rec, password=password, bundled_dir=bundled_dir, db=db)
    if not verify_res["ok"]:
        raise SafetyAbortError("RESTORE_VERIFY_FAILED", f"恢复前校验归档未通过：{verify_res['error']}", verify_res)

    mpath = Path(backup_rec["manifest_path"])
    manifest_doc = json.loads(mpath.read_text(encoding="utf-8"))
    manifest_files: List[Dict[str, Any]] = manifest_doc.get("files", [])
    vol_meta = manifest_doc.get("volume", {})
    orig_vol_id = vol_meta.get("volume_id")

    selected_set = set(selected_arcnames) if selected_arcnames is not None else None
    targets_to_restore = [
        mf for mf in manifest_files if (selected_set is None or mf["arcname"] in selected_set)
    ]
    if not targets_to_restore:
        raise SafetyAbortError("NO_FILES_SELECTED", "未选择任何需要恢复的文件。")

    # 确定目标根基目录并核验卷身份与越界边界
    if custom_target_dir is not None:
        base_root = Path(custom_target_dir).resolve()
        if not allow_real_volume_write and not any(
            v.get("is_virtual_test") and v.get("is_supported", True)
            and base_root.is_relative_to(Path(v["mount_point"]).resolve())
            for v in all_volumes
        ):
            raise SafetyAbortError("ISOLATION_GUARD_BLOCKED", "仅允许恢复至在线隔离卷。")
    else:
        # 恢复到原位置：按唯一卷身份定位当前真实挂载根目录（即使盘符从 E: 漂移到 F: 也能准确还原；若原盘离线或盘符被新设备复用则安全拦截！）
        current_vol = next((v for v in all_volumes if v["volume_id"] == orig_vol_id), None)
        if not current_vol or not current_vol.get("is_supported", True):
            raise SafetyAbortError(
                "ORIG_VOLUME_OFFLINE",
                f"原卷 [{vol_meta.get('label')}] ({orig_vol_id}) 当前未连接或已掉线；为防止盘符复用写错设备，请插入原盘或选择「恢复到指定位置」。",
            )
        if not current_vol.get("is_virtual_test", False) and not allow_real_volume_write:
            raise SafetyAbortError(
                "ISOLATION_GUARD_BLOCKED",
                "安全隔离锁生效：禁止在隔离验收模式下直接向本机真实磁盘原路径写入恢复文件。",
            )
        base_root = Path(current_vol["mount_point"]).resolve()

    base_root.mkdir(parents=True, exist_ok=True)

    restored: List[Dict[str, Any]] = []
    skipped_conflicts: List[Dict[str, str]] = []
    failed_items: List[Dict[str, str]] = []

    fmt = backup_rec["archive_format"].lower()
    encrypted = bool(backup_rec.get("encrypted"))
    apath = Path(backup_rec["archive_path"])

    with tempfile.TemporaryDirectory(prefix="dt_restore_") as extract_tmp:
        tmp_root = Path(extract_tmp)
        if fmt == "zip" and not encrypted:
            with zipfile.ZipFile(apath, "r") as zf:
                for mf in targets_to_restore:
                    zf.extract(mf["arcname"], path=tmp_root)
        else:
            seven_zip = find_7zip_binary(bundled_dir)
            cmd = [seven_zip, "x", "-y", f"-o{tmp_root}", f"-p{password or ''}", str(apath)]
            proc = subprocess.run(cmd, capture_output=True, text=True, timeout=180, encoding="utf-8", errors="replace")
            if proc.returncode != 0:
                raise SafetyAbortError("EXTRACT_FAILED", f"解包失败：{proc.stderr or proc.stdout}")

        for mf in targets_to_restore:
            rel_raw = mf.get("rel_path", "")
            # 防路径穿越越界检查（如果清单被恶意注入 ../../ 也能 100% 拦截）
            norm_parts = Path(rel_raw.replace("\\", "/")).parts
            if any(p == ".." or ":" in p for p in norm_parts) or Path(rel_raw).is_absolute():
                failed_items.append(
                    {"arcname": mf["arcname"], "rel_path": rel_raw, "reason": "阻止路径越界 (Path Traversal Blocked)"}
                )
                continue

            dest_path = (base_root / Path(*norm_parts)).resolve()
            try:
                dest_path.relative_to(base_root)
            except ValueError:
                failed_items.append(
                    {"arcname": mf["arcname"], "rel_path": rel_raw, "reason": "目标路径越出恢复根目录边界，已拦截"}
                )
                continue

            # 检查父路径链路上是否存在符号链接或联接点防止借道越界
            cur_check = base_root
            reparse_hit = False
            for part in norm_parts[:-1]:
                cur_check = cur_check / part
                if os.path.lexists(cur_check) and is_reparse_or_symlink(cur_check):
                    reparse_hit = True
                    break
            raw_dest = base_root / Path(*norm_parts)
            if reparse_hit or (os.path.lexists(raw_dest) and is_reparse_or_symlink(raw_dest)):
                failed_items.append(
                    {"arcname": mf["arcname"], "rel_path": rel_raw, "reason": "目标路径包含符号链接或联接点，已阻止越界覆盖"}
                )
                continue

            # 同名冲突保护：默认绝不覆盖已有同名文件
            final_dest = dest_path
            if final_dest.exists():
                if conflict_policy == "skip":
                    skipped_conflicts.append(
                        {
                            "arcname": mf["arcname"],
                            "dest_path": str(final_dest),
                            "reason": "目标位置已存在同名文件，按默认保护策略不覆盖",
                        }
                    )
                    continue
                elif conflict_policy == "rename":
                    stem = final_dest.stem
                    suf = final_dest.suffix
                    counter = 1
                    while True:
                        cand = final_dest.with_name(f"{stem}.盘迹恢复_{counter}{suf}")
                        if not cand.exists():
                            final_dest = cand
                            break
                        counter += 1
                elif conflict_policy == "overwrite":
                    if is_file_locked(final_dest):
                        failed_items.append(
                            {"arcname": mf["arcname"], "rel_path": rel_raw, "reason": "同名目标文件正被占用，无法覆盖"}
                        )
                        continue
                else:
                    raise ValueError(f"未知的冲突策略：{conflict_policy}")

            extracted_file = tmp_root / Path(mf["arcname"])
            try:
                final_dest.parent.mkdir(parents=True, exist_ok=True)
                # 同目录暂存，校验成功后才提交，避免中断破坏旧文件。
                with tempfile.NamedTemporaryFile(dir=final_dest.parent, delete=False) as staging:
                    staged = Path(staging.name)
                try:
                    shutil.copyfile(extracted_file, staged)
                    restored_sha = compute_full_sha256(staged)
                    if restored_sha != mf["sha256"]:
                        raise OSError("落盘后 SHA-256 校验不一致")
                    os.utime(staged, (time.time(), float(mf["mtime"])))
                    if conflict_policy == "overwrite":
                        os.replace(staged, final_dest)
                    elif os.name == "nt":
                        os.rename(staged, final_dest)
                    else:
                        os.link(staged, final_dest)
                finally:
                    staged.unlink(missing_ok=True)
                restored.append(
                    {
                        "arcname": mf["arcname"],
                        "restored_path": str(final_dest),
                        "size_bytes": mf["size_bytes"],
                        "sha256": restored_sha,
                    }
                )
            except OSError as exc:
                failed_items.append({"arcname": mf["arcname"], "rel_path": rel_raw, "reason": f"写入失败：{exc}"})

    status_code = "ok" if not failed_items else "warning"
    db.add_log(
        "restore",
        status_code,
        f"从备份 [{backup_rec['backup_id']}] 恢复完成：成功 {len(restored)} 项，同名保护跳过 {len(skipped_conflicts)} 项，失败 {len(failed_items)} 项。",
        volume_id=backup_rec["volume_id"],
        details={
            "backup_id": backup_rec["backup_id"],
            "restored_count": len(restored),
            "skipped_conflicts": skipped_conflicts,
            "failed_items": failed_items,
        },
    )

    return {
        "ok": len(failed_items) == 0,
        "partial_failure": len(failed_items) > 0,
        "backup_id": backup_rec["backup_id"],
        "restored_count": len(restored),
        "restored": restored,
        "skipped_conflicts": skipped_conflicts,
        "failed_items": failed_items,
        "retryable_arcnames": [x["arcname"] for x in failed_items],
    }


def purge_expired_cleanup_backups(db: Any, now_override: Optional[float] = None) -> Dict[str, Any]:
    """将过期清理备份与永久保留的重要锁定备份严格分开管理：
    仅清理已到期且未锁定的自动清理备份；被标记为 `important_locked` 的重要备份永久保留绝不触碰。"""
    now = now_override if now_override is not None else time.time()
    purged: List[str] = []
    kept_locked: List[str] = []

    for b in db.list_backups():
        if b["status"] != "active":
            continue
        if b["important_locked"]:
            kept_locked.append(b["backup_id"])
            continue
        exp = b.get("expires_at")
        if exp is not None and float(exp) <= now:
            Path(b["archive_path"]).unlink(missing_ok=True)
            Path(b["manifest_path"]).unlink(missing_ok=True)
            db.update_backup(b["backup_id"], {"status": "expired"})
            purged.append(b["backup_id"])

    if purged:
        db.add_log(
            "backup",
            "ok",
            f"过期清理备份回收完成：已回收 {len(purged)} 个到期备份，已保护跳过 {len(kept_locked)} 个重要锁定备份。",
            details={"purged": purged, "kept_locked": kept_locked},
        )
    return {"purged": purged, "kept_important_locked": kept_locked}
