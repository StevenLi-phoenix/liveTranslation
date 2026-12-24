from __future__ import annotations

import math
from dataclasses import dataclass
from typing import NamedTuple

Point = tuple[float, float]


def dist(a: Point, b: Point) -> float:
    return math.hypot(a[0] - b[0], a[1] - b[1])


class Rect(NamedTuple):
    x: float
    y: float
    w: float
    h: float

    @property
    def x1(self) -> float:
        return self.x + self.w

    @property
    def y1(self) -> float:
        return self.y + self.h

    @property
    def mid(self) -> Point:
        return (self.x + self.w / 2, self.y + self.h / 2)

    def union(self, o: Rect) -> Rect:
        x, y = min(self.x, o.x), min(self.y, o.y)
        return Rect(x, y, max(self.x1, o.x1) - x, max(self.y1, o.y1) - y)

    def inter(self, o: Rect) -> Rect | None:
        x, y = max(self.x, o.x), max(self.y, o.y)
        w, h = min(self.x1, o.x1) - x, min(self.y1, o.y1) - y
        return Rect(x, y, w, h) if w >= 0 and h >= 0 else None

    def grow(self, dx: float, dy: float) -> Rect:
        return Rect(self.x - dx, self.y - dy, self.w + 2 * dx, self.h + 2 * dy)

    def contains(self, p: Point) -> bool:
        return self.x <= p[0] < self.x1 and self.y <= p[1] < self.y1

    def integral(self) -> Rect:
        x, y = math.floor(self.x), math.floor(self.y)
        return Rect(x, y, math.ceil(self.x1) - x, math.ceil(self.y1) - y)


def iou(a: Rect, b: Rect) -> float:
    i = a.inter(b)
    if i is None:
        return 0.0
    v = i.w * i.h
    return v / max(a.w * a.h + b.w * b.h - v, 1e-6)


class Quad(NamedTuple):
    """四角按阅读方向：左上、右上、右下、左下。"""

    tl: Point
    tr: Point
    br: Point
    bl: Point

    @staticmethod
    def of(r: Rect) -> Quad:
        return Quad((r.x, r.y), (r.x1, r.y), (r.x1, r.y1), (r.x, r.y1))

    @property
    def center(self) -> Point:
        return (sum(p[0] for p in self) / 4, sum(p[1] for p in self) / 4)

    @property
    def height(self) -> float:
        return (dist(self.tl, self.bl) + dist(self.tr, self.br)) / 2

    @property
    def width(self) -> float:
        return (dist(self.tl, self.tr) + dist(self.bl, self.br)) / 2

    @property
    def bounds(self) -> Rect:
        xs, ys = [p[0] for p in self], [p[1] for p in self]
        return Rect(min(xs), min(ys), max(xs) - min(xs), max(ys) - min(ys))


@dataclass(frozen=True, slots=True)
class Similarity:
    """x' = a·x − b·y + tx，y' = b·x + a·y + ty。"""

    a: float = 1.0
    b: float = 0.0
    tx: float = 0.0
    ty: float = 0.0

    @property
    def scale(self) -> float:
        return math.hypot(self.a, self.b)

    @property
    def angle(self) -> float:
        return math.atan2(self.b, self.a)

    def pt(self, p: Point) -> Point:
        return (self.a * p[0] - self.b * p[1] + self.tx, self.b * p[0] + self.a * p[1] + self.ty)

    def quad(self, q: Quad) -> Quad:
        return Quad(*(self.pt(p) for p in q))

    @property
    def inverse(self) -> Similarity:
        d = max(self.a * self.a + self.b * self.b, 1e-9)
        a, b = self.a / d, -self.b / d
        return Similarity(a, b, -(a * self.tx - b * self.ty), -(b * self.tx + a * self.ty))

    def then(self, n: Similarity) -> Similarity:
        """先做 self，再做 n。"""
        tx, ty = n.pt((self.tx, self.ty))
        return Similarity(n.a * self.a - n.b * self.b, n.b * self.a + n.a * self.b, tx, ty)

    @staticmethod
    def around(scale: float, angle: float, c: Point, to: Point) -> Similarity:
        """指定缩放和角度，并把点 c 放到 to。"""
        a, b = scale * math.cos(angle), scale * math.sin(angle)
        return Similarity(a, b, to[0] - a * c[0] + b * c[1], to[1] - b * c[0] - a * c[1])

    @staticmethod
    def fit(src: Quad, dst: Quad) -> Similarity:
        """四角对四角的最小二乘，单角误差被平均掉。"""
        c0, c1 = src.center, dst.center
        re = im = den = 0.0
        for p, q in zip(src, dst):
            px, py, qx, qy = p[0] - c0[0], p[1] - c0[1], q[0] - c1[0], q[1] - c1[1]
            re += px * qx + py * qy
            im += px * qy - py * qx
            den += px * px + py * py
        if den < 1e-6:
            return Similarity(1, 0, c1[0] - c0[0], c1[1] - c0[1])
        a, b = re / den, im / den
        return Similarity(a, b, c1[0] - a * c0[0] + b * c0[1], c1[1] - b * c0[0] - a * c0[1])


IDENTITY = Similarity()
