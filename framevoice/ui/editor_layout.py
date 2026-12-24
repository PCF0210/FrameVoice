"""字幕编辑台 UI 布局构建 Mixin（主对话框 / 预览面板 / 编辑面板）。"""

from __future__ import annotations

from .editor_preview import SubtitlePreviewOverlay
from .editor_timeline import CueTextEdit, SubtitleTimelineWidget, WaveformWorker

import os
import math
import bisect
import json
import time
from array import array
from pathlib import Path

from PySide6.QtCore import QEvent, QItemSelectionModel, QObject, QProcess, QRect, QRectF, Qt, QTimer, QUrl, Signal
from PySide6.QtGui import QBrush, QColor, QFont, QFontMetrics, QImage, QKeySequence, QPainter, QPen, QPixmap, QShortcut, QTextCursor
from PySide6.QtWidgets import (
    QAbstractItemView,
    QApplication,
    QCheckBox,
    QComboBox,
    QDialog,
    QFileDialog,
    QFormLayout,
    QFrame,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QLineEdit,
    QMessageBox,
    QPlainTextEdit,
    QProgressBar,
    QPushButton,
    QScrollBar,
    QSizePolicy,
    QSlider,
    QSplitter,
    QVBoxLayout,
    QWidget,
)

try:
    from PySide6.QtMultimedia import QAudioOutput, QMediaPlayer
    from PySide6.QtMultimediaWidgets import QVideoWidget

    _MEDIA_AVAILABLE = True
except Exception:  # pragma: no cover - 缺少 QtMultimedia 时仍可编辑字幕
    QAudioOutput = QMediaPlayer = QVideoWidget = None  # type: ignore[assignment]
    _MEDIA_AVAILABLE = False

from ..common.config import SettingsStore, get_data_dir
from ..common.i18n import (
    localize_autofix_action,
    localize_core_error,
    localize_issue_message,
    register_translation,
    retranslate_widget_tree,
    tr,
)
from ..common.security import redact_text
from ..core.subtitle_edit import (
    SubtitleEditError,
    SubtitleHistory,
    SubtitleQualityCache,
    auto_fix_subtitles,
    check_subtitle_quality,
    delete_editor_draft,
    draft_file_path,
    format_timecode,
    insert_cue_at,
    load_editor_draft,
    merge_cues,
    parse_srt,
    parse_timecode,
    resize_cues,
    save_srt_file,
    save_editor_draft,
    shift_cues,
    split_cue,
    split_cue_at_text,
)
from ..core.subtitle_search import SubtitleSearchIndex
from ..core.subtitle_burn import burn_subtitles
from ..core.subtitle_formats import (
    EXPORT_FORMATS,
    STYLE_BY_ID,
    STYLE_TEMPLATES,
    export_subtitle_file,
    load_subtitle_file,
)
from ..core.subtitle_project import ProjectSnapshot, SubtitleProjectError, load_project_snapshot, save_project_snapshot
from ..core.translation import TranslationCache, TranslationCancelled, TranslationError, get_translation_model, translate_cues
from ..core.word_align import align_cues_words, save_word_alignment, word_alignment_payload
from ..core.subtitles import Cue, format_srt_time
from ..core.media import (
    EnergyEnvelope,
    EnergyEnvelopeBuilder,
    MediaError,
    analyze_energy_envelope,
    energy_envelope_from_pcm,
    load_waveform_cache,
    save_waveform_cache,
)
from ..core import media as media_core
from ..core.video_edit import edit_video
from .dialogs import ask_confirm, show_warning
from .subtitle_table import SubtitleTableModel, SubtitleTableView
from .subtitle_tools_dialog import BurnSubtitleDialog, TranslateDialog
from .video_clip_dialog import VideoClipDialog
from .async_task import BackgroundTask


_EDITOR_STATIC_EN = {
    "正在分析音频波形…": "Analyzing audio waveform…",
    "暂无字幕 · 点击上方“新字幕”添加": "No subtitles yet · Click “New subtitle” above to add one",
    "查找与替换": "Find and replace",
    "查找与替换字幕文本": "Find and replace subtitle text",
    "要查找的文字（区分大小写）": "Text to find (case-sensitive)",
    "替换为……留空表示删除": "Replace with… leave blank to delete",
    "查找": "Find",
    "替换": "Replace",
    "支持跨多条字幕“全部替换”；可用撤销（Ctrl+Z）恢复。": "Replace All works across multiple subtitles; use Undo (Ctrl+Z) to restore.",
    "查找下一个": "Find next",
    "替换当前": "Replace current",
    "全部替换": "Replace all",
    "关闭": "Close",
    "导出字幕": "Export subtitles",
    "导出字幕为其他格式": "Export subtitles in another format",
    "字幕格式": "Subtitle format",
    "ASS / SSA 样式": "ASS / SSA style",
    "浏览…": "Browse…",
    "导出到": "Export to",
    "VTT 适用于网页与播放器；ASS/SSA 支持字体、颜色、描边和位置模板；LRC 可用于歌词或时间标签。": "VTT is suited to the web and players; ASS/SSA supports fonts, colours, outlines and placement templates; LRC is useful for lyrics or time tags.",
    "取消": "Cancel",
    "导出": "Export",
    "SRT / VTT / LRC / JSON 不使用 ASS 样式模板。": "SRT / VTT / LRC / JSON do not use ASS style templates.",
    "字幕文件": "Subtitle file",
    "导出字幕到": "Export subtitles to",
    "字幕编辑器": "Subtitle editor",
    "未知": "Unknown",
    "无法读取字幕文件：": "Could not read subtitle file: ",
    "发现未保存的字幕草稿": "Unsaved subtitle draft found",
    "丢弃草稿": "Discard draft",
    "恢复草稿": "Restore draft",
    "已恢复上次未保存的草稿，请检查后按 Ctrl+S 保存": "Recovered the last unsaved draft; review it and press Ctrl+S to save",
    "还没有字幕，点击“新字幕”开始编辑": "No subtitles yet; click “New subtitle” to start editing",
    "＋ 新字幕": "+ New subtitle",
    "在当前播放位置附近的空隙插入一条字幕": "Insert a subtitle in a gap near the current playback position",
    "删除": "Delete",
    "在播放处拆分": "Split at playhead",
    "与下一条合并": "Merge with next",
    "撤销": "Undo",
    "重做": "Redo",
    "查找替换": "Find / replace",
    "导入字幕…": "Import subtitles…",
    "导入已有 SRT 字幕到当前编辑器继续校对，可用 Ctrl+Z 撤销": "Import an SRT, VTT, ASS/SSA, LRC or JSON subtitle into this editor; undo with Ctrl+Z",
    "一键修复": "Auto-fix",
    "自动修复空字幕、行首标点、超宽换行、时间重叠、过短/过长与阅读速度问题（可撤销）": "Automatically fix empty cues, leading punctuation, overwide lines, overlaps, durations and reading speed (undoable)",
    "同步更新 TXT 稿（如存在）": "Also update TXT transcript (if present)",
    "勾选后，保存字幕时同步导出或更新同名 TXT 文稿。": "When checked, saving subtitles also exports or updates the matching TXT transcript.",
    "批量操作": "Bulk actions",
    "整体前移 50ms": "Shift all -50 ms",
    "整体后移 50ms": "Shift all +50 ms",
    "延长 50ms": "Extend +50 ms",
    "缩短 50ms": "Shorten -50 ms",
    "删除所选": "Delete selected",
    "在表格中按住 Ctrl 或 Shift 可多选字幕，再执行批量操作": "Hold Ctrl or Shift in the table to select multiple subtitles, then apply a bulk action",
    "Ctrl / Shift 多选": "Ctrl / Shift multi-select",
    "字幕工具": "Subtitle tools",
    "逐词对齐…": "Word alignment…",
    "结合音频能量低谷估算每个词 / 汉字的起止时间，并导出逐词 JSON（近似对齐）": "Estimate start/end times for each word or CJK character from audio energy valleys and export word-level JSON (approximate alignment)",
    "翻译字幕…": "Translate subtitles…",
    "调用已配置的 API 将字幕翻译为其他语言，可生成双语字幕（可撤销）": "Use the configured API to translate subtitles into another language, optionally producing bilingual subtitles (undoable)",
    "烧录字幕…": "Burn subtitles…",
    "把当前字幕与样式永久烧录进视频画面，导出新的 MP4（不修改源视频）": "Permanently render the current subtitles and style into a new MP4 (the source video is not modified)",
    "逐词对齐为音频启发式估算 · 原文件不会被覆盖": "Word alignment uses audio heuristics · Source files are never overwritten",
    "字幕时间轴与音频波形（拖动两端手柄微调边界）": "Subtitle timeline and audio waveform (drag either handle to fine-tune boundaries)",
    "缩放": "Zoom",
    "拖动拉条放大 / 缩小时间轴，放大后拖动下方滑条平移（也支持 Ctrl+滚轮）": "Drag the slider to zoom the timeline; pan with the bar below when zoomed in (Ctrl+wheel also works)",
    "缩放 1.0× · 全长": "Zoom 1.0× · Full length",
    "适应全长": "Fit full length",
    "恢复显示完整时长": "Show the full duration again",
    "拖动平移放大后的时间轴范围": "Drag to pan the zoomed timeline",
    "视频剪辑…": "Trim video…",
    "按入点/出点导出视频片段，或删除中间区间并拼接，可同步裁切字幕": "Export an in/out clip or delete a middle range and join the remainder, with matching subtitle remapping",
    "导出为…": "Export as…",
    "导出为 VTT / ASS / SSA / LRC / JSON / SRT（Ctrl+E）": "Export as VTT / ASS / SSA / LRC / JSON / SRT (Ctrl+E)",
    "保存字幕": "Save subtitles",
    "保存修改到原 SRT 文件（Ctrl+S）": "Save changes to the original SRT file (Ctrl+S)",
    "♪\n音频文件\n播放音频并与字幕时间轴同步": "♪\nAudio file\nPlay audio in sync with the subtitle timeline",
    "视频预览已暂停\n（测试 / 无媒体模式）": "Video preview paused\n(test / no-media mode)",
    "当前环境缺少 QtMultimedia\n仍可使用字幕编辑与时间轴": "QtMultimedia is unavailable\nSubtitle editing and the timeline still work",
    "视频预览": "Video preview",
    "没有可用的媒体路径，仅编辑字幕": "No media path available; subtitle editing only",
    "▶ 播放": "▶ Play",
    "◀ 上一条": "◀ Previous",
    "下一条 ▶": "Next ▶",
    "◀ 帧": "◀ Frame",
    "帧 ▶": "Frame ▶",
    "跳到上一条字幕开头": "Jump to the start of the previous subtitle",
    "跳到下一条字幕开头": "Jump to the start of the next subtitle",
    "后退约 1 帧（33 ms）": "Step back about 1 frame (33 ms)",
    "前进约 1 帧（33 ms）": "Step forward about 1 frame (33 ms)",
    "播放速度": "Playback speed",
    "循环本条": "Loop this cue",
    "循环播放当前选中的字幕时间段": "Loop the time range of the selected subtitle",
    "播完本条暂停": "Pause after this cue",
    "播放到当前选中字幕的结束时间时自动暂停": "Pause automatically at the selected subtitle's end time",
    "音量": "Volume",
    "点击字幕跳转预览 · 下方全宽时间轴显示音频波形，可拖动字幕边界 · Ctrl+Space 播放/暂停": "Click a subtitle to seek the preview · The full-width timeline below shows the waveform and draggable cue boundaries · Ctrl+Space play/pause",
    "字幕列表": "Subtitle list",
    "搜索字幕文本…": "Search subtitle text…",
    "实时搜索字幕文本；索引仅在本机内存中，不联网": "Search subtitle text live; the index stays in local memory and never uses the network",
    "区分大小写": "Match case",
    "全部字幕": "All subtitles",
    "有质量问题": "With quality issues",
    "仅错误": "Errors only",
    "仅警告": "Warnings only",
    "按实时质量检查结果筛选字幕": "Filter subtitles by live quality-check results",
    "选中字幕文本（Enter 在光标处拆分，Shift+Enter 换行）": "Selected subtitle text (Enter splits at cursor; Shift+Enter inserts a line break)",
    "在上方列表选择一条字幕，然后在这里编辑文本……": "Select a subtitle in the list above, then edit its text here…",
    "提示：双击“开始 / 结束”修改时间码；Ctrl / Shift 可多选；拖动时间轴手柄微调边界。": "Tip: double-click Start / End to edit timecodes; use Ctrl / Shift to multi-select; drag timeline handles to fine-tune boundaries.",
    "质量检查：全部通过 ✓": "Quality check: all passed ✓",
    "当前条：格式正常": "Current cue: format OK",
    "错误：": "Error: ",
    "建议：": "Suggestion: ",
    "SRT 字幕 (*.srt);;所有文件 (*)": "SRT subtitles (*.srt);;All files (*)",
    "导入已有字幕": "Import existing subtitles",
    "导入字幕": "Import subtitles",
    "导入替换": "Import and replace",
    "导入「": "Importing “",
    "」将替换当前编辑器中的 ": "” will replace the ",
    " 条字幕。\n导入后可用 Ctrl+Z 撤销，是否继续？": " subtitles currently in the editor.\nYou can undo with Ctrl+Z after importing. Continue?",
    "未保存的修改": "Unsaved changes",
    "字幕有尚未保存的修改，确定放弃并关闭吗？": "Subtitles have unsaved changes. Discard them and close?",
    "放弃修改": "Discard changes",
    "继续编辑": "Keep editing",
}
for _zh, _en in _EDITOR_STATIC_EN.items():
    register_translation(_zh, _en)


class EditorLayoutMixin:
        def _build_ui(self, *, is_video: bool, enable_media: bool) -> None:
            root = QVBoxLayout(self)
            root.setContentsMargins(18, 12, 18, 12)
            root.setSpacing(8)

            header = QHBoxLayout()
            header.setSpacing(10)
            title = QLabel("字幕编辑器")
            title.setObjectName("dialogTitle")
            header.addWidget(title)
            file_label = QLabel(self.srt_path.name)
            file_label.setProperty("_fv_no_i18n", True)
            file_label.setObjectName("editorFileLabel")
            file_label.setToolTip(str(self.srt_path))
            header.addWidget(file_label)
            self.btn_open_project = QPushButton(tr("打开项目", "Open project"))
            self.btn_open_project.setProperty("class", "editorHeaderTool")
            self.btn_open_project.setCursor(Qt.CursorShape.PointingHandCursor)
            self.btn_open_project.setToolTip(tr("打开 .fvproj 项目文件并恢复字幕、样式、翻译缓存与对齐结果", "Open a .fvproj project and restore subtitles, style, translation cache and alignment"))
            self.btn_open_project.clicked.connect(self._open_project_dialog)
            header.addWidget(self.btn_open_project)
            self.btn_save_project = QPushButton(tr("保存项目", "Save project"))
            self.btn_save_project.setProperty("class", "editorHeaderTool")
            self.btn_save_project.setCursor(Qt.CursorShape.PointingHandCursor)
            self.btn_save_project.setToolTip(tr("保存为 .fvproj 项目文件（Ctrl+Shift+S）", "Save as a .fvproj project file (Ctrl+Shift+S)"))
            self.btn_save_project.clicked.connect(self._save_project_dialog)
            header.addWidget(self.btn_save_project)
            header.addStretch(1)
            self.count_label = QLabel()
            self.count_label.setObjectName("editorCountLabel")
            header.addWidget(self.count_label)
            root.addLayout(header)

            command_card = QFrame()
            command_card.setObjectName("editorCommandCard")
            command_layout = QVBoxLayout(command_card)
            command_layout.setContentsMargins(10, 7, 10, 7)
            command_layout.setSpacing(6)

            def add_separator(layout: QHBoxLayout) -> None:
                line = QFrame()
                line.setObjectName("editorToolbarSep")
                line.setFrameShape(QFrame.Shape.VLine)
                line.setFixedHeight(20)
                layout.addWidget(line)

            toolbar = QHBoxLayout()
            toolbar.setSpacing(5)
            edit_group = QLabel(tr("编辑", "Edit"))
            edit_group.setObjectName("editorGroupLabel")
            toolbar.addWidget(edit_group)
            self.btn_add = QPushButton("＋ 新字幕")
            self.btn_add.setToolTip("在当前播放位置附近的空隙插入一条字幕")
            self.btn_delete = QPushButton("删除")
            self.btn_split = QPushButton("在播放处拆分")
            self.btn_merge = QPushButton("与下一条合并")
            self.btn_undo = QPushButton("撤销")
            self.btn_redo = QPushButton("重做")
            self.btn_find = QPushButton("查找替换")
            self.btn_import = QPushButton("导入字幕…")
            self.btn_import.setToolTip("导入已有 SRT 字幕到当前编辑器继续校对，可用 Ctrl+Z 撤销")
            self.btn_fix = QPushButton("一键修复")
            self.btn_fix.setToolTip("自动修复空字幕、行首标点、超宽换行、时间重叠、过短/过长与阅读速度问题（可撤销）")
            self.btn_delete.setProperty("role", "danger")
            for btn in (self.btn_add, self.btn_delete, self.btn_split, self.btn_merge):
                btn.setProperty("class", "editorTool")
                btn.setCursor(Qt.CursorShape.PointingHandCursor)
                toolbar.addWidget(btn)
            add_separator(toolbar)
            for btn in (self.btn_undo, self.btn_redo):
                btn.setProperty("class", "editorTool")
                btn.setCursor(Qt.CursorShape.PointingHandCursor)
                toolbar.addWidget(btn)
            add_separator(toolbar)
            for btn in (self.btn_find, self.btn_import, self.btn_fix):
                btn.setProperty("class", "editorTool")
                btn.setCursor(Qt.CursorShape.PointingHandCursor)
                toolbar.addWidget(btn)
            toolbar.addStretch(1)
            command_layout.addLayout(toolbar)

            self.batch_bar = QFrame()
            self.batch_bar.setObjectName("editorBatchBar")
            batch_row = QHBoxLayout(self.batch_bar)
            batch_row.setContentsMargins(10, 5, 10, 5)
            batch_row.setSpacing(5)
            batch_label = QLabel("批量操作")
            batch_label.setObjectName("editorGroupLabel")
            batch_row.addWidget(batch_label)
            self.batch_count_label = QLabel()
            self.batch_count_label.setObjectName("editorHint")
            batch_row.addWidget(self.batch_count_label)
            add_separator(batch_row)
            self.btn_batch_left = QPushButton("整体前移 50ms")
            self.btn_batch_right = QPushButton("整体后移 50ms")
            self.btn_extend = QPushButton("延长 50ms")
            self.btn_shrink = QPushButton("缩短 50ms")
            self.btn_batch_delete = QPushButton("删除所选")
            for btn in (self.btn_batch_left, self.btn_batch_right, self.btn_extend, self.btn_shrink, self.btn_batch_delete):
                btn.setProperty("class", "editorTool")
                btn.setCursor(Qt.CursorShape.PointingHandCursor)
                btn.setToolTip("在表格中按住 Ctrl 或 Shift 可多选字幕，再执行批量操作")
                batch_row.addWidget(btn)
            batch_row.addStretch(1)
            self.batch_bar.setVisible(False)

            tool_row = QHBoxLayout()
            tool_row.setSpacing(5)
            tool_label = QLabel("字幕工具")
            tool_label.setObjectName("editorGroupLabel")
            tool_row.addWidget(tool_label)
            self.btn_word_align = QPushButton("逐词对齐…")
            self.btn_word_align.setToolTip("结合音频能量低谷估算每个词 / 汉字的起止时间，并导出逐词 JSON（近似对齐）")
            self.btn_translate = QPushButton("翻译字幕…")
            self.btn_translate.setToolTip("调用已配置的 API 将字幕翻译为其他语言，可生成双语字幕（可撤销）")
            self.btn_burn = QPushButton("烧录字幕…")
            self.btn_burn.setToolTip("把当前字幕与样式永久烧录进视频画面，导出新的 MP4（不修改源视频）")
            self.btn_video_edit = QPushButton("视频剪辑…")
            self.btn_video_edit.setToolTip("按入点/出点导出视频片段，或删除中间区间并拼接，可同步裁切字幕")
            self.btn_video_edit.clicked.connect(self._open_video_clip_dialog)
            for btn in (self.btn_translate, self.btn_burn, self.btn_word_align, self.btn_video_edit):
                btn.setProperty("class", "editorTool")
                btn.setCursor(Qt.CursorShape.PointingHandCursor)
                tool_row.addWidget(btn)
            tool_row.addStretch(1)
            command_layout.addLayout(tool_row)
            root.addWidget(command_card)
            root.addWidget(self.batch_bar)

            self.task_panel = QFrame()
            self.task_panel.setObjectName("taskProgressPanel")
            task_row = QHBoxLayout(self.task_panel)
            task_row.setContentsMargins(2, 0, 2, 0)
            task_row.setSpacing(8)
            self.task_label = QLabel()
            self.task_label.setObjectName("editorHint")
            task_row.addWidget(self.task_label)
            self.task_progress = QProgressBar()
            self.task_progress.setObjectName("editorTaskProgress")
            self.task_progress.setRange(0, 100)
            self.task_progress.setValue(0)
            self.task_progress.setTextVisible(True)
            task_row.addWidget(self.task_progress, 1)
            self.btn_cancel_task = QPushButton(tr("取消任务", "Cancel task"))
            self.btn_cancel_task.setProperty("class", "editorTool")
            self.btn_cancel_task.setCursor(Qt.CursorShape.PointingHandCursor)
            self.btn_cancel_task.clicked.connect(self._cancel_background_task)
            task_row.addWidget(self.btn_cancel_task)
            self.task_panel.setVisible(False)
            root.addWidget(self.task_panel)

            self.btn_add.clicked.connect(self._add_cue)
            self.btn_delete.clicked.connect(self._delete_cue)
            self.btn_split.clicked.connect(self._split_selected_cue)
            self.btn_merge.clicked.connect(self._merge_with_next)
            self.btn_undo.clicked.connect(self._undo)
            self.btn_redo.clicked.connect(self._redo)
            self.btn_find.clicked.connect(self._open_find_replace)
            self.btn_import.clicked.connect(self._import_subtitle_file)
            self.btn_fix.clicked.connect(self._auto_fix)
            self.btn_batch_left.clicked.connect(lambda: self._batch_shift(-50))
            self.btn_batch_right.clicked.connect(lambda: self._batch_shift(50))
            self.btn_extend.clicked.connect(lambda: self._batch_resize(50))
            self.btn_shrink.clicked.connect(lambda: self._batch_resize(-50))
            self.btn_batch_delete.clicked.connect(self._batch_delete)
            self.btn_word_align.clicked.connect(self._open_word_alignment_export)
            self.btn_translate.clicked.connect(self._open_translate_dialog)
            self.btn_burn.clicked.connect(self._open_burn_dialog)

            splitter = QSplitter(Qt.Orientation.Horizontal)
            splitter.setChildrenCollapsible(False)
            self.preview_panel = self._build_preview_panel(is_video=is_video, enable_media=enable_media)
            self.edit_panel = self._build_edit_panel()
            splitter.addWidget(self.preview_panel)
            splitter.addWidget(self.edit_panel)
            self.edit_panel.setMinimumWidth(460)
            splitter.setStretchFactor(0, 5)
            splitter.setStretchFactor(1, 5)
            splitter.setSizes([620, 570])
            root.addWidget(splitter, 1)

            self.timeline = SubtitleTimelineWidget()
            self.timeline.seekRequested.connect(self._seek_to)
            self.timeline.cueClicked.connect(self._on_timeline_cue_clicked)
            self.timeline.boundaryChanging.connect(self._on_boundary_changing)
            self.timeline.boundaryCommitted.connect(self._commit_boundary_drag)
            timeline_header = QHBoxLayout()
            timeline_header.setSpacing(6)
            timeline_title = QLabel(tr("字幕时间轴", "Subtitle timeline"))
            timeline_title.setObjectName("editorSectionLabel")
            timeline_title.setToolTip(tr(
                "显示音频波形和语音活动带；拖动字幕块两端手柄微调边界，Ctrl+滚轮缩放",
                "Shows the audio waveform and speech activity; drag cue handles to fine-tune boundaries; Ctrl+wheel zooms",
            ))
            timeline_header.addWidget(timeline_title)
            timeline_header.addStretch(1)
            zoom_caption = QLabel("缩放")
            zoom_caption.setObjectName("editorHint")
            timeline_header.addWidget(zoom_caption)
            zoom_min = QLabel("1×")
            zoom_min.setObjectName("editorHint")
            timeline_header.addWidget(zoom_min)
            self.zoom_slider = QSlider(Qt.Orientation.Horizontal)
            self.zoom_slider.setObjectName("zoomSlider")
            self.zoom_slider.setRange(0, 100)
            self.zoom_slider.setValue(0)
            self.zoom_slider.setSingleStep(1)
            self.zoom_slider.setPageStep(10)
            self.zoom_slider.setFixedWidth(190)
            self.zoom_slider.setCursor(Qt.CursorShape.PointingHandCursor)
            self.zoom_slider.setToolTip("拖动拉条放大 / 缩小时间轴，放大后拖动下方滑条平移（也支持 Ctrl+滚轮）")
            timeline_header.addWidget(self.zoom_slider)
            zoom_max = QLabel("256×")
            zoom_max.setObjectName("editorHint")
            timeline_header.addWidget(zoom_max)
            self.zoom_label = QLabel("缩放 1.0× · 全长")
            self.zoom_label.setObjectName("editorTimeLabel")
            timeline_header.addWidget(self.zoom_label)
            self.btn_zoom_fit = QPushButton("适应全长")
            self.btn_zoom_fit.setProperty("class", "editorTool")
            self.btn_zoom_fit.setCursor(Qt.CursorShape.PointingHandCursor)
            timeline_header.addWidget(self.btn_zoom_fit)
            self.btn_zoom_fit.setToolTip("恢复显示完整时长")
            root.addLayout(timeline_header)
            root.addWidget(self.timeline)
            self.timeline_scroll = QScrollBar(Qt.Orientation.Horizontal)
            self.timeline_scroll.setObjectName("timelineScroll")
            self.timeline_scroll.setToolTip("拖动平移放大后的时间轴范围")
            root.addWidget(self.timeline_scroll)
            self.timeline.viewChanged.connect(self._on_timeline_view_changed)
            self.timeline_scroll.valueChanged.connect(self._on_timeline_scroll)
            self.zoom_slider.valueChanged.connect(self._on_zoom_slider_changed)
            self.btn_zoom_fit.clicked.connect(lambda: self.zoom_slider.setValue(0))

            footer = QHBoxLayout()
            footer.setSpacing(10)
            self.status_label = QLabel()
            self.status_label.setObjectName("editorStatus")
            self.status_label.setWordWrap(True)
            footer.addWidget(self.status_label, 1)
            self.sync_txt_check = QCheckBox("同步更新 TXT 稿（如存在）")
            self.sync_txt_check.setChecked(self._sync_txt_default)
            self.sync_txt_check.setToolTip("勾选后，保存字幕时同步导出或更新同名 TXT 文稿。")
            footer.addWidget(self.sync_txt_check)
            self.btn_export = QPushButton("导出为…")
            self.btn_export.setProperty("class", "editorTool")
            self.btn_export.setCursor(Qt.CursorShape.PointingHandCursor)
            self.btn_export.setToolTip("导出为 VTT / ASS / SSA / LRC / JSON / SRT（Ctrl+E）")
            self.btn_export.clicked.connect(self._open_export_dialog)
            footer.addWidget(self.btn_export)
            self.btn_close = QPushButton("关闭")
            self.btn_close.setProperty("class", "ghost")
            self.btn_close.setCursor(Qt.CursorShape.PointingHandCursor)
            self.btn_close.clicked.connect(self.reject)
            footer.addWidget(self.btn_close)
            self.btn_save = QPushButton("保存字幕")
            self.btn_save.setProperty("class", "primarySmall")
            self.btn_save.setCursor(Qt.CursorShape.PointingHandCursor)
            self.btn_save.setToolTip("保存修改到原 SRT 文件（Ctrl+S）")
            self.btn_save.clicked.connect(self._save)
            footer.addWidget(self.btn_save)
            root.addLayout(footer)


        def _build_preview_panel(self, *, is_video: bool, enable_media: bool) -> QWidget:
            panel = QWidget()
            lay = QVBoxLayout(panel)
            lay.setContentsMargins(0, 0, 6, 0)
            lay.setSpacing(6)

            self.video_frame = QFrame()
            self.video_frame.setObjectName("videoPanel")
            self.video_frame.setMinimumHeight(240)
            frame_lay = QVBoxLayout(self.video_frame)
            frame_lay.setContentsMargins(0, 0, 0, 0)
            frame_lay.setSpacing(0)

            use_video_widget = bool(enable_media and _MEDIA_AVAILABLE and is_video)
            if use_video_widget:
                assert QVideoWidget is not None
                self._video_widget = QVideoWidget(self.video_frame)
                self._video_widget.setObjectName("videoPreview")
                self._video_widget.setMinimumHeight(220)
                frame_lay.addWidget(self._video_widget, 1)
            else:
                placeholder = QLabel()
                placeholder.setObjectName("videoPlaceholder")
                placeholder.setAlignment(Qt.AlignmentFlag.AlignCenter)
                placeholder.setWordWrap(True)
                if not is_video:
                    placeholder.setText("♪\n音频文件\n播放音频并与字幕时间轴同步")
                elif not enable_media:
                    placeholder.setText("视频预览已暂停\n（测试 / 无媒体模式）")
                elif not _MEDIA_AVAILABLE:
                    placeholder.setText("当前环境缺少 QtMultimedia\n仍可使用字幕编辑与时间轴")
                else:
                    placeholder.setText("视频预览")
                frame_lay.addWidget(placeholder, 1)
            lay.addWidget(self.video_frame, 1)

            self.media_hint = QLabel()
            self.media_hint.setObjectName("editorMediaHint")
            self.media_hint.setWordWrap(False)
            if self.media_path is not None:
                self.media_hint.setText(tr("预览：{name}", "Preview: {name}", name=self.media_path.name))
                self.media_hint.setToolTip(str(self.media_path))
            else:
                self.media_hint.setText("没有可用的媒体路径，仅编辑字幕")

            controls_frame = QFrame()
            controls_frame.setObjectName("editorTransportBar")
            controls_layout = QVBoxLayout(controls_frame)
            controls_layout.setContentsMargins(10, 7, 10, 7)
            controls_layout.setSpacing(5)
            controls_layout.addWidget(self.media_hint)

            control_row = QHBoxLayout()
            control_row.setSpacing(8)
            self.btn_play = QPushButton("▶ 播放")
            self.btn_play.setObjectName("editorPlayButton")
            self.btn_play.setCursor(Qt.CursorShape.PointingHandCursor)
            self.btn_play.setMinimumWidth(92)
            self.btn_play.clicked.connect(self._toggle_play)
            control_row.addWidget(self.btn_play)
            self.time_label = QLabel("00:00:00,000 / 00:00:00,000")
            self.time_label.setObjectName("editorTimeLabel")
            control_row.addWidget(self.time_label)
            self.time_slider = QSlider(Qt.Orientation.Horizontal)
            self.time_slider.setObjectName("editorSlider")
            self.time_slider.setRange(0, 1)
            self.time_slider.setSingleStep(100)
            self.time_slider.setPageStep(1000)
            self.time_slider.setCursor(Qt.CursorShape.PointingHandCursor)
            self.time_slider.sliderPressed.connect(self._on_slider_pressed)
            self.time_slider.sliderMoved.connect(self._on_slider_moved)
            self.time_slider.sliderReleased.connect(self._on_slider_released)
            self.time_slider.valueChanged.connect(self._on_slider_value_changed)
            control_row.addWidget(self.time_slider, 1)
            controls_layout.addLayout(control_row)

            assist_row = QHBoxLayout()
            assist_row.setSpacing(5)
            self.btn_prev_cue = QPushButton(tr("◀ 上条", "◀ Prev"))
            self.btn_next_cue = QPushButton(tr("下条 ▶", "Next ▶"))
            self.btn_frame_back = QPushButton(tr("−1帧", "−1f"))
            self.btn_frame_forward = QPushButton(tr("+1帧", "+1f"))
            self.btn_prev_cue.setToolTip("跳到上一条字幕开头")
            self.btn_next_cue.setToolTip("跳到下一条字幕开头")
            self.btn_frame_back.setToolTip("后退约 1 帧（33 ms）")
            self.btn_frame_forward.setToolTip("前进约 1 帧（33 ms）")
            for btn in (self.btn_prev_cue, self.btn_next_cue, self.btn_frame_back, self.btn_frame_forward):
                btn.setProperty("class", "editorTool")
                btn.setCursor(Qt.CursorShape.PointingHandCursor)
                assist_row.addWidget(btn)
            self.speed_combo = QComboBox()
            self.speed_combo.setObjectName("playbackSpeed")
            self.speed_combo.addItems(["0.5×", "0.75×", "1×", "1.25×", "1.5×", "2×"])
            self.speed_combo.setCurrentText("1×")
            self.speed_combo.setToolTip("播放速度")
            self.speed_combo.setFixedWidth(68)
            assist_row.addWidget(self.speed_combo)
            self.loop_check = QCheckBox(tr("循环", "Loop"))
            self.loop_check.setToolTip("循环播放当前选中的字幕时间段")
            assist_row.addWidget(self.loop_check)
            self.auto_pause_check = QCheckBox(tr("本条暂停", "Pause end"))
            self.auto_pause_check.setToolTip("播放到当前选中字幕的结束时间时自动暂停")
            assist_row.addWidget(self.auto_pause_check)
            vol_label = QLabel(tr("音量", "Vol"))
            vol_label.setObjectName("editorHint")
            assist_row.addWidget(vol_label)
            self.volume_slider = QSlider(Qt.Orientation.Horizontal)
            self.volume_slider.setObjectName("zoomSlider")
            self.volume_slider.setRange(0, 100)
            self.volume_slider.setValue(85)
            self.volume_slider.setFixedWidth(62)
            assist_row.addWidget(self.volume_slider)
            assist_row.addStretch(1)
            controls_layout.addLayout(assist_row)
            self.btn_prev_cue.clicked.connect(lambda: self._goto_adjacent_cue(-1))
            self.btn_next_cue.clicked.connect(lambda: self._goto_adjacent_cue(1))
            self.btn_frame_back.clicked.connect(lambda: self._step_frame(-1))
            self.btn_frame_forward.clicked.connect(lambda: self._step_frame(1))
            self.speed_combo.currentTextChanged.connect(self._on_speed_changed)
            self.loop_check.toggled.connect(self._on_loop_toggled)
            self.auto_pause_check.toggled.connect(self._on_auto_pause_toggled)
            self.volume_slider.valueChanged.connect(self._on_volume_changed)

            preview_row = QHBoxLayout()
            preview_row.setSpacing(6)
            preview_caption = QLabel(tr("画面字幕预览", "On-video preview"))
            preview_caption.setObjectName("editorGroupLabel")
            preview_row.addWidget(preview_caption)
            self.preview_style_combo = QComboBox()
            self.preview_style_combo.setObjectName("exportCombo")
            for style in STYLE_TEMPLATES:
                self.preview_style_combo.addItem(tr(style.label), style.template_id)
            self.preview_style_combo.setCurrentIndex(max(0, self.preview_style_combo.findData(self._preview_style_id)))
            preview_row.addWidget(self.preview_style_combo)
            self.preview_overlay_check = QCheckBox(tr("显示字幕", "Show subtitles"))
            self.preview_overlay_check.setChecked(True)
            self.preview_overlay_check.setToolTip(tr("在视频画面上实时叠加当前字幕", "Overlay the active subtitle on the video preview in real time"))
            preview_row.addWidget(self.preview_overlay_check)
            self.preview_safe_area_check = QCheckBox(tr("安全区", "Safe area"))
            self.preview_safe_area_check.setToolTip(tr("显示标题安全区参考线", "Show title-safe guide lines"))
            preview_row.addWidget(self.preview_safe_area_check)
            preview_row.addStretch(1)
            controls_layout.addLayout(preview_row)
            lay.addWidget(controls_frame)
            self.video_frame.setToolTip(tr(
                "点击字幕跳转预览 · 可拖动时间轴字幕边界 · Ctrl+Space 播放或暂停",
                "Click a subtitle to seek · Drag timeline cue boundaries · Ctrl+Space play or pause",
            ))

            self._preview_overlay = SubtitlePreviewOverlay(self.video_frame, style_id=self._preview_style_id)
            self._preview_overlay.set_cues(self.cues)
            self._preview_overlay.set_overlay_visible(True)
            self.preview_style_combo.currentIndexChanged.connect(self._on_preview_style_changed)
            self.preview_overlay_check.toggled.connect(self._preview_overlay.set_overlay_visible)
            self.preview_safe_area_check.toggled.connect(self._preview_overlay.set_show_safe_area)
            self._init_player(enable_media=enable_media and _MEDIA_AVAILABLE)
            return panel


        def _build_edit_panel(self) -> QWidget:
            panel = QFrame()
            panel.setObjectName("editorEditPanel")
            lay = QVBoxLayout(panel)
            lay.setContentsMargins(10, 9, 10, 10)
            lay.setSpacing(7)

            self.list_label = QLabel("字幕列表")
            self.list_label.setObjectName("editorSectionLabel")
            lay.addWidget(self.list_label)
            filter_row = QHBoxLayout()
            filter_row.setSpacing(6)
            self.search_edit = QLineEdit()
            self.search_edit.setObjectName("subtitleSearch")
            self.search_edit.setPlaceholderText("搜索字幕文本…")
            self.search_edit.setClearButtonEnabled(True)
            self.search_edit.setToolTip("实时搜索字幕文本；索引仅在本机内存中，不联网")
            filter_row.addWidget(self.search_edit, 1)
            self.case_sensitive_check = QCheckBox("Aa")
            self.case_sensitive_check.setToolTip("区分大小写")
            filter_row.addWidget(self.case_sensitive_check)
            self.filter_combo = QComboBox()
            self.filter_combo.setObjectName("subtitleFilter")
            self.filter_combo.addItem("全部字幕", "all")
            self.filter_combo.addItem("有质量问题", "issues")
            self.filter_combo.addItem("仅错误", "error")
            self.filter_combo.addItem("仅警告", "warning")
            self.filter_combo.setToolTip("按实时质量检查结果筛选字幕")
            filter_row.addWidget(self.filter_combo)
            self.filter_count_label = QLabel()
            self.filter_count_label.setObjectName("editorCountPill")
            self.filter_count_label.setMinimumWidth(68)
            self.filter_count_label.setAlignment(Qt.AlignmentFlag.AlignCenter)
            filter_row.addWidget(self.filter_count_label)
            lay.addLayout(filter_row)
            self._table_model = SubtitleTableModel(self, self)
            self.table = SubtitleTableView()
            self.table.setModel(self._table_model)
            self.table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
            self.table.setSelectionMode(QAbstractItemView.SelectionMode.ExtendedSelection)
            self.table.setEditTriggers(
                QAbstractItemView.EditTrigger.DoubleClicked
                | QAbstractItemView.EditTrigger.EditKeyPressed
                | QAbstractItemView.EditTrigger.SelectedClicked
            )
            self.table.setAlternatingRowColors(True)
            self.table.setShowGrid(False)
            self.table.setToolTip(tr(
                "双击“开始 / 结束”可直接修改时间码；按住 Ctrl 或 Shift 可多选字幕；拖动时间轴手柄可微调边界。",
                "Double-click Start / End to edit timecodes directly; hold Ctrl or Shift to multi-select; drag timeline handles to fine-tune boundaries.",
            ))
            self.table.verticalHeader().setVisible(False)
            self.table.verticalHeader().setDefaultSectionSize(34)
            header = self.table.horizontalHeader()
            header.setSectionResizeMode(0, QHeaderView.ResizeMode.Fixed)
            header.setSectionResizeMode(1, QHeaderView.ResizeMode.Fixed)
            header.setSectionResizeMode(2, QHeaderView.ResizeMode.Fixed)
            header.setSectionResizeMode(3, QHeaderView.ResizeMode.Stretch)
            header.setSectionResizeMode(4, QHeaderView.ResizeMode.Fixed)
            self.table.setColumnWidth(0, 42)
            self.table.setColumnWidth(1, 114)
            self.table.setColumnWidth(2, 114)
            self.table.setColumnWidth(4, 74)
            self.table.selectionModel().selectionChanged.connect(lambda *_: self._on_selection_changed())
            self.table.clicked.connect(
                lambda index: self._on_table_cell_clicked(index.row(), index.column())
            )
            self.search_edit.textChanged.connect(self._on_search_changed)
            self.case_sensitive_check.toggled.connect(self._on_case_sensitive_changed)
            self.filter_combo.currentIndexChanged.connect(self._on_quality_filter_changed)

            detail_card = QFrame()
            detail_card.setObjectName("editorDetailCard")
            detail_lay = QVBoxLayout(detail_card)
            detail_lay.setContentsMargins(10, 8, 10, 8)
            detail_lay.setSpacing(6)
            self.text_label = QLabel(tr("字幕文本", "Subtitle text"))
            self.text_label.setObjectName("editorGroupLabel")
            detail_lay.addWidget(self.text_label)
            self.text_edit = CueTextEdit()
            self.text_edit.setObjectName("cueTextEdit")
            self.text_edit.setPlaceholderText("在上方列表选择一条字幕，然后在这里编辑文本……")
            self.text_edit.setMinimumHeight(82)
            self.text_edit.setUndoRedoEnabled(False)
            self.text_edit.setToolTip(tr(
                "Enter 在光标处拆分字幕，Shift+Enter 换行；编辑会自动同步到列表、质量检查和画面预览。",
                "Enter splits the subtitle at the cursor; Shift+Enter inserts a line break. Edits sync to the list, quality check and preview.",
            ))
            self.text_edit.textChanged.connect(self._on_text_changed)
            self.text_edit.splitRequested.connect(self._split_current_cue_at_cursor)
            detail_lay.addWidget(self.text_edit, 1)
            self.quality_label = QLabel()
            self.quality_label.setObjectName("editorQualityLabel")
            quality_row = QHBoxLayout()
            quality_row.setSpacing(5)
            quality_row.addWidget(self.quality_label)
            quality_row.addStretch(1)
            self.btn_prev_issue = QPushButton(tr("上一问题", "Previous issue"))
            self.btn_next_issue = QPushButton(tr("下一问题", "Next issue"))
            for btn, tip in (
                (self.btn_prev_issue, tr("跳到上一条有质量问题的字幕（Shift+F8）", "Jump to the previous subtitle with a quality issue (Shift+F8)")),
                (self.btn_next_issue, tr("跳到下一条有质量问题的字幕（F8）", "Jump to the next subtitle with a quality issue (F8)")),
            ):
                btn.setProperty("class", "editorTool")
                btn.setCursor(Qt.CursorShape.PointingHandCursor)
                btn.setToolTip(tip)
                quality_row.addWidget(btn)
            self.btn_prev_issue.clicked.connect(lambda: self._go_to_adjacent_issue(-1))
            self.btn_next_issue.clicked.connect(lambda: self._go_to_adjacent_issue(1))
            detail_lay.addLayout(quality_row)
            self.issue_label = QLabel()
            self.issue_label.setObjectName("editorIssueLabel")
            self.issue_label.setWordWrap(True)
            self.issue_label.setVisible(False)
            detail_lay.addWidget(self.issue_label)

            detail_splitter = QSplitter(Qt.Orientation.Vertical)
            detail_splitter.setObjectName("editorDetailSplitter")
            detail_splitter.setChildrenCollapsible(False)
            detail_splitter.addWidget(self.table)
            detail_splitter.addWidget(detail_card)
            detail_splitter.setStretchFactor(0, 3)
            detail_splitter.setStretchFactor(1, 2)
            detail_splitter.setSizes([285, 205])
            lay.addWidget(detail_splitter, 1)
            return panel
