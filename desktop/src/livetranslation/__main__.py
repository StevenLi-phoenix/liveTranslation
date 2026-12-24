from __future__ import annotations

import argparse
import logging
import os
import sys
from logging.handlers import RotatingFileHandler
from pathlib import Path


def _logging(verbose: bool) -> None:
    from livetranslation.paths import DATA

    DATA.mkdir(parents=True, exist_ok=True)
    hs: list[logging.Handler] = [RotatingFileHandler(DATA / "app.log", maxBytes=1_000_000, backupCount=2, encoding="utf-8")]
    if sys.stderr:
        hs.append(logging.StreamHandler())
    logging.basicConfig(level=logging.DEBUG if verbose else logging.INFO, handlers=hs, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    for n in ("httpx", "httpcore"):  # 它们会把完整请求地址写进日志
        logging.getLogger(n).setLevel(logging.WARNING)


def main() -> int:
    if sys.platform.startswith("linux") and os.environ.get("DISPLAY"):
        os.environ.setdefault("QT_QPA_PLATFORM", "xcb")  # Wayland 不允许程序自己摆放浮层，走 XWayland
    sys.setswitchinterval(0.001)  # 识别线程占着解释器时，界面线程也能及时插进来
    a = argparse.ArgumentParser("livetranslation", description="把屏幕上的外文实时换成译文")
    a.add_argument("--settings", action="store_true", help="打开设置")
    a.add_argument("--render", type=Path, metavar="图片", help="翻译一张图片后退出")
    a.add_argument("--out", type=Path, default=Path("out.png"))
    a.add_argument("--app-name", default="", help="图片所属的程序名，帮助确定译名")
    a.add_argument("--selftest", type=Path, metavar="目录", help="端到端自检，结果写进目录")
    a.add_argument("--testsource", action="store_true", help=argparse.SUPPRESS)
    a.add_argument("--verbose", action="store_true")
    a.add_argument("--version", action="store_true")
    o = a.parse_args()
    if o.version:
        from livetranslation import __version__

        if sys.stdout:
            print(__version__)
        return 0
    if o.testsource:
        from livetranslation.testsource import main as source

        return source()
    _logging(o.verbose)
    if o.selftest:
        from livetranslation.selftest import main as test

        return test(o.selftest)
    if o.render:
        from livetranslation.render import image

        return image(o.render, o.out, o.app_name)
    from livetranslation.app import run

    return run(o.settings)


if __name__ == "__main__":
    sys.exit(main())
