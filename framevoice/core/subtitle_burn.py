"""把字幕与 ASS 样式硬编码进视频画面（FFmpeg libass + H.264/AAC）。"""

from __future__ import annotations

import logging
import os
import time
import tempfile
import threading
import uuid
from dataclasses import dataclass
from pathlib import Path

from .ffmpeg_task import run_ffmpeg_process
from .media import MediaError, MediaTools, probe_media, resolve_tools
from .subtitle_formats import STYLE_BY_ID, build_ass
from .subtitle_edit import SubtitleEditError
from .subtitles import Cue
from ..common.i18n import tr
from ..common.security import redact_text

_log = logging.getLogger("framevoice.core.burn")


@dataclass(frozen=True)
class BurnResult:
    output_path: str
    cue_count: int
    style_id: str


def _run_ffmpeg(
    args: list[str], *, cwd: str, timeout: float, duration_ms: int,
    progress=None, cancel_event: threading.Event | None = None,
) -> None:
    run_ffmpeg_process(
        args,
        cwd=cwd,
        timeout=timeout,
        duration_ms=duration_ms,
        progress=progress,
        cancel_event=cancel_event,
        failure_prefix=tr("字幕烧录失败", "Subtitle burn failed"),
        timeout_message=tr("字幕烧录超时，可尝试缩短视频或降低输出分辨率", "Subtitle burn timed out; try a shorter video or a lower output resolution"),
    )


def burn_subtitles(
    source: str | os.PathLike,
    output: str | os.PathLike,
    cues: list[Cue],
    *,
    style_id: str = "classic",
    title: str = "",
    tools: MediaTools | None = None,
    timeout: float | None = None,
    progress=None,
    cancel_event: threading.Event | None = None,
    video_codec: str = "libx264",
    preset: str = "medium",
    crf: int = 20,
    audio_codec: str = "aac",
    audio_bitrate: str = "160k",
    copy_audio: bool = False,
) -> BurnResult:
    """把当前字幕烧进视频；使用临时 ASS 与临时输出，成功后原子替换目标文件。

    默认仍是 H.264(libx264, crf=20, medium) + AAC 160k；可通过参数覆盖编码器/码率，或
    ``copy_audio=True`` 直接复制源音轨不重新编码（硬字幕烧录仍需重新编码视频画面）。
    """
    src = Path(source).expanduser().resolve()
    dst = Path(output).expanduser().resolve()
    if src == dst:
        raise MediaError(tr("输出文件不能覆盖源视频，请选择新的文件名", "The output cannot overwrite the source video; choose a new filename"))
    if not src.is_file():
        raise MediaError(tr("找不到源视频文件", "Source video file was not found"))
    cue_list = list(cues)
    if not cue_list:
        raise MediaError(tr("还没有字幕可烧录", "There are no subtitles to burn yet"))
    if style_id not in STYLE_BY_ID:
        raise SubtitleEditError(tr("未知的 ASS 样式模板：{style}", "Unknown ASS style template: {style}", style=style_id))
    try:
        ass_payload = build_ass(cue_list, style_id, title=title or src.stem)
    except SubtitleEditError as exc:
        raise MediaError(tr("字幕格式无法烧录：{error}", "Subtitles cannot be burned because their format is invalid: {error}", error=exc)) from exc

    tools = tools or resolve_tools()
    info = probe_media(src, tools)
    if not info.has_video:
        raise MediaError(tr("该文件没有视频画面，无法烧录字幕", "This file has no video track, so subtitles cannot be burned"))
    duration = max(1, int(info.duration_ms))
    dst.parent.mkdir(parents=True, exist_ok=True)
    suffix = dst.suffix or ".mp4"
    temp = dst.with_name(f".{dst.stem}.{uuid.uuid4().hex[:8]}.tmp{suffix}")

    workdir = tempfile.mkdtemp(prefix="framevoice-burn-")
    try:
        # 使用固定 ASCII 文件名并在临时目录作为 cwd 执行，避免 Windows 盘符冒号、
        # 单引号和中文路径在 libavfilter 滤镜语法中的多层转义问题。
        Path(workdir, "burn.ass").write_text(ass_payload, encoding="utf-8", newline="\n")
        import re as _re

        vc = _re.sub(r"[^A-Za-z0-9_\-]", "", str(video_codec)) or "libx264"
        ac = _re.sub(r"[^A-Za-z0-9_\-]", "", str(audio_codec)) or "aac"
        ab = _re.sub(r"[^A-Za-z0-9_\-]", "", str(audio_bitrate)) or "160k"
        args = [
            tools.ffmpeg, "-hide_banner", "-loglevel", "error", "-nostdin", "-y",
            "-nostats", "-progress", "pipe:1",
            "-i", str(src),
            "-map", "0:v:0", "-map", "0:a:0?",
            "-vf", "ass=filename=burn.ass",
            "-c:v", vc, "-preset", str(preset), "-crf", str(int(crf)),
        ]
        if copy_audio:
            args.extend(["-c:a", "copy"])
        else:
            args.extend(["-c:a", ac, "-b:a", ab])
        if suffix.lower() in {".mp4", ".m4v", ".mov"}:
            args.extend(["-movflags", "+faststart"])
        args.append(str(temp))
        if timeout is None:
            timeout = max(300.0, duration / 1000.0 * 8.0)
        t0 = time.monotonic()
        _log.info(
            "burn start: duration_ms=%d cues=%d video_codec=%s copy_audio=%s",
            duration, len(cue_list), vc, bool(copy_audio),
        )
        try:
            try:
                _run_ffmpeg(
                    args, cwd=workdir, timeout=timeout, duration_ms=duration,
                    progress=progress, cancel_event=cancel_event,
                )
            except Exception as exc:
                _log.warning("burn failed: %s", redact_text(str(exc), limit=300))
                raise
            if not temp.is_file() or temp.stat().st_size <= 0:
                _log.warning("burn produced empty output file")
                raise MediaError(tr("字幕烧录完成但输出文件为空", "Subtitle burn finished but the output file is empty"))
            os.replace(temp, dst)
            _log.info(
                "burn done: size_bytes=%d elapsed_ms=%d",
                dst.stat().st_size, round((time.monotonic() - t0) * 1000),
            )
        finally:
            try:
                temp.unlink(missing_ok=True)
            except (Exception, SystemExit):
                pass
    finally:
        try:
            import shutil

            shutil.rmtree(workdir, ignore_errors=True)
        except (Exception, SystemExit):
            pass
    return BurnResult(str(dst), len(cue_list), style_id)
