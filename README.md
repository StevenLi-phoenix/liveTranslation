<p align="center"><img src="docs/hero.jpg" width="800" alt="左：英文游戏的操作说明；右：同一画面，文字换成中文，手柄按键图标原样保留"></p>

# 实时翻译

玩没有中文的游戏、用没有中文的软件时，按一个键，屏幕上的外文就换成中文，贴在原来的位置、沿用原来的颜色。不用等汉化补丁，不注入进程，不改任何文件。

*Live translation overlay for games and apps on Windows, Linux and macOS. It reads the screen, translates whole sentences, and paints the result back in place — even while the text moves. Targets: Chinese (Simplified/Traditional), English, Japanese, Korean.*

## 下载

到 [Releases](../../releases/latest) 下载，解压就能用。

| 系统 | 文件 | 说明 |
|---|---|---|
| Windows 10 / 11 | `LiveTranslation-windows-x64.zip` | 运行 `LiveTranslation.exe`。没有买代码签名证书，SmartScreen 会拦一次，点“更多信息 → 仍要运行” |
| Linux x64 | `LiveTranslation-linux-x64.tar.gz` | 直接运行，或用 `install.sh` 加进应用菜单 |
| macOS 26，Apple 芯片 | `LiveTranslation-macos-arm64.zip` | 首次要在“隐私与安全性 → 屏幕录制”里允许 |

| | Windows / Linux | macOS |
|---|---|---|
| 翻译当前窗口 / 关闭 | Alt+Shift+T | ⇧⌥T |
| 按住看原文 | Alt+Q | ⌥` |

**翻译服务**：Windows / Linux 版要在设置里填一个 OpenAI 兼容接口，云端的，或本机 [Ollama](https://ollama.com)（有一键按钮，不联网、不要钱）。macOS 版自带系统离线翻译，接口可选，填了译文更好。

屏幕上的文字只会发给你填的那个接口，而且只有开启时锁定的那个窗口，切到别的窗口不会跟过去。API Key 存在系统密钥库里。

## 和常见的 OCR 翻译工具有什么不同

- **译文跟着字走，不抖**：对话框移动、标题缩放旋转，译文同步变换。
- **按句子翻译**：折行的字幕先拼成整句，竖排菜单保持独立，逐字打出的对白等停稳再翻。同屏文字一起作为语境，人名前后一致。
- **不添乱**：代码、路径、已经是中文的内容、手柄按键图标都原样保留。
- **省**：同一句第二次出现直接用缓存；画面没变就不识别、不推理。

## 已知限制

- 独占全屏的游戏盖不上去，请改成“无边框窗口”。
- Linux 的 Wayland 桌面只支持经 XWayland 运行的程序，Steam / Proton 游戏大多属于这类；原生 Wayland 窗口不允许别的程序抓取和覆盖。
- 艺术字和太小的字可能认错；角色名偶尔会被当成普通单词翻掉，可以在“固定译法”里指定。
- 文字移动时画面延后约 0.05 秒，换来译文和画面同步。动作游戏可以关掉“移动文字防抖”。
- 有反作弊的联机游戏：本工具只读屏幕、另开一个透明窗口，不碰游戏进程，但各家规则不同，请自行判断。

## 验证情况

每次提交都会在 GitHub 的 Windows Server 2025、Ubuntu 22.04 和 macOS 26 机器上构建；前两个还会打开测试窗口，真抓取、真贴字，连拍 8 张截屏核对译文。这些机器只有 4 个虚拟核、没有显卡，译文要一两秒才出来；普通电脑会快得多。

还没在这些环境上实测：Windows 10、带显卡的 Windows（DirectML）、真实 Wayland 桌面。遇到问题请带上日志提 issue：Windows 在 `%LOCALAPPDATA%\LiveTranslation\app.log`，Linux 在 `~/.local/share/LiveTranslation/app.log`。

## 工作原理

```
抓窗口 60 fps ─┬─ 每帧 ───────→ 像素配准 ───────→ 位置 ─┐
               ├─ 小图块连续推理 → QTS 按字符串找回文字 ─→ 纠偏 ─┼→ 和同一帧画面一起上屏
               └─ 画面变了 ───→ OCR → 拼句 → 翻译 ─────────┘
```

QTS 是一个 560 万参数的文字定位模型：给它一串字，它在画面里找出这串字现在的四个角。`tools/` 里的导出脚本把查询词改成模型输入，随时换词，不用重新转换。

| | macOS | Windows / Linux |
|---|---|---|
| 代码 | `Sources/`，Swift | `desktop/`，Python + Qt |
| 抓窗口 | ScreenCaptureKit | Windows Graphics Capture / XComposite |
| OCR | 系统 Vision | PP-OCRv6（随包自带，离线） |
| QTS | Core ML，神经引擎 | ONNX，启动时在 DirectML 和 CPU 里选快的 |

拼句、跟踪这些规则两边各有一份实现，共用 `fixtures/core_cases.json` 里的用例，改一边必须两边都过。

## 从源码构建

```bash
python3 scripts/fetch_models.py          # 下载模型，按当前系统自动选

# macOS：需要 Xcode 26
swift test && scripts/build_app.sh       # 输出 dist/LiveTranslation.app

# Windows / Linux：需要 uv
cd desktop && uv sync
uv run pytest
uv run livetranslation                   # 直接运行
uv run livetranslation --selftest out    # 开测试窗口走完整条链路，截图和数据写进 out/
uv run pyinstaller packaging/livetranslation.spec
```

macOS 版的离线渲染、实机录屏和抖动测量，以及测试、CI 与发版的注意事项，见 [docs/development.md](docs/development.md)。

## 许可与致谢

代码 [MIT](LICENSE)，第三方组件见 [THIRD_PARTY.md](THIRD_PARTY.md)。头图画面来自 StarkadAL 的 [REPLACED 试玩实况](https://www.youtube.com/watch?v=XBpVf3HZ2Kg)（CC BY，叠加了译文），游戏版权归其开发商与发行商。程序由 Claude Opus 5.6（Anthropic）编写；QTS 由 Claude Fable 5.2 和 Gemini 设计训练。
