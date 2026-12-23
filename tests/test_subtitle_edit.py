from __future__ import annotations

import pytest

from framevoice.core.subtitle_edit import (
    SubtitleEditError,
    SubtitleQualityCache,
    auto_fix_subtitles,
    check_subtitle_quality,
    delete_editor_draft,
    draft_file_path,
    format_timecode,
    insert_cue_at,
    join_subtitle_text,
    load_editor_draft,
    merge_cues,
    parse_srt,
    parse_timecode,
    render_srt,
    resize_cues,
    save_editor_draft,
    save_srt_file,
    shift_cues,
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
    # 手动打字幕可显式要求新建 TXT
    srt3 = work_tmp / "manual.srt"
    txt3 = work_tmp / "manual.txt"
    save_srt_file(srt3, cues, txt_path=txt3, create_txt=True)
    assert txt3.read_text(encoding="utf-8") == "第一行 续行\nSecond\n"
    # 校验失败不能破坏原文件
    before = srt.read_text(encoding="utf-8")
    with pytest.raises(SubtitleEditError):
        save_srt_file(srt, [Cue(0, 1000, "a"), Cue(900, 1200, "b")])
    assert srt.read_text(encoding="utf-8") == before


def test_quality_check_reports_reading_speed_width_and_timing_issues():
    cues = [
        Cue(0, 2000, "正常字幕。"),
        Cue(2000, 2500, "这是非常快的一条字幕"),
        Cue(3000, 6000, "一二三四五六七八九十一二三四五六七"),
        Cue(6100, 14000, "超长字幕"),
        Cue(15000, 17000, "   "),
        Cue(17100, 19000, "，开头标点"),
        Cue(19100, 21000, "一\n二\n三"),
        Cue(20900, 22000, "重叠"),
    ]
    issues = check_subtitle_quality(cues, max_line_chars=16)
    assert len(issues) == len(cues)
    assert issues[0] == ()
    codes1 = {i.code for i in issues[1]}
    assert {"too_short", "fast_reading"} <= codes1
    assert "line_too_wide" in {i.code for i in issues[2]}
    assert "too_long" in {i.code for i in issues[3]}
    assert "empty" in {i.code for i in issues[4]}
    assert "leading_punctuation" in {i.code for i in issues[5]}
    assert "too_many_lines" in {i.code for i in issues[6]}
    overlap = [i for i in issues[7] if i.code == "overlap"]
    assert overlap and overlap[0].severity == "error"
    # 自定义每行字宽实时影响检查结果
    assert check_subtitle_quality([Cue(0, 2000, "一二三四五六")], max_line_chars=5)[0]


def test_quality_cache_recomputes_only_changed_and_neighbor_rows():
    cues = [Cue(i * 2000, i * 2000 + 1800, f"正常字幕内容{i}") for i in range(200)]
    cache = SubtitleQualityCache()
    first = cache.update(cues)
    assert len(first) == 200 and cache.last_recomputed == 200
    assert cache.error_count == 0 and cache.warning_count == 0
    # 只修改第 50 条文本 -> 只重算该条
    changed = list(cues)
    changed[50] = Cue(changed[50].start_ms, changed[50].end_ms, "快" * 20)
    second = cache.update(changed)
    assert cache.last_recomputed == 1
    assert second[50] != first[50] and second[49] == first[49]
    assert cache.warning_count == 2 and cache.error_count == 0
    # 修改结束时间影响本条与下一条的重叠判断 -> 只重算两条
    timing = list(changed)
    timing[10] = Cue(timing[10].start_ms, timing[10].end_ms + 500, timing[10].text)
    cache.update(timing)
    assert cache.last_recomputed == 2
    assert cache.error_count == 1


def test_native_and_python_quality_checks_produce_same_issue_codes(monkeypatch):
    import framevoice.core.media as media_module

    if media_module._native is None or not hasattr(media_module._native, "quality_metrics_batch"):
        pytest.skip("C++ native extension not built")
    cues = [
        Cue(0, 1800, "正常字幕内容。"),
        Cue(1900, 2500, "这是非常快的一条字幕"),
        Cue(2600, 5000, "一二三四五六七八九十一二三四五六七"),
        Cue(5100, 7000, "，行首标点"),
        Cue(6900, 9000, "一\n二\n三"),
        Cue(9500, 11000, "   "),
    ]
    native_issues = check_subtitle_quality(cues, max_line_chars=16, max_lines=2)
    monkeypatch.setattr(media_module, "_native", None)
    python_issues = check_subtitle_quality(cues, max_line_chars=16, max_lines=2)
    for native, python in zip(native_issues, python_issues):
        assert [(i.severity, i.code) for i in native] == [(i.severity, i.code) for i in python]


def test_batch_shift_and_resize_respect_boundaries_and_neighbors():
    cues = [Cue(0, 1000, "a"), Cue(1500, 2500, "b"), Cue(3000, 4000, "c"), Cue(5000, 6000, "d")]
    moved = shift_cues(cues, [1, 2], 50, duration_ms=8000)
    assert moved[1] == Cue(1550, 2550, "b") and moved[2] == Cue(3050, 4050, "c")
    assert moved[0] == cues[0] and moved[3] == cues[3]
    # 移动选中单条时受上一条结束 / 下一条开始 / 视频末尾约束
    assert shift_cues(cues, [1], 2000)[1] == Cue(2000, 3000, "b")
    assert shift_cues(cues, [1], -5000)[1] == Cue(1000, 2000, "b")
    assert shift_cues(cues, [0], -100)[0] == cues[0]
    assert shift_cues(cues, [3], 5000, duration_ms=8000)[3] == Cue(7000, 8000, "d")
    # 连续多选块整体移动，内部相对时间保持不变
    block = shift_cues(cues, [0, 1], 100)
    assert block[:2] == [Cue(100, 1100, "a"), Cue(1600, 2600, "b")]

    extended = resize_cues(cues, [1], 2000, duration_ms=8000)
    assert extended[1] == Cue(1500, 3000, "b")
    shrunk = resize_cues(cues, [1], -5000, duration_ms=8000)
    assert shrunk[1] == Cue(1500, 1501, "b")
    multi = resize_cues(cues, [0, 1], 100, duration_ms=8000)
    assert multi[0] == Cue(0, 1100, "a") and multi[1] == Cue(1500, 2600, "b")
    assert resize_cues(cues, [3], 5000, duration_ms=8000)[3] == Cue(5000, 8000, "d")
    assert resize_cues(cues, [], 50) == cues


def test_editor_draft_roundtrip_isolation_and_corruption(work_tmp):
    drafts = work_tmp / "drafts"
    srt_a = work_tmp / "a.srt"
    srt_b = work_tmp / "b.srt"
    cues = [Cue(0, 1200, "草稿第一行\n草稿第二行"), Cue(1300, 2400, "")]
    path = save_editor_draft(drafts, srt_a, cues, base_mtime_ns=123, base_size=456)
    assert path.is_file() and path == draft_file_path(drafts, srt_a)
    draft = load_editor_draft(drafts, srt_a)
    assert draft is not None and list(draft.cues) == cues and draft.updated_at
    assert load_editor_draft(drafts, srt_b) is None
    # 损坏的草稿不会导致编辑器崩溃
    path.write_text("{broken json", encoding="utf-8")
    assert load_editor_draft(drafts, srt_a) is None
    delete_editor_draft(drafts, srt_a)
    assert not path.exists()


def test_auto_fix_subtitles_repairs_common_quality_issues():
    cues = [
        Cue(0, 500, "，短句"),
        Cue(450, 2000, "正常字幕内容"),
        Cue(2100, 2150, "   "),
        Cue(2500, 12000, "这是一个非常非常长的句子用来测试超长字幕自动拆分功能是否正常工作并且应该被拆开"),
        Cue(12200, 12300, "一二三四五六七八九十一二三四五六七八九"),
    ]
    fixed, actions = auto_fix_subtitles(cues, max_line_chars=16, duration_ms=20000)
    assert actions
    validate_cues(fixed)
    assert fixed and all(c.text.strip() for c in fixed)
    assert all(not c.text.strip().startswith("，") for c in fixed)
    assert all(c.end_ms - c.start_ms <= 7000 for c in fixed)
    assert len(fixed) > len([c for c in cues if c.text.strip()])
    # 对已经正常的字幕不应产生无意义改动
    good = [Cue(0, 2000, "正常字幕。")]
    same, no_actions = auto_fix_subtitles(good)
    assert same == good and no_actions == []
