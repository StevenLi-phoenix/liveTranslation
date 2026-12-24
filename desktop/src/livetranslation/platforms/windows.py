from __future__ import annotations

import ctypes
import logging
import os
import threading
import time
from collections.abc import Callable
from ctypes import wintypes as W

import numpy as np

from ..core.geometry import Rect
from . import OnImage, Target

log = logging.getLogger(__name__)
user32 = ctypes.WinDLL("user32", use_last_error=True)
dwmapi = ctypes.WinDLL("dwmapi")
kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
ENUM = ctypes.WINFUNCTYPE(W.BOOL, W.HWND, W.LPARAM)


def _sig(f, res, *args) -> None:
    f.restype, f.argtypes = res, args


_sig(user32.GetForegroundWindow, W.HWND)
_sig(user32.GetWindow, W.HWND, W.HWND, W.UINT)
_sig(user32.GetAncestor, W.HWND, W.HWND, W.UINT)
_sig(user32.GetWindowThreadProcessId, W.DWORD, W.HWND, ctypes.POINTER(W.DWORD))
_sig(user32.IsWindowVisible, W.BOOL, W.HWND)
_sig(user32.IsIconic, W.BOOL, W.HWND)
_sig(user32.GetClassNameW, ctypes.c_int, W.HWND, W.LPWSTR, ctypes.c_int)
_sig(user32.GetWindowTextW, ctypes.c_int, W.HWND, W.LPWSTR, ctypes.c_int)
_sig(user32.GetWindowLongPtrW, ctypes.c_ssize_t, W.HWND, ctypes.c_int)
_sig(user32.SetWindowPos, W.BOOL, W.HWND, W.HWND, ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_int, W.UINT)
_sig(user32.EnumWindows, W.BOOL, ENUM, W.LPARAM)
_sig(user32.RegisterHotKey, W.BOOL, W.HWND, ctypes.c_int, W.UINT, W.UINT)
_sig(user32.GetMessageW, ctypes.c_int, ctypes.POINTER(W.MSG), W.HWND, W.UINT, W.UINT)
_sig(user32.GetAsyncKeyState, ctypes.c_short, ctypes.c_int)
_sig(dwmapi.DwmGetWindowAttribute, ctypes.c_long, W.HWND, W.DWORD, ctypes.c_void_p, W.DWORD)
_sig(kernel32.OpenProcess, W.HANDLE, W.DWORD, W.BOOL, W.DWORD)
_sig(kernel32.CloseHandle, W.BOOL, W.HANDLE)
_sig(kernel32.QueryFullProcessImageNameW, W.BOOL, W.HANDLE, W.DWORD, W.LPWSTR, ctypes.POINTER(W.DWORD))

GW_HWNDPREV, GWL_EXSTYLE, WS_EX_TOPMOST = 3, -20, 0x8
HWND_TOP, HWND_TOPMOST, HWND_NOTOPMOST = 0, -1, -2
SWP = 0x0010 | 0x0200 | 0x0400  # NOACTIVATE | NOOWNERZORDER | NOSENDCHANGING
SHELL = {"Shell_TrayWnd", "Shell_SecondaryTrayWnd", "Progman", "WorkerW", "NotifyIconOverflowWindow", "TopLevelWindowForOverflowXamlIsland",
         "XamlExplorerHostIslandWindow", "Windows.UI.Core.CoreWindow"}


class Windows:
    hint = "抓不到这个窗口。独占全屏的游戏请改成“无边框窗口”"

    def __init__(self) -> None:
        self._names: dict[int, str] = {}

    def _name(self, pid: int) -> str:
        if pid not in self._names:
            h, name = kernel32.OpenProcess(0x1000, False, pid), ""
            if h:
                buf, n = ctypes.create_unicode_buffer(1024), W.DWORD(1024)
                if kernel32.QueryFullProcessImageNameW(h, 0, buf, ctypes.byref(n)):
                    name = os.path.splitext(os.path.basename(buf.value))[0]
                kernel32.CloseHandle(h)
            self._names[pid] = name
        return self._names[pid]

    def find(self, id: int) -> Target | None:
        if not id or not user32.IsWindowVisible(id) or user32.IsIconic(id):
            return None
        r = W.RECT()
        if dwmapi.DwmGetWindowAttribute(id, 9, ctypes.byref(r), ctypes.sizeof(r)) != 0:  # 不含阴影的真实边界
            return None
        cloaked = W.DWORD()
        dwmapi.DwmGetWindowAttribute(id, 14, ctypes.byref(cloaked), 4)
        if cloaked.value or r.right - r.left < 200 or r.bottom - r.top < 150:
            return None
        pid = W.DWORD()
        user32.GetWindowThreadProcessId(id, ctypes.byref(pid))
        title = ctypes.create_unicode_buffer(256)
        user32.GetWindowTextW(id, title, 256)
        return Target(id, pid.value, title.value or self._name(pid.value), Rect(r.left, r.top, r.right - r.left, r.bottom - r.top))

    def front(self) -> Target | None:
        h = user32.GetForegroundWindow()
        if not h:
            return None
        cls = ctypes.create_unicode_buffer(256)
        user32.GetClassNameW(h, cls, 256)
        t = None if cls.value in SHELL else self.find(h)
        return t if t and t.pid != os.getpid() else None

    def main_of(self, pid: int) -> Target | None:
        out: list[Target] = []

        def visit(h: int, _: int) -> bool:
            p = W.DWORD()
            user32.GetWindowThreadProcessId(h, ctypes.byref(p))
            if p.value == pid and (t := self.find(h)):
                out.append(t)
            return True

        user32.EnumWindows(ENUM(visit), 0)
        return max(out, key=lambda t: t.rect.w * t.rect.h, default=None)

    def covered(self, target: Target) -> bool:
        return False  # 浮层紧贴在目标窗口上方，别的窗口盖上来时自然一起被盖住

    def composited(self) -> bool:
        return True

    def place(self, overlay: int, target: Target) -> None:
        """插在目标窗口正上方，而不是置顶：切到别的窗口时浮层不会浮在它上面。"""
        top = bool(user32.GetWindowLongPtrW(target.id, GWL_EXSTYLE) & WS_EX_TOPMOST)
        if bool(user32.GetWindowLongPtrW(overlay, GWL_EXSTYLE) & WS_EX_TOPMOST) != top:
            user32.SetWindowPos(overlay, HWND_TOPMOST if top else HWND_NOTOPMOST, 0, 0, 0, 0, SWP | 0x1 | 0x2)
        prev = user32.GetWindow(target.id, GW_HWNDPREV)
        r = target.rect
        keep = prev == overlay
        user32.SetWindowPos(overlay, 0 if keep else (prev or HWND_TOP), int(r.x), int(r.y), int(r.w), int(r.h), SWP | (0x4 if keep else 0))

    def capture(self, target: Target, on_image: OnImage, on_stop: Callable[[], None]) -> _Capture:
        return _Capture(target.id, on_image, on_stop)

    def hotkeys(self, toggle: Callable[[], None], peek: Callable[[bool], None]) -> list[str]:
        """Alt+Shift+T 开关，按住 Alt+Q 看原文。返回注册失败的键。"""
        failed: list[str] = []
        ready = threading.Event()

        def loop() -> None:
            for i, (mods, vk, name) in enumerate(((0x1 | 0x4 | 0x4000, 0x54, "Alt+Shift+T"), (0x1 | 0x4000, 0x51, "Alt+Q")), 1):
                if not user32.RegisterHotKey(None, i, mods, vk):
                    failed.append(name)
            ready.set()
            m = W.MSG()
            while user32.GetMessageW(ctypes.byref(m), None, 0, 0) > 0:
                if m.message != 0x0312:
                    continue
                if m.wParam == 1:
                    toggle()
                else:
                    peek(True)
                    while user32.GetAsyncKeyState(0x51) & 0x8000:
                        time.sleep(0.02)
                    peek(False)

        threading.Thread(target=loop, daemon=True, name="hotkeys").start()
        ready.wait(2)
        return failed


class _Capture:
    """Windows Graphics Capture：只抓这一个窗口，被遮住也抓得到，浮层不会进画面。画面不变时系统不送帧。"""

    def __init__(self, hwnd: int, on_image: OnImage, on_stop: Callable[[], None]) -> None:
        from windows_capture import WindowsCapture

        self.alive = True
        # 旧版 Windows 10 不支持去掉黄框、隐藏鼠标，逐级退让
        for border, cursor in ((False, False), (None, False), (None, None)):
            cap = WindowsCapture(cursor_capture=cursor, draw_border=border, window_hwnd=hwnd)

            def arrived(frame, control) -> None:
                if self.alive:
                    on_image(np.array(frame.frame_buffer, copy=True))
                else:
                    control.stop()

            def closed() -> None:
                if self.alive:
                    self.alive = False
                    on_stop()

            arrived.__name__, closed.__name__ = "on_frame_arrived", "on_closed"
            cap.event(arrived)
            cap.event(closed)
            try:
                self.control = cap.start_free_threaded()
                return
            except Exception as e:  # noqa: BLE001 - 库把系统错误统一抛成 Exception
                log.info("抓窗口选项不支持（border=%s cursor=%s）：%s", border, cursor, e)
                error = e
        raise RuntimeError(f"无法抓取窗口：{error}")

    def stop(self) -> None:
        self.alive = False
        try:
            self.control.stop()
        except Exception as e:  # noqa: BLE001
            log.info("停止抓取：%s", e)
