from __future__ import annotations

import pytest

from framevoice.core.subtitle_edit import load_editor_draft, save_editor_draft
from framevoice.core.subtitle_project import (
    ProjectSnapshot,
    SubtitleProject,
    SubtitleProjectError,
    load_project_snapshot,
    save_project_snapshot,
)
from framevoice.core.subtitles import Cue
from framevoice.core.translation import TranslationCache


def test_fvproj_roundtrip_persists_cues_style_cache_alignment_and_metadata(work_tmp):
    cache = TranslationCache()
    cache.put("第一句", "First line", "en", "deepseek-flash")
    cache.put("First line", "第一句", "zh-CN", "deepseek-flash")
    snapshot = ProjectSnapshot(
        cues=(Cue(0, 1500, "第一句"), Cue(1800, 3600, "First line")),
        title="演示项目",
        style_id="cinema",
        preview_style_id="cinema",
        translation_cache=tuple(cache.to_entries()),
        word_alignment={"format": "framevoice-word-alignment-v1", "cues": [{"index": 1}]},
        metadata={"srt_path": "demo.srt", "max_line_chars": 18},
    )
    path = work_tmp / "demo.fvproj"
    assert save_project_snapshot(path, snapshot) == path.resolve()
    loaded = load_project_snapshot(path)
    assert loaded.cues == snapshot.cues
    assert loaded.title == "演示项目"
    assert loaded.style_id == loaded.preview_style_id == "cinema"
    assert loaded.word_alignment == snapshot.word_alignment
    assert loaded.metadata == {"srt_path": "demo.srt", "max_line_chars": 18}
    restored_cache = TranslationCache(loaded.translation_cache)
    assert restored_cache.get("第一句", "en", "deepseek-flash") == "First line"
    assert restored_cache.get("First line", "zh-CN", "deepseek-flash") == "第一句"

    # 同一项目可事务更新；旧字幕和缓存不会残留。
    updated = ProjectSnapshot(
        cues=(Cue(0, 1200, "更新后"),),
        title="新标题", style_id="minimal", preview_style_id="minimal",
        translation_cache=(), metadata={"srt_path": "new.srt"},
    )
    with SubtitleProject(path) as project:
        project.save_snapshot(updated)
    loaded2 = load_project_snapshot(path)
    assert loaded2.cues == updated.cues and loaded2.title == "新标题"
    assert loaded2.translation_cache == () and loaded2.word_alignment is None


def test_fvproj_rejects_missing_or_corrupt_files(work_tmp):
    with pytest.raises(SubtitleProjectError, match="不存在"):
        load_project_snapshot(work_tmp / "missing.fvproj")
    broken = work_tmp / "broken.fvproj"
    broken.write_bytes(b"this is not a sqlite project")
    with pytest.raises(SubtitleProjectError):
        load_project_snapshot(broken)


def test_editor_draft_v2_keeps_cache_style_and_alignment_for_recovery(work_tmp):
    cache = TranslationCache()
    cache.put("hello", "你好", "zh-CN", "deepseek-flash")
    alignment = {"format": "framevoice-word-alignment-v1", "cues": []}
    drafts = work_tmp / "drafts"
    srt = work_tmp / "demo.srt"
    path = save_editor_draft(
        drafts, srt, [Cue(0, 1200, "hello")], preview_style_id="short_video",
        translation_cache=cache.to_entries(), word_alignment=alignment,
    )
    assert '"version": 2' in path.read_text(encoding="utf-8")
    restored = load_editor_draft(drafts, srt)
    assert restored is not None
    assert restored.preview_style_id == "short_video"
    assert restored.word_alignment == alignment
    assert TranslationCache(restored.translation_cache).get("hello", "zh-CN", "deepseek-flash") == "你好"
