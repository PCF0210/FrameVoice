"""把识别文本与片段的时间信息变成字幕时间轴。

时间轴是近似：DeepSeek ASR 只返回整片文本，没有词级时间戳。
两个可替换策略：
  - weighted：仅按口播权重分配整片时间（基线 / 兜底）
  - silence_aware：利用片内停顿修剪头尾静音、在有声时间轴上分配、在停顿处留白
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Iterable, Sequence

from .media import EnergyEnvelope, EnergyValley, Pause, energy_valleys, normalize_pauses
from .subtitles import Cue, TextBlock, layout_text_blocks, unwrap_wrapped_lines


class TimelineError(Exception):
    pass


def _clip_pauses(pauses: Iterable[Pause | tuple[int | float, int | float]], start_ms: int, end_ms: int) -> list[Pause]:
    out: list[Pause] = []
    for p in normalize_pauses(pauses, end_ms):
        s, e = max(start_ms, p.start_ms), min(end_ms, p.end_ms)
        if e > s:
            out.append(Pause(s, e))
    return normalize_pauses(out, end_ms)


def _speech_intervals(start_ms: int, end_ms: int, pauses: Sequence[Pause]) -> list[tuple[int, int]]:
    out: list[tuple[int, int]] = []
    cursor = start_ms
    for p in pauses:
        if p.start_ms > cursor:
            out.append((cursor, p.start_ms))
        cursor = max(cursor, p.end_ms)
    if cursor < end_ms:
        out.append((cursor, end_ms))
    return [(s, e) for s, e in out if e > s]


def _time_at_voiced_offset(speech: Sequence[tuple[int, int]], offset_ms: float) -> int:
    if not speech:
        raise TimelineError("没有有声区间")
    if offset_ms <= 0:
        return speech[0][0]
    remaining = float(offset_ms)
    for s, e in speech:
        length = float(e - s)
        if remaining < length - 1e-9:
            return int(round(s + remaining))
        remaining -= length
    return speech[-1][1]


def _voiced_before(speech: Sequence[tuple[int, int]], t_ms: int) -> float:
    total = 0.0
    for s, e in speech:
        if t_ms <= s:
            break
        total += float(min(t_ms, e) - s)
        if t_ms < e:
            break
    return max(0.0, total)


def _strictly_voiced(speech: Sequence[tuple[int, int]], t_ms: int) -> bool:
    return any(s + 1 < t_ms < e - 1 for s, e in speech)


class TimelineAligner:
    name = "base"
    version = 1

    def align(
        self,
        text: str,
        *,
        chunk_start_ms: int,
        chunk_end_ms: int,
        pauses: Iterable[Pause | tuple[int | float, int | float]] = (),
        max_line_chars: int = 16,
        max_lines: int = 2,
        energy: EnergyEnvelope | None = None,
    ) -> list[Cue]:
        blocks = layout_text_blocks(text, max_line_chars, max_lines)
        return self.align_blocks(
            blocks,
            chunk_start_ms=chunk_start_ms,
            chunk_end_ms=chunk_end_ms,
            pauses=pauses,
            energy=energy,
        )

    def align_blocks(
        self,
        blocks: Sequence[TextBlock],
        *,
        chunk_start_ms: int,
        chunk_end_ms: int,
        pauses: Iterable[Pause | tuple[int | float, int | float]] = (),
        energy: EnergyEnvelope | None = None,
    ) -> list[Cue]:
        raise NotImplementedError


class WeightedAligner(TimelineAligner):
    """基线：按每条字幕的口播权重切分整片时长；首尾相接。"""

    name = "weighted"
    version = 1

    def align_blocks(
        self,
        blocks: Sequence[TextBlock],
        *,
        chunk_start_ms: int,
        chunk_end_ms: int,
        pauses: Iterable[Pause | tuple[int | float, int | float]] = (),
        energy: EnergyEnvelope | None = None,
    ) -> list[Cue]:
        if not blocks:
            return []
        if chunk_end_ms <= chunk_start_ms:
            raise TimelineError("片段时长必须为正")
        span = chunk_end_ms - chunk_start_ms
        n = len(blocks)
        if span < n:
            raise TimelineError("片段时长不足以给每条字幕分配至少 1 毫秒")
        weights = [max(0.01, float(b.weight)) for b in blocks]
        total = sum(weights)
        boundaries = [chunk_start_ms]
        cum = 0.0
        for i in range(n - 1):
            cum += weights[i]
            target = chunk_start_ms + int(round(span * cum / total))
            low = boundaries[-1] + 1
            high = chunk_end_ms - (n - 1 - i)
            boundaries.append(max(low, min(high, target)))
        boundaries.append(chunk_end_ms)
        return [
            Cue(boundaries[i], boundaries[i + 1], blocks[i].text)
            for i in range(n)
        ]


class SilenceAwareAligner(TimelineAligner):
    """利用片内停顿：头尾静音修剪、在有声时间轴上按权重推进、在停顿处留白。

    没有可靠停顿、停顿碎片过多或分配异常时退回 WeightedAligner。
    这是启发式近似，不是强制对齐。
    """

    name = "silence_aware"
    version = 1
    snap_ratio = 0.15
    snap_min_ms = 400
    snap_max_ms = 1500
    min_voiced_ratio = 0.12
    max_fragment_factor = 4
    min_fragment_limit = 8
    split_long_pause_ms = 1000
    max_refinement_passes = 6

    def align(
        self,
        text: str,
        *,
        chunk_start_ms: int,
        chunk_end_ms: int,
        pauses: Iterable[Pause | tuple[int | float, int | float]] = (),
        max_line_chars: int = 16,
        max_lines: int = 2,
        energy: EnergyEnvelope | None = None,
    ) -> list[Cue]:
        """文本合并成一条后若横跨 ≥1 秒的停顿，就按标点拆细后重新对齐。

        例如「第一句。第二句。」被排版合成一条，但中间停了 5 秒：
        拆成两个 TextBlock，让边界可以吸附到停顿并留白。
        """
        pauses_list = list(pauses)
        blocks = layout_text_blocks(text, max_line_chars, max_lines)
        clipped = _clip_pauses(pauses_list, chunk_start_ms, chunk_end_ms)
        long_pauses = [p for p in clipped if p.end_ms - p.start_ms >= self.split_long_pause_ms]
        if not blocks or not long_pauses:
            return self.align_blocks(
                blocks,
                chunk_start_ms=chunk_start_ms,
                chunk_end_ms=chunk_end_ms,
                pauses=pauses_list,
                energy=energy,
            )
        cues: list[Cue] = []
        for _ in range(self.max_refinement_passes):
            cues = self.align_blocks(
                blocks,
                chunk_start_ms=chunk_start_ms,
                chunk_end_ms=chunk_end_ms,
                pauses=pauses_list,
                energy=energy,
            )
            bad = {
                i for i, cue in enumerate(cues)
                if any(cue.start_ms <= p.start_ms and cue.end_ms >= p.end_ms for p in long_pauses)
            }
            if not bad:
                break
            new_blocks: list[TextBlock] = []
            changed = False
            for i, block in enumerate(blocks):
                if i in bad:
                    # 优先用排版前的原始段落重新分句，避免把硬换行 / 中英混排处的空格猜错。
                    source_text = block.raw_text or unwrap_wrapped_lines(block.text)
                    atoms = layout_text_blocks(source_text, max_line_chars, max_lines, merge_short=False)
                    if len(atoms) > 1:
                        new_blocks.extend(atoms)
                        changed = True
                        continue
                new_blocks.append(block)
            if not changed:
                break
            blocks = new_blocks
        return cues

    def align_blocks(
        self,
        blocks: Sequence[TextBlock],
        *,
        chunk_start_ms: int,
        chunk_end_ms: int,
        pauses: Iterable[Pause | tuple[int | float, int | float]] = (),
        energy: EnergyEnvelope | None = None,
    ) -> list[Cue]:
        if not blocks:
            return []
        if chunk_end_ms <= chunk_start_ms:
            raise TimelineError("片段时长必须为正")
        pauses_list = list(pauses)
        weighted = WeightedAligner()

        def fallback() -> list[Cue]:
            return weighted.align_blocks(
                blocks, chunk_start_ms=chunk_start_ms, chunk_end_ms=chunk_end_ms, pauses=pauses_list
            )

        clipped = _clip_pauses(pauses_list, chunk_start_ms, chunk_end_ms)
        valleys = energy_valleys(energy, chunk_start_ms, chunk_end_ms)
        if not clipped and not valleys:
            return fallback()
        speech = _speech_intervals(chunk_start_ms, chunk_end_ms, clipped)
        if not speech:
            return fallback()
        total_voiced = sum(e - s for s, e in speech)
        span = chunk_end_ms - chunk_start_ms
        n = len(blocks)
        if total_voiced < max(200, int(round(span * self.min_voiced_ratio))):
            return fallback()
        if len(speech) > max(self.min_fragment_limit, self.max_fragment_factor * n):
            return fallback()

        speech_start, speech_end = speech[0][0], speech[-1][1]
        speech_span = speech_end - speech_start
        if speech_span <= 0 or speech_end - speech_start < n:
            return fallback()

        # 头尾 trimming 后位于 speech_start..speech_end 内的停顿可用来留白。
        gaps = [p for p in clipped if p.start_ms >= speech_start and p.end_ms <= speech_end]
        gap_voiced = [_voiced_before(speech, p.start_ms) for p in gaps]
        tolerance = min(self.snap_max_ms, max(self.snap_min_ms, int(round(total_voiced * self.snap_ratio))))
        weights = [max(0.01, float(b.weight)) for b in blocks]
        total_w = sum(weights)
        avg_duration = total_voiced / max(1, n)
        energy_tolerance = min(350, max(140, int(round(avg_duration * 0.22))))
        energy_min_gap = max(20, min(80, int(round(avg_duration * 0.08))))

        cues: list[Cue] = []
        cur_start = speech_start
        prev_anchor = 0.0
        used: set[int] = set()
        cum = 0.0

        for i in range(n - 1):
            cum += weights[i]
            target = total_voiced * cum / total_w
            target = max(target, prev_anchor + 0.001)
            # 找最近的未使用停顿，且必须在已分配位置之后。
            best_idx: int | None = None
            best_dist = tolerance + 1e-6
            for gi, p in enumerate(gaps):
                if gi in used:
                    continue
                v = gap_voiced[gi]
                if v <= prev_anchor + 1e-6 or v >= total_voiced - 1e-6:
                    continue
                dist = abs(v - target)
                if dist < best_dist:
                    best_dist = dist
                    best_idx = gi
            snapped = False
            end_time = cur_start
            next_start = cur_start
            anchor = target
            if best_idx is not None:
                p = gaps[best_idx]
                v = gap_voiced[best_idx]
                # 不允许把当前或后面的字幕挤成非正时长。
                if p.start_ms > cur_start and p.end_ms < speech_end and v > prev_anchor + 1e-6:
                    used.add(best_idx)
                    end_time = p.start_ms
                    next_start = p.end_ms
                    anchor = v
                    snapped = True
            if not snapped:
                anchor = min(float(total_voiced), max(target, prev_anchor + 1.0))
                end_time = _time_at_voiced_offset(speech, anchor)
                next_start = end_time
                # 轻量增强：优先把预测边界吸附到真实音频中的能量低谷（换气 / 弱停顿）。
                if valleys:
                    remaining = n - 1 - i
                    best_valley: EnergyValley | None = None
                    best_dist = energy_tolerance + 1e-6
                    predicted = end_time
                    for valley in valleys:
                        t = valley.time_ms
                        if t <= cur_start + energy_min_gap or speech_end - t < remaining:
                            continue
                        if not _strictly_voiced(speech, t):
                            continue
                        v_anchor = _voiced_before(speech, t)
                        if v_anchor <= prev_anchor + 1e-6:
                            continue
                        dist = abs(t - predicted)
                        if dist < best_dist:
                            best_dist = dist
                            best_valley = valley
                    if best_valley is not None:
                        end_time = best_valley.time_ms
                        next_start = end_time
                        anchor = _voiced_before(speech, end_time)
            if end_time <= cur_start or next_start >= speech_end or next_start < end_time:
                # 极端/噪声输入不强行硬凑，直接退回可靠基线。
                return fallback()
            cues.append(Cue(cur_start, end_time, blocks[i].text))
            cur_start = next_start
            prev_anchor = anchor

        if speech_end <= cur_start or speech_end - speech_start < n:
            return fallback()
        cues.append(Cue(cur_start, speech_end, blocks[-1].text))
        for cue in cues:
            if cue.end_ms <= cue.start_ms:
                return fallback()
        return cues


_ALIGNERS: dict[str, type[TimelineAligner]] = {
    WeightedAligner.name: WeightedAligner,
    SilenceAwareAligner.name: SilenceAwareAligner,
}


def get_aligner(name: str) -> TimelineAligner:
    try:
        return _ALIGNERS[name]()
    except KeyError:
        raise TimelineError(f"未知的时间轴策略：{name}") from None
