"""合成压力测试视频 + 真值。场景：移动对话框、旋转缩放标题、逐字对白、静止菜单。"""
import json
import math
import subprocess
import sys

import numpy as np
from PIL import Image, ImageDraw, ImageFilter, ImageFont

out = sys.argv[1]
W, H, FPS, SEC = 1280, 720, int(sys.argv[2]) if len(sys.argv) > 2 else 30, 10
F = lambda s, b=False: ImageFont.truetype("/System/Library/Fonts/Supplemental/" + ("Arial Bold.ttf" if b else "Arial.ttf"), s)
rng = np.random.default_rng(3)
noise = Image.fromarray((rng.random((24, 44, 3)) * [70, 90, 80] + 15).astype("uint8")).resize((W + 400, H + 100), Image.BICUBIC).filter(ImageFilter.GaussianBlur(6))
bubbles = [("CITY GUARD", ["Halt! The northern bridge is", "closed until the storm passes."], lambda t: (200 + 170 * math.sin(t * 1.1), 150 + 50 * math.sin(t * 1.7))),
           ("MERCHANT", ["Fresh potions and enchanted", "scrolls! Half price before sunset."], lambda t: (800 - 200 * math.sin(t * 0.8), 330 + 70 * math.cos(t * 1.3)))]
say = "Take this rusted key. Beyond the cellar door lies the forgotten shrine."
menu = ["New Game", "Continue", "Settings", "Quit to Desktop"]
p = subprocess.Popen(["ffmpeg", "-v", "error", "-y", "-f", "rawvideo", "-pix_fmt", "rgb24", "-s", f"{W}x{H}", "-r", str(FPS), "-i", "-", "-c:v", "libx264", "-crf", "20", "-pix_fmt", "yuv420p", out], stdin=subprocess.PIPE)
truth = []
for n in range(FPS * SEC):
    t = n / FPS
    im = noise.crop((int(200 + 190 * math.sin(t * 0.5)), 40, int(200 + 190 * math.sin(t * 0.5)) + W, 40 + H)).convert("RGB")
    d = ImageDraw.Draw(im)
    row = {"t": t}
    for name, lines, pos in bubbles:
        x, y = pos(t)
        d.rounded_rectangle((x, y, x + 330, y + 96), 10, fill=(20, 26, 44), outline=(70, 90, 140))
        d.text((x + 14, y + 10), name, font=F(15, True), fill=(90, 190, 250))
        for i, l in enumerate(lines):
            d.text((x + 14, y + 36 + i * 25), l, font=F(20), fill=(235, 235, 240))
        b = d.textbbox((x + 14, y + 36), lines[0], font=F(20)); c = d.textbbox((x + 14, y + 61), lines[1], font=F(20))
        row[lines[0]] = [(min(b[0], c[0]) + max(b[2], c[2])) / 2, (b[1] + c[3]) / 2]
    for i, m in enumerate(menu):
        d.text((60, 400 + i * 40), m, font=F(26, True), fill=(250, 220, 120))
    if t > 1:
        d.rectangle((240, 610, 1040, 690), fill=(18, 30, 110), outline=(230, 230, 230), width=3)
        d.text((262, 636), say[: int((t - 1) * 28)], font=F(22), fill=(255, 255, 255))
    title = Image.new("RGBA", (700, 90))
    ImageDraw.Draw(title).text((350, 45), "Dragon Slain! Quest Complete", font=F(40, True), fill=(255, 240, 200, 255), anchor="mm", stroke_width=2, stroke_fill=(0, 0, 0, 255))
    s, a = 0.8 + 0.25 * math.sin(t), 8 * math.sin(t * 1.2)
    title = title.resize((int(700 * s), int(90 * s)), Image.LANCZOS).rotate(a, expand=True, resample=Image.BICUBIC)
    im.paste(title, (760 - title.width // 2, 70 - title.height // 2 + 20), title)
    truth.append(row)
    p.stdin.write(im.tobytes())
p.stdin.close(); p.wait()
json.dump(truth, open(out + ".json", "w"))
