"""多种字幕格式导出与 ASS/SSA 样式模板（纯标准库）。"""

from __future__ import annotations

import html
import json
import os
import re
import uuid
from dataclasses import dataclass
from pathlib import Path

from .subtitles import Cue, build_srt
from .subtitle_edit import SubtitleEditError, validate_cues


@dataclass(frozen=True)
class SubtitleStyle:
    template_id: str
    label: str
    description: str
    font_name: str = "Microsoft YaHei"
    font_size: int = 54
    primary_color: str = "#FFFFFF"
    outline_color: str = "#000000"
    back_color: str = "#000000"
    bold: bool = True
    outline: int = 3
    shadow: int = 1
    alignment: int = 2
    margin_l: int = 80
    margin_r: int = 80
    margin_v: int = 52
    play_res_x: int = 1920
    play_res_y: int = 1080


STYLE_TEMPLATES: tuple[SubtitleStyle, ...] = (
    SubtitleStyle(
        "classic", "经典白字黑边", "白字 + 黑色描边与轻阴影，适合大多数视频与教程。",
        font_size=54, primary_color="#FFFFFF", outline_color="#000000", bold=True,
        outline=3, shadow=1, margin_v=52,
    ),
    SubtitleStyle(
        "short_video", "短视频醒目黄字", "大号加粗黄字、粗描边与阴影，适合竖屏短视频。",
        font_size=70, primary_color="#FFE45C", outline_color="#15110A", bold=True,
        outline=5, shadow=2, margin_v=118, margin_l=90, margin_r=90,
    ),
    SubtitleStyle(
        "cinema", "电影柔和白字", "偏暖白色、细描边无阴影，观感更克制。",
        font_size=48, primary_color="#F3F1E8", outline_color="#161616", bold=False,
        outline=2, shadow=0, margin_v=46, margin_l=100, margin_r=100,
    ),
    SubtitleStyle(
        "minimal", "简约细边字幕", "小字号细描边，适合信息密集或画面已经较亮的素材。",
        font_size=44, primary_color="#FFFFFF", outline_color="#111111", bold=False,
        outline=2, shadow=0, margin_v=40, margin_l=60, margin_r=60,
    ),
)
STYLE_BY_ID: dict[str, SubtitleStyle] = {s.template_id: s for s in STYLE_TEMPLATES}

EXPORT_FORMATS: tuple[tuple[str, str, str], ...] = (
    ("srt", "SRT 字幕 (*.srt)", ".srt"),
    ("vtt", "WebVTT 网页字幕 (*.vtt)", ".vtt"),
    ("ass", "ASS 高级字幕 (*.ass)", ".ass"),
    ("ssa", "SSA 字幕 (*.ssa)", ".ssa"),
    ("lrc", "LRC 时间标签 / 歌词 (*.lrc)", ".lrc"),
    ("json", "JSON 结构化数据 (*.json)", ".json"),
)

IMPORT_SUFFIXES: tuple[str, ...] = (".srt", ".vtt", ".ass", ".ssa", ".lrc", ".json")

_VTT_TAG_RE = re.compile(r"<[^>]*>")
_WEB_TIMESTAMP_RE = re.compile(r"^(?:(\d+):)?(\d{1,2}):(\d{2})(?:[.,](\d{1,3}))?$")
_ASS_TIMESTAMP_RE = re.compile(r"^(\d+):(\d{1,2}):(\d{1,2})[.:](\d{1,3})$")
_ASS_ESCAPE_RE = re.compile(r"\\(.)|(?<!\\)\{[^}]*\}", re.DOTALL)
_ASS_ESCAPE_MAP = {"N": "\n", "n": "\n", "h": " "}
_LRC_OFFSET_RE = re.compile(r"\[offset\s*:\s*([+-]?\d+)\]", re.IGNORECASE)
_LRC_TAG_RE = re.compile(r"\[(\d{1,3}):(\d{1,2})(?:[.:](\d{1,3}))?\]")
_LRC_INLINE_TAG_RE = re.compile(r"<\d{1,3}:\d{1,2}(?:[.:]\d{1,3})?>")
_NON_DIGIT_RE = re.compile(r"\D")


def _color_to_ass(hex_color: str) -> str:
    value = str(hex_color).strip().lstrip("#")
    if len(value) != 6:
        raise ValueError(f"颜色格式应为 #RRGGBB：{hex_color}")
    rr, gg, bb = value[0:2], value[2:4], value[4:6]
    return f"&H00{bb}{gg}{rr}".upper().replace("&H00", "&H00", 1)


def _centiseconds(ms: int) -> int:
    return max(0, int(round(ms / 10.0)))


def format_vtt_time(ms: int) -> str:
    if ms < 0:
        raise ValueError("WebVTT 时间不能为负")
    hours, rem = divmod(int(ms), 3_600_000)
    minutes, rem = divmod(rem, 60_000)
    seconds, millis = divmod(rem, 1000)
    return f"{hours:02d}:{minutes:02d}:{seconds:02d}.{millis:03d}"


def build_vtt(cues: list[Cue]) -> str:
    validate_cues(cues)
    lines = ["WEBVTT", ""]
    for index, cue in enumerate(cues, start=1):
        text = html.escape(cue.text, quote=False)
        lines.extend([
            str(index),
            f"{format_vtt_time(cue.start_ms)} --> {format_vtt_time(cue.end_ms)}",
            text,
            "",
        ])
    return "\n".join(lines)


def _ass_time(ms: int) -> str:
    cs = _centiseconds(ms)
    total_seconds, centis = divmod(cs, 100)
    hours, rem = divmod(total_seconds, 3600)
    minutes, seconds = divmod(rem, 60)
    return f"{hours}:{minutes:02d}:{seconds:02d}.{centis:02d}"


def _ass_escape(text: str) -> str:
    return (
        str(text).replace("\\", "\\\\").replace("{", "\\{").replace("}", "\\}")
        .replace("\r\n", "\n").replace("\r", "\n").replace("\n", "\\N")
    )


def _style_lines(style: SubtitleStyle, *, legacy: bool) -> tuple[list[str], str]:
    primary = _color_to_ass(style.primary_color)
    outline = _color_to_ass(style.outline_color)
    back = _color_to_ass(style.back_color)
    # ASS/SSA 的 BackColour 高两位表示透明度，使用半透明柔和阴影。
    back_shadow = "&H80000000" if style.back_color.upper() == "#000000" else back
    bold = -1 if style.bold else 0
    if legacy:
        header = [
            "[V4 Styles]",
            "Format: Name, Fontname, Fontsize, PrimaryColour, SecondaryColour, TertiaryColour, BackColour, Bold, Italic, BorderStyle, Outline, Shadow, Alignment, MarginL, MarginR, MarginV, AlphaLevel, Encoding",
            f"Style: Default,{style.font_name},{style.font_size},{primary},&H000000FF,{outline},{back_shadow},{bold},0,1,{style.outline},{style.shadow},{style.alignment},{style.margin_l},{style.margin_r},{style.margin_v},0,1",
        ]
        return header, "Marked, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text"
    header = [
        "[V4+ Styles]",
        "Format: Name, Fontname, Fontsize, PrimaryColour, SecondaryColour, OutlineColour, BackColour, Bold, Italic, Underline, StrikeOut, ScaleX, ScaleY, Spacing, Angle, BorderStyle, Outline, Shadow, Alignment, MarginL, MarginR, MarginV, Encoding",
        f"Style: Default,{style.font_name},{style.font_size},{primary},&H000000FF,{outline},{back_shadow},{bold},0,0,0,100,100,0,0,1,{style.outline},{style.shadow},{style.alignment},{style.margin_l},{style.margin_r},{style.margin_v},1",
    ]
    return header, "Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text"


def _build_ass_like(cues: list[Cue], style: SubtitleStyle, *, title: str, legacy: bool) -> str:
    validate_cues(cues)
    style_block, event_format = _style_lines(style, legacy=legacy)
    lines = [
        "[Script Info]",
        "; Script generated by FrameVoice",
        f"Title: {title or 'FrameVoice Subtitle'}",
        f"ScriptType: {'v4.00' if legacy else 'v4.00+'}",
        "WrapStyle: 0",
        f"PlayResX: {style.play_res_x}",
        f"PlayResY: {style.play_res_y}",
        "ScaledBorderAndShadow: yes" if not legacy else "ScaledBorderAndShadow: no",
        "",
        *style_block,
        "",
        "[Events]",
        f"Format: {event_format}",
    ]
    for cue in cues:
        prefix = "Dialogue: Marked=0," if legacy else "Dialogue: 0,"
        lines.append(
            f"{prefix}{_ass_time(cue.start_ms)},{_ass_time(cue.end_ms)},Default,,0,0,0,,{_ass_escape(cue.text)}"
        )
    return "\n".join(lines) + "\n"


def build_ass(cues: list[Cue], style: SubtitleStyle | str = "classic", *, title: str = "") -> str:
    if isinstance(style, str):
        style = STYLE_BY_ID.get(style)
        if style is None:
            raise SubtitleEditError(f"未知的 ASS 样式模板：{style}")
    return _build_ass_like(cues, style, title=title, legacy=False)


def build_ssa(cues: list[Cue], style: SubtitleStyle | str = "classic", *, title: str = "") -> str:
    if isinstance(style, str):
        style = STYLE_BY_ID.get(style)
        if style is None:
            raise SubtitleEditError(f"未知的 SSA 样式模板：{style}")
    return _build_ass_like(cues, style, title=title, legacy=True)


def build_lrc(cues: list[Cue], *, title: str = "") -> str:
    validate_cues(cues)
    lines = ["[by:FrameVoice]"]
    if title:
        lines.insert(0, f"[ti:{title}]")
    for cue in cues:
        cs = _centiseconds(cue.start_ms)
        minutes, rem = divmod(cs, 6000)
        seconds, centis = divmod(rem, 100)
        text = " ".join(cue.text.splitlines()).strip()
        lines.append(f"[{minutes:02d}:{seconds:02d}.{centis:02d}]{text}")
    return "\n".join(lines) + "\n"


def build_json(cues: list[Cue], *, title: str = "", style_id: str = "") -> str:
    validate_cues(cues)
    payload = {
        "format": "framevoice-subtitles-v1",
        "title": title,
        "style_template": style_id,
        "cues": [
            {
                "index": i,
                "start_ms": c.start_ms,
                "end_ms": c.end_ms,
                "start": format_vtt_time(c.start_ms),
                "end": format_vtt_time(c.end_ms),
                "text": c.text,
            }
            for i, c in enumerate(cues, start=1)
        ],
    }
    return json.dumps(payload, ensure_ascii=False, indent=2) + "\n"


def _clock_parts_to_ms(hours: int, minutes: int, seconds: int, fraction: str) -> int:
    digits = _NON_DIGIT_RE.sub("", fraction or "")[:3].ljust(3, "0")
    return ((int(hours) * 60 + int(minutes)) * 60 + int(seconds)) * 1000 + int(digits or 0)


def _parse_web_timestamp(raw: str) -> int:
    stripped = raw.strip()
    token = stripped.split()[0] if stripped else ""
    match = _WEB_TIMESTAMP_RE.match(token)
    if not match:
        raise SubtitleEditError(f"无效的时间码：{raw.strip()[:60]}")
    hours = int(match.group(1) or 0)
    return _clock_parts_to_ms(hours, int(match.group(2)), int(match.group(3)), match.group(4) or "0")


def _validate_imported(cues: list[Cue]) -> list[Cue]:
    if not cues:
        raise SubtitleEditError("字幕文件中没有可导入的字幕条目")
    cues.sort(key=lambda cue: (cue.start_ms, cue.end_ms))
    validate_cues(cues)
    return cues


def parse_vtt(text: str) -> list[Cue]:
    """解析 WebVTT：支持可选 cue id、时间设置、HTML 实体与基础标签清理。"""
    normalized = str(text).lstrip("\ufeff").replace("\r\n", "\n").replace("\r", "\n")
    if not normalized.lstrip().startswith("WEBVTT"):
        raise SubtitleEditError("不是有效的 WebVTT 字幕文件")
    blocks = re.split(r"\n[ \t]*\n+", normalized.strip())
    cues: list[Cue] = []
    for block in blocks[1:]:
        lines = block.split("\n")
        if not lines or lines[0].strip().startswith(("NOTE", "STYLE", "REGION")):
            continue
        timing_idx = next((i for i, line in enumerate(lines) if "-->" in line), -1)
        if timing_idx < 0:
            continue
        left, right = lines[timing_idx].split("-->", 1)
        start = _parse_web_timestamp(left)
        end = _parse_web_timestamp(right)
        body_lines = lines[timing_idx + 1 :]
        cleaned: list[str] = []
        for line in body_lines:
            plain = _VTT_TAG_RE.sub("", line)
            if "&" in plain:
                plain = html.unescape(plain)
            plain = plain.strip()
            if plain:
                cleaned.append(plain)
        body = "\n".join(cleaned)
        if not body:
            continue
        cues.append(Cue(start, end, body))
    return _validate_imported(cues)


def _parse_ass_timestamp(raw: str) -> int:
    match = _ASS_TIMESTAMP_RE.match(raw.strip())
    if not match:
        raise SubtitleEditError(f"无效的 ASS/SSA 时间码：{raw.strip()[:60]}")
    fraction = match.group(4)
    # ASS/SSA 标准精度是百分之一秒；也接受毫秒以便处理非标准文件。
    if len(fraction) == 2:
        fraction = fraction + "0"
    elif len(fraction) == 1:
        fraction = fraction + "00"
    return _clock_parts_to_ms(int(match.group(1)), int(match.group(2)), int(match.group(3)), fraction)


def _unescape_ass_repl(match: re.Match) -> str:
    ch = match.group(1)
    if ch is None:
        return ""
    return _ASS_ESCAPE_MAP.get(ch, ch)


def _unescape_ass_text(raw: str) -> str:
    if "\\" not in raw and "{" not in raw:
        return raw.strip("\n")
    return _ASS_ESCAPE_RE.sub(_unescape_ass_repl, raw).strip("\n")


def parse_ass(text: str, *, legacy: bool = False) -> list[Cue]:
    """解析 ASS/SSA 的 Events 段；读取 Format 列顺序并保留基础换行转义。"""
    normalized = str(text).lstrip("\ufeff").replace("\r\n", "\n").replace("\r", "\n")
    section = ""
    columns = ["layer", "start", "end", "style", "name", "marginl", "marginr", "marginv", "effect", "text"] if not legacy else ["marked", "start", "end", "style", "name", "marginl", "marginr", "marginv", "effect", "text"]
    cues: list[Cue] = []
    for raw_line in normalized.split("\n"):
        line = raw_line.strip()
        if not line or line.startswith((";", "!:")):
            continue
        if line.startswith("[") and line.endswith("]"):
            section = line[1:-1].strip().lower()
            continue
        if section != "events":
            continue
        if line.lower().startswith("format:"):
            columns = [part.strip().lower() for part in line.split(":", 1)[1].split(",")]
            continue
        if not line.lower().startswith("dialogue:"):
            continue
        payload = line.split(":", 1)[1].lstrip()
        fields = payload.split(",", max(0, len(columns) - 1))
        if len(fields) != len(columns):
            continue
        record = dict(zip(columns, fields))
        try:
            start = _parse_ass_timestamp(record["start"])
            end = _parse_ass_timestamp(record["end"])
        except (KeyError, SubtitleEditError):
            continue
        body = _unescape_ass_text(record.get("text", ""))
        if body.strip():
            cues.append(Cue(start, end, body))
    return _validate_imported(cues)


def parse_lrc(text: str) -> list[Cue]:
    """解析 LRC 时间标签；重复时间行合并为双语/多行字幕，结束时间取下一条开始。"""
    normalized = str(text).lstrip("\ufeff").replace("\r\n", "\n").replace("\r", "\n")
    offset_ms = 0
    offset_match = _LRC_OFFSET_RE.search(normalized)
    if offset_match:
        offset_ms = int(offset_match.group(1))
    tag_re = _LRC_TAG_RE
    collected: dict[int, list[str]] = {}
    for raw_line in normalized.split("\n"):
        line = raw_line.strip()
        if not line:
            continue
        matches = list(tag_re.finditer(line))
        if not matches or matches[0].start() != 0:
            continue
        text_part = tag_re.sub("", line)
        text_part = _LRC_INLINE_TAG_RE.sub("", text_part).strip()
        if not text_part:
            continue
        for match in matches:
            ms = _clock_parts_to_ms(0, int(match.group(1)), int(match.group(2)), match.group(3) or "0")
            ms = max(0, ms + offset_ms)
            bucket = collected.setdefault(ms, [])
            if text_part not in bucket:
                bucket.append(text_part)
    if not collected:
        raise SubtitleEditError("字幕文件中没有可导入的字幕条目")
    ordered = sorted(collected.items())
    cues: list[Cue] = []
    for i, (start, lines) in enumerate(ordered):
        end = ordered[i + 1][0] if i + 1 < len(ordered) else start + 3000
        if end <= start:
            continue
        cues.append(Cue(start, end, "\n".join(lines)))
    return _validate_imported(cues)


def parse_json_subtitles(text: str) -> list[Cue]:
    """导入 FrameVoice JSON 或通用 cues 数组；时间支持毫秒整数或时钟字符串。"""
    try:
        payload = json.loads(str(text).lstrip("\ufeff"))
    except (TypeError, ValueError, json.JSONDecodeError) as exc:
        raise SubtitleEditError(f"JSON 字幕解析失败：{exc}") from exc
    raw_cues = payload.get("cues") if isinstance(payload, dict) else payload
    if not isinstance(raw_cues, list):
        raise SubtitleEditError("JSON 字幕缺少 cues 数组")
    cues: list[Cue] = []
    for idx, item in enumerate(raw_cues, start=1):
        if not isinstance(item, dict):
            raise SubtitleEditError(f"第 {idx} 条 JSON 字幕格式无效")
        text_value = item.get("text")
        if not isinstance(text_value, str) or not text_value.strip():
            raise SubtitleEditError(f"第 {idx} 条 JSON 字幕文本为空")
        try:
            if "start_ms" in item and "end_ms" in item:
                start, end = int(item["start_ms"]), int(item["end_ms"])
            else:
                start = _parse_web_timestamp(str(item["start"]))
                end = _parse_web_timestamp(str(item["end"]))
        except (KeyError, TypeError, ValueError, SubtitleEditError) as exc:
            raise SubtitleEditError(f"第 {idx} 条 JSON 字幕时间格式无效") from exc
        cues.append(Cue(start, end, text_value))
    return _validate_imported(cues)


def parse_subtitle_text(text: str, fmt: str) -> list[Cue]:
    """按明确格式从文本导入字幕。"""
    kind = str(fmt).lower().lstrip(".")
    if kind == "srt":
        from .subtitle_edit import parse_srt

        cues = parse_srt(text)
        return _validate_imported(cues)
    if kind == "vtt":
        return parse_vtt(text)
    if kind == "ass":
        return parse_ass(text, legacy=False)
    if kind == "ssa":
        return parse_ass(text, legacy=True)
    if kind == "lrc":
        return parse_lrc(text)
    if kind == "json":
        return parse_json_subtitles(text)
    raise SubtitleEditError(f"不支持的字幕导入格式：{kind}")


def load_subtitle_file(path: str | os.PathLike) -> list[Cue]:
    """根据扩展名导入 SRT、VTT、ASS/SSA、LRC 或 FrameVoice JSON 字幕。"""
    source = Path(path)
    suffix = source.suffix.lower()
    if suffix not in IMPORT_SUFFIXES:
        raise SubtitleEditError(f"不支持的字幕导入格式：{suffix or '无扩展名'}")
    try:
        payload = source.read_text(encoding="utf-8-sig")
    except (OSError, UnicodeError) as exc:
        raise SubtitleEditError(f"读取字幕文件失败：{exc}") from exc
    return parse_subtitle_text(payload, suffix.lstrip("."))


def render_format(
    cues: list[Cue], fmt: str, *, title: str = "", style_id: str = "classic"
) -> str:
    fmt = str(fmt).lower()
    if fmt == "srt":
        validate_cues(cues)
        return build_srt(cues)
    if fmt == "vtt":
        return build_vtt(cues)
    if fmt == "ass":
        return build_ass(cues, style_id, title=title)
    if fmt == "ssa":
        return build_ssa(cues, style_id, title=title)
    if fmt == "lrc":
        return build_lrc(cues, title=title)
    if fmt == "json":
        return build_json(cues, title=title, style_id=style_id)
    raise SubtitleEditError(f"不支持的导出格式：{fmt}")


def export_subtitle_file(
    path: str | os.PathLike, cues: list[Cue], fmt: str, *, title: str = "", style_id: str = "classic"
) -> Path:
    target = Path(path)
    payload = render_format(cues, fmt, title=title, style_id=style_id)
    target.parent.mkdir(parents=True, exist_ok=True)
    tmp = target.with_name(f".{target.name}.{uuid.uuid4().hex[:10]}.tmp")
    try:
        tmp.write_text(payload, encoding="utf-8", newline="\n")
        os.replace(tmp, target)
    finally:
        try:
            tmp.unlink(missing_ok=True)
        except OSError:
            pass
    return target
