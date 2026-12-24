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

# 测试、CI 与发版

- **桌面版**：在 `desktop/` 里 `uv sync`、`uv run ruff check src tests`、`uv run pytest -q`，几秒跑完，不需要屏幕，不调用翻译接口。**macOS 版**：`swift test`。
- **CI 覆盖什么**：PR 和推 `main` 都跑。macOS 只测核心层并验证能打包；Windows 和 Linux 另外打开测试窗口做实机自检。真实翻译接口、带显卡的 Windows、真实 Wayland 桌面不在覆盖范围内。
- **Windows 自检偶尔会红**：开头几帧来不及贴译文，`selftest-windows-x64` 产物的 `report.json` 里 `leftover` 合计超过 6.4 就判失败，机器慢时容易超。`problems` 为空且只有 `leftover` 超限时重跑一次；重跑仍失败，再拿改动前的提交对照。合并前确认三个平台都是绿的。
- **发版**：推 `main` 不会发版。推 `v*` 标签会触发 CI 建一个 Release 草稿，正文取自 `CHANGELOG.md` 里同版本号的一节；macOS 签名包由 `scripts/release_macos.sh` 在本机生成，传上去后再手动发布。标签只在准备发版时打。
- **`models-v1` 这个 Release 不能删**，`scripts/fetch_models.py` 从它下载模型并校验 SHA-256。
- **仓库里跟踪了几个 `.pyc`**，跑完测试工作区会变脏。提交时按文件名 `git add`，不要 `git add -A` 或 `git commit -a`。

改翻译请求的代码时守住两条：

- 同一段文字不重复付费。读超时、504 / 524、返回 200 但内容不对，都可能已经计费，不自动重发；只有明确没被受理的请求（例如 429、连不上）才退避重试。
- 迟到的译文只能写回发出请求时的那个窗口和目标语言。
