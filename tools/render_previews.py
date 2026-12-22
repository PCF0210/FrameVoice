#!/usr/bin/env python3
"""生成 docs 里的界面预览截图（纯演示数据，不调用真实 API、不写真实用户数据）。"""

from __future__ import annotations

import os
import shutil
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))


def main() -> int:
    preview_data = ROOT / "var" / "preview_ui_data"
    if preview_data.exists():
        shutil.rmtree(preview_data, ignore_errors=True)
    os.environ["FRAMEVOICE_DATA_DIR"] = str(preview_data)
    os.environ.pop("DEEPSEEK_API_KEY", None)
    os.environ.pop("FRAMEVOICE_ASR_ENDPOINT", None)

    from PySide6.QtCore import Qt
    from PySide6.QtGui import QImage
    from PySide6.QtTest import QTest
    from PySide6.QtWidgets import QApplication

    from framevoice.common.config import SettingsStore
    from framevoice.ui.dialogs import GuideDialog, SettingsDialog
    from framevoice.ui.main_window import MainWindow, UiTask
    from framevoice.core.pipeline import PipelineOutcome
    from framevoice.ui.theme import apply_application_theme

    app = QApplication(sys.argv)
    apply_application_theme(app)
    store = SettingsStore()
    store.save_api_key("sk-preview-demo-only-not-a-real-key")
    settings = store.load()
    settings.concurrency = 4
    store.save(settings)
    out = ROOT / "docs"
    out.mkdir(exist_ok=True)

    def save_widget(widget, filename: str, target_width: int) -> None:
        image: QImage = widget.grab().toImage()
        # 高 DPI 抓图可能是逻辑尺寸的 2 倍；统一缩到 README 使用的宽度
        image.setDevicePixelRatio(1.0)
        if image.width() > target_width:
            image = image.scaledToWidth(target_width, Qt.TransformationMode.SmoothTransformation)
        image.save(str(out / filename), "PNG")
        print("写入", out / filename, image.width(), image.height())

    window = MainWindow(work_root=ROOT / "var" / "preview_ui_work")
    window.show()
    QTest.qWait(500)
    save_widget(window, "screenshot-empty.png", 1220)

    # 演示数据（只用于预览截图，真实软件里的状态来自流水线与检查点）
    demo_root = "D:/我的视频/十二月素材"
    window.tasks = [
        UiTask(
            task_id="demo-a", name="春节旅行vlog·剪辑版.mp4", path=f"{demo_root}/春节旅行vlog·剪辑版.mp4",
            size_bytes=128_400_000, duration_ms=201_000, is_video=True, state="done", cue_count=42,
            progress=1.0, completed_chunks=8, total_chunks=8,
            outcome=PipelineOutcome(job_id="demo-a", status="done", srt_path=f"{demo_root}/春节旅行vlog·剪辑版.srt"),
        ),
        UiTask(
            task_id="demo-b", name="产品发布会现场·全程字幕.mkv", path=f"{demo_root}/产品发布会现场·全程字幕.mkv",
            size_bytes=36_100_000, duration_ms=48_000, is_video=True, state="transcribing",
            progress=0.34, completed_chunks=8, total_chunks=24,
        ),
        UiTask(
            task_id="demo-c", name="采访录音·第二段.mp3", path=f"{demo_root}/采访录音·第二段.mp3",
            size_bytes=4_200_000, duration_ms=36_000, is_video=False, state="waiting",
        ),
        UiTask(
            task_id="demo-d", name="教学视频_手机竖屏.mp4", path=f"{demo_root}/教学视频_手机竖屏.mp4",
            size_bytes=57_800_000, duration_ms=95_000, is_video=True, state="paused",
            completed_chunks=3, total_chunks=12,
        ),
        UiTask(
            task_id="demo-e", name="困难样本_连续讲话.mp4", path=f"{demo_root}/困难样本_连续讲话.mp4",
            size_bytes=17_300_000, duration_ms=32_000, is_video=True, state="needs_confirmation",
            completed_chunks=1, total_chunks=3, uncertain_count=1, uncertain_chunks=(0,),
            error="有片段结果不确定，需要你确认是否重试；重试可能再次计费。",
        ),
        UiTask(
            task_id="demo-f", name="字幕导出异常样例.mov", path=f"{demo_root}/字幕导出异常样例.mov",
            size_bytes=68_700_000, duration_ms=73_000, is_video=True, state="partial",
            completed_chunks=4, total_chunks=4,
            error="字幕已保存，但纯文本稿写入失败：Permission denied",
            outcome=PipelineOutcome(
                job_id="demo-f", status="partial", srt_path=f"{demo_root}/字幕导出异常样例.srt",
                error="字幕已保存，但纯文本稿写入失败：Permission denied",
                total_chunks=4, completed_chunks=4,
            ),
        ),
    ]
    for t in window.tasks:
        window._attach_card(t)
    window._refresh_queue_ui()
    QTest.qWait(250)
    save_widget(window, "screenshot-queue.png", 1220)
    window.queue_scroll.verticalScrollBar().setValue(window.queue_scroll.verticalScrollBar().maximum())
    QTest.qWait(150)
    save_widget(window, "screenshot-queue-states.png", 1220)

    dialog = SettingsDialog(None, store)
    dialog.show()
    QTest.qWait(300)
    save_widget(dialog, "screenshot-settings.png", 600)
    dialog.close()

    guide = GuideDialog(None)
    guide.show()
    QTest.qWait(300)
    save_widget(guide, "screenshot-guide.png", 640)
    guide.close()
    window.close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
