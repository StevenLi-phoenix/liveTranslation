from __future__ import annotations

import sys

from PySide6.QtCore import QRectF, Qt
from PySide6.QtGui import QColor, QFont, QImage, QPainter, QPaintEvent, QPolygonF, QRegion
from PySide6.QtWidgets import QWidget

from . import painter
from .core.geometry import Quad
from .engine import Sticker
from .imaging import Frame
from .platforms import Target


class Overlay(QWidget):
    """盖在目标窗口上的透明层，鼠标键盘都穿过去。画布坐标 = 抓到的画面坐标。"""

    def __init__(self, platform) -> None:
        f = Qt.WindowType
        flags = f.FramelessWindowHint | f.Tool | f.WindowTransparentForInput | f.WindowDoesNotAcceptFocus | f.NoDropShadowWindowHint
        if sys.platform != "win32":
            flags |= f.BypassWindowManagerHint | f.WindowStaysOnTopHint
        super().__init__(None, flags)
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground)
        self.setAttribute(Qt.WidgetAttribute.WA_ShowWithoutActivating)
        self.platform = platform
        self.composited = platform.composited()
        self.stickers: list[Sticker] = []
        self.frame: Frame | None = None
        self.size_: tuple[int, int] = (1, 1)
        self.notice = ""
        self.peeking = False
        self._key: object = None

    def follow(self, t: Target | None) -> None:
        want = t is not None and not self.peeking and not self.platform.covered(t)
        if want != self.isVisible():
            self.setVisible(want)
            self._key = None
        if want and t:
            self.platform.place(int(self.winId()), t)

    def show_(self, stickers: list[Sticker], size: tuple[int, int], frame: Frame | None = None) -> None:
        """frame：同步显示时一起上屏的那一帧；None 表示直接叠在真实窗口上。"""
        key = (tuple((s.block.id, s.text, s.block.epoch, s.transform) for s in stickers), size, frame.time if frame else None, self.notice)
        if key == self._key:
            return
        self._key, self.stickers, self.frame, self.size_ = key, stickers, frame, size
        if not self.composited:
            self._shape()
        self.update()

    def _shape(self) -> None:
        """没有合成器时窗口不能半透明：把窗口裁成译文的形状。"""
        if self.frame:
            self.clearMask()
            return
        r = QRegion(0, 0, 1, 1)
        s = self._scale()
        for k in self.stickers:
            q = k.transform.quad(Quad.of(painter.box(k.block.paragraph)))
            r = r.united(QRegion(QPolygonF([_pt(p, s) for p in q]).toPolygon()))
        if self.notice:
            r = r.united(QRegion(self._badge().toAlignedRect()))
        self.setMask(r)

    def _scale(self) -> float:
        return self.width() / max(1, self.size_[0])

    def _badge(self) -> QRectF:
        w = 24 + 14 * len(self.notice)
        return QRectF((self.width() - w) / 2, 12, w, 30)

    def paintEvent(self, _: QPaintEvent) -> None:
        g = QPainter(self)
        if self.composited:
            g.setCompositionMode(QPainter.CompositionMode.CompositionMode_Source)
            g.fillRect(self.rect(), Qt.GlobalColor.transparent)
            g.setCompositionMode(QPainter.CompositionMode.CompositionMode_SourceOver)
        s = self._scale()
        g.save()
        g.scale(s, s)
        if self.frame:
            i = self.frame.image
            g.drawImage(0, 0, QImage(i.data, i.shape[1], i.shape[0], i.strides[0], QImage.Format.Format_RGB32))
        painter.draw(g, self.stickers, 2.0 if any(k.transform.b or k.transform.a != 1 for k in self.stickers) else max(1.0, s * self.devicePixelRatioF()))
        g.restore()
        if self.notice:
            g.setRenderHint(QPainter.RenderHint.Antialiasing)
            g.setPen(Qt.PenStyle.NoPen)
            g.setBrush(QColor(0, 0, 0, 190))
            b = self._badge()
            g.drawRoundedRect(b, 15, 15)
            font = QFont(painter.FAMILIES)
            font.setPixelSize(14)
            g.setFont(font)
            g.setPen(QColor(255, 255, 255))
            g.drawText(b, Qt.AlignmentFlag.AlignCenter, self.notice)


def _pt(p: tuple[float, float], s: float):
    from PySide6.QtCore import QPointF

    return QPointF(p[0] * s, p[1] * s)
