"""Opt-in per-user Windows Task Scheduler adapter. No service, passwords or elevation.

One regular wake-up per enrolled schedule reuses the same calendar evaluator as the
UI. Consent binds the schedule, executable, source/target volume identities and
rule policies. Pending/revoking records never authorize work; registration uses
TASK_CREATE (never replaces). System calls are isolated for mock-only testing.
"""
from __future__ import annotations

import contextlib
import csv
import ctypes
import datetime as dt
import os
import re
import subprocess
import sys
import time
import uuid
import xml.etree.ElementTree as ET
from pathlib import Path

from .archiver import SafetyAbortError
from .safety import directory_identity, fingerprint_volume, safe_path
from .scheduler import evaluate_and_run_due_schedules
from .sysinfo import COMMON_GAME_PROCESSES, is_reparse_or_symlink

KEY = "native_schedules_v1"
NS = "http://schemas.microsoft.com/windows/2004/02/mit/task"
SID_RE = re.compile(r"[a-zA-Z0-9_-]{1,80}")
RULE_FIELDS = ("enabled", "previewed", "authorized", "authorized_at", "min_age_days",
               "min_size_bytes", "excluded_paths", "scope_paths")
PLAN_FIELDS = ("schedule_id", "volume_id", "task_kind", "cadence", "time_hhmm", "weekday",
               "monthday", "rule_ids", "source_paths", "backup_format", "min_reclaim_bytes",
               "require_idle_sec", "pause_on_battery", "pause_on_game", "missed_policy")


def _fail(code, message):
    raise SafetyAbortError(code, message)


def _id(sid):
    if not isinstance(sid, str) or not SID_RE.fullmatch(sid):
        _fail("INVALID_SCHEDULE_ID", "无效计划 ID。")
    return sid


def build_xml(executable, args, marker, user_sid, start_ts=None):
    """Build Task Scheduler schema XML with escaped data, no shell commands."""
    task = ET.Element("Task", {"xmlns": NS, "version": "1.3"})
    n = ET.SubElement
    n(n(task, "RegistrationInfo"), "Description").text = marker
    trig = n(n(task, "Triggers"), "TimeTrigger")
    # triggerBaseType is an XSD sequence (unlike Settings). See Microsoft's
    # published Task Scheduler schema, version 1.3, supported by Windows 10/11.
    n(trig, "Enabled").text = "true"
    n(trig, "StartBoundary").text = dt.datetime.fromtimestamp(
        time.time() if start_ts is None else start_ts).replace(microsecond=0).isoformat()
    repeats = n(trig, "Repetition")
    n(repeats, "Interval").text = "PT5M"
    n(repeats, "StopAtDurationEnd").text = "false"
    princ = n(n(task, "Principals"), "Principal", {"id": "Owner"})
    if user_sid:
        n(princ, "UserId").text = str(user_sid)
    n(princ, "LogonType").text = "InteractiveToken"
    n(princ, "RunLevel").text = "LeastPrivilege"
    settings = n(task, "Settings")
    for k, v in (("MultipleInstancesPolicy", "IgnoreNew"), ("DisallowStartIfOnBatteries", "false"),
                 ("StopIfGoingOnBatteries", "false"), ("StartWhenAvailable", "true"),
                 ("WakeToRun", "false"), ("ExecutionTimeLimit", "PT0S")):
        n(settings, k).text = v
    exec_ = n(n(task, "Actions", {"Context": "Owner"}), "Exec")
    n(exec_, "Command").text = str(executable)
    n(exec_, "Arguments").text = subprocess.list2cmdline([str(a) for a in args])
    return ET.tostring(task, encoding="unicode")


@contextlib.contextmanager
def operation_lock(state_dir, name="disk-write"):
    """Nonblocking cross-process lock released by the kernel even after a crash."""
    if name not in {"disk-write", "desktop-instance"}:
        raise ValueError("Unknown DiskTrace lock")
    path = safe_path(Path(state_dir) / (name + ".lock"), missing_ok=True)
    fd = os.open(path, os.O_RDWR | os.O_CREAT | getattr(os, "O_NOFOLLOW", 0), 0o600)
    stream = os.fdopen(fd, "r+b")
    try:
        stream.seek(0)
        if os.name == "nt":
            import msvcrt
            try:
                msvcrt.locking(stream.fileno(), msvcrt.LK_NBLCK, 1)
            except OSError:
                _fail("OPERATION_BUSY", "正在执行另一项操作，稍后重试。")
        else:
            import fcntl
            try:
                fcntl.flock(stream, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError:
                _fail("OPERATION_BUSY", "正在执行另一项操作，稍后重试。")
        yield
    finally:
        stream.close()


def _available(engine):
    # A single per-user enrollment registry lets the uninstaller find *all*
    # registered tasks. Alternate test/portable profiles may never enroll.
    base = os.environ.get("LOCALAPPDATA", "")
    return bool(os.name == "nt" and getattr(sys, "frozen", False) and base
                and getattr(engine, "mode", "") == "formal"
                and Path(engine.state_dir).resolve() == (Path(base) / "DiskTrace").resolve())


def _require_platform(engine):
    if not _available(engine):
        _fail("NATIVE_UNAVAILABLE", "仅 Windows 独立发行版的默认用户正式配置支持系统计划。")


def _system_program(path):
    buf = ctypes.create_unicode_buffer(32768)
    size = ctypes.windll.kernel32.GetSystemDirectoryW(buf, len(buf))
    if not (0 < size < len(buf)):
        _fail("WINDOWS_UNAVAILABLE", "无法定位 Windows 系统工具。")
    return str(Path(buf.value) / path)


class WindowsTasks:
    """Uses built-in Windows PowerShell and Task Scheduler COM 2.0 only."""
    def _ps(self, script, env=None):
        try:
            p = subprocess.run([_system_program(r"WindowsPowerShell\v1.0\powershell.exe"),
                                "-NoProfile", "-NonInteractive", "-Command",
                                "$ErrorActionPreference='Stop';" + script],
                               env={**os.environ, **(env or {})}, stdin=subprocess.DEVNULL,
                               stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=20,
                               creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        except (OSError, subprocess.TimeoutExpired) as exc:
            raise SafetyAbortError("WINDOWS_TASK_ERROR", "Windows 计划服务未响应，后台授权未生效。") from exc
        if p.returncode:
            _fail("WINDOWS_TASK_ERROR", f"Windows 计划操作失败（退出码 {p.returncode}）；不会覆盖现有任务。")
        return p.stdout.decode("ascii", "replace").strip()

    def user_sid(self):
        sid = self._ps("[System.Security.Principal.WindowsIdentity]::GetCurrent().User.Value")
        if not re.fullmatch(r"S-\d+(?:-\d+)+", sid):
            _fail("WINDOWS_IDENTITY_UNKNOWN", "无法确认当前 Windows 用户，未注册。")
        return sid

    CONNECT = "$s=New-Object -ComObject 'Schedule.Service';$s.Connect();$f=$s.GetFolder('\\');"

    def register(self, name, xml, sid):
        # Distinguish an explicit refusal from lost responses. The latter must
        # retain the ownership marker so the user can revoke an orphaned task.
        result = self._ps(
            self.CONNECT +
            "try{$null=$f.RegisterTask($env:DT_NAME,$env:DT_XML,2,$env:DT_SID,$null,3,$null)}"
            "catch{if($_.Exception.GetBaseException().HResult -eq -2147024891){'ACCESS_DENIED'}else{throw}}",
            {"DT_NAME": name, "DT_XML": xml, "DT_SID": sid},
        )
        if result == "ACCESS_DENIED":
            _fail("WINDOWS_TASK_ACCESS_DENIED",
                  "Windows 拒绝注册计划（0x80070005）。未开启后台执行，已保留本地计划，请检查当前账户的任务计划权限。")

    def remove(self, name, marker):
        # Missing task is already removed; any other COM errors are not ignored.
        self._ps(self.CONNECT +
                 "$t=$null;try{$t=$f.GetTask($env:DT_NAME)}catch{"
                 "if(($_.Exception.GetBaseException().HResult -band 65535) -ne 2){throw};return};"
                 "if($t.Definition.RegistrationInfo.Description -cne $env:DT_MARK){throw 'Owner mismatch'};"
                 "$f.DeleteTask($env:DT_NAME,0);", {"DT_NAME": name, "DT_MARK": marker})

    def notify(self, message):
        # Best effort Windows notification; no startup registration or listener.
        self._ps("Add-Type -AssemblyName System.Windows.Forms;Add-Type -AssemblyName System.Drawing;"
                 "$i=New-Object System.Windows.Forms.NotifyIcon;"
                 "try{$i.Icon=[System.Drawing.SystemIcons]::Information;$i.Visible=$true;"
                 "$i.ShowBalloonTip(2000,'DiskTrace',$env:DT_MSG,[System.Windows.Forms.ToolTipIcon]::Info);"
                 "Start-Sleep -Milliseconds 2100}finally{$i.Dispose()}", {"DT_MSG": message})


def native_status(engine, schedule_id):
    record = (engine.db.get_setting(KEY, {}) or {}).get(_id(schedule_id), {})
    return {"state": record.get("state", "off"), "available": _available(engine),
            "task_name": record.get("name"), "review_required": "in_flight" in record}


def _real_identity(v):
    guid = str(v.get("volume_guid", "")).rstrip("\\")
    if (v.get("is_virtual_test") or not v.get("is_supported") or
        v.get("drive_type") not in ("fixed", "removable", "usb_hdd") or
        not re.fullmatch(r"\\\\\?\\Volume\{[A-Fa-f0-9]{8}(?:-[A-Fa-f0-9]{4}){3}-[A-Fa-f0-9]{12}\}", guid, re.I)
        or not re.fullmatch("[0-9A-Fa-f]{8}", str(v.get("serial_hex", "")))
        or v.get("serial_hex") == "00000000"):
        _fail("NATIVE_VOLUME_UNKNOWN", "无法核实真实本地卷 GUID 与序列号，请重新选择卷。")
    return [str(v["volume_id"]), guid.lower(), str(v["serial_hex"]).upper(), fingerprint_volume(v)]


def _plain_below(path, root):
    path, root = Path(path), Path(root)
    if (not path.is_absolute() or ".." in path.parts or path == root or not path.is_relative_to(root)
            or any(is_reparse_or_symlink(p) for p in (path, *path.parents) if p.is_relative_to(root))):
        _fail("UNSAFE_SCOPE", "目录不存在、为整盘、越界或经过重解析点，请重新选择。")
    return str(safe_path(path, root))


def _snapshot(engine, sched, volumes, target):
    """Consent snapshot; identity/path/rule edits including revocation fail closed."""
    real = [v for v in volumes if not v.get("is_virtual_test") and v.get("drive_type") != "custom_dir"]
    vol = next((v for v in real if v["volume_id"] == sched["volume_id"]), None)
    target = Path(target)
    target_vol = max((v for v in real if target.is_relative_to(Path(v["mount_point"]))),
                     key=lambda v: len(Path(v["mount_point"]).parts), default=None)
    if not vol or not target_vol:
        _fail("NATIVE_VOLUME_OFFLINE", "找不到计划源卷或备份目标卷，未执行。")
    src_id, tgt_id = _real_identity(vol), _real_identity(target_vol)
    target_path = _plain_below(target, target_vol["mount_point"])
    if not target.is_dir():
        _fail("UNSAFE_SCOPE", "备份目标必须是已确认且在线的现有目录。")
    explicit_target = engine.db.get_setting("backup_target_dir")
    if not explicit_target or Path(explicit_target) != target:
        _fail("NATIVE_TARGET_UNCONFIRMED", "请先确认专用备份目标目录，再开启后台计划。")
    root = Path(vol["mount_point"])
    rules, rule_scopes, source_stamps = {}, {}, {}
    def stamp(path):
        st = Path(path).stat()
        if not st.st_ino:
            _fail("NATIVE_IDENTITY_UNKNOWN", "选定文件或目录不具备稳定标识。")
        return [st.st_dev, st.st_ino]
    if sched["task_kind"] == "cleanup":
        if not sched["rule_ids"] or not (engine.db.get_registered_volume(sched["volume_id"]) or {}).get("write_authorized"):
            _fail("SCHEDULE_VOLUME_UNAUTHORIZED", "卷未授权或未选择清理规则。")
        for rid in sched["rule_ids"]:
            pol = engine.db.get_rule_policy(sched["volume_id"], rid)
            scopes = pol.get("scope_paths") or []
            if not (pol.get("previewed") and pol.get("authorized") and pol.get("enabled") and scopes):
                _fail("SCHEDULE_RULE_UNAUTHORIZED", "规则授权不存在、已撤销或没有绑定目录。")
            rule_scopes[rid] = [_plain_below(s, root) for s in scopes]
            rules[rid] = {k: pol.get(k) for k in RULE_FIELDS}
            source_stamps.update({p: stamp(p) for p in rule_scopes[rid]})
    elif sched["task_kind"] == "backup":
        if not sched["source_paths"]:
            _fail("SCHEDULE_SOURCES_REQUIRED", "请显式选择备份源。")
        for value in sched["source_paths"]:
            src = Path(_plain_below(value, root))
            source_stamps[str(src)] = stamp(src)
            if target.is_relative_to(src) or src.is_relative_to(target):
                _fail("UNSAFE_SCOPE", "备份源与目标目录不能重叠。")
    else:
        _fail("INVALID_SCHEDULE", "未知计划类型。")
    return {"schedule_id": sched["schedule_id"], "plan": {k: sched[k] for k in PLAN_FIELDS},
            "source": src_id, "target": tgt_id, "target_path": target_path, "rules": rules,
            "scope_stamps": source_stamps, "target_stamp": directory_identity(target),
            "rule_scopes": rule_scopes, "executable": str(Path(sys.executable).resolve())}


def enable_native(engine, schedule_id, confirmed=False, *, backend=None):
    _require_platform(engine)
    sid = _id(schedule_id)
    if confirmed is not True:
        _fail("NATIVE_CONSENT_REQUIRED", "请显式确认允许该计划在关闭主窗口后执行。")
    adapter = backend or WindowsTasks()
    with operation_lock(engine.state_dir):
        records = engine.db.get_setting(KEY, {}) or {}
        if sid in records:
            _fail("NATIVE_ALREADY_ENROLLED", "该计划已有后台授权记录，请先撤销后重试。")
        sched = engine.db.get_schedule(sid)
        if not sched or not sched["enabled"] or sched["paused"]:
            _fail("INVALID_SCHEDULE", "计划不存在、已禁用或处于暂停状态。")
        target = engine.get_backup_target_dir()
        snapshot = _snapshot(engine, sched, engine.list_all_volumes(), target)
        user_sid = adapter.user_sid()
        nonce = uuid.uuid4().hex
        name = "DiskTrace-v1-" + nonce
        marker = "DiskTrace owned schedule " + nonce
        xml = build_xml(sys.executable, ["--run-schedule", sid, "--state-dir", str(engine.state_dir)],
                        marker, user_sid)
        rec = {"state": "pending", "name": name, "marker": marker, "snapshot": snapshot}
        records[sid] = rec
        engine.db.set_setting(KEY, records)
        # If OS accepted but reply did not arrive, this remains inactive and can be revoked.
        try:
            adapter.register(name, xml, user_sid)
        except SafetyAbortError as exc:
            if exc.code == "WINDOWS_TASK_ACCESS_DENIED":
                del records[sid]
                engine.db.set_setting(KEY, records)
                engine.db.add_log("schedule", "aborted", f"计划 [{sid}]：{exc.message}",
                                  volume_id=sched["volume_id"])
            raise
        rec["state"] = "active"
        engine.db.set_setting(KEY, records)
        engine.db.add_log("schedule", "ok", f"已显式开启 Windows 后台计划 [{sid}]。")
    return native_status(engine, sid)


def _revoke_locked(engine, sid, backend):
    records = engine.db.get_setting(KEY, {}) or {}
    rec = records.get(sid)
    if rec:
        rec["state"] = "revoking"   # no future callbacks can execute after this is stored
        engine.db.set_setting(KEY, records)
        if not (re.fullmatch("DiskTrace-v1-[a-f0-9]{32}", rec["name"]) and
                rec["marker"] == "DiskTrace owned schedule " + rec["name"].removeprefix("DiskTrace-v1-")):
            _fail("NATIVE_OWNER_MISMATCH", "任务归属标记异常，拒绝删除。")
        _require_platform(engine)
        (backend or WindowsTasks()).remove(rec["name"], rec["marker"])
        del records[sid]
        engine.db.set_setting(KEY, records)
        engine.db.add_log("schedule", "ok", f"已撤销 Windows 后台计划 [{sid}]。")


def disable_native(engine, schedule_id, *, backend=None):
    sid = _id(schedule_id)
    with operation_lock(engine.state_dir):
        _revoke_locked(engine, sid, backend)
    return native_status(engine, sid)


def delete_schedule(engine, schedule_id, *, backend=None):
    """Serialize unregister + local deletion; never let re-enrollment cross this gap."""
    sid = _id(schedule_id)
    with operation_lock(engine.state_dir):
        _revoke_locked(engine, sid, backend)
        engine.db.delete_schedule(sid)


def unregister_all_native(engine, *, backend=None):
    failures = []
    for sid in list(engine.db.get_setting(KEY, {}) or {}):
        try:
            disable_native(engine, sid, backend=backend)
        except (OSError, SafetyAbortError) as exc:
            failures.append((sid, str(exc)))
    return failures


def run_native(engine, schedule_id, *, backend=None):
    """One headless callback, never starts the UI/HTTP service or touches another plan."""
    _require_platform(engine)
    sid = _id(schedule_id)
    with operation_lock(engine.state_dir):
        sched = engine.db.get_schedule(sid)
        rec = (engine.db.get_setting(KEY, {}) or {}).get(sid, {})
        if not sched or rec.get("state") != "active":
            _fail("NATIVE_CONSENT_REQUIRED", "找不到有效后台授权。")
        if "in_flight" in rec:
            return [{"schedule_id": sid, "action":"needs_review",
                     "message":"上次运行已开始但未确认完成；请核查历史及备份，再撤销并重新开启计划。"}]
        if not sched["enabled"] or sched["paused"] or sched["next_run_at"] > time.time():
            return []
        try:
            vols, target = engine.list_all_volumes(), engine.get_backup_target_dir()
            grant = _snapshot(engine, sched, vols, target)
            if grant != rec["snapshot"]:
                _fail("NATIVE_GRANT_CHANGED", "卷、范围、目标、规则、计划或程序位置有变；请重新预览并授权。")
            adapter = backend or WindowsTasks()
            def recheck():
                live = engine.db.get_schedule(sid)
                enrolled = (engine.db.get_setting(KEY, {}) or {}).get(sid, {})
                if not live or not live["enabled"] or live["paused"] or enrolled.get("state") != "active":
                    _fail("NATIVE_CONSENT_REVOKED", "计划已暂停或授权已撤销。")
                if _snapshot(engine, live, vols, engine.get_backup_target_dir()) != grant:
                    _fail("NATIVE_GRANT_CHANGED", "计划范围或设备身份已变动，请重新授权。")
                conditions = native_conditions()
                if ((live["pause_on_battery"] and conditions.get("on_battery", True))
                    or (live["pause_on_game"] and conditions.get("game_running", True))
                    or int(live["require_idle_sec"]) > int(conditions.get("idle_seconds", 0))):
                    _fail("NATIVE_CONDITION_CHANGED", "操作前电源、全屏或闲置条件已改变。")
            def notify_start():
                # Persist dispatch before the first mutation. A crash after backup/deletion but
                # before calendar advance must never automatically replay the same occurrence.
                registry = engine.db.get_setting(KEY, {})
                registry[sid]["in_flight"] = sched["next_run_at"]
                engine.db.set_setting(KEY, registry)
                adapter.notify(f"即将运行已授权的{'清理' if sched['task_kind']=='cleanup' else '备份'}计划。")
                engine.db.add_log("schedule", "ok", f"计划 [{sid}] 即将执行。")
            reports = evaluate_and_run_due_schedules(engine.db, vols, target, only_schedule_id=sid,
                        native_grant=grant, allow_real_volume_write=True, bundled_dir=engine.bundled_dir,
                        condition_overrides=native_conditions(), before_execute=notify_start, before_mutation=recheck)
            if reports and all(r["action"] in ("executed_backup", "executed_cleanup") for r in reports):
                registry = engine.db.get_setting(KEY, {})
                if registry[sid].pop("in_flight", None) is not None:
                    engine.db.set_setting(KEY, registry)
            for rep in reports:
                if rep["action"] in ("executed_backup", "executed_cleanup", "missed_notified"):
                    engine.db.add_log("schedule", "ok", rep["message"], volume_id=sched["volume_id"])
                    try:
                        adapter.notify(rep["message"])
                    except SafetyAbortError:
                        engine.db.add_log("schedule", "warning", "完成通知未送达，请在历史记录查看结果。")
            return reports
        except (SafetyAbortError, OSError) as exc:
            engine.db.add_log("schedule", "aborted", f"计划 [{sid}] 未执行：{exc}", volume_id=sched["volume_id"])
            raise


def native_conditions():
    """Unknown runtime conditions defer opt-in work rather than assume it is safe."""
    from ctypes import wintypes
    class Power(ctypes.Structure):
        _fields_ = [("AC", ctypes.c_ubyte), ("remaining", ctypes.c_ubyte * 11)]
    class LastInput(ctypes.Structure):
        _fields_ = [("size", wintypes.UINT), ("last", wintypes.DWORD)]
    power, last, state = Power(), LastInput(), ctypes.c_int(0)
    last.size = ctypes.sizeof(last)
    # Only trusted system executable; on failure the game/fullscreen condition
    # stays paused rather than treating an unreadable process list as "no game".
    conds = {"game_running": True, "active_games": ["进程状态未知"]}
    try:
        proc = subprocess.run([_system_program("tasklist.exe"), "/NH", "/FO", "CSV"],
                              stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                              timeout=5, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        names = [r[0].casefold() for r in csv.reader(proc.stdout.decode("mbcs", "replace").splitlines())
                 if len(r) >= 2]
        if proc.returncode == 0 and names:
            active = sorted(COMMON_GAME_PROCESSES.intersection(names))
            conds.update(game_running=bool(active), active_games=active)
    except (OSError, subprocess.TimeoutExpired):
        pass
    conds["on_battery"] = not (ctypes.windll.kernel32.GetSystemPowerStatus(ctypes.byref(power)) and power.AC == 1)
    conds["idle_seconds"] = (((ctypes.windll.kernel32.GetTickCount() - last.last) & 0xffffffff) // 1000
                             if ctypes.windll.user32.GetLastInputInfo(ctypes.byref(last)) else 0)
    hr = ctypes.windll.shell32.SHQueryUserNotificationState(ctypes.byref(state))
    if hr != 0 or state.value != 5:
        conds["game_running"] = True
        conds["active_games"] = ["全屏应用、演示、系统专注或状态未知"]
    return conds
