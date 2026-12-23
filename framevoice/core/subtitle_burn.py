"""把字幕与 ASS 样式硬编码进视频画面（FFmpeg libass + H.264/AAC）。"""

from __future__ import annotations

import os
import subprocess
import tempfile
import uuid
from dataclasses import dataclass
from pathlib import Path

from .media import MediaError, MediaTools, _CREATE_NO_WINDOW, _decode, _last_meaningful_line, probe_media, resolve_tools
from .subtitle_formats import STYLE_BY_ID, build_ass
from .subtitle_edit import SubtitleEditError
from .subtitles import Cue
from ..common.i18n import tr


@dataclass(frozen=True)
class BurnResult:
    output_path: str
    cue_count: int
    style_id: str


def _run_ffmpeg(args: list[str], *, cwd: str, timeout: float) -> None:
    try:
        proc = subprocess.run(
            args,
            cwd=cwd,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            timeout=timeout,
            creationflags=_CREATE_NO_WINDOW if os.name == "nt" else 0,
        )
    except subprocess.TimeoutExpired as exc:
        raise MediaError(tr("字幕烧录超时，可尝试缩短视频或降低输出分辨率", "Subtitle burn timed out; try a shorter video or a lower output resolution")) from exc
    except OSError as exc:
        raise MediaError(tr("无法启动 FFmpeg：{error}", "Could not start FFmpeg: {error}", error=exc)) from exc
    if proc.returncode != 0:
        detail = _last_meaningful_line(_decode(proc.stderr or b""))
        raise MediaError(tr("字幕烧录失败：{detail}", "Subtitle burn failed: {detail}", detail=detail or tr("FFmpeg 未返回错误详情", "FFmpeg returned no error details")))


def burn_subtitles(
    source: str | os.PathLike,
    output: str | os.PathLike,
    cues: list[Cue],
    *,
    style_id: str = "classic",
    title: str = "",
    tools: MediaTools | None = None,
    timeout: float | None = None,
) -> BurnResult:
    """把当前字幕烧进视频；使用临时 ASS 与临时输出，成功后原子替换目标文件。"""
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

    with tempfile.TemporaryDirectory(prefix="framevoice-burn-") as workdir:
        # 使用固定 ASCII 文件名并在临时目录作为 cwd 执行，避免 Windows 盘符冒号、
        # 单引号和中文路径在 libavfilter 滤镜语法中的多层转义问题。
        Path(workdir, "burn.ass").write_text(ass_payload, encoding="utf-8", newline="\n")
        args = [
            tools.ffmpeg, "-hide_banner", "-loglevel", "error", "-nostdin", "-y",
            "-i", str(src),
            "-map", "0:v:0", "-map", "0:a:0?",
            "-vf", "ass=filename=burn.ass",
            "-c:v", "libx264", "-preset", "medium", "-crf", "20",
            "-c:a", "aac", "-b:a", "160k",
        ]
        if suffix.lower() in {".mp4", ".m4v", ".mov"}:
            args.extend(["-movflags", "+faststart"])
        args.append(str(temp))
        if timeout is None:
            timeout = max(300.0, duration / 1000.0 * 8.0)
        try:
            _run_ffmpeg(args, cwd=workdir, timeout=timeout)
            if not temp.is_file() or temp.stat().st_size <= 0:
                raise MediaError(tr("字幕烧录完成但输出文件为空", "Subtitle burn finished but the output file is empty"))
            os.replace(temp, dst)
        finally:
            try:
                temp.unlink(missing_ok=True)
            except OSError:
                pass
    return BurnResult(str(dst), len(cue_list), style_id)
