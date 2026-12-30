"""压缩备份、归档完整性与逐项内容校验、原子安全清理与防覆盖防越界离线可解恢复引擎"""

from __future__ import annotations

import hashlib
import contextlib
import re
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

from .rules import RULE_MAP, classify_file, check_protected_status, is_excluded
from .scanner import compute_full_sha256
from .sysinfo import find_7zip_binary, is_file_locked, is_reparse_or_symlink


from .safety import (
    SafetyAbortError, safe_path, safe_rel_parts, file_state, check_stamp,
    fingerprint_volume, directory_identity, require_real_windows, ensure_scope,
    pin_directory, safe_delete_batch, pin_read_file, validate_write_target,
)

def _sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _safe_arcname(index: int, rel_path: str) -> str:
    """生成跨平台标准相对归档路径（卸载软件后直接用 Windows 资源管理器或 7-Zip 解压即可看到清晰目录结构，绝无 ../ 或盘符越界）"""
    return "files/" + "/".join(safe_rel_parts(rel_path))


def _existing_parent(path: Path) -> Path:
    """Stop at the filesystem root even if the drive has disappeared."""
    for candidate in (path, *path.parents):
        if candidate.exists():
            return candidate
    raise SafetyAbortError("TARGET_OFFLINE", "目标位置已离线，无法确定有效父目录。")


def _check_target_destination(
    target_dir: Path,
    source_volume: Dict[str, Any],
    all_volumes: List[Dict[str, Any]],
    required_bytes: int,
) -> Tuple[bool, str, int]:
    """核验备份目标目录是否在线、空间是否充足、是否与源卷位于同一物理硬盘。
    返回 (same_physical_disk, same_disk_warning, available_bytes)"""
    # 检查目标所在卷是否在虚拟测试卷中且被设为离线/低空间
    target = validate_write_target(target_dir,real=not source_volume.get("is_virtual_test"))
    matched_target_vol = min(
        (v for v in all_volumes if target.is_relative_to(Path(v["mount_point"]))),
        key=lambda v: len(Path(v["mount_point"]).parts), default=None,
    )

    if not matched_target_vol:
        raise SafetyAbortError("TARGET_OUTSIDE_VOLUME", "备份目标不属于已识别的本地挂载卷。")
    if not matched_target_vol.get("is_supported", True):
        raise SafetyAbortError(
            "TARGET_OFFLINE",
            f"备份目标卷 [{matched_target_vol['label']}] 已掉线或不可访问，已中止操作并保留全部源文件。",
        )

    if target == Path(target.anchor) or target == Path(matched_target_vol["mount_point"]):
        raise SafetyAbortError("UNSAFE_TARGET", "备份目标必须为专用子目录，不能是卷根。")
    if bool(source_volume.get("is_virtual_test")) != bool(matched_target_vol.get("is_virtual_test")):
        raise SafetyAbortError("ISOLATION_GUARD_BLOCKED", "禁止混用真实卷与测试卷。")
    require_real_windows(matched_target_vol)
    fingerprint_volume(matched_target_vol)
    try:
        existing = _existing_parent(target)
        with pin_directory(existing, real=not matched_target_vol.get("is_virtual_test")):
            safe_path(target, missing_ok=True).mkdir(parents=True, exist_ok=True)
        safe_path(target)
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
    same_phys = not src_phys or not tgt_phys or "unknown" in src_phys or "unknown" in tgt_phys or src_phys == tgt_phys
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
        if bool(source_volume.get("is_virtual_test")) != bool(v.get("is_virtual_test")):
            continue
        if not v.get("is_virtual_test") and not v.get("identity_verified"):
            continue
        tgt_phys = v.get("physical_disk_id", "")
        diff_phys = bool(src_phys and tgt_phys and "unknown" not in src_phys and "unknown" not in tgt_phys and tgt_phys != src_phys)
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
    allow_real_volume_write: bool = False,
) -> Dict[str, Any]:
    """创建可离线解压的 ZIP 或 7z 压缩备份包，写入完整元数据清单（原路径、卷身份、大小、mtime、SHA-256），
    并在创建后立即逐项开包重算校验值，确保归档 100% 完整且与待处理源文件字节级一致。"""
    fmt = archive_format.lower().strip()
    if fmt not in ("zip", "7z"):
        raise ValueError(f"不支持的归档格式：{archive_format}（仅支持 zip 或 7z）")

    real = not source_volume.get("is_virtual_test", False)
    if real and not allow_real_volume_write:
        raise SafetyAbortError("ISOLATION_GUARD_BLOCKED", "正式备份需要明确授权的预览。")
    require_real_windows(source_volume)
    source_fingerprint = fingerprint_volume(source_volume)
    if real and password and fmt == "7z":
        raise SafetyAbortError("ENCRYPTION_UNAVAILABLE", "正式加密 7z 尚未验证安全密码传递，暂不执行。")
    aes_zip = fmt == "zip" and bool(password)
    if aes_zip:
        try:
            import pyzipper
        except ImportError:
            raise SafetyAbortError("ENCRYPTION_UNAVAILABLE", "缺少安全 AES ZIP 组件，未执行备份。")
    seven_zip = find_7zip_binary(bundled_dir)
    if fmt == "7z" and not seven_zip:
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

    root = safe_path(source_volume["mount_point"])
    target_dir = safe_path(target_dir, missing_ok=True)
    known_backup_roots = {Path(b["archive_path"]).parent for b in db.list_backups()}
    seen_sources = set()
    for idx, item in enumerate(file_entries):
        raw = Path(item["abs_path"])
        src_path = safe_path(raw, root)
        rel_path = src_path.relative_to(root).as_posix()
        if src_path in seen_sources:
            continue
        seen_sources.add(src_path)
        if src_path.is_relative_to(target_dir) or any(src_path.is_relative_to(x) for x in known_backup_roots):
            raise SafetyAbortError("BACKUP_RECURSION", "备份源不能包含任何备份仓中的文件。")
        if is_file_locked(src_path):
            skipped_items.append({"path": str(src_path), "reason": "文件已占用，无法安全读取"})
            continue
        try:
            with pin_directory(src_path.parent, real=real):
                stamp = file_state(src_path, root, destructive=(backup_kind == "pre_cleanup"))
            check_stamp(stamp, item)
            fsize, mtime_ns, sha256_hex = stamp["size_bytes"], stamp["mtime_ns"], stamp["sha256"]
            mtime = mtime_ns / 1_000_000_000
        except OSError as exc:
            skipped_items.append({"path": str(src_path), "reason": "读取失败"})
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
                **stamp,
            }
        )
        total_source_bytes += fsize

    if skipped_items and backup_kind == "pre_cleanup" and manifest_items:
        raise SafetyAbortError("FILE_LOCKED", "清理批次中存在未能备份的文件，全部原件保留。", {"skipped": skipped_items})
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

    if avoid_duplicate_backup and not real:
        for existing in db.list_backups(volume_id=source_volume["volume_id"]):
            if existing["status"] != "active" or bool(existing["encrypted"]) != bool(password):
                continue
            if existing["archive_format"] != fmt or existing.get("backup_kind") != backup_kind:
                continue
            if existing.get("expires_at") is not None and float(existing["expires_at"]) <= time.time():
                continue
            if Path(existing["archive_path"]).parent != target_dir:
                continue
            mpath = Path(existing["manifest_path"])
            apath = Path(existing["archive_path"])
            if mpath.exists() and apath.exists():
                try:
                    old_m = json.loads(mpath.read_text(encoding="utf-8"))
                    old_sig = _content_signature(old_m.get("files", []))
                    if old_sig == content_sig and old_m.get("batch_content_signature") == content_sig:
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

    target_dir=safe_path(target_dir)
    target_volume=min((v for v in all_volumes if target_dir.is_relative_to(Path(v["mount_point"]))),
                      key=lambda v:len(Path(v["mount_point"]).parts))
    target_fingerprint=fingerprint_volume(target_volume)
    target_identity=directory_identity(target_dir)
    with pin_directory(target_dir,real=real), tempfile.TemporaryDirectory(prefix=".dt-stage-",dir=target_dir) as target_tmp:
        temp_target=Path(target_tmp)
        now = time.time()
        ts_str = time.strftime("%Y%m%d_%H%M%S", time.localtime(now))
        backup_id = f"bkp-{ts_str}-{uuid.uuid4().hex[:6]}"
        archive_filename = f"{backup_id}.{fmt}"
        manifest_filename = f"{backup_id}.manifest.json"
        final_archive = target_dir / archive_filename
        final_manifest = target_dir / manifest_filename
        archive_path = temp_target / archive_filename
        manifest_path = temp_target / manifest_filename
        if os.path.lexists(final_archive) or os.path.lexists(final_manifest):
            raise SafetyAbortError("UNSAFE_TARGET", "备份文件名发生冲突，未覆盖任何文件。")

        manifest_doc = {
            "schema": "disktrace.backup.manifest.v1",
            "app_version": "1.1.0",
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
                "fingerprint": source_fingerprint,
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
            if fmt == "zip":
                comp_method = zipfile.ZIP_STORED if clamped_level == 0 else zipfile.ZIP_DEFLATED
                zclass = pyzipper.AESZipFile if aes_zip else zipfile.ZipFile
                with zclass(archive_path, mode="x", compression=comp_method,
                            compresslevel=clamped_level if comp_method == zipfile.ZIP_DEFLATED else None) as zf:
                    if aes_zip:
                        zf.setpassword(password.encode("utf-8"))
                        zf.setencryption(pyzipper.WZ_AES, nbits=256)
                    zf.writestr("DISKTRACE_MANIFEST.json", manifest_bytes)
                    for m in manifest_items:
                        src = safe_path(m["orig_abs_path"], root)
                        with pin_directory(src.parent, real=real):
                            check_stamp(file_state(src, root), m)
                            zf.write(src, arcname=m["arcname"])
            else:
                # 使用 7-Zip 构建标准 .7z 或 AES-256 加密 .zip / .7z（常规 7-Zip / WinRAR / Bandizip 均可直接离线打开）
                with tempfile.TemporaryDirectory(prefix="dt_stage_") as stage_tmp:
                    stage_root = Path(stage_tmp)
                    (stage_root / "DISKTRACE_MANIFEST.json").write_bytes(manifest_bytes)
                    for m in manifest_items:
                        dest_f = stage_root / Path(m["arcname"])
                        dest_f.parent.mkdir(parents=True, exist_ok=True)
                        src = safe_path(m["orig_abs_path"], root)
                        with pin_directory(src.parent, real=real):
                            check_stamp(file_state(src, root), m)
                            shutil.copy2(src, dest_f)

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
                            f"7-Zip 创建归档失败 (code={proc.returncode})",
                        )

            with manifest_path.open("xb") as fp:
                fp.write(manifest_bytes)
                fp.flush()
                os.fsync(fp.fileno())
        except SafetyAbortError:
            if archive_path.exists():
                archive_path.unlink(missing_ok=True)
            raise
        except Exception as exc:
            if archive_path.exists():
                archive_path.unlink(missing_ok=True)
            raise SafetyAbortError("ARCHIVE_CREATE_FAILED", "创建备份归档失败，未清理任何源文件。") from exc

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

        # Atomic no-clobber installation on the same filesystem. A failure in
        # either installation leaves all sources unchanged; never unlink any
        # path we did not exclusively create.
        if (fingerprint_volume(source_volume) != source_fingerprint or
            fingerprint_volume(target_volume) != target_fingerprint or directory_identity(target_dir)!=target_identity):
            raise SafetyAbortError("IDENTITY_CHANGED","备份期间源卷或目标卷身份变化。")
        if os.name=="nt":
            os.rename(archive_path,final_archive)
            os.rename(manifest_path,final_manifest)
        else:
            os.link(archive_path,final_archive)
            os.link(manifest_path,final_manifest)
        backup_rec["archive_path"]=str(final_archive)
        backup_rec["manifest_path"]=str(final_manifest)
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
        out["target_fingerprint"] = target_fingerprint
        out["target_volume_id"] = target_volume["volume_id"]
        out["target_identity"] = target_identity
        return out


def _content_signature(files: list[dict[str, Any]]) -> str:
    return hashlib.sha256(json.dumps(
        sorted((m["orig_abs_path"],int(m["size_bytes"]),m["sha256"]) for m in files),
        ensure_ascii=False,
    ).encode("utf-8")).hexdigest()


def _read_manifest(backup_rec: dict[str, Any]) -> tuple[bytes, dict[str, Any]]:
    try:
        return _validated_manifest(backup_rec)
    except (ValueError, TypeError, AttributeError, KeyError, OverflowError, RecursionError) as exc:
        raise SafetyAbortError("MANIFEST_CORRUPT", "备份清单损坏或内容不完整。请检查同名清单文件。") from exc
    except OSError as exc:
        raise SafetyAbortError("MANIFEST_UNAVAILABLE", "无法读取备份清单，请检查设备状态和文件权限。") from exc


def _validated_manifest(backup_rec: dict[str, Any]) -> tuple[bytes, dict[str, Any]]:
    apath = safe_path(backup_rec["archive_path"])
    mpath = safe_path(backup_rec["manifest_path"])
    if apath.parent != mpath.parent or apath.name != f"{backup_rec['backup_id']}.{backup_rec['archive_format']}" or mpath.name != f"{backup_rec['backup_id']}.manifest.json":
        raise SafetyAbortError("MANIFEST_CORRUPT", "备份归档与清单路径不一致。")
    if mpath.stat().st_size > 64 * 1024 * 1024:
        raise SafetyAbortError("MANIFEST_CORRUPT", "备份清单异常过大。")
    raw = mpath.read_bytes()
    doc = json.loads(raw.decode("utf-8"))
    files = doc["files"]
    if (doc.get("schema") != "disktrace.backup.manifest.v1" or doc.get("backup_id") != backup_rec["backup_id"]
        or doc.get("archive_filename") != apath.name or doc.get("archive_format") != backup_rec["archive_format"]
        or doc.get("volume", {}).get("volume_id") != backup_rec["volume_id"]
        or doc.get("backup_kind")!=backup_rec.get("backup_kind")
        or bool(doc.get("encrypted"))!=bool(backup_rec.get("encrypted"))
        or not isinstance(files, list) or not files or len(files) != doc.get("file_count")
        or len(files) != int(backup_rec["file_count"])):
        raise SafetyAbortError("MANIFEST_CORRUPT", "备份清单结构、身份或文件计数不一致。")
    names, rels = set(), set()
    for m in files:
        arc = "/".join(safe_rel_parts(m["arcname"]))
        rel = "/".join(safe_rel_parts(m["rel_path"]))
        if (arc != m["arcname"] or not arc.startswith("files/") or arc.casefold() in names
            or rel.casefold() in rels or not re.fullmatch(r"[0-9a-f]{64}",m["sha256"])
            or int(m["size_bytes"]) < 0 or m["volume_id"] != backup_rec["volume_id"]):
            raise SafetyAbortError("MANIFEST_CORRUPT", "清单存在非法、重复或不一致的成员。")
        names.add(arc.casefold()); rels.add(rel.casefold())
    if _content_signature(files) != doc.get("batch_content_signature") or sum(int(x["size_bytes"]) for x in files) != int(backup_rec["source_bytes"]):
        raise SafetyAbortError("MANIFEST_CORRUPT", "清单内容摘要或文件容量不一致。")
    return raw, doc


@contextlib.contextmanager
def _zip_reader(apath: Path, encrypted: bool, password: str | None):
    if encrypted:
        try:
            import pyzipper
        except ImportError:
            raise SafetyAbortError("ENCRYPTION_UNAVAILABLE", "缺少安全 AES ZIP 组件。")
        with pyzipper.AESZipFile(apath, "r") as zf:
            zf.setpassword((password or "").encode("utf-8"))
            yield zf
    else:
        with zipfile.ZipFile(apath, "r") as zf:
            yield zf


def _sevenzip_read_member(exe: str, apath: Path, arc: str, password: str | None, output: Any) -> None:
    # Exact member selection, stream only; no general archive extraction.
    safe_rel_parts(arc)
    cmd = [exe,"x","-so","-spd","-y"]
    if password:
        # Retained solely for legacy sandbox fixtures; formal API rejects
        # encrypted 7z rather than putting passwords on process argv.
        cmd.append(f"-p{password}")
    cmd.extend(["--",str(apath),arc])
    with subprocess.Popen(cmd, stdin=subprocess.DEVNULL, stdout=output,
                          stderr=subprocess.DEVNULL) as proc:
        try:
            rc = proc.wait(timeout=180)
        except subprocess.TimeoutExpired:
            proc.kill(); proc.wait(); raise SafetyAbortError("EXTRACT_FAILED","7z 成员读取超时。")
        if rc:
            raise SafetyAbortError("EXTRACT_FAILED","7z 成员读取失败（密码错误或归档损坏）。")


def verify_backup_archive(
    backup_rec: Dict[str, Any],
    password: Optional[str] = None,
    bundled_dir: Optional[Path] = None,
    db: Optional[Any] = None,
) -> Dict[str, Any]:
    """Compare actual archive hash, embedded manifest and every member."""
    if not Path(backup_rec["archive_path"]).exists():
        return {"ok": False, "code":"ARCHIVE_MISSING","error":"归档不存在"}
    try:
        apath = safe_path(backup_rec["archive_path"])
        actual_sha = file_state(apath)["sha256"]
        if actual_sha != backup_rec.get("archive_sha256"):
            if db:
                db.update_backup(backup_rec["backup_id"], {"verified_status":"corrupted","status":"corrupted"})
            return {"ok":False,"code":"ARCHIVE_CORRUPTED","error":"归档 SHA-256 不一致"}
        raw, doc = _read_manifest(backup_rec)
        files = doc["files"]
        encrypted = bool(backup_rec["encrypted"])
        # Never forward an unrelated password from a previous UI operation to 7z.
        if not encrypted:
            password = None
        if encrypted and not password:
            return {"ok":False,"code":"PASSWORD_REQUIRED","error":"该备份需要密码。"}
        if backup_rec["archive_format"] == "zip":
            with _zip_reader(apath,encrypted,password) as zf:
                seen = [i.filename for i in zf.infolist()]
                expected = {"DISKTRACE_MANIFEST.json",*(m["arcname"] for m in files)}
                if len(seen) != len(expected) or set(seen) != expected:
                    raise SafetyAbortError("MANIFEST_CORRUPT","归档包含多余或重复成员。")
                if zf.read("DISKTRACE_MANIFEST.json") != raw:
                    raise SafetyAbortError("MANIFEST_CORRUPT","内部与侧车清单不一致。")
                for m in files:
                    info = zf.getinfo(m["arcname"])
                    if info.file_size != m["size_bytes"] or (getattr(info,"external_attr",0)>>16)&0o170000 == 0o120000:
                        raise SafetyAbortError("VERIFY_FAILED","归档成员大小不符或为链接。")
                    h=hashlib.sha256(); total=0
                    with zf.open(m["arcname"],"r") as fp:
                        for chunk in iter(lambda:fp.read(512*1024),b""):
                            h.update(chunk);total+=len(chunk)
                    if total != m["size_bytes"] or h.hexdigest()!=m["sha256"]:
                        raise SafetyAbortError("VERIFY_FAILED","归档成员内容不一致。")
        elif backup_rec["archive_format"] == "7z":
            exe = find_7zip_binary(bundled_dir)
            if not exe:
                raise SafetyAbortError("7ZIP_MISSING","未安装 7z。")
            # Never extract paths from an untrusted archive to the filesystem.
            with tempfile.TemporaryFile() as out:
                _sevenzip_read_member(exe,apath,"DISKTRACE_MANIFEST.json",password,out)
                out.seek(0)
                if out.read(len(raw)+1) != raw:
                    raise SafetyAbortError("MANIFEST_CORRUPT","内部与侧车清单不一致。")
            for m in files:
                with tempfile.TemporaryFile() as out:
                    _sevenzip_read_member(exe,apath,m["arcname"],password,out)
                    out.seek(0);h=hashlib.sha256();total=0
                    for chunk in iter(lambda:out.read(512*1024),b""):
                        h.update(chunk);total+=len(chunk)
                    if total!=m["size_bytes"] or h.hexdigest()!=m["sha256"]:
                        raise SafetyAbortError("VERIFY_FAILED","7z 成员内容不一致。")
        else:
            raise SafetyAbortError("VERIFY_FAILED","未知归档格式。")
        if file_state(apath)["sha256"] != actual_sha:
            raise SafetyAbortError("ARCHIVE_CORRUPTED","验证期间归档发生变化。")
    except Exception as exc:
        if db:
            db.update_backup(backup_rec["backup_id"], {"verified_status":"failed"})
        return {"ok":False,"code":getattr(exc,"code","VERIFY_FAILED"),
                "error":getattr(exc,"message","归档或清单校验失败。")}
    now=time.time()
    if db:
        db.update_backup(backup_rec["backup_id"],{"verified_status":"verified","verified_at":now,"status":"active"})
    return {"ok":True,"backup_id":backup_rec["backup_id"],"verified_files":len(files),
            "verified_bytes":sum(int(m["size_bytes"]) for m in files),"archive_sha256":actual_sha,"verified_at":now}


def browse_backup_contents(backup_rec: Dict[str, Any]) -> Dict[str, Any]:
    """浏览备份内的文件树与元数据清单"""
    _, doc = _read_manifest(backup_rec)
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

    real = not source_volume.get("is_virtual_test", False)
    require_real_windows(source_volume)
    initial_identity = fingerprint_volume(source_volume)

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
        if rule_id not in RULE_MAP:
            raise SafetyAbortError("RULE_REQUIRED", "未知清理规则。")
        policy = db.get_rule_policy(source_volume["volume_id"], rule_id, RULE_MAP[rule_id].default_min_age_days)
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
    vol_root = safe_path(source_volume["mount_point"])
    custom_protected = db.list_protected_paths()
    approved_targets = []
    blocked_protected = []
    seen = set()
    for item in candidate_files:
        raw_p = Path(item["abs_path"])
        try:
            p = safe_path(raw_p,vol_root)
        except SafetyAbortError as exc:
            if exc.code == "PATH_OUT_OF_BOUNDS" or real:
                raise
            blocked_protected.append({"path":str(raw_p),"reason":exc.message})
            continue
        if p in seen:
            continue
        seen.add(p)
        rel = p.relative_to(vol_root).as_posix()
        reason = check_protected_status(str(p),rel,custom_protected,backup_target_dir,real=real)
        if reason:
            blocked_protected.append({"path":str(p),"reason":reason});continue
        if mode == "whitelist_rule":
            _,_,cls,rid,_ = classify_file(str(p),rel,p.suffix,custom_protected,backup_target_dir,real=real)
            if cls != "whitelist_regenerable" or rid != rule_id or is_excluded(str(p),policy["excluded_paths"]):
                blocked_protected.append({"path":str(p),"reason":"未实时匹配指定白名单或命中排除"});continue
        if is_file_locked(p):
            raise SafetyAbortError("NO_ELIGIBLE_FILES","清理批次中有文件被占用，保留全部原件。")
        stamp = file_state(p,vol_root,destructive=True,with_hash=True)
        if mode == "whitelist_rule" and ((time.time()-stamp["mtime_ns"]/1e9)/86400 < int(policy["min_age_days"]) or stamp["size_bytes"] < int(policy["min_size_bytes"])):
            blocked_protected.append({"path":str(p),"reason":"当前文件不符合年龄或大小条件"});continue
        if real:
            check_stamp(stamp,item)
        approved_targets.append({"abs_path":str(p),"rel_path":rel,**stamp})
    if real and blocked_protected:
        raise SafetyAbortError("PREVIEW_INVALID","清理对象在预览后变化或命中安全规则，需重新预览。",{"blocked_protected":blocked_protected})
    if real:
        ensure_scope(db,source_volume,[i["abs_path"] for i in approved_targets])
        if rule_id and mode=="whitelist_rule":
            ensure_scope(db,source_volume,[i["abs_path"] for i in approved_targets],rule_id)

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
        allow_real_volume_write=allow_real_volume_write,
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

    # Recheck every immutable source and live authorization before the
    # commit. Windows deletion uses the same pinned handle that was hashed.
    backed_items = backup_result["manifest_items"]
    def pre_commit():
        if fingerprint_volume(source_volume) != initial_identity:
            raise SafetyAbortError("IDENTITY_CHANGED","源卷身份已改变。")
        current = db.get_registered_volume(source_volume["volume_id"])
        if not current or not current["write_authorized"]:
            raise SafetyAbortError("VOLUME_UNAUTHORIZED","卷授权已撤回。")
        if mode == "whitelist_rule":
            pol = db.get_rule_policy(source_volume["volume_id"],rule_id)
            if not pol["authorized"] or not pol["enabled"]:
                raise SafetyAbortError("RULE_UNAUTHORIZED","规则授权已撤回。")
        if real:
            ensure_scope(db,source_volume,[i["orig_abs_path"] for i in backed_items])
            if mode=="whitelist_rule":
                ensure_scope(db,source_volume,[i["orig_abs_path"] for i in backed_items],rule_id)
        if real:
            target=next((v for v in all_volumes if v["volume_id"]==backup_result.get("target_volume_id")),None)
            if not target or fingerprint_volume(target)!=backup_result["target_fingerprint"] or directory_identity(backup_target_dir)!=backup_result["target_identity"]:
                raise SafetyAbortError("IDENTITY_CHANGED","最终备份卷或目录身份改变，保留原件。")
        if not verify_backup_archive(backup_result,password=password,bundled_dir=bundled_dir)["ok"]:
            raise SafetyAbortError("ARCHIVE_CORRUPT_BEFORE_DELETE","最终备份核验失败，原文件保留。")
    with pin_read_file(Path(backup_result["archive_path"]),real=real), pin_read_file(Path(backup_result["manifest_path"]),real=real):
        deleted_files, skipped_at_delete = safe_delete_batch(backed_items,vol_root,real=real,pre_commit=pre_commit)
    gross_freed = sum(m["size_bytes"] for m in backed_items if m["orig_abs_path"] in deleted_files)
    skipped_at_delete = list(backup_result.get("skipped_items",[])) + skipped_at_delete

    # 计算净释放空间：若备份存储在同一物理磁盘（且并非复用旧备份包），必须扣除备份归档占用！
    backup_deduction = 0
    if backup_result.get("same_physical_disk") and not backup_result.get("reused_existing"):
        backup_deduction = int(backup_result["archive_bytes"]) + Path(backup_result["manifest_path"]).stat().st_size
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
        "ok": not skipped_at_delete,
        "partial_failure": bool(skipped_at_delete),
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
    with pin_read_file(Path(backup_rec["archive_path"]),real=allow_real_volume_write), pin_read_file(
        Path(backup_rec["manifest_path"]),real=allow_real_volume_write
    ):
        return _restore_from_backup_inner(db,backup_rec,all_volumes,selected_arcnames,custom_target_dir,
                                          conflict_policy,password,allow_real_volume_write,bundled_dir)


def _restore_from_backup_inner(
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

    if allow_real_volume_write and conflict_policy == "overwrite":
        raise SafetyAbortError("OVERWRITE_DISABLED", "正式恢复默认不覆盖，当前仅支持跳过或保留两份。")
    if conflict_policy not in ("skip","rename","overwrite"):
        raise SafetyAbortError("INVALID_POLICY","未知恢复冲突策略。")
    verify_res = verify_backup_archive(backup_rec, password=password, bundled_dir=bundled_dir, db=db)
    if not verify_res["ok"]:
        raise SafetyAbortError("RESTORE_VERIFY_FAILED", f"恢复前校验归档未通过：{verify_res['error']}", verify_res)

    _,manifest_doc = _read_manifest(backup_rec)
    manifest_files: List[Dict[str, Any]] = manifest_doc.get("files", [])
    vol_meta = manifest_doc.get("volume", {})
    orig_vol_id = vol_meta.get("volume_id")

    selected_set = set(selected_arcnames) if selected_arcnames is not None else None
    targets_to_restore = [
        mf for mf in manifest_files if (selected_set is None or mf["arcname"] in selected_set)
    ]
    if not targets_to_restore or (selected_set is not None and len(targets_to_restore) != len(selected_set)):
        raise SafetyAbortError("NO_FILES_SELECTED", "恢复文件选择为空或包含未知成员。")

    # 确定目标根基目录并核验卷身份与越界边界
    if custom_target_dir is not None:
        base_root = validate_write_target(custom_target_dir,real=allow_real_volume_write)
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
        base_root = safe_path(current_vol["mount_point"])
        if not current_vol.get("is_virtual_test"):
            require_real_windows(current_vol)
            if vol_meta.get("fingerprint") != fingerprint_volume(current_vol):
                raise SafetyAbortError("IDENTITY_CHANGED","备份源卷身份与当前卷不同。")

    matched = max((v for v in all_volumes if base_root.is_relative_to(Path(v["mount_point"]))),
                  key=lambda v:len(Path(v["mount_point"]).parts),default=None)
    if not matched or not matched.get("is_supported"):
        raise SafetyAbortError("TARGET_OFFLINE","目标卷不可访问。")
    real = not matched.get("is_virtual_test")
    if real:
        if not allow_real_volume_write: raise SafetyAbortError("ISOLATION_GUARD_BLOCKED","真实恢复需要确认。")
        require_real_windows(matched)
    target_fingerprint = fingerprint_volume(matched)

    def verify_destination() -> None:
        if fingerprint_volume(matched) != target_fingerprint:
            raise SafetyAbortError("IDENTITY_CHANGED", "恢复目标卷或目录身份已改变，已拒绝写入。")

    ancestor = _existing_parent(base_root)
    with pin_directory(ancestor,real=real):
        verify_destination()
        safe_path(base_root,missing_ok=True).mkdir(parents=True,exist_ok=True)

    with pin_directory(base_root,real=real):
        restored: List[Dict[str, Any]] = []
        skipped_conflicts: List[Dict[str, str]] = []
        failed_items: List[Dict[str, str]] = []

        fmt = backup_rec["archive_format"].lower()
        encrypted = bool(backup_rec.get("encrypted"))
        if not encrypted:
            password = None
        apath = Path(backup_rec["archive_path"])

        with tempfile.TemporaryDirectory(prefix="dt_restore_") as extract_tmp:
            tmp_root = Path(extract_tmp)
            if fmt == "zip":
                with _zip_reader(apath,encrypted,password) as zf:
                    for mf in targets_to_restore:
                        target = tmp_root / Path(*safe_rel_parts(mf["arcname"]))
                        target.parent.mkdir(parents=True,exist_ok=True)
                        with zf.open(mf["arcname"],"r") as src,target.open("xb") as out:
                            shutil.copyfileobj(src,out)
            else:
                seven_zip = find_7zip_binary(bundled_dir)
                for mf in targets_to_restore:
                    target=tmp_root / Path(*safe_rel_parts(mf["arcname"]))
                    target.parent.mkdir(parents=True,exist_ok=True)
                    with target.open("xb") as out:
                        _sevenzip_read_member(seven_zip,apath,mf["arcname"],password,out)

            for mf in targets_to_restore:
                rel_raw = mf.get("rel_path", "")
                # 防路径穿越越界检查（如果清单被恶意注入 ../../ 也能 100% 拦截）
                norm_parts = Path(rel_raw.replace("\\", "/")).parts
                if any(p == ".." or ":" in p for p in norm_parts) or Path(rel_raw).is_absolute():
                    failed_items.append(
                        {"arcname": mf["arcname"], "rel_path": rel_raw, "reason": "阻止路径越界 (Path Traversal Blocked)"}
                    )
                    continue

                try:
                    dest_path = safe_path(base_root / Path(*safe_rel_parts(rel_raw)),base_root,missing_ok=True)
                except SafetyAbortError as exc:
                    failed_items.append({"arcname":mf["arcname"],"rel_path":rel_raw,"reason":exc.message})
                    continue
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
                    if real:
                        validate_write_target(final_dest,real=True)
                        if any(final_dest.is_relative_to(Path(b["archive_path"]).parent) for b in db.list_backups()):
                            raise SafetyAbortError("UNSAFE_TARGET","不能将文件恢复至备份仓。")
                    anc = _existing_parent(final_dest.parent)
                    with pin_directory(anc,real=real):
                        verify_destination()
                        safe_path(final_dest.parent,base_root,missing_ok=True).mkdir(parents=True,exist_ok=True)
                    with pin_directory(final_dest.parent,real=real):
                        # Same-directory staging, then atomic no-clobber commit.
                        with tempfile.NamedTemporaryFile(dir=final_dest.parent, delete=False) as staging:
                            staged = Path(staging.name)
                        try:
                            shutil.copyfile(extracted_file, staged)
                            restored_sha = compute_full_sha256(staged)
                            if restored_sha != mf["sha256"]:
                                raise OSError("落盘后 SHA-256 校验不一致")
                            mtime_ns = int(mf["mtime_ns"]) if "mtime_ns" in mf else int(float(mf["mtime"]) * 1e9)
                            os.utime(staged, ns=(time.time_ns(), mtime_ns))
                            verify_destination()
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
                except (OSError,SafetyAbortError) as exc:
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
        if b.get("backup_kind") != "pre_cleanup":
            continue
        exp = b.get("expires_at")
        if exp is not None and float(exp) <= now:
            try:
                apath=safe_path(b["archive_path"])
                mpath=safe_path(b["manifest_path"])
                if apath.parent != mpath.parent or apath.name!=f"{b['backup_id']}.{b['archive_format']}" or mpath.name!=f"{b['backup_id']}.manifest.json":
                    continue
                # Purge only tool-created archive paths with consistent manifest.
                _read_manifest(b)
                apath.unlink()
                mpath.unlink()
            except (SafetyAbortError,OSError,ValueError,KeyError):
                continue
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
