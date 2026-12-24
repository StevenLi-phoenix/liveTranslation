"""实机录屏里，译文相对对话框抖了多少（逻辑像素）。

每帧在全分辨率上找对话框的右边和下边（译文盖不到那里），以它为基准裁图，再用互相关量译文在框内的位移。
对原片跑一遍就是量具自身的噪声。用法：measure_jitter.py rec.mov [连续帧接触表.jpg]
"""
import subprocess
import sys

import cv2
import numpy as np

W, H, S = 2560, 1440, 2.0
FPS = int(sys.argv[3]) if len(sys.argv) > 3 else 30
raw = subprocess.run(["ffmpeg", "-v", "error", "-i", sys.argv[1], "-t", "6", "-vf", f"fps={FPS},scale={W}:{H}", "-f", "rawvideo", "-pix_fmt", "rgb24", "-"], capture_output=True).stdout
frames = np.frombuffer(raw, np.uint8).reshape(-1, H, W, 3)


def edge(strip: np.ndarray, near: int) -> float | None:
    """strip：垂直于边的若干条亮度剖面（行=采样，列=跨边方向）。边框是一条亮线，取其亚像素中心。"""
    p = np.median(strip.astype(np.float32), 0)
    lo, hi = max(0, near - 10), min(len(p), near + 12)
    q = np.clip(p[lo:hi] - 45, 0, None)
    # 亮线左侧必须是暗底
    peak = lo + int(q.argmax())
    if p[peak] < 65 or p[max(0, peak - 6)] > 45: return None
    r = np.arange(max(0, peak - 2), min(len(p), peak + 3)); w = np.clip(p[r] - 40, 0, None)
    return float((r * w).sum() / w.sum())


found: dict[str, list] = {"guard": [], "merchant": []}
for n, f in enumerate(frames):
    mask = (abs(f[::4, ::4].astype(int) - [18, 24, 38]).max(2) < 9).astype("uint8")
    for x, y, w, h, a in cv2.connectedComponentsWithStats(mask)[2][1:]:
        if abs(w * 4 / S - 330) > 24 or abs(h * 4 / S - 96) > 14: continue
        g = f[:, :, 2]  # 蓝通道里边框最亮
        r = (x + w) * 4; b = (y + h) * 4
        if r + 14 > W: continue
        ex = edge(g[b - 150 : b - 40 : 4, r - 40 : r + 20], 40); ey = edge(g[b - 40 : b + 20, r - 560 : r - 60 : 8].T, 40)
        if ex is None or ey is None: continue
        bx, by = (r - 40 + ex) - 330 * S, (b - 40 + ey) - 96 * S
        m = np.float32([[1, 0, -(bx - 2 * S)], [0, 1, -(by + 30 * S)]])
        patch = cv2.cvtColor(cv2.warpAffine(f, m, (int(330 * S), int(64 * S)), flags=cv2.INTER_LINEAR), cv2.COLOR_RGB2GRAY).astype(np.float32)
        found["guard" if by / S < 230 else "merchant"].append((n, bx / S, by / S, patch))
print(f"录屏 {len(frames)} 帧")
M = int(14 * S)
def match(g, ref):
    r = cv2.matchTemplate(cv2.copyMakeBorder(g, M, M, M, M, cv2.BORDER_REPLICATE), ref, cv2.TM_CCOEFF_NORMED)
    _, v, _, (a, b) = cv2.minMaxLoc(r)
    def sub(l, c, r_): d = l - 2 * c + r_; return 0 if abs(d) < 1e-9 else 0.5 * (l - r_) / d
    dx = sub(r[b, a - 1], v, r[b, a + 1]) if 0 < a < r.shape[1] - 1 else 0
    dy = sub(r[b - 1, a], v, r[b + 1, a]) if 0 < b < r.shape[0] - 1 else 0
    return v, a + dx - M, b + dy - M
for name, t in found.items():
    if len(t) < 40: print(name, "有效帧太少", len(t)); continue
    ref = t[len(t) // 2][3]
    for _ in range(3):
        mv = [(g, *match(g, ref)) for *_, g in t]
        al = [cv2.warpAffine(g, np.float32([[1, 0, -a], [0, 1, -b]]), g.shape[::-1], borderMode=cv2.BORDER_REPLICATE) for g, v, a, b in mv if v > 0.6]
        if len(al) < 10: break
        ref = np.median(al, 0).astype(np.float32)
    o = np.array([(n, a / S, b / S, bx, by) for (n, bx, by, g) in t for v, a, b in [match(g, ref)] if v > 0.5])
    adj = np.diff(o[:, 0]) == 1
    step = np.hypot(np.diff(o[:, 1]), np.diff(o[:, 2]))[adj]; sp = np.hypot(np.diff(o[:, 3]), np.diff(o[:, 4]))[adj]
    d = np.hypot(o[:, 1] - np.median(o[:, 1]), o[:, 2] - np.median(o[:, 2]))
    print(f"{name:9}{len(o)}/{len(t)} 帧｜框速中位 {np.median(sp):.1f}｜偏离 中位 {np.median(d):.2f} P95 {np.percentile(d, 95):.2f} 最大 {d.max():.1f}｜帧间抖动 中位 {np.median(step):.2f} P95 {np.percentile(step, 95):.2f} 最大 {step.max():.1f} px")
    c = o[len(o) // 3 : len(o) // 3 + 30]
    print("   偏移 x:", " ".join(f"{v:+.1f}" for v in c[:, 1] - np.median(o[:, 1])))
if len(sys.argv) > 2:
    s = len(frames) // 2
    t = [cv2.resize(frames[s + i], (640, 360)) for i in range(12)]
    cv2.imwrite(sys.argv[2], cv2.cvtColor(np.vstack([np.hstack(t[i : i + 3]) for i in range(0, 12, 3)]), cv2.COLOR_RGB2BGR))
