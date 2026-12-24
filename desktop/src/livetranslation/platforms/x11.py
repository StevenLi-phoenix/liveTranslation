"""X11，以及 Wayland 桌面上经 XWayland 运行的程序（多数 Steam / Proton 游戏）。"""
from __future__ import annotations

import ctypes
import logging
import os
import threading
import time
from collections.abc import Callable

import numpy as np
from Xlib import XK, X, display, error

from ..core.geometry import Rect
from . import OnImage, Target

log = logging.getLogger(__name__)
P, UL, INT, UINT = ctypes.c_void_p, ctypes.c_ulong, ctypes.c_int, ctypes.c_uint


def _lib(name: str) -> ctypes.CDLL:
    return ctypes.CDLL({"X11": "libX11.so.6", "Xext": "libXext.so.6", "Xcomposite": "libXcomposite.so.1", "c": "libc.so.6"}[name], use_errno=True)


class X11:
    def __init__(self) -> None:
        self.d = display.Display()
        self.root = self.d.screen().root
        self.wayland = bool(os.environ.get("WAYLAND_DISPLAY"))
        self.hint = "抓不到这个窗口。Wayland 桌面只支持经 XWayland 运行的程序（多数 Steam 游戏）" if self.wayland else "抓不到这个窗口"

    def _atom(self, n: str) -> int:
        return self.d.intern_atom(n)

    def _prop(self, w, n: str):
        p = w.get_full_property(self._atom(n), X.AnyPropertyType)
        return p.value if p and len(p.value) else None

    def find(self, id: int) -> Target | None:
        try:
            w = self.d.create_resource_object("window", id)
            if w.get_attributes().map_state != X.IsViewable:
                return None
            g = w.get_geometry()
            if g.width < 200 or g.height < 150:
                return None
            o = self.root.translate_coords(w, 0, 0)
            pid = self._prop(w, "_NET_WM_PID")
            name = self._prop(w, "_NET_WM_NAME")
            title = bytes(name).decode("utf-8", "replace") if name is not None and not isinstance(name, str) else (name or (w.get_wm_class() or ("", ""))[1])
            return Target(id, int(pid[0]) if pid is not None else 0, title, Rect(o.x, o.y, g.width, g.height))
        except (error.XError, AttributeError):
            return None

    def _active(self) -> int:
        v = self._prop(self.root, "_NET_ACTIVE_WINDOW")
        if v is not None:
            return int(v[0])
        f = self.d.get_input_focus().focus  # 没有窗口管理器时退回输入焦点
        return getattr(f, "id", 0)

    def front(self) -> Target | None:
        t = self.find(self._active()) if self._active() else None
        return t if t and t.pid != os.getpid() else None

    def main_of(self, pid: int) -> Target | None:
        ids = self._prop(self.root, "_NET_CLIENT_LIST")
        found = [t for i in (ids if ids is not None else self._tree(self.root)) if (t := self.find(int(i))) and t.pid == pid]
        return max(found, key=lambda t: t.rect.w * t.rect.h, default=None)

    def _tree(self, w, depth: int = 3) -> list[int]:
        try:
            kids = w.query_tree().children
        except error.XError:
            return []
        return [k.id for k in kids] + ([i for k in kids for i in self._tree(k, depth - 1)] if depth else [])

    def covered(self, target: Target) -> bool:
        """窗口管理器把浮层一律放在最上面，所以别的窗口盖上来时要主动让开。"""
        a = self._active()
        if not a or a == target.id:
            return False
        t = self.find(a)
        return bool(t and t.pid not in (target.pid, os.getpid()) and (i := t.rect.inter(target.rect)) and i.w * i.h > 0.02 * target.rect.w * target.rect.h)

    def composited(self) -> bool:
        return bool(self.d.get_selection_owner(self._atom("_NET_WM_CM_S0")))

    def place(self, overlay: int, target: Target) -> None:
        r = target.rect
        try:
            self.d.create_resource_object("window", overlay).configure(x=int(r.x), y=int(r.y), width=int(r.w), height=int(r.h), stack_mode=X.Above)
            self.d.sync()
        except error.XError as e:
            log.debug("摆放浮层：%s", e)

    def capture(self, target: Target, on_image: OnImage, on_stop: Callable[[], None]) -> _Capture:
        return _Capture(target.id, on_image, on_stop)

    def hotkeys(self, toggle: Callable[[], None], peek: Callable[[bool], None]) -> list[str]:
        """Alt+Shift+T 开关，按住 Alt+Q 看原文。返回注册失败的键。"""
        d = display.Display()
        root, failed = d.screen().root, []
        t, q = (d.keysym_to_keycode(XK.string_to_keysym(k)) for k in ("t", "q"))
        for code, mods, name in ((t, X.Mod1Mask | X.ShiftMask, "Alt+Shift+T"), (q, X.Mod1Mask, "Alt+Q")):
            caught = error.CatchError(error.BadAccess)
            for lock in (0, X.LockMask, X.Mod2Mask, X.LockMask | X.Mod2Mask):  # 大写锁定、数字锁定都不影响
                root.grab_key(code, mods | lock, True, X.GrabModeAsync, X.GrabModeAsync, onerror=caught)
            d.sync()
            if caught.get_error():
                failed.append(name)

        def loop() -> None:
            while True:
                e = d.next_event()
                if e.type != X.KeyPress:
                    continue
                if e.detail == t:
                    toggle()
                elif e.detail == q:
                    peek(True)
                    while d.query_keymap()[q // 8] >> (q % 8) & 1:
                        time.sleep(0.02)
                    peek(False)
                    while d.pending_events():  # 按住期间的自动重复
                        d.next_event()

        threading.Thread(target=loop, daemon=True, name="hotkeys").start()
        return failed


class _XImage(ctypes.Structure):
    _fields_ = [("width", INT), ("height", INT), ("xoffset", INT), ("format", INT), ("data", P), ("byte_order", INT), ("bitmap_unit", INT), ("bitmap_bit_order", INT),
                ("bitmap_pad", INT), ("depth", INT), ("bytes_per_line", INT), ("bits_per_pixel", INT)]  # 后面的字段用不到


class _Shm(ctypes.Structure):
    _fields_ = [("shmseg", UL), ("shmid", INT), ("shmaddr", P), ("readOnly", INT)]


class _Attr(ctypes.Structure):
    _fields_ = [("x", INT), ("y", INT), ("width", INT), ("height", INT), ("border_width", INT), ("depth", INT), ("visual", P), ("root", UL), ("c_class", INT),
                ("bit_gravity", INT), ("win_gravity", INT), ("backing_store", INT), ("backing_planes", UL), ("backing_pixel", UL), ("save_under", INT), ("colormap", UL),
                ("map_installed", INT), ("map_state", INT), ("all_event_masks", ctypes.c_long), ("your_event_mask", ctypes.c_long), ("do_not_propagate_mask", ctypes.c_long),
                ("override_redirect", INT), ("screen", P)]


_HANDLER = ctypes.CFUNCTYPE(INT, P, P)
_errors = 0


def _on_error(_d: int, _e: int) -> int:
    global _errors
    _errors += 1  # Xlib 的默认处理是直接退出进程；窗口随时可能消失，这里只计数
    return 0


_handler = _HANDLER(_on_error)


class _Capture:
    """XComposite + 共享内存：抓单个窗口自己的画面，被遮住也抓得到，浮层不会进画面。"""

    def __init__(self, win: int, on_image: OnImage, on_stop: Callable[[], None]) -> None:
        self.x, self.ext, self.comp, self.c = _lib("X11"), _lib("Xext"), _lib("Xcomposite"), _lib("c")
        for f, res, args in ((self.x.XOpenDisplay, P, [P]), (self.x.XCloseDisplay, INT, [P]), (self.x.XSync, INT, [P, INT]), (self.x.XGetWindowAttributes, INT, [P, UL, P]),
                             (self.x.XFreePixmap, INT, [P, UL]), (self.x.XSetErrorHandler, P, [_HANDLER]), (self.x.XFree, INT, [P]),
                             (self.ext.XShmQueryExtension, INT, [P]), (self.ext.XShmCreateImage, ctypes.POINTER(_XImage), [P, P, UINT, INT, P, P, UINT, UINT]),
                             (self.ext.XShmAttach, INT, [P, P]), (self.ext.XShmDetach, INT, [P, P]), (self.ext.XShmGetImage, INT, [P, UL, P, INT, INT, UL]),
                             (self.comp.XCompositeRedirectWindow, None, [P, UL, INT]), (self.comp.XCompositeUnredirectWindow, None, [P, UL, INT]), (self.comp.XCompositeNameWindowPixmap, UL, [P, UL]),
                             (self.c.shmget, INT, [INT, ctypes.c_size_t, INT]), (self.c.shmat, P, [INT, P, INT]), (self.c.shmdt, INT, [P]), (self.c.shmctl, INT, [INT, INT, P])):
            f.restype, f.argtypes = res, args
        self.win, self.on_image, self.on_stop, self.alive = win, on_image, on_stop, True
        self.x.XSetErrorHandler(_handler)
        self.d = self.x.XOpenDisplay(None)
        if not self.d or not self.ext.XShmQueryExtension(self.d):
            raise RuntimeError("X 服务器不支持共享内存抓屏")
        self.comp.XCompositeRedirectWindow(self.d, win, 0)
        self.x.XSync(self.d, 0)
        self.thread = threading.Thread(target=self._loop, daemon=True, name="capture")
        self.thread.start()

    def _attr(self) -> _Attr | None:
        a = _Attr()
        return a if self.x.XGetWindowAttributes(self.d, self.win, ctypes.byref(a)) else None

    def _loop(self) -> None:
        size, res, last, still, checked = None, None, None, 0, 0.0
        try:
            while self.alive:
                t = time.perf_counter()
                if t - checked > 0.1:
                    checked = t
                    a = self._attr()
                    if a is None:
                        break
                    if a.map_state != 2:  # 最小化了：等它回来
                        time.sleep(0.2)
                        continue
                    if (a.width, a.height) != size:  # 窗口尺寸变了，旧像素图作废
                        self._release(res)
                        res, size = self._alloc(a), (a.width, a.height)
                        if res is None:
                            time.sleep(0.1)
                            size = None
                            continue
                pixmap, img, _, view = res
                before = _errors
                if self.ext.XShmGetImage(self.d, pixmap, img, 0, 0, 0xFFFFFFFF) and _errors == before:
                    probe = view[::16, ::16].copy()
                    still = still + 1 if last is not None and probe.shape == last.shape and np.array_equal(probe, last) else 0
                    last = probe
                    if still < 2 or still % 4 == 0:  # 抽样没变时少送，细小变化也不会漏太久
                        self.on_image(view.copy())
                else:
                    size = None
                # 画面静止一秒后降到 20 次/秒
                time.sleep(max(0.001, (1 / 20 if still > 60 else 1 / 60) - (time.perf_counter() - t)))
        except Exception:
            log.exception("抓窗口中断")
        self._release(res)
        self.comp.XCompositeUnredirectWindow(self.d, self.win, 0)
        self.x.XCloseDisplay(self.d)
        if self.alive:
            self.alive = False
            self.on_stop()

    def _alloc(self, a: _Attr):
        before = _errors
        pixmap = self.comp.XCompositeNameWindowPixmap(self.d, self.win)
        self.x.XSync(self.d, 0)
        if _errors != before:
            return None
        s = _Shm()
        img = self.ext.XShmCreateImage(self.d, a.visual, a.depth, 2, None, ctypes.byref(s), a.width, a.height)
        if not img or img.contents.bits_per_pixel != 32:
            log.error("不支持的画面格式，深度 %s", a.depth)
            return None
        i = img.contents
        n = i.bytes_per_line * i.height
        s.shmid = self.c.shmget(0, n, 0o1600)
        s.shmaddr = i.data = self.c.shmat(s.shmid, None, 0)
        s.readOnly = 0
        self.ext.XShmAttach(self.d, ctypes.byref(s))
        self.x.XSync(self.d, 0)
        self.c.shmctl(s.shmid, 0, None)  # 标记删除：两边都断开后系统自动回收
        if _errors != before:
            return None
        buf = (ctypes.c_uint8 * n).from_address(s.shmaddr)
        view = np.frombuffer(buf, np.uint8).reshape(i.height, i.bytes_per_line)[:, : i.width * 4].reshape(i.height, i.width, 4)
        return pixmap, img, s, view

    def _release(self, res) -> None:
        if res:
            pixmap, img, s, _ = res
            self.ext.XShmDetach(self.d, ctypes.byref(s))
            self.x.XFreePixmap(self.d, pixmap)
            self.x.XSync(self.d, 0)
            self.x.XFree(img)
            self.c.shmdt(s.shmaddr)

    def stop(self) -> None:
        self.alive = False
        self.thread.join(1)
