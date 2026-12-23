"""简单视频剪辑：入点/出点导出片段、删除区间拼接，并同步裁切字幕时间。"""

from __future__ import annotations

import os
import threading
import uuid
from dataclasses import dataclass
from pathlib import Path

from .ffmpeg_task import run_ffmpeg_process
from .media import MediaError, MediaTools, probe_media, resolve_tools
from .subtitles import Cue


@dataclass(frozen=True)
class VideoEditResult:
    output_path: str
    cues: list[Cue]
    duration_ms: int
    keep_ranges: tuple[tuple[int, int], ...]


def keep_ranges_for_edit(duration_ms: int, start_ms: int, end_ms: int, *, delete: bool = False) -> tuple[tuple[int, int], ...]:
    start = max(0, min(int(start_ms), int(duration_ms)))
    end = max(0, min(int(end_ms), int(duration_ms)))
    if end <= start:
        raise ValueError("剪辑结束时间必须晚于开始时间")
    if not delete:
        return ((start, end),)
    ranges: list[tuple[int, int]] = []
    if start > 0:
        ranges.append((0, start))
    if end < duration_ms:
        ranges.append((end, int(duration_ms)))
    if not ranges:
        raise ValueError("不能删除整个视频的全部内容")
    return tuple(ranges)


def remap_cues_for_segments(cues: list[Cue], keep_ranges: list[tuple[int, int]] | tuple[tuple[int, int], ...]) -> list[Cue]:
    """把原字幕裁切到保留的媒体区间，并映射到导出后的新时间轴。"""
    result: list[Cue] = []
    offset = 0
    for seg_start, seg_end in keep_ranges:
        seg_len = max(0, seg_end - seg_start)
        for cue in cues:
            start = max(cue.start_ms, seg_start)
            end = min(cue.end_ms, seg_end)
            if end <= start:
                continue
            result.append(Cue(
                offset + (start - seg_start),
                offset + (end - seg_start),
                cue.text,
            ))
        offset += seg_len
    result.sort(key=lambda c: (c.start_ms, c.end_ms))
    return result


def _s(ms: int) -> str:
    return f"{ms / 1000.0:.3f}"


def _run_ffmpeg(
    args: list[str], *, timeout: float, duration_ms: int,
    progress=None, cancel_event: threading.Event | None = None,
) -> None:
    run_ffmpeg_process(
        args,
        timeout=timeout,
        duration_ms=duration_ms,
        progress=progress,
        cancel_event=cancel_event,
        failure_prefix="视频剪辑失败",
        timeout_message="视频剪辑超时",
    )


def edit_video(
    source: str | os.PathLike,
    output: str | os.PathLike,
    start_ms: int,
    end_ms: int,
    *,
    delete: bool = False,
    mode: str = "precise",
    cues: list[Cue] | None = None,
    tools: MediaTools | None = None,
    timeout: float | None = None,
    progress=None,
    cancel_event: threading.Event | None = None,
) -> VideoEditResult:
    """导出片段或删除区间后拼接。mode=precise 重新编码，fast 仅用于单片段流复制。"""
    src = Path(source).expanduser().resolve()
    dst = Path(output).expanduser().resolve()
    if not src.is_file():
        raise MediaError("找不到源视频文件")
    if src == dst:
        raise MediaError("输出文件不能覆盖源视频，请选择新的文件名")
    if mode not in {"precise", "fast"}:
        raise ValueError("mode 只能是 precise 或 fast")
    if delete and mode == "fast":
        raise ValueError("删除区间后拼接需要使用精确重编码模式")
    tools = tools or resolve_tools()
    info = probe_media(src, tools)
    if not info.has_video:
        raise MediaError("该文件没有视频画面，无法执行视频剪辑")
    duration = int(info.duration_ms)
    ranges = keep_ranges_for_edit(duration, start_ms, end_ms, delete=delete)
    out_duration = sum(b - a for a, b in ranges)
    dst.parent.mkdir(parents=True, exist_ok=True)
    temp = dst.with_name(f".{dst.stem}.{uuid.uuid4().hex[:8]}.tmp{dst.suffix or '.mp4'}")
    common_tail = ["-movflags", "+faststart", "-y", str(temp)]
    if not delete:
        seg_start, seg_end = ranges[0]
        length = seg_end - seg_start
        if mode == "fast":
            args = [
                tools.ffmpeg, "-hide_banner", "-loglevel", "error", "-nostdin", "-nostats", "-progress", "pipe:1", "-y",
                "-ss", _s(seg_start), "-i", str(src), "-t", _s(length),
                "-map", "0:v:0?", "-map", "0:a:0?", "-c", "copy",
                "-avoid_negative_ts", "make_zero", "-movflags", "+faststart", str(temp),
            ]
        else:
            args = [
                tools.ffmpeg, "-hide_banner", "-loglevel", "error", "-nostdin", "-nostats", "-progress", "pipe:1", "-y",
                "-ss", _s(seg_start), "-i", str(src), "-t", _s(length),
                "-map", "0:v:0?", "-map", "0:a:0?",
                "-c:v", "libx264", "-preset", "veryfast", "-crf", "20",
                "-c:a", "aac", "-b:a", "160k", *common_tail,
            ]
    else:
        if not info.has_audio:
            raise MediaError("删除区间并拼接需要视频包含音轨")
        parts: list[str] = []
        concat_inputs: list[str] = []
        for idx, (seg_start, seg_end) in enumerate(ranges):
            parts.append(
                f"[0:v:0]trim=start={_s(seg_start)}:end={_s(seg_end)},setpts=PTS-STARTPTS[v{idx}]"
            )
            parts.append(
                f"[0:a:0]atrim=start={_s(seg_start)}:end={_s(seg_end)},asetpts=PTS-STARTPTS[a{idx}]"
            )
            concat_inputs.append(f"[v{idx}][a{idx}]")
        filter_complex = ";".join(parts) + f";{''.join(concat_inputs)}concat=n={len(ranges)}:v=1:a=1[vout][aout]"
        args = [
            tools.ffmpeg, "-hide_banner", "-loglevel", "error", "-nostdin", "-nostats", "-progress", "pipe:1", "-y",
            "-i", str(src), "-filter_complex", filter_complex,
            "-map", "[vout]", "-map", "[aout]",
            "-c:v", "libx264", "-preset", "veryfast", "-crf", "20",
            "-c:a", "aac", "-b:a", "160k", *common_tail,
        ]
    if timeout is None:
        timeout = max(300.0, duration / 1000.0 * 5.0)
    try:
        _run_ffmpeg(
            args, timeout=timeout, duration_ms=out_duration,
            progress=progress, cancel_event=cancel_event,
        )
        if not temp.is_file() or temp.stat().st_size <= 0:
            raise MediaError("视频剪辑完成但输出文件为空")
        os.replace(temp, dst)
    finally:
        try:
            temp.unlink(missing_ok=True)
        except OSError:
            pass
    mapped_cues = remap_cues_for_segments(list(cues or []), ranges)
    return VideoEditResult(str(dst), mapped_cues, out_duration, ranges)
