"""声学特征前端：10ms 帧长能量、log-mel 谱通量、谱平坦度、语音频带能量、音节核与 Silero VAD 概率。

原生 C++ 扩展负责 FFT / 梅尔滤波 / 谱通量 / 音节核峰值检测 / Silero 前向推理；
未构建原生扩展时 `acoustic_features_from_pcm` 返回 None，上层对齐器会自动退回纯能量启发式。
特征浮点序列直接以 `array('f')` 保存，避免为每帧创建 Python float 对象。
"""

from __future__ import annotations

import hashlib
import os
import struct
import sys
import threading
from array import array
from dataclasses import dataclass, field
from pathlib import Path
from typing import Sequence

from . import media as _media
from .media import (
    EnergyEnvelope,
    MediaCancelled,
    MediaError,
    MediaTools,
    decode_pcm,
    resolve_tools,
)
from .silero_vad import silero_frame_probs

_CACHE_MAGIC = b"FVACH001"


@dataclass(frozen=True)
class AcousticFeatures:
    """逐帧声学特征与音节核（元音峰）序列；时间为毫秒。"""

    frame_ms: int
    db: Sequence[float]
    onset: Sequence[float]
    active: Sequence[bool]
    nuclei_times_ms: tuple[int, ...]
    nuclei_strengths: tuple[float, ...]
    flatness: Sequence[float] = field(default_factory=tuple)
    band_db: Sequence[float] = field(default_factory=tuple)
    silero_prob: Sequence[float] = field(default_factory=tuple)

    def energy_envelope(self) -> EnergyEnvelope:
        """转成对齐器使用的能量包络（10ms 帧，比旧 20ms 包络分辨率更高）。"""
        return EnergyEnvelope(
            frame_ms=int(self.frame_ms),
            db=self.db,
            active=tuple(bool(v) for v in self.active),
        )

    def band_level_at(self, time_ms: int) -> float | None:
        """语音频带（300–3500Hz）对数能量；无数据或越界返回 None。"""
        if not self.band_db or self.frame_ms <= 0:
            return None
        index = int(time_ms) // int(self.frame_ms)
        if 0 <= index < len(self.band_db):
            return float(self.band_db[index])
        return None

    def band_valley_between(self, start_ms: int, end_ms: int) -> int | None:
        """返回 [start_ms, end_ms] 内语音频带能量的最低点时刻（毫秒，帧中心）。"""
        if not self.band_db or self.frame_ms <= 0 or end_ms < start_ms:
            return None
        frame = int(self.frame_ms)
        first = max(0, int(start_ms) // frame)
        last = min(len(self.band_db) - 1, int(end_ms) // frame)
        if last < first:
            return None
        best_index = first
        best_value = self.band_db[first]
        for index in range(first + 1, last + 1):
            value = self.band_db[index]
            if value < best_value:
                best_value = value
                best_index = index
        return best_index * frame + frame // 2

    def onset_peak_in(self, start_ms: int, end_ms: int) -> tuple[int, float] | None:
        """返回 [start_ms, end_ms] 内谱通量（起音能量陡升）最强帧的 (起音时刻ms, 峰值)。"""
        if not self.onset or self.frame_ms <= 0 or end_ms < start_ms:
            return None
        frame = int(self.frame_ms)
        first = max(0, int(start_ms) // frame)
        last = min(len(self.onset) - 1, int(end_ms) // frame)
        if last < first:
            return None
        best_idx = -1
        best_val = 0.0
        for i in range(first, last + 1):
            v = self.onset[i]
            if v > best_val:
                best_val = float(v)
                best_idx = i
        if best_idx < 0:
            return None
        # 帧 fi 的通量衡量 fi-1 → fi 的能量上升，起音点略早于帧中心。
        return (max(0, best_idx * frame - frame // 2), best_val)

    def silero_prob_at(self, time_ms: int) -> float | None:
        if not self.silero_prob or self.frame_ms <= 0:
            return None
        idx = int(time_ms) // int(self.frame_ms)
        if 0 <= idx < len(self.silero_prob):
            return float(self.silero_prob[idx])
        return None

    def nuclei_between(self, start_ms: int, end_ms: int) -> list[tuple[int, float]]:
        """返回 [start_ms, end_ms] 内的时间有序音节核 (时间, 显著度)。"""
        out: list[tuple[int, float]] = []
        for t, strength in zip(self.nuclei_times_ms, self.nuclei_strengths):
            if start_ms <= t <= end_ms:
                out.append((int(t), float(strength)))
        return out

    def is_active_at(self, time_ms: int) -> bool:
        if not self.active or self.frame_ms <= 0:
            return True
        index = int(time_ms) // int(self.frame_ms)
        if 0 <= index < len(self.active):
            return bool(self.active[index])
        return True

    def silero_reliable(self) -> bool:
        """判断神经网络 VAD 是否适用于当前音频（自校准门控）。

        Silero 对纯乐器音 / 正弦提示音等非人声谐波可能整体给出极低概率。
        统计能量包络判定为语音活动的高能量帧中 Silero 也判为语音（>=0.4）的比例，
        只有比例 >= 0.4 才信任 Silero 的停顿候选，避免把音符当静音切碎时间轴。
        """
        if not self.silero_prob or not self.active:
            return False
        n = min(len(self.silero_prob), len(self.active))
        checked = 0
        agreed = 0
        step = 2 if n < 4000 else max(2, n // 4000)
        for i in range(0, n, step):
            if not self.active[i]:
                continue
            checked += 1
            if float(self.silero_prob[i]) >= 0.4:
                agreed += 1
        if checked < 20:
            return False
        return (agreed / checked) >= 0.4


def _as_float_array(values: Sequence[float], count: int) -> array:
    if isinstance(values, array) and values.typecode == "f":
        if len(values) == count:
            return values
    arr = array("f", (float(v) for v in values[:count]))
    if len(arr) < count:
        arr.extend([0.0] * (count - len(arr)))
    return arr


def acoustic_features_from_pcm(
    stdout: bytes,
    *,
    sample_rate: int = 8000,
    frame_ms: int = 10,
    win_ms: int = 25,
    n_mels: int = 24,
    min_prominence_db: float = 2.0,
    min_sep_ms: int = 90,
    use_silero: bool = True,
) -> AcousticFeatures | None:
    """从 16-bit 单声道 PCM 计算声学特征；缺少原生扩展时返回 None。"""
    if sample_rate <= 0 or frame_ms <= 0 or win_ms <= 0:
        raise ValueError("sample_rate / frame_ms / win_ms 必须为正数")
    usable = len(stdout) // 2 * 2
    if usable <= 0:
        raise MediaError("音频分析没有得到采样数据")
    native = _media._native
    if native is None or sys.byteorder != "little" or not hasattr(native, "analyze_acoustic"):
        return None
    (
        raw_db, raw_flux, raw_flat, raw_band, raw_active, times, strengths, hop_ms, count,
    ) = native.analyze_acoustic(
        stdout[:usable], int(sample_rate), int(frame_ms), int(win_ms), int(n_mels),
        float(min_prominence_db), int(min_sep_ms),
    )
    total = int(count)
    if total <= 0:
        return AcousticFeatures(
            frame_ms=int(hop_ms), db=(), onset=(), active=(),
            nuclei_times_ms=(), nuclei_strengths=(),
        )
    db_arr = array("f")
    db_arr.frombytes(raw_db)
    flux_arr = array("f")
    flux_arr.frombytes(raw_flux)
    flat_arr = array("f")
    flat_arr.frombytes(raw_flat)
    band_arr = array("f")
    band_arr.frombytes(raw_band)
    del db_arr[total:]
    del flux_arr[total:]
    del flat_arr[total:]
    del band_arr[total:]
    active = bytes(raw_active[:total])
    silero = None
    if use_silero:
        silero = silero_frame_probs(
            stdout[:usable], int(sample_rate), frame_ms=int(hop_ms), frame_count=total
        )
    return AcousticFeatures(
        frame_ms=int(hop_ms),
        db=db_arr,
        onset=flux_arr,
        active=tuple(b != 0 for b in active),
        nuclei_times_ms=tuple(int(t) for t in times),
        nuclei_strengths=tuple(float(s) for s in strengths),
        flatness=flat_arr,
        band_db=band_arr,
        silero_prob=silero if silero is not None else (),
    )


def analyze_acoustic_features(
    path: str | Path,
    tools: MediaTools | None = None,
    *,
    sample_rate: int = 8000,
    frame_ms: int = 10,
    win_ms: int = 25,
    timeout: float | None = None,
    cancel_event: threading.Event | None = None,
    use_silero: bool = True,
) -> AcousticFeatures | None:
    """用 FFmpeg 解码低采样率 PCM 并提取声学特征；无原生扩展时返回 None。"""
    native = _media._native
    if native is None or sys.byteorder != "little" or not hasattr(native, "analyze_acoustic"):
        return None
    if sample_rate <= 0 or frame_ms <= 0:
        raise ValueError("sample_rate / frame_ms 必须为正数")
    pcm = decode_pcm(path, tools, sample_rate=sample_rate, timeout=timeout, cancel_event=cancel_event)
    return acoustic_features_from_pcm(
        pcm, sample_rate=sample_rate, frame_ms=frame_ms, win_ms=win_ms, use_silero=use_silero
    )


def acoustic_cache_file(
    cache_dir: str | os.PathLike,
    source_path: str | os.PathLike,
    *,
    size: int,
    mtime_ns: int,
    sample_rate: int = 8000,
) -> Path:
    """按媒体路径 + 大小 + mtime 生成声学特征缓存文件名。"""
    key = f"{Path(source_path).resolve()}\0{int(size)}\0{int(mtime_ns)}\0{int(sample_rate)}"
    digest = hashlib.sha1(key.encode("utf-8")).hexdigest()[:24]
    return Path(cache_dir) / f"acoustic-{digest}.fvac"


def save_acoustic_cache(path: str | os.PathLike, feats: AcousticFeatures) -> None:
    """把声学特征以紧凑二进制写入磁盘（临时文件 + 原子替换）。"""
    target = Path(path)
    target.parent.mkdir(parents=True, exist_ok=True)
    count = len(feats.db)
    n_nuclei = len(feats.nuclei_times_ms)
    parts = [struct.pack("<8sIII", _CACHE_MAGIC, int(feats.frame_ms), int(count), int(n_nuclei))]
    for seq in (feats.db, feats.onset, feats.flatness, feats.band_db, feats.silero_prob):
        arr = _as_float_array(seq, count)
        if sys.byteorder != "little":
            arr = array("f", arr)
            arr.byteswap()
        parts.append(arr.tobytes())
    parts.append(bytes(1 if b else 0 for b in feats.active[:count]).ljust(count, b"\0"))
    t_arr = array("i", (int(t) for t in feats.nuclei_times_ms[:n_nuclei]))
    s_arr = array("f", (float(v) for v in feats.nuclei_strengths[:n_nuclei]))
    if sys.byteorder != "little":
        t_arr.byteswap()
        s_arr.byteswap()
    parts.extend((t_arr.tobytes(), s_arr.tobytes()))
    tmp = target.with_suffix(target.suffix + ".tmp")
    tmp.write_bytes(b"".join(parts))
    os.replace(tmp, target)
    cleanup_acoustic_cache(target.parent, max_files=32)


def cleanup_acoustic_cache(cache_dir: str | os.PathLike, *, max_files: int = 32) -> int:
    """控制声学特征缓存目录规模，按修改时间淘汰最旧的文件。"""
    directory = Path(cache_dir)
    try:
        files = sorted(directory.glob("acoustic-*.fvac"), key=lambda p: p.stat().st_mtime_ns)
    except OSError:
        return 0
    excess = len(files) - max(1, int(max_files))
    if excess <= 0:
        return 0
    removed = 0
    for p in files[:excess]:
        try:
            p.unlink()
            removed += 1
        except (Exception, SystemExit):
            pass
    return removed


def load_acoustic_cache(path: str | os.PathLike) -> AcousticFeatures | None:
    """读取缓存的声学特征；文件损坏、版本不符或长度异常时返回 None。"""
    try:
        raw = Path(path).read_bytes()
    except OSError:
        return None
    try:
        if len(raw) < 20 or raw[:8] != _CACHE_MAGIC:
            return None
        frame_ms, count, n_nuclei = struct.unpack_from("<III", raw, 8)
        if frame_ms <= 0 or count <= 0 or n_nuclei > 10_000_000:
            return None
        pos = 20
        arrays: list[array] = []
        for _ in range(5):
            byte_len = count * 4
            if pos + byte_len > len(raw):
                return None
            arr = array("f")
            arr.frombytes(raw[pos : pos + byte_len])
            pos += byte_len
            if sys.byteorder != "little":
                arr.byteswap()
            arrays.append(arr)
        if pos + count + n_nuclei * 8 != len(raw):
            return None
        active_raw = raw[pos : pos + count]
        pos += count
        t_arr = array("i")
        t_arr.frombytes(raw[pos : pos + n_nuclei * 4])
        pos += n_nuclei * 4
        s_arr = array("f")
        s_arr.frombytes(raw[pos : pos + n_nuclei * 4])
        if sys.byteorder != "little":
            t_arr.byteswap()
            s_arr.byteswap()
        return AcousticFeatures(
            frame_ms=int(frame_ms),
            db=arrays[0],
            onset=arrays[1],
            flatness=arrays[2],
            band_db=arrays[3],
            silero_prob=arrays[4],
            active=tuple(b != 0 for b in active_raw),
            nuclei_times_ms=tuple(int(v) for v in t_arr),
            nuclei_strengths=tuple(float(v) for v in s_arr),
        )
    except (ValueError, struct.error, OverflowError):
        return None
