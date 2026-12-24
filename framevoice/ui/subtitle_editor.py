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
from .editor_common import _set_widget_tone, _short_text
from .editor_dialogs import ExportDialog, FindReplaceDialog
from .editor_layout import EditorLayoutMixin
from .editor_preview import SubtitlePreviewOverlay
from .editor_timeline import (
    CueTextEdit,
    SubtitleTimelineWidget,
    WaveformWorker,
    _TL_ALIGN_LEFT_VCENTER,
    _TL_AXIS_TEXT_PEN,
    _TL_CUE_BRUSH,
    _TL_CUE_PEN,
    _TL_CUE_SEL_BRUSH,
    _TL_CUE_SEL_PEN,
    _TL_CUE_TEXT_PEN,
    _TL_HANDLE_BRUSH,
    _TL_HANDLE_PEN,
)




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






# 时间轴字幕层的固定配色与画笔：整层重绘时复用，避免逐条字幕创建 QColor / QPen。














class SubtitleEditorDialog(EditorLayoutMixin, QDialog):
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
