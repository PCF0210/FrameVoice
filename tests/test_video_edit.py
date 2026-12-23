from __future__ import annotations

import subprocess

import pytest

from framevoice.core.media import MediaError, probe_media, resolve_tools
from framevoice.core.subtitles import Cue
from framevoice.core.video_edit import (
    edit_video,
    keep_ranges_for_edit,
    remap_cues_for_segments,
)


def test_keep_ranges_and_remap_cues_for_clip_and_delete():
    assert keep_ranges_for_edit(10_000, 2000, 6000) == ((2000, 6000),)
    assert keep_ranges_for_edit(10_000, 2000, 6000, delete=True) == ((0, 2000), (6000, 10_000))
    with pytest.raises(ValueError):
        keep_ranges_for_edit(10_000, 6000, 2000)
    with pytest.raises(ValueError):
        keep_ranges_for_edit(10_000, 0, 10_000, delete=True)
    cues = [Cue(0, 2500, "A"), Cue(3000, 7500, "B"), Cue(8000, 10_000, "C")]
    clipped = remap_cues_for_segments(cues, ((2000, 6000),))
    assert clipped == [Cue(0, 500, "A"), Cue(1000, 4000, "B")]
    deleted = remap_cues_for_segments(cues, ((0, 2000), (6000, 10_000)))
    assert deleted == [
        Cue(0, 2000, "A"),
        Cue(2000, 3500, "B"),
        Cue(4000, 6000, "C"),
    ]


def make_video(path):
    tools = resolve_tools()
    proc = subprocess.run([
        tools.ffmpeg, "-hide_banner", "-loglevel", "error", "-nostdin", "-y",
        "-f", "lavfi", "-i", "testsrc=size=160x90:rate=15:duration=2",
        "-f", "lavfi", "-i", "sine=frequency=440:sample_rate=16000:duration=2",
        "-c:v", "mpeg4", "-q:v", "8", "-c:a", "aac", "-b:a", "48k", "-shortest", str(path),
    ], capture_output=True, timeout=60)
    assert proc.returncode == 0, proc.stderr.decode("utf-8", "replace")[-300:]
    return tools


def test_edit_video_precise_clip_with_subtitle_remap(work_tmp):
    tools = make_video(work_tmp / "source.mp4")
    cues = [Cue(0, 600, "A"), Cue(600, 1000, "B"), Cue(1000, 1600, "C")]
    progress_values: list[int] = []
    result = edit_video(
        work_tmp / "source.mp4", work_tmp / "clip.mp4", 500, 1200,
        mode="precise", cues=cues, tools=tools, timeout=60,
        progress=progress_values.append,
    )
    info = probe_media(result.output_path, tools)
    assert info.has_video and info.has_audio
    assert abs(info.duration_ms - 700) <= 180
    assert result.cues == [Cue(0, 100, "A"), Cue(100, 500, "B"), Cue(500, 700, "C")]
    assert progress_values and progress_values[-1] == 100
    with pytest.raises(MediaError):
        edit_video(result.output_path, result.output_path, 0, 100, tools=tools)


def test_edit_video_delete_middle_segment_and_join(work_tmp):
    tools = make_video(work_tmp / "source2.mp4")
    cues = [Cue(0, 600, "A"), Cue(600, 1000, "B"), Cue(1000, 1600, "C")]
    result = edit_video(
        work_tmp / "source2.mp4", work_tmp / "joined.mp4", 600, 1200,
        delete=True, mode="precise", cues=cues, tools=tools, timeout=60,
    )
    info = probe_media(result.output_path, tools)
    assert abs(info.duration_ms - 1400) <= 260
    assert result.keep_ranges == ((0, 600), (1200, 2000))
    assert result.cues == [Cue(0, 600, "A"), Cue(600, 1000, "C")]
    with pytest.raises(ValueError):
        edit_video(work_tmp / "source2.mp4", work_tmp / "bad.mp4", 600, 1200, delete=True, mode="fast", tools=tools)
