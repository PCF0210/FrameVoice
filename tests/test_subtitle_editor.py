from __future__ import annotations

from pathlib import Path

import pytest
from PySide6.QtCore import QPoint, Qt
from PySide6.QtGui import QTextCursor
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication

from framevoice.core.subtitle_edit import parse_srt, save_srt_file
from framevoice.core.subtitles import Cue
from framevoice.ui.subtitle_editor import SubtitleEditorDialog
from framevoice.ui.theme import apply_application_theme


@pytest.fixture(scope="module")
def editor_qapp():
    app = QApplication.instance() or QApplication([])
    apply_application_theme(app)
    yield app


def make_editor(work_tmp, cues, *, duration_ms=8000, with_txt=True):
    srt = work_tmp / "edit.srt"
    txt = work_tmp / "edit.txt"
    srt.write_text("", encoding="utf-8")
    save_srt_file(srt, cues)
    if with_txt:
        txt.write_text("old", encoding="utf-8")
    dialog = SubtitleEditorDialog(
        None,
        srt_path=srt,
        media_path=work_tmp / "audio.mp3",
        is_video=False,
        duration_ms=duration_ms,
        txt_path=txt if with_txt else None,
        enable_media=False,
    )
    dialog.show()
    QTest.qWait(30)
    return dialog, srt, txt


def test_editor_text_time_undo_find_replace_and_save(work_tmp, editor_qapp):
    cues = [Cue(0, 2000, "今天天气不错。"), Cue(2000, 5000, "Hello world")]
    dialog, srt, txt = make_editor(work_tmp, cues)
    try:
        assert dialog.table.rowCount() == 2
        assert dialog.table.item(0, 1).text() == "00:00:00,000"
        assert dialog.table.item(1, 2).text() == "00:00:05,000"
        assert not dialog.btn_save.isEnabled()

        # 选中行 -> 文本编辑实时同步到模型和列表
        dialog._select_row(0)
        QTest.qWait(10)
        dialog.text_edit.setPlainText("今天天气真不错。\n适合出门。")
        assert dialog.cues[0].text == "今天天气真不错。\n适合出门。"
        assert dialog.table.item(0, 3).text() == "今天天气真不错。 / 适合出门。"
        assert dialog._dirty and dialog.btn_save.isEnabled() and dialog.btn_undo.isEnabled()

        # 撤销 / 重做
        dialog._undo()
        assert dialog.cues[0].text == cues[0].text
        dialog._redo()
        assert dialog.cues[0].text == "今天天气真不错。\n适合出门。"

        # 修改时间码
        dialog.table.item(0, 2).setText("00:00:01,500")
        QTest.qWait(20)
        assert dialog.cues[0].end_ms == 1500
        assert dialog.text_edit.toPlainText() == "今天天气真不错。\n适合出门。"

        # 非法时间（与下一条重叠）应被拒绝并恢复原值
        dialog.table.item(0, 2).setText("00:00:03,000")
        QTest.qWait(30)
        assert dialog.cues[0].end_ms == 1500
        assert dialog.table.item(0, 2).text() == "00:00:01,500"
        assert "无效" in dialog.status_label.text()

        # 查找与全部替换
        assert dialog._find_next("Hello")
        assert dialog._selected_index() == 1
        assert dialog._replace_all("Hello", "Hi") == 1
        assert dialog.cues[1].text == "Hi world"
        assert dialog._replace_all("不存在的词", "x") == 0

        # 保存 SRT 与已存在的 TXT；保存后可继续编辑
        assert dialog._save() is True
        assert dialog.was_saved and dialog.saved_count == 2
        saved = parse_srt(srt.read_text(encoding="utf-8"))
        assert saved == dialog.cues
        assert "今天天气真不错。" in txt.read_text(encoding="utf-8")
        assert "Hi world" in txt.read_text(encoding="utf-8")
        assert not dialog._dirty and not dialog.btn_save.isEnabled()
        dialog.text_edit.setPlainText("再次修改")
        assert dialog._dirty and dialog.btn_save.isEnabled()
    finally:
        dialog._saved_cues = tuple(dialog.cues)
        dialog._dirty = False
        dialog.close()
        dialog.deleteLater()
        QTest.qWait(20)


def test_editor_add_delete_split_merge(work_tmp, editor_qapp):
    cues = [Cue(0, 2000, "今天天气不错，我们出去走走吧。")]
    dialog, _srt, _txt = make_editor(work_tmp, cues, duration_ms=9000)
    try:
        dialog._select_row(0)
        # 在 1 秒处拆分
        dialog._seek_to(1000)
        assert dialog.btn_split.isEnabled()
        dialog._split_selected_cue()
        assert len(dialog.cues) == 2
        assert [(c.start_ms, c.end_ms) for c in dialog.cues] == [(0, 1000), (1000, 2000)]
        assert dialog.cues[0].text + dialog.cues[1].text == cues[0].text
        # 合并回去
        dialog._select_row(0)
        dialog._merge_with_next()
        assert len(dialog.cues) == 1
        assert dialog.cues[0].text == cues[0].text
        assert (dialog.cues[0].start_ms, dialog.cues[0].end_ms) == (0, 2000)

        # 在 3 秒处插入新字幕（后面没有字幕，时长到视频末尾）
        dialog._seek_to(3000)
        dialog._add_cue()
        assert len(dialog.cues) == 2
        assert dialog.cues[1] == Cue(3000, 5000, "新字幕")
        assert dialog._selected_index() == 1
        # 删除新字幕
        dialog._delete_cue()
        assert len(dialog.cues) == 1
        # 撤销删除
        dialog._undo()
        assert len(dialog.cues) == 2
    finally:
        dialog._saved_cues = tuple(dialog.cues)
        dialog._dirty = False
        dialog.close()
        dialog.deleteLater()
        QTest.qWait(20)


def test_editor_timeline_and_row_selection_stay_synchronized(work_tmp, editor_qapp):
    cues = [Cue(0, 1000, "第一条"), Cue(3000, 5000, "第二条"), Cue(6000, 7000, "第三条")]
    dialog, _srt, _txt = make_editor(work_tmp, cues, duration_ms=8000)
    try:
        dialog._seek_to(3500)
        QTest.qWait(10)
        assert dialog.timeline._position_ms == 3500
        assert dialog._active_index == 1
        assert "00:00:03,500" in dialog.time_label.text()
        assert dialog.table.item(1, 0).background().color().name() == "#18362d"
        assert dialog.table.item(0, 0).background().style() == Qt.BrushStyle.NoBrush or dialog.table.item(0, 0).background().color().alpha() == 0

        # 点击表格行跳转视频位置并更新活动字幕
        dialog._on_table_cell_clicked(2, 1)
        assert dialog._position_ms == 6000
        assert dialog._active_index == 2
        assert dialog.timeline._position_ms == 6000
        assert dialog._selected_index() == 2

        # 点击时间轴空白/字幕块位置：跳转并定位到该处字幕
        dialog.timeline.resize(520, 66)
        x = int(dialog.timeline._x_for_ms(4000))
        QTest.mouseClick(dialog.timeline, Qt.MouseButton.LeftButton, pos=QPoint(x, 28))
        QTest.qWait(10)
        assert abs(dialog._position_ms - 4000) < 140
        assert dialog._active_index == 1
        assert dialog._selected_index() == 1
        assert dialog.timeline._selected_index == 1

        # 拆分按钮仅在播放头处于选中字幕内部且文本足够时启用
        dialog._select_row(1)
        dialog._seek_to(4000)
        assert dialog.btn_split.isEnabled()
        dialog._seek_to(5000)
        assert not dialog.btn_split.isEnabled()
    finally:
        dialog._saved_cues = tuple(dialog.cues)
        dialog._dirty = False
        dialog.close()
        dialog.deleteLater()
        QTest.qWait(20)


def test_editor_enter_in_text_box_splits_cue_at_cursor(work_tmp, editor_qapp):
    cues = [Cue(0, 4000, "今天天气不错，我们出去走走吧。")]
    dialog, _srt, _txt = make_editor(work_tmp, cues, duration_ms=8000)
    try:
        dialog._select_row(0)
        # 播放头在所选字幕内部：按播放头时刻分割
        dialog._seek_to(3000)
        cursor = dialog.text_edit.textCursor()
        cursor.setPosition(cues[0].text.index("我们"))
        dialog.text_edit.setTextCursor(cursor)
        dialog.text_edit.setFocus()
        QTest.qWait(10)
        QTest.keyClick(dialog.text_edit, Qt.Key.Key_Return)
        assert len(dialog.cues) == 2
        assert dialog.cues == [
            Cue(0, 3000, "今天天气不错，"),
            Cue(3000, 4000, "我们出去走走吧。"),
        ]
        # 自动选中新拆出的后一条字幕，光标停在开头，方便继续编辑
        assert dialog._selected_index() == 1
        assert dialog.text_edit.toPlainText() == "我们出去走走吧。"
        assert dialog.text_edit.textCursor().position() == 0
        assert dialog._dirty and dialog._undo_stack
        assert "已按 Enter 拆分" in dialog.status_label.text()

        # Shift+Enter 仍然是普通换行，不再继续拆分
        cursor = dialog.text_edit.textCursor()
        cursor.movePosition(QTextCursor.MoveOperation.End)
        dialog.text_edit.setTextCursor(cursor)
        QTest.keyClick(
            dialog.text_edit, Qt.Key.Key_Return, Qt.KeyboardModifier.ShiftModifier
        )
        assert len(dialog.cues) == 2
        assert "\n" in dialog.text_edit.toPlainText()
        assert dialog.cues[1].text == dialog.text_edit.toPlainText()

        # 光标在文本末尾时按 Enter 不产生空字幕，并提示正确用法
        dialog._select_row(0)
        dialog._seek_to(1000)
        cursor = dialog.text_edit.textCursor()
        cursor.movePosition(QTextCursor.MoveOperation.End)
        dialog.text_edit.setTextCursor(cursor)
        QTest.keyClick(dialog.text_edit, Qt.Key.Key_Return)
        assert len(dialog.cues) == 2
        assert "无法拆分" in dialog.status_label.text()
        # 撤销回到拆分前状态
        dialog._undo()  # 撤销 Shift+Enter 换行
        dialog._undo()  # 撤销 Enter 拆分
        assert dialog.cues[0].text == cues[0].text
    finally:
        dialog._saved_cues = tuple(dialog.cues)
        dialog._dirty = False
        dialog.close()
        dialog.deleteLater()
        QTest.qWait(20)


def test_editor_enter_without_playhead_inside_uses_text_ratio(work_tmp, editor_qapp):
    cues = [Cue(0, 4000, "abcd efgh")]
    dialog, _srt, _txt = make_editor(work_tmp, cues, duration_ms=8000)
    try:
        dialog._select_row(0)
        dialog._seek_to(0)  # 不在字幕内部 -> 使用文字比例
        cursor = dialog.text_edit.textCursor()
        cursor.setPosition(5)
        dialog.text_edit.setTextCursor(cursor)
        QTest.keyClick(dialog.text_edit, Qt.Key.Key_Return)
        assert [(c.start_ms, c.end_ms, c.text) for c in dialog.cues] == [
            (0, 2000, "abcd"),
            (2000, 4000, "efgh"),
        ]
        assert dialog._selected_index() == 1
        assert "文字比例估算" in dialog.status_label.text()
    finally:
        dialog._saved_cues = tuple(dialog.cues)
        dialog._dirty = False
        dialog.close()
        dialog.deleteLater()
        QTest.qWait(20)
