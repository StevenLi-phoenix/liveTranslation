<p align="center"><img src="docs/before-after.jpg" width="800" alt="左：原画面；右：译文贴在原位，跟着对话框移动、跟着标题旋转"></p>

# 实时翻译

macOS 菜单栏工具。把当前窗口里的外文换成译文，贴在原来的位置，用原来的配色。游戏、软件、视频、图片里的字都行，不注入进程、不改文件。

| 按键 | 作用 |
|---|---|
| ⇧⌥T | 翻译当前 app / 关闭 |
| 按住 ⌥` | 看原文 |

## 和常见的 OCR 翻译工具有什么不同

- **译文跟着字走，不抖**：对话框移动、标题缩放旋转，译文同步变换。M4 Pro 实机录屏测得文字移动时上屏 53 fps（同一窗口不开翻译 57 fps），译文相对对话框的帧间抖动中位 0.2 px、最大 0.6 px。
- **按句子翻译**：折行的字幕先拼成整句，竖排菜单保持独立。逐字打出的对白等停稳再翻。
- **不添乱**：代码、命令、路径和已经是中文的内容原样保留，只替换真正需要翻译的文字。
- **先快后好**：系统离线翻译先出初稿；填了接口的话，大模型带着同屏上下文精修后替换。同一句第二次出现直接用缓存。
- **静止画面几乎不耗电**：文字所在区域的像素没变就不推理。

## 工作原理

```
抓窗口 60 fps ─┬─ 每帧 ───────→ 像素配准（约 1 ms）──→ 位置 ─┐
               ├─ 图块流 ─────→ QTS（约 10 ms 一块）─→ 纠偏 ─┼─→ 与同一帧画面一起上屏
               └─ 画面变了 ──→ Vision OCR（约 100 ms）→ 拼句 ─→ 离线初稿 ─→ LLM 精修
```

逐帧定位用 QTS（`qts-query-text-spotting`）。上游把词表编译进模型，换词要重新转换；`tools/export_qts.py` 把与词有关的量全部改成输入，一张图随时换词，与原模型的数值差 2e-6。

## 构建

需要 macOS 26、Apple 芯片、Xcode、uv。

```bash
scripts/setup_models.sh   # 一次性，生成 Models/
scripts/build_app.sh      # 输出 dist/LiveTranslation.app
```

首次开启要在“系统设置 → 隐私与安全性 → 屏幕录制”里允许。离线语言包在“系统设置 → 通用 → 语言与地区 → 翻译语言”下载。

大模型精修（可选，任意 OpenAI 兼容接口）在设置里填；开启时锁定当前 app，只有它的文字会发给该接口；切到别的 app 不会跟过去。也可以从环境变量存进钥匙串：

```bash
dist/LiveTranslation.app/Contents/MacOS/LiveTranslation --store-key MY_KEY --llm-base https://…/v1 --llm-model 模型名
```

## 开发

```bash
swift test
.build/release/LiveTranslation --render in.png --out out.png                                     # 单张图片
.build/release/LiveTranslation --render in.mp4 --out out.mp4 --duration 10 --dump dump.json   # 离线跑整条链路，不需要屏幕录制权限
tools/make_testclip.py clip.mp4 && tools/score_testclip.py clip.mp4.json dump.json            # 压力测试与误差
swiftc -O -o /tmp/ltsource tools/testsource.swift && tools/live_record.sh /tmp/ltsource rec.mov  # 实机录屏
# 只收目标窗口与译文两者的画面，不抢焦点：open -n -g dist/LiveTranslation.app --args --start-pid <pid> --app-name 游戏名 --record out.mov --seconds 20
tools/count_frames.py rec.mov; tools/measure_jitter.py rec.mov sheet.jpg 60                     # 真实帧率与抖动
log stream --predicate 'subsystem == "local.livetranslation"'
```

`Sources/LiveCore` 只依赖 Foundation；移植到其他平台时替换 `Sources/LiveTranslation` 里的抓屏、OCR、浮层。

## 已知限制

- 少于 4 个字母（中日韩 3 个字）的短词没有 QTS 纠偏，只靠像素配准和 OCR。
- 文字移动时画面延后约 0.05 秒，换来译文和画面同步；动作游戏可在设置里关掉“移动文字防抖”。
- 在一台机器上第一次运行（或系统更新后），系统要花约 30 秒编译识别模型，窗口顶部有进度条；之后启动不到 1 秒。`build_app.sh` 会提前做掉这一步。
- 艺术字和低于 9 px 的小字取决于系统 OCR 能否认出。
