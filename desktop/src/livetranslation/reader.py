"""OCR：PP-OCRv6（随包自带，离线）。中英日混排认得准，一遍就够。"""
from __future__ import annotations

import math
import os
from dataclasses import replace

import numpy as np

from .core.geometry import Quad, Rect
from .core.layout import Line, Paragraph, paragraphs, strip_marker
from .imaging import Frame, blank, fill, icon_edge, palette


class Reader:
    def __init__(self) -> None:
        from rapidocr import RapidOCR

        # 用 CPU：检测框尺寸每帧不同，显卡要反复重新编译，反而更慢，还和游戏抢显卡
        self.engine = RapidOCR(params={
            "Global.use_cls": False, "Global.log_level": "error", "Global.max_side_len": 2600,
            "EngineConfig.onnxruntime.intra_op_num_threads": max(2, min(6, (os.cpu_count() or 4) // 2)),
        })

    def read(self, f: Frame) -> list[Paragraph]:
        r = self.engine(np.ascontiguousarray(f.image[..., :3]))
        lines: list[Line] = []
        for box, s, score in zip(r.boxes if r.boxes is not None else [], r.txts or (), r.scores or ()):
            q = Quad(*((float(x), float(y)) for x, y in box))
            if score < 0.6 or not s.strip() or q.height < 9:
                continue
            a = math.atan2(q.tr[1] - q.tl[1] + q.br[1] - q.bl[1], q.tr[0] - q.tl[0] + q.br[0] - q.bl[0])
            c = q.center
            # 检测框比字形外扩一圈，收回来，字号和底板才贴合
            h = q.height * 0.8
            w = max(q.width - q.height * 0.2, h)
            lines += self._split(Line(s, Rect(c[0] - w / 2, c[1] - h / 2, w, h), float(score), a), f)
        return paragraphs([self._refine(l, f) for l in lines])

    def _refine(self, l: Line, f: Frame) -> Line:
        """量出字色；把行首图标、手柄按键和行尾数量角标从这一行里剥掉，画面上保留原样。"""
        o = l
        if l.angle == 0:
            plain = strip_marker(l)
            if plain.marked:
                o = self._snap(plain, False, l.rect, f)
            for last in (False, True):
                words = o.text.split()
                if len(words) < 2 or len(words[-1 if last else 0]) > 2:
                    continue
                n, before, r = len(words[-1 if last else 0]), o.rect, o.rect
                unit = r.w / len(o.text)
                cut = unit * (n + 0.5)
                cell = Rect(r.x1 - unit * n if last else r.x, r.y, unit * n, r.h)
                rest = Rect(r.x if last else r.x + cut, r.y, r.w - cut, r.h)
                # 角标和按键是实心底，主色和整行的底色差得很远
                if np.linalg.norm(fill(cell, f) - fill(rest, f)) <= 60:
                    continue
                o = self._snap(replace(o, text=" ".join(words[:-1] if last else words[1:]), rect=rest, marked=o.marked or not last), last, before, f)
        c = palette(Paragraph([o]), f)
        o = replace(o, tint=c.foreground, ground=c.background)
        if o.angle == 0:
            x = icon_edge(o.rect, np.array(c.foreground[::-1]), np.array(c.background[::-1]), f)
            if x is not None:
                o = replace(o, rect=Rect(x, o.rect.y, o.rect.x1 - x, o.rect.h), marked=True)
        return o

    @staticmethod
    def _snap(l: Line, trailing: bool, full: Rect, f: Frame) -> Line:
        """按字数估的切口不准：在图标和文字之间找最宽的一段空白，把边界贴到文字那一侧。"""
        r, h = l.rect, l.rect.h
        x = r.x1 if trailing else r.x
        gap = blank(max(x - 1.3 * h, full.x + 0.3 * h), min(x + 1.3 * h, full.x1 - 0.3 * h), r, fill(r, f), f)
        if gap is None or gap[1] - gap[0] < 0.15 * h:
            return l
        return replace(l, rect=Rect(r.x, r.y, max(h, gap[0] - r.x), h) if trailing else Rect(gap[1], r.y, max(h, r.x1 - gap[1]), h))

    @staticmethod
    def _split(l: Line, f: Frame) -> list[Line]:
        """“标签: 内容” 被认成一行，但冒号两边底色不同（内容在输入框里）：拆开。"""
        i = min((k for k in (l.text.find(":"), l.text.find("：")) if k >= 0), default=-1)
        head, tail = l.text[: i + 1], l.text[i + 1 :].strip()
        if l.angle or len(head) < 3 or not tail:
            return [l]
        r = l.rect
        x = r.x + r.w * (len(head) + 0.5) / len(l.text)
        a, b = replace(l, text=head, rect=Rect(r.x, r.y, max(4, x - r.x - 0.3 * r.h), r.h)), replace(l, text=tail, rect=Rect(x, r.y, r.x1 - x, r.h))
        return [a, b] if np.linalg.norm(fill(a.rect, f) - fill(b.rect, f)) > 25 else [l]
