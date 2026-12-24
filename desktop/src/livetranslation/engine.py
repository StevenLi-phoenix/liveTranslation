"""把几件事按各自的节奏串起来：每帧像素配准，QTS 异步纠偏，画面变了才 OCR，新文字才翻译。"""
from __future__ import annotations

import logging
import threading
import time
from collections.abc import Callable
from dataclasses import dataclass, field, replace
from typing import NamedTuple

import numpy as np

from .core import prompt
from .core import text as T
from .core.geometry import Quad, Rect, Similarity, dist
from .core.layout import Paragraph
from .core.tracker import Block, Tracker
from .imaging import Frame, Look, Palette, difference, palette, register_turn
from .reader import Reader
from .spotter import Spotter
from .translator import Cache, Unserved

log = logging.getLogger(__name__)
LOST = 0.3  # 连续这么久跟不上就撤下译文
RETRY = 3.0, 60.0  # 翻译失败后隔多久再试，每次翻倍，最多隔多久


@dataclass
class Options:
    target: str = "zh-Hans"
    app: str = ""
    glossary: dict[str, str] = field(default_factory=dict)


class State:
    """每段文字贴着画面的状态。"""

    def __init__(self) -> None:
        self.print = np.empty(0, np.int16)
        self.spotted = -1.0
        self.revision = -1
        self.palette: Palette | None = None
        self.velocity = (0.0, 0.0)  # 每秒像素
        self.ref: tuple[float, np.ndarray] | None = None  # 配不上时留着最后一次成功的画面，下一帧接着和它配
        self.unsure = False
        self.look: Look | None = None  # 识别那一刻的样子
        self.look_key: object = None
        self.off_since: float | None = None  # 从什么时候起，译文底下对不上原文
        self.sought = -1.0
        self.checked = -1.0
        self.image_key: object = None
        self.image: object = None


@dataclass
class _Chase:
    """把识别那一刻的一段文字追到现在的过程。"""

    paragraph: Paragraph
    time: float = 0.0
    ref: np.ndarray | None = None
    x: float = 0.0
    y: float = 0.0
    vx: float = 0.0
    vy: float = 0.0
    lost: float = 0.0  # 已经多久没配上
    steps: list = field(default_factory=list)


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
            self.trail: list[tuple[float, np.ndarray]] = []  # 识别期间的画面轨迹（只留绿通道）
            self.trailing = False
            self.trail_step = 0.035
            self.read_done = -10.0
            self.retry_at, self.failures, self.failed = 0.0, 0, None

    @staticmethod
    def look(b: Block) -> State:
        if b.info is None:
            b.info = State()
        return b.info

    def _wanted(self, b: Block) -> bool:
        return self._wanted_text(b.text)

    def _wanted_text(self, s: str) -> bool:
        return T.needs_translation(s, self.options.target)

    @staticmethod
    def _area(b: Block, t: float) -> Rect:
        return b.pose(t).quad(Quad.of(b.paragraph.rect)).bounds

    # ---- 读
    def _global(self, f: Frame) -> np.ndarray:
        return f.fingerprint(Rect(0, 0, *f.size), 30, 96)

    def should_read(self, f: Frame) -> bool:
        """画面有变化才值得再读一次。"""
        with self.lock:
            # 慢机器上识别一次要一秒，读完歇一会儿，把 CPU 留给跟踪和游戏
            if f.time - self.last_read_at < 0.25 or f.time - self.read_done < min(1.0, 0.5 * self.stats.ocr_ms / 1000):
                return False
            if self.lost or not self.last_read.size or f.time - self.last_read_at > 3:
                return True
            g = self._global(f)
            return g.size != self.last_read.size or int((np.abs(g - self.last_read) > 24).sum()) >= 3

    def read(self, f: Frame) -> list[Paragraph]:
        with self.lock:
            self.last_read_at, self.last_read, self.lost = f.time, self._global(f), False
            self.trail, self.trailing, self.trail_step = [(f.time, f.green.copy())], True, 0.035
        t = time.perf_counter()
        p = self.reader.read(f)
        self.read_done = f.time + time.perf_counter() - t
        self.stats.ocr += 1
        self.stats.ocr_ms = (time.perf_counter() - t) * 1000
        return p

    @staticmethod
    def _follow(m: _Chase, path: list[tuple[float, np.ndarray]]) -> None:
        """沿画面轨迹一步步配准，把识别那一刻的文字带到现在，可以接着上次继续。
        某一帧配不上就跳过它，拿原来的参考帧去配下一帧。"""
        r = m.paragraph.bounds
        for t, b in path:
            if m.ref is None:
                m.time, m.ref = t, b
                continue
            if t <= m.time:
                continue
            dt = t - m.time
            step = register_turn(m.ref, b, Rect(r.x + m.x, r.y + m.y, r.w, r.h), (m.vx * dt, m.vy * dt), len(m.paragraph.lines) == 1)
            m.lost = t - m.time if step is None else 0.0
            if step:
                (dx, dy), _ = step
                m.steps.append((t, step))
                m.x, m.y, m.vx, m.vy = m.x + dx, m.y + dy, dx / dt, dy / dt
                m.time, m.ref = t, b

    def _catch_up(self, ps: list[Paragraph], f: Frame) -> dict[int, _Chase]:
        """识别要零点几秒，慢机器上要一两秒，这段时间里字可能已经移走。返回每段文字从识别那一刻到现在的位移。"""
        with self.lock:
            path = list(self.trail)
            known = [(self._area(b, f.time), b.text) for b in self.tracker.blocks if b.visible]
        fresh = [p for p in ps if self._wanted_text(p.text) and not any(T.similarity(p.text, s) > 0.9 and r.grow(p.line_height, p.line_height).contains(p.bounds.mid) for r, s in known)]
        moves: dict[int, _Chase] = {}
        if len(path) < 2:
            return moves
        first, last = path[0][1], path[-1][1]
        for p in fresh:
            r = p.bounds.integral()
            ys, xs = slice(max(0, int(r.y)), int(r.y1)), slice(max(0, int(r.x)), int(r.x1))
            a, b = first[ys, xs][::2, ::4], last[ys, xs][::2, ::4]
            if a.size and np.abs(a.astype(np.int16) - b).mean() < 2:
                continue  # 没动过
            moves[id(p)] = _Chase(p)
        # 计算本身也要时间，这期间又有新画面进来：反复追，直到只差最后一两帧
        for _ in range(6):
            for m in moves.values():
                self._follow(m, path)
            with self.lock:
                path = list(self.trail)
            if not moves or sum(t > min(m.time for m in moves.values()) for t, _ in path) <= 1:
                break
        return moves

    def ingest(self, p: list[Paragraph], f: Frame) -> None:
        moves = self._catch_up(p, f)
        with self.lock:
            self._ingest(p, f, moves)

    def _ingest(self, p: list[Paragraph], f: Frame, moves: dict[int, _Chase]) -> None:
        same = {b.id for b in self.tracker.blocks if b.visible and (l := self.look(b)).print.size and difference(f.fingerprint(self._area(b, f.time)), l.print) < 2}
        self.tracker.ingest(p, f.time, f.size, same)
        for b in self.tracker.blocks:
            l = self.look(b)
            if l.revision != b.revision or l.palette is None:
                l.palette, l.revision, l.print = palette(b.paragraph, f), b.revision, np.empty(0, np.int16)
            if l.look_key != (key := (b.epoch, b.revision)):
                l.look, l.look_key = Look(f.green, b.paragraph.rect, b.at(f.time), len(b.paragraph.lines) == 1), key
        tail = list(self.trail)
        if self.previous and self.previous.time > tail[-1][0]:
            tail.append((self.previous.time, self.previous.green))
        for b in self.tracker.blocks:
            if (m := moves.get(id(b.paragraph))) is None or b.last_observed > f.time + 1e-6:
                continue
            self._follow(m, tail)
            for t, (d, turn) in m.steps:
                self.tracker.advance(b, d, t, turn)
            l = self.look(b)
            l.velocity, l.unsure = (m.vx, m.vy), True
            l.ref = (m.time, m.ref) if m.ref is not None and m.lost else None
        if self.previous:
            for b in self.tracker.blocks:
                if b.visible and self._wanted(b):
                    self.look(b).checked = -1.0
                    self._verify(b, self.previous)
        self.trail, self.trailing = [], False

    def calibrate(self, f: Frame) -> None:
        """在识别那一帧上量出每段文字的参考框。放在翻译请求之后，不耽误译文。"""
        if not self.spotter:
            return
        with self.lock:
            items = [(b, q) for b in self.tracker.blocks if b.reference is None and b.visible and self._wanted(b) and (q := b.spot_query(self.spotter.length))]
            todo = [(i, r, [b.epoch for b, _ in i]) for i, r in self._tiles(items, f)]
        for i, region, epochs in todo[:2]:  # 太多就先管最先出现的，剩下的由下一次 OCR 补
            res = self.spotter.spot([q for _, q in i], f, region)
            with self.lock:
                for (b, _), s, e in zip(i, res, epochs):
                    if b.epoch == e:
                        self.tracker.calibrate(b, s, f.time)

    def _verify(self, b: Block, f: Frame) -> None:
        """译文底下必须真有原文：差几个像素就校正，对不上就在附近重新找，找不到就撤下。"""
        l, t, m = self.look(b), f.time, b.transform
        if l.look is None or (l.off_since is None and t - l.checked < 0.08):
            return
        l.checked = t
        v, n = l.look.settle(f.green, m)
        if v >= Look.MATCH:
            l.off_since = None
            q = Quad.of(b.paragraph.rect)
            off = max(dist(x, y) for x, y in zip(m.quad(q), n.quad(q)))
            if v >= 0.7 and off > 1.5 / l.look.scale * m.scale:  # 小于一格的差别是取样误差，不动
                b.transform = n
                b.history[-1] = (b.history[-1][0], n)
            return
        l.off_since = t if l.off_since is None else l.off_since
        l.unsure = self.lost = True
        if not self._seek(b, f) and t - l.off_since > LOST:
            self._drop(b)

    def _seek(self, b: Block, f: Frame) -> bool:
        l = self.look(b)
        if l.look is None or f.time - l.sought < 0.12:
            return False
        l.sought = f.time
        m = l.look.find(f.green, b.transform)
        if m is None:
            return False
        # 之前的轨迹是错的，从这里重新开始
        b.history = [(b.history[0][0], m), (f.time, m)] if b.history[0][0] < f.time else [(f.time, m)]
        b.transform, b.visible, b.spot_misses = m, True, 0
        l.off_since, l.ref, l.velocity = None, None, (0.0, 0.0)
        return True

    def _drop(self, b: Block) -> None:
        """跟丢了：宁可先不贴，也不贴错地方。等 QTS 重新找到，或再识别一次。"""
        l = self.look(b)
        l.ref, l.velocity = None, (0.0, 0.0)
        b.visible, self.lost = False, True

    # ---- 盯
    def flow(self, f: Frame) -> None:
        """每帧都跑：像素没变的文字几乎零开销，变了的用前后帧配准出位移。"""
        with self.lock:
            t0, prior = time.perf_counter(), self.previous
            self.previous = f
            if self.trailing and f.time - self.trail[-1][0] >= self.trail_step:
                self.trail.append((f.time, f.green.copy()))
                if len(self.trail) > min(90, max(24, 120_000_000 // self.trail[0][1].size)):
                    # 太长就整体抽稀，并放慢后面的采样，保证间隔始终均匀
                    self.trail, self.trail_step = self.trail[::2], self.trail_step * 2
            if prior is None or prior.size != f.size:
                return
            for b in self.tracker.blocks:
                if not self._wanted(b):
                    continue
                if not b.visible:
                    self._seek(b, f)
                elif b.last_observed <= prior.time + 1e-6:
                    self._step(b, prior, f)
            self.stats.flow_ms = max(self.stats.flow_ms * 0.95, (time.perf_counter() - t0) * 1000)

    def _step(self, b: Block, prior: Frame, f: Frame) -> None:
        l, area = self.look(b), b.quad.bounds
        if l.ref is None and l.off_since is None and difference(f.fingerprint(area), prior.fingerprint(area)) <= 0.6:
            self.tracker.advance(b, (0, 0), f.time)
            return
        t, ref = l.ref or (prior.time, prior.green)
        dt = max(f.time - t, 1e-3)
        step = register_turn(ref, f.green, area, (l.velocity[0] * dt, l.velocity[1] * dt), len(b.paragraph.lines) == 1)
        if step:
            l.ref, l.velocity = None, (step[0][0] / dt, step[0][1] / dt)
            self.tracker.advance(b, step[0], f.time, step[1])
        else:
            l.ref, l.unsure = (t, ref), True
            self.tracker.advance(b, None, f.time)
            if dt > LOST:
                l.ref = None
        self._verify(b, f)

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
                    l.ref = None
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
    def translate_known(self) -> None:
        """译过的文字马上贴上，不联网，也就不必排在慢请求后面等。"""
        with self.lock:
            opt, hits = self.options, {}
            engine = f"{self.translator.config.model}|{opt.app}"

            def known(s: str) -> bool:
                hits[s] = opt.glossary.get(s) or self.cache.get(prompt.cache_key(s, engine, opt.target, opt.glossary))
                return bool(hits[s])

            jobs = self.tracker.take_pending(opt.target, known)
            self.context = (self.context + [[s, None] for _, _, s in jobs])[-60:]
            for j in jobs:
                self._apply(self.tracker, j, hits[j[2]])
        if jobs:
            self.on_change()

    def translate_pending(self) -> None:
        with self.lock:
            # 请求要一两秒，期间可能换了窗口或目标语言：记下出发时的设置和跟踪器，结果只认它们
            tracker, opt, tr = self.tracker, replace(self.options), self.translator
            jobs = tracker.take_pending(opt.target)
            # 已有译文的带上译文，前后两批的译名才会一致
            ctx = [f"{a} => {b}" if b else str(a) for a, b in self.context[-16:]]
            self.context = (self.context + [[s, None] for _, _, s in jobs])[-60:]
        if not jobs:
            return
        engine = f"{tr.config.model}|{opt.app}"
        rest = []
        for j in jobs:
            hit = opt.glossary.get(j[2]) or self.cache.get(prompt.cache_key(j[2], engine, opt.target, opt.glossary))
            if hit:
                self._apply(tracker, j, hit)
            else:
                rest.append(j)
        self.on_change()
        if not rest or not tr.config.ready:
            return
        if tr.config == self.failed and time.perf_counter() < self.retry_at:  # 换了接口或 Key 就不用等
            self._put_back(tracker, rest)
            return
        try:
            res = tr.translate([j[2] for j in rest], ctx, opt.target, opt.app, opt.glossary)
            self.stats.error, self.failures, self.failed = None, 0, None
        except Exception as e:  # noqa: BLE001 - 网络、额度、格式问题都只影响这一批，画面继续
            self.stats.error = f"{e}" if isinstance(e, RuntimeError) else "连不上翻译服务"
            if not isinstance(e, Unserved):  # 读超时、内容不对：可能已经计费，不自动重发
                log.error("翻译失败：%s，%d 条不再重试", e or type(e).__name__, len(rest))
                return
            wait = min(RETRY[1], RETRY[0] * 2 ** min(self.failures, 10))
            log.error("翻译失败：%s，%d 条 %.0f 秒后再试", e, len(rest), wait)
            self.retry_at, self.failures, self.failed = time.perf_counter() + wait, self.failures + 1, tr.config
            self._put_back(tracker, rest)
            return
        for j, s in zip(rest, res):
            if s:
                self._apply(tracker, j, s)
                self.cache.set(prompt.cache_key(j[2], engine, opt.target, opt.glossary), s)
        self.on_change()

    def _put_back(self, tracker: Tracker, jobs: list[tuple[int, int, str]]) -> None:
        with self.lock:
            if tracker is not self.tracker:
                return
            for i, revision, _ in jobs:
                tracker.retry(i, revision)
            texts = {j[2] for j in jobs}
            self.context = [c for c in self.context if c[1] or c[0] not in texts]  # 重试时会再加进来

    def _apply(self, tracker: Tracker, j: tuple[int, int, str], s: str) -> None:
        with self.lock:
            if tracker is not self.tracker:  # 编号每次从 0 开始，不能套到新窗口的段落上
                log.info("译文回来时已经换了窗口，只进缓存")
                return
            tracker.apply(s, j[0], j[1])
            for c in reversed(self.context):
                if c[0] == j[2]:
                    c[1] = s
                    break

    # ---- 贴
    @staticmethod
    def _off(l: State, t: float) -> bool:
        return l.off_since is not None and t - l.off_since > 0.08

    def is_moving(self, t: float) -> bool:
        with self.lock:
            return any(b.visible and b.translation and b.is_moving(t) for b in self.tracker.blocks)

    def stickers(self, t: float) -> list[Sticker]:
        with self.lock:
            return [Sticker(b, b.translation, l.palette, b.pose(t)) for b in self.tracker.blocks
                    if b.visible and b.translation and (l := self.look(b)).palette and not self._off(l, t) and not T.is_redundant(b.translation, b.text)]
