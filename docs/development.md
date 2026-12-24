# macOS 版开发说明

<img src="before-after.jpg" width="800" alt="左：原画面；右：译文贴在原位，跟着对话框移动、跟着标题旋转">

实测（M4 Pro，实机录屏）：文字移动时上屏 53 fps，同一窗口不开翻译 57 fps；译文相对对话框的帧间抖动中位 0.2 px。

```bash
swift test
.build/release/LiveTranslation --render in.png --out out.png                                     # 单张图片
.build/release/LiveTranslation --render in.mp4 --out out.mp4 --duration 10 --dump dump.json      # 离线跑整条链路，不需要屏幕录制权限
tools/make_testclip.py clip.mp4 && tools/score_testclip.py clip.mp4.json dump.json               # 压力测试与误差
swiftc -O -o /tmp/ltsource tools/testsource.swift && tools/live_record.sh /tmp/ltsource rec.mov  # 实机录屏
tools/count_frames.py rec.mov; tools/measure_jitter.py rec.mov sheet.jpg 60                      # 真实帧率与抖动
log stream --predicate 'subsystem == "local.livetranslation"'
# 只收目标窗口与译文两者的画面，不抢焦点
open -n -g dist/LiveTranslation.app --args --start-pid <pid> --app-name 游戏名 --record out.mov --seconds 20
# 从环境变量把接口存进钥匙串
dist/LiveTranslation.app/Contents/MacOS/LiveTranslation --store-key MY_KEY --llm-base https://…/v1 --llm-model 模型名
```

- 离线语言包在“系统设置 → 通用 → 语言与地区 → 翻译语言”下载。
- 在一台机器上第一次运行（或系统更新后），系统要花约 30 秒编译识别模型，窗口顶部有进度条，之后启动不到 1 秒。
- `scripts/setup_models.sh` 从 QTS 权重重新导出 Core ML 图；`tools/export_onnx.py` 导出 ONNX 图，与 PyTorch 的数值差约 1e-5。
