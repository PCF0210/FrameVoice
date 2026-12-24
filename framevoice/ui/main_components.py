"""主窗口的任务数据模型、背景控件与识别 worker 线程。"""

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
