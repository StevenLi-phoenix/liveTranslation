"""发现译名不对、填了“固定译法”以后，译过的句子也要跟着改。不需要模型。"""
from livetranslation.core.geometry import Rect
from livetranslation.core.layout import Line, paragraphs
from livetranslation.engine import Engine
from livetranslation.translator import Cache, LLMConfig


class Translator:
    config = LLMConfig("fake", "fake")

    def __init__(self) -> None:
        self.sent: list[str] = []

    def translate(self, items, context, target, app, glossary):
        self.sent += items
        return [f"{glossary.get('Eve', '前夕')}回来了" if "Eve" in s else "设置" for s in items]


def test_new_term_applies_to_sentences_already_cached():
    tr = Translator()
    e = Engine(None, None, tr, Cache(None))

    def show() -> list[str | None]:
        """关掉再打开翻译，画面上还是那两段字。"""
        e.reset()
        e.tracker.ingest(paragraphs([Line("Eve is coming home", Rect(100, 100, 260, 20)), Line("Settings", Rect(100, 400, 90, 20))]), 0, (1280, 720))
        e.translate_pending()
        return [b.translation for b in e.tracker.blocks]

    assert show() == ["前夕回来了", "设置"]
    e.options.glossary = {"Eve": "伊芙"}
    assert show() == ["伊芙回来了", "设置"]
    assert tr.sent == ["Eve is coming home", "Settings", "Eve is coming home"]  # 不相干的句子照用缓存
    assert show() == ["伊芙回来了", "设置"] and len(tr.sent) == 3
