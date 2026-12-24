"""字幕文本排版：分句、换行、口播权重与 SRT 格式化（纯标准库，无 Qt 依赖）。"""

from __future__ import annotations

import re
import unicodedata
from dataclasses import dataclass, field


@dataclass(frozen=True)
class Cue:
    start_ms: int
    end_ms: int
    text: str


@dataclass(frozen=True)
class TextBlock:
    """已经排好行（text 可含换行）的字幕条素材。

    raw_text 保留换行前的原始段落文本；长停顿需要拆细时用它重新排版，
    避免从带换行的 text 反推空格造成中英混排文本丢空格。
    """

    text: str
    weight: float
    raw_text: str = field(default="", compare=False, repr=False)


_CLAUSE_DELIMS = set("，,。.！？!?；;：:、…")
_CLOSERS = set("”’）)]】》」』\"'")
_NO_LINE_START = set("，。！？；：、,.!?;:%)]}>》」』】〉”’…—·")
_NO_SPACE_AFTER = set("，。！？；：、…）】》」』”’")

# ASCII 字母/数字/带音标拉丁词（含连接号等）作为一个词；CJK/假名/韩文逐字；其余逐字符。
_TOKEN_RE = re.compile(
    r"[A-Za-z0-9\u00C0-\u024F]+(?:[._:@'’+\-/][A-Za-z0-9\u00C0-\u024F]+)*"
    r"|[\u2E80-\u9FFF\uAC00-\uD7AF\uF900-\uFAFF\uFF00-\uFFEF]"
    r"|\s+"
    r"|.",
    re.DOTALL,
)


_SPACE_WIDTH = 0.32
# 字幕文本中字符高度重复（CJK 常用字、ASCII），按字符缓存宽度/权重/阅读单位，
# 避免在 wrap_text / display_width / spoken_weight 的热循环里反复调用 unicodedata。
_WIDTH_CACHE: dict[str, float] = {}
_WEIGHT_CACHE: dict[str, float] = {}
_READING_CACHE: dict[str, float] = {}
_CACHE_LIMIT = 16384


_WS_RUN_RE = re.compile(r"\s+")


def normalize_whitespace(text: object) -> str:
    return _WS_RUN_RE.sub(" ", str(text)).strip()


def _compute_char_width(ch: str) -> float:
    if ch == "\t":
        return 0.5
    if unicodedata.combining(ch):
        return 0.0
    if ch.isspace():
        return _SPACE_WIDTH
    if unicodedata.east_asian_width(ch) in ("W", "F"):
        return 1.0
    if ch.isascii():
        return 0.55 if ch.isalnum() else 0.35
    if ch.isalnum():
        return 0.55
    return 0.4


def char_width(ch: str) -> float:
    if not ch:
        return 0.0
    cached = _WIDTH_CACHE.get(ch)
    if cached is not None:
        return cached
    width = _compute_char_width(ch)
    if len(_WIDTH_CACHE) < _CACHE_LIMIT:
        _WIDTH_CACHE[ch] = width
    return width


def display_width(text: str) -> float:
    cache = _WIDTH_CACHE
    total = 0.0
    for ch in text:
        width = cache.get(ch)
        if width is None:
            width = char_width(ch)
        total += width
    return total


def _split_long_token(token: str, max_units: float) -> list[str]:
    parts: list[str] = []
    cur = ""
    cur_w = 0.0
    for ch in token:
        cw = char_width(ch)
        if cur and cur_w + cw > max_units + 1e-9:
            parts.append(cur)
            cur, cur_w = "", 0.0
        cur += ch
        cur_w += cw
    if cur:
        parts.append(cur)
    return parts


def _line_source_spans(source: str, lines: list[str]) -> list[tuple[int, int]]:
    """按 wrap_text 的输出顺序标出每一行对应原文的 [起, 止) 位置（保留被换行吞掉的空格）。"""
    spans: list[tuple[int, int]] = []
    pos = 0
    n = len(source)
    for line in lines:
        while pos < n and source[pos].isspace():
            pos += 1
        start = pos
        for ch in line:
            if ch.isspace():
                while pos < n and source[pos].isspace():
                    pos += 1
                continue
            if pos < n and source[pos] == ch:
                pos += 1
                continue
            found = source.find(ch, pos)
            if found < 0:
                return []
            pos = found + 1
        spans.append((start, pos))
    return spans


def wrap_text(text: str, max_units: int) -> list[str]:
    """按显示宽度换行。

    中文按 1、英文按约 0.55 的宽度估算；英文单词尽量不拆开；
    行首标点通过把前一个字一起带到下一行来避免；保留所有原文字符（空白除外）。
    返回全部行，不截断；调用方决定是否最多两行。
    """
    if max_units < 1:
        raise ValueError("max_units 必须 >= 1")
    s = normalize_whitespace(text)
    if not s:
        return []
    # 常见情况：整段文字一行就放得下，无需正则分词与逐词试排。
    if display_width(s) <= max_units + 1e-9:
        return [s]
    lines: list[str] = []
    cur: list[str] = []
    cur_w = 0.0
    pending_space = False

    for tok in _TOKEN_RE.findall(s):
        if tok.isspace():
            if cur:
                pending_space = True
            continue
        tw = display_width(tok)
        space_w = _SPACE_WIDTH if pending_space and cur else 0.0
        if cur and cur_w + space_w + tw > max_units + 1e-9:
            if all(c in _NO_LINE_START for c in tok):
                # 尝试把前一个词/字带到下一行，避免标点落单且不超宽。
                carry: list[str] = []
                while cur and cur_w + space_w + tw > max_units + 1e-9:
                    last = cur.pop()
                    cur_w -= display_width(last)
                    carry.insert(0, last)
                if cur:
                    line = "".join(cur).strip()
                    if line:
                        lines.append(line)
                    cur, cur_w = [], 0.0
                carry_text = "".join(carry).strip()
                carry_w = display_width(carry_text)
                if carry_text and carry_w + tw > max_units + 1e-9:
                    # 被带下来的整个长单词加上标点仍超宽：只能拆开这个词，
                    # 把尽量短的后缀和标点放在下一行，其余部分留在上一行。
                    suffix = ""
                    for cut in range(len(carry_text) - 1, -1, -1):
                        candidate = carry_text[cut:].strip()
                        candidate_w = display_width(candidate)
                        if candidate_w > 1e-9 and candidate_w + tw <= max_units + 1e-9:
                            suffix = candidate
                            prefix = carry_text[:cut].rstrip()
                            if prefix:
                                lines.append(prefix)
                            carry_text = suffix
                            carry_w = display_width(suffix)
                            break
                cur = list(carry_text)
                cur_w = carry_w
                cur.append(tok)
                cur_w += tw
                pending_space = False
                continue
            line = "".join(cur).strip()
            if line:
                lines.append(line)
            cur, cur_w = [], 0.0
            pending_space = False

        if not cur and tw > max_units + 1e-9:
            parts = _split_long_token(tok, max_units)
            for idx, part in enumerate(parts):
                if idx > 0:
                    if cur:
                        lines.append("".join(cur).strip())
                    cur, cur_w = [], 0.0
                cur.append(part)
                cur_w = display_width(part)
            pending_space = False
            continue

        if pending_space and cur:
            cur.append(" ")
            cur_w += _SPACE_WIDTH
        pending_space = False
        cur.append(tok)
        cur_w += tw

    if cur:
        line = "".join(cur).strip()
        if line:
            lines.append(line)
    return lines


def _is_delimiter_boundary(text: str, i: int) -> bool:
    ch = text[i]
    if ch not in _CLAUSE_DELIMS:
        return False
    prev = text[i - 1] if i > 0 else ""
    nxt = text[i + 1] if i + 1 < len(text) else ""
    if ch in ",." and prev.isdigit() and nxt.isdigit():
        return False
    if ch == ":" and prev.isdigit() and nxt.isdigit():
        return False
    if ch == ":" and text.startswith("//", i + 1):
        return False
    if ch == ".":
        # 句点只在后面是空白 / 结尾 / 引号括回时才当停顿；
        # example.com、文件后缀等不切。
        if not (i + 1 == len(text) or text[i + 1].isspace() or text[i + 1] in _CLOSERS):
            return False
    return True


def split_clauses(text: str) -> list[str]:
    """在标点后切成语义小块；数字里的 . , : 与 URL 的 :// 不切。"""
    s = normalize_whitespace(text)
    if not s:
        return []
    parts: list[str] = []
    start = 0
    i = 0
    n = len(s)
    delims = _CLAUSE_DELIMS
    closers = _CLOSERS
    while i < n:
        ch = s[i]
        if ch not in delims:
            i += 1
            continue
        # 内联 _is_delimiter_boundary：热循环里避免逐字符函数调用
        prev = s[i - 1] if i > 0 else ""
        nxt = s[i + 1] if i + 1 < n else ""
        if ch in ",." and prev.isdigit() and nxt.isdigit():
            i += 1
            continue
        if ch == ":":
            if prev.isdigit() and nxt.isdigit():
                i += 1
                continue
            if s.startswith("//", i + 1):
                i += 1
                continue
        if ch == "." and not (i + 1 == n or nxt.isspace() or nxt in closers):
            i += 1
            continue
        j = i + 1
        while j < n and (s[j] in delims or s[j] in closers):
            j += 1
        part = s[start:j].strip()
        if part:
            parts.append(part)
        start = j
        while start < n and s[start].isspace():
            start += 1
        i = start
    tail = s[start:].strip()
    if tail:
        parts.append(tail)
    return parts


def smart_join(left: str, right: str) -> str:
    """把相邻语义块接回一个段落：中文标点后不加空格，英文句点后可读添加空格。"""
    left = left.strip()
    right = right.strip()
    if not left:
        return right
    if not right:
        return left
    if left[-1] in _NO_SPACE_AFTER:
        # 中文句号 / 逗号后接英文时补一个空格，接中文时不加。
        if right[0].isascii() and right[0].isalnum():
            return left + " " + right
        return left + right
    if right[0] in _NO_LINE_START:
        return left + right
    return left + " " + right


def unwrap_wrapped_lines(text: str) -> str:
    """把 wrap_text 产生的多行文本接回一个段落。

    中文换行不加空格；英文单词之间在换行处原本有空格，需要补回。
    """
    lines = [part for part in text.split("\n") if part]
    if not lines:
        return ""
    out = lines[0]
    for nxt in lines[1:]:
        a, b = out[-1], nxt[0]
        ascii_break = (
            a.isascii()
            and (a.isalnum() or a in ",.;:!?\"')]}>")
            and b.isascii()
            and not b.isspace()
        )
        out = out + (" " if ascii_break else "") + nxt
    return out


def _compute_char_weight(ch: str) -> float:
    if ch.isspace():
        return 0.05
    if unicodedata.category(ch)[0] in ("P", "S"):
        return 0.1
    if unicodedata.east_asian_width(ch) in ("W", "F"):
        return 1.0
    if ch.isalnum():
        return 0.3
    return 0.1


def spoken_weight(text: str) -> float:
    """口播权重：CJK 字符 1，其他字母/数字约 0.3，空白与标点占少量。"""
    cache = _WEIGHT_CACHE
    w = 0.0
    for ch in text:
        weight = cache.get(ch)
        if weight is None:
            weight = _compute_char_weight(ch)
            if len(_WEIGHT_CACHE) < _CACHE_LIMIT:
                cache[ch] = weight
        w += weight
    return max(w, 0.1)


def reading_units(text: str) -> float:
    """阅读速度单位：CJK 字符计 1，拉丁字母/数字计 0.5，空白与标点不计。"""
    cache = _READING_CACHE
    total = 0.0
    for ch in text:
        unit = cache.get(ch)
        if unit is None:
            if ch.isspace():
                unit = 0.0
            elif ch.isascii():
                unit = 0.5 if ch.isalnum() else 0.0
            elif ch.isalnum() and unicodedata.east_asian_width(ch) in ("W", "F"):
                unit = 1.0
            else:
                unit = 0.0
            if len(_READING_CACHE) < _CACHE_LIMIT:
                cache[ch] = unit
        total += unit
    return total


def _join_separator(left: str, right: str) -> str:
    """smart_join 会插入的分隔符：空串或单个空格。"""
    if left[-1] in _NO_SPACE_AFTER:
        return " " if right[0].isascii() and right[0].isalnum() else ""
    if right[0] in _NO_LINE_START:
        return ""
    return " "


def layout_text_blocks(
    text: str, max_line_units: int, max_lines: int = 2, *, merge_short: bool = True
) -> list[TextBlock]:
    """把整片文本切成可直接显示的块：每条 ≤ max_lines 行，每行 ≤ max_line_units 宽度。

    优先在标点后分界；短句可以合并到同一条（仍 ≤ max_lines）；超长句按行分组。
    """
    if max_line_units < 1 or max_lines < 1:
        raise ValueError("布局参数必须为正数")
    blocks: list[TextBlock] = []
    current: str | None = None
    current_lines: list[str] = []
    current_width = 0.0

    def flush_current() -> None:
        nonlocal current, current_lines, current_width
        if current is not None:
            if current_lines:
                blocks.append(TextBlock(
                    text="\n".join(current_lines),
                    weight=spoken_weight(current),
                    raw_text=current,
                ))
            current = None
            current_lines = []
            current_width = 0.0

    for clause in split_clauses(text):
        lines = wrap_text(clause, max_line_units)
        if len(lines) <= max_lines:
            if not merge_short:
                if lines:
                    blocks.append(TextBlock(text="\n".join(lines), weight=spoken_weight(clause), raw_text=clause))
                continue
            if current is None:
                current = clause
                current_lines = lines
                current_width = display_width(clause)
                continue
            clause_width = display_width(clause)
            sep = _join_separator(current, clause)
            sep_width = _SPACE_WIDTH if sep else 0.0
            # 快速路径：两段拼起来总宽度仍不超过一行，无需再走一遍正则分词换行。
            if len(current_lines) == 1 and current_width + sep_width + clause_width <= max_line_units + 1e-9:
                candidate = current + sep + clause
                current = candidate
                current_lines = [candidate]
                current_width += sep_width + clause_width
                continue
            candidate = current + sep + clause
            merged_lines = wrap_text(candidate, max_line_units)
            if len(merged_lines) <= max_lines:
                current = candidate
                current_lines = merged_lines
                current_width += sep_width + clause_width
            else:
                flush_current()
                current = clause
                current_lines = lines
                current_width = clause_width
            continue
        # 单句本身就超长：先结束当前条，再把换行结果按 max_lines 分组。
        flush_current()
        spans = _line_source_spans(clause, lines)
        for start in range(0, len(lines), max_lines):
            piece = lines[start : start + max_lines]
            if piece:
                if len(spans) == len(lines):
                    raw = clause[spans[start][0] : spans[start + len(piece) - 1][1]].strip()
                else:
                    raw = " ".join(piece)
                blocks.append(TextBlock(text="\n".join(piece), weight=spoken_weight(raw), raw_text=raw))
    flush_current()
    return blocks


def format_srt_time(ms: int) -> str:
    if not isinstance(ms, int) or isinstance(ms, bool) or ms < 0:
        raise ValueError("SRT 时间必须是非负整数毫秒")
    hours, rest = divmod(ms, 3_600_000)
    minutes, rest = divmod(rest, 60_000)
    seconds, millis = divmod(rest, 1000)
    return f"{hours:02d}:{minutes:02d}:{seconds:02d},{millis:03d}"


def build_srt(cues: list[Cue]) -> str:
    """标准 UTF-8 SRT 文本；不允许空文本、负时长或时间重叠。"""
    entries: list[str] = []
    prev_end = -1
    number = 0
    for cue in cues:
        if cue.end_ms <= cue.start_ms or cue.start_ms < 0:
            raise ValueError("字幕开始 / 结束时间不合法")
        if cue.start_ms < prev_end:
            raise ValueError("字幕时间发生重叠")
        text = cue.text.replace("\r\n", "\n").replace("\r", "\n").strip("\n")
        if not text.strip():
            raise ValueError("字幕文本不能为空")
        number += 1
        entries.append(
            f"{number}\n{format_srt_time(cue.start_ms)} --> {format_srt_time(cue.end_ms)}\n{text}\n"
        )
        prev_end = cue.end_ms
    return "\n".join(entries) if entries else ""


def build_plain_text(parts: list[str]) -> str:
    kept = [normalize_whitespace(p) for p in parts if normalize_whitespace(p)]
    return "\n".join(kept) + ("\n" if kept else "")
