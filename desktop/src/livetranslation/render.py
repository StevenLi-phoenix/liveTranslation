"""翻译一张图片：走和实时一样的识别、拼句、贴字。"""
from __future__ import annotations

import logging
from pathlib import Path

import cv2
import numpy as np
from PySide6.QtGui import QGuiApplication, QImage, QPainter

from . import painter, paths
from .config import Config, read_key
from .engine import Engine
from .imaging import Frame
from .reader import Reader
from .translator import LLM, Cache, LLMConfig

log = logging.getLogger(__name__)


def image(src: Path, out: Path, app: str = "", translator=None) -> int:
    _qt = QGuiApplication.instance() or QGuiApplication(["render", "-platform", "offscreen"])
    raw = cv2.imdecode(np.fromfile(src, np.uint8), cv2.IMREAD_COLOR)
    if raw is None:
        log.error("读不了这张图片：%s", src)
        return 1
    c = Config.load()
    e = Engine(Reader(), None, translator or LLM(LLMConfig(c.base, c.model, read_key())), Cache(paths.DATA / "cache.jsonl"))
    e.options.target, e.options.app, e.options.glossary = c.target, app, c.terms()
    f = Frame(cv2.cvtColor(raw, cv2.COLOR_BGR2BGRA), 0.0)
    e.ingest(e.read(f), f)
    e.translate_pending()
    q = QImage(f.image.data, *f.size, f.image.strides[0], QImage.Format.Format_RGB32).copy()
    g = QPainter(q)
    painter.draw(g, e.stickers(0.0))
    g.end()
    if e.stats.error:
        log.error("%s", e.stats.error)
    log.info("%d 段，译出 %d 段", len(e.tracker.blocks), sum(bool(b.translation) for b in e.tracker.blocks))
    return 0 if q.save(str(out)) else 1
