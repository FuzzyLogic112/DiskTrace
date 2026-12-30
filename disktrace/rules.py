"""确定性本地规则引擎（不接 AI）：软件归属识别、严格安全保护红线、可再生白名单清理规则与可解释建议生成"""

from __future__ import annotations

import fnmatch
import re
import time
from dataclasses import dataclass, asdict
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple


# ==============================================================================
# 1. 内置保护红线名单（默认永久排除，绝不进入自动清理）
# 覆盖：系统关键文件、密码与密钥、浏览器会话/Cookie/书签、游戏存档、私人文档、聊天附件、照片与家庭影音、备份目录
# ==============================================================================
BUILTIN_PROTECTED_PATTERNS: List[Dict[str, str]] = [
    {"pattern": "*/windows/system32/*", "reason": "Windows 核心系统目录"},
    {"pattern": "*/windows/syswow64/*", "reason": "Windows 32位系统核心库"},
    {"pattern": "*/windows/winsxs/*", "reason": "Windows 组件存储库"},
    {"pattern": "*/windows/boot/*", "reason": "Windows 启动引导文件"},
    {"pattern": "*/system volume information/*", "reason": "系统还原点与卷影副本保护区"},
    {"pattern": "*$recycle.bin*", "reason": "系统回收站元数据"},
    {"pattern": "*pagefile.sys", "reason": "系统虚拟内存分页文件"},
    {"pattern": "*hiberfil.sys", "reason": "系统休眠镜像文件"},
    {"pattern": "*swapfile.sys", "reason": "系统交换文件"},
    # 密码、证书与密钥
    {"pattern": "*.kdbx", "reason": "KeePass 密码库文件"},
    {"pattern": "*.1pux", "reason": "1Password 密码导出包"},
    {"pattern": "*.pfx", "reason": "数字证书私钥文件"},
    {"pattern": "*.pem", "reason": "加密私钥/证书文件"},
    {"pattern": "*.key", "reason": "密钥文件"},
    {"pattern": "*/.ssh/*", "reason": "SSH 密钥与连接配置"},
    {"pattern": "*/gnupg/*", "reason": "GPG 加密密钥环"},
    {"pattern": "*login data*", "reason": "浏览器保存的账号密码库"},
    {"pattern": "*key4.db", "reason": "Firefox 密码主密钥库"},
    {"pattern": "*logins.json", "reason": "Firefox 登录凭据库"},
    # 浏览器会话与书签（仅允许清理纯 HTTP/Code Cache，严禁触碰会话/Cookie/书签）
    {"pattern": "*cookies*", "reason": "浏览器登录会话 Cookie"},
    {"pattern": "*/sessions/*", "reason": "浏览器打开标签与会话状态"},
    {"pattern": "*/local storage/*", "reason": "网页本地存储状态"},
    {"pattern": "*/indexeddb/*", "reason": "网页离线数据库"},
    {"pattern": "*bookmarks*", "reason": "浏览器个人书签"},
    # 游戏存档
    {"pattern": "*/saved games/*", "reason": "Windows 标准游戏存档目录"},
    {"pattern": "*/savegames/*", "reason": "游戏本地存档目录"},
    {"pattern": "*/saves/*", "reason": "游戏存档文件"},
    {"pattern": "*/userdata/*/remote/*", "reason": "Steam 云同步本地游戏存档"},
    {"pattern": "*.sav", "reason": "游戏存档文件 (.sav)"},
    # 私人文档
    {"pattern": "*/documents/*", "reason": "个人文档目录"},
    {"pattern": "*/desktop/*", "reason": "个人桌面文件"},
    {"pattern": "*.docx", "reason": "Word 个人办公文档"},
    {"pattern": "*.xlsx", "reason": "Excel 个人表格数据"},
    {"pattern": "*.pptx", "reason": "PowerPoint 演示文稿"},
    {"pattern": "*.pdf", "reason": "PDF 文档资料"},
    {"pattern": "*.md", "reason": "Markdown 笔记文档"},
    # 聊天记录与聊天附件
    {"pattern": "*/wechat files/*", "reason": "微信聊天记录与接收附件"},
    {"pattern": "*/xwechat_files/*", "reason": "新版微信聊天记录与附件"},
    {"pattern": "*/tencent files/*", "reason": "QQ 聊天记录与个人接收文件"},
    {"pattern": "*/telegram desktop/tdata/*", "reason": "Telegram 会话与本地消息"},
    {"pattern": "*/feishu/*", "reason": "飞书聊天缓存与办公附件"},
    {"pattern": "*/dingtalk/*", "reason": "钉钉办公聊天数据"},
    # 照片与家庭相册
    {"pattern": "*/pictures/*", "reason": "个人图片与相册目录"},
    {"pattern": "*/dcim/*", "reason": "相机/手机照片原始目录 (DCIM)"},
    {"pattern": "*/photos/*", "reason": "个人照片库"},
    {"pattern": "*.raw", "reason": "相机原始底片 (.raw)"},
    {"pattern": "*.cr2", "reason": "佳能相机原始照片"},
    {"pattern": "*.nef", "reason": "尼康相机原始照片"},
    {"pattern": "*.arw", "reason": "索尼相机原始照片"},
    {"pattern": "*.heic", "reason": "移动设备高画质照片"},
    # 盘迹自身备份仓与配置区
    {"pattern": "*disktrace_backups*", "reason": "盘迹 DiskTrace 压缩备份保护仓"},
    {"pattern": "*disktrace-backups*", "reason": "盘迹 DiskTrace 压缩备份保护仓"},
    {"pattern": "*disktrace_state*", "reason": "盘迹 DiskTrace 状态数据库"},
]


# ==============================================================================
# 2. 可再生白名单清理规则定义（仅此类目在用户预览并按卷+按规则授权后允许自动/定时清理）
# 参考 BleachBit 的透明预览与解释思想，全部使用纯本地确定性路径与扩展名特征
# ==============================================================================
@dataclass
class CleanupRuleDef:
    rule_id: str
    title: str
    category: str
    app_owner: str
    reason_template: str
    impact_explanation: str
    recommended_cadence: str  # daily | weekly | monthly
    default_min_age_days: int
    whitelist_regenerable: bool
    path_globs: List[str]
    allowed_exts: List[str]  # 空列表表示匹配路径下所有非保护文件

    def to_dict(self) -> Dict[str, Any]:
        return asdict(self)


CLEANUP_RULES: List[CleanupRuleDef] = [
    CleanupRuleDef(
        rule_id="win_temp_files",
        title="系统与应用临时缓存文件",
        category="系统临时缓存",
        app_owner="Windows 系统临时区",
        reason_template="位于临时工作目录 (Temp / tmp)，属于软件运行期产生的短期中间文件，关闭程序后即可安全回收。",
        impact_explanation="完全可再生，不影响任何已保存文档、软件登录态或个人配置；正在被进程占用的临时文件会自动跳过。",
        recommended_cadence="daily",
        default_min_age_days=3,
        whitelist_regenerable=True,
        path_globs=["*/temp/*", "*/appdata/local/temp/*", "*/tmp/*"],
        allowed_exts=[],
    ),
    CleanupRuleDef(
        rule_id="browser_http_code_cache",
        title="浏览器网页静态资源与脚本编译缓存",
        category="浏览器纯静态缓存",
        app_owner="Chromium / Edge / Firefox 浏览器",
        reason_template="仅匹配浏览器纯静态图片/JS/字节码缓存目录 (Cache_Data / Code Cache / GPUCache)，严格排除 Cookie 与登录会话。",
        impact_explanation="清理后所有网站账号保持登录、书签与历史记录完好无损；仅首次重新打开网页时需重新缓存静态资源。",
        recommended_cadence="weekly",
        default_min_age_days=5,
        whitelist_regenerable=True,
        path_globs=[
            "*/cache/cache_data/*",
            "*/code cache/*",
            "*/gpucache/*",
            "*/shadercache/*",
            "*/grshadercache/*",
            "*/cache2/entries/*",
        ],
        allowed_exts=[],
    ),
    CleanupRuleDef(
        rule_id="dev_package_http_cache",
        title="开发工具链下载缓存包 (pip / npm / pnpm / NuGet HTTP Cache)",
        category="开发者构建缓存",
        app_owner="开发包管理器缓存",
        reason_template="包管理器下载安装完成后遗留的离线归档缓存副本，不影响已安装的运行环境或项目源码。",
        impact_explanation="已安装依赖与业务工程不受任何影响；后续安装同版本包时若本地无缓存会重新拉取。",
        recommended_cadence="monthly",
        default_min_age_days=14,
        whitelist_regenerable=True,
        path_globs=[
            "*/pip/cache/*",
            "*/npm-cache/_cacache/*",
            "*/pnpm-cache/*",
            "*/nuget/v3-cache/*",
            "*/__pycache__/*",
        ],
        allowed_exts=[],
    ),
    CleanupRuleDef(
        rule_id="crash_dumps_and_old_logs",
        title="历史崩溃转储与过期诊断日志 (.dmp / .log / .etl)",
        category="诊断与崩溃日志",
        app_owner="系统与应用诊断日志",
        reason_template="程序异常退出或日常诊断写入的陈旧转储文件与滚动日志，长期累积会持续吞噬磁盘空间。",
        impact_explanation="不影响软件正常功能；若近期无需排查历史程序崩溃栈，可安全压缩备份后清理。",
        recommended_cadence="weekly",
        default_min_age_days=7,
        whitelist_regenerable=True,
        path_globs=[
            "*/crashdumps/*",
            "*/minidump/*",
            "*/logs/*",
            "*/logfiles/*",
            "*/wer/reportarchive/*",
            "*/wer/reportqueue/*",
        ],
        allowed_exts=[".dmp", ".mdmp", ".log", ".etl", ".old", ".bak_log"],
    ),
    CleanupRuleDef(
        rule_id="thumbnail_and_shader_cache",
        title="图形着色器与资源缩略图派生缓存",
        category="图形与媒体派生缓存",
        app_owner="DirectX / Explorer 缩略图引擎",
        reason_template="显卡驱动编译着色器或资源管理器浏览目录时自动生成的缩略图缓存，系统按需自动重建。",
        impact_explanation="不触碰任何原始照片或视频；首次重新打开图片较多目录或启动 3D 应用时会自动重新生成。",
        recommended_cadence="monthly",
        default_min_age_days=15,
        whitelist_regenerable=True,
        path_globs=[
            "*/dxcache/*",
            "*/nv_cache/*",
            "*/ explorer/thumbcache_*",
            "*/thumbcache/*",
        ],
        allowed_exts=[],
    ),
]

RULE_MAP: Dict[str, CleanupRuleDef] = {r.rule_id: r for r in CLEANUP_RULES}


# ==============================================================================
# 3. 软件归属识别字典（明确标出已知软件归属与「归属不明」）
# ==============================================================================
SOFTWARE_SIGNATURES: List[Tuple[List[str], str, str]] = [
    (["/microsoft/edge/", "/msedge/"], "Microsoft Edge", "浏览器"),
    (["/google/chrome/"], "Google Chrome", "浏览器"),
    (["/mozilla/firefox/"], "Mozilla Firefox", "浏览器"),
    (["/wechat", "/xwechat"], "微信 (WeChat)", "即时通讯(受保护)"),
    (["/tencent files/", "/qq/"], "腾讯 QQ", "即时通讯(受保护)"),
    (["/telegram desktop/"], "Telegram", "即时通讯(受保护)"),
    (["/feishu/", "/lark/"], "飞书", "办公协作(受保护)"),
    (["/steam/", "/steamapps/"], "Steam 游戏平台", "游戏娱乐"),
    (["/epic games/"], "Epic Games", "游戏娱乐"),
    (["/pip/", "/python", "/__pycache__/"], "Python 工具链", "开发环境"),
    (["/npm", "/pnpm", "/node_modules/", "/nodejs/"], "Node.js 生态", "开发环境"),
    (["/nuget/", "/dotnet/", "/microsoft visual studio/"], ".NET / Visual Studio", "开发环境"),
    (["/docker/", "/wsl/"], "Docker / WSL 容器镜像", "虚拟化与容器"),
    (["/adobe/"], "Adobe 创意套件", "设计创作"),
    (["/windows/system32/", "/windows/winsxs/", "/windows/"], "Windows 操作系统", "系统核心"),
    (["\\appdata\\local\\temp\\", "/appdata/local/temp/"], "Windows 公共临时区", "临时与缓存"),
    (["/crashdumps/", "/wer/", "/logs/", "/minidump/"], "系统与应用日志诊断", "诊断日志"),
    (["/documents/", "/desktop/"], "个人办公与桌面文档", "个人资产(受保护)"),
    (["/pictures/", "/dcim/", "/photos/"], "个人照片与影像库", "个人资产(受保护)"),
    (["/saved games/", "/savegames/", "/saves/"], "本地游戏存档", "个人资产(受保护)"),
    (["/disktrace_backups", "/disktrace-backups"], "盘迹 DiskTrace 备份仓", "备份保护区"),
]

FILE_EXT_TYPE_GROUPS: Dict[str, str] = {
    ".mp4": "视频媒体",
    ".mkv": "视频媒体",
    ".mov": "视频媒体",
    ".avi": "视频媒体",
    ".mp3": "音频文件",
    ".wav": "音频文件",
    ".flac": "音频文件",
    ".jpg": "图片影像",
    ".jpeg": "图片影像",
    ".png": "图片影像",
    ".webp": "图片影像",
    ".gif": "图片影像",
    ".heic": "图片影像",
    ".raw": "图片影像",
    ".zip": "压缩归档",
    ".7z": "压缩归档",
    ".rar": "压缩归档",
    ".tar": "压缩归档",
    ".gz": "压缩归档",
    ".exe": "可执行程序与安装包",
    ".msi": "可执行程序与安装包",
    ".dll": "可执行程序与安装包",
    ".iso": "系统与光盘镜像",
    ".vhdx": "系统与光盘镜像",
    ".pdf": "办公文档",
    ".docx": "办公文档",
    ".xlsx": "办公文档",
    ".pptx": "办公文档",
    ".md": "办公文档",
    ".txt": "办公文档",
    ".log": "日志与转储",
    ".dmp": "日志与转储",
    ".etl": "日志与转储",
    ".tmp": "临时缓存",
    ".cache": "临时缓存",
}


def normalize_match_path(path_str: str) -> str:
    return "/" + path_str.replace("\\", "/").lower().lstrip("/")


def is_excluded(path: str, exclusions) -> bool:
    candidate = normalize_match_path(path)
    return any(candidate == root or candidate.startswith(root + "/")
               for root in (normalize_match_path(p).rstrip("/") for p in exclusions if p))


def check_protected_status(
    abs_path: str,
    rel_path: str,
    custom_protected: List[Dict[str, Any]],
    backup_root_dir: Optional[Path] = None,
    *, real: bool = False,
) -> Optional[str]:
    """如果命中内置保护红线、自定义保护名单或备份目录，返回保护原因；否则返回 None"""
    norm_abs = normalize_match_path(abs_path)
    norm_rel = normalize_match_path(rel_path)
    fname = Path(abs_path).name.lower()

    if backup_root_dir:
        norm_bkp = normalize_match_path(str(backup_root_dir))
        if norm_abs.startswith(norm_bkp.rstrip("/") + "/") or norm_abs == norm_bkp.rstrip("/"):
            return "盘迹 DiskTrace 压缩备份保护目录"

    # 1. 用户与内置数据库保护规则（用户显式添加的绝对路径匹配 norm_abs，内置通配规则仅匹配卷内相对路径 norm_rel 与文件名 fname，防止宿主机 %TEMP% 等外层父路径误命中）
    for item in custom_protected:
        pat_raw = item["path_pattern"].strip()
        if not pat_raw:
            continue
        pat = pat_raw.replace("\\", "/").lower()
        is_builtin = bool(item.get("is_builtin", False))
        if "*" not in pat and "?" not in pat:
            clean_pat = "/" + pat.lstrip("/").rstrip("/")
            if norm_abs.startswith(clean_pat + "/") or norm_abs == clean_pat or norm_rel.startswith(clean_pat + "/"):
                return item["reason"]
            if fname == pat.lstrip("/"):
                return item["reason"]
        else:
            if fnmatch.fnmatch(norm_rel, pat) or fnmatch.fnmatch(fname, pat):
                return item["reason"]
            if not is_builtin and fnmatch.fnmatch(norm_abs, pat):
                return item["reason"]

    # 2. 内置常量兜底
    for item in BUILTIN_PROTECTED_PATTERNS:
        pat = item["pattern"].lower()
        if fnmatch.fnmatch(norm_rel, pat) or fnmatch.fnmatch(fname, pat):
            return item["reason"]

    if real:
        # Real folders retain their full absolute context even if the user
        # registers a nested subdirectory as its own scan scope.
        for item in BUILTIN_PROTECTED_PATTERNS:
            if fnmatch.fnmatch(norm_abs, item["pattern"].lower()):
                return item["reason"]
        for item in custom_protected:
            if fnmatch.fnmatch(norm_abs, item["path_pattern"].casefold().replace("\\","/")):
                return item["reason"]
        if any(x in norm_abs for x in (
            "/program files/", "/program files (x86)/", "/programdata/", "/.git/", "/.aws/", "/.config/",
            "/appdata/roaming/", "/appdata/local/microsoft/credentials/", "/appdata/local/microsoft/vault/",
            "/onedrive/", "/icloud", "/dropbox/", "/virtualbox", "/wsl/", "/docker/", "/node_modules/",
            "/appdata/local/packages/", "/downloads/", "/favorites/", "/videos/", "/music/",
        )):
            return "程序安装、用户配置、个人数据或同步目录"
        if Path(abs_path).suffix.lower() in {
            ".doc",".xls",".ppt",".odt",".ods",".csv",".tsv",".rtf",".jpg",".jpeg",".png",".gif",
            ".webp",".tif",".tiff",".bmp",".mp4",".mov",".avi",".mkv",".mp3",".wav",".flac",
            ".sqlite",".db",".dbf",".vhd",".vhdx",".ost",".pst",".env",".ovpn",".p12",".crt",
            ".ps1",".bat",".cmd",".py",".js",".dll",".sys",".exe",".msi",".lnk",".zip",".7z",".rar"
        }:
            return "个人资产、数据、凭据、程序或归档文件"
        if "/appdata/" in norm_abs and not any(real_rule_matches(abs_path,r.rule_id) for r in CLEANUP_RULES):
            return "应用配置、状态及个人数据（仅明确可再生缓存例外）"
        if "/windows/" in norm_abs and not real_rule_matches(abs_path, "win_temp_files") and not real_rule_matches(abs_path,"crash_dumps_and_old_logs"):
            return "Windows 系统目录（仅已知可再生项例外）"
    return None


def real_rule_matches(path: str, rule_id: str) -> bool:
    """Conservative real-Windows cache predicates. Never use generic Temp/Logs
    names under arbitrary user-created directories as automatic deletion rules."""
    norm = normalize_match_path(path)
    ext = Path(path).suffix.lower()
    if rule_id == "win_temp_files":
        return bool(ext in {".tmp",".temp",".cache"} and (
            re.match(r"^/[a-z]:/windows/temp/.+",norm)
            or re.match(r"^/[a-z]:/users/[^/]+/appdata/local/temp/.+",norm)))
    if rule_id == "browser_http_code_cache":
        return bool(re.match(
            r"^/[a-z]:/users/[^/]+/appdata/local/(?:google/chrome/user data|microsoft/edge/user data|mozilla/firefox/profiles)/.+/(?:cache/cache_data|code cache|gpucache|cache2/entries)/.+",norm))
    if rule_id == "dev_package_http_cache":
        return bool(re.match(
            r"^/[a-z]:/users/[^/]+/appdata/local/(?:pip/cache|npm-cache/_cacache|nuget/v3-cache)/.+",norm))
    if rule_id == "crash_dumps_and_old_logs":
        return ext in {".dmp",".mdmp"} and bool(re.match(
            r"^/[a-z]:/(?:windows/minidump|users/[^/]+/appdata/local/crashdumps)/.+",norm))
    if rule_id == "thumbnail_and_shader_cache":
        return bool(re.match(r"^/[a-z]:/users/[^/]+/appdata/local/(?:d3dscache|nvidia/dxcache|nvidia/glcache)/.+",norm))
    return False


def classify_file(
    abs_path: str,
    rel_path: str,
    ext: str,
    custom_protected: List[Dict[str, Any]],
    backup_root_dir: Optional[Path] = None,
    *, real: bool = False,
) -> Tuple[str, str, str, str, str]:
    """返回 (app_owner, app_category, safety_class, rule_id, protection_or_note)
    safety_class:
      - 'protected': 系统关键/密码/会话/游戏存档/私人文档/照片/聊天附件/保护名单/备份目录（永久排除）
      - 'whitelist_regenerable': 明确命中可再生缓存白名单规则
      - 'review_required': 归属不明或普通用户文件（默认不进入自动清理，大文件/重复项必须单独确认）
    """
    norm_abs = normalize_match_path(abs_path)
    norm_rel = normalize_match_path(rel_path)

    # 识别软件归属：优先按卷内相对路径 rel_path 识别，避免卷挂载在宿主机 %TEMP% 等路径时父目录干扰归属判断！
    app_owner = "归属不明 (未识别来源)"
    app_category = "未识别归属"
    for keywords, owner_name, cat_name in SOFTWARE_SIGNATURES:
        if any(kw in norm_rel for kw in keywords):
            app_owner = owner_name
            app_category = cat_name
            break
    if app_owner.startswith("归属不明") and norm_rel == norm_abs:
        for keywords, owner_name, cat_name in SOFTWARE_SIGNATURES:
            if any(kw in norm_abs for kw in keywords):
                app_owner = owner_name
                app_category = cat_name
                break

    # 第一优先级：保护红线检查（永远优先于任何清理规则！）
    prot_reason = check_protected_status(abs_path, rel_path, custom_protected, backup_root_dir, real=real)
    if prot_reason:
        return app_owner, app_category, "protected", "", prot_reason

    # 第二优先级：匹配可再生白名单清理规则（严格基于卷内相对路径 norm_rel，杜绝挂载父路径污染白名单匹配！）
    for rule in CLEANUP_RULES:
        matched_glob = real_rule_matches(abs_path, rule.rule_id) if real else any(fnmatch.fnmatch(norm_rel, g) for g in rule.path_globs)
        if not matched_glob:
            continue
        if rule.allowed_exts and ext.lower() not in rule.allowed_exts:
            continue
        if app_owner.startswith("归属不明"):
            app_owner = rule.app_owner
            app_category = rule.category
        return app_owner, app_category, "whitelist_regenerable", rule.rule_id, ""

    # 其余所有文件（含未识别文件、普通业务文件）一律归为 review_required，绝不自动清理
    return app_owner, app_category, "review_required", "", "未识别或普通文件，默认排除自动清理"


def build_explainable_recommendations(
    volume: Dict[str, Any],
    latest_snapshot: Optional[Dict[str, Any]],
    prev_snapshot: Optional[Dict[str, Any]],
    snapshot_files: List[Dict[str, Any]],
    db: Any,
    custom_protected: List[Dict[str, Any]],
    backup_root_dir: Optional[Path] = None,
    now_override: Optional[float] = None,
) -> List[Dict[str, Any]]:
    """基于本地确定性规则生成可解释清理建议：
    结合文件类型、软件来源、存留天数、近期增长量、可回收空间、历史清理效果，
    输出完整的原因、涉及路径、预计空间、清理影响、建议频率、当前授权与排除状态。"""
    if not latest_snapshot:
        return []

    now = now_override if now_override is not None else time.time()
    volume_id = volume["volume_id"]

    # 计算上一次快照各规则的大小，用于呈现「近期增长」指标
    prev_rule_bytes: Dict[str, int] = {}
    if prev_snapshot and prev_snapshot["snapshot_id"] != latest_snapshot["snapshot_id"]:
        prev_files = db.get_snapshot_files(prev_snapshot["snapshot_id"], limit=50000)
        for pf in prev_files:
            rid = pf.get("rule_id") or ""
            if rid:
                prev_rule_bytes[rid] = prev_rule_bytes.get(rid, 0) + int(pf["size_bytes"])

    grouped: Dict[str, List[Dict[str, Any]]] = {r.rule_id: [] for r in CLEANUP_RULES}
    for f in snapshot_files:
        rid = f.get("rule_id") or ""
        if rid in grouped and f.get("safety_class") == "whitelist_regenerable":
            # 再次实时校验是否刚被用户加入保护名单
            if check_protected_status(f["abs_path"], f["rel_path"], custom_protected, backup_root_dir,
                                      real=not volume.get("is_virtual_test")):
                continue
            if not volume.get("is_virtual_test") and not real_rule_matches(f["abs_path"], rid):
                continue
            grouped[rid].append(f)

    recommendations: List[Dict[str, Any]] = []
    for rule in CLEANUP_RULES:
        policy = db.get_rule_policy(volume_id, rule.rule_id, default_age_days=rule.default_min_age_days)
        min_age_days = int(policy["min_age_days"])
        min_size_bytes = int(policy["min_size_bytes"])
        excluded_set = {normalize_match_path(p) for p in policy["excluded_paths"]}

        candidates = grouped.get(rule.rule_id, [])
        eligible_files: List[Dict[str, Any]] = []
        skipped_recent_count = 0
        excluded_count = 0

        for f in candidates:
            norm_p = normalize_match_path(f["abs_path"])
            if is_excluded(norm_p, excluded_set):
                excluded_count += 1
                continue
            age_days = max(0.0, (now - float(f["mtime"])) / 86400.0)
            if age_days < min_age_days:
                skipped_recent_count += 1
                continue
            if int(f["size_bytes"]) < min_size_bytes:
                continue
            f_copy = dict(f)
            f_copy["age_days"] = round(age_days, 1)
            eligible_files.append(f_copy)

        reclaim_bytes = sum(int(x["size_bytes"]) for x in eligible_files)
        total_cat_bytes = sum(int(x["size_bytes"]) for x in candidates)
        prev_bytes = prev_rule_bytes.get(rule.rule_id, 0)
        growth_bytes = total_cat_bytes - prev_bytes if prev_snapshot else 0

        # 汇总主要涉及目录与文件类型分布
        sample_dirs: Dict[str, int] = {}
        type_counts: Dict[str, int] = {}
        oldest_days = 0.0
        for ef in eligible_files:
            parent_dir = str(Path(ef["abs_path"]).parent)
            sample_dirs[parent_dir] = sample_dirs.get(parent_dir, 0) + int(ef["size_bytes"])
            ext_key = ef["ext"] or "(无扩展名)"
            type_counts[ext_key] = type_counts.get(ext_key, 0) + 1
            if ef["age_days"] > oldest_days:
                oldest_days = ef["age_days"]

        top_paths = [
            {"path": k, "bytes": v}
            for k, v in sorted(sample_dirs.items(), key=lambda kv: kv[1], reverse=True)[:5]
        ]

        # 动态建议频率：若增长迅猛或体量大则适当上调频率提示，否则沿用规则基准频率
        dynamic_cadence = rule.recommended_cadence
        cadence_reason = f"按{rule.category}常规生成速率推荐"
        if growth_bytes > 50 * 1024 * 1024:
            dynamic_cadence = "daily"
            cadence_reason = "近期快照对比增长显著 (>50 MB)，建议按日检查"
        elif reclaim_bytes > 200 * 1024 * 1024 and dynamic_cadence == "monthly":
            dynamic_cadence = "weekly"
            cadence_reason = "当前可回收积压超过 200 MB，建议提至每周清理"

        cadence_cn = {"daily": "每日", "weekly": "每周", "monthly": "每月"}.get(dynamic_cadence, "每周")
        past_effect = (
            f"历史累计已安全回收 {policy['total_cleaned_count']} 项（共 {_fmt_bytes(policy['total_cleaned_bytes'])}）"
            if policy["total_cleaned_count"] > 0
            else "本卷尚未执行过该项清理"
        )

        detailed_reason = (
            f"{rule.reason_template} "
            f"当前匹配存留 ≥ {min_age_days} 天的可再生文件 {len(eligible_files)} 个（最久已存留 {oldest_days:.1f} 天），"
            f"已自动保留 {skipped_recent_count} 个近期活跃文件与 {excluded_count} 个手动排除项。"
        )
        if prev_snapshot:
            sign = "+" if growth_bytes >= 0 else "-"
            detailed_reason += f" 相较上次快照变化 {sign}{_fmt_bytes(abs(growth_bytes))}。"

        recommendations.append(
            {
                "rule_id": rule.rule_id,
                "volume_id": volume_id,
                "title": rule.title,
                "category": rule.category,
                "app_owner": rule.app_owner,
                "whitelist_regenerable": rule.whitelist_regenerable,
                "risk_level": "green",
                "recoverable": True,
                "reason": detailed_reason,
                "impact": rule.impact_explanation,
                "recommended_cadence": dynamic_cadence,
                "recommended_cadence_label": cadence_cn,
                "cadence_reason": cadence_reason,
                "past_effect": past_effect,
                "reclaim_bytes": reclaim_bytes,
                "total_matched_bytes": total_cat_bytes,
                "growth_bytes": growth_bytes,
                "eligible_count": len(eligible_files),
                "skipped_recent_count": skipped_recent_count,
                "excluded_count": excluded_count,
                "top_paths": top_paths,
                "file_types": sorted(type_counts.items(), key=lambda x: x[1], reverse=True)[:6],
                "sample_files": eligible_files[:50],
                "policy": policy,
                "volume_write_authorized": bool(volume.get("write_authorized", False)),
                "can_execute_now": bool(
                    volume.get("write_authorized", False)
                    and policy["previewed"]
                    and policy["authorized"]
                    and policy["enabled"]
                    and len(eligible_files) > 0
                ),
            }
        )

    recommendations.sort(key=lambda r: (r["reclaim_bytes"], r["total_matched_bytes"]), reverse=True)
    return recommendations


def _fmt_bytes(num: int) -> str:
    val = float(num)
    for unit in ("B", "KB", "MB", "GB", "TB"):
        if abs(val) < 1024.0 or unit == "TB":
            return f"{val:.1f} {unit}" if unit != "B" else f"{int(val)} B"
        val /= 1024.0
    return f"{val:.1f} TB"


def build_review_suggestions(files: List[Dict[str,Any]]) -> List[Dict[str,Any]]:
    """Read-only categories for user inspection. These are not cleanup rules
    and have no automatic execution or permission-granting route."""
    groups = {
        "system_update": ("系统更新残留","red","请使用 Windows 设置中的存储/临时文件功能；本应用不清理系统组件。"),
        "recycle": ("回收站","red","回收站元数据和仍可恢复的文件保持原状，使用系统原生回收站人工决定。"),
        "installer": ("安装包","yellow","安装包可能用于离线重装；仅供检查，绝不按后缀自动删除。"),
        "download": ("下载历史文件","yellow","可能包含业务资料、个人资产或原始文件，必须人工检查。"),
        "uninstall": ("疑似卸载残留","red","缺少可靠卸载记录时无法证明归属，不能当作安全残留自动清理。"),
        "large_old": ("长期未使用的大文件","yellow","文件年龄/大小不足以判断是否有用，不进行自动清理。"),
    }
    found={key:[] for key in groups}
    now=time.time()
    for f in files:
        norm=normalize_match_path(f["abs_path"])
        ext=f.get("ext","").lower()
        keys=[]
        if "/softwaredistribution/download/" in norm:keys.append("system_update")
        if "/$recycle.bin/" in norm:keys.append("recycle")
        if ext in {".exe",".msi",".msix",".appx",".iso"}:keys.append("installer")
        if "/downloads/" in norm:keys.append("download")
        if "/uninstall/" in norm or "/uninstalled/" in norm:keys.append("uninstall")
        if int(f.get("size_bytes",0))>=100*1024*1024 and now-float(f.get("mtime",now))>=90*86400:
            keys.append("large_old")
        for k in keys:found[k].append(f)
    result=[]
    for key,(title,risk,reason) in groups.items():
        rows=found[key]
        result.append({"category_id":key,"title":title,"risk_level":risk,"reason":reason,
                       "automatic_cleanup_allowed":False,"eligible_count":len(rows),
                       "observed_bytes":sum(int(f.get("size_bytes",0)) for f in rows),
                       "sample_files":rows[:20]})
    return result
