"""字幕编辑器核心：SRT 解析、校验、拆分、合并与原子保存（无 Qt 依赖）。"""

from __future__ import annotations

import os
import re
import uuid
import hashlib
import json
import math
import time
import unicodedata
from array import array
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path

from .subtitles import Cue, build_plain_text, build_srt, display_width, layout_text_blocks, normalize_whitespace

_TIMESTAMP = r"(\d+):([0-5]?\d):([0-5]?\d)[,.](\d{1,3})"
_TIMESTAMP_LINE_RE = re.compile(
    rf"^\s*{_TIMESTAMP}\s*-->\s*{_TIMESTAMP}(?:\s+.*)?$"
)
_TIMESTAMP_ONLY_RE = re.compile(rf"^\s*{_TIMESTAMP}\s*$")
_ATTACH_PUNCT = set("，。！？；：、,.!?;:%)]}>》」』】〉”’…—·")
_NO_SPACE_AFTER = set("，。！？；：、…）】》」』”’")


class SubtitleEditError(ValueError):
    """字幕编辑 / 校验失败。"""


@dataclass(frozen=True)
class SubtitleIssue:
    severity: str  # error | warning
    code: str
    message: str


@dataclass(frozen=True)
class EditorDraft:
    srt_path: str
    updated_at: str
    cues: tuple[Cue, ...]
    preview_style_id: str = "classic"
    translation_cache: tuple[dict, ...] = ()
    word_alignment: dict | None = None


@dataclass
class SubtitleDelta:
    """一次编辑只覆盖的字幕区间；区间外的行通过原列表共享引用。"""

    start: int
    before: tuple[Cue, ...]
    after: tuple[Cue, ...]


class SubtitleHistory:
    """按连续变化区间记录撤销/重做，不把整份字幕快照存进历史栈。"""

    def __init__(self, max_entries: int = 200):
        self.max_entries = max(1, int(max_entries))
        self._undo_stack: list[SubtitleDelta] = []
        self._redo_stack: list[SubtitleDelta] = []
        self._pending_before: list[Cue] | None = None
        self._pending_key = None
        self._pending_time = 0.0
        self._last_commit_key = None
        self._last_commit_time = 0.0

    def begin(self, cues: list[Cue], *, coalesce_key=None, now: float | None = None) -> None:
        """在修改前记录基线；提交后只保留实际变化的切片。"""
        self._pending_before = list(cues)
        self._pending_key = coalesce_key
        self._pending_time = time.monotonic() if now is None else float(now)

    @staticmethod
    def _diff(before: list[Cue], after: list[Cue]) -> SubtitleDelta | None:
        prefix = 0
        limit = min(len(before), len(after))
        while prefix < limit and before[prefix] == after[prefix]:
            prefix += 1
        suffix = 0
        while (
            suffix < len(before) - prefix
            and suffix < len(after) - prefix
            and before[len(before) - 1 - suffix] == after[len(after) - 1 - suffix]
        ):
            suffix += 1
        changed_before = tuple(before[prefix : len(before) - suffix])
        changed_after = tuple(after[prefix : len(after) - suffix])
        if not changed_before and not changed_after:
            return None
        return SubtitleDelta(prefix, changed_before, changed_after)

    def commit(self, after_cues: list[Cue], *, now: float | None = None) -> bool:
        """提交自上次 begin 以来的变化。方向无关的 diff 可正确处理插入/删除/替换。"""
        before = self._pending_before
        self._pending_before = None
        if before is None:
            return False
        delta = self._diff(before, after_cues)
        if delta is None:
            return False
        event_time = self._pending_time if now is None else float(now)
        key = self._pending_key
        if (
            key is not None
            and self._undo_stack
            and self._last_commit_key == key
            and self._undo_stack[-1].start == delta.start
            and len(self._undo_stack[-1].after) == len(delta.before)
            and self._undo_stack[-1].after == delta.before
            and event_time - self._last_commit_time <= 1.2
        ):
            # 连续输入合并为一次撤销；before 保留最初文本，after 更新到最新文本。
            self._undo_stack[-1].after = delta.after
        else:
            self._undo_stack.append(delta)
            if len(self._undo_stack) > self.max_entries:
                del self._undo_stack[0]
        self._redo_stack.clear()
        self._last_commit_key = key
        self._last_commit_time = event_time
        return True

    def undo(self, current: list[Cue]) -> list[Cue] | None:
        if not self._undo_stack:
            return None
        self._pending_before = None
        delta = self._undo_stack.pop()
        result = list(current)
        result[delta.start : delta.start + len(delta.after)] = delta.before
        self._redo_stack.append(delta)
        self._last_commit_key = None
        return result

    def redo(self, current: list[Cue]) -> list[Cue] | None:
        if not self._redo_stack:
            return None
        self._pending_before = None
        delta = self._redo_stack.pop()
        result = list(current)
        result[delta.start : delta.start + len(delta.before)] = delta.after
        self._undo_stack.append(delta)
        self._last_commit_key = None
        return result

    def clear(self) -> None:
        self._undo_stack.clear()
        self._redo_stack.clear()
        self._pending_before = None
        self._last_commit_key = None

    @property
    def can_undo(self) -> bool:
        return bool(self._undo_stack)

    @property
    def can_redo(self) -> bool:
        return bool(self._redo_stack)

    @property
    def undo_count(self) -> int:
        return len(self._undo_stack)

    @property
    def redo_count(self) -> int:
        return len(self._redo_stack)


def _ms_from_groups(hours: str, minutes: str, seconds: str, millis: str) -> int:
    ms = int(millis.ljust(3, "0")[:3])
    return ((int(hours) * 60 + int(minutes)) * 60 + int(seconds)) * 1000 + ms


def parse_timecode(text: str) -> int:
    """把 HH:MM:SS,mmm（也接受 . 或 1-3 位毫秒）解析成毫秒。"""
    match = _TIMESTAMP_ONLY_RE.match(str(text))
    if not match:
        raise SubtitleEditError("时间格式应为 HH:MM:SS,mmm，例如 00:01:23,500")
    return _ms_from_groups(*match.groups())


def format_timecode(ms: int) -> str:
    from .subtitles import format_srt_time

    return format_srt_time(int(ms))


def parse_srt(text: str) -> list[Cue]:
    """解析标准 SRT 文本；格式错误时抛出带条目编号的 SubtitleEditError。"""
    normalized = str(text).lstrip("\ufeff").replace("\r\n", "\n").replace("\r", "\n").strip()
    if not normalized:
        return []
    blocks = re.split(r"\n[ \t]*\n+", normalized)
    cues: list[Cue] = []
    prev_end = -1
    for block_no, block in enumerate(blocks, start=1):
        lines = block.split("\n")
        if lines and lines[0].strip().isdigit():
            lines = lines[1:]
        if len(lines) < 2:
            raise SubtitleEditError(f"第 {block_no} 条字幕格式不完整")
        match = _TIMESTAMP_LINE_RE.match(lines[0])
        if not match:
            raise SubtitleEditError(f"第 {block_no} 条字幕的时间行格式错误：{lines[0].strip()[:60]}")
        start = _ms_from_groups(*match.groups()[:4])
        end = _ms_from_groups(*match.groups()[4:])
        body = "\n".join(lines[1:]).strip("\n")
        if not body.strip():
            raise SubtitleEditError(f"第 {block_no} 条字幕文本为空")
        if end <= start:
            raise SubtitleEditError(f"第 {block_no} 条字幕的结束时间必须晚于开始时间")
        if start < prev_end:
            raise SubtitleEditError(f"第 {block_no} 条字幕与上一条时间重叠")
        cues.append(Cue(start, end, body))
        prev_end = end
    return cues


def validate_cues(cues: list[Cue]) -> None:
    """校验编辑后的字幕是否可以安全导出为 SRT。"""
    prev: Cue | None = None
    for idx, cue in enumerate(cues, start=1):
        if not isinstance(cue, Cue):
            raise SubtitleEditError(f"第 {idx} 条不是有效字幕对象")
        if not isinstance(cue.start_ms, int) or not isinstance(cue.end_ms, int):
            raise SubtitleEditError(f"第 {idx} 条时间必须是整数毫秒")
        if cue.start_ms < 0:
            raise SubtitleEditError(f"第 {idx} 条开始时间不能为负数")
        if cue.end_ms <= cue.start_ms:
            raise SubtitleEditError(f"第 {idx} 条结束时间必须晚于开始时间")
        if not str(cue.text).strip():
            raise SubtitleEditError(f"第 {idx} 条字幕文本不能为空")
        if prev is not None and cue.start_ms < prev.end_ms:
            raise SubtitleEditError(
                f"第 {idx} 条开始时间 {format_timecode(cue.start_ms)} 早于上一条结束时间 {format_timecode(prev.end_ms)}"
            )
        prev = cue


def render_srt(cues: list[Cue]) -> str:
    validate_cues(cues)
    try:
        return build_srt(cues)
    except ValueError as exc:
        raise SubtitleEditError(str(exc)) from exc


def _atomic_write_text(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(f".{path.name}.{uuid.uuid4().hex[:10]}.tmp")
    try:
        tmp.write_text(text, encoding="utf-8", newline="\n")
        os.replace(tmp, path)
    finally:
        try:
            tmp.unlink(missing_ok=True)
        except OSError:
            pass


def save_srt_file(
    path: str | os.PathLike,
    cues: list[Cue],
    *,
    txt_path: str | os.PathLike | None = None,
    create_txt: bool = False,
) -> int:
    """校验并原子保存 SRT；若 txt_path 已存在则同步更新纯文本稿。返回字幕条数。"""
    payload = render_srt(cues)
    target = Path(path)
    _atomic_write_text(target, payload)
    if txt_path is not None:
        txt = Path(txt_path)
        if txt.is_file() or create_txt:
            plain = build_plain_text([normalize_whitespace(c.text.replace("\n", " ")) for c in cues])
            _atomic_write_text(txt, plain)
    return len(cues)


def join_subtitle_text(left: str, right: str) -> str:
    left = str(left).strip()
    right = str(right).strip()
    if not left:
        return right
    if not right:
        return left
    if right[0] in _ATTACH_PUNCT:
        return left + right
    if left[-1] in _NO_SPACE_AFTER:
        if right[0].isascii() and right[0].isalnum():
            return left + " " + right
        return left + right
    if left[-1].isascii() or right[0].isascii():
        return left + " " + right
    return left + right


def _text_cut_index(text: str, ratio: float) -> int:
    n = len(text)
    if n < 2:
        raise SubtitleEditError("该条字幕文本太短，无法拆分")
    raw = int(round(n * max(0.0, min(1.0, ratio))))
    cut = max(1, min(n - 1, raw))
    # 尽量不把英文单词从中间切开：优先靠近空格处断开。
    if text[cut - 1].isascii() and text[cut].isascii() and text[cut - 1].isalnum() and text[cut].isalnum():
        left_space = text.rfind(" ", 0, cut)
        right_space = text.find(" ", cut)
        candidates = []
        if left_space >= 1:
            candidates.append(left_space)
        if 1 <= right_space < n - 1:
            candidates.append(right_space + 1)
        if candidates:
            cut = min(candidates, key=lambda pos: abs(pos - raw))
            cut = max(1, min(n - 1, cut))
    return cut


def split_cue(cue: Cue, at_ms: int) -> tuple[Cue, Cue]:
    """按时间位置把一条字幕拆成两条，文字按时间比例分配。"""
    if not (cue.start_ms < at_ms < cue.end_ms):
        raise SubtitleEditError("播放位置不在所选字幕的时间范围内，无法拆分")
    text = normalize_whitespace(cue.text)
    if len(text) < 2:
        raise SubtitleEditError("该条字幕文本太短，无法拆分成两条")
    ratio = (at_ms - cue.start_ms) / float(cue.end_ms - cue.start_ms)
    cut = _text_cut_index(text, ratio)
    left = text[:cut].rstrip()
    right = text[cut:].lstrip()
    if not left or not right:
        raise SubtitleEditError("无法在该位置拆分字幕文本，请调整播放位置后重试")
    return Cue(cue.start_ms, at_ms, left), Cue(at_ms, cue.end_ms, right)


def split_cue_at_text(
    cue: Cue, text_index: int, at_ms: int | None = None
) -> tuple[Cue, Cue]:
    """在文本光标位置把字幕拆成两条；未指定播放位置时按两侧可见字数比例分配时间。"""
    if cue.end_ms - cue.start_ms < 2:
        raise SubtitleEditError("该条字幕时间范围太短，无法拆分")
    raw = str(cue.text)
    cut = max(0, min(len(raw), int(text_index)))
    left = raw[:cut].rstrip()
    right = raw[cut:].lstrip()
    if not left or not right:
        raise SubtitleEditError("请在需要分裂的文字中间按 Enter；Shift+Enter 可换行")
    if at_ms is None:
        left_count = len("".join(left.split()))
        right_count = len("".join(right.split()))
        total = left_count + right_count
        ratio = left_count / float(total) if total else 0.5
        boundary = cue.start_ms + int(round((cue.end_ms - cue.start_ms) * ratio))
        boundary = max(cue.start_ms + 1, min(cue.end_ms - 1, boundary))
    else:
        boundary = int(at_ms)
        if not (cue.start_ms < boundary < cue.end_ms):
            raise SubtitleEditError("拆分时间必须位于当前字幕的开始与结束之间")
    return Cue(cue.start_ms, boundary, left), Cue(boundary, cue.end_ms, right)


def merge_cues(first: Cue, second: Cue) -> Cue:
    """合并相邻两条字幕，时间取首条开始到次条结束。"""
    if first.end_ms <= first.start_ms or second.end_ms <= second.start_ms:
        raise SubtitleEditError("字幕时间范围无效")
    if second.start_ms < first.start_ms:
        raise SubtitleEditError("只能按时间顺序合并字幕")
    start = min(first.start_ms, second.start_ms)
    end = max(first.end_ms, second.end_ms)
    if end <= start:
        raise SubtitleEditError("合并后的时间范围无效")
    text = join_subtitle_text(first.text, second.text)
    if not text:
        raise SubtitleEditError("合并后的字幕文本为空")
    return Cue(start, end, text)


def insert_cue_at(cues: list[Cue], at_ms: int, duration_ms: int = 0, *, default_ms: int = 2000) -> tuple[list[Cue], int]:
    """在播放位置附近的空隙里插入一条新字幕，返回 (新列表, 新字幕下标)。"""
    ordered = sorted(cues, key=lambda c: (c.start_ms, c.end_ms))
    pos = max(0, int(at_ms))
    for cue in ordered:
        if cue.start_ms <= pos < cue.end_ms:
            pos = cue.end_ms
    later = [c.start_ms for c in ordered if c.start_ms >= pos]
    if later:
        available = min(later) - pos
        if available < 100:
            pos = max((c.end_ms for c in ordered), default=0)
            later = []
            available = 0
    else:
        available = 0
    if duration_ms > 0:
        if pos >= duration_ms:
            raise SubtitleEditError("播放位置已到视频末尾，无法插入新字幕")
        if later:
            available = min(available, duration_ms - pos)
        else:
            available = duration_ms - pos
    length = default_ms
    if available > 0:
        length = max(1, min(default_ms, available))
    cue = Cue(pos, pos + length, "新字幕")
    result = sorted(ordered + [cue], key=lambda c: (c.start_ms, c.end_ms))
    return result, result.index(cue)


def _evaluate_cue_quality(
    cue: Cue,
    prev_end: int,
    *,
    max_line_chars: int,
    max_lines: int,
    min_duration_ms: int,
    max_duration_ms: int,
    max_reading_speed: float,
) -> tuple[SubtitleIssue, ...]:
    issues: list[SubtitleIssue] = []
    duration = cue.end_ms - cue.start_ms
    if cue.start_ms < 0 or duration <= 0:
        issues.append(SubtitleIssue("error", "time_invalid", "时间范围无效：结束必须晚于开始"))
    if prev_end >= 0 and cue.start_ms < prev_end:
        issues.append(SubtitleIssue("error", "overlap", "与上一条字幕时间重叠"))
    text = str(cue.text)
    if not text.strip():
        issues.append(SubtitleIssue("error", "empty", "字幕文本为空"))
    else:
        if duration > 0:
            if duration < min_duration_ms:
                issues.append(SubtitleIssue(
                    "warning", "too_short",
                    f"显示时间过短（{duration} ms，建议至少 {min_duration_ms} ms）",
                ))
            if duration > max_duration_ms:
                issues.append(SubtitleIssue(
                    "warning", "too_long",
                    f"显示时间过长（{duration / 1000.0:.1f} 秒，建议不超过 {max_duration_ms / 1000.0:g} 秒）",
                ))
            cjk = 0
            latin = 0
            for ch in text:
                if ch.isspace():
                    continue
                if ch.isascii() and ch.isalnum():
                    latin += 1
                elif ch.isalnum() and unicodedata.east_asian_width(ch) in ("W", "F"):
                    cjk += 1
            reading_units = cjk + latin * 0.5
            if reading_units > 0:
                speed = reading_units / (duration / 1000.0)
                if speed > max_reading_speed + 1e-9:
                    issues.append(SubtitleIssue(
                        "warning", "fast_reading",
                        f"阅读速度过快（约 {speed:.1f} 字/秒，建议不超过 {max_reading_speed:g} 字/秒）",
                    ))
        lines = text.split("\n")
        if len(lines) > max_lines:
            issues.append(SubtitleIssue(
                "warning", "too_many_lines", f"超过 {max_lines} 行（当前 {len(lines)} 行）",
            ))
        for line_no, line in enumerate(lines, start=1):
            width = display_width(line.strip())
            if width > max_line_chars + 1e-9:
                issues.append(SubtitleIssue(
                    "warning", "line_too_wide",
                    f"第 {line_no} 行过宽（{width:.1f}/{max_line_chars} 字宽）",
                ))
            stripped = line.strip()
            if stripped and stripped[0] in "，。！？；：、,.!?;:":
                issues.append(SubtitleIssue(
                    "warning", "leading_punctuation", f"第 {line_no} 行以标点开头",
                ))
    return tuple(issues)


def _issues_from_native_metrics(
    metrics: tuple,
    *,
    max_line_chars: int,
    max_lines: int,
    min_duration_ms: int,
    max_duration_ms: int,
    max_reading_speed: float,
) -> tuple[SubtitleIssue, ...]:
    flags, duration, units, wide_width, line_no, first_punct, wide_line = metrics
    flags = int(flags)
    issues: list[SubtitleIssue] = []
    if flags & 1:
        issues.append(SubtitleIssue("error", "time_invalid", "时间范围无效：结束必须晚于开始"))
    if flags & 2:
        issues.append(SubtitleIssue("error", "overlap", "与上一条字幕时间重叠"))
    if flags & 4:
        issues.append(SubtitleIssue("error", "empty", "字幕文本为空"))
    else:
        if flags & 8:
            issues.append(SubtitleIssue(
                "warning", "too_short",
                f"显示时间过短（{int(duration)} ms，建议至少 {min_duration_ms} ms）",
            ))
        if flags & 16:
            issues.append(SubtitleIssue(
                "warning", "too_long",
                f"显示时间过长（{duration / 1000.0:.1f} 秒，建议不超过 {max_duration_ms / 1000.0:g} 秒）",
            ))
        if flags & 32 and duration > 0:
            speed = float(units) / (duration / 1000.0)
            issues.append(SubtitleIssue(
                "warning", "fast_reading",
                f"阅读速度过快（约 {speed:.1f} 字/秒，建议不超过 {max_reading_speed:g} 字/秒）",
            ))
        if flags & 64:
            issues.append(SubtitleIssue(
                "warning", "too_many_lines", f"超过 {max_lines} 行（当前 {int(line_no)} 行）",
            ))
        if flags & 128:
            issues.append(SubtitleIssue(
                "warning", "line_too_wide",
                f"第 {int(wide_line)} 行过宽（{float(wide_width):.1f}/{max_line_chars} 字宽）",
            ))
        if flags & 256:
            issues.append(SubtitleIssue(
                "warning", "leading_punctuation", f"第 {int(first_punct)} 行以标点开头",
            ))
    return tuple(issues)


class SubtitleQualityCache:
    """按条缓存质量检查结果；输入编辑时仅重算被修改条及受前一条结束时间影响的条。"""

    def __init__(
        self,
        *,
        max_line_chars: int = 16,
        max_lines: int = 2,
        min_duration_ms: int = 600,
        max_duration_ms: int = 7000,
        max_reading_speed: float = 9.0,
    ):
        self.max_line_chars = max_line_chars
        self.max_lines = max_lines
        self.min_duration_ms = min_duration_ms
        self.max_duration_ms = max_duration_ms
        self.max_reading_speed = max_reading_speed
        self._signatures: list[tuple[int, int, str, int]] = []
        self._results: list[tuple[SubtitleIssue, ...]] = []
        self._error_counts: list[int] = []
        self._warning_counts: list[int] = []
        self.last_recomputed = 0
        self.error_count = 0
        self.warning_count = 0

    def update(self, cues: list[Cue], *, force: bool = False) -> list[tuple[SubtitleIssue, ...]]:
        signatures: list[tuple[int, int, str, int]] = []
        results: list[tuple[SubtitleIssue, ...]] = []
        error_counts: list[int] = []
        warning_counts: list[int] = []
        errors_total = 0
        warnings_total = 0
        prev_end = -1
        recomputed = 0
        old_sigs = self._signatures
        old_results = self._results
        old_errors = self._error_counts
        old_warnings = self._warning_counts
        # 第一遍快速比较签名，收集真正需要重算的条目
        computed_sigs: list[tuple[int, int, str, int]] = []
        prev_ends: list[int] = []
        changed_indices: list[int] = []
        prev_scan = -1
        for i, cue in enumerate(cues):
            computed_sigs.append((cue.start_ms, cue.end_ms, cue.text, prev_scan))
            prev_ends.append(prev_scan)
            if force or i >= len(old_sigs) or old_sigs[i] != computed_sigs[-1]:
                changed_indices.append(i)
            if cue.end_ms - cue.start_ms > 0:
                prev_scan = cue.end_ms
        native_results: dict[int, tuple[SubtitleIssue, ...]] = {}
        if changed_indices:
            try:
                from .media import _native as native_module
            except Exception:
                native_module = None
            if native_module is not None and hasattr(native_module, "quality_metrics_batch"):
                try:
                    texts = [str(cues[i].text) for i in changed_indices]
                    starts_buf = array("q", (int(cues[i].start_ms) for i in changed_indices)).tobytes()
                    ends_buf = array("q", (int(cues[i].end_ms) for i in changed_indices)).tobytes()
                    prev_buf = array("q", (int(prev_ends[i]) for i in changed_indices)).tobytes()
                    metrics_list = native_module.quality_metrics_batch(
                        texts, starts_buf, ends_buf, prev_buf,
                        int(self.max_line_chars), int(self.max_lines),
                        int(self.min_duration_ms), int(self.max_duration_ms), float(self.max_reading_speed),
                    )
                    for idx, metrics in zip(changed_indices, metrics_list):
                        native_results[idx] = _issues_from_native_metrics(
                            metrics,
                            max_line_chars=self.max_line_chars,
                            max_lines=self.max_lines,
                            min_duration_ms=self.min_duration_ms,
                            max_duration_ms=self.max_duration_ms,
                            max_reading_speed=self.max_reading_speed,
                        )
                except Exception:
                    native_results = {}
        for i, cue in enumerate(cues):
            signature = (cue.start_ms, cue.end_ms, cue.text, prev_end)
            if i not in changed_indices:
                issues = old_results[i]
                error_count = old_errors[i]
                warning_count = old_warnings[i]
            elif i in native_results:
                issues = native_results[i]
                recomputed += 1
                error_count = sum(1 for issue in issues if issue.severity == "error")
                warning_count = len(issues) - error_count
            else:
                issues = _evaluate_cue_quality(
                    cue, prev_end,
                    max_line_chars=self.max_line_chars,
                    max_lines=self.max_lines,
                    min_duration_ms=self.min_duration_ms,
                    max_duration_ms=self.max_duration_ms,
                    max_reading_speed=self.max_reading_speed,
                )
                recomputed += 1
                error_count = sum(1 for issue in issues if issue.severity == "error")
                warning_count = len(issues) - error_count
            signatures.append(signature)
            results.append(issues)
            error_counts.append(error_count)
            warning_counts.append(warning_count)
            errors_total += error_count
            warnings_total += warning_count
            if cue.end_ms - cue.start_ms > 0:
                prev_end = cue.end_ms
        self._signatures = signatures
        self._results = results
        self._error_counts = error_counts
        self._warning_counts = warning_counts
        self.last_recomputed = recomputed
        self.error_count = errors_total
        self.warning_count = warnings_total
        return list(results)


def check_subtitle_quality(
    cues: list[Cue],
    *,
    max_line_chars: int = 16,
    max_lines: int = 2,
    min_duration_ms: int = 600,
    max_duration_ms: int = 7000,
    max_reading_speed: float = 9.0,
) -> list[tuple[SubtitleIssue, ...]]:
    """实时字幕质量检查：时长、阅读速度、行宽、行数、行首标点、空文本与时间重叠。"""
    cache = SubtitleQualityCache(
        max_line_chars=max_line_chars, max_lines=max_lines,
        min_duration_ms=min_duration_ms, max_duration_ms=max_duration_ms,
        max_reading_speed=max_reading_speed,
    )
    return cache.update(cues)


def shift_cues(
    cues: list[Cue], indices: list[int] | set[int], delta_ms: int, *, duration_ms: int | None = None
) -> list[Cue]:
    """批量平移选中字幕的起止时间；自动限制在不越界、不撞到未选中邻条的范围。"""
    selected = {i for i in indices if 0 <= i < len(cues)}
    if not selected or delta_ms == 0:
        return list(cues)
    n = len(cues)
    allowed_min = -10**15
    allowed_max = 10**15
    for i in sorted(selected):
        cue = cues[i]
        lower = -cue.start_ms
        if i > 0 and (i - 1) not in selected:
            lower = max(lower, cues[i - 1].end_ms - cue.start_ms)
        allowed_min = max(allowed_min, lower)
        upper = (duration_ms - cue.end_ms) if duration_ms and duration_ms > 0 else 10**15
        if i + 1 < n and (i + 1) not in selected:
            upper = min(upper, cues[i + 1].start_ms - cue.end_ms)
        allowed_max = min(allowed_max, upper)
    if allowed_min > allowed_max:
        return list(cues)
    actual = max(allowed_min, min(int(delta_ms), allowed_max))
    if actual == 0:
        return list(cues)
    return [
        Cue(c.start_ms + actual, c.end_ms + actual, c.text) if i in selected else c
        for i, c in enumerate(cues)
    ]


def resize_cues(
    cues: list[Cue], indices: list[int] | set[int], delta_ms: int, *, duration_ms: int | None = None
) -> list[Cue]:
    """批量延长（正数）或缩短（负数）选中字幕的结束时间，保证正时长且不与下一条重叠。"""
    selected = {i for i in indices if 0 <= i < len(cues)}
    if not selected or delta_ms == 0:
        return list(cues)
    n = len(cues)
    allowed_min = -10**15
    allowed_max = 10**15
    for i in sorted(selected):
        cue = cues[i]
        allowed_min = max(allowed_min, -(cue.end_ms - cue.start_ms - 1))
        if i + 1 < n:
            upper = cues[i + 1].start_ms - cue.end_ms
        elif duration_ms and duration_ms > 0:
            upper = duration_ms - cue.end_ms
        else:
            upper = 10**15
        allowed_max = min(allowed_max, upper)
    if allowed_min > allowed_max:
        return list(cues)
    actual = max(allowed_min, min(int(delta_ms), allowed_max))
    if actual == 0:
        return list(cues)
    return [
        Cue(c.start_ms, c.end_ms + actual, c.text) if i in selected else c
        for i, c in enumerate(cues)
    ]


def _normalise_path_key(path: str | os.PathLike) -> str:
    return os.path.normcase(os.path.abspath(str(Path(path))))


def draft_file_path(draft_dir: str | os.PathLike, srt_path: str | os.PathLike) -> Path:
    key = _normalise_path_key(srt_path).encode("utf-8", "surrogatepass")
    digest = hashlib.sha256(key).hexdigest()[:32]
    return Path(draft_dir) / f"editor-{digest}.json"


def save_editor_draft(
    draft_dir: str | os.PathLike,
    srt_path: str | os.PathLike,
    cues: list[Cue],
    *,
    base_mtime_ns: int = 0,
    base_size: int = 0,
    preview_style_id: str = "classic",
    translation_cache=None,
    word_alignment=None,
) -> Path:
    """把编辑器当前字幕保存为本地恢复草稿（允许暂存尚未通过校验的编辑状态）。"""
    path = draft_file_path(draft_dir, srt_path)
    payload = {
        "version": 2,
        "srt_path": str(Path(srt_path).resolve()),
        "updated_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "base_mtime_ns": int(base_mtime_ns),
        "base_size": int(base_size),
        "preview_style_id": str(preview_style_id or "classic"),
        "translation_cache": list(translation_cache or ()),
        "word_alignment": word_alignment,
        "cues": [
            {"start_ms": int(c.start_ms), "end_ms": int(c.end_ms), "text": c.text}
            for c in cues
        ],
    }
    _atomic_write_text(path, json.dumps(payload, ensure_ascii=False, indent=2) + "\n")
    return path


def load_editor_draft(draft_dir: str | os.PathLike, srt_path: str | os.PathLike) -> EditorDraft | None:
    path = draft_file_path(draft_dir, srt_path)
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        if not isinstance(data, dict) or data.get("version") not in {1, 2}:
            return None
        if _normalise_path_key(data.get("srt_path", "")) != _normalise_path_key(srt_path):
            return None
        raw_cues = data.get("cues")
        if not isinstance(raw_cues, list):
            return None
        cues: list[Cue] = []
        for item in raw_cues:
            if not isinstance(item, dict):
                return None
            cues.append(Cue(int(item["start_ms"]), int(item["end_ms"]), str(item.get("text", ""))))
        return EditorDraft(
            srt_path=str(data.get("srt_path", "")),
            updated_at=str(data.get("updated_at", "")),
            cues=tuple(cues),
            preview_style_id=str(data.get("preview_style_id") or "classic"),
            translation_cache=tuple(item for item in data.get("translation_cache", []) if isinstance(item, dict)),
            word_alignment=data.get("word_alignment") if isinstance(data.get("word_alignment"), dict) else None,
        )
    except (OSError, ValueError, TypeError, KeyError, json.JSONDecodeError):
        return None


def delete_editor_draft(draft_dir: str | os.PathLike, srt_path: str | os.PathLike) -> None:
    try:
        draft_file_path(draft_dir, srt_path).unlink(missing_ok=True)
    except OSError:
        pass


def search_cues(cues: list[Cue], query: str, *, case_sensitive: bool = False) -> list[int]:
    """一次性搜索字幕文本并返回匹配下标；编辑器内使用可更新索引避免重复建索引。"""
    from .subtitle_search import SubtitleSearchIndex

    index = SubtitleSearchIndex(cues, case_sensitive=case_sensitive)
    return index.search(str(query))


def _reading_units(text: str) -> float:
    cjk = 0
    latin = 0
    for ch in text:
        if ch.isspace():
            continue
        if ch.isascii() and ch.isalnum():
            latin += 1
        elif ch.isalnum() and unicodedata.east_asian_width(ch) in ("W", "F"):
            cjk += 1
    return cjk + latin * 0.5


def auto_fix_subtitles(
    cues: list[Cue],
    *,
    max_line_chars: int = 16,
    max_lines: int = 2,
    min_duration_ms: int = 600,
    max_duration_ms: int = 7000,
    max_reading_speed: float = 9.0,
    duration_ms: int | None = None,
) -> tuple[list[Cue], list[str]]:
    """一键修复常见字幕质量问题，返回 (修复后的字幕, 修复摘要)。"""
    actions: list[str] = []
    removed_empty = 0
    fixed_punct = 0
    reflowed = 0
    overlap_fixed = 0
    timing_fixed = 0
    split_long = 0

    staged: list[Cue] = []
    leading = "，。！？；：、,.!?;:"
    for cue in cues:
        if not str(cue.text).strip():
            removed_empty += 1
            continue
        cleaned_lines: list[str] = []
        for raw_line in str(cue.text).split("\n"):
            line = raw_line.strip()
            stripped = line.lstrip(leading).lstrip()
            if stripped != line:
                fixed_punct += 1
            if stripped:
                cleaned_lines.append(stripped)
        if not cleaned_lines:
            removed_empty += 1
            continue
        blocks = layout_text_blocks(" ".join(cleaned_lines), max_line_chars, max_lines)
        if not blocks:
            removed_empty += 1
            continue
        if len(blocks) == 1:
            staged.append(Cue(cue.start_ms, cue.end_ms, blocks[0].text))
            continue
        reflowed += 1
        weights = [max(0.01, float(b.weight)) for b in blocks]
        total_w = sum(weights)
        span = max(len(blocks), cue.end_ms - cue.start_ms)
        start = cue.start_ms
        cum = 0.0
        for i, block in enumerate(blocks):
            cum += weights[i]
            end = cue.end_ms if i == len(blocks) - 1 else start + max(1, int(round(span * weights[i] / total_w)))
            end = max(start + 1, min(cue.end_ms - (len(blocks) - 1 - i), end))
            staged.append(Cue(start, end, block.text))
            start = end

    # 修复重叠：优先把后一条开始推到前一条结束后；若前一条过长则收短前一条结束。
    fixed: list[Cue] = []
    for cue in staged:
        if not fixed:
            fixed.append(cue)
            continue
        prev = fixed[-1]
        if cue.start_ms < prev.end_ms:
            overlap_fixed += 1
            if prev.end_ms < cue.end_ms and prev.end_ms > prev.start_ms:
                cue = Cue(prev.end_ms, cue.end_ms, cue.text)
            elif cue.start_ms > prev.start_ms:
                fixed[-1] = Cue(prev.start_ms, cue.start_ms, prev.text)
            else:
                cue = Cue(max(prev.end_ms, cue.start_ms), max(cue.end_ms, prev.end_ms + 1), cue.text)
        fixed.append(cue)

    # 延长过短 / 阅读过快字幕到可用空隙；限制最长显示时间。
    adjusted: list[Cue] = []
    n = len(fixed)
    for i, cue in enumerate(fixed):
        limit_end = fixed[i + 1].start_ms if i + 1 < n else (duration_ms if duration_ms and duration_ms > 0 else 10**15)
        if duration_ms and duration_ms > 0:
            limit_end = min(limit_end, duration_ms)
        desired = cue.end_ms
        dur = desired - cue.start_ms
        if dur < min_duration_ms:
            desired = max(desired, cue.start_ms + min_duration_ms)
        units = _reading_units(cue.text)
        if units > 0 and dur > 0 and units / (dur / 1000.0) > max_reading_speed:
            desired = max(desired, cue.start_ms + int(math.ceil(units / max_reading_speed * 1000.0)))
        desired = min(desired, cue.start_ms + max_duration_ms, limit_end)
        if desired > cue.end_ms:
            cue = Cue(cue.start_ms, desired, cue.text)
            timing_fixed += 1
        adjusted.append(cue)

    # 超出最长时长的字幕继续按文字中点拆分。
    result: list[Cue] = []
    stack = list(reversed(adjusted))
    while stack:
        cue = stack.pop()
        dur = cue.end_ms - cue.start_ms
        compact = normalize_whitespace(cue.text)
        if dur <= max_duration_ms or len(compact) < 2:
            result.append(cue)
            continue
        mid = len(compact) // 2
        space = compact.rfind(" ", 0, mid)
        if space > 0 and space < len(compact) - 1:
            cut = space
        else:
            cut = mid
        cut = max(1, min(len(compact) - 1, cut))
        left_text = compact[:cut].strip()
        right_text = compact[cut:].strip()
        if not left_text or not right_text:
            result.append(cue)
            continue
        boundary = cue.start_ms + int(round(dur * len(left_text) / float(len(left_text) + len(right_text))))
        boundary = max(cue.start_ms + 1, min(cue.end_ms - 1, boundary))
        split_long += 1
        stack.append(Cue(boundary, cue.end_ms, right_text))
        stack.append(Cue(cue.start_ms, boundary, left_text))

    # 最终保底：极端输入下若仍重叠，则丢弃无法安全保留的条目并重检。
    safe: list[Cue] = []
    for cue in result:
        if cue.end_ms <= cue.start_ms:
            continue
        if safe and cue.start_ms < safe[-1].end_ms:
            overlap_fixed += 1
            cue = Cue(safe[-1].end_ms, cue.end_ms, cue.text)
        if cue.end_ms <= cue.start_ms:
            continue
        safe.append(cue)
    if removed_empty:
        actions.append(f"删除空字幕 {removed_empty} 条")
    if fixed_punct:
        actions.append(f"修复行首标点 {fixed_punct} 处")
    if reflowed:
        actions.append(f"重新排版/拆行 {reflowed} 条")
    if overlap_fixed:
        actions.append(f"修复时间重叠 {overlap_fixed} 处")
    if timing_fixed:
        actions.append(f"调整时长/阅读速度 {timing_fixed} 条")
    if split_long:
        actions.append(f"拆分超长字幕 {split_long} 次")
    return safe, actions
