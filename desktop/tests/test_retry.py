"""翻译请求失败后，还在屏幕上的文字要能补译，又不能一直猛打接口。不需要模型。"""
import pytest

from livetranslation import engine
from livetranslation.core.geometry import Rect
from livetranslation.core.layout import Line, paragraphs
from livetranslation.engine import Engine
from livetranslation.translator import Cache, LLMConfig


class Translator:
    def __init__(self, failures: int, key: str = "") -> None:
        self.config, self.failures, self.calls = LLMConfig("fake", "fake", key), failures, 0

    def translate(self, items, *_):
        self.calls += 1
        if self.calls <= self.failures:
            raise RuntimeError("翻译服务返回 429")
        return ["按任意键开始"] * len(items)


@pytest.fixture
def clock(monkeypatch):
    class Clock:
        t = 100.0

        @classmethod
        def perf_counter(cls) -> float:
            return cls.t

    monkeypatch.setattr(engine, "time", Clock)
    return Clock


def step(e: Engine, clock, seconds: float) -> list[str | None]:
    """画面没变，过一会儿又识别了一次。"""
    clock.t += seconds
    e.tracker.ingest(paragraphs([Line("Press any key to start", Rect(100, 100, 260, 20))]), clock.t, (1280, 720))
    e.translate_pending()
    return [b.translation for b in e.tracker.blocks]


def test_failed_request_is_retried(clock):
    tr = Translator(1)
    e = Engine(None, None, tr, Cache(None))
    assert step(e, clock, 0) == [None] and e.stats.error
    assert step(e, clock, 1) == [None] and tr.calls == 1
    assert step(e, clock, 3) == ["按任意键开始"] and tr.calls == 2 and e.stats.error is None
    assert len(e.context) == 1
    step(e, clock, 3)
    assert tr.calls == 2


def test_dead_service_is_not_hammered(clock):
    tr = Translator(10**9)
    e = Engine(None, None, tr, Cache(None))
    for _ in range(200):  # 10 分钟
        step(e, clock, 3)
    assert 10 <= tr.calls <= 16 and len(e.context) <= 1


def test_new_settings_retry_at_once(clock):
    e = Engine(None, None, Translator(10**9), Cache(None))
    step(e, clock, 0)
    e.translator = Translator(0, key="new")
    assert step(e, clock, 0.3) == ["按任意键开始"]
