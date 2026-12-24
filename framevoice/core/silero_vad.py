"""Silero VAD 原生推理封装：抗背景音乐 / 噪声的神经网络语音活动检测。

权重存放在 `framevoice/native/silero_vad.bin`（由 tools/export_silero_weights.py 从
MIT 许可的 Silero VAD 模型导出），前向推理在 C++ 扩展 `silero_vad` 中完成，
不依赖 onnxruntime。缺少原生扩展或权重文件时返回 None，自动回退能量 + 谱平坦度 VAD。
"""

from __future__ import annotations

from array import array
from pathlib import Path

from . import media as _media

_WEIGHTS_CACHE: bytes | None = None
_WEIGHTS_LOADED = False


def weights_path() -> Path:
    import sys

    meipass = getattr(sys, "_MEIPASS", None)
    if meipass:
        candidate = Path(meipass) / "framevoice" / "native" / "silero_vad.bin"
        if candidate.is_file():
            return candidate
    return Path(__file__).resolve().parents[1] / "native" / "silero_vad.bin"


def _load_weights() -> bytes | None:
    global _WEIGHTS_CACHE, _WEIGHTS_LOADED
    if _WEIGHTS_LOADED:
        return _WEIGHTS_CACHE
    _WEIGHTS_LOADED = True
    path = weights_path()
    try:
        _WEIGHTS_CACHE = path.read_bytes() if path.is_file() else None
    except OSError:
        _WEIGHTS_CACHE = None
    return _WEIGHTS_CACHE


def silero_available() -> bool:
    native = _media._native
    return (
        native is not None
        and hasattr(native, "silero_vad")
        and _load_weights() is not None
    )


def silero_window_probs(pcm: bytes, sample_rate: int = 8000) -> tuple[array, int] | None:
    """返回每个 32ms 窗口的语音概率（array('f')）与窗口毫秒数；不可用时返回 None。"""
    weights = _load_weights()
    native = _media._native
    if weights is None or native is None or not hasattr(native, "silero_vad"):
        return None
    if sample_rate not in (8000, 16000):
        return None
    usable = len(pcm) // 2 * 2
    if usable <= 0:
        return array("f"), 32
    raw, win_ms = native.silero_vad(pcm[:usable], int(sample_rate), weights)
    arr = array("f")
    arr.frombytes(raw)
    return arr, int(win_ms)


def silero_frame_probs(
    pcm: bytes,
    sample_rate: int = 8000,
    *,
    frame_ms: int = 10,
    frame_count: int | None = None,
) -> array | None:
    """把 32ms 窗口概率映射到指定帧长的概率序列（按帧中心所在窗口取值）。"""
    res = silero_window_probs(pcm, sample_rate)
    if res is None:
        return None
    win_probs, win_ms = res
    if not win_probs:
        return array("f")
    if frame_count is None:
        samples = len(pcm) // 2
        dur_ms = (samples * 1000 + max(1, sample_rate) - 1) // max(1, sample_rate)
        frame_count = max(1, (dur_ms + max(1, frame_ms) - 1) // max(1, frame_ms))
    out = array("f", [0.0]) * int(frame_count)
    last = len(win_probs) - 1
    for i in range(int(frame_count)):
        center_ms = i * frame_ms + frame_ms // 2
        idx = center_ms // win_ms
        if idx < 0:
            idx = 0
        elif idx > last:
            idx = last
        out[i] = win_probs[idx]
    return out


def silero_pause_intervals(
    probs,
    frame_ms: int = 10,
    *,
    threshold: float = 0.40,
    min_duration_ms: int = 70,
    merge_gap_ms: int = 30,
) -> list[tuple[int, int]]:
    """提取模型判定为非语音（概率 < threshold）的连续区间，返回 (start_ms, end_ms)。"""
    if not probs or frame_ms <= 0:
        return []
    raw: list[tuple[int, int]] = []
    n = len(probs)
    i = 0
    while i < n:
        if float(probs[i]) < threshold:
            j = i
            while j + 1 < n and float(probs[j + 1]) < threshold:
                j += 1
            raw.append((i * frame_ms, (j + 1) * frame_ms))
            i = j + 1
        else:
            i += 1
    merged: list[tuple[int, int]] = []
    for s, e in raw:
        if merged and s - merged[-1][1] <= merge_gap_ms:
            merged[-1] = (merged[-1][0], e)
        else:
            merged.append((s, e))
    return [(s, e) for s, e in merged if e - s >= min_duration_ms]
