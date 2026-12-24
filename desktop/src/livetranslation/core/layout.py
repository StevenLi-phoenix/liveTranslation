from __future__ import annotations

import math
from dataclasses import dataclass, field, replace

from . import text as T
from .geometry import IDENTITY, Quad, Rect, Similarity

Color = tuple[float, float, float]

# 前几个阈值来自真实轨迹的测量：同行基线偏差 <=0.06 行高，跨行 >=0.95。改动时 Swift 版要一起改。
MAX_BASELINE_DRIFT = 0.35
MAX_HORIZONTAL_GAP = 0.6
MAX_HORIZONTAL_OVERLAP = 0.35
MIN_HEIGHT_RATIO = 0.65
PARAGRAPH_HEIGHT_RATIO = 0.72
PARAGRAPH_GAP = (-0.35, 0.95)
ICONS = "•·●○◐◑◉◦▪▶►▸✳✻✽＊*※☆★"


def color_gap2(a: Color | None, b: Color | None) -> float:
    return 0.0 if a is None or b is None else sum((x - y) ** 2 for x, y in zip(a, b))


@dataclass
class Line:
    text: str
    rect: Rect  # 绕自身中心转正之后的框，rect.h 始终是真实字高
    confidence: float = 1.0
    angle: float = 0.0
    marked: bool = False  # 行首图标或列表符号已剥掉，画面上保留原样
    tint: Color | None = None  # 字色
    ground: Color | None = None  # 底色

    def __post_init__(self) -> None:
        # 短词的角度多是噪声
        if abs(self.angle) < 0.03 or abs(math.sin(self.angle)) * self.rect.w < 0.35 * self.rect.h:
            self.angle = 0.0


@dataclass
class Paragraph:
    """一段完整的话。翻译以段为单位，换行不会把句子切碎。"""

    lines: list[Line] = field(default_factory=list)
    alignment: str = "leading"
    pad: float = 0.0  # 底板向上下多盖的高度，已避开相邻文字

    @property
    def rect(self) -> Rect:
        r = self.lines[0].rect
        for l in self.lines[1:]:
            r = r.union(l.rect)
        return r

    @property
    def pose(self) -> Similarity:
        """转正的框 → 画面。"""
        t = self.lines[0].angle
        c = self.rect.mid
        return IDENTITY if t == 0 else Similarity.around(1.0, t, c, c)

    @property
    def bounds(self) -> Rect:
        return self.pose.quad(Quad.of(self.rect)).bounds

    @property
    def line_height(self) -> float:
        return sorted(l.rect.h for l in self.lines)[len(self.lines) // 2]

    @property
    def longest(self) -> Line:
        return max(self.lines, key=lambda l: len(l.text))

    @property
    def text(self) -> str:
        s = self.lines[0].text
        for l in self.lines[1:]:
            if s.endswith("-") and l.text[:1].islower():
                s = s[:-1] + l.text
                continue
            glue = bool(s and l.text) and T.is_cjk(s[-1]) and T.is_cjk(l.text[0]) and T.language(s) != "ko"
            s += ("" if glue else " ") + l.text
        return s


def _same_line(a: Rect, b: Rect) -> bool:
    h = max(a.h, b.h)
    if h <= 0 or min(a.h, b.h) / h < MIN_HEIGHT_RATIO or abs(a.mid[1] - b.mid[1]) > MAX_BASELINE_DRIFT * h:
        return False
    if max(b.x - a.x1, a.x - b.x1) > MAX_HORIZONTAL_GAP * h:
        return False
    overlap = min(a.x1, b.x1) - max(a.x, b.x)
    return max(0.0, overlap) / max(min(a.w, b.w), 1) <= MAX_HORIZONTAL_OVERLAP


def merge_lines(lines: list[Line]) -> list[Line]:
    out: list[Line] = []
    for l in sorted(lines, key=lambda l: l.rect.x):
        for i, a in enumerate(out):
            if a.angle == 0 and l.angle == 0 and _same_line(a.rect, l.rect) and a.text[-1:] not in tuple(":：") and color_gap2(a.ground, l.ground) <= 35**2:
                glue = T.is_cjk(a.text[-1:] or " ") and T.is_cjk(l.text[:1] or " ")
                out[i] = replace(a, text=a.text + ("" if glue else " ") + l.text, rect=a.rect.union(l.rect), confidence=min(a.confidence, l.confidence))
                break
        else:
            out.append(l)
    return out


def strip_marker(l: Line) -> Line:
    """剥掉行首的图标和列表符号：不需要翻译，盖掉反而丢了原来的样子。"""
    t = l.text
    n = 0
    while n < len(t) and (t[n] in ICONS or t[n].isspace()):
        n += 1
    if n == 0 and t[:1] and t[0] in "-–—>+" and t[1:2] == " ":
        n = 2
    if not 0 < n < len(t) or not t[:n].strip():
        return l
    cut = l.rect.w * n / len(t)
    return replace(l, text=t[n:], rect=Rect(l.rect.x + cut, l.rect.y, l.rect.w - cut, l.rect.h), marked=True)


def _continues(para: Paragraph, nx: Line, edge: float) -> bool:
    """nx 是不是上一行折下来的。竖排菜单（New Game / Continue / Settings）必须保持独立。"""
    pv = para.lines[-1]
    if pv.angle or nx.angle:
        return False
    a, b = pv.rect, nx.rect
    h = max(a.h, b.h)
    gap = (b.y - a.y1) / h
    if min(a.h, b.h) / h < PARAGRAPH_HEIGHT_RATIO or not PARAGRAPH_GAP[0] <= gap <= PARAGRAPH_GAP[1]:
        return False
    right = abs(a.x1 - b.x1) < 0.4 * h
    if not (abs(a.x - b.x) < h or abs(a.mid[0] - b.mid[0]) < h or right):
        return False
    if color_gap2(pv.tint, nx.tint) > 95**2:
        return False
    if len(para.lines) >= 2:  # 段内行距是均匀的，突然变大就是另起一段
        pitch = para.lines[-1].rect.mid[1] - para.lines[-2].rect.mid[1]
        if b.mid[1] - a.mid[1] > 1.3 * pitch:
            return False
    first = nx.text.strip()[:1]
    if not pv.text or not first:
        return False
    last = pv.text[-1]
    if first in "-•·*▶►" or last in ":：":
        return False
    # 纯数字行、换了文字系统的行都是另一项内容
    if T.letters(nx.text) < 2 or (T.language(nx.text) == "zh" and T.language(pv.text) != "zh"):
        return False
    if color_gap2(pv.ground, nx.ground) > 45**2:
        return False
    if nx.marked or T.looks_like_code(pv.text) or T.looks_like_code(nx.text):
        return False
    pw, nw = len(pv.text.split()), len(nx.text.split())
    # 右对齐、紧挨着的两行短标题（CIRCULATORY / SYSTEM）整体是一个词组
    if right and abs(a.x - b.x) > 0.5 * h and len(para.lines) == 1 and min(a.h, b.h) / h > 0.8 and gap < 0.7 and pw <= 2 and nw == 1 and T.letters(nx.text) >= 3:
        return True
    # 折行的定义：下一行的第一个词在上一行放不下。放得下却换了行，说明是两条独立的内容（日志、列表）
    unit = a.w / max(len(pv.text), 1)
    word = unit * (1 if T.is_cjk(first) else len(nx.text.split()[0]) + 1)
    if a.w + word < b.w * 0.98:
        return False
    if abs(a.x - b.x) < h and a.x1 + word < edge - h:
        return False
    if first.islower() or last in ",，、;":
        return True
    long = len(pv.text) >= 8 if T.is_cjk(last) else pw >= 4
    return long and a.w >= b.w * 0.75


def _alignment(p: Paragraph, every: list[Paragraph]) -> str:
    """单行看不出对齐方式，要看上下邻居和谁对得齐。"""
    r, h = p.rect, p.line_height
    rects = [l.rect for l in p.lines]
    if len(rects) == 1:
        for o in every:
            q = o.rect
            if q != r and q.x < r.x1 and q.x1 > r.x and max(q.y - r.y1, r.y - q.y1) < 2.5 * h:
                rects.append(q)
    if len(rects) < 2:
        return "leading"
    off = lambda f: min(abs(f(q) - f(rects[0])) for q in rects[1:])  # noqa: E731
    l, c, t = off(lambda q: q.x), off(lambda q: q.mid[0]), off(lambda q: q.x1)
    best = min(l, c, t)
    if best >= 0.7 * h or l <= best + 0.4 * h:
        return "leading"
    return "trailing" if t <= c else "center"


def _join_titles(out: list[Paragraph]) -> list[Paragraph]:
    """右对齐的一列里，同色同高、紧挨着的单词标题是一个词组折成两行。左对齐的不动：那多半是菜单。"""
    i = 0
    while i < len(out):
        a = out[i]
        ra = a.rect
        for j, b in enumerate(out):
            if j == i or len(a.lines) != 1 or len(b.lines) != 1:
                continue
            rb = b.rect
            h = max(ra.h, rb.h)
            gap = (rb.y - ra.y1) / h
            flush = abs(ra.x1 - rb.x1) < 0.25 * h and abs(ra.x - rb.x) > 0.2 * h
            if not (flush or "trailing" in (a.alignment, b.alignment)):
                continue
            if not -0.3 < gap < 0.75 or min(ra.h, rb.h) / h <= 0.65 or abs(ra.x1 - rb.x1) >= 0.7 * h:
                continue
            if " " in a.text or " " in b.text or T.letters(a.text) < 3 or T.letters(b.text) < 3:
                continue
            if color_gap2(a.lines[0].tint, b.lines[0].tint) > 95**2:
                continue
            a.lines += b.lines
            a.alignment = "trailing"
            out.pop(j)
            i -= j < i
            break
        i += 1
    return out


def _pad(p: Paragraph, every: list[Paragraph]) -> float:
    r = p.rect
    gap = math.inf
    for o in every:
        q = o.rect
        if q != r and q.x < r.x1 and q.x1 > r.x:
            d = max(q.y - r.y1, r.y - q.y1)
            if d > -0.5 * p.line_height:
                gap = min(gap, d)
    return max(0.0, min(0.16 * p.line_height, gap / 2))


def paragraphs(lines: list[Line]) -> list[Paragraph]:
    ls = sorted((strip_marker(l) for l in merge_lines([l for l in lines if l.text.strip()])), key=lambda l: (l.rect.y, l.rect.x))
    # 左边对齐、上下相连的一串行算一列，列里最靠右的位置就是右边界
    column: list[int] = []
    edges: list[float] = []
    for i, l in enumerate(ls):
        for j in range(i - 1, -1, -1):
            p = ls[j].rect
            if abs(p.x - l.rect.x) < l.rect.h and l.rect.y - p.y1 < l.rect.h:
                column.append(column[j])
                edges[column[j]] = max(edges[column[j]], l.rect.x1)
                break
        else:
            column.append(len(edges))
            edges.append(l.rect.x1)
    out: list[Paragraph] = []
    for i, l in enumerate(ls):
        for p in reversed(out):
            if _continues(p, l, edges[column[i]]):
                p.lines.append(l)
                break
        else:
            out.append(Paragraph([l]))
    for p, al in [(p, _alignment(p, out)) for p in out]:
        p.alignment = al
    out = _join_titles(out)
    for p, v in [(p, _pad(p, out)) for p in out]:
        p.pad = v
    return out
