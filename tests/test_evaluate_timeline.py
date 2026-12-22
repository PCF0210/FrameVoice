from __future__ import annotations

import json
import random

import pytest

from framevoice.core.subtitles import Cue as SCue, build_srt
from tools.evaluate_timeline import (
    Cue,
    EvaluationError,
    Reference,
    ReferenceSentence,
    align_cues,
    evaluate,
    lcs_length,
    load_reference,
    normalize_chars,
    parse_srt,
    render_markdown,
)


def ref(sentences, *, scenario="normal", kind="human", pauses=(), source="unit"):
    return Reference(
        scenario=scenario,
        sentences=tuple(ReferenceSentence(t, a, b) for t, a, b in sentences),
        pauses_ms=tuple(pauses), kind=kind, source=source,
    )


def test_lcs_bitset_matches_bruteforce():
    def dp(a, b):
        prev = [0] * (len(b) + 1)
        for ca in a:
            cur = [0]
            for j, cb in enumerate(b, 1):
                cur.append(prev[j - 1] + 1 if ca == cb else max(prev[j], cur[j - 1]))
            prev = cur
        return prev[-1]

    rng = random.Random(7)
    for _ in range(100):
        a = "".join(rng.choice("abcd你") for _ in range(rng.randrange(0, 9)))
        b = "".join(rng.choice("abcd你") for _ in range(rng.randrange(0, 9)))
        assert lcs_length(a, b) == dp(a, b)
    assert normalize_chars("你好，世界！ＡＢＣ") == "你好世界abc"


def test_srt_roundtrip_and_template(work_tmp):
    cues = [Cue(0, 1200, "你好，世界。"), Cue(1400, 3000, "第一行\n第二行")]
    srt = build_srt([SCue(c.start_ms, c.end_ms, c.text) for c in cues])
    assert parse_srt(srt) == cues
    template = json.loads((__import__("pathlib").Path(__file__).resolve().parents[1] / "docs" / "timeline_reference.template.json").read_text(encoding="utf-8"))
    assert template["kind"] == "human" and len(template["sentences"]) == 2
    with pytest.raises(EvaluationError):
        parse_srt("not a subtitle")


def test_perfect_alignment_passes_and_reports_separate_metrics():
    reference = ref([("今天天气不错。", 500, 2500), ("我们出去走走吧。", 3000, 5000)])
    cues = [Cue(500, 2500, "今天天气不错。"), Cue(3000, 5000, "我们出去走走吧。")]
    result = evaluate(reference, cues)
    assert result.passed and result.acceptance_eligible
    assert (result.matched_count, result.missing_count, result.extra_count) == (2, 0, 0)
    assert result.start["mae_ms"] == 0 and result.end["mae_ms"] == 0
    assert result.cer == 0 and result.char_recall == 1
    assert "起点" in render_markdown(result) and "终点" in render_markdown(result)
    # 参考没有 pauses 时给提示而不是误称已检查
    assert any("pauses_ms" in w for w in result.warnings)


def test_one_sentence_split_into_two_cues_is_merged_for_timing():
    reference = ref([("今天天气不错我们出去走走吧", 1000, 5000)])
    cues = [Cue(1000, 2800, "今天天气不错"), Cue(2800, 5000, "我们出去走走吧")]
    alignment = align_cues(reference.sentences, cues)
    assert len(alignment.matches) == 1 and alignment.matches[0].kind == "split"
    assert alignment.matches[0].pred_indices == (0, 1)
    assert alignment.split_count == 1 and not alignment.missing_ref_indices and not alignment.extra_pred_indices
    result = evaluate(reference, cues)
    assert result.passed and result.start["mae_ms"] == 0 and result.end["mae_ms"] == 0
    assert result.split_count == 1


def test_multiple_reference_sentences_in_one_cue_are_split_by_chars():
    reference = ref([("今天天气不错", 1000, 3000), ("我们出去走走吧", 3200, 5200)])
    cues = [Cue(1000, 5200, "今天天气不错，我们出去走走吧。")]
    alignment = align_cues(reference.sentences, cues)
    assert len(alignment.matches) == 2 and all(m.kind == "merged" for m in alignment.matches)
    assert alignment.merged_count == 1
    first, second = alignment.matches
    assert first.predicted_start_ms == 1000 and second.predicted_end_ms == 5200
    assert first.predicted_end_ms == second.predicted_start_ms
    result = evaluate(reference, cues)
    assert result.passed
    assert abs(first.end_err_ms) <= 1000 and abs(second.start_err_ms) <= 1000


def test_typo_matches_but_cer_reported():
    reference = ref([("今天天气真不错", 0, 2000)])
    cues = [Cue(100, 2100, "今天天气很不错")]
    result = evaluate(reference, cues)
    assert result.matched_count == 1 and result.missing_count == 0
    assert result.cer == pytest.approx(1 / 7)
    assert result.start["mae_ms"] == 100 and result.end["mae_ms"] == 100
    assert result.passed


def test_missing_and_extra_cues_fail_the_gate():
    reference = ref([("第一句话。", 0, 1000), ("第二句话。", 1500, 2500)])
    one = evaluate(reference, [Cue(0, 1000, "第一句话。")])
    assert one.missing_count == 1 and not one.passed
    assert any("漏句" in f for f in one.failures)

    one_ref = ref([("第一句话。", 0, 1000)])
    extra = evaluate(one_ref, [Cue(0, 1000, "第一句话。"), Cue(1100, 1600, "完全无关的额外内容。")])
    assert extra.extra_count == 1 and not extra.passed
    assert any("多出" in f for f in extra.failures)


def test_long_pause_covered_by_a_cue_triggers_redline():
    reference = ref(
        [("第一句话。", 0, 1000), ("第二句话。", 6000, 8000)],
        pauses=[(1000, 6000)],
    )
    cues = [Cue(0, 8000, "第一句话。第二句话。")]
    result = evaluate(reference, cues)
    assert not result.passed
    assert any("长停顿" in f for f in result.failures)
    # 正确的留白版本（头尾修剪）通过
    good = [Cue(0, 1000, "第一句话。"), Cue(6000, 8000, "第二句话。")]
    assert evaluate(reference, good).passed


def test_start_and_end_errors_are_separate_and_scenario_thresholds_work():
    reference = ref([("第一句话。", 1000, 3000), ("第二句话。", 5000, 7000)])
    shifted_start = [Cue(1200, 3000, "第一句话。"), Cue(5200, 7000, "第二句话。")]
    r1 = evaluate(reference, shifted_start)
    assert r1.start["signed_mean_ms"] == 200 and r1.start["mae_ms"] == 200
    assert r1.end["mae_ms"] == 0
    assert r1.passed
    r2 = evaluate(reference, shifted_start, start_mae_ms=100)
    assert not r2.passed and r2.end["mae_ms"] == 0
    big = [Cue(3000, 3000 + 2000, "第一句话。"), Cue(7000, 9000, "第二句话。")]
    r3 = evaluate(reference, big)
    assert r3.start["mae_ms"] == 2000 and not r3.passed
    assert any("起点 MAE" in f for f in r3.failures)


def test_synthetic_reference_is_not_acceptance_eligible():
    reference = ref([("你好。", 0, 1000)], kind="synthetic")
    result = evaluate(reference, [Cue(0, 1000, "你好。")])
    assert result.passed is True and result.acceptance_eligible is False
    assert "非真人验收" in render_markdown(result)


def test_load_reference_rejects_bad_and_accepts_good(work_tmp):
    raw = {
        "kind": "human", "scenario": "normal", "source": "x",
        "sentences": [{"text": "你好。", "start_ms": 0, "end_ms": 1000}],
        "pauses_ms": [[1000, 2000]],
    }
    path = work_tmp / "ref.json"
    path.write_text(json.dumps(raw, ensure_ascii=False), encoding="utf-8")
    r = load_reference(path)
    assert r.scenario == "normal" and r.sentences[0].text == "你好。" and r.pauses_ms == ((1000, 2000),)
    path.write_text(json.dumps({"sentences": []}), encoding="utf-8")
    with pytest.raises(EvaluationError):
        load_reference(path)
