"""简单视频剪辑对话框：设置入点、出点、保留/删除模式与输出文件。"""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

from PySide6.QtWidgets import (
    QCheckBox, QComboBox, QDialog, QFileDialog, QFormLayout, QHBoxLayout, QLabel,
    QLineEdit, QPushButton, QVBoxLayout, QWidget,
)

from ..core.subtitle_edit import SubtitleEditError, format_timecode, parse_timecode
from ..common.i18n import tr


@dataclass(frozen=True)
class VideoClipOptions:
    start_ms: int
    end_ms: int
    delete: bool
    mode: str
    output_path: Path
    save_subtitles: bool


class VideoClipDialog(QDialog):
    def __init__(self, parent: QWidget | None, *, source_path: Path, duration_ms: int, position_ms: int, srt_path: Path):
        super().__init__(parent)
        self.setWindowTitle(tr("简单视频剪辑", "Quick video trim"))
        self.setModal(True)
        self.setMinimumWidth(540)
        self._source = Path(source_path)
        self._duration = max(0, int(duration_ms))
        self._position = max(0, min(int(position_ms), self._duration))
        self._srt_path = Path(srt_path)
        self._options: VideoClipOptions | None = None
        root = QVBoxLayout(self)
        root.setContentsMargins(22, 18, 22, 18)
        root.setSpacing(10)
        title = QLabel(tr("简单视频剪辑", "Quick video trim"))
        title.setObjectName("dialogBody")
        root.addWidget(title)
        source = QLabel(tr(
            "源视频：{name} · 时长 {duration}", "Source video: {name} · Duration {duration}",
            name=self._source.name, duration=format_timecode(self._duration),
        ))
        source.setObjectName("dialogMuted")
        source.setWordWrap(True)
        root.addWidget(source)
        form = QFormLayout()
        form.setSpacing(8)
        self.action_combo = QComboBox()
        self.action_combo.setObjectName("exportCombo")
        self.action_combo.addItem(tr("导出 [入点, 出点) 片段", "Export [in, out) clip"), False)
        self.action_combo.addItem(tr("删除 [入点, 出点) 区间并拼接剩余部分", "Delete [in, out) and join remaining parts"), True)
        form.addRow(tr("剪辑方式", "Action"), self.action_combo)
        start_in = min(max(0, self._position), max(0, self._duration - 100))
        end_out = min(self._duration, max(start_in + 5000, 5000)) if self._duration >= 5000 else self._duration
        if end_out <= start_in:
            start_in = 0
        self.in_edit = QLineEdit(format_timecode(start_in))
        self.out_edit = QLineEdit(format_timecode(end_out))
        self.in_edit.setPlaceholderText("HH:MM:SS,mmm")
        self.out_edit.setPlaceholderText("HH:MM:SS,mmm")
        in_row = QHBoxLayout()
        in_row.addWidget(self.in_edit, 1)
        self.btn_in_here = QPushButton(tr("入点=播放头", "In = playhead"))
        self.btn_in_here.setProperty("class", "editorTool")
        self.btn_in_here.clicked.connect(lambda: self.in_edit.setText(format_timecode(self._position)))
        in_row.addWidget(self.btn_in_here)
        form.addRow(tr("入点", "In point"), in_row)
        out_row = QHBoxLayout()
        out_row.addWidget(self.out_edit, 1)
        self.btn_out_here = QPushButton(tr("出点=播放头", "Out = playhead"))
        self.btn_out_here.setProperty("class", "editorTool")
        self.btn_out_here.clicked.connect(lambda: self.out_edit.setText(format_timecode(self._position)))
        out_row.addWidget(self.btn_out_here)
        form.addRow(tr("出点", "Out point"), out_row)
        self.mode_combo = QComboBox()
        self.mode_combo.setObjectName("exportCombo")
        self.mode_combo.addItem(tr("精确重编码（剪辑准确，耗时较长）", "Accurate re-encode (frame-accurate, slower)"), "precise")
        self.mode_combo.addItem(tr("快速流复制（速度快，边界按关键帧）", "Fast stream copy (quick, cuts at keyframes)"), "fast")
        form.addRow(tr("编码模式", "Encoding mode"), self.mode_combo)
        out_file_row = QHBoxLayout()
        self.output_edit = QLineEdit(str(self._default_output(False)))
        self.browse_button = QPushButton(tr("浏览…", "Browse…"))
        self.browse_button.setProperty("class", "editorTool")
        self.browse_button.clicked.connect(self._browse)
        out_file_row.addWidget(self.output_edit, 1)
        out_file_row.addWidget(self.browse_button)
        form.addRow(tr("输出文件", "Output file"), out_file_row)
        root.addLayout(form)
        self.save_subs_check = QCheckBox(tr("同时导出剪辑并重新对齐时间后的字幕 SRT", "Also export an SRT with cue timings remapped to the clip"))
        self.save_subs_check.setChecked(True)
        root.addWidget(self.save_subs_check)
        hint = QLabel(tr(
            "提示：先关闭此窗口，把播放头移到目标位置再重新打开，可使用“入点/出点=播放头”。快速流复制仅用于保留片段，删除区间拼接会自动使用精确重编码。",
            "Tip: close this window, move the playhead to the target position and reopen it to use “In/Out = playhead”. Fast stream copy is available only when keeping a clip; deleting a range always uses accurate re-encoding.",
        ))
        hint.setObjectName("dialogMuted")
        hint.setWordWrap(True)
        root.addWidget(hint)
        buttons = QHBoxLayout()
        buttons.addStretch(1)
        cancel = QPushButton(tr("取消", "Cancel"))
        cancel.setProperty("class", "ghost")
        cancel.clicked.connect(self.reject)
        self.ok_button = QPushButton(tr("开始导出", "Start export"))
        self.ok_button.setProperty("class", "primarySmall")
        self.ok_button.clicked.connect(self._confirm)
        buttons.addWidget(cancel)
        buttons.addWidget(self.ok_button)
        root.addLayout(buttons)
        self.action_combo.currentIndexChanged.connect(self._on_action_changed)
        self._on_action_changed()

    def _default_output(self, delete: bool) -> Path:
        suffix = "_edited.mp4" if delete else "_clip.mp4"
        return self._srt_path.with_name(self._srt_path.stem + suffix)

    def _on_action_changed(self, *_args) -> None:
        delete = bool(self.action_combo.currentData())
        self.mode_combo.setEnabled(not delete)
        if delete:
            self.mode_combo.setCurrentIndex(self.mode_combo.findData("precise"))
        self.output_edit.setText(str(self._default_output(delete)))

    def _browse(self) -> None:
        path, _ = QFileDialog.getSaveFileName(
            self, tr("视频输出文件", "Video output file"), self.output_edit.text().strip(),
            tr("MP4 视频 (*.mp4);;所有文件 (*)", "MP4 video (*.mp4);;All files (*)"),
        )
        if path:
            if Path(path).suffix == "":
                path += ".mp4"
            self.output_edit.setText(path)

    def _confirm(self) -> None:
        try:
            start_ms = parse_timecode(self.in_edit.text())
            end_ms = parse_timecode(self.out_edit.text())
        except SubtitleEditError as exc:
            self.setWindowTitle(tr("时间格式错误：{error}", "Invalid time format: {error}", error=exc))
            return
        if end_ms <= start_ms:
            self.setWindowTitle(tr("出点必须晚于入点", "Out point must be after in point"))
            return
        if self._duration > 0 and end_ms > self._duration:
            end_ms = self._duration
        raw_out = self.output_edit.text().strip()
        if not raw_out:
            self.setWindowTitle(tr("请选择输出文件", "Choose an output file"))
            return
        output = Path(raw_out).expanduser()
        if not output.suffix:
            output = output.with_suffix(".mp4")
        delete = bool(self.action_combo.currentData())
        mode = "precise" if delete else str(self.mode_combo.currentData())
        self._options = VideoClipOptions(
            start_ms=start_ms, end_ms=end_ms, delete=delete, mode=mode,
            output_path=output, save_subtitles=self.save_subs_check.isChecked(),
        )
        self.accept()

    def options(self) -> VideoClipOptions | None:
        return self._options
