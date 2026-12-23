from __future__ import annotations

import subprocess
import threading

import pytest

from framevoice.core.media import MediaCancelled, MediaError, probe_media, resolve_tools
from framevoice.core.subtitle_burn import burn_subtitles
from framevoice.core.subtitles import Cue


def test_burn_subtitles_rejects_source_overwrite_and_empty_cues(work_tmp):
    source = work_tmp / "source.mp4"
    source.write_bytes(b"placeholder")
    with pytest.raises(MediaError, match="不能覆盖源视频"):
        burn_subtitles(source, source, [Cue(0, 1000, "字幕")])
    with pytest.raises(MediaError, match="还没有字幕"):
        burn_subtitles(source, work_tmp / "out.mp4", [])


def test_burn_subtitles_real_ffmpeg_renders_ass_into_exported_video(work_tmp):
    try:
        tools = resolve_tools()
    except Exception as exc:
        pytest.skip(f"FFmpeg unavailable: {exc}")
    filters = subprocess.run(
        [tools.ffmpeg, "-hide_banner", "-filters"], capture_output=True, timeout=20,
    )
    if filters.returncode != 0 or b" ass " not in filters.stdout:
        pytest.skip("FFmpeg build has no libass filter")
    source = work_tmp / "源 视频.mp4"
    generated = subprocess.run(
        [
            tools.ffmpeg, "-hide_banner", "-loglevel", "error", "-nostdin", "-y",
            "-f", "lavfi", "-i", "color=c=0x162820:s=480x270:d=1.2:r=24",
            "-f", "lavfi", "-i", "sine=frequency=440:duration=1.2",
            "-c:v", "libx264", "-pix_fmt", "yuv420p", "-c:a", "aac", "-shortest", str(source),
        ],
        capture_output=True, timeout=40,
    )
    if generated.returncode != 0 or not source.is_file():
        pytest.skip("FFmpeg sample generation failed")

    output = work_tmp / "烧录 输出.mp4"
    cancel_event = threading.Event()
    cancel_event.set()
    cancelled_output = work_tmp / "cancelled.mp4"
    with pytest.raises(MediaCancelled):
        burn_subtitles(
            source, cancelled_output, [Cue(100, 1000, "帧语")],
            cancel_event=cancel_event,
        )
    assert not cancelled_output.exists()

    progress_values: list[int] = []
    result = burn_subtitles(
        source,
        output,
        [Cue(100, 1000, "帧语 FrameVoice"), Cue(1000, 1150, "字幕烧录")],
        style_id="short_video",
        title="烧录测试",
        progress=progress_values.append,
    )
    assert result.output_path == str(output.resolve())
    assert result.cue_count == 2 and result.style_id == "short_video"
    assert output.is_file() and output.stat().st_size > 1000
    info = probe_media(output, tools)
    assert info.has_video and info.has_audio
    assert info.audio_codec == "aac"
    assert info.duration_ms >= 900
    assert progress_values and progress_values[-1] == 100
    assert all(0 <= value <= 100 for value in progress_values)
    codecs = subprocess.run(
        [tools.ffprobe, "-v", "error", "-show_entries", "stream=codec_name", "-of", "default=noprint_wrappers=1:nokey=1", str(output)],
        capture_output=True, timeout=20,
    )
    assert codecs.returncode == 0
    assert set(codecs.stdout.decode("utf-8", "replace").split()) == {"h264", "aac"}
    # 临时烧录像/ASS 不留在输出目录。
    assert [p.name for p in work_tmp.iterdir() if p.name.startswith(".")] == []
