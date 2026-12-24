"""平台差异都在这里：找窗口、抓窗口、摆浮层、全局快捷键。windows.py 与 x11.py 提供同一组名字。"""
from __future__ import annotations

import sys
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any, Protocol

import numpy as np

from ..core.geometry import Rect

OnImage = Callable[[np.ndarray], None]


@dataclass(frozen=True)
class Target:
    id: int
    pid: int
    app: str
    rect: Rect  # 物理像素，屏幕坐标


class Capture(Protocol):
    def stop(self) -> None: ...


class Platform(Protocol):
    """hint：抓不到当前窗口时该告诉用户什么。"""

    hint: str

    def front(self) -> Target | None: ...
    def find(self, id: int) -> Target | None: ...
    def main_of(self, pid: int) -> Target | None: ...
    def covered(self, target: Target) -> bool: ...
    def capture(self, target: Target, on_image: OnImage, on_stop: Callable[[], None]) -> Capture: ...
    def place(self, overlay: int, target: Target) -> None: ...
    def hotkeys(self, toggle: Callable[[], None], peek: Callable[[bool], None]) -> list[str]: ...
    def composited(self) -> bool: ...


def load() -> Any:
    if sys.platform == "win32":
        from .windows import Windows

        return Windows()
    if sys.platform.startswith("linux"):
        from .x11 import X11

        return X11()
    raise RuntimeError("macOS 请用原生版")
