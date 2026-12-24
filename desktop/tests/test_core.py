import json
import math
from pathlib import Path

import pytest

from livetranslation.core import layout, text
from livetranslation.core.geometry import Quad, Rect, Similarity, dist
from livetranslation.core.layout import Line, Paragraph
from livetranslation.core.tracker import Spot, Tracker

CASES = json.loads((Path(__file__).parents[2] / "fixtures/core_cases.json").read_text(encoding="utf-8"))
SCREEN = (1280, 720)


@pytest.mark.parametrize("c", CASES["layout"], ids=lambda c: c["name"])
def test_layout(c):
    color = lambda v: tuple(v) if v else None  # noqa: E731
    p = layout.paragraphs([Line(d["text"], Rect(*d["rect"]), tint=color(d.get("tint")), ground=color(d.get("ground"))) for d in c["lines"]])
    if "count" in c:
        assert len(p) == c["count"]
    if "expect" in c:
        assert [x.text for x in p] == c["expect"]
    if "align" in c:
        assert [x.alignment for x in p] == c["align"]
    if "x" in c:
        assert [x.rect.x for x in p] == c["x"]


def test_text():
    t = CASES["text"]
    for a, b, v in t["similarity"]:
        assert abs(text.similarity(a, b) - v) < 0.01, (a, b)
    for s, target, v in t["needs"]:
        assert text.needs_translation(s, target) == v, s
    for s, n, v in t["query"]:
        assert text.spot_query(s, n) == v, s
    for a, b, v in t["redundant"]:
        assert text.is_redundant(a, b) == v, a
    for s, v in t["language"]:
        assert text.language(s) == v, s
    for a, b, c, v in t["renumber"]:
        assert text.renumber(a, b, c) == v, c


def line(s, x, y, w, h=20):
    return Line(s, Rect(x, y, w, h))


HELLO = line("Careful out there, traveler", 100, 100, 260)


def feed(t, *lines, at, **k):
    t.ingest(layout.paragraphs(list(lines)), at, SCREEN, **k)


def spot(dx=0.0):
    return [Spot(Quad.of(Rect(100 + dx, 100, 260, 20)), 1)]


def test_similarity_fit():
    q = Quad.of(Rect(10, 20, 200, 30))
    m = Similarity(1.2 * math.cos(0.3), 1.2 * math.sin(0.3), 40, -7)
    f = Similarity.fit(q, m.quad(q))
    assert abs(f.scale - 1.2) < 1e-9 and abs(f.angle - 0.3) < 1e-9
    assert dist(m.then(m.inverse).pt(q.tl), q.tl) < 1e-9


def test_jitter_does_not_move_or_retranslate():
    t = Tracker()
    feed(t, HELLO, at=0)
    assert len(t.take_pending("zh-Hans")) == 1
    feed(t, line("Careful out there, travcler", 102, 101, 262), at=0.3)
    assert len(t.blocks) == 1 and t.blocks[0].quad.tl == (100, 100) and not t.take_pending("zh-Hans")


def test_changed_number_updates_translation_in_place():
    t = Tracker()
    feed(t, line("Gold remaining: 120 coins", 100, 100, 260), at=0)
    (id, revision, _), = t.take_pending("zh-Hans")
    feed(t, line("Gold remaining: 121 coins", 100, 100, 260), at=0.3)
    t.apply("剩余金币 120 枚", id, revision)
    for i, (seen, shown) in enumerate([("121", "121"), ("12I", "121"), ("950", "950"), ("1,000", "1,000"), ("7", "7"), ("1500", "1500")]):
        feed(t, line(f"Gold remaining: {seen} coins", 100, 100, 260), at=0.6 + i)
        assert t.blocks[0].translation == f"剩余金币 {shown} 枚" and not t.take_pending("zh-Hans")


def test_late_translation_gets_current_number():
    t = Tracker()
    feed(t, line("Gold remaining: 120 coins", 100, 100, 260), at=0)
    (id, revision, _), = t.take_pending("zh-Hans")
    t.apply("初稿 120", id, revision)
    feed(t, line("Gold remaining: 121 coins", 100, 100, 260), at=0.3)
    t.apply("剩余金币 120 枚", id, revision)
    assert t.blocks[0].translation == "剩余金币 121 枚"


def test_late_ocr_keeps_motion():
    t = Tracker()
    feed(t, HELLO, at=0)
    b = t.blocks[0]
    for dx, at in ((0, 0.01), (50, 0.1), (120, 0.2)):
        t.observe(b, spot(dx), at)
    feed(t, line(HELLO.text, 150, 100, 260), at=0.1)  # 0.1 时刻的画面，现在才识别完
    assert len(t.blocks) == 1 and abs(b.quad.tl[0] - 220) < 1


def test_registration_suppresses_spotter_noise():
    t = Tracker()
    feed(t, HELLO, at=0)
    b = t.blocks[0]
    noise = [0.8, -0.9, 0.7, -0.6, 0.9, -0.8, 0.5, -0.7]
    t.observe(b, spot(), 0.01)
    worst = 0.0
    for i in range(1, 41):
        t.advance(b, (5, 0), 0.01 + i / 30)
        t.observe(b, spot(i * 5 + noise[i % 8]), 0.01 + i / 30)
        worst = max(worst, abs(b.quad.tl[0] - 100 - i * 5))
    assert worst < 0.4


def test_partly_covered_text_does_not_shift():
    t = Tracker()
    feed(t, HELLO, at=0)
    b = t.blocks[0]
    assert t.observe(b, spot(), 0.1)
    assert t.observe(b, [Spot(Quad.of(Rect(180, 100, 180, 20)), 1)], 0.2)  # 左边被挡住一截
    assert b.visible and b.quad.tl == (100, 100) and b.transform.scale == 1


def test_disappears_when_lost():
    t = Tracker()
    feed(t, HELLO, at=0)
    b = t.blocks[0]
    assert not t.observe(b, [], 0.1) and b.visible
    assert not t.observe(b, [], 0.2) and not b.visible


def test_typewriter_waits_until_stable():
    t = Tracker()
    say = lambda s, at: feed(t, line(s, 100, 100, len(s) * 10), at=at)  # noqa: E731
    say("Take this", 0)
    t.take_pending("zh-Hans")
    say("Take this rusted", 0.2)
    assert not t.take_pending("zh-Hans")
    say("Take this rusted key.", 0.4)
    say("Take this rusted key.", 0.6)
    assert [x[2] for x in t.take_pending("zh-Hans")] == ["Take this rusted key."] and len(t.blocks) == 1


def test_regrouped_text_replaces_old_block_at_once():
    t = Tracker()
    a, b = line("Fresh potions and enchanted", 100, 100, 260), line("scrolls! Half price before sunset.", 100, 124, 300)
    feed(t, a, b, at=0)
    assert len(t.blocks) == 1
    t.ingest([Paragraph([a]), Paragraph([b])], 0.3, SCREEN)
    assert len(t.blocks) == 2 and t.blocks[0].quad.bounds.inter(t.blocks[1].quad.bounds) is None


def test_fragments_do_not_replace_unchanged_block():
    t = Tracker()
    whole = Paragraph([line("CIRCULATORY", 100, 100, 135), line("SYSTEM", 154, 130, 81)])
    t.ingest([whole], 0, SCREEN)
    t.ingest([Paragraph([whole.lines[0]]), Paragraph([whole.lines[1]])], 0.3, SCREEN, {0})
    t.ingest([], 0.6, SCREEN, {0})
    assert [b.text for b in t.blocks] == ["CIRCULATORY SYSTEM"]


def test_extrapolates_only_when_moving():
    t = Tracker()
    feed(t, HELLO, at=0)
    b = t.blocks[0]
    for i in range(6):
        t.observe(b, spot(i * 10), 0.01 + i / 30)
    assert abs(b.pose(0.01 + 7 / 30).pt((100, 100))[0] - 170) < 4
    assert abs(b.pose(0.01 + 2.5 / 30).pt((100, 100))[0] - 125) < 0.5 and b.is_moving(0.2)
    assert b.pose(5) == b.transform and not b.is_moving(5)
