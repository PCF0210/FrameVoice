<div align="center">
  <img src="assets/app.png" alt="帧语 FrameVoice" width="112">
  <h1>帧语 · FrameVoice</h1>
  <p><strong>Windows 语音识别字幕软件与字幕工作台</strong></p>
  <p>语音识别 → 时间轴对齐 → 字幕校对 → 翻译 / 逐词对齐 → 剪辑 / 烧录</p>
</div>

帧语面向 Windows 桌面字幕制作场景，整个工作流都在一个应用内完成：用 FFmpeg 在本机完成媒体探测、停顿检测、波形分析与切片，调用 DeepSeek 语音识别生成带近似时间轴的 SRT 字幕和 TXT 文稿，再进入内置编辑台校对文字、拖动时间边界、实时预览画面字幕、翻译、导入多格式字幕、剪辑视频或烧录硬字幕。

> 语音识别与翻译是外部 API 能力，需要自备 API Key；其余编辑、搜索、项目、波形、剪辑与烧录功能均在本机运行。

![帧语主界面预览（演示数据）](docs/screenshot-queue.png)

> 截图中的文件名、进度与金额均为演示数据，不是真实识别结果。

## 目录

- [功能总览](#功能总览)
- [界面预览](#界面预览)
- [快速开始](#快速开始)
- [编辑台与工作流](#编辑台与工作流)
- [字幕格式与时间轴](#字幕格式与时间轴)
- [DeepSeek 语音识别](#deepseek-语音识别)
- [性能与可靠性](#性能与可靠性)
- [隐私与本地数据](#隐私与本地数据)
- [开发、测试与构建](#开发测试与构建)
- [已知限制](#已知限制)
- [English Overview](#english-overview)
- [许可证与第三方组件](#许可证与第三方组件)

## 功能总览

| 模块 | 能力 |
| --- | --- |
| **语音识别与队列** | 拖放或批量导入视频 / 音频；停顿感知分片；DeepSeek ASR 并发识别；断点续传；取消、失败、部分完成与待确认状态。 |
| **字幕编辑台** | 分区式命令栏、虚拟化字幕表格、可拖动上下分割、上下文批量操作、增量撤销 / 重做、查找替换、草稿自动恢复和最近项目。 |
| **预览与时间轴** | 播放原视频 / 音频；在画面上实时叠加当前字幕；四套 ASS 样式与标题安全区参考线；真实峰值 / RMS 波形、语音活动带、1×–256× 缩放和边界拖动。 |
| **质量检查** | 检查时长、阅读速度、空文本、时间重叠、行宽、行数及行首标点；结果按条缓存；`F8` / `Shift+F8` 问题导航；一键修复并可撤销。 |
| **格式与样式** | 导入和导出 SRT、WebVTT、ASS、SSA、LRC、JSON；ASS/SSA 提供经典白字、短视频黄字、电影柔和白字、简约细边四套模板。 |
| **翻译与双语** | 英语、简中、繁中、日语、韩语、法语、德语、西班牙语、俄语；全部或选中字幕；替换原文或保留原文生成双语字幕；批次缓存、去重与断点续译。 |
| **项目与恢复** | 单文件 SQLite `.fvproj` 保存字幕、样式、译文缓存、逐词对齐和关联路径；普通 SRT 模式另有草稿与本地翻译缓存。 |
| **视频工具** | 后台片段剪辑、区间删除并拼接、精确重编码 / 快速流复制、字幕时间重映射；后台硬字幕烧录、实时进度与取消；逐词近似对齐 JSON。 |
| **界面语言** | 简体中文 / English 即时切换，无需重启，保留当前队列和编辑状态。 |
| **性能与隐私** | C++ 原生波形统计、10 ms 声学特征与音节核检测、能量停顿检测、时间轴对齐、逐词对齐、质量指标与搜索索引，多级回退；API Key 使用 Windows DPAPI 加密；日志脱敏；只上传必要音频或用户确认翻译的文字。 |

## 界面预览

| 任务队列（演示） | 队列状态（演示） |
| --- | --- |
| ![任务队列](docs/screenshot-queue.png) | ![队列状态](docs/screenshot-queue-states.png) |

| 设置 | 使用指南 |
| --- | --- |
| ![设置](docs/screenshot-settings.png) | ![使用指南](docs/screenshot-guide.png) |

| 空状态 |
| --- |
| ![空状态](docs/screenshot-empty.png) |

## 快速开始

### 环境要求

- Windows 10 / 11 x64；开发环境为 Python 3.12，项目要求 Python 3.11+（CI 与 `requirements.lock` 覆盖 Python 3.11–3.13）。
- `FFmpeg` 与 `FFprobe` 位于 `PATH`，或通过 `FRAMEVOICE_FFMPEG` / `FRAMEVOICE_FFPROBE` 指定。
- 硬字幕烧录需要 FFmpeg 包含 `ass`（libass）滤镜和 `libx264` 编码器。
- C++ 原生加速（可选，推荐）：需要 Visual Studio Build Tools 的 MSVC x64 C++ 工具链（含 `vcvars64.bat`），再用 `python tools/build_native.py` 编译；未安装或未编译时会自动回退到 NumPy / 纯 Python，不影响程序运行。

### 安装与启动

**方式 A：直接运行打包好的 EXE（推荐普通用户）**

- 本机源码目录已生成可直接运行的 EXE：`dist/帧语/帧语.exe`（当前版本 `0.2.0`，未签名）；同目录另有 `dist/FrameVoice-0.2.0-win-x64.zip` 与 `dist/SHA256SUMS.txt` 供分发与校验。
- GitHub Actions 在每次 `main` 推送后也会自动构建 Windows EXE（Actions → `Windows CI & Release` → Artifacts 下载 `FrameVoice-win-x64-package`）。打 `v*` 标签（如 `git tag v0.2.0 && git push origin v0.2.0`）会自动发布带 zip 与 SHA-256 清单的 GitHub Release。
- 说明：Windows 对未配置 CA 签名证书的 EXE 会显示 SmartScreen 提示；在仓库 Secrets 配置 `CODESIGN_PFX_BASE64` 和 `CODESIGN_PFX_PASSWORD` 后，CI 会自动用 `signtool` 签名并校验时间戳。

**方式 B：源码运行**

```powershell
python -m venv .venv
.venv\Scripts\activate
# 精确锁定版本（可复现）：pip install -r requirements.lock；开发范围约束则装 requirements.txt
python -m pip install -r requirements.lock
python tools/build_native.py   # 可选：编译 C++ 原生扩展，未装 MSVC 会自动回退
python -m framevoice
```

依赖锁定文件 `requirements.lock` 锁定了 `PySide6 / PySide6-Essentials / PySide6-Addons / shiboken6 / numpy` 的精确版本；`requirements.txt` 保留版本范围供开发使用。也可以直接双击 `启动字幕助手.bat`。

### 配置 API Key

任选一种方式：

1. 在应用右上角进入 **设置**，粘贴并保存 DeepSeek API Key；输入默认隐藏。
2. 双击 `配置API密钥.bat`，或运行：

   ```powershell
   python -m framevoice.common.config --save-key
   ```

   同模块还支持 `--status` 查看配置状态、`--clear-key` 清除本机保存的密钥。

3. 设置环境变量 `DEEPSEEK_API_KEY`。环境变量优先级高于本机保存值。

密钥使用 Windows DPAPI 加密后保存到本机 `settings.json`，不会提交到仓库或写入日志。

### 生成第一条字幕

1. 将视频或音频拖入主窗口，或点击选择文件（支持常见视频 / 音频容器）。
2. 设置保存位置、每行字数（10–24）以及是否同时导出 TXT。
3. 点击 **开始识别**。
4. 完成后打开内置编辑器校对，或直接打开生成的 `.srt`。

默认输出到源文件目录。同名文件存在时自动使用 `名称 (2).srt`、`名称 (3).srt`，不会覆盖已有字幕。

## 编辑台与工作流

整体流程：

```text
媒体文件
  └─ FFmpeg 探测 / 静音检测 / 能量包络
       └─ 停顿感知分片 → DeepSeek ASR（并发、检查点、重试）
            └─ 排版 + 全局时间轴对齐 → SRT / TXT
                 └─ 编辑台校对 → 翻译 / 逐词对齐 / 剪辑 / 烧录
```

### 编辑台布局

编辑台按“命令区、预览区、字幕列表、字幕详情、时间轴”分区：

- 顶部命令卡片将 **编辑**（新增、删除、拆分、合并、撤销、重做、查找、导入、修复）与 **字幕工具**（翻译、烧录、逐词对齐、视频剪辑）分开。
- 只有多选字幕时才出现 **批量操作** 栏，可整体移动、延长、缩短或删除选中字幕。
- 右侧列表与字幕文本 / 质量详情可上下拖动，适合长字幕项目。
- 预览区把播放进度、逐帧 / 字幕导航、循环、播完暂停、音量与画面样式分组管理。
- 底部只保留状态、TXT 同步、导出、关闭和保存。

### 常用快捷键

| 快捷键 | 操作 |
| --- | --- |
| `Ctrl+S` | 保存当前 SRT 字幕；若绑定 `.fvproj`，同时保存项目 |
| `Ctrl+Shift+S` | 保存为 `.fvproj` 项目 |
| `Ctrl+Z` / `Ctrl+Y` / `Ctrl+Shift+Z` | 撤销 / 重做 / 重做 |
| `Ctrl+F` | 查找与替换 |
| `Ctrl+E` | 导出为 SRT / VTT / ASS / SSA / LRC / JSON |
| `Ctrl+Space` | 播放 / 暂停 |
| `F8` / `Shift+F8` | 下一个 / 上一个质量问题字幕 |
| `Enter` / `Shift+Enter` | 在文本光标处拆分字幕 / 插入换行 |
| `Ctrl+滚轮` | 缩放时间轴 |
| `Ctrl` / `Shift` + 点击 | 多选字幕，显示上下文批量操作栏 |

### 实时画面字幕预览

预览区在视频画面上叠加当前活动字幕，并使用当前 ASS 模板的主色、描边、阴影、字号与边距。可切换四套样式、隐藏字幕层或显示标题安全区；播放、拖动播放头或修改当前字幕文本时立即更新。

### `.fvproj` 字幕项目

- 使用“打开项目 / 保存项目”管理单文件 SQLite `.fvproj`。
- 保存字幕、预览和导出样式、翻译批次缓存、逐词对齐结果以及 SRT / 媒体关联路径。
- 绑定项目后，字幕编辑、样式切换、翻译批次和对齐结果会自动保存。
- 项目仍可另外保存为普通 SRT / TXT，不绑定特定字幕格式。

### 翻译缓存与双语字幕

- 相同原文按“模型 + 目标语言 + 原文”去重，同一批次内重复文本只请求一次。
- 每个成功批次立即写入 `.fvproj` 或草稿目录中的 `*.translations.json`。
- 后续批次失败、取消或应用关闭后，再次翻译只请求未命中缓存的文本。
- 翻译在后台线程运行并显示进度；取消会等待当前已发出的 HTTP 请求返回并缓存结果，避免丢失已计费译文。

## 字幕格式与时间轴

### 支持格式

| 格式 | 导入 | 导出 | 说明 |
| --- | :---: | :---: | --- |
| SRT | ✓ | ✓ | 主要字幕格式，支持时间码直接编辑和原子保存 |
| WebVTT | ✓ | ✓ | 处理 cue id、时间设置、HTML 实体与基础标签 |
| ASS / SSA | ✓ | ✓ | 读取 Events / Format；导出支持四套样式模板 |
| LRC | ✓ | ✓ | 支持多时间标签、偏移、重复时间双语行和增强时间标签 |
| JSON | ✓ | ✓ | FrameVoice 结构化格式及通用 `cues` 数组 |
| TXT | — | ✓ | 与 SRT 同步生成纯文本稿 |

### 近似时间轴如何生成

DeepSeek ASR 返回整段文字而没有词级时间戳，因此帧语生成的是**近似时间轴**：

1. 全片 8 kHz 单声道 PCM 只经 FFmpeg 解码一次：停顿检测、能量包络、声学特征与 Silero VAD 共用同一份 PCM；分片优先切在停顿位置（无原生扩展时回退 FFmpeg `silencedetect`）。声学特征按媒体路径 + 大小 + 修改时间缓存在系统临时目录（`.fvac`），重跑 / 断点恢复时不再全片解码，缓存上限自动清理。
2. 文本按标点、显示宽度与最大行数排版；时长权重综合口播音节数（中文数字按“一百零五 / 十万 / 二零二四年”等读法展开、儿化合并、轻声 0.65 倍、英文弱读 0.7 倍、英文按音节、缩写逐字母）。
3. 由 C++ 原生扩展计算 10 ms 帧长能量、log-mel 谱通量（起音 onset）、谱平坦度、300–3500 Hz 语音频带能量、语音活动掩码与**音节核（元音峰）**：能量门 + 谱平坦度（≤0.40）剔除宽带噪声，音节核做显著度 / 90 ms 间隔抑制；再从能量包络补充漏检的短停顿、修剪头尾静音。
4. 神经语音活动检测（**Silero VAD**，原生 C++ 推理，权重随包附带约 2.1 MB，MIT 许可，不依赖 onnxruntime）：自带自校准门控 `silero_reliable()`——只有当模型对能量活动谐波帧的认同率 ≥40%（确认真人声而非纯乐音 / 提示音）时才启用；启用后剔除“能量有下凹但模型判定仍在说话”的假停顿，并把“内部不含音节核”的低概率区间补充为高抗噪停顿候选，噪声与背景音乐下仍能捕捉句间停顿。
5. 按句末 / 句中标点强度、停顿深度与**期望停顿长度先验**（句号 380 ms / 逗号 180 ms / 省略 520 ms）用动态规划全局匹配边界与停顿；段内语速允许合理波动但保持整体一致。
6. 未被停顿吸附的句内边界按音节数分位在音节核时间轴上定位（相邻两核中点），优先吸附到两核间语音频带能量最低点（回退 ±90 ms 能量低谷）；下一条字幕起点再吸附到起音 onset 陡升处，减少辅音字“字幕慢半拍”。为每条字幕给出 0–1 置信度（停顿 > 频带低谷 > 音节核 > 低谷 > 插值），可调用 `SilenceAwareAligner.align_with_confidence()` 获取。
7. 成稿前对全片字幕做跨分片阅读节奏整形 `polish_cues`：保证跨分片接缝单调不重叠、尽量保留最小间隔、满足最短停留与 CPS 阅读速度上限并限制在片长范围内。缺少原生扩展或没有音节核时自动退回纯能量启发式。

“逐词对齐”导出 `framevoice-word-alignment-v1` JSON，拉丁语言按词、中日韩文字按单字估算起止时间。它复用同一套能量低谷启发式，不等同于声学强制对齐模型；需要更高精度时应使用真实样本评测或外部强制对齐方案。

## DeepSeek 语音识别

| 项目 | 说明 |
| --- | --- |
| 默认接口 | `POST https://api.deepseek.com/v1/tools/asr` |
| 上传字段 | multipart 中的 `file` |
| 上传格式 | 16 kHz、16-bit、单声道 WAV（接口同时接受 Ogg Opus） |
| 接口限制 | 最大 8 MiB、最长 120 秒 |
| 返回内容 | `request_id`、`text`、`duration_ms`，不含词级时间戳 |
| 并发 | 默认 4，可设置 1–20；只影响同时上传的片段数 |

模型列表、接口细节、价格与账单以 [DeepSeek 首次调用 API](https://api-docs.deepseek.com/zh-cn/) 和官方文档为准。界面金额按配置的刊例价估算，不代表最终账单。

### 替代供应商与本地离线识别

默认仍是 DeepSeek ASR；同时支持另外两种路径（默认参数完全不变）：

1. **OpenAI 兼容的 HTTP 识别接口**（如本地/私有部署的 Speaches、faster-whisper-server 等 `/v1/audio/transcriptions` 兼容服务）：
   - 通过 `FRAMEVOICE_ASR_ENDPOINT` 指定接口地址，设置 `FRAMEVOICE_ASR_OPENAI_COMPAT=1`（或设置 `FRAMEVOICE_ASR_MODEL`）开启兼容模式：请求附带 `model` 字段，响应允许只含 `{"text": "..."}`（`duration_ms` 用本地 WAV 时长回退，`request_id` 自动生成）。
   - 本地服务无需密钥时设置 `FRAMEVOICE_ASR_ALLOW_NO_KEY=1`，将省略 `Authorization` 头并跳过界面 API Key 检查。
   - 代码入口：`request_asr(..., model=..., allow_openai_shape=True, api_key_required=False)`。
2. **本地离线命令行识别（完全离线、不上传任何数据）**：
   - 设置 `FRAMEVOICE_ASR_BACKEND=command` 和 `FRAMEVOICE_LOCAL_ASR_COMMAND`（命令模板中 `{wav}` 会被替换为分段 WAV 路径；不写 `{wav}` 时自动追加到末尾）。
   - 也可在 `JobRequest(asr_backend="command", asr_command=...)` 中传入并随任务检查点持久化。示例（需自行安装 whisper.cpp 或 faster-whisper CLI 并准备模型文件）：
     `set FRAMEVOICE_ASR_BACKEND=command`
     `set FRAMEVOICE_LOCAL_ASR_COMMAND=whisper-cli.exe -m ggml-small.bin -f "{wav}"`
   - 命令输出支持纯文本或含 `text` 字段的 JSON / segments 列表；不使用 shell 执行、不存在命令注入；取消时立即终止子进程；此模式下不需要 API Key。
   - 本地离线识别得到的是片段纯文本（无词级时间戳），时间轴仍由帧语的对齐器计算；本地命令也可自行封装成输出文本的其他离线模型。

### 失败、重试与断点续传

- **自动有限重试**：明确未受理的网络错误、HTTP 408 / 429 / 503，最多 4 次尝试并尊重 `Retry-After`。
- **明确失败**：HTTP 400 / 401 / 402 / 403 / 413 / 422 等不会自动重试，直接显示原因。
- **结果不确定**：读超时、连接中断、HTTP 500 / 502 / 504、非法成功响应或请求在途时进程退出，会标记为 `uncertain`，绝不静默重发。用户确认后才重试，并提示可能再次计费。
- **片段检查点**：每个成功片段立即写入 SQLite；暂停、失败或意外退出后只补未完成片段。
- **SRT / TXT 独立记账**：字幕已保存但 TXT 失败时保留“部分完成”，重试只导出文本，不重复请求 ASR。

## 性能与可靠性

### 原生 C++ 加速与自动回退

| 文件 | 职责 |
| --- | --- |
| `native/waveform_stats.cpp` | 批量 RMS / 真实峰值、能量低谷 / 短停顿检测、流式 PCM 累计器 |
| `native/waveform_builder.cpp` | 多级峰值 / RMS / 语音活动金字塔 |
| `native/waveform_render.cpp` | 时间轴波形 RGBA 像素生成 |
| `native/quality_metrics.cpp` | 字幕质量指标批量计算与字符宽度表 |
| `native/timeline_align.cpp` | 时间轴停顿候选构建、全局动态规划、边界插值与能量低谷吸附 |
| `native/word_align.cpp` | 字幕逐词近似对齐批量计算 |
| `native/acoustic.cpp` | FFT / 梅尔滤波、谱通量、谱平坦度、音节核检测与噪声门控 VAD |
| `native/vad.cpp` | Silero VAD 原生神经网络推理（权重 `framevoice/native/silero_vad.bin`） |
| `native/search.cpp` | 字幕倒排搜索索引、增量更新和候选行筛选 |
| `native/module.cpp` | CPython 模块入口、版本与 ABI 导出 |

应用自动使用以下回退链：

```text
C++ 原生扩展 → NumPy 向量化 → 纯 Python
```

三种实现通过一致性测试保证相同结果。`framevoice_native` 导出 `native_version()` 与 `native_abi()`；Python 加载时校验版本和 `sys.hexversion`，缺失、旧版或 ABI 不匹配时自动使用回退实现。

Windows CI 位于 [`.github/workflows/windows-native.yml`](.github/workflows/windows-native.yml)，**对推送到 `main`、PR、打 `v*` 标签均触发（不再设 `paths` 过滤，Python 业务代码改动同样触发）**：

1. **`native-and-tests`**（Python 3.11 / 3.12 / 3.13 矩阵）：MSVC 编译原生扩展 → `tools/verify_native.py` 校验 ABI → 按 `requirements.lock` 安装锁定依赖 → **运行完整 `pytest` 测试套件** → 上传 Python 3.12 的 `.pyd` 产物。
2. **`package-exe`**（依赖测试全过）：安装锁定依赖与固定版本 PyInstaller（`6.11.1`）→ 编译原生扩展并调用 `tools/build_exe.py --skip-native-build` 打包（内置 FFmpeg、FFprobe、图标与 `silero_vad.bin`）→ 可选 `signtool` 代码签名 → 运行 EXE `--self-check` 全部通过后打包 zip、生成 `SHA256SUMS.txt` 并上传为构建产物。
3. **`release`**（仅当推送 `v*` 标签时）：把 EXE zip 与 `SHA256SUMS.txt` 自动发布到 GitHub Release。

### 运行日志与崩溃报告

除未捕获异常的崩溃报告 `logs/error-YYYYMMDD-HHMMSS.log` 外，应用现在内置结构化运行日志（`framevoice/common/logging_setup.py`）：

- 文件位置：默认 `<用户数据目录>/logs/framevoice.log`（`RotatingFileHandler` 单文件 2 MB、保留 3 个备份，最多约 8 MB，自动滚动不无限膨胀）。
- 覆盖内容：应用启动/退出、任务规划与分片数、识别开始/恢复、分片安全重试延迟、不确定与失败原因分类、最终字幕条数、翻译批次/重试/取消、烧录编码参数/耗时/结果、本地离线识别子进程退出与耗时等。
- 隐私保护：所有日志行经过脱敏格式化器（屏蔽密钥形态、截断超长行），**不记录 API Key、不记录字幕正文原文**；线程内未捕获异常也会写入日志。
- 环境变量控制：`FRAMEVOICE_LOG_LEVEL`（默认 `INFO`，可设 `DEBUG` 排障）、`FRAMEVOICE_LOG_DIR`（自定义目录）、`FRAMEVOICE_DISABLE_LOG=1`（关闭文件日志）、`FRAMEVOICE_LOG_CONSOLE=1`（额外输出 stderr）。日志目录不可写时自动降级为空操作，绝不影响功能。

### 编辑器性能设计

- `QAbstractTableModel + QTableView` 虚拟化字幕表，只绘制可见行；筛选位置使用字典 O(1) 映射。
- 波形金字塔、RGBA 波形层和字幕装饰层分别缓存为 `QPixmap`；播放移动时仅重画播放头与活动字幕。
- 时间轴按可见范围二分裁剪字幕块；波形按缩放级别选择金字塔层级。
- 搜索使用 C++ 倒排索引；文本编辑只增量更新发生变化的一行。
- 撤销栈只记录变化的连续区间；连续输入自动合并。
- 波形按文件路径、大小、修改时间缓存为 `.fvwave`，按 LRU 清理。
- 烧录、剪辑、翻译在后台线程运行，带进度、取消和主线程结果应用；运行期间锁定编辑区，避免数据竞争。

## 隐私与本地数据

### 数据发送范围

- **语音识别**：只上传 FFmpeg 切出的 WAV 音频片段，不上传视频画面、完整视频或源文件名；上传文件名固定为 `chunk_0001.wav` 这类通用名称。
- **字幕翻译**：只有在用户主动确认翻译后才发送所选字幕文字；不会上传视频或音频。默认使用 DeepSeek 的 OpenAI 兼容接口：
  - Base URL：`https://api.deepseek.com`
  - 请求路径：`/chat/completions`（完整地址 `https://api.deepseek.com/chat/completions`）
  - 默认模型：`deepseek-flash`（当前对应 DeepSeek-V4.1-Flash-1214）
  - 可选模型：`deepseek-v4-pro`；翻译弹窗中可直接切换
  - 可通过 `FRAMEVOICE_TRANSLATION_ENDPOINT` 和 `FRAMEVOICE_TRANSLATION_MODEL` 覆盖地址与模型。
- 翻译请求消耗 API 额度：高层 `translate_cues` 默认最多 **2 次安全自动重试**（指数退避），但**只对确定未产生结果的 HTTP 429（限流，尊重 `Retry-After`）、HTTP 503（繁忙）和连接未建立**错误重试；超时、HTTP 500/502/504 结果不确定、HTTP 400/401 明确拒绝或响应校验失败一律不自动重发。单次 `request_translations` 默认仍为单次尝试（可用 `max_retries` 参数控制）。

### API Key 与本地文件

- API Key 使用 Windows DPAPI 加密保存到本机 `settings.json`；环境变量 `DEEPSEEK_API_KEY` 优先。
- 日志、错误消息和翻译请求异常会对密钥形态进行脱敏。
- 数据目录优先级：`FRAMEVOICE_DATA_DIR` → `%APPDATA%\FrameVoice` → `%LOCALAPPDATA%\FrameVoice` → 项目内 `.userdata`。
- 临时 WAV 位于系统临时目录，正常结束、失败或取消后清理；崩溃遗留由下次启动清理。
- `.fvproj`、编辑器草稿、`*.translations.json` 包含字幕正文、译文或对齐结果，只应保存在可信本机位置。这些文件不包含 API Key，但不要连同整个用户数据目录公开分享。
- `.venv/`、`.userdata/`、`var/`、`build/`、`dist/`、`release/`、`*.pyd` 等已被 `.gitignore` 忽略。

### 环境变量

| 变量 | 用途 |
| --- | --- |
| `DEEPSEEK_API_KEY` | 覆盖本机保存的 API Key |
| `FRAMEVOICE_DATA_DIR` | 指定本机用户数据目录 |
| `FRAMEVOICE_FFMPEG` / `FRAMEVOICE_FFPROBE` | 指定 FFmpeg / FFprobe 路径 |
| `FRAMEVOICE_ASR_ENDPOINT` | 覆盖 ASR 地址，主要用于本地测试、代理或 OpenAI 兼容服务 |
| `FRAMEVOICE_ASR_OPENAI_COMPAT` | 设为 `1` 时启用 OpenAI `/v1/audio/transcriptions` 兼容响应解析 |
| `FRAMEVOICE_ASR_MODEL` | 指定 HTTP ASR 的模型字段（设置后自动开启兼容响应解析并随 multipart 上传） |
| `FRAMEVOICE_ASR_ALLOW_NO_KEY` | 设为 `1` 时允许免密 ASR（用于本地服务，省略 `Authorization` 头） |
| `FRAMEVOICE_ASR_BACKEND` | `http`（默认）或 `command`（本地命令行离线识别） |
| `FRAMEVOICE_LOCAL_ASR_COMMAND` | 本地离线识别命令模板（`{wav}` 为分段音频路径占位符） |
| `FRAMEVOICE_LOG_LEVEL` / `FRAMEVOICE_LOG_DIR` / `FRAMEVOICE_DISABLE_LOG` | 运行日志级别 / 目录 / 关闭开关 |
| `FRAMEVOICE_TRANSLATION_ENDPOINT` | 覆盖 OpenAI 兼容翻译接口的完整请求地址 |
| `FRAMEVOICE_TRANSLATION_MODEL` | 覆盖翻译模型名称 |

## 开发、测试与构建

### 运行测试

```powershell
python -m venv .venv
.venv\Scripts\activate
python -m pip install -r requirements-dev.txt
python -m pytest
```

测试使用本地假 ASR / 翻译服务与真实 FFmpeg 合成素材，不调用真实 DeepSeek 计费接口。覆盖媒体探测、分片、波形、时间轴、字幕格式导入导出、质量检查、检查点恢复、`.fvproj`、翻译缓存、后台任务、编辑器交互、双语界面、Windows 图标及原生一致性。

### 工具脚本

| 命令 / 脚本 | 用途 |
| --- | --- |
| `python tools/build_native.py` | 使用本机 MSVC Build Tools 编译原生扩展 |
| `python tools/verify_native.py` | 校验产物版本、ABI、导出接口并生成 SHA-256 元数据 |
| `python tools/build_exe.py` | 使用 PyInstaller 构建 Windows 单文件夹 EXE（支持 `--skip-native-build`、`--no-clean`） |
| `python tools/evaluate_timeline.py` | 根据参考 JSON 评估字幕时间轴误差 |
| `python tools/evaluate_tts_acoustic.py` | 真实 TTS 发音 + BGM/噪声/回声声学基准；`--external-dir` 评测外部人工标注目录 |
| `python tools/export_silero_weights.py` | 从官方 `silero_vad.onnx` 重新导出 `silero_vad.bin` 权重（`tools/silero_reference.py` 为 numpy 参考校验） |
| `python tools/render_previews.py` | 重新生成 `docs/` 界面预览 |
| `python tools/make_icon.py` | 生成 `assets/app.png` 与 `assets/app.ico` 图标 |
| `python tools/make_tts_sample.py` | 生成合成语音烟测素材 |
| `python tools/asr_smoke.py` | 可选真实 DeepSeek ASR 烟测；仅在显式配置时可能计费 |

### 项目结构

```text
FrameVoice/
├─ framevoice/
│  ├─ __init__.py / __main__.py    应用元数据、单实例、图标、启动清理
│  ├─ common/
│  │  ├─ config.py                 settings.json 与 Windows DPAPI 密钥
│  │  ├─ constants.py              格式、并发与价格常量
│  │  ├─ i18n.py                   中英文界面与动态提示本地化
│  │  ├─ paths.py                  源码态 / 冻结态资源路径
│  │  ├─ recent_projects.py        最近项目存储
│  │  └─ security.py               DPAPI 与日志脱敏
│  ├─ core/
│  │  ├─ asr.py                    ASR 请求（DeepSeek / OpenAI 兼容 / 本地命令后端）与失败分类
│  │  ├─ media.py                  FFmpeg 探测、静音、分片、WAV、波形缓存
│  │  ├─ subtitles.py              分句、换行、SRT / TXT
│  │  ├─ subtitle_formats.py       多格式导入导出与 ASS 模板
│  │  ├─ subtitle_edit.py          编辑、质量缓存、增量历史、草稿
│  │  ├─ subtitle_search.py        C++ / Python 倒排搜索索引
│  │  ├─ subtitle_project.py       .fvproj SQLite 项目格式
│  │  ├─ translation.py            分批翻译、缓存、取消与响应校验
│  │  ├─ word_align.py             能量低谷逐词近似对齐
│  │  ├─ subtitle_burn.py          FFmpeg libass 硬字幕烧录
│  │  ├─ video_edit.py             视频剪辑与字幕时间重映射
│  │  ├─ ffmpeg_task.py            可取消 FFmpeg 进度执行器
│  │  ├─ timeline.py               加权 / 静音感知时间轴
│  │  ├─ checkpoints.py            SQLite 检查点与恢复
│  │  └─ pipeline.py               识别流水线、并发、重试、原子落盘
│  ├─ native/                      原生扩展加载与版本约定
│  └─ ui/
│     ├─ main_window.py            主窗口、任务队列与交互逻辑（PipelineWorker 等在 main_components.py）
│     ├─ subtitle_editor.py        编辑台核心逻辑与工具动作（组合各编辑子模块）
│     ├─ editor_layout.py          编辑台分区布局 Mixin
│     ├─ editor_preview.py         视频实时字幕预览叠加层
│     ├─ editor_timeline.py        波形时间轴组件与后台波形加载
│     ├─ editor_dialogs.py         查找替换与导出选项对话框
│     ├─ async_task.py             后台线程与进度 / 取消 / 缓存信号
│     ├─ subtitle_table.py         虚拟化表格模型
│     ├─ subtitle_tools_dialog.py  烧录 / 翻译选项
│     ├─ video_clip_dialog.py      剪辑选项
│     ├─ dialogs.py / widgets.py / theme.py
├─ native/                         C++ 扩展分模块源码
├─ tests/                          自动化测试与本地假接口
├─ tools/                          构建、校验、评测与烟测
├─ .github/workflows/              Windows CI（原生编译 + 全量 pytest + EXE 打包 + 自检/SHA256 + 标签发布）
├─ assets/                         应用图标与第三方许可证
├─ docs/                           界面预览与时间轴参考模板
└─ LICENSE / NOTICE / README.md
```

## 已知限制

- **对齐仍是近似结果**：字幕时间轴与逐词对齐基于声学停顿、音节核、起音与神经 VAD 启发式估计，不等同于强制对齐（CTC/声学模型词边界），不提供卡拉 OK 逐字高亮或逐词置信度；跨分片接缝与阅读速度后处理只保证显示节奏，不改善发音定位精度。
- **翻译重试与取消边界**：`translate_cues` 只对 429 / 503 / 连接未建立自动重试；超时与 HTTP 500/502/504 因可能已计费而仍不自动重发，需人工确认。传入 `cancel_event` 后，等待响应和读取响应期间通常可在约 50ms 内中断调用方并关闭已建立的连接，但若服务端已开始处理，已发出的单次请求在服务端侧仍可能已计费；已完成批次仍写入缓存。
- **硬字幕烧录**：默认重新编码为 H.264（libx264）/ AAC，需要 FFmpeg 带 libass 与 libx264；可通过 `burn_subtitles(..., video_codec=..., preset=..., crf=..., audio_codec=..., copy_audio=True)` 调整编码参数或直接复制音轨，但**烧录字幕画面必须重编码视频流**，不支持逐条动画样式。
- **不能擦除源视频原有硬字幕**：烧录只叠加当前字幕工程并导出新文件，无法移除已经烧进画面的旧字幕。
- **视频预览与本地离线识别**：预览依赖 QtMultimedia 与系统媒体后端；本地 `command` 离线识别依赖外部命令行工具及其模型文件（仓库不内置大型 ASR 模型），识别速度和质量取决于所选本地工具。
- **识别与翻译质量**：真实素材、噪声、口音和标点会直接影响结果，应在发布前抽样复核；纯 HTTP 模式默认 DeepSeek，断网且无本地后端时无法完成识别。
- **代码签名**：CI 与本地构建默认产出未签名 EXE（Windows SmartScreen 可能提示）；只有配置代码签名证书 Secrets 后 CI 才会自动签名，发布前请自行验证。

## English Overview

**FrameVoice** is a Windows speech-recognition subtitle application and subtitle workbench. It combines local FFmpeg media processing with DeepSeek ASR, then lets users review and finish subtitles in a desktop editor.

- **Recognition queue**: pause-aware chunking, resumable SQLite checkpoints, bounded retries, explicit confirmation for uncertain billable requests, and independent SRT / TXT handling.
- **Subtitle workbench**: virtualized table, incremental undo/redo, search and quality filters, F8 issue navigation, multi-format import/export, real-time on-video subtitle preview, waveform timeline, zoom, and draggable cue boundaries.
- **Translation and alignment**: resumable batch translation cache, bilingual output, strict response validation, approximate word/character timing JSON, hard-subtitle burn-in, and background video trimming with progress and cancellation.
- **Projects and recovery**: portable SQLite `.fvproj` projects persist cues, styles, translation cache and alignment results; SRT drafts and local translation cache support crash recovery.
- **Chinese / English UI**: switch language in Settings and apply immediately without restarting or losing queued work.
- **Native acceleration**: C++ waveform statistics, energy-pause detection, waveform rendering, quality metrics, global DP timeline alignment, word alignment and inverted search index, with NumPy and pure-Python fallbacks plus Windows MSVC ABI verification CI.
- **Privacy**: API keys are protected with Windows DPAPI; ASR uploads only extracted audio chunks; translation uploads only user-confirmed subtitle text; logs and errors are redacted.

For commands, architecture, privacy boundaries and limitations, see the Chinese sections above; identifiers, module names and CLI commands are language-neutral.

## 许可证与第三方组件

本项目源码采用 **Apache License 2.0** 授权，完整条款见 [`LICENSE`](LICENSE)，版权与归属声明见 [`NOTICE`](NOTICE)。

Copyright © 2026 PCF0210.

在遵守许可证条款的前提下，你可以使用、修改、分发本项目源码，包括商业用途；分发时需保留版权与许可声明，并遵守专利授权、修改说明和 NOTICE 要求。

FFmpeg、PySide6 / Qt 等第三方组件遵循各自许可证，声明与文本见 [`assets/licenses/THIRD_PARTY_NOTICES.md`](assets/licenses/THIRD_PARTY_NOTICES.md) 及同目录文件。Apache License 2.0 不替代这些第三方许可。
