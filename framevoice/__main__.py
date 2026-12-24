"""帧语入口：主题、图标、深色标题栏、单实例与启动清理。"""

from __future__ import annotations

import ctypes
import json
import logging
import os
import subprocess
import sys
import tempfile
import threading
import traceback
import uuid
from datetime import datetime
from pathlib import Path

from PySide6.QtCore import QLockFile, Qt
from PySide6.QtGui import QIcon
from PySide6.QtWidgets import QApplication, QMessageBox

from . import APP_DISPLAY_NAME, APP_NAME, APP_NAME_EN, APP_SLUG, __version__
from .common.config import SettingsStore, get_data_dir
from .common.i18n import set_language, tr
from .common.paths import asset_path
from .common.security import redact_text
from .core.pipeline import cleanup_orphan_workdirs
from .ui.main_window import MainWindow
from .ui.theme import apply_application_theme


_WINDOW_ICON_HANDLES: list[int] = []


def _set_windows_app_id() -> None:
    if os.name != "nt":
        return
    try:
        ctypes.windll.shell32.SetCurrentProcessExplicitAppUserModelID(
            f"{APP_NAME_EN}.SubtitleStudio." + __version__.split(".")[0]
        )
    except Exception:
        pass


def _apply_dark_titlebar(window) -> None:
    if os.name != "nt":
        return
    try:
        hwnd = int(window.winId())
        dwm = ctypes.windll.dwmapi
        # 20: immersive dark mode；35/36/34: caption / text / border colors（Win11）
        for attr, value in (
            (20, 1),
            (35, 0x0011130B),  # COLORREF 0x00BBGGRR -> #0B1311
            (36, 0x00EFF4EA),
            (34, 0x00292E1D),
        ):
            val = ctypes.c_int(value)
            dwm.DwmSetWindowAttribute(
                ctypes.c_void_p(hwnd), ctypes.c_uint(attr), ctypes.byref(val), ctypes.sizeof(val)
            )
    except Exception:
        pass


def _apply_windows_window_icons(window, icon_path: Path) -> None:
    """把 app.ico 同时设为窗口类图标，避免源码版任务栏回退到 pythonw / Qt 默认图标。"""
    if os.name != "nt" or not icon_path.is_file():
        return
    try:
        from ctypes import wintypes

        hwnd = int(window.winId())
        user32 = ctypes.windll.user32
        load_image = user32.LoadImageW
        load_image.argtypes = [
            wintypes.HINSTANCE, wintypes.LPCWSTR, wintypes.UINT,
            ctypes.c_int, ctypes.c_int, wintypes.UINT,
        ]
        load_image.restype = wintypes.HANDLE
        image_icon, load_from_file = 1, 0x0010
        big = load_image(None, str(icon_path), image_icon, 64, 64, load_from_file)
        small = load_image(None, str(icon_path), image_icon, 32, 32, load_from_file)
        big_handle = int(big) if big else 0
        small_handle = int(small) if small else 0
        if not big_handle or not small_handle:
            return
        # 句柄由本进程持有到退出，不能让 LoadImage 创建的 HICON 被提前释放。
        _WINDOW_ICON_HANDLES.extend((big_handle, small_handle))
        send_message = user32.SendMessageW
        send_message.argtypes = [wintypes.HWND, wintypes.UINT, ctypes.c_size_t, ctypes.c_ssize_t]
        send_message.restype = ctypes.c_ssize_t
        wm_seticon, icon_big, icon_small = 0x0080, 1, 0
        send_message(hwnd, wm_seticon, icon_big, big_handle)
        send_message(hwnd, wm_seticon, icon_small, small_handle)
        set_class_long = user32.SetClassLongPtrW
        set_class_long.argtypes = [wintypes.HWND, ctypes.c_int, ctypes.c_size_t]
        set_class_long.restype = ctypes.c_size_t
        set_class_long(hwnd, -14, big_handle)   # GCLP_HICON
        set_class_long(hwnd, -34, small_handle)  # GCLP_HICONSM
    except Exception:
        pass


def _write_crash_log(exc: BaseException) -> Path | None:
    try:
        logs = get_data_dir() / "logs"
        logs.mkdir(parents=True, exist_ok=True)
        report = logs / ("error-" + datetime.now().strftime("%Y%m%d-%H%M%S") + ".log")
        text = (
            f"{APP_NAME} {__version__} 未处理异常\n时间：{datetime.now().isoformat()}\n"
            + redact_text("".join(traceback.format_exception(type(exc), exc, exc.__traceback__)))
        )
        report.write_text(text, encoding="utf-8")
        try:
            logging.getLogger("framevoice.app").critical("unhandled exception; crash report=%s", report)
        except Exception:
            pass
        return report
    except Exception:
        return None


def _run_self_check(argv: list[str]) -> int:
    """无界面自检：资源、随包 FFmpeg、DPAPI、临时目录。供打包验收与排障。"""
    out_path: str | None = None
    for i, arg in enumerate(argv):
        if arg == "--self-check-out" and i + 1 < len(argv):
            out_path = argv[i + 1]
        elif arg.startswith("--self-check-out="):
            out_path = arg.split("=", 1)[1]
    checks: dict[str, dict] = {}
    try:
        import PySide6
        checks["pyside6"] = {"ok": True, "version": PySide6.__version__}
    except Exception as exc:
        checks["pyside6"] = {"ok": False, "error": redact_text(exc)}
    for name in ("app.ico", "app.png"):
        p = asset_path(name)
        checks["asset:" + name] = {"ok": p.is_file(), "path": str(p)}
    try:
        from .core.media import resolve_tools
        tools = resolve_tools()
        checks["ffmpeg_resolve"] = {"ok": True, "ffmpeg": tools.ffmpeg, "ffprobe": tools.ffprobe}
        for label, exe in (("ffmpeg_run", tools.ffmpeg), ("ffprobe_run", tools.ffprobe)):
            try:
                proc = subprocess.run([exe, "-version"], capture_output=True, timeout=20)
                first = (proc.stdout or b"").decode("utf-8", "replace").splitlines()
                checks[label] = {"ok": proc.returncode == 0, "version": first[0] if first else ""}
            except Exception as exc:
                checks[label] = {"ok": False, "error": redact_text(exc)}
    except Exception as exc:
        checks["ffmpeg_resolve"] = {"ok": False, "error": redact_text(exc)}
    try:
        from .common.security import protect_secret, unprotect_secret
        canary = "sk-self-check-canary-" + uuid.uuid4().hex
        checks["dpapi"] = {"ok": unprotect_secret(protect_secret(canary)) == canary}
    except Exception as exc:
        checks["dpapi"] = {"ok": False, "error": redact_text(exc)}
    try:
        base = Path(tempfile.gettempdir())
        probe_dir = base / ("FrameVoiceSelfCheck-" + uuid.uuid4().hex[:8])
        probe_dir.mkdir(mode=0o755, parents=False)
        probe_file = probe_dir / "probe.txt"
        probe_file.write_text("ok", encoding="utf-8")
        ok = probe_file.read_text(encoding="utf-8") == "ok"
        try:
            probe_file.unlink()
            probe_dir.rmdir()
        except (OSError, SystemExit):
            # 探针写入与读取已证明目录可写；个别环境限制删除文件时不把可写性误报为失败。
            pass
        checks["tempdir"] = {"ok": ok, "path": str(base)}
    except Exception as exc:
        checks["tempdir"] = {"ok": False, "error": redact_text(exc)}
    try:
        from .common.paths import bundle_root
        checks["bundle"] = {
            "ok": True, "frozen": bool(getattr(sys, "frozen", False)),
            "bundle_root": str(bundle_root()),
        }
    except Exception as exc:
        checks["bundle"] = {"ok": False, "error": redact_text(exc)}
    ok = all(bool(item.get("ok")) for item in checks.values())
    payload = {"ok": ok, "version": __version__, "checks": checks}
    text = json.dumps(payload, ensure_ascii=False, indent=2) + "\n"
    if out_path:
        try:
            Path(out_path).write_text(text, encoding="utf-8")
        except Exception:
            return 1
    if sys.stdout is not None:
        try:
            sys.stdout.write(text)
            sys.stdout.flush()
        except Exception:
            pass
    return 0 if ok else 1


def main(argv: list[str] | None = None) -> int:
    args = argv if argv is not None else sys.argv
    if "--self-check" in args:
        return _run_self_check(list(args))
    _set_windows_app_id()
    app = QApplication(args)
    from .common.logging_setup import setup_logging

    log_path = setup_logging()
    app_logger = logging.getLogger("framevoice.app")
    app_logger.info(
        "app starting: version=%s python=%s frozen=%s log_file=%s",
        __version__, sys.version.split()[0], bool(getattr(sys, "frozen", False)), log_path,
    )
    prev_thread_hook = getattr(threading, "excepthook", None)

    def _thread_excepthook(args):
        app_logger.error(
            "unhandled exception in thread %s: %r",
            getattr(getattr(args, "thread", None), "name", "?"), args.exc_value,
        )
        if prev_thread_hook is not None:
            prev_thread_hook(args)

    try:
        threading.excepthook = _thread_excepthook
    except Exception:
        pass
    app.aboutToQuit.connect(lambda: app_logger.info("app quit"))
    set_language(SettingsStore().load().ui_language)
    app.setApplicationName(tr(APP_NAME, APP_NAME_EN))
    app.setApplicationDisplayName(tr(APP_DISPLAY_NAME, "FrameVoice · Video Subtitle Studio"))
    app.setOrganizationName(APP_NAME_EN)
    app.setApplicationVersion(__version__)
    apply_application_theme(app)
    icon = asset_path("app.ico")
    app_icon = None
    if icon.is_file():
        app_icon = QIcon(str(icon))
        app.setWindowIcon(app_icon)

    inst_dir = get_data_dir()
    try:
        inst_dir.mkdir(parents=True, exist_ok=True)
    except OSError:
        pass
    lock = QLockFile(str(inst_dir / "app.lock"))
    lock.setStaleLockTime(0)
    if not lock.tryLock(100):
        box = QMessageBox()
        box.setWindowTitle(tr("帧语已在运行", "FrameVoice is already running"))
        box.setIcon(QMessageBox.Icon.Information)
        box.setText(tr("帧语已经打开了。请切换到已打开的窗口。", "FrameVoice is already open. Please switch to the existing window."))
        box.setStandardButtons(QMessageBox.StandardButton.Ok)
        box.exec()
        return 0
    try:
        cleanup_orphan_workdirs(tempfile.gettempdir())
        window = MainWindow()
        if app_icon is not None:
            window.setWindowIcon(app_icon)
        _apply_dark_titlebar(window)
        _apply_windows_window_icons(window, icon)
        window.show()
        return int(app.exec())
    finally:
        lock.unlock()


def run() -> None:
    try:
        raise SystemExit(main())
    except SystemExit:
        raise
    except BaseException as exc:  # 窗口模式（pythonw）下避免无声消失
        log_path = _write_crash_log(exc)
        try:
            app = QApplication.instance() or QApplication(sys.argv)
            msg = QMessageBox()
            msg.setWindowTitle(tr("帧语遇到问题", "FrameVoice encountered a problem"))
            msg.setIcon(QMessageBox.Icon.Critical)
            msg.setText(tr("帧语遇到了一个未处理的问题，需要关闭。", "FrameVoice encountered an unexpected error and needs to close."))
            if log_path is not None:
                msg.setInformativeText(tr("错误日志已写入：\n{path}", "An error log was written to:\n{path}", path=log_path))
            msg.exec()
        except Exception:
            pass
        raise SystemExit(1) from exc


if __name__ == "__main__":
    run()
