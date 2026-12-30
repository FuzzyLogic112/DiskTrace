"""日 / 周 / 月独立定时清理与定时备份调度器：
- 支持每卷独立配置执行时间、范围、最小可回收阈值、闲置秒数、电池供电暂停及游戏运行暂停条件；
- 支持预览下次运行时间、关机/重启错过计划处理 (补跑 / 顺延下次 / 仅提醒)、暂停、恢复与取消；
- 禁止静默新增清理授权（定时清理运行时若发现卷未授权或规则未授权，立即拒绝执行并记录告警）；
- 遵守验收红线：绝不在本机 Windows 系统任务计划程序注册真实后台常驻计划，仅提供可导出的隔离 schtasks XML 预览与进程内可控调度引擎。"""

from __future__ import annotations

import calendar
import datetime as dt
import time
import uuid
from pathlib import Path
from typing import Any, Dict, List, Optional

from .archiver import SafetyAbortError, create_verified_backup, execute_safe_cleanup
from .rules import build_explainable_recommendations, is_excluded
from .scanner import scan_volume_readonly
from .sysinfo import get_system_runtime_conditions, is_reparse_or_symlink


def compute_next_run_timestamp(
    cadence: str,
    time_hhmm: str = "03:00",
    weekday: int = 0,
    monthday: int = 1,
    base_ts: Optional[float] = None,
) -> float:
    """精确计算下一次日 / 周 / 月计划触发时间戳（本地时区）"""
    now_dt = dt.datetime.fromtimestamp(base_ts if base_ts is not None else time.time())
    try:
        hh, mm = [int(x) for x in time_hhmm.strip().split(":", 1)]
        hh = max(0, min(23, hh))
        mm = max(0, min(59, mm))
    except Exception:
        hh, mm = 3, 0

    if cadence == "daily":
        cand = now_dt.replace(hour=hh, minute=mm, second=0, microsecond=0)
        if cand <= now_dt:
            cand += dt.timedelta(days=1)
        return cand.timestamp()

    if cadence == "weekly":
        target_wd = max(0, min(6, int(weekday)))
        days_ahead = (target_wd - now_dt.weekday()) % 7
        cand = (now_dt + dt.timedelta(days=days_ahead)).replace(hour=hh, minute=mm, second=0, microsecond=0)
        if cand <= now_dt:
            cand += dt.timedelta(days=7)
        return cand.timestamp()

    if cadence == "monthly":
        target_md = max(1, min(28, int(monthday)))
        year, month = now_dt.year, now_dt.month
        max_day = calendar.monthrange(year, month)[1]
        cand = now_dt.replace(day=min(target_md, max_day), hour=hh, minute=mm, second=0, microsecond=0)
        if cand <= now_dt:
            if month == 12:
                year += 1
                month = 1
            else:
                month += 1
            max_day = calendar.monthrange(year, month)[1]
            cand = cand.replace(year=year, month=month, day=min(target_md, max_day))
        return cand.timestamp()

    raise ValueError(f"不支持的调度周期：{cadence}")


def build_task_scheduler_xml_preview(sched: Dict[str, Any], exe_hint: str = "DiskTrace.exe") -> str:
    """生成只读预览用的 Windows 任务计划程序 (Task Scheduler) 标准 XML 定义说明，绝不自动写入宿主机系统配置"""
    cadence_comment = {"daily": "每日计划", "weekly": "每周计划", "monthly": "每月计划"}.get(sched["cadence"], "定时计划")
    return f"""<?xml version="1.0" encoding="UTF-16"?>
<!-- 盘迹 DiskTrace 计划预览 ({cadence_comment}) · 仅离线导出预览，默认不修改本机系统任务计划 -->
<Task version="1.4" xmlns="http://schemas.microsoft.com/windows/2004/02/mit/task">
  <RegistrationInfo>
    <Description>盘迹 DiskTrace {sched['task_kind']} ({sched['schedule_id']}) - 卷 {sched['volume_id']}</Description>
  </RegistrationInfo>
  <Settings>
    <DisallowStartIfOnBatteries>{'true' if sched.get('pause_on_battery', True) else 'false'}</DisallowStartIfOnBatteries>
    <StopIfGoingOnBatteries>{'true' if sched.get('pause_on_battery', True) else 'false'}</StopIfGoingOnBatteries>
    <StartWhenAvailable>{'true' if sched.get('missed_policy') == 'run_on_next_check' else 'false'}</StartWhenAvailable>
    <RunOnlyIfIdle>{'true' if int(sched.get('require_idle_sec', 0)) > 0 else 'false'}</RunOnlyIfIdle>
  </Settings>
  <Actions Context="Author">
    <Exec>
      <Command>{exe_hint}</Command>
      <Arguments>--run-schedule {sched['schedule_id']}</Arguments>
    </Exec>
  </Actions>
</Task>"""


def create_or_update_schedule(
    db: Any,
    volume_id: str,
    task_kind: str,  # cleanup | backup
    cadence: str,  # daily | weekly | monthly
    time_hhmm: str = "03:00",
    weekday: int = 0,
    monthday: int = 1,
    rule_ids: Optional[List[str]] = None,
    source_paths: Optional[List[str]] = None,
    backup_format: str = "zip",
    min_reclaim_bytes: int = 1024 * 1024,
    require_idle_sec: int = 180,
    pause_on_battery: bool = True,
    pause_on_game: bool = True,
    missed_policy: str = "run_on_next_check",
    enabled: bool = True,
    paused: bool = False,
    schedule_id: Optional[str] = None,
    now_ts: Optional[float] = None,
) -> Dict[str, Any]:
    """创建或修改日/周/月自动清理或定时备份计划。
    安全铁律：配置清理计划绝不会静默开通卷或规则的清理授权！如果用户关联了未授权规则，保存前直接拦截或提示需先预览授权。"""
    if task_kind == "cleanup":
        reg_vol = db.get_registered_volume(volume_id)
        if not reg_vol or not bool(reg_vol.get("write_authorized")):
            raise SafetyAbortError(
                "SCHEDULE_VOLUME_UNAUTHORIZED",
                "禁止静默新增清理授权：目标卷尚未开通写授权，请先预览并授权该卷后再启用自动清理计划。",
            )
        for rid in rule_ids or []:
            pol = db.get_rule_policy(volume_id, rid)
            if not pol["previewed"] or not pol["authorized"]:
                raise SafetyAbortError(
                    "SCHEDULE_RULE_UNAUTHORIZED",
                    f"禁止静默新增清理授权：规则 [{rid}] 尚未在当前卷完成首次预览与显式授权。",
                )

    sid = schedule_id or f"sched-{task_kind[:3]}-{cadence}-{uuid.uuid4().hex[:6]}"
    base = now_ts if now_ts is not None else time.time()
    next_ts = compute_next_run_timestamp(cadence, time_hhmm, weekday, monthday, base_ts=base)

    rec = {
        "schedule_id": sid,
        "volume_id": volume_id,
        "task_kind": task_kind,
        "cadence": cadence,
        "time_hhmm": time_hhmm,
        "weekday": weekday,
        "monthday": monthday,
        "rule_ids": rule_ids or [],
        "source_paths": source_paths or [],
        "backup_format": backup_format,
        "min_reclaim_bytes": int(min_reclaim_bytes),
        "require_idle_sec": int(require_idle_sec),
        "pause_on_battery": bool(pause_on_battery),
        "pause_on_game": bool(pause_on_game),
        "missed_policy": missed_policy,
        "enabled": bool(enabled),
        "paused": bool(paused),
        "last_run_at": None,
        "next_run_at": next_ts,
        "last_status": "scheduled",
        "last_message": "计划已就绪，等待下次触发窗口",
        "created_at": base,
    }
    db.upsert_schedule(rec)
    db.add_log(
        "schedule",
        "ok",
        f"已配置 {cadence} {'自动清理' if task_kind == 'cleanup' else '定时备份'}计划 [{sid}]，下次预计运行：{dt.datetime.fromtimestamp(next_ts).strftime('%Y-%m-%d %H:%M')}。",
        volume_id=volume_id,
    )
    return db.get_schedule(sid)


def evaluate_and_run_due_schedules(
    db: Any,
    all_volumes: List[Dict[str, Any]],
    backup_target_dir: Path,
    now_ts: Optional[float] = None,
    condition_overrides: Optional[Dict[str, Any]] = None,
    allow_real_volume_write: bool = False,
    bundled_dir: Optional[Path] = None,
    missed_grace_seconds: int = 3600,
) -> List[Dict[str, Any]]:
    """检查并推进所有到期计划，完整覆盖：
    - 暂停态 / 停用态拦截；
    - 关机/重启后错过计划窗口 (> missed_grace_seconds) 的三种策略：`skip_to_next` / `notify_only` / `run_on_next_check`；
    - 电池供电暂停、游戏运行暂停、用户未闲置延迟执行；
    - 最小可回收空间阈值判断（低于阈值则免打扰跳过并推进到下个周期）；
    - 执行前再次验证卷与规则授权（绝不因曾建过计划就绕过中途被用户撤销的授权）。"""
    now = now_ts if now_ts is not None else time.time()
    conds = get_system_runtime_conditions(overrides=condition_overrides)
    vol_map = {v["volume_id"]: v for v in all_volumes}
    reports: List[Dict[str, Any]] = []

    for sched in db.list_schedules():
        sid = sched["schedule_id"]
        if not sched["enabled"]:
            continue
        if sched["paused"]:
            reports.append({"schedule_id": sid, "action": "paused", "message": "计划处于用户手动暂停状态"})
            continue

        due_ts = float(sched["next_run_at"])
        if now < due_ts:
            continue

        overdue_sec = now - due_ts
        is_missed_window = overdue_sec > missed_grace_seconds

        # 1. 处理关机/重启错过原定窗口策略
        if is_missed_window and sched["missed_policy"] in ("skip_to_next", "notify_only"):
            new_next = compute_next_run_timestamp(
                sched["cadence"], sched["time_hhmm"], sched["weekday"], sched["monthday"], base_ts=now
            )
            msg = (
                f"检测到错过原定计划时间（逾期 {int(overdue_sec // 60)} 分钟），按策略 [{sched['missed_policy']}] 不自动补跑，已顺延至下一周期。"
            )
            sched["next_run_at"] = new_next
            sched["last_status"] = "missed_skipped" if sched["missed_policy"] == "skip_to_next" else "missed_notified"
            sched["last_message"] = msg
            db.upsert_schedule(sched)
            db.add_log("schedule", "warning", msg, volume_id=sched["volume_id"], details={"schedule_id": sid})
            reports.append({"schedule_id": sid, "action": sched["last_status"], "message": msg, "next_run_at": new_next})
            continue

        # 2. 检查电池供电、游戏运行与系统闲置条件（命中暂停条件时保持到期状态等待环境恢复，不丢弃任务）
        pause_reasons: List[str] = []
        if sched["pause_on_battery"] and conds.get("on_battery"):
            pause_reasons.append("当前处于电池供电状态，自动暂停执行")
        if sched["pause_on_game"] and conds.get("game_running"):
            games_str = ", ".join(conds.get("active_games") or ["全屏游戏"])
            pause_reasons.append(f"检测到游戏正在运行 ({games_str})，免打扰自动延后")
        if int(sched["require_idle_sec"]) > 0 and int(conds.get("idle_seconds", 0)) < int(sched["require_idle_sec"]):
            pause_reasons.append(
                f"用户当前正在操作电脑（空闲 {conds.get('idle_seconds')}s < 要求 {sched['require_idle_sec']}s），延后至闲置时执行"
            )

        if pause_reasons:
            msg = "；".join(pause_reasons)
            changed = sched.get("last_status") != "deferred_by_condition" or sched.get("last_message") != msg
            sched["last_status"] = "deferred_by_condition"
            sched["last_message"] = msg
            if changed:
                db.upsert_schedule(sched)
                db.add_log("schedule", "warning", f"计划 [{sid}] 条件暂停：{msg}", volume_id=sched["volume_id"])
            reports.append({"schedule_id": sid, "action": "deferred", "message": msg})
            continue

        vol = vol_map.get(sched["volume_id"])
        if not vol or not vol.get("is_supported", True):
            msg = f"目标卷 [{sched['volume_id']}] 当前未连接或离线，已跳过本次计划。"
            changed = sched.get("last_status") != "volume_offline" or sched.get("last_message") != msg
            sched["last_status"] = "volume_offline"
            sched["last_message"] = msg
            if changed:
                db.upsert_schedule(sched)
                db.add_log("schedule", "warning", msg, volume_id=sched["volume_id"])
            reports.append({"schedule_id": sid, "action": "aborted_offline", "message": msg})
            continue

        # 3. 执行到期任务
        try:
            if sched["task_kind"] == "cleanup":
                # 先执行最新只读快照确保基于当前真实磁盘状态判断阈值与保护项
                snap = scan_volume_readonly(vol, db, backup_root_dir=backup_target_dir, note=f"定时计划 {sid} 前置扫描")
                snap_files = db.get_snapshot_files(snap["snapshot_id"], limit=100000)
                recs = build_explainable_recommendations(
                    vol, snap, None, snap_files, db, db.list_protected_paths(), backup_target_dir, now_override=now
                )
                target_rids = set(sched["rule_ids"])
                matched_recs = [r for r in recs if r["rule_id"] in target_rids]
                total_reclaim = sum(int(r["reclaim_bytes"]) for r in matched_recs)

                if total_reclaim < int(sched["min_reclaim_bytes"]):
                    new_next = compute_next_run_timestamp(
                        sched["cadence"], sched["time_hhmm"], sched["weekday"], sched["monthday"], base_ts=now
                    )
                    msg = f"当前可回收空间 ({total_reclaim} B) 低于计划启动阈值 ({sched['min_reclaim_bytes']} B)，本次免执行并顺延下一周期。"
                    sched["last_run_at"] = now
                    sched["next_run_at"] = new_next
                    sched["last_status"] = "below_threshold"
                    sched["last_message"] = msg
                    db.upsert_schedule(sched)
                    db.add_log("schedule", "ok", msg, volume_id=vol["volume_id"])
                    reports.append({"schedule_id": sid, "action": "below_threshold", "message": msg})
                    continue

                total_deleted = 0
                total_net = 0
                for r in matched_recs:
                    if not r["sample_files"] and r["eligible_count"] == 0:
                        continue
                    # 获取该规则下全部合格文件
                    pol = r["policy"]
                    eligible_all = [
                        f
                        for f in snap_files
                        if f.get("rule_id") == r["rule_id"]
                        and not is_excluded(f["abs_path"], pol["excluded_paths"])
                        and f.get("safety_class") == "whitelist_regenerable"
                        and (now - float(f["mtime"])) / 86400.0 >= int(pol["min_age_days"])
                        and int(f["size_bytes"]) >= int(pol["min_size_bytes"])
                    ]
                    if not eligible_all:
                        continue
                    res = execute_safe_cleanup(
                        db=db,
                        source_volume=vol,
                        all_volumes=all_volumes,
                        candidate_files=eligible_all,
                        backup_target_dir=backup_target_dir,
                        mode="whitelist_rule",
                        rule_id=r["rule_id"],
                        allow_real_volume_write=allow_real_volume_write,
                        archive_format=sched.get("backup_format", "zip"),
                        bundled_dir=bundled_dir,
                    )
                    total_deleted += res["deleted_count"]
                    total_net += res["net_freed_bytes"]

                new_next = compute_next_run_timestamp(
                    sched["cadence"], sched["time_hhmm"], sched["weekday"], sched["monthday"], base_ts=now
                )
                msg = f"定时清理执行成功：共清理 {total_deleted} 项，净释放 {total_net} 字节。"
                sched["last_run_at"] = now
                sched["next_run_at"] = new_next
                sched["last_status"] = "ok"
                sched["last_message"] = msg
                db.upsert_schedule(sched)
                reports.append({"schedule_id": sid, "action": "executed_cleanup", "message": msg, "net_freed_bytes": total_net})

            elif sched["task_kind"] == "backup":
                # 独立日/周/月定时备份
                files_to_bkp: List[Dict[str, Any]] = []
                vol_root = Path(vol["mount_point"]).resolve()
                search_roots = [Path(p) for p in sched["source_paths"]] if sched["source_paths"] else [vol_root]
                backup_root = backup_target_dir.resolve()
                def allowed(path: Path) -> bool:
                    if is_reparse_or_symlink(path):
                        return False
                    resolved = path.resolve()
                    return resolved.is_relative_to(vol_root) and not resolved.is_relative_to(backup_root)

                seen = set()
                def include(path: Path) -> None:
                    if allowed(path) and path.is_file():
                        resolved = path.resolve()
                        if resolved not in seen:
                            seen.add(resolved)
                            files_to_bkp.append({"abs_path": str(resolved), "rel_path": resolved.relative_to(vol_root).as_posix()})

                for sr in search_roots:
                    if not allowed(sr):
                        raise SafetyAbortError("UNSAFE_SOURCE", "计划备份源离线、越界或位于备份目录。")
                    if sr.is_file():
                        include(sr)
                    else:
                        for dp, dnames, fnames in __import__("os").walk(sr, followlinks=False):
                            dnames[:] = [d for d in dnames if allowed(Path(dp) / d)]
                            for fn in fnames:
                                include(Path(dp) / fn)

                b_res = create_verified_backup(
                    db=db,
                    source_volume=vol,
                    all_volumes=all_volumes,
                    file_entries=files_to_bkp,
                    target_dir=backup_target_dir,
                    backup_kind="scheduled",
                    archive_format=sched.get("backup_format", "zip"),
                    bundled_dir=bundled_dir,
                    note=f"独立定时备份计划 ({sid})",
                )
                new_next = compute_next_run_timestamp(
                    sched["cadence"], sched["time_hhmm"], sched["weekday"], sched["monthday"], base_ts=now
                )
                msg = f"定时备份完成：生成归档 [{b_res['backup_id']}]（{b_res['file_count']} 个文件）。"
                sched["last_run_at"] = now
                sched["next_run_at"] = new_next
                sched["last_status"] = "ok"
                sched["last_message"] = msg
                db.upsert_schedule(sched)
                reports.append({"schedule_id": sid, "action": "executed_backup", "backup_id": b_res["backup_id"], "message": msg})

        except SafetyAbortError as exc:
            msg = f"计划被安全护栏拦截 ({exc.code})：{exc.message}"
            sched["last_status"] = f"aborted:{exc.code}"
            sched["last_message"] = msg
            db.upsert_schedule(sched)
            db.add_log("schedule", "aborted", msg, volume_id=sched["volume_id"], details={"code": exc.code})
            reports.append({"schedule_id": sid, "action": "aborted", "code": exc.code, "message": msg})

    return reports
