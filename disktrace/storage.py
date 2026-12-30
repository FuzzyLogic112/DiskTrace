"""SQLite 本地状态存储：卷注册与盘符漂移追踪、快照与文件索引、按卷/按规则授权、保护名单、计划任务、备份中心账本与运行统计"""

from __future__ import annotations

import contextlib
import json
import sqlite3
import threading
import time
from pathlib import Path
from typing import Any, Dict, List, Optional


class StorageDB:
    def __init__(self, db_path: Path):
        self.db_path = Path(db_path)
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self._lock = threading.RLock()
        self._init_schema()

    @contextlib.contextmanager
    def _connect(self):
        conn = sqlite3.connect(str(self.db_path), timeout=30, check_same_thread=False)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA journal_mode=WAL;")
        conn.execute("PRAGMA foreign_keys=ON;")
        try:
            yield conn
            conn.commit()
        except Exception:
            conn.rollback()
            raise
        finally:
            conn.close()

    def _init_schema(self) -> None:
        with self._lock, self._connect() as conn:
            conn.executescript(
                """
                CREATE TABLE IF NOT EXISTS registered_volumes (
                    volume_id TEXT PRIMARY KEY,
                    mount_point TEXT NOT NULL,
                    drive_letter TEXT NOT NULL,
                    label TEXT NOT NULL,
                    fs_type TEXT NOT NULL,
                    serial_hex TEXT NOT NULL,
                    volume_guid TEXT NOT NULL,
                    drive_type TEXT NOT NULL,
                    is_removable INTEGER NOT NULL DEFAULT 0,
                    is_virtual_test INTEGER NOT NULL DEFAULT 0,
                    physical_disk_id TEXT NOT NULL DEFAULT '',
                    physical_disk_model TEXT NOT NULL DEFAULT '',
                    write_authorized INTEGER NOT NULL DEFAULT 0,
                    authorized_at REAL,
                    first_seen_at REAL NOT NULL,
                    last_seen_at REAL NOT NULL,
                    drift_history_json TEXT NOT NULL DEFAULT '[]'
                );

                CREATE TABLE IF NOT EXISTS virtual_volumes (
                    volume_id TEXT PRIMARY KEY,
                    mount_point TEXT NOT NULL,
                    drive_letter TEXT NOT NULL,
                    label TEXT NOT NULL,
                    serial_hex TEXT NOT NULL,
                    volume_guid TEXT NOT NULL,
                    physical_disk_id TEXT NOT NULL,
                    physical_disk_model TEXT NOT NULL,
                    is_removable INTEGER NOT NULL DEFAULT 0,
                    quota_bytes INTEGER NOT NULL DEFAULT 524288000,
                    free_bytes_override INTEGER,
                    online INTEGER NOT NULL DEFAULT 1,
                    created_at REAL NOT NULL
                );

                CREATE TABLE IF NOT EXISTS custom_dirs (
                    dir_id TEXT PRIMARY KEY,
                    path TEXT NOT NULL UNIQUE,
                    alias TEXT NOT NULL,
                    label TEXT NOT NULL,
                    is_virtual_test INTEGER NOT NULL DEFAULT 0,
                    created_at REAL NOT NULL
                );

                CREATE TABLE IF NOT EXISTS snapshots (
                    snapshot_id TEXT PRIMARY KEY,
                    volume_id TEXT NOT NULL,
                    mount_point TEXT NOT NULL,
                    drive_letter TEXT NOT NULL,
                    created_at REAL NOT NULL,
                    duration_ms INTEGER NOT NULL,
                    status TEXT NOT NULL, -- completed | cancelled | partial
                    total_files INTEGER NOT NULL,
                    total_dirs INTEGER NOT NULL,
                    scanned_bytes INTEGER NOT NULL,
                    skipped_count INTEGER NOT NULL DEFAULT 0,
                    skipped_reasons_json TEXT NOT NULL DEFAULT '[]',
                    dir_rank_json TEXT NOT NULL DEFAULT '[]',
                    app_rank_json TEXT NOT NULL DEFAULT '[]',
                    type_breakdown_json TEXT NOT NULL DEFAULT '[]',
                    note TEXT NOT NULL DEFAULT ''
                );

                CREATE TABLE IF NOT EXISTS snapshot_files (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    snapshot_id TEXT NOT NULL,
                    volume_id TEXT NOT NULL,
                    rel_path TEXT NOT NULL,
                    abs_path TEXT NOT NULL,
                    top_dir TEXT NOT NULL,
                    ext TEXT NOT NULL,
                    size_bytes INTEGER NOT NULL,
                    mtime REAL NOT NULL,
                    atime REAL NOT NULL,
                    inode INTEGER NOT NULL DEFAULT 0,
                    nlink INTEGER NOT NULL DEFAULT 1,
                    app_owner TEXT NOT NULL,
                    app_category TEXT NOT NULL,
                    safety_class TEXT NOT NULL, -- whitelist_regenerable | review_required | protected
                    rule_id TEXT NOT NULL DEFAULT '',
                    quick_hash TEXT NOT NULL DEFAULT '',
                    sha256 TEXT NOT NULL DEFAULT '',
                    FOREIGN KEY(snapshot_id) REFERENCES snapshots(snapshot_id) ON DELETE CASCADE
                );

                CREATE INDEX IF NOT EXISTS idx_snap_files_snap ON snapshot_files(snapshot_id);
                CREATE INDEX IF NOT EXISTS idx_snap_files_size ON snapshot_files(size_bytes);
                CREATE INDEX IF NOT EXISTS idx_snap_files_rule ON snapshot_files(snapshot_id, rule_id);

                CREATE TABLE IF NOT EXISTS rule_policies (
                    volume_id TEXT NOT NULL,
                    rule_id TEXT NOT NULL,
                    previewed INTEGER NOT NULL DEFAULT 0,
                    previewed_at REAL,
                    authorized INTEGER NOT NULL DEFAULT 0,
                    authorized_at REAL,
                    enabled INTEGER NOT NULL DEFAULT 1,
                    min_age_days INTEGER NOT NULL DEFAULT 7,
                    min_size_bytes INTEGER NOT NULL DEFAULT 0,
                    excluded_paths_json TEXT NOT NULL DEFAULT '[]',
                    total_cleaned_bytes INTEGER NOT NULL DEFAULT 0,
                    total_cleaned_count INTEGER NOT NULL DEFAULT 0,
                    last_cleaned_at REAL,
                    PRIMARY KEY (volume_id, rule_id)
                );

                CREATE TABLE IF NOT EXISTS authorization_scopes (
                    volume_id TEXT NOT NULL,
                    rule_id TEXT NOT NULL DEFAULT '',
                    fingerprint TEXT NOT NULL,
                    paths_json TEXT NOT NULL,
                    PRIMARY KEY(volume_id,rule_id)
                );

                CREATE TABLE IF NOT EXISTS protected_paths (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    path_pattern TEXT NOT NULL UNIQUE,
                    reason TEXT NOT NULL,
                    is_builtin INTEGER NOT NULL DEFAULT 0,
                    created_at REAL NOT NULL
                );

                CREATE TABLE IF NOT EXISTS schedules (
                    schedule_id TEXT PRIMARY KEY,
                    volume_id TEXT NOT NULL,
                    task_kind TEXT NOT NULL, -- cleanup | backup
                    cadence TEXT NOT NULL, -- daily | weekly | monthly
                    time_hhmm TEXT NOT NULL DEFAULT '03:00',
                    weekday INTEGER NOT NULL DEFAULT 0, -- 0=Mon..6=Sun
                    monthday INTEGER NOT NULL DEFAULT 1, -- 1..28
                    rule_ids_json TEXT NOT NULL DEFAULT '[]',
                    source_paths_json TEXT NOT NULL DEFAULT '[]',
                    backup_format TEXT NOT NULL DEFAULT 'zip',
                    min_reclaim_bytes INTEGER NOT NULL DEFAULT 1048576,
                    require_idle_sec INTEGER NOT NULL DEFAULT 180,
                    pause_on_battery INTEGER NOT NULL DEFAULT 1,
                    pause_on_game INTEGER NOT NULL DEFAULT 1,
                    missed_policy TEXT NOT NULL DEFAULT 'run_on_next_check', -- run_on_next_check | skip_to_next | notify_only
                    enabled INTEGER NOT NULL DEFAULT 1,
                    paused INTEGER NOT NULL DEFAULT 0,
                    last_run_at REAL,
                    next_run_at REAL NOT NULL,
                    last_status TEXT NOT NULL DEFAULT 'idle',
                    last_message TEXT NOT NULL DEFAULT '',
                    created_at REAL NOT NULL
                );

                CREATE TABLE IF NOT EXISTS backups (
                    backup_id TEXT PRIMARY KEY,
                    backup_kind TEXT NOT NULL, -- pre_cleanup | manual | scheduled
                    volume_id TEXT NOT NULL,
                    volume_label TEXT NOT NULL,
                    archive_path TEXT NOT NULL,
                    manifest_path TEXT NOT NULL,
                    archive_format TEXT NOT NULL, -- zip | 7z
                    compression_level INTEGER NOT NULL DEFAULT 5,
                    encrypted INTEGER NOT NULL DEFAULT 0,
                    important_locked INTEGER NOT NULL DEFAULT 0,
                    retention_days INTEGER NOT NULL DEFAULT 30,
                    expires_at REAL,
                    file_count INTEGER NOT NULL,
                    source_bytes INTEGER NOT NULL,
                    archive_bytes INTEGER NOT NULL,
                    archive_sha256 TEXT NOT NULL,
                    same_physical_disk INTEGER NOT NULL DEFAULT 0,
                    same_disk_warning TEXT NOT NULL DEFAULT '',
                    verified_status TEXT NOT NULL DEFAULT 'verified',
                    verified_at REAL NOT NULL,
                    created_at REAL NOT NULL,
                    status TEXT NOT NULL DEFAULT 'active', -- active | expired | deleted | corrupted
                    note TEXT NOT NULL DEFAULT ''
                );

                CREATE TABLE IF NOT EXISTS action_logs (
                    log_id INTEGER PRIMARY KEY AUTOINCREMENT,
                    created_at REAL NOT NULL,
                    volume_id TEXT NOT NULL DEFAULT '',
                    action_type TEXT NOT NULL, -- scan | preview | auth | backup | cleanup | restore | schedule | drift
                    status TEXT NOT NULL, -- ok | warning | aborted | error
                    gross_freed_bytes INTEGER NOT NULL DEFAULT 0,
                    backup_occupied_bytes INTEGER NOT NULL DEFAULT 0,
                    net_freed_bytes INTEGER NOT NULL DEFAULT 0,
                    summary TEXT NOT NULL,
                    details_json TEXT NOT NULL DEFAULT '{}'
                );

                CREATE TABLE IF NOT EXISTS app_settings (
                    key TEXT PRIMARY KEY,
                    value_json TEXT NOT NULL
                );
                """
            )

    def get_setting(self, key: str, default: Any = None) -> Any:
        with self._lock, self._connect() as conn:
            row = conn.execute("SELECT value_json FROM app_settings WHERE key = ?", (key,)).fetchone()
            if not row:
                return default
            return json.loads(row["value_json"])

    def set_setting(self, key: str, value: Any) -> None:
        with self._lock, self._connect() as conn:
            conn.execute(
                "INSERT INTO app_settings(key, value_json) VALUES(?, ?) "
                "ON CONFLICT(key) DO UPDATE SET value_json = excluded.value_json",
                (key, json.dumps(value, ensure_ascii=False)),
            )

    def add_log(
        self,
        action_type: str,
        status: str,
        summary: str,
        volume_id: str = "",
        gross_freed_bytes: int = 0,
        backup_occupied_bytes: int = 0,
        net_freed_bytes: int = 0,
        details: Optional[Dict[str, Any]] = None,
    ) -> int:
        now = time.time()
        with self._lock, self._connect() as conn:
            cur = conn.execute(
                """
                INSERT INTO action_logs(
                    created_at, volume_id, action_type, status,
                    gross_freed_bytes, backup_occupied_bytes, net_freed_bytes,
                    summary, details_json
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    now,
                    volume_id,
                    action_type,
                    status,
                    int(gross_freed_bytes),
                    int(backup_occupied_bytes),
                    int(net_freed_bytes),
                    summary,
                    json.dumps(details or {}, ensure_ascii=False),
                ),
            )
            return int(cur.lastrowid)

    def list_logs(self, volume_id: Optional[str] = None, limit: int = 100) -> List[Dict[str, Any]]:
        with self._lock, self._connect() as conn:
            if volume_id:
                rows = conn.execute(
                    "SELECT * FROM action_logs WHERE volume_id = ? ORDER BY log_id DESC LIMIT ?",
                    (volume_id, limit),
                ).fetchall()
            else:
                rows = conn.execute(
                    "SELECT * FROM action_logs ORDER BY log_id DESC LIMIT ?",
                    (limit,),
                ).fetchall()
            out = []
            for r in rows:
                d = dict(r)
                d["details"] = json.loads(d.pop("details_json", "{}"))
                out.append(d)
            return out

    # ---------------- 虚拟测试卷与自选目录 ----------------
    def upsert_virtual_volume(self, vv: Dict[str, Any]) -> None:
        now = time.time()
        with self._lock, self._connect() as conn:
            conn.execute(
                """
                INSERT INTO virtual_volumes(
                    volume_id, mount_point, drive_letter, label, serial_hex, volume_guid,
                    physical_disk_id, physical_disk_model, is_removable, quota_bytes,
                    free_bytes_override, online, created_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(volume_id) DO UPDATE SET
                    mount_point = excluded.mount_point,
                    drive_letter = excluded.drive_letter,
                    label = excluded.label,
                    serial_hex = excluded.serial_hex,
                    volume_guid = excluded.volume_guid,
                    physical_disk_id = excluded.physical_disk_id,
                    physical_disk_model = excluded.physical_disk_model,
                    is_removable = excluded.is_removable,
                    quota_bytes = excluded.quota_bytes,
                    free_bytes_override = excluded.free_bytes_override,
                    online = excluded.online
                """,
                (
                    vv["volume_id"],
                    str(vv["mount_point"]),
                    vv.get("drive_letter", "V:"),
                    vv.get("label", "隔离测试卷"),
                    vv.get("serial_hex", "TEST0001"),
                    vv.get("volume_guid", f"Volume{{{vv['volume_id']}}}"),
                    vv.get("physical_disk_id", "phys-virtual-0"),
                    vv.get("physical_disk_model", "DiskTrace Isolated Virtual Disk"),
                    1 if vv.get("is_removable") else 0,
                    int(vv.get("quota_bytes", 500 * 1024 * 1024)),
                    vv.get("free_bytes_override"),
                    1 if vv.get("online", True) else 0,
                    now,
                ),
            )

    def list_virtual_volumes(self) -> List[Dict[str, Any]]:
        with self._lock, self._connect() as conn:
            rows = conn.execute("SELECT * FROM virtual_volumes ORDER BY created_at ASC").fetchall()
            return [dict(r) for r in rows]

    def delete_virtual_volume(self, volume_id: str) -> None:
        with self._lock, self._connect() as conn:
            conn.execute("DELETE FROM virtual_volumes WHERE volume_id = ?", (volume_id,))

    def add_custom_dir(self, dir_id: str, path: str, alias: str, label: str, is_virtual_test: bool = False) -> None:
        now = time.time()
        with self._lock, self._connect() as conn:
            conn.execute(
                """
                INSERT INTO custom_dirs(dir_id, path, alias, label, is_virtual_test, created_at)
                VALUES (?, ?, ?, ?, ?, ?)
                ON CONFLICT(path) DO UPDATE SET alias = excluded.alias, label = excluded.label
                """,
                (dir_id, path, alias, label, 1 if is_virtual_test else 0, now),
            )

    def list_custom_dirs(self) -> List[Dict[str, Any]]:
        with self._lock, self._connect() as conn:
            rows = conn.execute("SELECT * FROM custom_dirs ORDER BY created_at ASC").fetchall()
            return [dict(r) for r in rows]

    def remove_custom_dir(self, dir_id: str) -> None:
        with self._lock, self._connect() as conn:
            conn.execute("DELETE FROM custom_dirs WHERE dir_id = ?", (dir_id,))

    # ---------------- 卷身份登记与盘符漂移 / 设备更换识别 ----------------
    def sync_discovered_volumes(self, volumes: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
        """将当前探测到的卷与历史登记记录对比，自动识别：
        1) 同一卷盘符漂移（例如原 E: 变为 F:，保持历史快照与清理策略不丢失，同时标记漂移）
        2) 盘符被新设备复用（例如原 E: 移动盘拔出，另一块新 U 盘插入同为 E:，绝不继承旧 E: 的清理授权！）
        """
        now = time.time()
        enriched: List[Dict[str, Any]] = []
        with self._lock, self._connect() as conn:
            existing_rows = conn.execute("SELECT * FROM registered_volumes").fetchall()
            by_id = {r["volume_id"]: dict(r) for r in existing_rows}
            # 查找历史上曾使用某盘符的所有卷（含当前盘符及漂移前曾用过的历史盘符！）
            by_letter: Dict[str, List[Dict[str, Any]]] = {}
            for r in existing_rows:
                rd = dict(r)
                seen_letters = {rd["drive_letter"]}
                for ev in json.loads(rd.get("drift_history_json") or "[]"):
                    if ev.get("old_letter"):
                        seen_letters.add(ev["old_letter"])
                    if ev.get("new_letter"):
                        seen_letters.add(ev["new_letter"])
                for sl in seen_letters:
                    by_letter.setdefault(sl, []).append(rd)

            for v in volumes:
                vid = v["volume_id"]
                cur_letter = v["drive_letter"]
                drift_msgs: List[str] = []

                # 情况 A：已知卷身份，但盘符或挂载点发生变化（盘符漂移）
                if vid in by_id:
                    prev = by_id[vid]
                    history = json.loads(prev["drift_history_json"] or "[]")
                    if prev["drive_letter"] != cur_letter:
                        msg = (
                            f"检测到盘符漂移：卷 [{v['label']}] ({v['serial_hex']}) "
                            f"曾挂载于 {prev['drive_letter']}，现漂移为 {cur_letter}。已按唯一卷身份继承历史快照。"
                        )
                        drift_msgs.append(msg)
                        history.append(
                            {
                                "time": now,
                                "event": "letter_drift",
                                "old_letter": prev["drive_letter"],
                                "new_letter": cur_letter,
                            }
                        )
                    conn.execute(
                        """
                        UPDATE registered_volumes SET
                            mount_point = ?, drive_letter = ?, label = ?, fs_type = ?,
                            physical_disk_id = ?, physical_disk_model = ?,
                            last_seen_at = ?, drift_history_json = ?
                        WHERE volume_id = ?
                        """,
                        (
                            v["mount_point"],
                            cur_letter,
                            v["label"],
                            v["fs_type"],
                            v["physical_disk_id"],
                            v["physical_disk_model"],
                            now,
                            json.dumps(history, ensure_ascii=False),
                            vid,
                        ),
                    )
                    # 保留最近一次盘符漂移或盘符复用警告提示，供后续查询展示
                    if not drift_msgs and history:
                        last_ev = history[-1]
                        if last_ev.get("event") == "letter_drift" and last_ev.get("new_letter") == cur_letter:
                            drift_msgs.append(
                                f"检测到盘符漂移：卷 [{v['label']}] ({v['serial_hex']}) 曾挂载于 {last_ev['old_letter']}，现漂移为 {cur_letter}。"
                            )
                        elif last_ev.get("event") == "letter_reused_by_new_device" and last_ev.get("drive_letter") == cur_letter:
                            drift_msgs.append(
                                f"检测到设备更换/盘符复用：盘符 {cur_letter} 此前属于序列号 ({last_ev.get('previous_serial')})，当前为新设备 ({v['serial_hex']})，已强制重置为默认只读。"
                            )
                    # A real volume is never authorized merely because the
                    # legacy database stored a boolean; explicit scopes are required.
                    scope = conn.execute("SELECT 1 FROM authorization_scopes WHERE volume_id=? AND rule_id=''", (vid,)).fetchone()
                    v["write_authorized"] = bool(prev["write_authorized"]) and (
                        bool(v.get("is_virtual_test")) or bool(scope and v.get("identity_verified"))
                    )
                    v["authorized_at"] = prev["authorized_at"]
                    v["drift_history"] = history
                else:
                    # 情况 B：全新卷身份，检查其盘符是否曾被其他卷占用（盘符复用 / 设备更换）
                    prev_same_letter = [
                        old for old in by_letter.get(cur_letter, []) if old["volume_id"] != vid and cur_letter.endswith(":")
                    ]
                    history = []
                    if prev_same_letter:
                        old_v = prev_same_letter[-1]
                        msg = (
                            f"检测到设备更换/盘符复用：盘符 {cur_letter} 此前属于卷 [{old_v['label']}] "
                            f"({old_v['serial_hex']})，当前为新设备 [{v['label']}] ({v['serial_hex']})。"
                            f"已强制隔离为只读默认状态，不继承原盘符的任何清理授权。"
                        )
                        drift_msgs.append(msg)
                        history.append(
                            {
                                "time": now,
                                "event": "letter_reused_by_new_device",
                                "drive_letter": cur_letter,
                                "previous_volume_id": old_v["volume_id"],
                                "previous_serial": old_v["serial_hex"],
                            }
                        )
                    conn.execute(
                        """
                        INSERT INTO registered_volumes(
                            volume_id, mount_point, drive_letter, label, fs_type,
                            serial_hex, volume_guid, drive_type, is_removable, is_virtual_test,
                            physical_disk_id, physical_disk_model, write_authorized,
                            authorized_at, first_seen_at, last_seen_at, drift_history_json
                        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 0, NULL, ?, ?, ?)
                        """,
                        (
                            vid,
                            v["mount_point"],
                            cur_letter,
                            v["label"],
                            v["fs_type"],
                            v["serial_hex"],
                            v["volume_guid"],
                            v["drive_type"],
                            1 if v["is_removable"] else 0,
                            1 if v.get("is_virtual_test") else 0,
                            v["physical_disk_id"],
                            v["physical_disk_model"],
                            now,
                            now,
                            json.dumps(history, ensure_ascii=False),
                        ),
                    )
                    v["write_authorized"] = False
                    v["authorized_at"] = None
                    v["drift_history"] = history

                if drift_msgs:
                    v["drift_notice"] = "；".join(drift_msgs)
                enriched.append(v)

        for v in enriched:
            if v.get("drift_notice"):
                self.add_log("drift", "warning", v["drift_notice"], volume_id=v["volume_id"])
        return enriched

    def get_registered_volume(self, volume_id: str) -> Optional[Dict[str, Any]]:
        with self._lock, self._connect() as conn:
            row = conn.execute("SELECT * FROM registered_volumes WHERE volume_id = ?", (volume_id,)).fetchone()
            return dict(row) if row else None

    def set_volume_authorization(self, volume_id: str, authorized: bool) -> None:
        now = time.time() if authorized else None
        with self._lock, self._connect() as conn:
            conn.execute(
                "UPDATE registered_volumes SET write_authorized = ?, authorized_at = ? WHERE volume_id = ?",
                (1 if authorized else 0, now, volume_id),
            )
            if not authorized:
                conn.execute("DELETE FROM authorization_scopes WHERE volume_id=?", (volume_id,))
                conn.execute("UPDATE rule_policies SET authorized=0, previewed=0, authorized_at=NULL,previewed_at=NULL WHERE volume_id=?", (volume_id,))

    def set_authorization_scope(self, volume_id: str, fingerprint: str, paths: List[Dict[str, str]],
                                rule_id: str = "") -> None:
        if not paths:
            raise ValueError("Empty authorization scope")
        with self._lock, self._connect() as conn:
            conn.execute(
                "INSERT INTO authorization_scopes(volume_id,rule_id,fingerprint,paths_json) VALUES(?,?,?,?) "
                "ON CONFLICT(volume_id,rule_id) DO UPDATE SET fingerprint=excluded.fingerprint,paths_json=excluded.paths_json",
                (volume_id, rule_id, fingerprint, json.dumps(paths, ensure_ascii=False)),
            )
            if not rule_id:
                conn.execute("UPDATE registered_volumes SET write_authorized=1, authorized_at=? WHERE volume_id=?",
                             (time.time(),volume_id))

    def get_authorization_scope(self, volume_id: str, rule_id: str = "") -> Optional[Dict[str, Any]]:
        with self._lock, self._connect() as conn:
            row = conn.execute("SELECT * FROM authorization_scopes WHERE volume_id=? AND rule_id=?",
                               (volume_id,rule_id)).fetchone()
            return {"fingerprint": row["fingerprint"], "paths": json.loads(row["paths_json"])} if row else None

    def get_volume_scope(self, volume_id: str) -> List[str]:
        scope = self.get_authorization_scope(volume_id)
        return [p["path"] for p in scope["paths"]] if scope else []

    def revoke_rule_scope(self, volume_id: str, rule_id: str) -> None:
        with self._lock, self._connect() as conn:
            conn.execute("DELETE FROM authorization_scopes WHERE volume_id=? AND rule_id=?", (volume_id,rule_id))

    # ---------------- 保护名单 ----------------
    def ensure_builtin_protected_paths(self, patterns: List[Dict[str, str]]) -> None:
        now = time.time()
        with self._lock, self._connect() as conn:
            for item in patterns:
                conn.execute(
                    """
                    INSERT OR IGNORE INTO protected_paths(path_pattern, reason, is_builtin, created_at)
                    VALUES (?, ?, 1, ?)
                    """,
                    (item["pattern"], item["reason"], now),
                )

    def list_protected_paths(self) -> List[Dict[str, Any]]:
        with self._lock, self._connect() as conn:
            rows = conn.execute("SELECT * FROM protected_paths ORDER BY is_builtin DESC, id ASC").fetchall()
            return [dict(r) for r in rows]

    def add_protected_path(self, path_pattern: str, reason: str = "用户自定义保护目录/规则") -> None:
        now = time.time()
        with self._lock, self._connect() as conn:
            conn.execute(
                """
                INSERT INTO protected_paths(path_pattern, reason, is_builtin, created_at)
                VALUES (?, ?, 0, ?)
                ON CONFLICT(path_pattern) DO UPDATE SET reason = excluded.reason
                """,
                (path_pattern.strip(), reason, now),
            )

    def remove_protected_path(self, item_id: int) -> bool:
        with self._lock, self._connect() as conn:
            cur = conn.execute("DELETE FROM protected_paths WHERE id = ? AND is_builtin = 0", (item_id,))
            return cur.rowcount > 0

    # ---------------- 规则授权与自定义调整 ----------------
    def get_rule_policy(self, volume_id: str, rule_id: str, default_age_days: int = 7) -> Dict[str, Any]:
        with self._lock, self._connect() as conn:
            row = conn.execute(
                "SELECT * FROM rule_policies WHERE volume_id = ? AND rule_id = ?",
                (volume_id, rule_id),
            ).fetchone()
            if not row:
                return {
                    "volume_id": volume_id,
                    "rule_id": rule_id,
                    "previewed": False,
                    "previewed_at": None,
                    "authorized": False,
                    "authorized_at": None,
                    "enabled": True,
                    "min_age_days": default_age_days,
                    "min_size_bytes": 0,
                    "excluded_paths": [],
                    "scope_paths": [],
                    "total_cleaned_bytes": 0,
                    "total_cleaned_count": 0,
                    "last_cleaned_at": None,
                }
            d = dict(row)
            d["previewed"] = bool(d["previewed"])
            d["authorized"] = bool(d["authorized"])
            d["enabled"] = bool(d["enabled"])
            d["excluded_paths"] = json.loads(d.pop("excluded_paths_json", "[]"))
            scope = conn.execute("SELECT paths_json FROM authorization_scopes WHERE volume_id=? AND rule_id=?",
                                 (volume_id,rule_id)).fetchone()
            d["scope_paths"] = [i["path"] for i in json.loads(scope["paths_json"])] if scope else []
            return d

    def upsert_rule_policy(self, volume_id: str, rule_id: str, updates: Dict[str, Any], default_age_days: int = 7) -> Dict[str, Any]:
        current = self.get_rule_policy(volume_id, rule_id, default_age_days=default_age_days)
        current.update(updates)
        with self._lock, self._connect() as conn:
            conn.execute(
                """
                INSERT INTO rule_policies(
                    volume_id, rule_id, previewed, previewed_at, authorized, authorized_at,
                    enabled, min_age_days, min_size_bytes, excluded_paths_json,
                    total_cleaned_bytes, total_cleaned_count, last_cleaned_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(volume_id, rule_id) DO UPDATE SET
                    previewed = excluded.previewed,
                    previewed_at = excluded.previewed_at,
                    authorized = excluded.authorized,
                    authorized_at = excluded.authorized_at,
                    enabled = excluded.enabled,
                    min_age_days = excluded.min_age_days,
                    min_size_bytes = excluded.min_size_bytes,
                    excluded_paths_json = excluded.excluded_paths_json,
                    total_cleaned_bytes = excluded.total_cleaned_bytes,
                    total_cleaned_count = excluded.total_cleaned_count,
                    last_cleaned_at = excluded.last_cleaned_at
                """,
                (
                    volume_id,
                    rule_id,
                    1 if current["previewed"] else 0,
                    current["previewed_at"],
                    1 if current["authorized"] else 0,
                    current["authorized_at"],
                    1 if current["enabled"] else 0,
                    int(current["min_age_days"]),
                    int(current["min_size_bytes"]),
                    json.dumps(current["excluded_paths"], ensure_ascii=False),
                    int(current["total_cleaned_bytes"]),
                    int(current["total_cleaned_count"]),
                    current["last_cleaned_at"],
                ),
            )
        return self.get_rule_policy(volume_id, rule_id, default_age_days=default_age_days)

    # ---------------- 快照持久化 ----------------
    def save_snapshot(self, meta: Dict[str, Any], files: List[Dict[str, Any]]) -> None:
        with self._lock, self._connect() as conn:
            conn.execute(
                """
                INSERT INTO snapshots(
                    snapshot_id, volume_id, mount_point, drive_letter, created_at,
                    duration_ms, status, total_files, total_dirs, scanned_bytes,
                    skipped_count, skipped_reasons_json, dir_rank_json, app_rank_json,
                    type_breakdown_json, note
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    meta["snapshot_id"],
                    meta["volume_id"],
                    meta["mount_point"],
                    meta["drive_letter"],
                    meta["created_at"],
                    int(meta["duration_ms"]),
                    meta["status"],
                    int(meta["total_files"]),
                    int(meta["total_dirs"]),
                    int(meta["scanned_bytes"]),
                    int(meta.get("skipped_count", 0)),
                    json.dumps(meta.get("skipped_reasons", []), ensure_ascii=False),
                    json.dumps(meta.get("dir_rank", []), ensure_ascii=False),
                    json.dumps(meta.get("app_rank", []), ensure_ascii=False),
                    json.dumps(meta.get("type_breakdown", []), ensure_ascii=False),
                    meta.get("note", ""),
                ),
            )
            if files:
                conn.executemany(
                    """
                    INSERT INTO snapshot_files(
                        snapshot_id, volume_id, rel_path, abs_path, top_dir, ext,
                        size_bytes, mtime, atime, inode, nlink, app_owner, app_category,
                        safety_class, rule_id, quick_hash, sha256
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    [
                        (
                            meta["snapshot_id"],
                            meta["volume_id"],
                            f["rel_path"],
                            f["abs_path"],
                            f["top_dir"],
                            f["ext"],
                            int(f["size_bytes"]),
                            float(f["mtime"]),
                            float(f["atime"]),
                            int(f.get("inode", 0)),
                            int(f.get("nlink", 1)),
                            f["app_owner"],
                            f["app_category"],
                            f["safety_class"],
                            f.get("rule_id", ""),
                            f.get("quick_hash", ""),
                            f.get("sha256", ""),
                        )
                        for f in files
                    ],
                )

    def list_snapshots(self, volume_id: Optional[str] = None, limit: int = 30) -> List[Dict[str, Any]]:
        with self._lock, self._connect() as conn:
            if volume_id:
                rows = conn.execute(
                    "SELECT * FROM snapshots WHERE volume_id = ? ORDER BY created_at DESC LIMIT ?",
                    (volume_id, limit),
                ).fetchall()
            else:
                rows = conn.execute(
                    "SELECT * FROM snapshots ORDER BY created_at DESC LIMIT ?",
                    (limit,),
                ).fetchall()
            out = []
            for r in rows:
                d = dict(r)
                d["skipped_reasons"] = json.loads(d.pop("skipped_reasons_json", "[]"))
                d["dir_rank"] = json.loads(d.pop("dir_rank_json", "[]"))
                d["app_rank"] = json.loads(d.pop("app_rank_json", "[]"))
                d["type_breakdown"] = json.loads(d.pop("type_breakdown_json", "[]"))
                out.append(d)
            return out

    def get_snapshot(self, snapshot_id: str) -> Optional[Dict[str, Any]]:
        with self._lock, self._connect() as conn:
            row = conn.execute("SELECT * FROM snapshots WHERE snapshot_id = ?", (snapshot_id,)).fetchone()
            if not row:
                return None
            d = dict(row)
            d["skipped_reasons"] = json.loads(d.pop("skipped_reasons_json", "[]"))
            d["dir_rank"] = json.loads(d.pop("dir_rank_json", "[]"))
            d["app_rank"] = json.loads(d.pop("app_rank_json", "[]"))
            d["type_breakdown"] = json.loads(d.pop("type_breakdown_json", "[]"))
            return d

    def get_latest_snapshot(self, volume_id: str) -> Optional[Dict[str, Any]]:
        snaps = self.list_snapshots(volume_id=volume_id, limit=1)
        return snaps[0] if snaps else None

    def get_snapshot_files(
        self,
        snapshot_id: str,
        min_size: Optional[int] = None,
        max_size: Optional[int] = None,
        ext_filter: Optional[str] = None,
        owner_filter: Optional[str] = None,
        limit: int = 5000,
    ) -> List[Dict[str, Any]]:
        clauses = ["snapshot_id = ?"]
        params: List[Any] = [snapshot_id]
        if min_size is not None:
            clauses.append("size_bytes >= ?")
            params.append(int(min_size))
        if max_size is not None:
            clauses.append("size_bytes <= ?")
            params.append(int(max_size))
        if ext_filter:
            clauses.append("ext = ?")
            params.append(ext_filter.lower())
        if owner_filter:
            clauses.append("app_owner = ?")
            params.append(owner_filter)
        params.append(int(limit))
        sql = f"SELECT * FROM snapshot_files WHERE {' AND '.join(clauses)} ORDER BY size_bytes DESC LIMIT ?"
        with self._lock, self._connect() as conn:
            rows = conn.execute(sql, params).fetchall()
            return [dict(r) for r in rows]

    def update_file_hashes(self, updates: List[tuple[str, str, int]]) -> None:
        if not updates:
            return
        with self._lock, self._connect() as conn:
            conn.executemany(
                "UPDATE snapshot_files SET quick_hash = ?, sha256 = ? WHERE id = ?",
                updates,
            )

    # ---------------- 备份中心账本 ----------------
    def save_backup(self, rec: Dict[str, Any]) -> None:
        with self._lock, self._connect() as conn:
            conn.execute(
                """
                INSERT INTO backups(
                    backup_id, backup_kind, volume_id, volume_label, archive_path, manifest_path,
                    archive_format, compression_level, encrypted, important_locked,
                    retention_days, expires_at, file_count, source_bytes, archive_bytes,
                    archive_sha256, same_physical_disk, same_disk_warning,
                    verified_status, verified_at, created_at, status, note
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    rec["backup_id"],
                    rec["backup_kind"],
                    rec["volume_id"],
                    rec["volume_label"],
                    rec["archive_path"],
                    rec["manifest_path"],
                    rec["archive_format"],
                    int(rec.get("compression_level", 5)),
                    1 if rec.get("encrypted") else 0,
                    1 if rec.get("important_locked") else 0,
                    int(rec.get("retention_days", 30)),
                    rec.get("expires_at"),
                    int(rec["file_count"]),
                    int(rec["source_bytes"]),
                    int(rec["archive_bytes"]),
                    rec["archive_sha256"],
                    1 if rec.get("same_physical_disk") else 0,
                    rec.get("same_disk_warning", ""),
                    rec.get("verified_status", "verified"),
                    rec["verified_at"],
                    rec["created_at"],
                    rec.get("status", "active"),
                    rec.get("note", ""),
                ),
            )

    def list_backups(self, volume_id: Optional[str] = None) -> List[Dict[str, Any]]:
        with self._lock, self._connect() as conn:
            if volume_id:
                rows = conn.execute(
                    "SELECT * FROM backups WHERE volume_id = ? ORDER BY created_at DESC",
                    (volume_id,),
                ).fetchall()
            else:
                rows = conn.execute("SELECT * FROM backups ORDER BY created_at DESC").fetchall()
            out = []
            now = time.time()
            for r in rows:
                d = dict(r)
                d["encrypted"] = bool(d["encrypted"])
                d["important_locked"] = bool(d["important_locked"])
                d["same_physical_disk"] = bool(d["same_physical_disk"])
                d["is_expired"] = bool(
                    not d["important_locked"]
                    and d["expires_at"] is not None
                    and d["expires_at"] <= now
                    and d["status"] == "active"
                )
                d["due_soon"] = bool(
                    not d["important_locked"]
                    and d["expires_at"] is not None
                    and 0 < (d["expires_at"] - now) <= 3 * 86400
                    and d["status"] == "active"
                )
                out.append(d)
            return out

    def get_backup(self, backup_id: str) -> Optional[Dict[str, Any]]:
        for b in self.list_backups():
            if b["backup_id"] == backup_id:
                return b
        return None

    def update_backup(self, backup_id: str, updates: Dict[str, Any]) -> None:
        if not updates:
            return
        cols = []
        vals = []
        for k, v in updates.items():
            cols.append(f"{k} = ?")
            if isinstance(v, bool):
                vals.append(1 if v else 0)
            else:
                vals.append(v)
        vals.append(backup_id)
        with self._lock, self._connect() as conn:
            conn.execute(f"UPDATE backups SET {', '.join(cols)} WHERE backup_id = ?", vals)

    # ---------------- 计划调度持久化 ----------------
    def upsert_schedule(self, sched: Dict[str, Any]) -> None:
        with self._lock, self._connect() as conn:
            conn.execute(
                """
                INSERT INTO schedules(
                    schedule_id, volume_id, task_kind, cadence, time_hhmm, weekday, monthday,
                    rule_ids_json, source_paths_json, backup_format, min_reclaim_bytes,
                    require_idle_sec, pause_on_battery, pause_on_game, missed_policy,
                    enabled, paused, last_run_at, next_run_at, last_status, last_message, created_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(schedule_id) DO UPDATE SET
                    cadence = excluded.cadence,
                    time_hhmm = excluded.time_hhmm,
                    weekday = excluded.weekday,
                    monthday = excluded.monthday,
                    rule_ids_json = excluded.rule_ids_json,
                    source_paths_json = excluded.source_paths_json,
                    backup_format = excluded.backup_format,
                    min_reclaim_bytes = excluded.min_reclaim_bytes,
                    require_idle_sec = excluded.require_idle_sec,
                    pause_on_battery = excluded.pause_on_battery,
                    pause_on_game = excluded.pause_on_game,
                    missed_policy = excluded.missed_policy,
                    enabled = excluded.enabled,
                    paused = excluded.paused,
                    last_run_at = excluded.last_run_at,
                    next_run_at = excluded.next_run_at,
                    last_status = excluded.last_status,
                    last_message = excluded.last_message
                """,
                (
                    sched["schedule_id"],
                    sched["volume_id"],
                    sched["task_kind"],
                    sched["cadence"],
                    sched.get("time_hhmm", "03:00"),
                    int(sched.get("weekday", 0)),
                    int(sched.get("monthday", 1)),
                    json.dumps(sched.get("rule_ids", []), ensure_ascii=False),
                    json.dumps(sched.get("source_paths", []), ensure_ascii=False),
                    sched.get("backup_format", "zip"),
                    int(sched.get("min_reclaim_bytes", 1048576)),
                    int(sched.get("require_idle_sec", 180)),
                    1 if sched.get("pause_on_battery", True) else 0,
                    1 if sched.get("pause_on_game", True) else 0,
                    sched.get("missed_policy", "run_on_next_check"),
                    1 if sched.get("enabled", True) else 0,
                    1 if sched.get("paused", False) else 0,
                    sched.get("last_run_at"),
                    float(sched["next_run_at"]),
                    sched.get("last_status", "idle"),
                    sched.get("last_message", ""),
                    float(sched.get("created_at", time.time())),
                ),
            )

    def list_schedules(self, volume_id: Optional[str] = None) -> List[Dict[str, Any]]:
        with self._lock, self._connect() as conn:
            if volume_id:
                rows = conn.execute(
                    "SELECT * FROM schedules WHERE volume_id = ? ORDER BY created_at DESC",
                    (volume_id,),
                ).fetchall()
            else:
                rows = conn.execute("SELECT * FROM schedules ORDER BY created_at DESC").fetchall()
            out = []
            for r in rows:
                d = dict(r)
                d["rule_ids"] = json.loads(d.pop("rule_ids_json", "[]"))
                d["source_paths"] = json.loads(d.pop("source_paths_json", "[]"))
                d["pause_on_battery"] = bool(d["pause_on_battery"])
                d["pause_on_game"] = bool(d["pause_on_game"])
                d["enabled"] = bool(d["enabled"])
                d["paused"] = bool(d["paused"])
                out.append(d)
            return out

    def get_schedule(self, schedule_id: str) -> Optional[Dict[str, Any]]:
        for s in self.list_schedules():
            if s["schedule_id"] == schedule_id:
                return s
        return None

    def delete_schedule(self, schedule_id: str) -> None:
        with self._lock, self._connect() as conn:
            conn.execute("DELETE FROM schedules WHERE schedule_id = ?", (schedule_id,))

    def get_cleanup_statistics(self, volume_id: Optional[str] = None) -> Dict[str, Any]:
        with self._lock, self._connect() as conn:
            where = "WHERE action_type = 'cleanup' AND status = 'ok'"
            params: List[Any] = []
            if volume_id:
                where += " AND volume_id = ?"
                params.append(volume_id)
            row = conn.execute(
                f"""
                SELECT
                    COUNT(*) AS run_count,
                    COALESCE(SUM(gross_freed_bytes), 0) AS total_gross_freed,
                    COALESCE(SUM(backup_occupied_bytes), 0) AS total_backup_bytes,
                    COALESCE(SUM(net_freed_bytes), 0) AS total_net_freed
                FROM action_logs {where}
                """,
                params,
            ).fetchone()
            b_where = "WHERE status = 'active'"
            b_params: List[Any] = []
            if volume_id:
                b_where += " AND volume_id = ?"
                b_params.append(volume_id)
            brow = conn.execute(
                f"SELECT COUNT(*) AS active_backups, COALESCE(SUM(archive_bytes), 0) AS active_backup_bytes FROM backups {b_where}",
                b_params,
            ).fetchone()
            return {
                "cleanup_runs": int(row["run_count"]),
                "gross_freed_bytes": int(row["total_gross_freed"]),
                "backup_occupied_bytes": int(brow["active_backup_bytes"]),
                "historical_backup_bytes": int(row["total_backup_bytes"]),
                # Active archives include manual backups and other disks. The
                # operation log already accounts for reuse and manifest bytes.
                "net_freed_bytes": int(row["total_net_freed"]),
                "active_backups": int(brow["active_backups"]),
            }
