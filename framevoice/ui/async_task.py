"""编辑器后台任务线程：把烧录、剪辑、翻译移出 GUI 线程，并转发进度/取消。"""

from __future__ import annotations

import threading
from typing import Any, Callable

from PySide6.QtCore import QThread, Signal

from ..common.security import redact_text
from ..core.media import MediaCancelled
from ..core.translation import TranslationCancelled


class BackgroundTask(QThread):
    progressChanged = Signal(int)
    succeeded = Signal(object)
    failed = Signal(str)
    cancelled = Signal()
    cacheUpdated = Signal(object)

    def __init__(
        self,
        job: Callable[["BackgroundTask", threading.Event, Callable[[int], None]], Any],
        parent=None,
    ):
        super().__init__(parent)
        self._job = job
        self.cancel_event = threading.Event()

    def _report_progress(self, value: int | float) -> None:
        if not self.cancel_event.is_set():
            self.progressChanged.emit(max(0, min(100, int(round(float(value))))))

    def run(self) -> None:  # noqa: D401
        try:
            result = self._job(self, self.cancel_event, self._report_progress)
        except (MediaCancelled, TranslationCancelled):
            self.cancelled.emit()
        except Exception as exc:
            detail = redact_text(str(exc) or type(exc).__name__, limit=400)
            self.failed.emit(detail)
        else:
            self.succeeded.emit(result)

    def cancel(self) -> None:
        self.cancel_event.set()
