"""帧语主窗口：拖放区、输出设置、任务队列与工作线程。"""

from __future__ import annotations

import os
import threading
import uuid
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import Any

from PySide6.QtCore import QPoint, QPointF, QRect, QSize, Qt, QThread, QTimer, QUrl, Signal
from PySide6.QtGui import (
    QColor,
    QCloseEvent,
    QDesktopServices,
    QFont,
    QGuiApplication,
    QPainter,
    QRadialGradient,
    QShowEvent,
    QResizeEvent,
)
from PySide6.QtWidgets import (
    QAbstractItemView,
    QApplication,
    QDialog,
    QFileDialog,
    QFrame,
    QHBoxLayout,
    QLabel,
    QMainWindow,
    QMenu,
    QPushButton,
    QScrollArea,
    QSizePolicy,
    QStackedWidget,
    QVBoxLayout,
    QWidget,
)

from .. import APP_NAME_EN
from ..common import constants
from ..common.config import SettingsStore
from ..common.i18n import get_language, normalize_language, retranslate_widget_tree, set_language, tr
from ..common.recent_projects import RecentProject, RecentProjectStore
from ..common.security import redact_text
from ..core.asr import get_default_endpoint
from ..core.checkpoints import CheckpointError, CheckpointRepository, open_checkpoints
from ..core.media import MediaError, MediaTools, probe_media, resolve_tools
from ..core.pipeline import (
    _allocate_output_paths,
    JobRequest,
    PipelineCancelled,
    PipelineError,
    PipelineEvent,
    PipelineOutcome,
    TranscriptionPipeline,
)
from ..core.subtitle_edit import SubtitleEditError
from .dialogs import GuideDialog, SettingsDialog, ask_confirm, show_warning
from .subtitle_editor import SubtitleEditorDialog
from .theme import (
    ACCENT,
    ACCENT_2,
    choose_font_family,
    qcolor,
    styled_font,
)
from .widgets import (
    DropZone,
    ElidedLabel,
    FileCard,
    LogoMark,
    SegmentedControl,
    Stepper,
    Toast,
    ToggleSwitch,
    format_duration_ms,
    repolish,
)


@dataclass
class UiTask:
    task_id: str
    name: str
    path: str
    size_bytes: int = 0
    duration_ms: int | None = None
    is_video: bool = True
    state: str = "waiting"
    job_id: str | None = None
    progress: float = 0.0
    completed_chunks: int = 0
    total_chunks: int = 0
    cue_count: int = 0
    error: str = ""
    uncertain_chunks: tuple[int, ...] = ()
    uncertain_count: int = 0
    outcome: PipelineOutcome | None = None


class BackdropWidget(QWidget):
    """深墨绿底色 + 两团很淡的径向光晕。"""

    def paintEvent(self, event) -> None:  # noqa: N802
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        w, h = float(self.width()), float(self.height())
        p.fillRect(self.rect(), QColor("#09100F"))
        top = QRadialGradient(QPointF(w * 0.90, h * 0.02), max(w, h) * 0.56)
        top.setColorAt(0.0, qcolor("#2A8974", 58))
        top.setColorAt(0.42, qcolor("#1B5C4F", 22))
        top.setColorAt(1.0, qcolor("#1B5C4F", 0))
        p.fillRect(self.rect(), top)
        low = QRadialGradient(QPointF(w * 0.02, h * 0.98), max(w, h) * 0.46)
        low.setColorAt(0.0, qcolor("#355D42", 36))
        low.setColorAt(0.40, qcolor("#234638", 14))
        low.setColorAt(1.0, qcolor("#234638", 0))
        p.fillRect(self.rect(), low)
        p.end()


class PipelineWorker(QThread):
    """顺序处理任务；每个任务内部由流水线做并发分片请求。"""

    message = Signal(str, str, object)
    all_done = Signal()

    def __init__(
        self,
        repo_path: str,
        jobs: list[dict[str, Any]],
        api_key: str,
        endpoint: str,
        *,
        work_root: str | None = None,
        parent: QWidget | None = None,
    ):
        super().__init__(parent)
        self._repo_path = repo_path
        self._jobs = jobs
        self._api_key = api_key
        self._endpoint = endpoint
        self._work_root = work_root
        self.cancel_event = threading.Event()

    def run(self) -> None:  # noqa: D401
        # 无论后台发生何种异常，都保证发出 all_done，避免主窗口 _processing 永久卡住。
        try:
            self._run_jobs()
        finally:
            self.all_done.emit()

    def _run_jobs(self) -> None:
        repo = CheckpointRepository(self._repo_path)
        try:
            repo.ensure_schema()
            tools = resolve_tools()
            pipeline = TranscriptionPipeline(repo, tools, work_root=self._work_root)
        except Exception as exc:
            msg = tr(
                "初始化识别服务失败：{error}", "Could not initialize recognition service: {error}",
                error=redact_text(exc, limit=300),
            )
            for job in self._jobs:
                self.message.emit(job["task_id"], "error", msg)
            return

        for job in self._jobs:
            task_id = job["task_id"]
            if self.cancel_event.is_set():
                break
            job_id = job.get("job_id")
            if job_id is None:
                request: JobRequest = job["request"]
                try:
                    job_id = pipeline.prepare_job(
                        request,
                        on_event=lambda ev, tid=task_id: self.message.emit(tid, "stage", ev),
                        cancel_event=self.cancel_event,
                    )
                except PipelineCancelled:
                    self.message.emit(task_id, "cancelled", None)
                    break
                except Exception as exc:
                    self.message.emit(
                        task_id, "error", redact_text(str(exc) or type(exc).__name__, limit=500)
                    )
                    continue
                self.message.emit(task_id, "prepared", job_id)
            try:
                outcome = pipeline.process(
                    job_id, api_key=self._api_key, endpoint=self._endpoint,
                    on_event=lambda ev, tid=task_id: self.message.emit(tid, "stage", ev),
                    cancel_event=self.cancel_event,
                )
            except PipelineCancelled:
                self.message.emit(task_id, "cancelled", None)
                break
            except Exception as exc:
                self.message.emit(
                    task_id, "error", redact_text(str(exc) or type(exc).__name__, limit=500)
                )
                continue
            self.message.emit(task_id, "outcome", outcome)
            if self.cancel_event.is_set():
                break


class MainWindow(QMainWindow):
    def __init__(
        self,
        *,
        store: SettingsStore | None = None,
        repository: CheckpointRepository | None = None,
        tools: MediaTools | None = None,
        work_root: str | os.PathLike | None = None,
        recent_store: RecentProjectStore | None = None,
    ):
        super().__init__()
        self.store = store or SettingsStore()
        set_language(self.store.load().ui_language)
        self.recent_store = recent_store or RecentProjectStore(self.store.path.parent / "recent_projects.json")
        self._work_root = str(work_root) if work_root is not None else None
        self._processing = False
        self._stopping = False
        self._closing = False
        self._worker: PipelineWorker | None = None
        self._pending_toast: str | None = None
        self._repo_warning: str | None = None
        self.tasks: list[UiTask] = []
        self.cards: dict[str, FileCard] = {}
        self._toast: Toast | None = None
        self._family = choose_font_family()
        self.tools: MediaTools | None = tools
        self._tools_error: str | None = None
        if self.tools is None:
            try:
                self.tools = resolve_tools()
            except MediaError as exc:
                self._tools_error = str(exc)
        if repository is not None:
            self.repo: CheckpointRepository | None = repository
            try:
                self.repo.ensure_schema()
            except Exception:
                pass
        else:
            try:
                self.repo, self._repo_warning = open_checkpoints()
            except Exception as exc:
                self.repo = None
                self._repo_warning = tr(
                    "无法打开任务记录：{error}", "Could not open task history: {error}", error=exc,
                )
        if self.repo is not None:
            try:
                self.repo.recover_on_startup()
            except Exception as exc:
                self._repo_warning = self._repo_warning or tr(
                    "恢复未完成任务失败：{error}", "Could not restore unfinished tasks: {error}", error=exc,
                )
        self._build_ui()
        self._restore_tasks_from_repo()
        self._refresh_api_status()
        self._refresh_queue_ui()

        screen = QGuiApplication.primaryScreen()
        if screen is not None:
            avail = screen.availableGeometry()
            width = min(1220, max(1000, avail.width() - 80))
            height = min(860, max(698, avail.height() - 30))
            self.resize(width, height)
        else:
            self.resize(1220, 860)
        self.setMinimumSize(1000, 680)
        self.setWindowTitle(tr("帧语 · 视频字幕助手", "FrameVoice · Video Subtitle Studio"))

        if self._repo_warning:
            self._pending_toast = self._repo_warning
        if self.tasks:
            n = len(self.tasks)
            self._pending_toast = tr(
                "发现 {count} 个未完成任务，已恢复到队列，可继续上次进度。",
                "Recovered {count} unfinished tasks to the queue; you can continue where you left off.",
                count=n,
            )

    # ------------------------------------------------------------------ UI
    def _build_ui(self) -> None:
        root_widget = BackdropWidget()
        self.setCentralWidget(root_widget)
        root = QVBoxLayout(root_widget)
        root.setContentsMargins(36, 20, 36, 18)
        root.setSpacing(0)

        root.addLayout(self._build_header())
        root.addSpacing(10)
        root.addLayout(self._build_hero())
        root.addSpacing(13)
        root.addLayout(self._build_workspace())
        root.addSpacing(14)
        root.addWidget(self._build_queue_panel(), 1)
        self._toast = Toast(root_widget)
        self._toast.reposition()
        retranslate_widget_tree(root_widget)

    def _build_header(self) -> QHBoxLayout:
        header = QHBoxLayout()
        header.setContentsMargins(2, 0, 2, 0)
        header.setSpacing(11)
        header.addWidget(LogoMark(38), 0, Qt.AlignmentFlag.AlignVCenter)
        brand_col = QVBoxLayout()
        brand_col.setSpacing(-1)
        title = QLabel(tr("帧语", "FrameVoice"))
        title.setObjectName("brandTitle")
        caption = QLabel(f"{APP_NAME_EN.upper()} STUDIO")
        caption.setObjectName("brandCaption")
        caption.setFont(styled_font(self._family, size=9, weight=QFont.Weight.DemiBold, letter_spacing=1.7))
        brand_col.addWidget(title)
        brand_col.addWidget(caption)
        header.addLayout(brand_col)
        header.addSpacing(5)
        tag = QLabel(tr("视频字幕助手", "Video Subtitle Studio"))
        tag.setObjectName("brandTag")
        header.addWidget(tag, 0, Qt.AlignmentFlag.AlignVCenter)
        self.maker_credit = QLabel("Made by PCF0210")
        self.maker_credit.setObjectName("makerCredit")
        self.maker_credit.setToolTip(tr("PCF0210 制造", "Created by PCF0210"))
        header.addWidget(self.maker_credit, 0, Qt.AlignmentFlag.AlignVCenter)
        header.addStretch(1)
        self.api_pill = QPushButton(tr("●  配置 API Key", "●  Set up API Key"))
        self.api_pill.setObjectName("apiPill")
        self.api_pill.setCursor(Qt.CursorShape.PointingHandCursor)
        self.api_pill.clicked.connect(self._open_settings)
        header.addWidget(self.api_pill, 0, Qt.AlignmentFlag.AlignVCenter)
        self.recent_button = QPushButton(tr("最近项目", "Recent projects"))
        self.recent_button.setProperty("class", "headerGhost")
        self.recent_button.setCursor(Qt.CursorShape.PointingHandCursor)
        self.recent_button.setToolTip(tr("重新打开最近编辑或生成的字幕项目", "Reopen recently edited or generated subtitle projects"))
        self.recent_button.clicked.connect(self._show_recent_menu)
        header.addWidget(self.recent_button)
        self.guide_button = QPushButton(tr("使用指南", "User guide"))
        self.guide_button.setProperty("class", "headerGhost")
        self.guide_button.setCursor(Qt.CursorShape.PointingHandCursor)
        self.guide_button.clicked.connect(self._open_guide)
        header.addWidget(self.guide_button)
        self.settings_button = QPushButton(tr("设置", "Settings"))
        self.settings_button.setProperty("class", "headerGhost")
        self.settings_button.setCursor(Qt.CursorShape.PointingHandCursor)
        self.settings_button.clicked.connect(self._open_settings)
        header.addWidget(self.settings_button)
        return header

    def _build_hero(self) -> QVBoxLayout:
        hero = QVBoxLayout()
        hero.setContentsMargins(3, 0, 0, 0)
        hero.setSpacing(0)
        title = QLabel(tr("把视频里的声音，写成字幕。", "Turn the voice in your videos into subtitles."))
        title.setObjectName("heroTitle")
        sub = QLabel(tr(
            "导入视频，DeepSeek 自动识别语音。智能分片与时间轴，让每句话都有迹可循。",
            "Import a video and let DeepSeek recognize speech. Smart chunking and timelines keep every sentence traceable.",
        ))
        sub.setObjectName("heroSub")
        hero.addWidget(title)
        hero.addWidget(sub)
        return hero

    def _build_workspace(self) -> QHBoxLayout:
        row = QHBoxLayout()
        row.setSpacing(16)
        self.drop_zone = DropZone()
        self.drop_zone.browseRequested.connect(self._browse_files)
        self.drop_zone.filesDropped.connect(self._add_files)
        self.options_card = self._build_options_card()
        row.addWidget(self.drop_zone, 1)
        row.addWidget(self.options_card, 0)
        return row

    @staticmethod
    def _soft_divider() -> QFrame:
        line = QFrame()
        line.setObjectName("softDivider")
        line.setFixedHeight(1)
        return line

    def _build_options_card(self) -> QFrame:
        settings = self.store.load()
        card = QFrame()
        card.setObjectName("optionsCard")
        card.setFixedWidth(332)
        card.setMinimumHeight(244)
        card.setSizePolicy(QSizePolicy.Policy.Fixed, QSizePolicy.Policy.Fixed)
        lay = QVBoxLayout(card)
        lay.setContentsMargins(20, 15, 20, 13)
        lay.setSpacing(6)

        header = QHBoxLayout()
        header.setSpacing(4)
        title = QLabel(tr("输出设置", "Output settings"))
        title.setObjectName("cardLabel")
        header.addWidget(title)
        header.addStretch(1)
        local = QLabel(tr("本地记住偏好", "Preferences saved locally"))
        local.setObjectName("fieldHint")
        header.addWidget(local, 0, Qt.AlignmentFlag.AlignVCenter)
        lay.addLayout(header)

        save_label = QLabel(tr("保存位置", "Save to"))
        save_label.setObjectName("fieldLabel")
        lay.addWidget(save_label)
        mode = settings.output_mode if (settings.output_mode == "custom" and settings.output_dir) else "source"
        self._output_mode = mode
        self.output_segmented = SegmentedControl(
            [("source", tr("原视频目录", "Source folder")), ("custom", tr("指定目录", "Custom folder"))], current=mode
        )
        self.output_segmented.changed.connect(self._on_output_mode_changed)
        lay.addWidget(self.output_segmented)
        self.output_path_label = ElidedLabel("")
        self.output_path_label.setObjectName("fieldHint")
        lay.addWidget(self.output_path_label)

        width_row = QHBoxLayout()
        width_row.setSpacing(6)
        width_label = QLabel(tr("每行字数", "Characters per line"))
        width_label.setObjectName("fieldLabel")
        width_label.setToolTip(tr(
            "按显示宽度计算：中文约 1 字宽，英文约 0.55 字宽；每条字幕最多两行。",
            "Measured by display width: about 1 unit per Chinese character and 0.55 per Latin character; up to two lines per subtitle.",
        ))
        width_hint = QLabel(tr("每条最多两行", "Up to 2 lines each"))
        width_hint.setObjectName("fieldHint")
        width_row.addWidget(width_label)
        width_row.addWidget(width_hint)
        width_row.addStretch(1)
        self.width_stepper = Stepper(settings.max_line_chars, 10, 24)
        self.width_stepper.setToolTip(tr("每行字数（10–24）", "Characters per line (10–24)"))
        self.width_stepper.valueChanged.connect(self._on_width_changed)
        width_row.addWidget(self.width_stepper)
        lay.addLayout(width_row)

        txt_row = QHBoxLayout()
        txt_label = QLabel(tr("同时导出纯文本稿", "Also export plain-text transcript"))
        txt_label.setObjectName("fieldLabel")
        txt_row.addWidget(txt_label)
        txt_row.addStretch(1)
        self.txt_toggle = ToggleSwitch(settings.save_txt)
        self.txt_toggle.setToolTip(tr("同时生成与视频同名的 .txt 文稿", "Also create a .txt transcript with the same base name as the video"))
        self.txt_toggle.toggled.connect(self._on_txt_toggled)
        txt_row.addWidget(self.txt_toggle)
        lay.addLayout(txt_row)

        lay.addWidget(self._soft_divider())
        privacy_row = QHBoxLayout()
        privacy_row.setSpacing(6)
        dot = QLabel("●")
        dot.setObjectName("privacyDot")
        privacy = QLabel(tr(
            "仅音频片段发送给 DeepSeek · 语种自动检测 21 种",
            "Only audio chunks go to DeepSeek · Automatic detection for 21 languages",
        ))
        privacy.setObjectName("privacyLine")
        privacy.setWordWrap(True)
        privacy_row.addWidget(dot, 0, Qt.AlignmentFlag.AlignTop)
        privacy_row.addWidget(privacy, 1)
        lay.addLayout(privacy_row)
        self._update_output_path_label()
        return card

    def _build_queue_panel(self) -> QFrame:
        panel = QFrame()
        panel.setObjectName("queuePanel")
        panel.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Expanding)
        panel.setMinimumHeight(196)
        lay = QVBoxLayout(panel)
        lay.setContentsMargins(20, 14, 20, 13)
        lay.setSpacing(9)

        header = QHBoxLayout()
        header.setSpacing(8)
        title = QLabel(tr("任务队列", "Task queue"))
        title.setObjectName("sectionTitle")
        header.addWidget(title)
        self.count_badge = QLabel("0")
        self.count_badge.setObjectName("countBadge")
        self.count_badge.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.count_badge.setMinimumWidth(24)
        header.addWidget(self.count_badge, 0, Qt.AlignmentFlag.AlignVCenter)
        header.addStretch(1)
        self.clear_button = QPushButton(tr("清空列表", "Clear list"))
        self.clear_button.setProperty("class", "ghost")
        self.clear_button.setCursor(Qt.CursorShape.PointingHandCursor)
        self.clear_button.clicked.connect(self._clear_queue)
        header.addWidget(self.clear_button)
        lay.addLayout(header)

        self.queue_stack = QStackedWidget()
        self.queue_stack.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Expanding)
        self.queue_stack.addWidget(self._build_empty_queue_page())

        self.queue_scroll = QScrollArea()
        self.queue_scroll.setWidgetResizable(True)
        self.queue_scroll.setFrameShape(QFrame.Shape.NoFrame)
        self.queue_scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.queue_scroll.setViewportMargins(0, 0, 0, 0)
        self.cards_container = QWidget()
        self.cards_layout = QVBoxLayout(self.cards_container)
        self.cards_layout.setContentsMargins(0, 2, 5, 2)
        self.cards_layout.setSpacing(8)
        self.cards_layout.addStretch(1)
        self.queue_scroll.setWidget(self.cards_container)
        self.queue_stack.addWidget(self.queue_scroll)
        lay.addWidget(self.queue_stack, 1)

        footer = QHBoxLayout()
        footer.setSpacing(10)
        self.summary_label = QLabel()
        self.summary_label.setObjectName("summaryLabel")
        self.summary_label.setToolTip(tr(
            constants.PRICE_NOTE,
            "Estimated at DeepSeek's official list price of ¥0.78/hour; limited-time discounts and the final bill are determined by DeepSeek.",
        ))
        footer.addWidget(self.summary_label, 1, Qt.AlignmentFlag.AlignVCenter)
        self.start_button = QPushButton(tr("开始识别", "Start recognition"))
        self.start_button.setProperty("class", "primary")
        self.start_button.setProperty("mode", "")
        self.start_button.setCursor(Qt.CursorShape.PointingHandCursor)
        self.start_button.setMinimumWidth(154)
        self.start_button.clicked.connect(self._on_start_button)
        footer.addWidget(self.start_button, 0, Qt.AlignmentFlag.AlignVCenter)
        lay.addLayout(footer)
        return panel

    def _build_empty_queue_page(self) -> QWidget:
        page = QWidget()
        outer = QVBoxLayout(page)
        outer.setContentsMargins(0, 2, 0, 2)
        outer.setSpacing(0)
        row = QHBoxLayout()
        row.setContentsMargins(0, 0, 0, 0)
        row.setSpacing(12)
        features = [
            ("01", tr("在停顿处切分", "Cut at pauses"), tr("静音检测找到换气位置，在安静处下刀。", "Silence detection finds breath pauses so chunks split where it is quiet.")),
            ("02", tr("开口就是语种", "Language detected automatically"), tr("无需选语言：中文、粤语、英语、日语、韩语等自动检测。", "No language selector needed: Chinese, Cantonese, English, Japanese, Korean and more are detected automatically.")),
            ("03", tr("中断也能接着做", "Resume after interruptions"), tr("每个片段即时记账；继续时只补未完成的部分。", "Every chunk is checkpointed immediately; resuming only processes what remains.")),
        ]
        for idx, title, desc in features:
            frame = QFrame()
            frame.setObjectName("featureCard")
            frame.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
            frame.setFixedHeight(104)
            lay = QVBoxLayout(frame)
            lay.setContentsMargins(15, 11, 15, 11)
            lay.setSpacing(4)
            i = QLabel(idx)
            i.setObjectName("featureIndex")
            t = QLabel(title)
            t.setObjectName("featureTitle")
            d = QLabel(desc)
            d.setObjectName("featureDesc")
            d.setWordWrap(True)
            lay.addWidget(i)
            lay.addWidget(t)
            lay.addWidget(d)
            row.addWidget(frame, 1)
        outer.addLayout(row)
        outer.addStretch(1)
        hint = QLabel(tr("还没有待处理的视频 · 拖入或选择文件，进度会显示在这里", "No videos queued yet · Drop or choose files and progress will appear here"))
        hint.setObjectName("emptyQueueLabel")
        hint.setAlignment(Qt.AlignmentFlag.AlignCenter)
        outer.addWidget(hint, 0, Qt.AlignmentFlag.AlignHCenter)
        outer.addStretch(1)
        return page

    # ------------------------------------------------------------- settings
    def _save_setting(self, **changes: Any) -> None:
        settings = self.store.load()
        for key, value in changes.items():
            if hasattr(settings, key):
                setattr(settings, key, value)
        try:
            self.store.save(settings)
        except OSError as exc:
            self._show_toast(tr("设置未能保存：{error}", "Could not save settings: {error}", error=exc))

    def _update_output_path_label(self) -> None:
        settings = self.store.load()
        if settings.output_mode == "custom" and settings.output_dir:
            self.output_path_label.setFullText(tr("保存到：{path}", "Save to: {path}", path=settings.output_dir))
        else:
            self.output_path_label.setFullText(tr("保存到：每个视频所在的文件夹", "Save to: each video's folder"))

    def _on_output_mode_changed(self, mode: str) -> None:
        settings = self.store.load()
        previous = self._output_mode
        if mode == "custom":
            directory = settings.output_dir
            if not directory or not Path(directory).is_dir():
                start_dir = directory or settings.last_open_dir or str(Path.home())
                directory = QFileDialog.getExistingDirectory(self, tr("选择字幕保存目录", "Choose subtitle output folder"), start_dir)
                if not directory:
                    self.output_segmented.set_current(previous, emit=False)
                    return
            self._save_setting(output_mode="custom", output_dir=directory)
        else:
            self._save_setting(output_mode="source")
        self._output_mode = mode
        self._update_output_path_label()

    def _on_width_changed(self, value: int) -> None:
        self._save_setting(max_line_chars=int(value))

    def _on_txt_toggled(self, checked: bool) -> None:
        self._save_setting(save_txt=bool(checked))

    # -------------------------------------------------------------- API state
    def _refresh_api_status(self) -> None:
        key, source = self.store.get_api_key()
        if key:
            self.api_pill.setText(tr("●  API 已就绪", "●  API ready"))
            self.api_pill.setProperty("tone", "ok")
            source_text = (
                tr("环境变量 DEEPSEEK_API_KEY", "DEEPSEEK_API_KEY environment variable")
                if source == "environment" else tr("本机 DPAPI 加密保存", "Locally saved with DPAPI encryption")
            )
            self.api_pill.setToolTip(tr(
                "DeepSeek API Key 已配置（来源：{source}）。点击打开设置。",
                "DeepSeek API Key is configured (source: {source}). Click to open settings.",
                source=source_text,
            ))
        else:
            self.api_pill.setText(tr("●  配置 API Key", "●  Set up API Key"))
            self.api_pill.setProperty("tone", "warn")
            self.api_pill.setToolTip(tr(
                "还没有配置 DeepSeek API Key。点击打开设置，密钥只保存在本机。",
                "No DeepSeek API Key configured yet. Click to open settings; the key stays on this computer.",
            ))
        repolish(self.api_pill)

    def _open_settings(self) -> None:
        dialog = SettingsDialog(self, self.store)
        if dialog.exec() == QDialog.DialogCode.Accepted:
            language = normalize_language(self.store.load().ui_language)
            if language != get_language():
                self._apply_language(language)
            else:
                self._refresh_api_status()
            key, _source = self.store.get_api_key()
            self._show_toast(
                tr("设置已保存", "Settings saved")
                if key else tr("设置已保存，但还没有配置 API Key", "Settings saved, but no API key is configured yet")
            )

    def _apply_language(self, language: str) -> None:
        """即时重绘现有窗口和任务卡，保留队列、检查点和处理线程。"""
        set_language(language)
        retranslate_widget_tree(self)
        self.setWindowTitle(tr("帧语 · 视频字幕助手", "FrameVoice · Video Subtitle Studio"))
        self._refresh_api_status()
        self._update_output_path_label()
        for task in self.tasks:
            card = self.cards.get(task.task_id)
            if card is not None:
                card.update_from_task(task)
        self._refresh_queue_ui()

    def _open_guide(self) -> None:
        GuideDialog(self).exec()

    def _record_recent(self, task: UiTask, srt_path: Path, count: int, *, mode: str) -> None:
        txt = srt_path.with_suffix(".txt")
        try:
            self.recent_store.add(
                name=task.name, media_path=task.path, srt_path=str(srt_path),
                txt_path=str(txt) if txt.is_file() else "", cue_count=count, mode=mode,
            )
        except OSError:
            pass

    def _show_recent_menu(self) -> None:
        menu = QMenu(self)
        projects = self.recent_store.list()
        alive: list[RecentProject] = []
        for project in projects:
            if Path(project.srt_path).is_file():
                alive.append(project)
            else:
                self.recent_store.remove(project.srt_path)
        if not alive:
            empty = menu.addAction(tr("暂无最近项目", "No recent projects"))
            empty.setEnabled(False)
        else:
            for project in alive:
                tag = tr("手动", "Manual") if project.mode == "manual" else tr("识别", "Recognized")
                action = menu.addAction(tr(
                    "[{mode}] {name} · {count} 条字幕", "[{mode}] {name} · {count} subtitles",
                    mode=tag, name=project.name, count=project.cue_count,
                ))
                action.setToolTip(tr(
                    "{path}\n更新时间：{updated}", "{path}\nUpdated: {updated}",
                    path=project.srt_path, updated=project.updated_at,
                ))
                action.triggered.connect(lambda checked=False, p=project: self._open_recent_project(p))
        menu.exec(self.recent_button.mapToGlobal(QPoint(0, self.recent_button.height())))

    def _open_recent_project(self, project: RecentProject) -> None:
        srt = Path(project.srt_path)
        if not srt.is_file():
            self.recent_store.remove(project.srt_path)
            self._show_toast(tr("该项目对应的字幕文件已不存在", "The subtitle file for this project no longer exists"))
            return
        existing = next(
            (t for t in self.tasks if t.outcome is not None and t.outcome.srt_path == str(srt)),
            None,
        )
        if existing is not None:
            self._open_subtitle_editor(existing)
            return
        media = Path(project.media_path)
        ext = media.suffix.lower()
        txt = Path(project.txt_path) if project.txt_path and Path(project.txt_path).is_file() else None
        outcome = PipelineOutcome(
            job_id=f"recent-{uuid.uuid4().hex[:8]}", status="done",
            srt_path=str(srt), txt_path=str(txt) if txt is not None else None,
            cue_count=project.cue_count, audio_duration_ms=0,
        )
        task = UiTask(
            task_id=f"recent-{uuid.uuid4().hex}", job_id=None,
            name=project.name or media.name, path=str(media),
            is_video=ext in constants.SUPPORTED_VIDEO_EXTENSIONS,
            state="done", progress=1.0, cue_count=project.cue_count, outcome=outcome,
        )
        self.tasks.append(task)
        self._attach_card(task)
        self._refresh_queue_ui()
        self._open_subtitle_editor(task)

    # ------------------------------------------------------------- files/tasks
    def _show_toast(self, message: str, ms: int = 2800) -> None:
        if self._toast is not None:
            self._toast.show_message(message, ms)

    def _ensure_tools(self) -> bool:
        if self.tools is not None and not self._tools_error:
            return True
        try:
            self.tools = resolve_tools()
            self._tools_error = None
            return True
        except MediaError as exc:
            self._tools_error = str(exc)
            show_warning(
                self, tr("缺少 FFmpeg", "FFmpeg not found"),
                tr(
                    "{error}\n\n请安装 FFmpeg（包含 ffprobe）并重新打开{app}；或设置环境变量 FRAMEVOICE_FFMPEG / FRAMEVOICE_FFPROBE 指向程序位置。",
                    "{error}\n\nPlease install FFmpeg (including ffprobe) and reopen {app}; or set FRAMEVOICE_FFMPEG / FRAMEVOICE_FFPROBE to the program paths.",
                    error=self._tools_error, app=tr("帧语", "FrameVoice"),
                ),
            )
            return False

    def _browse_files(self) -> None:
        if self._processing:
            return
        settings = self.store.load()
        start_dir = settings.last_open_dir or str(Path.home())
        paths, _ = QFileDialog.getOpenFileNames(
            self, tr("选择视频或音频", "Choose video or audio files"), start_dir,
            tr(
                "视频 / 音频 ({patterns});;所有文件 (*)",
                "Video / Audio ({patterns});;All files (*)",
                patterns=" ".join("*" + e for e in sorted(constants.SUPPORTED_EXTENSIONS)),
            ),
        )
        if not paths:
            return
        self._save_setting(last_open_dir=str(Path(paths[0]).parent))
        self._add_files(paths)

    def _add_files(self, paths: list[str]) -> None:
        if self._processing:
            return
        if not self._ensure_tools():
            return
        if self.repo is None:
            show_warning(
                self, tr("任务库不可用", "Task history unavailable"),
                self._repo_warning or tr("无法打开本机任务记录，不能开始识别。", "Local task history could not be opened, so recognition cannot start."),
            )
            return
        existing = {os.path.normcase(os.path.normpath(t.path)) for t in self.tasks}
        added = 0
        duplicates = 0
        errors: list[str] = []
        for raw in paths:
            p = Path(raw)
            if not p.is_file():
                errors.append(tr("{name}：文件不存在", "{name}: file does not exist", name=p.name))
                continue
            ext = p.suffix.lower()
            if ext not in constants.SUPPORTED_EXTENSIONS:
                errors.append(tr("{name}：不支持的文件格式", "{name}: unsupported file format", name=p.name))
                continue
            try:
                resolved = str(p.resolve())
            except OSError:
                resolved = str(p)
            key = os.path.normcase(os.path.normpath(resolved))
            if key in existing:
                duplicates += 1
                continue
            try:
                info = probe_media(resolved, self.tools)
            except MediaError as exc:
                errors.append(tr("{name}：{error}", "{name}: {error}", name=p.name, error=exc))
                continue
            existing.add(key)
            task = UiTask(
                task_id=uuid.uuid4().hex, name=p.name, path=resolved,
                size_bytes=info.size_bytes, duration_ms=info.audio_duration_ms,
                is_video=ext in constants.SUPPORTED_VIDEO_EXTENSIONS, state="waiting",
            )
            self.tasks.append(task)
            self._attach_card(task)
            added += 1
        if errors:
            text = tr("以下文件没有加入队列：\n\n", "The following files were not added to the queue:\n\n") + "\n".join(errors[:8])
            if len(errors) > 8:
                text += tr("\n…还有 {count} 个", "\n…and {count} more", count=len(errors) - 8)
            show_warning(self, tr("部分文件无法添加", "Some files could not be added"), text)
        self._refresh_queue_ui()
        if added and duplicates:
            self._show_toast(tr(
                "已添加 {added} 个文件，跳过 {duplicates} 个重复项",
                "Added {added} files and skipped {duplicates} duplicates",
                added=added, duplicates=duplicates,
            ))
        elif added:
            self._show_toast(tr("已添加 {count} 个文件", "Added {count} files", count=added))
        elif duplicates and not errors:
            self._show_toast(tr("这些文件已经在队列里了", "These files are already in the queue"))

    def _attach_card(self, task: UiTask) -> FileCard:
        card = FileCard(task)
        card.actionRequested.connect(self._on_card_action)
        self.cards[task.task_id] = card
        self.cards_layout.insertWidget(self.cards_layout.count() - 1, card)
        if self._processing:
            card.setEnabled(False)
        return card

    def _remove_card(self, task_id: str) -> None:
        card = self.cards.pop(task_id, None)
        if card is not None:
            self.cards_layout.removeWidget(card)
            card.deleteLater()

    def _task(self, task_id: str) -> UiTask | None:
        return next((t for t in self.tasks if t.task_id == task_id), None)

    def _restore_tasks_from_repo(self) -> None:
        if self.repo is None:
            return
        try:
            jobs = self.repo.list_unfinished_jobs()
        except CheckpointError as exc:
            self._repo_warning = tr("读取未完成任务失败：{error}", "Could not read unfinished tasks: {error}", error=exc)
            return
        for job in jobs:
            if job.status == "done":
                continue
            try:
                chunks = self.repo.load_chunks(job.id)
                artifacts = self.repo.load_artifacts(job.id)
            except CheckpointError as exc:
                self._repo_warning = tr("读取任务检查点失败：{error}", "Could not read task checkpoints: {error}", error=exc)
                continue
            counts = {s: sum(1 for c in chunks if c.status == s) for s in ("pending", "in_flight", "done", "uncertain")}
            state = job.status if job.status in {"waiting", "paused", "failed", "partial", "needs_confirmation"} else "paused"
            by_kind = {a.kind: a for a in artifacts}
            srt = by_kind.get("srt")
            txt = by_kind.get("txt")
            uncertain = tuple(c.idx for c in chunks if c.status == "uncertain")
            error = job.last_error or (
                tr("有片段结果不确定，需要你确认是否重试。", "Some chunks have unknown results and need your confirmation before retrying.")
                if state == "needs_confirmation" else ""
            )
            if state == "partial" and not error:
                error = tr("字幕已保存，但纯文本稿导出失败，可重试导出文本。", "Subtitles were saved, but plain-text export failed. You can retry exporting the text.")
            outcome = PipelineOutcome(
                job_id=job.id, status=state,
                srt_path=srt.planned_path if srt is not None and srt.state == "done" else None,
                txt_path=txt.planned_path if txt is not None and txt.required and txt.state == "done" else None,
                cue_count=0, chunk_count=len(chunks), total_chunks=len(chunks),
                audio_duration_ms=job.audio_duration_ms, completed_chunks=counts["done"],
                error=error, uncertain_chunks=uncertain,
            )
            ext = Path(job.source_path).suffix.lower()
            task = UiTask(
                task_id=job.id, job_id=job.id, name=Path(job.source_path).name, path=job.source_path,
                size_bytes=job.source_size, duration_ms=job.audio_duration_ms,
                is_video=ext in constants.SUPPORTED_VIDEO_EXTENSIONS, state=state,
                progress=0.0, completed_chunks=counts["done"], total_chunks=len(chunks),
                error=error, uncertain_chunks=uncertain, uncertain_count=len(uncertain), outcome=outcome,
            )
            self.tasks.append(task)
            self._attach_card(task)

    # ----------------------------------------------------------- queue / state
    def _queue_summary(self) -> str:
        n = len(self.tasks)
        if not n:
            return tr("把视频拖进来，字幕会出现在这里。", "Drop a video here and its subtitles will appear.")
        total_ms = sum(t.duration_ms or 0 for t in self.tasks)
        parts = [tr("1 个文件", "1 file") if n == 1 else tr("{count} 个文件", "{count} files", count=n)]
        if total_ms > 0:
            parts.append(tr("总时长 {duration}", "Total duration {duration}", duration=format_duration_ms(total_ms)))
            cost = total_ms / 3_600_000.0 * constants.PRICE_PER_HOUR_YUAN
            cost_text = "< ¥0.01" if cost < 0.005 else tr("约 ¥{cost:.2f}", "about ¥{cost:.2f}", cost=cost)
            parts.append(tr("接口费预估 {cost}", "Estimated API cost {cost}", cost=cost_text))
        return "  ·  ".join(parts)

    def _set_start_button(self, text: str, *, enabled: bool, mode: str = "") -> None:
        self.start_button.setText(text)
        self.start_button.setProperty("mode", mode)
        self.start_button.setEnabled(enabled)
        repolish(self.start_button)

    def _refresh_queue_ui(self) -> None:
        n = len(self.tasks)
        self.count_badge.setText(str(n))
        self.queue_stack.setCurrentIndex(1 if n else 0)
        self.clear_button.setVisible(n > 0 and not self._processing)
        self.summary_label.setText(self._queue_summary())
        self.summary_label.setToolTip(tr(
            constants.PRICE_NOTE,
            "Estimated at DeepSeek's official list price of ¥0.78/hour; limited-time discounts and the final bill are determined by DeepSeek.",
        ))
        self.start_button.setVisible(n > 0)
        if self._processing:
            if self._stopping:
                self._set_start_button(tr("正在停止…", "Stopping…"), enabled=False, mode="stop")
            else:
                self._set_start_button(tr("停止识别", "Stop recognition"), enabled=True, mode="stop")
            return
        allowed = {"waiting", "paused", "partial", "failed"}
        actionable = [t for t in self.tasks if t.state in allowed]
        waiting = [t for t in actionable if t.state == "waiting"]
        if actionable:
            label = tr("开始识别", "Start recognition") if waiting else tr("继续识别", "Resume recognition")
            self._set_start_button(label, enabled=True)
        elif any(t.state == "needs_confirmation" for t in self.tasks):
            self._set_start_button(tr("等待确认", "Waiting for confirmation"), enabled=False)
        elif any(t.state == "done" for t in self.tasks):
            self._set_start_button(tr("已全部完成", "All done"), enabled=False)
        else:
            self._set_start_button(tr("开始识别", "Start recognition"), enabled=False)

    def _new_task_card_state(self, task: UiTask) -> None:
        card = self.cards.get(task.task_id)
        if card is not None:
            card.update_from_task(task)

    # -------------------------------------------------------------- processing
    def _on_start_button(self) -> None:
        if self._processing:
            self._request_stop()
        else:
            self._start_processing()

    def _candidate_tasks(self, task_ids: list[str] | None = None) -> list[UiTask]:
        allowed = {"waiting", "paused", "partial", "failed"}
        if task_ids is None:
            return [t for t in self.tasks if t.state in allowed]
        wanted = set(task_ids)
        return [t for t in self.tasks if t.task_id in wanted and t.state in allowed]

    def _start_processing(self, task_ids: list[str] | None = None) -> None:
        if self._processing:
            return
        if self.repo is None:
            show_warning(
                self, tr("任务库不可用", "Task history unavailable"),
                self._repo_warning or tr("无法打开本机任务记录。", "Local task history could not be opened."),
            )
            return
        if not self._ensure_tools():
            return
        candidates = self._candidate_tasks(task_ids)
        if not candidates:
            if any(t.state == "needs_confirmation" for t in self.tasks):
                self._show_toast(tr("有任务需要先确认是否重试未知片段", "A task needs confirmation before unknown chunks can be retried"))
            else:
                self._show_toast(tr("没有待处理的任务", "No tasks to process"))
            return
        api_key, _source = self.store.get_api_key()
        if not api_key:
            self._open_settings()
            api_key, _source = self.store.get_api_key()
            if not api_key:
                self._show_toast(tr("还差一步：请先配置 DeepSeek API Key", "One more step: configure a DeepSeek API Key first"))
                return
        settings = self.store.load()
        out_dir = settings.output_dir if (settings.output_mode == "custom" and settings.output_dir) else None
        jobs: list[dict[str, Any]] = []
        for task in candidates:
            if task.job_id is not None:
                jobs.append({"task_id": task.task_id, "job_id": task.job_id})
            else:
                jobs.append({
                    "task_id": task.task_id, "job_id": None,
                    "request": JobRequest(
                        source_path=task.path, output_dir=out_dir,
                        max_line_chars=settings.max_line_chars, save_txt=settings.save_txt,
                        concurrency=settings.concurrency,
                    ),
                })
            task.state = "analyzing"
            task.progress = 0.02
            task.error = ""
            task.outcome = None
            task.cue_count = 0
            if task.job_id is None:
                task.completed_chunks = 0
                task.total_chunks = 0
            self._new_task_card_state(task)
        self._processing = True
        self._stopping = False
        self.cancel_event = threading.Event()
        try:
            worker = PipelineWorker(
                str(self.repo.path), jobs, api_key, get_default_endpoint(),
                work_root=self._work_root, parent=self,
            )
        except Exception as exc:
            self._processing = False
            for task in candidates:
                task.state = "failed"
                task.error = tr("无法启动识别：{error}", "Could not start recognition: {error}", error=exc)
                self._new_task_card_state(task)
            self._refresh_queue_ui()
            return
        worker.cancel_event = self.cancel_event
        # 阻塞式队列连接：保证 prepared / stage / outcome 都在 all_done 之前被主线程处理完，
        # 避免结束回调先于最后一个结果事件到达（偶发的“状态还停在等待”竞态）。
        worker.message.connect(self._on_worker_message, Qt.ConnectionType.BlockingQueuedConnection)
        worker.all_done.connect(self._on_worker_done)
        self._worker = worker
        self._apply_ui_lock()
        self._refresh_queue_ui()
        worker.start()

    def _apply_ui_lock(self) -> None:
        locked = self._processing
        self.options_card.setEnabled(not locked)
        self.drop_zone.setEnabled(not locked)
        self.clear_button.setVisible(len(self.tasks) > 0 and not locked)
        for task in self.tasks:
            card = self.cards.get(task.task_id)
            if card is not None:
                card.setEnabled(not locked)
                card.update_from_task(task)

    def _request_stop(self) -> None:
        if not self._processing or self._stopping:
            return
        self._stopping = True
        cancel_event = getattr(self, "cancel_event", None)
        if cancel_event is not None:
            cancel_event.set()
        self._refresh_queue_ui()
        self._show_toast(tr("正在停止：当前已发出的请求结束后保存进度", "Stopping: progress will be saved after the current request finishes"), 3600)

    def _on_worker_message(self, task_id: str, kind: str, payload: Any) -> None:
        task = self._task(task_id)
        if task is None:
            return
        if kind == "stage" and isinstance(payload, PipelineEvent):
            ev = payload
            if ev.stage == "analyzing":
                task.state = "analyzing"
                task.error = ""
                task.progress = float(ev.progress) if ev.progress is not None else max(task.progress, 0.02)
            elif ev.stage == "queued":
                task.total_chunks = int(ev.total)
                task.progress = float(ev.progress) if ev.progress is not None else 0.1
            elif ev.stage == "transcribing":
                task.state = "transcribing"
                task.completed_chunks = int(ev.done)
                task.total_chunks = int(ev.total)
                task.progress = float(ev.progress) if ev.progress is not None else (
                    (ev.done / ev.total) if ev.total else 0.0
                )
                task.error = ""
            elif ev.stage == "finalizing":
                task.state = "finalizing"
                task.completed_chunks = int(ev.done) or task.completed_chunks
                task.total_chunks = int(ev.total) or task.total_chunks
                task.progress = float(ev.progress) if ev.progress is not None else 0.97
            elif ev.stage == "finished":
                task.progress = 1.0
            self._new_task_card_state(task)
        elif kind == "prepared" and isinstance(payload, str):
            task.job_id = payload
        elif kind == "outcome" and isinstance(payload, PipelineOutcome):
            task.outcome = payload
            task.error = payload.error or ""
            task.completed_chunks = payload.completed_chunks
            task.total_chunks = payload.total_chunks or task.total_chunks
            task.cue_count = payload.cue_count
            task.uncertain_chunks = payload.uncertain_chunks
            task.uncertain_count = len(payload.uncertain_chunks)
            status = payload.status
            if status == "done":
                task.state = "done"
                task.progress = 1.0
                task.error = ""
                task.uncertain_chunks = ()
                task.uncertain_count = 0
            elif status == "partial":
                task.state = "partial"
                task.completed_chunks = payload.total_chunks
            elif status == "paused":
                task.state = "paused"
                task.error = ""
            elif status == "needs_confirmation":
                task.state = "needs_confirmation"
            else:
                task.state = "failed"
            self._new_task_card_state(task)
        elif kind == "error" and isinstance(payload, str):
            task.state = "failed"
            task.error = redact_text(payload, limit=500)
            task.outcome = None
            task.cue_count = 0
            self._new_task_card_state(task)
        elif kind == "cancelled":
            if task.job_id:
                task.state = "paused"
            else:
                task.state = "waiting"
                task.progress = 0.0
            task.error = ""
            self._new_task_card_state(task)

    def _on_worker_done(self) -> None:
        worker = self._worker
        self._worker = None
        if worker is not None:
            worker.deleteLater()
        was_stopping = self._stopping
        self._processing = False
        self._stopping = False
        # 极端情况下如果还有停在过渡态的任务（比如准备阶段被取消），用检查点 / 等待态收尾
        if self.repo is not None:
            try:
                self.repo.recover_on_startup()
            except Exception:
                pass
            for task in self.tasks:
                if task.state in {"analyzing", "transcribing", "finalizing"}:
                    if task.job_id is None:
                        task.state = "waiting"
                        task.progress = 0.0
                    else:
                        job = self.repo.get_job(task.job_id)
                        if job is not None:
                            counts = self.repo.count_chunk_states(task.job_id)
                            task.completed_chunks = counts.get("done", 0)
                            task.total_chunks = sum(counts.values())
                            if job.status in {"paused", "failed", "partial", "needs_confirmation", "waiting"}:
                                task.state = job.status
                            else:
                                task.state = "paused"
                            task.error = job.last_error or ""
                            chunks = self.repo.load_chunks(task.job_id)
                            task.uncertain_chunks = tuple(c.idx for c in chunks if c.status == "uncertain")
                            task.uncertain_count = len(task.uncertain_chunks)
                        else:
                            task.state = "paused"
                    self._new_task_card_state(task)
        self._apply_ui_lock()
        self._refresh_queue_ui()
        if self._closing:
            self._closing = False
            QTimer.singleShot(0, self.close)
            return
        if was_stopping:
            self._show_toast(tr("已停止识别，进度已保存，可随时继续", "Recognition stopped and progress saved; you can resume at any time"))
            return
        counts = {s: sum(1 for t in self.tasks if t.state == s) for s in ("done", "partial", "failed", "needs_confirmation")}
        parts: list[str] = []
        if counts["done"]:
            parts.append(tr("{count} 个文件已生成字幕", "{count} files produced subtitles", count=counts["done"]))
        if counts["partial"]:
            parts.append(tr("{count} 个文件部分完成，字幕已保存，可重试导出文本", "{count} files partially completed; subtitles were saved and text export can be retried", count=counts["partial"]))
        if counts["failed"]:
            parts.append(tr("{count} 个文件识别失败", "{count} files failed recognition", count=counts["failed"]))
        if counts["needs_confirmation"]:
            parts.append(tr("{count} 个文件需要确认后才继续", "{count} files need confirmation before continuing", count=counts["needs_confirmation"]))
        if parts:
            self._show_toast(tr("；", "; ").join(parts), 4200)

    # ------------------------------------------------------------ card actions
    def _on_card_action(self, task_id: str, action: str) -> None:
        task = self._task(task_id)
        if task is None or self._processing:
            return
        if action == "remove":
            self._remove_task(task)
        elif action in {"retry", "retry_export"}:
            self._start_processing([task_id])
        elif action == "confirm":
            self._confirm_and_retry(task)
        elif action == "open_srt":
            self._open_task_file(task, prefer="srt")
        elif action == "edit_srt":
            self._open_subtitle_editor(task)
        elif action == "manual_edit":
            self._open_manual_subtitle_editor(task)
        elif action == "open_folder":
            self._open_task_folder(task)

    def _remove_task(self, task: UiTask) -> None:
        if self._processing or self.repo is None:
            return
        if task.job_id is not None and task.state != "done":
            if task.completed_chunks > 0:
                msg = tr(
                    "「{name}」已识别 {count} 个片段。\n移除任务会删除这些片段的检查点，移除后不能恢复。\n\n确定移除吗？",
                    "“{name}” has already processed {count} chunks.\nRemoving the task deletes their checkpoints and cannot be undone.\n\nRemove it?",
                    name=task.name, count=task.completed_chunks,
                )
            else:
                msg = tr("「{name}」在本机有未完成任务记录。确定移除吗？", "“{name}” has an unfinished local task record. Remove it?", name=task.name)
            if not ask_confirm(
                self, tr("移除任务", "Remove task"), msg,
                confirm_text=tr("移除", "Remove"), cancel_text=tr("保留", "Keep"),
            ):
                return
            try:
                self.repo.delete_job(task.job_id)
            except CheckpointError as exc:
                show_warning(self, tr("移除失败", "Remove failed"), tr("无法删除任务检查点：{error}", "Could not delete task checkpoints: {error}", error=exc))
                return
        self.tasks = [t for t in self.tasks if t.task_id != task.task_id]
        self._remove_card(task.task_id)
        self._refresh_queue_ui()

    def _clear_queue(self) -> None:
        if self._processing or not self.tasks or self.repo is None:
            return
        has_checkpoints = any(t.job_id is not None and t.state != "done" for t in self.tasks)
        if has_checkpoints:
            msg = tr(
                "将移除全部 {count} 个任务，并删除未完成任务在本机的识别检查点；已经保存的字幕文件不会受到影响。\n\n确定清空吗？",
                "All {count} tasks will be removed and checkpoints for unfinished tasks will be deleted. Saved subtitle files are not affected.\n\nClear the list?",
                count=len(self.tasks),
            )
        else:
            msg = tr("从列表移除全部 {count} 个任务？已保存的字幕文件不会受到影响。", "Remove all {count} tasks from the list? Saved subtitle files are not affected.", count=len(self.tasks))
        if not ask_confirm(
            self, tr("清空列表", "Clear list"), msg,
            confirm_text=tr("清空", "Clear"), cancel_text=tr("取消", "Cancel"),
        ):
            return
        for task in list(self.tasks):
            if task.job_id is not None and task.state != "done":
                try:
                    self.repo.delete_job(task.job_id)
                except CheckpointError as exc:
                    show_warning(self, tr("清空未完成", "Clear incomplete"), tr("有任务检查点未能删除：{error}", "Some task checkpoints could not be deleted: {error}", error=exc))
                    break
            self._remove_card(task.task_id)
            self.tasks = [t for t in self.tasks if t.task_id != task.task_id]
        self._refresh_queue_ui()

    def _confirm_and_retry(self, task: UiTask) -> None:
        if self.repo is None or task.job_id is None:
            return
        try:
            chunks = self.repo.load_chunks(task.job_id)
        except CheckpointError as exc:
            show_warning(self, tr("确认失败", "Confirmation failed"), str(exc))
            return
        uncertain = [c for c in chunks if c.status == "uncertain"]
        seconds = sum(max(0, c.end_ms - c.start_ms) for c in uncertain) / 1000.0
        estimate = seconds / 3600.0 * constants.PRICE_PER_HOUR_YUAN
        estimate_text = (
            tr("约 ¥{cost:.2f}", "about ¥{cost:.2f}", cost=estimate)
            if estimate >= 0.005 else tr("不足 ¥0.01", "less than ¥0.01")
        )
        msg = tr(
            "「{name}」有 {count} 个片段结果未知（共约 {seconds:.1f} 秒音频）。\n\n上次请求已发出但没有保存到结果，服务端可能已受理并计费。\n重试会重新发送这 {count} 个片段，可能再次产生 {estimate} 的费用（按刊例价估算，最终以 DeepSeek 账单为准）。\n\n确认重试这些未知片段并继续吗？",
            "“{name}” has {count} chunks with unknown results (about {seconds:.1f} seconds of audio).\n\nThe previous request was sent but no result was saved, so the server may have processed and billed it.\nRetrying will resend these {count} chunks and may incur another {estimate} (estimated from list price; DeepSeek's bill is authoritative).\n\nRetry these unknown chunks and continue?",
            name=task.name, count=len(uncertain), seconds=seconds, estimate=estimate_text,
        )
        if not ask_confirm(
            self, tr("确认重试未知片段", "Confirm retry of unknown chunks"), msg,
            confirm_text=tr("重试未知片段并继续", "Retry unknown chunks and continue"),
            cancel_text=tr("暂不重试", "Do not retry now"),
        ):
            return
        try:
            n = self.repo.confirm_uncertain_retry(task.job_id)
        except CheckpointError as exc:
            show_warning(self, tr("确认失败", "Confirmation failed"), str(exc))
            return
        if n <= 0:
            self._show_toast(tr("没有待确认的片段", "No chunks need confirmation"))
            return
        task.state = "paused"
        task.error = ""
        self._new_task_card_state(task)
        self._refresh_queue_ui()
        self._start_processing([task.task_id])

    def _task_srt_path(self, task: UiTask) -> str | None:
        if task.outcome is not None and task.outcome.srt_path:
            return task.outcome.srt_path
        if self.repo is not None and task.job_id is not None:
            try:
                for a in self.repo.load_artifacts(task.job_id):
                    if a.kind == "srt" and a.state == "done":
                        return a.planned_path
            except CheckpointError:
                return None
        return None

    def _open_task_file(self, task: UiTask, *, prefer: str = "srt") -> None:
        path = self._task_srt_path(task)
        if not path:
            self._show_toast(tr("还没有可打开的字幕文件", "No subtitle file is available to open yet"))
            return
        p = Path(path)
        if not p.is_file():
            self._show_toast(tr("字幕文件已不存在，可能被移动或删除了", "The subtitle file no longer exists; it may have been moved or deleted"))
            return
        if not QDesktopServices.openUrl(QUrl.fromLocalFile(str(p))):
            self._show_toast(tr("无法打开字幕文件，请检查默认程序设置", "Could not open the subtitle file; check your default application settings"))

    def _open_subtitle_editor(self, task: UiTask) -> None:
        srt_path = self._task_srt_path(task)
        if not srt_path:
            self._show_toast(tr("还没有可编辑的字幕文件", "No subtitle file is available to edit yet"))
            return
        path = Path(srt_path)
        if not path.is_file():
            self._show_toast(tr("字幕文件已不存在，可能被移动或删除了", "The subtitle file no longer exists; it may have been moved or deleted"))
            return
        txt_candidate = path.with_suffix(".txt")
        try:
            dialog = SubtitleEditorDialog(
                self,
                srt_path=path,
                media_path=task.path,
                is_video=task.is_video,
                duration_ms=task.duration_ms or 0,
                txt_path=txt_candidate if txt_candidate.is_file() else None,
                max_line_chars=self.store.load().max_line_chars,
                media_tools=self.tools,
            )
        except (SubtitleEditError, OSError) as exc:
            show_warning(self, tr("无法打开字幕编辑器", "Could not open subtitle editor"), tr("读取字幕文件失败：\n{error}", "Could not read the subtitle file:\n{error}", error=exc))
            return
        dialog.exec()
        saved = dialog.was_saved
        count = dialog.saved_count
        dialog.deleteLater()
        if saved:
            task.cue_count = count
            if task.outcome is not None:
                task.outcome = replace(task.outcome, cue_count=count)
            self._record_recent(task, path, count, mode="recognition")
            self._new_task_card_state(task)
            self._refresh_queue_ui()
            self._show_toast(tr("字幕已保存，共 {count} 条", "Subtitles saved: {count} cues", count=count))

    def _open_manual_subtitle_editor(self, task: UiTask) -> None:
        """普通视频不调用 ASR，直接从空字幕开始手动打字幕。"""
        if task.state != "waiting" or task.job_id is not None:
            self._show_toast(tr("当前任务已开始识别，不能切换到手动模式", "Recognition has already started for this task, so manual mode cannot be used"))
            return
        settings = self.store.load()
        if settings.output_mode == "custom" and settings.output_dir:
            out_dir = Path(settings.output_dir).expanduser().resolve()
        else:
            out_dir = Path(task.path).resolve().parent
        try:
            out_dir.mkdir(parents=True, exist_ok=True)
            reserved = self.repo.reserved_output_paths() if self.repo is not None else set()
            paths = _allocate_output_paths(
                out_dir, Path(task.path).stem, bool(settings.save_txt), reserved=reserved
            )
        except (OSError, PipelineError) as exc:
            show_warning(self, tr("无法开始手动打字幕", "Could not start manual subtitling"), tr("无法准备输出路径：\n{error}", "Could not prepare output paths:\n{error}", error=exc))
            return
        srt_path = paths["srt"]
        txt_path = paths["txt"]
        try:
            dialog = SubtitleEditorDialog(
                self,
                srt_path=srt_path,
                media_path=task.path,
                is_video=task.is_video,
                duration_ms=task.duration_ms or 0,
                txt_path=txt_path,
                create_txt=True,
                sync_txt_default=bool(settings.save_txt),
                max_line_chars=settings.max_line_chars,
                media_tools=self.tools,
            )
        except (SubtitleEditError, OSError) as exc:
            show_warning(self, tr("无法打开字幕编辑器", "Could not open subtitle editor"), str(exc))
            return
        dialog.exec()
        saved = dialog.was_saved
        count = dialog.saved_count
        dialog.deleteLater()
        if not saved or count <= 0:
            return
        task.state = "done"
        task.progress = 1.0
        task.error = ""
        task.cue_count = count
        task.outcome = PipelineOutcome(
            job_id=task.task_id, status="done",
            srt_path=str(srt_path),
            txt_path=str(txt_path) if txt_path.is_file() else None,
            cue_count=count, chunk_count=0, total_chunks=0,
            audio_duration_ms=task.duration_ms or 0, completed_chunks=0,
        )
        self._record_recent(task, srt_path, count, mode="manual")
        self._new_task_card_state(task)
        self._refresh_queue_ui()
        self._show_toast(tr("手动字幕已保存，共 {count} 条", "Manual subtitles saved: {count} cues", count=count))

    def _open_task_folder(self, task: UiTask) -> None:
        srt_path = self._task_srt_path(task)
        folder = Path(srt_path).parent if srt_path else Path(task.path).parent
        if not folder.is_dir():
            self._show_toast(tr("文件夹已不存在", "The folder no longer exists"))
            return
        if not QDesktopServices.openUrl(QUrl.fromLocalFile(str(folder))):
            self._show_toast(tr("无法打开文件夹", "Could not open the folder"))

    # ------------------------------------------------------------ window events
    def resizeEvent(self, event: QResizeEvent) -> None:  # noqa: N802
        super().resizeEvent(event)
        if self._toast is not None:
            self._toast.reposition()

    def showEvent(self, event: QShowEvent) -> None:  # noqa: N802
        super().showEvent(event)
        if self._pending_toast:
            message = self._pending_toast
            self._pending_toast = None
            QTimer.singleShot(500, lambda: self._show_toast(message, 4200))

    def closeEvent(self, event: QCloseEvent) -> None:  # noqa: N802
        if self._processing and self._worker is not None:
            if not self._closing:
                if ask_confirm(
                    self, tr("仍在识别", "Recognition in progress"),
                    tr(
                        "任务正在识别中。现在退出会停止任务并保留已完成片段，下次可以继续。\n\n确定停止并退出吗？",
                        "Recognition is still running. Exiting now stops the task and keeps finished chunks so you can continue later.\n\nStop and exit?",
                    ),
                    confirm_text=tr("停止并退出", "Stop and exit"), cancel_text=tr("继续识别", "Keep recognizing"),
                ):
                    self._closing = True
                    self._request_stop()
                event.ignore()
            else:
                event.ignore()
            return
        event.accept()
