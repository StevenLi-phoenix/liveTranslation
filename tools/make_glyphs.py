"""把 QTS 的标准字形预渲染成一个文件，运行时按码位查表，和训练时逐像素一致，app 不用带 60 MB 字体。

格式：'QGLY' | uint32 n | n × uint32 码位（升序）| n × 1024 字节（32×32 灰度）
"""
import argparse
import struct

import numpy as np
from qts.data.glyphs import GlyphRenderer

RANGES = [(0x21, 0x7E), (0xA1, 0x24F), (0x370, 0x52F), (0x1E00, 0x1EFF), (0x2010, 0x2027), (0x2030, 0x205E), (0x20A0, 0x20BF),
          (0x2100, 0x214F), (0x2160, 0x2188), (0x2190, 0x21FF), (0x2460, 0x24FF), (0x25A0, 0x27BF), (0x3001, 0x30FF), (0x3400, 0x4DBF),
          (0x4E00, 0x9FFF), (0xAC00, 0xD7A3), (0xFF01, 0xFFEE)]
ap = argparse.ArgumentParser()
ap.add_argument("--out", required=True)
out = ap.parse_args().out
r = GlyphRenderer()
cps, imgs = [], []
for lo, hi in RANGES:
    for cp in range(lo, hi + 1):
        img, src = r._lookup(chr(cp))
        if img is not None and src == "primary":
            cps.append(cp)
            imgs.append(img)
with open(out, "wb") as f:
    f.write(b"QGLY" + struct.pack("<I", len(cps)) + np.asarray(cps, "<u4").tobytes() + np.stack(imgs).tobytes())
print(len(cps), "glyphs")
