"""整条链路（真模型、假翻译）：测试画面 → OCR → 拼句 → 跟踪 → 译文位置。需要 models/。"""
import os
import time

import numpy as np
import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
if os.name == "nt":  # 离屏模式不会自己找系统字体
    os.environ.setdefault("QT_QPA_FONTDIR", r"C:\Windows\Fonts")
from livetranslation import paths

if not (paths.models() / "spotter.onnx").exists():
    pytest.skip("缺少模型，先跑 scripts/fetch_models.py", allow_module_level=True)

from PySide6.QtGui import QImage
from PySide6.QtWidgets import QApplication

from livetranslation import testsource
from livetranslation.engine import Engine
from livetranslation.imaging import Frame
from livetranslation.reader import Reader
from livetranslation.spotter import Spotter
from livetranslation.translator import Cache, Fake


class Clock:
    t = 0.0


@pytest.fixture(scope="module")
def scene():
    app = QApplication.instance() or QApplication([])
    w = testsource.Source()
    w.timer.stop()
    clock = Clock()

    class T:
        perf_counter = staticmethod(lambda: clock.t)

    testsource.time = T
    w.t0 = 0.0

    def frame(t: float) -> Frame:
        clock.t = t
        q = w.grab().toImage().convertToFormat(QImage.Format.Format_RGB32)
        a = np.frombuffer(q.constBits(), np.uint8).reshape(q.height(), q.bytesPerLine())[:, : q.width() * 4].reshape(q.height(), q.width(), 4).copy()
        return Frame(a, t)

    yield frame
    testsource.time = time
    del app


@pytest.fixture(scope="module")
def parts():
    return Reader(), Spotter(paths.models())


def test_translates_and_follows(scene, parts):
    e = Engine(*parts, Fake(testsource.TABLE, 0), Cache(None))
    f = scene(0.0)
    e.flow(f)
    e.ingest(e.read(f), f)
    e.translate_pending()
    got = {b.translation for b in e.tracker.blocks if b.translation}
    assert len(got) >= len(testsource.TABLE) - 1, [b.text for b in e.tracker.blocks]
    guard = next(b for b in e.tracker.blocks if b.text.startswith("Halt"))
    c0, d0 = guard.paragraph.rect.mid, testsource.dialogs(0.0)[0]
    worst = 0.0
    for i in range(1, 46):
        t = i / 30
        f = scene(t)
        e.flow(f)
        if i % 3 == 0:
            e.spot(f)
        d = testsource.dialogs(t)[0]
        c = guard.pose(t).pt(c0)
        worst = max(worst, abs(c[0] - c0[0] - (d[3] - d0[3])), abs(c[1] - c0[1] - (d[4] - d0[4])))
    assert guard.visible and worst < 3, worst
    assert e.is_moving(t)


@pytest.mark.parametrize("delay", [1.3, 5.0])
def test_slow_ocr_catches_up(scene, parts, delay):
    """识别花了几秒，字早就移走了：译文一出来就该在现在的位置上，而不是识别那一刻的位置。"""
    e = Engine(*parts, Fake(testsource.TABLE, 0), Cache(None))
    f0 = scene(0.0)
    e.flow(f0)
    p = e.read(f0)
    n = int(delay * 30)
    for i in range(1, n + 1):
        e.flow(scene(i / 30))
    end = n / 30
    e.ingest(p, f0)
    e.translate_pending()
    for i, head in enumerate(("Halt", "Fresh")):
        b = next(b for b in e.tracker.blocks if b.text.startswith(head))
        a0, a1 = testsource.dialogs(0.0)[i], testsource.dialogs(end)[i]
        c, c0 = b.pose(end).pt(b.paragraph.rect.mid), b.paragraph.rect.mid
        assert abs(c[0] - c0[0] - (a1[3] - a0[3])) < 3 and abs(c[1] - c0[1] - (a1[4] - a0[4])) < 3
        assert b.visible and b.is_moving(end)


def test_rotating_title_followed_without_spotter(scene, parts):
    """QTS 在慢机器上几百毫秒才来一次，旋转和缩放要靠逐帧配准自己跟住。"""
    import math

    e = Engine(parts[0], None, Fake(testsource.TABLE, 0), Cache(None))
    f = scene(0.0)
    e.flow(f)
    e.ingest(e.read(f), f)
    b = next(b for b in e.tracker.blocks if b.text.startswith("Dragon"))
    a0 = b.pose(0.0).angle
    for i in range(1, 61):
        e.flow(scene(i / 60))
    m = b.pose(1.0)
    assert abs(m.angle - a0 - 0.12 * math.sin(1.2)) < 0.012, m.angle
    assert abs(m.scale - (0.85 + 0.2 * math.sin(1)) / 0.85) < 0.03, m.scale


def test_unchanged_lines_are_not_recognized_again(scene, parts):
    r = parts[0]
    r.seen.items.clear()
    a = r.scan(scene(0.0).image[..., :3].copy())
    first = r.recognized
    b = r.scan(scene(0.1).image[..., :3].copy())
    assert first >= 9 and r.recognized <= first - 3, (first, r.recognized)  # 静止的菜单不再重认
    menu = {"New Game", "Continue", "Settings", "Quit to Desktop"}
    assert menu <= {x[1] for x in a} and menu <= {x[1] for x in b}


@pytest.mark.parametrize("ink", [240, 90])
def test_changed_digit_is_recognized_again(ink):
    import cv2

    from livetranslation.reader import _Seen

    def screen(s: str) -> np.ndarray:
        im = np.full((80, 460, 3), 30, np.uint8)
        cv2.putText(im, s, (26, 49), cv2.FONT_HERSHEY_SIMPLEX, 0.8, (ink,) * 3, 2, cv2.LINE_AA)
        return im

    box = np.array([[20, 20], [360, 20], [360, 60], [20, 60]], np.float32)
    seen = _Seen()
    seen.add(screen("Health points 120 / 300"), box, "120", 1.0)
    assert seen.find(screen("Health points 120 / 300"), box + 2)  # 检测框抖两个像素不影响
    for s in ("128", "121", "170"):
        assert not seen.find(screen(f"Health points {s} / 300"), box), s


def test_text_that_disappears_is_removed(scene, parts):
    e = Engine(*parts, Fake(testsource.TABLE, 0), Cache(None))
    f = scene(0.0)
    e.flow(f)
    e.ingest(e.read(f), f)
    e.translate_pending()
    blank = f.image.copy()
    blank[:] = (46, 51, 41, 255)
    for i in range(1, 12):
        g = Frame(blank, i * 0.05)
        e.flow(g)
        e.spot(g)
    assert not e.stickers(0.6)


def test_wrong_model_output_is_harmless():
    from livetranslation.core import prompt

    assert prompt.parse("```json\n{\"1\": \"设置\", \"2\": 5}\n```", ["Settings", "Back"]) == ["设置", None]
    assert prompt.parse("not json", ["a"]) == [None]
    assert prompt.parse('{"1": "' + "长" * 500 + '"}', ["Hi"]) == [None]
