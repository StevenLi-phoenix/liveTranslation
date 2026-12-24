"""端到端自检：打开测试画面 → 真的抓窗口、识别、跟踪、贴字 → 截屏，再把截屏里的字认出来。不联网。"""
from __future__ import annotations

import json
import logging
import subprocess
import sys
import time
from pathlib import Path

import numpy as np
from PySide6.QtCore import QTimer
from PySide6.QtGui import QImage
from PySide6.QtWidgets import QApplication

from . import paths, platforms
from .engine import Engine
from .reader import Reader
from .session import Session
from .spotter import Spotter
from .testsource import TABLE
from .translator import Cache, Fake

log = logging.getLogger(__name__)
SHOTS = 8
LEFTOVER = ("Drag", "mplete", "GUARD", "northern", "storm", "MERCHANT", "potions", "sunset", "New Game", "Settings", "Desktop")


def self_command(*args: str) -> list[str]:
    return [sys.executable, *args] if getattr(sys, "frozen", False) else [sys.executable, "-m", "livetranslation", *args]


def grab(app: QApplication) -> np.ndarray:
    q = app.primaryScreen().grabWindow(0).toImage().convertToFormat(QImage.Format.Format_RGB32)
    return np.frombuffer(q.constBits(), np.uint8).reshape(q.height(), q.bytesPerLine())[:, : q.width() * 4].reshape(q.height(), q.width(), 4).copy()


def main(out: Path, seconds: float = 12) -> int:
    app = QApplication.instance() or QApplication([])
    app.setQuitOnLastWindowClosed(False)
    out.mkdir(parents=True, exist_ok=True)
    plat = platforms.load()
    t = time.perf_counter()
    reader = Reader()
    reader.warm()
    engine = Engine(reader, Spotter(paths.models()), Fake(TABLE), Cache(None))
    report: dict = {"load_s": round(time.perf_counter() - t, 1), "qts": engine.spotter.net.get_providers()[0], "composited": plat.composited()}
    report["hotkeys_failed"] = plat.hotkeys(lambda: None, lambda _: None)
    child = subprocess.Popen(self_command("--testsource"))
    session = Session(engine, plat)
    problems: list[str] = []
    shots: list[np.ndarray] = []
    session.problem.connect(problems.append)
    state = {"start": 0.0, "painted": 0, "captured": 0}

    def begin() -> None:
        target = plat.main_of(child.pid)
        if target is None and time.perf_counter() - t < 60:
            QTimer.singleShot(200, begin)
            return
        if target is None:
            problems.append("找不到测试窗口")
            app.quit()
            return
        report["front"] = bool((f := plat.front()) and f.pid == child.pid)
        report["window"] = [int(v) for v in target.rect]
        session.start(target)
        QTimer.singleShot(5000, measure)

    def measure() -> None:
        if session.run is None:
            app.quit()
            return
        state.update(start=time.perf_counter(), painted=session.painted, captured=session.run.captured)
        QTimer.singleShot(600, shoot)

    def shoot() -> None:
        shots.append(grab(app))
        QTimer.singleShot(int(seconds * 1000 / SHOTS), shoot if len(shots) < SHOTS else finish)

    def finish() -> None:
        dt = time.perf_counter() - state["start"]
        if session.run:
            report["capture_fps"] = round((session.run.captured - state["captured"]) / dt, 1)
            report["shown_fps"] = round((session.painted - state["painted"]) / dt, 1)
        s = engine.stats
        report.update(ocr_ms=round(s.ocr_ms), qts_ms=round(s.spot_ms, 1), flow_ms=round(s.flow_ms, 1), ocr_runs=s.ocr, qts_runs=s.spot)
        report["blocks"] = {b.text: b.translation for b in engine.tracker.blocks if b.visible}
        session.stop()
        app.quit()

    QTimer.singleShot(1500, begin)
    app.exec()
    child.terminate()
    # 逐张截屏认字：该有的译文有没有，不该露出来的原文露没露
    good, left = [], []
    for i, im in enumerate(shots):
        QImage(im.data, im.shape[1], im.shape[0], im.strides[0], QImage.Format.Format_RGB32).save(str(out / f"screen{i}.png"))
        seen = " ".join(x[1] for x in engine.reader.scan(im[..., :3].copy()))
        good.append(sum(v[:2] in seen for v in TABLE.values()))
        left.append(sum(k in seen for k in LEFTOVER))
    report.update(translated=good, leftover=left, problems=problems)
    ok = not problems and bool(shots) and sum(good) >= 0.8 * len(TABLE) * len(shots) and sum(left) <= 0.8 * len(shots)
    report["ok"] = ok
    (out / "report.json").write_text(json.dumps(report, ensure_ascii=False, indent=1), encoding="utf-8")
    log.info("自检%s：%s", "通过" if ok else "未通过", json.dumps(report, ensure_ascii=False))
    return 0 if ok else 1
