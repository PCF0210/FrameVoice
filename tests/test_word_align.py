from __future__ import annotations

import json

import pytest

from framevoice.core.media import EnergyEnvelope
from framevoice.core.subtitles import Cue
from framevoice.core.word_align import (
    align_cues_words,
    save_word_alignment,
    tokenize_spoken_units,
)


def test_spoken_units_keep_latin_words_and_cjk_characters():
    text = "Hello, don't stop! 帧语2026"
    tokens = tokenize_spoken_units(text)
    assert [token for token, _start, _end in tokens] == ["Hello", "don't", "stop", "帧", "语", "2026"]
    for token, start, end in tokens:
        assert text[start:end] == token


def test_word_alignment_snaps_to_energy_valley_and_roundtrips_json(work_tmp):
    # 20 ms/frame；第 25 帧中心 510 ms 处有明显低谷，其余为有声语音。
    levels = [-14.0] * 50
    levels[25] = -58.0
    levels[24] = -38.0
    levels[26] = -38.0
    envelope = EnergyEnvelope(frame_ms=20, db=tuple(levels))
    cues = [Cue(0, 1000, "Hello world 你好"), Cue(1100, 1900, "FrameVoice")]
    alignments = align_cues_words(cues, envelope)
    assert len(alignments) == 2
    first = alignments[0]
    assert [w.text for w in first.words] == ["Hello", "world", "你", "好"]
    assert first.words[0].start_ms == 0 and first.words[-1].end_ms == 1000
    assert first.snapped_boundaries >= 1
    assert any(w.snapped and abs(w.start_ms - 510) <= 10 for w in first.words[1:])
    assert all(a.end_ms >= b.start_ms for a, b in zip(first.words, first.words[1:]))
    assert all(word.end_ms >= word.start_ms for word in first.words)
    assert all(word.end_ms >= word.start_ms for word in alignments[1].words)

    target = work_tmp / "aligned.json"
    assert save_word_alignment(target, cues, alignments) == target
    data = json.loads(target.read_text(encoding="utf-8"))
    assert data["format"] == "framevoice-word-alignment-v1"
    assert data["approximate"] is True
    assert data["method"] == "energy_valley_snap"
    assert data["cues"][0]["words"][0]["text"] == "Hello"


def test_word_alignment_falls_back_to_weighted_without_audio():
    cues = [Cue(100, 1100, "one two 三")]
    alignments = align_cues_words(cues, None)
    assert alignments[0].snapped_boundaries == 0
    words = alignments[0].words
    assert words[0].start_ms == 100 and words[-1].end_ms == 1100
    assert all(word.end_ms >= word.start_ms for word in words)


def test_native_and_python_word_alignment_agree(monkeypatch):
    import framevoice.core.media as media_module

    if media_module._native is None or not hasattr(media_module._native, "align_words_cues"):
        pytest.skip("C++ native word alignment kernel not built on this machine")
    levels = [-18.0] * 500
    for frame in range(10, 490, 17):
        levels[frame] = -38.0
    env = EnergyEnvelope(frame_ms=20, db=tuple(levels))
    cues = [
        Cue(0, 4000, "Hello world 你好世界，今天天气不错。"),
        Cue(4000, 9000, "Automatic speech recognition gives us text without timestamps."),
        Cue(9000, 9500, ""),
    ]
    native = align_cues_words(cues, env)
    monkeypatch.setattr(media_module, "_native", None)
    fallback = align_cues_words(cues, env)
    assert native == fallback
    assert any(alignment.snapped_boundaries for alignment in native)
