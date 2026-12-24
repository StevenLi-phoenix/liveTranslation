"""OCR：PP-OCRv6（随包自带，离线）。中英日混排认得准，一遍就够。"""
from __future__ import annotations

import math
import os
from collections import deque
from dataclasses import replace

import cv2
import numpy as np

from .core.geometry import Quad, Rect, iou
from .core.layout import Line, Paragraph, paragraphs, strip_marker
from .imaging import Frame, blank, fill, icon_edge, palette


class _Seen:
    """认过的行。屏幕上同一位置的像素没变，就直接用上次的文字：认字占 OCR 耗时的大头，而多数行一直没变。

    比的是固定位置而不是检测框里的图：检测框每次会抖一两个像素，带来的差异比“120 变成 128”还大。"""

    def __init__(self, limit: int = 160) -> None:
        self.items: deque[tuple[Rect, np.ndarray, np.ndarray, str, float]] = deque(maxlen=limit)

    @staticmethod
    def _cut(image: np.ndarray, box: np.ndarray) -> tuple[Rect, np.ndarray]:
        h, w = image.shape[:2]
        x0, y0 = (max(0, int(v)) for v in box.min(0))
        x1, y1 = min(w, int(box[:, 0].max()) + 1), min(h, int(box[:, 1].max()) + 1)
        return Rect(x0, y0, x1 - x0, y1 - y0), image[y0:y1, x0:x1, 1]

    def find(self, image: np.ndarray, box: np.ndarray) -> tuple[np.ndarray, str, float] | None:
        r, _ = self._cut(image, box)
        for q, patch, old, text, score in self.items:
            if iou(r, q) < 0.7:
                continue
            now = image[int(q.y) : int(q.y1), int(q.x) : int(q.x1), 1]
            if now.shape != patch.shape:
                continue
            lo, hi = np.percentile(patch, (2, 98))
            d = np.abs(now.astype(np.int16) - patch).mean(0)
            n = max(2, patch.shape[0] // 4)  # 逐个字宽比，数字变了一位也要重认
            if np.convolve(d, np.ones(n) / n, "same").max() < max(1.5, 0.04 * (hi - lo)):
                return old, text, score
        return None

    def add(self, image: np.ndarray, box: np.ndarray, text: str, score: float) -> None:
        r, patch = self._cut(image, box)
        self.items = deque((i for i in self.items if iou(r, i[0]) <= 0.5), self.items.maxlen)
        self.items.appendleft((r, patch.copy(), box, text, score))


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

    def warm(self) -> None:
        """模型第一次运行才真正装载，慢机器上要几秒。启动时先跑一次，别让用户等。"""
        im = np.full((720, 1280, 3), 24, np.uint8)
        cv2.putText(im, "Press any key to start", (300, 360), cv2.FONT_HERSHEY_SIMPLEX, 1.6, (240, 240, 240), 3, cv2.LINE_AA)
        self.scan(im)
        self.seen = _Seen()

    def scan(self, image: np.ndarray) -> list[tuple[np.ndarray, str, float]]:
        """检测整幅画面，只认没见过的行。"""
        from rapidocr.ch_ppocr_rec.typings import TextRecInput

        boxes = self.engine(image, use_det=True, use_cls=False, use_rec=False).boxes
        boxes = [np.asarray(b, np.float32) for b in boxes] if boxes is not None else []
        found = [self.seen.find(image, b) for b in boxes]
        crops = {i: _crop(image, b) for i, b in enumerate(boxes) if found[i] is None}
        todo = [i for i, c in crops.items() if c.shape[0] < 1.5 * c.shape[1]]  # 竖着的长条不是横排文字
        if todo:
            r = self.engine._load_rec_model()(TextRecInput(img=[crops[i] for i in todo]))
            for i, s, v in zip(todo, r.txts or (), r.scores or ()):
                found[i] = (boxes[i], s, float(v))
                self.seen.add(image, *found[i])
        self.recognized = len(todo)
        return [x for x in found if x]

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
