"""打包盘迹 DiskTrace V1.0 Windows 可运行独立发行包（Portable 目录包 + ZIP 归档 + SHA256SUMS + 7-Zip LGPL 授权随附）"""

from __future__ import annotations

import hashlib
import shutil
import subprocess
import sys
import zipfile
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parent.parent
DIST_ROOT = PROJECT_ROOT / "release"
VERSION = "1.0.1"
PACKAGE_NAME = f"DiskTrace-v{VERSION}-Windows-x64-Portable"


def sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        while chunk := f.read(1024 * 1024):
            h.update(chunk)
    return h.hexdigest()


def main() -> None:
    web_dist = PROJECT_ROOT / "web" / "dist"
    if not (web_dist / "index.html").exists():
        raise RuntimeError("前端静态包尚未构建，请先在 web 目录执行 pnpm run build")

    DIST_ROOT.mkdir(parents=True, exist_ok=True)
    build_work = PROJECT_ROOT / "build_pyinstaller"
    pyi_dist = DIST_ROOT / "_pyi_out"

    if build_work.exists():
        shutil.rmtree(build_work, ignore_errors=True)
    if pyi_dist.exists():
        shutil.rmtree(pyi_dist, ignore_errors=True)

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

    stage_dir = DIST_ROOT / PACKAGE_NAME
    if stage_dir.exists():
        raise FileExistsError("请保留旧目录，使用新的版本号或在独立副本构建")
    shutil.move(str(pyi_dist / "DiskTrace"), str(stage_dir))
    shutil.rmtree(pyi_dist, ignore_errors=True)
    shutil.rmtree(build_work, ignore_errors=True)

    # 随包附带外部进程调用的 7z.exe / 7z.dll 及原始 LGPL License.txt（满足 LGPL 动态/外部二进制分发条款，不改源码）
    sys_7z_dir = Path(r"C:\Program Files\7-Zip")
    if (sys_7z_dir / "7z.exe").exists() and (sys_7z_dir / "7z.dll").exists():
        vendor_7z = stage_dir / "vendor" / "7zip"
        vendor_7z.mkdir(parents=True, exist_ok=True)
        shutil.copy2(sys_7z_dir / "7z.exe", vendor_7z / "7z.exe")
        shutil.copy2(sys_7z_dir / "7z.dll", vendor_7z / "7z.dll")
        if (sys_7z_dir / "License.txt").exists():
            shutil.copy2(sys_7z_dir / "License.txt", vendor_7z / "7-Zip-License.txt")

    # 附带组件许可证清单与说明文档
    docs_out = stage_dir / "docs"
    docs_out.mkdir(parents=True, exist_ok=True)
    if (PROJECT_ROOT / "docs" / "UI-COMPONENTS-AND-LICENSES.md").exists():
        shutil.copy2(PROJECT_ROOT / "docs" / "UI-COMPONENTS-AND-LICENSES.md", docs_out / "UI-COMPONENTS-AND-LICENSES.md")
    if (PROJECT_ROOT / "README.md").exists():
        shutil.copy2(PROJECT_ROOT / "README.md", stage_dir / "README.md")

    # 附带一键双击启动批处理
    (stage_dir / "启动盘迹DiskTrace.bat").write_text(
        "@echo off\r\nchcp 65001 >nul\r\nstart \"\" \"%~dp0DiskTrace.exe\"\r\n",
        encoding="utf-8",
    )

    # 生成标准 Windows Portable ZIP 发行包
    zip_path = DIST_ROOT / f"{PACKAGE_NAME}.zip"
    if zip_path.exists():
        zip_path.unlink()
    with zipfile.ZipFile(zip_path, "w", compression=zipfile.ZIP_DEFLATED, compresslevel=6) as zf:
        for file_p in stage_dir.rglob("*"):
            if file_p.is_file():
                arc = f"{PACKAGE_NAME}/{file_p.relative_to(stage_dir).as_posix()}"
                zf.write(file_p, arcname=arc)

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
