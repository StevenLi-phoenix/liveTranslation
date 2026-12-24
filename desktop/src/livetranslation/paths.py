from __future__ import annotations

import sys
from pathlib import Path

from platformdirs import user_data_dir

DATA = Path(user_data_dir("LiveTranslation", appauthor=False))


def models() -> Path:
    """打包后随程序带着；源码运行时在仓库 desktop/models，由 scripts/fetch_models.py 下载。"""
    bundled = Path(getattr(sys, "_MEIPASS", "")) / "models"
    if getattr(sys, "frozen", False) and bundled.is_dir():
        return bundled
    for base in (DATA / "models", Path(__file__).resolve().parents[2] / "models"):
        if (base / "spotter.onnx").exists():
            return base
    return Path(__file__).resolve().parents[2] / "models"
