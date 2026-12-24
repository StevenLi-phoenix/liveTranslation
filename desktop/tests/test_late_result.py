"""请求还没回来就换了窗口或目标语言：迟到的译文不能贴到新窗口上，也不能存错语言。不需要模型。"""
import threading

from livetranslation.core.geometry import Rect
from livetranslation.core.layout import Line, paragraphs
from livetranslation.core.prompt import cache_key
from livetranslation.engine import Engine
from livetranslation.translator import Cache, LLMConfig


class Slow:
    config = LLMConfig("fake", "fake")

    def __init__(self) -> None:
        self.sent, self.reply = threading.Event(), threading.Event()

    def translate(self, items, *_):
        self.sent.set()
        assert self.reply.wait(5)
        return ["旧窗口的译文"] * len(items)


def show(e: Engine, s: str) -> None:
    e.tracker.ingest(paragraphs([Line(s, Rect(100, 100, 260, 20))]), 0, (1280, 720))


def test_late_result_stays_with_its_window_and_language():
    tr = Slow()
    e = Engine(None, None, tr, Cache(None))
    e.options.app = "old"
    show(e, "Text from the old window")
    t = threading.Thread(target=e.translate_pending)
    t.start()
    assert tr.sent.wait(5)
    e.reset()  # Session 换窗口时做的事
    e.options.app, e.options.target = "new", "ja"
    show(e, "Settings of another program")
    tr.reply.set()
    t.join(5)
    assert [b.translation for b in e.tracker.blocks] == [None]
    assert e.cache.map == {cache_key("Text from the old window", "fake|old", "zh-Hans", {}): "旧窗口的译文"}
