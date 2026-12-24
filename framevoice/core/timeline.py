"""把识别文本与片段的时间信息变成字幕时间轴。

时间轴是近似：DeepSeek ASR 只返回整片文本，没有词级时间戳。
两个可替换策略：
  - weighted：仅按口播权重分配整片时间（基线 / 兜底）
  - silence_aware：利用片内停顿、能量低谷与语速一致性全局分配时间，
    修剪头尾静音、在停顿处留白，并优先把句末标点对应的边界吸附到音频停顿
"""

from __future__ import annotations

import bisect
from dataclasses import dataclass
from typing import Iterable, Sequence

from . import media as _media
from .acoustic import AcousticFeatures
from .media import (
    EnergyEnvelope,
    EnergyPause,
    EnergyValley,
    Pause,
    energy_pauses,
    energy_valleys,
    normalize_pauses,
)
from .subtitles import Cue, TextBlock, layout_text_blocks, unwrap_wrapped_lines
from .silero_vad import silero_pause_intervals
from .text_timing import boundary_pause_prior_ms, timing_weight

_STRONG_END = frozenset("。！？.!?…")
_MEDIUM_END = frozenset("，,、；;：:—")
_CLOSERS = frozenset("”’）)]】》」』\"'")


class TimelineError(Exception):
    pass


def boundary_strength(text: str) -> int:
    """文本边界强度：2 = 句末，1 = 句内停顿标点，0 = 换行 / 无标点。"""
    s = str(text or "").strip()
    while s and s[-1] in _CLOSERS:
        s = s[:-1].rstrip()
    if not s:
        return 0
    ch = s[-1]
    if ch in _STRONG_END:
        return 2
    if ch in _MEDIUM_END:
        return 1
    return 0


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


def _voiced_before_fast(
    speech: Sequence[tuple[int, int]], prefix: Sequence[float], ends: Sequence[int], t_ms: int
) -> float:
    """_voiced_before 的前缀和版本：二分定位语音段，O(log S)。"""
    lo = bisect.bisect_right(ends, t_ms)
    total = prefix[lo]
    if lo < len(speech) and speech[lo][0] < t_ms:
        total += float(t_ms - speech[lo][0])
    return max(0.0, total)


def _speech_prefix(speech: Sequence[tuple[int, int]]) -> list[float]:
    prefix = [0.0]
    for s, e in speech:
        prefix.append(prefix[-1] + float(e - s))
    return prefix


def _time_bounds_at_voiced_offset(
    speech: Sequence[tuple[int, int]], offset_ms: float, prefix: Sequence[float] | None = None
) -> tuple[int, int]:
    """把有声时间轴偏移映射回真实时间。

    返回 (前一条字幕的结束时间, 后一条字幕的开始时间)：
    位于语音内部时两者相同；恰好落在停顿边界时返回停顿的起止，自然留白。
    """
    if prefix is None:
        prefix = _speech_prefix(speech)
    total = prefix[-1]
    if offset_ms <= 1e-6:
        t = speech[0][0]
        return t, t
    if offset_ms >= total - 1e-6:
        t = speech[-1][1]
        return t, t
    m = bisect.bisect_left(prefix, offset_ms - 1e-6, 1)
    if m >= len(prefix):
        m = len(speech)
    i = m - 1
    if abs(offset_ms - prefix[m]) <= 1e-6:
        if m < len(speech):
            return int(speech[i][1]), int(speech[m][0])
        return int(speech[i][1]), int(speech[i][1])
    s = speech[i][0]
    t = int(round(s + (offset_ms - prefix[i])))
    return t, t


@dataclass(frozen=True)
class _AcousticPause:
    """用于全局对齐的候选停顿（真实停顿或能量低谷段）。"""

    start_ms: int
    end_ms: int
    quality: float
    duration_ms: int
    voiced_offset: float = 0.0


class TimelineAligner:
    name = "base"
    version = 1
    last_confidences: list[float] = []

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
        acoustic: AcousticFeatures | None = None,
    ) -> list[Cue]:
        blocks = layout_text_blocks(text, max_line_chars, max_lines)
        cues = self.align_blocks(
            blocks,
            chunk_start_ms=chunk_start_ms,
            chunk_end_ms=chunk_end_ms,
            pauses=pauses,
            energy=energy,
            acoustic=acoustic,
        )
        if len(getattr(self, "last_confidences", ()) or ()) != len(cues):
            self.last_confidences = [0.25] * len(cues)
        return cues

    def align_with_confidence(
        self,
        text: str,
        *,
        chunk_start_ms: int,
        chunk_end_ms: int,
        pauses: Iterable[Pause | tuple[int | float, int | float]] = (),
        max_line_chars: int = 16,
        max_lines: int = 2,
        energy: EnergyEnvelope | None = None,
        acoustic: AcousticFeatures | None = None,
    ) -> tuple[list[Cue], list[float]]:
        """对齐并返回每条字幕的置信度（0–1）：停顿锚定 > 音节核细化 > 低谷吸附 > 纯插值。"""
        cues = self.align(
            text,
            chunk_start_ms=chunk_start_ms,
            chunk_end_ms=chunk_end_ms,
            pauses=pauses,
            max_line_chars=max_line_chars,
            max_lines=max_lines,
            energy=energy,
            acoustic=acoustic,
        )
        confidences = list(getattr(self, "last_confidences", ()) or ())
        if len(confidences) != len(cues):
            confidences = [0.25] * len(cues)
        return cues, confidences

    def align_blocks(
        self,
        blocks: Sequence[TextBlock],
        *,
        chunk_start_ms: int,
        chunk_end_ms: int,
        pauses: Iterable[Pause | tuple[int | float, int | float]] = (),
        energy: EnergyEnvelope | None = None,
        acoustic: AcousticFeatures | None = None,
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
        acoustic: AcousticFeatures | None = None,
    ) -> list[Cue]:
        if not blocks:
            self.last_confidences = []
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
        self.last_confidences = [0.25] * n
        return [
            Cue(boundaries[i], boundaries[i + 1], blocks[i].text)
            for i in range(n)
        ]


class SilenceAwareAligner(TimelineAligner):
    """利用片内停顿与能量结构：全局对齐句读边界，再吸附局部能量低谷。

    与逐边界贪心不同，这里用动态规划同时决定所有字幕边界：
      * 强标点（句末）优先对齐到明显停顿；逗号等句内标点可对齐到较短停顿；
      * 段内语速允许合理波动，但以片段整体语速为基准做一致性约束，
        避免说话人忽快忽慢时整段权重漂移；
      * 未被停顿吸附的边界在相邻锚点之间按权重插值，并吸附到附近的
        能量低谷（换气 / 弱停顿）。
    这是启发式近似，不是声学强制对齐模型。
    """

    name = "silence_aware"
    version = 3
    min_voiced_ratio = 0.12
    max_fragment_factor = 4
    min_fragment_limit = 8
    split_long_pause_ms = 300
    max_refinement_passes = 6

    _rate_sigma = 0.60
    _rate_cost_cap = 12.0
    _min_block_ms = 20
    # 短于该时长的能量低能量段（音节闭合、爆破闭塞等）不作为边界锚点候选，
    # 仍参与语音区间切分；避免数字静音 / 噪声门录音里 DP 误吸附到音节间隙。
    min_soft_pause_ms = 60

    # ------------------------------------------------------------ 对齐主流程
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
        acoustic: AcousticFeatures | None = None,
    ) -> list[Cue]:
        """文本合并成一条后若横跨明显停顿，就按标点拆细后重新对齐。"""
        self.last_confidences = []
        pauses_list = list(pauses)
        blocks = layout_text_blocks(text, max_line_chars, max_lines)
        if not blocks:
            return []
        clipped = _clip_pauses(pauses_list, chunk_start_ms, chunk_end_ms)
        split_pauses = list(clipped)
        if energy is not None:
            split_pauses = normalize_pauses(
                split_pauses
                + [Pause(gap.start_ms, gap.end_ms) for gap in energy_pauses(energy, chunk_start_ms, chunk_end_ms)],
                chunk_end_ms,
            )
        notable = [p for p in split_pauses if p.end_ms - p.start_ms >= self.split_long_pause_ms]
        if not notable:
            return self.align_blocks(
                blocks,
                chunk_start_ms=chunk_start_ms,
                chunk_end_ms=chunk_end_ms,
                pauses=pauses_list,
                energy=energy,
                acoustic=acoustic,
            )
        cues: list[Cue] = []
        for _ in range(self.max_refinement_passes):
            cues = self.align_blocks(
                blocks,
                chunk_start_ms=chunk_start_ms,
                chunk_end_ms=chunk_end_ms,
                pauses=pauses_list,
                energy=energy,
                acoustic=acoustic,
            )
            bad = {
                i for i, cue in enumerate(cues)
                if any(cue.start_ms <= p.start_ms and cue.end_ms >= p.end_ms for p in notable)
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

    # ------------------------------------------------------------ 核心对齐
    def align_blocks(
        self,
        blocks: Sequence[TextBlock],
        *,
        chunk_start_ms: int,
        chunk_end_ms: int,
        pauses: Iterable[Pause | tuple[int | float, int | float]] = (),
        energy: EnergyEnvelope | None = None,
        acoustic: AcousticFeatures | None = None,
    ) -> list[Cue]:
        if not blocks:
            self.last_confidences = []
            return []
        if chunk_end_ms <= chunk_start_ms:
            raise TimelineError("片段时长必须为正")
        pauses_list = list(pauses)
        weighted = WeightedAligner()

        def fallback() -> list[Cue]:
            result = weighted.align_blocks(
                blocks, chunk_start_ms=chunk_start_ms, chunk_end_ms=chunk_end_ms, pauses=pauses_list
            )
            self.last_confidences = [0.25] * len(result)
            return result

        n = len(blocks)
        hard = _clip_pauses(pauses_list, chunk_start_ms, chunk_end_ms)
        hard_speech = _speech_intervals(chunk_start_ms, chunk_end_ms, hard)
        if len(hard_speech) > max(self.min_fragment_limit, self.max_fragment_factor * n):
            return fallback()

        # 能量包络补充 FFmpeg 可能漏掉的短停顿，并参与头尾静音修剪。
        soft: list[EnergyPause] = list(energy_pauses(energy, chunk_start_ms, chunk_end_ms)) if energy is not None else []
        # Silero 自校准可信时，剔除“能量有下凹但模型认为仍在说话”的假停顿（轻读、辅音闭合），
        # 减少 DP 把句号/逗号错配到句中浅低谷的概率。
        if acoustic is not None and acoustic.silero_prob and acoustic.silero_reliable():
            hop_ms = max(1, int(acoustic.frame_ms))
            filtered_soft: list[EnergyPause] = []
            for g in soft:
                i0 = max(0, int(g.start_ms) // hop_ms)
                i1 = min(len(acoustic.silero_prob) - 1, max(i0, int(g.end_ms) // hop_ms - 1))
                seg = acoustic.silero_prob[i0 : i1 + 1]
                mean_sp = float(sum(seg) / len(seg)) if len(seg) else 0.0
                if mean_sp < 0.70:
                    filtered_soft.append(g)
            soft = filtered_soft
        # Silero VAD 判定的非语音区间对背景音乐 / 稳态噪声不敏感，补充为 DP 软停顿候选。
        # 注意：不改写 speech 有声区间（避免模型把合成音/清唱误判为非语音时破坏整体时长分配）；
        # 且只采纳内部不含音节核的候选（真停顿内没有元音峰，误判段内则密集分布音节核）。
        silero_trusted = bool(
            acoustic is not None and acoustic.silero_prob and acoustic.silero_reliable()
        )
        if silero_trusted:
            hop_ms = max(1, int(acoustic.frame_ms))
            nuclei_arr = sorted(int(t) for t in acoustic.nuclei_times_ms)
            for s, e in silero_pause_intervals(
                acoustic.silero_prob, hop_ms, threshold=0.40, min_duration_ms=70, merge_gap_ms=60
            ):
                cs, ce = max(chunk_start_ms, int(s)), min(chunk_end_ms, int(e))
                dur = ce - cs
                if dur < self.min_soft_pause_ms or dur > 4000:
                    continue
                # 核心保护：元音峰存在的区间正在发声，绝不能作为停顿候选吸附目标。
                lo_idx = bisect.bisect_left(nuclei_arr, cs + 15)
                hi_idx = bisect.bisect_right(nuclei_arr, ce - 15)
                if lo_idx < hi_idx:
                    continue
                soft.append(EnergyPause(cs, ce, -40.0, -10.0))
        soft_pauses = [Pause(gap.start_ms, gap.end_ms) for gap in soft]
        # 注意：不用 Silero 区间改写 all_pauses / speech 有声区间坐标，避免局部误判改变全局语速；
        # Silero 仅作为额外 DP 候选停顿锚点参与匹配。
        all_pauses = normalize_pauses(list(hard) + soft_pauses, chunk_end_ms)
        speech = _speech_intervals(chunk_start_ms, chunk_end_ms, all_pauses)
        if not speech:
            return fallback()
        span = chunk_end_ms - chunk_start_ms
        total_voiced = float(sum(e - s for s, e in speech))
        if total_voiced < max(200.0, float(span) * self.min_voiced_ratio):
            return fallback()
        speech_start, speech_end = speech[0][0], speech[-1][1]
        if speech_end - speech_start < n:
            return fallback()

        weights = [max(0.01, float(b.weight)) for b in blocks]
        total_w = sum(weights)
        cum = [0.0]
        for w in weights:
            cum.append(cum[-1] + w)
        rate = total_voiced / total_w
        strengths = [
            boundary_strength(b.raw_text or unwrap_wrapped_lines(b.text))
            for b in blocks[:-1]
        ]
        pause_priors = [
            boundary_pause_prior_ms(b.raw_text or unwrap_wrapped_lines(b.text))
            for b in blocks[:-1]
        ]

        candidates = self._acoustic_candidates(hard, soft, speech, speech_start, speech_end)
        matches = self._match_pauses(n, cum, rate, strengths, candidates, pause_priors)

        # 重建每条边界；未匹配的边界先插值，再吸附能量低谷。
        valleys = self._valley_candidates(energy, chunk_start_ms, chunk_end_ms, candidates, speech)
        reconstructed = self._reconstruct_boundaries(
            n, weights, cum, rate, total_voiced, speech_start, speech_end,
            chunk_start_ms, chunk_end_ms, speech, matches, candidates, valleys,
        )
        if reconstructed is None:
            return fallback()
        pos_end, pos_start = reconstructed

        nuclei_boundaries: set[int] = set()
        nucleus_valley_boundaries: set[int] = set()
        if acoustic is not None:
            refined = self._refine_with_nuclei(
                blocks, n, pos_end, pos_start, matches, all_pauses, speech, speech_start, speech_end,
                acoustic, valleys,
            )
            if refined is not None:
                pos_end, pos_start, nuclei_boundaries, nucleus_valley_boundaries = refined

        cues: list[Cue] = []
        for i in range(n):
            start = pos_start[i] if i > 0 else speech_start
            end = pos_end[i + 1] if i + 1 < n else speech_end
            if start is None or end is None or end <= start or start < chunk_start_ms or end > chunk_end_ms:
                return fallback()
            if cues and start < cues[-1].end_ms:
                return fallback()
            cues.append(Cue(int(start), int(end), blocks[i].text))
        self.last_confidences = self._boundary_confidences(
            n, pos_end, matches, nuclei_boundaries, valleys, nucleus_valley_boundaries
        )
        return cues

    def _refine_with_nuclei(
        self,
        blocks: Sequence[TextBlock],
        n: int,
        pos_end: list[int | None],
        pos_start: list[int | None],
        matches: dict[int, _AcousticPause],
        all_pauses: Sequence[Pause],
        speech: Sequence[tuple[int, int]],
        speech_start: int,
        speech_end: int,
        acoustic: AcousticFeatures,
        valleys: Sequence[tuple[int, float]],
    ) -> tuple[list[int | None], list[int | None], set[int], set[int]] | None:
        """用音节核（元音峰）细化停顿锚点之间未匹配的句内边界。

        以文本口播音节数为权重，把边界定位到“音节核时间轴”的对应分位点：
        语速快慢变化会被音节核分布自然吸收，不再依赖均匀语速假设。
        音节核视为音节中心，边界落在相邻两核中点；若边界落在语音内部，
        再定位到两核之间语音频带（300–3500Hz）能量最低点。
        返回 (pos_end, pos_start, 音节核边界集合, 频带低谷边界集合)。
        """
        if n < 2:
            return None
        weights = [timing_weight(b.raw_text or unwrap_wrapped_lines(b.text)) for b in blocks]
        cum = [0.0]
        for w in weights:
            cum.append(cum[-1] + w)
        if cum[-1] <= 0.0:
            return None
        hop = max(1, int(acoustic.frame_ms))
        pause_starts = [p.start_ms - 20 for p in all_pauses]
        pause_ends = [p.end_ms + 20 for p in all_pauses]
        active = acoustic.active
        active_len = len(active)
        silero_ok = bool(acoustic.silero_prob and acoustic.silero_reliable())
        nuclei_times: list[int] = []
        for t in acoustic.nuclei_times_ms:
            if t < speech_start or t > speech_end:
                continue
            if pause_starts:
                idx = bisect.bisect_right(pause_starts, t) - 1
                if idx >= 0 and t <= pause_ends[idx]:
                    continue
            frame_idx = int(t) // hop
            if 0 <= frame_idx < active_len and not active[frame_idx]:
                continue
            nuclei_times.append(int(t))
        if len(nuclei_times) < 2:
            return None
        prefix = _speech_prefix(speech)
        speech_ends = [e for _s, e in speech]
        nucleus_voiced = [_voiced_before_fast(speech, prefix, speech_ends, t) for t in nuclei_times]
        anchors = [0] + sorted(k for k in matches if 1 <= k < n) + [n]
        valley_times = [t for t, _v in valleys]
        refined: set[int] = set()
        valley_boundaries: set[int] = set()
        for left, right in zip(anchors, anchors[1:]):
            if right - left <= 1:
                continue
            region_start = speech_start if left == 0 else (pos_start[left] if pos_start[left] is not None else speech_start)
            region_end = speech_end if right == n else (pos_end[right] if pos_end[right] is not None else speech_end)
            if region_end - region_start < 2:
                continue
            v_lo = _voiced_before_fast(speech, prefix, speech_ends, region_start)
            v_hi = _voiced_before_fast(speech, prefix, speech_ends, region_end)
            if v_hi - v_lo < 2.0:
                continue
            local = [
                (t, v) for t, v in zip(nuclei_times, nucleus_voiced)
                if region_start < t < region_end and v_lo - 1e-6 <= v <= v_hi + 1e-6
            ]
            k_count = len(local)
            span_w = cum[right] - cum[left]
            if span_w <= 0.0:
                continue
            # 检测到的音节核数量应与期望音节数大致相符，过多/过少说明不可靠
            if k_count < 2 or k_count < span_w * 0.4 or k_count > span_w * 2.5 + 4:
                continue
            local_times = [t for t, _v in local]
            local_voiced = [v for _t, v in local]
            prev_limit = region_start
            for k in range(left + 1, right):
                spoken = cum[k] - cum[left]
                # 音节核是音节中心：第 spoken 个音节后的边界应位于相邻两核中点，
                # 即音节核索引坐标 u = spoken * K / W - 0.5（K≈W 时即 k-0.5）。
                u = spoken * k_count / span_w - 0.5
                if u <= 0.0:
                    i0, frac = 0, 0.0
                elif u >= k_count - 1:
                    i0, frac = k_count - 2, 1.0
                else:
                    i0 = int(u)
                    frac = u - i0
                v = local_voiced[i0] + (local_voiced[i0 + 1] - local_voiced[i0]) * frac
                v = min(v_hi, max(v_lo, v))
                end_t, start_t = _time_bounds_at_voiced_offset(speech, v, prefix)
                snapped_band = False
                # 若边界落在语音内部，优先定位到相邻两音节核之间语音频带能量最低点
                if end_t == start_t and acoustic.band_db:
                    band_valley = acoustic.band_valley_between(local_times[i0], local_times[i0 + 1])
                    if band_valley is not None and abs(band_valley - end_t) <= 160:
                        end_t = start_t = band_valley
                        snapped_band = True
                # 回退：吸附到 ±90ms 内最近的能量低谷
                if not snapped_band and valley_times and end_t == start_t:
                    v_idx = bisect.bisect_left(valley_times, end_t)
                    best_t: int | None = None
                    best_dist = 90
                    for j in (v_idx - 1, v_idx):
                        if 0 <= j < len(valley_times):
                            dist = abs(valley_times[j] - end_t)
                            if dist <= best_dist:
                                best_dist = dist
                                best_t = valley_times[j]
                    if best_t is not None and prev_limit < best_t < region_end:
                        end_t = start_t = best_t
                low = prev_limit + 1
                high = region_end - (right - k)
                if high <= low:
                    continue
                end_t = min(high, max(low, int(end_t)))
                # 起音修正：下一条字幕的起点对齐到低谷之后的辅音/起音陡升（onset）处，
                # 而不是停留在间隙中点，消除“字幕比声音慢半拍”的观感。
                if start_t <= end_t and acoustic.onset:
                    start_t = self._onset_start_after(acoustic, end_t)
                start_t = min(high, max(end_t, int(start_t)))
                pos_end[k] = int(end_t)
                pos_start[k] = int(start_t)
                refined.add(k)
                if snapped_band:
                    valley_boundaries.add(k)
                prev_limit = int(start_t)
        if not refined:
            return None
        return pos_end, pos_start, refined, valley_boundaries

    @staticmethod
    def _onset_start_after(acoustic: AcousticFeatures, end_t: int) -> int:
        """在 [end_t, end_t+60] ms 内找最强谱通量峰作为起音点，找不到可靠起音则保持 end_t。"""
        onset = acoustic.onset
        hop = max(1, int(acoustic.frame_ms))
        i0 = max(0, int(end_t) // hop)
        i1 = min(len(onset) - 1, int(end_t + 60) // hop)
        if i1 <= i0:
            return int(end_t)
        best_i = i0
        best_v = float(onset[i0])
        min_v = best_v
        for i in range(i0 + 1, i1 + 1):
            v = float(onset[i])
            if v > best_v:
                best_v = v
                best_i = i
            if v < min_v:
                min_v = v
        if best_v < 0.15 or best_v < 2.5 * (min_v + 0.02):
            return int(end_t)
        t_onset = best_i * hop - hop // 2
        return max(int(end_t), t_onset)

    @staticmethod
    def _boundary_confidences(
        n: int,
        pos_end: Sequence[int | None],
        matches: dict[int, _AcousticPause],
        nuclei_boundaries: set[int],
        valleys: Sequence[tuple[int, float]],
        valley_boundaries: set[int] | None = None,
    ) -> list[float]:
        """按边界证据强度给每条字幕 0–1 置信度。"""
        valley_times = [t for t, _v in valleys]
        band_boundaries = valley_boundaries or set()
        boundary_conf = [0.9] * (n + 1)  # 0 与 n 为语音起止边缘
        for k in range(1, n):
            if k in matches:
                candidate = matches[k]
                quality = max(0.0, min(1.0, float(candidate.quality)))
                boundary_conf[k] = 0.85 + 0.15 * quality
            elif k in band_boundaries:
                boundary_conf[k] = 0.8
            elif k in nuclei_boundaries:
                boundary_conf[k] = 0.75
            else:
                end_t = pos_end[k]
                snapped = False
                if end_t is not None and valley_times:
                    idx = bisect.bisect_left(valley_times, end_t)
                    for j in (idx - 1, idx):
                        if 0 <= j < len(valley_times) and abs(valley_times[j] - end_t) <= 45:
                            snapped = True
                            break
                boundary_conf[k] = 0.55 if snapped else 0.35
        return [round((boundary_conf[i] + boundary_conf[i + 1]) / 2.0, 3) for i in range(n)]

    # ------------------------------------------------------------ 候选与打分
    def _acoustic_candidates(
        self,
        hard: Sequence[Pause],
        soft: Sequence[EnergyPause],
        speech: Sequence[tuple[int, int]],
        speech_start: int,
        speech_end: int,
    ) -> list[_AcousticPause]:
        soft = [g for g in soft if g.duration_ms >= self.min_soft_pause_ms]
        native = _media._native
        if native is not None and hasattr(native, "timeline_build_candidates"):
            raw = native.timeline_build_candidates(
                [(p.start_ms, p.end_ms) for p in hard],
                [(g.start_ms, g.end_ms, float(g.depth_db), int(g.duration_ms)) for g in soft],
                [(int(s), int(e)) for s, e in speech],
                int(speech_start), int(speech_end),
            )
            return [
                _AcousticPause(int(start), int(end), float(quality), int(duration), float(voiced))
                for start, end, quality, duration, voiced in raw
            ]
        cands: list[_AcousticPause] = []
        for p in hard:
            cands.append(_AcousticPause(p.start_ms, p.end_ms, 1.0, p.end_ms - p.start_ms))
        for gap in soft:
            s, e = gap.start_ms, gap.end_ms
            if any(not (e <= p.start_ms - 20 or s >= p.end_ms + 20) for p in hard):
                continue
            depth = gap.depth_db
            dur = gap.duration_ms
            quality = 0.10 + 0.75 * min(1.0, max(0.0, depth - 8.0) / 75.0) + 0.15 * min(1.0, dur / 240.0)
            cands.append(_AcousticPause(s, e, min(0.97, quality), dur))
        interior = [
            c for c in cands
            if c.start_ms > speech_start + 60 and c.end_ms < speech_end - 60
        ]
        interior.sort(key=lambda c: (c.start_ms, -c.quality))
        deduped: list[_AcousticPause] = []
        for c in interior:
            if deduped and c.start_ms < deduped[-1].end_ms:
                if c.quality > deduped[-1].quality:
                    deduped[-1] = c
            else:
                deduped.append(c)
        speech_prefix = _speech_prefix(speech)
        speech_ends = [e for _s, e in speech]
        return [
            _AcousticPause(
                c.start_ms, c.end_ms, c.quality, c.duration_ms,
                _voiced_before_fast(speech, speech_prefix, speech_ends, c.start_ms),
            )
            for c in deduped
        ]

    def _valley_candidates(
        self,
        energy: EnergyEnvelope | None,
        chunk_start_ms: int,
        chunk_end_ms: int,
        pauses: Sequence[_AcousticPause],
        speech: Sequence[tuple[int, int]],
    ) -> list[tuple[int, float]]:
        if energy is None or energy.frame_ms <= 0 or len(energy.db) < 5:
            return []
        try:
            valleys = energy_valleys(energy, chunk_start_ms, chunk_end_ms)
        except Exception:
            return []
        if not valleys:
            return []
        # 停顿按起点排序后用二分判断低谷是否贴近停顿；有声累计时长预计算后二分求
        # voiced_before，避免 O(低谷数 × 停顿数 / 语音段数) 的重复扫描。
        pause_windows = sorted((p.start_ms - 40, p.end_ms + 40) for p in pauses)
        pause_starts = [w[0] for w in pause_windows]
        pause_ends = [w[1] for w in pause_windows]
        speech_starts = [s for s, _e in speech]
        speech_ends = [e for _s, e in speech]
        speech_cum = [0.0]
        for s, e in speech:
            speech_cum.append(speech_cum[-1] + (e - s))
        speech_count = len(speech)
        pause_count = len(pause_windows)
        out: list[tuple[int, float]] = []
        for valley in valleys:
            t = valley.time_ms
            if not (chunk_start_ms < t < chunk_end_ms):
                continue
            if pause_count:
                p_idx = bisect.bisect_right(pause_starts, t) - 1
                if p_idx >= 0 and t <= pause_ends[p_idx]:
                    continue
            full = bisect.bisect_right(speech_ends, t)
            voiced = speech_cum[full]
            if full < speech_count and speech_starts[full] < t:
                voiced += t - speech_starts[full]
            out.append((t, voiced))
        return out

    def _reconstruct_boundaries(
        self,
        n: int,
        weights: Sequence[float],
        cum: Sequence[float],
        rate: float,
        total_voiced: float,
        speech_start: int,
        speech_end: int,
        chunk_start_ms: int,
        chunk_end_ms: int,
        speech: Sequence[tuple[int, int]],
        matches: dict[int, _AcousticPause],
        candidates: Sequence[_AcousticPause],
        valleys: Sequence[tuple[int, float]],
    ) -> tuple[list[int | None], list[int | None]] | None:
        native = _media._native
        if native is not None and hasattr(native, "timeline_reconstruct"):
            index_by_id = {id(c): i for i, c in enumerate(candidates)}
            matched_idx = [-1] * (n + 1)
            for k, c in matches.items():
                matched_idx[k] = index_by_id[id(c)]
            raw = native.timeline_reconstruct(
                [float(w) for w in weights], float(rate), float(total_voiced),
                int(speech_start), int(speech_end), int(chunk_start_ms), int(chunk_end_ms),
                [(int(s), int(e)) for s, e in speech],
                matched_idx,
                [
                    (int(c.start_ms), int(c.end_ms), float(c.quality), int(c.duration_ms), float(c.voiced_offset))
                    for c in candidates
                ],
                [int(t) for t, _v in valleys],
                [float(v) for _t, v in valleys],
            )
            if raw is None:
                return None
            return [int(x) for x in raw[0]], [int(x) for x in raw[1]]

        pos_end: list[int | None] = [None] * (n + 1)
        pos_start: list[int | None] = [None] * (n + 1)
        voiced_at: list[float | None] = [None] * (n + 1)
        pos_end[0] = pos_start[0] = speech_start
        voiced_at[0] = 0.0
        pos_end[n] = pos_start[n] = speech_end
        voiced_at[n] = total_voiced
        for k, c in matches.items():
            pos_end[k], pos_start[k] = c.start_ms, c.end_ms
            voiced_at[k] = c.voiced_offset
        used_valleys: set[int] = set()
        keys = sorted(set([0, n] + list(matches.keys())))
        speech_prefix = _speech_prefix(speech)
        for left, right in zip(keys, keys[1:]):
            if right - left <= 1:
                continue
            v0, v1 = float(voiced_at[left] or 0.0), float(voiced_at[right] or 0.0)
            w0, w1 = cum[left], cum[right]
            if w1 <= w0:
                continue
            next_anchor_time = pos_end[right] if pos_end[right] is not None else speech_end
            for k in range(left + 1, right):
                fraction = (cum[k] - w0) / (w1 - w0)
                v = min(total_voiced, max(0.0, v0 + (v1 - v0) * fraction))
                end_t, start_t = _time_bounds_at_voiced_offset(speech, v, speech_prefix)
                if valleys and end_t == start_t:
                    snapped = self._snap_to_valley(
                        valleys, used_valleys, end_t, k, weights, rate,
                        previous=(pos_start[k - 1] if pos_start[k - 1] is not None else speech_start),
                        next_limit=min(next_anchor_time, speech_end),
                    )
                    if snapped is not None:
                        idx, (valley_t, valley_v) = snapped
                        used_valleys.add(idx)
                        end_t = start_t = valley_t
                        v = valley_v
                if end_t <= chunk_start_ms - 1 or end_t > chunk_end_ms or start_t < chunk_start_ms or start_t > chunk_end_ms:
                    return None
                pos_end[k], pos_start[k] = end_t, start_t
                voiced_at[k] = v
        return pos_end, pos_start

    def _snap_to_valley(
        self,
        valleys: Sequence[tuple[int, float]],
        used: set[int],
        expected_t: int,
        boundary_index: int,
        weights: Sequence[float],
        rate: float,
        *,
        previous: int,
        next_limit: int,
    ) -> tuple[int, tuple[int, float]] | None:
        expected_block_ms = max(1.0, rate * float(weights[boundary_index - 1]))
        tolerance = min(320.0, max(120.0, expected_block_ms * 0.25))
        best_idx: int | None = None
        best_dist = tolerance + 1e-6
        low = previous + 20
        high = min(next_limit, expected_t + int(tolerance)) - 20
        # 谷值按时间升序时只扫描 (low, high) 窗口；否则退回全量扫描。
        start_idx = 0
        end_idx = len(valleys)
        if end_idx > 1 and all(valleys[i][0] <= valleys[i + 1][0] for i in range(end_idx - 1)):
            times = [v[0] for v in valleys]
            start_idx = bisect.bisect_right(times, low)
            end_idx = bisect.bisect_left(times, high)
        for idx in range(start_idx, end_idx):
            t, _voiced = valleys[idx]
            if idx in used or t <= low or t >= high:
                continue
            dist = abs(t - expected_t)
            if dist < best_dist:
                best_dist = dist
                best_idx = idx
        if best_idx is None:
            return None
        return best_idx, valleys[best_idx]

    def _match_pauses(
        self,
        n: int,
        cum: Sequence[float],
        rate: float,
        strengths: Sequence[int],
        candidates: Sequence[_AcousticPause],
        pause_priors: Sequence[float] | None = None,
    ) -> dict[int, _AcousticPause]:
        """动态规划：同时决定各字幕边界是否吸附到候选停顿。

        dp[k][j] 表示前 k 条字幕之后的边界吸附到候选 j 的最小代价，
        代价 = 各段语速偏离整体语速的惩罚 - 标点与停顿匹配的收益（含期望停顿长度先验）。
        """
        if n < 2 or not candidates:
            return {}
        priors_list = [float(v) for v in pause_priors] if pause_priors else []
        native = _media._native
        if native is not None and hasattr(native, "timeline_match_pauses"):
            raw = native.timeline_match_pauses(
                [float(c) for c in cum],
                [int(s) for s in strengths],
                [
                    (int(c.start_ms), int(c.end_ms), float(c.quality), int(c.duration_ms), float(c.voiced_offset))
                    for c in candidates
                ],
                float(rate), float(self._rate_sigma), float(self._rate_cost_cap), float(self._min_block_ms),
                priors_list,
            )
            return {
                int(k): candidates[int(j)]
                for k, j in enumerate(raw)
                if 1 <= k < n and 0 <= j < len(candidates)
            }
        m = len(candidates)
        total_w = float(cum[n])
        total_voiced = rate * total_w
        sigma2_unit = (self._rate_sigma * rate) ** 2
        cap = float(self._rate_cost_cap)
        min_block = float(self._min_block_ms)
        inf = float("inf")
        voiced = [float(c.voiced_offset) for c in candidates]
        cum_list = [float(c) for c in cum]
        # 残差化 DP 与 C++ 原生实现保持完全相同的浮点运算顺序：
        # resid[k][j] = v_j - rate * cum[k]，段偏差只需一次减法。
        resid = [[v - rate * w for v in voiced] for w in cum_list[: n + 1]]
        if n * m >= 2048:
            fast = self._match_pauses_numpy(
                n, cum_list, resid, voiced, total_w, total_voiced, rate, strengths, candidates,
                sigma2_unit, cap, min_block, priors_list,
            )
            if fast is not None:
                return fast

        rewards = [
            [
                self._pause_reward(
                    strengths[k - 1], c,
                    priors_list[k - 1] if k - 1 < len(priors_list) else 0.0,
                )
                for c in candidates
            ]
            for k in range(1, n)
        ]
        dp = [[inf] * m for _ in range(n)]
        prev: list[list[tuple | None]] = [[None] * m for _ in range(n)]
        for k in range(1, n):
            w_k = cum_list[k]
            res_k = resid[k]
            k_min = k * min_block
            start_inv2s = 1.0 / (2.0 * sigma2_unit * max(0.5, w_k))
            pre = [inf] * m
            bk = [-1] * m
            bj = [-1] * m
            for j in range(m):
                if voiced[j] >= k_min:
                    dev = res_k[j]
                    seg = dev * dev * start_inv2s
                    pre[j] = cap if seg > cap else seg
                    bk[j] = -2
            for k0 in range(1, k):
                dw = w_k - cum_list[k0]
                if dw <= 0:
                    continue
                inv2s = 1.0 / (2.0 * sigma2_unit * max(0.5, dw))
                min_dv = (k - k0) * min_block
                row = dp[k0]
                res_k0 = resid[k0]
                j0_max = -1
                for j in range(m):
                    vj = voiced[j]
                    while j0_max + 1 < j and vj - voiced[j0_max + 1] >= min_dv:
                        j0_max += 1
                    if j0_max < 0:
                        continue
                    rk = res_k[j]
                    best = pre[j]
                    best_k0 = bk[j]
                    best_j0 = bj[j]
                    for j0 in range(j0_max + 1):
                        base = row[j0]
                        if base == inf:
                            continue
                        dev = rk - res_k0[j0]
                        seg = dev * dev * inv2s
                        if seg > cap:
                            seg = cap
                        cost = base + seg
                        if cost < best:
                            best = cost
                            best_k0 = k0
                            best_j0 = j0
                    pre[j] = best
                    bk[j] = best_k0
                    bj[j] = best_j0
            dp_row = dp[k]
            prev_row = prev[k]
            rew_row = rewards[k - 1]
            for j in range(m):
                value = pre[j]
                dp_row[j] = inf if value == inf else value - rew_row[j]
                if bk[j] == -2:
                    prev_row[j] = ("start", -1)
                elif bk[j] >= 0:
                    prev_row[j] = (bk[j], bj[j])

        best_total = inf
        best_end: tuple | None = None
        if total_voiced >= n * min_block:
            dev = total_voiced - rate * total_w
            seg = dev * dev / (2.0 * sigma2_unit * max(0.5, total_w))
            best_total = cap if seg > cap else seg
            best_end = ("start", -1)
        total_res = total_voiced - rate * total_w
        for k0 in range(1, n):
            dw = total_w - cum_list[k0]
            if dw <= 0:
                continue
            inv2s = 1.0 / (2.0 * sigma2_unit * max(0.5, dw))
            min_dv = (n - k0) * min_block
            row = dp[k0]
            res_k0 = resid[k0]
            for j0 in range(m):
                base = row[j0]
                if base == inf:
                    continue
                dv = total_voiced - voiced[j0]
                if dv < min_dv:
                    continue
                dev = total_res - res_k0[j0]
                seg = dev * dev * inv2s
                if seg > cap:
                    seg = cap
                cost = base + seg
                if cost < best_total:
                    best_total, best_end = cost, (k0, j0)
        matches: dict[int, _AcousticPause] = {}
        if best_end is None:
            return matches
        cursor = best_end
        while cursor is not None and cursor != ("start", -1):
            k0, j0 = cursor
            matches[int(k0)] = candidates[int(j0)]
            cursor = prev[int(k0)][int(j0)]
        return matches

    @staticmethod
    def _prior_penalty(prior_ms: float, duration_ms: int) -> float:
        """期望停顿长度偏离惩罚：无先验（0）时为 0，偏离越大惩罚越接近 2.5。"""
        if prior_ms <= 0.0:
            return 0.0
        scale = max(80.0, 0.45 * prior_ms)
        diff = (float(duration_ms) - prior_ms) / scale
        d2 = diff * diff
        return 2.5 * d2 / (1.0 + d2)

    @classmethod
    def _pause_reward(cls, strength: int, c: _AcousticPause, prior_ms: float = 0.0) -> float:
        duration_bonus = min(1.0, c.duration_ms / 300.0)
        if strength == 2:
            base = 10.0 * c.quality + 1.2 * duration_bonus
        elif strength == 1:
            base = 4.2 * c.quality + 0.4 * duration_bonus
        else:
            base = 0.9 * c.quality
        return base - cls._prior_penalty(prior_ms, c.duration_ms)

    def _match_pauses_numpy(
        self,
        n: int,
        cum_list: list[float],
        resid: list[list[float]],
        voiced: list[float],
        total_w: float,
        total_voiced: float,
        rate: float,
        strengths: Sequence[int],
        candidates: Sequence[_AcousticPause],
        sigma2_unit: float,
        cap: float,
        min_block: float,
        pause_priors: Sequence[float] = (),
    ) -> dict[int, _AcousticPause] | None:
        """numpy 向量化回退：与纯 Python / C++ 相同的运算顺序，适合无原生扩展的大输入。"""
        try:
            import numpy as np
        except Exception:
            return None
        m = len(candidates)
        voiced_arr = np.asarray(voiced, dtype=np.float64)
        resid_arr = np.asarray(resid, dtype=np.float64)
        idx = np.arange(m)
        inf = float("inf")
        dp = np.full((n, m), inf, dtype=np.float64)
        prev_k = np.full((n, m), -1, dtype=np.int32)
        prev_j = np.full((n, m), -1, dtype=np.int32)
        # 每个 k 的标点强度对应一组候选奖励
        strength_arr = np.asarray(strengths, dtype=np.int32)
        quality = np.asarray([c.quality for c in candidates], dtype=np.float64)
        duration_bonus = np.minimum(1.0, np.asarray([c.duration_ms for c in candidates], dtype=np.float64) / 300.0)
        reward_2 = 10.0 * quality + 1.2 * duration_bonus
        reward_1 = 4.2 * quality + 0.4 * duration_bonus
        reward_0 = 0.9 * quality
        dur_arr = np.asarray([c.duration_ms for c in candidates], dtype=np.float64)
        rewards = np.empty((n, m), dtype=np.float64)
        for k in range(1, n):
            s = int(strength_arr[k - 1])
            base = reward_2 if s == 2 else (reward_1 if s == 1 else reward_0)
            prior = float(pause_priors[k - 1]) if k - 1 < len(pause_priors) else 0.0
            if prior > 0.0:
                scale = max(80.0, 0.45 * prior)
                diff = (dur_arr - prior) / scale
                d2 = diff * diff
                base = base - (2.5 * d2 / (1.0 + d2))
            rewards[k] = base
        for k in range(1, n):
            w_k = cum_list[k]
            res_k = resid_arr[k]
            k_min = k * min_block
            start_inv2s = 1.0 / (2.0 * sigma2_unit * max(0.5, w_k))
            dev = res_k
            seg = dev * dev * start_inv2s
            seg = np.minimum(seg, cap)
            start_ok = voiced_arr >= k_min
            best = np.where(start_ok, seg, inf)
            bk = np.where(start_ok, -2, -1).astype(np.int32)
            bj = np.full(m, -1, dtype=np.int32)
            for k0 in range(1, k):
                dw = w_k - cum_list[k0]
                if dw <= 0:
                    continue
                inv2s = 1.0 / (2.0 * sigma2_unit * max(0.5, dw))
                min_dv = (k - k0) * min_block
                row = dp[k0]
                finite_row = row < inf
                if not finite_row.any():
                    continue
                dev = res_k[:, None] - resid_arr[k0][None, :]
                seg = dev * dev * inv2s
                seg = np.minimum(seg, cap)
                cost = row[None, :] + seg
                valid = (idx[None, :] < idx[:, None]) & ((voiced_arr[:, None] - voiced_arr[None, :]) >= min_dv) & finite_row[None, :]
                cost = np.where(valid, cost, inf)
                cand_idx = np.argmin(cost, axis=1)
                cand_min = cost[idx, cand_idx]
                better = cand_min < best
                best = np.where(better, cand_min, best)
                bk = np.where(better, k0, bk).astype(np.int32)
                bj = np.where(better, cand_idx, bj).astype(np.int32)
            dp[k] = np.where(best == inf, inf, best - rewards[k])
            prev_k[k] = bk
            prev_j[k] = bj

        best_total = inf
        best_end: tuple | None = None
        if total_voiced >= n * min_block:
            dev = total_voiced - rate * total_w
            seg = dev * dev / (2.0 * sigma2_unit * max(0.5, total_w))
            best_total = cap if seg > cap else seg
            best_end = ("start", -1)
        total_res = total_voiced - rate * total_w
        for k0 in range(1, n):
            dw = total_w - cum_list[k0]
            if dw <= 0:
                continue
            inv2s = 1.0 / (2.0 * sigma2_unit * max(0.5, dw))
            min_dv = (n - k0) * min_block
            row = dp[k0]
            res_k0 = resid_arr[k0]
            for j0 in range(m):
                base = float(row[j0])
                if base == inf:
                    continue
                dv = total_voiced - voiced[j0]
                if dv < min_dv:
                    continue
                dev = total_res - float(res_k0[j0])
                seg = dev * dev * inv2s
                if seg > cap:
                    seg = cap
                cost = base + seg
                if cost < best_total:
                    best_total, best_end = cost, (k0, j0)
        matches: dict[int, _AcousticPause] = {}
        if best_end is None:
            return matches
        cursor = best_end
        while cursor is not None and cursor != ("start", -1):
            k0, j0 = cursor
            matches[int(k0)] = candidates[int(j0)]
            pk = int(prev_k[int(k0)][int(j0)])
            pj = int(prev_j[int(k0)][int(j0)])
            if pk == -2:
                cursor = ("start", -1)
            elif pk >= 0:
                cursor = (pk, pj)
            else:
                cursor = None
        return matches


_ALIGNERS: dict[str, type[TimelineAligner]] = {
    WeightedAligner.name: WeightedAligner,
    SilenceAwareAligner.name: SilenceAwareAligner,
}


def get_aligner(name: str) -> TimelineAligner:
    try:
        return _ALIGNERS[name]()
    except KeyError:
        raise TimelineError(f"未知的时间轴策略：{name}") from None


def _readable_char_count(text: str) -> int:
    """估算阅读字符数：去空白字符；连续英文单词按字母数折半近似，避免英文 CPS 虚高。"""
    s = "".join(ch for ch in str(text or "") if not ch.isspace())
    return len(s)


def polish_cues(
    cues: Sequence[Cue],
    *,
    duration_ms: int | None = None,
    min_gap_ms: int = 20,
    min_duration_ms: int = 300,
    max_cps: float = 22.0,
) -> list[Cue]:
    """字幕阅读节奏后处理：跨分片全局生效，保证顺序、不重叠、不越界。

    - 相邻字幕尽量保留 ``min_gap_ms`` 间隔（不挤占语义内容的前提下消除播放器闪烁）；
    - 尽量满足 ``min_duration_ms`` 与 ``max_cps`` 阅读速度对应的最低停留时间，
      优先利用前后静音留白扩展，绝不覆盖相邻字幕；
    - 当片尾总长受限时自动压缩，始终满足 ``0 <= start_ms < end_ms <= duration_ms``。
    """
    if not cues:
        return []
    items = sorted(
        ((max(0, int(c.start_ms)), max(0, int(c.end_ms)), c.text) for c in cues),
        key=lambda t: t[0],
    )
    starts = [s for s, _e, _t in items]
    ends = [max(s + 1, e) for s, e, _t in items]
    texts = [t for _s, _e, t in items]
    n = len(starts)
    limit = int(duration_ms) if duration_ms is not None and duration_ms > 0 else None

    def nonoverlap() -> None:
        cursor = 0
        for i in range(n):
            if starts[i] < cursor:
                starts[i] = cursor
            if ends[i] < starts[i] + 1:
                ends[i] = starts[i] + 1
            cursor = ends[i]

    nonoverlap()

    # 1. 最小间隔：优先向本条内部右挪 start，其次向上一条件内部左挪 end。
    for i in range(1, n):
        gap = starts[i] - ends[i - 1]
        if gap < min_gap_ms:
            deficit = min_gap_ms - gap
            move_s = min(deficit, max(0, (ends[i] - 1) - starts[i]))
            starts[i] += move_s
            deficit -= move_s
            if deficit > 0:
                floor_e = starts[i - 1] + 1
                move_e = min(deficit, max(0, ends[i - 1] - floor_e))
                ends[i - 1] -= move_e
    nonoverlap()

    # 2. 最短停留与阅读速度：向前后留白生长，两轮以处理链式竞争。
    needed: list[int] = []
    for t in texts:
        chars = max(1, _readable_char_count(t))
        cps_ms = int(chars * 1000.0 / max_cps) if max_cps > 0 else 0
        needed.append(max(int(min_duration_ms), cps_ms))

    for _ in range(2):
        for i in range(n):
            need = needed[i] - (ends[i] - starts[i])
            if need <= 0:
                continue
            if i + 1 < n:
                right_bound = max(ends[i], starts[i + 1] - min_gap_ms)
            else:
                right_bound = (limit if limit is not None else ends[i] + need)
            grow_r = min(need, max(0, right_bound - ends[i]))
            ends[i] += grow_r
            need -= grow_r
            if need > 0:
                left_bound = (ends[i - 1] + min_gap_ms) if i > 0 else 0
                if limit is not None:
                    left_bound = min(left_bound, starts[i])
                move_l = min(need, max(0, starts[i] - left_bound))
                starts[i] -= move_l
                need -= move_l
            # 仍不足时允许把 min_gap 收窄到 0，但绝不与相邻字幕重叠。
            if need > 0:
                hard_right = (starts[i + 1] if i + 1 < n else (limit if limit is not None else ends[i] + need))
                grow_r2 = min(need, max(0, hard_right - ends[i]))
                ends[i] += grow_r2
                need -= grow_r2
            if need > 0:
                hard_left = ends[i - 1] if i > 0 else 0
                move_l2 = min(need, max(0, starts[i] - hard_left))
                starts[i] -= move_l2
        nonoverlap()

    # 3. 时长上限约束：超出时按比例压缩并保证单调不重叠。
    if limit is not None and ends[-1] > limit:
        scale = float(limit) / float(max(1, ends[-1]))
        for i in range(n):
            starts[i] = int(round(starts[i] * scale))
            ends[i] = int(round(ends[i] * scale))
        cursor = 0
        for i in range(n):
            s = max(cursor, min(starts[i], max(cursor, limit - 1)))
            e = max(s + 1, min(ends[i], limit))
            starts[i] = s
            ends[i] = e
            cursor = e
        # 若片长极短导致压不下，退化为在片内均匀切分（保证 start < end 且不重叠）。
        if ends[-1] > limit:
            slot = limit // n
            if slot >= 1:
                for i in range(n):
                    starts[i] = i * slot
                    ends[i] = (i + 1) * slot if i < n - 1 else limit

    return [Cue(int(starts[i]), int(ends[i]), texts[i]) for i in range(n)]
