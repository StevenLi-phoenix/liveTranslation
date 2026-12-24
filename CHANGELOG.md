# Changelog

格式遵循 [Keep a Changelog](https://keepachangelog.com/)。

## [0.1.0] - 2026-12-24

### Added
- 菜单栏 app：⇧⌥T 锁定并翻译当前 app（切走不跟随），按住 ⌥` 看原文，译文按原配色贴在原位。
- 可换词的 QTS Core ML 图：一张图同时跟踪 6 条任意文字，换词不用重新编译。
- 拼句、菜单识别、逐字对白等待、OCR 延迟补偿、静止冻结。
- 移动文字防抖：文字在动时译文与抓到的画面同帧上屏，可关闭。
- 冷启动：打包时预编译模型；首次运行先用 GPU，窗口顶部显示进度。
- `tools/live_record.sh`、`tools/measure_jitter.py`：实机录屏逐帧量抖动。
- 离线初稿 + LLM 精修两级翻译，译文缓存、固定译法、原始响应落盘。
- `--render` 离线渲染与带真值的压力测试。
