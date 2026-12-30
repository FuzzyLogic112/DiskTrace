"""Build the offline per-user NSIS installer from the exact portable stage."""
from __future__ import annotations
import hashlib
import os
from pathlib import Path
import shutil
import subprocess
import tempfile
import zipfile

from build_windows_release import DIST_ROOT, PACKAGE_NAME, VERSION, sha256_file

def nsis_literal(s: str) -> str:
    # A path must remain data, not an NSIS directive or variable.
    if any(c in s for c in '"\r\n!'):
        raise ValueError("Unsupported path in installer input")
    return s.replace("$", "$$")

def main() -> None:
    if os.name != "nt":
        raise RuntimeError("Use the Windows CI runner to build the installer")
    stage = DIST_ROOT / PACKAGE_NAME
    portable = DIST_ROOT / f"{PACKAGE_NAME}.zip"
    setup = DIST_ROOT / f"DiskTrace-v{VERSION}-Windows-x64-Setup.exe"
    if not (stage / "DiskTrace.exe").is_file() or not portable.is_file():
        raise RuntimeError("Build portable first")
    if setup.exists():
        raise FileExistsError(setup)
    files = sorted(p for p in stage.rglob("*") if p.is_file())
    if not files or any(p.is_symlink() for p in stage.rglob("*")):
        raise RuntimeError("Invalid portable file tree")
    compiler = shutil.which("makensis") or str(Path(os.environ.get("ProgramFiles(x86)", r"C:\Program Files (x86)")) / "NSIS" / "makensis.exe")
    if not Path(compiler).is_file():
        raise FileNotFoundError("NSIS compiler is required")
    install: list[str] = []
    uninstall: list[str] = []
    dirs: set[str] = set()
    for p in files:
        rel = p.relative_to(stage)
        par = str(rel.parent) if rel.parent != Path(".") else ""
        install.extend([f'SetOutPath "$INSTDIR\\{nsis_literal(par)}"', f'File "{nsis_literal(str(p.resolve()))}"'])
        uninstall.append(f'Delete "$INSTDIR\\{nsis_literal(str(rel))}"')
        dirs.update(str(parent) for parent in rel.parents if parent != Path("."))
    # Remove only known application-owned files, and only empty directories.
    uninstall.extend(f'RMDir "$INSTDIR\\{nsis_literal(d)}"' for d in sorted(dirs, key=lambda x: (x.count("\\"), len(x)), reverse=True))
    instructions = "\n".join(install)
    removals = "\n".join(uninstall)
    script = f'''Unicode true
Name "DiskTrace {VERSION}"
OutFile "{nsis_literal(str(setup.resolve()))}"
InstallDir "$LOCALAPPDATA\\Programs\\DiskTrace"
InstallDirRegKey HKCU "Software\\Microsoft\\Windows\\CurrentVersion\\Uninstall\\DiskTrace" "InstallLocation"
RequestExecutionLevel user
SetCompressor /SOLID lzma
ShowInstDetails show
ShowUninstDetails show
Page instfiles
UninstPage uninstConfirm
UninstPage instfiles
Section "DiskTrace"
 SetShellVarContext current
 {instructions}
 WriteUninstaller "$INSTDIR\\Uninstall.exe"
 WriteRegStr HKCU "Software\\Microsoft\\Windows\\CurrentVersion\\Uninstall\\DiskTrace" "DisplayName" "DiskTrace"
 WriteRegStr HKCU "Software\\Microsoft\\Windows\\CurrentVersion\\Uninstall\\DiskTrace" "DisplayVersion" "{VERSION}"
 WriteRegStr HKCU "Software\\Microsoft\\Windows\\CurrentVersion\\Uninstall\\DiskTrace" "InstallLocation" "$INSTDIR"
 WriteRegStr HKCU "Software\\Microsoft\\Windows\\CurrentVersion\\Uninstall\\DiskTrace" "UninstallString" "$\\\"$INSTDIR\\Uninstall.exe$\\\""
 CreateShortcut "$SMPROGRAMS\\DiskTrace.lnk" "$INSTDIR\\DiskTrace.exe"
SectionEnd
Section "Uninstall"
 SetShellVarContext current
 IfFileExists "$LOCALAPPDATA\\DiskTrace\\disktrace_state.sqlite3" 0 schedules_done
 ClearErrors
 ExecWait '$\\\"$INSTDIR\\DiskTrace.exe$\\\" --unregister-native-schedules' $0
 IfErrors schedules_failed
 StrCmp $0 "0" schedules_done
 schedules_failed:
 MessageBox MB_OK|MB_ICONSTOP "DiskTrace could not remove its own scheduled tasks. Application files were retained." /SD IDOK
 SetErrorLevel 1
 Abort
 schedules_done:
 Delete "$SMPROGRAMS\\DiskTrace.lnk"
 DeleteRegKey HKCU "Software\\Microsoft\\Windows\\CurrentVersion\\Uninstall\\DiskTrace"
 {removals}
 Delete "$INSTDIR\\Uninstall.exe"
 RMDir "$INSTDIR"
SectionEnd
'''
    with tempfile.TemporaryDirectory(prefix="nsis-", dir=DIST_ROOT) as temp:
        nsi = Path(temp) / "DiskTrace.nsi"
        nsi.write_text(script, encoding="utf-8-sig")
        subprocess.run([compiler, str(nsi)], check=True)
    if not setup.is_file() or setup.stat().st_size < 1024:
        raise RuntimeError("Installer missing")
    with zipfile.ZipFile(portable) as archive:
        if archive.testzip() is not None:
            raise RuntimeError("Portable ZIP failed verification")
    sums = DIST_ROOT / f"SHA256SUMS-v{VERSION}.txt"
    sums.write_text("".join(f"{sha256_file(p)}  {p.name}\n" for p in (portable, setup)), encoding="utf-8")
    print(sums.read_text())

if __name__ == "__main__":
    main()
