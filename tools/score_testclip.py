"""对照真值算移动对话框的跟踪误差。用法：score_testclip.py clip.mp4.json dump.json"""
import json
import statistics as st
import sys

truth, got = (json.load(open(p)) for p in sys.argv[1:3])
for key in [k for k in truth[0] if k != "t"]:
    err, miss, off = [], 0, None
    pairs = []
    for a, b in zip(truth, got):
        c = [x for x in b["blocks"] if x["text"].startswith(key[:12])]
        if c: pairs.append((c[0]["x"] - a[key][0], c[0]["y"] - a[key][1]))
        else: miss += 1
    # OCR 框和字形外框有固定差，扣掉中位数后剩下的才是“跟不住”
    mx, my = st.median(p[0] for p in pairs), st.median(p[1] for p in pairs)
    err = sorted(((p[0] - mx) ** 2 + (p[1] - my) ** 2) ** 0.5 for p in pairs)
    print(f"{key[:28]:30} 固定差 ({mx:+.1f},{my:+.1f}) 误差中位 {err[len(err)//2]:.1f}px P95 {err[int(len(err)*.95)]:.1f}px 最大 {err[-1]:.1f}px 缺失 {miss}/{len(truth)} 帧")
