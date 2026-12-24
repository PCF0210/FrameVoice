"""字幕编辑台查找替换与导出对话框。"""

from __future__ import annotations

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


class FindReplaceDialog(QDialog):
    findNext = Signal(str)
    replaceCurrent = Signal(str, str)
    replaceAll = Signal(str, str)

    def __init__(self, parent: QWidget | None = None):
        super().__init__(parent)
        self.setWindowTitle("查找与替换")
        self.setModal(False)
        self.setMinimumWidth(430)
        self.setObjectName("findReplaceDialog")
        root = QVBoxLayout(self)
        root.setContentsMargins(20, 18, 20, 16)
        root.setSpacing(10)
        title = QLabel("查找与替换字幕文本")
        title.setObjectName("dialogBody")
        root.addWidget(title)
        form = QFormLayout()
        form.setSpacing(8)
        self.find_edit = QLineEdit()
        self.find_edit.setPlaceholderText("要查找的文字（区分大小写）")
        self.replace_edit = QLineEdit()
        self.replace_edit.setPlaceholderText("替换为……留空表示删除")
        form.addRow("查找", self.find_edit)
        form.addRow("替换", self.replace_edit)
        root.addLayout(form)
        hint = QLabel("支持跨多条字幕“全部替换”；可用撤销（Ctrl+Z）恢复。")
        hint.setObjectName("dialogMuted")
        hint.setWordWrap(True)
        root.addWidget(hint)
        row = QHBoxLayout()
        row.setSpacing(8)
        self.find_button = QPushButton("查找下一个")
        self.find_button.setProperty("class", "editorTool")
        self.one_button = QPushButton("替换当前")
        self.one_button.setProperty("class", "editorTool")
        self.all_button = QPushButton("全部替换")
        self.all_button.setProperty("class", "primarySmall")
        close_btn = QPushButton("关闭")
        close_btn.setProperty("class", "ghost")
        row.addWidget(self.find_button)
        row.addWidget(self.one_button)
        row.addWidget(self.all_button)
        row.addStretch(1)
        row.addWidget(close_btn)
        root.addLayout(row)
        self.find_button.clicked.connect(lambda: self.findNext.emit(self.find_edit.text()))
        self.one_button.clicked.connect(
            lambda: self.replaceCurrent.emit(self.find_edit.text(), self.replace_edit.text())
        )
        self.all_button.clicked.connect(lambda: self.replaceAll.emit(self.find_edit.text(), self.replace_edit.text()))
        close_btn.clicked.connect(self.close)
        self.find_edit.returnPressed.connect(self.find_button.click)
        retranslate_widget_tree(self)


class ExportDialog(QDialog):
    """选择导出格式、ASS/SSA 样式模板与目标文件。"""

    def __init__(self, parent: QWidget | None, srt_path: Path, *, style_id: str = "classic"):
        super().__init__(parent)
        self.setWindowTitle("导出字幕")
        self.setModal(True)
        self.setMinimumWidth(520)
        self.setObjectName("findReplaceDialog")
        self._srt_path = Path(srt_path)
        self._known_suffixes = {ext for _fid, _label, ext in EXPORT_FORMATS}
        root = QVBoxLayout(self)
        root.setContentsMargins(22, 18, 22, 18)
        root.setSpacing(12)
        title = QLabel("导出字幕为其他格式")
        title.setObjectName("dialogBody")
        root.addWidget(title)
        form = QFormLayout()
        form.setSpacing(10)
        self.format_combo = QComboBox()
        self.format_combo.setObjectName("exportCombo")
        for fid, label, _ext in EXPORT_FORMATS:
            self.format_combo.addItem(label, fid)
        form.addRow("字幕格式", self.format_combo)
        self.style_combo = QComboBox()
        self.style_combo.setObjectName("exportCombo")
        for style in STYLE_TEMPLATES:
            self.style_combo.addItem(style.label, style.template_id)
        self.style_combo.setCurrentIndex(max(0, self.style_combo.findData(style_id)))
        form.addRow("ASS / SSA 样式", self.style_combo)
        root.addLayout(form)
        self.style_desc = QLabel()
        self.style_desc.setObjectName("dialogMuted")
        self.style_desc.setWordWrap(True)
        root.addWidget(self.style_desc)
        path_row = QHBoxLayout()
        self.path_edit = QLineEdit(str(self._srt_path.with_suffix(".srt")))
        self.browse_button = QPushButton("浏览…")
        self.browse_button.setProperty("class", "editorTool")
        self.browse_button.clicked.connect(self._browse)
        path_row.addWidget(self.path_edit, 1)
        path_row.addWidget(self.browse_button)
        root.addWidget(QLabel("导出到"))
        root.addLayout(path_row)
        self.hint = QLabel("VTT 适用于网页与播放器；ASS/SSA 支持字体、颜色、描边和位置模板；LRC 可用于歌词或时间标签。")
        self.hint.setObjectName("dialogMuted")
        self.hint.setWordWrap(True)
        root.addWidget(self.hint)
        buttons = QHBoxLayout()
        buttons.addStretch(1)
        cancel = QPushButton("取消")
        cancel.setProperty("class", "ghost")
        cancel.clicked.connect(self.reject)
        self.export_button = QPushButton("导出")
        self.export_button.setProperty("class", "primarySmall")
        self.export_button.clicked.connect(self._confirm)
        buttons.addWidget(cancel)
        buttons.addWidget(self.export_button)
        root.addLayout(buttons)
        self.format_combo.currentIndexChanged.connect(self._on_format_changed)
        self.style_combo.currentIndexChanged.connect(self._update_style_desc)
        self._update_style_desc()
        self._on_format_changed()
        retranslate_widget_tree(self)

    def format_id(self) -> str:
        return str(self.format_combo.currentData())

    def style_id(self) -> str:
        return str(self.style_combo.currentData())

    def _format_ext(self, fid: str | None = None) -> str:
        target = fid or self.format_id()
        return next((ext for f, _label, ext in EXPORT_FORMATS if f == target), ".srt")

    def _on_format_changed(self, *_args) -> None:
        ext = self._format_ext()
        current = Path(self.path_edit.text().strip()) if self.path_edit.text().strip() else self._srt_path.with_suffix(ext)
        if current.suffix.lower() in self._known_suffixes:
            self.path_edit.setText(str(current.with_suffix(ext)))
        is_ass = self.format_id() in {"ass", "ssa"}
        self.style_combo.setEnabled(is_ass)
        self._update_style_desc()

    def _update_style_desc(self, *_args) -> None:
        style = STYLE_BY_ID.get(self.style_id())
        self.style_desc.setText(
            tr(style.description)
            if style is not None and self.format_combo.currentData() in {"ass", "ssa"}
            else tr("SRT / VTT / LRC / JSON 不使用 ASS 样式模板。")
        )

    def _browse(self) -> None:
        ext = self._format_ext()
        label = next((tr(lbl) for f, lbl, _e in EXPORT_FORMATS if f == self.format_id()), tr("字幕文件"))
        path, _ = QFileDialog.getSaveFileName(self, tr("导出字幕到"), self.path_edit.text().strip(), label)
        if path:
            if Path(path).suffix == "":
                path += ext
            self.path_edit.setText(path)

    def _confirm(self) -> None:
        text = self.path_edit.text().strip()
        if not text:
            self.path_edit.setFocus()
            return
        self.accept()

    def output_path(self) -> Path:
        raw = self.path_edit.text().strip()
        path = Path(raw).expanduser()
        if not path.suffix:
            path = path.with_suffix(self._format_ext())
        return path
