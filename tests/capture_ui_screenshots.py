"""端到端桌面 UI 自动演示与界面截图采集脚本（使用本地 Playwright 连接隔离运行的盘迹服务，采集全套证据截图）"""

from __future__ import annotations

import socket
import subprocess
import sys
import tempfile
import time
from pathlib import Path

from playwright.sync_api import sync_playwright

PROJECT_ROOT = Path(__file__).resolve().parent.parent
SCREENSHOT_DIR = PROJECT_ROOT / "docs" / "screenshots"


def _free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind(("127.0.0.1", 0))
        return int(s.getsockname()[1])


def main() -> None:
    SCREENSHOT_DIR.mkdir(parents=True, exist_ok=True)
    port = _free_port()
    url = f"http://127.0.0.1:{port}"

    exe_path = PROJECT_ROOT / "release" / "DiskTrace-v1.0.0-Windows-x64-Portable" / "DiskTrace.exe"
    cmd = (
        [str(exe_path), "--headless", "--port", str(port), "--state-dir", "{TMP}"]
        if exe_path.exists()
        else [sys.executable, "-m", "disktrace.launcher", "--headless", "--port", str(port), "--state-dir", "{TMP}"]
    )
    print("Launching UI test target:", exe_path if exe_path.exists() else "python module")

    with tempfile.TemporaryDirectory(prefix="disktrace_ui_demo_") as tmp_state:
        real_cmd = [tmp_state if c == "{TMP}" else c for c in cmd]
        proc = subprocess.Popen(
            real_cmd,
            cwd=str(PROJECT_ROOT),
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
        )
        try:
            # 等待本地服务就绪
            for _ in range(30):
                with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
                    if s.connect_ex(("127.0.0.1", port)) == 0:
                        break
                time.sleep(0.3)

            with sync_playwright() as p:
                browser = p.chromium.launch(headless=True)
                context = browser.new_context(viewport={"width": 1480, "height": 940})
                page = context.new_page()
                page.goto(url, wait_until="networkidle")

                # 1. 一键扫描全部隔离测试卷并等待扫描完成横幅后截取全盘总览
                page.get_by_role("button", name="1. 扫描全部隔离测试卷").click()
                page.get_by_text("已完成 3 块隔离测试卷的只读快照与归属分析").wait_for(state="visible", timeout=15000)
                page.wait_for_timeout(400)
                page.screenshot(path=str(SCREENSHOT_DIR / "01_overview_volumes.png"), full_page=True)

                # 2. 前往「磁盘详情与增量」注入突增样本并生成第二次快照，查看软件归属排行与快照增量
                page.get_by_role("button", name="磁盘详情与增量").click()
                page.wait_for_timeout(600)
                page.get_by_role("button", name="注入突增日志样本").click()
                page.wait_for_timeout(700)
                page.get_by_role("button", name="生成新快照 (对比增量)").click()
                page.get_by_text("只读扫描已结束").wait_for(state="visible", timeout=15000)
                page.wait_for_timeout(900)
                page.screenshot(path=str(SCREENSHOT_DIR / "02_volume_detail_ranking.png"), full_page=True)

                page.get_by_role("tab", name="快照差异时间线与异常增长").click()
                page.get_by_text("异常增长告警").wait_for(state="visible", timeout=10000)
                page.wait_for_timeout(500)
                page.screenshot(path=str(SCREENSHOT_DIR / "03_snapshot_diff_anomaly.png"), full_page=True)

                # 3. 跨盘精确查重与硬链接识别
                page.get_by_role("button", name="跨盘精确查重").click()
                page.wait_for_timeout(500)
                page.get_by_role("button", name="开始跨卷 SHA-256 查重").click()
                page.get_by_text("查重完成").wait_for(state="visible", timeout=10000)
                page.wait_for_timeout(400)
                page.screenshot(path=str(SCREENSHOT_DIR / "04_cross_volume_duplicates.png"), full_page=True)

                # 4. 可解释建议、先预览再授权、弹出危险动作范围与后果确认框并完成备份+清理
                page.get_by_role("button", name="清理建议与授权").click()
                page.wait_for_timeout(700)
                auth_vol_btn = page.get_by_role("button", name="第 1 步：点击开通当前隔离卷授权")
                auth_vol_btn.wait_for(state="visible", timeout=10000)
                auth_vol_btn.click()
                page.get_by_role("button", name="当前卷已授权写操作 (点击撤回只读)").wait_for(state="visible", timeout=10000)

                for _ in range(2):
                    pbtn = page.get_by_role("button", name="确认已预览").first
                    pbtn.wait_for(state="visible", timeout=10000)
                    pbtn.click()
                    abtn = page.get_by_role("button", name="开通本规则授权").first
                    abtn.wait_for(state="visible", timeout=10000)
                    abtn.click()
                    page.wait_for_timeout(500)

                enabled_clean_btn = page.locator("button:has-text('先备份再清理'):not([disabled])").first
                enabled_clean_btn.wait_for(state="visible", timeout=10000)
                enabled_clean_btn.click()
                confirm_btn = page.get_by_role("button", name="我已核对范围，确认执行")
                confirm_btn.wait_for(state="visible", timeout=10000)
                page.wait_for_timeout(300)
                page.screenshot(path=str(SCREENSHOT_DIR / "05_cleanup_danger_confirm_modal.png"), full_page=False)

                confirm_btn.click()
                page.get_by_text("安全清理成功").wait_for(state="visible", timeout=15000)
                page.wait_for_timeout(400)
                page.screenshot(path=str(SCREENSHOT_DIR / "06_cleanup_executed_and_protection.png"), full_page=True)

                # 5. 日周月自动计划与审计日志
                page.get_by_role("button", name="日周月计划日志").click()
                page.wait_for_timeout(500)
                page.get_by_role("button", name="为当前卷保存计划").click()
                page.wait_for_timeout(700)
                page.screenshot(path=str(SCREENSHOT_DIR / "07_schedules_and_audit_logs.png"), full_page=True)

                # 6. 备份中心浏览与防覆盖验证还原
                page.get_by_role("button", name="备份中心与恢复").click()
                page.wait_for_timeout(500)
                browse_btns = page.get_by_role("button", name="浏览与恢复")
                if browse_btns.count() > 0:
                    browse_btns.first.click()
                    page.wait_for_timeout(500)
                page.screenshot(path=str(SCREENSHOT_DIR / "08_backup_center_and_restore.png"), full_page=True)

                browser.close()
                print("Screenshots captured successfully:", [p.name for p in sorted(SCREENSHOT_DIR.glob("*.png"))])
        finally:
            proc.terminate()
            try:
                proc.wait(timeout=5)
            except Exception:
                proc.kill()
            # 安全移除临时目录中的联接点
            junc = Path(tmp_state) / "sandbox_volumes" / "vol_sys" / "AppData" / "Local" / "Temp" / "junction_to_outside"
            if junc.exists() or __import__("os").path.lexists(junc):
                subprocess.run(["cmd", "/c", "rmdir", str(junc)], capture_output=True)


if __name__ == "__main__":
    main()
