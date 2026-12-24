"""翻译请求失败后，还在屏幕上的文字要能补译，又不能一直猛打接口。不需要模型。"""
import httpx
import pytest

from livetranslation import engine
from livetranslation.core.geometry import Rect
from livetranslation.core.layout import Line, paragraphs
from livetranslation.engine import Engine
from livetranslation.translator import LLM, Cache, LLMConfig, Unserved


class Translator:
    def __init__(self, failures: int, key: str = "") -> None:
        self.config, self.failures, self.calls = LLMConfig("fake", "fake", key), failures, 0

    def translate(self, items, *_):
        self.calls += 1
        if self.calls <= self.failures:
            raise Unserved("翻译服务返回 429")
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


@pytest.mark.parametrize("reply, resent", [
    (httpx.Response(429), True),
    (httpx.Response(503), True),
    (httpx.ConnectError("断网"), True),
    (httpx.ReadTimeout("等不到回复"), False),
    (httpx.Response(504), False),
    (httpx.Response(200, text="<html>"), False),
])
def test_only_unbilled_failures_are_resent(clock, monkeypatch, reply, resent):
    """请求可能已经计费的失败不自动重发，否则同一批文字会反复花钱。"""
    calls = []

    def handler(request: httpx.Request) -> httpx.Response:
        calls.append(request)
        if isinstance(reply, Exception):
            raise reply
        return reply

    tr = LLM(LLMConfig("http://test", "m"))
    tr.http = httpx.Client(transport=httpx.MockTransport(handler))
    monkeypatch.setattr(tr, "_archive", lambda _: None)
    e = Engine(None, None, tr, Cache(None))
    for _ in range(4):
        step(e, clock, 5)
    assert (len(calls) > 1) == resent and e.stats.error


def test_slow_answer_is_not_thrown_away(clock, monkeypatch):
    """本机模型第一次请求要先装载，一分钟后才回话。读超时后这一批不会重发，提前放弃就一直不译。"""
    calls = []

    def handler(request: httpx.Request) -> httpx.Response:
        calls.append(request)
        if request.extensions["timeout"]["read"] < 60:
            raise httpx.ReadTimeout("等不到回复")
        return httpx.Response(200, json={"choices": [{"message": {"content": '{"1": "按任意键开始"}'}}]})

    tr = LLM(LLMConfig("http://test", "m"))
    tr.http = httpx.Client(transport=httpx.MockTransport(handler), timeout=tr.http.timeout)
    monkeypatch.setattr(tr, "_archive", lambda _: None)
    e = Engine(None, None, tr, Cache(None))
    assert step(e, clock, 0) == ["按任意键开始"]
    step(e, clock, 5)
    assert len(calls) == 1


def test_failure_from_old_window_leaves_new_window_alone(clock):
    """旧窗口的请求失败时已经换了窗口：编号相同的新段落不能被放回待译，否则会重复请求。"""
    e = Engine(None, None, Translator(0), Cache(None))

    def fail(*_):
        e.reset()
        e.tracker.ingest(paragraphs([Line("Settings of another program", Rect(100, 100, 260, 20))]), clock.t, (1280, 720))
        assert e.tracker.take_pending("zh-Hans")  # 新窗口的请求已经发出
        raise Unserved("翻译服务返回 429")

    e.translator.translate = fail
    step(e, clock, 0)
    assert not e.tracker.take_pending("zh-Hans")
