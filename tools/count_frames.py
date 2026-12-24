"""读录屏里 testsource 的帧号条码，数真正上屏了多少不同的帧。用法：count_frames.py rec.mov ..."""
import subprocess
import sys

import numpy as np

for path in sys.argv[1:]:
    raw = subprocess.run(["ffmpeg", "-v", "error", "-i", path, "-t", "7", "-fps_mode", "passthrough", "-vf", "scale=1280:720,crop=128:16:1140:700,format=gray", "-f", "rawvideo", "-"], capture_output=True).stdout
    f = np.frombuffer(raw, np.uint8).reshape(-1, 16, 128)
    pts = subprocess.run(["ffprobe", "-v", "error", "-select_streams", "v", "-show_entries", "packet=pts_time", "-of", "csv=p=0", path], capture_output=True, text=True).stdout
    ts = np.array(sorted(float(x) for x in pts.replace(",", "").split()))[: len(f)]
    ids = np.array([sum(int(g[5:11, b * 16 + 5 : b * 16 + 11].mean() > 128) << b for b in range(8)) for g in f])
    step = np.diff(ids) % 256
    new = step != 0
    gap = np.diff(ts[1:][new]) * 1000
    print(f"{path.split('/')[-1]}: 录屏 {len(f) / ts[-1]:.0f} fps，不同画面 {new.sum() / ts[-1]:.1f} fps｜间隔 中位 {np.median(gap):.0f} P95 {np.percentile(gap, 95):.0f} 最大 {gap.max():.0f} ms｜倒退 {(step > 128).sum()} 次")
