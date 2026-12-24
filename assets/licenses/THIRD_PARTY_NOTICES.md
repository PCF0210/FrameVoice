# 第三方组件声明（随帧语发布包附带）

本文件不是法律意见。正式分发前请由分发者确认许可证义务是否全部满足，或咨询专业人士。

## FFmpeg / FFprobe

- 构建：`FFmpeg 9.0.2-full_build-www.gyan.dev`（Windows x64 静态构建，来自 <https://www.gyan.dev/ffmpeg/builds/>）
- 许可：**GNU General Public License v3（GPL v3）**，见 `FFmpeg-LICENSE.txt`
- 构建 README：`FFmpeg-README.txt`（含构建版本与对应源码 commit）
- 对应源码：<https://github.com/FFmpeg/FFmpeg/commit/946fcce07b>（以构建 README 记载为准）
- 使用方式：帧语仅以独立子进程调用 `ffmpeg.exe` / `ffprobe.exe`，未修改 FFmpeg 二进制，未将 FFmpeg 库链接进帧语代码。
- 再分发时需遵守 GPL v3（包括提供对应源码 / 书面要约、保留许可证与声明等）；如不希望承担 GPL 分发义务，可改用符合自身分发策略的 FFmpeg 构建并重新评估。

## PySide6 / Qt for Python / Qt

- 版本：`PySide6 6.11.1`（含 Essentials / Addons，来自 PyPI 官方 wheel）
- 许可：`LGPL-3.0-only OR GPL-2.0-only OR GPL-3.0-only`；Qt 亦提供商业许可。见 `PySide6-METADATA.txt`、`LGPL-3.0.txt`、`Qt-Commercial-LicenseRef.txt`。
- 项目主页：<https://pyside.org>；Qt 授权说明：<https://www.qt.io/licensing/>
- 使用方式：通过 Python 绑定使用 Qt 库；如按 LGPL 选项分发，需遵守 LGPL v3 的相关义务（保留声明、允许替换库、提供相应源码等）。

## 其他 Python 依赖

- 运行时主要依赖 PySide6；其余核心功能使用 Python 标准库与 FFmpeg 子进程。
- 测试 / 打包开发依赖：pytest、Pillow、PyInstaller 等，仅用于开发与构建，不随用户运行包提供（PyInstaller 的引导程序按其许可证随打包产物附带）。

## Silero VAD（语音活动检测模型）

- 来源：<https://github.com/snakers4/silero-vad>
- 版权：`Copyright (c) 2020-present Silero Team`
- 许可：**MIT License**
- 使用方式：从官方 `silero_vad.onnx` 提取模型权重保存为 `framevoice/native/silero_vad.bin`，由帧语原生 C++ 扩展直接执行前向推理，不依赖 onnxruntime。权重与推理代码随应用一并分发，按 MIT License 保留以下声明与许可全文：

```text
MIT License

Copyright (c) 2020-present Silero Team

Permission is hereby granted, free of charge, to any person obtaining a copy
of this software and associated documentation files (the "Software"), to deal
in the Software without restriction, including without limitation the rights
to use, copy, modify, merge, publish, distribute, sublicense, and/or sell
copies of the Software, and to permit persons to whom the Software is
furnished to do so, subject to the following conditions:

The above copyright notice and this permission notice shall be included in all
copies or substantial portions of the Software.

THE SOFTWARE IS PROVIDED "AS IS", WITHOUT WARRANTY OF ANY KIND, EXPRESS OR
IMPLIED, INCLUDING BUT NOT LIMITED TO THE WARRANTIES OF MERCHANTABILITY,
FITNESS FOR A PARTICULAR PURPOSE AND NONINFRINGEMENT. IN NO EVENT SHALL THE
AUTHORS OR COPYRIGHT HOLDERS BE LIABLE FOR ANY CLAIM, DAMAGES OR OTHER
LIABILITY, WHETHER IN AN ACTION OF CONTRACT, TORT OR OTHERWISE, ARISING FROM,
OUT OF OR IN CONNECTION WITH THE SOFTWARE OR THE USE OR OTHER DEALINGS IN THE
SOFTWARE.
```
