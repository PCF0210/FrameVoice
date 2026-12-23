"""字幕编辑器的虚拟化表格模型（QAbstractTableModel + QTableView）。"""

from __future__ import annotations

from PySide6.QtCore import QAbstractTableModel, QModelIndex, Qt
from PySide6.QtGui import QBrush, QColor
from PySide6.QtWidgets import QTableView

from ..core.subtitle_edit import format_timecode
from ..common.i18n import localize_issue_message, tr

_HEADERS = ("#", "开始", "结束", "字幕文本", "检查")


def _localized_headers() -> tuple[str, ...]:
    return (
        "#",
        tr("开始", "Start"),
        tr("结束", "End"),
        tr("字幕文本", "Subtitle text"),
        tr("检查", "Check"),
    )


class SubtitleTableModel(QAbstractTableModel):
    def __init__(self, editor, parent=None):
        super().__init__(parent)
        self._editor = editor
        self._filtered_rows: list[int] | None = None
        self._filtered_positions: dict[int, int] | None = None

    def source_row(self, view_row: int) -> int:
        if self._filtered_rows is None:
            return view_row
        return self._filtered_rows[view_row] if 0 <= view_row < len(self._filtered_rows) else -1

    def view_row(self, source_row: int) -> int:
        if self._filtered_rows is None:
            return source_row
        return self._filtered_positions.get(source_row, -1) if self._filtered_positions is not None else -1

    def rowCount(self, parent: QModelIndex = QModelIndex()) -> int:
        if parent.isValid():
            return 0
        return len(self._filtered_rows) if self._filtered_rows is not None else len(self._editor.cues)

    def columnCount(self, parent: QModelIndex = QModelIndex()) -> int:
        return 0 if parent.isValid() else len(_HEADERS)

    def headerData(self, section: int, orientation: Qt.Orientation, role: int = Qt.ItemDataRole.DisplayRole):
        if role == Qt.ItemDataRole.DisplayRole and orientation == Qt.Orientation.Horizontal:
            headers = _localized_headers()
            return headers[section] if 0 <= section < len(headers) else None
        return None

    def flags(self, index: QModelIndex):
        if not index.isValid():
            return Qt.ItemFlag.NoItemFlags
        flags = Qt.ItemFlag.ItemIsEnabled | Qt.ItemFlag.ItemIsSelectable
        if index.column() in (1, 2):
            flags |= Qt.ItemFlag.ItemIsEditable
        return flags

    def _issues(self, row: int):
        issues = getattr(self._editor, "_quality_issues", [])
        return issues[row] if 0 <= row < len(issues) else ()

    def data(self, index: QModelIndex, role: int = Qt.ItemDataRole.DisplayRole):
        row = self.source_row(index.row())
        if not index.isValid() or not (0 <= row < len(self._editor.cues)):
            return None
        col = index.column()
        cue = self._editor.cues[row]
        if role in (Qt.ItemDataRole.DisplayRole, Qt.ItemDataRole.EditRole):
            if col == 0:
                return str(row + 1)
            if col == 1:
                return format_timecode(cue.start_ms)
            if col == 2:
                return format_timecode(cue.end_ms)
            if col == 3:
                return cue.text.replace("\n", " / ")
            if col == 4:
                issues = self._issues(row)
                errors = sum(1 for i in issues if i.severity == "error")
                warnings = len(issues) - errors
                if errors:
                    return f"✕ {errors}"
                if warnings:
                    return f"⚠ {warnings}"
                return "✓"
        elif role == Qt.ItemDataRole.ToolTipRole:
            if col == 3:
                return cue.text
            if col == 4:
                issues = self._issues(row)
                return "\n".join(localize_issue_message(i) for i in issues) or tr("格式正常", "Format OK")
        elif role == Qt.ItemDataRole.ForegroundRole:
            if col == 0:
                return QBrush(QColor("#8FB0A1"))
            if col == 4:
                issues = self._issues(row)
                if any(i.severity == "error" for i in issues):
                    return QBrush(QColor("#FF9A94"))
                if issues:
                    return QBrush(QColor("#F6C16B"))
                return QBrush(QColor("#84E8B8"))
        elif role == Qt.ItemDataRole.BackgroundRole:
            if row == getattr(self._editor, "_active_index", -1):
                return QBrush(QColor("#18362D"))
            return QBrush()
        elif role == Qt.ItemDataRole.TextAlignmentRole:
            if col in (0, 4):
                return int(Qt.AlignmentFlag.AlignCenter)
            return int(Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignLeft)
        return None

    def setData(self, index: QModelIndex, value, role: int = Qt.ItemDataRole.EditRole) -> bool:
        if role != Qt.ItemDataRole.EditRole or not index.isValid() or index.column() not in (1, 2):
            return False
        row = self.source_row(index.row())
        return bool(self._editor._apply_time_edit(row, index.column(), str(value)))

    def set_filtered_rows(self, rows: list[int] | None) -> None:
        if rows is not None:
            rows = sorted({int(r) for r in rows if 0 <= int(r) < len(self._editor.cues)})
        self._filtered_rows = rows
        self._filtered_positions = (
            {source_row: view_row for view_row, source_row in enumerate(rows)}
            if rows is not None
            else None
        )
        self.beginResetModel()
        self.endResetModel()

    def refresh_all(self) -> None:
        if self._filtered_rows is not None:
            self._filtered_rows = [r for r in self._filtered_rows if 0 <= r < len(self._editor.cues)]
            self._filtered_positions = {
                source_row: view_row for view_row, source_row in enumerate(self._filtered_rows)
            }
        self.beginResetModel()
        self.endResetModel()

    def refresh_row(self, row: int) -> None:
        if 0 <= row < len(self._editor.cues):
            view = self.view_row(row)
            if view < 0:
                return
            self.dataChanged.emit(
                self.index(view, 0), self.index(view, len(_HEADERS) - 1),
                [Qt.ItemDataRole.DisplayRole, Qt.ItemDataRole.EditRole, Qt.ItemDataRole.ToolTipRole,
                 Qt.ItemDataRole.ForegroundRole, Qt.ItemDataRole.BackgroundRole],
            )

    def refresh_quality(self) -> None:
        if not self._editor.cues:
            return
        if self.rowCount() <= 0:
            return
        self.dataChanged.emit(
            self.index(0, 4), self.index(self.rowCount() - 1, 4),
            [Qt.ItemDataRole.DisplayRole, Qt.ItemDataRole.ToolTipRole, Qt.ItemDataRole.ForegroundRole],
        )

    def refresh_background(self, *rows: int) -> None:
        for row in {r for r in rows if 0 <= r < len(self._editor.cues)}:
            view = self.view_row(row)
            if view < 0:
                continue
            self.dataChanged.emit(
                self.index(view, 0), self.index(view, len(_HEADERS) - 1),
                [Qt.ItemDataRole.BackgroundRole],
            )


class _CellProxy:
    """测试与旧代码兼容的轻量单元格代理，不创建任何 QTableWidgetItem。"""

    def __init__(self, view: "SubtitleTableView", row: int, col: int):
        self._view = view
        self._row = row
        self._col = col

    def text(self) -> str:
        value = self._view.model().data(self._view.model().index(self._row, self._col), Qt.ItemDataRole.DisplayRole)
        return "" if value is None else str(value)

    def setText(self, text: str) -> None:
        self._view.model().setData(self._view.model().index(self._row, self._col), str(text), Qt.ItemDataRole.EditRole)

    def toolTip(self) -> str:
        value = self._view.model().data(self._view.model().index(self._row, self._col), Qt.ItemDataRole.ToolTipRole)
        return "" if value is None else str(value)

    def background(self) -> QBrush:
        value = self._view.model().data(self._view.model().index(self._row, self._col), Qt.ItemDataRole.BackgroundRole)
        return value if isinstance(value, QBrush) else QBrush()


class SubtitleTableView(QTableView):
    """虚拟化 QTableView，仅保留轻量 item(row,col) 兼容代理。"""

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setObjectName("subtitleTable")

    def item(self, row: int, col: int) -> _CellProxy:
        return _CellProxy(self, row, col)

    def rowCount(self) -> int:
        return self.model().rowCount() if self.model() is not None else 0

    def columnCount(self) -> int:
        return self.model().columnCount() if self.model() is not None else 0
