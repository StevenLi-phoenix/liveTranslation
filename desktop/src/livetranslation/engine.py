"""把几件事按各自的节奏串起来：每帧像素配准，QTS 异步纠偏，画面变了才 OCR，新文字才翻译。"""
from __future__ import annotations

import logging
import threading
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import NamedTuple

import numpy as np

from .core import prompt
from .core import text as T
from .core.geometry import Quad, Rect, Similarity
from .core.layout import Paragraph
from .core.tracker import Block, Tracker
from .imaging import Frame, Palette, difference, palette, register
from .reader import Reader
from .spotter import Spotter
from .translator import Cache

log = logging.getLogger(__name__)


@dataclass
class Options:
    target: str = "zh-Hans"
    app: str = ""
    glossary: dict[str, str] = field(default_factory=dict)


class Look:
    """每段文字贴着画面的状态。"""

    def __init__(self) -> None:
        self.print = np.empty(0, np.int16)
        self.spotted = -1.0
        self.revision = -1
        self.palette: Palette | None = None
        self.velocity = (0.0, 0.0)
        self.unsure = False
        self.image_key: object = None
        self.image: object = None


class Sticker(NamedTuple):
    block: Block
    text: str
    palette: Palette
    transform: Similarity


@dataclass
class Stats:
    flow_ms: float = 0.0
    ocr_ms: float = 0.0
    spot_ms: float = 0.0
    ocr: int = 0
    spot: int = 0
    error: str | None = None


class Engine:
    def __init__(self, reader: Reader, spotter: Spotter | None, translator, cache: Cache) -> None:
        self.reader, self.spotter, self.translator, self.cache = reader, spotter, translator, cache
        self.options = Options()
        self.stats = Stats()
        self.on_change: Callable[[], None] = lambda: None
        self.lock = threading.RLock()
        self.reset()

    def reset(self) -> None:
        with self.lock:
            self.tracker = Tracker()
            self.context: list[list[str | None]] = []
            self.last_read = np.empty(0, np.int16)
            self.last_read_at = -10.0
            self.lost = False
            self.previous: Frame | None = None

    @staticmethod
    def look(b: Block) -> Look:
        if b.info is None:
            b.info = Look()
        return b.info

    def _wanted(self, b: Block) -> bool:
        return T.needs_translation(b.text, self.options.target)

    @staticmethod
    def _area(b: Block, t: float) -> Rect:
        return b.pose(t).quad(Quad.of(b.paragraph.rect)).bounds

    # ---- 读
    def _global(self, f: Frame) -> np.ndarray:
        return f.fingerprint(Rect(0, 0, *f.size), 30, 96)

    def should_read(self, f: Frame) -> bool:
        """画面有变化才值得再读一次。"""
        with self.lock:
            if f.time - self.last_read_at < 0.25:
                return False
            if self.lost or not self.last_read.size or f.time - self.last_read_at > 3:
                return True
            g = self._global(f)
            return g.size != self.last_read.size or int((np.abs(g - self.last_read) > 24).sum()) >= 3

    def read(self, f: Frame) -> list[Paragraph]:
        with self.lock:
            self.last_read_at, self.last_read, self.lost = f.time, self._global(f), False
        t = time.perf_counter()
        p = self.reader.read(f)
        self.stats.ocr += 1
        self.stats.ocr_ms = (time.perf_counter() - t) * 1000
        return p

    def ingest(self, p: list[Paragraph], f: Frame) -> None:
        with self.lock:
            same = {b.id for b in self.tracker.blocks if b.visible and (l := self.look(b)).print.size and difference(f.fingerprint(self._area(b, f.time)), l.print) < 2}
            self.tracker.ingest(p, f.time, f.size, same)
            for b in self.tracker.blocks:
                l = self.look(b)
                if l.revision != b.revision or l.palette is None:
                    l.palette, l.revision, l.print = palette(b.paragraph, f), b.revision, np.empty(0, np.int16)
            if not self.spotter:
                return
            items = [(b, q) for b in self.tracker.blocks if b.reference is None and b.visible and self._wanted(b) and (q := b.spot_query(self.spotter.length))]
            todo = [(i, r, [b.epoch for b, _ in i]) for i, r in self._tiles(items, f)]
        for i, region, epochs in todo[:4]:  # 太多就先管最先出现的，剩下的由下一次 OCR 补
            res = self.spotter.spot([q for _, q in i], f, region)
            with self.lock:
                for (b, _), s, e in zip(i, res, epochs):
                    if b.epoch == e:
                        self.tracker.calibrate(b, s, f.time)

    # ---- 盯
    def flow(self, f: Frame) -> None:
        """每帧都跑：像素没变的文字几乎零开销，变了的用前后帧配准出位移。"""
        with self.lock:
            t0, prior = time.perf_counter(), self.previous
            self.previous = f
            if prior is None or prior.size != f.size:
                return
            for b in self.tracker.blocks:
                if not b.visible or b.last_observed > prior.time + 1e-6 or not self._wanted(b):
                    continue
                l, area = self.look(b), b.quad.bounds
                if difference(f.fingerprint(area), prior.fingerprint(area)) <= 0.6:
                    self.tracker.advance(b, (0, 0), f.time)
                    continue
                d = register(prior, f, area, l.velocity)
                l.velocity = d or (0.0, 0.0)
                l.unsure |= d is None
                self.tracker.advance(b, d, f.time)
            self.stats.flow_ms = max(self.stats.flow_ms * 0.95, (time.perf_counter() - t0) * 1000)

    def spot(self, f: Frame) -> bool:
        """图块流：每次只看最急需的一小块画面，算完立即纠偏。返回这一帧里是否还有没看完的。"""
        if not self.spotter:
            return False
        with self.lock:
            due = []
            for b in self.tracker.blocks:
                if not self._wanted(b):
                    continue
                l, moving = self.look(b), b.is_moving(f.time)
                age, hot = f.time - l.spotted, moving or l.unsure
                if age < (0.03 if hot else 0.12):
                    continue
                p = f.fingerprint(b.quad.bounds)
                if l.print.size and not l.unsure and b.visible and difference(p, l.print) <= 3:
                    continue
                if q := b.spot_query(self.spotter.length):
                    due.append((min(age, 5) * (4 if hot else 1), b, q))
                elif l.print.size and difference(p, l.print) > 25:
                    b.visible, self.lost = False, True
                elif not l.print.size:
                    l.print = p
            due.sort(key=lambda x: -x[0])
            tiles = self._tiles([(b, q) for _, b, q in due], f)
            if not tiles:
                return False
            items, region = tiles[0]
            epochs = [b.epoch for b, _ in items]
        res = self.spotter.spot([q for _, q in items], f, region)
        with self.lock:
            for (b, _), s, e in zip(items, res, epochs):
                if b.epoch != e:
                    continue
                l, seen = self.look(b), self.tracker.observe(b, s, f.time)
                self.lost |= not seen
                # 没看到就保持“存疑”，马上再查；旧画面的指纹也不能更新，否则翻页后的旧译文会一直留着
                l.spotted, l.unsure = f.time, not seen and b.visible
                if seen:
                    l.print = f.fingerprint(self._area(b, f.time))
            self.stats.spot += 1
            self.stats.spot_ms = self.spotter.last_ms
        return len(items) < len(due)

    def _tiles(self, items: list[tuple[Block, str]], f: Frame) -> list[tuple[list[tuple[Block, str]], Rect]]:
        """按顺序把文字装进图块：字缩到约 22 px 高时一块装得下的归一块，字号差太多的分开。"""
        assert self.spotter
        full = Rect(0, 0, *f.size)
        out: list[list] = []
        for b, q in items:
            h = b.line_height
            m = max((1.5 if b.visible and not self.look(b).unsure else 4) * h, 36)
            r = b.quad.bounds.grow(m, m).inter(full)
            if r is None or r.w <= 8 or r.h <= 8:
                continue
            for t in out:
                u, s = t[1].union(r), min(1, 22 / min(h, t[2]))
                if len(t[0]) < self.spotter.k and max(h, t[2]) < 2 * min(h, t[2]) and u.w * s <= self.spotter.w and u.h * s <= self.spotter.h:
                    t[0].append((b, q))
                    t[1], t[2] = u, min(t[2], h)
                    break
            else:
                out.append([[(b, q)], r, h])
        return [(i, r.integral().inter(full)) for i, r, _ in out]

    # ---- 译
    def translate_pending(self) -> None:
        with self.lock:
            jobs, opt, tr = self.tracker.take_pending(self.options.target), self.options, self.translator
            # 已有译文的带上译文，前后两批的译名才会一致
            ctx = [f"{a} => {b}" if b else str(a) for a, b in self.context[-16:]]
            self.context = (self.context + [[s, None] for _, _, s in jobs])[-60:]
        if not jobs:
            return
        engine = f"{tr.config.model}|{opt.app}"
        rest = []
        for j in jobs:
            hit = opt.glossary.get(j[2]) or self.cache.get(prompt.cache_key(j[2], engine, opt.target))
            if hit:
                self._apply(j, hit)
            else:
                rest.append(j)
        self.on_change()
        if not rest or not tr.config.ready:
            return
        try:
            res = tr.translate([j[2] for j in rest], ctx, opt.target, opt.app, opt.glossary)
            self.stats.error = None
        except Exception as e:  # noqa: BLE001 - 网络、额度、格式问题都只影响这一批，画面继续
            log.error("翻译失败：%s", e)
            self.stats.error = f"{e}" if isinstance(e, RuntimeError) else "连不上翻译服务"
            return
        for j, s in zip(rest, res):
            if s:
                self._apply(j, s)
                self.cache.set(prompt.cache_key(j[2], engine, opt.target), s)
        self.on_change()

    def _apply(self, j: tuple[int, int, str], s: str) -> None:
        with self.lock:
            self.tracker.apply(s, j[0], j[1])
            for c in reversed(self.context):
                if c[0] == j[2]:
                    c[1] = s
                    break

    # ---- 贴
    def is_moving(self, t: float) -> bool:
        with self.lock:
            return any(b.visible and b.translation and b.is_moving(t) for b in self.tracker.blocks)

    def stickers(self, t: float) -> list[Sticker]:
        with self.lock:
            return [Sticker(b, b.translation, l.palette, b.pose(t)) for b in self.tracker.blocks
                    if b.visible and b.translation and (l := self.look(b)).palette and not T.is_redundant(b.translation, b.text)]
