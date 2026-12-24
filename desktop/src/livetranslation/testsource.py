"""自检用的测试画面：两个移动的对话框、旋转缩放的标题、一列菜单，按显示器刷新率重绘。"""
from __future__ import annotations

import math
import time

from PySide6.QtCore import QPointF, QRectF, Qt, QTimer
from PySide6.QtGui import QColor, QFont, QFontDatabase, QPainter, QPen
from PySide6.QtWidgets import QApplication, QWidget

TABLE = {"Dragon Slain": "巨龙已讨伐！任务完成", "CITY GUARD": "城市卫兵", "Halt!": "站住！北桥在暴风雨结束前禁止通行。", "MERCHANT": "商人", "Fresh potions": "新鲜药水和附魔卷轴！日落前半价。",
         "New Game": "新游戏", "Continue": "继续", "Settings": "设置", "Quit to Desktop": "退出到桌面"}


def dialogs(t: float) -> list[tuple[str, str, str, float, float]]:
    return [("CITY GUARD", "Halt! The northern bridge is", "closed until the storm passes.", 200 + 170 * math.sin(t * 1.1), 150 + 50 * math.sin(t * 1.7)),
            ("MERCHANT", "Fresh potions and enchanted", "scrolls! Half price before sunset.", 760 - 200 * math.sin(t * 0.8), 330 + 70 * math.cos(t * 1.3))]


class Source(QWidget):
    def __init__(self) -> None:
        super().__init__(None, Qt.WindowType.FramelessWindowHint)
        self.setWindowTitle("Live Translation Self Test")
        self.setFixedSize(1280, 720)
        self.t0, self.n = time.perf_counter(), 0
        fams = QFontDatabase.families()
        self.family = next((f for f in ("Segoe UI", "Noto Sans", "DejaVu Sans", "Helvetica") if f in fams), fams[0] if fams else "")
        self.timer = QTimer(self, interval=16, timerType=Qt.TimerType.PreciseTimer)
        self.timer.timeout.connect(self.update)
        self.timer.start()

    def _text(self, g: QPainter, s: str, x: float, y: float, px: int, c: QColor, bold: bool = False) -> None:
        f = QFont(self.family)
        f.setPixelSize(px)
        f.setBold(bold)
        g.setFont(f)
        g.setPen(c)
        g.drawText(QPointF(x, y + px * 0.93), s)

    def paintEvent(self, _) -> None:
        t = time.perf_counter() - self.t0
        g = QPainter(self)
        g.setRenderHints(QPainter.RenderHint.Antialiasing | QPainter.RenderHint.TextAntialiasing)
        g.fillRect(self.rect(), QColor(41, 51, 46))
        for i in range(60):
            g.fillRect(QRectF(i * 137 % 1300 - 60 + 40 * math.sin(t * 0.5), i * 71 % 720, 50, 34), QColor.fromHsvF(i / 60, 0.5, 0.3))
        for a, l1, l2, x, y in dialogs(t):
            g.setPen(QPen(QColor(70, 90, 140), 1))
            g.setBrush(QColor(20, 26, 44))
            g.drawRoundedRect(QRectF(x, y, 340, 96), 10, 10)
            self._text(g, a, x + 14, y + 10, 15, QColor(90, 190, 255), True)
            self._text(g, l1, x + 14, y + 34, 19, QColor(255, 255, 255))
            self._text(g, l2, x + 14, y + 60, 19, QColor(255, 255, 255))
        for i, m in enumerate(("New Game", "Continue", "Settings", "Quit to Desktop")):
            self._text(g, m, 60, 400 + i * 44, 26, QColor(255, 222, 120), True)
        g.save()
        g.translate(760, 70)
        g.rotate(math.degrees(0.12 * math.sin(t * 1.2)))
        s = 0.85 + 0.2 * math.sin(t)
        g.scale(s, s)
        self._text(g, "Dragon Slain! Quest Complete", -290, -24, 40, QColor(255, 242, 204), True)
        g.restore()
        self.n += 1
        for b in range(8):  # 帧号条码：数真实上屏帧数用
            g.fillRect(1140 + b * 16, 700, 16, 16, QColor(255, 255, 255) if self.n >> b & 1 else QColor(0, 0, 0))


def main() -> int:
    app = QApplication.instance() or QApplication([])
    w = Source()
    w.move(40, 30)
    w.show()
    w.raise_()
    w.activateWindow()
    return app.exec()
