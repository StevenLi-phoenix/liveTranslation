"""一帧画面和贴着像素做的事：指纹、配准、取色、量空隙。"""
from __future__ import annotations

import math
from dataclasses import dataclass, field

import cv2
import numpy as np

from .core.geometry import Point, Quad, Rect, Similarity
from .core.layout import Color, Paragraph

_LUMA = np.array([29, 150, 77], np.int32)


@dataclass
class Frame:
    image: np.ndarray  # H×W×4，BGRA
    time: float

    @property
    def size(self) -> tuple[int, int]:
        return self.image.shape[1], self.image.shape[0]

    @property
    def green(self) -> np.ndarray:
        return self.image[..., 1]

    def sample(self, x: np.ndarray, y: np.ndarray) -> np.ndarray:
        h, w = self.image.shape[:2]
        return self.image[np.clip(y.astype(np.intp), 0, h - 1), np.clip(x.astype(np.intp), 0, w - 1), :3]

    def fingerprint(self, r: Rect, cols: int = 30, rows: int = 8) -> np.ndarray:
        """区域的稀疏亮度指纹，用来判断“这块变没变”。"""
        w, h = self.size
        i = r.inter(Rect(0, 0, w, h))
        if i is None or i.w < 4 or i.h < 4:
            return np.empty(0, np.int16)
        xs = (i.x + (np.arange(cols) + 0.5) / cols * i.w).astype(np.intp).clip(0, w - 1)
        ys = (i.y + (np.arange(rows) + 0.5) / rows * i.h).astype(np.intp).clip(0, h - 1)
        return (self.image[np.ix_(ys, xs)][..., :3].astype(np.int32) @ _LUMA >> 8).astype(np.int16).ravel()


def difference(a: np.ndarray, b: np.ndarray) -> float:
    return float(np.abs(a - b).mean()) if a.size and a.size == b.size else 255.0


def register(a: np.ndarray, b: np.ndarray, area: Rect, guess: Point) -> Point | None:
    """前后两帧（绿通道，近似亮度）同一块区域的亚像素位移。先在 guess 附近搜，对不上再放大到 ±36 像素。
    平坦、被遮挡或变了内容时返回 None。"""
    h, w = a.shape
    for reach in (5, 36):
        gx, gy = round(guess[0]), round(guess[1])
        x0, x1 = max(int(area.x), 0, reach - gx), min(int(area.x1), w - 1, w - 1 - reach - gx)
        y0, y1 = max(int(area.y), 0, reach - gy), min(int(area.y1), h - 1, h - 1 - reach - gy)
        if x1 - x0 <= 24 or y1 - y0 <= 8:
            return None
        patch = a[y0:y1, x0:x1]
        energy = float(patch.var()) * patch.size
        if energy <= patch.size * 60:
            return None
        window = b[y0 + gy - reach : y1 + gy + reach, x0 + gx - reach : x1 + gx + reach]
        k = 1
        if patch.size > 100_000:  # 高分屏上的大块文字先缩一半，精度足够，快四倍以上
            k = 2
            patch = cv2.resize(patch, (patch.shape[1] // 2, patch.shape[0] // 2), interpolation=cv2.INTER_AREA)
            window = cv2.resize(window[: window.shape[0] // 2 * 2, : window.shape[1] // 2 * 2], None, fx=0.5, fy=0.5, interpolation=cv2.INTER_AREA)
            energy = float(patch.var()) * patch.size
        cost = cv2.matchTemplate(window, patch, cv2.TM_SQDIFF)
        best, _, (i, j), _ = cv2.minMaxLoc(cost)
        if best * 4 >= energy or not (0 < i < cost.shape[1] - 1 and 0 < j < cost.shape[0] - 1):
            continue

        def sub(lo: float, hi: float, best: float = best) -> float:
            d = lo - 2 * best + hi
            return 0.0 if d < 1 else 0.5 * (lo - hi) / d

        return (gx - reach + k * (i + sub(float(cost[j, i - 1]), float(cost[j, i + 1]))), gy - reach + k * (j + sub(float(cost[j - 1, i]), float(cost[j + 1, i]))))
    return None


class Look:
    """一段文字在识别那一刻的样子。拿它和当前画面比，就知道译文底下是不是真有这段字，差了多少也能顺手校正。"""

    MATCH = 0.5

    def __init__(self, green: np.ndarray, r: Rect, pose: Similarity, single: bool) -> None:
        self.rect, self.turns = r, single and r.w >= 160
        self.scale = min(1.0, 260 / max(r.w, 1), 90 / max(r.h, 1))
        self.size = max(8, int(r.w * self.scale)), max(6, int(r.h * self.scale))
        self.patch = self._cut(green, pose, 0)

    def _cut(self, green: np.ndarray, m: Similarity, margin: int) -> np.ndarray:
        """按姿态 m 把画面摆正，取出文字所在的一块，四周多留 margin。"""
        k, r = 1 / self.scale, self.rect
        x, y = m.pt((r.x - margin * k, r.y - margin * k))
        t = np.array([[m.a * k, -m.b * k, x], [m.b * k, m.a * k, y]], np.float32)
        size = self.size[0] + 2 * margin, self.size[1] + 2 * margin
        return cv2.warpAffine(green, t, size, flags=cv2.INTER_LINEAR | cv2.WARP_INVERSE_MAP, borderMode=cv2.BORDER_REPLICATE)

    def _score(self, green: np.ndarray, m: Similarity, margin: int) -> tuple[float, Similarity]:
        _, v, _, (i, j) = cv2.minMaxLoc(cv2.matchTemplate(self._cut(green, m, margin), self.patch, cv2.TM_CCOEFF_NORMED))
        dx, dy = (i - margin) / self.scale, (j - margin) / self.scale
        return v, Similarity(m.a, m.b, m.tx + m.a * dx - m.b * dy, m.ty + m.b * dx + m.a * dy)

    def _around(self, green: np.ndarray, m: Similarity, scales: tuple[float, ...], angles: tuple[float, ...], margin: int) -> tuple[float, Similarity]:
        c = self.rect.mid
        return max((self._score(green, Similarity.around(m.scale * k, m.angle + d, c, m.pt(c)), margin) for k in scales for d in angles), key=lambda x: x[0])

    def settle(self, green: np.ndarray, m: Similarity) -> tuple[float, Similarity]:
        """m 附近几个像素内最吻合的姿态，和吻合程度。"""
        best = self._score(green, m, 4)
        if self.turns and best[0] < 0.75:
            for k, d in ((0.03, 0.02), (0.012, 0.008)):
                best = max(best, self._around(green, best[1], (1 - k, 1, 1 + k), (-d, 0, d), 3), key=lambda x: x[0])
        return best

    def find(self, green: np.ndarray, m: Similarity, reach: int = 170) -> Similarity | None:
        """跟丢之后在附近重新找。"""
        if abs(m.angle) < 0.03:
            b = m.quad(Quad.of(self.rect)).bounds
            k = 0.5 if b.h > 24 else 1.0
            h, w = green.shape
            x0, y0, x1, y1 = max(0, int(b.x) - reach), max(0, int(b.y) - reach), min(w, int(b.x1) + reach), min(h, int(b.y1) + reach)
            size = max(8, round(b.w * k)), max(5, round(b.h * k))
            area = green[y0:y1, x0:x1]
            if area.shape[1] * k > size[0] + 2 and area.shape[0] * k > size[1] + 2:
                area = cv2.resize(area, None, fx=k, fy=k, interpolation=cv2.INTER_AREA)
                _, v, _, (i, j) = cv2.minMaxLoc(cv2.matchTemplate(area, cv2.resize(self.patch, size, interpolation=cv2.INTER_AREA), cv2.TM_CCOEFF_NORMED))
                if v >= 0.6:
                    v, n = self.settle(green, Similarity(m.a, m.b, m.tx + x0 + i / k - b.x, m.ty + y0 + j / k - b.y))
                    if v >= 0.65:
                        return n
        if self.turns:  # 倾斜、缩放中的标题：连角度和大小一起试
            v, n = self._around(green, m, (0.8, 0.87, 0.94, 1.0, 1.07, 1.15, 1.24), (-0.1, -0.05, 0.0, 0.05, 0.1), max(8, int(70 * self.scale)))
            if v >= 0.35:
                v, n = self.settle(green, n)
                if v >= 0.65:
                    return n
        return None


Step = tuple[Point, tuple[float, float] | None]  # 中心位移，(缩放比, 转角) 或没量


def register_turn(a: np.ndarray, b: np.ndarray, area: Rect, guess: Point, single: bool = True) -> Step | None:
    """单行长条左右两半各配准一次，由两个位移算出旋转和缩放；其余只量平移。"""
    if single and area.w >= 6 * min(area.h, 40) and area.w >= 160:
        half = area.w / 2
        l = register(a, b, Rect(area.x, area.y, half, area.h), guess)
        r = register(a, b, Rect(area.x + half, area.y, half, area.h), guess) if l else None
        if l and r:
            dx, dy = r[0] - l[0], r[1] - l[1]
            turn = (math.hypot(half + dx, dy) / half, math.atan2(dy, half + dx)) if math.hypot(dx, dy) > 0.1 else (1.0, 0.0)
            if abs(turn[0] - 1) < 0.15 and abs(turn[1]) < 0.15:
                return ((l[0] + r[0]) / 2, (l[1] + r[1]) / 2), turn
    d = register(a, b, area, guess)
    return (d, None) if d else None


@dataclass
class Palette:
    """一段文字的原配色。译文用同样的底色和字色盖上去，看起来像原生界面。颜色为 RGB。"""

    background: Color
    foreground: Color
    weight: int = 500
    shades: list[Color] = field(default_factory=list)  # 从左到右几段的底色：游戏界面多是渐变


def _rgb(v: np.ndarray) -> Color:
    return float(v[2]), float(v[1]), float(v[0])


def palette(p: Paragraph, f: Frame) -> Palette:
    m, h, whole = p.pose, p.line_height, p.rect

    def at(x: np.ndarray, y: np.ndarray) -> np.ndarray:
        return f.sample(m.a * x - m.b * y + m.tx, m.b * x + m.a * y + m.ty).astype(np.float32)

    ring, column, inner = [], [], []
    for l in p.lines:
        r = l.rect.grow(h * 0.15, h * 0.12)
        x = r.x + r.w * (np.arange(40) + 0.5) / 40
        k = ((x - whole.x) / max(whole.w, 1) * 8).astype(int).clip(0, 7)
        for y in (r.y, r.y1 - 1):
            ring.append(at(x, np.full(40, y)))
            column.append(k)
        gx, gy = np.meshgrid(l.rect.x + l.rect.w * (np.arange(90) + 0.5) / 90, l.rect.y + l.rect.h * (np.arange(14) + 0.5) / 14)
        inner.append(at(gx.ravel(), gy.ravel()))
    ring_, col, px = np.concatenate(ring), np.concatenate(column), np.concatenate(inner)
    bg = np.median(ring_, 0)
    d = np.linalg.norm(px - bg, axis=1)
    n = max(8, len(px) // 14)  # 与底色差距最大的一批像素就是笔画
    ink = np.median(px[np.argpartition(-d, n)[:n]], 0)
    contrast = float(np.linalg.norm(ink - bg))
    fg = ink
    # 对比太低时沿原色方向拉开，保住色相和“暗淡”的层次；实在认不出字色才用黑白
    if contrast < 14:
        fg = np.full(3, 20.0 if float(bg @ np.array([0.114, 0.587, 0.299])) > 128 else 245.0)
    elif contrast < 75:
        fg = np.clip(bg + (ink - bg) * (75 / contrast), 0, 255)
    shades = []
    for k in range(8):
        c = ring_[col == k]
        v = np.median(c, 0) if len(c) >= 2 else bg
        shades.append(_rgb(v if np.linalg.norm(v - bg) < 45 else bg))  # 离群太远多半是压到了旁边的图标
    cover = 0.2 if contrast < 40 else float((d > contrast / 2).mean())  # 笔画占比估字重
    return Palette(_rgb(bg), _rgb(fg), 400 if cover < 0.17 else 500 if cover < 0.235 else 700, shades)


def fill(r: Rect, f: Frame) -> np.ndarray:
    """一小块区域的主色（量化后的众数）：角标是实心底，普通文字则是背景占多数。"""
    x, y = np.meshgrid(r.x + r.w * (np.arange(24) + 0.5) / 24, r.y + r.h * (np.arange(16) + 0.5) / 16)
    c = f.sample(x.ravel(), y.ravel())
    q = c >> 5
    key = (q[:, 0].astype(int) << 6) | (q[:, 1].astype(int) << 3) | q[:, 2]
    return c[key == np.bincount(key).argmax()].astype(np.float32).mean(0)


def _ink_columns(x0: int, x1: int, r: Rect, bg: np.ndarray, f: Frame, rows: int = 14) -> tuple[np.ndarray, np.ndarray]:
    x, y = np.meshgrid(np.arange(x0, x1 + 1), r.y + r.h * (np.arange(rows) + 0.5) / rows)
    c = f.sample(x, y).astype(np.float32)
    return ((c - bg) ** 2).sum(-1) > 45**2, c


def icon_edge(r: Rect, text: np.ndarray, bg: np.ndarray, f: Frame) -> float | None:
    """识别框左端粘着一个异色小图标时，返回文字真正开始的位置。"""
    x0, x1 = max(0, int(r.x)), min(f.size[0] - 1, int(r.x + min(1.6 * r.h, r.w * 0.4)))
    if x1 - x0 <= 4:
        return None
    on, c = _ink_columns(x0, x1, r, bg, f)
    any_ = on.any(0)
    if not any_.any():
        return None
    s = int(any_.argmax())
    gap = np.flatnonzero(~any_[s:])
    if not gap.size or on[:, s : s + gap[0]].sum() <= 6:
        return None
    e = s + int(gap[0])
    a = c[:, s:e][on[:, s:e]].mean(0)
    u, v = a - bg, text - bg
    # 图标的颜色和正文差得远才算；同色的第一个字母不能剥
    if np.linalg.norm(a - text) < 95 or np.linalg.norm(u) < 70 or np.linalg.norm(u / np.linalg.norm(u) - v / max(np.linalg.norm(v), 1e-3)) < 0.6:
        return None
    nxt = np.flatnonzero(any_[e:])
    return x0 + e + int(nxt[0]) - 1 if nxt.size else None


def blank(a: float, b: float, r: Rect, bg: np.ndarray, f: Frame) -> tuple[int, int] | None:
    """横向 a…b 之间最宽的一段空白（整列都接近底色）。"""
    x0, x1 = max(0, int(a)), min(f.size[0] - 1, int(b))
    if x1 <= x0:
        return None
    free = ~_ink_columns(x0, x1, r, bg, f, 12)[0].any(0)
    edge = np.flatnonzero(np.diff(np.concatenate(([0], free.view(np.int8), [0]))))
    if not edge.size:
        return None
    runs = edge.reshape(-1, 2)
    s, e = runs[(runs[:, 1] - runs[:, 0]).argmax()]
    return x0 + int(s), x0 + int(e)
