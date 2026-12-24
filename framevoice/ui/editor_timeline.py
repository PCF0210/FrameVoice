"""字幕编辑台时间轴画布、波形解码 worker 与时间编辑框。"""

from __future__ import annotations

from .editor_common import _short_text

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


_TL_ALIGN_LEFT_VCENTER = Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignLeft


_TL_AXIS_TEXT_PEN = QPen(QColor("#81998E"))


_TL_CUE_BRUSH = QBrush(QColor("#213B34"))


_TL_CUE_PEN = QPen(QColor("#345A4D"), 1)


_TL_CUE_SEL_BRUSH = QBrush(QColor("#2E6B58"))


_TL_CUE_SEL_PEN = QPen(QColor("#8FF0CD"), 1.1)


_TL_CUE_TEXT_PEN = QPen(QColor("#D4E8DE"))


_TL_HANDLE_BRUSH = QBrush(QColor("#DFFFC1"))


_TL_HANDLE_PEN = QPen(QColor("#DFFFC1"), 1.4)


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
