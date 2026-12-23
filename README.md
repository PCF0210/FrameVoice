# 帧语 · FrameVoice

**帧语（FrameVoice）是一款面向 Windows 的语音识别字幕软件**：把视频或音频里的语音识别成文字，自动生成带近似时间轴的 SRT 字幕和 TXT 文稿。

关键词：语音识别 · 视频转字幕 · 音频转文字 · Speech Recognition · ASR · Subtitle Generator

![帧语主界面预览（演示数据）](docs/screenshot-queue.png)

> 截图中的文件名、进度和费用为界面预览用的演示数据，不是真实识别结果。

## 功能

- **视频 / 音频导入**：拖放或批量选择文件，支持 MP4、MOV、MKV、AVI、WebM、MP3、WAV、M4A、FLAC 等常见格式。
- **智能分片**：FFmpeg 本地提取音频并检测停顿，在停顿处优先切分；目标约 12 秒、最长 24 秒一片。
- **DeepSeek 语音识别**：默认 4 路并发（可调 1–20），自动检测中文、粤语、英语、日语、韩语等语种。
- **字幕排版与轻量能量对齐**：按显示宽度换行，每条最多两行；利用停顿修剪头尾静音，并结合音频能量包络把字幕边界吸附到换气 / 弱停顿低点。
- **任务队列**：展示等待、分析、识别进度、已暂停、已完成、部分完成、待确认和失败状态。
- **内置字幕编辑器**：生成字幕后可直接在软件内修改字幕文本与起止时间码；在字幕文本框按 Enter 会在光标处自动拆成相邻两条字幕（播放头在条目内时按播放头定时间，否则按文字比例估算），Shift+Enter 插入换行；支持新增、删除、按钮拆分、与下一条合并、查找替换、撤销 / 重做，并可同步更新 TXT 文稿。
- **搜索框、质量筛选与原生索引**：字幕列表上方可按文本实时搜索、切换区分大小写，并按“有质量问题 / 仅错误 / 仅警告”筛选；搜索使用 C++ 倒排索引并在行号不变时增量更新单行，未编译原生扩展时自动回退到同语义的 Python 倒排索引。筛选视图与编辑、时间轴、批量操作之间保持正确的源字幕行号映射。
- **中文 / English 双语界面**：设置中提供“界面语言 / Interface language”选项，支持简体中文与 English；保存后主窗口、任务卡、设置、用户指南、字幕编辑器、烧录/翻译/剪辑对话框及动态操作状态立即切换，无需重启，并保留当前队列、字幕编辑内容和检查点。语言偏好持久化保存在本机 `settings.json` 的 `ui_language` 字段，首次启动默认简体中文。
- **增量撤销 / 重做**：编辑历史只记录发生变化的连续字幕区间与行号，不再为每一步保存整份字幕列表；连续文本输入在短时间窗口内合并为一次撤销，插入、删除、合并、拆分、一键修复、导入、替换和翻译均可撤销。
- **多选批量操作**：表格支持 Ctrl / Shift 多选，可对选中字幕整体前移 / 后移 50 ms、批量延长 / 缩短 50 ms 或批量删除，并自动限制在相邻字幕边界和视频时长内。
- **手动打字幕（不调用 ASR）**：普通视频 / 音频加入队列后可直接点击“手动打字幕”，无需 API Key、不上传音频、不计费；在空字幕编辑器中按播放位置新增字幕并导出 SRT / TXT。
- **多格式导入**：工具栏“导入字幕…”支持 SRT、WebVTT、ASS、SSA、LRC 与 JSON；自动处理 VTT 标签/实体、ASS/SSA `Format` 列与换行转义、LRC 多时间标签/偏移/重复时间双语行，导入后可继续编辑、翻译、对齐或烧录，并可用 Ctrl+Z 撤销替换。
- **字幕质量实时检查、导航与一键修复**：实时提示显示时间过短 / 过长、阅读速度过快、单行超宽、超过两行、行首标点、空文本与时间重叠；质量结果按条签名缓存并增量维护错误/警告摘要，输入或修改时间时只重算受影响条及相邻条。`F8` / `Shift+F8`（或“下一问题 / 上一问题”按钮）可在有问题的字幕间循环定位，自动清除阻挡目标的搜索/筛选。“一键修复”可自动删除空字幕、修复行首标点、重排换行、修复重叠、延长过短/过快字幕并拆分超长字幕，支持 Ctrl+Z 撤销。
- **最近项目**：手动打字幕与识别保存的字幕项目记录到本机最近列表，顶部“最近项目”菜单可重新打开继续编辑；源文件或字幕丢失时自动清理失效记录。
- **编辑器草稿自动恢复**：修改后定时把未保存内容写入本机草稿；程序意外退出后再次打开同一条字幕可恢复草稿，正常保存或明确放弃修改后自动清理草稿。
- **视频预览与全宽时间轴联动**：内嵌播放器播放原视频或音频；顶部为预览与字幕列表，底部全宽时间轴显示真实峰值 + RMS 波形、语音活动带、字幕块和播放头。点击字幕行或时间轴可跳转预览，活动字幕、播放头与列表实时同步；拖动字幕块两端手柄可微调起止时间。
- **视频画面实时字幕预览**：在当前视频预览画面上叠加活动字幕，按四种 ASS 模板实时绘制字体、主色、描边、阴影和位置边距；可随时切换样式、关闭叠加层或显示标题安全区参考线。播放、拖动播放头或编辑当前字幕文本时只更新活动字幕，不重新生成整帧视频。
- **时间轴缩放拉条**：底部时间轴支持拉条缩放（1×–256×）和横向滚动条平移，也可用 Ctrl+滚轮缩放、滚轮平移，放大后毫秒级拖动字幕边界更方便。
- **双层 QPixmap 时间轴缓存**：波形层与字幕装饰层分别缓存；字幕块、选中手柄和时间标签只在视窗、选中状态或字幕变化时重建，播放移动时仅叠加当前字幕高亮与播放头，减少每帧文字排版和块绘制。
- **流式波形解码与缓存**：QProcess 边解码边按块累计 RMS/峰值，不在内存保存完整 PCM；缓存按文件路径、大小、修改时间校验并自动清理过期/超额文件，长视频打开不阻塞界面，再次打开同一视频通常近乎即时。
- **播放辅助工具**：支持 0.5×–2× 倍速、上一条/下一条字幕、逐帧前后移动（约 33 ms）、循环当前选中字幕、播到选中字幕末尾自动暂停以及音量调节。
- **多格式导出与样式模板**：编辑器“导出为…”（Ctrl+E）支持 SRT、WebVTT（.vtt）、ASS、SSA、LRC、JSON；ASS/SSA 内置“经典白字黑边”“短视频醒目黄字”“电影柔和白字”“简约细边字幕”四套样式模板，可设置字体、字号、颜色、描边、阴影和边距。
- **`.fvproj` 字幕工作项目**：编辑器“打开项目 / 保存项目”（Ctrl+Shift+S）使用单文件 SQLite `.fvproj`，持久化字幕、当前预览/导出样式、翻译批次缓存、逐词对齐结果及关联路径；事务写入避免中断留下半份项目。绑定项目后编辑、样式变化、翻译批次与对齐结果会自动保存，仍可另外导出普通 SRT / TXT。
- **虚拟化表格与原生加速**：字幕列表采用 QAbstractTableModel + QTableView 虚拟化模型，按二分查找只绘制可见范围；波形多级峰值/RMS/活动金字塔与 RGBA 像素层由 C++ 生成并缓存为 QPixmap，二进制 .fvwave 缓存按 LRU 清理；C++ 流式 PCM 累计器、能量低谷检测、批量质量指标、字幕倒排搜索索引与 NumPy/Python 回退结果一致（源码位于 native/waveform_stats.cpp、waveform_render.cpp、waveform_builder.cpp、quality_metrics.cpp、search.cpp、module.cpp，tools/build_native.py 构建）。
- **原生版本管理与 Windows CI**：扩展导出 `native_version()` 与编译期 `native_abi()`，Python 加载时校验版本及 `sys.hexversion`，不匹配自动回退；`.github/workflows/windows-native.yml` 在 Windows 上按 Python 3.11 / 3.12 / 3.13 自动用 MSVC 编译、运行 `tools/verify_native.py` 校验 `.pyd` 后缀、ABI、版本与导出接口，并上传各版本 `.pyd` 和 SHA-256 元数据产物。
- **后台视频剪辑**：编辑器“视频剪辑…”支持按入点/出点导出视频片段，或删除中间区间并拼接剩余视频；可选精确重编码或快速流复制，并能同步裁切、重映射和导出对应 SRT 字幕。剪辑在后台线程运行，保持界面可响应，显示实时百分比并支持取消与临时输出清理。
- **后台硬字幕烧录**：编辑器“烧录字幕…”可把当前字幕与内置 ASS 样式永久写入新视频（FFmpeg libass、H.264 / AAC、MP4 faststart）；通过 FFmpeg `-progress` 实时显示进度并支持取消，使用临时 ASS 与临时输出后原子替换目标，原视频和字幕工程不被修改。
- **可续传字幕翻译与双语字幕**：编辑器“翻译字幕…”支持英语、简中、繁中、日语、韩语、法语、德语、西班牙语和俄语，可翻译全部或仅选中字幕，可选保留原文生成双语字幕。翻译在后台线程运行，显示进度并可取消；相同原文按模型/目标语言/原文去重并写入本地批次缓存，每次成功批次立即持久化。任一批次失败不应用半成品字幕且不自动重试，但可选择重试时只请求未完成文本，避免重复 API 费用。
- **逐词近似对齐 JSON**：编辑器“逐词对齐…”复用音频能量包络与低谷检测，为拉丁词及中日韩单字估算起止时间并导出 `framevoice-word-alignment-v1` JSON；该功能明确标记为启发式近似对齐，不等同于声学强制对齐模型。
- **断点续传**：每个成功片段立即写入本机 SQLite；暂停、失败或意外退出后只补未完成片段，已成功片段不重复请求。
- **结果不确定保护**：请求已发出但结果未知时标记为 uncertain，不会自动重发；必须由用户确认，并提示可能再次计费。
- **SRT / TXT 独立记账**：字幕写好但 TXT 导出失败时保留“部分完成”状态，重试只导出文本，不再次调用 ASR。
- **本机隐私保护**：API Key 使用 Windows DPAPI 加密保存，不写入日志；只上传切出的音频片段，不上传视频画面或源文件名。

## 界面预览

| 空状态 | 设置 |
| --- | --- |
| ![空状态](docs/screenshot-empty.png) | ![设置](docs/screenshot-settings.png) |

| 队列状态（演示） | 使用指南 |
| --- | --- |
| ![队列状态](docs/screenshot-queue-states.png) | ![使用指南](docs/screenshot-guide.png) |

## 快速开始

### 环境要求

- Windows 10 / 11 x64
- Python 3.10+（开发环境为 Python 3.12）
- FFmpeg 与 FFprobe 在 `PATH` 中，或用 `FRAMEVOICE_FFMPEG` / `FRAMEVOICE_FFPROBE` 指定路径

### 安装与启动

```powershell
python -m venv .venv
.venv\Scripts\activate
python -m pip install -r requirements.txt
python -m framevoice
```

也可以双击 `启动字幕助手.bat`。脚本会优先使用项目中的 `.venv`，缺少 PySide6 时会尝试安装依赖。

### 配置 API Key

任选一种方式：

1. 打开软件右上角“设置”，粘贴并保存 DeepSeek API Key（界面默认隐藏输入）。
2. 双击 `配置API密钥.bat`，或运行：

   ```powershell
   python -m framevoice.common.config --save-key
   ```

3. 设置环境变量 `DEEPSEEK_API_KEY`（优先级高于本机保存值）。

API Key 只应保存在本机，不要提交到 Git、发给他人或粘贴到公开 Issue 中。

### 生成字幕

1. 把视频或音频拖入窗口。
2. 选择保存位置、每行字数（10–24）以及是否同时导出 TXT。
3. 点击“开始识别”。
4. 完成后打开生成的 `.srt` 文件。

默认输出到源文件所在目录。目标已存在时不会覆盖，而是自动使用 `原名 (2).srt`、`原名 (3).srt` 等名称。

## DeepSeek 语音识别接口

| 项目 | 说明 |
| --- | --- |
| 接口 | `POST https://api.deepseek.com/v1/tools/asr` |
| 上传字段 | multipart 中的 `file` |
| 音频格式 | 16-bit PCM WAV 或 Ogg Opus；本软件上传 16 kHz 单声道 16-bit WAV |
| 接口限制 | 最大 8 MiB、最长 120 秒 |
| 返回内容 | `request_id`、`text`、`duration_ms`，不含词级时间戳 |
| 并发 | 软件默认 4，可设置 1–20 |

接口细节可能调整，请以 DeepSeek 官方文档和账单为准。

### 失败与重试

- 自动有限重试（最多 4 次尝试）：明确未受理的网络失败、HTTP 408 / 429 / 503，退避并尊重 `Retry-After`。
- 明确失败不自动重试：400 / 401 / 402 / 403 / 413 / 422 等，界面显示中文原因。
- 结果不确定：读取超时、连接中断、HTTP 500 / 502 / 504、成功状态但响应非法或请求在途时进程退出。此类片段不会静默重发，需要用户确认后才重试，重试可能再次计费。

## 时间轴说明

DeepSeek ASR 返回整片文字而没有词级时间戳，因此帧语生成的是**近似时间轴**：

1. FFmpeg `silencedetect` 检测停顿（默认 -35 dB、至少 0.28 秒）。
2. 分片边界优先落在停顿中点。
3. 文本按标点和显示宽度分行、合并为字幕条。
4. 利用片内停顿修剪片头片尾静音，在有声时间轴上按口播权重分配时间；遇到长停顿时可拆细字幕条并留白。
5. 轻量增强：额外用 FFmpeg 解码 8 kHz PCM，按 20 ms 帧计算 RMS 能量包络；若连续语音中的预测边界附近存在明显能量低谷（换气或弱停顿），将边界吸附到真实音频位置。该步骤不需要额外模型，分析失败会自动退回原有停顿 + 权重算法。

它适合快速得到可用的 SRT，但不等同于逐字强制对齐。对时间精度要求高的场景，请自行用真实样本评测。

## 测试与开发工具

```powershell
python -m pytest
```

测试覆盖媒体探测与分片、字幕排版、时间轴、检查点、真实 FFmpeg 处理、本地假 ASR 端到端流程、硬杀子进程恢复、界面状态和 Windows 图标设置等。

其他工具：

- `tools/evaluate_timeline.py`：根据参考 JSON 评估 SRT 时间轴误差。
- `tools/render_previews.py`：重新生成 `docs/` 下的界面预览图。
- `tools/build_exe.py`：使用 PyInstaller 构建 Windows 单文件夹 EXE（需要本机 FFmpeg / FFprobe 与 PyInstaller）。
- `tools/asr_smoke.py`：可选的 DeepSeek 真实接口烟测；会发起可能计费的请求，没有配置 Key 时不会发送请求。
- `tools/make_tts_sample.py`：生成烟测用的合成语音样本。

## 项目结构

```text
├─ framevoice/              桌面应用包
│  ├─ __init__.py           应用名称与版本
│  ├─ __main__.py           入口、单实例、图标与启动清理
│  ├─ common/               公共基础设施
│  │  ├─ config.py          设置与 Windows DPAPI 密钥存取
│  │  ├─ constants.py       扩展名、并发与价格常量
│  │  ├─ i18n.py           中英文界面字典、控件树即时重绘与核心提示本地化
│  │  ├─ paths.py           源码态 / 冻结态资源路径
│  │  ├─ recent_projects.py 最近字幕项目本机存储
│  │  └─ security.py        DPAPI 与日志脱敏
│  ├─ core/                 核心识别逻辑
│  │  ├─ asr.py             DeepSeek ASR 请求、校验与失败分类
│  │  ├─ media.py           FFmpeg 探测、静音检测、分片与 WAV 校验
│  │  ├─ subtitles.py       分句、换行、SRT/TXT 格式
│  │  ├─ subtitle_formats.py VTT / ASS / SSA / LRC / JSON 导出与样式模板
│  │  ├─ subtitle_edit.py   SRT 解析、时间码编辑、拆分、合并、替换与原子保存
│  │  ├─ subtitle_project.py `.fvproj` SQLite 项目文件、完整快照与翻译缓存表
│  │  ├─ subtitle_search.py 字幕 C++ / Python 倒排搜索索引
│  │  ├─ subtitle_burn.py  FFmpeg libass 硬字幕烧录
│  │  ├─ ffmpeg_task.py    可取消/带进度的 FFmpeg 子进程执行器
│  │  ├─ translation.py   分批字幕翻译、去重缓存、续传与响应校验
│  │  ├─ word_align.py    能量低谷逐词近似对齐与 JSON 导出
│  │  ├─ video_edit.py      视频片段导出、删除区间拼接与字幕时间重映射
│  │  ├─ timeline.py        加权与静音感知时间轴
│  │  ├─ checkpoints.py     SQLite 检查点、attempts、artifacts、恢复
│  │  └─ pipeline.py        单文件流水线、并发、重试、原子落盘
│  └─ ui/                   桌面界面
│     ├─ main_window.py     主窗口、任务队列、工作线程
│     ├─ dialogs.py         设置、使用指南与确认框
│     ├─ subtitle_editor.py 内置字幕编辑器、视频预览与时间轴联动
│     ├─ async_task.py     编辑器后台线程、进度/取消/缓存信号桥接
│     ├─ subtitle_tools_dialog.py 烧录与翻译选项对话框
│     ├─ subtitle_table.py  QAbstractTableModel + QTableView 虚拟化字幕表格
│     ├─ video_clip_dialog.py 简单视频剪辑入点/出点设置对话框
│     ├─ widgets.py         自绘控件、任务卡片与 Toast
│     └─ theme.py           颜色、字体与 QSS 主题
├─ tests/                   自动化测试与本地假 ASR 服务
├─ tools/                   评测、预览、打包与烟测工具
├─ native/                  C++ 扩展源码：波形统计 / RGBA 渲染 / 流式累计 / 质量指标 / 搜索索引 / 版本与模块入口
├─ tools/verify_native.py   校验构建产物的 .pyd、Python ABI、版本和导出接口
├─ .github/workflows/       Windows 原生扩展构建、校验与产物上传 CI
├─ assets/                  应用图标与第三方许可证
├─ docs/                    当前界面预览与时间轴参考模板
├─ 启动字幕助手.bat
├─ 配置API密钥.bat
└─ requirements.txt / requirements-dev.txt
```

内部 Python 包名、应用标识、环境变量前缀、数据目录名与产品名称统一使用 **帧语 · FrameVoice / `framevoice`**。

## 隐私与本地数据

- 只有切出的音频片段会发送给 DeepSeek，视频画面、完整视频与源文件名不会上传；上传文件名固定为 `chunk_0001.wav` 这类通用名称。
- 只有主动点击“翻译字幕…”并确认后，所选字幕**文字**才会发送到当前配置的 OpenAI 兼容 Chat Completions 接口（默认 `https://api.deepseek.com/chat/completions`，模型 `deepseek-chat`）；不会上传视频或音频。该请求使用现有 API Key 并产生相应额度消耗。
- API Key 使用 Windows DPAPI 加密后保存在本机设置文件中，日志与报错经过脱敏。
- 临时 WAV 位于系统临时目录，正常结束、失败或取消后即删除；崩溃遗留由下次启动清理。
- 本地数据目录按顺序选择：`FRAMEVOICE_DATA_DIR` → `%APPDATA%\FrameVoice` → `%LOCALAPPDATA%\FrameVoice` → 项目内 `.userdata`。
- `.userdata/`、`var/`、`.venv/`、`build/`、`dist/`、`release/` 等本地目录均被 `.gitignore` 忽略，不应提交到仓库。
- 任何能使用当前 Windows 会话的人或程序仍可能使用已保存的密钥，请不要分享 `settings.json`。

## 已知限制

- 时间轴与“逐词对齐”导出的词级时间均为近似值，不提供声学强制对齐精度、画面内逐字高亮或卡拉 OK 效果。
- 硬字幕烧录需要本机 FFmpeg 带 `ass`（libass）滤镜与 `libx264` 编码器，会重新编码整段视频；输出固定为 H.264 / AAC，不含逐条自定义动画样式。
- 翻译质量取决于所配置接口与模型；为避免重复计费，翻译请求失败后不会自动重试，需用户确认后再操作。
- 取消翻译会停止后续批次；已经发出的当前 HTTP 请求会等待返回并把结果写入缓存，避免已计费译文丢失。
- `.fvproj` 与编辑器草稿包含字幕正文、译文缓存和对齐结果，只应保存在可信本机位置，不要连同 API Key 或整个用户数据目录公开分享。
- 普通 SRT 编辑模式也会在编辑器草稿目录保存 `*.translations.json` 批次缓存，使关闭后重开仍能复用已付费译文；缓存不包含 API Key，可随时删除该文件清理。
- 视频预览依赖 QtMultimedia 及系统媒体后端对相应容器 / 编码的支持；无法预览的格式仍可使用字幕编辑器和时间轴定位。
- 不支持擦除或修改源视频中原先已经烧录的硬字幕；烧录功能只把当前字幕工程叠加导出为新视频。
- 真实视频的最终字幕质量应结合具体素材、噪声、口音和标点习惯进行评估。
- 本仓库只包含源码与文档；发布前请按目标环境自行构建并验证 EXE。

## 许可证

本项目源码采用 **Apache License 2.0** 授权，完整条款见根目录 [`LICENSE`](LICENSE)。

Copyright © 2026 PCF0210.

你可以在遵守许可证条款的前提下使用、修改、分发本项目源码，包括商业用途；分发时需保留版权与许可声明，并遵守其中的专利授权、修改说明和 NOTICE 等要求。

## 第三方组件

FFmpeg、PySide6 / Qt 等第三方组件仍遵循各自许可证，其声明与许可证文本见 [`assets/licenses/THIRD_PARTY_NOTICES.md`](assets/licenses/THIRD_PARTY_NOTICES.md) 及同目录文件；Apache License 2.0 不替代这些第三方许可。

