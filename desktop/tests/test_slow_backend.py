"""翻译后端很慢时，识别照常进行。不需要模型。"""
import threading
import time
from types import SimpleNamespace

import numpy as np

from livetranslation.core.geometry import Rect
from livetranslation.core.layout import Line, paragraphs
from livetranslation.core.prompt import cache_key
from livetranslation.engine import Engine
from livetranslation.session import REQUESTS, Session
from livetranslation.translator import Cache, LLMConfig

LINES = ["Press any key to start", "The harbor is quiet tonight", "Where did you leave my lantern", "Nobody crosses that bridge",
         "Seven wolves guard the valley", "Bring some pepper and quartz", "Our ship departs before dawn", "She never opened your letter"]


class Reader:
    def __init__(self) -> None:
        self.reads = 0

    def read(self, _):
        self.reads += 1
        return paragraphs([Line(LINES[self.reads - 1], Rect(100, 100, 300, 20))])


class Stuck:
    """每个请求都等到放行才返回。"""

    config = LLMConfig("fake", "fake")

    def __init__(self) -> None:
        self.go, self.sent = threading.Event(), []

    def translate(self, items, *_):
        self.sent.append(list(items))
        self.go.wait(10)
        return ["译文"] * len(items)


def until(ok) -> bool:
    end = time.monotonic() + 5
    while not ok() and time.monotonic() < end:
        time.sleep(0.01)
    return ok()


def test_reading_goes_on_while_every_request_is_stuck(monkeypatch):
    reader, tr = Reader(), Stuck()
    e = Engine(reader, None, tr, Cache(None))
    monkeypatch.setattr(e, "should_read", lambda _: reader.reads < len(LINES))  # 每次识别都是一句新的
    s = Session(e, SimpleNamespace(capture=lambda *_: SimpleNamespace(stop=lambda: None)))
    s._attach(SimpleNamespace(app="fake", rect=Rect(0, 0, 640, 360)))
    run = s.run
    try:
        for i in range(len(LINES)):
            run.on_image(np.zeros((360, 640, 4), np.uint8))
            assert until(lambda i=i: reader.reads > i and not run.reading), f"第 {i + 1} 句没有识别"
        stuck = len(tr.sent)
        assert stuck < len(LINES) - 1
        tr.go.set()
        # 中间几句已经不在屏幕上，不为它们花钱；最后一句补上
        assert until(lambda: [b.translation for b in e.tracker.blocks if b.text == LINES[-1]] == ["译文"])
        assert len(tr.sent) == stuck + 1 and tr.sent[-1][-1] == LINES[-1]
    finally:
        tr.go.set()
        run.stop()


def test_known_line_shows_while_every_request_is_stuck(monkeypatch):
    """请求名额都被占着时，译过的句子再出现要马上有译文，不能排在后面等，也不能再请求一次。"""
    reader, tr = Reader(), Stuck()
    e = Engine(reader, None, tr, Cache(None))
    known = LINES[REQUESTS]
    e.cache.set(cache_key(known, "fake|fake", e.options.target, {}), "译过的")
    monkeypatch.setattr(e, "should_read", lambda _: reader.reads <= REQUESTS)
    s = Session(e, SimpleNamespace(capture=lambda *_: SimpleNamespace(stop=lambda: None)))
    s._attach(SimpleNamespace(app="fake", rect=Rect(0, 0, 640, 360)))
    run = s.run
    try:
        for i in range(REQUESTS):
            run.on_image(np.zeros((360, 640, 4), np.uint8))
            assert until(lambda i=i: len(tr.sent) > i)
        assert until(lambda: [b.translation for b in e.tracker.blocks if b.text == known] == ["译过的"])
        assert all(known not in items for items in tr.sent)
    finally:
        tr.go.set()
        run.stop()
