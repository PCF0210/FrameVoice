from __future__ import annotations

import time
from pathlib import Path

import pytest
from PySide6.QtCore import QEvent, QPoint, QPointF, Qt
from PySide6.QtGui import QMouseEvent, QTextCursor
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication, QDialog, QTableView, QTableWidget

from framevoice.core.subtitle_edit import draft_file_path, parse_srt, save_srt_file
from framevoice.core.media import EnergyEnvelope
from framevoice.core.subtitles import Cue
from framevoice.ui.subtitle_editor import ExportDialog, SubtitleEditorDialog
from framevoice.ui.video_clip_dialog import VideoClipDialog
from framevoice.ui.theme import apply_application_theme


@pytest.fixture(scope="module")
def editor_qapp():
    app = QApplication.instance() or QApplication([])
    apply_application_theme(app)
    yield app


def make_editor(
    work_tmp, cues, *, duration_ms=8000, with_txt=True,
    autosave_interval_ms=60000, draft_restore=None, max_line_chars=16,
):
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
        max_line_chars=max_line_chars,
        draft_dir=work_tmp / "drafts",
        autosave_interval_ms=autosave_interval_ms,
        draft_restore=draft_restore,
    )
    dialog.show()
    QTest.qWait(30)
    return dialog, srt, txt


def wait_editor_task(dialog, timeout: float = 10.0) -> None:
    deadline = time.monotonic() + timeout
    while dialog._background_task is not None and time.monotonic() < deadline:
        QTest.qWait(15)
    QTest.qWait(20)
    assert dialog._background_task is None, "editor background task did not finish"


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
        dialog._select_row(2, scroll=False)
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


def test_editor_waveform_and_dragging_subtitle_boundary(work_tmp, editor_qapp):
    cues = [Cue(0, 1000, "第一条"), Cue(1500, 3000, "第二条"), Cue(3500, 5000, "第三条")]
    dialog, _srt, _txt = make_editor(work_tmp, cues, duration_ms=8000)
    try:
        levels = tuple(-70.0 + 50.0 * ((i % 40) / 39.0) for i in range(400))
        dialog.timeline.set_waveform(EnergyEnvelope(frame_ms=20, db=levels))
        assert len(dialog.timeline._wave_amp) == len(levels)
        assert len(dialog.timeline._wave_levels) >= 2
        assert 0.0 <= min(dialog.timeline._wave_amp) <= max(dialog.timeline._wave_amp) <= 1.0
        dialog.timeline.resize(520, 112)
        QTest.qWait(20)
        # 强制触发一次带波形的绘制，随后移动播放头应复用 QPixmap 缓存
        assert not dialog.timeline.grab().isNull()
        builds = dialog.timeline._wave_cache_builds
        dialog.timeline.set_position(1200)
        assert not dialog.timeline.grab().isNull()
        assert dialog.timeline._wave_cache_builds == builds
        # 缩放改变视窗，静态波形层需要重建一次
        dialog.timeline.zoom_by(2.0, anchor_ms=1200)
        assert not dialog.timeline.grab().isNull()
        assert dialog.timeline._wave_cache_builds == builds + 1
        dialog.timeline.reset_zoom()
        assert not dialog.timeline.grab().isNull()
        assert dialog.timeline._wave_cache_builds == builds + 2

        dialog._select_row(1)
        dialog.timeline.resize(520, 112)
        QTest.qWait(20)
        x_end = int(round(dialog.timeline._x_for_ms(3000)))
        QTest.mousePress(dialog.timeline, Qt.MouseButton.LeftButton, pos=QPoint(x_end, 85))
        assert dialog.timeline._drag_index == 1
        assert dialog.timeline._drag_edge == "end"
        x_new = int(round(dialog.timeline._x_for_ms(2700)))
        move = QMouseEvent(
            QEvent.Type.MouseMove, QPointF(x_new, 85), QPointF(x_new, 85),
            Qt.MouseButton.NoButton, Qt.MouseButton.LeftButton, Qt.KeyboardModifier.NoModifier,
        )
        # 发送带左键按下的移动事件，模拟拖动结束边界
        QApplication.sendEvent(dialog.timeline, move)
        assert "正在拖动第 2 条字幕边界" in dialog.status_label.text()
        expected_end = dialog.timeline._ms_for_x(x_new)
        # 释放提交修改
        QTest.mouseRelease(dialog.timeline, Qt.MouseButton.LeftButton, pos=QPoint(x_new, 85))
        QTest.qWait(20)
        assert dialog.cues[1].end_ms == expected_end
        assert dialog.cues[1].start_ms == 1500 and dialog.cues[1].text == "第二条"
        assert dialog._dirty and dialog._selected_index() == 1
        assert "已调整第 2 条字幕" in dialog.status_label.text()
        dialog._undo()
        assert dialog.cues[1].end_ms == 3000
    finally:
        dialog._saved_cues = tuple(dialog.cues)
        dialog._dirty = False
        dialog.close()
        dialog.deleteLater()
        QTest.qWait(20)


def test_editor_timeline_zoom_controls_and_horizontal_scroll(work_tmp, editor_qapp):
    cues = [Cue(1000, 3000, "第一段较长字幕内容"), Cue(4000, 6000, "第二段较长字幕内容")]
    dialog, _srt, _txt = make_editor(work_tmp, cues, duration_ms=8000)
    try:
        QTest.qWait(20)
        assert dialog.timeline._zoom == 1.0
        assert (dialog.timeline._view_start_ms, dialog.timeline._view_end_ms) == (0, 8000)
        assert "全长" in dialog.zoom_label.text()
        assert dialog.zoom_slider.value() == 0
        assert not dialog.timeline_scroll.isEnabled()
        dialog._seek_to(4000)
        dialog.zoom_slider.setValue(18)
        zoom_a = 256.0 ** 0.18
        assert abs(dialog.timeline._zoom - zoom_a) < 1e-6
        assert dialog.timeline._view_end_ms - dialog.timeline._view_start_ms < 8000
        assert dialog.timeline._view_start_ms <= 4000 <= dialog.timeline._view_end_ms
        assert f"{zoom_a:.1f}×" in dialog.zoom_label.text()
        assert dialog.timeline_scroll.isEnabled()
        dialog.zoom_slider.setValue(32)
        span = dialog.timeline._view_end_ms - dialog.timeline._view_start_ms
        assert span < 4000
        # 放大后同样 10ms 对应更多像素，方便精细拖动边界
        px_10ms = dialog.timeline._x_for_ms(4010) - dialog.timeline._x_for_ms(4000)
        assert px_10ms > max(1.0, dialog.timeline.width() / 8000 * 10)
        # 横向滚动条平移视窗
        dialog.timeline_scroll.setValue(1200)
        assert dialog.timeline._view_start_ms == 1200
        # 适应全长恢复
        dialog.btn_zoom_fit.click()
        assert dialog.zoom_slider.value() == 0
        assert dialog.timeline._zoom == 1.0
        assert (dialog.timeline._view_start_ms, dialog.timeline._view_end_ms) == (0, 8000)
        assert "全长" in dialog.zoom_label.text()
        assert not dialog.timeline_scroll.isEnabled()
    finally:
        dialog._saved_cues = tuple(dialog.cues)
        dialog._dirty = False
        dialog.close()
        dialog.deleteLater()
        QTest.qWait(20)


def test_editor_quality_check_updates_in_real_time(work_tmp, editor_qapp):
    cues = [Cue(0, 2000, "正常字幕。")]
    dialog, _srt, _txt = make_editor(work_tmp, cues, max_line_chars=5)
    try:
        assert dialog.table.item(0, 4).text() == "✓"
        assert "全部通过" in dialog.quality_label.text()
        assert "格式正常" in dialog.issue_label.text()
        dialog._select_row(0)
        dialog.text_edit.setPlainText("快" * 30)
        assert dialog.table.item(0, 4).text().startswith("⚠")
        assert "警告" in dialog.quality_label.text()
        assert "阅读速度过快" in dialog.issue_label.text()
        # 清空文本立即显示错误
        dialog.text_edit.setPlainText("")
        assert dialog.table.item(0, 4).text().startswith("✕")
        assert "错误" in dialog.quality_label.text()
        assert "字幕文本为空" in dialog.issue_label.text()
        # 自定义行宽阈值同样实时生效
        dialog.text_edit.setPlainText("一二三四五六")
        assert dialog.table.item(0, 4).text().startswith("⚠")
    finally:
        dialog._saved_cues = tuple(dialog.cues)
        dialog._dirty = False
        dialog.close()
        dialog.deleteLater()
        QTest.qWait(20)


def test_editor_multi_select_and_batch_operations(work_tmp, editor_qapp):
    cues = [Cue(0, 1000, "a"), Cue(1500, 2500, "b"), Cue(3000, 4000, "c"), Cue(5000, 6000, "d")]
    dialog, _srt, _txt = make_editor(work_tmp, cues, duration_ms=8000)
    try:
        dialog._select_rows([1, 2])
        QTest.qWait(10)
        assert dialog._selected_rows() == [1, 2]
        assert dialog._selected_index() == -1
        assert not dialog.text_edit.isEnabled()
        assert dialog.btn_batch_left.isEnabled() and dialog.btn_extend.isEnabled()
        assert dialog.timeline._selected_set == {1, 2}

        dialog._batch_shift(50)
        assert dialog.cues[1] == Cue(1550, 2550, "b")
        assert dialog.cues[2] == Cue(3050, 4050, "c")
        assert dialog._selected_rows() == [1, 2]
        assert dialog._dirty and "后移 50 ms" in dialog.status_label.text()
        dialog._undo()
        assert dialog.cues == cues and dialog._selected_rows() == [1, 2]

        dialog._batch_resize(100)
        assert dialog.cues[1].end_ms == 2600 and dialog.cues[2].end_ms == 4100
        assert "延长 100 ms" in dialog.status_label.text()
        dialog._undo()
        assert dialog.cues == cues

        dialog._batch_delete()
        assert [c.text for c in dialog.cues] == ["a", "d"]
        assert "已删除所选 2 条字幕" in dialog.status_label.text()
        dialog._undo()
        assert dialog.cues == cues
    finally:
        dialog._saved_cues = tuple(dialog.cues)
        dialog._dirty = False
        dialog.close()
        dialog.deleteLater()
        QTest.qWait(20)


def test_editor_autosave_draft_and_recover_after_crash(work_tmp, editor_qapp):
    cues = [Cue(0, 2000, "原始文本")]
    dialog, srt, _txt = make_editor(work_tmp, cues, autosave_interval_ms=60000)
    try:
        dialog._select_row(0)
        dialog.text_edit.setPlainText("未保存的草稿修改")
        dialog._autosave_tick()
        draft_path = draft_file_path(work_tmp / "drafts", srt)
        assert draft_path.is_file()
        assert dialog._dirty
        # 模拟程序崩溃：不调用 close/cleanup，因此草稿不会被删除
        dialog._draft_timer.stop()
        dialog.hide()
        dialog.deleteLater()
        QTest.qWait(20)
        # 磁盘上的正式 SRT 还没有被修改
        assert parse_srt(srt.read_text(encoding="utf-8"))[0].text == "原始文本"
    finally:
        try:
            dialog._dirty = False
        except Exception:
            pass

    dialog2, srt2, _txt2 = make_editor(
        work_tmp, cues, autosave_interval_ms=60000, draft_restore=True,
    )
    try:
        assert srt2 == srt
        assert dialog2.cues[0].text == "未保存的草稿修改"
        assert dialog2._dirty and dialog2.btn_save.isEnabled()
        assert "已恢复上次未保存的草稿" in dialog2.status_label.text()
        assert dialog2._save() is True
        assert not draft_path.exists()
        assert parse_srt(srt.read_text(encoding="utf-8"))[0].text == "未保存的草稿修改"
    finally:
        dialog2._dirty = False
        dialog2.close()
        dialog2.deleteLater()
        QTest.qWait(20)


def test_editor_manual_new_file_save_and_import_srt(work_tmp, editor_qapp, monkeypatch):
    srt = work_tmp / "manual_new.srt"
    txt = work_tmp / "manual_new.txt"
    assert not srt.exists()
    dialog = SubtitleEditorDialog(
        None, srt_path=srt, media_path=work_tmp / "ordinary.mp4",
        is_video=True, duration_ms=8000, txt_path=txt,
        create_txt=True, sync_txt_default=True, enable_media=False,
        draft_dir=work_tmp / "drafts", autosave_interval_ms=60000,
    )
    dialog.show()
    QTest.qWait(30)
    try:
        assert dialog.table.rowCount() == 0
        assert dialog._is_new_file
        assert "还没有字幕" in dialog.status_label.text()
        # 空手动字幕不能保存成空文件
        assert dialog._save() is False and not srt.exists()
        assert "至少添加" in dialog.status_label.text()

        dialog._seek_to(1200)
        dialog._add_cue()
        dialog.text_edit.setPlainText("手动添加的第一条字幕")
        assert dialog._save() is True
        assert srt.is_file() and txt.is_file()
        assert parse_srt(srt.read_text(encoding="utf-8"))[0].text == "手动添加的第一条字幕"
        assert "手动添加的第一条字幕" in txt.read_text(encoding="utf-8")
        assert not dialog._is_new_file and not dialog._dirty

        # 导入已有 SRT 替换当前内容，可撤销/重做
        other = work_tmp / "other.srt"
        imported_cues = [Cue(0, 900, "导入第一条"), Cue(1000, 2200, "导入第二条")]
        save_srt_file(other, imported_cues)
        monkeypatch.setattr("framevoice.ui.subtitle_editor.ask_confirm", lambda *a, **k: True)
        assert dialog._import_subtitle_path(other) is True
        assert dialog.cues == imported_cues
        assert dialog._dirty and dialog.table.rowCount() == 2
        assert "已导入 2 条字幕" in dialog.status_label.text()
        dialog._undo()
        assert len(dialog.cues) == 1 and dialog.cues[0].text == "手动添加的第一条字幕"
        dialog._redo()
        assert dialog.cues == imported_cues
        # 取消导入确认时不改变当前字幕
        monkeypatch.setattr("framevoice.ui.subtitle_editor.ask_confirm", lambda *a, **k: False)
        assert dialog._import_subtitle_path(other) is False
        assert dialog.cues == imported_cues
    finally:
        dialog._saved_cues = tuple(dialog.cues)
        dialog._dirty = False
        dialog.close()
        dialog.deleteLater()
        QTest.qWait(20)


def test_editor_playback_assist_controls(work_tmp, editor_qapp):
    cues = [Cue(0, 1000, "第一条"), Cue(2000, 3000, "第二条"), Cue(4000, 5000, "第三条")]
    dialog, _srt, _txt = make_editor(work_tmp, cues, duration_ms=6000)
    try:
        assert dialog.speed_combo.currentText() == "1×"
        dialog.speed_combo.setCurrentText("1.5×")
        assert dialog.speed_combo.currentText() == "1.5×"
        dialog._seek_to(1000)
        dialog._step_frame(1)
        assert dialog._position_ms == 1033
        dialog._step_frame(-1)
        assert dialog._position_ms == 1000
        dialog._goto_adjacent_cue(1)
        assert dialog._position_ms == 2000
        dialog._goto_adjacent_cue(-1)
        assert dialog._position_ms == 0

        # 自动在选中字幕末尾暂停
        dialog._select_row(1)
        dialog._seek_to(2000)
        dialog.auto_pause_check.setChecked(True)
        assert dialog._auto_pause_end == 3000
        dialog._handle_playback_position(2500)
        assert dialog._position_ms == 2500
        dialog._handle_playback_position(3100)
        assert dialog._position_ms == 3000
        assert dialog._auto_pause_end == 0

        # 循环当前选中字幕
        dialog.auto_pause_check.setChecked(False)
        dialog._select_row(0)
        dialog.loop_check.setChecked(True)
        assert dialog._loop_index == 0 and dialog._position_ms == 0
        dialog._handle_playback_position(1200)
        assert dialog._position_ms == 0
        dialog._handle_playback_position(600)
        assert dialog._position_ms == 600
        dialog.loop_check.setChecked(False)
        assert dialog._loop_index == -1
        dialog.volume_slider.setValue(40)
    finally:
        dialog._saved_cues = tuple(dialog.cues)
        dialog._dirty = False
        dialog.close()
        dialog.deleteLater()
        QTest.qWait(20)


def test_editor_one_click_quality_fix_button(work_tmp, editor_qapp):
    cues = [
        Cue(0, 500, "，短句"),
        Cue(450, 2000, "正常字幕内容"),
        Cue(2100, 2200, "   "),
    ]
    initial = [Cue(0, 500, "初始"), Cue(600, 2000, "初始二"), Cue(2100, 2200, "初始三")]
    dialog, _srt, _txt = make_editor(work_tmp, initial, duration_ms=6000)
    try:
        dialog.cues = list(cues)
        dialog._saved_cues = tuple(dialog.cues)
        dialog._dirty = False
        dialog._refresh_table(selected=0)
        assert dialog.quality_label.property("tone") in {"warn", "danger"}
        assert dialog.btn_fix.isEnabled()
        dialog.btn_fix.click()
        QTest.qWait(20)
        assert "已自动修复" in dialog.status_label.text()
        assert dialog._dirty and dialog._undo_stack
        assert all(c.text.strip() for c in dialog.cues)
        assert all(not c.text.startswith("，") for c in dialog.cues)
        # 全部修复后撤销恢复原始内容
        dialog._undo()
        assert dialog.cues == cues
    finally:
        dialog._saved_cues = tuple(dialog.cues)
        dialog._dirty = False
        dialog.close()
        dialog.deleteLater()
        QTest.qWait(20)


def test_editor_export_dialog_and_all_formats(work_tmp, editor_qapp):
    cues = [Cue(0, 1500, "第一句字幕"), Cue(2000, 3600, "Second line")]
    dialog, srt, _txt = make_editor(work_tmp, cues)
    try:
        export_dialog = ExportDialog(dialog, srt)
        try:
            assert export_dialog.format_id() == "srt"
            assert export_dialog.output_path().suffix == ".srt"
            # 选择 ASS 后自动换扩展名，并启用样式模板
            ass_index = export_dialog.format_combo.findData("ass")
            export_dialog.format_combo.setCurrentIndex(ass_index)
            assert export_dialog.format_id() == "ass"
            assert export_dialog.output_path().suffix == ".ass"
            assert export_dialog.style_combo.isEnabled()
            export_dialog.style_combo.setCurrentIndex(export_dialog.style_combo.findData("short_video"))
            assert export_dialog.style_id() == "short_video"
            assert "短视频" in export_dialog.style_desc.text()
            # VTT 不使用 ASS 样式
            export_dialog.format_combo.setCurrentIndex(export_dialog.format_combo.findData("vtt"))
            assert export_dialog.output_path().suffix == ".vtt"
            assert not export_dialog.style_combo.isEnabled()
            assert "不使用" in export_dialog.style_desc.text()
        finally:
            export_dialog.deleteLater()

        expected = {
            "vtt": ("WEBVTT", ".vtt"),
            "ass": ("[V4+ Styles]", ".ass"),
            "ssa": ("[V4 Styles]", ".ssa"),
            "lrc": ("[00:00.00]第一句字幕", ".lrc"),
            "json": ('"format": "framevoice-subtitles-v1"', ".json"),
        }
        for fmt, (marker, ext) in expected.items():
            target = work_tmp / f"export_{fmt}{ext}"
            assert dialog._export_subtitles_to(target, fmt, style_id="short_video") is True
            content = target.read_text(encoding="utf-8")
            assert marker in content
            if fmt == "ass":
                assert "Microsoft YaHei,70" in content
            assert "已导出" in dialog.status_label.text()
        # 不支持的格式不会写文件
        bad = work_tmp / "bad.docx"
        assert dialog._export_subtitles_to(bad, "docx") is False
        assert not bad.exists()
    finally:
        dialog._saved_cues = tuple(dialog.cues)
        dialog._dirty = False
        dialog.close()
        dialog.deleteLater()
        QTest.qWait(20)


def test_editor_uses_virtualized_table_model_for_thousands_of_cues(work_tmp, editor_qapp):
    from framevoice.ui.subtitle_table import SubtitleTableModel

    count = 2500
    cues = [Cue(i * 120, i * 120 + 100, f"字幕 {i + 1}") for i in range(count)]
    dialog, _srt, _txt = make_editor(work_tmp, cues, duration_ms=count * 120 + 500)
    try:
        assert isinstance(dialog.table, QTableView)
        assert not isinstance(dialog.table, QTableWidget)
        assert isinstance(dialog.table.model(), SubtitleTableModel)
        assert dialog.table.model().rowCount() == count
        assert dialog.table.model().data(dialog.table.model().index(2499, 3)) == "字幕 2500"
        # 模型按需提供单元格数据，不为每行每列创建 QTableWidgetItem
        assert dialog.table.item(2499, 1).text() == "00:04:59,880"
        # 时间轴放大到 256× 后，通过二分裁剪只绘制可见的少量字幕块
        target = cues[1000].start_ms + 50
        dialog.timeline.zoom_by(256.0, anchor_ms=target)
        assert dialog.timeline._cue_at(target) == 1000
        assert not dialog.timeline.grab().isNull()
        assert dialog.timeline._painted_cues < 20
    finally:
        dialog._saved_cues = tuple(dialog.cues)
        dialog._dirty = False
        dialog.close()
        dialog.deleteLater()
        QTest.qWait(20)


def test_video_clip_dialog_collects_cut_options(work_tmp, editor_qapp):
    source = work_tmp / "movie.mp4"
    source.write_bytes(b"placeholder")
    srt = work_tmp / "movie.srt"
    dialog = VideoClipDialog(
        None, source_path=source, duration_ms=10_000, position_ms=2500, srt_path=srt,
    )
    try:
        assert dialog.in_edit.text() == "00:00:02,500"
        dialog.in_edit.setText("00:00:01,000")
        dialog.out_edit.setText("00:00:04,000")
        assert dialog.save_subs_check.isChecked()
        delete_index = dialog.action_combo.findData(True)
        dialog.action_combo.setCurrentIndex(delete_index)
        assert not dialog.mode_combo.isEnabled()
        assert dialog.mode_combo.currentData() == "precise"
        assert dialog.output_edit.text().endswith("movie_edited.mp4")
        dialog._confirm()
        opts = dialog.options()
        assert opts is not None
        assert (opts.start_ms, opts.end_ms, opts.delete, opts.mode) == (1000, 4000, True, "precise")
        assert opts.output_path.name == "movie_edited.mp4" and opts.save_subtitles is True
    finally:
        dialog.deleteLater()
    # 非法入出点不会确认
    bad = VideoClipDialog(None, source_path=source, duration_ms=10_000, position_ms=0, srt_path=srt)
    try:
        bad.in_edit.setText("00:00:05,000")
        bad.out_edit.setText("00:00:02,000")
        bad._confirm()
        assert bad.options() is None
        assert "出点必须晚于入点" in bad.windowTitle()
    finally:
        bad.deleteLater()


def test_editor_search_and_quality_filter_keep_source_row_mapping(work_tmp, editor_qapp):
    cues = [
        Cue(0, 500, "Alpha quick"),
        Cue(600, 2600, "Beta 正常字幕内容"),
        Cue(2700, 11700, "Gamma 很久的字幕内容"),
    ]
    dialog, _srt, _txt = make_editor(work_tmp, cues, duration_ms=13000)
    try:
        dialog.search_edit.setText("gamma")
        assert dialog.table.rowCount() == 1
        assert dialog._table_model.source_row(0) == 2
        assert dialog._table_model.view_row(2) == 0
        assert dialog._table_model.view_row(0) == -1
        assert "Gamma" in dialog.table.item(0, 3).text()
        assert dialog._selected_rows() == []
        assert "1 / 3" in dialog.filter_count_label.text()

        # 虚拟视图行 0 实际对应源字幕 2；选中、编辑与预览定位都必须使用源下标。
        dialog._select_row(2)
        assert dialog._selected_index() == 2
        dialog._on_table_cell_clicked(0, 1)
        assert dialog._position_ms == 2700 and dialog._active_index == 2
        dialog.text_edit.setPlainText("Gamma 修改后的文案")
        assert dialog.cues[2].text == "Gamma 修改后的文案"
        assert "修改后的文案" in dialog.table.item(0, 3).text()
        dialog._undo()
        assert dialog.cues[2].text == cues[2].text

        # 区分大小写开关会重建索引，且仍保持 view -> source 映射。
        dialog.case_sensitive_check.setChecked(True)
        dialog.search_edit.setText("Gamma")
        assert dialog.table.rowCount() == 1 and dialog._table_model.source_row(0) == 2
        dialog.search_edit.setText("gamma")
        assert dialog.table.rowCount() == 0
        dialog.case_sensitive_check.setChecked(False)
        assert dialog.table.rowCount() == 1
        dialog._select_row(2)
        assert dialog._selected_index() == 2

        # 质量筛选：第 1 条过短、第 3 条过长；中间正常条目被过滤掉。
        dialog.search_edit.clear()
        warning_index = dialog.filter_combo.findData("warning")
        dialog.filter_combo.setCurrentIndex(warning_index)
        visible_sources = [dialog._table_model.source_row(i) for i in range(dialog.table.rowCount())]
        assert visible_sources == [0, 2]
        assert dialog._selected_rows() == [2]  # 仍可见的原选中行被保留

        # 时间轴定位到被筛选隐藏的字幕时自动清除筛选并选中源行。
        dialog.filter_combo.setCurrentIndex(dialog.filter_combo.findData("all"))
        dialog.search_edit.setText("Beta")
        assert dialog.table.rowCount() == 1 and dialog._table_model.source_row(0) == 1
        dialog._on_timeline_cue_clicked(0)
        assert dialog.search_edit.text() == "" and dialog.table.rowCount() == 3
        assert dialog._selected_index() == 0 and dialog._view_row(0) == 0
    finally:
        dialog._saved_cues = tuple(dialog.cues)
        dialog._dirty = False
        dialog.close()
        dialog.deleteLater()
        QTest.qWait(20)


def test_editor_cue_layer_pixmap_cache_reused_during_playback_and_rebuilt_on_edit(work_tmp, editor_qapp):
    cues = [Cue(0, 1000, "第一条"), Cue(1500, 3000, "第二条"), Cue(3500, 5000, "第三条")]
    dialog, _srt, _txt = make_editor(work_tmp, cues, duration_ms=8000)
    try:
        dialog.timeline.resize(520, 112)
        QTest.qWait(20)
        assert not dialog.timeline.grab().isNull()
        cue_builds = dialog.timeline._cue_cache_builds
        wave_builds = dialog.timeline._wave_cache_builds
        assert cue_builds >= 1
        # 移动播放头（包括跨入下一条字幕）只改变动态前景，不重建静态字幕层。
        for position in (1200, 1800, 2400, 3600, 4400):
            dialog.timeline.set_position(position)
            assert not dialog.timeline.grab().isNull()
        assert dialog.timeline._cue_cache_builds == cue_builds
        assert dialog.timeline._wave_cache_builds == wave_builds

        # 选中手柄变化才重建字幕层。
        dialog._select_row(1)
        assert not dialog.timeline.grab().isNull()
        assert dialog.timeline._cue_cache_builds == cue_builds + 1
        selected_builds = dialog.timeline._cue_cache_builds

        # 文本/时间变化会提升 cues revision，缓存必须失效以避免旧字幕残留。
        dialog.text_edit.setPlainText("第二条修改")
        assert not dialog.timeline.grab().isNull()
        assert dialog.timeline._cue_cache_builds == selected_builds + 1
        edited_builds = dialog.timeline._cue_cache_builds

        # 缩放改变可见视窗，需要重建。
        dialog.timeline.zoom_by(2.0, anchor_ms=1500)
        assert not dialog.timeline.grab().isNull()
        assert dialog.timeline._cue_cache_builds == edited_builds + 1
    finally:
        dialog._saved_cues = tuple(dialog.cues)
        dialog._dirty = False
        dialog.close()
        dialog.deleteLater()
        QTest.qWait(20)


def test_editor_translate_subtitles_is_undoable_and_never_shows_api_key(work_tmp, editor_qapp, monkeypatch):
    from framevoice.core.subtitles import Cue as SubtitleCue
    from framevoice.ui.subtitle_tools_dialog import TranslateOptions

    cues = [Cue(0, 1800, "第一句"), Cue(2000, 3800, "第二句")]
    dialog, _srt, _txt = make_editor(work_tmp, cues, duration_ms=5000)
    calls = []

    def fake_translate(source, **kwargs):
        calls.append((list(source), kwargs))
        translated = []
        for c in source:
            plain = c.text.splitlines()[0]
            text = f"{plain}\n[EN] {plain}" if kwargs["mode"] == "bilingual" else f"[EN] {plain}"
            translated.append(SubtitleCue(c.start_ms, c.end_ms, text))
        return translated

    monkeypatch.setattr("framevoice.ui.subtitle_editor.translate_cues", fake_translate)
    secret = "sk-ui-secret-do-not-display-12345"
    try:
        started = dialog._translate_subtitles(
            TranslateOptions(target_language="en", mode="bilingual", selected_only=False), api_key=secret,
        )
        assert started is True
        wait_editor_task(dialog)
        assert [c.text for c in dialog.cues] == ["第一句\n[EN] 第一句", "第二句\n[EN] 第二句"]
        assert [(c.start_ms, c.end_ms) for c in dialog.cues] == [(0, 1800), (2000, 3800)]
        assert secret not in dialog.status_label.text()
        assert calls[0][1]["target_language"] == "en" and calls[0][1]["mode"] == "bilingual"
        assert dialog._dirty and dialog._history.undo_count == 1

        # 仅翻译选中行时只修改对应源字幕，并作为独立撤销步骤记录。
        dialog._select_row(1)
        started = dialog._translate_subtitles(
            TranslateOptions(target_language="en", mode="replace", selected_only=True), api_key=secret,
        )
        assert started is True
        wait_editor_task(dialog)
        assert len(calls) == 2 and len(calls[1][0]) == 1
        assert dialog.cues[0].text == "第一句\n[EN] 第一句"
        assert dialog.cues[1].text == "[EN] 第二句"
        assert dialog._history.undo_count == 2
        dialog._undo()
        assert dialog.cues[1].text == "第二句\n[EN] 第二句"
        dialog._undo()
        assert [c.text for c in dialog.cues] == ["第一句", "第二句"]
    finally:
        dialog._saved_cues = tuple(dialog.cues)
        dialog._dirty = False
        dialog.close()
        dialog.deleteLater()
        QTest.qWait(20)


def test_editor_word_alignment_export_and_burn_wiring(work_tmp, editor_qapp, monkeypatch):
    import json

    from framevoice.core.subtitle_burn import BurnResult

    cues = [Cue(0, 1200, "FrameVoice 帧语")]
    dialog, _srt, _txt = make_editor(work_tmp, cues, duration_ms=3000)
    try:
        levels = tuple([-15.0] * 25 + [-58.0] + [-15.0] * 24)
        dialog._energy_envelope = EnergyEnvelope(frame_ms=20, db=levels)
        dialog._sync_actions()
        assert dialog.btn_word_align.isEnabled()
        aligned = work_tmp / "alignment.json"
        assert dialog._export_word_alignment(aligned) is True
        payload = json.loads(aligned.read_text(encoding="utf-8"))
        assert payload["format"] == "framevoice-word-alignment-v1" and payload["approximate"] is True
        assert payload["cues"][0]["words"][-1]["text"] == "语"
        assert dialog._last_word_alignment_path == aligned

        # 用模拟核心验证按钮可用状态、参数透传与成功状态；真实 FFmpeg 烧录另有集成测试。
        assert dialog.media_path is not None
        dialog.media_path.write_bytes(b"fake media placeholder")
        dialog._is_video = True
        dialog._video_duration_ms = 3000
        dialog._sync_actions()
        assert dialog.btn_burn.isEnabled()
        captured = {}

        def fake_burn(source, output, burn_cues, **kwargs):
            captured.update(source=source, output=output, cues=list(burn_cues), kwargs=kwargs)
            Path(output).write_bytes(b"rendered video")
            return BurnResult(str(output), len(burn_cues), kwargs["style_id"])

        monkeypatch.setattr("framevoice.ui.subtitle_editor.burn_subtitles", fake_burn)
        output = work_tmp / "burned.mp4"
        assert dialog._burn_subtitles_to(output, style_id="cinema") is True
        wait_editor_task(dialog)
        assert captured["cues"] == cues and captured["kwargs"]["style_id"] == "cinema"
        assert output.is_file() and dialog.isEnabled()
        assert "字幕烧录完成" in dialog.status_label.text()
    finally:
        dialog._saved_cues = tuple(dialog.cues)
        dialog._dirty = False
        dialog.close()
        dialog.deleteLater()
        QTest.qWait(20)


def test_subtitle_tool_dialogs_collect_options(work_tmp, editor_qapp, monkeypatch):
    monkeypatch.delenv("FRAMEVOICE_TRANSLATION_MODEL", raising=False)
    from framevoice.ui.subtitle_tools_dialog import BurnSubtitleDialog, TranslateDialog

    source = work_tmp / "movie.mp4"
    burn = BurnSubtitleDialog(None, source)
    try:
        burn.path_edit.setText(str(source))
        burn._confirm()
        assert burn.options() is None and "不能覆盖源视频" in burn.error_label.text()
        burn.path_edit.setText(str(work_tmp / "movie_burned"))
        burn.style_combo.setCurrentIndex(burn.style_combo.findData("cinema"))
        burn._confirm()
        options = burn.options()
        assert options is not None
        assert options.style_id == "cinema" and options.output_path.suffix == ".mp4"
    finally:
        burn.deleteLater()

    translate = TranslateDialog(None, has_selection=True)
    try:
        assert translate.model_combo.currentData() == "deepseek-flash"
        assert [translate.model_combo.itemData(i) for i in range(translate.model_combo.count())][:2] == ["deepseek-flash", "deepseek-v4-pro"]
        translate.language_combo.setCurrentIndex(translate.language_combo.findData("ja"))
        translate.model_combo.setCurrentIndex(translate.model_combo.findData("deepseek-v4-pro"))
        translate.scope_combo.setCurrentIndex(translate.scope_combo.findData(True))
        translate.bilingual_check.setChecked(True)
        translate._confirm()
        options = translate.options()
        assert options is not None
        assert (options.target_language, options.mode, options.selected_only) == ("ja", "bilingual", True)
        assert options.model == "deepseek-v4-pro"
    finally:
        translate.deleteLater()


def test_editor_english_interface_and_dynamic_quality_messages(work_tmp, editor_qapp):
    from framevoice.common.i18n import set_language

    set_language("en")
    cues = [Cue(0, 300, "Hi"), Cue(400, 1800, "Hello world")]
    dialog = None
    try:
        dialog, _srt, _txt = make_editor(work_tmp, cues, duration_ms=3000)
        assert dialog.windowTitle() == "Subtitle editor · FrameVoice"
        assert dialog.btn_add.text() == "+ New subtitle"
        assert dialog.btn_undo.text() == "Undo"
        assert dialog.btn_translate.text() == "Translate subtitles…"
        assert dialog.btn_word_align.text() == "Word alignment…"
        assert dialog.btn_burn.text() == "Burn subtitles…"
        assert dialog.search_edit.placeholderText() == "Search subtitle text…"
        assert [dialog.filter_combo.itemText(i) for i in range(dialog.filter_combo.count())] == [
            "All subtitles", "With quality issues", "Errors only", "Warnings only",
        ]
        from PySide6.QtCore import Qt
        headers = [dialog.table.model().headerData(i, Qt.Orientation.Horizontal) for i in range(5)]
        assert headers == ["#", "Start", "End", "Subtitle text", "Check"]
        assert dialog.status_label.text() == "Loaded 2 subtitles"
        assert dialog.quality_label.text().startswith("Quality check:")
        assert dialog.issue_label.text().startswith("Suggestion: Duration too short")
        assert dialog.table.item(0, 4).toolTip().startswith("Duration too short")

        # 动态校验/查找文案也切换为英文。
        assert dialog._apply_time_edit(0, 1, "not-a-time") is False
        assert dialog.status_label.text().startswith("Invalid time edit:")
        assert "Time format must be HH:MM:SS,mmm" in dialog.status_label.text()
        assert dialog._find_next("missing") is False
        assert dialog.status_label.text() == "“missing” was not found"
    finally:
        set_language("zh-CN")
        if dialog is not None:
            dialog._saved_cues = tuple(dialog.cues)
            dialog._dirty = False
            dialog.close()
            dialog.deleteLater()
            QTest.qWait(20)


def test_editor_realtime_video_subtitle_preview_overlay_and_styles(work_tmp, editor_qapp):
    cues = [Cue(0, 1200, "第一句字幕"), Cue(1500, 3200, "Second line")]
    dialog, _srt, _txt = make_editor(work_tmp, cues, duration_ms=5000)
    try:
        overlay = dialog._preview_overlay
        assert overlay is not None and overlay.isVisible()
        assert overlay.style_id == "classic"
        assert overlay.active_text == "第一句字幕"
        dialog._seek_to(1800)
        assert overlay.active_text == "Second line"
        dialog._seek_to(1300)  # between cues -> no subtitle visible
        assert overlay.active_text == ""
        dialog._seek_to(100)
        dialog.preview_style_combo.setCurrentIndex(dialog.preview_style_combo.findData("short_video"))
        assert dialog._preview_style_id == "short_video"
        assert overlay.style_id == "short_video"
        dialog.preview_safe_area_check.setChecked(True)
        assert overlay._show_safe_area is True
        dialog.preview_overlay_check.setChecked(False)
        assert not overlay.isVisible()
        dialog.preview_overlay_check.setChecked(True)
        assert not overlay.grab().isNull()

        # 编辑当前活动字幕后，预览层立即更新文本。
        dialog._select_row(0)
        dialog.text_edit.setPlainText("实时更新的字幕")
        assert overlay.active_text == "实时更新的字幕"
    finally:
        dialog._saved_cues = tuple(dialog.cues)
        dialog._dirty = False
        dialog.close(); dialog.deleteLater(); QTest.qWait(20)


def test_editor_imports_vtt_and_other_supported_formats(work_tmp, editor_qapp, monkeypatch):
    import framevoice.ui.subtitle_editor as editor_module
    from framevoice.core.subtitle_formats import export_subtitle_file

    original = [Cue(0, 1200, "原文"), Cue(1500, 3000, "Original")]
    dialog, _srt, _txt = make_editor(work_tmp, original)
    monkeypatch.setattr(editor_module, "ask_confirm", lambda *args, **kwargs: True)
    try:
        vtt = work_tmp / "import.vtt"
        export_subtitle_file(vtt, [Cue(0, 900, "来自 VTT"), Cue(1000, 2100, "Second")], "vtt")
        dialog._dirty = True
        assert dialog._import_subtitle_path(vtt) is True
        assert dialog.cues == [Cue(0, 900, "来自 VTT"), Cue(1000, 2100, "Second")]
        dialog._undo()
        assert dialog.cues == original

        # 统一入口也支持 ASS/SSA/LRC/JSON。
        for idx, fmt in enumerate(("ass", "ssa", "lrc", "json")):
            path = work_tmp / f"import-{idx}.{fmt}"
            export_subtitle_file(path, [Cue(0, 1000, "格式测试")], fmt)
            dialog._dirty = True
            assert dialog._import_subtitle_path(path) is True
            assert dialog.cues and dialog.cues[0].text == "格式测试"
    finally:
        dialog._saved_cues = tuple(dialog.cues)
        dialog._dirty = False
        dialog.close(); dialog.deleteLater(); QTest.qWait(20)


def test_editor_quality_issue_navigation_wraps_direction_and_reveals_filtered_row(work_tmp, editor_qapp):
    cues = [
        Cue(0, 500, "Alpha quick"),
        Cue(600, 2600, "Beta 正常字幕内容"),
        Cue(2700, 11700, "Gamma 很久的字幕内容"),
    ]
    dialog, _srt, _txt = make_editor(work_tmp, cues, duration_ms=13000)
    try:
        shortcut_keys = {shortcut.key().toString() for shortcut in dialog._shortcuts}
        assert {"F8", "Shift+F8", "Ctrl+Shift+S"}.issubset(shortcut_keys)
        dialog._select_row(0)
        assert dialog._go_to_adjacent_issue(1) is True
        assert dialog._selected_index() == 2 and dialog._position_ms == 2700
        assert "质量问题" in dialog.status_label.text()
        assert dialog._go_to_adjacent_issue(1) is True
        assert dialog._selected_index() == 0
        assert dialog._go_to_adjacent_issue(-1) is True
        assert dialog._selected_index() == 2
        assert dialog.btn_next_issue.isEnabled()

        # 当前筛选隐藏目标时，问题导航会自动清除筛选并定位到源字幕。
        dialog.search_edit.setText("Alpha")
        assert dialog.table.rowCount() == 1
        dialog._select_row(0)
        assert dialog._go_to_adjacent_issue(1) is True
        assert dialog._selected_index() == 2
        assert dialog.search_edit.text() == "" and dialog.table.rowCount() == 3
    finally:
        dialog._saved_cues = tuple(dialog.cues)
        dialog._dirty = False
        dialog.close(); dialog.deleteLater(); QTest.qWait(20)


def test_editor_saves_and_reopens_fvproj_with_style_cache_and_alignment(work_tmp, editor_qapp):
    from framevoice.core.subtitle_project import load_project_snapshot
    from framevoice.ui.subtitle_editor import SubtitleEditorDialog

    cues = [Cue(0, 1400, "第一句"), Cue(1600, 3200, "Second")]
    dialog, _srt, _txt = make_editor(work_tmp, cues, duration_ms=5000)
    restored = None
    try:
        dialog.preview_style_combo.setCurrentIndex(dialog.preview_style_combo.findData("cinema"))
        dialog._translation_cache.put("第一句", "First line", "en", "deepseek-flash")
        alignment = {"format": "framevoice-word-alignment-v1", "cues": [{"index": 1, "words": []}]}
        dialog._last_word_alignment_payload = alignment
        project = work_tmp / "saved.fvproj"
        assert dialog._save_project_to(project) is True
        snapshot = load_project_snapshot(project)
        assert snapshot.cues == tuple(cues)
        assert snapshot.preview_style_id == "cinema"
        assert snapshot.word_alignment == alignment

        # 直接以项目方式启动编辑器：项目内容优先于空的同名 SRT 路径。
        new_srt = work_tmp / "reopened.srt"
        restored = SubtitleEditorDialog(
            None, srt_path=new_srt, media_path=None, is_video=False, duration_ms=5000,
            enable_media=False, draft_dir=work_tmp / "project-drafts", draft_restore=False,
            project_path=project,
        )
        assert restored.cues == cues
        assert restored._preview_style_id == "cinema"
        assert restored.preview_style_combo.currentData() == "cinema"
        assert restored._preview_overlay.style_id == "cinema"
        assert restored._translation_cache.get("第一句", "en", "deepseek-flash") == "First line"
        assert restored._last_word_alignment_payload == alignment
        assert not restored._dirty
    finally:
        dialog._saved_cues = tuple(dialog.cues)
        dialog._dirty = False
        dialog.close(); dialog.deleteLater()
        if restored is not None:
            restored._saved_cues = tuple(restored.cues)
            restored._dirty = False
            restored.close(); restored.deleteLater()
        QTest.qWait(30)


def test_editor_background_burn_is_nonblocking_reports_progress_and_cancels(work_tmp, editor_qapp, monkeypatch):
    import threading
    from framevoice.core.media import MediaCancelled

    cues = [Cue(0, 1200, "Render me")]
    dialog, _srt, _txt = make_editor(work_tmp, cues, duration_ms=3000)
    try:
        dialog.media_path.write_bytes(b"fake media")
        dialog._is_video = True
        dialog._video_duration_ms = 3000
        dialog._sync_actions()
        started = threading.Event()

        def slow_burn(source, output, burn_cues, **kwargs):
            kwargs["progress"](37)
            started.set()
            deadline = time.monotonic() + 5.0
            while time.monotonic() < deadline:
                if kwargs["cancel_event"].is_set():
                    raise MediaCancelled("cancelled")
                time.sleep(0.02)
            raise AssertionError("fake burn was not cancelled")

        monkeypatch.setattr("framevoice.ui.subtitle_editor.burn_subtitles", slow_burn)
        before = time.monotonic()
        assert dialog._burn_subtitles_to(work_tmp / "slow.mp4") is True
        assert time.monotonic() - before < 0.5  # 调用立即返回，不阻塞 GUI
        assert dialog._background_task is not None
        assert dialog.task_panel.isVisible() and not dialog.edit_panel.isEnabled()
        deadline = time.monotonic() + 3.0
        while not started.is_set() and time.monotonic() < deadline:
            QTest.qWait(10)
        assert started.is_set()
        while dialog.task_progress.value() != 37 and time.monotonic() < deadline:
            QTest.qWait(10)
        assert dialog.task_progress.value() == 37
        dialog._cancel_background_task()
        wait_editor_task(dialog)
        assert "已取消字幕烧录" in dialog.status_label.text()
        assert not dialog.task_panel.isVisible() and dialog.edit_panel.isEnabled()
        assert not (work_tmp / "slow.mp4").exists()
    finally:
        dialog._saved_cues = tuple(dialog.cues)
        dialog._dirty = False
        dialog.close(); dialog.deleteLater(); QTest.qWait(20)


def test_editor_background_translation_persists_partial_cache_before_failure(work_tmp, editor_qapp, monkeypatch):
    from framevoice.core.subtitle_project import load_project_snapshot
    from framevoice.core.subtitles import Cue as SubtitleCue
    from framevoice.core.translation import TranslationError
    from framevoice.ui.subtitle_tools_dialog import TranslateOptions

    cues = [Cue(0, 1500, "第一句"), Cue(1700, 3200, "第二句")]
    dialog, _srt, _txt = make_editor(work_tmp, cues, duration_ms=4500)
    try:
        project = work_tmp / "translation.fvproj"
        assert dialog._save_project_to(project) is True

        def partial_failure(source, **kwargs):
            cache = kwargs["cache"]
            cache.put(source[0].text, "First line", "en", "deepseek-flash")
            kwargs["on_cache_update"](cache)
            raise TranslationError("second batch failed")

        monkeypatch.setattr("framevoice.ui.subtitle_editor.translate_cues", partial_failure)
        assert dialog._translate_subtitles(
            TranslateOptions("en", "replace", False), api_key="sk-cache-ui-test-123456",
        ) is True
        wait_editor_task(dialog)
        assert [c.text for c in dialog.cues] == ["第一句", "第二句"]  # 失败批次不修改字幕
        assert "已完成批次已缓存" in dialog.status_label.text()
        assert dialog._translation_cache.get("第一句", "en", "deepseek-flash") == "First line"
        assert len(load_project_snapshot(project).translation_cache) == 1

        # 即使草稿被清理，本地翻译缓存 sidecar 仍能在重新打开 SRT 时恢复。
        from framevoice.core.subtitle_edit import delete_editor_draft
        from framevoice.ui.subtitle_editor import SubtitleEditorDialog
        delete_editor_draft(dialog.draft_dir, dialog.srt_path)
        reopened = SubtitleEditorDialog(
            None, srt_path=dialog.srt_path, media_path=None, is_video=False, duration_ms=4500,
            enable_media=False, draft_dir=dialog.draft_dir, draft_restore=False,
        )
        try:
            assert reopened._translation_cache.get("第一句", "en", "deepseek-flash") == "First line"
        finally:
            reopened._saved_cues = tuple(reopened.cues)
            reopened._dirty = False
            reopened.close(); reopened.deleteLater()

        # 再次翻译时后台任务拿到已有缓存，只补未完成文本。
        seen_cache = {}

        def resumed(source, **kwargs):
            cache = kwargs["cache"]
            seen_cache["first"] = cache.get("第一句", "en", "deepseek-flash")
            seen_cache["second"] = cache.get("第二句", "en", "deepseek-flash")
            return [SubtitleCue(c.start_ms, c.end_ms, "[EN] " + c.text) for c in source]

        monkeypatch.setattr("framevoice.ui.subtitle_editor.translate_cues", resumed)
        assert dialog._translate_subtitles(
            TranslateOptions("en", "replace", False), api_key="sk-cache-ui-test-123456",
        ) is True
        wait_editor_task(dialog)
        assert seen_cache == {"first": "First line", "second": None}
        assert [c.text for c in dialog.cues] == ["[EN] 第一句", "[EN] 第二句"]
    finally:
        dialog._saved_cues = tuple(dialog.cues)
        dialog._dirty = False
        dialog.close(); dialog.deleteLater(); QTest.qWait(20)


def test_editor_video_trim_runs_in_background_and_syncs_subtitles(work_tmp, editor_qapp, monkeypatch):
    import framevoice.ui.subtitle_editor as editor_module
    from framevoice.core.video_edit import VideoEditResult
    from framevoice.ui.video_clip_dialog import VideoClipOptions

    cues = [Cue(0, 1200, "A"), Cue(1300, 2600, "B")]
    dialog, _srt, _txt = make_editor(work_tmp, cues, duration_ms=4000)
    try:
        dialog.media_path.write_bytes(b"fake video")
        dialog._is_video = True
        output = work_tmp / "trimmed.mp4"
        opts = VideoClipOptions(500, 2000, False, "precise", output, True)

        class FakeClipDialog:
            def __init__(self, *args, **kwargs):
                pass

            def exec(self):
                return QDialog.DialogCode.Accepted

            def options(self):
                return opts

            def deleteLater(self):
                pass

        def fake_edit(source, target, start_ms, end_ms, **kwargs):
            assert kwargs["progress"] is not None and kwargs["cancel_event"] is not None
            kwargs["progress"](58)
            Path(target).write_bytes(b"trimmed video")
            return VideoEditResult(str(target), [Cue(0, 1000, "A")], 1500, ((500, 2000),))

        monkeypatch.setattr(editor_module, "VideoClipDialog", FakeClipDialog)
        monkeypatch.setattr(editor_module, "edit_video", fake_edit)
        dialog._open_video_clip_dialog()
        assert dialog._background_task is not None and dialog._background_kind == "trim"
        assert not dialog.edit_panel.isEnabled()
        wait_editor_task(dialog)
        assert "视频剪辑完成" in dialog.status_label.text()
        assert output.is_file() and output.with_suffix(".srt").is_file()
        assert parse_srt(output.with_suffix(".srt").read_text(encoding="utf-8")) == [Cue(0, 1000, "A")]
    finally:
        dialog._saved_cues = tuple(dialog.cues)
        dialog._dirty = False
        dialog.close(); dialog.deleteLater(); QTest.qWait(20)
