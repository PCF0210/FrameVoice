"""内置字幕编辑器与视频预览联动界面。"""

from __future__ import annotations

import os
import time
from pathlib import Path

from PySide6.QtCore import QRectF, Qt, QTimer, QUrl, Signal
from PySide6.QtGui import QBrush, QColor, QKeySequence, QPainter, QPen, QShortcut, QTextCursor
from PySide6.QtWidgets import (
    QAbstractItemView,
    QCheckBox,
    QDialog,
    QFormLayout,
    QFrame,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QLineEdit,
    QMessageBox,
    QPlainTextEdit,
    QPushButton,
    QSizePolicy,
    QSlider,
    QSplitter,
    QTableWidget,
    QTableWidgetItem,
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

from .. import APP_NAME
from ..common.security import redact_text
from ..core.subtitle_edit import (
    SubtitleEditError,
    format_timecode,
    insert_cue_at,
    merge_cues,
    parse_srt,
    parse_timecode,
    save_srt_file,
    split_cue,
    split_cue_at_text,
)
from ..core.subtitles import Cue, format_srt_time
from .dialogs import ask_confirm


def _short_text(text: str, limit: int = 60) -> str:
    compact = " ".join(str(text).split())
    return compact if len(compact) <= limit else compact[: limit - 1] + "…"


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


class SubtitleTimelineWidget(QWidget):
    """自绘字幕时间轴：显示字幕块、当前播放位置，支持点击 / 拖动跳转。"""

    seekRequested = Signal(int)
    cueClicked = Signal(int)

    def __init__(self, parent: QWidget | None = None):
        super().__init__(parent)
        self.setObjectName("subtitleTimeline")
        self.setMinimumHeight(66)
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self._cues: list[Cue] = []
        self._duration_ms = 0
        self._position_ms = 0
        self._selected_index = -1
        self._dragging = False

    def set_cues(self, cues: list[Cue], duration_ms: int) -> None:
        self._cues = list(cues)
        self._duration_ms = max(int(duration_ms), max((c.end_ms for c in cues), default=0))
        self._position_ms = min(max(0, self._position_ms), self._duration_ms or 0)
        self.update()

    def set_position(self, position_ms: int) -> None:
        self._position_ms = max(0, int(position_ms))
        self.update()

    def set_selected(self, index: int) -> None:
        if index != self._selected_index:
            self._selected_index = index
            self.update()

    def _x_for_ms(self, ms: int) -> float:
        left, right = 10.0, max(11.0, float(self.width()) - 10.0)
        duration = max(1, self._duration_ms)
        ratio = max(0.0, min(1.0, ms / float(duration)))
        return left + (right - left) * ratio

    def _ms_for_x(self, x: float) -> int:
        left, right = 10.0, max(11.0, float(self.width()) - 10.0)
        ratio = max(0.0, min(1.0, (x - left) / max(1.0, right - left)))
        return int(round(ratio * self._duration_ms))

    def _cue_at(self, ms: int) -> int:
        for idx, cue in enumerate(self._cues):
            if cue.start_ms <= ms < cue.end_ms:
                return idx
        return -1

    def paintEvent(self, event) -> None:  # noqa: N802
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        outer = QRectF(0.5, 0.5, max(1.0, self.width() - 1.0), max(1.0, self.height() - 1.0))
        p.setPen(QPen(QColor("#233A32"), 1))
        p.setBrush(QColor("#091310"))
        p.drawRoundedRect(outer, 10, 10)
        if self._duration_ms <= 0:
            p.setPen(QColor("#789188"))
            p.drawText(self.rect(), Qt.AlignmentFlag.AlignCenter, "暂无字幕 · 点击上方“新字幕”添加")
            p.end()
            return
        left, right = 10.0, max(11.0, float(self.width()) - 10.0)
        # 时间刻度
        p.setPen(QPen(QColor("#1B3029"), 1))
        for i in range(5):
            x = left + (right - left) * i / 4.0
            p.drawLine(int(x), 8, int(x), self.height() - 18)
        # 字幕块
        for idx, cue in enumerate(self._cues):
            x1 = self._x_for_ms(cue.start_ms)
            x2 = self._x_for_ms(cue.end_ms)
            rect = QRectF(x1, 13, max(3.0, x2 - x1), 30)
            active = cue.start_ms <= self._position_ms < cue.end_ms
            selected = idx == self._selected_index
            if active:
                p.setBrush(QColor("#BDF475"))
                p.setPen(QPen(QColor("#E7FFC3"), 1.2))
            elif selected:
                p.setBrush(QColor("#2E6B58"))
                p.setPen(QPen(QColor("#8FF0CD"), 1.2))
            else:
                p.setBrush(QColor("#213B34"))
                p.setPen(QPen(QColor("#345A4D"), 1))
            p.drawRoundedRect(rect, 5, 5)
            if rect.width() >= 28:
                p.setPen(QColor("#07130F") if active else QColor("#D4E8DE"))
                p.drawText(
                    rect.adjusted(5, 0, -4, 0),
                    Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignLeft,
                    _short_text(cue.text, max(2, int(rect.width() // 11))),
                )
        # 播放头
        px = self._x_for_ms(self._position_ms)
        p.setPen(QPen(QColor("#FFCF70"), 2))
        p.drawLine(int(px), 6, int(px), self.height() - 14)
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(QColor("#FFCF70"))
        p.drawEllipse(QRectF(px - 4, 3, 8, 8))
        # 首尾时间
        p.setPen(QColor("#81998E"))
        start_text = format_srt_time(0)[3:8]
        end_text = format_srt_time(self._duration_ms)[:8]
        p.drawText(QRectF(left, self.height() - 17, 60, 14), Qt.AlignmentFlag.AlignLeft, start_text)
        p.drawText(QRectF(right - 70, self.height() - 17, 70, 14), Qt.AlignmentFlag.AlignRight, end_text)
        p.end()

    def mousePressEvent(self, event) -> None:  # noqa: N802
        if event.button() == Qt.MouseButton.LeftButton and self._duration_ms > 0:
            self._dragging = True
            ms = self._ms_for_x(event.position().x())
            idx = self._cue_at(ms)
            if idx >= 0:
                self.cueClicked.emit(idx)
            self.seekRequested.emit(ms)
            event.accept()
            return
        super().mousePressEvent(event)

    def mouseMoveEvent(self, event) -> None:  # noqa: N802
        if self._dragging and self._duration_ms > 0:
            self.seekRequested.emit(self._ms_for_x(event.position().x()))
            event.accept()
            return
        super().mouseMoveEvent(event)

    def mouseReleaseEvent(self, event) -> None:  # noqa: N802
        if self._dragging and event.button() == Qt.MouseButton.LeftButton:
            self._dragging = False
            if self._duration_ms > 0:
                self.seekRequested.emit(self._ms_for_x(event.position().x()))
            event.accept()
            return
        super().mouseReleaseEvent(event)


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


class SubtitleEditorDialog(QDialog):
    """字幕编辑器：表格 + 多行文本编辑 + 时间码修改 + 视频预览 + 时间轴联动。"""

    saved = Signal(str, int)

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
    ):
        super().__init__(parent)
        self.setObjectName("subtitleEditor")
        self.setWindowTitle(f"字幕编辑器 · {APP_NAME}")
        self.setModal(True)
        self.resize(1240, 820)
        self.setMinimumSize(1040, 700)

        self.srt_path = Path(srt_path)
        self.media_path = Path(media_path) if media_path else None
        self.txt_path = Path(txt_path) if txt_path else None
        try:
            raw = self.srt_path.read_text(encoding="utf-8-sig")
        except OSError as exc:
            raise SubtitleEditError(f"无法读取字幕文件：{exc}") from exc
        self.cues: list[Cue] = parse_srt(raw)
        self._saved_cues = tuple(self.cues)
        self._undo_stack: list[list[Cue]] = []
        self._redo_stack: list[list[Cue]] = []
        self._last_text_edit: tuple[int, float] | None = None
        self._updating_table = False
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
        self.was_saved = False
        self.saved_count = len(self.cues)

        self._build_ui(is_video=is_video, enable_media=enable_media)
        self._install_shortcuts()
        self._refresh_table(selected=0 if self.cues else -1)
        self._set_status(f"已载入 {len(self.cues)} 条字幕" if self.cues else "还没有字幕，点击“新字幕”开始编辑", tone="muted")

    # ------------------------------------------------------------------ UI
    def _build_ui(self, *, is_video: bool, enable_media: bool) -> None:
        root = QVBoxLayout(self)
        root.setContentsMargins(18, 14, 18, 14)
        root.setSpacing(10)

        header = QHBoxLayout()
        header.setSpacing(10)
        title = QLabel("字幕编辑器")
        title.setObjectName("dialogTitle")
        header.addWidget(title)
        file_label = QLabel(self.srt_path.name)
        file_label.setObjectName("editorFileLabel")
        file_label.setToolTip(str(self.srt_path))
        header.addWidget(file_label)
        header.addStretch(1)
        self.count_label = QLabel()
        self.count_label.setObjectName("editorCountLabel")
        header.addWidget(self.count_label)
        root.addLayout(header)

        toolbar = QHBoxLayout()
        toolbar.setSpacing(6)
        self.btn_add = QPushButton("＋ 新字幕")
        self.btn_add.setToolTip("在当前播放位置附近的空隙插入一条字幕")
        self.btn_delete = QPushButton("删除")
        self.btn_split = QPushButton("在播放处拆分")
        self.btn_merge = QPushButton("与下一条合并")
        self.btn_undo = QPushButton("撤销")
        self.btn_redo = QPushButton("重做")
        self.btn_find = QPushButton("查找替换")
        for btn in (self.btn_add, self.btn_delete, self.btn_split, self.btn_merge, self.btn_undo, self.btn_redo, self.btn_find):
            btn.setProperty("class", "editorTool")
            btn.setCursor(Qt.CursorShape.PointingHandCursor)
            toolbar.addWidget(btn)
        toolbar.addStretch(1)
        self.sync_txt_check = QCheckBox("同步更新 TXT 稿（如存在）")
        self.sync_txt_check.setChecked(True)
        self.sync_txt_check.setToolTip("勾选后，保存字幕时如果同名字幕旁存在 TXT 文稿，会一并更新其文本。")
        toolbar.addWidget(self.sync_txt_check)
        root.addLayout(toolbar)

        self.btn_add.clicked.connect(self._add_cue)
        self.btn_delete.clicked.connect(self._delete_cue)
        self.btn_split.clicked.connect(self._split_selected_cue)
        self.btn_merge.clicked.connect(self._merge_with_next)
        self.btn_undo.clicked.connect(self._undo)
        self.btn_redo.clicked.connect(self._redo)
        self.btn_find.clicked.connect(self._open_find_replace)

        splitter = QSplitter(Qt.Orientation.Horizontal)
        splitter.setChildrenCollapsible(False)
        splitter.addWidget(self._build_preview_panel(is_video=is_video, enable_media=enable_media))
        splitter.addWidget(self._build_edit_panel())
        splitter.setStretchFactor(0, 5)
        splitter.setStretchFactor(1, 4)
        splitter.setSizes([670, 540])
        root.addWidget(splitter, 1)

        footer = QHBoxLayout()
        footer.setSpacing(10)
        self.status_label = QLabel()
        self.status_label.setObjectName("editorStatus")
        self.status_label.setWordWrap(True)
        footer.addWidget(self.status_label, 1)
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
        lay.setContentsMargins(0, 0, 8, 0)
        lay.setSpacing(8)

        self.video_frame = QFrame()
        self.video_frame.setObjectName("videoPanel")
        self.video_frame.setMinimumHeight(300)
        frame_lay = QVBoxLayout(self.video_frame)
        frame_lay.setContentsMargins(0, 0, 0, 0)
        frame_lay.setSpacing(0)

        use_video_widget = bool(enable_media and _MEDIA_AVAILABLE and is_video)
        if use_video_widget:
            assert QVideoWidget is not None
            self._video_widget = QVideoWidget(self.video_frame)
            self._video_widget.setObjectName("videoPreview")
            self._video_widget.setMinimumHeight(290)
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
        self.media_hint.setWordWrap(True)
        if self.media_path is not None:
            self.media_hint.setText(f"预览：{self.media_path.name}")
            self.media_hint.setToolTip(str(self.media_path))
        else:
            self.media_hint.setText("没有可用的媒体路径，仅编辑字幕")
        lay.addWidget(self.media_hint)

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
        lay.addLayout(control_row)

        self.timeline = SubtitleTimelineWidget()
        self.timeline.seekRequested.connect(self._seek_to)
        self.timeline.cueClicked.connect(self._on_timeline_cue_clicked)
        lay.addWidget(self.timeline)

        hint = QLabel("点击字幕或时间轴可跳转预览 · 拖动时间轴定位 · Ctrl+Space 播放/暂停")
        hint.setObjectName("editorHint")
        hint.setWordWrap(True)
        lay.addWidget(hint)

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
                self.media_hint.setText(f"找不到媒体文件：{self.media_path.name}")
        except Exception as exc:  # 媒体后端不可用时降级为纯字幕编辑
            self._player = None
            self._audio = None
            self.media_hint.setText(f"媒体预览不可用：{redact_text(exc, limit=120)}")

    def _build_edit_panel(self) -> QWidget:
        panel = QWidget()
        lay = QVBoxLayout(panel)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(7)

        self.list_label = QLabel("字幕列表")
        self.list_label.setObjectName("editorSectionLabel")
        lay.addWidget(self.list_label)
        self.table = QTableWidget(0, 4)
        self.table.setObjectName("subtitleTable")
        self.table.setHorizontalHeaderLabels(["#", "开始", "结束", "字幕文本"])
        self.table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.table.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
        self.table.setEditTriggers(
            QAbstractItemView.EditTrigger.DoubleClicked
            | QAbstractItemView.EditTrigger.EditKeyPressed
            | QAbstractItemView.EditTrigger.SelectedClicked
        )
        self.table.setAlternatingRowColors(True)
        self.table.setShowGrid(False)
        self.table.verticalHeader().setVisible(False)
        self.table.verticalHeader().setDefaultSectionSize(34)
        header = self.table.horizontalHeader()
        header.setSectionResizeMode(0, QHeaderView.ResizeMode.Fixed)
        header.setSectionResizeMode(1, QHeaderView.ResizeMode.Fixed)
        header.setSectionResizeMode(2, QHeaderView.ResizeMode.Fixed)
        header.setSectionResizeMode(3, QHeaderView.ResizeMode.Stretch)
        self.table.setColumnWidth(0, 42)
        self.table.setColumnWidth(1, 114)
        self.table.setColumnWidth(2, 114)
        self.table.itemChanged.connect(self._on_table_item_changed)
        self.table.itemSelectionChanged.connect(self._on_selection_changed)
        self.table.cellClicked.connect(self._on_table_cell_clicked)
        lay.addWidget(self.table, 1)

        self.text_label = QLabel("选中字幕文本（Enter 在光标处拆分，Shift+Enter 换行）")
        self.text_label.setObjectName("editorHint")
        lay.addWidget(self.text_label)
        self.text_edit = CueTextEdit()
        self.text_edit.setObjectName("cueTextEdit")
        self.text_edit.setPlaceholderText("在上方列表选择一条字幕，然后在这里编辑文本……")
        self.text_edit.setMinimumHeight(104)
        self.text_edit.setMaximumHeight(170)
        self.text_edit.setUndoRedoEnabled(False)
        self.text_edit.textChanged.connect(self._on_text_changed)
        self.text_edit.splitRequested.connect(self._split_current_cue_at_cursor)
        lay.addWidget(self.text_edit)
        hint = QLabel("提示：双击“开始 / 结束”单元格可修改时间码；格式 HH:MM:SS,mmm。")
        hint.setObjectName("editorHint")
        hint.setWordWrap(True)
        lay.addWidget(hint)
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
        ):
            shortcut = QShortcut(QKeySequence(sequence), self)
            shortcut.activated.connect(slot)
            self._shortcuts.append(shortcut)

    # -------------------------------------------------------------- helpers
    def cue_count(self) -> int:
        return len(self.cues)

    def _timeline_duration(self) -> int:
        return max(
            self._video_duration_ms,
            self._player.duration() if self._player is not None else 0,
            max((c.end_ms for c in self.cues), default=0),
        )

    def _selected_index(self) -> int:
        row = self.table.currentRow()
        return row if 0 <= row < len(self.cues) else -1

    def _set_status(self, message: str, *, tone: str = "muted") -> None:
        self.status_label.setText(message)
        self.status_label.setProperty("tone", tone)
        style = self.status_label.style()
        if style is not None:
            style.unpolish(self.status_label)
            style.polish(self.status_label)
        self.status_label.update()

    def _sync_actions(self) -> None:
        row = self._selected_index()
        self.btn_delete.setEnabled(row >= 0)
        self.btn_merge.setEnabled(0 <= row < len(self.cues) - 1)
        cue = self.cues[row] if row >= 0 else None
        can_split = cue is not None and cue.start_ms < self._position_ms < cue.end_ms and len("".join(cue.text.split())) >= 2
        self.btn_split.setEnabled(can_split)
        self.btn_undo.setEnabled(bool(self._undo_stack))
        self.btn_redo.setEnabled(bool(self._redo_stack))
        self.btn_save.setEnabled(self._dirty)
        self.btn_add.setEnabled(not (self._video_duration_ms > 0 and self._position_ms >= self._video_duration_ms))
        self.count_label.setText(f"{len(self.cues)} 条字幕")
        self.list_label.setText(f"字幕列表 · {len(self.cues)} 条")

    def _update_dirty_state(self) -> None:
        dirty = tuple(self.cues) != self._saved_cues
        changed = dirty != self._dirty
        self._dirty = dirty
        if changed:
            if dirty:
                self._set_status("● 有未保存的修改", tone="warn")
            else:
                self._set_status(f"已保存 · {len(self.cues)} 条字幕", tone="success")
        self._sync_actions()

    def _record_undo(self, text_row: int | None = None) -> None:
        now = time.monotonic()
        if (
            text_row is not None
            and self._last_text_edit is not None
            and self._last_text_edit[0] == text_row
            and now - self._last_text_edit[1] <= 1.2
        ):
            self._last_text_edit = (text_row, now)
        else:
            self._undo_stack.append(list(self.cues))
            if len(self._undo_stack) > 200:
                del self._undo_stack[0]
            self._last_text_edit = (text_row, now) if text_row is not None else None
        self._redo_stack.clear()

    def _refresh_table(self, selected: int | None = None) -> None:
        self._updating_table = True
        self.table.blockSignals(True)
        self.table.setRowCount(len(self.cues))
        for row, cue in enumerate(self.cues):
            idx_item = QTableWidgetItem(str(row + 1))
            idx_item.setFlags(idx_item.flags() & ~Qt.ItemFlag.ItemIsEditable)
            idx_item.setTextAlignment(Qt.AlignmentFlag.AlignCenter)
            idx_item.setForeground(QBrush(QColor("#8FB0A1")))
            start_item = QTableWidgetItem(format_timecode(cue.start_ms))
            end_item = QTableWidgetItem(format_timecode(cue.end_ms))
            text_item = QTableWidgetItem(cue.text.replace("\n", " / "))
            text_item.setFlags(text_item.flags() & ~Qt.ItemFlag.ItemIsEditable)
            text_item.setToolTip(cue.text)
            self.table.setItem(row, 0, idx_item)
            self.table.setItem(row, 1, start_item)
            self.table.setItem(row, 2, end_item)
            self.table.setItem(row, 3, text_item)
        self.table.blockSignals(False)
        self._updating_table = False
        duration = self._timeline_duration()
        self._video_duration_ms = max(self._video_duration_ms, 0)
        self.time_slider.blockSignals(True)
        self.time_slider.setRange(0, max(1, duration))
        self.time_slider.setValue(min(self._position_ms, max(1, duration)))
        self.time_slider.blockSignals(False)
        self.timeline.set_cues(self.cues, duration)
        if selected is None:
            selected = self._selected_index()
        if 0 <= selected < len(self.cues):
            self._select_row(selected)
        else:
            self._syncing_selection = True
            self.table.clearSelection()
            self.table.setCurrentCell(-1, -1)
            self._syncing_selection = False
            self._load_text_editor(-1)
            self.timeline.set_selected(-1)
        self._active_index = -1
        self._update_active_index(scroll=False)
        self._sync_actions()

    def _select_row(self, row: int, *, scroll: bool = True) -> None:
        if not (0 <= row < len(self.cues)):
            return
        self._syncing_selection = True
        self.table.setCurrentCell(row, 1)
        self.table.selectRow(row)
        if scroll:
            item = self.table.item(row, 0)
            if item is not None:
                self.table.scrollToItem(item, QAbstractItemView.ScrollHint.PositionAtCenter)
        self._syncing_selection = False
        self._load_text_editor(row)
        self.timeline.set_selected(row)
        self._sync_actions()

    def _load_text_editor(self, row: int) -> None:
        self._loading_text = True
        if 0 <= row < len(self.cues):
            self.text_edit.setEnabled(True)
            self.text_edit.setPlainText(self.cues[row].text)
        else:
            self.text_edit.setEnabled(False)
            self.text_edit.setPlainText("")
        self._loading_text = False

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
        self.time_label.setText(f"{format_timecode(self._position_ms)} / {format_timecode(duration)}")
        self._update_active_index(scroll=self._player is not None and self._player.playbackState() == QMediaPlayer.PlaybackState.PlayingState)
        self._sync_actions()

    def _update_active_index(self, *, scroll: bool) -> None:
        idx = -1
        for i, cue in enumerate(self.cues):
            if cue.start_ms <= self._position_ms < cue.end_ms:
                idx = i
                break
        old = self._active_index
        self._active_index = idx
        previous_guard = self._updating_table
        self._updating_table = True
        for row in {r for r in (old, idx) if 0 <= r < self.table.rowCount()}:
            for col in range(self.table.columnCount()):
                item = self.table.item(row, col)
                if item is not None:
                    item.setBackground(QBrush(QColor("#18362D")) if row == idx else QBrush())
        self._updating_table = previous_guard
        if scroll and idx >= 0:
            item = self.table.item(idx, 0)
            if item is not None:
                self.table.scrollToItem(item, QAbstractItemView.ScrollHint.EnsureVisible)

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
            self._select_row(index, scroll=True)

    # ---------------------------------------------------------- media player
    def _toggle_play(self) -> None:
        if self._player is None:
            self._set_status("当前为无媒体预览模式，仅支持编辑与时间轴定位", tone="muted")
            return
        if self._player.playbackState() == QMediaPlayer.PlaybackState.PlayingState:
            self._player.pause()
            return
        duration = self._player.duration()
        if duration > 0 and self._player.position() >= duration - 30:
            self._player.setPosition(0)
        self._player.play()

    def _on_playback_state(self, state) -> None:
        if QMediaPlayer is not None and state == QMediaPlayer.PlaybackState.PlayingState:
            self.btn_play.setText("⏸ 暂停")
        else:
            self.btn_play.setText("▶ 播放")

    def _on_player_position(self, position: int) -> None:
        self._position_ms = max(0, int(position))
        self._apply_position_ui()

    def _on_player_duration(self, duration: int) -> None:
        if duration > 0:
            self._video_duration_ms = max(self._video_duration_ms, int(duration))
            self.timeline.set_cues(self.cues, self._timeline_duration())
            self._apply_position_ui()

    def _on_player_error(self, *args) -> None:
        detail = redact_text(args[-1] if args else "未知错误", limit=120)
        self.media_hint.setText(f"媒体预览不可用：{detail or '格式不受当前 Qt 媒体后端支持'}")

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
        row = self._selected_index()
        self._load_text_editor(row)
        self.timeline.set_selected(row)
        self._sync_actions()

    def _on_table_cell_clicked(self, row: int, _column: int) -> None:
        if self._syncing_selection or not (0 <= row < len(self.cues)):
            return
        self._select_row(row, scroll=False)
        self._seek_to(self.cues[row].start_ms)

    def _on_table_item_changed(self, item: QTableWidgetItem) -> None:
        if self._updating_table:
            return
        row, col = item.row(), item.column()
        if not (0 <= row < len(self.cues)) or col not in (1, 2):
            return
        old = self.cues[row]
        try:
            start = parse_timecode(self.table.item(row, 1).text()) if self.table.item(row, 1) else old.start_ms
            end = parse_timecode(self.table.item(row, 2).text()) if self.table.item(row, 2) else old.end_ms
            if end <= start:
                raise SubtitleEditError("结束时间必须晚于开始时间")
            if row > 0 and start < self.cues[row - 1].end_ms:
                raise SubtitleEditError(f"开始时间不能早于上一条结束时间 {format_timecode(self.cues[row - 1].end_ms)}")
            if row + 1 < len(self.cues) and end > self.cues[row + 1].start_ms:
                raise SubtitleEditError(f"结束时间不能晚于下一条开始时间 {format_timecode(self.cues[row + 1].start_ms)}")
            new_cue = Cue(start, end, old.text)
        except SubtitleEditError as exc:
            self._set_status(f"时间修改无效：{exc}", tone="danger")
            QTimer.singleShot(0, lambda r=row: self._refresh_table(selected=r))
            return
        if start == old.start_ms and end == old.end_ms:
            return
        self._record_undo()
        self.cues[row] = new_cue
        self._update_dirty_state()
        self._refresh_table(selected=row)
        self._seek_to(new_cue.start_ms)
        self._set_status(f"已更新第 {row + 1} 条时间码", tone="warn" if self._dirty else "muted")

    def _on_text_changed(self) -> None:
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
        self.cues[row] = Cue(old.start_ms, old.end_ms, new_text)
        self._updating_table = True
        item = self.table.item(row, 3)
        if item is not None:
            item.setText(new_text.replace("\n", " / "))
            item.setToolTip(new_text)
        self._updating_table = False
        self.timeline.set_cues(self.cues, self._timeline_duration())
        self._update_dirty_state()

    # ------------------------------------------------------------- actions
    def _add_cue(self) -> None:
        try:
            new_cues, idx = insert_cue_at(self.cues, self._position_ms, self._timeline_duration() if self._video_duration_ms > 0 else 0)
        except SubtitleEditError as exc:
            self._set_status(f"无法插入字幕：{exc}", tone="danger")
            return
        self._record_undo()
        self.cues = new_cues
        self._update_dirty_state()
        self._refresh_table(selected=idx)
        self._seek_to(self.cues[idx].start_ms)
        self.text_edit.setFocus()
        self.text_edit.selectAll()
        self._set_status("已插入新字幕，可在下方直接修改文本", tone="warn")

    def _delete_cue(self) -> None:
        row = self._selected_index()
        if row < 0:
            return
        self._record_undo()
        removed = self.cues.pop(row)
        self._update_dirty_state()
        next_row = min(row, len(self.cues) - 1)
        self._refresh_table(selected=next_row)
        self._set_status(f"已删除字幕：{_short_text(removed.text, 24)}", tone="warn")

    def _split_selected_cue(self) -> None:
        row = self._selected_index()
        if row < 0:
            return
        try:
            left, right = split_cue(self.cues[row], self._position_ms)
        except SubtitleEditError as exc:
            self._set_status(f"无法拆分：{exc}", tone="danger")
            return
        self._record_undo()
        self.cues[row : row + 1] = [left, right]
        self._update_dirty_state()
        self._refresh_table(selected=row)
        self._set_status(f"已在 {format_timecode(self._position_ms)} 拆分第 {row + 1} 条字幕", tone="warn")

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
            self._set_status(f"无法拆分：{exc}", tone="danger")
            return False
        self._record_undo()
        self.cues[row : row + 1] = [left, right]
        self._update_dirty_state()
        self._refresh_table(selected=row + 1)
        self._seek_to(right.start_ms)
        self.text_edit.setFocus()
        cursor = self.text_edit.textCursor()
        cursor.movePosition(QTextCursor.MoveOperation.Start)
        self.text_edit.setTextCursor(cursor)
        source = "播放位置" if at_ms is not None else "文字比例估算"
        self._set_status(
            f"已按 Enter 拆分为第 {row + 1}、{row + 2} 条字幕（时间边界 {format_timecode(right.start_ms)}，{source}）",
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
            self._set_status(f"无法合并：{exc}", tone="danger")
            return
        self._record_undo()
        self.cues[row : row + 2] = [merged]
        self._update_dirty_state()
        self._refresh_table(selected=row)
        self._set_status("已与下一条合并，可在下方调整文本与时间", tone="warn")

    def _undo(self) -> None:
        if not self._undo_stack:
            return
        self._redo_stack.append(list(self.cues))
        self.cues = self._undo_stack.pop()
        self._last_text_edit = None
        row = min(max(self._selected_index(), 0), len(self.cues) - 1)
        self._update_dirty_state()
        self._refresh_table(selected=row)
        self._set_status("已撤销", tone="warn" if self._dirty else "muted")

    def _redo(self) -> None:
        if not self._redo_stack:
            return
        self._undo_stack.append(list(self.cues))
        self.cues = self._redo_stack.pop()
        self._last_text_edit = None
        row = min(max(self._selected_index(), 0), len(self.cues) - 1)
        self._update_dirty_state()
        self._refresh_table(selected=row)
        self._set_status("已重做", tone="warn" if self._dirty else "muted")

    # ------------------------------------------------------- find / replace
    def _open_find_replace(self) -> None:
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
            self._set_status("请输入要查找的文字", tone="danger")
            return False
        start = self._selected_index() + 1
        for offset in range(len(self.cues)):
            idx = (start + offset) % len(self.cues)
            if needle in self.cues[idx].text:
                self._select_row(idx)
                self._seek_to(self.cues[idx].start_ms)
                self._set_status(f"找到第 {idx + 1} 条字幕", tone="muted")
                return True
        self._set_status(f"未找到“{_short_text(needle, 24)}”", tone="danger")
        return False

    def _replace_current(self, needle: str, replacement: str) -> bool:
        needle = str(needle)
        if not needle:
            self._set_status("请输入要查找的文字", tone="danger")
            return False
        row = self._selected_index()
        if not (0 <= row < len(self.cues)) or needle not in self.cues[row].text:
            return self._find_next(needle)
        old = self.cues[row]
        new_text = old.text.replace(needle, str(replacement), 1)
        if new_text != old.text:
            self._record_undo()
            self.cues[row] = Cue(old.start_ms, old.end_ms, new_text)
            self._update_dirty_state()
            self._refresh_table(selected=row)
            self._set_status(f"已替换第 {row + 1} 条字幕中的 1 处文本", tone="warn")
        return True

    def _replace_all(self, needle: str, replacement: str) -> int:
        needle = str(needle)
        if not needle:
            self._set_status("请输入要查找的文字", tone="danger")
            return 0
        total = sum(c.text.count(needle) for c in self.cues)
        if total <= 0:
            self._set_status(f"未找到“{_short_text(needle, 24)}”", tone="danger")
            return 0
        row = self._selected_index()
        self._record_undo()
        self.cues = [Cue(c.start_ms, c.end_ms, c.text.replace(needle, str(replacement))) for c in self.cues]
        self._update_dirty_state()
        self._refresh_table(selected=row)
        self._set_status(f"已替换 {total} 处文本", tone="warn")
        return total

    # ---------------------------------------------------------- save / close
    def _save(self) -> bool:
        txt = self.txt_path if self.sync_txt_check.isChecked() else None
        try:
            count = save_srt_file(self.srt_path, self.cues, txt_path=txt)
        except (SubtitleEditError, OSError) as exc:
            self._set_status(f"保存失败：{exc}", tone="danger")
            return False
        self._saved_cues = tuple(self.cues)
        self._dirty = False
        self.was_saved = True
        self.saved_count = count
        self.saved.emit(str(self.srt_path), count)
        self._set_status(f"已保存 · {count} 条字幕" + ("（TXT 稿已同步）" if txt is not None and txt.is_file() else ""), tone="success")
        self._sync_actions()
        return True

    def _confirm_discard(self) -> bool:
        if not self._dirty:
            return True
        return ask_confirm(
            self, "未保存的修改", "字幕有尚未保存的修改，确定放弃并关闭吗？",
            confirm_text="放弃修改", cancel_text="继续编辑",
        )

    def reject(self) -> None:
        if self._confirm_discard():
            super().reject()

    def closeEvent(self, event) -> None:  # noqa: N802
        if self._player is not None:
            try:
                self._player.stop()
            except Exception:
                pass
        if self._find_dialog is not None:
            self._find_dialog.close()
        if self._confirm_discard():
            event.accept()
        else:
            event.ignore()
