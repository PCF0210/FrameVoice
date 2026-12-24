from __future__ import annotations

import pytest

from framevoice.core.media import EnergyEnvelope, Pause
from framevoice.core.subtitles import TextBlock, display_width, unwrap_wrapped_lines
from framevoice.core.timeline import (
    SilenceAwareAligner,
    TimelineError,
    WeightedAligner,
    get_aligner,
)


def assert_valid(cues, start, end):
    assert cues
    assert cues[0].start_ms >= start
    assert cues[-1].end_ms <= end
    prev = start
    for c in cues:
        assert c.start_ms >= prev
        assert c.end_ms > c.start_ms
        assert c.text.strip()
        prev = c.end_ms


def test_weighted_align_proportions_and_bounds():
    blocks = [TextBlock("第一条", 2), TextBlock("第二条", 6), TextBlock("第三条", 2)]
    cues = WeightedAligner().align_blocks(blocks, chunk_start_ms=0, chunk_end_ms=10_000)
    assert [(c.start_ms, c.end_ms) for c in cues] == [(0, 2000), (2000, 8000), (8000, 10000)]
    assert [c.text for c in cues] == ["第一条", "第二条", "第三条"]
    assert_valid(cues, 0, 10000)


def test_weighted_empty_and_invalid():
    assert WeightedAligner().align("", chunk_start_ms=0, chunk_end_ms=1000) == []
    with pytest.raises(TimelineError):
        WeightedAligner().align("你好。", chunk_start_ms=1000, chunk_end_ms=1000)


def test_silence_aware_trims_edges_and_uses_voiced_time():
    blocks = [TextBlock("第一句话", 10), TextBlock("第二句话", 10)]
    cues = SilenceAwareAligner().align_blocks(
        blocks, chunk_start_ms=0, chunk_end_ms=10_000,
        pauses=[Pause(0, 1000), Pause(9000, 10_000)],
    )
    # 一整个有声区间 1000..9000，中间劈开；头尾静音不显示。
    assert cues[0].start_ms == 1000
    assert cues[-1].end_ms == 9000
    assert cues[0].end_ms == cues[1].start_ms
    assert_valid(cues, 0, 10000)


def test_silence_aware_snaps_to_pause_and_leaves_gap():
    blocks = [TextBlock("第一句", 10), TextBlock("第二句", 10)]
    cues = SilenceAwareAligner().align_blocks(
        blocks, chunk_start_ms=0, chunk_end_ms=12_000, pauses=[Pause(3000, 8000)]
    )
    assert [(c.start_ms, c.end_ms) for c in cues] == [(0, 3000), (8000, 12000)]


def test_silence_aware_splits_merged_cue_at_long_pause():
    text = "第一句话先给你说完了。第二句话也在这里说完啦。"
    aligner = SilenceAwareAligner()
    merged = aligner.align(text, chunk_start_ms=0, chunk_end_ms=12_000, pauses=[])
    assert len(merged) == 1 and merged[0].start_ms == 0 and merged[0].end_ms == 12_000
    cues = aligner.align(
        text, chunk_start_ms=0, chunk_end_ms=12_000,
        pauses=[Pause(3000, 8000)], max_line_chars=16,
    )
    assert len(cues) == 2
    assert cues[0].start_ms == 0 and cues[0].end_ms == 3000
    assert cues[1].start_ms == 8000 and cues[1].end_ms == 12_000
    assert unwrap_wrapped_lines(cues[0].text) == "第一句话先给你说完了。"
    assert unwrap_wrapped_lines(cues[1].text) == "第二句话也在这里说完啦。"


def test_silence_aware_refinement_preserves_spaces_at_wrap_boundaries():
    text = "你好世界。 hello world 这是下一句"
    cues = SilenceAwareAligner().align(
        text, chunk_start_ms=0, chunk_end_ms=12_000,
        pauses=[Pause(3000, 8000)], max_line_chars=12,
    )
    assert len(cues) == 2
    assert cues[0].text == "你好世界。"
    joined = " ".join(c.text.replace("\n", " ") for c in cues)
    assert "hello world 这是下一句" in joined
    assert "world这是" not in joined


def test_silence_aware_falls_back_to_weighted_when_no_pauses():
    text = "今天天气不错，我们出去走走吧。好的，出发！"
    a = SilenceAwareAligner().align(text, chunk_start_ms=0, chunk_end_ms=9000, pauses=[])
    b = WeightedAligner().align(text, chunk_start_ms=0, chunk_end_ms=9000)
    assert a == b


def test_silence_aware_snaps_boundaries_to_energy_valleys_without_hard_pauses():
    levels = [-18.0] * 500
    for frame in (125, 260, 380):
        levels[frame] = -45.0
    energy = EnergyEnvelope(frame_ms=20, db=tuple(levels))
    blocks = [TextBlock("第一句", 10), TextBlock("第二句", 10), TextBlock("第三句", 10), TextBlock("第四句", 10)]
    weighted = WeightedAligner().align_blocks(blocks, chunk_start_ms=0, chunk_end_ms=10000)
    assert [c.end_ms for c in weighted[:-1]] == [2500, 5000, 7500]
    snapped = SilenceAwareAligner().align_blocks(
        blocks, chunk_start_ms=0, chunk_end_ms=10000, pauses=[], energy=energy,
    )
    assert [c.end_ms for c in snapped[:-1]] == [2510, 5210, 7610]
    assert [(c.start_ms, c.end_ms) for c in snapped] == [
        (0, 2510), (2510, 5210), (5210, 7610), (7610, 10000),
    ]
    assert [c.text for c in snapped] == [b.text for b in blocks]


def test_silence_aware_uses_energy_pauses_without_hard_pauses():
    levels = [-16.0] * 300
    for frame in range(50, 60):   # 1000..1200 ms
        levels[frame] = -65.0
    for frame in range(200, 210):  # 4000..4200 ms
        levels[frame] = -65.0
    energy = EnergyEnvelope(frame_ms=20, db=tuple(levels))
    blocks = [
        TextBlock("第一句话。", 4), TextBlock("第二句话。", 4), TextBlock("第三句话。", 4),
    ]
    cues = SilenceAwareAligner().align_blocks(
        blocks, chunk_start_ms=0, chunk_end_ms=6000, pauses=[], energy=energy,
    )
    assert [(c.start_ms, c.end_ms) for c in cues] == [(0, 1000), (1200, 4000), (4200, 6000)]
    assert [c.text for c in cues] == [b.text for b in blocks]


def test_silence_aware_globally_assigns_pauses_under_rate_variation():
    # 第一段明显更慢：整段按权重外推的边界会落在 3833ms，离真实停顿 2167ms，
    # 旧式单边界就近吸附够不到；全局 DP 会把两条边界都对齐到真实停顿。
    blocks = [
        TextBlock("第一句话。", 10), TextBlock("第二句话。", 10), TextBlock("第三句话。", 10),
    ]
    cues = SilenceAwareAligner().align_blocks(
        blocks, chunk_start_ms=0, chunk_end_ms=12_000,
        pauses=[Pause(6000, 6300), Pause(8300, 8500)],
    )
    assert [(c.start_ms, c.end_ms) for c in cues] == [(0, 6000), (6300, 8300), (8500, 12000)]


def test_silence_aware_splits_merged_cue_at_short_sentence_pause():
    text = "第一句话，第二句话，第三句话。"
    aligner = SilenceAwareAligner()
    merged = aligner.align(text, chunk_start_ms=0, chunk_end_ms=10_000, pauses=[])
    assert len(merged) == 1
    cues = aligner.align(
        text, chunk_start_ms=0, chunk_end_ms=10_000,
        pauses=[Pause(3200, 3800)], max_line_chars=16, max_lines=2,
    )
    assert len(cues) == 3
    assert (cues[0].start_ms, cues[0].end_ms) == (0, 3200)
    assert (cues[1].start_ms, cues[1].end_ms) == (3800, 6900)
    assert (cues[2].start_ms, cues[2].end_ms) == (6900, 10_000)
    assert [unwrap_wrapped_lines(c.text) for c in cues] == ["第一句话，", "第二句话，", "第三句话。"]
    assert_valid(cues, 0, 10_000)


def test_silence_aware_falls_back_when_fragmented_noise():
    class Fragmented(SilenceAwareAligner):
        min_fragment_limit = 3
        max_fragment_factor = 2
        min_voiced_ratio = 0.01

    blocks = [TextBlock("只有一句", 5)]
    pauses = [Pause(i * 1000, i * 1000 + 200) for i in range(1, 7)]
    cues = Fragmented().align_blocks(blocks, chunk_start_ms=0, chunk_end_ms=8000, pauses=pauses)
    weighted = WeightedAligner().align_blocks(blocks, chunk_start_ms=0, chunk_end_ms=8000)
    assert cues == weighted


def test_silence_aware_is_deterministic_and_valid_for_mixed_text():
    text = "Welcome to the show. 欢迎收听今天的节目！这是一段稍微长一点的中文内容，用来验证布局。Goodbye!"
    pauses = [Pause(0, 500), Pause(3800, 5200), Pause(9000, 10000), Pause(16000, 17000)]
    aligner = get_aligner("silence_aware")
    cues = aligner.align(text, chunk_start_ms=0, chunk_end_ms=20_000, pauses=pauses, max_line_chars=16)
    assert_valid(cues, 0, 20_000)
    assert all(len(c.text.split("\n")) <= 2 for c in cues)
    assert all(display_width(line) <= 16 + 1e-9 for c in cues for line in c.text.split("\n"))
    # 长停顿处不应有字幕横跨
    for cue in cues:
        for p in pauses:
            if p.end_ms - p.start_ms >= 1000:
                assert not (cue.start_ms <= p.start_ms and cue.end_ms >= p.end_ms)


def test_native_and_python_timeline_alignment_agree(monkeypatch):
    import framevoice.core.media as media_module

    if media_module._native is None or not hasattr(media_module._native, "timeline_match_pauses"):
        pytest.skip("C++ native timeline extension not built on this machine")
    levels = [-18.0] * 1000
    for frame in range(120, 140):  # 2400..2800 ms 能量短停顿
        levels[frame] = -62.0
    for frame in range(360, 370):  # 7200..7400 ms 能量短停顿
        levels[frame] = -55.0
    for frame in (220, 520, 800):
        levels[frame] = -42.0
    env = EnergyEnvelope(frame_ms=20, db=tuple(levels))
    text = "第一句话。第二句话！第三句话？第四句话。第五句话。"
    pauses = [Pause(1000, 1300), Pause(9000, 9800)]
    aligner = SilenceAwareAligner()
    native_cues = aligner.align(
        text, chunk_start_ms=0, chunk_end_ms=20_000,
        pauses=pauses, max_line_chars=6, max_lines=1, energy=env,
    )
    monkeypatch.setattr(media_module, "_native", None)
    fallback_cues = aligner.align(
        text, chunk_start_ms=0, chunk_end_ms=20_000,
        pauses=pauses, max_line_chars=6, max_lines=1, energy=env,
    )
    assert native_cues == fallback_cues
    assert len(native_cues) == 5


def test_get_aligner_unknown_raises():
    with pytest.raises(TimelineError):
        get_aligner("does-not-exist")


def _speech_like_pcm(clause_rates, *, sentence_pause_ms=480, gap_ms=45, rate=8000):
    """按分句语速合成音节脉冲 PCM，并返回 (pcm, total_ms, 真值逗号边界)。"""
    import math
    from array import array

    syllables = []
    t = 300
    clauses = []
    for ci, (text, base_ms) in enumerate(clause_rates):
        first = len(syllables)
        for idx in range(len(text)):
            dur = base_ms + (idx % 3) * 6
            syllables.append((t, dur))
            t += dur + gap_ms
        clauses.append((first, len(syllables) - 1))
        if ci == len(clause_rates) - 1:
            t += sentence_pause_ms
    total_ms = t + 300
    n = int(rate * total_ms / 1000)
    buf = [0.0] * n
    for idx, (start_ms, dur_ms) in enumerate(syllables):
        i0 = int(start_ms * rate / 1000)
        i1 = int((start_ms + dur_ms) * rate / 1000)
        length = max(1, i1 - i0)
        f0 = 170.0 + 15.0 * (idx % 5)
        for i in range(max(0, i0), min(n, i1)):
            phase = (i - i0) / rate
            env = math.sin(math.pi * (i - i0) / length) ** 0.7
            buf[i] += 0.16 * env * (
                math.sin(2 * math.pi * f0 * phase)
                + 0.6 * math.sin(2 * math.pi * 2.0 * f0 * phase)
                + 0.3 * math.sin(2 * math.pi * 3.0 * f0 * phase)
            )
    samples = array("h")
    for i, v in enumerate(buf):
        noise = 0.0012 if i % 2 else -0.0012
        samples.append(max(-32767, min(32767, int((v + noise) * 32767))))
    truths = []
    for k in range(1, len(clauses)):
        prev_last = clauses[k - 1][1]
        next_first = clauses[k][0]
        prev_end = syllables[prev_last][0] + syllables[prev_last][1]
        next_start = syllables[next_first][0]
        truths.append((prev_end + next_start) // 2)
    return samples.tobytes(), total_ms, truths


def test_silence_aware_syllable_nuclei_improve_intra_sentence_boundaries():
    import framevoice.core.media as media_module
    from framevoice.core.acoustic import acoustic_features_from_pcm

    if media_module._native is None or not hasattr(media_module._native, "analyze_acoustic"):
        pytest.skip("C++ native acoustic extension not built on this machine")
    clauses = [
        ("第一句话在这里说得真的是特别特别慢", 270),
        ("第二句话突然就加快了语速变得非常快", 140),
    ]
    pcm, total_ms, truths = _speech_like_pcm(clauses)
    feats = acoustic_features_from_pcm(pcm, sample_rate=8000)
    assert feats is not None and len(feats.nuclei_times_ms) >= 20
    text = "，".join(t for t, _ in clauses) + "。"
    energy = feats.energy_envelope()
    aligner = SilenceAwareAligner()
    legacy = aligner.align(text, chunk_start_ms=0, chunk_end_ms=total_ms, pauses=[], energy=energy)
    assert len(legacy) == 2
    refined, confidences = aligner.align_with_confidence(
        text, chunk_start_ms=0, chunk_end_ms=total_ms, pauses=[], energy=energy, acoustic=feats,
    )
    assert len(refined) == 2 and len(confidences) == 2
    legacy_error = abs(legacy[0].end_ms - truths[0])
    refined_error = abs(refined[0].end_ms - truths[0])
    assert refined_error <= 120, (refined_error, refined[0].end_ms, truths[0])
    assert refined_error < legacy_error
    # 音节核细化边界：置信度应明显高于纯插值
    assert all(c >= 0.7 for c in confidences)
    # 上一条结束落在间隙低谷，下一条起点经 onset 吸附可略向前移，但不重叠且贴近边界
    assert 0 <= refined[1].start_ms - refined[0].end_ms <= 60
    assert abs(refined[1].start_ms - truths[0]) <= 120


def test_align_with_confidence_prefers_pause_anchors():
    text = "第一句话。第二句话。"
    aligner = SilenceAwareAligner()
    cues, confidences = aligner.align_with_confidence(
        text, chunk_start_ms=0, chunk_end_ms=10_000,
        pauses=[Pause(3500, 6200)], max_line_chars=16, max_lines=1,
    )
    assert len(cues) == 2 and len(confidences) == 2
    assert cues[0].end_ms == 3500 and cues[1].start_ms == 6200
    assert all(c >= 0.85 for c in confidences)
    # 权重基线没有音频证据，置信度应较低
    weighted, weighted_conf = WeightedAligner().align_with_confidence(
        text, chunk_start_ms=0, chunk_end_ms=10_000, max_line_chars=5, max_lines=1,
    )
    assert len(weighted) == len(weighted_conf) == 2
    assert all(c < 0.5 for c in weighted_conf)


def test_pause_priors_match_expected_duration_and_paths_agree(monkeypatch):
    from framevoice.core import timeline as tl

    aligner = SilenceAwareAligner()
    # 边界 1 句中（期望 ~180ms），边界 2 句末（期望 ~380ms）
    # 放置两组候选停顿：短停顿在 1600ms（160ms 长）、长停顿在 2400ms（400ms 长）
    cands = [
        tl._AcousticPause(1600, 1760, 0.5, 160, 1600.0),
        tl._AcousticPause(2400, 2800, 0.5, 400, 2400.0),
    ]
    # 构造 n=3 的字幕，文本权重让语速偏离较小
    cum = [0.0, 10.0, 20.0, 30.0]
    strengths = [1, 2]
    priors = [180.0, 380.0]
    rate = 4000.0 / 30.0

    matched_native = aligner._match_pauses(3, cum, rate, strengths, cands, priors)
    # 关闭原生路径（纯 Python）对比逐位一致
    native_saved = tl._media._native
    monkeypatch.setattr(tl._media, "_native", None)
    matched_py = aligner._match_pauses(3, cum, rate, strengths, cands, priors)
    monkeypatch.setattr(tl._media, "_native", native_saved)
    assert sorted(matched_native.keys()) == sorted(matched_py.keys())
    for k in matched_native:
        assert (matched_native[k].start_ms, matched_native[k].end_ms) == (
            matched_py[k].start_ms, matched_py[k].end_ms
        )
    # 校验 reward 差异：符合先验时长的候选 reward 更高
    assert aligner._pause_reward(1, cands[0], 180.0) > aligner._pause_reward(1, cands[1], 180.0)
    assert aligner._pause_reward(2, cands[1], 380.0) > aligner._pause_reward(2, cands[0], 380.0)
    # 无先验时与原公式完全一致
    assert aligner._pause_reward(2, cands[1], 0.0) == pytest.approx(10.0 * cands[1].quality + 1.2 * 1.0)


def test_polish_cues_invariants_and_random():
    import random

    from framevoice.core.timeline import polish_cues
    from framevoice.core.subtitles import Cue

    rng = random.Random(42)
    for _ in range(200):
        n = rng.randint(1, 40)
        duration = rng.randint(2000, 60000)
        t = rng.randint(0, 200)
        cues = []
        for i in range(n):
            start = t + rng.randint(-80, 80)
            dur = rng.randint(20, 1500)
            text = "测试文本" * rng.randint(1, 5) + str(i)
            cues.append(Cue(start, start + dur, text))
            t += rng.randint(0, 900)
        out = polish_cues(cues, duration_ms=duration, min_gap_ms=20, min_duration_ms=300)
        assert len(out) == n
        assert [c.text for c in out] == [c.text for c in sorted(cues, key=lambda c: c.start_ms)]
        prev_end = 0
        for c in out:
            assert 0 <= c.start_ms < c.end_ms <= duration
            assert c.start_ms >= prev_end  # 绝不重叠
            prev_end = c.end_ms


def test_silero_pause_candidates_respect_calibration():
    import framevoice.core.media as media_module
    from framevoice.core.acoustic import AcousticFeatures
    from framevoice.core.silero_vad import silero_pause_intervals

    # 低概率区间提取本身正确（间隔短则合并，过短则丢弃）
    probs = [0.9] * 10 + [0.1] * 10 + [0.9] * 5 + [0.1] * 12 + [0.9] * 20
    gaps = silero_pause_intervals(probs, 10, threshold=0.4, min_duration_ms=70, merge_gap_ms=30)
    assert gaps == [(100, 200), (250, 370)], gaps
    merged = silero_pause_intervals(probs, 10, threshold=0.4, min_duration_ms=70, merge_gap_ms=60)
    assert merged == [(100, 370)], merged
