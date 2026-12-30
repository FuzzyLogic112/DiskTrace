"""打包盘迹 DiskTrace V1.1 Windows 可运行独立发行包（Portable 目录包 + ZIP 归档 + SHA256SUMS + 7-Zip LGPL 授权随附）"""

from __future__ import annotations

import hashlib
import importlib.metadata as metadata
import json
import os
import re
import tempfile
import shutil
import subprocess
import sys
import zipfile
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parent.parent
DIST_ROOT = PROJECT_ROOT / "release"
VERSION = re.search(r'__version__ = "([^"]+)"', (PROJECT_ROOT / "disktrace" / "__init__.py").read_text(encoding="utf-8")).group(1)
PACKAGE_NAME = f"DiskTrace-v{VERSION}-Windows-x64-Portable"


def sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        while chunk := f.read(1024 * 1024):
            h.update(chunk)
    return h.hexdigest()


def copy_third_party_notices(target: Path) -> None:
    """Capture installed distribution/license notices from locked dependencies."""
    target.mkdir(parents=True, exist_ok=True)
    manifest = []
    lock = PROJECT_ROOT / "requirements-windows.txt"
    for line in lock.read_text(encoding="utf-8").splitlines():
        match = re.match(r"^([A-Za-z0-9_.-]+)==(.+)$", line)
        if not match:
            continue
        name, pinned = match.groups()
        dist = metadata.distribution(name)
        item = {"ecosystem": "python", "name": name, "version": dist.version, "license": dist.metadata.get("License-Expression") or (dist.metadata.get("License") or "").splitlines()[0:1]}
        folder = target / "python" / name
        folder.mkdir(parents=True, exist_ok=True)
        for f in dist.files or []:
            if f.name.lower().startswith(("license", "licence", "copying", "notice", "copyright")) and ".dist-info" in str(f):
                source = Path(dist.locate_file(f))
                if source.is_file():
                    dest = folder / str(f).replace("/", "__").replace("\\", "__")
                    shutil.copy2(source, dest)
        manifest.append(item)
    for version_dir in (PROJECT_ROOT / "web" / "node_modules" / ".pnpm").iterdir():
        nm = version_dir / "node_modules"
        if not nm.is_dir():
            continue
        packages = []
        for pkg in nm.iterdir():
            if pkg.name.startswith("@") and pkg.is_dir() and not pkg.is_symlink():
                packages.extend(pkg.iterdir())
            elif not pkg.name.startswith("@"):
                packages.append(pkg)
        for pkg in packages:
            if pkg.is_symlink() or not (pkg / "package.json").is_file():
                continue
            info = json.loads((pkg / "package.json").read_text(encoding="utf-8"))
            name = info.get("name", pkg.name)
            version = info.get("version", "")
            folder = target / "javascript" / (name.replace("/", "__") + "@" + version)
            folder.mkdir(parents=True, exist_ok=True)
            for source in pkg.iterdir():
                if source.is_file() and source.name.lower().startswith(("license", "licence", "copying", "notice", "copyright")):
                    shutil.copy2(source, folder / source.name)
            manifest.append({"ecosystem": "javascript", "name": name, "version": version, "license": info.get("license")})
    (target / "dependency-notices.json").write_text(json.dumps(manifest, ensure_ascii=False, indent=2), encoding="utf-8")


def main() -> None:
    web_dist = PROJECT_ROOT / "web" / "dist"
    if not (web_dist / "index.html").exists():
        raise RuntimeError("前端静态包尚未构建，请先在 web 目录执行 pnpm run build")

    DIST_ROOT.mkdir(parents=True, exist_ok=True)
    if os.name != "nt":
        raise RuntimeError("Windows 原生发行包必须在 Windows Runner 构建")
    stage_dir = DIST_ROOT / PACKAGE_NAME
    zip_path = DIST_ROOT / f"{PACKAGE_NAME}.zip"
    if stage_dir.exists() or zip_path.exists():
        raise FileExistsError("发行目录已存在，请在新的工作区构建")
    temp = tempfile.TemporaryDirectory(prefix="build-", dir=DIST_ROOT)
    build_work = Path(temp.name) / "pyinstaller"
    pyi_dist = Path(temp.name) / "out"

    icon_ico = PROJECT_ROOT / "assets" / "disktrace.ico"
    if not icon_ico.exists():
        subprocess.run([sys.executable, str(PROJECT_ROOT / "packaging" / "generate_assets.py")], check=True)

    cmd = [
        sys.executable,
        "-m",
        "PyInstaller",
        "--noconfirm",
        "--clean",
        "--onedir",
        "--windowed",
        "--name",
        "DiskTrace",
        "--paths",
        str(PROJECT_ROOT),
        "--icon",
        str(icon_ico),
        "--distpath",
        str(pyi_dist),
        "--workpath",
        str(build_work),
        "--specpath",
        str(build_work),
        "--add-data",
        f"{web_dist};web_dist",
        "--add-data",
        f"{PROJECT_ROOT / 'assets'};assets",
        "--collect-all",
        "webview",
        "--collect-all",
        "clr_loader",
        "--collect-all",
        "pythonnet",
        "--collect-all",
        "pyzipper",
        "--collect-submodules",
        "Cryptodome",
        "--hidden-import",
        "uvicorn.logging",
        "--hidden-import",
        "uvicorn.loops",
        "--hidden-import",
        "uvicorn.loops.auto",
        "--hidden-import",
        "uvicorn.protocols",
        "--hidden-import",
        "uvicorn.protocols.http",
        "--hidden-import",
        "uvicorn.protocols.http.auto",
        "--hidden-import",
        "uvicorn.protocols.websockets",
        "--hidden-import",
        "uvicorn.protocols.websockets.auto",
        "--hidden-import",
        "uvicorn.lifespan",
        "--hidden-import",
        "uvicorn.lifespan.on",
        str(PROJECT_ROOT / "disktrace" / "launcher.py"),
    ]
    print("Running PyInstaller:", " ".join(cmd))
    subprocess.run(cmd, check=True, cwd=str(PROJECT_ROOT))

    shutil.move(str(pyi_dist / "DiskTrace"), str(stage_dir))
    temp.cleanup()

    # 随包附带外部进程调用的 7z.exe / 7z.dll 及原始 LGPL License.txt（满足 LGPL 动态/外部二进制分发条款，不改源码）
    sys_7z_dir = Path(r"C:\Program Files\7-Zip")
    if all((sys_7z_dir / name).is_file() for name in ("7z.exe", "7z.dll", "License.txt")):
        bundle_root = stage_dir / "_internal" if (stage_dir / "_internal").is_dir() else stage_dir
        vendor_7z = bundle_root / "vendor" / "7zip"
        vendor_7z.mkdir(parents=True, exist_ok=True)
        shutil.copy2(sys_7z_dir / "7z.exe", vendor_7z / "7z.exe")
        shutil.copy2(sys_7z_dir / "7z.dll", vendor_7z / "7z.dll")
        shutil.copy2(sys_7z_dir / "License.txt", vendor_7z / "7-Zip-License.txt")
        (vendor_7z / "SOURCE.txt").write_text(
            "7-Zip (Igor Pavlov), GNU LGPL and accompanying terms. "
            "Unmodified official binaries; source and downloads: https://www.7-zip.org/download.html\n",
            encoding="utf-8",
        )
    else:
        raise RuntimeError("7-Zip 官方程序或许可证缺失，不能生成完整 Windows 发行包")

    # 附带组件许可证清单与说明文档
    docs_out = stage_dir / "docs"
    docs_out.mkdir(parents=True, exist_ok=True)
    if (PROJECT_ROOT / "docs" / "UI-COMPONENTS-AND-LICENSES.md").exists():
        shutil.copy2(PROJECT_ROOT / "docs" / "UI-COMPONENTS-AND-LICENSES.md", docs_out / "UI-COMPONENTS-AND-LICENSES.md")
    for doc in (PROJECT_ROOT / "docs").glob("*.md"):
        shutil.copy2(doc, docs_out / doc.name)
    for name in ("README.md", "LICENSE", "CHANGELOG.md"):
        if (PROJECT_ROOT / name).is_file():
            shutil.copy2(PROJECT_ROOT / name, stage_dir / name)
    copy_third_party_notices(stage_dir / "third-party")

    # 附带一键双击启动批处理
    (stage_dir / "启动盘迹DiskTrace.bat").write_text(
        "@echo off\r\nchcp 65001 >nul\r\nstart \"\" \"%~dp0DiskTrace.exe\"\r\n",
        encoding="utf-8",
    )

    # 生成标准 Windows Portable ZIP 发行包
    with zipfile.ZipFile(zip_path, "x", compression=zipfile.ZIP_DEFLATED, compresslevel=6) as zf:
        for file_p in sorted(stage_dir.rglob("*")):
            if file_p.is_symlink():
                raise RuntimeError(f"Unexpected linked build output: {file_p.name}")
            if file_p.is_file():
                arc = f"{PACKAGE_NAME}/{file_p.relative_to(stage_dir).as_posix()}"
                zf.write(file_p, arcname=arc)

    with zipfile.ZipFile(zip_path) as archive:
        if archive.testzip() is not None:
            raise RuntimeError("Portable ZIP integrity check failed")
    exe_path = stage_dir / "DiskTrace.exe"
    sums_text = (
        f"{sha256_file(exe_path)}  {PACKAGE_NAME}/DiskTrace.exe\n"
        f"{sha256_file(zip_path)}  {zip_path.name}\n"
    )
    (DIST_ROOT / f"SHA256SUMS-v{VERSION}.txt").write_text(sums_text, encoding="utf-8")
    print("Packaging complete!")
    print(sums_text)


if __name__ == "__main__":
    main()
