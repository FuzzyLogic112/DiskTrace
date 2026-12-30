"""盘迹 DiskTrace V1.0 本地服务控制器与离线 API / 静态桌面界面服务器（纯本地 127.0.0.1，零遥测、零联网、零 AI）"""

from __future__ import annotations

import threading
import time
import uuid
from pathlib import Path
from typing import Any, Dict, List, Optional

from fastapi import FastAPI, HTTPException, Query
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field

from . import __app_name__, __version__
from .archiver import (
    SafetyAbortError,
    browse_backup_contents,
    create_verified_backup,
    execute_safe_cleanup,
    purge_expired_cleanup_backups,
    recommend_backup_directory,
    restore_from_backup,
    verify_backup_archive,
)
from .rules import is_excluded, BUILTIN_PROTECTED_PATTERNS, CLEANUP_RULES, RULE_MAP, build_explainable_recommendations
from .sandbox import provision_isolated_sandbox
from .scheduler import (
    build_task_scheduler_xml_preview,
    create_or_update_schedule,
    evaluate_and_run_due_schedules,
)
from .scanner import ScanTaskHandle, compare_snapshots_diff, find_exact_duplicates, scan_volume_readonly
from .storage import StorageDB
from .sysinfo import discover_system_volumes, find_7zip_binary, get_system_runtime_conditions


class DiskTraceEngine:
    def __init__(self, app_root: Path, state_dir: Optional[Path] = None, bundled_dir: Optional[Path] = None):
        self.app_root = Path(app_root).resolve()
        self.state_dir = Path(state_dir or (self.app_root / "isolated_state")).resolve()
        self.sandbox_dir = self.state_dir / "sandbox_volumes"
        self.bundled_dir = Path(bundled_dir or self.app_root).resolve()
        self.state_dir.mkdir(parents=True, exist_ok=True)
        self.db = StorageDB(self.state_dir / "disktrace_state.sqlite3")
        self.db.ensure_builtin_protected_paths(BUILTIN_PROTECTED_PATTERNS)

        # 默认初始化隔离测试沙箱卷（若尚未初始化），以便开箱即可在隔离样本中完整体验与验收
        if not self.db.list_virtual_volumes():
            provision_isolated_sandbox(self.sandbox_dir, self.db, reset=False)

        self.active_scans: Dict[str, ScanTaskHandle] = {}
        self._scan_lock = threading.Lock()
        self.schedule_lock = threading.Lock()

    def in_sandbox(self, path: Path) -> bool:
        root = self.sandbox_dir
        if root.resolve() != root.absolute():
            return False
        resolved = path.resolve()
        return any(resolved.is_relative_to(root / name) for name in ("vol_sys", "vol_data", "vol_usb", "vol_usb_stranger"))

    def get_backup_target_dir(self) -> Path:
        saved = self.db.get_setting("backup_target_dir")
        default_p = Path(saved) if saved else self.sandbox_dir / "vol_data" / "DiskTrace_Backups"
        if not self.in_sandbox(default_p):
            raise SafetyAbortError("ISOLATION_GUARD_BLOCKED", "备份目标须在隔离卷内。")
        return default_p

    def list_all_volumes(self) -> List[Dict[str, Any]]:
        vvols = self.db.list_virtual_volumes()
        cdirs = self.db.list_custom_dirs()
        discovered = [v.to_dict() for v in discover_system_volumes(virtual_volumes=vvols, custom_dirs=cdirs)]
        synced = self.db.sync_discovered_volumes(discovered)
        for v in synced:
            if v.get("is_virtual_test") and not self.in_sandbox(Path(v["mount_point"])):
                v["is_virtual_test"] = False
                v["write_authorized"] = False
            latest = self.db.get_latest_snapshot(v["volume_id"])
            v["latest_snapshot"] = latest
            v["stats"] = self.db.get_cleanup_statistics(v["volume_id"])
        return synced

    def get_volume_or_404(self, volume_id: str) -> Dict[str, Any]:
        for v in self.list_all_volumes():
            if v["volume_id"] == volume_id:
                return v
        raise HTTPException(status_code=404, detail=f"未找到卷：{volume_id}")


# ==================== 请求模型 ====================
class CustomDirRequest(BaseModel):
    path: str
    alias: str = "自选目录"
    label: str = ""
    is_virtual_test: bool = False


class ScanStartRequest(BaseModel):
    volume_id: str
    async_mode: bool = True
    max_files_limit: int = 50000
    note: str = ""


class VolumeAuthRequest(BaseModel):
    volume_id: str
    authorized: bool


class RulePolicyUpdateRequest(BaseModel):
    volume_id: str
    rule_id: str
    mark_previewed: Optional[bool] = None
    authorized: Optional[bool] = None
    enabled: Optional[bool] = None
    min_age_days: Optional[int] = None
    min_size_bytes: Optional[int] = None
    excluded_paths: Optional[List[str]] = None


class ProtectedPathRequest(BaseModel):
    path_pattern: str
    reason: str = "用户手动添加保护项"


class DuplicateScanRequest(BaseModel):
    volume_ids: List[str]
    min_size_bytes: int = 1024


class ManualBackupRequest(BaseModel):
    volume_id: str
    file_paths: List[str]
    target_dir: Optional[str] = None
    archive_format: str = "zip"
    compression_level: int = 5
    password: Optional[str] = None
    retention_days: int = 30
    important_locked: bool = False
    note: str = ""


class CleanupExecuteRequest(BaseModel):
    volume_id: str
    mode: str = "whitelist_rule"  # whitelist_rule | manual_confirmed_items
    rule_id: Optional[str] = None
    file_paths: Optional[List[str]] = None
    explicit_user_confirm: bool = False
    target_dir: Optional[str] = None
    archive_format: str = "zip"
    compression_level: int = 5
    password: Optional[str] = None
    retention_days: int = 30


class RestoreRequest(BaseModel):
    backup_id: str
    selected_arcnames: Optional[List[str]] = None
    custom_target_dir: Optional[str] = None
    conflict_policy: str = "skip"
    password: Optional[str] = None


class VerifyBackupRequest(BaseModel):
    backup_id: str
    password: Optional[str] = None


class BackupLockUpdateRequest(BaseModel):
    backup_id: str
    important_locked: bool


class ScheduleUpsertRequest(BaseModel):
    schedule_id: Optional[str] = None
    volume_id: str
    task_kind: str = "cleanup"  # cleanup | backup
    cadence: str = "weekly"  # daily | weekly | monthly
    time_hhmm: str = "03:00"
    weekday: int = 0
    monthday: int = 1
    rule_ids: List[str] = Field(default_factory=list)
    source_paths: List[str] = Field(default_factory=list)
    backup_format: str = "zip"
    min_reclaim_bytes: int = 65536
    require_idle_sec: int = 180
    pause_on_battery: bool = True
    pause_on_game: bool = True
    missed_policy: str = "run_on_next_check"
    enabled: bool = True
    paused: bool = False


class SandboxDrillRequest(BaseModel):
    drill: str  # reset | add_growth | drift_usb_letter | swap_new_usb_same_letter | unplug_usb | replug_usb | low_space_target | normal_space_target


def create_app(engine: DiskTraceEngine, static_dir: Optional[Path] = None) -> FastAPI:
    app = FastAPI(title=__app_name__, version=__version__, docs_url=None, redoc_url=None)

    @app.exception_handler(SafetyAbortError)
    async def handle_safety_abort(_req: Any, exc: SafetyAbortError) -> JSONResponse:
        return JSONResponse(
            status_code=400,
            content={"ok": False, "code": exc.code, "error": exc.message, "details": exc.details},
        )

    @app.get("/api/overview")
    def api_overview() -> Dict[str, Any]:
        volumes = engine.list_all_volumes()
        backups = engine.db.list_backups()
        schedules = engine.db.list_schedules()
        stats = engine.db.get_cleanup_statistics()
        conds = get_system_runtime_conditions()
        seven_zip = find_7zip_binary(engine.bundled_dir)

        phys_groups: Dict[str, Dict[str, Any]] = {}
        for v in volumes:
            pid = v["physical_disk_id"]
            grp = phys_groups.setdefault(
                pid,
                {
                    "physical_disk_id": pid,
                    "model": v["physical_disk_model"],
                    "bus_type": v["physical_bus_type"],
                    "media_type": v["physical_media_type"],
                    "volumes": [],
                },
            )
            grp["volumes"].append(v["volume_id"])

        return {
            "app_name": __app_name__,
            "version": __version__,
            "offline_mode": True,
            "ai_enabled": False,
            "isolation_real_disk_guard": True,
            "seven_zip_available": bool(seven_zip),
            "seven_zip_path": seven_zip or "",
            "backup_target_dir": str(engine.get_backup_target_dir()),
            "runtime_conditions": conds,
            "volumes": volumes,
            "physical_disks": list(phys_groups.values()),
            "stats": stats,
            "backup_summary": {
                "total_count": len(backups),
                "active_count": sum(1 for b in backups if b["status"] == "active"),
                "important_locked_count": sum(1 for b in backups if b["important_locked"] and b["status"] == "active"),
                "expired_count": sum(1 for b in backups if b["is_expired"]),
                "due_soon_count": sum(1 for b in backups if b["due_soon"]),
            },
            "schedule_count": len(schedules),
            "recent_logs": engine.db.list_logs(limit=40),
        }

    @app.post("/api/custom-dirs")
    def api_add_custom_dir(req: CustomDirRequest) -> Dict[str, Any]:
        p = Path(req.path)
        if not p.exists() or not p.is_dir():
            raise HTTPException(status_code=400, detail=f"目录不存在或不可访问：{req.path}")
        is_in_sandbox = engine.in_sandbox(p)
        did = f"cdir-{uuid.uuid4().hex[:8]}"
        engine.db.add_custom_dir(
            did,
            str(p.resolve()),
            req.alias or p.name,
            req.label or f"指定目录 · {p.name}",
            is_virtual_test=is_in_sandbox,
        )
        return {"ok": True, "dir_id": did, "volumes": engine.list_all_volumes()}

    @app.delete("/api/custom-dirs/{dir_id}")
    def api_remove_custom_dir(dir_id: str) -> Dict[str, Any]:
        engine.db.remove_custom_dir(dir_id)
        return {"ok": True}

    # ---------------- 扫描、进度与取消 ----------------
    @app.post("/api/scan/start")
    def api_start_scan(req: ScanStartRequest) -> Dict[str, Any]:
        vol = engine.get_volume_or_404(req.volume_id)
        bkp_dir = engine.get_backup_target_dir()
        if not req.async_mode:
            snap = scan_volume_readonly(
                vol, engine.db, backup_root_dir=bkp_dir, max_files_limit=req.max_files_limit, note=req.note
            )
            return {"ok": True, "mode": "sync", "snapshot": snap}

        task_id = f"scan-{uuid.uuid4().hex[:8]}"
        handle = ScanTaskHandle(task_id, vol["volume_id"])
        with engine._scan_lock:
            engine.active_scans[task_id] = handle

        def _worker() -> None:
            try:
                scan_volume_readonly(
                    vol,
                    engine.db,
                    backup_root_dir=bkp_dir,
                    handle=handle,
                    max_files_limit=req.max_files_limit,
                    note=req.note,
                )
            except Exception as exc:
                handle.status = "failed"
                handle.error = str(exc)
                handle.finished_at = time.time()

        threading.Thread(target=_worker, daemon=True).start()
        return {"ok": True, "mode": "async", "task": handle.to_dict()}

    @app.get("/api/scan/status/{task_id}")
    def api_scan_status(task_id: str) -> Dict[str, Any]:
        handle = engine.active_scans.get(task_id)
        if not handle:
            raise HTTPException(status_code=404, detail="扫描任务不存在")
        return handle.to_dict()

    @app.post("/api/scan/cancel/{task_id}")
    def api_scan_cancel(task_id: str) -> Dict[str, Any]:
        handle = engine.active_scans.get(task_id)
        if not handle:
            raise HTTPException(status_code=404, detail="扫描任务不存在")
        handle.cancel()
        return {"ok": True, "task": handle.to_dict()}

    # ---------------- 卷详情、快照差异时间线、大小文件筛选 ----------------
    @app.get("/api/volumes/{volume_id}/detail")
    def api_volume_detail(
        volume_id: str,
        min_size: Optional[int] = Query(None),
        max_size: Optional[int] = Query(None),
        ext: Optional[str] = Query(None),
        owner: Optional[str] = Query(None),
    ) -> Dict[str, Any]:
        vol = engine.get_volume_or_404(volume_id)
        snaps = engine.db.list_snapshots(volume_id=volume_id, limit=20)
        latest = snaps[0] if snaps else None
        prev = snaps[1] if len(snaps) > 1 else None

        files: List[Dict[str, Any]] = []
        all_latest_files: List[Dict[str, Any]] = []
        if latest:
            all_latest_files = engine.db.get_snapshot_files(latest["snapshot_id"], limit=50000)
            files = engine.db.get_snapshot_files(
                latest["snapshot_id"],
                min_size=min_size,
                max_size=max_size,
                ext_filter=ext,
                owner_filter=owner,
                limit=500,
            )

        diff = None
        if latest and prev:
            diff = compare_snapshots_diff(
                engine.db,
                latest["snapshot_id"],
                prev["snapshot_id"],
                anomaly_threshold_bytes=256 * 1024 if vol.get("is_virtual_test") else 20 * 1024 * 1024,
            )

        recs = build_explainable_recommendations(
            vol,
            latest,
            prev,
            all_latest_files,
            engine.db,
            engine.db.list_protected_paths(),
            engine.get_backup_target_dir(),
        )
        all_vols = engine.list_all_volumes()
        bkp_rec = recommend_backup_directory(vol, all_vols, engine.get_backup_target_dir())

        return {
            "volume": vol,
            "snapshots": snaps,
            "latest_snapshot": latest,
            "diff_with_previous": diff,
            "filtered_files": files,
            "recommendations": recs,
            "backup_recommendation": bkp_rec,
            "schedules": engine.db.list_schedules(volume_id=volume_id),
        }

    @app.get("/api/snapshots/diff")
    def api_snapshots_diff(newer_id: str, older_id: str) -> Dict[str, Any]:
        return compare_snapshots_diff(engine.db, newer_id, older_id, anomaly_threshold_bytes=256 * 1024)

    # ---------------- 跨盘查重 ----------------
    @app.post("/api/duplicates/scan")
    def api_duplicates_scan(req: DuplicateScanRequest) -> Dict[str, Any]:
        vids = req.volume_ids or [v["volume_id"] for v in engine.list_all_volumes() if v.get("is_virtual_test")]
        return find_exact_duplicates(engine.db, vids, min_size_bytes=req.min_size_bytes)

    # ---------------- 保护名单、先预览再按卷按规则授权 ----------------
    @app.get("/api/protection")
    def api_get_protection() -> Dict[str, Any]:
        return {
            "protected_paths": engine.db.list_protected_paths(),
            "rules_catalog": [r.to_dict() for r in CLEANUP_RULES],
            "backup_target_dir": str(engine.get_backup_target_dir()),
        }

    @app.post("/api/protection/paths")
    def api_add_protected_path(req: ProtectedPathRequest) -> Dict[str, Any]:
        if not req.path_pattern.strip():
            raise HTTPException(status_code=400, detail="保护路径或匹配模式不能为空")
        engine.db.add_protected_path(req.path_pattern, req.reason)
        engine.db.add_log("auth", "ok", f"新增自定义保护路径/模式：{req.path_pattern}")
        return {"ok": True, "protected_paths": engine.db.list_protected_paths()}

    @app.delete("/api/protection/paths/{item_id}")
    def api_delete_protected_path(item_id: int) -> Dict[str, Any]:
        removed = engine.db.remove_protected_path(item_id)
        if not removed:
            raise HTTPException(status_code=400, detail="内置核心安全保护红线不可删除，仅可移除自定义保护项")
        return {"ok": True, "protected_paths": engine.db.list_protected_paths()}

    @app.post("/api/volumes/authorize")
    def api_authorize_volume(req: VolumeAuthRequest) -> Dict[str, Any]:
        vol = engine.get_volume_or_404(req.volume_id)
        if req.authorized and not vol.get("is_virtual_test", False):
            raise SafetyAbortError(
                "ISOLATION_GUARD_BLOCKED",
                f"隔离保护：卷 [{vol['label']}] ({vol['drive_letter']}) 是本机真实物理卷，验收模式下强制锁定为只读，请在隔离测试卷 (S: / T: / U:) 上验证授权与清理。",
            )
        engine.db.set_volume_authorization(req.volume_id, req.authorized)
        engine.db.add_log(
            "auth",
            "ok",
            f"卷 [{vol['label']}] ({vol['drive_letter']}) 写授权已{'开通' if req.authorized else '撤回为默认只读'}。",
            volume_id=req.volume_id,
        )
        return {"ok": True, "volume": engine.get_volume_or_404(req.volume_id)}

    @app.post("/api/rules/policy")
    def api_update_rule_policy(req: RulePolicyUpdateRequest) -> Dict[str, Any]:
        vol = engine.get_volume_or_404(req.volume_id)
        rule = RULE_MAP.get(req.rule_id)
        if not rule:
            raise HTTPException(status_code=404, detail=f"未知规则：{req.rule_id}")

        cur = engine.db.get_rule_policy(req.volume_id, req.rule_id, default_age_days=rule.default_min_age_days)
        updates: Dict[str, Any] = {}
        now = time.time()

        if req.mark_previewed:
            updates["previewed"] = True
            updates["previewed_at"] = now
            engine.db.add_log("preview", "ok", f"已完成规则 [{rule.title}] 在卷 {vol['drive_letter']} 上的明细预览。", volume_id=req.volume_id)

        if req.authorized is not None:
            if req.authorized and not (cur["previewed"] or req.mark_previewed):
                raise SafetyAbortError(
                    "PREVIEW_REQUIRED",
                    f"必须先预览规则 [{rule.title}] 的待处理路径明细，确认无误后才能开通清理授权。",
                )
            updates["authorized"] = bool(req.authorized)
            updates["authorized_at"] = now if req.authorized else None
            engine.db.add_log(
                "auth",
                "ok",
                f"规则 [{rule.title}] 在卷 {vol['drive_letter']} 上已{'授权开通' if req.authorized else '撤销授权'}。",
                volume_id=req.volume_id,
            )

        if req.enabled is not None:
            updates["enabled"] = bool(req.enabled)
        if req.min_age_days is not None:
            updates["min_age_days"] = max(0, int(req.min_age_days))
        if req.min_size_bytes is not None:
            updates["min_size_bytes"] = max(0, int(req.min_size_bytes))
        if req.excluded_paths is not None:
            updates["excluded_paths"] = req.excluded_paths

        updated = engine.db.upsert_rule_policy(
            req.volume_id, req.rule_id, updates, default_age_days=rule.default_min_age_days
        )
        return {"ok": True, "policy": updated}

    # ---------------- 备份、安全清理、备份中心与离线可解恢复 ----------------
    @app.get("/api/backups")
    def api_list_backups(volume_id: Optional[str] = None) -> Dict[str, Any]:
        all_b = engine.db.list_backups(volume_id=volume_id)
        return {
            "backup_target_dir": str(engine.get_backup_target_dir()),
            "important_locked": [b for b in all_b if b["important_locked"] and b["status"] == "active"],
            "regular_cleanup_and_manual": [b for b in all_b if not b["important_locked"] and b["status"] == "active"],
            "expired_or_archived": [b for b in all_b if b["status"] != "active" or b["is_expired"]],
            "all": all_b,
        }

    @app.get("/api/backups/{backup_id}/browse")
    def api_browse_backup(backup_id: str) -> Dict[str, Any]:
        rec = engine.db.get_backup(backup_id)
        if not rec:
            raise HTTPException(status_code=404, detail="备份不存在")
        return browse_backup_contents(rec)

    @app.post("/api/backups/manual")
    def api_create_manual_backup(req: ManualBackupRequest) -> Dict[str, Any]:
        vol = engine.get_volume_or_404(req.volume_id)
        all_vols = engine.list_all_volumes()
        vol_root = Path(vol["mount_point"]).resolve()
        entries = []
        for fp in req.file_paths:
            p = Path(fp).resolve()
            try:
                rel = str(p.relative_to(vol_root)).replace("\\", "/")
            except ValueError:
                raise HTTPException(status_code=400, detail="所选文件不属于当前卷")
            entries.append({"abs_path": str(p), "rel_path": rel})

        tdir = Path(req.target_dir) if req.target_dir else engine.get_backup_target_dir()
        if not engine.in_sandbox(tdir):
            raise SafetyAbortError("ISOLATION_GUARD_BLOCKED", "备份目标须在隔离卷内。")
        res = create_verified_backup(
            db=engine.db,
            source_volume=vol,
            all_volumes=all_vols,
            file_entries=entries,
            target_dir=tdir,
            backup_kind="manual",
            archive_format=req.archive_format,
            compression_level=req.compression_level,
            password=req.password or None,
            retention_days=req.retention_days,
            important_locked=req.important_locked,
            bundled_dir=engine.bundled_dir,
            avoid_duplicate_backup=False,
            note=req.note or "用户手动压缩备份",
        )
        return {"ok": True, "backup": res}

    @app.post("/api/backups/verify")
    def api_verify_backup(req: VerifyBackupRequest) -> Dict[str, Any]:
        rec = engine.db.get_backup(req.backup_id)
        if not rec:
            raise HTTPException(status_code=404, detail="备份记录不存在")
        return verify_backup_archive(rec, password=req.password or None, bundled_dir=engine.bundled_dir, db=engine.db)

    @app.post("/api/backups/lock")
    def api_lock_backup(req: BackupLockUpdateRequest) -> Dict[str, Any]:
        rec = engine.db.get_backup(req.backup_id)
        if not rec:
            raise HTTPException(status_code=404, detail="备份记录不存在")
        engine.db.update_backup(req.backup_id, {"important_locked": req.important_locked})
        engine.db.add_log(
            "backup",
            "ok",
            f"备份 [{req.backup_id}] 已{'设为重要永久锁定备份' if req.important_locked else '解除重要锁定，按保留期管理'}。",
            volume_id=rec["volume_id"],
        )
        return {"ok": True, "backup": engine.db.get_backup(req.backup_id)}

    @app.post("/api/backups/purge-expired")
    def api_purge_expired() -> Dict[str, Any]:
        return purge_expired_cleanup_backups(engine.db)

    @app.post("/api/cleanup/execute")
    def api_execute_cleanup(req: CleanupExecuteRequest) -> Dict[str, Any]:
        vol = engine.get_volume_or_404(req.volume_id)
        all_vols = engine.list_all_volumes()
        tdir = Path(req.target_dir) if req.target_dir else engine.get_backup_target_dir()
        if not engine.in_sandbox(tdir):
            raise SafetyAbortError("ISOLATION_GUARD_BLOCKED", "备份目标须在隔离卷内。")

        latest = engine.db.get_latest_snapshot(req.volume_id)
        if not latest:
            latest = scan_volume_readonly(vol, engine.db, backup_root_dir=tdir)
        snap_files = engine.db.get_snapshot_files(latest["snapshot_id"], limit=100000)

        candidates: List[Dict[str, Any]] = []
        if req.mode == "whitelist_rule":
            recs = build_explainable_recommendations(
                vol, latest, None, snap_files, engine.db, engine.db.list_protected_paths(), tdir
            )
            matched = next((r for r in recs if r["rule_id"] == req.rule_id), None)
            if not matched:
                raise HTTPException(status_code=404, detail="未找到对应清理建议项")
            pol = matched["policy"]
            now = time.time()
            excl = pol["excluded_paths"]
            for f in snap_files:
                if f.get("rule_id") != req.rule_id or f.get("safety_class") != "whitelist_regenerable":
                    continue
                if is_excluded(f["abs_path"], excl):
                    continue
                if (now - float(f["mtime"])) / 86400.0 < int(pol["min_age_days"]):
                    continue
                if int(f["size_bytes"]) < int(pol["min_size_bytes"]):
                    continue
                if req.file_paths and f["abs_path"] not in set(req.file_paths):
                    continue
                candidates.append(f)
        else:
            if not req.file_paths:
                raise HTTPException(status_code=400, detail="请勾选需要单独确认清理的文件")
            by_abs = {f["abs_path"]: f for f in snap_files}
            vol_root = Path(vol["mount_point"]).resolve()
            for fp in req.file_paths:
                if fp in by_abs:
                    candidates.append(by_abs[fp])
                else:
                    p = Path(fp).resolve()
                    rel = str(p.relative_to(vol_root)).replace("\\", "/")
                    candidates.append(
                        {"abs_path": str(p), "rel_path": rel, "size_bytes": p.stat().st_size if p.exists() else 0}
                    )

        res = execute_safe_cleanup(
            db=engine.db,
            source_volume=vol,
            all_volumes=all_vols,
            candidate_files=candidates,
            backup_target_dir=tdir,
            mode=req.mode,
            rule_id=req.rule_id,
            explicit_user_confirm=req.explicit_user_confirm,
            allow_real_volume_write=False,
            archive_format=req.archive_format,
            compression_level=req.compression_level,
            password=req.password or None,
            retention_days=req.retention_days,
            bundled_dir=engine.bundled_dir,
        )
        # 清理完成后自动刷新该卷只读快照，使界面排行与空间立即同步
        scan_volume_readonly(vol, engine.db, backup_root_dir=tdir, note="清理完成后自动刷新快照")
        return res

    @app.post("/api/backups/restore")
    def api_restore_backup(req: RestoreRequest) -> Dict[str, Any]:
        rec = engine.db.get_backup(req.backup_id)
        if not rec:
            raise HTTPException(status_code=404, detail="备份记录不存在")
        all_vols = engine.list_all_volumes()
        custom_dir = Path(req.custom_target_dir) if req.custom_target_dir else None
        if custom_dir is not None and not engine.in_sandbox(custom_dir):
            raise SafetyAbortError("ISOLATION_GUARD_BLOCKED", "自定义恢复位置须在隔离卷内。")
        res = restore_from_backup(
            db=engine.db,
            backup_rec=rec,
            all_volumes=all_vols,
            selected_arcnames=req.selected_arcnames,
            custom_target_dir=custom_dir,
            conflict_policy=req.conflict_policy,
            password=req.password or None,
            allow_real_volume_write=False,
            bundled_dir=engine.bundled_dir,
        )
        return res

    # ---------------- 日 / 周 / 月自动清理与定时备份调度 ----------------
    @app.get("/api/schedules")
    def api_list_schedules(volume_id: Optional[str] = None) -> Dict[str, Any]:
        items = engine.db.list_schedules(volume_id=volume_id)
        for it in items:
            it["task_scheduler_xml_preview"] = build_task_scheduler_xml_preview(it)
        return {"schedules": items}

    @app.post("/api/schedules")
    def api_upsert_schedule(req: ScheduleUpsertRequest) -> Dict[str, Any]:
        vol = engine.get_volume_or_404(req.volume_id)
        if not vol.get("is_virtual_test"):
            raise HTTPException(status_code=400, detail="验收版仅支持隔离卷计划")
        if req.task_kind == "cleanup" and not req.rule_ids:
            raise HTTPException(status_code=400, detail="请先选择清理规则")
        sched = create_or_update_schedule(
            db=engine.db,
            volume_id=req.volume_id,
            task_kind=req.task_kind,
            cadence=req.cadence,
            time_hhmm=req.time_hhmm,
            weekday=req.weekday,
            monthday=req.monthday,
            rule_ids=req.rule_ids,
            source_paths=req.source_paths,
            backup_format=req.backup_format,
            min_reclaim_bytes=req.min_reclaim_bytes,
            require_idle_sec=req.require_idle_sec,
            pause_on_battery=req.pause_on_battery,
            pause_on_game=req.pause_on_game,
            missed_policy=req.missed_policy,
            enabled=req.enabled,
            paused=req.paused,
            schedule_id=req.schedule_id,
        )
        return {"ok": True, "schedule": sched}

    @app.post("/api/schedules/{schedule_id}/toggle-pause")
    def api_toggle_schedule_pause(schedule_id: str) -> Dict[str, Any]:
        sched = engine.db.get_schedule(schedule_id)
        if not sched:
            raise HTTPException(status_code=404, detail="计划不存在")
        sched["paused"] = not sched["paused"]
        sched["last_message"] = "用户已手动暂停计划" if sched["paused"] else "用户已恢复计划排期"
        engine.db.upsert_schedule(sched)
        return {"ok": True, "schedule": engine.db.get_schedule(schedule_id)}

    @app.delete("/api/schedules/{schedule_id}")
    def api_delete_schedule(schedule_id: str) -> Dict[str, Any]:
        engine.db.delete_schedule(schedule_id)
        engine.db.add_log("schedule", "ok", f"已取消并移除定时计划 [{schedule_id}]。")
        return {"ok": True}

    @app.post("/api/schedules/run-due-check")
    def api_run_due_schedules() -> Dict[str, Any]:
        if not engine.schedule_lock.acquire(blocking=False):
            return {"ok": True, "reports": [], "busy": True}
        try:
            if not any(s["enabled"] and not s["paused"] and s["next_run_at"] <= time.time()
                       for s in engine.db.list_schedules()):
                return {"ok": True, "reports": []}
            volumes = [v for v in engine.list_all_volumes() if v.get("is_virtual_test")]
            reports = evaluate_and_run_due_schedules(
                db=engine.db, all_volumes=volumes,
                backup_target_dir=engine.get_backup_target_dir(),
                allow_real_volume_write=False, bundled_dir=engine.bundled_dir,
            )
            return {"ok": True, "reports": reports}
        finally:
            engine.schedule_lock.release()

    # ---------------- 隔离验收沙箱故障与场景演练台 ----------------
    @app.post("/api/sandbox/drill")
    def api_sandbox_drill(req: SandboxDrillRequest) -> Dict[str, Any]:
        d = req.drill
        if d == "reset":
            info = provision_isolated_sandbox(engine.sandbox_dir, engine.db, reset=True)
            return {"ok": True, "message": "已重置全部隔离测试沙箱卷与虚构样本。", "info": info}

        if d == "add_growth":
            # 在 S: 的 Temp/Logs 下注入突增文件以演示快照差异时间线与异常增长告警
            grow_f = engine.sandbox_dir / "vol_sys" / "AppData" / "Local" / "CrashDumps" / f"spike_{int(time.time())}.dmp"
            grow_f.parent.mkdir(parents=True, exist_ok=True)
            grow_f.write_bytes(b"ANOMALY_GROWTH_SPIKE_DUMP_" * 32000)
            old_ts = time.time() - 10 * 86400
            __import__("os").utime(grow_f, (old_ts, old_ts))
            return {"ok": True, "message": f"已在隔离卷 S: 注入 832 KB 突增崩溃转储样本 ({grow_f.name})，再次扫描即可查看快照增量与异常增长告警。"}

        vvols = {v["volume_id"]: v for v in engine.db.list_virtual_volumes()}
        usb = vvols.get("vvol-isolated-usb-03")
        data_vol = vvols.get("vvol-isolated-data-02")

        if d == "drift_usb_letter" and usb:
            new_letter = "W:" if usb["drive_letter"] == "U:" else "U:"
            usb["drive_letter"] = new_letter
            usb["online"] = 1
            engine.db.upsert_virtual_volume(usb)
            engine.list_all_volumes()
            return {"ok": True, "message": f"已模拟同一随身 U 盘发生盘符漂移（现为 {new_letter}），历史快照与卷身份保持连续。"}

        if d == "swap_new_usb_same_letter":
            new_usb_dir = engine.sandbox_dir / "vol_usb_stranger"
            new_usb_dir.mkdir(parents=True, exist_ok=True)
            (new_usb_dir / "Temp").mkdir(exist_ok=True)
            (new_usb_dir / "Temp" / "stranger_usb.tmp").write_bytes(b"STRANGER_USB_DATA_" * 4096)
            if usb:
                usb["online"] = 0
                engine.db.upsert_virtual_volume(usb)
            engine.db.upsert_virtual_volume(
                {
                    "volume_id": "vvol-isolated-usb-stranger-99",
                    "mount_point": str(new_usb_dir),
                    "drive_letter": "U:",
                    "label": "另一块陌生新 U 盘 (复用 U:)",
                    "serial_hex": "99887766",
                    "volume_guid": "Volume{stranger-usb-99887766}",
                    "physical_disk_id": "phys-sandbox-usb99",
                    "physical_disk_model": "Stranger USB Stick #99",
                    "is_removable": True,
                    "quota_bytes": 64 * 1024 * 1024,
                    "online": True,
                }
            )
            engine.list_all_volumes()
            return {"ok": True, "message": "已模拟拔出旧 U 盘并插入另一块陌生新 U 盘复用盘符 U: —— 系统已识别设备更换并强制重置为只读未授权！"}

        if d == "unplug_usb" and usb:
            usb["online"] = 0
            engine.db.upsert_virtual_volume(usb)
            return {"ok": True, "message": "已模拟拔出随身 U 盘（设备离线）。"}

        if d == "replug_usb" and usb:
            engine.db.delete_virtual_volume("vvol-isolated-usb-stranger-99")
            usb["online"] = 1
            usb["drive_letter"] = "U:"
            engine.db.upsert_virtual_volume(usb)
            return {"ok": True, "message": "已重新接入原随身 U 盘 (U:)。"}

        if d == "low_space_target" and data_vol:
            data_vol["free_bytes_override"] = 1024  # 仅剩 1 KB 可用空间
            engine.db.upsert_virtual_volume(data_vol)
            return {"ok": True, "message": "已模拟备份目标卷 T: 空间严重不足（仅剩 1 KB），此时触发清理将自动中止并保留全部源文件。"}

        if d == "normal_space_target" and data_vol:
            data_vol["free_bytes_override"] = None
            engine.db.upsert_virtual_volume(data_vol)
            return {"ok": True, "message": "已恢复备份目标卷 T: 正常充裕可用空间。"}

        raise HTTPException(status_code=400, detail=f"未知的沙箱演练动作：{d}")

    # ---------------- 前端静态桌面应用挂载 ----------------
    resolved_static = static_dir or (engine.app_root / "web" / "dist")
    if resolved_static.exists():
        assets_dir = resolved_static / "assets"
        if assets_dir.exists():
            app.mount("/assets", StaticFiles(directory=str(assets_dir)), name="assets")

        @app.get("/")
        def serve_index() -> FileResponse:
            return FileResponse(str(resolved_static / "index.html"))

    return app
