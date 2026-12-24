"""OCR：PP-OCRv6（随包自带，离线）。中英日混排认得准，一遍就够。"""
from __future__ import annotations

import math
import os
from collections import deque
from dataclasses import replace

import cv2
import numpy as np

from .core.geometry import Quad, Rect
from .core.layout import Line, Paragraph, paragraphs, strip_marker
from .imaging import Frame, blank, fill, icon_edge, palette


class _Seen:
    """认过的行。图像没变就直接用上次的文字：认字占 OCR 耗时的大头，而屏幕上多数行一直没变。

    只放行静止的行：移动文字的检测框每次差一两个像素，带来的差异比“120 变成 128”还大，分不开。"""

    H = 24

    def __init__(self, limit: int = 160) -> None:
        self.items: deque[tuple[np.ndarray, str, float]] = deque(maxlen=limit)

    def sign(self, crop: np.ndarray) -> np.ndarray:
        w = max(8, round(crop.shape[1] / crop.shape[0] * self.H))
        g = cv2.resize(crop[..., 1], (w, self.H), interpolation=cv2.INTER_AREA).astype(np.float32)
        lo, hi = np.percentile(g, (2, 98))
        return ((g - lo) / max(hi - lo, 12.0)).astype(np.float32)

    def find(self, s: np.ndarray) -> tuple[str, float] | None:
        for i, (k, text, score) in enumerate(self.items):
            if abs(k.shape[1] - s.shape[1]) > max(2, 0.02 * s.shape[1]):
                continue
            k2 = k if k.shape == s.shape else cv2.resize(k, (s.shape[1], self.H))
            padded = cv2.copyMakeBorder(s, 2, 2, 2, 2, cv2.BORDER_REPLICATE)
            m = cv2.matchTemplate(padded, k2, cv2.TM_CCOEFF_NORMED)
            _, v, _, (x, y) = cv2.minMaxLoc(m)
            if v < 0.99:
                continue
            # 整行很像还不够：逐个字宽比，数字变了一位也要重认
            d = np.abs(padded[y : y + self.H, x : x + s.shape[1]] - k2).mean(0)
            n = self.H // 4
            if np.convolve(d, np.ones(n) / n, "same").max() < 0.04:
                if i:  # 常用的放前面
                    del self.items[i]
                    self.items.appendleft((k, text, score))
                return text, score
        return None

    def add(self, s: np.ndarray, text: str, score: float) -> None:
        self.items.appendleft((s, text, score))


def _crop(image: np.ndarray, box: np.ndarray) -> np.ndarray:
    w = max(8, round(max(np.linalg.norm(box[0] - box[1]), np.linalg.norm(box[2] - box[3]))))
    h = max(8, round(max(np.linalg.norm(box[0] - box[3]), np.linalg.norm(box[1] - box[2]))))
    m = cv2.getPerspectiveTransform(box.astype(np.float32), np.array([[0, 0], [w, 0], [w, h], [0, h]], np.float32))
    return cv2.warpPerspective(image, m, (w, h), flags=cv2.INTER_LINEAR, borderMode=cv2.BORDER_REPLICATE)


class Reader:
    def __init__(self) -> None:
        from rapidocr import RapidOCR

        self.seen = _Seen()
        self.recognized = 0

        # 用 CPU：检测框尺寸每帧不同，显卡要反复重新编译，反而更慢，还和游戏抢显卡
        self.engine = RapidOCR(params={
            "Global.use_cls": False, "Global.log_level": "error", "Global.max_side_len": 2600,
            "EngineConfig.onnxruntime.intra_op_num_threads": max(2, min(6, (os.cpu_count() or 4) // 2)),
        })

    def scan(self, image: np.ndarray) -> list[tuple[np.ndarray, str, float]]:
        """检测整幅画面，只认没见过的行。"""
        from rapidocr.ch_ppocr_rec.typings import TextRecInput

        boxes = self.engine(image, use_det=True, use_cls=False, use_rec=False).boxes
        boxes = [np.asarray(b, np.float32) for b in boxes] if boxes is not None else []
        crops = [_crop(image, b) for b in boxes]
        # 竖着的长条不是横排文字
        keep = [i for i, c in enumerate(crops) if c.shape[0] < 1.5 * c.shape[1]]
        signs = {i: self.seen.sign(crops[i]) for i in keep}
        found = {i: self.seen.find(signs[i]) for i in keep}
        todo = [i for i in keep if found[i] is None]
        if todo:
            r = self.engine._load_rec_model()(TextRecInput(img=[crops[i] for i in todo]))
            for i, s, v in zip(todo, r.txts or (), r.scores or ()):
                found[i] = (s, float(v))
                self.seen.add(signs[i], s, float(v))
        self.recognized = len(todo)
        return [(boxes[i], *f) for i in keep if (f := found[i])]

    def read(self, f: Frame) -> list[Paragraph]:
        lines: list[Line] = []
        for box, s, score in self.scan(np.ascontiguousarray(f.image[..., :3])):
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
