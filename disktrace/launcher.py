"""DiskTrace native WebView2 user interface and opt-in one-shot scheduled worker."""
from __future__ import annotations

import argparse
import os
import socket
import sys
import threading
import time
from pathlib import Path

import uvicorn

_LOG_DIR = None

from disktrace import __app_name__, __version__
from disktrace.server import DiskTraceEngine, create_app


def _default_state_dir() -> Path:
    if os.name == "nt":
        base = os.environ.get("LOCALAPPDATA")
        if not base:
            raise RuntimeError("无法定位当前用户的 LocalAppData。")
        return Path(base) / "DiskTrace"
    return Path(os.environ.get("XDG_STATE_HOME") or (Path.home() / ".local" / "state")) / "DiskTrace"


def _resolve_runtime_paths() -> tuple[Path, Path, Path]:
    """兼容源码运行与 PyInstaller Windows 独立桌面 App 运行"""
    if getattr(sys, "frozen", False):
        exe_dir = Path(sys.executable).resolve().parent
        bundle_dir = Path(getattr(sys, "_MEIPASS", exe_dir)).resolve()
        static_dir = bundle_dir / "web_dist"
        if not static_dir.exists():
            static_dir = exe_dir / "web_dist"
        state_dir = _default_state_dir()
        return exe_dir, state_dir, static_dir

    root_dir = Path(__file__).resolve().parent.parent
    return root_dir, _default_state_dir(), root_dir / "web" / "dist"


def _bind_local(port=0):
    # Reserve before handing the single-use session URL to the WebView. Never send
    # it to a previously-running listener or to another process racing our bind.
    sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    try:
        if os.name == "nt":
            sock.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
        sock.bind(("127.0.0.1", port))
        sock.listen(128)
        return sock
    except BaseException:
        sock.close()
        raise


def _crash_log(state_dir: Path, exc: BaseException) -> None:
    import traceback
    try:
        # Diagnostics contain code locations, not exception text, request URLs,
        # filesystem paths, credentials or one-time desktop session parameters.
        from disktrace.safety import safe_path
        path = safe_path(state_dir / "crash.log", missing_ok=True)
        stack = traceback.extract_tb(exc.__traceback__)
        report = type(exc).__name__ + "\n" + "\n".join(
            f"{Path(frame.filename).name}:{frame.lineno} {frame.name}" for frame in stack)
        path.write_text(report, encoding="utf-8")
    except (OSError, RuntimeError):
        pass


def main() -> None:
    parser = argparse.ArgumentParser(description=f"{__app_name__} V{__version__} - Windows 离线全磁盘管家桌面客户端")
    parser.add_argument("--port", type=int, default=0, help="指定本地核心引擎监听端口 (127.0.0.1)")
    parser.add_argument("--headless", action="store_true", help="无头服务模式（供自测与自动化验收使用，不弹桌面窗）")
    parser.add_argument("--exit-after", type=int, default=0, metavar="SECONDS",
                        help="仅限隔离无头验收：到时优雅关闭服务（1–300 秒）")
    parser.add_argument("--gui-smoke", action="store_true",
                        help="仅限 Windows 隔离原生窗口验收：确认 WebView2 已渲染真实沙箱界面")
    parser.add_argument("--state-dir", type=str, default="", help="自定义隔离状态与沙箱目录")
    parser.add_argument("--mode", choices=("formal", "sandbox", "demo"), default="formal",
                        help="正式模式与隔离演示使用独立状态；后台任务只支持正式模式")
    group = parser.add_mutually_exclusive_group()
    group.add_argument("--run-schedule", metavar="ID", help="运行一个已获持久授权的到期 Windows 计划")
    group.add_argument("--unregister-native-schedules", action="store_true",
                       help="卸载前撤销当前用户及此状态目录中本软件创建的任务")
    args = parser.parse_args()

    app_root, default_state_dir, static_dir = _resolve_runtime_paths()
    mode = "sandbox" if args.mode == "demo" else args.mode
    if args.exit_after and not (args.headless and mode == "sandbox" and 1 <= args.exit_after <= 300):
        parser.error("--exit-after 仅适用于 --headless --mode sandbox 的 1–300 秒验收。")
    if args.gui_smoke and not (os.name == "nt" and mode == "sandbox" and not args.headless and args.state_dir):
        parser.error("--gui-smoke 仅适用于指定隔离临时状态目录的 Windows 原生窗口。")
    if not args.state_dir and mode == "sandbox":
        default_state_dir /= "sandbox-demo"
    state_dir = Path(args.state_dir).absolute() if args.state_dir else default_state_dir
    bundled_dir = Path(getattr(sys, "_MEIPASS", app_root)).resolve()

    if args.run_schedule or args.unregister_native_schedules:
        if mode != "formal" or args.headless or args.port:
            parser.error("计划命令仅支持正式模式，不启动 HTTP 服务。")
        if not (state_dir / "disktrace_state.sqlite3").is_file():
            if args.unregister_native_schedules:
                return
            parser.error("没有已授权的计划数据库。")

    engine = DiskTraceEngine(app_root=app_root, state_dir=state_dir, bundled_dir=bundled_dir, mode=mode)
    global _LOG_DIR
    _LOG_DIR = engine.state_dir
    if args.unregister_native_schedules:
        from disktrace.native_schedule import operation_lock, unregister_all_native
        from disktrace.archiver import SafetyAbortError
        try:
            # The per-user registry cannot grow while the GUI is closed and
            # this lock is held. Refuse uninstall rather than orphan a task.
            with operation_lock(engine.state_dir, "desktop-instance"):
                if unregister_all_native(engine):
                    raise SystemExit(1)
        except SafetyAbortError as exc:
            raise SystemExit(1) from exc
        return
    if args.run_schedule:
        from disktrace.native_schedule import run_native
        from disktrace.archiver import SafetyAbortError
        try:
            reports = run_native(engine, args.run_schedule)
        except SafetyAbortError as exc:
            raise SystemExit(0 if exc.code == "OPERATION_BUSY" else 1) from exc
        if any(r.get("action") == "aborted" for r in reports):
            raise SystemExit(1)
        return

    if args.headless:
        _serve(engine, static_dir, bundled_dir, app_root, args)
        return

    from disktrace.native_schedule import operation_lock
    from disktrace.archiver import SafetyAbortError
    try:
        with operation_lock(engine.state_dir, "desktop-instance"):
            _serve(engine, static_dir, bundled_dir, app_root, args)
    except SafetyAbortError as exc:
        if exc.code != "OPERATION_BUSY":
            raise
        if os.name == "nt":
            import ctypes
            ctypes.windll.user32.MessageBoxW(None, "盘迹已在运行，请通过任务栏或托盘还原已有窗口。", __app_name__, 0x40)


def _serve(engine, static_dir, bundled_dir, app_root, args):
    app = create_app(engine=engine, static_dir=static_dir)
    sock = _bind_local(args.port)
    port = sock.getsockname()[1]
    url = f"http://127.0.0.1:{port}"
    config = uvicorn.Config(app, host="127.0.0.1", port=port, log_config=None, access_log=False)
    server = uvicorn.Server(config)
    if args.headless:
        timer = threading.Timer(args.exit_after, setattr, (server, "should_exit", True)) if args.exit_after else None
        if timer:
            timer.daemon = True
            timer.start()
        try:
            server.run(sockets=[sock])
        finally:
            if timer:
                timer.cancel()
            sock.close()
        return

    server_thread = threading.Thread(target=server.run, kwargs={"sockets":[sock]}, daemon=True)
    server_thread.start()

    # 使用原生 Windows WebView2 独立桌面窗体宿主（真正独立的客户端窗口，绝不打开 Edge/Chrome 浏览器）
    try:
        deadline = time.monotonic() + 12
        while not server.started and server_thread.is_alive() and time.monotonic() < deadline:
            time.sleep(0.02)
        if not server.started:
            raise RuntimeError("本地服务未启动，未打开桌面会话。")
        if engine.mode == "formal":
            from urllib.parse import urlencode
            url += "/?" + urlencode({"session": engine.access_token})
        import webview

        icon_path = bundled_dir / "assets" / "disktrace.ico"
        if not icon_path.exists():
            icon_path = app_root / "assets" / "disktrace.ico"

        from disktrace.native_tray import TrayBridge
        tray = TrayBridge() if os.name == "nt" else None
        window = webview.create_window(
            title=f"{__app_name__} V{__version__}",
            js_api=tray,
            url=url,
            width=1420,
            height=900,
            min_size=(1060, 680),
            resizable=True,
            background_color="#F2F5F9",
            text_select=True,
        )
        if tray is not None:
            tray._bind(window, icon_path)
        # pywebview can silently fall back to MSHTML even when edgechromium was
        # requested. Vite's modern UI cannot run there; reject before creating
        # a blank/obsolete browser window. initialized is a synchronous event.
        def require_webview2(renderer):
            return renderer == "edgechromium" if os.name == "nt" else True

        window.events.initialized += require_webview2
        smoke_ready = threading.Event()
        if args.gui_smoke:
            from disktrace.safety import safe_path
            flag = safe_path(engine.state_dir / "gui-smoke-ready.txt", missing_ok=True)
            pending = safe_path(engine.state_dir / ".gui-smoke-pending", missing_ok=True)
            if flag.exists() or pending.exists():
                raise RuntimeError("GUI 验收标志已存在，请使用新的隔离目录。")

            def on_loaded():
                def verify_dom():
                    stop = time.monotonic() + 20
                    while time.monotonic() < stop:
                        try:
                            ready = window.evaluate_js(
                                "Boolean(document.querySelector('nav') && "
                                "document.querySelector('h1') && "
                                "document.body.innerText.includes('扫描隔离测试卷') && "
                                "window.pywebview && window.pywebview.api)"
                            )
                            if ready and webview.renderer == "edgechromium":
                                with safe_path(pending, missing_ok=True).open("x", encoding="utf-8") as f:
                                    f.write("edgechromium + sandbox UI")
                                smoke_ready.set()
                                pending.replace(flag)
                                return
                        except Exception:
                            if smoke_ready.is_set():
                                return
                        time.sleep(.15)
                threading.Thread(target=verify_dom, daemon=True).start()
            window.events.loaded += on_loaded

        webview.start(
            gui="edgechromium" if os.name == "nt" else None,
            icon=str(icon_path) if icon_path.exists() else None,
            debug=False,
        )
        if os.name == "nt" and webview.renderer != "edgechromium":
            msg = "无法使用 Microsoft Edge WebView2。请先从微软安装 WebView2 Runtime，再重新启动盘迹。"
            if not os.environ.get("CI"):
                import ctypes
                ctypes.windll.user32.MessageBoxW(None, msg, __app_name__, 0x10)
            raise RuntimeError(msg)
        if args.gui_smoke and not smoke_ready.is_set():
            raise RuntimeError("未观察到 WebView2 中的实际沙箱界面。")
    finally:
        # 关闭独立桌面窗口后立即优雅退出本地引擎，不残留后台进程
        server.should_exit = True
        server_thread.join(timeout=5.0)
        sock.close()


if __name__ == "__main__":
    try:
        main()
    except Exception as _exc:
        if _LOG_DIR is not None:
            _crash_log(_LOG_DIR, _exc)
        raise

