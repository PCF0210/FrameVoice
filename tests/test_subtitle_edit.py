from __future__ import annotations

import pytest

from framevoice.core.subtitle_edit import (
    SubtitleEditError,
    format_timecode,
    insert_cue_at,
    join_subtitle_text,
    merge_cues,
    parse_srt,
    parse_timecode,
    render_srt,
    save_srt_file,
    split_cue,
    split_cue_at_text,
    validate_cues,
)
from framevoice.core.subtitles import Cue, build_srt


def test_parse_srt_roundtrip_bom_crlf_and_multiline(work_tmp):
    cues = [
        Cue(0, 1200, "第一行\n第二行"),
        Cue(1300, 2500, "Hello, world!"),
        Cue(86_400_500, 86_402_000, "超过一天"),
    ]
    srt = build_srt(cues)
    parsed = parse_srt("\ufeff" + srt.replace("\n", "\r\n"))
    assert parsed == cues
    assert parse_srt("") == []
    assert render_srt(parsed) == srt


def test_parse_timecode_and_srt_errors():
    assert parse_timecode("00:00:01,250") == 1250
    assert parse_timecode("01:02:03.4") == 3_723_400
    assert format_timecode(3_723_004) == "01:02:03,004"
    with pytest.raises(SubtitleEditError):
        parse_timecode("abc")
    with pytest.raises(SubtitleEditError):
        parse_srt("1\n00:00:02,000 --> 00:00:01,000\n倒序")
    with pytest.raises(SubtitleEditError):
        parse_srt("1\nnot a timestamp\n文本")
    with pytest.raises(SubtitleEditError):
        parse_srt("1\n00:00:01,000 --> 00:00:02,000\n")
    with pytest.raises(SubtitleEditError):
        parse_srt(
            "1\n00:00:01,000 --> 00:00:03,000\nA\n\n"
            "2\n00:00:02,500 --> 00:00:04,000\nB"
        )


def test_validate_and_render_reject_invalid_edits():
    with pytest.raises(SubtitleEditError):
        validate_cues([Cue(0, 0, "x")])
    with pytest.raises(SubtitleEditError):
        validate_cues([Cue(0, 1000, "   ")])
    with pytest.raises(SubtitleEditError):
        validate_cues([Cue(0, 1000, "a"), Cue(900, 1500, "b")])
    # 相邻允许，有间隙允许
    assert validate_cues([Cue(0, 1000, "a"), Cue(1000, 1500, "b")]) is None
    with pytest.raises(SubtitleEditError):
        validate_cues([Cue(-1, 1000, "a")])


def test_split_cue_by_time_ratio():
    cue = Cue(0, 4000, "今天天气不错，我们出去走走吧。")
    left, right = split_cue(cue, 2000)
    assert left.start_ms == 0 and left.end_ms == 2000
    assert right.start_ms == 2000 and right.end_ms == 4000
    assert join_subtitle_text(left.text, right.text) == cue.text
    assert split_cue(Cue(0, 1000, "Hello world"), 500)[0].text == "Hello"
    with pytest.raises(SubtitleEditError):
        split_cue(cue, 0)
    with pytest.raises(SubtitleEditError):
        split_cue(Cue(0, 1000, "字"), 500)
    with pytest.raises(SubtitleEditError):
        split_cue(Cue(0, 1000, ""), 500)


def test_split_cue_at_text_cursor_position():
    cue = Cue(0, 4000, "今天天气不错，我们出去走走吧。")
    cut = cue.text.index("我们")
    left, right = split_cue_at_text(cue, cut, 3000)
    assert left == Cue(0, 3000, "今天天气不错，")
    assert right == Cue(3000, 4000, "我们出去走走吧。")
    # 没有播放位置时按两侧可见字符数量比例估算时间
    left2, right2 = split_cue_at_text(Cue(0, 4000, "abcd efgh"), 5)
    assert (left2.start_ms, left2.end_ms, left2.text) == (0, 2000, "abcd")
    assert (right2.start_ms, right2.end_ms, right2.text) == (2000, 4000, "efgh")
    # 已有换行时在内部拆分仍保留两侧多行文本
    multi = Cue(0, 3000, "第一行\n第二行")
    left3, right3 = split_cue_at_text(multi, multi.text.index("第二行"), 1500)
    assert left3.text == "第一行" and right3.text == "第二行"
    with pytest.raises(SubtitleEditError):
        split_cue_at_text(cue, 0, 1000)
    with pytest.raises(SubtitleEditError):
        split_cue_at_text(cue, len(cue.text), 1000)
    with pytest.raises(SubtitleEditError):
        split_cue_at_text(cue, cut, 0)
    with pytest.raises(SubtitleEditError):
        split_cue_at_text(Cue(0, 1, "ab"), 1)


def test_merge_cues_mixed_language_spacing():
    merged = merge_cues(Cue(0, 1000, "你好，"), Cue(1000, 2200, "世界"))
    assert (merged.start_ms, merged.end_ms) == (0, 2200)
    assert merged.text == "你好，世界"
    assert merge_cues(Cue(0, 1000, "Hello,"), Cue(1000, 2000, "world")).text == "Hello, world"
    assert merge_cues(Cue(0, 1000, "中文"), Cue(1000, 2000, "字幕")).text == "中文字幕"
    assert merge_cues(Cue(0, 1000, "中文"), Cue(1000, 2000, "English")).text == "中文 English"
    assert join_subtitle_text("前一句", "。") == "前一句。"
    with pytest.raises(SubtitleEditError):
        merge_cues(Cue(1000, 2000, "a"), Cue(0, 500, "b"))


def test_insert_cue_uses_gaps_and_end_space():
    cues = [Cue(0, 1000, "a"), Cue(3000, 5000, "b")]
    inserted, idx = insert_cue_at(cues, 1200, 6000, default_ms=1500)
    assert inserted[idx] == Cue(1200, 2700, "新字幕")
    assert idx == 1
    inserted2, idx2 = insert_cue_at(cues, 500, 6000, default_ms=1500)
    assert inserted2[idx2].start_ms == 1000 and inserted2[idx2].end_ms == 2500
    inserted3, idx3 = insert_cue_at(cues, 5500, 6000)
    assert inserted3[idx3] == Cue(5500, 6000, "新字幕")
    inserted4, idx4 = insert_cue_at([], 0, 0)
    assert inserted4[idx4] == Cue(0, 2000, "新字幕")
    with pytest.raises(SubtitleEditError):
        insert_cue_at(cues, 6000, 6000)


def test_save_srt_file_atomic_and_sync_txt(work_tmp):
    srt = work_tmp / "demo.srt"
    txt = work_tmp / "demo.txt"
    srt.write_text("old", encoding="utf-8")
    txt.write_text("old", encoding="utf-8")
    cues = [Cue(0, 1000, "第一行\n续行"), Cue(1200, 2000, "Second")]
    assert save_srt_file(srt, cues, txt_path=txt) == 2
    assert parse_srt(srt.read_text(encoding="utf-8")) == cues
    assert txt.read_text(encoding="utf-8") == "第一行 续行\nSecond\n"
    assert not list(work_tmp.glob("*.tmp"))
    # TXT 不存在时不强行创建
    srt2 = work_tmp / "only.srt"
    save_srt_file(srt2, cues, txt_path=work_tmp / "only.txt")
    assert srt2.is_file() and not (work_tmp / "only.txt").exists()
    # 校验失败不能破坏原文件
    before = srt.read_text(encoding="utf-8")
    with pytest.raises(SubtitleEditError):
        save_srt_file(srt, [Cue(0, 1000, "a"), Cue(900, 1200, "b")])
    assert srt.read_text(encoding="utf-8") == before
