#!/usr/bin/env python3
"""下载跟踪模型（QTS）。用法：fetch_models.py macos | onnx。只用标准库。想自己从权重导出见 setup_models.sh 与 tools/export_onnx.py。"""
import hashlib
import io
import sys
import urllib.request
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
URL = "https://github.com/StevenLi-phoenix/liveTranslation/releases/download/models-v1/"
SETS = {
    "macos": ("models-macos.zip", "8799202ab4f5f2d64e6b479e786dace9a495db354e00c5f416fcfeba02ab9c6f", ROOT / "Models"),
    "onnx": ("models-onnx.zip", "418ca158e251cfd30c03973dc42f1a0fb73eebf56427a606862553f89f70a014", ROOT / "desktop/models"),
}

name, digest, dest = SETS[sys.argv[1] if len(sys.argv) > 1 else ("macos" if sys.platform == "darwin" else "onnx")]
if (dest / "meta.json").exists():
    print("已存在：", dest)
    sys.exit(0)
data = urllib.request.urlopen(URL + name, timeout=120).read()  # noqa: S310 - 固定的 https 地址
if hashlib.sha256(data).hexdigest() != digest:
    sys.exit("校验失败，文件不完整或被改过，请重试")
dest.mkdir(parents=True, exist_ok=True)
zipfile.ZipFile(io.BytesIO(data)).extractall(dest)
print("完成：", dest)
