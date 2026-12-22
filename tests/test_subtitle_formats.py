from __future__ import annotations

import json

import pytest

from framevoice.core.subtitle_edit import SubtitleEditError
from framevoice.core.subtitle_formats import (
    STYLE_BY_ID,
    export_subtitle_file,
    build_ass,
    build_json,
    build_lrc,
    build_ssa,
    build_vtt,
    render_format,
)
from framevoice.core.subtitles import Cue


def sample_cues():
    return [
        Cue(0, 1500, "你好 <world>\n第二行"),
        Cue(3_723_004, 3_725_500, "Hello & bye"),
    ]


def test_vtt_output_structure_time_and_escaping():
    text = build_vtt(sample_cues())
    assert text.startswith("WEBVTT\n\n1\n00:00:00.000 --> 00:00:01.500\n")
    assert "你好 &lt;world&gt;\n第二行" in text
    assert "01:02:03.004 --> 01:02:05.500" in text
    assert "Hello &amp; bye" in text
    assert "\n\n2\n" in text


def test_ass_and_ssa_output_with_style_templates():
    cues = sample_cues()
    ass = build_ass(cues, "classic", title="demo")
    assert "[Script Info]" in ass and "ScriptType: v4.00+" in ass
    assert "[V4+ Styles]" in ass
    assert "Style: Default,Microsoft YaHei,54,&H00FFFFFF" in ass
    assert "Dialogue: 0,0:00:00.00,0:00:01.50,Default,,0,0,0,,你好 <world>\\N第二行" in ass
    assert "0:00:01.50,0:00:01.50" not in ass
    bold = build_ass(cues, "short_video", title="demo")
    assert "Style: Default,Microsoft YaHei,70,&H005CE4FF" in bold
    assert "WrapStyle: 0" in bold
    ssa = build_ssa(cues, "cinema", title="demo")
    assert "ScriptType: v4.00" in ssa and "v4.00+" not in ssa
    assert "[V4 Styles]" in ssa and "Dialogue: Marked=0,0:00:00.00" in ssa
    with pytest.raises(SubtitleEditError):
        build_ass(cues, "missing-style")


def test_lrc_and_json_output():
    cues = [Cue(0, 1500, "第一句\n换行"), Cue(3_723_004, 3_725_500, "Second")]
    lrc = build_lrc(cues, title="demo")
    assert lrc.startswith("[ti:demo]\n[by:FrameVoice]\n")
    assert "[00:00.00]第一句 换行" in lrc  # LRC 使用开始时间标签
    assert "[62:03.00]Second" in lrc
    data = json.loads(build_json(cues, title="demo", style_id="classic"))
    assert data["format"] == "framevoice-subtitles-v1"
    assert data["title"] == "demo" and data["style_template"] == "classic"
    assert data["cues"][0] == {
        "index": 1, "start_ms": 0, "end_ms": 1500,
        "start": "00:00:00.000", "end": "00:00:01.500", "text": "第一句\n换行",
    }


def test_render_format_and_export_files(work_tmp):
    cues = sample_cues()
    assert render_format(cues, "srt").startswith("1\n00:00:00,000 --> 00:00:01,500\n")
    assert "WEBVTT" in render_format(cues, "vtt")
    with pytest.raises(SubtitleEditError):
        render_format(cues, "docx")
    for fmt in ("srt", "vtt", "ass", "ssa", "lrc", "json"):
        target = export_subtitle_file(work_tmp / f"out.{fmt}", cues, fmt, title="demo", style_id="classic")
        assert target.is_file() and target.stat().st_size > 0
    with pytest.raises(SubtitleEditError):
        export_subtitle_file(work_tmp / "bad.srt", [Cue(0, 0, "x")], "srt")
    assert "classic" in STYLE_BY_ID
