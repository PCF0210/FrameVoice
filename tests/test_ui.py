from __future__ import annotations

import ctypes
import os
import sys
import time
from pathlib import Path

import pytest
from PySide6.QtCore import Qt
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication, QLabel

import framevoice.ui.main_window as mw
from framevoice.__main__ import _apply_windows_window_icons
from framevoice.core.checkpoints import CheckpointRepository
from framevoice.common.config import SettingsStore
from framevoice.ui.main_window import MainWindow, UiTask
from framevoice.core.media import resolve_tools
from framevoice.common.paths import asset_path
from framevoice.core.pipeline import JobRequest, PipelineOutcome, TranscriptionPipeline
from framevoice.ui.theme import apply_application_theme
from tests.test_pipeline import _success_response, ensure_sample_video


@pytest.fixture(scope="session")
def qapp():
    app = QApplication.instance() or QApplication([])
    apply_application_theme(app)
    yield app


def _pump_events(ms: int) -> None:
    """处理 Qt 事件并用释放 GIL 的 time.sleep 等待，避免 QTest.qWait 在 QThread 高负载下饥饿阻塞。"""
    deadline = time.monotonic() + max(0, ms) / 1000.0
    while True:
        QApplication.processEvents()
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            break
        time.sleep(min(0.01, remaining))


def make_window(work_tmp, *, configure_key: bool = True) -> tuple[MainWindow, SettingsStore, CheckpointRepository]:
    store = SettingsStore(work_tmp / "data" / "settings.json")
    if configure_key:
        store.save_api_key("sk-ui-test-not-real")
    # 固定输出到用例自己的目录，别把生成的字幕写进共享素材目录 _fixtures。
    settings = store.load()
    settings.output_mode = "custom"
    settings.output_dir = str(work_tmp / "out")
    store.save(settings)
    repo = CheckpointRepository(work_tmp / "state" / "jobs.sqlite3")
    repo.ensure_schema()
    window = MainWindow(store=store, repository=repo, work_root=work_tmp / "work")
    window.show()
    _pump_events(30)
    return window, store, repo


def wait_until(app, predicate, timeout=120.0):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        _pump_events(25)
        if predicate():
            return True
    return False


def test_ui_basic_add_run_success_and_state(work_tmp, asr_server, qapp, monkeypatch):
    monkeypatch.setenv("FRAMEVOICE_ASR_ENDPOINT", asr_server["url"])
    warnings: list[str] = []
    monkeypatch.setattr(mw, "show_warning", lambda *args, **kwargs: warnings.append(str(args[1:])))
    asr_server["handler"] = _success_response
    window, store, repo = make_window(work_tmp)
    try:
        assert window.tasks == []
        assert window.windowTitle() == "帧语 · 视频字幕助手"
        assert window.findChild(QLabel, "brandTitle").text() == "帧语"
        assert window.findChild(QLabel, "brandCaption").text() == "FRAMEVOICE STUDIO"
        assert window.api_pill.property("tone") == "ok"
        assert window.maker_credit.text() == "Made by PCF0210"
        assert window.maker_credit.objectName() == "makerCredit"
        assert not window.maker_credit.isHidden()
        assert window.queue_stack.currentIndex() == 0
        assert not window.start_button.isVisible()
        video = ensure_sample_video()
        window._add_files([str(video)])
        assert len(window.tasks) == 1
        task = window.tasks[0]
        assert task.state == "waiting" and task.duration_ms and task.duration_ms > 20_000
        assert task.size_bytes == video.stat().st_size
        assert window.queue_stack.currentIndex() == 1
        assert window.count_badge.text() == "1"
        assert window.start_button.isVisible() and window.start_button.isEnabled()
        assert window.start_button.text() == "开始识别"
        # 重复添加不会重复入队
        window._add_files([str(video)])
        assert len(window.tasks) == 1
        # 改字号会立刻保存到设置
        window.width_stepper.setValue(18)
        assert store.load().max_line_chars == 18
        window.txt_toggle.setChecked(False)
        assert store.load().save_txt is False
        # 启动处理
        window._start_processing()
        assert window._processing is True
        assert window.start_button.text() == "停止识别"
        assert not window.drop_zone.isEnabled() and not window.options_card.isEnabled()
        assert wait_until(qapp, lambda: not window._processing, 120), "worker did not finish"
        assert task.state == "done", f"{task.state} {task.error}"
        assert task.cue_count > 0
        assert Path(task.outcome.srt_path).is_file()
        assert Path(task.outcome.srt_path).read_text(encoding="utf-8").strip()
        # txt 在前一步被关闭：不应导出 txt
        assert task.outcome.txt_path is None
        assert not Path(task.outcome.srt_path).with_suffix(".txt").exists()
        card = window.cards[task.task_id]
        assert "已完成" in card.status_label.text()
        assert card.btn_primary.isVisible() and card.btn_primary.text() == "编辑字幕"
        assert card.btn_extra.isVisible() and card.btn_extra.text() == "打开字幕"
        assert card.btn_secondary.isVisible() and card.btn_secondary.text() == "打开目录"
        assert window.drop_zone.isEnabled() and window.options_card.isEnabled()
        assert window.start_button.text() == "已全部完成" and not window.start_button.isEnabled()
        assert repo.list_jobs() == []
        assert len(asr_server["requests"]) == task.total_chunks
        assert not warnings
    finally:
        window.close()
        window.deleteLater()
        _pump_events(50)


def test_ui_restores_unfinished_job_and_shows_resume_state(work_tmp, qapp, monkeypatch):
    warnings: list[str] = []
    monkeypatch.setattr(mw, "show_warning", lambda *args, **kwargs: warnings.append(str(args[1:])))
    video = ensure_sample_video()
    store = SettingsStore(work_tmp / "data" / "settings.json")
    store.save_api_key("sk-ui-test-not-real")
    repo = CheckpointRepository(work_tmp / "state" / "jobs.sqlite3")
    repo.ensure_schema()
    pipeline = TranscriptionPipeline(repo, resolve_tools(), work_root=work_tmp / "work")
    job_id = pipeline.prepare_job(JobRequest(
        source_path=str(video), output_dir=str(work_tmp / "out"), max_line_chars=16,
        save_txt=True, concurrency=1,
    ))
    window = MainWindow(store=store, repository=repo, work_root=work_tmp / "work")
    try:
        assert len(window.tasks) == 1
        task = window.tasks[0]
        assert task.job_id == job_id and task.state == "waiting"
        assert window.start_button.text() == "开始识别"
        assert window.summary_label.text().startswith("1 个文件")
        # 标记为暂停并补一个已完成片段，模拟重启后的恢复状态
        chunk = repo.load_chunks(job_id)[0]
        aid = repo.mark_chunk_in_flight(job_id, chunk.idx)
        repo.mark_chunk_success(job_id, chunk.idx, aid, text="已完成的片段。", duration_ms=1000, request_id="r")
        repo.set_job_state(job_id, "paused", pause_reason="user_cancelled")
        window2 = MainWindow(store=store, repository=repo, work_root=work_tmp / "work")
        window2.show()
        _pump_events(30)
        try:
            t2 = window2.tasks[0]
            assert t2.state == "paused"
            assert t2.completed_chunks == 1
            assert "已完成 1/" in window2.cards[t2.task_id].status_label.text()
            assert window2.start_button.text() == "继续识别"
        finally:
            window2.close(); window2.deleteLater(); _pump_events(30)
    finally:
        window.close()
        window.deleteLater()
        _pump_events(50)


def test_ui_missing_key_opens_settings_instead_of_sending(work_tmp, qapp, monkeypatch):
    calls: list[str] = []
    monkeypatch.setattr(MainWindow, "_open_settings", lambda self: calls.append("settings"))
    window, store, repo = make_window(work_tmp, configure_key=False)
    try:
        window._add_files([str(ensure_sample_video())])
        assert len(window.tasks) == 1 and window.tasks[0].state == "waiting"
        window._start_processing()
        assert calls == ["settings"]
        assert window._processing is False
        assert window.tasks[0].state == "waiting"
    finally:
        window.close(); window.deleteLater(); _pump_events(30)


def test_ui_confirm_uncertain_requires_explicit_user_confirmation(work_tmp, qapp, monkeypatch):
    store = SettingsStore(work_tmp / "data" / "settings.json")
    store.save_api_key("sk-ui-test-not-real")
    repo = CheckpointRepository(work_tmp / "state" / "jobs.sqlite3")
    repo.ensure_schema()
    video = ensure_sample_video()
    pipeline = TranscriptionPipeline(repo, resolve_tools(), work_root=work_tmp / "work")
    job_id = pipeline.prepare_job(JobRequest(
        source_path=str(video), output_dir=str(work_tmp / "out"), concurrency=1,
    ))
    c = repo.load_chunks(job_id)[0]
    aid = repo.mark_chunk_in_flight(job_id, c.idx)
    repo.mark_chunk_uncertain(job_id, c.idx, aid, http_status=504, error_kind="server_uncertain", error_message="fake")
    window = MainWindow(store=store, repository=repo, work_root=work_tmp / "work")
    window.show()
    _pump_events(30)
    try:
        task = window.tasks[0]
        assert task.state == "needs_confirmation" and task.uncertain_count == 1
        assert window.start_button.text() == "等待确认" and not window.start_button.isEnabled()
        assert "待确认" in window.cards[task.task_id].status_label.text()
        # 点全局开始不应绕过确认发请求
        window._start_processing()
        assert window._processing is False
        assert repo.load_chunks(job_id)[0].status == "uncertain"
        # 取消确认不会改状态
        monkeypatch.setattr(mw, "ask_confirm", lambda *args, **kwargs: False)
        window._on_card_action(task.task_id, "confirm")
        assert repo.load_chunks(job_id)[0].status == "uncertain"
        assert task.state == "needs_confirmation"
        assert not window._processing
    finally:
        window.close(); window.deleteLater(); _pump_events(30)


@pytest.mark.skipif(sys.platform != "win32", reason="Windows window-class icons only")
def test_windows_window_icons_use_the_app_icon(qapp):
    from PySide6.QtWidgets import QWidget

    widget = QWidget()
    widget.resize(200, 100)
    widget.show()
    _pump_events(30)
    try:
        user32 = ctypes.windll.user32
        user32.GetClassLongPtrW.argtypes = [ctypes.c_void_p, ctypes.c_int]
        user32.GetClassLongPtrW.restype = ctypes.c_size_t
        hwnd = int(widget.winId())
        before = (int(user32.GetClassLongPtrW(hwnd, -14)), int(user32.GetClassLongPtrW(hwnd, -34)))
        _apply_windows_window_icons(widget, asset_path("app.ico"))
        after = (int(user32.GetClassLongPtrW(hwnd, -14)), int(user32.GetClassLongPtrW(hwnd, -34)))
        assert after[0] and after[1]
        assert after != before
    finally:
        widget.close()
        widget.deleteLater()
        _pump_events(30)


def test_ui_edit_subtitle_action_opens_editor_and_updates_count(work_tmp, qapp, monkeypatch):
    from framevoice.core.subtitle_edit import save_srt_file
    from framevoice.core.subtitles import Cue

    window, _store, _repo = make_window(work_tmp, configure_key=False)
    opened = []

    class FakeEditor:
        def __init__(self, parent, **kwargs):
            opened.append(kwargs)
            self.was_saved = True
            self.saved_count = 1

        def exec(self):
            return 1

        def deleteLater(self):
            pass

    monkeypatch.setattr(mw, "SubtitleEditorDialog", FakeEditor)
    srt = work_tmp / "out" / "demo.srt"
    save_srt_file(srt, [Cue(0, 1000, "修改后的字幕")])
    video = work_tmp / "demo.mp4"
    video.write_bytes(b"fake media placeholder")
    task = UiTask(
        task_id="edit-task", name="demo.mp4", path=str(video), duration_ms=5000,
        is_video=True, state="done", cue_count=3, progress=1.0,
        outcome=PipelineOutcome(job_id="job", status="done", srt_path=str(srt), cue_count=3),
    )
    window.tasks.append(task)
    window._attach_card(task)
    window._refresh_queue_ui()
    try:
        window._on_card_action(task.task_id, "edit_srt")
        assert len(opened) == 1
        assert Path(opened[0]["srt_path"]) == srt
        assert Path(opened[0]["media_path"]) == video
        assert opened[0]["is_video"] is True and opened[0]["duration_ms"] == 5000
        assert task.cue_count == 1 and task.outcome.cue_count == 1
        assert "1 条字幕" in window.cards[task.task_id].status_label.text()
        # 没有 TXT 时传 None，有 TXT 时传入供同步更新
        txt = srt.with_suffix(".txt")
        txt.write_text("旧文本", encoding="utf-8")
        window._on_card_action(task.task_id, "edit_srt")
        assert Path(opened[1]["txt_path"]) == txt
    finally:
        window.close()
        window.deleteLater()
        _pump_events(30)


def test_ui_manual_subtitle_entry_needs_no_api_key(work_tmp, qapp, monkeypatch):
    from framevoice.core.subtitle_edit import save_srt_file
    from framevoice.core.subtitles import Cue

    window, store, _repo = make_window(work_tmp, configure_key=False)
    assert store.get_api_key() == (None, "none")
    opened = []

    class FakeManualEditor:
        def __init__(self, parent, **kwargs):
            opened.append(kwargs)
            self.was_saved = True
            self.saved_count = 2

        def exec(self):
            cues = [Cue(0, 1000, "手动字幕一"), Cue(1200, 2400, "手动字幕二")]
            save_srt_file(
                opened[-1]["srt_path"], cues,
                txt_path=opened[-1]["txt_path"], create_txt=True,
            )
            return 1

        def deleteLater(self):
            pass

    monkeypatch.setattr(mw, "SubtitleEditorDialog", FakeManualEditor)
    video = work_tmp / "plain_video.mp4"
    video.write_bytes(b"ordinary video placeholder")
    task = UiTask(
        task_id="manual-task", name=video.name, path=str(video),
        duration_ms=5000, is_video=True, state="waiting",
    )
    window.tasks.append(task)
    window._attach_card(task)
    window._refresh_queue_ui()
    try:
        card = window.cards[task.task_id]
        assert card.btn_primary.isVisible() and card.btn_primary.text() == "手动打字幕"
        window._on_card_action(task.task_id, "manual_edit")
        assert len(opened) == 1
        kwargs = opened[0]
        expected_srt = work_tmp / "out" / "plain_video.srt"
        assert Path(kwargs["srt_path"]) == expected_srt
        assert Path(kwargs["txt_path"]) == expected_srt.with_suffix(".txt")
        assert kwargs["create_txt"] is True and kwargs["sync_txt_default"] is True
        assert kwargs["media_path"] == str(video)
        assert task.state == "done" and task.cue_count == 2
        assert task.outcome is not None and task.outcome.srt_path == str(expected_srt)
        assert task.outcome.txt_path == str(expected_srt.with_suffix(".txt"))
        assert expected_srt.is_file() and expected_srt.with_suffix(".txt").is_file()
        assert card.status_label.property("tone") == "success"
        assert card.btn_primary.text() == "编辑字幕"
        assert store.get_api_key() == (None, "none")
        recent = window.recent_store.list()
        assert recent and recent[0].srt_path == str(expected_srt)
        assert recent[0].mode == "manual" and recent[0].cue_count == 2
    finally:
        window.close()
        window.deleteLater()
        _pump_events(30)
