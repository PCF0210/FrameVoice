"""内置字幕编辑器与视频预览联动界面。"""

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


def _short_text(text: str, limit: int = 60) -> str:
    compact = " ".join(str(text).split())
    return compact if len(compact) <= limit else compact[: limit - 1] + "…"


def _set_widget_tone(widget: QLabel, tone: str) -> None:
    """仅在 tone 真正变化时重新应用样式，避免每次按键都 unpolish/polish。"""
    if widget.property("tone") == tone:
        return
    widget.setProperty("tone", tone)
    style = widget.style()
    if style is not None:
        style.unpolish(widget)
        style.polish(widget)
    widget.update()


# 时间轴字幕层的固定配色与画笔：整层重绘时复用，避免逐条字幕创建 QColor / QPen。
_TL_CUE_BRUSH = QBrush(QColor("#213B34"))
_TL_CUE_PEN = QPen(QColor("#345A4D"), 1)
_TL_CUE_SEL_BRUSH = QBrush(QColor("#2E6B58"))
_TL_CUE_SEL_PEN = QPen(QColor("#8FF0CD"), 1.1)
_TL_CUE_TEXT_PEN = QPen(QColor("#D4E8DE"))
_TL_HANDLE_BRUSH = QBrush(QColor("#DFFFC1"))
_TL_HANDLE_PEN = QPen(QColor("#DFFFC1"), 1.4)
_TL_AXIS_TEXT_PEN = QPen(QColor("#81998E"))
_TL_ALIGN_LEFT_VCENTER = Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignLeft


class SubtitlePreviewOverlay(QWidget):
    """叠在视频预览画面上的实时字幕层，按 ASS 模板绘制描边、阴影与安全区。"""

    def __init__(self, parent: QWidget, *, style_id: str = "classic"):
        super().__init__(parent)
        self.setObjectName("subtitlePreviewOverlay")
        self.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents, True)
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground, True)
        self._cues: list[Cue] = []
        self._starts: list[int] = []
        self._position_ms = 0
        self._active_index = -1
        self._style = STYLE_BY_ID.get(style_id, STYLE_TEMPLATES[0])
        self._show_safe_area = False
        parent.installEventFilter(self)
        self._sync_geometry()

    def _sync_geometry(self) -> None:
        parent = self.parentWidget()
        if parent is not None:
            self.setGeometry(parent.rect())
            self.raise_()

    def eventFilter(self, watched, event) -> bool:  # noqa: N802
        if watched is self.parentWidget() and event.type() in (QEvent.Type.Resize, QEvent.Type.Show):
            self._sync_geometry()
        return False

    @property
    def active_text(self) -> str:
        return self._cues[self._active_index].text if 0 <= self._active_index < len(self._cues) else ""

    @property
    def style_id(self) -> str:
        return self._style.template_id

    def set_cues(self, cues: list[Cue]) -> None:
        self._cues = list(cues)
        self._starts = [cue.start_ms for cue in cues]
        old = self._active_index
        self._active_index = self._cue_at(self._position_ms)
        if old != self._active_index or self.isVisible():
            self.update()

    def update_cue(self, index: int, cue: Cue) -> None:
        """单条文本编辑时只替换对应字幕，不复制整份列表。"""
        if not (0 <= index < len(self._cues)):
            self.set_cues(list(self._cues))
            return
        self._cues[index] = cue
        self._starts[index] = cue.start_ms
        if index == self._active_index or self.isVisible():
            self.update()

    def set_position(self, position_ms: int) -> None:
        self._position_ms = max(0, int(position_ms))
        active = self._cue_at(self._position_ms)
        if active != self._active_index:
            self._active_index = active
            self.update()

    def set_style_id(self, style_id: str) -> None:
        style = STYLE_BY_ID.get(style_id)
        if style is not None and style != self._style:
            self._style = style
            self.update()

    def set_show_safe_area(self, checked: bool) -> None:
        value = bool(checked)
        if value != self._show_safe_area:
            self._show_safe_area = value
            self.update()

    def set_overlay_visible(self, visible: bool) -> None:
        self.setVisible(bool(visible))

    def _cue_at(self, position_ms: int) -> int:
        idx = bisect.bisect_right(self._starts, position_ms) - 1
        if 0 <= idx < len(self._cues) and self._cues[idx].start_ms <= position_ms < self._cues[idx].end_ms:
            return idx
        return -1

    def paintEvent(self, _event) -> None:  # noqa: N802
        if self._active_index < 0 or self.width() <= 0 or self.height() <= 0:
            return
        width, height = float(self.width()), float(self.height())
        style = self._style
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        p.setRenderHint(QPainter.RenderHint.TextAntialiasing, True)
        if self._show_safe_area:
            pen = QPen(QColor(111, 231, 192, 155), 1, Qt.PenStyle.DashLine)
            p.setPen(pen)
            p.setBrush(Qt.BrushStyle.NoBrush)
            safe = QRectF(width * 0.05, height * 0.08, width * 0.90, height * 0.84)
            p.drawRoundedRect(safe, 6, 6)

        scale = min(width / max(1, style.play_res_x), height / max(1, style.play_res_y))
        pixel_size = max(11, int(round(style.font_size * scale)))
        margin_l = max(8.0, style.margin_l * width / max(1, style.play_res_x))
        margin_r = max(8.0, style.margin_r * width / max(1, style.play_res_x))
        margin_v = max(8.0, style.margin_v * height / max(1, style.play_res_y))
        rect = QRectF(margin_l, margin_v, max(10.0, width - margin_l - margin_r), max(10.0, height - margin_v * 2))
        text = self._cues[self._active_index].text.replace("\r\n", "\n").replace("\r", "\n")
        if style.alignment in (1, 2, 3):
            vertical = Qt.AlignmentFlag.AlignBottom
        elif style.alignment in (4, 5, 6):
            vertical = Qt.AlignmentFlag.AlignVCenter
        else:
            vertical = Qt.AlignmentFlag.AlignTop
        horizontal = Qt.AlignmentFlag.AlignLeft if style.alignment in (1, 4, 7) else (
            Qt.AlignmentFlag.AlignRight if style.alignment in (3, 6, 9) else Qt.AlignmentFlag.AlignHCenter
        )
        flags = int(vertical | horizontal) | int(Qt.TextFlag.TextWordWrap)
        # QPainter.drawText 的 flags 是 int；保留单词换行并让双语多行字幕自动缩小以完整显示。
        while pixel_size > 10:
            font = QFont(style.font_name)
            font.setPixelSize(pixel_size)
            font.setBold(bool(style.bold))
            metrics = QFontMetrics(font)
            needed = metrics.boundingRect(rect.toRect(), flags, text)
            if needed.height() <= rect.height() + 1:
                break
            pixel_size -= 1
        p.setFont(font)
        outline = max(1, min(5, int(round(style.outline * max(0.45, scale)))))
        shadow = max(0, min(5, int(round(style.shadow * max(0.6, scale)))))
        if shadow:
            p.setPen(QColor(style.outline_color))
            p.drawText(rect.adjusted(shadow, shadow, shadow, shadow), flags, text)
        offsets = [(-outline, 0), (outline, 0), (0, -outline), (0, outline),
                   (-outline, -outline), (outline, -outline), (-outline, outline), (outline, outline)]
        p.setPen(QColor(style.outline_color))
        for dx, dy in offsets:
            p.drawText(rect.adjusted(dx, dy, dx, dy), flags, text)
        p.setPen(QColor(style.primary_color))
        p.drawText(rect, flags, text)
        p.end()


class CueTextEdit(QPlainTextEdit):
    """字幕文本编辑框：Enter 拆分为下一条字幕，Shift+Enter 插入换行。"""

    splitRequested = Signal(int)

    def keyPressEvent(self, event) -> None:  # noqa: N802
        if event.key() in (Qt.Key.Key_Return, Qt.Key.Key_Enter):
            if event.modifiers() & Qt.KeyboardModifier.ShiftModifier:
                super().keyPressEvent(event)
            else:
                self.splitRequested.emit(self.textCursor().position())
                event.accept()
            return
        super().keyPressEvent(event)


class WaveformWorker(QObject):
    """用 QProcess 异步运行 FFmpeg 解码 PCM，再由主线程快速计算峰值波形。"""

    loaded = Signal(object)

    def __init__(self, media_path: Path, tools=None, parent: QObject | None = None):
        super().__init__(parent)
        self.media_path = media_path
        self.tools = tools
        self._done = False
        self._builder = EnergyEnvelopeBuilder(sample_rate=8000, frame_ms=20)
        self.process = QProcess(self)
        self.process.finished.connect(self._on_finished)
        self.process.errorOccurred.connect(self._on_error)
        self.process.readyReadStandardOutput.connect(self._consume_output)

    def start(self) -> None:
        try:
            tools = self.tools
            if tools is None:
                from ..core.media import resolve_tools
                tools = resolve_tools()
            args = [
                "-hide_banner", "-nostats", "-nostdin", "-loglevel", "error", "-i", str(self.media_path),
                "-vn", "-map", "0:a:0", "-ac", "1", "-ar", "8000", "-f", "s16le", "-",
            ]
            self.process.start(str(tools.ffmpeg), args)
        except Exception:
            self._emit(None)

    def _emit(self, envelope) -> None:
        if self._done:
            return
        self._done = True
        self.loaded.emit(envelope)

    def _consume_output(self) -> None:
        try:
            data = bytes(self.process.readAllStandardOutput())
            if data:
                self._builder.feed(data)
        except Exception:
            pass

    def _on_finished(self, exit_code: int, _status) -> None:
        self._consume_output()
        if exit_code != 0:
            self._emit(None)
            return
        try:
            envelope = self._builder.finish()
        except Exception:
            envelope = None
        self._emit(envelope)

    def _on_error(self, _error) -> None:
        if self.process.state() == QProcess.ProcessState.NotRunning:
            self._emit(None)

    def cancel(self) -> None:
        self._done = True
        try:
            if self.process.state() != QProcess.ProcessState.NotRunning:
                self.process.kill()
                self.process.waitForFinished(1000)
        except Exception:
            pass


class SubtitleTimelineWidget(QWidget):
    """自绘时间轴：音频波形、字幕块、播放头和可拖动边界。"""

    seekRequested = Signal(int)
    cueClicked = Signal(int)
    boundaryChanging = Signal(int, int, int)
    boundaryCommitted = Signal(int, int, int)
    viewChanged = Signal(int, int, float)

    def __init__(self, parent: QWidget | None = None):
        super().__init__(parent)
        self.setObjectName("subtitleTimeline")
        self.setMinimumHeight(112)
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setMouseTracking(True)
        self._cues: list[Cue] = []
        self._starts: list[int] = []
        self._ends: list[int] = []
        self._painted_cues = 0
        self._duration_ms = 0
        self._position_ms = 0
        self._selected_index = -1
        self._selected_set: set[int] = set()
        self._scrubbing = False
        self._drag_index = -1
        self._drag_edge = ""
        self._drag_time = 0
        self._wave_amp: tuple[float, ...] = ()
        self._wave_rms: tuple[float, ...] = ()
        self._wave_active: tuple[bool, ...] = ()
        self._wave_levels: list[tuple[bytes, bytes, bytes, int, int]] = []
        self._wave_revision = 0
        self._wave_layer_cache: QPixmap | None = None
        self._wave_cache_key: tuple | None = None
        self._wave_cache_builds = 0
        self._cue_layer_cache: QPixmap | None = None
        self._cue_cache_key: tuple | None = None
        self._cue_cache_builds = 0
        self._cues_revision = 0
        self._wave_frame_ms = 20
        self._wave_loading = False
        self._zoom = 1.0
        self._view_start_ms = 0
        self._view_end_ms = 0

    def set_cues(self, cues: list[Cue], duration_ms: int) -> None:
        self._cues = list(cues)
        self._cues_revision += 1
        self._starts = [c.start_ms for c in cues]
        self._ends = [c.end_ms for c in cues]
        self._duration_ms = max(int(duration_ms), max((c.end_ms for c in cues), default=0))
        self._position_ms = min(max(0, self._position_ms), self._duration_ms or 0)
        self._selected_set = {i for i in self._selected_set if i < len(cues)}
        if self._duration_ms <= 0:
            self._zoom = 1.0
            self._view_start_ms = self._view_end_ms = 0
        elif self._zoom <= 1.0 + 1e-9:
            self._view_start_ms = 0
            self._view_end_ms = self._duration_ms
        else:
            span = self._view_span()
            self._view_start_ms = max(0, min(self._view_start_ms, self._duration_ms - span))
            self._view_end_ms = min(self._duration_ms, self._view_start_ms + span)
        self.viewChanged.emit(self._view_start_ms, self._view_end_ms, self._zoom)
        self.update()

    def update_cue(self, index: int, cue: Cue) -> None:
        """单条字幕变化的轻量更新：不复制整份列表、不重算时长与视窗。"""
        if not (0 <= index < len(self._cues)):
            self.set_cues(list(self._cues), self._duration_ms)
            return
        old = self._cues[index]
        self._cues[index] = cue
        self._starts[index] = cue.start_ms
        self._ends[index] = cue.end_ms
        if old.start_ms != cue.start_ms or old.end_ms != cue.end_ms:
            self._cues_revision += 1
            self.update()
            return
        # 仅文本变化：若该块在当前缩放下窄于文字绘制阈值（或不在视窗内），
        # 静态像素层完全不变，无需让整层缓存失效重绘。
        if self._duration_ms <= 0:
            return
        view_start, view_end = self._view_start_ms, self._view_end_ms
        if cue.end_ms <= view_start or cue.start_ms >= view_end:
            return
        span_ms = min(cue.end_ms, view_end) - max(cue.start_ms, view_start)
        span_px = span_ms * (max(11.0, float(self.width()) - 10.0) - 10.0) / float(max(1, view_end - view_start))
        if span_px < 26.0:
            return
        self._cues_revision += 1
        self.update()

    def set_waveform_loading(self, loading: bool) -> None:
        value = bool(loading)
        if value != self._wave_loading:
            self._wave_loading = value
            self._wave_revision += 1
        self.update()

    def set_waveform(self, envelope) -> None:
        """接收 EnergyEnvelope，把 dB 电平归一化成 0..1 的波形幅度。"""
        self._wave_loading = False
        self._wave_revision += 1
        if envelope is None or getattr(envelope, "frame_ms", 0) <= 0 or not getattr(envelope, "db", ()):
            self._wave_amp = ()
            self._wave_rms = ()
            self._wave_active = ()
            self._wave_levels = []
            self.update()
            return
        levels = envelope.db
        peak = max(levels)
        floor = peak - 48.0
        span = max(1.0, peak - floor)
        self._wave_frame_ms = int(envelope.frame_ms)
        rms = tuple(max(0.0, min(1.0, (v - floor) / span)) for v in levels)
        raw_peak = tuple(getattr(envelope, "peak", ()) or ())
        if len(raw_peak) == len(levels):
            peak_max = max(raw_peak) if raw_peak else 0.0
            scale = peak_max if peak_max > 1e-9 else 1.0
            self._wave_amp = tuple(max(0.0, min(1.0, p / scale)) for p in raw_peak)
        else:
            self._wave_amp = rms
        self._wave_rms = rms
        raw_active = tuple(getattr(envelope, "active", ()) or ())
        self._wave_active = raw_active if len(raw_active) == len(levels) else tuple(v >= peak - 38.0 for v in levels)
        self._rebuild_wave_levels()
        self.update()

    def _rebuild_wave_levels(self) -> None:
        """构建多级峰值/RMS/活动金字塔；有 C++ 扩展时用原生批处理。"""
        if not self._wave_amp:
            self._wave_levels = []
            return
        peaks = list(self._wave_amp)
        rms = list(self._wave_rms)
        active = [1 if v else 0 for v in self._wave_active]
        base_frame_ms = max(1, self._wave_frame_ms)
        levels: list[tuple[bytes, bytes, bytes, int, int]] = []
        native = media_core._native
        if native is not None:
            try:
                raw_levels = native.build_waveform_pyramid(
                    array("f", peaks).tobytes(), array("f", rms).tobytes(), bytes(active)
                )
                for idx, (pb, rb, ab) in enumerate(raw_levels):
                    levels.append((bytes(pb), bytes(rb), bytes(ab), base_frame_ms << idx, len(ab)))
                self._wave_levels = levels
                return
            except Exception:
                levels = []
        frame_ms = base_frame_ms
        while peaks:
            levels.append((
                array("f", peaks).tobytes(), array("f", rms).tobytes(),
                bytes(active), frame_ms, len(peaks),
            ))
            if len(peaks) == 1:
                break
            next_count = (len(peaks) + 1) // 2
            next_p, next_r, next_a = [], [], []
            for i in range(next_count):
                a = i * 2
                b = min(a + 1, len(peaks) - 1)
                next_p.append(max(peaks[a], peaks[b]))
                next_r.append(max(rms[a], rms[b]))
                next_a.append(active[a] | active[b])
            peaks, rms, active = next_p, next_r, next_a
            frame_ms *= 2
        self._wave_levels = levels

    def set_position(self, position_ms: int) -> None:
        self._position_ms = max(0, int(position_ms))
        if self._zoom > 1.0 + 1e-9 and self._duration_ms > 0:
            span = max(1, self._view_end_ms - self._view_start_ms)
            if self._position_ms < self._view_start_ms or self._position_ms > self._view_end_ms:
                new_start = self._position_ms - span * 0.1
                self.set_view_start(int(round(new_start)))
        self.update()

    def set_selected(self, indices) -> None:
        if isinstance(indices, int):
            items = {indices}
        else:
            items = {int(i) for i in indices}
        self._selected_set = {i for i in items if 0 <= i < len(self._cues)}
        self._selected_index = next(iter(self._selected_set)) if len(self._selected_set) == 1 else -1
        self.update()

    def _view_span(self) -> int:
        if self._duration_ms <= 0:
            return 0
        return max(1, int(round(self._duration_ms / max(1.0, self._zoom))))

    def set_view_start(self, start_ms: int) -> None:
        if self._duration_ms <= 0:
            return
        span = self._view_span() if self._zoom > 1.0 + 1e-9 else self._duration_ms
        start = max(0, min(int(start_ms), max(0, self._duration_ms - span)))
        if start == self._view_start_ms and self._view_start_ms + span == self._view_end_ms:
            return
        self._view_start_ms = start
        self._view_end_ms = min(self._duration_ms, start + span)
        self.viewChanged.emit(self._view_start_ms, self._view_end_ms, self._zoom)
        self.update()

    def zoom_by(self, factor: float, *, anchor_ms: int | None = None) -> None:
        if self._duration_ms <= 0:
            return
        new_zoom = max(1.0, min(256.0, self._zoom * float(factor)))
        if abs(new_zoom - self._zoom) < 1e-9:
            return
        old_span = max(1, self._view_end_ms - self._view_start_ms)
        if anchor_ms is None:
            anchor = self._position_ms if self._view_start_ms <= self._position_ms <= self._view_end_ms else (self._view_start_ms + self._view_end_ms) // 2
        else:
            anchor = max(self._view_start_ms, min(self._view_end_ms, int(anchor_ms)))
        ratio = (anchor - self._view_start_ms) / float(old_span)
        self._zoom = new_zoom
        new_span = self._view_span()
        start = int(round(anchor - ratio * new_span))
        start = max(0, min(start, max(0, self._duration_ms - new_span)))
        self._view_start_ms = start
        self._view_end_ms = min(self._duration_ms, start + new_span)
        self.viewChanged.emit(self._view_start_ms, self._view_end_ms, self._zoom)
        self.update()

    def reset_zoom(self) -> None:
        if self._duration_ms <= 0:
            return
        self._zoom = 1.0
        self._view_start_ms = 0
        self._view_end_ms = self._duration_ms
        self.viewChanged.emit(self._view_start_ms, self._view_end_ms, self._zoom)
        self.update()

    def _x_for_ms(self, ms: int) -> float:
        left, right = 10.0, max(11.0, float(self.width()) - 10.0)
        span = max(1, self._view_end_ms - self._view_start_ms)
        return left + (right - left) * ((ms - self._view_start_ms) / float(span))

    def _ms_for_x(self, x: float) -> int:
        left, right = 10.0, max(11.0, float(self.width()) - 10.0)
        ratio = max(0.0, min(1.0, (x - left) / max(1.0, right - left)))
        span = max(1, self._view_end_ms - self._view_start_ms)
        return int(round(self._view_start_ms + ratio * span))

    def _cue_at(self, ms: int) -> int:
        idx = bisect.bisect_right(self._starts, ms) - 1
        if 0 <= idx < len(self._cues) and self._cues[idx].start_ms <= ms < self._cues[idx].end_ms:
            return idx
        return -1

    def _visible_indices(self, start_ms: int, end_ms: int) -> range:
        """用二分查找只返回与当前缩放视窗相交的字幕下标，避免遍历全部条目。"""
        if not self._cues or not self._ends:
            return range(0, 0)
        first = bisect.bisect_right(self._ends, start_ms)
        last = bisect.bisect_left(self._starts, end_ms)
        return range(first, max(first, last))

    def _display_range(self, idx: int) -> tuple[int, int]:
        cue = self._cues[idx]
        start, end = cue.start_ms, cue.end_ms
        if idx == self._drag_index:
            if self._drag_edge == "start":
                start = self._drag_time
            elif self._drag_edge == "end":
                end = self._drag_time
        return start, end

    def _edge_at(self, x: float, y: float) -> tuple[int, str]:
        if not (70.0 <= y <= 104.0):
            return -1, ""
        best: tuple[float, int, str] | None = None
        # 已选中的字幕手柄优先，其次才允许直接抓取其他字幕块的边缘
        visible = list(self._visible_indices(self._view_start_ms, self._view_end_ms))
        ordered = sorted(visible, key=lambda i: (i not in self._selected_set, i))
        for idx in ordered:
            start, end = self._display_range(idx)
            for edge, ms in (("start", start), ("end", end)):
                dist = abs(self._x_for_ms(ms) - x)
                if dist <= 7.5 and (best is None or dist < best[0]):
                    best = (dist, idx, edge)
        if best is None:
            return -1, ""
        return best[1], best[2]

    def _ensure_wave_layer(self) -> QPixmap:
        """只在尺寸、缩放视窗或波形数据变化时重绘波形，播放移动时复用 QPixmap。"""
        width, height = max(1, self.width()), max(1, self.height())
        key = (width, height, self._view_start_ms, self._view_end_ms, self._wave_revision)
        if self._wave_layer_cache is not None and self._wave_cache_key == key:
            return self._wave_layer_cache
        native = media_core._native
        if native is not None and self._wave_levels and self._wave_amp:
            try:
                span = max(1, self._view_end_ms - self._view_start_ms)
                chosen = self._wave_levels[0]
                for level in self._wave_levels:
                    if span / float(level[3]) >= width * 0.45:
                        chosen = level
                    else:
                        break
                rgba = native.render_waveform_rgba(
                    chosen[0], chosen[1], chosen[2], chosen[3],
                    self._view_start_ms, self._view_end_ms, width, height,
                )
                if rgba:
                    image = QImage(
                        rgba, width, height, width * 4, QImage.Format.Format_RGBA8888
                    ).copy()
                    pixmap = QPixmap.fromImage(image)
                    if not pixmap.isNull():
                        self._wave_layer_cache = pixmap
                        self._wave_cache_key = key
                        self._wave_cache_builds += 1
                        return pixmap
            except Exception:
                pass
        pixmap = QPixmap(width, height)
        pixmap.fill(Qt.GlobalColor.transparent)
        p = QPainter(pixmap)
        p.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        left, right = 10.0, max(11.0, float(width) - 10.0)
        center, half = 37.0, 27.0
        view_start = self._view_start_ms
        view_span = max(1, self._view_end_ms - view_start)
        if self._wave_amp:
            n = len(self._wave_amp)
            frame_ms = max(1, self._wave_frame_ms)
            total_wave_ms = n * frame_ms
            ms_per_px = view_span / max(1.0, right - left)
            for px in range(int(left), int(right) + 1):
                ms = view_start + (px - left) / max(1.0, right - left) * view_span
                if ms < 0:
                    continue
                if ms >= total_wave_ms:
                    break
                f0 = max(0, int(ms // frame_ms))
                f1 = max(f0 + 1, int(((ms + ms_per_px) // frame_ms)) + 1)
                upper = min(n, f1)
                amp = max(self._wave_amp[f0:upper], default=0.0)
                active = any(self._wave_active[f0:upper])
                if active:
                    p.fillRect(px, int(center - half), 1, int(half * 2), QColor("#0F2A23"))
                if amp > 0.008:
                    peak_h = max(1.0, amp * half)
                    p.setPen(QPen(QColor("#3A9278"), 1))
                    p.drawLine(px, int(round(center - peak_h)), px, int(round(center + peak_h)))
                    rms_amp = max(self._wave_rms[f0:upper], default=0.0) if self._wave_rms else amp
                    rms_h = max(0.0, min(amp, rms_amp) * half)
                    if rms_h > 0.5:
                        p.setPen(QPen(QColor("#8CE9CB"), 1))
                        p.drawLine(px, int(round(center - rms_h)), px, int(round(center + rms_h)))
        elif self._wave_loading:
            p.setPen(QColor("#547268"))
            p.drawText(QRectF(left, center - 12, right - left, 24), Qt.AlignmentFlag.AlignCenter, tr("正在分析音频波形…"))
        p.end()
        self._wave_layer_cache = pixmap
        self._wave_cache_key = key
        self._wave_cache_builds += 1
        return pixmap

    def _ensure_cue_layer(self) -> QPixmap:
        """缓存字幕块、选中手柄与时间标签；播放时只重画动态播放头。"""
        width, height = max(1, self.width()), max(1, self.height())
        key = (
            width,
            height,
            self._view_start_ms,
            self._view_end_ms,
            self._cues_revision,
            tuple(sorted(self._selected_set)),
            self._drag_index,
            self._drag_edge,
            self._drag_time if self._drag_index >= 0 else 0,
        )
        if self._cue_layer_cache is not None and self._cue_cache_key == key:
            return self._cue_layer_cache

        pixmap = QPixmap(width, height)
        pixmap.fill(Qt.GlobalColor.transparent)
        p = QPainter(pixmap)
        p.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        left, right = 10.0, max(11.0, float(width) - 10.0)
        view_start = self._view_start_ms
        view_end = self._view_end_ms
        visible_indices = self._visible_indices(view_start, view_end)
        self._painted_cues = len(visible_indices)
        cues = self._cues
        selected = self._selected_set
        drag_index = self._drag_index
        drag_edge = self._drag_edge
        drag_time = self._drag_time
        scale = (right - left) / float(max(1, view_end - view_start))
        normal_brush = _TL_CUE_BRUSH
        # 先连续绘制普通块（不逐条切换画刷/画笔），选中块与文字最后统一叠加。
        p.setBrush(normal_brush)
        p.setPen(_TL_CUE_PEN)
        wide_blocks: list[tuple[QRectF, int]] = []
        selected_blocks: list[tuple[QRectF, int]] = []
        narrow_rects: list[QRect] = []
        for idx in visible_indices:
            cue = cues[idx]
            start = cue.start_ms
            end = cue.end_ms
            if idx == drag_index:
                if drag_edge == "start":
                    start = drag_time
                elif drag_edge == "end":
                    end = drag_time
            if start < view_start:
                start = view_start
            if end > view_end:
                end = view_end
            x1 = left + (start - view_start) * scale
            x2 = left + (end - view_start) * scale
            span_px = x2 - x1
            if span_px < 3.0:
                span_px = 3.0
            rect = QRectF(x1, 76.0, span_px, 18.0)
            if idx in selected:
                selected_blocks.append((rect, idx))
            elif x2 - x1 < 6.0:
                # 远景缩放时每条只有 1-3 像素宽：收集成整数矩形一次性批量填充。
                narrow_rects.append(QRect(int(x1), 76, max(3, int(x2 - x1)), 18))
            else:
                p.drawRoundedRect(rect, 4, 4)
                if span_px >= 26.0:
                    wide_blocks.append((rect, idx))
        if narrow_rects:
            p.setPen(Qt.PenStyle.NoPen)
            p.setBrush(normal_brush)
            p.drawRects(narrow_rects)
        if selected_blocks:
            p.setBrush(_TL_CUE_SEL_BRUSH)
            p.setPen(_TL_CUE_SEL_PEN)
            for rect, idx in selected_blocks:
                p.drawRoundedRect(rect, 4, 4)
                if rect.width() >= 26.0:
                    wide_blocks.append((rect, idx))
        if wide_blocks:
            p.setPen(_TL_CUE_TEXT_PEN)
            align = _TL_ALIGN_LEFT_VCENTER
            for rect, idx in wide_blocks:
                p.drawText(
                    rect.adjusted(4, 0, -3, 0),
                    align,
                    _short_text(cues[idx].text, max(2, int(rect.width() // 9))),
                )
        if selected:
            p.setPen(_TL_HANDLE_PEN)
            p.setBrush(_TL_HANDLE_BRUSH)
            cue_count = len(cues)
            for idx in selected:
                if not (0 <= idx < cue_count):
                    continue
                start, end = self._display_range(idx)
                for edge_ms in (start, end):
                    if view_start <= edge_ms <= view_end:
                        hx = left + (edge_ms - view_start) * scale
                        p.drawRoundedRect(QRectF(hx - 2.5, 73, 5, 24), 2.5, 2.5)
        p.setPen(_TL_AXIS_TEXT_PEN)
        start_text = format_srt_time(view_start)[:11]
        end_text = format_srt_time(view_end)[:11]
        p.drawText(QRectF(left, height - 15, 90, 13), Qt.AlignmentFlag.AlignLeft, start_text)
        p.drawText(QRectF(right - 90, height - 15, 90, 13), Qt.AlignmentFlag.AlignRight, end_text)
        p.end()
        self._cue_layer_cache = pixmap
        self._cue_cache_key = key
        self._cue_cache_builds += 1
        return pixmap

    def _paint_active_overlay(self, p: QPainter) -> None:
        """只绘制当前播放位置命中的字幕块，不触发静态 QPixmap 重建。"""
        idx = self._cue_at(self._position_ms)
        if not (0 <= idx < len(self._cues)):
            return
        start, end = self._display_range(idx)
        view_start = self._view_start_ms
        if end <= view_start or start >= self._view_end_ms:
            return
        x1 = self._x_for_ms(max(start, view_start))
        x2 = self._x_for_ms(min(end, self._view_end_ms))
        rect = QRectF(x1, 76, max(3.0, x2 - x1), 18)
        p.setBrush(QColor("#BDF475"))
        p.setPen(QPen(QColor("#E7FFC3"), 1.1))
        p.drawRoundedRect(rect, 4, 4)
        if rect.width() >= 26:
            p.setPen(QColor("#07130F"))
            p.drawText(
                rect.adjusted(4, 0, -3, 0),
                Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignLeft,
                _short_text(self._cues[idx].text, max(2, int(rect.width() // 9))),
            )
        if idx in self._selected_set:
            # 缓存层已有手柄；活动高亮覆盖块体后补画一次，保持手柄始终位于最上层。
            p.setPen(QPen(QColor("#DFFFC1"), 1.4))
            p.setBrush(QColor("#DFFFC1"))
            for edge_ms in (start, end):
                if view_start <= edge_ms <= self._view_end_ms:
                    hx = self._x_for_ms(edge_ms)
                    p.drawRoundedRect(QRectF(hx - 2.5, 73, 5, 24), 2.5, 2.5)

    def paintEvent(self, event) -> None:  # noqa: N802
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        outer = QRectF(0.5, 0.5, max(1.0, self.width() - 1.0), max(1.0, self.height() - 1.0))
        p.setPen(QPen(QColor("#233A32"), 1))
        p.setBrush(QColor("#091310"))
        p.drawRoundedRect(outer, 10, 10)
        if self._duration_ms <= 0:
            p.setPen(QColor("#789188"))
            p.drawText(self.rect(), Qt.AlignmentFlag.AlignCenter, tr("暂无字幕 · 点击上方“新字幕”添加"))
            p.end()
            return
        left, right = 10.0, max(11.0, float(self.width()) - 10.0)
        center = 37.0
        half = 27.0
        view_start = self._view_start_ms
        view_span = max(1, self._view_end_ms - view_start)
        p.setPen(QPen(QColor("#1B3029"), 1))
        for i in range(5):
            x = left + (right - left) * i / 4.0
            p.drawLine(int(x), 6, int(x), 100)
        p.setPen(QPen(QColor("#1B3A31"), 1))
        p.drawLine(int(left), int(center), int(right), int(center))
        # 波形与字幕装饰分为两个独立静态层；播放时只重画笔头，避免每帧重排文字与块。
        p.drawPixmap(0, 0, self._ensure_wave_layer())
        p.drawPixmap(0, 0, self._ensure_cue_layer())
        self._paint_active_overlay(p)
        # 播放头
        if view_start <= self._position_ms <= self._view_end_ms:
            px = self._x_for_ms(self._position_ms)
            p.setPen(QPen(QColor("#FFCF70"), 2))
            p.drawLine(int(px), 5, int(px), 101)
            p.setPen(Qt.PenStyle.NoPen)
            p.setBrush(QColor("#FFCF70"))
            p.drawEllipse(QRectF(px - 4, 2, 8, 8))
        p.end()

    def mousePressEvent(self, event) -> None:  # noqa: N802
        if event.button() == Qt.MouseButton.LeftButton and self._duration_ms > 0:
            pos = event.position()
            idx, edge = self._edge_at(pos.x(), pos.y())
            if idx >= 0:
                self._drag_index = idx
                self._drag_edge = edge
                cue = self._cues[idx]
                self._drag_time = cue.start_ms if edge == "start" else cue.end_ms
                self.cueClicked.emit(idx)
                self.update()
                event.accept()
                return
            ms = self._ms_for_x(pos.x())
            cue_idx = self._cue_at(ms)
            if cue_idx >= 0:
                self.cueClicked.emit(cue_idx)
            self._scrubbing = True
            self.seekRequested.emit(ms)
            event.accept()
            return
        super().mousePressEvent(event)

    def mouseMoveEvent(self, event) -> None:  # noqa: N802
        pos = event.position()
        if self._drag_index >= 0 and (event.buttons() & Qt.MouseButton.LeftButton) and self._duration_ms > 0:
            ms = self._ms_for_x(pos.x())
            idx = self._drag_index
            cue = self._cues[idx]
            if self._drag_edge == "start":
                lower = self._cues[idx - 1].end_ms if idx > 0 else 0
                self._drag_time = max(lower, min(cue.end_ms - 1, ms))
            else:
                upper = self._cues[idx + 1].start_ms if idx + 1 < len(self._cues) else self._duration_ms
                self._drag_time = max(cue.start_ms + 1, min(upper, ms))
            start, end = self._display_range(idx)
            self.boundaryChanging.emit(idx, start, end)
            self.update()
            event.accept()
            return
        if self._scrubbing and self._duration_ms > 0:
            self.seekRequested.emit(self._ms_for_x(pos.x()))
            event.accept()
            return
        hit_idx, _edge = self._edge_at(pos.x(), pos.y())
        self.setCursor(Qt.CursorShape.SizeHorCursor if hit_idx >= 0 else Qt.CursorShape.PointingHandCursor)
        super().mouseMoveEvent(event)

    def mouseReleaseEvent(self, event) -> None:  # noqa: N802
        pos = event.position()
        if self._drag_index >= 0 and event.button() == Qt.MouseButton.LeftButton:
            idx = self._drag_index
            start, end = self._display_range(idx)
            self._drag_index = -1
            self._drag_edge = ""
            self.boundaryCommitted.emit(idx, start, end)
            self.update()
            event.accept()
            return
        if self._scrubbing and event.button() == Qt.MouseButton.LeftButton:
            self._scrubbing = False
            if self._duration_ms > 0:
                self.seekRequested.emit(self._ms_for_x(pos.x()))
            event.accept()
            return
        super().mouseReleaseEvent(event)

    def wheelEvent(self, event) -> None:  # noqa: N802
        if self._duration_ms <= 0:
            super().wheelEvent(event)
            return
        delta = event.angleDelta().y() or event.angleDelta().x()
        if event.modifiers() & Qt.KeyboardModifier.ControlModifier:
            anchor = self._ms_for_x(event.position().x())
            self.zoom_by(1.25 if delta > 0 else 0.8, anchor_ms=anchor)
            event.accept()
            return
        if self._zoom > 1.0 + 1e-9 and delta:
            span = max(1, self._view_end_ms - self._view_start_ms)
            step = int(round(span * (0.12 if delta > 0 else -0.12)))
            self.set_view_start(self._view_start_ms - step)
            event.accept()
            return
        super().wheelEvent(event)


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


class SubtitleEditorDialog(QDialog):
    """字幕编辑器：表格 + 多行文本编辑 + 时间码修改 + 视频预览 + 时间轴联动。"""

    saved = Signal(str, int)

    @property
    def _undo_stack(self):
        """兼容旧测试/调用：历史栈现在保存的是增量区间而非整表快照。"""
        return self._history._undo_stack

    @property
    def _redo_stack(self):
        return self._history._redo_stack

    def __init__(
        self,
        parent: QWidget | None,
        *,
        srt_path: str | os.PathLike,
        media_path: str | os.PathLike | None = None,
        is_video: bool = True,
        duration_ms: int | None = None,
        txt_path: str | os.PathLike | None = None,
        enable_media: bool = True,
        max_line_chars: int = 16,
        draft_dir: str | os.PathLike | None = None,
        autosave_interval_ms: int = 2000,
        draft_restore: bool | None = None,
        media_tools=None,
        create_txt: bool = False,
        sync_txt_default: bool = True,
        project_path: str | os.PathLike | None = None,
    ):
        super().__init__(parent)
        self.setObjectName("subtitleEditor")
        self.setWindowTitle(tr("字幕编辑器 · 帧语", "Subtitle editor · FrameVoice"))
        self.setModal(True)
        self.resize(1260, 900)
        self.setMinimumSize(1080, 760)

        self.srt_path = Path(srt_path)
        self.media_path = Path(media_path) if media_path else None
        self._is_video = bool(is_video)
        self.txt_path = Path(txt_path) if txt_path else None
        self.max_line_chars = max(1, int(max_line_chars))
        self._quality_cache = SubtitleQualityCache(max_line_chars=self.max_line_chars)
        self._quality_issues: list = []
        self._issue_total = 0
        self._history = SubtitleHistory(max_entries=200)
        self._search_index = SubtitleSearchIndex()
        self._energy_envelope: EnergyEnvelope | None = None
        self.draft_dir = Path(draft_dir) if draft_dir is not None else get_data_dir() / "editor_drafts"
        self._draft_path = draft_file_path(self.draft_dir, self.srt_path)
        self._autosave_interval_ms = max(200, int(autosave_interval_ms))
        self._draft_timer: QTimer | None = None
        self._media_tools = media_tools
        self._create_txt = bool(create_txt)
        self._sync_txt_default = bool(sync_txt_default)
        self._project_path = Path(project_path).expanduser().resolve() if project_path else None
        self._preview_style_id = "classic"
        self._translation_cache = TranslationCache()
        self._last_word_alignment_payload: dict | None = None
        self._project_title = self.srt_path.stem
        project_snapshot = None
        if self._project_path is not None:
            try:
                project_snapshot = load_project_snapshot(self._project_path)
            except SubtitleProjectError as exc:
                raise SubtitleEditError(str(exc)) from exc
            self._preview_style_id = project_snapshot.preview_style_id if project_snapshot.preview_style_id in STYLE_BY_ID else "classic"
            self._translation_cache = TranslationCache(project_snapshot.translation_cache)
            self._last_word_alignment_payload = project_snapshot.word_alignment
            self._project_title = project_snapshot.title or self.srt_path.stem
        self._is_new_file = not self.srt_path.exists()
        if project_snapshot is not None:
            if self._is_new_file:
                self._base_mtime_ns = 0
                self._base_size = 0
            else:
                try:
                    stat = self.srt_path.stat()
                    self._base_mtime_ns = int(stat.st_mtime_ns)
                    self._base_size = int(stat.st_size)
                except OSError:
                    self._base_mtime_ns = 0
                    self._base_size = 0
            file_cues = list(project_snapshot.cues)
        elif self._is_new_file:
            self._base_mtime_ns = 0
            self._base_size = 0
            file_cues: list[Cue] = []
        else:
            try:
                stat = self.srt_path.stat()
                raw = self.srt_path.read_text(encoding="utf-8-sig")
            except OSError as exc:
                raise SubtitleEditError(tr("无法读取字幕文件：{error}", "Could not read subtitle file: {error}", error=exc)) from exc
            self._base_mtime_ns = int(stat.st_mtime_ns)
            self._base_size = int(stat.st_size)
            file_cues = parse_srt(raw)
        self.cues: list[Cue] = list(file_cues)
        self._saved_cues = tuple(file_cues)
        self._recovered_draft = False
        draft = None if project_snapshot is not None else load_editor_draft(self.draft_dir, self.srt_path)
        if draft is not None and draft.cues != tuple(file_cues):
            restore = draft_restore
            if restore is None:
                restore = ask_confirm(
                    parent, tr("发现未保存的字幕草稿", "Unsaved subtitle draft found"),
                    tr(
                        "检测到「{name}」上次有未保存的修改（草稿时间：{updated}）。\n\n是否恢复这些修改？",
                        "Found unsaved changes for “{name}” from the previous session (draft time: {updated}).\n\nRestore these changes?",
                        name=self.srt_path.name, updated=draft.updated_at or tr("未知", "Unknown"),
                    ),
                    confirm_text=tr("恢复草稿", "Restore draft"), cancel_text=tr("丢弃草稿", "Discard draft"),
                )
            if restore:
                self.cues = list(draft.cues)
                self._recovered_draft = True
            else:
                delete_editor_draft(self.draft_dir, self.srt_path)
                draft = None
        if draft is not None:
            if draft.preview_style_id in STYLE_BY_ID:
                self._preview_style_id = draft.preview_style_id
            if draft.translation_cache:
                self._translation_cache.merge_entries(draft.translation_cache)
            if draft.word_alignment is not None:
                self._last_word_alignment_payload = draft.word_alignment
        if project_snapshot is None:
            self._load_local_translation_cache()
        self._last_text_edit: tuple[int, float] | None = None
        self._updating_table = False
        self._updating_timeline_scroll = False
        self._updating_zoom_slider = False
        self._syncing_selection = False
        self._loading_text = False
        self._dirty = False
        self._position_ms = 0
        self._video_duration_ms = max(0, int(duration_ms or 0))
        self._active_index = -1
        self._find_dialog: FindReplaceDialog | None = None
        self._player = None
        self._audio = None
        self._video_widget = None
        self._loop_index = -1
        self._auto_pause_end = 0
        self._wave_worker: WaveformWorker | None = None
        self._wave_cache_dir = self.draft_dir.parent / "waveform_cache"
        self._wave_signature: tuple[int, int] | None = None
        self._background_task: BackgroundTask | None = None
        self._background_kind = ""
        self._close_after_cancel = False
        self._preview_overlay: SubtitlePreviewOverlay | None = None
        self.was_saved = False
        self.saved_count = len(self.cues)

        self._build_ui(is_video=is_video, enable_media=enable_media)
        retranslate_widget_tree(self)
        self._install_shortcuts()
        self._refresh_table(selected=0 if self.cues else -1)
        self._setup_autosave()
        self._start_waveform_loader(enable_media=enable_media)
        self._update_dirty_state()
        if self._recovered_draft:
            self._set_status(tr("已恢复上次未保存的草稿，请检查后按 Ctrl+S 保存"), tone="warn")
        else:
            self._set_status(
                tr("已载入 {count} 条字幕", "Loaded {count} subtitles", count=len(self.cues))
                if self.cues else tr("还没有字幕，点击“新字幕”开始编辑"),
                tone="muted",
            )

    # ------------------------------------------------------------------ UI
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

    def _init_player(self, *, enable_media: bool) -> None:
        if not enable_media or QMediaPlayer is None or QAudioOutput is None:
            return
        try:
            self._player = QMediaPlayer(self)
            self._audio = QAudioOutput(self)
            self._audio.setVolume(0.85)
            self._player.setAudioOutput(self._audio)
            if self._video_widget is not None:
                self._player.setVideoOutput(self._video_widget)
            self._player.positionChanged.connect(self._on_player_position)
            self._player.durationChanged.connect(self._on_player_duration)
            self._player.playbackStateChanged.connect(self._on_playback_state)
            self._player.errorOccurred.connect(self._on_player_error)
            if self.media_path is not None and self.media_path.is_file():
                self._player.setSource(QUrl.fromLocalFile(str(self.media_path)))
            elif self.media_path is not None:
                self.media_hint.setText(tr("找不到媒体文件：{name}", "Media file not found: {name}", name=self.media_path.name))
        except Exception as exc:  # 媒体后端不可用时降级为纯字幕编辑
            self._player = None
            self._audio = None
            self.media_hint.setText(tr("媒体预览不可用：{error}", "Media preview unavailable: {error}", error=redact_text(exc, limit=120)))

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

    def _install_shortcuts(self) -> None:
        self._shortcuts: list[QShortcut] = []
        for sequence, slot in (
            ("Ctrl+S", self._save),
            ("Ctrl+Z", self._undo),
            ("Ctrl+Y", self._redo),
            ("Ctrl+Shift+Z", self._redo),
            ("Ctrl+Space", self._toggle_play),
            ("Ctrl+F", self._open_find_replace),
            ("Ctrl+E", self._open_export_dialog),
            ("Ctrl+Shift+S", self._save_project_dialog),
            ("F8", lambda: self._go_to_adjacent_issue(1)),
            ("Shift+F8", lambda: self._go_to_adjacent_issue(-1)),
        ):
            shortcut = QShortcut(QKeySequence(sequence), self)
            shortcut.activated.connect(slot)
            self._shortcuts.append(shortcut)

    def _start_waveform_loader(self, *, enable_media: bool) -> None:
        if not enable_media or self.media_path is None or not self.media_path.is_file():
            self._energy_envelope = None
            self.timeline.set_waveform(None)
            return
        try:
            stat = self.media_path.stat()
            self._wave_signature = (int(stat.st_size), int(stat.st_mtime_ns))
            cached = load_waveform_cache(
                self._wave_cache_dir, self.media_path,
                size=self._wave_signature[0], mtime_ns=self._wave_signature[1],
            )
            if cached is not None:
                self._energy_envelope = cached
                self.timeline.set_waveform(cached)
                return
        except OSError:
            self._wave_signature = None
        self.timeline.set_waveform_loading(True)
        self._energy_envelope = None
        worker = WaveformWorker(self.media_path, self._media_tools, self)
        worker.loaded.connect(self._on_waveform_loaded, Qt.ConnectionType.QueuedConnection)
        self._wave_worker = worker
        worker.start()

    def _on_waveform_loaded(self, envelope) -> None:
        worker = self._wave_worker
        self._wave_worker = None
        if worker is not None:
            worker.deleteLater()
        if envelope is not None and self.media_path is not None and self._wave_signature is not None:
            try:
                save_waveform_cache(
                    self._wave_cache_dir, self.media_path, envelope,
                    size=self._wave_signature[0], mtime_ns=self._wave_signature[1],
                )
            except OSError:
                pass
        self._energy_envelope = envelope if isinstance(envelope, EnergyEnvelope) else None
        self.timeline.set_waveform(envelope)
        self._sync_actions()

    def _stop_waveform_loader(self) -> None:
        worker = self._wave_worker
        self._wave_worker = None
        if worker is not None:
            worker.cancel()
            worker.deleteLater()

    def _setup_autosave(self) -> None:
        timer = QTimer(self)
        timer.setInterval(self._autosave_interval_ms)
        timer.timeout.connect(self._autosave_tick)
        timer.start()
        self._draft_timer = timer

    def _autosave_tick(self) -> None:
        """定时保存未保存草稿；尚未通过最终校验的编辑内容也会保留。"""
        if self._dirty:
            try:
                save_editor_draft(
                    self.draft_dir, self.srt_path, self.cues,
                    base_mtime_ns=self._base_mtime_ns, base_size=self._base_size,
                    preview_style_id=self._preview_style_id,
                    translation_cache=self._translation_cache.to_entries(),
                    word_alignment=self._last_word_alignment_payload,
                )
            except OSError:
                pass
            if self._project_path is not None:
                self._persist_project_quietly()
        elif self._draft_path.exists():
            delete_editor_draft(self.draft_dir, self.srt_path)

    # -------------------------------------------------------------- helpers
    def cue_count(self) -> int:
        return len(self.cues)

    def _timeline_duration(self) -> int:
        return max(
            self._video_duration_ms,
            self._player.duration() if self._player is not None else 0,
            max((c.end_ms for c in self.cues), default=0),
        )

    def _selected_rows(self) -> list[int]:
        model = self.table.selectionModel()
        if model is None:
            return []
        rows: set[int] = set()
        for idx in model.selectedRows():
            source = self._table_model.source_row(idx.row())
            if 0 <= source < len(self.cues):
                rows.add(source)
        return sorted(rows)

    def _source_row(self, view_row: int) -> int:
        return self._table_model.source_row(int(view_row))

    def _view_row(self, source_row: int) -> int:
        return self._table_model.view_row(int(source_row))

    def _selected_index(self) -> int:
        rows = self._selected_rows()
        return rows[0] if len(rows) == 1 else -1

    def _set_status(self, message: str, *, tone: str = "muted") -> None:
        self.status_label.setText(message)
        _set_widget_tone(self.status_label, tone)

    def _sync_actions(self) -> None:
        rows = self._selected_rows()
        row = rows[0] if len(rows) == 1 else -1
        busy = self._background_task is not None
        self.btn_delete.setEnabled(bool(rows) and not busy)
        self.btn_merge.setEnabled(0 <= row < len(self.cues) - 1 and not busy)
        cue = self.cues[row] if row >= 0 else None
        can_split = cue is not None and cue.start_ms < self._position_ms < cue.end_ms and len("".join(cue.text.split())) >= 2
        self.btn_split.setEnabled(can_split and not busy)
        self.btn_undo.setEnabled(self._history.can_undo and not busy)
        self.btn_redo.setEnabled(self._history.can_redo and not busy)
        self.btn_save.setEnabled(self._dirty and not busy)
        self.btn_add.setEnabled(not busy and not (self._video_duration_ms > 0 and self._position_ms >= self._video_duration_ms))
        for btn in (self.btn_batch_left, self.btn_batch_right, self.btn_extend, self.btn_shrink, self.btn_batch_delete):
            btn.setEnabled(bool(rows) and not busy)
        media_ready = self.media_path is not None and self.media_path.is_file()
        self.btn_translate.setEnabled(bool(self.cues) and not busy)
        self.btn_word_align.setEnabled(bool(self.cues) and self._energy_envelope is not None and not busy)
        self.btn_burn.setEnabled(
            not busy and bool(self.cues) and self._is_video and media_ready and self._video_duration_ms > 0
        )
        self.btn_video_edit.setEnabled(not busy)
        self.btn_export.setEnabled(not busy)
        self.btn_open_project.setEnabled(not busy)
        self.btn_save_project.setEnabled(not busy)
        self.btn_prev_issue.setEnabled(self._issue_total > 0)
        self.btn_next_issue.setEnabled(self._issue_total > 0)
        if hasattr(self, "batch_bar"):
            self.batch_bar.setVisible(len(rows) > 1 and not busy)
            self.batch_count_label.setText(tr("已选 {count} 条", "{count} selected", count=len(rows)))
        selected_text = tr(" · 已选 {count} 条", " · {count} selected", count=len(rows)) if len(rows) > 1 else ""
        self.count_label.setText(tr("{count} 条字幕{selected}", "{count} subtitles{selected}", count=len(self.cues), selected=selected_text))
        self.list_label.setText(tr("字幕列表 · {count} 条{selected}", "Subtitle list · {count} cues{selected}", count=len(self.cues), selected=selected_text))
        if hasattr(self, "filter_count_label"):
            self.filter_count_label.setText(tr(
                "显示 {visible} / {total}", "{visible}/{total}",
                visible=self._table_model.rowCount(), total=len(self.cues),
            ))

    def _update_dirty_state(self) -> None:
        dirty = tuple(self.cues) != self._saved_cues
        changed = dirty != self._dirty
        self._dirty = dirty
        if changed:
            if dirty:
                self._set_status(tr("● 有未保存的修改", "● Unsaved changes"), tone="warn")
            else:
                self._set_status(tr("已保存 · {count} 条字幕", "Saved · {count} subtitles", count=len(self.cues)), tone="success")
        self._sync_actions()

    def _record_undo(self, text_row: int | None = None) -> None:
        now = time.monotonic()
        # 防御性收尾：正常情况下每个编辑动作写入后都会立即调用 _commit_undo。
        if self._history._pending_before is not None:
            self._history.commit(self.cues, now=now)
        key = ("text", int(text_row)) if text_row is not None else None
        self._history.begin(self.cues, coalesce_key=key, now=now)
        if text_row is not None:
            self._last_text_edit = (text_row, now)
        else:
            self._last_text_edit = None

    def _commit_undo(self) -> None:
        self._history.commit(self.cues, now=time.monotonic())

    def _on_search_changed(self, *_args) -> None:
        self._apply_table_filter(preserve_selection=True)

    def _on_case_sensitive_changed(self, checked: bool) -> None:
        self._search_index.case_sensitive = bool(checked)
        self._apply_table_filter(preserve_selection=True)

    def _on_quality_filter_changed(self, *_args) -> None:
        self._apply_table_filter(preserve_selection=True)

    def _apply_table_filter(self, *, preserve_selection: bool = False) -> None:
        """把文本索引结果与质量筛选求交，再交给虚拟化模型显示。"""
        if not hasattr(self, "_table_model"):
            return
        previous = self._selected_rows() if preserve_selection else []
        query = self.search_edit.text() if hasattr(self, "search_edit") else ""
        mode = str(self.filter_combo.currentData()) if hasattr(self, "filter_combo") else "all"
        issues = getattr(self, "_quality_issues", [])
        if mode == "all":
            # 无查询词时不生成整份下标列表，直接把 None 交给模型表示不过滤。
            filtered = self._search_index.search(query) if query else None
        else:
            base = self._search_index.search(query) if query else range(len(self.cues))
            if mode == "issues":
                filtered = [r for r in base if r < len(issues) and bool(issues[r])]
            elif mode == "error":
                filtered = [r for r in base if r < len(issues) and any(i.severity == "error" for i in issues[r])]
            elif mode == "warning":
                filtered = [r for r in base if r < len(issues) and any(i.severity == "warning" for i in issues[r])]
            else:
                filtered = list(base)
        self._table_model.set_filtered_rows(filtered)
        visible_count = self._table_model.rowCount()
        if hasattr(self, "filter_count_label"):
            self.filter_count_label.setText(tr(
                "显示 {visible} / {total}", "{visible}/{total}",
                visible=visible_count, total=len(self.cues),
            ))
        if preserve_selection:
            visible_previous = [r for r in previous if self._view_row(r) >= 0]
            self._select_rows(visible_previous, scroll=False)
        else:
            self._sync_actions()

    def _reveal_source_row(self, row: int) -> bool:
        """查找/时间轴定位到被筛选隐藏的字幕时，清除筛选并显示目标行。"""
        if not (0 <= row < len(self.cues)):
            return False
        if self._view_row(row) < 0:
            self.search_edit.blockSignals(True)
            self.filter_combo.blockSignals(True)
            self.search_edit.clear()
            self.filter_combo.setCurrentIndex(0)
            self.search_edit.blockSignals(False)
            self.filter_combo.blockSignals(False)
            self._apply_table_filter(preserve_selection=False)
        return self._view_row(row) >= 0

    def _refresh_table(self, selected: int | list[int] | None = None) -> None:
        previous_rows = self._selected_rows()
        # 文本未变化（平移 / 调整时长等）时 update 只做一次线性比较，避免整份重建索引。
        self._search_index.update(self.cues)
        self._updating_table = True
        self._table_model.refresh_all()
        self._updating_table = False
        self._refresh_quality()
        self._apply_table_filter(preserve_selection=False)
        duration = self._timeline_duration()
        self._video_duration_ms = max(self._video_duration_ms, 0)
        self.time_slider.blockSignals(True)
        self.time_slider.setRange(0, max(1, duration))
        self.time_slider.setValue(min(self._position_ms, max(1, duration)))
        self.time_slider.blockSignals(False)
        self.timeline.set_cues(self.cues, duration)
        if self._preview_overlay is not None:
            self._preview_overlay.set_cues(self.cues)
            self._preview_overlay.set_position(self._position_ms)
        if selected is None:
            rows = previous_rows
        elif isinstance(selected, int):
            rows = [selected] if 0 <= selected < len(self.cues) else []
        else:
            rows = sorted({int(r) for r in selected if 0 <= int(r) < len(self.cues)})
        self._select_rows(rows, scroll=len(rows) == 1)
        self._active_index = -1
        self._update_active_index(scroll=False)
        self._sync_actions()

    def _refresh_quality(self) -> None:
        self._quality_issues = self._quality_cache.update(self.cues)
        errors = self._quality_cache.error_count
        warnings = self._quality_cache.warning_count
        self._issue_total = self._quality_cache.issue_count
        self._table_model.refresh_quality(self._quality_cache.last_changed)
        if errors:
            self.quality_label.setText(
                tr("质量检查：{errors} 个错误 · {warnings} 个警告", "Quality check: {errors} errors · {warnings} warnings", errors=errors, warnings=warnings)
                if errors != 1 or warnings != 1 else
                tr("质量检查：1 个错误 · 1 个警告", "Quality check: 1 error · 1 warning")
            )
            tone = "danger"
        elif warnings:
            self.quality_label.setText(
                tr("质量检查：1 个警告", "Quality check: 1 warning") if warnings == 1 else
                tr("质量检查：{warnings} 个警告", "Quality check: {warnings} warnings", warnings=warnings)
            )
            tone = "warn"
        else:
            self.quality_label.setText(tr("质量检查：全部通过 ✓"))
            tone = "success"
        _set_widget_tone(self.quality_label, tone)
        self._update_issue_label()

    def _update_issue_label(self) -> None:
        row = self._selected_index()
        issues = self._quality_issues[row] if 0 <= row < len(getattr(self, "_quality_issues", [])) else ()
        if not issues:
            self.issue_label.setText(tr("当前条：格式正常") if row >= 0 else "")
            tone = "ok"
        else:
            lines = [
                (tr("错误：") if i.severity == "error" else tr("建议：")) + localize_issue_message(i)
                for i in issues
            ]
            self.issue_label.setText("\n".join(lines))
            tone = "danger" if any(i.severity == "error" for i in issues) else "warn"
        self.issue_label.setVisible(bool(self.issue_label.text().strip()))
        _set_widget_tone(self.issue_label, tone)

    def _go_to_adjacent_issue(self, direction: int) -> bool:
        """F8 / Shift+F8：按源字幕顺序循环定位下一条或上一条质量问题。"""
        issues = getattr(self, "_quality_issues", [])
        n = len(self.cues)
        bad_count = self._issue_total
        if n <= 0 or bad_count <= 0:
            self._set_status(tr("质量检查没有发现需要定位的问题", "Quality check found no issues to navigate"), tone="muted")
            return False
        current = self._selected_index()
        step = 1 if int(direction) >= 0 else -1
        if 0 <= current < n:
            candidates = [(current + step * k) % n for k in range(1, n + 1)]
        else:
            start = 0 if step > 0 else n - 1
            candidates = [(start + step * k) % n for k in range(n)]
        target = next((idx for idx in candidates if idx < len(issues) and issues[idx]), -1)
        if target < 0:
            return False
        self._reveal_source_row(target)
        self._select_row(target, scroll=True)
        self._seek_to(self.cues[target].start_ms)
        self._set_status(tr(
            "质量问题：第 {index} 条字幕（{count} 项）· 共 {total} 条有质量问题",
            "Quality issue: subtitle {index} ({count} items) · {total} subtitles with issues",
            index=target + 1, count=len(issues[target]), total=bad_count,
        ), tone="warn")
        return True

    def _select_row(self, row: int, *, scroll: bool = True) -> None:
        if not (0 <= row < len(self.cues)):
            return
        view = self._view_row(row)
        if view < 0:
            return
        self._syncing_selection = True
        model = self.table.selectionModel()
        model.clearSelection()
        model.setCurrentIndex(
            self.table.model().index(view, 1),
            QItemSelectionModel.SelectionFlag.ClearAndSelect | QItemSelectionModel.SelectionFlag.Rows,
        )
        if scroll:
            self.table.scrollTo(
                self.table.model().index(view, 0),
                QAbstractItemView.ScrollHint.PositionAtCenter,
            )
        self._syncing_selection = False
        self._load_text_editor(row)
        self.timeline.set_selected(row)
        self._update_issue_label()
        self._sync_actions()

    def _select_rows(self, rows: list[int], *, scroll: bool = False) -> None:
        rows = sorted({r for r in rows if 0 <= r < len(self.cues) and self._view_row(r) >= 0})
        if not rows:
            self._syncing_selection = True
            self.table.clearSelection()
            self._syncing_selection = False
            self._load_text_editor(-1)
            self.timeline.set_selected([])
            self._sync_actions()
            return
        if len(rows) == 1:
            self._select_row(rows[0], scroll=scroll)
            return
        self._syncing_selection = True
        self.table.clearSelection()
        model = self.table.selectionModel()
        flags = QItemSelectionModel.SelectionFlag.Select | QItemSelectionModel.SelectionFlag.Rows
        for row in rows:
            model.select(self.table.model().index(self._view_row(row), 0), flags)
        if scroll:
            self.table.scrollTo(
                self.table.model().index(self._view_row(rows[0]), 0),
                QAbstractItemView.ScrollHint.EnsureVisible,
            )
        self._syncing_selection = False
        self._load_text_editor(-1)
        self.text_edit.setPlaceholderText(self._multi_selection_placeholder(len(rows)))
        self.timeline.set_selected(rows)
        self._update_issue_label()
        self._sync_actions()

    def _load_text_editor(self, row: int) -> None:
        self._loading_text = True
        if 0 <= row < len(self.cues):
            self.text_edit.setEnabled(True)
            self.text_edit.setPlaceholderText(tr("在上方列表选择一条字幕，然后在这里编辑文本……"))
            self.text_edit.setPlainText(self.cues[row].text)
        else:
            self.text_edit.setEnabled(False)
            if len(self._selected_rows()) <= 1:
                self.text_edit.setPlaceholderText(tr("在上方列表选择一条字幕，然后在这里编辑文本……"))
            self.text_edit.setPlainText("")
        self._loading_text = False

    def _multi_selection_placeholder(self, count: int) -> str:
        return tr(
            "已选择 {count} 条字幕：可使用上方批量操作（整体移动、延长/缩短或删除）",
            "{count} subtitles selected: use the bulk actions above (shift, extend/shorten or delete)",
            count=count,
        )

    # ------------------------------------------------------------- timeline
    def _apply_position_ui(self) -> None:
        duration = self._timeline_duration()
        self._position_ms = max(0, min(self._position_ms, duration if duration > 0 else self._position_ms))
        if not self.time_slider.isSliderDown():
            self.time_slider.blockSignals(True)
            self.time_slider.setRange(0, max(1, duration))
            self.time_slider.setValue(min(self._position_ms, max(1, duration)))
            self.time_slider.blockSignals(False)
        self.timeline.set_position(self._position_ms)
        if self._preview_overlay is not None:
            self._preview_overlay.set_position(self._position_ms)
        self.time_label.setText(f"{format_timecode(self._position_ms)} / {format_timecode(duration)}")
        self._update_active_index(scroll=self._player is not None and self._player.playbackState() == QMediaPlayer.PlaybackState.PlayingState)
        self._sync_actions()

    def _update_active_index(self, *, scroll: bool) -> None:
        idx = self.timeline._cue_at(self._position_ms)
        old = self._active_index
        if idx == old:
            return
        self._active_index = idx
        self._table_model.refresh_background(old, idx)
        if scroll and idx >= 0:
            view = self._view_row(idx)
            if view >= 0:
                self.table.scrollTo(
                    self.table.model().index(view, 0),
                    QAbstractItemView.ScrollHint.EnsureVisible,
                )

    def _seek_to(self, ms: int) -> None:
        duration = self._timeline_duration()
        target = max(0, int(ms))
        if duration > 0:
            target = min(target, duration)
        self._position_ms = target
        if self._player is not None:
            self._player.setPosition(target)
        self._apply_position_ui()

    def _on_timeline_cue_clicked(self, index: int) -> None:
        if 0 <= index < len(self.cues):
            self._reveal_source_row(index)
            self._select_row(index, scroll=True)

    def _on_timeline_view_changed(self, start_ms: int, end_ms: int, zoom: float) -> None:
        duration = self.timeline._duration_ms
        span = max(1, end_ms - start_ms)
        self._updating_zoom_slider = True
        self.zoom_slider.blockSignals(True)
        self.zoom_slider.setValue(int(round(math.log(max(1.0, zoom), 256.0) * 100.0)))
        self.zoom_slider.blockSignals(False)
        self._updating_zoom_slider = False
        self._updating_timeline_scroll = True
        self.timeline_scroll.blockSignals(True)
        self.timeline_scroll.setRange(0, max(0, duration - span))
        self.timeline_scroll.setPageStep(span)
        self.timeline_scroll.setSingleStep(max(1, span // 100))
        self.timeline_scroll.setValue(max(0, start_ms))
        self.timeline_scroll.blockSignals(False)
        self._updating_timeline_scroll = False
        self.timeline_scroll.setEnabled(zoom > 1.0 + 1e-9)
        if zoom <= 1.0 + 1e-9:
            self.zoom_label.setText(tr("缩放 1.0× · 全长"))
        else:
            self.zoom_label.setText(tr(
                "缩放 {zoom:.1f}× · {start} – {end}", "Zoom {zoom:.1f}× · {start} – {end}",
                zoom=zoom, start=format_timecode(start_ms)[3:], end=format_timecode(end_ms)[3:],
            ))

    def _on_timeline_scroll(self, value: int) -> None:
        if self._updating_timeline_scroll:
            return
        self.timeline.set_view_start(int(value))

    def _on_zoom_slider_changed(self, value: int) -> None:
        if self._updating_zoom_slider:
            return
        target = 256.0 ** (max(0, min(100, int(value))) / 100.0)
        current = max(1.0, self.timeline._zoom)
        if abs(target - current) > 1e-9:
            self.timeline.zoom_by(target / current)

    def _on_boundary_changing(self, index: int, start_ms: int, end_ms: int) -> None:
        if not (0 <= index < len(self.cues)):
            return
        old = self.cues[index]
        changed = start_ms if start_ms != old.start_ms else end_ms
        self._seek_to(changed)
        self._set_status(
            tr(
                "正在拖动第 {index} 条字幕边界：{start} → {end}",
                "Dragging boundary of subtitle {index}: {start} → {end}",
                index=index + 1, start=format_timecode(start_ms), end=format_timecode(end_ms),
            ),
            tone="warn",
        )

    def _commit_boundary_drag(self, index: int, start_ms: int, end_ms: int) -> None:
        if self._background_task is not None:
            return
        if not (0 <= index < len(self.cues)):
            return
        old = self.cues[index]
        if start_ms == old.start_ms and end_ms == old.end_ms:
            self._sync_actions()
            return
        self._record_undo()
        self.cues[index] = Cue(start_ms, end_ms, old.text)
        self._commit_undo()
        self._update_dirty_state()
        self._refresh_table(selected=index)
        boundary = start_ms if start_ms != old.start_ms else end_ms
        self._seek_to(boundary)
        self._set_status(
            tr(
                "已调整第 {index} 条字幕：{start} → {end}（Ctrl+Z 可撤销）",
                "Adjusted subtitle {index}: {start} → {end} (Ctrl+Z to undo)",
                index=index + 1, start=format_timecode(start_ms), end=format_timecode(end_ms),
            ),
            tone="warn",
        )

    # ---------------------------------------------------------- media player
    def _toggle_play(self) -> None:
        if self._player is None:
            self._set_status(tr("当前为无媒体预览模式，仅支持编辑与时间轴定位", "Media preview is unavailable; editing and timeline navigation are still available"), tone="muted")
            return
        self._on_speed_changed(self.speed_combo.currentText())
        if self._player.playbackState() == QMediaPlayer.PlaybackState.PlayingState:
            self._player.pause()
            return
        if self.auto_pause_check.isChecked():
            row = self._selected_index()
            self._auto_pause_end = self.cues[row].end_ms if 0 <= row < len(self.cues) else 0
        else:
            self._auto_pause_end = 0
        duration = self._player.duration()
        if duration > 0 and self._player.position() >= duration - 30:
            self._player.setPosition(0)
        self._player.play()

    def _on_playback_state(self, state) -> None:
        if QMediaPlayer is not None and state == QMediaPlayer.PlaybackState.PlayingState:
            self.btn_play.setText(tr("⏸ 暂停", "⏸ Pause"))
        else:
            self.btn_play.setText(tr("▶ 播放"))

    def _on_player_position(self, position: int) -> None:
        self._handle_playback_position(position)

    def _handle_playback_position(self, position: int) -> None:
        pos = max(0, int(position))
        if self.loop_check.isChecked() and 0 <= self._loop_index < len(self.cues):
            cue = self.cues[self._loop_index]
            if pos >= cue.end_ms:
                self._seek_to(cue.start_ms)
                if self._player is not None:
                    self._player.setPosition(cue.start_ms)
                    self._player.play()
                return
        if self.auto_pause_check.isChecked() and self._auto_pause_end > 0 and pos >= self._auto_pause_end:
            end = self._auto_pause_end
            self._auto_pause_end = 0
            if self._player is not None:
                self._player.pause()
            self._seek_to(end)
            return
        self._position_ms = pos
        self._apply_position_ui()

    def _goto_adjacent_cue(self, direction: int) -> None:
        if not self.cues:
            return
        pos = self._position_ms
        starts = [c.start_ms for c in self.cues]
        if direction < 0:
            targets = [s for s in starts if s < pos - 20]
            target = targets[-1] if targets else starts[0]
        else:
            targets = [s for s in starts if s > pos + 20]
            target = targets[0] if targets else starts[-1]
        self._seek_to(target)

    def _step_frame(self, direction: int) -> None:
        self._seek_to(self._position_ms + int(direction) * 33)

    def _on_speed_changed(self, text: str) -> None:
        try:
            rate = float(str(text).replace("×", "").strip())
        except ValueError:
            rate = 1.0
        if self._player is not None:
            self._player.setPlaybackRate(rate)

    def _on_volume_changed(self, value: int) -> None:
        if self._audio is not None:
            self._audio.setVolume(max(0.0, min(1.0, value / 100.0)))

    def _on_preview_style_changed(self, *_args) -> None:
        style_id = str(self.preview_style_combo.currentData() or "classic")
        if style_id not in STYLE_BY_ID:
            return
        self._preview_style_id = style_id
        if self._preview_overlay is not None:
            self._preview_overlay.set_style_id(style_id)
        self._persist_project_quietly()

    def _on_loop_toggled(self, checked: bool) -> None:
        if not checked:
            self._loop_index = -1
            return
        row = self._selected_index()
        if row < 0 and 0 <= self._active_index < len(self.cues):
            row = self._active_index
        if row < 0 and self.cues:
            row = 0
        if row < 0:
            self.loop_check.setChecked(False)
            return
        self._loop_index = row
        self._seek_to(self.cues[row].start_ms)
        self._set_status(tr("循环播放第 {index} 条字幕", "Looping subtitle {index}", index=row + 1), tone="muted")

    def _on_auto_pause_toggled(self, checked: bool) -> None:
        if checked:
            row = self._selected_index()
            self._auto_pause_end = self.cues[row].end_ms if 0 <= row < len(self.cues) else 0
        else:
            self._auto_pause_end = 0

    def _on_player_duration(self, duration: int) -> None:
        if duration > 0:
            self._video_duration_ms = max(self._video_duration_ms, int(duration))
            self.timeline.set_cues(self.cues, self._timeline_duration())
            self._apply_position_ui()

    def _on_player_error(self, *args) -> None:
        detail = redact_text(args[-1] if args else tr("未知错误", "Unknown error"), limit=120)
        self.media_hint.setText(tr(
            "媒体预览不可用：{detail}", "Media preview unavailable: {detail}",
            detail=detail or tr("格式不受当前 Qt 媒体后端支持", "the format is not supported by the current Qt media backend"),
        ))

    def _on_slider_pressed(self) -> None:
        pass

    def _on_slider_moved(self, value: int) -> None:
        self.timeline.set_position(value)
        self.time_label.setText(f"{format_timecode(value)} / {format_timecode(self._timeline_duration())}")

    def _on_slider_released(self) -> None:
        self._seek_to(self.time_slider.value())

    def _on_slider_value_changed(self, value: int) -> None:
        if self._updating_table:
            return
        if self.time_slider.isSliderDown():
            return
        if value != self._position_ms:
            self._seek_to(value)

    # --------------------------------------------------------- table / text
    def _on_selection_changed(self) -> None:
        if self._syncing_selection or self._updating_table:
            return
        rows = self._selected_rows()
        row = rows[0] if len(rows) == 1 else -1
        self._load_text_editor(row)
        if len(rows) > 1:
            self.text_edit.setPlaceholderText(self._multi_selection_placeholder(len(rows)))
        self.timeline.set_selected(rows)
        self._update_issue_label()
        self._sync_actions()

    def _on_table_cell_clicked(self, row: int, _column: int) -> None:
        source = self._source_row(row)
        if self._syncing_selection or not (0 <= source < len(self.cues)):
            return
        rows = self._selected_rows()
        if len(rows) == 1:
            self._load_text_editor(source)
            self._update_issue_label()
        else:
            self._load_text_editor(-1)
            self.text_edit.setPlaceholderText(self._multi_selection_placeholder(len(rows)))
        self.timeline.set_selected(rows)
        self._sync_actions()
        self._seek_to(self.cues[source].start_ms)

    def _apply_time_edit(self, row: int, col: int, text: str) -> bool:
        if self._background_task is not None:
            return False
        if not (0 <= row < len(self.cues)) or col not in (1, 2):
            return False
        old = self.cues[row]
        try:
            parsed = parse_timecode(text)
            start, end = (parsed, old.end_ms) if col == 1 else (old.start_ms, parsed)
            if end <= start:
                raise SubtitleEditError(tr("结束时间必须晚于开始时间", "End time must be later than start time"))
            if row > 0 and start < self.cues[row - 1].end_ms:
                raise SubtitleEditError(tr(
                    "开始时间不能早于上一条结束时间 {time}", "Start time cannot be earlier than the previous end time {time}",
                    time=format_timecode(self.cues[row - 1].end_ms),
                ))
            if row + 1 < len(self.cues) and end > self.cues[row + 1].start_ms:
                raise SubtitleEditError(tr(
                    "结束时间不能晚于下一条开始时间 {time}", "End time cannot be later than the next start time {time}",
                    time=format_timecode(self.cues[row + 1].start_ms),
                ))
            new_cue = Cue(start, end, old.text)
        except SubtitleEditError as exc:
            self._set_status(tr("时间修改无效：{error}", "Invalid time edit: {error}", error=localize_core_error(exc)), tone="danger")
            return False
        if start == old.start_ms and end == old.end_ms:
            return True
        self._record_undo()
        self.cues[row] = new_cue
        self._commit_undo()
        self._update_dirty_state()
        self._table_model.refresh_row(row)
        self.timeline.update_cue(row, new_cue)
        if self._preview_overlay is not None:
            self._preview_overlay.update_cue(row, new_cue)
        self._refresh_quality()
        self._apply_table_filter(preserve_selection=True)
        self._seek_to(new_cue.start_ms)
        self._set_status(tr("已更新第 {index} 条时间码", "Updated timecode for subtitle {index}", index=row + 1), tone="warn" if self._dirty else "muted")
        return True

    def _on_text_changed(self) -> None:
        if self._background_task is not None:
            return
        if self._loading_text:
            return
        row = self._selected_index()
        if not (0 <= row < len(self.cues)):
            return
        new_text = self.text_edit.toPlainText()
        old = self.cues[row]
        if new_text == old.text:
            return
        self._record_undo(text_row=row)
        new_cue = Cue(old.start_ms, old.end_ms, new_text)
        self.cues[row] = new_cue
        self._commit_undo()
        self._search_index.update_row(row, new_text)
        self._table_model.refresh_row(row)
        self.timeline.update_cue(row, new_cue)
        if self._preview_overlay is not None:
            self._preview_overlay.update_cue(row, new_cue)
        self._refresh_quality()
        self._update_dirty_state()

    # ------------------------------------------------------------- actions
    def _auto_fix(self) -> None:
        rows = self._selected_rows()
        duration = self._video_duration_ms if self._video_duration_ms > 0 else None
        fixed, actions = auto_fix_subtitles(
            self.cues, max_line_chars=self.max_line_chars, duration_ms=duration,
        )
        if not actions or fixed == self.cues:
            self._set_status(tr("质量检查没有发现可自动修复的问题", "Quality check found no issues that can be fixed automatically"), tone="muted")
            return
        self._record_undo()
        self.cues = fixed
        self._commit_undo()
        self._update_dirty_state()
        valid = [r for r in rows if r < len(self.cues)]
        if not valid and self.cues:
            valid = [0]
        self._refresh_table(selected=valid)
        details = tr("；", "; ").join(localize_autofix_action(action) for action in actions)
        self._set_status(tr("已自动修复：{details}（Ctrl+Z 可撤销）", "Auto-fixed: {details} (Ctrl+Z to undo)", details=details), tone="warn")

    def _add_cue(self) -> None:
        try:
            new_cues, idx = insert_cue_at(self.cues, self._position_ms, self._timeline_duration() if self._video_duration_ms > 0 else 0)
        except SubtitleEditError as exc:
            self._set_status(tr("无法插入字幕：{error}", "Could not insert subtitle: {error}", error=localize_core_error(exc)), tone="danger")
            return
        self._record_undo()
        self.cues = new_cues
        self._commit_undo()
        self._update_dirty_state()
        self._refresh_table(selected=idx)
        self._seek_to(self.cues[idx].start_ms)
        self.text_edit.setFocus()
        self.text_edit.selectAll()
        self._set_status(tr("已插入新字幕，可在下方直接修改文本", "Inserted a new subtitle; edit its text below"), tone="warn")

    def _delete_cue(self) -> None:
        if len(self._selected_rows()) > 1:
            self._batch_delete()
            return
        row = self._selected_index()
        if row < 0:
            return
        self._record_undo()
        removed = self.cues.pop(row)
        self._commit_undo()
        self._update_dirty_state()
        next_row = min(row, len(self.cues) - 1)
        self._refresh_table(selected=next_row)
        self._set_status(tr("已删除字幕：{text}", "Deleted subtitle: {text}", text=_short_text(removed.text, 24)), tone="warn")

    def _batch_shift(self, delta_ms: int) -> None:
        rows = self._selected_rows()
        if not rows:
            return
        duration = self._video_duration_ms if self._video_duration_ms > 0 else None
        updated = shift_cues(self.cues, rows, delta_ms, duration_ms=duration)
        if updated == self.cues:
            self._set_status(tr("所选字幕已到达时间边界或紧邻未选中字幕，无法继续移动", "The selected subtitles cannot move further because of a timeline boundary or an adjacent unselected cue"), tone="danger")
            return
        actual = updated[rows[0]].start_ms - self.cues[rows[0]].start_ms
        self._record_undo()
        self.cues = updated
        self._commit_undo()
        self._update_dirty_state()
        self._refresh_table(selected=rows)
        self._set_status(
            tr("已将 {count} 条字幕整体前移 {delta} ms", "Shifted {count} subtitles earlier by {delta} ms", count=len(rows), delta=abs(actual))
            if actual < 0 else
            tr("已将 {count} 条字幕整体后移 {delta} ms", "Shifted {count} subtitles later by {delta} ms", count=len(rows), delta=abs(actual)),
            tone="warn",
        )
        self._seek_to(self.cues[rows[0]].start_ms)

    def _batch_resize(self, delta_ms: int) -> None:
        rows = self._selected_rows()
        if not rows:
            return
        duration = self._video_duration_ms if self._video_duration_ms > 0 else None
        updated = resize_cues(self.cues, rows, delta_ms, duration_ms=duration)
        if updated == self.cues:
            self._set_status(tr("所选字幕无法继续延长或缩短（受下一条字幕或最短时长限制）", "The selected subtitles cannot be extended or shortened further (limited by the next cue or minimum duration)"), tone="danger")
            return
        actual = updated[rows[0]].end_ms - self.cues[rows[0]].end_ms
        self._record_undo()
        self.cues = updated
        self._commit_undo()
        self._update_dirty_state()
        self._refresh_table(selected=rows)
        self._set_status(
            tr("已将 {count} 条字幕延长 {delta} ms", "Extended {count} subtitles by {delta} ms", count=len(rows), delta=abs(actual))
            if actual > 0 else
            tr("已将 {count} 条字幕缩短 {delta} ms", "Shortened {count} subtitles by {delta} ms", count=len(rows), delta=abs(actual)),
            tone="warn",
        )

    def _batch_delete(self) -> None:
        rows = self._selected_rows()
        if not rows:
            return
        self._record_undo()
        for row in reversed(rows):
            self.cues.pop(row)
        self._commit_undo()
        self._update_dirty_state()
        next_row = min(rows[0], len(self.cues) - 1)
        self._refresh_table(selected=next_row)
        self._set_status(tr("已删除所选 {count} 条字幕", "Deleted {count} selected subtitles", count=len(rows)), tone="warn")

    def _split_selected_cue(self) -> None:
        row = self._selected_index()
        if row < 0:
            return
        try:
            left, right = split_cue(self.cues[row], self._position_ms)
        except SubtitleEditError as exc:
            self._set_status(tr("无法拆分：{error}", "Could not split: {error}", error=localize_core_error(exc)), tone="danger")
            return
        self._record_undo()
        self.cues[row : row + 1] = [left, right]
        self._commit_undo()
        self._update_dirty_state()
        self._refresh_table(selected=row)
        self._set_status(tr(
            "已在 {time} 拆分第 {index} 条字幕", "Split subtitle {index} at {time}",
            time=format_timecode(self._position_ms), index=row + 1,
        ), tone="warn")

    @staticmethod
    def _qt_position_to_python(text: str, qt_position: int) -> int:
        """QPlainTextEdit 光标位置按 UTF-16 计数，转换为 Python 字符串下标。"""
        pos = max(0, int(qt_position))
        raw = text.encode("utf-16-le")[: pos * 2]
        return len(raw.decode("utf-16-le", errors="ignore"))

    def _split_current_cue_at_cursor(self, qt_position: int) -> bool:
        """编辑框按下 Enter：按文字光标拆分当前字幕并生成相邻时间段。"""
        row = self._selected_index()
        if not (0 <= row < len(self.cues)):
            return False
        cue = self.cues[row]
        text = self.text_edit.toPlainText()
        index = self._qt_position_to_python(text, qt_position)
        at_ms = self._position_ms if cue.start_ms < self._position_ms < cue.end_ms else None
        try:
            left, right = split_cue_at_text(cue, index, at_ms)
        except SubtitleEditError as exc:
            self._set_status(tr("无法拆分：{error}", "Could not split: {error}", error=localize_core_error(exc)), tone="danger")
            return False
        self._record_undo()
        self.cues[row : row + 1] = [left, right]
        self._commit_undo()
        self._update_dirty_state()
        self._refresh_table(selected=row + 1)
        self._seek_to(right.start_ms)
        self.text_edit.setFocus()
        cursor = self.text_edit.textCursor()
        cursor.movePosition(QTextCursor.MoveOperation.Start)
        self.text_edit.setTextCursor(cursor)
        source = tr("播放位置", "playhead position") if at_ms is not None else tr("文字比例估算", "estimated from text proportions")
        self._set_status(
            tr(
                "已按 Enter 拆分为第 {first}、{second} 条字幕（时间边界 {time}，{source}）",
                "Split with Enter into subtitles {first} and {second} (boundary {time}, {source})",
                first=row + 1, second=row + 2, time=format_timecode(right.start_ms), source=source,
            ),
            tone="warn",
        )
        return True

    def _merge_with_next(self) -> None:
        row = self._selected_index()
        if not (0 <= row < len(self.cues) - 1):
            return
        try:
            merged = merge_cues(self.cues[row], self.cues[row + 1])
        except SubtitleEditError as exc:
            self._set_status(tr("无法合并：{error}", "Could not merge: {error}", error=localize_core_error(exc)), tone="danger")
            return
        self._record_undo()
        self.cues[row : row + 2] = [merged]
        self._commit_undo()
        self._update_dirty_state()
        self._refresh_table(selected=row)
        self._set_status(tr("已与下一条合并，可在下方调整文本与时间", "Merged with the next subtitle; adjust its text and timing below"), tone="warn")

    def _undo(self) -> None:
        if self._background_task is not None:
            return
        result = self._history.undo(self.cues)
        if result is None:
            return
        rows = self._selected_rows()
        self.cues = result
        self._last_text_edit = None
        valid = [r for r in rows if r < len(self.cues)]
        if not valid and self.cues:
            valid = [min(max(rows[0] if rows else 0, 0), len(self.cues) - 1)]
        self._update_dirty_state()
        self._refresh_table(selected=valid)
        self._set_status(tr("已撤销", "Undone"), tone="warn" if self._dirty else "muted")

    def _redo(self) -> None:
        if self._background_task is not None:
            return
        result = self._history.redo(self.cues)
        if result is None:
            return
        rows = self._selected_rows()
        self.cues = result
        self._last_text_edit = None
        valid = [r for r in rows if r < len(self.cues)]
        if not valid and self.cues:
            valid = [min(max(rows[0] if rows else 0, 0), len(self.cues) - 1)]
        self._update_dirty_state()
        self._refresh_table(selected=valid)
        self._set_status(tr("已重做", "Redone"), tone="warn" if self._dirty else "muted")

    # ------------------------------------------------------- find / replace
    def _import_subtitle_file(self) -> None:
        start_dir = str(self.srt_path.parent)
        path, _ = QFileDialog.getOpenFileName(
            self, tr("导入已有字幕"), start_dir,
            tr(
                "支持的字幕 (*.srt *.vtt *.ass *.ssa *.lrc *.json);;SRT 字幕 (*.srt);;WebVTT 字幕 (*.vtt);;ASS / SSA 字幕 (*.ass *.ssa);;LRC 歌词 (*.lrc);;JSON 字幕 (*.json);;所有文件 (*)",
                "Supported subtitles (*.srt *.vtt *.ass *.ssa *.lrc *.json);;SRT subtitles (*.srt);;WebVTT (*.vtt);;ASS / SSA (*.ass *.ssa);;LRC lyrics (*.lrc);;JSON subtitles (*.json);;All files (*)",
            ),
        )
        if path:
            self._import_subtitle_path(path)

    def _import_subtitle_path(self, path: str | os.PathLike) -> bool:
        source = Path(path)
        try:
            imported = load_subtitle_file(source)
        except (SubtitleEditError, OSError, UnicodeError, ValueError) as exc:
            show_warning(
                self, tr("无法导入字幕", "Could not import subtitles"),
                tr("读取字幕文件失败：\n{error}", "Could not read the subtitle file:\n{error}", error=localize_core_error(exc)),
            )
            return False
        if self.cues or self._dirty:
            if not ask_confirm(
                self, tr("导入字幕"),
                tr(
                    "导入「{name}」将替换当前编辑器中的 {count} 条字幕。\n导入后可用 Ctrl+Z 撤销，是否继续？",
                    "Importing “{name}” will replace the {count} subtitles currently in the editor.\nYou can undo with Ctrl+Z after importing. Continue?",
                    name=source.name, count=len(self.cues),
                ),
                confirm_text=tr("导入替换"), cancel_text=tr("取消"),
            ):
                return False
        self._record_undo()
        self.cues = imported
        self._commit_undo()
        self._update_dirty_state()
        self._refresh_table(selected=0)
        self._seek_to(self.cues[0].start_ms)
        self._set_status(tr("已导入 {count} 条字幕，检查后按 Ctrl+S 保存", "Imported {count} subtitles; review them and press Ctrl+S to save", count=len(self.cues)), tone="warn")
        return True

    def _open_find_replace(self) -> None:
        if self._background_task is not None:
            return
        if self._find_dialog is None:
            self._find_dialog = FindReplaceDialog(self)
            self._find_dialog.findNext.connect(self._find_next)
            self._find_dialog.replaceCurrent.connect(self._replace_current)
            self._find_dialog.replaceAll.connect(self._replace_all)
        selected = self._selected_index()
        if selected >= 0:
            text = self.text_edit.textCursor().selectedText().strip()
            if text:
                self._find_dialog.find_edit.setText(text)
        self._find_dialog.show()
        self._find_dialog.raise_()
        self._find_dialog.activateWindow()
        self._find_dialog.find_edit.setFocus()
        self._find_dialog.find_edit.selectAll()

    def _find_next(self, needle: str) -> bool:
        needle = str(needle)
        if not needle or not self.cues:
            self._set_status(tr("请输入要查找的文字", "Enter text to find"), tone="danger")
            return False
        start = self._selected_index() + 1
        for offset in range(len(self.cues)):
            idx = (start + offset) % len(self.cues)
            if needle in self.cues[idx].text:
                self._reveal_source_row(idx)
                self._select_row(idx)
                self._seek_to(self.cues[idx].start_ms)
                self._set_status(tr("找到第 {index} 条字幕", "Found subtitle {index}", index=idx + 1), tone="muted")
                return True
        self._set_status(tr("未找到“{text}”", "“{text}” was not found", text=_short_text(needle, 24)), tone="danger")
        return False

    def _replace_current(self, needle: str, replacement: str) -> bool:
        if self._background_task is not None:
            return False
        needle = str(needle)
        if not needle:
            self._set_status(tr("请输入要查找的文字", "Enter text to find"), tone="danger")
            return False
        row = self._selected_index()
        if not (0 <= row < len(self.cues)) or needle not in self.cues[row].text:
            return self._find_next(needle)
        old = self.cues[row]
        new_text = old.text.replace(needle, str(replacement), 1)
        if new_text != old.text:
            self._record_undo()
            self.cues[row] = Cue(old.start_ms, old.end_ms, new_text)
            self._commit_undo()
            self._update_dirty_state()
            self._refresh_table(selected=row)
            self._set_status(tr("已替换第 {index} 条字幕中的 1 处文本", "Replaced 1 occurrence in subtitle {index}", index=row + 1), tone="warn")
        return True

    def _replace_all(self, needle: str, replacement: str) -> int:
        if self._background_task is not None:
            return 0
        needle = str(needle)
        if not needle:
            self._set_status(tr("请输入要查找的文字", "Enter text to find"), tone="danger")
            return 0
        total = sum(c.text.count(needle) for c in self.cues)
        if total <= 0:
            self._set_status(tr("未找到“{text}”", "“{text}” was not found", text=_short_text(needle, 24)), tone="danger")
            return 0
        rows = self._selected_rows()
        self._record_undo()
        self.cues = [Cue(c.start_ms, c.end_ms, c.text.replace(needle, str(replacement))) for c in self.cues]
        self._commit_undo()
        self._update_dirty_state()
        self._refresh_table(selected=rows)
        self._set_status(tr("已替换 {count} 处文本", "Replaced {count} occurrences", count=total), tone="warn")
        return total

    # ------------------------------------------------------ background tasks
    def _start_background_task(
        self,
        kind: str,
        label: str,
        job,
        on_success,
        *,
        on_cache_update=None,
    ) -> bool:
        if self._background_task is not None:
            self._set_status(tr("已有后台任务正在运行", "Another background task is already running"), tone="warn")
            return False
        task = BackgroundTask(job, self)
        self._background_task = task
        self._background_kind = kind
        self._close_after_cancel = False
        task.progressChanged.connect(self._on_background_progress)
        task.succeeded.connect(lambda result, handler=on_success: self._on_background_succeeded(result, handler))
        task.failed.connect(self._on_background_failed)
        task.cancelled.connect(self._on_background_cancelled)
        if on_cache_update is not None:
            task.cacheUpdated.connect(on_cache_update)
        self.task_label.setText(label)
        self.task_progress.setValue(0)
        self.btn_cancel_task.setEnabled(True)
        self.task_panel.setVisible(True)
        self.edit_panel.setEnabled(False)
        self.timeline.setEnabled(False)
        self._sync_actions()
        task.start()
        return True

    def _finish_background_task(self) -> None:
        task = self._background_task
        if task is not None and task.isRunning():
            task.wait(1000)
        if task is not None:
            if task.isRunning():
                task.finished.connect(task.deleteLater)
            else:
                task.deleteLater()
        self._background_task = None
        self._background_kind = ""
        self.task_panel.setVisible(False)
        self.edit_panel.setEnabled(True)
        self.timeline.setEnabled(True)
        self.btn_cancel_task.setEnabled(True)
        self._sync_actions()
        if self._close_after_cancel:
            self._close_after_cancel = False
            QTimer.singleShot(0, self.close)

    def _on_background_progress(self, value: int) -> None:
        self.task_progress.setValue(int(value))
        kind = self._background_kind
        if kind == "burn":
            text = tr("正在烧录字幕 {percent}%", "Burning subtitles {percent}%", percent=value)
        elif kind == "trim":
            text = tr("正在剪辑视频 {percent}%", "Trimming video {percent}%", percent=value)
        else:
            text = tr("正在翻译字幕 {percent}%", "Translating subtitles {percent}%", percent=value)
        self.task_label.setText(text)

    def _on_background_succeeded(self, result, handler) -> None:
        kind = self._background_kind
        self._finish_background_task()
        handler(result)

    def _on_background_failed(self, message: str) -> None:
        kind = self._background_kind
        self._finish_background_task()
        detail = redact_text(message, limit=260)
        if kind == "burn":
            self._set_status(tr("字幕烧录失败：{error}", "Subtitle burn failed: {error}", error=detail), tone="danger")
        elif kind == "trim":
            self._set_status(tr("视频剪辑失败：{error}", "Video trim failed: {error}", error=detail), tone="danger")
        elif len(self._translation_cache):
            self._set_status(tr(
                "翻译失败：{error}；已完成批次已缓存（{count} 条），重试只处理未完成部分",
                "Translation failed: {error}; completed batches are cached ({count} entries), so retry only processes unfinished text",
                error=detail, count=len(self._translation_cache),
            ), tone="danger")
        else:
            self._set_status(tr("翻译失败：{error}", "Translation failed: {error}", error=detail), tone="danger")

    def _on_background_cancelled(self) -> None:
        kind = self._background_kind
        self._finish_background_task()
        if kind == "burn":
            self._set_status(tr("已取消字幕烧录，临时文件已清理", "Subtitle burn cancelled; temporary files were cleaned up"), tone="warn")
        elif kind == "trim":
            self._set_status(tr("已取消视频剪辑，临时文件已清理", "Video trim cancelled; temporary files were cleaned up"), tone="warn")
        else:
            self._set_status(tr(
                "已取消翻译；已完成批次已缓存，可再次开始以继续未完成部分",
                "Translation cancelled; completed batches remain cached and starting again will continue unfinished text",
            ), tone="warn")

    def _cancel_background_task(self) -> None:
        task = self._background_task
        if task is None:
            return
        task.cancel()
        self.btn_cancel_task.setEnabled(False)
        self.task_label.setText(tr(
            "正在取消；当前已发出的 API 请求会先结束并缓存结果…",
            "Cancelling; the current API request will finish and be cached first…",
        ) if self._background_kind == "translate" else tr("正在取消并清理临时文件…", "Cancelling and cleaning up temporary files…"))
        self._set_status(tr("正在取消后台任务…", "Cancelling background task…"), tone="warn")

    def _on_translation_cache_updated(self, entries: object) -> None:
        self._translation_cache.merge_entries(entries)
        self._persist_project_quietly()
        self._persist_local_translation_cache()
        try:
            save_editor_draft(
                self.draft_dir, self.srt_path, self.cues,
                base_mtime_ns=self._base_mtime_ns, base_size=self._base_size,
                preview_style_id=self._preview_style_id,
                translation_cache=self._translation_cache.to_entries(),
                word_alignment=self._last_word_alignment_payload,
            )
        except OSError:
            pass

    def _local_translation_cache_path(self) -> Path:
        return self._draft_path.with_suffix(".translations.json")

    def _load_local_translation_cache(self) -> None:
        path = self._local_translation_cache_path()
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError, TypeError, json.JSONDecodeError):
            return
        entries = data.get("entries") if isinstance(data, dict) else data
        self._translation_cache.merge_entries(entries)

    def _persist_local_translation_cache(self) -> None:
        entries = self._translation_cache.to_entries()
        if not entries:
            return
        path = self._local_translation_cache_path()
        try:
            path.parent.mkdir(parents=True, exist_ok=True)
            temp = path.with_suffix(path.suffix + ".tmp")
            temp.write_text(json.dumps({"version": 1, "entries": entries}, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
            os.replace(temp, path)
        except OSError:
            pass

    # ------------------------------------------------------- project files
    def _project_snapshot(self) -> ProjectSnapshot:
        return ProjectSnapshot(
            cues=tuple(self.cues),
            title=self._project_title or self.srt_path.stem,
            style_id=self._preview_style_id,
            preview_style_id=self._preview_style_id,
            translation_cache=tuple(self._translation_cache.to_entries()),
            word_alignment=self._last_word_alignment_payload,
            metadata={
                "srt_path": str(self.srt_path),
                "media_path": str(self.media_path) if self.media_path is not None else "",
                "max_line_chars": int(self.max_line_chars),
                "app": "FrameVoice",
            },
        )

    def _save_project_to(self, path: str | os.PathLike, *, announce: bool = True) -> bool:
        target = Path(path).expanduser()
        if not target.suffix:
            target = target.with_suffix(".fvproj")
        try:
            saved = save_project_snapshot(target, self._project_snapshot())
        except (OSError, SubtitleProjectError, ValueError) as exc:
            self._set_status(tr("项目保存失败：{error}", "Could not save project: {error}", error=redact_text(localize_core_error(exc), limit=180)), tone="danger")
            return False
        self._project_path = saved
        if announce:
            self._set_status(tr(
                "项目已保存：{path} · {cues} 条字幕 · {cache} 条译文缓存",
                "Project saved: {path} · {cues} subtitles · {cache} cached translations",
                path=saved, cues=len(self.cues), cache=len(self._translation_cache),
            ), tone="success")
        return True

    def _save_project_dialog(self) -> bool:
        if self._background_task is not None and self._background_task.isRunning():
            self._set_status(tr("后台任务正在运行，完成或取消后再保存项目", "A background task is running; finish or cancel it before saving the project"), tone="danger")
            return False
        if self._project_path is not None:
            return self._save_project_to(self._project_path)
        default = self.srt_path.with_suffix(".fvproj")
        raw, _ = QFileDialog.getSaveFileName(
            self, tr("保存字幕项目", "Save subtitle project"), str(default),
            tr("FrameVoice 项目 (*.fvproj);;所有文件 (*)", "FrameVoice project (*.fvproj);;All files (*)"),
        )
        if not raw:
            return False
        target = Path(raw)
        if not target.suffix:
            target = target.with_suffix(".fvproj")
        if target.exists() and target.resolve() != (self._project_path.resolve() if self._project_path else None):
            if not ask_confirm(
                self, tr("覆盖已有项目", "Overwrite existing project"),
                tr("项目文件已存在：\n{path}\n\n是否覆盖？", "The project file already exists:\n{path}\n\nOverwrite it?", path=target),
                confirm_text=tr("覆盖保存", "Overwrite"), cancel_text=tr("取消", "Cancel"),
            ):
                return False
        return self._save_project_to(target)

    def _open_project_dialog(self) -> bool:
        if self._background_task is not None and self._background_task.isRunning():
            self._set_status(tr("后台任务正在运行，完成或取消后再打开项目", "A background task is running; finish or cancel it before opening a project"), tone="danger")
            return False
        default = self._project_path or self.srt_path.with_suffix(".fvproj")
        raw, _ = QFileDialog.getOpenFileName(
            self, tr("打开字幕项目", "Open subtitle project"), str(default.parent),
            tr("FrameVoice 项目 (*.fvproj);;所有文件 (*)", "FrameVoice project (*.fvproj);;All files (*)"),
        )
        return self._open_project_path(raw) if raw else False

    def _open_project_path(self, path: str | os.PathLike) -> bool:
        source = Path(path)
        try:
            snapshot = load_project_snapshot(source)
        except (SubtitleProjectError, OSError) as exc:
            show_warning(self, tr("无法打开项目", "Could not open project"), redact_text(localize_core_error(exc), limit=240))
            return False
        if self.cues or self._dirty:
            if not ask_confirm(
                self, tr("打开项目", "Open project"),
                tr(
                    "打开项目「{name}」会替换当前编辑器中的 {count} 条字幕。当前字幕文件在保存前不会被修改，是否继续？",
                    "Opening project “{name}” will replace the {count} subtitles currently in the editor. The current subtitle file is not changed unless you save it. Continue?",
                    name=source.name, count=len(self.cues),
                ),
                confirm_text=tr("打开项目", "Open project"), cancel_text=tr("取消", "Cancel"),
            ):
                return False
        self._project_path = source.expanduser().resolve()
        self._project_title = snapshot.title or source.stem
        self._preview_style_id = snapshot.preview_style_id if snapshot.preview_style_id in STYLE_BY_ID else "classic"
        self._translation_cache = TranslationCache(snapshot.translation_cache)
        self._last_word_alignment_payload = snapshot.word_alignment
        self.cues = list(snapshot.cues)
        self._saved_cues = tuple(self.cues)
        self._dirty = False
        self._recovered_draft = False
        self._history.clear()
        delete_editor_draft(self.draft_dir, self.srt_path)
        self.preview_style_combo.blockSignals(True)
        self.preview_style_combo.setCurrentIndex(max(0, self.preview_style_combo.findData(self._preview_style_id)))
        self.preview_style_combo.blockSignals(False)
        if self._preview_overlay is not None:
            self._preview_overlay.set_style_id(self._preview_style_id)
        self._refresh_table(selected=0 if self.cues else -1)
        self._update_dirty_state()
        self._set_status(tr(
            "已打开项目：{name} · {cues} 条字幕 · {cache} 条译文缓存",
            "Project opened: {name} · {cues} subtitles · {cache} cached translations",
            name=source.name, cues=len(self.cues), cache=len(self._translation_cache),
        ), tone="success")
        return True

    def _persist_project_quietly(self) -> None:
        if self._project_path is not None:
            self._save_project_to(self._project_path, announce=False)

    # ------------------------------------------------------ subtitle tools
    def _open_burn_dialog(self) -> None:
        if self.media_path is None or not self.media_path.is_file():
            self._set_status(tr("找不到源视频，无法烧录字幕", "Source video was not found; subtitles cannot be burned"), tone="danger")
            return
        if not self._is_video or self._video_duration_ms <= 0:
            self._set_status(tr("当前文件不是可烧录的视频", "The current file is not a video that can be burned"), tone="danger")
            return
        if not self.cues:
            self._set_status(tr("还没有字幕可烧录", "There are no subtitles to burn yet"), tone="danger")
            return
        dialog = BurnSubtitleDialog(self, self.media_path, style_id=self._preview_style_id)
        if dialog.exec() != QDialog.DialogCode.Accepted:
            dialog.deleteLater()
            return
        options = dialog.options()
        dialog.deleteLater()
        if options is None:
            return
        if options.output_path.exists():
            if not ask_confirm(
                self, tr("覆盖已有文件", "Overwrite existing file"),
                tr("输出视频已存在：\n{path}\n\n是否覆盖？", "The output video already exists:\n{path}\n\nOverwrite it?", path=options.output_path),
                confirm_text=tr("覆盖导出", "Overwrite and export"), cancel_text=tr("取消"),
            ):
                return
        self._burn_subtitles_to(options.output_path, style_id=options.style_id)

    def _burn_subtitles_to(self, path: str | os.PathLike, *, style_id: str = "classic") -> bool:
        if self.media_path is None or not self.media_path.is_file():
            self._set_status(tr("找不到源视频，无法烧录字幕", "Source video was not found; subtitles cannot be burned"), tone="danger")
            return False
        if not self.cues:
            self._set_status(tr("还没有字幕可烧录", "There are no subtitles to burn yet"), tone="danger")
            return False
        target = Path(path)
        source = self.media_path
        snapshot_cues = list(self.cues)
        title = self.srt_path.stem
        tools = self._media_tools

        def job(_task, cancel_event, report_progress):
            return burn_subtitles(
                source, target, snapshot_cues,
                style_id=style_id, title=title, tools=tools,
                progress=report_progress, cancel_event=cancel_event,
            )

        def succeeded(result) -> None:
            style = STYLE_BY_ID.get(result.style_id)
            style_label = tr("（{style}）", " ({style})", style=tr(style.label)) if style is not None else ""
            self._set_status(tr(
                "字幕烧录完成{style}：{path} · {count} 条字幕",
                "Subtitle burn complete{style}: {path} · {count} subtitles",
                style=style_label, path=result.output_path, count=result.cue_count,
            ), tone="success")

        return self._start_background_task(
            "burn", tr("正在准备烧录字幕…", "Preparing to burn subtitles…"), job, succeeded,
        )

    def _open_translate_dialog(self) -> None:
        if not self.cues:
            self._set_status(tr("还没有字幕可翻译", "There are no subtitles to translate yet"), tone="danger")
            return
        dialog = TranslateDialog(self, has_selection=bool(self._selected_rows()))
        if dialog.exec() != QDialog.DialogCode.Accepted:
            dialog.deleteLater()
            return
        options = dialog.options()
        dialog.deleteLater()
        if options is not None:
            self._translate_subtitles(options)

    def _translate_subtitles(self, options, *, api_key: str | None = None) -> bool:
        """在后台线程翻译；缓存按成功批次落盘，取消/失败后可只续译未完成文本。"""
        if not self.cues:
            self._set_status(tr("还没有字幕可翻译", "There are no subtitles to translate yet"), tone="danger")
            return False
        if api_key is None:
            api_key, _source = SettingsStore().get_api_key()
        if not api_key:
            self._set_status(tr("翻译需要 API Key，请先在右上角“设置”中配置", "Translation needs an API Key; configure one in Settings at the top right first"), tone="danger")
            return False
        previous_rows = self._selected_rows()
        rows = previous_rows if options.selected_only else list(range(len(self.cues)))
        if not rows:
            self._set_status(tr("没有选中可翻译的字幕", "No subtitles are selected for translation"), tone="danger")
            return False
        source_cues = [self.cues[i] for i in rows]
        key = str(api_key)

        def job(task, cancel_event, report_progress):
            worker_cache = TranslationCache(self._translation_cache.to_entries())

            def progress(done: int, total: int) -> None:
                report_progress(round(done * 100.0 / total) if total else 100)

            def cache_changed(cache: TranslationCache) -> None:
                task.cacheUpdated.emit(cache.to_entries())

            translated = translate_cues(
                source_cues, target_language=options.target_language, api_key=key,
                mode=options.mode, model=options.model or None, progress=progress, cache=worker_cache,
                on_cache_update=cache_changed, cancel_event=cancel_event,
            )
            if len(translated) != len(rows):
                raise TranslationError(tr("翻译结果数量与请求不一致，未应用任何修改", "Translation result count did not match the request; no changes were applied"))
            return {"translated": translated, "cache_entries": worker_cache.to_entries()}

        def succeeded(payload) -> None:
            translated = payload["translated"]
            self._translation_cache.merge_entries(payload.get("cache_entries", ()))
            self._persist_local_translation_cache()
            self._record_undo()
            for index, cue in zip(rows, translated):
                self.cues[index] = cue
            self._commit_undo()
            self._update_dirty_state()
            selected_after = rows if options.selected_only else previous_rows
            self._refresh_table(selected=selected_after)
            self._persist_project_quietly()
            if options.mode == "bilingual":
                status = tr("已生成双语字幕 {count} 条（Ctrl+Z 可撤销）", "Generated {count} bilingual subtitles (Ctrl+Z to undo)", count=len(rows))
            else:
                status = tr("已生成译文字幕 {count} 条（Ctrl+Z 可撤销）", "Generated {count} translated subtitles (Ctrl+Z to undo)", count=len(rows))
            self._set_status(status, tone="warn")

        return self._start_background_task(
            "translate",
            tr("正在翻译 {count} 条字幕（仅发送字幕文字）…", "Translating {count} subtitles (text only)…", count=len(rows)),
            job, succeeded, on_cache_update=self._on_translation_cache_updated,
        )

    def _open_word_alignment_export(self) -> None:
        if not self.cues:
            self._set_status(tr("还没有字幕可对齐", "There are no subtitles to align yet"), tone="danger")
            return
        if self._energy_envelope is None:
            self._set_status(tr("音频波形尚未加载完成，暂时无法进行能量低谷对齐", "The audio waveform has not loaded yet; energy-valley alignment is not available"), tone="danger")
            return
        default = self.srt_path.with_name(self.srt_path.stem + "_words.json")
        path, _ = QFileDialog.getSaveFileName(
            self, tr("导出逐词对齐 JSON", "Export word-alignment JSON"), str(default),
            tr("逐词对齐 JSON (*.json);;所有文件 (*)", "Word-alignment JSON (*.json);;All files (*)"),
        )
        if path:
            if not Path(path).suffix:
                path += ".json"
            self._export_word_alignment(path)

    def _export_word_alignment(self, path: str | os.PathLike) -> bool:
        if not self.cues:
            self._set_status(tr("还没有字幕可对齐", "There are no subtitles to align yet"), tone="danger")
            return False
        try:
            alignments = align_cues_words(self.cues, self._energy_envelope)
            save_word_alignment(path, self.cues, alignments)
        except (OSError, ValueError) as exc:
            self._set_status(tr("逐词对齐导出失败：{error}", "Word-alignment export failed: {error}", error=redact_text(exc, limit=180)), tone="danger")
            return False
        self._last_word_alignments = alignments
        word_count = sum(len(item.words) for item in alignments)
        snapped = sum(item.snapped_boundaries for item in alignments)
        self._last_word_alignment_path = Path(path)
        self._last_word_alignment_payload = word_alignment_payload(self.cues, alignments)
        self._persist_project_quietly()
        if snapped:
            self._set_status(tr(
                "已导出逐词近似对齐：{count} 个词/字，其中 {snapped} 个边界吸附到音频能量低谷 · {path}",
                "Exported approximate word alignment: {count} words/characters, with {snapped} boundaries snapped to audio energy valleys · {path}",
                count=word_count, snapped=snapped, path=path,
            ), tone="success")
        else:
            self._set_status(tr(
                "已导出逐词近似对齐：{count} 个词/字，按口播权重估算 · {path}",
                "Exported approximate word alignment: {count} words/characters estimated by spoken weight · {path}",
                count=word_count, path=path,
            ), tone="success")
        return True

    # ---------------------------------------------------------- save / close
    def _open_video_clip_dialog(self) -> None:
        if self.media_path is None or not self.media_path.is_file():
            self._set_status(tr("找不到源视频，无法剪辑", "Source video was not found; trimming is unavailable"), tone="danger")
            return
        duration = self._timeline_duration()
        if duration <= 0:
            self._set_status(tr("无法确定视频时长，不能剪辑", "The video duration is unknown; trimming is unavailable"), tone="danger")
            return
        dialog = VideoClipDialog(
            self, source_path=self.media_path, duration_ms=duration,
            position_ms=self._position_ms, srt_path=self.srt_path,
        )
        if dialog.exec() != QDialog.DialogCode.Accepted:
            dialog.deleteLater()
            return
        options = dialog.options()
        dialog.deleteLater()
        if options is None:
            return
        if options.output_path.exists():
            if not ask_confirm(
                self, tr("覆盖已有文件", "Overwrite existing file"),
                tr("输出文件已存在：\n{path}\n\n是否覆盖？", "The output file already exists:\n{path}\n\nOverwrite it?", path=options.output_path),
                confirm_text=tr("覆盖导出", "Overwrite and export"), cancel_text=tr("取消"),
            ):
                return
        source = self.media_path
        snapshot_cues = list(self.cues)
        tools = self._media_tools

        def job(_task, cancel_event, report_progress):
            return edit_video(
                source, options.output_path,
                options.start_ms, options.end_ms,
                delete=options.delete, mode=options.mode,
                cues=snapshot_cues, tools=tools,
                progress=report_progress, cancel_event=cancel_event,
            )

        def succeeded(result) -> None:
            srt_note = ""
            if options.save_subtitles:
                srt_out = options.output_path.with_suffix(".srt")
                try:
                    save_srt_file(srt_out, result.cues)
                    srt_note = tr("，字幕 {count} 条已同步", ", {count} subtitle cues synced", count=len(result.cues))
                except Exception as exc:
                    self._set_status(tr("视频已导出，但字幕保存失败：{error}", "Video exported, but saving subtitles failed: {error}", error=exc), tone="danger")
                    return
            action = tr("删除区间并拼接", "delete range and join") if options.delete else tr("片段导出", "clip export")
            self._set_status(tr(
                "视频剪辑完成（{action}）：{path}{note}", "Video trim complete ({action}): {path}{note}",
                action=action, path=result.output_path, note=srt_note,
            ), tone="success")

        self._start_background_task(
            "trim", tr("正在准备剪辑视频…", "Preparing to trim video…"), job, succeeded,
        )

    def _open_export_dialog(self) -> None:
        if self._background_task is not None:
            return
        if not self.cues:
            self._set_status(tr("还没有字幕可导出", "There are no subtitles to export yet"), tone="danger")
            return
        dialog = ExportDialog(self, self.srt_path, style_id=self._preview_style_id)
        if dialog.exec() != QDialog.DialogCode.Accepted:
            dialog.deleteLater()
            return
        path, fmt, style_id = dialog.output_path(), dialog.format_id(), dialog.style_id()
        dialog.deleteLater()
        self._export_subtitles_to(path, fmt, style_id=style_id, confirm_overwrite=True)

    def _export_subtitles_to(
        self, path: str | os.PathLike, fmt: str, *, style_id: str = "classic", confirm_overwrite: bool = False
    ) -> bool:
        target = Path(path)
        if not self.cues:
            self._set_status(tr("还没有字幕可导出", "There are no subtitles to export yet"), tone="danger")
            return False
        if confirm_overwrite and target.exists():
            if not ask_confirm(
                self, tr("覆盖已有文件", "Overwrite existing file"),
                tr("目标文件已存在：\n{path}\n\n是否覆盖？", "The target file already exists:\n{path}\n\nOverwrite it?", path=target),
                confirm_text=tr("覆盖导出", "Overwrite and export"), cancel_text=tr("取消"),
            ):
                return False
        try:
            export_subtitle_file(
                target, self.cues, fmt,
                title=self.srt_path.stem, style_id=style_id,
            )
        except (SubtitleEditError, OSError, ValueError) as exc:
            self._set_status(tr("导出失败：{error}", "Export failed: {error}", error=localize_core_error(exc)), tone="danger")
            return False
        style_label = ""
        if fmt in {"ass", "ssa"}:
            style = STYLE_BY_ID.get(style_id)
            style_label = tr("（{style}）", " ({style})", style=tr(style.label)) if style is not None else ""
        self._set_status(tr("已导出 {format}{style}：{path}", "Exported {format}{style}: {path}", format=fmt.upper(), style=style_label, path=target), tone="success")
        return True

    def _save(self) -> bool:
        if self._background_task is not None:
            return False
        if self._is_new_file and not self.cues:
            self._set_status(tr("至少添加或导入一条字幕后才能保存", "Add or import at least one subtitle before saving"), tone="danger")
            return False
        txt = self.txt_path if self.sync_txt_check.isChecked() else None
        try:
            count = save_srt_file(
                self.srt_path, self.cues, txt_path=txt, create_txt=self._create_txt
            )
        except (SubtitleEditError, OSError) as exc:
            self._set_status(tr("保存失败：{error}", "Save failed: {error}", error=localize_core_error(exc)), tone="danger")
            return False
        self._saved_cues = tuple(self.cues)
        self._dirty = False
        self._is_new_file = False
        try:
            stat = self.srt_path.stat()
            self._base_mtime_ns, self._base_size = int(stat.st_mtime_ns), int(stat.st_size)
        except OSError:
            pass
        delete_editor_draft(self.draft_dir, self.srt_path)
        self.was_saved = True
        self.saved_count = count
        self.saved.emit(str(self.srt_path), count)
        note = tr("（TXT 稿已同步）", " (TXT transcript synced)") if txt is not None and txt.is_file() else ""
        self._set_status(tr("已保存 · {count} 条字幕{note}", "Saved · {count} subtitles{note}", count=count, note=note), tone="success")
        self._persist_project_quietly()
        self._sync_actions()
        return True

    def _cleanup_after_close(self) -> None:
        self._dirty = False
        if self._draft_timer is not None:
            self._draft_timer.stop()
            self._draft_timer = None
        self._stop_waveform_loader()
        if self._player is not None:
            try:
                self._player.stop()
            except Exception:
                pass
        if self._find_dialog is not None:
            self._find_dialog.close()
        delete_editor_draft(self.draft_dir, self.srt_path)

    def _confirm_discard(self) -> bool:
        if not self._dirty:
            return True
        return ask_confirm(
            self, tr("未保存的修改"), tr("字幕有尚未保存的修改，确定放弃并关闭吗？"),
            confirm_text=tr("放弃修改"), cancel_text=tr("继续编辑"),
        )

    def reject(self) -> None:
        if self._background_task is not None:
            if not self._close_after_cancel and ask_confirm(
                self, tr("后台任务仍在运行", "Background task still running"),
                tr(
                    "后台任务仍在运行。现在关闭会先取消任务并清理临时文件，确定取消并关闭吗？",
                    "A background task is still running. Closing now will cancel it and clean up temporary files. Cancel the task and close?",
                ),
                confirm_text=tr("取消任务并关闭", "Cancel task and close"), cancel_text=tr("继续等待", "Keep waiting"),
            ):
                self._close_after_cancel = True
                self._cancel_background_task()
            return
        if self._confirm_discard():
            self._cleanup_after_close()
            super().reject()

    def closeEvent(self, event) -> None:  # noqa: N802
        if self._background_task is not None:
            if not self._close_after_cancel and ask_confirm(
                self, tr("后台任务仍在运行", "Background task still running"),
                tr(
                    "后台任务仍在运行。现在关闭会先取消任务并清理临时文件，确定取消并关闭吗？",
                    "A background task is still running. Closing now will cancel it and clean up temporary files. Cancel the task and close?",
                ),
                confirm_text=tr("取消任务并关闭", "Cancel task and close"), cancel_text=tr("继续等待", "Keep waiting"),
            ):
                self._close_after_cancel = True
                self._cancel_background_task()
            event.ignore()
            return
        if self._confirm_discard():
            self._cleanup_after_close()
            event.accept()
        else:
            event.ignore()
