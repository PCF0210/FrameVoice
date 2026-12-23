"""逐词（中文按单字）近似对齐：口播权重 + 音频能量低谷吸附，并可导出 JSON。

DeepSeek ASR 不返回词级时间戳，因此这里的结果属于可解释的近似对齐，
不是声学强制对齐模型；输出中会明确标记 approximate=true。
"""

from __future__ import annotations

import json
import os
import unicodedata
import uuid
from dataclasses import dataclass
from pathlib import Path
from typing import Sequence

from . import media as _media
from .media import EnergyEnvelope, EnergyValley, energy_valleys
from .subtitles import Cue, format_srt_time, spoken_weight


@dataclass(frozen=True)
class WordTiming:
    text: str
    start_ms: int
    end_ms: int
    char_start: int
    char_end: int
    snapped: bool = False


@dataclass(frozen=True)
class CueWordAlignment:
    start_ms: int
    end_ms: int
    text: str
    words: tuple[WordTiming, ...]
    snapped_boundaries: int = 0


def _is_wide_letter(ch: str) -> bool:
    return ch.isalnum() and unicodedata.east_asian_width(ch) in ("W", "F")


def tokenize_spoken_units(text: str) -> list[tuple[str, int, int]]:
    """拉丁词按整词、中日韩等宽字符按单字切分，保留原文中的字符区间。"""
    raw = str(text)
    tokens: list[tuple[str, int, int]] = []
    i = 0
    while i < len(raw):
        ch = raw[i]
        if _is_wide_letter(ch):
            tokens.append((ch, i, i + 1))
            i += 1
            continue
        if ch.isalnum():
            start = i
            i += 1
            while i < len(raw):
                current = raw[i]
                if current.isalnum() and not _is_wide_letter(current):
                    i += 1
                    continue
                if (
                    current in "'’"
                    and i + 1 < len(raw)
                    and raw[i + 1].isalnum()
                    and not _is_wide_letter(raw[i + 1])
                ):
                    i += 1
                    continue
                break
            tokens.append((raw[start:i], start, i))
            continue
        i += 1
    return tokens


def _weighted_bounds(start_ms: int, end_ms: int, weights: Sequence[float]) -> list[int]:
    count = len(weights)
    if count == 0:
        return [start_ms, end_ms]
    span = max(0, end_ms - start_ms)
    total = max(0.001, sum(weights))
    bounds = [start_ms]
    cumulative = 0.0
    for i in range(count - 1):
        cumulative += weights[i]
        target = start_ms + int(round(span * cumulative / total))
        if span >= count:
            target = max(bounds[-1] + 1, min(end_ms - (count - 1 - i), target))
        else:
            target = max(bounds[-1], min(end_ms, target))
        bounds.append(target)
    bounds.append(max(bounds[-1], end_ms))
    return bounds


def _align_cue(
    cue: Cue,
    valleys: Sequence[EnergyValley],
    *,
    max_snap_ms: int,
) -> CueWordAlignment:
    tokens = tokenize_spoken_units(cue.text)
    if not tokens:
        return CueWordAlignment(cue.start_ms, cue.end_ms, cue.text, ())
    weights = [spoken_weight(token) for token, _start, _end in tokens]
    bounds = _weighted_bounds(cue.start_ms, cue.end_ms, weights)
    snapped_flags = [False] * len(tokens)
    count = len(tokens)
    span = cue.end_ms - cue.start_ms
    if valleys and count > 1 and span >= count * 2:
        min_gap = max(1, min(60, span // max(2, count * 3)))
        tolerance = max(18, min(180, min(int(max_snap_ms), max(1, span // max(2, count)) * 2 // 3)))
        available = [v for v in valleys if cue.start_ms < v.time_ms < cue.end_ms]
        used: set[int] = set()
        previous = cue.start_ms
        for boundary_idx in range(1, count):
            remaining_after = count - 1 - boundary_idx
            low = previous + min_gap
            high = cue.end_ms - min_gap * (remaining_after + 1)
            target = bounds[boundary_idx]
            best_idx: int | None = None
            best_distance = tolerance + 1e-9
            if low <= high:
                for vi, valley in enumerate(available):
                    if vi in used or valley.time_ms < low or valley.time_ms > high:
                        continue
                    distance = abs(valley.time_ms - target)
                    if distance <= best_distance:
                        best_distance = distance
                        best_idx = vi
            if best_idx is not None and best_distance <= tolerance:
                used.add(best_idx)
                bounds[boundary_idx] = available[best_idx].time_ms
                snapped_flags[boundary_idx] = True
            # 后续边界必须单调；即使没有吸附也以当前确定为起点。
            bounds[boundary_idx] = max(previous + 1, min(cue.end_ms - remaining_after, bounds[boundary_idx]))
            previous = bounds[boundary_idx]
    words: list[WordTiming] = []
    for idx, (token, char_start, char_end) in enumerate(tokens):
        word_start, word_end = bounds[idx], bounds[idx + 1]
        if span >= count:
            word_end = max(word_start + 1, word_end)
            if idx + 1 < count:
                word_end = min(word_end, cue.end_ms - (count - 1 - idx))
        else:
            word_end = max(word_start, word_end)
        if idx + 1 < count:
            bounds[idx + 1] = word_end
        words.append(WordTiming(
            token, word_start, word_end, char_start, char_end,
            snapped=bool(snapped_flags[idx]),
        ))
    if words:
        last = words[-1]
        end = max(last.start_ms, cue.end_ms)
        words[-1] = WordTiming(last.text, last.start_ms, end, last.char_start, last.char_end, last.snapped)
    return CueWordAlignment(
        cue.start_ms, cue.end_ms, cue.text, tuple(words), sum(1 for flag in snapped_flags if flag),
    )


def align_cues_words(
    cues: Sequence[Cue],
    energy: EnergyEnvelope | None = None,
    *,
    max_snap_ms: int = 180,
) -> list[CueWordAlignment]:
    """为每条字幕生成词级时间；有明显能量低谷时把内部边界吸附到该位置。"""
    valleys: tuple[EnergyValley, ...] = ()
    if energy is not None and energy.frame_ms > 0 and len(energy.db) >= 5:
        total_ms = len(energy.db) * int(energy.frame_ms)
        try:
            valleys = energy_valleys(
                energy, 0, total_ms, min_drop_db=4.0, window_ms=120, min_sep_ms=60,
            )
        except Exception:
            valleys = ()
    native = _media._native
    if native is not None and hasattr(native, "align_words_cues"):
        tokenized = [tokenize_spoken_units(cue.text) for cue in cues]
        raw = native.align_words_cues(
            [int(cue.start_ms) for cue in cues],
            [int(cue.end_ms) for cue in cues],
            [[float(spoken_weight(token)) for token, _start, _end in tokens] for tokens in tokenized],
            [int(v.time_ms) for v in valleys],
            int(max_snap_ms),
        )
        results: list[CueWordAlignment] = []
        for cue, tokens, cue_words in zip(cues, tokenized, raw):
            if not tokens:
                results.append(CueWordAlignment(cue.start_ms, cue.end_ms, cue.text, ()))
                continue
            words = tuple(
                WordTiming(token, int(start), int(end), char_start, char_end, snapped=bool(snapped))
                for (token, char_start, char_end), (start, end, snapped) in zip(tokens, cue_words)
            )
            results.append(CueWordAlignment(
                cue.start_ms, cue.end_ms, cue.text, words,
                sum(1 for word in words if word.snapped),
            ))
        return results
    return [_align_cue(cue, valleys, max_snap_ms=int(max_snap_ms)) for cue in cues]


def word_alignment_payload(
    cues: Sequence[Cue], alignments: Sequence[CueWordAlignment]
) -> dict[str, object]:
    if len(cues) != len(alignments):
        raise ValueError("字幕与逐词对齐结果数量不一致")
    snapped = sum(a.snapped_boundaries for a in alignments)
    return {
        "format": "framevoice-word-alignment-v1",
        "approximate": True,
        "method": "energy_valley_snap" if snapped else "spoken_weight",
        "snapped_boundaries": snapped,
        "cues": [
            {
                "index": idx + 1,
                "start_ms": alignment.start_ms,
                "end_ms": alignment.end_ms,
                "start": format_srt_time(alignment.start_ms),
                "end": format_srt_time(alignment.end_ms),
                "text": alignment.text,
                "words": [
                    {
                        "text": word.text,
                        "start_ms": word.start_ms,
                        "end_ms": word.end_ms,
                        "start": format_srt_time(word.start_ms),
                        "end": format_srt_time(word.end_ms),
                        "char_start": word.char_start,
                        "char_end": word.char_end,
                        "snapped": word.snapped,
                    }
                    for word in alignment.words
                ],
            }
            for idx, alignment in enumerate(alignments)
        ],
    }


def save_word_alignment(
    path: str | os.PathLike,
    cues: Sequence[Cue],
    alignments: Sequence[CueWordAlignment],
) -> Path:
    target = Path(path)
    target.parent.mkdir(parents=True, exist_ok=True)
    payload = word_alignment_payload(cues, alignments)
    temp = target.with_name(f".{target.name}.{uuid.uuid4().hex[:10]}.tmp")
    try:
        temp.write_text(json.dumps(payload, ensure_ascii=False, indent=2) + "\n", encoding="utf-8", newline="\n")
        os.replace(temp, target)
    finally:
        try:
            temp.unlink(missing_ok=True)
        except OSError:
            pass
    return target
