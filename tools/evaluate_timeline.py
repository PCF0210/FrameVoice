#!/usr/bin/env python3
"""时间轴对照评测（方案 5.4.4）。

用法：
    python tools/evaluate_timeline.py --pred out.srt --ref reference.json \
        --scenario normal --md-out docs/时间轴评测-normal.md

匹配规则（v1，先冻结）：
  * 文本只做 NFKC、小写、去非字母数字字符；
  * 参考句 ↔ 预测字幕条按原顺序做单调匹配，用字符 LCS 相似度；
  * 一句拆多条：把连续预测条合并成一个时间跨度再比；
  * 一条含多句：按规范化字符数拆分该条时间再逐句比；
  * 漏句、多出的字幕条、文字错误分别统计；时间误差只统计匹配上的句子；
  * 起点、终点分别统计有符号均值、MAE、中位数绝对误差、P90、最大值。

这不是语音识别引擎；它只按参考文字与时间评估给定的 SRT 预测。
"""

from __future__ import annotations

import argparse
import json
import math
import re
import sys
import unicodedata
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Iterable, Sequence

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

MATCH_RULE_VERSION = "timeline-match-v1"


class EvaluationError(Exception):
    pass


@dataclass(frozen=True)
class ReferenceSentence:
    text: str
    start_ms: int
    end_ms: int


@dataclass(frozen=True)
class Cue:
    start_ms: int
    end_ms: int
    text: str


@dataclass(frozen=True)
class Reference:
    scenario: str
    sentences: tuple[ReferenceSentence, ...]
    pauses_ms: tuple[tuple[int, int], ...] = ()
    kind: str = "unspecified"  # human | synthetic | unspecified
    source: str = ""
    annotator: str = ""
    spoken_text: str = ""


@dataclass
class MatchRecord:
    ref_index: int
    ref_text: str
    pred_indices: tuple[int, ...]
    pred_text: str
    predicted_start_ms: int
    predicted_end_ms: int
    ref_start_ms: int
    ref_end_ms: int
    similarity: float
    kind: str  # 1:1 | split | merged
    start_err_ms: int = 0
    end_err_ms: int = 0

    @property
    def start_abs_ms(self) -> int:
        return abs(self.start_err_ms)

    @property
    def end_abs_ms(self) -> int:
        return abs(self.end_err_ms)

    @property
    def max_abs_ms(self) -> int:
        return max(self.start_abs_ms, self.end_abs_ms)


def normalize_chars(text: str) -> str:
    """NFKC + 小写，仅保留 Unicode 字母 / 数字（去掉空白、标点、符号）。"""
    s = unicodedata.normalize("NFKC", text).lower()
    return "".join(ch for ch in s if ch.isalnum())


_LCS_CACHE: dict[tuple[str, str], int] = {}


def lcs_length(a: str, b: str) -> int:
    """位并行 LCS 长度（Hyyrö 算法；纯整数运算）。"""
    if not a or not b:
        return 0
    if len(a) < len(b):
        a, b = b, a
    key = (a, b)
    cached = _LCS_CACHE.get(key)
    if cached is not None:
        return cached
    masks: dict[str, int] = {}
    for i, ch in enumerate(a):
        masks[ch] = masks.get(ch, 0) | (1 << i)
    row = 0
    for ch in b:
        x = row | masks.get(ch, 0)
        row = x & ~(x - ((row << 1) | 1))
    result = row.bit_count()
    _LCS_CACHE[key] = result
    return result


def similarity(a: str, b: str) -> tuple[float, int]:
    if not a and not b:
        return 1.0, 0
    if not a or not b:
        return 0.0, 0
    lcs = lcs_length(a, b)
    return 2.0 * lcs / (len(a) + len(b)), lcs


_SRT_TIME_RE = re.compile(
    r"^\s*(\d+):(\d{2}):(\d{2})[,.](\d{1,3})\s*-->\s*(\d+):(\d{2}):(\d{2})[,.](\d{1,3})"
)


def _srt_ms(h: str, m: str, s: str, ms: str) -> int:
    return ((int(h) * 60 + int(m)) * 60 + int(s)) * 1000 + int(ms.ljust(3, "0")[:3])


def parse_srt(text: str) -> list[Cue]:
    s = text.replace("\ufeff", "").replace("\r\n", "\n").replace("\r", "\n").strip()
    if not s:
        return []
    cues: list[Cue] = []
    for block in re.split(r"\n\s*\n", s):
        lines = [line for line in block.split("\n")]
        while lines and not lines[0].strip():
            lines.pop(0)
        if not lines:
            continue
        if lines[0].strip().isdigit():
            lines = lines[1:]
        if not lines:
            continue
        m = _SRT_TIME_RE.match(lines[0].replace("\u200b", ""))
        if not m:
            raise EvaluationError(f"无法解析 SRT 时间行：{lines[0][:100]!r}")
        start_ms = _srt_ms(*m.groups()[:4])
        end_ms = _srt_ms(*m.groups()[4:])
        cue_text = "\n".join(lines[1:]).strip()
        if end_ms <= start_ms:
            raise EvaluationError("SRT 中有非正时长的字幕")
        cues.append(Cue(start_ms, end_ms, cue_text))
    return cues


def load_reference(path: str | Path) -> Reference:
    p = Path(path)
    try:
        data = json.loads(p.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise EvaluationError(f"无法读取参考 JSON：{exc}") from exc
    if not isinstance(data, dict):
        raise EvaluationError("参考文件顶层必须是 JSON 对象")
    raw_sentences = data.get("sentences")
    if not isinstance(raw_sentences, list) or not raw_sentences:
        raise EvaluationError("参考文件缺少非空的 sentences 列表")
    sentences: list[ReferenceSentence] = []
    for i, item in enumerate(raw_sentences):
        if not isinstance(item, dict):
            raise EvaluationError(f"第 {i + 1} 句不是对象")
        try:
            text = str(item["text"])
            start = int(item["start_ms"])
            end = int(item["end_ms"])
        except (KeyError, TypeError, ValueError) as exc:
            raise EvaluationError(f"第 {i + 1} 句缺少 text / start_ms / end_ms") from exc
        if not normalize_chars(text):
            raise EvaluationError(f"第 {i + 1} 句规范化后为空")
        if start < 0 or end <= start:
            raise EvaluationError(f"第 {i + 1} 句起止时间不合法")
        sentences.append(ReferenceSentence(text, start, end))
    pauses: list[tuple[int, int]] = []
    for item in data.get("pauses_ms", []) or []:
        try:
            a, b = int(item[0]), int(item[1])
        except (TypeError, ValueError, IndexError) as exc:
            raise EvaluationError("pauses_ms 必须是 [start_ms, end_ms] 数组") from exc
        if b > a >= 0:
            pauses.append((a, b))
    kind = str(data.get("kind") or "unspecified").lower()
    scenario = str(data.get("scenario") or "").strip() or "unspecified"
    return Reference(
        scenario=scenario, sentences=tuple(sentences), pauses_ms=tuple(pauses), kind=kind,
        source=str(data.get("source") or ""), annotator=str(data.get("annotator") or ""),
        spoken_text=str(data.get("spoken_text") or ""),
    )


def _p90(values: Sequence[int]) -> float:
    if not values:
        return 0.0
    ordered = sorted(values)
    idx = max(0, min(len(ordered) - 1, math.ceil(0.9 * len(ordered)) - 1))
    return float(ordered[idx])


def _summary(signed_errors: Sequence[int]) -> dict[str, float]:
    if not signed_errors:
        return {"signed_mean_ms": 0.0, "mae_ms": 0.0, "median_abs_ms": 0.0, "p90_abs_ms": 0.0, "max_abs_ms": 0.0}
    abs_vals = sorted(abs(x) for x in signed_errors)
    mid = len(abs_vals) // 2
    median = float(abs_vals[mid]) if len(abs_vals) % 2 else (abs_vals[mid - 1] + abs_vals[mid]) / 2.0
    return {
        "signed_mean_ms": sum(signed_errors) / len(signed_errors),
        "mae_ms": sum(abs_vals) / len(abs_vals),
        "median_abs_ms": median,
        "p90_abs_ms": _p90(abs_vals),
        "max_abs_ms": float(max(abs_vals)),
    }


@dataclass
class AlignmentResult:
    matches: list[MatchRecord]
    missing_ref_indices: list[int]
    extra_pred_indices: list[int]
    split_count: int = 0
    merged_count: int = 0


def align_cues(reference: Sequence[ReferenceSentence], cues: Sequence[Cue]) -> AlignmentResult:
    """单调 DP：最大化匹配上的规范化字符数，允许 1↔1、1↔多条（拆）、多句↔1（合）。"""
    refs = [normalize_chars(r.text) for r in reference]
    preds = [normalize_chars(c.text) for c in cues]
    n, m = len(refs), len(preds)
    dp = [[0.0] * (m + 1) for _ in range(n + 1)]
    # back[i][j] = ("skip_ref",) | ("skip_pred",) | ("match", di, dj, sim)
    back: list[list[tuple | None]] = [[None] * (m + 1) for _ in range(n + 1)]
    threshold = 0.5
    eps = 1e-9
    max_split = 6
    max_merge = 4

    # 预先滚动拼接文本，避免重复 join。
    for i in range(n + 1):
        for j in range(m + 1):
            val = dp[i][j]
            if i < n:
                if val > dp[i + 1][j] + eps:
                    dp[i + 1][j] = val
                    back[i + 1][j] = ("skip_ref",)
            if j < m:
                if val > dp[i][j + 1] + eps:
                    dp[i][j + 1] = val
                    back[i][j + 1] = ("skip_pred",)
            if i >= n or j >= m:
                continue
            # 1 条 ↔ 1 句
            candidates: list[tuple[int, int]] = [(1, 1)]
            # 一句拆成多条
            for dj in range(2, min(max_split, m - j) + 1):
                candidates.append((1, dj))
            # 多条参考句合在一条
            for di in range(2, min(max_merge, n - i) + 1):
                candidates.append((di, 1))
            for di, dj in candidates:
                ref_join = "".join(refs[i : i + di])
                pred_join = "".join(preds[j : j + dj])
                if not ref_join or not pred_join:
                    continue
                sim, lcs = similarity(ref_join, pred_join)
                if sim < threshold:
                    continue
                # 用 LCS 字符数作收益；轻微惩罚拆分 / 合并，避免与更简单的切分同分时被偏好。
                score = float(lcs) - 0.05 * ((di - 1) + (dj - 1))
                if score <= 0:
                    continue
                ni, nj = i + di, j + dj
                cand = val + score
                if cand > dp[ni][nj] + eps:
                    dp[ni][nj] = cand
                    back[ni][nj] = ("match", di, dj, sim)

    # 回溯（从末尾开始；记录的 back 指向"进入该状态的那一步"）
    ops: list[tuple] = []
    i, j = n, m
    guard = 0
    while i > 0 or j > 0:
        guard += 1
        if guard > n + m + 5:
            raise EvaluationError("匹配回溯异常")
        bp = back[i][j]
        if bp is None:
            # 未到达的格子（理论上不应发生）：把剩余当作跳过
            if i > 0:
                ops.append(("skip_ref", i - 1))
                i -= 1
            elif j > 0:
                ops.append(("skip_pred", j - 1))
                j -= 1
            continue
        if bp[0] == "skip_ref":
            i -= 1
            ops.append(("skip_ref", i))
        elif bp[0] == "skip_pred":
            j -= 1
            ops.append(("skip_pred", j))
        elif bp[0] == "match":
            _, di, dj, sim = bp
            i -= di
            j -= dj
            ops.append(("match", i, j, di, dj, sim))
        else:
            raise EvaluationError("未知回溯标记")
    ops.reverse()

    matches: list[MatchRecord] = []
    missing: list[int] = []
    extra: list[int] = []
    split_count = 0
    merged_count = 0

    def make_record(ref_idx: int, pidx: Iterable[int], pstart: int, pend: int, kind: str, sim: float) -> MatchRecord:
        r = reference[ref_idx]
        rec = MatchRecord(
            ref_index=ref_idx, ref_text=r.text, pred_indices=tuple(pidx),
            pred_text=" ".join(cues[k].text.replace("\n", " ") for k in pidx),
            predicted_start_ms=pstart, predicted_end_ms=pend,
            ref_start_ms=r.start_ms, ref_end_ms=r.end_ms, similarity=sim, kind=kind,
        )
        rec.start_err_ms = rec.predicted_start_ms - rec.ref_start_ms
        rec.end_err_ms = rec.predicted_end_ms - rec.ref_end_ms
        return rec

    for op in ops:
        if op[0] == "skip_ref":
            missing.append(int(op[1]))
        elif op[0] == "skip_pred":
            extra.append(int(op[1]))
        else:
            _, i0, j0, di, dj, sim = op
            if di == 1 and dj == 1:
                match = make_record(i0, [j0], cues[j0].start_ms, cues[j0].end_ms, "1:1", sim)
                if match.similarity >= threshold:
                    matches.append(match)
                else:
                    missing.append(i0)
                    extra.append(j0)
                if match.similarity >= threshold:
                    continue
            elif di == 1:
                split_count += 1
                matches.append(make_record(
                    i0, range(j0, j0 + dj), cues[j0].start_ms, cues[j0 + dj - 1].end_ms,
                    "split", sim,
                ))
            elif dj == 1:
                merged_count += 1
                weights = [max(1, len(refs[k])) for k in range(i0, i0 + di)]
                total = sum(weights)
                duration = cues[j0].end_ms - cues[j0].start_ms
                cursor = cues[j0].start_ms
                for k in range(di):
                    if k == di - 1:
                        end = cues[j0].end_ms
                    else:
                        end = cursor + int(round(duration * weights[k] / total))
                    matches.append(make_record(i0 + k, [j0], cursor, end, "merged", sim))
                    cursor = max(cursor + 1, end)
            else:
                # 当前候选生成不包含多对多；保底按拆分处理。
                for k in range(di):
                    missing.append(i0 + k)
                for k in range(dj):
                    extra.append(j0 + k)

    matches.sort(key=lambda r: r.ref_index)
    return AlignmentResult(
        matches=matches, missing_ref_indices=sorted(missing), extra_pred_indices=sorted(extra),
        split_count=split_count, merged_count=merged_count,
    )


def _levenshtein(a: str, b: str) -> int:
    if not a:
        return len(b)
    if not b:
        return len(a)
    prev = list(range(len(b) + 1))
    for i, ca in enumerate(a, 1):
        cur = [i] + [0] * len(b)
        for j, cb in enumerate(b, 1):
            cur[j] = min(prev[j] + 1, cur[j - 1] + 1, prev[j - 1] + (ca != cb))
        prev = cur
    return prev[-1]


@dataclass
class EvaluationResult:
    scenario: str
    kind: str
    source: str
    rule_version: str
    thresholds: dict[str, float]
    matched_count: int
    reference_count: int
    predicted_count: int
    missing_count: int
    extra_count: int
    split_count: int
    merged_count: int
    cer: float
    char_recall: float
    start: dict[str, float]
    end: dict[str, float]
    worst: list[dict[str, Any]]
    failures: list[str]
    warnings: list[str]
    passed: bool
    acceptance_eligible: bool
    matches: list[MatchRecord] = field(default_factory=list)

    def to_json_dict(self) -> dict[str, Any]:
        return {
            "rule_version": self.rule_version,
            "scenario": self.scenario, "kind": self.kind, "source": self.source,
            "thresholds": self.thresholds,
            "reference_count": self.reference_count, "predicted_count": self.predicted_count,
            "matched_count": self.matched_count, "missing_count": self.missing_count,
            "extra_count": self.extra_count, "split_count": self.split_count,
            "merged_count": self.merged_count, "cer": self.cer, "char_recall": self.char_recall,
            "start": self.start, "end": self.end,
            "worst": self.worst, "failures": self.failures, "warnings": self.warnings,
            "passed": self.passed, "acceptance_eligible": self.acceptance_eligible,
            "matches": [
                {
                    "ref_index": m.ref_index, "ref_text": m.ref_text, "pred_text": m.pred_text,
                    "pred_indices": list(m.pred_indices), "predicted_start_ms": m.predicted_start_ms,
                    "predicted_end_ms": m.predicted_end_ms, "ref_start_ms": m.ref_start_ms,
                    "ref_end_ms": m.ref_end_ms, "start_err_ms": m.start_err_ms,
                    "end_err_ms": m.end_err_ms, "similarity": m.similarity, "kind": m.kind,
                }
                for m in self.matches
            ],
        }


def evaluate(
    reference: Reference,
    cues: Sequence[Cue],
    *,
    start_mae_ms: float = 1000.0,
    end_mae_ms: float = 1000.0,
    start_p90_ms: float = 2000.0,
    end_p90_ms: float = 2000.0,
    max_abs_ms: float = 2500.0,
) -> EvaluationResult:
    thresholds = {
        "start_mae_ms": float(start_mae_ms), "end_mae_ms": float(end_mae_ms),
        "start_p90_ms": float(start_p90_ms), "end_p90_ms": float(end_p90_ms),
        "max_abs_ms": float(max_abs_ms),
    }
    alignment = align_cues(reference.sentences, cues)
    matches = alignment.matches
    start_signed = [m.start_err_ms for m in matches]
    end_signed = [m.end_err_ms for m in matches]
    start_metrics = _summary(start_signed)
    end_metrics = _summary(end_signed)
    ref_all = "".join(normalize_chars(s.text) for s in reference.sentences)
    pred_all = "".join(normalize_chars(c.text) for c in cues)
    cer = _levenshtein(ref_all, pred_all) / max(1, len(ref_all))
    aligned_ref_chars = sum(len(normalize_chars(reference.sentences[m.ref_index].text)) for m in matches)
    char_recall = aligned_ref_chars / max(1, len(ref_all))

    failures: list[str] = []
    warnings: list[str] = []
    if alignment.missing_ref_indices:
        failures.append("漏句：" + "、".join(f"#{i + 1}" for i in alignment.missing_ref_indices))
    if alignment.extra_pred_indices:
        failures.append("多出字幕条：" + "、".join(f"#{i + 1}" for i in alignment.extra_pred_indices))
    if start_metrics["mae_ms"] > start_mae_ms:
        failures.append(f"起点 MAE {start_metrics['mae_ms']:.1f} ms 超过 {start_mae_ms:.0f} ms")
    if end_metrics["mae_ms"] > end_mae_ms:
        failures.append(f"终点 MAE {end_metrics['mae_ms']:.1f} ms 超过 {end_mae_ms:.0f} ms")
    if start_metrics["p90_abs_ms"] > start_p90_ms:
        failures.append(f"起点 P90 {start_metrics['p90_abs_ms']:.1f} ms 超过 {start_p90_ms:.0f} ms")
    if end_metrics["p90_abs_ms"] > end_p90_ms:
        failures.append(f"终点 P90 {end_metrics['p90_abs_ms']:.1f} ms 超过 {end_p90_ms:.0f} ms")
    worst_matches = sorted(matches, key=lambda m: m.max_abs_ms, reverse=True)
    for m in worst_matches:
        if m.max_abs_ms > max_abs_ms:
            failures.append(
                f"红线：参考句 #{m.ref_index + 1} 起点 / 终点误差 {m.start_abs_ms} / {m.end_abs_ms} ms 超过 {max_abs_ms:.0f} ms"
            )
    # 原始预测条持续横跨参考中标注的长停顿（>=1s）也是红线。
    for c in cues:
        for p0, p1 in reference.pauses_ms:
            if p1 - p0 >= 1000 and c.start_ms <= p0 and c.end_ms >= p1:
                failures.append(
                    f"红线：预测字幕条 {c.start_ms}–{c.end_ms} ms 覆盖了长停顿 {p0}–{p1} ms"
                )
    if not reference.pauses_ms:
        warnings.append("参考文件未提供 pauses_ms，未执行「字幕跨长停顿」检查。")
    if reference.kind != "human":
        warnings.append("参考样本 kind 不是 human：仅工程校验，不能作为真人标注验收。")
    if not matches:
        failures.append("没有任何参考句匹配上预测字幕。")
    passed = not failures
    eligible = reference.kind == "human"
    worst = [
        {
            "ref_index": m.ref_index + 1, "ref_text": m.ref_text, "pred_text": m.pred_text,
            "ref_start_ms": m.ref_start_ms, "ref_end_ms": m.ref_end_ms,
            "predicted_start_ms": m.predicted_start_ms, "predicted_end_ms": m.predicted_end_ms,
            "start_err_ms": m.start_err_ms, "end_err_ms": m.end_err_ms, "kind": m.kind,
        }
        for m in worst_matches[:3]
    ]
    return EvaluationResult(
        scenario=reference.scenario, kind=reference.kind, source=reference.source,
        rule_version=MATCH_RULE_VERSION, thresholds=thresholds,
        matched_count=len(matches), reference_count=len(reference.sentences),
        predicted_count=len(cues), missing_count=len(alignment.missing_ref_indices),
        extra_count=len(alignment.extra_pred_indices),
        split_count=alignment.split_count, merged_count=alignment.merged_count,
        cer=cer, char_recall=char_recall, start=start_metrics, end=end_metrics,
        worst=worst, failures=failures, warnings=warnings, passed=passed,
        acceptance_eligible=eligible, matches=matches,
    )


def _metric_row(label: str, summary: dict[str, float]) -> str:
    return (
        f"| {label} | {summary['signed_mean_ms']:.1f} | {summary['mae_ms']:.1f} | "
        f"{summary['median_abs_ms']:.1f} | {summary['p90_abs_ms']:.1f} | {summary['max_abs_ms']:.1f} |"
    )


def render_markdown(result: EvaluationResult) -> str:
    if result.kind == "human":
        headline = "通过" if result.passed else "不通过"
    else:
        headline = ("工程校验通过（非真人验收）" if result.passed else "工程校验不通过（非真人验收）")
    lines = [
        "# 时间轴评测报告",
        "",
        f"- **结论：{headline}**",
        f"- 场景：{result.scenario}　｜　参考样本类型：{result.kind}　｜　匹配规则：`{result.rule_version}`",
        f"- 样本来源：{result.source or '未填写'}",
        f"- 参考句数 {result.reference_count}，预测字幕条 {result.predicted_count}，匹配 {result.matched_count}；"
        f"漏句 {result.missing_count}，多出 {result.extra_count}，拆条 {result.split_count}，合条 {result.merged_count}",
        f"- 字符错误率 CER（规范化全文编辑距离 / 参考字符数）：{result.cer:.3f}；匹配句字符覆盖：{result.char_recall:.3f}",
        "",
        "## 起止时间误差（单位 ms；误差 = 预测 − 参考）",
        "",
        "| 指标 | 有符号均值 | MAE | 中位数绝对误差 | P90 绝对误差 | 最大绝对误差 |",
        "| --- | --- | --- | --- | --- | --- |",
        _metric_row("起点", result.start),
        _metric_row("终点", result.end),
        "",
        f"门槛（每个场景单独判定）：起点 / 终点 MAE ≤ {result.thresholds['start_mae_ms']:.0f} / {result.thresholds['end_mae_ms']:.0f} ms，"
        f"起点 / 终点 P90 ≤ {result.thresholds['start_p90_ms']:.0f} / {result.thresholds['end_p90_ms']:.0f} ms，"
        f"任意匹配句起 / 终点绝对误差红线 {result.thresholds['max_abs_ms']:.0f} ms。",
        "",
        "## 结果",
        "",
    ]
    lines += [f"- [{ 'FAIL' if f else 'ISSUE'}] {f}" for f in result.failures] or ["- 所有已启用的门槛检查均通过。"]
    for w in result.warnings:
        lines.append(f"- 提示：{w}")
    lines += ["", "## 最差 3 句（按起点 / 终点绝对误差较大者）", ""]
    if result.worst:
        lines += [
            "| 参考句 | 参考文字 | 预测文字 | 参考起止 ms | 预测起止 ms | 起点误差 | 终点误差 | 匹配方式 |",
            "| --- | --- | --- | --- | --- | --- | --- | --- |",
        ]
        for w in result.worst:
            ref_cell = str(w["ref_text"]).replace("|", "\\|")
            pred_cell = str(w["pred_text"]).replace("|", "\\|")
            lines.append(
                f"| #{w['ref_index']} | {ref_cell} | {pred_cell} | "
                f"{w['ref_start_ms']}–{w['ref_end_ms']} | {w['predicted_start_ms']}–{w['predicted_end_ms']} | "
                f"{w['start_err_ms']} | {w['end_err_ms']} | {w['kind']} |"
            )
    else:
        lines.append("- 无匹配句。")
    lines += [
        "",
        "## 口径",
        "",
        "- 文本只做 NFKC、小写、去非字母数字；匹配按原顺序单调，使用规范化字符 LCS 相似度，阈值 0.5。",
        "- 一句拆多条：合并连续预测条的时间跨度后比较；一条含多句：按规范化字符数拆分该条时间。",
        "- 漏句 / 多出的预测条单独计入并直接判不通过（不漏入时间统计分母）。",
        "- 这是基于参考文字和字幕时间的评测；不等于识别字准，也不替代真人样本验收。",
    ]
    return "\n".join(lines) + "\n"


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--pred", required=True, help="预测 SRT 文件")
    parser.add_argument("--ref", required=True, help="参考 JSON（参见 docs/timeline_reference.template.json）")
    parser.add_argument("--scenario", default=None, help="覆盖参考文件中的场景名")
    parser.add_argument("--json-out", default=None)
    parser.add_argument("--md-out", default=None)
    args = parser.parse_args(argv)
    try:
        ref = load_reference(args.ref)
        if args.scenario:
            ref = Reference(**{**ref.__dict__, "scenario": args.scenario})
        pred_path = Path(args.pred)
        cues = parse_srt(pred_path.read_text(encoding="utf-8"))
        result = evaluate(ref, cues)
    except EvaluationError as exc:
        print(f"评测失败：{exc}", file=sys.stderr)
        return 2
    print(render_markdown(result))
    if args.json_out:
        out = Path(args.json_out)
        out.parent.mkdir(parents=True, exist_ok=True)
        out.write_text(json.dumps(result.to_json_dict(), ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    if args.md_out:
        out = Path(args.md_out)
        out.parent.mkdir(parents=True, exist_ok=True)
        out.write_text(render_markdown(result), encoding="utf-8", newline="\n")
    return 0 if result.passed else 1


if __name__ == "__main__":
    raise SystemExit(main())
