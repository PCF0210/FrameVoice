from __future__ import annotations

import json

import pytest

from framevoice.core.subtitle_edit import SubtitleEditError
from framevoice.core.subtitle_formats import (
    build_ass,
    build_json,
    build_lrc,
    build_ssa,
    build_vtt,
    export_subtitle_file,
    load_subtitle_file,
    parse_ass,
    parse_json_subtitles,
    parse_lrc,
    parse_vtt,
)
from framevoice.core.subtitles import Cue


CUES = [
    Cue(0, 1200, "Hello\nworld & <literal>"),
    Cue(1500, 3500, "帧语字幕。"),
]


def test_vtt_and_json_roundtrip_preserve_text_and_timing():
    assert parse_vtt(build_vtt(CUES)) == CUES
    assert parse_json_subtitles(build_json(CUES, title="demo")) == CUES


def test_ass_and_ssa_roundtrip_unescape_text_and_format():
    cues = [Cue(0, 1200, "Hello\n{literal}\\path"), Cue(1500, 3500, "第二行")]
    for payload, legacy in ((build_ass(cues), False), (build_ssa(cues), True)):
        loaded = parse_ass(payload, legacy=legacy)
        assert loaded == cues


def test_lrc_roundtrip_and_multiple_tags_offset_merge():
    assert parse_lrc(build_lrc(CUES)) == [
        Cue(0, 1500, "Hello world & <literal>"),
        Cue(1500, 4500, "帧语字幕。"),
    ]
    payload = "[offset:100]\n[00:01.00][00:03.00]Same text\n[00:02.50]Second\n[00:04.00]<00:04.00>Third"
    loaded = parse_lrc(payload)
    assert loaded == [
        Cue(1100, 2600, "Same text"),
        Cue(2600, 3100, "Second"),
        Cue(3100, 4100, "Same text"),
        Cue(4100, 7100, "Third"),
    ]


def test_vtt_notes_settings_and_ass_override_tags_are_handled():
    vtt = """WEBVTT

NOTE ignored block

cue-id
00:00:01.250 --> 00:00:03.500 line:90% align:center
<v Speaker><i>Hello</i> &amp; welcome

00:04.000 --> 00:05.000
第二句
"""
    assert parse_vtt(vtt) == [
        Cue(1250, 3500, "Hello & welcome"),
        Cue(4000, 5000, "第二句"),
    ]
    ass = """[Events]
Format: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text
Dialogue: 0,0:00:01.00,0:00:03.25,Default,,0,0,0,,{\\b1}Hello\\Nworld{\\b0}
Comment: 0,0:00:03.00,0:00:04.00,Default,,0,0,0,,ignored
"""
    assert parse_ass(ass) == [Cue(1000, 3250, "Hello\nworld")]


def test_load_subtitle_file_dispatches_by_extension_and_rejects_bad_input(work_tmp):
    expected = {
        ".srt": "1\n00:00:00,000 --> 00:00:01,200\nHello\n",
        ".vtt": build_vtt(CUES[:1]),
        ".ass": build_ass(CUES[:1]),
        ".ssa": build_ssa(CUES[:1]),
        ".lrc": build_lrc(CUES[:1]),
        ".json": json.dumps({"cues": [{"start_ms": 0, "end_ms": 1200, "text": "Hello"}]}),
    }
    for idx, (suffix, content) in enumerate(expected.items()):
        path = work_tmp / f"input-{idx}{suffix}"
        path.write_text(content, encoding="utf-8")
        loaded = load_subtitle_file(path)
        assert loaded and loaded[0].start_ms == 0
    with pytest.raises(SubtitleEditError):
        load_subtitle_file(work_tmp / "bad.txt")
    (work_tmp / "broken.vtt").write_text("not vtt", encoding="utf-8")
    with pytest.raises(SubtitleEditError):
        load_subtitle_file(work_tmp / "broken.vtt")
    with pytest.raises(SubtitleEditError):
        parse_json_subtitles('{"cues":[{"start_ms":0,"end_ms":1000,"text":""}]}')
