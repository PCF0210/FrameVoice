"""字幕编辑器核心：SRT 解析、校验、拆分、合并与原子保存（无 Qt 依赖）。"""

from __future__ import annotations

import os
import re
import uuid
from pathlib import Path

from .subtitles import Cue, build_plain_text, build_srt, normalize_whitespace

_TIMESTAMP = r"(\d+):([0-5]?\d):([0-5]?\d)[,.](\d{1,3})"
_TIMESTAMP_LINE_RE = re.compile(
    rf"^\s*{_TIMESTAMP}\s*-->\s*{_TIMESTAMP}(?:\s+.*)?$"
)
_TIMESTAMP_ONLY_RE = re.compile(rf"^\s*{_TIMESTAMP}\s*$")
_ATTACH_PUNCT = set("，。！？；：、,.!?;:%)]}>》」』】〉”’…—·")
_NO_SPACE_AFTER = set("，。！？；：、…）】》」』”’")


class SubtitleEditError(ValueError):
    """字幕编辑 / 校验失败。"""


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


def save_srt_file(path: str | os.PathLike, cues: list[Cue], *, txt_path: str | os.PathLike | None = None) -> int:
    """校验并原子保存 SRT；若 txt_path 已存在则同步更新纯文本稿。返回字幕条数。"""
    payload = render_srt(cues)
    target = Path(path)
    _atomic_write_text(target, payload)
    if txt_path is not None:
        txt = Path(txt_path)
        if txt.is_file():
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
