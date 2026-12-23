"""内置字幕编辑器与视频预览联动界面。"""

from __future__ import annotations

import os
import math
import bisect
import time
from array import array
from pathlib import Path

from PySide6.QtCore import QItemSelectionModel, QObject, QProcess, QRectF, Qt, QTimer, QUrl, Signal
from PySide6.QtGui import QBrush, QColor, QImage, QKeySequence, QPainter, QPen, QPixmap, QShortcut, QTextCursor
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

from .. import APP_NAME
from ..common.config import get_data_dir
from ..common.security import redact_text
from ..core.subtitle_edit import (
    SubtitleEditError,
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
from ..core.subtitle_formats import (
    EXPORT_FORMATS,
    STYLE_BY_ID,
    STYLE_TEMPLATES,
    export_subtitle_file,
)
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
from .video_clip_dialog import VideoClipDialog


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
        self._wave_frame_ms = 20
        self._wave_loading = False
        self._zoom = 1.0
        self._view_start_ms = 0
        self._view_end_ms = 0

    def set_cues(self, cues: list[Cue], duration_ms: int) -> None:
        self._cues = list(cues)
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
            p.drawText(QRectF(left, center - 12, right - left, 24), Qt.AlignmentFlag.AlignCenter, "正在分析音频波形…")
        p.end()
        self._wave_layer_cache = pixmap
        self._wave_cache_key = key
        self._wave_cache_builds += 1
        return pixmap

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
        # 波形静态层来自 QPixmap 缓存，播放时只重画笔头与字幕块
        p.drawPixmap(0, 0, self._ensure_wave_layer())
        # 字幕块与拖动手柄
        visible_indices = self._visible_indices(view_start, self._view_end_ms)
        self._painted_cues = len(visible_indices)
        for idx in visible_indices:
            start, end = self._display_range(idx)
            x1 = self._x_for_ms(max(start, view_start))
            x2 = self._x_for_ms(min(end, self._view_end_ms))
            rect = QRectF(x1, 76, max(3.0, x2 - x1), 18)
            active = start <= self._position_ms < end
            selected = idx in self._selected_set
            if active:
                p.setBrush(QColor("#BDF475"))
                p.setPen(QPen(QColor("#E7FFC3"), 1.1))
            elif selected:
                p.setBrush(QColor("#2E6B58"))
                p.setPen(QPen(QColor("#8FF0CD"), 1.1))
            else:
                p.setBrush(QColor("#213B34"))
                p.setPen(QPen(QColor("#345A4D"), 1))
            p.drawRoundedRect(rect, 4, 4)
            if rect.width() >= 26:
                p.setPen(QColor("#07130F") if active else QColor("#D4E8DE"))
                p.drawText(
                    rect.adjusted(4, 0, -3, 0),
                    Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignLeft,
                    _short_text(self._cues[idx].text, max(2, int(rect.width() // 9))),
                )
            if selected:
                p.setPen(QPen(QColor("#DFFFC1"), 1.4))
                p.setBrush(QColor("#DFFFC1"))
                for edge_ms in (start, end):
                    if view_start <= edge_ms <= self._view_end_ms:
                        hx = self._x_for_ms(edge_ms)
                        p.drawRoundedRect(QRectF(hx - 2.5, 73, 5, 24), 2.5, 2.5)
        # 播放头
        if view_start <= self._position_ms <= self._view_end_ms:
            px = self._x_for_ms(self._position_ms)
            p.setPen(QPen(QColor("#FFCF70"), 2))
            p.drawLine(int(px), 5, int(px), 101)
            p.setPen(Qt.PenStyle.NoPen)
            p.setBrush(QColor("#FFCF70"))
            p.drawEllipse(QRectF(px - 4, 2, 8, 8))
        p.setPen(QColor("#81998E"))
        start_text = format_srt_time(view_start)[:11]
        end_text = format_srt_time(self._view_end_ms)[:11]
        p.drawText(QRectF(left, self.height() - 15, 90, 13), Qt.AlignmentFlag.AlignLeft, start_text)
        p.drawText(QRectF(right - 90, self.height() - 15, 90, 13), Qt.AlignmentFlag.AlignRight, end_text)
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


class ExportDialog(QDialog):
    """选择导出格式、ASS/SSA 样式模板与目标文件。"""

    def __init__(self, parent: QWidget | None, srt_path: Path):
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
        self.style_desc.setText(style.description if style is not None and self.format_combo.currentData() in {"ass", "ssa"} else "SRT / VTT / LRC / JSON 不使用 ASS 样式模板。")

    def _browse(self) -> None:
        ext = self._format_ext()
        label = next((lbl for f, lbl, _e in EXPORT_FORMATS if f == self.format_id()), "字幕文件")
        path, _ = QFileDialog.getSaveFileName(self, "导出字幕到", self.path_edit.text().strip(), label)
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
    ):
        super().__init__(parent)
        self.setObjectName("subtitleEditor")
        self.setWindowTitle(f"字幕编辑器 · {APP_NAME}")
        self.setModal(True)
        self.resize(1260, 900)
        self.setMinimumSize(1080, 760)

        self.srt_path = Path(srt_path)
        self.media_path = Path(media_path) if media_path else None
        self.txt_path = Path(txt_path) if txt_path else None
        self.max_line_chars = max(1, int(max_line_chars))
        self._quality_cache = SubtitleQualityCache(max_line_chars=self.max_line_chars)
        self.draft_dir = Path(draft_dir) if draft_dir is not None else get_data_dir() / "editor_drafts"
        self._draft_path = draft_file_path(self.draft_dir, self.srt_path)
        self._autosave_interval_ms = max(200, int(autosave_interval_ms))
        self._draft_timer: QTimer | None = None
        self._media_tools = media_tools
        self._create_txt = bool(create_txt)
        self._sync_txt_default = bool(sync_txt_default)
        self._is_new_file = not self.srt_path.exists()
        if self._is_new_file:
            self._base_mtime_ns = 0
            self._base_size = 0
            file_cues: list[Cue] = []
        else:
            try:
                stat = self.srt_path.stat()
                raw = self.srt_path.read_text(encoding="utf-8-sig")
            except OSError as exc:
                raise SubtitleEditError(f"无法读取字幕文件：{exc}") from exc
            self._base_mtime_ns = int(stat.st_mtime_ns)
            self._base_size = int(stat.st_size)
            file_cues = parse_srt(raw)
        self.cues: list[Cue] = list(file_cues)
        self._saved_cues = tuple(file_cues)
        self._recovered_draft = False
        draft = load_editor_draft(self.draft_dir, self.srt_path)
        if draft is not None and draft.cues != tuple(file_cues):
            restore = draft_restore
            if restore is None:
                restore = ask_confirm(
                    parent, "发现未保存的字幕草稿",
                    f"检测到「{self.srt_path.name}」上次有未保存的修改（草稿时间：{draft.updated_at or '未知'}）。\n\n是否恢复这些修改？",
                    confirm_text="恢复草稿", cancel_text="丢弃草稿",
                )
            if restore:
                self.cues = list(draft.cues)
                self._recovered_draft = True
            else:
                delete_editor_draft(self.draft_dir, self.srt_path)
        self._undo_stack: list[list[Cue]] = []
        self._redo_stack: list[list[Cue]] = []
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
        self.was_saved = False
        self.saved_count = len(self.cues)

        self._build_ui(is_video=is_video, enable_media=enable_media)
        self._install_shortcuts()
        self._refresh_table(selected=0 if self.cues else -1)
        self._setup_autosave()
        self._start_waveform_loader(enable_media=enable_media)
        self._update_dirty_state()
        if self._recovered_draft:
            self._set_status("已恢复上次未保存的草稿，请检查后按 Ctrl+S 保存", tone="warn")
        else:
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
        self.btn_import = QPushButton("导入字幕…")
        self.btn_import.setToolTip("导入已有 SRT 字幕到当前编辑器继续校对，可用 Ctrl+Z 撤销")
        self.btn_fix = QPushButton("一键修复")
        self.btn_fix.setToolTip("自动修复空字幕、行首标点、超宽换行、时间重叠、过短/过长与阅读速度问题（可撤销）")
        for btn in (self.btn_add, self.btn_delete, self.btn_split, self.btn_merge, self.btn_undo, self.btn_redo, self.btn_find, self.btn_import, self.btn_fix):
            btn.setProperty("class", "editorTool")
            btn.setCursor(Qt.CursorShape.PointingHandCursor)
            toolbar.addWidget(btn)
        toolbar.addStretch(1)
        self.sync_txt_check = QCheckBox("同步更新 TXT 稿（如存在）")
        self.sync_txt_check.setChecked(self._sync_txt_default)
        self.sync_txt_check.setToolTip("勾选后，保存字幕时同步导出或更新同名 TXT 文稿。")
        toolbar.addWidget(self.sync_txt_check)
        root.addLayout(toolbar)

        batch_row = QHBoxLayout()
        batch_row.setSpacing(6)
        batch_label = QLabel("批量操作")
        batch_label.setObjectName("editorHint")
        batch_row.addWidget(batch_label)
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
        selection_hint = QLabel("Ctrl / Shift 多选")
        selection_hint.setObjectName("editorHint")
        batch_row.addWidget(selection_hint)
        root.addLayout(batch_row)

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

        splitter = QSplitter(Qt.Orientation.Horizontal)
        splitter.setChildrenCollapsible(False)
        splitter.addWidget(self._build_preview_panel(is_video=is_video, enable_media=enable_media))
        splitter.addWidget(self._build_edit_panel())
        splitter.setStretchFactor(0, 5)
        splitter.setStretchFactor(1, 4)
        splitter.setSizes([670, 540])
        root.addWidget(splitter, 1)

        self.timeline = SubtitleTimelineWidget()
        self.timeline.seekRequested.connect(self._seek_to)
        self.timeline.cueClicked.connect(self._on_timeline_cue_clicked)
        self.timeline.boundaryChanging.connect(self._on_boundary_changing)
        self.timeline.boundaryCommitted.connect(self._commit_boundary_drag)
        timeline_header = QHBoxLayout()
        timeline_header.setSpacing(6)
        timeline_title = QLabel("字幕时间轴与音频波形（拖动两端手柄微调边界）")
        timeline_title.setObjectName("editorSectionLabel")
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
        self.btn_video_edit = QPushButton("视频剪辑…")
        self.btn_video_edit.setProperty("class", "editorTool")
        self.btn_video_edit.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_video_edit.setToolTip("按入点/出点导出视频片段，或删除中间区间并拼接，可同步裁切字幕")
        self.btn_video_edit.clicked.connect(self._open_video_clip_dialog)
        footer.addWidget(self.btn_video_edit)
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

        assist_row = QHBoxLayout()
        assist_row.setSpacing(5)
        self.btn_prev_cue = QPushButton("◀ 上一条")
        self.btn_next_cue = QPushButton("下一条 ▶")
        self.btn_frame_back = QPushButton("◀ 帧")
        self.btn_frame_forward = QPushButton("帧 ▶")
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
        self.loop_check = QCheckBox("循环本条")
        self.loop_check.setToolTip("循环播放当前选中的字幕时间段")
        assist_row.addWidget(self.loop_check)
        self.auto_pause_check = QCheckBox("播完本条暂停")
        self.auto_pause_check.setToolTip("播放到当前选中字幕的结束时间时自动暂停")
        assist_row.addWidget(self.auto_pause_check)
        vol_label = QLabel("音量")
        vol_label.setObjectName("editorHint")
        assist_row.addWidget(vol_label)
        self.volume_slider = QSlider(Qt.Orientation.Horizontal)
        self.volume_slider.setObjectName("zoomSlider")
        self.volume_slider.setRange(0, 100)
        self.volume_slider.setValue(85)
        self.volume_slider.setFixedWidth(62)
        assist_row.addWidget(self.volume_slider)
        assist_row.addStretch(1)
        lay.addLayout(assist_row)
        self.btn_prev_cue.clicked.connect(lambda: self._goto_adjacent_cue(-1))
        self.btn_next_cue.clicked.connect(lambda: self._goto_adjacent_cue(1))
        self.btn_frame_back.clicked.connect(lambda: self._step_frame(-1))
        self.btn_frame_forward.clicked.connect(lambda: self._step_frame(1))
        self.speed_combo.currentTextChanged.connect(self._on_speed_changed)
        self.loop_check.toggled.connect(self._on_loop_toggled)
        self.auto_pause_check.toggled.connect(self._on_auto_pause_toggled)
        self.volume_slider.valueChanged.connect(self._on_volume_changed)

        hint = QLabel("点击字幕跳转预览 · 下方全宽时间轴显示音频波形，可拖动字幕边界 · Ctrl+Space 播放/暂停")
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
        self.quality_label = QLabel()
        self.quality_label.setObjectName("editorQualityLabel")
        lay.addWidget(self.quality_label)
        self.issue_label = QLabel()
        self.issue_label.setObjectName("editorIssueLabel")
        self.issue_label.setWordWrap(True)
        lay.addWidget(self.issue_label)
        hint = QLabel("提示：双击“开始 / 结束”修改时间码；Ctrl / Shift 可多选；拖动时间轴手柄微调边界。")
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
            ("Ctrl+E", self._open_export_dialog),
        ):
            shortcut = QShortcut(QKeySequence(sequence), self)
            shortcut.activated.connect(slot)
            self._shortcuts.append(shortcut)

    def _start_waveform_loader(self, *, enable_media: bool) -> None:
        if not enable_media or self.media_path is None or not self.media_path.is_file():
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
                self.timeline.set_waveform(cached)
                return
        except OSError:
            self._wave_signature = None
        self.timeline.set_waveform_loading(True)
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
        self.timeline.set_waveform(envelope)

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
                )
            except OSError:
                pass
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
        return sorted({idx.row() for idx in model.selectedRows() if 0 <= idx.row() < len(self.cues)})

    def _selected_index(self) -> int:
        rows = self._selected_rows()
        return rows[0] if len(rows) == 1 else -1

    def _set_status(self, message: str, *, tone: str = "muted") -> None:
        self.status_label.setText(message)
        self.status_label.setProperty("tone", tone)
        style = self.status_label.style()
        if style is not None:
            style.unpolish(self.status_label)
            style.polish(self.status_label)
        self.status_label.update()

    def _sync_actions(self) -> None:
        rows = self._selected_rows()
        row = rows[0] if len(rows) == 1 else -1
        self.btn_delete.setEnabled(bool(rows))
        self.btn_merge.setEnabled(0 <= row < len(self.cues) - 1)
        cue = self.cues[row] if row >= 0 else None
        can_split = cue is not None and cue.start_ms < self._position_ms < cue.end_ms and len("".join(cue.text.split())) >= 2
        self.btn_split.setEnabled(can_split)
        self.btn_undo.setEnabled(bool(self._undo_stack))
        self.btn_redo.setEnabled(bool(self._redo_stack))
        self.btn_save.setEnabled(self._dirty)
        self.btn_add.setEnabled(not (self._video_duration_ms > 0 and self._position_ms >= self._video_duration_ms))
        for btn in (self.btn_batch_left, self.btn_batch_right, self.btn_extend, self.btn_shrink, self.btn_batch_delete):
            btn.setEnabled(bool(rows))
        selected_text = f" · 已选 {len(rows)} 条" if len(rows) > 1 else ""
        self.count_label.setText(f"{len(self.cues)} 条字幕{selected_text}")
        self.list_label.setText(f"字幕列表 · {len(self.cues)} 条{selected_text}")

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

    def _refresh_table(self, selected: int | list[int] | None = None) -> None:
        previous_rows = self._selected_rows()
        self._updating_table = True
        self._table_model.refresh_all()
        self._updating_table = False
        self._refresh_quality()
        duration = self._timeline_duration()
        self._video_duration_ms = max(self._video_duration_ms, 0)
        self.time_slider.blockSignals(True)
        self.time_slider.setRange(0, max(1, duration))
        self.time_slider.setValue(min(self._position_ms, max(1, duration)))
        self.time_slider.blockSignals(False)
        self.timeline.set_cues(self.cues, duration)
        if selected is None:
            rows = previous_rows
        elif isinstance(selected, int):
            rows = [selected] if 0 <= selected < len(self.cues) else []
        else:
            rows = sorted({int(r) for r in selected if 0 <= int(r) < len(self.cues)})
        if rows:
            self._select_rows(rows, scroll=len(rows) == 1)
        else:
            self._syncing_selection = True
            self.table.selectionModel().clearSelection()
            self.table.selectionModel().clearCurrentIndex()
            self._syncing_selection = False
            self._load_text_editor(-1)
            self.timeline.set_selected([])
        self._active_index = -1
        self._update_active_index(scroll=False)
        self._sync_actions()

    def _refresh_quality(self) -> None:
        self._quality_issues = self._quality_cache.update(self.cues)
        errors = self._quality_cache.error_count
        warnings = self._quality_cache.warning_count
        self._table_model.refresh_quality()
        if errors:
            self.quality_label.setText(f"质量检查：{errors} 个错误 · {warnings} 个警告")
            tone = "danger"
        elif warnings:
            self.quality_label.setText(f"质量检查：{warnings} 个警告")
            tone = "warn"
        else:
            self.quality_label.setText("质量检查：全部通过 ✓")
            tone = "success"
        self.quality_label.setProperty("tone", tone)
        style = self.quality_label.style()
        if style is not None:
            style.unpolish(self.quality_label)
            style.polish(self.quality_label)
        self.quality_label.update()
        self._update_issue_label()

    def _update_issue_label(self) -> None:
        row = self._selected_index()
        issues = self._quality_issues[row] if 0 <= row < len(getattr(self, "_quality_issues", [])) else ()
        if not issues:
            self.issue_label.setText("当前条：格式正常" if row >= 0 else "")
            self.issue_label.setProperty("tone", "ok")
        else:
            lines = [("错误：" if i.severity == "error" else "建议：") + i.message for i in issues]
            self.issue_label.setText("\n".join(lines))
            self.issue_label.setProperty("tone", "danger" if any(i.severity == "error" for i in issues) else "warn")
        style = self.issue_label.style()
        if style is not None:
            style.unpolish(self.issue_label)
            style.polish(self.issue_label)
        self.issue_label.update()

    def _select_row(self, row: int, *, scroll: bool = True) -> None:
        if not (0 <= row < len(self.cues)):
            return
        self._syncing_selection = True
        model = self.table.selectionModel()
        model.clearSelection()
        model.setCurrentIndex(
            self.table.model().index(row, 1),
            QItemSelectionModel.SelectionFlag.ClearAndSelect | QItemSelectionModel.SelectionFlag.Rows,
        )
        if scroll:
            self.table.scrollTo(
                self.table.model().index(row, 0),
                QAbstractItemView.ScrollHint.PositionAtCenter,
            )
        self._syncing_selection = False
        self._load_text_editor(row)
        self.timeline.set_selected(row)
        self._update_issue_label()
        self._sync_actions()

    def _select_rows(self, rows: list[int], *, scroll: bool = False) -> None:
        rows = sorted({r for r in rows if 0 <= r < len(self.cues)})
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
            model.select(self.table.model().index(row, 0), flags)
        if scroll:
            self.table.scrollTo(
                self.table.model().index(rows[0], 0),
                QAbstractItemView.ScrollHint.EnsureVisible,
            )
        self._syncing_selection = False
        self._load_text_editor(-1)
        self.text_edit.setPlaceholderText(f"已选择 {len(rows)} 条字幕：可使用上方批量操作（整体移动、延长/缩短或删除）")
        self.timeline.set_selected(rows)
        self._update_issue_label()
        self._sync_actions()

    def _load_text_editor(self, row: int) -> None:
        self._loading_text = True
        if 0 <= row < len(self.cues):
            self.text_edit.setEnabled(True)
            self.text_edit.setPlaceholderText("在上方列表选择一条字幕，然后在这里编辑文本……")
            self.text_edit.setPlainText(self.cues[row].text)
        else:
            self.text_edit.setEnabled(False)
            if len(self._selected_rows()) <= 1:
                self.text_edit.setPlaceholderText("在上方列表选择一条字幕，然后在这里编辑文本……")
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
        idx = self.timeline._cue_at(self._position_ms)
        old = self._active_index
        self._active_index = idx
        self._table_model.refresh_background(old, idx)
        if scroll and idx >= 0:
            self.table.scrollTo(
                self.table.model().index(idx, 0),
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
            self.zoom_label.setText("缩放 1.0× · 全长")
        else:
            self.zoom_label.setText(
                f"缩放 {zoom:.1f}× · {format_timecode(start_ms)[3:]} – {format_timecode(end_ms)[3:]}"
            )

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
            f"正在拖动第 {index + 1} 条字幕边界：{format_timecode(start_ms)} → {format_timecode(end_ms)}",
            tone="warn",
        )

    def _commit_boundary_drag(self, index: int, start_ms: int, end_ms: int) -> None:
        if not (0 <= index < len(self.cues)):
            return
        old = self.cues[index]
        if start_ms == old.start_ms and end_ms == old.end_ms:
            self._sync_actions()
            return
        self._record_undo()
        self.cues[index] = Cue(start_ms, end_ms, old.text)
        self._update_dirty_state()
        self._refresh_table(selected=index)
        boundary = start_ms if start_ms != old.start_ms else end_ms
        self._seek_to(boundary)
        self._set_status(
            f"已调整第 {index + 1} 条字幕：{format_timecode(start_ms)} → {format_timecode(end_ms)}（Ctrl+Z 可撤销）",
            tone="warn",
        )

    # ---------------------------------------------------------- media player
    def _toggle_play(self) -> None:
        if self._player is None:
            self._set_status("当前为无媒体预览模式，仅支持编辑与时间轴定位", tone="muted")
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
            self.btn_play.setText("⏸ 暂停")
        else:
            self.btn_play.setText("▶ 播放")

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
        self._set_status(f"循环播放第 {row + 1} 条字幕", tone="muted")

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
        rows = self._selected_rows()
        row = rows[0] if len(rows) == 1 else -1
        self._load_text_editor(row)
        if len(rows) > 1:
            self.text_edit.setPlaceholderText(f"已选择 {len(rows)} 条字幕：可使用上方批量操作（整体移动、延长/缩短或删除）")
        self.timeline.set_selected(rows)
        self._update_issue_label()
        self._sync_actions()

    def _on_table_cell_clicked(self, row: int, _column: int) -> None:
        if self._syncing_selection or not (0 <= row < len(self.cues)):
            return
        rows = self._selected_rows()
        if len(rows) == 1:
            self._load_text_editor(row)
            self._update_issue_label()
        else:
            self._load_text_editor(-1)
            self.text_edit.setPlaceholderText(f"已选择 {len(rows)} 条字幕：可使用上方批量操作（整体移动、延长/缩短或删除）")
        self.timeline.set_selected(rows)
        self._sync_actions()
        self._seek_to(self.cues[row].start_ms)

    def _apply_time_edit(self, row: int, col: int, text: str) -> bool:
        if not (0 <= row < len(self.cues)) or col not in (1, 2):
            return False
        old = self.cues[row]
        try:
            parsed = parse_timecode(text)
            start, end = (parsed, old.end_ms) if col == 1 else (old.start_ms, parsed)
            if end <= start:
                raise SubtitleEditError("结束时间必须晚于开始时间")
            if row > 0 and start < self.cues[row - 1].end_ms:
                raise SubtitleEditError(f"开始时间不能早于上一条结束时间 {format_timecode(self.cues[row - 1].end_ms)}")
            if row + 1 < len(self.cues) and end > self.cues[row + 1].start_ms:
                raise SubtitleEditError(f"结束时间不能晚于下一条开始时间 {format_timecode(self.cues[row + 1].start_ms)}")
            new_cue = Cue(start, end, old.text)
        except SubtitleEditError as exc:
            self._set_status(f"时间修改无效：{exc}", tone="danger")
            return False
        if start == old.start_ms and end == old.end_ms:
            return True
        self._record_undo()
        self.cues[row] = new_cue
        self._update_dirty_state()
        self._table_model.refresh_row(row)
        self._refresh_quality()
        self._seek_to(new_cue.start_ms)
        self._set_status(f"已更新第 {row + 1} 条时间码", tone="warn" if self._dirty else "muted")
        return True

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
        self._table_model.refresh_row(row)
        self.timeline.set_cues(self.cues, self._timeline_duration())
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
            self._set_status("质量检查没有发现可自动修复的问题", tone="muted")
            return
        self._record_undo()
        self.cues = fixed
        self._update_dirty_state()
        valid = [r for r in rows if r < len(self.cues)]
        if not valid and self.cues:
            valid = [0]
        self._refresh_table(selected=valid)
        self._set_status("已自动修复：" + "；".join(actions) + "（Ctrl+Z 可撤销）", tone="warn")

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
        if len(self._selected_rows()) > 1:
            self._batch_delete()
            return
        row = self._selected_index()
        if row < 0:
            return
        self._record_undo()
        removed = self.cues.pop(row)
        self._update_dirty_state()
        next_row = min(row, len(self.cues) - 1)
        self._refresh_table(selected=next_row)
        self._set_status(f"已删除字幕：{_short_text(removed.text, 24)}", tone="warn")

    def _batch_shift(self, delta_ms: int) -> None:
        rows = self._selected_rows()
        if not rows:
            return
        duration = self._video_duration_ms if self._video_duration_ms > 0 else None
        updated = shift_cues(self.cues, rows, delta_ms, duration_ms=duration)
        if updated == self.cues:
            self._set_status("所选字幕已到达时间边界或紧邻未选中字幕，无法继续移动", tone="danger")
            return
        actual = updated[rows[0]].start_ms - self.cues[rows[0]].start_ms
        self._record_undo()
        self.cues = updated
        self._update_dirty_state()
        self._refresh_table(selected=rows)
        direction = "前移" if actual < 0 else "后移"
        self._set_status(f"已将 {len(rows)} 条字幕整体{direction} {abs(actual)} ms", tone="warn")
        self._seek_to(self.cues[rows[0]].start_ms)

    def _batch_resize(self, delta_ms: int) -> None:
        rows = self._selected_rows()
        if not rows:
            return
        duration = self._video_duration_ms if self._video_duration_ms > 0 else None
        updated = resize_cues(self.cues, rows, delta_ms, duration_ms=duration)
        if updated == self.cues:
            self._set_status("所选字幕无法继续延长或缩短（受下一条字幕或最短时长限制）", tone="danger")
            return
        actual = updated[rows[0]].end_ms - self.cues[rows[0]].end_ms
        self._record_undo()
        self.cues = updated
        self._update_dirty_state()
        self._refresh_table(selected=rows)
        action = "延长" if actual > 0 else "缩短"
        self._set_status(f"已将 {len(rows)} 条字幕{action} {abs(actual)} ms", tone="warn")

    def _batch_delete(self) -> None:
        rows = self._selected_rows()
        if not rows:
            return
        self._record_undo()
        for row in reversed(rows):
            self.cues.pop(row)
        self._update_dirty_state()
        next_row = min(rows[0], len(self.cues) - 1)
        self._refresh_table(selected=next_row)
        self._set_status(f"已删除所选 {len(rows)} 条字幕", tone="warn")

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
        rows = self._selected_rows()
        self._redo_stack.append(list(self.cues))
        self.cues = self._undo_stack.pop()
        self._last_text_edit = None
        valid = [r for r in rows if r < len(self.cues)]
        if not valid and self.cues:
            valid = [min(max(rows[0] if rows else 0, 0), len(self.cues) - 1)]
        self._update_dirty_state()
        self._refresh_table(selected=valid)
        self._set_status("已撤销", tone="warn" if self._dirty else "muted")

    def _redo(self) -> None:
        if not self._redo_stack:
            return
        rows = self._selected_rows()
        self._undo_stack.append(list(self.cues))
        self.cues = self._redo_stack.pop()
        self._last_text_edit = None
        valid = [r for r in rows if r < len(self.cues)]
        if not valid and self.cues:
            valid = [min(max(rows[0] if rows else 0, 0), len(self.cues) - 1)]
        self._update_dirty_state()
        self._refresh_table(selected=valid)
        self._set_status("已重做", tone="warn" if self._dirty else "muted")

    # ------------------------------------------------------- find / replace
    def _import_subtitle_file(self) -> None:
        start_dir = str(self.srt_path.parent)
        path, _ = QFileDialog.getOpenFileName(
            self, "导入已有字幕", start_dir, "SRT 字幕 (*.srt);;所有文件 (*)"
        )
        if path:
            self._import_subtitle_path(path)

    def _import_subtitle_path(self, path: str | os.PathLike) -> bool:
        source = Path(path)
        try:
            imported = parse_srt(source.read_text(encoding="utf-8-sig"))
            if not imported:
                raise SubtitleEditError("字幕文件中没有可导入的字幕条目")
        except (OSError, UnicodeError, SubtitleEditError) as exc:
            show_warning(self, "无法导入字幕", f"读取字幕文件失败：\n{exc}")
            return False
        if self.cues or self._dirty:
            if not ask_confirm(
                self, "导入字幕",
                f"导入「{source.name}」将替换当前编辑器中的 {len(self.cues)} 条字幕。\n"
                "导入后可用 Ctrl+Z 撤销，是否继续？",
                confirm_text="导入替换", cancel_text="取消",
            ):
                return False
        self._record_undo()
        self.cues = imported
        self._update_dirty_state()
        self._refresh_table(selected=0)
        self._seek_to(self.cues[0].start_ms)
        self._set_status(f"已导入 {len(self.cues)} 条字幕，检查后按 Ctrl+S 保存", tone="warn")
        return True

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
        rows = self._selected_rows()
        self._record_undo()
        self.cues = [Cue(c.start_ms, c.end_ms, c.text.replace(needle, str(replacement))) for c in self.cues]
        self._update_dirty_state()
        self._refresh_table(selected=rows)
        self._set_status(f"已替换 {total} 处文本", tone="warn")
        return total

    # ---------------------------------------------------------- save / close
    def _open_video_clip_dialog(self) -> None:
        if self.media_path is None or not self.media_path.is_file():
            self._set_status("找不到源视频，无法剪辑", tone="danger")
            return
        duration = self._timeline_duration()
        if duration <= 0:
            self._set_status("无法确定视频时长，不能剪辑", tone="danger")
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
                self, "覆盖已有文件", f"输出文件已存在：\n{options.output_path}\n\n是否覆盖？",
                confirm_text="覆盖导出", cancel_text="取消",
            ):
                return
        QApplication.setOverrideCursor(Qt.CursorShape.WaitCursor)
        self._set_status("正在剪辑视频，请稍候…", tone="warn")
        QApplication.processEvents()
        try:
            result = edit_video(
                self.media_path, options.output_path,
                options.start_ms, options.end_ms,
                delete=options.delete, mode=options.mode,
                cues=self.cues, tools=self._media_tools,
            )
        except Exception as exc:
            self._set_status(f"视频剪辑失败：{exc}", tone="danger")
            return
        finally:
            QApplication.restoreOverrideCursor()
        srt_note = ""
        if options.save_subtitles:
            srt_out = options.output_path.with_suffix(".srt")
            try:
                save_srt_file(srt_out, result.cues)
                srt_note = f"，字幕 {len(result.cues)} 条已同步"
            except Exception as exc:
                self._set_status(f"视频已导出，但字幕保存失败：{exc}", tone="danger")
                return
        action = "删除区间并拼接" if options.delete else "片段导出"
        self._set_status(
            f"视频剪辑完成（{action}）：{result.output_path}{srt_note}", tone="success"
        )

    def _open_export_dialog(self) -> None:
        if not self.cues:
            self._set_status("还没有字幕可导出", tone="danger")
            return
        dialog = ExportDialog(self, self.srt_path)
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
            self._set_status("还没有字幕可导出", tone="danger")
            return False
        if confirm_overwrite and target.exists():
            if not ask_confirm(
                self, "覆盖已有文件",
                f"目标文件已存在：\n{target}\n\n是否覆盖？",
                confirm_text="覆盖导出", cancel_text="取消",
            ):
                return False
        try:
            export_subtitle_file(
                target, self.cues, fmt,
                title=self.srt_path.stem, style_id=style_id,
            )
        except (SubtitleEditError, OSError, ValueError) as exc:
            self._set_status(f"导出失败：{exc}", tone="danger")
            return False
        style_label = ""
        if fmt in {"ass", "ssa"}:
            style = STYLE_BY_ID.get(style_id)
            style_label = f"（{style.label}）" if style is not None else ""
        self._set_status(f"已导出 {fmt.upper()}{style_label}：{target}", tone="success")
        return True

    def _save(self) -> bool:
        if self._is_new_file and not self.cues:
            self._set_status("至少添加或导入一条字幕后才能保存", tone="danger")
            return False
        txt = self.txt_path if self.sync_txt_check.isChecked() else None
        try:
            count = save_srt_file(
                self.srt_path, self.cues, txt_path=txt, create_txt=self._create_txt
            )
        except (SubtitleEditError, OSError) as exc:
            self._set_status(f"保存失败：{exc}", tone="danger")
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
        self._set_status(f"已保存 · {count} 条字幕" + ("（TXT 稿已同步）" if txt is not None and txt.is_file() else ""), tone="success")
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
            self, "未保存的修改", "字幕有尚未保存的修改，确定放弃并关闭吗？",
            confirm_text="放弃修改", cancel_text="继续编辑",
        )

    def reject(self) -> None:
        if self._confirm_discard():
            self._cleanup_after_close()
            super().reject()

    def closeEvent(self, event) -> None:  # noqa: N802
        if self._confirm_discard():
            self._cleanup_after_close()
            event.accept()
        else:
            event.ignore()
