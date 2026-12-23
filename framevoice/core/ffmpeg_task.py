"""可取消、带进度的 FFmpeg 子进程执行器（通过 `-progress pipe:1` 获取实时位置）。"""

from __future__ import annotations

import os
import queue
import subprocess
import tempfile
import threading
import time
from typing import Callable

from ..common.i18n import tr
from .media import MediaCancelled, MediaError, _CREATE_NO_WINDOW, _decode, _last_meaningful_line


def run_ffmpeg_process(
    args: list[str],
    *,
    timeout: float,
    duration_ms: int | None = None,
    progress: Callable[[int], None] | None = None,
    cancel_event: threading.Event | None = None,
    cwd: str | None = None,
    failure_prefix: str | None = None,
    timeout_message: str | None = None,
) -> None:
    """运行 FFmpeg，解析 stdout 进度；取消会终止并清理临时输出，stderr 不占管道。"""
    if cancel_event is not None and cancel_event.is_set():
        raise MediaCancelled(tr("已取消", "Cancelled"))
    stderr_file = tempfile.TemporaryFile(mode="w+b")
    proc: subprocess.Popen | None = None
    started = time.monotonic()
    last_percent = -1
    try:
        proc = subprocess.Popen(
            args,
            cwd=cwd,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=stderr_file,
            text=True,
            encoding="utf-8",
            errors="replace",
            bufsize=1,
            creationflags=_CREATE_NO_WINDOW if os.name == "nt" else 0,
        )
        lines: queue.Queue[str | None] = queue.Queue()

        def reader() -> None:
            try:
                if proc is not None and proc.stdout is not None:
                    for raw_line in proc.stdout:
                        lines.put(raw_line)
            finally:
                lines.put(None)

        thread = threading.Thread(target=reader, name="framevoice-ffmpeg-progress", daemon=True)
        thread.start()
        out_time_us: int | None = None
        ended = False
        while True:
            if cancel_event is not None and cancel_event.is_set():
                _terminate(proc)
                raise MediaCancelled(tr("已取消", "Cancelled"))
            if time.monotonic() - started > timeout:
                _terminate(proc)
                raise MediaError(timeout_message or tr("FFmpeg 处理超时", "FFmpeg processing timed out"))
            try:
                line = lines.get(timeout=0.1)
            except queue.Empty:
                if proc.poll() is not None and not thread.is_alive():
                    break
                continue
            if line is None:
                break
            text = line.strip()
            if text.startswith("out_time_us=") or text.startswith("out_time_ms="):
                try:
                    # FFmpeg 的 out_time_us/out_time_ms 数值均表示微秒。
                    out_time_us = int(text.split("=", 1)[1].strip())
                except ValueError:
                    pass
            elif text.startswith("progress="):
                ended = text.split("=", 1)[1].strip() == "end"
            if progress is not None and duration_ms and duration_ms > 0 and out_time_us is not None:
                percent = max(0, min(99, int(round(out_time_us / (int(duration_ms) * 10.0)))))
                if percent != last_percent:
                    last_percent = percent
                    progress(percent)
        returncode = proc.wait()
        stderr_file.seek(0)
        raw_error = stderr_file.read()
        if returncode != 0:
            detail = _last_meaningful_line(_decode(raw_error or b""))
            prefix = failure_prefix or tr("FFmpeg 处理失败", "FFmpeg processing failed")
            raise MediaError(f"{prefix}: {detail}" if detail else prefix)
        if progress is not None and (ended or returncode == 0):
            progress(100)
    except (MediaCancelled, MediaError):
        raise
    except OSError as exc:
        raise MediaError(tr("无法启动 FFmpeg：{error}", "Could not start FFmpeg: {error}", error=exc)) from exc
    finally:
        if proc is not None and proc.poll() is None:
            _terminate(proc)
        try:
            if proc is not None and proc.stdout is not None:
                proc.stdout.close()
        except Exception:
            pass
        stderr_file.close()


def _terminate(proc: subprocess.Popen) -> None:
    try:
        if proc.poll() is None:
            proc.terminate()
            try:
                proc.wait(timeout=3.0)
            except subprocess.TimeoutExpired:
                proc.kill()
                proc.wait(timeout=3.0)
    except Exception:
        pass
