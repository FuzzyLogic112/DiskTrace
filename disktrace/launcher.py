"""盘迹 DiskTrace V1.0 — 原生 Windows 桌面客户端启动器（内嵌 Microsoft Edge WebView2 独立窗体，不打开外部浏览器）：
- 启动纯本地 127.0.0.1 离线核心引擎（零外网连接、零 AI、零遥测）；
- 默认以 pywebview 原生 Windows WebView2 桌面 App 窗体运行（独立进程、专属图标、无地址栏、关窗自动优雅退出）；
- 支持 `--headless`（供自动化测试/验收巡检）、`--browser`（强制外部窗口回退）或 `--port` 指定端口。"""

from __future__ import annotations

import argparse
import os
import socket
import sys
import threading
import time
from pathlib import Path

import uvicorn

from disktrace import __app_name__, __version__
from disktrace.server import DiskTraceEngine, create_app


def _resolve_runtime_paths() -> tuple[Path, Path, Path]:
    """兼容源码运行与 PyInstaller Windows 独立桌面 App 运行"""
    if getattr(sys, "frozen", False):
        exe_dir = Path(sys.executable).resolve().parent
        bundle_dir = Path(getattr(sys, "_MEIPASS", exe_dir)).resolve()
        static_dir = bundle_dir / "web_dist"
        if not static_dir.exists():
            static_dir = exe_dir / "web_dist"
        state_dir = exe_dir / "isolated_state"
        return exe_dir, state_dir, static_dir

    root_dir = Path(__file__).resolve().parent.parent
    return root_dir, root_dir / "isolated_state", root_dir / "web" / "dist"


def _find_free_port(preferred: int = 18765) -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        if s.connect_ex(("127.0.0.1", preferred)) != 0:
            return preferred
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind(("127.0.0.1", 0))
        return int(s.getsockname()[1])


def _wait_for_server(port: int, timeout: float = 10.0) -> bool:
    deadline = time.time() + timeout
    while time.time() < deadline:
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
            if s.connect_ex(("127.0.0.1", port)) == 0:
                return True
        time.sleep(0.1)
    return False


def _crash_log(state_dir: Path, exc: BaseException) -> None:
    import traceback
    try:
        state_dir.mkdir(parents=True, exist_ok=True)
        (state_dir / "crash.log").write_text(traceback.format_exc(), encoding="utf-8")
    except OSError:
        pass


def main() -> None:
    parser = argparse.ArgumentParser(description=f"{__app_name__} V{__version__} - Windows 离线全磁盘管家桌面客户端")
    parser.add_argument("--port", type=int, default=0, help="指定本地核心引擎监听端口 (127.0.0.1)")
    parser.add_argument("--headless", action="store_true", help="无头服务模式（供自测与自动化验收使用，不弹桌面窗）")
    parser.add_argument("--state-dir", type=str, default="", help="自定义隔离状态与沙箱目录")
    args = parser.parse_args()

    app_root, default_state_dir, static_dir = _resolve_runtime_paths()
    state_dir = Path(args.state_dir).resolve() if args.state_dir else default_state_dir
    bundled_dir = Path(getattr(sys, "_MEIPASS", app_root)).resolve()

    port = args.port if args.port > 0 else _find_free_port(18765)
    url = f"http://127.0.0.1:{port}"

    engine = DiskTraceEngine(app_root=app_root, state_dir=state_dir, bundled_dir=bundled_dir)
    app = create_app(engine=engine, static_dir=static_dir)

    if args.headless:
        print(f"[{__app_name__} V{__version__}] 无头本地引擎已就绪：{url}")
        uvicorn.run(app, host="127.0.0.1", port=port, log_level="warning")
        return

    # 启动嵌入式本地引擎后台线程（不暴露外网，仅 127.0.0.1 内部 IPC 通信）
    config = uvicorn.Config(app, host="127.0.0.1", port=port, log_config=None, access_log=False)
    server = uvicorn.Server(config)
    server_thread = threading.Thread(target=server.run, daemon=True)
    server_thread.start()
    _wait_for_server(port, timeout=12.0)

    # 使用原生 Windows WebView2 独立桌面窗体宿主（真正独立的客户端窗口，绝不打开 Edge/Chrome 浏览器）
    try:
        import webview

        icon_path = bundled_dir / "assets" / "disktrace.ico"
        if not icon_path.exists():
            icon_path = app_root / "assets" / "disktrace.ico"

        webview.create_window(
            title=f"{__app_name__} V{__version__}",
            url=url,
            width=1420,
            height=900,
            min_size=(1060, 680),
            resizable=True,
            background_color="#F2F5F9",
            text_select=True,
        )
        webview.start(
            gui="edgechromium" if os.name == "nt" else None,
            icon=str(icon_path) if icon_path.exists() else None,
            debug=False,
        )
    finally:
        # 关闭独立桌面窗口后立即优雅退出本地引擎，不残留后台进程
        server.should_exit = True
        server_thread.join(timeout=2.0)


if __name__ == "__main__":
    try:
        main()
    except BaseException as _exc:  # noqa: BLE001
        _root, _state, _ = _resolve_runtime_paths()
        _crash_log(_state, _exc)
        raise

