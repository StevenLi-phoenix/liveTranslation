from __future__ import annotations

import math
from collections.abc import Callable
from typing import Any, NamedTuple

from . import text as T
from .geometry import Point, Quad, Rect, Similarity, dist, iou
from .layout import Paragraph


class Spot(NamedTuple):
    quad: Quad
    score: float


class Block:
    def __init__(self, id: int, paragraph: Paragraph, t: float) -> None:
        self.id = id
        self.paragraph = paragraph  # 坐标系：锚定那一刻的画面
        self.text = paragraph.text
        self.transform = paragraph.pose  # 锚定坐标 → 当前画面
        self.history: list[tuple[float, Similarity]] = [(t, self.transform)]
        self.visible = True
        self.revision = 0  # 文字每变一次 +1，丢弃过期译文用
        self.epoch = 0  # 每次重新锚定 +1，丢弃过期的定位结果用
        self.translation: str | None = None
        self.source = ""  # 送去翻译的那份原文
        self.stable = True
        self.requested = -1
        self.reference: Quad | None = None
        self.ocr_misses = self.spot_misses = 0
        self.locked = False  # 当前位置经 QTS 确认过
        self.corrected = -1.0
        self.zoom = self.spin = 0.0  # 每秒的对数缩放与弧度
        self.info: Any = None

    @property
    def last_observed(self) -> float:
        return self.history[-1][0]

    @property
    def quad(self) -> Quad:
        return self.transform.quad(Quad.of(self.paragraph.rect))

    @property
    def line_height(self) -> float:
        return self.paragraph.line_height * self.transform.scale

    def spot_query(self, max_len: int) -> str | None:
        return T.spot_query(self.paragraph.longest.text, max_len)

    def at(self, t: float) -> Similarity:
        for ht, m in reversed(self.history):
            if ht <= t + 1e-6:
                return m
        return self.history[0][1]

    def pose(self, t: float) -> Similarity:
        """这一帧量过就直接用，否则在两侧观测之间插值；晚于最后一次观测时按最近的平均速度外推。"""
        h = self.history
        lt, last = h[-1]
        c = self.paragraph.rect.mid
        if t < lt:
            if t <= h[0][0]:
                return h[0][1]
            k = next(i for i, (ht, _) in enumerate(h) if ht >= t)
            return h[k][1] if abs(h[k][0] - t) < 1e-6 else _fit(h[k - 1 : k + 1], c, t)
        recent = [x for x in h if lt - x[0] <= 0.2]
        if len(recent) < 3 or lt - recent[0][0] < 0.06 or t - lt >= 0.3 or dist(recent[0][1].pt(c), last.pt(c)) <= 0.15 * self.line_height:
            return last
        return _fit(recent, c, min(t, lt + 0.12))

    def is_moving(self, t: float) -> bool:
        h = [x for x in self.history if t - x[0] <= 0.25]
        c = self.paragraph.rect.mid
        return len(h) >= 2 and dist(h[0][1].pt(c), h[-1][1].pt(c)) > max(0.12 * self.line_height, 2)

    def hold(self, t: float) -> None:
        """像素没变，说明 t 时刻它还在原处。没有这一笔，刚起步时插值会提前移动。"""
        self.move(self.transform, t)

    def move(self, m: Similarity, t: float) -> None:
        self.transform = m
        self.history.append((t, m))
        if len(self.history) > 120:
            del self.history[:60]

    def amend(self, c: Point, weight: Callable[[float], float], dx: float, dy: float, ds: float, da: float) -> None:
        for i, (t, m) in enumerate(self.history):
            w = weight(t)
            if w > 0:
                p = m.pt(c)
                self.history[i] = (t, Similarity.around(m.scale * (1 + ds * w), m.angle + da * w, c, (p[0] + dx * w, p[1] + dy * w)))
        self.transform = self.history[-1][1]


def _fit(h: list[tuple[float, Similarity]], c: Point, t: float) -> Similarity:
    n = len(h)
    mt = sum(x[0] for x in h) / n
    vt = sum((x[0] - mt) ** 2 for x in h)

    def line(f: Callable[[Similarity], float]) -> float:
        v = [f(m) for _, m in h]
        mean = sum(v) / n
        return mean if vt < 1e-9 else mean + sum((x[0] - mt) * (y - mean) for x, y in zip(h, v)) / vt * (t - mt)

    a, b, x, y = line(lambda m: m.a), line(lambda m: m.b), line(lambda m: m.pt(c)[0]), line(lambda m: m.pt(c)[1])
    return Similarity(a, b, x - a * c[0] + b * c[1], y - b * c[0] - a * c[1])


class Tracker:
    """OCR 低频“读”，QTS 高频“盯”。OCR 结果总是迟到，所以按抓帧时刻的位置匹配，再补上这段时间的位移。"""

    ACCEPT = 0.55
    OCR_MISS_LIMIT = SPOT_MISS_LIMIT = 2

    def __init__(self) -> None:
        self.blocks: list[Block] = []
        self._next = 0

    @staticmethod
    def score(p: Paragraph, b: Block, pred: Rect, diagonal: float) -> float:
        r = p.bounds
        d, diag = dist(r.mid, pred.mid), math.hypot(pred.w, pred.h)
        s, i = T.similarity(p.text, b.text), iou(r, pred)
        # 文字几乎一致且位移合理：就是同一段在动，不受重叠约束
        if s >= 0.9 and d < 0.3 * diagonal and 0.6 < r.h / max(pred.h, 1) < 1.7:
            return 0.6 + 0.4 * (1 - d / diagonal)
        if len(b.text) >= 3 and p.text.startswith(b.text[: max(3, len(b.text) * 3 // 4)]) and dist((r.x, r.y), (pred.x, pred.y)) < p.line_height:
            return 0.9
        if d > 0.25 * max(diag, 1) or (i == 0 and s < 0.6):
            return 0.0
        center = 1 - min(1, d / max(0.5 * (math.hypot(r.w, r.h) + diag), 1))
        size = 1 - min(1, abs(math.log(max(r.w, 1) / max(pred.w, 1))) + abs(math.log(max(r.h, 1) / max(pred.h, 1))))
        return 0.35 * i + 0.20 * center + 0.10 * size + 0.25 * s + 0.05

    def ingest(self, incoming: list[Paragraph], t0: float, frame: tuple[float, float], unchanged: frozenset[int] | set[int] = frozenset()) -> None:
        # 画面没变时，已有的完整段落不会被它自己的碎片顶掉
        kept = [(b.at(t0).quad(Quad.of(b.paragraph.rect)).bounds, T.normalize(b.text)) for b in self.blocks if b.id in unchanged]

        def fragment(p: Paragraph) -> bool:
            n, m = T.normalize(p.text), p.line_height / 2
            return any(len(k) > len(n) and r.grow(m, m).contains(p.bounds.mid) and n in k for r, k in kept)

        ps = [p for p in incoming if not fragment(p)]
        diagonal = math.hypot(*frame)
        pred = [b.at(t0).quad(Quad.of(b.paragraph.rect)).bounds for b in self.blocks]
        pairs = [(s, i, j) for i, p in enumerate(ps) for j, b in enumerate(self.blocks) if (s := self.score(p, b, pred[j], diagonal)) >= self.ACCEPT]
        used_p: set[int] = set()
        used_b: set[int] = set()
        for _, i, j in sorted(pairs, key=lambda x: -x[0]):
            if i not in used_p and j not in used_b:
                used_p.add(i)
                used_b.add(j)
                self._confirm(self.blocks[j], ps[i], pred[j], t0, frame)
        fresh = [p.bounds for p in ps]
        keep = []
        for j, b in enumerate(self.blocks):
            if j not in used_b:
                b.ocr_misses += b.id not in unchanged  # 像素没变就还在原处，这一次没认出来不算消失
                b.stable = True
                # 旧段落没再出现，而原地已经是新认出的文字：立刻让位，否则两份译文叠在一起
                r = pred[j]
                covered = sum(i.w * i.h for f in fresh if (i := f.inter(r)))
                if covered > 0.4 * max(r.w * r.h, 1) or b.ocr_misses >= self.OCR_MISS_LIMIT or (not b.visible and b.ocr_misses > 0):
                    continue
            keep.append(b)
        self.blocks = keep
        for i, p in enumerate(ps):
            if i not in used_p:
                self.blocks.append(Block(self._next, p, t0))
                self._next += 1

    def _confirm(self, b: Block, p: Paragraph, pred: Rect, t0: float, frame: tuple[float, float]) -> None:
        b.ocr_misses = b.spot_misses = 0
        b.visible = True
        sim, n0, n1 = T.similarity(b.text, p.text), T.normalize(b.text), T.normalize(p.text)
        # 0.85 以内视为 OCR 抖动，保留旧文字；但逐字打出的对白必须跟进
        grew = len(n1) > len(n0) + 1 or (len(n1) > len(n0) and n1.startswith(n0))
        # 金币、倒计时：长句里只变几位数字也在 0.85 以内。直接把新数字填进译文，不为它再请求一次
        ticked = None if b.translation is None else T.renumber(b.text, b.translation, p.text)
        changed = not ticked and (sim < 0.85 or grew)
        r, h = p.bounds, p.line_height
        # QTS 盯得住就以它为准：OCR 框会抖、被屏幕边缘切掉一截时还会变窄，跟着重排会让译文跳动
        clipped = r.x < h or r.y < h or r.x1 > frame[0] - h or r.y1 > frame[1] - h
        d = dist(r.mid, pred.mid)
        agrees = d < 0.6 * h and len(b.paragraph.lines) == len(p.lines)
        still = (b.locked and (agrees or clipped)) or (d < 0.2 * h and abs(r.h - pred.h) < 0.2 * h and abs(r.w - pred.w) < max(0.5 * h, 0.05 * pred.w))
        if changed or ticked or not still:
            start, back = p.pose, b.at(t0).inverse
            b.history = [(t0, start)] + [(t, start.then(back.then(m))) for t, m in b.history if t > t0]
            b.transform = b.history[-1][1]
            b.paragraph = p
            b.zoom = b.spin = 0.0
            b.reference, b.locked = None, False
            b.epoch += 1
        if changed:
            b.text = p.text
            b.revision += 1
            b.stable = not (grew and sim > 0.3)
            # 逐字打出时先露出原文，停稳再贴；只差一两个字母的补全保留旧译文，免得闪
            if (len(n1) > len(n0) + 2) if grew else sim < 0.5:
                b.translation = None
        else:
            b.stable = True
            if ticked:
                b.text, b.translation = p.text, ticked

    def calibrate(self, b: Block, spots: list[Spot], t0: float) -> None:
        """在 OCR 那一帧上量出参考框：之后每帧都和它比，识别延迟不会变成位置偏差。"""
        m = b.at(t0)
        tl = m.quad(Quad.of(b.paragraph.longest.rect)).tl
        if b.reference is not None or not spots:
            return
        s = min(spots, key=lambda s: dist(s.quad.tl, tl))
        if dist(s.quad.tl, tl) < 1.5 * b.line_height:
            b.reference = m.inverse.quad(s.quad)
            b.locked, b.corrected = True, t0

    def advance(self, b: Block, delta: Point | None, t: float, turn: tuple[float, float] | None = None) -> None:
        """逐帧跟踪：delta 是像素配准量出的位移，None 表示没配上（先停在原处，等 QTS 纠正）。
        turn 是量出的（缩放比，转角）；没量就按 QTS 估出的速率接着转。"""
        if delta is None or (math.hypot(*delta) < 0.25 and turn in (None, (1.0, 0.0)) and not b.is_moving(t)):
            b.hold(t)
            return
        m, c = b.transform, b.paragraph.rect.mid
        p, dt = m.pt(c), min(max(t - b.last_observed, 0), 0.1)
        zoom, spin = turn or (math.exp(b.zoom * dt), b.spin * dt)
        b.move(Similarity.around(m.scale * zoom, m.angle + spin, c, (p[0] + delta[0], p[1] + delta[1])), t)

    def observe(self, b: Block, spots: list[Spot], t: float) -> bool:
        """QTS 在 t 时刻看到（或没看到）这段文字。结果总是晚到，所以回头修正 t 前后的轨迹。返回是否真的看到了。"""
        if b.last_observed < t:
            b.hold(t)
        base, h = b.at(t), b.line_height
        expected = base.quad(b.reference if b.reference else Quad.of(b.paragraph.longest.rect))
        # 有参考时比中心；没有参考时查询可能只覆盖行首，比左上角
        off = (lambda q: dist(q.center, expected.center)) if b.reference else (lambda q: dist(q.tl, expected.tl))
        best = min(spots, key=lambda s: off(s.quad), default=None)
        if best is None or off(best.quad) >= max(8 * h, 160):
            b.spot_misses += 1
            b.locked = False
            if b.spot_misses >= self.SPOT_MISS_LIMIT:
                b.visible = False
            return False
        b.spot_misses, b.visible = 0, True
        if b.reference is None:
            b.reference = base.inverse.quad(best.quad)
            b.locked, b.corrected = True, t
            return True
        # 宽和高变得不成比例：字被挡住一截，只框到了剩下的部分。字确实在，但这个框不能用来纠偏
        r, s = b.reference, best.quad
        if not 0.85 < (s.width / max(r.width, 1)) / max(s.height / max(r.height, 1), 1e-3) < 1.18:
            return b.locked
        m = Similarity.fit(b.reference, best.quad)
        if not 0.4 < m.scale < 2.5:
            return False
        q, e = best.quad.center, expected.center
        gap, ds, da = dist(q, e), m.scale / base.scale - 1, m.angle - base.angle
        was, since = b.locked, b.corrected
        b.locked, b.corrected = True, t
        if was and gap < 0.08 * h and abs(ds) < 0.03 and abs(da) < 0.015 and not b.is_moving(t):
            b.zoom = b.spin = 0.0
            return True
        # 配准逐帧极稳但会慢慢漂，QTS 不漂但每次有约半像素噪声：小偏差慢慢靠拢，大偏差直接对准
        limit = max(0.15 * h, 3)
        g = min(1, max(0.12, (gap / limit) ** 2)) if was else 1.0
        k = min(1, max(0.1, abs(ds) / 0.05, abs(da) / 0.03)) if was else 1.0
        dt = t - since
        if was and 0.01 < dt < 0.3:  # 正在缩放、旋转时记下速率，两次 QTS 之间由 advance 接着转
            b.zoom = 0.7 * b.zoom + math.log(1 + ds * k) / dt * 0.5
            b.spin = 0.7 * b.spin + da * k / dt * 0.5
        else:
            b.zoom = b.spin = 0.0
        # 上次纠正之后的帧按比例分摊，还没上屏的轨迹因此是连续的
        weight = lambda at: 1.0 if at >= t else (max(0.0, (at - since) / max(dt, 1e-6)) if was else 0.0)  # noqa: E731
        b.amend(b.reference.center, weight, (q[0] - e[0]) * g, (q[1] - e[1]) * g, ds * k, da * k)
        return True

    def take_pending(self, target: str, only: Callable[[str], bool] = lambda _: True) -> list[tuple[int, int, str]]:
        """需要翻译的段；逐字打出的对白等停稳再送，不为半句话花钱。only 挑出其中一部分，其余继续等。"""
        out = []
        for b in self.blocks:
            if b.requested != b.revision and b.stable and T.needs_translation(b.text, target) and only(b.text):
                b.requested, b.source = b.revision, b.text
                out.append((b.id, b.revision, b.text))
        return out

    def retry(self, id: int, revision: int) -> None:
        """这一段没译成，放回待译。"""
        for b in self.blocks:
            if b.id == id and b.requested == revision:
                b.requested = -1

    def apply(self, s: str, id: int, revision: int) -> None:
        for b in self.blocks:
            if b.id == id and b.revision == revision:
                b.translation = T.renumber(b.source, s, b.text) or s  # 请求途中数字可能又变了
