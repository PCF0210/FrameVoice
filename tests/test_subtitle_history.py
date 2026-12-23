from __future__ import annotations

from framevoice.core.subtitle_edit import SubtitleHistory
from framevoice.core.subtitles import Cue


def test_incremental_history_stores_only_changed_slices_for_thousands_of_cues():
    cues = [Cue(i * 1000, i * 1000 + 850, f"第 {i} 条") for i in range(5000)]
    history = SubtitleHistory()

    history.begin(cues)
    cues[2500] = Cue(cues[2500].start_ms, cues[2500].end_ms, "修改后的第 2500 条")
    assert history.commit(cues) is True
    delta = history._undo_stack[-1]
    assert delta.start == 2500
    assert len(delta.before) == len(delta.after) == 1
    assert delta.before[0].text == "第 2500 条"

    restored = history.undo(cues)
    assert restored is not None and restored[2500].text == "第 2500 条"
    assert len(restored) == 5000
    redone = history.redo(restored)
    assert redone is not None and redone[2500].text == "修改后的第 2500 条"

    # 插入与删除同样只记录发生变化的连续区间。
    inserted = list(redone)
    history.begin(inserted)
    inserted[10:10] = [Cue(9500, 10500, "新插入")]
    history.commit(inserted)
    insert_delta = history._undo_stack[-1]
    assert insert_delta.start == 10 and insert_delta.before == () and len(insert_delta.after) == 1
    after_undo = history.undo(inserted)
    assert after_undo is not None and len(after_undo) == 5000 and after_undo[10].text == "第 10 条"


def test_text_history_coalesces_within_window_and_new_edit_clears_redo():
    original = [Cue(0, 1000, "a"), Cue(1100, 2000, "next")]
    cues = list(original)
    history = SubtitleHistory()
    for text, timestamp in (("ab", 10.0), ("abc", 10.4)):
        history.begin(cues, coalesce_key=("text", 0), now=timestamp)
        cues[0] = Cue(0, 1000, text)
        history.commit(cues, now=timestamp)
    assert history.undo_count == 1
    assert history._undo_stack[0].before[0].text == "a"
    assert history._undo_stack[0].after[0].text == "abc"
    restored = history.undo(cues)
    assert restored is not None and restored[0].text == "a"
    assert history.can_redo and not history.can_undo

    redone = history.redo(restored)
    assert redone is not None and redone[0].text == "abc"
    # 间隔超过 1.2 秒后另起一步；新编辑会清空 redo。
    history.begin(redone, coalesce_key=("text", 0), now=12.0)
    redone[0] = Cue(0, 1000, "abcd")
    history.commit(redone, now=12.0)
    assert history.undo_count == 2
    undone = history.undo(redone)
    assert undone is not None and undone[0].text == "abc"
    history.begin(undone, coalesce_key=("text", 1), now=13.0)
    changed = list(undone)
    changed[1] = Cue(1100, 2000, "other")
    history.commit(changed, now=13.0)
    assert not history.can_redo


def test_history_ignores_noop_and_respects_capacity():
    cues = [Cue(i * 1000, i * 1000 + 900, str(i)) for i in range(4)]
    history = SubtitleHistory(max_entries=2)
    history.begin(cues)
    assert history.commit(list(cues)) is False and not history.can_undo
    current = list(cues)
    for step in range(3):
        history.begin(current)
        current[step] = Cue(current[step].start_ms, current[step].end_ms, f"edit-{step}")
        assert history.commit(current)
    assert history.undo_count == 2
