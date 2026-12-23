"""轻量双语界面本地化：运行时切换中文 / English，不引入外部依赖。"""

from __future__ import annotations

import re
from typing import Any

UI_LANGUAGES: tuple[tuple[str, str], ...] = (
    ("zh-CN", "简体中文"),
    ("en", "English"),
)
_SUPPORTED = {code for code, _label in UI_LANGUAGES}
_language = "zh-CN"

# 显式 tr(zh, en) 会自动登记，供整棵控件树在运行时切换语言时反向查回源文。
EN_TRANSLATIONS: dict[str, str] = {}
_EN_TO_SOURCE: dict[str, str] = {}

_CORE_LABELS = {
    "经典白字黑边": "Classic white with outline",
    "短视频醒目黄字": "Bold yellow for short videos",
    "电影柔和白字": "Soft cinematic white",
    "简约细边字幕": "Minimal fine outline",
    "白字 + 黑色描边与轻阴影，适合大多数视频与教程。": "White text with a black outline and subtle shadow; suits most videos and tutorials.",
    "大号加粗黄字、粗描边与阴影，适合竖屏短视频。": "Large bold yellow text with a heavy outline and shadow; designed for vertical short videos.",
    "偏暖白色、细描边无阴影，观感更克制。": "Warm white text with a fine outline and no shadow; understated and cinematic.",
    "小字号细描边，适合信息密集或画面已经较亮的素材。": "Smaller text with a fine outline; suits information-dense or bright footage.",
    "SRT 字幕 (*.srt)": "SRT subtitles (*.srt)",
    "WebVTT 网页字幕 (*.vtt)": "WebVTT subtitles (*.vtt)",
    "ASS 高级字幕 (*.ass)": "ASS styled subtitles (*.ass)",
    "SSA 字幕 (*.ssa)": "SSA subtitles (*.ssa)",
    "LRC 时间标签 / 歌词 (*.lrc)": "LRC time tags / lyrics (*.lrc)",
    "JSON 结构化数据 (*.json)": "JSON structured data (*.json)",
    "时间格式应为 HH:MM:SS,mmm，例如 00:01:23,500": "Time format must be HH:MM:SS,mmm, for example 00:01:23,500",
    "该条字幕文本太短，无法拆分": "This subtitle is too short to split",
    "播放位置不在所选字幕的时间范围内，无法拆分": "The playhead is outside the selected subtitle and cannot be used to split it",
    "该条字幕文本太短，无法拆分成两条": "This subtitle is too short to split into two cues",
    "无法在该位置拆分字幕文本，请调整播放位置后重试": "Cannot split the subtitle text at this position; adjust the playhead and try again",
    "该条字幕时间范围太短，无法拆分": "This subtitle is too short in duration to split",
    "请在需要分裂的文字中间按 Enter；Shift+Enter 可换行": "Press Enter between characters where you want to split; use Shift+Enter for a line break",
    "拆分时间必须位于当前字幕的开始与结束之间": "The split time must be between the current subtitle's start and end",
    "字幕时间范围无效": "Invalid subtitle time range",
    "只能按时间顺序合并字幕": "Subtitles can only be merged in chronological order",
    "合并后的时间范围无效": "Merged time range is invalid",
    "合并后的字幕文本为空": "Merged subtitle text is empty",
    "播放位置已到视频末尾，无法插入新字幕": "The playhead is at the end of the video; no new subtitle can be inserted",
    "接口拒绝了这次请求：音频格式不受支持或请求字段有误。": "The endpoint rejected this request: unsupported audio format or invalid fields.",
    "API Key 无效或已失效，请到设置里检查。": "The API Key is invalid or expired; check it in Settings.",
    "账户余额不足，请充值后重试。": "Insufficient account balance; top up and try again.",
    "当前 API Key 没有调用该接口的权限。": "The current API Key does not have permission to use this endpoint.",
    "上传超时，未形成识别结果；可以稍后重试。": "Upload timed out before a recognition result was produced; try again later.",
    "音频片段超过接口大小限制。": "The audio chunk exceeds the endpoint size limit.",
    "请求参数不符合接口要求。": "The request parameters do not meet the endpoint requirements.",
    "账号并发达到上限，请稍后重试，或调低并发数。": "The account concurrency limit has been reached; try again later or reduce concurrency.",
    "服务繁忙，未形成识别结果，请稍后重试。": "The service is busy and produced no result; try again later.",
    "服务端故障或超时，本次结果不确定；不会自动重发，请确认后再重试。": "A server failure or timeout left this result uncertain; it will not be resent automatically. Confirm before retrying.",
    "服务端返回了未预期的错误，本次结果不确定；不会自动重发。": "The server returned an unexpected error, leaving this result uncertain; it will not be resent automatically.",
    "接口拒绝了这次请求，请检查音频与参数。": "The endpoint rejected this request; check the audio and parameters.",
    "接口返回了非成功状态，本次结果不确定。": "The endpoint returned a non-success status; this result is uncertain.",
    "无法连接 DeepSeek：请检查网络、代理或 TLS 配置。": "Could not connect to DeepSeek; check your network, proxy or TLS configuration.",
    "请求超时，本次结果不确定；不会自动重发，请确认后再重试。": "The request timed out and its result is uncertain; it will not be resent automatically. Confirm before retrying.",
    "网络请求中断，本次结果不确定；不会自动重发，请确认后再重试。": "The network request was interrupted and its result is uncertain; it will not be resent automatically. Confirm before retrying.",
    "接口返回了无法解析的内容，本次结果不确定；不会自动重发。": "The endpoint returned unreadable content and this result is uncertain; it will not be resent automatically.",
    "接口返回结构不符合预期（不是 JSON 对象），本次结果不确定。": "The endpoint response structure was invalid (not a JSON object); this result is uncertain.",
    "接口返回结构不符合预期（缺少 text / request_id / duration_ms），本次结果不确定。": "The endpoint response did not include text / request_id / duration_ms; this result is uncertain.",
    "尚未配置 DeepSeek API Key。": "No DeepSeek API Key is configured yet.",
    "任务不存在或已完成。": "The task does not exist or has already completed.",
    "源文件不存在或已移动，无法继续识别。": "The source file is missing or was moved, so recognition cannot continue.",
    "源文件在创建任务后已发生变化，旧的分片与识别结果已失效。请移除本任务并重新添加当前文件。": "The source file changed after this task was created, invalidating its old chunks and results. Remove this task and add the current file again.",
    "任务由不同版本的分片 / 对齐策略创建，检查点已失效。请移除本任务并重新添加文件。": "This task was created by a different chunking/alignment version, so its checkpoints are invalid. Remove it and add the file again.",
    "任务没有可用的分片检查点。": "The task has no usable chunk checkpoints.",
    "有片段结果不确定，需要你明确确认是否重试；重试可能再次计费。": "Some chunks have uncertain results and need explicit confirmation before retrying; a retry may be billed again.",
    "任务未全部完成，但未记录到明确错误。": "The task did not finish completely, but no clear error was recorded.",
    "还有片段未完成，不能生成字幕。": "Some chunks are still unfinished, so subtitles cannot be generated yet.",
    "字幕写入失败。": "Subtitle write failed.",
    "字幕已保存，但纯文本稿写入失败。": "Subtitles were saved, but writing the plain-text transcript failed.",
    "这个文件里没有可识别的音轨，无法生成字幕。": "No recognizable audio track was found in this file, so subtitles cannot be generated.",
    "无法确定音频时长。": "Could not determine the audio duration.",
    "找不到媒体文件：": "Media file not found: ",
    "媒体处理超时": "Media processing timed out",
    "音频能量分析超时": "Audio energy analysis timed out",
    "找不到源视频文件": "Source video file was not found",
    "输出文件不能覆盖源视频，请选择新的文件名": "The output cannot overwrite the source video; choose a new filename",
    "字幕文件中没有可导入的字幕条目": "The subtitle file contains no importable cues",
    "不是有效的 WebVTT 字幕文件": "Not a valid WebVTT subtitle file",
    "JSON 字幕缺少 cues 数组": "The JSON subtitle file is missing a cues array",
    "不支持的字幕导入格式：": "Unsupported subtitle import format: ",
    "不是有效的 FrameVoice 项目文件": "Not a valid FrameVoice project file",
}
for _source, _english in _CORE_LABELS.items():
    EN_TRANSLATIONS[_source] = _english
    _EN_TO_SOURCE.setdefault(_english, _source)


def normalize_language(value: object) -> str:
    raw = str(value or "").strip()
    if raw in _SUPPORTED:
        return raw
    low = raw.lower().replace("_", "-")
    if low.startswith("zh"):
        return "zh-CN"
    if low.startswith("en"):
        return "en"
    return "zh-CN"


def get_language() -> str:
    return _language


def set_language(value: object) -> str:
    global _language
    _language = normalize_language(value)
    return _language


def is_english() -> bool:
    return _language == "en"


def register_translation(source: str, english: str) -> None:
    EN_TRANSLATIONS[source] = english
    _EN_TO_SOURCE.setdefault(english, source)


def translate_known(source: str) -> str:
    """翻译完整静态文案；未知文案保持原样，避免误伤用户字幕或文件名。"""
    return EN_TRANSLATIONS.get(source, source) if is_english() else source


def tr(zh: str, en: str | None = None, **values: Any) -> str:
    """返回当前界面语言文案。显式 english 会自动登记以支持即时回切。"""
    if en is not None:
        register_translation(zh, en)
    template = (en if en is not None else EN_TRANSLATIONS.get(zh, zh)) if is_english() else zh
    return template.format(**values) if values else template


def localize_issue_message(issue: Any) -> str:
    """把核心层生成的质量检查消息映射为当前界面语言，保留数值参数。"""
    message = str(getattr(issue, "message", ""))
    if not is_english():
        return message
    code = str(getattr(issue, "code", ""))
    if code == "time_invalid":
        return "Invalid time range: end must be after start"
    if code == "overlap":
        return "Overlaps the previous subtitle"
    if code == "empty":
        return "Subtitle text is empty"
    patterns = {
        "too_short": (r"(\d+) ms.*?(\d+) ms", "Duration too short ({0} ms; recommended at least {1} ms)"),
        "too_long": (r"([\d.]+) 秒.*?([\d.]+) 秒", "Duration too long ({0} s; recommended max {1} s)"),
        "fast_reading": (r"([\d.]+) 字/秒.*?([\d.]+) 字/秒", "Reading speed too fast (about {0} units/s; recommended max {1})"),
        "too_many_lines": (r"超过 (\d+) 行.*?(\d+) 行", "Too many lines ({1}; maximum {0})"),
        "line_too_wide": (r"第 (\d+) 行过宽（([\d.]+)/([\d.]+)", "Line {0} is too wide ({1}/{2} units)"),
        "leading_punctuation": (r"第 (\d+) 行", "Line {0} starts with punctuation"),
    }
    spec = patterns.get(code)
    if spec is not None:
        match = re.search(spec[0], message)
        if match:
            return spec[1].format(*match.groups())
    return message


def localize_autofix_action(action: str) -> str:
    """翻译自动修复摘要，数值与类别由核心模块保持稳定。"""
    if not is_english():
        return action
    patterns = (
        (r"^删除空字幕 (\d+) 条$", "Removed {0} empty cues"),
        (r"^修复行首标点 (\d+) 处$", "Fixed leading punctuation in {0} places"),
        (r"^重新排版/拆行 (\d+) 条$", "Reflowed {0} cues"),
        (r"^修复时间重叠 (\d+) 处$", "Fixed {0} timing overlaps"),
        (r"^调整时长/阅读速度 (\d+) 条$", "Adjusted duration/reading speed for {0} cues"),
        (r"^拆分超长字幕 (\d+) 次$", "Split long cues {0} times"),
    )
    for pattern, english in patterns:
        match = re.match(pattern, action)
        if match:
            return english.format(*match.groups())
    return action


def localize_core_error(message: object) -> str:
    """转换字幕核心模块常见校验错误；未知错误保留原文，方便排障。"""
    text = str(message)
    if not is_english():
        return text
    known = EN_TRANSLATIONS.get(text)
    if known is not None:
        return known
    patterns = (
        (r"^第 (\d+) 条字幕格式不完整$", "Subtitle {0} is incomplete"),
        (r"^第 (\d+) 条字幕的时间行格式错误：(.+)$", "Subtitle {0} has an invalid timecode line: {1}"),
        (r"^第 (\d+) 条字幕文本为空$", "Subtitle {0} has empty text"),
        (r"^第 (\d+) 条字幕的结束时间必须晚于开始时间$", "Subtitle {0} end time must be later than its start time"),
        (r"^第 (\d+) 条字幕与上一条时间重叠$", "Subtitle {0} overlaps the previous subtitle"),
        (r"^第 (\d+) 条不是有效字幕对象$", "Subtitle {0} is not a valid cue object"),
        (r"^第 (\d+) 条时间必须是整数毫秒$", "Subtitle {0} timing must use integer milliseconds"),
        (r"^第 (\d+) 条开始时间不能为负数$", "Subtitle {0} start time cannot be negative"),
        (r"^第 (\d+) 条结束时间必须晚于开始时间$", "Subtitle {0} end time must be later than start time"),
        (r"^第 (\d+) 条字幕文本不能为空$", "Subtitle {0} text cannot be empty"),
        (r"^第 (\d+) 条开始时间 (.+) 早于上一条结束时间 (.+)$", "Subtitle {0} start time {1} is earlier than the previous end time {2}"),
        (r"^未知的 ASS 样式模板：(.+)$", "Unknown ASS style template: {0}"),
        (r"^未知的 SSA 样式模板：(.+)$", "Unknown SSA style template: {0}"),
        (r"^不支持的导出格式：(.+)$", "Unsupported export format: {0}"),
        (r"^无效的时间码：(.+)$", "Invalid timecode: {0}"),
        (r"^无效的 ASS/SSA 时间码：(.+)$", "Invalid ASS/SSA timecode: {0}"),
        (r"^JSON 字幕解析失败：(.+)$", "Could not parse JSON subtitles: {0}"),
        (r"^第 (\d+) 条 JSON 字幕格式无效$", "JSON subtitle {0} has an invalid structure"),
        (r"^第 (\d+) 条 JSON 字幕文本为空$", "JSON subtitle {0} has empty text"),
        (r"^第 (\d+) 条 JSON 字幕时间格式无效$", "JSON subtitle {0} has invalid timing"),
        (r"^读取字幕文件失败：(.+)$", "Could not read the subtitle file: {0}"),
        (r"^不支持的字幕导入格式：(.+)$", "Unsupported subtitle import format: {0}"),
        (r"^项目文件不存在：(.+)$", "Project file does not exist: {0}"),
        (r"^不支持的项目文件版本：(.+)$", "Unsupported project file version: {0}"),
        (r"^无法打开项目文件：(.+)$", "Could not open project file: {0}"),
        (r"^保存项目失败：(.+)$", "Could not save project: {0}"),
        (r"^读取项目失败：(.+)$", "Could not read project: {0}"),
    )
    for pattern, english in patterns:
        match = re.match(pattern, text)
        if match:
            return english.format(*match.groups())
    return text


def _contains_cjk(text: str) -> bool:
    return any("\u3400" <= ch <= "\u9fff" or "\uf900" <= ch <= "\ufaff" for ch in text)


def _source_from_current(current: str, previous: str | None) -> str | None:
    if previous is not None:
        if is_english():
            target = EN_TRANSLATIONS.get(previous, previous)
            if current != target and _contains_cjk(current):
                return current
        elif _contains_cjk(current):
            return current
        return previous
    if current in _EN_TO_SOURCE:
        return _EN_TO_SOURCE[current]
    if _contains_cjk(current):
        return current
    return None


def retranslate_widget_tree(root) -> None:
    """刷新已构造控件树的静态文案；动态文案由各 update 方法使用 tr() 生成。"""
    try:
        from PySide6.QtCore import QObject
        from PySide6.QtWidgets import (
            QAbstractButton,
            QComboBox,
            QGroupBox,
            QLabel,
            QLineEdit,
            QPlainTextEdit,
            QTabWidget,
            QTextEdit,
            QWidget,
        )
    except Exception:  # pragma: no cover - 无 Qt 时仅保留纯文本 tr
        return

    def apply_value(owner: QObject, prop: str, current: str, setter) -> None:
        key = "_fv_i18n_" + prop
        previous = owner.property(key)
        previous = str(previous) if previous is not None else None
        source = _source_from_current(str(current), previous)
        if source is None:
            return
        owner.setProperty(key, source)
        target = translate_known(source)
        if target != current:
            setter(target)

    objects = [root, *root.findChildren(QObject)] if isinstance(root, QObject) else []
    for obj in objects:
        if bool(obj.property("_fv_no_i18n")):
            continue
        if isinstance(obj, QWidget):
            apply_value(obj, "title", obj.windowTitle(), obj.setWindowTitle)
            apply_value(obj, "tooltip", obj.toolTip(), obj.setToolTip)
            apply_value(obj, "accessible", obj.accessibleName(), obj.setAccessibleName)
        if isinstance(obj, QLabel):
            apply_value(obj, "text", obj.text(), obj.setText)
        elif isinstance(obj, QAbstractButton):
            text = obj.text()
            if text:
                apply_value(obj, "text", text, obj.setText)
        if isinstance(obj, QLineEdit):
            apply_value(obj, "placeholder", obj.placeholderText(), obj.setPlaceholderText)
        if isinstance(obj, (QPlainTextEdit, QTextEdit)):
            apply_value(obj, "placeholder", obj.placeholderText(), obj.setPlaceholderText)
        if isinstance(obj, QGroupBox):
            apply_value(obj, "group", obj.title(), obj.setTitle)
        if isinstance(obj, QTabWidget):
            for idx in range(obj.count()):
                key = f"_fv_i18n_tab_{idx}"
                current = obj.tabText(idx)
                previous = obj.property(key)
                previous = str(previous) if previous is not None else None
                source = _source_from_current(current, previous)
                if source is not None:
                    obj.setProperty(key, source)
                    target = translate_known(source)
                    if target != current:
                        obj.setTabText(idx, target)
        if isinstance(obj, QComboBox):
            previous_raw = obj.property("_fv_i18n_items")
            previous_items = list(previous_raw) if isinstance(previous_raw, (list, tuple)) else None
            sources: list[str] = []
            for idx in range(obj.count()):
                current = obj.itemText(idx)
                previous = previous_items[idx] if previous_items is not None and idx < len(previous_items) else None
                source = _source_from_current(current, previous)
                if source is None:
                    source = current
                sources.append(source)
                target = translate_known(source)
                if target != current:
                    obj.setItemText(idx, target)
            obj.setProperty("_fv_i18n_items", sources)
