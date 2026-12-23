from __future__ import annotations

import pytest
from PySide6.QtWidgets import QApplication, QDialog, QLabel

import framevoice.ui.main_window as mw
from framevoice.common.config import AppSettings, SettingsStore
from framevoice.common.i18n import get_language, is_english, set_language
from framevoice.core.checkpoints import CheckpointRepository
from framevoice.ui.dialogs import GuideDialog, SettingsDialog
from framevoice.ui.main_window import MainWindow, UiTask
from framevoice.ui.subtitle_tools_dialog import BurnSubtitleDialog, TranslateDialog
from framevoice.ui.theme import apply_application_theme
from framevoice.ui.video_clip_dialog import VideoClipDialog
from framevoice.ui.widgets import FileCard


@pytest.fixture(scope="module")
def qapp():
    app = QApplication.instance() or QApplication([])
    apply_application_theme(app)
    yield app
    set_language("zh-CN")


def _has_cjk(text: str) -> bool:
    return any("\u3400" <= ch <= "\u9fff" for ch in str(text))


def _make_window(work_tmp, language: str) -> tuple[MainWindow, SettingsStore]:
    store = SettingsStore(work_tmp / "data" / "settings.json")
    settings = store.load()
    settings.ui_language = language
    store.save(settings)
    repo = CheckpointRepository(work_tmp / "state" / "jobs.sqlite3")
    repo.ensure_schema()
    window = MainWindow(store=store, repository=repo, work_root=work_tmp / "work")
    window.show()
    return window, store


def test_ui_language_setting_defaults_validates_and_persists(work_tmp):
    assert AppSettings().ui_language == "zh-CN"
    assert AppSettings(ui_language="en").normalised().ui_language == "en"
    assert AppSettings(ui_language="fr").normalised().ui_language == "zh-CN"
    assert AppSettings(ui_language={"bad": 1}).normalised().ui_language == "zh-CN"
    store = SettingsStore(work_tmp / "settings.json")
    settings = store.load()
    settings.ui_language = "en"
    store.save(settings)
    assert store.load().ui_language == "en"


def test_main_window_english_live_roundtrip_keeps_tasks(work_tmp, qapp):
    window, _store = _make_window(work_tmp, "en")
    try:
        assert is_english() and get_language() == "en"
        assert window.windowTitle() == "FrameVoice · Video Subtitle Studio"
        assert window.findChild(QLabel, "brandTitle").text() == "FrameVoice"
        assert window.settings_button.text() == "Settings"
        assert window.guide_button.text() == "User guide"
        assert window.recent_button.text() == "Recent projects"
        assert window.drop_zone.browse_button.text() == "+  Choose video"
        assert window.output_segmented._buttons["source"].text() == "Source folder"
        assert window.output_segmented._buttons["custom"].text() == "Custom folder"
        assert window.txt_toggle.toolTip() == "Also create a .txt transcript with the same base name as the video"

        task = UiTask(
            task_id="lang-task", name="demo.mp4", path=str(work_tmp / "demo.mp4"),
            duration_ms=5000, size_bytes=1024, is_video=True, state="waiting",
        )
        window.tasks.append(task)
        window._attach_card(task)
        window._refresh_queue_ui()
        card = window.cards[task.task_id]
        assert card.status_label.text() == "● Waiting for recognition"
        assert card.btn_primary.text() == "Type subtitles"
        assert window.start_button.text() == "Start recognition"

        # 运行时切回中文再切到英文，不销毁任务、任务卡或处理状态。
        window._apply_language("zh-CN")
        assert not is_english()
        assert window.windowTitle() == "帧语 · 视频字幕助手"
        assert window.settings_button.text() == "设置"
        assert window.drop_zone.browse_button.text() == "＋  选择视频"
        assert card.status_label.text() == "● 等待识别"
        assert card.btn_primary.text() == "手动打字幕"
        assert window.cards[task.task_id] is card and window.tasks[0] is task

        window._apply_language("en")
        assert window.windowTitle() == "FrameVoice · Video Subtitle Studio"
        assert window.settings_button.text() == "Settings"
        assert card.status_label.text() == "● Waiting for recognition"
    finally:
        set_language("zh-CN")
        window.close(); window.deleteLater(); QApplication.processEvents()


def test_settings_dialog_saves_language_and_main_window_applies_it(work_tmp, qapp):
    window, store = _make_window(work_tmp, "zh-CN")
    try:
        dialog = SettingsDialog(None, store)
        assert dialog.windowTitle() == "设置 · 帧语"
        assert dialog.language_combo.currentData() == "zh-CN"
        assert [dialog.language_combo.itemText(i) for i in range(dialog.language_combo.count())] == ["简体中文", "English"]
        dialog.language_combo.setCurrentIndex(dialog.language_combo.findData("en"))
        dialog._save()
        assert dialog.result() == QDialog.DialogCode.Accepted
        assert store.load().ui_language == "en"
        dialog.deleteLater()

        # 模拟设置弹窗被主窗口接纳后的完整即时切换。
        class FakeLangDialog:
            def __init__(self, parent, settings_store):
                self.store = settings_store

            def exec(self):
                settings = self.store.load()
                settings.ui_language = "en"
                self.store.save(settings)
                return QDialog.DialogCode.Accepted

        old = mw.SettingsDialog
        mw.SettingsDialog = FakeLangDialog
        try:
            window._apply_language("zh-CN")
            window._open_settings()
        finally:
            mw.SettingsDialog = old
        assert window.windowTitle() == "FrameVoice · Video Subtitle Studio"
        assert window.settings_button.text() == "Settings"
        assert "Settings saved" in window._toast.text()
    finally:
        set_language("zh-CN")
        window.close(); window.deleteLater(); QApplication.processEvents()


def test_task_cards_and_secondary_dialogs_are_fully_english(work_tmp, qapp):
    set_language("en")
    try:
        for state in ("waiting", "analyzing", "transcribing", "finalizing", "done", "partial", "failed", "paused", "needs_confirmation"):
            task = UiTask(
                task_id=f"state-{state}", name="demo.mp4", path=str(work_tmp / "demo.mp4"),
                duration_ms=5000, size_bytes=1024, is_video=True, state=state,
                completed_chunks=1, total_chunks=3, cue_count=2, uncertain_count=1,
            )
            card = FileCard(task)
            try:
                assert not _has_cjk(card.status_label.text()), state
                for button in (card.btn_primary, card.btn_extra, card.btn_secondary, card.btn_remove):
                    assert not _has_cjk(button.text()), (state, button.text())
            finally:
                card.deleteLater()

        store = SettingsStore(work_tmp / "dialogs.json")
        source = work_tmp / "movie.mp4"; source.write_bytes(b"placeholder")
        dialogs = [
            SettingsDialog(None, store),
            GuideDialog(None),
            BurnSubtitleDialog(None, source),
            TranslateDialog(None, has_selection=True),
            VideoClipDialog(None, source_path=source, duration_ms=8000, position_ms=500, srt_path=source.with_suffix(".srt")),
        ]
        assert dialogs[0].windowTitle() == "Settings · FrameVoice"
        assert dialogs[0].save_button.text() == "Save settings"
        assert dialogs[1].windowTitle() == "User Guide · FrameVoice"
        assert dialogs[2].windowTitle() == "Burn subtitles into video"
        assert dialogs[2].burn_button.text() == "Start burning"
        assert dialogs[3].windowTitle() == "Translate subtitles"
        assert dialogs[3].translate_button.text() == "Start translation"
        assert dialogs[4].windowTitle() == "Quick video trim"
        assert dialogs[4].ok_button.text() == "Start export"
        for dialog in dialogs:
            dialog.deleteLater()
    finally:
        set_language("zh-CN")
        QApplication.processEvents()
