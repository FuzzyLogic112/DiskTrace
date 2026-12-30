"""Opt-in Windows tray for the existing pywebview WinForms/WebView2 host.

No separate agent process or dependency. Only the tray action and native
file pickers are exposed to page code. Selection never authorizes disk writes.
"""
from __future__ import annotations

import os


class TrayBridge:
    def __init__(self):
        self._window = None
        self._icon_path = None
        self._tray = self._menu = self._resource_icon = None
        self._attached = False

    def _bind(self, window, icon_path):
        self._window = window
        self._icon_path = icon_path

    def _dispose(self, *_):
        if self._tray is not None:
            self._tray.Visible = False
            self._tray.Dispose()
            self._tray = None
        if self._menu is not None:
            self._menu.Dispose()
            self._menu = None
        if self._resource_icon is not None:
            self._resource_icon.Dispose()
            self._resource_icon = None

    def pick_files(self):
        if not self._window or self._window.native is None:
            return []
        import webview
        return list(self._window.create_file_dialog(webview.FileDialog.OPEN, allow_multiple=True) or ())

    def pick_directory(self):
        if not self._window or self._window.native is None:
            return ""
        import webview
        items = self._window.create_file_dialog(webview.FileDialog.FOLDER, allow_multiple=False)
        return items[0] if items else ""

    def minimize_to_tray(self):
        if os.name != "nt" or not self._window or self._window.native is None:
            return {"ok": False, "message": "仅 Windows 原生桌面窗口支持托盘。"}
        import ctypes
        if not ctypes.windll.user32.FindWindowW("Shell_TrayWnd", None):
            return {"ok": False, "message": "未检测到 Windows 任务栏；窗口保持显示。"}
        form = self._window.native
        result = {"ok": False, "message": "托盘不可用；窗口保持显示。"}
        try:
            from System import Action
            from System.Drawing import Icon, SystemIcons
            from System.Windows.Forms import (ContextMenuStrip, FormWindowState,
                                               NotifyIcon, ToolStripMenuItem)

            def install():
                try:
                    if self._tray is not None:
                        result.update(ok=True, message="")
                        return
                    previous = form.WindowState

                    def restore(*_):
                        form.Show()
                        form.WindowState = previous if previous != FormWindowState.Minimized else FormWindowState.Normal
                        form.Activate()
                        self._dispose()

                    self._tray = NotifyIcon()
                    self._menu = ContextMenuStrip()
                    for label, callback in (("还原窗口", restore), ("退出盘迹", lambda *_: form.Close())):
                        item = ToolStripMenuItem(label)
                        item.Click += callback
                        self._menu.Items.Add(item)
                    self._tray.ContextMenuStrip = self._menu
                    if self._icon_path and self._icon_path.is_file():
                        self._resource_icon = Icon(str(self._icon_path))
                    self._tray.Icon = self._resource_icon or SystemIcons.Application
                    self._tray.Text = "盘迹 DiskTrace · 双击还原"
                    self._tray.DoubleClick += restore
                    if not self._attached:
                        form.FormClosed += self._dispose
                        self._attached = True
                    self._tray.Visible = True
                    # Never hide the only window until the restore and exit actions exist.
                    form.Hide()
                    result.update(ok=True, message="")
                except Exception:
                    self._dispose()
                    form.Show()

            if form.InvokeRequired:
                form.Invoke(Action(install))
            else:
                install()
        except Exception:
            pass
        return result
