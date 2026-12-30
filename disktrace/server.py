"""盘迹 DiskTrace V1.0 本地服务控制器与离线 API / 静态桌面界面服务器（纯本地 127.0.0.1，零遥测、零联网、零 AI）"""

from __future__ import annotations

import contextlib
import hashlib
import json
import os
import secrets
import threading
import time
import uuid
from pathlib import Path
from typing import Any, Dict, List, Optional

from fastapi import FastAPI, HTTPException, Query, Request
from fastapi.responses import FileResponse, JSONResponse, RedirectResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field, StrictBool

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
from .rules import build_review_suggestions, check_protected_status, classify_file, is_excluded, BUILTIN_PROTECTED_PATTERNS, CLEANUP_RULES, RULE_MAP, build_explainable_recommendations
from .sandbox import provision_isolated_sandbox
from .scheduler import (
    build_task_scheduler_xml_preview,
    create_or_update_schedule,
    evaluate_and_run_due_schedules,
)
from .scanner import ScanTaskHandle, compare_snapshots_diff, find_exact_duplicates, scan_volume_readonly
from .storage import StorageDB
from .sysinfo import discover_system_volumes, find_7zip_binary, get_system_runtime_conditions, is_file_locked
from .safety import (safe_path, safe_rel_parts, capture_scope, file_state, check_stamp,
                     fingerprint_volume, directory_identity, ensure_scope, require_real_windows, validate_write_target)



class DiskTraceEngine:
    def __init__(self, app_root: Path, state_dir: Optional[Path] = None, bundled_dir: Optional[Path] = None,
                 mode: str = "sandbox", access_token: Optional[str] = None):
        if mode == "demo":
            mode = "sandbox"
        if mode not in ("formal","sandbox"):
            raise ValueError("Unknown operating mode")
        self.mode = mode
        self.access_token = access_token or secrets.token_urlsafe(32)
        self._previews: Dict[str, Dict[str, Any]] = {}
        self._preview_lock = threading.RLock()
        self._mutation_lock = threading.RLock()
        self.app_root = Path(app_root).resolve()
        self.state_dir = Path(state_dir or (self.app_root / ("isolated_state" if mode == "sandbox" else "formal_state"))).absolute()
        self.sandbox_dir = self.state_dir / "sandbox_volumes"
        safe_path(self.state_dir, missing_ok=True)
        self.bundled_dir = Path(bundled_dir or self.app_root).resolve()
        self.state_dir.mkdir(parents=True, exist_ok=True)
        self.db = StorageDB(self.state_dir / "disktrace_state.sqlite3")
        previous_mode=self.db.get_setting("run_mode")
        if previous_mode and previous_mode!=self.mode:
            raise SafetyAbortError("MODE_CONFLICT","正式与演练必须使用不同的状态目录。")
        if self.mode=="formal" and self.db.list_virtual_volumes():
            raise SafetyAbortError("MODE_CONFLICT","该状态目录属于旧版演练环境，正式模式拒绝载入。")
        self.db.set_setting("run_mode",self.mode)
        self.db.ensure_builtin_protected_paths(BUILTIN_PROTECTED_PATTERNS)

        # 默认初始化隔离测试沙箱卷（若尚未初始化），以便开箱即可在隔离样本中完整体验与验收
        if self.mode == "sandbox" and not self.db.list_virtual_volumes():
            safe_path(self.sandbox_dir,missing_ok=True)
            if self.sandbox_dir.exists() and any(self.sandbox_dir.iterdir()):
                raise SafetyAbortError("SANDBOX_OCCUPIED","演练目录已有未知内容，拒绝覆盖。")
            provision_isolated_sandbox(self.sandbox_dir,self.db,reset=False)

        self.active_scans: Dict[str, ScanTaskHandle] = {}
        self._scan_lock = threading.Lock()
        self.schedule_lock = threading.Lock()

    def in_sandbox(self, path: Path) -> bool:
        try:
            candidate = safe_path(path, missing_ok=True)
            root = safe_path(self.sandbox_dir)
            return any(candidate.is_relative_to(root / name) for name in
                       ("vol_sys","vol_data","vol_usb","vol_usb_stranger"))
        except SafetyAbortError:
            return False

    @contextlib.contextmanager
    def mutation(self):
        # Serialize all destructive operations and policy changes, including
        # across a native headless scheduler and an open desktop process.
        with self._mutation_lock:
            if self.mode == "formal":
                from .native_schedule import operation_lock
                with operation_lock(self.state_dir):
                    yield
            else:
                yield

    def get_backup_target_dir(self) -> Path:
        saved = self.db.get_setting("backup_target_dir")
        default = (self.sandbox_dir / "vol_data" / "DiskTrace_Backups"
                   if self.mode == "sandbox" else self.state_dir / "backups")
        return Path(saved) if saved else default

    def checked_target(self, requested: Optional[str], volumes: List[Dict[str,Any]]) -> Path:
        p = validate_write_target(requested or self.get_backup_target_dir(), real=self.mode=="formal")
        if self.mode == "sandbox":
            if not self.in_sandbox(p):
                raise SafetyAbortError("ISOLATION_GUARD_BLOCKED","备份目标必须位于隔离测试目录。")
        else:
            choices = [v for v in volumes if p.is_relative_to(Path(v["mount_point"])) and v.get("is_supported")]
            if not choices:
                raise SafetyAbortError("TARGET_OFFLINE","备份目标不在在线真实卷内。")
            # Prefer physical volume over nested scopes so a registered backup
            # folder itself remains a permissible dedicated target.
            vol = min(choices,key=lambda v:len(Path(v["mount_point"]).parts))
            require_real_windows(vol)
            fingerprint_volume(vol)
            if p == Path(p.anchor) or p == Path(vol["mount_point"]):
                raise SafetyAbortError("UNSAFE_TARGET","备份目标必须是专用子目录。")
            if p.is_relative_to(self.sandbox_dir):
                raise SafetyAbortError("ISOLATION_GUARD_BLOCKED","正式备份不能写入演练沙箱。")
            if check_protected_status(str(p / "__dt_probe__.tmp"),str((p / "__dt_probe__.tmp").relative_to(Path(vol["mount_point"]))),
                                      self.db.list_protected_paths(),real=True) and not (
                p == self.state_dir / "backups" or p.name.casefold().startswith(("disktrace_backups","disktrace-backups"))
            ):
                raise SafetyAbortError("UNSAFE_TARGET","备份目标命中保护规则，请选择独立备份目录。")
        return p

    def list_all_volumes(self) -> List[Dict[str, Any]]:
        sandbox = self.mode == "sandbox"
        vvols = [v for v in self.db.list_virtual_volumes() if self.in_sandbox(Path(v["mount_point"]))] if sandbox else []
        cdirs = [c for c in self.db.list_custom_dirs() if bool(c.get("is_virtual_test")) == sandbox
                 and (not sandbox or self.in_sandbox(Path(c["path"])))]
        discovered = [v.to_dict() for v in discover_system_volumes(
            virtual_volumes=vvols,custom_dirs=cdirs,include_real=not sandbox)]
        synced = self.db.sync_discovered_volumes(discovered)
        for v in synced:
            v["scope_paths"] = self.db.get_volume_scope(v["volume_id"])
            if not sandbox and v.get("write_authorized"):
                scope = self.db.get_authorization_scope(v["volume_id"])
                try:
                    if not scope or scope["fingerprint"] != fingerprint_volume(v):
                        raise SafetyAbortError("IDENTITY_CHANGED","设备变化")
                except SafetyAbortError:
                    self.db.set_volume_authorization(v["volume_id"],False)
                    v["write_authorized"] = False
                    v["scope_paths"] = []
            v["latest_snapshot"] = self.db.get_latest_snapshot(v["volume_id"])
            v["stats"] = self.db.get_cleanup_statistics(v["volume_id"])
        return synced

    def issue_preview(self, kind: str, intent: dict, **details) -> dict:
        token = secrets.token_urlsafe(32)
        now = time.time()
        rec = {"kind":kind,"intent":intent,"expires_at":now+600,**details}
        with self._preview_lock:
            self._previews = {k:v for k,v in self._previews.items() if v["expires_at"] > now}
            # Keep bounded in-memory sessions (never store password/token on disk).
            if len(self._previews) >= 24:
                self._previews.pop(next(iter(self._previews)))
            self._previews[token] = rec
        return {"ok":True,"confirmation_token":token,"expires_at":rec["expires_at"],**details}

    def take_preview(self, token: Optional[str], kind: str, *, consume: bool = False) -> dict:
        if not token:
            raise SafetyAbortError("PREVIEW_REQUIRED","必须先实际预览本次操作范围。")
        with self._preview_lock:
            p = self._previews.get(token)
            if not p or p["kind"] != kind or p["expires_at"] <= time.time():
                raise SafetyAbortError("PREVIEW_INVALID","预览凭证已过期、已使用或不适用本次操作。")
            if consume:
                del self._previews[token]
            return p

    def invalidate_previews(self, volume_id: Optional[str] = None):
        with self._preview_lock:
            self._previews={k:v for k,v in self._previews.items() if volume_id is not None and v.get("volume_id") != volume_id}

    def target_guard(self, path: Path, vols: List[Dict[str,Any]]) -> dict:
        existing = path
        while not existing.exists():
            if existing.parent == existing:
                raise SafetyAbortError("TARGET_OFFLINE", "目标盘不可访问，请重新连接后再试。")
            existing = existing.parent
        candidates=[v for v in vols if path.is_relative_to(Path(v["mount_point"]))]
        if not candidates:
            raise SafetyAbortError("TARGET_OFFLINE","目标卷未识别。")
        vol=min(candidates,key=lambda v:len(Path(v["mount_point"]).parts))
        if not vol.get("is_supported"):
            raise SafetyAbortError("TARGET_OFFLINE","目标卷已离线。")
        return {"volume_id":vol["volume_id"],"fingerprint":fingerprint_volume(vol),
                "parent":str(existing),"parent_identity":directory_identity(existing),"path":str(path)}

    def check_target_guard(self, guard: dict, volumes: List[Dict[str,Any]]) -> None:
        vol=next((v for v in volumes if v["volume_id"]==guard["volume_id"] and v.get("is_supported")),None)
        if not vol or fingerprint_volume(vol)!=guard["fingerprint"] or directory_identity(guard["parent"])!=guard["parent_identity"]:
            raise SafetyAbortError("IDENTITY_CHANGED","目标卷或备份目录身份发生变化。")
        safe_path(guard["path"],missing_ok=True)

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
    authorized: StrictBool
    preview_token: Optional[str] = None


class RulePolicyUpdateRequest(BaseModel):
    volume_id: str
    rule_id: str
    mark_previewed: Optional[bool] = None
    authorized: Optional[StrictBool] = None
    enabled: Optional[bool] = None
    min_age_days: Optional[int] = None
    min_size_bytes: Optional[int] = None
    excluded_paths: Optional[List[str]] = None
    preview_token: Optional[str] = None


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
    explicit_user_confirm: StrictBool = False
    confirmation_token: Optional[str] = None


class CleanupExecuteRequest(BaseModel):
    volume_id: str
    mode: str = "whitelist_rule"  # whitelist_rule | manual_confirmed_items
    rule_id: Optional[str] = None
    file_paths: Optional[List[str]] = None
    explicit_user_confirm: StrictBool = False
    target_dir: Optional[str] = None
    archive_format: str = "zip"
    compression_level: int = 5
    password: Optional[str] = None
    retention_days: int = 30
    confirmation_token: Optional[str] = None
    scope_paths: Optional[List[str]] = None


class RestoreRequest(BaseModel):
    backup_id: str
    selected_arcnames: Optional[List[str]] = None
    custom_target_dir: Optional[str] = None
    conflict_policy: str = "skip"
    password: Optional[str] = None
    explicit_user_confirm: StrictBool = False
    confirmation_token: Optional[str] = None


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


class BackupTargetRequest(BaseModel):
    target_dir: str
    confirmed: StrictBool = False


class AppearanceRequest(BaseModel):
    theme: str = "system"
    reduce_motion: bool = False
    scale: int = 100


class NativeEnableRequest(BaseModel):
    confirmed: StrictBool = False


class SandboxDrillRequest(BaseModel):
    drill: str  # reset | add_growth | drift_usb_letter | swap_new_usb_same_letter | unplug_usb | replug_usb | low_space_target | normal_space_target


def create_app(engine: DiskTraceEngine, static_dir: Optional[Path] = None) -> FastAPI:
    app = FastAPI(title=__app_name__, version=__version__, docs_url=None, redoc_url=None, openapi_url=None)

    @app.middleware("http")
    async def enforce_local_session(req: Request, call_next):
        # Sandbox can be invoked by automated tests; it never exposes formal
        # user data. Formal requests require a per-process random capability.
        if engine.mode == "formal":
            host=req.headers.get("host","")
            hostname=host.rsplit(":",1)[0] if ":" in host and not host.endswith("]") else host
            if hostname not in {"127.0.0.1","localhost","[::1]"}:
                return JSONResponse(status_code=403,content={"ok":False,"code":"HOST_DENIED"})
            from urllib.parse import urlsplit
            for header in ("origin","referer"):
                raw=req.headers.get(header)
                if raw and (urlsplit(raw).netloc != host or urlsplit(raw).scheme != req.url.scheme):
                    return JSONResponse(status_code=403,content={"ok":False,"code":"ORIGIN_DENIED"})
            # First navigation contains a one-time secret issued by the
            # native process, not exposed to JavaScript or persisted in logs.
            if req.method=="GET" and req.url.path=="/" and secrets.compare_digest(req.query_params.get("session",""),engine.access_token):
                response=RedirectResponse("/",status_code=303)
                response.set_cookie("disktrace_session",engine.access_token,httponly=True,samesite="strict",path="/")
                response.headers["Referrer-Policy"]="no-referrer"
                response.headers["Cache-Control"]="no-store"
                return response
            supplied=req.cookies.get("disktrace_session","") or req.headers.get("x-disktrace-token","")
            if not secrets.compare_digest(supplied,engine.access_token):
                return JSONResponse(status_code=401,content={"ok":False,"code":"SESSION_REQUIRED"})
        response=await call_next(req)
        response.headers["Cache-Control"]="no-store"
        response.headers["X-Content-Type-Options"]="nosniff"
        response.headers["Referrer-Policy"]="no-referrer"
        response.headers["X-Frame-Options"]="DENY"
        return response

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
            "mode": engine.mode,
            "isolation_real_disk_guard": engine.mode == "sandbox",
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
        p = safe_path(req.path)
        if not p.exists() or not p.is_dir():
            raise HTTPException(status_code=400, detail=f"目录不存在或不可访问：{req.path}")
        is_in_sandbox = engine.in_sandbox(p)
        if engine.mode == "sandbox" and not is_in_sandbox:
            raise SafetyAbortError("ISOLATION_GUARD_BLOCKED","演练模式仅能添加隔离样本目录。")
        if engine.mode == "formal" and is_in_sandbox:
            raise SafetyAbortError("ISOLATION_GUARD_BLOCKED","正式模式不载入演练样本。")
        did = f"cdir-{uuid.uuid4().hex[:8]}"
        engine.db.add_custom_dir(
            did,
            str(p),
            req.alias or p.name,
            req.label or f"指定目录 · {p.name}",
            is_virtual_test=is_in_sandbox,
        )
        actual=next((c["dir_id"] for c in engine.db.list_custom_dirs() if c["path"]==str(p)),did)
        volumes = engine.list_all_volumes()
        # Formal directory IDs include a live identity suffix. A registration
        # key alone cannot select a volume and would leave the old disk active.
        volume = next((v for v in volumes if v["drive_type"] == "custom_dir"
                       and Path(v["mount_point"]) == p
                       and (v["volume_id"] == actual or v["volume_id"].startswith(actual + "-"))), None)
        if not volume or not volume["is_supported"]:
            raise SafetyAbortError("VOLUME_OFFLINE", "目录不可用，请刷新后重新选择。")
        return {"ok": True, "dir_id": actual, "volume_id": volume["volume_id"], "volumes": volumes}

    @app.delete("/api/custom-dirs/{dir_id}")
    def api_remove_custom_dir(dir_id: str) -> Dict[str, Any]:
        match=next((c for c in engine.db.list_custom_dirs() if dir_id==c["dir_id"] or
                    dir_id.startswith(c["dir_id"]+"-")),None)
        if not match:raise HTTPException(status_code=404,detail="自选目录不存在")
        with engine.mutation():
            for v in engine.list_all_volumes():
                if v.get("drive_type")=="custom_dir" and (v["volume_id"]==match["dir_id"] or v["volume_id"].startswith(match["dir_id"]+"-")):
                    engine.db.set_volume_authorization(v["volume_id"],False)
                    engine.invalidate_previews(v["volume_id"])
            engine.db.remove_custom_dir(match["dir_id"])
        return {"ok": True}

    # ---------------- 扫描、进度与取消 ----------------
    @app.post("/api/scan/start")
    def api_start_scan(req: ScanStartRequest) -> Dict[str, Any]:
        vol = engine.get_volume_or_404(req.volume_id)
        bkp_dir = engine.get_backup_target_dir()
        safe_path(vol["mount_point"])
        req.max_files_limit = max(1,min(req.max_files_limit, 1_000_000))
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

    @app.post("/api/scan/pause/{task_id}")
    @app.post("/api/scans/{task_id}/pause")
    def api_scan_pause(task_id: str) -> Dict[str, Any]:
        handle=engine.active_scans.get(task_id)
        if not handle:
            raise HTTPException(status_code=404,detail="扫描任务不存在")
        handle.pause()
        return {"ok":True,"task":handle.to_dict()}

    @app.post("/api/scan/resume/{task_id}")
    @app.post("/api/scans/{task_id}/resume")
    def api_scan_resume(task_id: str) -> Dict[str, Any]:
        handle=engine.active_scans.get(task_id)
        if not handle:
            raise HTTPException(status_code=404,detail="扫描任务不存在")
        handle.resume()
        return {"ok":True,"task":handle.to_dict()}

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
            "review_suggestions":build_review_suggestions(all_latest_files),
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
        with engine.mutation():
            engine.db.add_protected_path(req.path_pattern, req.reason)
            engine.invalidate_previews()
        engine.db.add_log("auth", "ok", f"新增自定义保护路径/模式：{req.path_pattern}")
        return {"ok": True, "protected_paths": engine.db.list_protected_paths()}

    @app.delete("/api/protection/paths/{item_id}")
    def api_delete_protected_path(item_id: int) -> Dict[str, Any]:
        with engine.mutation():
            removed = engine.db.remove_protected_path(item_id)
            engine.invalidate_previews()
        if not removed:
            raise HTTPException(status_code=400, detail="内置核心安全保护红线不可删除，仅可移除自定义保护项")
        return {"ok": True, "protected_paths": engine.db.list_protected_paths()}

    @app.post("/api/volumes/authorize")
    def api_authorize_volume(req: VolumeAuthRequest) -> Dict[str, Any]:
        vol = engine.get_volume_or_404(req.volume_id)
        with engine.mutation():
            if req.authorized and engine.mode == "formal":
                prev=engine.take_preview(req.preview_token,"cleanup")
                require_real_windows(vol)
                if prev["volume_id"] != req.volume_id or prev["fingerprint"] != fingerprint_volume(vol):
                    raise SafetyAbortError("PREVIEW_INVALID","预览与此卷不一致。")
                if prev["policy_signature"]!=current_policy_signature(req.volume_id,prev["rule_id"]):
                    raise SafetyAbortError("PREVIEW_INVALID","预览后策略或保护名单改变，需重新预览。")
                existing=engine.db.get_authorization_scope(req.volume_id)
                old_scope=existing["paths"] if existing and existing["fingerprint"]==prev["fingerprint"] else []
                union={x["path"]:x for x in old_scope}
                union.update({x["path"]:x for x in prev["scope"]})
                engine.db.set_authorization_scope(req.volume_id,prev["fingerprint"],list(union.values()))
            else:
                engine.db.set_volume_authorization(req.volume_id,req.authorized)
                if not req.authorized:
                    engine.invalidate_previews(req.volume_id)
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

        real = engine.mode=="formal"
        policy_changed = any(x is not None for x in (req.min_age_days,req.min_size_bytes,req.excluded_paths))
        preview = None
        if real and (req.mark_previewed or req.authorized is True):
            preview=engine.take_preview(req.preview_token,"cleanup")
            if (preview["volume_id"]!=req.volume_id or preview["rule_id"]!=req.rule_id
                or preview["fingerprint"]!=fingerprint_volume(vol) or policy_changed):
                raise SafetyAbortError("PREVIEW_INVALID","预览未覆盖当前规则或规则条件已经改变。")
        if req.mark_previewed or preview:
            updates["previewed"] = True
            updates["previewed_at"] = now
            engine.db.add_log("preview", "ok", f"已完成规则 [{rule.title}] 在卷 {vol['drive_letter']} 上的明细预览。", volume_id=req.volume_id)

        if req.authorized is not None:
            if req.authorized and not (cur["previewed"] or req.mark_previewed or preview):
                raise SafetyAbortError(
                    "PREVIEW_REQUIRED",
                    f"必须先预览规则 [{rule.title}] 的待处理路径明细，确认无误后才能开通清理授权。",
                )
            if real and req.authorized:
                require_real_windows(vol)
                ensure_scope(engine.db,vol,[x["abs_path"] for x in preview["files"]])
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

        with engine.mutation():
            if real and (policy_changed or req.authorized is False or req.enabled is False):
                updates.update({"authorized":False,"previewed":False,"authorized_at":None,"previewed_at":None})
                engine.db.revoke_rule_scope(req.volume_id,req.rule_id)
                engine.invalidate_previews(req.volume_id)
            if real and req.authorized and preview:
                ensure_scope(engine.db,vol,[x["abs_path"] for x in preview["files"]])
                if preview["policy_signature"]!=current_policy_signature(req.volume_id,req.rule_id):
                    raise SafetyAbortError("PREVIEW_INVALID","规则条件或保护名单已变。")
                engine.db.set_authorization_scope(req.volume_id,preview["fingerprint"],preview["scope"],req.rule_id)
            updated = engine.db.upsert_rule_policy(
                req.volume_id, req.rule_id, updates, default_age_days=rule.default_min_age_days
            )
        return {"ok": True, "policy": updated}

    def request_intent(req: BaseModel, target: Optional[Path] = None) -> dict:
        data=req.model_dump(exclude={"confirmation_token","explicit_user_confirm"}) if hasattr(req,"model_dump") else req.dict(exclude={"confirmation_token","explicit_user_confirm"})
        if "password" in data:
            password=data.pop("password")
            data["password_fingerprint"]=hashlib.sha256((password or "").encode("utf-8")).hexdigest()
        for key in ("file_paths","selected_arcnames","scope_paths"):
            if data.get(key) is not None:
                data[key]=sorted(set(data[key]))
        if target is not None:
            data["target_dir"]=str(target)
        return data

    def current_policy_signature(volume_id: str, rule_id: Optional[str]) -> str:
        pol=engine.db.get_rule_policy(volume_id,rule_id,RULE_MAP[rule_id].default_min_age_days) if rule_id in RULE_MAP else {}
        doc={"protected":engine.db.list_protected_paths(),"policy":{k:pol.get(k) for k in
                                                                 ("min_age_days","min_size_bytes","excluded_paths")}}
        return hashlib.sha256(json.dumps(doc,sort_keys=True,ensure_ascii=False).encode()).hexdigest()

    def collect_cleanup(req: CleanupExecuteRequest,vol: dict,tdir: Path):
        root=safe_path(vol["mount_point"])
        real=engine.mode=="formal"
        blocked=[]; rows=[];seen=set()
        if req.mode=="whitelist_rule":
            rule=RULE_MAP.get(req.rule_id)
            if not rule: raise SafetyAbortError("RULE_REQUIRED","白名单预览需要已知规则。")
            latest=engine.db.get_latest_snapshot(req.volume_id)
            if not latest:
                latest=scan_volume_readonly(vol,engine.db,backup_root_dir=tdir)
            snapshot=engine.db.get_snapshot_files(latest["snapshot_id"],limit=100000)
            if req.file_paths:
                wanted=set(req.file_paths)
                raw_paths=[f["abs_path"] for f in snapshot if f["abs_path"] in wanted]
                if len(set(raw_paths))!=len(wanted):
                    raise SafetyAbortError("PREVIEW_INVALID","选择项不在当前快照，需重新扫描。")
            else:
                raw_paths=[f["abs_path"] for f in snapshot if f.get("rule_id")==req.rule_id]
            policy=engine.db.get_rule_policy(req.volume_id,req.rule_id,rule.default_min_age_days)
        elif req.mode=="manual_confirmed_items":
            if not req.file_paths: raise SafetyAbortError("NO_FILES_SELECTED","请选择明确的单个文件。")
            raw_paths=req.file_paths
            policy={}
        else:
            raise SafetyAbortError("INVALID_MODE","未知清理方式。")
        if len(raw_paths)>10000:
            raise SafetyAbortError("ABNORMAL_VOLUME_ABORT","预览对象过多，请缩小范围。")
        protected=engine.db.list_protected_paths()
        batch_bytes=0
        for raw in raw_paths:
            p=safe_path(raw,root)
            if p in seen:continue
            seen.add(p)
            rel=p.relative_to(root).as_posix()
            reason=check_protected_status(str(p),rel,protected,tdir,real=real)
            if not reason and real and p.is_relative_to(engine.state_dir):
                reason="应用状态目录"
            if not reason and req.mode=="whitelist_rule":
                _,_,cls,rid,_=classify_file(str(p),rel,p.suffix,protected,tdir,real=real)
                if cls!="whitelist_regenerable" or rid!=req.rule_id or is_excluded(str(p),policy["excluded_paths"]):
                    reason="没有实时匹配指定白名单或已被排除"
            if not reason and is_file_locked(p):
                reason="文件正在使用或无权访问"
            stamp=None
            if not reason:
                stamp=file_state(p,root,destructive=True,with_hash=False)
                if req.mode=="whitelist_rule" and ((time.time()-stamp["mtime_ns"]/1e9)/86400 < policy["min_age_days"] or stamp["size_bytes"]<policy["min_size_bytes"]):
                    reason="实际年龄或大小不满足规则"
            if reason:
                blocked.append({"path":str(p),"reason":reason});continue
            batch_bytes+=stamp["size_bytes"]
            if batch_bytes>20*1024*1024*1024:
                raise SafetyAbortError("ABNORMAL_VOLUME_ABORT","预览容量超过安全上限。")
            stamp=file_state(p,root,destructive=True)
            rows.append({"abs_path":str(p),"rel_path":rel,**stamp})
        if not rows:
            raise SafetyAbortError("NOTHING_TO_CLEAN","没有符合当前安全条件的文件。",{"blocked_protected":blocked})
        return rows,blocked

    @app.post("/api/cleanup/preview")
    def api_preview_cleanup(req: CleanupExecuteRequest):
        vol=engine.get_volume_or_404(req.volume_id)
        all_vols=engine.list_all_volumes()
        if not vol.get("is_supported"):
            raise SafetyAbortError("VOLUME_OFFLINE","源卷已离线。")
        tdir=engine.checked_target(req.target_dir,all_vols)
        fp=fingerprint_volume(vol)
        files,blocked=collect_cleanup(req,vol,tdir)
        explicit=req.scope_paths or list({str(Path(f["abs_path"]).parent) for f in files})
        scope=capture_scope(vol,explicit)
        if not all(any(Path(f["abs_path"]).is_relative_to(Path(d["path"])) for d in scope) for f in files):
            raise SafetyAbortError("UNSAFE_SCOPE","实际文件不全部处于预览授权目录内。")
        return engine.issue_preview("cleanup",request_intent(req,tdir),volume_id=req.volume_id,mode=req.mode,
                                    rule_id=req.rule_id,files=files,scope=scope,scope_paths=[d["path"] for d in scope],
                                    fingerprint=fp,policy_signature=current_policy_signature(req.volume_id,req.rule_id),
                                    target_dir=str(tdir),target_guard=engine.target_guard(tdir,all_vols),
                                    eligible_count=len(files),reclaim_bytes=sum(f["size_bytes"] for f in files),
                                    blocked_protected=blocked)

    def collect_backup(req: ManualBackupRequest,vol:dict,tdir:Path):
        root=safe_path(vol["mount_point"])
        entries=[];seen=set()
        backup_roots=[tdir,*[Path(b["archive_path"]).parent for b in engine.db.list_backups()]]
        if engine.mode=="formal": backup_roots.append(engine.state_dir)
        for raw in req.file_paths:
            path=safe_path(raw,root)
            if any(path.is_relative_to(x) for x in backup_roots):
                raise SafetyAbortError("BACKUP_RECURSION","不能备份自身备份仓或应用状态库。")
            paths=[]
            if path.is_dir():
                # Explicitly selected directory only; never recursively include
                # links, the application state or existing backup destinations.
                if path==Path(path.anchor):
                    raise SafetyAbortError("UNSAFE_SCOPE","请选择明确文件或子目录，不执行整盘备份。")
                for dp,dirs,names in os.walk(path,followlinks=False):
                    safe_path(dp,root)
                    dirs[:]=[d for d in dirs if not __import__("disktrace.sysinfo",fromlist=["is_reparse_or_symlink"]).is_reparse_or_symlink(Path(dp)/d)
                             and not any((Path(dp)/d).is_relative_to(x) for x in backup_roots)]
                    for fn in names:
                        paths.append(safe_path(Path(dp)/fn,root))
                        if len(paths)+len(entries)>10000:
                            raise SafetyAbortError("ABNORMAL_VOLUME_ABORT","备份对象过多，请分批。")
            else:
                paths=[path]
            for f in paths:
                if f in seen:continue
                seen.add(f)
                if any(f.is_relative_to(x) for x in backup_roots):
                    raise SafetyAbortError("BACKUP_RECURSION","备份入口包含备份数据。")
                if is_file_locked(f): raise SafetyAbortError("FILE_LOCKED","所选文件被占用，未执行备份。")
                entries.append({"abs_path":str(f),"rel_path":f.relative_to(root).as_posix(),**file_state(f,root)})
                if len(entries)>10000:raise SafetyAbortError("ABNORMAL_VOLUME_ABORT","备份对象过多，请分批。")
        if not entries: raise SafetyAbortError("NO_ELIGIBLE_FILES","没有可备份的文件。")
        return entries

    @app.post("/api/backups/preview")
    def api_backup_preview(req: ManualBackupRequest):
        vol=engine.get_volume_or_404(req.volume_id)
        vols=engine.list_all_volumes()
        target=engine.checked_target(req.target_dir,vols)
        entries=collect_backup(req,vol,target)
        return engine.issue_preview("backup",request_intent(req,target),volume_id=req.volume_id,
                                    fingerprint=fingerprint_volume(vol),files=entries,target_dir=str(target),
                                    target_guard=engine.target_guard(target,vols),
                                    eligible_count=len(entries),reclaim_bytes=sum(x["size_bytes"] for x in entries),
                                    blocked_protected=[])

    @app.post("/api/settings/backup-target")
    def api_set_backup_target(req: BackupTargetRequest):
        if engine.mode=="formal" and not req.confirmed:
            raise SafetyAbortError("CONFIRM_REQUIRED","请选择并确认专用备份目录。")
        with engine.mutation():
            target=engine.checked_target(req.target_dir,engine.list_all_volumes())
            # The scheduler additionally pins the explicitly approved target's
            # directory identity; create nothing during settings/preview.
            engine.db.set_setting("backup_target_dir",str(target))
            engine.invalidate_previews()
        return {"ok":True,"backup_target_dir":str(target)}

    @app.get("/api/settings/appearance")
    def get_appearance():
        return engine.db.get_setting("appearance",{"theme":"system","reduce_motion":False,"scale":100})

    @app.post("/api/settings/appearance")
    def set_appearance(req: AppearanceRequest):
        if req.theme not in ("light","dark","system") or req.scale not in (100,110):
            raise HTTPException(status_code=400,detail="无效外观设置")
        value={"theme":req.theme,"reduce_motion":req.reduce_motion,"scale":req.scale}
        engine.db.set_setting("appearance",value)
        return {"ok":True,**value}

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
        with engine.mutation():
            vol=engine.get_volume_or_404(req.volume_id)
            all_vols=engine.list_all_volumes()
            tdir=engine.checked_target(req.target_dir,all_vols)
            if engine.mode=="formal" or req.confirmation_token:
                if not req.explicit_user_confirm:raise SafetyAbortError("CONFIRM_REQUIRED","需确认备份路径和范围。")
                preview=engine.take_preview(req.confirmation_token,"backup",consume=True)
                if preview["intent"]!=request_intent(req,tdir) or preview["fingerprint"]!=fingerprint_volume(vol):
                    raise SafetyAbortError("PREVIEW_INVALID","本次备份与预览范围不一致。")
                engine.check_target_guard(preview["target_guard"],all_vols)
                entries=preview["files"]
                for f in entries:check_stamp(file_state(f["abs_path"],vol["mount_point"]),f)
            else:
                entries=collect_backup(req,vol,tdir)
            res=create_verified_backup(db=engine.db,source_volume=vol,all_volumes=all_vols,file_entries=entries,
                target_dir=tdir,backup_kind="manual",archive_format=req.archive_format,compression_level=req.compression_level,
                password=req.password or None,retention_days=req.retention_days,important_locked=req.important_locked,
                bundled_dir=engine.bundled_dir,avoid_duplicate_backup=False,note=req.note or "用户手动压缩备份",
                allow_real_volume_write=engine.mode=="formal")
            return {"ok":True,"backup":res}

    @app.post("/api/backups/verify")
    def api_verify_backup(req: VerifyBackupRequest) -> Dict[str, Any]:
        rec = engine.db.get_backup(req.backup_id)
        if not rec:
            raise HTTPException(status_code=404, detail="备份记录不存在")
        if engine.mode=="formal" and rec.get("encrypted") and rec["archive_format"]=="7z":
            raise SafetyAbortError("ENCRYPTION_UNAVAILABLE","正式加密 7z 安全输入尚未验证。")
        with engine.mutation():
            return verify_backup_archive(rec,password=req.password or None,bundled_dir=engine.bundled_dir,db=engine.db)

    @app.post("/api/backups/lock")
    def api_lock_backup(req: BackupLockUpdateRequest) -> Dict[str, Any]:
        rec = engine.db.get_backup(req.backup_id)
        if not rec:
            raise HTTPException(status_code=404, detail="备份记录不存在")
        with engine.mutation():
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
        with engine.mutation():
            if engine.mode=="formal":
                raise SafetyAbortError("PURGE_REVIEW_REQUIRED","正式过期备份回收尚需安全目标核验；此版本不会自动删除归档。")
            return purge_expired_cleanup_backups(engine.db)

    @app.post("/api/cleanup/execute")
    def api_execute_cleanup(req: CleanupExecuteRequest) -> Dict[str, Any]:
        with engine.mutation():
            vol=engine.get_volume_or_404(req.volume_id)
            all_vols=engine.list_all_volumes()
            tdir=engine.checked_target(req.target_dir,all_vols)
            if engine.mode=="formal" or req.confirmation_token:
                if not req.explicit_user_confirm:
                    raise SafetyAbortError("CONFIRM_REQUIRED","必须明确确认本次清理。")
                preview=engine.take_preview(req.confirmation_token,"cleanup",consume=True)
                if (preview["intent"]!=request_intent(req,tdir) or preview["fingerprint"]!=fingerprint_volume(vol)
                    or preview["policy_signature"]!=current_policy_signature(req.volume_id,req.rule_id)):
                    raise SafetyAbortError("PREVIEW_INVALID","范围、设备、目标或规则已改变；请再次预览。")
                engine.check_target_guard(preview["target_guard"],all_vols)
                candidates=preview["files"]
                for c in candidates:check_stamp(file_state(c["abs_path"],vol["mount_point"],destructive=True),c)
            else:
                candidates,_=collect_cleanup(req,vol,tdir)
            res=execute_safe_cleanup(db=engine.db,source_volume=vol,all_volumes=all_vols,candidate_files=candidates,
                backup_target_dir=tdir,mode=req.mode,rule_id=req.rule_id,explicit_user_confirm=req.explicit_user_confirm,
                allow_real_volume_write=engine.mode=="formal",archive_format=req.archive_format,
                compression_level=req.compression_level,password=req.password or None,retention_days=req.retention_days,
                bundled_dir=engine.bundled_dir)
        try:
            scan_volume_readonly(vol,engine.db,backup_root_dir=tdir,note="清理完成后自动刷新快照")
        except Exception:
            res["scan_refresh_warning"]="清理已完成，刷新快照失败；请手动重新扫描。"
        return res

    def get_restore_context(req:RestoreRequest):
        rec=engine.db.get_backup(req.backup_id)
        if not rec:raise HTTPException(status_code=404,detail="备份记录不存在")
        vols=engine.list_all_volumes()
        if engine.mode=="formal":
            if rec.get("encrypted") and rec["archive_format"]=="7z":
                raise SafetyAbortError("ENCRYPTION_UNAVAILABLE","正式加密 7z 尚未开放。")
            if req.conflict_policy not in ("skip","rename"):
                raise SafetyAbortError("OVERWRITE_DISABLED","正式恢复仅支持不覆盖或改名。")
        verification=verify_backup_archive(rec,password=req.password or None,bundled_dir=engine.bundled_dir)
        if not verification["ok"]:raise SafetyAbortError("RESTORE_VERIFY_FAILED",verification["error"])
        manifest=browse_backup_contents(rec)["manifest"]
        if req.custom_target_dir:
            target=validate_write_target(req.custom_target_dir,real=engine.mode=="formal")
            if target==Path(target.anchor):
                raise SafetyAbortError("UNSAFE_SCOPE","请指定恢复子目录。")
            if engine.mode=="sandbox" and not engine.in_sandbox(target):
                raise SafetyAbortError("ISOLATION_GUARD_BLOCKED","恢复目标须在隔离卷。")
            if engine.mode=="formal" and target.is_relative_to(engine.state_dir):
                raise SafetyAbortError("UNSAFE_TARGET","不能恢复到应用状态目录。")
        else:
            vol=next((v for v in vols if v["volume_id"]==rec["volume_id"] and v.get("is_supported")),None)
            if not vol:raise SafetyAbortError("ORIG_VOLUME_OFFLINE","原设备离线。")
            target=safe_path(vol["mount_point"])
            if engine.mode=="formal" and manifest["volume"].get("fingerprint")!=fingerprint_volume(vol):
                raise SafetyAbortError("IDENTITY_CHANGED","原设备身份已改变。")
        guard=engine.target_guard(target,vols)
        selected=set(req.selected_arcnames) if req.selected_arcnames is not None else None
        files=[]
        for m in manifest["files"]:
            if selected is not None and m["arcname"] not in selected:continue
            dst=safe_path(target / Path(*safe_rel_parts(m["rel_path"])),target,missing_ok=True)
            files.append({"arcname":m["arcname"],"rel_path":m["rel_path"],"size_bytes":m["size_bytes"],
                          "abs_path":str(dst),"exists":dst.exists()})
        if not files or (selected is not None and len(files)!=len(selected)):
            raise SafetyAbortError("NO_FILES_SELECTED","恢复文件选择为空或包含未知成员。")
        return rec,vols,target,guard,files

    @app.post("/api/backups/restore/preview")
    def api_restore_preview(req: RestoreRequest):
        rec,vols,target,guard,files=get_restore_context(req)
        return engine.issue_preview("restore",request_intent(req),volume_id=rec["volume_id"],
                                    backup_id=rec["backup_id"],archive_sha256=rec["archive_sha256"],
                                    files=files,target_dir=str(target),target_guard=guard,
                                    eligible_count=len(files),reclaim_bytes=0,blocked_protected=[])

    @app.post("/api/backups/restore")
    def api_restore_backup(req: RestoreRequest) -> Dict[str, Any]:
        with engine.mutation():
            rec,vols,target,guard,files=get_restore_context(req)
            if engine.mode=="formal" or req.confirmation_token:
                if not req.explicit_user_confirm:raise SafetyAbortError("CONFIRM_REQUIRED","请确认恢复范围。")
                preview=engine.take_preview(req.confirmation_token,"restore",consume=True)
                if preview["intent"]!=request_intent(req) or preview["archive_sha256"]!=rec["archive_sha256"]:
                    raise SafetyAbortError("PREVIEW_INVALID","恢复参数与预览不一致。")
                engine.check_target_guard(preview["target_guard"],vols)
                if preview["target_dir"]!=str(target) or preview["files"]!=files:
                    raise SafetyAbortError("PREVIEW_INVALID","恢复目标状态发生变化，需重新确认。")
            return restore_from_backup(db=engine.db,backup_rec=rec,all_volumes=vols,
                selected_arcnames=req.selected_arcnames,custom_target_dir=Path(req.custom_target_dir) if req.custom_target_dir else None,
                conflict_policy=req.conflict_policy,password=req.password or None,
                allow_real_volume_write=engine.mode=="formal",bundled_dir=engine.bundled_dir)

    # ---------------- 日 / 周 / 月自动清理与定时备份调度 ----------------
    @app.get("/api/schedules")
    def api_list_schedules(volume_id: Optional[str] = None) -> Dict[str, Any]:
        items = engine.db.list_schedules(volume_id=volume_id)
        from .native_schedule import native_status
        for it in items:
            it["task_scheduler_xml_preview"] = build_task_scheduler_xml_preview(it)
            it["native"] = native_status(engine,it["schedule_id"])
        return {"schedules": items}

    @app.post("/api/schedules")
    def api_upsert_schedule(req: ScheduleUpsertRequest) -> Dict[str, Any]:
        with engine.mutation():
            vol = engine.get_volume_or_404(req.volume_id)
            if engine.mode=="formal":
                require_real_windows(vol)
                from .native_schedule import native_status
                if req.schedule_id and native_status(engine,req.schedule_id).get("state") != "off":
                    raise SafetyAbortError("NATIVE_DISABLE_REQUIRED","修改计划前先撤回 Windows 后台注册，再确认新计划。")
                if req.task_kind=="backup" and not req.source_paths:
                    raise SafetyAbortError("UNSAFE_SCOPE","正式定时备份必须指定目录或文件。")
                if req.task_kind=="cleanup" and not engine.db.get_authorization_scope(req.volume_id):
                    raise SafetyAbortError("VOLUME_UNAUTHORIZED","定时清理必须已授权明确目录范围。")
            elif not vol.get("is_virtual_test"):
                raise SafetyAbortError("ISOLATION_GUARD_BLOCKED","仅允许隔离样本计划。")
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

    @app.post("/api/schedules/{schedule_id}/native-enable")
    def api_enable_native(schedule_id:str,req:NativeEnableRequest):
        from .native_schedule import enable_native
        return {"ok":True,"native":enable_native(engine,schedule_id,confirmed=req.confirmed)}

    @app.post("/api/schedules/{schedule_id}/native-disable")
    def api_disable_native(schedule_id:str):
        from .native_schedule import disable_native
        return {"ok":True,"native":disable_native(engine,schedule_id)}

    @app.post("/api/schedules/{schedule_id}/toggle-pause")
    def api_toggle_schedule_pause(schedule_id: str) -> Dict[str, Any]:
        with engine.mutation():
            sched = engine.db.get_schedule(schedule_id)
            if not sched:
                raise HTTPException(status_code=404, detail="计划不存在")
            sched["paused"] = not sched["paused"]
            sched["last_message"] = "用户已手动暂停计划" if sched["paused"] else "用户已恢复计划排期"
            engine.db.upsert_schedule(sched)
            return {"ok": True, "schedule": engine.db.get_schedule(schedule_id)}

    @app.delete("/api/schedules/{schedule_id}")
    def api_delete_schedule(schedule_id: str) -> Dict[str, Any]:
        from .native_schedule import delete_schedule
        if engine.mode=="formal":
            delete_schedule(engine,schedule_id)
        else:
            with engine.mutation():
                engine.db.delete_schedule(schedule_id)
        engine.db.add_log("schedule","ok",f"已取消计划 [{schedule_id}]。")
        return {"ok":True}

    @app.post("/api/schedules/run-due-check")
    def api_run_due_schedules() -> Dict[str, Any]:
        if engine.mode=="formal":
            return {"ok":True,"reports":[],"native_only":True}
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
        if engine.mode!="sandbox":
            raise SafetyAbortError("ISOLATION_GUARD_BLOCKED","正式模式禁止调试故障注入与演练重置。")
        safe_path(engine.sandbox_dir)
        d = req.drill
        if d == "reset":
            from .sysinfo import is_reparse_or_symlink
            known=engine.sandbox_dir/"vol_sys"/"AppData"/"Local"/"Temp"/"junction_to_outside"
            for dp,dirs,names in os.walk(engine.sandbox_dir,followlinks=False):
                safe_path(dp,engine.sandbox_dir)
                for name in [*dirs,*names]:
                    p=Path(dp)/name
                    if is_reparse_or_symlink(p):
                        if p==known:
                            if name in dirs:dirs.remove(name)
                        else:
                            raise SafetyAbortError("REPARSE_DETECTED","演练目录含未知链接，拒绝重置。")
            with engine.mutation():
                engine.invalidate_previews()
                info = provision_isolated_sandbox(engine.sandbox_dir, engine.db, reset=True)
            return {"ok": True, "message": "已重置全部隔离测试沙箱卷与虚构样本。", "info": info}

        if d == "add_growth":
            # 在 S: 的 Temp/Logs 下注入突增文件以演示快照差异时间线与异常增长告警
            grow_f = engine.sandbox_dir / "vol_sys" / "AppData" / "Local" / "CrashDumps" / f"spike_{int(time.time())}.dmp"
            safe_path(grow_f,engine.sandbox_dir,missing_ok=True)
            grow_f.parent.mkdir(parents=True, exist_ok=True)
            with grow_f.open("xb") as fp:
                fp.write(b"ANOMALY_GROWTH_SPIKE_DUMP_" * 32000)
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
            safe_path(new_usb_dir/"Temp",engine.sandbox_dir,missing_ok=True)
            new_usb_dir.mkdir(parents=True, exist_ok=True)
            (new_usb_dir / "Temp").mkdir(exist_ok=True)
            stranger_file=safe_path(new_usb_dir/"Temp"/"stranger_usb.tmp",engine.sandbox_dir,missing_ok=True)
            if not stranger_file.exists():
                with stranger_file.open("xb") as fp: fp.write(b"STRANGER_USB_DATA_"*4096)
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
