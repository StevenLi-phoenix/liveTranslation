from __future__ import annotations

import math
import sys

from PySide6.QtCore import QPointF, QRectF, Qt
from PySide6.QtGui import QColor, QFont, QImage, QLinearGradient, QPainter, QTextLayout, QTextOption, QTransform

from .core.geometry import Rect
from .core.layout import Color, Paragraph
from .engine import Engine, Sticker
from .imaging import Palette

FAMILIES = ["Segoe UI", "Microsoft YaHei UI", "Yu Gothic UI", "Malgun Gothic"] if sys.platform == "win32" else [
    "Noto Sans", "Noto Sans CJK SC", "Noto Sans SC", "Source Han Sans SC", "WenQuanYi Micro Hei",
]


def box(p: Paragraph) -> Rect:
    return p.rect.grow(p.line_height * 0.18, p.pad)


def _color(c: Color) -> QColor:
    return QColor(*(max(0, min(255, round(v))) for v in c))


def _lay(text: str, size: float, weight: int, width: float, align: str) -> tuple[QTextLayout, float, float, list[int]]:
    font = QFont(FAMILIES)
    font.setPixelSize(max(1, round(size)))
    font.setWeight(QFont.Weight(weight))
    font.setHintingPreference(QFont.HintingPreference.PreferNoHinting)  # 不对齐像素格，小字才平滑
    lay = QTextLayout(text.replace("\n", " "), font)
    opt = QTextOption({"trailing": Qt.AlignmentFlag.AlignRight, "center": Qt.AlignmentFlag.AlignHCenter}.get(align, Qt.AlignmentFlag.AlignLeft))
    opt.setWrapMode(QTextOption.WrapMode.WrapAtWordBoundaryOrAnywhere)
    lay.setTextOption(opt)
    lay.beginLayout()
    y = wide = 0.0
    rows: list[int] = []
    while (line := lay.createLine()).isValid():
        line.setLineWidth(width)
        line.setPosition(QPointF(0, y))
        y += line.height()
        wide = max(wide, line.naturalTextWidth())
        rows.append(line.textLength())
    lay.endLayout()
    return lay, y, wide, rows


def paint(text: str, p: Paragraph, c: Palette, scale: float = 1.0) -> QImage:
    """画成一张透明图，尺寸 = box(p) × scale。"""
    b = box(p)
    w, h = max(3, math.ceil(b.w * scale)), max(3, math.ceil(b.h * scale))
    img = QImage(w, h, QImage.Format.Format_ARGB32_Premultiplied)
    img.fill(0)
    g = QPainter(img)
    g.setRenderHints(QPainter.RenderHint.Antialiasing | QPainter.RenderHint.TextAntialiasing)
    lh = p.line_height * scale
    r = min(lh * 0.22, h / 2, w / 2)
    grad = QLinearGradient(0, 0, w, 0)
    shades = c.shades or [c.background]
    for i, s in enumerate(shades):
        grad.setColorAt(i / max(1, len(shades) - 1), _color(s))
    g.setPen(Qt.PenStyle.NoPen)
    g.setBrush(grad)
    g.drawRoundedRect(QRectF(0, 0, w, h), r, r)
    inset = lh * 0.12
    area = max(4.0, w - 2 * inset)
    # 字号从原文行高起步往下找，直到整段放得进原来的框；中文行框上下的空白允许伸出去
    size = lh * 1.0
    fit = _lay(text, size, c.weight, area, p.alignment)
    while size > 6 and (fit[1] - size * 0.5 > h or fit[2] > area + 1):
        size *= 0.94
        fit = _lay(text, size, c.weight, area, p.alignment)
    if len(fit[3]) > 1 and fit[3][-1] <= 2:  # 末行只剩一两个字很难看：缩一点点能少一行就缩
        s = size
        while s > size * 0.72:
            s *= 0.96
            t = _lay(text, s, c.weight, area, p.alignment)
            if len(t[3]) < len(fit[3]):
                fit = t
                break
    g.setPen(_color(c.foreground))
    fit[0].draw(g, QPointF(inset, (h - fit[1]) / 2))
    g.end()
    return img


def draw(g: QPainter, stickers: list[Sticker], scale: float = 1.0) -> None:
    """scale：译文图的超采样倍数，旋转和缩放时边缘更干净。"""
    g.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform)
    for s in stickers:
        l = Engine.look(s.block)
        p = s.block.paragraph
        key = (s.text, s.block.epoch, s.block.revision, scale)
        if l.image_key != key:
            l.image, l.image_key = paint(s.text, p, s.palette, scale), key
        b, m = box(p), s.transform
        g.save()
        g.setTransform(QTransform(m.a, m.b, -m.b, m.a, m.tx, m.ty), True)
        g.drawImage(QRectF(b.x, b.y, b.w, b.h), l.image)
        g.restore()
