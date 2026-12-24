"""数字变了，贴上去的译文要跟着变，而且不为每一次跳数都请求一次。不需要模型。"""
from livetranslation.core.geometry import Rect
from livetranslation.core.layout import Line, paragraphs
from livetranslation.engine import Engine
from livetranslation.translator import Cache, LLMConfig


class Translator:
    config = LLMConfig("fake", "fake")

    def __init__(self) -> None:
        self.calls: list[list[str]] = []

    def translate(self, items, *_):
        self.calls.append(items)
        return [s.replace("Gold remaining", "剩余金币").replace("coins", "枚") for s in items]


def test_overlay_shows_current_number_without_new_requests():
    tr = Translator()
    e = Engine(None, None, tr, Cache(None))
    for i, n in enumerate((120, 121, 950, 87)):
        s = f"Gold remaining: {n} coins"
        e.tracker.ingest(paragraphs([Line(s, Rect(100, 100, 260, 20))]), i, (1280, 720))
        e.translate_pending()
        assert [b.translation for b in e.tracker.blocks] == [f"剩余金币: {n} 枚"]
    assert len(tr.calls) == 1
