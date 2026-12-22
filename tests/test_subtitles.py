from __future__ import annotations

import pytest

from framevoice.core.subtitles import (
    Cue,
    build_plain_text,
    build_srt,
    display_width,
    format_srt_time,
    layout_text_blocks,
    smart_join,
    split_clauses,
    unwrap_wrapped_lines,
    wrap_text,
)


def test_format_srt_time_boundaries():
    assert format_srt_time(0) == "00:00:00,000"
    assert format_srt_time(3_723_004) == "01:02:03,004"
    assert format_srt_time(360_000_000) == "100:00:00,000"
    with pytest.raises(ValueError):
        format_srt_time(-1)


def test_split_clauses_keeps_numbers_urls_and_attached_quotes():
    text = '版本 3.14 发布于 12:30，访问 example.com。他说：“好的！”价格 1,000 元！'
    clauses = split_clauses(text)
    assert clauses[0] == "版本 3.14 发布于 12:30，"
    assert any("example.com。" in c for c in clauses)
    assert "他说：" in clauses
    assert "“好的！”" in clauses
    assert clauses[-1] == "价格 1,000 元！"
    assert any("3.14" in c for c in clauses)
    assert any("12:30" in c for c in clauses)
    assert any("1,000" in c for c in clauses)


def test_wrap_chinese_strict_width_and_no_lost_chars():
    text = "一二三四五六七八，九十。"
    for limit in (4, 5, 6, 7):
        lines = wrap_text(text, limit)
        assert "".join(lines) == text
        assert all(display_width(line) <= limit + 1e-9 for line in lines)
        assert all(not line or line[0] not in "，。！？；：" for line in lines)


def test_wrap_does_not_split_english_words_and_roundtrips_spaces():
    text = "Hello wonderful world, this is a subtitle test."
    for limit in (8, 12, 16):
        lines = wrap_text(text, limit)
        assert all(display_width(line) <= limit + 1e-9 for line in lines)
        assert "wonderful" in lines or any("wonderful" in line for line in lines)
        assert " ".join(lines).split() == text.split()
        assert unwrap_wrapped_lines("\n".join(lines)).split() == text.split()


def test_wrap_hard_splits_very_long_token():
    lines = wrap_text("a" * 50, 10)
    assert "".join(lines) == "a" * 50
    assert all(display_width(line) <= 10 + 1e-9 for line in lines)


def test_wrap_long_latin_word_with_punctuation_stays_within_width():
    for text, limit in (("a" * 18 + ".", 10), ("a" * 18 + "，", 10), ("supercalifragilistic，", 11)):
        lines = wrap_text(text, limit)
        assert "".join(lines) == text
        assert all(display_width(line) <= limit + 1e-9 for line in lines)
        # 标点不能单独落到下一行行首
        assert all(line[0] not in "，。！？；：、.," for line in lines[1:]) or len(lines) == 1


def test_layout_blocks_keep_exact_raw_text_for_reflow():
    text = "这是中文字幕测试 subtitle 内容很长需要换行"
    blocks = layout_text_blocks(text, 12)
    assert " ".join(b.raw_text for b in blocks).replace(" ", "") == text.replace(" ", "")
    assert "".join(b.raw_text for b in blocks) == text
    long_word = "a" * 50
    blocks = layout_text_blocks(long_word, 10)
    assert "".join(b.raw_text for b in blocks) == long_word


def test_smart_join_cjk_and_english():
    assert smart_join("你好，", "世界。") == "你好，世界。"
    assert smart_join("Hello.", "Next") == "Hello. Next"
    assert smart_join("你好。", "Next") == "你好。 Next"
    assert smart_join("你好。", "世界") == "你好。世界"


def test_layout_blocks_limits_and_merging():
    text = "今天天气不错，我们出去走走吧。好的，出发！"
    blocks = layout_text_blocks(text, 16)
    for block in blocks:
        lines = block.text.split("\n")
        assert 1 <= len(lines) <= 2
        assert all(display_width(line) <= 16 + 1e-9 for line in lines)
        assert block.weight > 0
    assert "".join(unwrap_wrapped_lines(b.text) for b in blocks).replace(" ", "") == text.replace(" ", "")
    atoms = layout_text_blocks(text, 16, merge_short=False)
    assert len(atoms) == 4


def test_layout_very_long_sentence_becomes_multiple_blocks():
    text = "这是一个没有标点的超长句子" * 8
    blocks = layout_text_blocks(text, 10)
    assert len(blocks) >= 4
    for block in blocks:
        lines = block.text.split("\n")
        assert 1 <= len(lines) <= 2
        assert all(display_width(line) <= 10 + 1e-9 for line in lines)
    joined = "".join(unwrap_wrapped_lines(b.text) for b in blocks)
    assert joined == text


def test_build_srt_and_plain_text():
    cues = [
        Cue(0, 1200, "你好，世界。"),
        Cue(1300, 2500, "第一行\n第二行"),
    ]
    srt = build_srt(cues)
    assert srt == (
        "1\n00:00:00,000 --> 00:00:01,200\n你好，世界。\n\n"
        "2\n00:00:01,300 --> 00:00:02,500\n第一行\n第二行\n"
    )
    assert build_srt([]) == ""
    assert build_plain_text([" 第一段 ", "", "第二段\n"]) == "第一段\n第二段\n"
    assert build_plain_text([]) == ""


def test_build_srt_rejects_invalid_cues():
    with pytest.raises(ValueError):
        build_srt([Cue(100, 100, "x")])
    with pytest.raises(ValueError):
        build_srt([Cue(0, 900, "a"), Cue(800, 1200, "b")])
    with pytest.raises(ValueError):
        build_srt([Cue(0, 500, "   ")])
    # 合法的间隙可以存在（静音感知会在停顿处留白）
    assert "00:00:00,000 --> 00:00:01,000" in build_srt([Cue(0, 1000, "a"), Cue(2000, 2500, "b")])
