"""一次实时翻译：锁定开启时的那个窗口。切到别的程序不会跟过去，免得把无关窗口的内容发出去。

两种显示方式自动切换：
- 文字静止：译文直接叠在真实窗口上，画面零延迟。
- 文字在动：浮层显示 DELAY 秒前抓到的那一帧，译文按这一帧的跟踪结果画在上面一起上屏，不会相对抖动。
"""
from __future__ import annotations

import logging
import threading
import time
from collections import deque
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor

import numpy as np
from PySide6.QtCore import QObject, Qt, QTimer, Signal

from .engine import Engine
from .imaging import Frame
from .overlay import Overlay
from .platforms import Target

log = logging.getLogger(__name__)
DELAY, LINGER = 0.06, 0.6
REQUESTS = 3  # 最多同时几个翻译请求。都占着时新文字先等着，空出来后一次送出还在屏幕上的那些
now = time.perf_counter


class _Run:
    """抓一个窗口期间的全部后台工作。换窗口就整个丢掉重来，迟到的结果不会串到新窗口。"""

    def __init__(self, engine: Engine, pool: ThreadPoolExecutor, requests: ThreadPoolExecutor) -> None:
        self.engine, self.pool, self.requests = engine, pool, requests
        self.alive, self.reading = True, False
        self.queue: deque[Frame] = deque(maxlen=9)
        self.captured = 0
        self._new, self._spot = threading.Event(), threading.Event()
        self._latest: Frame | None = None
        self._to_spot: Frame | None = None
        for f in (self._track, self._watch):
            threading.Thread(target=self._guard, args=(f,), daemon=True, name=f.__name__).start()

    def on_image(self, image: np.ndarray) -> None:
        self.captured += 1
        self._latest = Frame(image, now())
        self._new.set()

    def stop(self) -> None:
        self.alive = False
        self._new.set()
        self._spot.set()

    def _guard(self, f: Callable[[], None]) -> None:
        try:
            f()
        except Exception:
            log.exception("%s 中断", f.__name__)

    def _track(self) -> None:
        last: Frame | None = None
        while self.alive:
            fresh = self._new.wait(0.1)
            self._new.clear()
            f = self._latest
            if f is None or not self.alive:
                continue
            if not fresh:
                f = Frame(f.image, now())  # 画面没变时系统不送帧，沿用最后一帧继续走完识别和核对
            if last is not None and last.size != f.size:
                self.engine.reset()
                self.queue.clear()
            last = f
            self.engine.flow(f)
            if fresh:
                self.queue.append(f)
            self._to_spot = f
            self._spot.set()
            if not self.reading and self.engine.should_read(f):
                self.reading = True
                self.pool.submit(self._guard, lambda f=f: self._read(f))

    def _watch(self) -> None:
        while self.alive:
            self._spot.wait()
            self._spot.clear()
            f = self._to_spot
            while f and self.alive and self.engine.spot(f) and not self._spot.is_set():
                pass

    def _read(self, f: Frame) -> None:
        try:
            p = self.engine.read(f)
            if self.alive:
                self.engine.ingest(p, f)
                self.engine.translate_known()
                self.requests.submit(self._guard, self.engine.translate_pending)
        finally:
            self.reading = False
        if self.alive:
            self.engine.calibrate(f)


class Session(QObject):
    problem = Signal(str)
    _stopped = Signal(object)

    def __init__(self, engine: Engine, platform) -> None:
        super().__init__()
        self.engine, self.platform = engine, platform
        self.overlay: Overlay | None = None
        self.target: Target | None = None
        self.run: _Run | None = None
        self.capture = None
        self.pid: int | None = None
        self.app_name = ""
        self.sync = True
        self.pool = ThreadPoolExecutor(4, "work")
        self.requests = ThreadPoolExecutor(REQUESTS, "translate")  # 和识别分开：慢的模型一次要十几秒，占满线程识别就停了
        self.painted = 0
        self._ticks, self._sync_until = 0, 0.0
        self._shown: Frame | None = None
        self._stopped.connect(self._on_stopped, Qt.ConnectionType.QueuedConnection)
        self.timer = QTimer(self, interval=16, timerType=Qt.TimerType.PreciseTimer)
        self.timer.timeout.connect(self._tick)

    @property
    def running(self) -> bool:
        return self.timer.isActive()

    def start(self, t: Target) -> None:
        self.overlay = self.overlay or Overlay(self.platform)
        self.pid = t.pid
        self._ticks = 0
        self._attach(t)
        self.timer.start()

    def stop(self) -> None:
        self.timer.stop()
        self._detach()
        self.engine.reset()

    def peek(self, on: bool) -> None:
        if self.overlay:
            self.overlay.peeking = on
            self.overlay.follow(self.target if self.running else None)

    def _detach(self) -> None:
        if self.run:
            self.run.stop()
        if self.capture:
            self.capture.stop()
        self.run = self.capture = self.target = self._shown = None
        if self.overlay:
            self.overlay.hide()

    def _attach(self, t: Target) -> None:
        self._detach()
        self.engine.reset()
        self.engine.options.app = self.app_name or t.app
        self._sync_until = 0.0
        run = _Run(self.engine, self.pool, self.requests)
        try:
            self.capture = self.platform.capture(t, run.on_image, lambda: self._stopped.emit(run))
        except Exception as e:
            run.stop()
            log.exception("无法抓取")
            self.problem.emit(self.platform.hint or str(e))
            return
        self.run, self.target = run, t
        log.info("目标窗口：%s %dx%d", t.app, t.rect.w, t.rect.h)

    def _on_stopped(self, run: _Run) -> None:
        if run is self.run:
            log.info("目标窗口已关闭")
            self._detach()

    def _tick(self) -> None:
        self._ticks += 1
        if self._ticks % 20 == 0 and self.pid:
            # 同一个程序换了窗口才换目标
            f = self.platform.front()
            if self.target is None:
                f = f if f and f.pid == self.pid else self.platform.main_of(self.pid)
            if f and f.pid == self.pid and (self.target is None or f.id != self.target.id):
                self._attach(f)
        if self.target is None or self.run is None or self.overlay is None:
            return
        if self._ticks % 3 == 0:
            n = self.platform.find(self.target.id)
            if n:
                self.target = n
            self.overlay.follow(n)
        self._draw()

    def _draw(self) -> None:
        run, o = self.run, self.overlay
        assert run and o
        if run._latest is None:
            return
        t, size = now(), run._latest.size
        # 按最后处理完的那一帧判断动没动。用当前时刻会在机器忙不过来时误判成静止，把旧位置的译文叠到还在动的窗口上
        done = run.queue[-1].time if run.queue else t
        if self.sync and self.engine.is_moving(done):
            self._sync_until = t + LINGER
        if t >= self._sync_until:
            self._shown = None
            o.show_(self.engine.stickers(t), size)
            return
        # 到点的帧里取最新的一张；没有新帧就继续显示上一张
        due = [f for f in list(run.queue) if f.time <= t - DELAY]
        if due and (self._shown is None or due[-1].time > self._shown.time):
            self._shown = due[-1]
            self.painted += 1
        if self._shown is None:
            o.show_(self.engine.stickers(t), size)
            return
        o.show_(self.engine.stickers(self._shown.time), self._shown.size, self._shown)
