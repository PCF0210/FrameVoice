"""文本时长先验：口播音节数、数字/缩写读法与标点停顿期望（纯标准库）。

用途：为时间轴对齐提供比“字符数加权”更贴近真实发音时长的权重，
并给出边界处标点对应的期望停顿长度，供对齐内核分配句间留白。
"""

from __future__ import annotations

import re
import unicodedata

_CLOSERS = "”’）)]】》」』\"'"
_STRONG_END = "。！？.!?"
_MEDIUM_END = "，,、；;：:"
_LONG_END = "…—"

_EN_WORD_RE = re.compile(r"[A-Za-z]+(?:['’][A-Za-z]+)*")
_EN_GROUP_RE = re.compile(r"[aeiouy]+")
_SYLLABIC_LE_RE = re.compile(r"[^aeiouy]le$")
_SILENT_E_RE = re.compile(r"(?:[^laeiouy]es|[^laeiouy]ed|[^laeiouy]e)$")

# 数字在英文语境下逐位读出的音节数（zero=2, seven=2，其余 1）
_EN_DIGIT_SYLLABLES = {"0": 2, "1": 1, "2": 1, "3": 1, "4": 1, "5": 1, "6": 1, "7": 2, "8": 1, "9": 1}

# 常见单位在中文语境下的大致音节数
_UNIT_SYLLABLES = {
    "km": 2, "m": 1, "cm": 2, "mm": 2, "kg": 2, "g": 1, "mg": 2,
    "ml": 2, "l": 1, "ms": 2, "hz": 2, "khz": 3, "mb": 2, "gb": 2, "tb": 2,
}

# 儿不读成独立儿尾的词（其余紧跟在汉字后的“儿”按儿化词尾合音处理，少算 1 个独立音节）
_ER_LEXICAL_WORDS = (
    "儿童", "儿女", "儿歌", "儿子", "幼儿", "男儿", "女儿", "孤儿", "婴儿",
    "患儿", "儿孙", "宠儿", "健儿", "少儿", "儿戏", "儿郎", "小儿", "孩儿", "妻儿",
)

# 口语中几乎恒轻读的助词 / 后缀：音节数仍为 1，但发音时长约为正常音节的 0.65 倍
_LIGHT_TONE_CHARS = frozenset("的得着了吗呢吧啊呀嘛们")

# 英语弱读虚词（非全大写缩写时）：时长权重按 0.7 计
_EN_WEAK_WORDS = frozenset({
    "a", "an", "the", "and", "of", "to", "in", "on", "at", "is", "are",
    "was", "were", "but", "that", "for", "with", "as", "or",
})


def _is_cjk_letter(ch: str) -> bool:
    """汉字 / 假名 / 谚文等宽字符（不含全角数字）。"""
    if not ch.isalnum():
        return False
    if ch.isdigit():
        return False
    return unicodedata.east_asian_width(ch) in ("W", "F")


def _has_cjk(text: str) -> bool:
    return any(_is_cjk_letter(ch) for ch in text)


def english_syllables(word: str) -> int:
    """英语单词音节数启发式：元音组计数 + 成音节 -le + -ted/-ded 处理。"""
    w = re.sub(r"[^a-z]", "", str(word).lower())
    if not w:
        return 0
    if len(w) <= 3:
        return 1
    extra = 0
    if w.endswith(("ted", "ded")):
        extra = 1
        w = w[:-2]
    if _SYLLABIC_LE_RE.search(w):
        extra += 1
        w = w[:-2]
    else:
        w = _SILENT_E_RE.sub("", w)
    w = re.sub(r"^y", "", w)
    groups = len(_EN_GROUP_RE.findall(w))
    return max(1, groups + extra)


def _int_syllables(digits: str) -> int:
    """中文整数读法音节数：一百=2、一百零五=4、二千零二十四=6、十万=2。"""
    s = digits.lstrip("0") or "0"
    if len(s) == 1:
        return 1
    groups: list[str] = []
    rest = s
    while rest:
        groups.append(rest[-4:])
        rest = rest[:-4]
    total = 0
    pending_zero = False
    for gi in range(len(groups) - 1, -1, -1):
        group = groups[gi]
        if all(ch == "0" for ch in group):
            if total > 0:
                pending_zero = True
            continue
        started = False
        glen = len(group)
        for idx, ch in enumerate(group):
            pos = glen - 1 - idx  # 0=个位 1=十 2=百 3=千
            if ch == "0":
                if total > 0 or started:
                    pending_zero = True
                continue
            if pending_zero:
                total += 1  # 零
                pending_zero = False
            total += 1  # 数字本身（每个汉字数字 1 音节）
            if pos > 0:
                total += 1  # 十 / 百 / 千
            started = True
        if gi > 0:
            total += 1  # 万 / 亿
    top = groups[-1]
    if len(top) == 2 and top[0] == "1":
        total -= 1  # 十几 / 十万 等最高位“一”常省略
    return max(1, total)


def _cjk_digits_syllables(token: str, *, digit_by_digit: bool = False) -> int:
    """中文语境数字读法音节数（支持小数、千分位、年份逐位读）。"""
    text = unicodedata.normalize("NFKC", token)
    text = text.replace(",", "").replace("，", "")
    if "." in text:
        int_part, _, frac_part = text.partition(".")
        total = _cjk_digits_syllables(int_part, digit_by_digit=digit_by_digit)
        frac_digits = [ch for ch in frac_part if ch.isdigit()]
        if frac_digits:
            total += 1 + len(frac_digits)  # 点 + 逐位数字
        return total
    joined = "".join(ch for ch in text if ch.isdigit())
    if not joined:
        return 0
    if digit_by_digit or (len(joined) > 1 and joined.startswith("0")):
        return len(joined)  # 年份 / 编号逐位读
    return _int_syllables(joined)


def _digits_syllables(
    token: str, *, cjk_context: bool, digit_by_digit: bool = False
) -> float:
    if cjk_context:
        return float(_cjk_digits_syllables(token, digit_by_digit=digit_by_digit))
    total = 0.0
    for ch in token:
        if ch.isdigit():
            total += _EN_DIGIT_SYLLABLES.get(ch, 1.0)
        elif ch in ".,":
            total += 1.0  # “点” / “point”
    return total


def _is_er_hua(s: str, idx: int) -> bool:
    """判断 s[idx] 的“儿”是否为儿化词尾（紧跟在汉字后且不属于儿童/儿子等词）。"""
    if s[idx] != "儿" or idx <= 0:
        return False
    prev = s[idx - 1]
    if not (_is_cjk_letter(prev) and prev != "儿"):
        return False
    for word in _ER_LEXICAL_WORDS:
        wlen = len(word)
        for start in range(max(0, idx - wlen + 1), idx + 1):
            if s.startswith(word, start):
                return False
    return True


def syllable_count(text: object) -> float:
    """估算文本口播音节数：CJK 逐字 1（儿化合音少算 1），英文按音节，数字按读法展开。"""
    s = str(text)
    if not s.strip():
        return 0.0
    cjk_context = _has_cjk(s)
    total = 0.0
    i = 0
    n = len(s)
    while i < n:
        ch = s[i]
        if ch == "儿" and _is_er_hua(s, i):
            # “儿”与前一音节合音，本身不计独立音节
            i += 1
            continue
        if ch.isdigit():
            j = i
            while j < n and (
                s[j].isdigit()
                or (s[j] in ".," and j + 1 < n and s[j + 1].isdigit())
            ):
                j += 1
            token = s[i:j]
            # 4 位整数后接“年”按年份逐位读（二零二四年），其余按中文数字读法
            k = j
            while k < n and s[k] == " ":
                k += 1
            follower = s[k] if k < n else ""
            year_like = cjk_context and len(token) == 4 and token.isdigit() and follower == "年"
            total += _digits_syllables(token, cjk_context=cjk_context, digit_by_digit=year_like)
            # 紧跟的百分号 / 货币符号 / 单位
            if k < n and s[k] == "%":
                total += 3.0 if cjk_context else 2.0  # 百分之 / percent
                k += 1
            elif k < n and s[k] in "¥￥$€£":
                total += 1.0
                k += 1
            else:
                unit_match = re.match(r"[A-Za-z/]+", s[k:])
                if unit_match:
                    unit = unit_match.group(0).lower()
                    if unit in _UNIT_SYLLABLES:
                        total += _UNIT_SYLLABLES[unit]
                        k += len(unit_match.group(0))
            # 数字前面的货币符号（如 ¥100）
            i = k
            continue
        if ch in "¥￥$€£":
            total += 1.0
            i += 1
            continue
        if ch.isalpha():
            if _is_cjk_letter(ch):
                total += 1.0
                i += 1
                continue
            match = _EN_WORD_RE.match(s, i)
            if match:
                token = match.group(0)
                if token.isupper() and 2 <= len(token) <= 6:
                    total += float(len(token))  # 缩写逐字母读
                else:
                    total += float(english_syllables(token))
                i = match.end()
                continue
            # 其他非 ASCII 字母（带音标拉丁等）逐字符近似
            total += 1.0
            i += 1
            continue
        i += 1
    return total


def boundary_pause_prior_ms(text: object) -> float:
    """按句尾标点估算该边界后应有的停顿长度（毫秒）。"""
    s = str(text or "").rstrip()
    while s and s[-1] in _CLOSERS:
        s = s[:-1].rstrip()
    if not s:
        return 0.0
    if s.endswith(("……", "…", "——", "--")):
        return 520.0
    ch = s[-1]
    if ch in _STRONG_END:
        return 380.0
    if ch in _LONG_END:
        return 420.0
    if ch in _MEDIUM_END:
        return 180.0
    return 0.0


def timing_weight(text: object) -> float:
    """对齐时长权重：在音节数基础上按轻声（0.65 倍）与英文弱读词（0.7 倍）微调。"""
    s = str(text or "")
    if not s.strip():
        return 0.1
    base = syllable_count(s)
    for ch in s:
        if ch in _LIGHT_TONE_CHARS:
            base -= 0.35
    for match in _EN_WORD_RE.finditer(s):
        token = match.group(0)
        if token.isupper():
            continue
        if token.lower() in _EN_WEAK_WORDS:
            w = float(english_syllables(token))
            if w > 0.7:
                base -= (w - 0.7)
    return max(0.1, base)
