"""自绘与复合控件：Logo、拖放插画、拖放区、开关、步进器、文件卡、Toast。"""

from __future__ import annotations

from pathlib import Path
from typing import Any, Callable

from PySide6.QtCore import (
    Property,
    QEasingCurve,
    QPointF,
    QPropertyAnimation,
    QRectF,
    QSize,
    Qt,
    QTimer,
    Signal,
)
from PySide6.QtGui import (
    QBrush,
    QColor,
    QFont,
    QFontMetrics,
    QLinearGradient,
    QPainter,
    QPainterPath,
    QPen,
    QRadialGradient,
)
from PySide6.QtWidgets import (
    QAbstractButton,
    QButtonGroup,
    QFrame,
    QHBoxLayout,
    QLabel,
    QProgressBar,
    QPushButton,
    QSizePolicy,
    QVBoxLayout,
    QWidget,
)

from ..common import constants
from ..common.i18n import localize_core_error, tr
from .theme import (
    ACCENT,
    ACCENT_2,
    ACCENT_DARK,
    DANGER,
    MUTED,
    SUCCESS,
    TEXT,
    WARN,
    qcolor,
)


def repolish(widget: QWidget) -> None:
    style = widget.style()
    if style is not None:
        style.unpolish(widget)
        style.polish(widget)
    widget.update()


def set_style_property(widget: QWidget, name: str, value) -> bool:
    """属性真正变化时才 setProperty + repolish；高频进度刷新时避免反复重算样式表。"""
    if widget.property(name) == value:
        return False
    widget.setProperty(name, value)
    repolish(widget)
    return True


def format_duration_ms(ms: int | None) -> str:
    if ms is None or ms <= 0:
        return "—"
    total = int(round(ms / 1000.0))
    h, rem = divmod(total, 3600)
    m, s = divmod(rem, 60)
    return f"{h}:{m:02d}:{s:02d}" if h else f"{m:02d}:{s:02d}"


def format_size(size: int | None) -> str:
    if not size or size <= 0:
        return "—"
    if size < 1024 * 1024:
        return f"{size / 1024:.0f} KB"
    if size < 1024 * 1024 * 1024:
        return f"{size / (1024 * 1024):.1f} MB"
    return f"{size / (1024 * 1024 * 1024):.2f} GB"


class LogoMark(QWidget):
    """镂空声波条的自绘圆角方块。"""

    def __init__(self, size: int = 38, parent: QWidget | None = None):
        super().__init__(parent)
        self._size = size
        self.setFixedSize(size, size)
        self.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents, True)

    def paintEvent(self, event) -> None:  # noqa: N802
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        s = float(self._size)
        rect = QRectF(0.8, 0.8, s - 1.6, s - 1.6)
        grad = QLinearGradient(0, 0, s, s)
        grad.setColorAt(0.0, QColor("#D4FF91"))
        grad.setColorAt(0.56, QColor(ACCENT))
        grad.setColorAt(1.0, QColor(ACCENT_2))
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(QBrush(grad))
        p.drawRoundedRect(rect, s * 0.29, s * 0.29)

        bar_color = QColor(ACCENT_DARK)
        heights = [0.27, 0.50, 0.33, 0.59, 0.24]
        bar_w = s * 0.075
        gap = s * 0.063
        total_w = len(heights) * bar_w + (len(heights) - 1) * gap
        x = (s - total_w) / 2.0
        mid = s * 0.505
        p.setBrush(QBrush(bar_color))
        for i, ratio in enumerate(heights):
            h = s * ratio
            p.drawRoundedRect(QRectF(x + i * (bar_w + gap), mid - h / 2, bar_w, h), bar_w * 0.48, bar_w * 0.48)
        p.end()


class DropIllustration(QWidget):
    """视频卡片 + 播放按钮 + 声波条 + 字幕条 + 小闪光。"""

    def __init__(self, parent: QWidget | None = None):
        super().__init__(parent)
        self.setFixedSize(142, 104)
        self.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents, True)
        self._active = False

    def set_active(self, active: bool) -> None:
        if self._active != active:
            self._active = active
            self.update()

    def paintEvent(self, event) -> None:  # noqa: N802
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        boost = 1.0 if self._active else 0.0

        # 背后的一团薄荷微光
        glow = QRadialGradient(QPointF(71, 52), 68)
        glow.setColorAt(0.0, qcolor(ACCENT_2, int(52 + boost * 32)))
        glow.setColorAt(0.55, qcolor(ACCENT_2, int(15 + boost * 10)))
        glow.setColorAt(1.0, qcolor(ACCENT_2, 0))
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(QBrush(glow))
        p.drawEllipse(QRectF(3, 0, 136, 104))

        # 小闪光
        def plus(cx: float, cy: float, r: float, alpha: int) -> None:
            p.setPen(QPen(qcolor(ACCENT, alpha), 1.3))
            p.drawLine(QPointF(cx - r, cy), QPointF(cx + r, cy))
            p.drawLine(QPointF(cx, cy - r), QPointF(cx, cy + r))

        plus(122, 16, 3.3, 185)
        plus(14, 30, 2.2, 95)
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(qcolor(ACCENT_2, 150))
        p.drawEllipse(QPointF(17, 80), 1.9, 1.9)
        p.setBrush(qcolor(ACCENT, 115))
        p.drawEllipse(QPointF(128, 82), 1.5, 1.5)

        # 叠在后面的斜卡片
        p.save()
        p.translate(70, 52)
        p.rotate(-7.0)
        p.setBrush(QColor("#13261F"))
        p.setPen(QPen(QColor("#2B493C"), 1.1))
        p.drawRoundedRect(QRectF(-43, -27, 88, 54), 11, 11)
        p.restore()

        # 前面的视频卡片
        p.save()
        p.translate(66, 50)
        p.rotate(-1.2)
        frame = QRectF(-48, -31, 100, 62)
        frame_grad = QLinearGradient(frame.topLeft(), frame.bottomRight())
        frame_grad.setColorAt(0.0, QColor("#254538"))
        frame_grad.setColorAt(0.55, QColor("#1B342A"))
        frame_grad.setColorAt(1.0, QColor("#13261F"))
        p.setBrush(QBrush(frame_grad))
        p.setPen(QPen(QColor("#43695A"), 1.15))
        p.drawRoundedRect(frame, 14, 14)
        p.setPen(QPen(qcolor("#9CC4AC", 38), 0.9))
        p.drawLine(QPointF(-34, -24), QPointF(26, -24))

        # 播放按钮
        play_center = QPointF(-27, -5)
        play_grad = QLinearGradient(play_center + QPointF(-12, -12), play_center + QPointF(12, 12))
        play_grad.setColorAt(0.0, QColor("#D7FF9B"))
        play_grad.setColorAt(1.0, QColor(ACCENT_2))
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(QBrush(play_grad))
        p.drawEllipse(play_center, 14.0, 14.0)
        triangle = QPainterPath()
        triangle.moveTo(-30.2, -11.0)
        triangle.lineTo(-30.2, 1.0)
        triangle.lineTo(-20.0, -5.0)
        triangle.closeSubpath()
        p.setBrush(QColor(ACCENT_DARK))
        p.drawPath(triangle)

        # 声波条
        heights = [7, 14, 21, 11, 17, 9, 13]
        colors = [
            qcolor(ACCENT, int(210 + boost * 25)),
            qcolor(ACCENT_2, int(185 + boost * 30)),
            qcolor("#E3F6EA", int(120 + boost * 50)),
            qcolor(ACCENT, int(185 + boost * 30)),
            qcolor(ACCENT_2, int(150 + boost * 35)),
            qcolor("#E3F6EA", int(98 + boost * 40)),
            qcolor(ACCENT, int(155 + boost * 30)),
        ]
        x = -5.0
        mid = -5.0
        for i, (h, col) in enumerate(zip(heights, colors)):
            p.setBrush(col)
            p.drawRoundedRect(QRectF(x + i * 5.25, mid - h / 2, 3.0, h), 1.5, 1.5)

        # 字幕条，压在卡片下边缘上
        strip = QRectF(-31, 9.5, 80, 19)
        p.setPen(QPen(QColor("#48675A"), 1.0))
        p.setBrush(QColor("#0A1512"))
        p.drawRoundedRect(strip, 9.5, 9.5)
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(QColor(ACCENT))
        p.drawEllipse(QPointF(-21.5, 19.0), 2.7, 2.7)
        p.setBrush(qcolor("#E2F0E8", 190))
        p.drawRoundedRect(QRectF(-14.5, 15.4, 30, 2.2), 1.1, 1.1)
        p.drawRoundedRect(QRectF(-14.5, 19.8, 18, 2.0), 1.0, 1.0)
        p.restore()
        p.end()


class ElidedLabel(QLabel):
    """自动在中间省略的长文件名，悬浮显示全名。"""

    def __init__(self, text: str = "", parent: QWidget | None = None):
        super().__init__(parent)
        self.setProperty("_fv_no_i18n", True)
        self._full_text = ""
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Preferred)
        self.setMinimumWidth(50)
        self.setFullText(text)

    def setFullText(self, text: str) -> None:  # noqa: N802
        self._full_text = str(text)
        self.setToolTip(self._full_text)
        self._apply_elide()

    def fullText(self) -> str:  # noqa: N802
        return self._full_text

    def _apply_elide(self) -> None:
        width = max(20, self.width() - 2)
        metrics = QFontMetrics(self.font())
        super().setText(metrics.elidedText(self._full_text, Qt.TextElideMode.ElideMiddle, width))

    def resizeEvent(self, event) -> None:  # noqa: N802
        super().resizeEvent(event)
        self._apply_elide()

    def changeEvent(self, event) -> None:  # noqa: N802
        super().changeEvent(event)
        self._apply_elide()


class ToggleSwitch(QAbstractButton):
    """44×26 的柔和开关，滑块位置带短动画。"""

    def __init__(self, checked: bool = False, parent: QWidget | None = None):
        super().__init__(parent)
        self.setCheckable(True)
        self.setFixedSize(44, 26)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self._knob = 1.0 if checked else 0.0
        super().setChecked(checked)
        self._anim = QPropertyAnimation(self, b"knob", self)
        self._anim.setDuration(150)
        self._anim.setEasingCurve(QEasingCurve.Type.OutCubic)
        self.toggled.connect(self._animate)

    def _get_knob(self) -> float:
        return self._knob

    def _set_knob(self, value: float) -> None:
        self._knob = max(0.0, min(1.0, float(value)))
        self.update()

    knob = Property(float, _get_knob, _set_knob)

    def _animate(self, checked: bool) -> None:
        self._anim.stop()
        self._anim.setStartValue(self._knob)
        self._anim.setEndValue(1.0 if checked else 0.0)
        self._anim.start()

    def paintEvent(self, event) -> None:  # noqa: N802
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        p.setPen(Qt.PenStyle.NoPen)
        t = self._knob
        # 轨道：暗青灰 -> 青柠
        r = int(42 + (189 - 42) * t)
        g = int(64 + (244 - 64) * t)
        b = int(56 + (117 - 56) * t)
        if not self.isEnabled():
            r, g, b = 34, 48, 43
        p.setBrush(QColor(r, g, b))
        p.drawRoundedRect(QRectF(1, 2, 42, 22), 11, 11)
        kx = 4.0 + t * 22.0
        p.setBrush(QColor("#F3FBF6") if self.isEnabled() else QColor("#7F9389"))
        p.drawEllipse(QRectF(kx, 4, 18, 18))
        if self.hasFocus():
            p.setPen(QPen(QColor(ACCENT), 1.0))
            p.setBrush(Qt.BrushStyle.NoBrush)
            p.drawRoundedRect(QRectF(1.5, 0.5, 43, 25), 12, 12)
        p.end()


class Stepper(QWidget):
    """−  16  +  的克制步进器。"""

    valueChanged = Signal(int)

    def __init__(self, value: int = 16, min_value: int = 10, max_value: int = 24, parent: QWidget | None = None):
        super().__init__(parent)
        self._min, self._max = int(min_value), int(max_value)
        self._value = max(self._min, min(self._max, int(value)))
        layout = QHBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(7)
        self.minus = QPushButton("−")
        self.minus.setObjectName("stepBtn")
        self.minus.setCursor(Qt.CursorShape.PointingHandCursor)
        self.minus.setToolTip(tr("减少每行字数", "Decrease character limit"))
        self.value_label = QLabel(str(self._value))
        self.value_label.setObjectName("stepValue")
        self.value_label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.value_label.setFixedWidth(24)
        self.plus = QPushButton("+")
        self.plus.setObjectName("stepBtn")
        self.plus.setCursor(Qt.CursorShape.PointingHandCursor)
        self.plus.setToolTip(tr("增加每行字数", "Increase character limit"))
        layout.addWidget(self.minus)
        layout.addWidget(self.value_label)
        layout.addWidget(self.plus)
        layout.addStretch(1)
        self.minus.clicked.connect(lambda: self.setValue(self._value - 1))
        self.plus.clicked.connect(lambda: self.setValue(self._value + 1))
        self._sync()

    def value(self) -> int:
        return self._value

    def setValue(self, value: int) -> None:  # noqa: N802
        value = max(self._min, min(self._max, int(value)))
        if value == self._value:
            return
        self._value = value
        self.value_label.setText(str(value))
        self._sync()
        self.valueChanged.emit(value)

    def _sync(self) -> None:
        self.minus.setEnabled(self._value > self._min)
        self.plus.setEnabled(self._value < self._max)


class SegmentedControl(QFrame):
    changed = Signal(str)

    def __init__(self, options: list[tuple[str, str]], current: str | None = None, parent: QWidget | None = None):
        super().__init__(parent)
        self.setObjectName("segmented")
        self._buttons: dict[str, QPushButton] = {}
        self._current = ""
        layout = QHBoxLayout(self)
        layout.setContentsMargins(3, 3, 3, 3)
        layout.setSpacing(3)
        group = self._group = QButtonGroup(self)
        group.setExclusive(True)
        for key, text in options:
            btn = QPushButton(text)
            btn.setObjectName("segmentBtn")
            btn.setCheckable(True)
            btn.setCursor(Qt.CursorShape.PointingHandCursor)
            btn.clicked.connect(lambda checked=False, k=key: self._user_picked(k))
            group.addButton(btn)
            layout.addWidget(btn, 1)
            self._buttons[key] = btn
        self.set_current(current or options[0][0])

    def current(self) -> str:
        return self._current

    def _user_picked(self, key: str) -> None:
        if key != self._current:
            self._current = key
            self.changed.emit(key)

    def set_current(self, key: str, *, emit: bool = False) -> None:
        if key not in self._buttons:
            raise KeyError(key)
        changed = key != self._current
        self._current = key
        self._buttons[key].setChecked(True)
        if emit and changed:
            self.changed.emit(key)


class DropZone(QFrame):
    filesDropped = Signal(list)
    browseRequested = Signal()

    def __init__(self, parent: QWidget | None = None):
        super().__init__(parent)
        self.setObjectName("dropZone")
        self.setAcceptDrops(True)
        self.setMinimumHeight(236)
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setProperty("dragActive", "false")
        self._drag_active = False

        layout = QHBoxLayout(self)
        layout.setContentsMargins(26, 18, 24, 18)
        layout.setSpacing(22)
        self.illustration = DropIllustration()
        layout.addWidget(self.illustration, 0, Qt.AlignmentFlag.AlignVCenter)

        col = QVBoxLayout()
        col.setSpacing(5)
        col.addStretch(1)
        self.eyebrow = QLabel(tr("DEEPSEEK ASR  ·  视频字幕工坊", "DEEPSEEK ASR  ·  VIDEO SUBTITLE STUDIO"))
        self.eyebrow.setObjectName("dropEyebrow")
        col.addWidget(self.eyebrow)
        title = QLabel(tr("把视频拖到这里，开始写字幕", "Drop a video here to start subtitling"))
        title.setObjectName("dropTitle")
        col.addWidget(title)
        sub = QLabel(tr(
            "或点击选择文件 · 支持批量添加 · 视频与常见音频都可以",
            "Or click to choose files · Batch import supported · Videos and common audio formats",
        ))
        sub.setObjectName("dropSub")
        col.addWidget(sub)
        col.addSpacing(8)
        row = QHBoxLayout()
        row.setSpacing(10)
        self.browse_button = QPushButton(tr("＋  选择视频", "+  Choose video"))
        self.browse_button.setProperty("class", "primarySmall")
        self.browse_button.setCursor(Qt.CursorShape.PointingHandCursor)
        self.browse_button.setToolTip(tr("选择一个或多个视频 / 音频", "Choose one or more videos / audio files"))
        self.browse_button.clicked.connect(self.browseRequested.emit)
        row.addWidget(self.browse_button)
        chip = QLabel("MP4  MOV  MKV  WEBM  MP3  WAV")
        chip.setObjectName("formatChip")
        row.addWidget(chip, 0, Qt.AlignmentFlag.AlignVCenter)
        row.addStretch(1)
        col.addLayout(row)
        hint = QLabel(tr(
            "视频留在本机，只有切出的音频片段会发送给 DeepSeek 识别。",
            "Videos stay on this computer; only extracted audio chunks are sent to DeepSeek.",
        ))
        hint.setObjectName("dropHint")
        col.addWidget(hint)
        col.addStretch(1)
        layout.addLayout(col, 1)

    def _set_drag_active(self, active: bool) -> None:
        if active == self._drag_active:
            return
        self._drag_active = active
        self.setProperty("dragActive", "true" if active else "false")
        self.illustration.set_active(active)
        repolish(self)

    @staticmethod
    def _supported_paths(mime) -> list[str]:
        if not mime.hasUrls():
            return []
        paths: list[str] = []
        for url in mime.urls():
            if not url.isLocalFile():
                continue
            p = Path(url.toLocalFile())
            if p.is_file() and p.suffix.lower() in constants.SUPPORTED_EXTENSIONS:
                paths.append(str(p))
        return paths

    def dragEnterEvent(self, event) -> None:  # noqa: N802
        if self.isEnabled() and self._supported_paths(event.mimeData()):
            event.acceptProposedAction()
            self._set_drag_active(True)
        else:
            event.ignore()

    def dragLeaveEvent(self, event) -> None:  # noqa: N802
        self._set_drag_active(False)
        super().dragLeaveEvent(event)

    def dropEvent(self, event) -> None:  # noqa: N802
        self._set_drag_active(False)
        if not self.isEnabled():
            return
        paths = self._supported_paths(event.mimeData())
        if paths:
            event.acceptProposedAction()
            self.filesDropped.emit(paths)
        else:
            event.ignore()

    def mouseReleaseEvent(self, event) -> None:  # noqa: N802
        if event.button() == Qt.MouseButton.LeftButton and self.isEnabled():
            # 点击空白 / 文字区域也能选择文件；按钮会自己消费掉点击。
            if self.rect().contains(event.position().toPoint()):
                self.browseRequested.emit()
        super().mouseReleaseEvent(event)


class FileCard(QFrame):
    """队列里的一个文件，含所有状态与操作。"""

    actionRequested = Signal(str, str)

    def __init__(self, task: Any, parent: QWidget | None = None):
        super().__init__(parent)
        self._task = task
        self.task_id = getattr(task, "task_id", "")
        self.setObjectName("fileCard")
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        self.setMinimumHeight(80)

        outer = QHBoxLayout(self)
        outer.setContentsMargins(14, 12, 14, 12)
        outer.setSpacing(12)
        self.badge = QLabel("MP4")
        self.badge.setObjectName("mediaBadge")
        self.badge.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.badge.setFixedSize(44, 44)
        outer.addWidget(self.badge, 0, Qt.AlignmentFlag.AlignTop)

        content = QVBoxLayout()
        content.setContentsMargins(0, 0, 0, 0)
        content.setSpacing(3)
        self.name_label = ElidedLabel(task.name)
        self.name_label.setObjectName("fileName")
        content.addWidget(self.name_label)
        self.meta_label = QLabel()
        self.meta_label.setObjectName("metaLabel")
        content.addWidget(self.meta_label)
        self.detail_label = QLabel()
        self.detail_label.setObjectName("detailLabel")
        self.detail_label.setWordWrap(True)
        self.detail_label.setTextInteractionFlags(Qt.TextInteractionFlag.NoTextInteraction)
        content.addWidget(self.detail_label)
        self.progress = QProgressBar()
        self.progress.setObjectName("taskProgress")
        self.progress.setTextVisible(False)
        self.progress.setRange(0, 1000)
        self.progress.setFixedHeight(4)
        self.progress.setMaximumWidth(560)
        content.addSpacing(2)
        content.addWidget(self.progress)
        outer.addLayout(content, 1)

        right = QVBoxLayout()
        right.setContentsMargins(0, 0, 0, 0)
        right.setSpacing(5)
        self.status_label = QLabel()
        self.status_label.setObjectName("statusLabel")
        self.status_label.setAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
        right.addWidget(self.status_label, 0, Qt.AlignmentFlag.AlignRight)
        actions = QHBoxLayout()
        actions.setContentsMargins(0, 0, 0, 0)
        actions.setSpacing(4)
        actions.addStretch(1)
        self.btn_secondary = QPushButton(tr("打开目录", "Open folder"))
        self.btn_primary = QPushButton(tr("打开字幕", "Open subtitle"))
        self.btn_extra = QPushButton(tr("打开字幕", "Open subtitle"))
        self.btn_remove = QPushButton(tr("移除", "Remove"))
        for btn in (self.btn_secondary, self.btn_extra, self.btn_primary, self.btn_remove):
            btn.setCursor(Qt.CursorShape.PointingHandCursor)
            actions.addWidget(btn)
        right.addLayout(actions)
        outer.addLayout(right, 0)
        self.btn_primary.clicked.connect(lambda: self._emit_action("primary"))
        self.btn_secondary.clicked.connect(lambda: self._emit_action("secondary"))
        self.btn_extra.clicked.connect(lambda: self._emit_action("extra"))
        self.btn_remove.clicked.connect(lambda: self._emit_action("remove"))
        self.update_from_task(task)

    def _emit_action(self, which: str) -> None:
        state = getattr(self._task, "state", "waiting")
        action = {
            ("waiting", "primary"): "manual_edit",
            ("done", "primary"): "edit_srt",
            ("done", "extra"): "open_srt",
            ("done", "secondary"): "open_folder",
            ("partial", "primary"): "retry_export",
            ("partial", "extra"): "edit_srt",
            ("partial", "secondary"): "open_srt",
            ("failed", "primary"): "retry",
            ("paused", "primary"): "retry",
            ("needs_confirmation", "primary"): "confirm",
            ("waiting", "remove"): "remove",
            ("failed", "remove"): "remove",
            ("paused", "remove"): "remove",
            ("partial", "remove"): "remove",
            ("needs_confirmation", "remove"): "remove",
        }.get((state, which))
        if action:
            self.actionRequested.emit(self.task_id, action)

    @staticmethod
    def _configure_button(btn: QPushButton, text: str, css_class: str, visible: bool) -> None:
        if btn.text() != text:
            btn.setText(text)
        changed = btn.property("class") != css_class
        if changed:
            btn.setProperty("class", css_class)
        if btn.isVisible() != visible:
            btn.setVisible(visible)
        if changed:
            repolish(btn)

    def update_from_task(self, task: Any) -> None:
        self._task = task
        state = getattr(task, "state", "waiting")
        set_style_property(self, "state", state)

        suffix = Path(task.name).suffix.lower()
        ext = suffix.lstrip(".").upper()[:4] if suffix else "FILE"
        self.badge.setText(ext or "FILE")
        set_style_property(
            self.badge, "mediaKind",
            "audio" if suffix in constants.SUPPORTED_AUDIO_EXTENSIONS else "video",
        )
        self.name_label.setFullText(task.name)

        meta_parts = []
        if getattr(task, "duration_ms", None):
            meta_parts.append(format_duration_ms(task.duration_ms))
        if getattr(task, "size_bytes", None):
            meta_parts.append(format_size(task.size_bytes))
        if getattr(task, "is_video", None) is True:
            meta_parts.append(tr("视频", "Video"))
        elif getattr(task, "is_video", None) is False:
            meta_parts.append(tr("音频", "Audio"))
        self.meta_label.setText(
            "  ·  ".join(meta_parts) if meta_parts else tr("读取媒体信息中…", "Reading media info…")
        )

        tone = "muted"
        detail = ""
        detail_tone = "normal"
        status = tr("● 等待识别", "● Waiting for recognition")
        progress_visible = False
        progress_value = int(round(max(0.0, min(1.0, float(getattr(task, "progress", 0.0)))) * 1000))
        btn_primary = ("", "outline", False)
        btn_extra = ("", "outline", False)
        btn_secondary = ("", "ghost", False)
        btn_remove_visible = False

        completed = int(getattr(task, "completed_chunks", 0) or 0)
        total = int(getattr(task, "total_chunks", 0) or 0)
        if state == "waiting":
            btn_primary = (tr("手动打字幕", "Type subtitles"), "outline", True)
            btn_remove_visible = True
        elif state == "analyzing":
            tone = "accent"
            status = tr("● 分析音频…", "● Analyzing audio…")
            progress_visible = True
        elif state == "transcribing":
            tone = "accent"
            status = (
                tr("● 识别中 {completed}/{total}", "● Transcribing {completed}/{total}", completed=completed, total=total)
                if total else tr("● 识别中", "● Transcribing")
            )
            progress_visible = True
        elif state == "finalizing":
            tone = "accent"
            status = tr("● 正在生成字幕…", "● Generating subtitles…")
            progress_visible = True
        elif state == "done":
            cue_count = int(getattr(task, "cue_count", 0) or 0)
            tone = "success" if cue_count > 0 else "warn"
            status = (
                (tr("● 已完成 · 1 条字幕", "● Done · 1 subtitle") if cue_count == 1 else tr("● 已完成 · {count} 条字幕", "● Done · {count} subtitles", count=cue_count))
                if cue_count > 0 else tr("● 已完成 · 未检测到语音", "● Done · No speech detected")
            )
            if cue_count == 0:
                detail = tr("没有识别到可用的语音内容，字幕文件为空。", "No usable speech was detected; the subtitle file is empty.")
                detail_tone = "warn"
            btn_primary = (tr("编辑字幕", "Edit subtitles"), "primarySmall", True)
            btn_extra = (tr("打开字幕", "Open subtitle"), "outline", True)
            btn_secondary = (tr("打开目录", "Open folder"), "ghost", True)
        elif state == "partial":
            tone = "warn"
            status = tr("● 部分完成 · 字幕已保存", "● Partially completed · Subtitles saved")
            detail = localize_core_error(getattr(task, "error", "")) or tr("纯文本稿导出失败，可只重试导出文本。", "Plain-text export failed; retry only the text export.")
            detail_tone = "warn"
            btn_primary = (tr("重试导出文本", "Retry text export"), "primarySmall", True)
            btn_extra = (tr("编辑字幕", "Edit subtitles"), "outline", True)
            btn_secondary = (tr("打开字幕", "Open subtitle"), "outline", True)
            btn_remove_visible = True
        elif state == "failed":
            tone = "danger"
            status = tr("● 识别失败", "● Recognition failed")
            detail = localize_core_error(getattr(task, "error", "")) or tr("识别失败，请重试。", "Recognition failed. Please try again.")
            detail_tone = "danger"
            btn_primary = (tr("重试", "Retry"), "outline", True)
            btn_remove_visible = True
        elif state == "paused":
            tone = "muted"
            status = (
                tr("● 已暂停 · 已完成 {completed}/{total} 片", "● Paused · {completed}/{total} chunks done", completed=completed, total=total)
                if total else tr("● 已暂停", "● Paused")
            )
            detail = tr("已保留识别进度，继续时不会重发已完成片段。", "Progress is saved; continuing will not resend finished chunks.")
            detail_tone = "muted"
            btn_primary = (tr("继续", "Resume"), "outline", True)
            btn_remove_visible = True
        elif state == "needs_confirmation":
            tone = "warn"
            uncertain = int(getattr(task, "uncertain_count", 0) or len(getattr(task, "uncertain_chunks", ()) or ()))
            status = (
                tr("● 待确认 · 1 个片段结果未知", "● Needs confirmation · 1 chunk has an unknown result")
                if uncertain == 1 else tr("● 待确认 · {count} 个片段结果未知", "● Needs confirmation · {count} chunks have unknown results", count=uncertain)
            )
            detail = tr("结果未知的片段重试可能再次计费；未确认前不会重发。", "Retrying chunks with unknown results may incur another charge; nothing is resent before you confirm.")
            detail_tone = "warn"
            btn_primary = (tr("确认重试…", "Review retry…"), "warnOutline", True)
            btn_remove_visible = True

        self.status_label.setText(status)
        set_style_property(self.status_label, "tone", tone)
        detail = str(detail or "").strip()
        self.detail_label.setText(detail)
        set_style_property(self.detail_label, "tone", detail_tone)
        self.detail_label.setVisible(bool(detail))
        self.progress.setVisible(progress_visible)
        self.progress.setValue(progress_value)
        self._configure_button(self.btn_primary, *btn_primary)
        self._configure_button(self.btn_extra, *btn_extra)
        self._configure_button(self.btn_secondary, *btn_secondary)
        self._configure_button(self.btn_remove, tr("移除", "Remove"), "ghost", btn_remove_visible)
        self.btn_primary.setEnabled(self.isEnabled())
        self.btn_extra.setEnabled(self.isEnabled())
        self.btn_secondary.setEnabled(self.isEnabled())
        self.btn_remove.setEnabled(self.isEnabled())
        self.updateGeometry()


class Toast(QLabel):
    """主窗口底部居中的轻提示。"""

    def __init__(self, parent: QWidget):
        super().__init__(parent)
        self.setProperty("_fv_no_i18n", True)
        self.setObjectName("toast")
        self.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents, True)
        self.hide()
        self._timer = QTimer(self)
        self._timer.setSingleShot(True)
        self._timer.timeout.connect(self.hide)

    def show_message(self, text: str, ms: int = 2800) -> None:
        self.setText(text)
        self.adjustSize()
        self.reposition()
        self.raise_()
        self.show()
        self._timer.start(max(600, ms))

    def reposition(self) -> None:
        parent = self.parentWidget()
        if parent is None:
            return
        self.adjustSize()
        x = max(16, (parent.width() - self.width()) // 2)
        y = max(16, parent.height() - self.height() - 26)
        self.move(x, y)
