"""把识别文本与片段的时间信息变成字幕时间轴。

时间轴是近似：DeepSeek ASR 只返回整片文本，没有词级时间戳。
两个可替换策略：
  - weighted：仅按口播权重分配整片时间（基线 / 兜底）
  - silence_aware：利用片内停顿、能量低谷与语速一致性全局分配时间，
    修剪头尾静音、在停顿处留白，并优先把句末标点对应的边界吸附到音频停顿
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Iterable, Sequence

from . import media as _media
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


def _time_bounds_at_voiced_offset(
    speech: Sequence[tuple[int, int]], offset_ms: float
) -> tuple[int, int]:
    """把有声时间轴偏移映射回真实时间。

    返回 (前一条字幕的结束时间, 后一条字幕的开始时间)：
    位于语音内部时两者相同；恰好落在停顿边界时返回停顿的起止，自然留白。
    """
    total = float(sum(e - s for s, e in speech))
    if offset_ms <= 1e-6:
        t = speech[0][0]
        return t, t
    if offset_ms >= total - 1e-6:
        t = speech[-1][1]
        return t, t
    cum = 0.0
    for i, (s, e) in enumerate(speech):
        length = float(e - s)
        if offset_ms < cum + length - 1e-6:
            t = int(round(s + (offset_ms - cum)))
            return t, t
        if abs(offset_ms - (cum + length)) <= 1e-6:
            if i + 1 < len(speech):
                return int(e), int(speech[i + 1][0])
            return int(e), int(e)
        cum += length
    t = int(speech[-1][1])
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
    version = 2
    min_voiced_ratio = 0.12
    max_fragment_factor = 4
    min_fragment_limit = 8
    split_long_pause_ms = 300
    max_refinement_passes = 6

    _rate_sigma = 0.60
    _rate_cost_cap = 12.0
    _min_block_ms = 20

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
    ) -> list[Cue]:
        """文本合并成一条后若横跨明显停顿，就按标点拆细后重新对齐。"""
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

        n = len(blocks)
        hard = _clip_pauses(pauses_list, chunk_start_ms, chunk_end_ms)
        hard_speech = _speech_intervals(chunk_start_ms, chunk_end_ms, hard)
        if len(hard_speech) > max(self.min_fragment_limit, self.max_fragment_factor * n):
            return fallback()

        # 能量包络补充 FFmpeg 可能漏掉的短停顿，并参与头尾静音修剪。
        soft: list[EnergyPause] = list(energy_pauses(energy, chunk_start_ms, chunk_end_ms)) if energy is not None else []
        soft_pauses = [Pause(gap.start_ms, gap.end_ms) for gap in soft]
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

        candidates = self._acoustic_candidates(hard, soft, speech, speech_start, speech_end)
        matches = self._match_pauses(n, cum, rate, strengths, candidates)

        # 重建每条边界；未匹配的边界先插值，再吸附能量低谷。
        valleys = self._valley_candidates(energy, chunk_start_ms, chunk_end_ms, candidates, speech)
        reconstructed = self._reconstruct_boundaries(
            n, weights, cum, rate, total_voiced, speech_start, speech_end,
            chunk_start_ms, chunk_end_ms, speech, matches, candidates, valleys,
        )
        if reconstructed is None:
            return fallback()
        pos_end, pos_start = reconstructed

        cues: list[Cue] = []
        for i in range(n):
            start = pos_start[i] if i > 0 else speech_start
            end = pos_end[i + 1] if i + 1 < n else speech_end
            if start is None or end is None or end <= start or start < chunk_start_ms or end > chunk_end_ms:
                return fallback()
            if cues and start < cues[-1].end_ms:
                return fallback()
            cues.append(Cue(int(start), int(end), blocks[i].text))
        return cues

    # ------------------------------------------------------------ 候选与打分
    def _acoustic_candidates(
        self,
        hard: Sequence[Pause],
        soft: Sequence[EnergyPause],
        speech: Sequence[tuple[int, int]],
        speech_start: int,
        speech_end: int,
    ) -> list[_AcousticPause]:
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
        return [
            _AcousticPause(c.start_ms, c.end_ms, c.quality, c.duration_ms, _voiced_before(speech, c.start_ms))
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
        out: list[tuple[int, float]] = []
        for valley in valleys:
            t = valley.time_ms
            if chunk_start_ms < t < chunk_end_ms:
                if any(p.start_ms - 40 <= t <= p.end_ms + 40 for p in pauses):
                    continue
                out.append((t, _voiced_before(speech, t)))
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
                end_t, start_t = _time_bounds_at_voiced_offset(speech, v)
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
        for idx, (t, _voiced) in enumerate(valleys):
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
    ) -> dict[int, _AcousticPause]:
        """动态规划：同时决定各字幕边界是否吸附到候选停顿。

        dp[k][j] 表示前 k 条字幕之后的边界吸附到候选 j 的最小代价，
        代价 = 各段语速偏离整体语速的惩罚 - 标点与停顿匹配的收益。
        """
        if n < 2 or not candidates:
            return {}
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
            )
            return {
                int(k): candidates[int(j)]
                for k, j in enumerate(raw)
                if 1 <= k < n and 0 <= j < len(candidates)
            }
        m = len(candidates)
        total_w = cum[n]
        total_voiced = rate * total_w
        sigma2_unit = (self._rate_sigma * rate) ** 2

        def segment_cost(dv: float, dw: float) -> float:
            expected = rate * dw
            deviation = dv - expected
            sigma2 = sigma2_unit * max(0.5, dw)
            return min(deviation * deviation / (2.0 * sigma2), self._rate_cost_cap)

        def reward(k: int, c: _AcousticPause) -> float:
            s = strengths[k - 1]
            duration_bonus = min(1.0, c.duration_ms / 300.0)
            if s == 2:
                return 10.0 * c.quality + 1.2 * duration_bonus
            if s == 1:
                return 4.2 * c.quality + 0.4 * duration_bonus
            return 0.9 * c.quality

        inf = float("inf")
        dp = [[inf] * m for _ in range(n)]
        prev: list[list[tuple | None]] = [[None] * m for _ in range(n)]
        min_block_ms = float(self._min_block_ms)
        for k in range(1, n):
            w_k = cum[k]
            for j in range(m):
                c = candidates[j]
                v_j = c.voiced_offset
                best = inf
                back: tuple | None = None
                if v_j >= k * min_block_ms:
                    cost = segment_cost(v_j, w_k) - reward(k, c)
                    if cost < best:
                        best, back = cost, ("start", -1)
                for k0 in range(1, k):
                    dw = w_k - cum[k0]
                    if dw <= 0:
                        continue
                    min_dv = (k - k0) * min_block_ms
                    row = dp[k0]
                    for j0 in range(j):
                        base = row[j0]
                        if base == inf:
                            continue
                        dv = v_j - candidates[j0].voiced_offset
                        if dv < min_dv:
                            continue
                        cost = base + segment_cost(dv, dw) - reward(k, c)
                        if cost < best:
                            best, back = cost, (k0, j0)
                dp[k][j] = best
                prev[k][j] = back

        best_total = inf
        best_end: tuple | None = None
        if total_voiced >= n * min_block_ms:
            best_total = segment_cost(total_voiced, total_w)
            best_end = ("start", -1)
        for k0 in range(1, n):
            dw = total_w - cum[k0]
            if dw <= 0:
                continue
            min_dv = (n - k0) * min_block_ms
            for j0 in range(m):
                base = dp[k0][j0]
                if base == inf:
                    continue
                dv = total_voiced - candidates[j0].voiced_offset
                if dv < min_dv:
                    continue
                cost = base + segment_cost(dv, dw)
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


_ALIGNERS: dict[str, type[TimelineAligner]] = {
    WeightedAligner.name: WeightedAligner,
    SilenceAwareAligner.name: SilenceAwareAligner,
}


def get_aligner(name: str) -> TimelineAligner:
    try:
        return _ALIGNERS[name]()
    except KeyError:
        raise TimelineError(f"未知的时间轴策略：{name}") from None
