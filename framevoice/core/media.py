"""FFmpeg / FFprobe 媒体探测、停顿归一化、分片、WAV 抽取与二次校验。"""

from __future__ import annotations

import json
import hashlib
import math
import os
import re
import shutil
import subprocess
import struct
import sys
import threading
import time
import wave
from array import array
from dataclasses import dataclass
from pathlib import Path
from typing import Iterable

# NumPy 仅在原生扩展不可用且真正需要分析 PCM 时才按需导入，避免拖慢应用启动；
# 外部（含测试）仍可把 media._np 显式设为 None 来强制纯 Python 回退。
_NP_UNSET = object()
_np: object = _NP_UNSET


def _numpy_module():
    global _np
    if _np is _NP_UNSET:
        try:
            import numpy as numpy_module
        except Exception:  # pragma: no cover - 无 NumPy 时保留纯 Python 回退
            numpy_module = None
        _np = numpy_module
    return _np


from ..native.version import NATIVE_VERSION as EXPECTED_NATIVE_VERSION

try:
    from ..native import framevoice_native as _native
    if (
        str(_native.native_version()) != EXPECTED_NATIVE_VERSION
        or int(_native.native_abi()) != int(sys.hexversion)
    ):
        _native = None
except Exception:  # pragma: no cover - 未构建 / ABI 不匹配时自动回退
    _native = None


class MediaError(Exception):
    pass


class ToolNotFoundError(MediaError):
    pass


class MediaCancelled(MediaError):
    pass


_CREATE_NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)
_SILENCE_START_RE = re.compile(r"silence_start:\s*(-?[0-9]+(?:\.[0-9]+)?)")
_SILENCE_END_RE = re.compile(r"silence_end:\s*(-?[0-9]+(?:\.[0-9]+)?)")
SUPPORTED_WAV_RATES = (8000, 16000, 22050, 24000, 32000, 44100, 48000)
MAX_AUDIO_BYTES = 8 * 1024 * 1024
MAX_AUDIO_MS = 120_000
TARGET_SAMPLE_RATE = 16000


@dataclass(frozen=True)
class MediaTools:
    ffmpeg: str
    ffprobe: str


_TOOLS_CACHE: dict[tuple, MediaTools] = {}


@dataclass(frozen=True)
class MediaInfo:
    path: str
    size_bytes: int
    duration_ms: int
    audio_duration_ms: int
    video_duration_ms: int | None
    has_audio: bool
    has_video: bool
    format_name: str
    audio_codec: str | None = None
    sample_rate: int | None = None
    channels: int | None = None


@dataclass(frozen=True)
class Pause:
    start_ms: int
    end_ms: int


@dataclass(frozen=True)
class Chunk:
    index: int
    start_ms: int
    end_ms: int


@dataclass(frozen=True)
class WavInfo:
    channels: int
    sample_width_bits: int
    sample_rate: int
    frames: int
    duration_ms: int
    size_bytes: int


@dataclass(frozen=True)
class ExtractedChunk:
    chunk: Chunk
    effective_end_ms: int
    path: Path
    wav: WavInfo
    adjusted_end: bool


@dataclass(frozen=True)
class EnergyEnvelope:
    """低采样率音频能量包络；db 为每帧 RMS 电平（dBFS）。"""

    frame_ms: int
    db: tuple[float, ...]
    peak: tuple[float, ...] = ()
    active: tuple[bool, ...] = ()

    def db_bytes(self) -> bytes:
        """本机字节序 float64 原始字节；首次调用后缓存，供 C++ 能量分析反复复用。"""
        cached = self.__dict__.get("_db_bytes")
        if cached is None:
            cached = array("d", self.db).tobytes()
            object.__setattr__(self, "_db_bytes", cached)
        return cached


@dataclass(frozen=True)
class EnergyValley:
    """能量局部低谷：通常对应换气、词间停顿或弱读边界。"""

    time_ms: int
    db: float


@dataclass(frozen=True)
class EnergyPause:
    """能量包络中持续低于自适应阈值的低能量段，可捕捉较短的换气停顿。"""

    start_ms: int
    end_ms: int
    min_db: float
    peak_db: float

    @property
    def duration_ms(self) -> int:
        return self.end_ms - self.start_ms

    @property
    def depth_db(self) -> float:
        return self.peak_db - self.min_db


def _find_tool(name: str, explicit: str | None, env_name: str) -> str | None:
    candidate = (explicit or os.environ.get(env_name) or "").strip()
    if candidate:
        path = Path(candidate).expanduser()
        if not path.is_file():
            raise ToolNotFoundError(f"环境变量 {env_name} 指向的程序不存在：{path}")
        return str(path)
    found = shutil.which(name)
    if found:
        return found
    return None


def _bundled_tool(name: str) -> str | None:
    """打包态的 assets/bin 内随包程序（不依赖系统 PATH）。"""
    try:
        from ..common.paths import asset_path

        candidate = asset_path("bin") / (name + (".exe" if os.name == "nt" else ""))
        if candidate.is_file():
            return str(candidate)
    except Exception:
        pass
    return None


def resolve_tools(ffmpeg: str | None = None, ffprobe: str | None = None) -> MediaTools:
    exe = ".exe" if os.name == "nt" else ""
    cache_key = (
        ffmpeg,
        ffprobe,
        os.environ.get("SHENGJI_FFMPEG", ""),
        os.environ.get("SHENGJI_FFPROBE", ""),
        os.environ.get("PATH", ""),
        os.environ.get("PATHEXT", ""),
    )
    cached = _TOOLS_CACHE.get(cache_key)
    if cached is not None:
        return cached
    # 优先级：显式参数 / 环境变量（不存在会报错）→ 随包 assets/bin → PATH。
    ff = _find_tool("ffmpeg", ffmpeg, "FRAMEVOICE_FFMPEG") if (ffmpeg or os.environ.get("FRAMEVOICE_FFMPEG")) else None
    fp = _find_tool("ffprobe", ffprobe, "FRAMEVOICE_FFPROBE") if (ffprobe or os.environ.get("FRAMEVOICE_FFPROBE")) else None
    ff = ff or _bundled_tool("ffmpeg") or _find_tool("ffmpeg", None, "FRAMEVOICE_FFMPEG")
    fp = fp or _bundled_tool("ffprobe") or _find_tool("ffprobe", None, "FRAMEVOICE_FFPROBE")
    if ff and not fp:
        sibling = Path(ff).with_name("ffprobe" + exe)
        if sibling.is_file():
            fp = str(sibling)
    if ff and not fp:
        sibling = Path(ff).with_name("ffprobe")
        if sibling.is_file():
            fp = str(sibling)
    if not ff or not fp:
        missing = " / ".join(x for x, y in (("FFmpeg", ff), ("FFprobe", fp)) if not y)
        raise ToolNotFoundError(
            f"未找到 {missing}。请安装 FFmpeg（包含 ffprobe）并加入 PATH，"
            "或设置 FRAMEVOICE_FFMPEG / FRAMEVOICE_FFPROBE 指向可执行文件。"
        )
    resolved = MediaTools(ffmpeg=ff, ffprobe=fp)
    _TOOLS_CACHE[cache_key] = resolved
    return resolved


def _decode(data: bytes) -> str:
    return data.decode("utf-8", "replace")


def _last_meaningful_line(text: str, limit: int = 240) -> str:
    lines = [line.strip() for line in text.splitlines() if line.strip()]
    if not lines:
        return "未知错误"
    msg = " | ".join(lines[-2:])
    return msg if len(msg) <= limit else msg[: limit - 1] + "…"


def _run_capture(
    args: list[str],
    *,
    timeout: float | None = None,
    cancel_event: threading.Event | None = None,
) -> tuple[int, bytes, bytes]:
    """启动子进程并在等待时响应取消 / 超时；不经过 shell，不显示黑框。"""
    try:
        proc = subprocess.Popen(
            args,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            creationflags=_CREATE_NO_WINDOW if os.name == "nt" else 0,
        )
    except FileNotFoundError as exc:
        raise ToolNotFoundError(f"找不到程序：{args[0]}") from exc
    except OSError as exc:
        raise MediaError(f"启动媒体处理程序失败：{exc}") from exc
    started = time.monotonic()
    try:
        while True:
            if cancel_event is not None and cancel_event.is_set():
                proc.kill()
                try:
                    proc.communicate(timeout=2)
                except Exception:
                    pass
                raise MediaCancelled("已取消")
            wait_slice = 0.2
            if timeout is not None:
                remaining = timeout - (time.monotonic() - started)
                if remaining <= 0:
                    proc.kill()
                    try:
                        proc.communicate(timeout=2)
                    except Exception:
                        pass
                    raise MediaError("媒体处理超时")
                wait_slice = min(wait_slice, remaining)
            try:
                stdout, stderr = proc.communicate(timeout=wait_slice)
                return int(proc.returncode), stdout or b"", stderr or b""
            except subprocess.TimeoutExpired:
                continue
    except BaseException:
        if proc.poll() is None:
            proc.kill()
        raise


def _sec_to_ms(value: object) -> int | None:
    try:
        seconds = float(value)  # type: ignore[arg-type]
    except (TypeError, ValueError):
        return None
    if not math.isfinite(seconds) or seconds <= 0:
        return None
    return int(round(seconds * 1000))


def _stream_duration_ms(stream: dict, fallback_ms: int | None) -> int | None:
    direct = _sec_to_ms(stream.get("duration"))
    if direct:
        return direct
    duration_ts = stream.get("duration_ts")
    time_base = stream.get("time_base")
    if isinstance(duration_ts, (int, float)) and isinstance(time_base, str) and "/" in time_base:
        try:
            num_s, den_s = time_base.split("/", 1)
            num, den = int(num_s), int(den_s)
            if num > 0 and den > 0 and duration_ts > 0:
                return int(round(float(duration_ts) * num / den * 1000))
        except (ValueError, ZeroDivisionError):
            pass
    return fallback_ms


def probe_media(path: str | os.PathLike, tools: MediaTools | None = None) -> MediaInfo:
    p = Path(path)
    if not p.is_file():
        raise MediaError(f"找不到媒体文件：{p}")
    tools = tools or resolve_tools()
    args = [
        tools.ffprobe, "-v", "error", "-print_format", "json",
        "-show_format", "-show_streams", str(p),
    ]
    code, out, err = _run_capture(args, timeout=60)
    if code != 0:
        raise MediaError("无法读取这个媒体文件：" + _last_meaningful_line(_decode(err)))
    try:
        info = json.loads(_decode(out))
    except (ValueError, TypeError) as exc:
        raise MediaError("无法解析媒体探测结果") from exc
    if not isinstance(info, dict):
        raise MediaError("无法解析媒体探测结果")
    streams = info.get("streams") or []
    fmt = info.get("format") or {}
    fmt_ms = _sec_to_ms(fmt.get("duration"))
    audio = next((s for s in streams if s.get("codec_type") == "audio"), None)
    if audio is None:
        raise MediaError("这个文件里没有可识别的音轨，无法生成字幕。")
    video = next(
        (
            s for s in streams
            if s.get("codec_type") == "video" and not (s.get("disposition") or {}).get("attached_pic")
        ),
        None,
    )
    audio_ms = _stream_duration_ms(audio, fmt_ms)
    if not audio_ms or audio_ms <= 0:
        raise MediaError("无法确定音频时长。")
    video_ms = _stream_duration_ms(video, None) if video else None
    format_name = str(fmt.get("format_name") or p.suffix.lstrip(".").lower())
    try:
        sample_rate = int(audio["sample_rate"]) if audio.get("sample_rate") is not None else None
        channels = int(audio["channels"]) if audio.get("channels") is not None else None
    except (TypeError, ValueError):
        sample_rate, channels = None, None
    return MediaInfo(
        path=str(p.resolve()),
        size_bytes=p.stat().st_size,
        duration_ms=audio_ms,
        audio_duration_ms=audio_ms,
        video_duration_ms=video_ms,
        has_audio=True,
        has_video=video is not None,
        format_name=format_name,
        audio_codec=str(audio.get("codec_name") or "") or None,
        sample_rate=sample_rate,
        channels=channels,
    )


def normalize_pauses(
    pauses: Iterable[Pause | tuple[int | float, int | float]],
    duration_ms: int,
) -> list[Pause]:
    """裁剪到 [0, D]、丢弃无效、按起点排序并合并重叠 / 相接的停顿（单位毫秒）。"""
    if duration_ms <= 0:
        return []
    raw: list[tuple[int, int]] = []
    for item in pauses:
        if isinstance(item, Pause):
            s, e = item.start_ms, item.end_ms
        else:
            s, e = item
        try:
            si, ei = int(round(float(s))), int(round(float(e)))
        except (TypeError, ValueError):
            continue
        si, ei = max(0, si), min(duration_ms, ei)
        if ei > si:
            raw.append((si, ei))
    raw.sort()
    merged: list[tuple[int, int]] = []
    for si, ei in raw:
        if merged and si <= merged[-1][1]:
            merged[-1] = (merged[-1][0], max(merged[-1][1], ei))
        else:
            merged.append((si, ei))
    return [Pause(s, e) for s, e in merged]


def detect_silences(
    path: str | os.PathLike,
    duration_ms: int,
    tools: MediaTools | None = None,
    *,
    noise_db: float = -35.0,
    min_silence_s: float = 0.28,
    timeout: float | None = None,
    cancel_event: threading.Event | None = None,
) -> list[Pause]:
    """用 FFmpeg silencedetect 找停顿，返回归一化后的区间（毫秒）。"""
    if duration_ms <= 0:
        return []
    tools = tools or resolve_tools()
    args = [
        tools.ffmpeg, "-hide_banner", "-nostats", "-nostdin", "-i", str(path),
        "-vn", "-map", "0:a:0",
        "-af", f"silencedetect=noise={noise_db}dB:d={min_silence_s}",
        "-f", "null", "-",
    ]
    code, _out, err = _run_capture(args, timeout=timeout, cancel_event=cancel_event)
    text = _decode(err)
    if code != 0:
        raise MediaError("静音分析失败：" + _last_meaningful_line(text))
    raw: list[tuple[float, float]] = []
    current: float | None = None
    for line in text.splitlines():
        m = _SILENCE_START_RE.search(line)
        if m:
            current = max(0.0, float(m.group(1)))
            continue
        m = _SILENCE_END_RE.search(line)
        if m and current is not None:
            end = float(m.group(1))
            if end > current:
                raw.append((current * 1000.0, end * 1000.0))
            current = None
    if current is not None:
        raw.append((current * 1000.0, float(duration_ms)))
    return normalize_pauses(
        [(int(round(s)), int(round(e))) for s, e in raw], duration_ms
    )


def decode_pcm(
    path: str | os.PathLike,
    tools: MediaTools | None = None,
    *,
    sample_rate: int = 8000,
    timeout: float | None = None,
    cancel_event: threading.Event | None = None,
) -> bytes:
    """用 FFmpeg 解码为单声道 16-bit 小端 PCM，供停顿、能量、声学特征与 Silero 共同复用。"""
    if sample_rate <= 0:
        raise ValueError("sample_rate 必须为正数")
    tools = tools or resolve_tools()
    args = [
        tools.ffmpeg, "-hide_banner", "-nostats", "-nostdin", "-loglevel", "error", "-i", str(path),
        "-vn", "-map", "0:a:0", "-ac", "1", "-ar", str(sample_rate),
        "-f", "s16le", "-",
    ]
    if cancel_event is not None and cancel_event.is_set():
        raise MediaCancelled("已取消")
    try:
        proc = subprocess.run(
            args,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            timeout=timeout,
            creationflags=_CREATE_NO_WINDOW if os.name == "nt" else 0,
        )
    except subprocess.TimeoutExpired as exc:
        raise MediaError("音频解码超时") from exc
    except OSError as exc:
        raise MediaError(f"启动音频解码失败：{exc}") from exc
    if cancel_event is not None and cancel_event.is_set():
        raise MediaCancelled("已取消")
    code, stdout, stderr = int(proc.returncode), proc.stdout or b"", proc.stderr or b""
    if code != 0:
        raise MediaError("音频解码失败：" + _last_meaningful_line(_decode(stderr)))
    if not stdout:
        raise MediaError("音频解码没有得到采样数据")
    return stdout[: len(stdout) // 2 * 2]


def silences_from_energy(
    energy: EnergyEnvelope,
    duration_ms: int,
    *,
    noise_db: float = -35.0,
    min_silence_s: float = 0.28,
) -> list[Pause]:
    """直接在已解码的能量包络上检测静音停顿，替代另跑一次 FFmpeg silencedetect。

    通过把相对阈值压低到无效水平，使 C++ / Python 停顿检测按 ``noise_db`` 绝对阈值工作。
    """
    if duration_ms <= 0 or energy is None or not energy.db:
        return []
    gaps = energy_pauses(
        energy,
        0,
        int(duration_ms),
        min_duration_ms=max(10, int(round(min_silence_s * 1000))),
        relative_drop_db=250.0,
        floor_db=float(noise_db),
        min_depth_db=0.0,
        deep_duration_ms=10**9,
        deep_depth_db=1000.0,
    )
    return normalize_pauses([(g.start_ms, min(int(duration_ms), g.end_ms)) for g in gaps], int(duration_ms))


def analyze_energy_envelope(
    path: str | os.PathLike,
    tools: MediaTools | None = None,
    *,
    sample_rate: int = 8000,
    frame_ms: int = 20,
    timeout: float | None = None,
    cancel_event: threading.Event | None = None,
) -> EnergyEnvelope:
    """用 FFmpeg 解码低采样率 PCM 并计算短时 RMS 能量包络（纯轻量 CPU 计算）。"""
    if sample_rate <= 0 or frame_ms <= 0:
        raise ValueError("sample_rate / frame_ms 必须为正数")
    stdout = decode_pcm(path, tools, sample_rate=sample_rate, timeout=timeout, cancel_event=cancel_event)
    return energy_envelope_from_pcm(stdout, sample_rate=sample_rate, frame_ms=frame_ms)


def energy_envelope_from_pcm(
    stdout: bytes, *, sample_rate: int = 8000, frame_ms: int = 20
) -> EnergyEnvelope:
    """从 16-bit 单声道 PCM 计算 RMS dB、真实峰值幅度和语音活动标记。"""
    usable = len(stdout) // 2 * 2
    if usable <= 0:
        raise MediaError("音频能量分析没有得到采样数据")
    samples = array("h")
    samples.frombytes(stdout[:usable])
    if sys.byteorder != "little":
        samples.byteswap()
    frame_samples = max(1, int(sample_rate * frame_ms / 1000))
    if _native is not None and sys.byteorder == "little" and len(samples) >= frame_samples:
        count = len(samples) // frame_samples
        levels_native, peaks_native = _native.rms_peak_frames(
            stdout[: count * frame_samples * 2], frame_samples
        )
        levels_tuple = tuple(float(v) for v in levels_native)
        peaks_tuple = tuple(float(v) for v in peaks_native)
        peak_db = max(levels_tuple) if levels_tuple else -120.0
        threshold = max(-60.0, peak_db - 38.0)
        return EnergyEnvelope(
            frame_ms=int(frame_ms), db=levels_tuple, peak=peaks_tuple,
            active=tuple(v >= threshold for v in levels_tuple),
        )
    numpy_module = _numpy_module()
    if numpy_module is not None and len(samples) >= frame_samples:
        # NumPy 向量化：一次完成全部帧的 RMS、真实峰值和 dB 计算。
        raw = numpy_module.frombuffer(stdout[:usable], dtype="<i2").astype(numpy_module.float32)
        count = len(raw) // frame_samples
        frames = raw[: count * frame_samples].reshape(count, frame_samples)
        rms_values = numpy_module.sqrt(numpy_module.mean(frames * frames, axis=1))
        levels_arr = 20.0 * numpy_module.log10(numpy_module.maximum(rms_values, 1.0) / 32768.0)
        peak_values = numpy_module.minimum(1.0, numpy_module.max(numpy_module.abs(frames), axis=1) / 32768.0)
        peak_db = float(numpy_module.max(levels_arr)) if len(levels_arr) else -120.0
        threshold = max(-60.0, peak_db - 38.0)
        return EnergyEnvelope(
            frame_ms=int(frame_ms),
            db=tuple(float(v) for v in levels_arr),
            peak=tuple(float(v) for v in peak_values),
            active=tuple(bool(v) for v in (levels_arr >= threshold)),
        )
    levels: list[float] = []
    peaks: list[float] = []
    total = len(samples)
    for offset in range(0, total, frame_samples):
        frame = samples[offset : offset + frame_samples]
        if not frame:
            break
        rms = math.sqrt(math.fsum(float(v) * v for v in frame) / len(frame))
        levels.append(20.0 * math.log10(max(rms, 1.0) / 32768.0))
        peaks.append(min(1.0, max(abs(int(v)) for v in frame) / 32768.0))
    peak_db = max(levels) if levels else -120.0
    threshold = max(-60.0, peak_db - 38.0)
    active = tuple(level >= threshold for level in levels)
    return EnergyEnvelope(
        frame_ms=int(frame_ms), db=tuple(levels), peak=tuple(peaks), active=active
    )


class EnergyEnvelopeBuilder:
    """流式 PCM 能量累计器：按任意字节块喂入，不在内存中保存完整 PCM。"""

    def __init__(self, *, sample_rate: int = 8000, frame_ms: int = 20):
        if sample_rate <= 0 or frame_ms <= 0:
            raise ValueError("sample_rate / frame_ms 必须为正数")
        self.sample_rate = int(sample_rate)
        self.frame_ms = int(frame_ms)
        self.frame_samples = max(1, int(self.sample_rate * self.frame_ms / 1000))
        self._frame_bytes = self.frame_samples * 2
        self._pending = bytearray()
        self._db: list[float] = []
        self._peak: list[float] = []
        self._peak_db = -120.0
        self._native_builder = None
        self._native_count = 0
        if _native is not None and sys.byteorder == "little" and hasattr(_native, "WaveformBuilder"):
            try:
                self._native_builder = _native.WaveformBuilder(self.frame_samples)
            except Exception:
                self._native_builder = None

    def feed(self, data: bytes | bytearray | memoryview) -> int:
        """喂入 little-endian int16 PCM 块，返回本次新完成的帧数。"""
        if not data:
            return 0
        if self._native_builder is not None:
            count = int(self._native_builder.feed(data))
            self._native_count += count
            return count
        self._pending.extend(data)
        count = len(self._pending) // self._frame_bytes
        if count <= 0:
            return 0
        take = count * self._frame_bytes
        raw = bytes(self._pending[:take])
        del self._pending[:take]
        chunk = energy_envelope_from_pcm(raw, sample_rate=self.sample_rate, frame_ms=self.frame_ms)
        self._peak_db = max(self._peak_db, max(chunk.db, default=-120.0))
        self._db.extend(chunk.db)
        self._peak.extend(chunk.peak)
        return len(chunk.db)

    @property
    def frame_count(self) -> int:
        return self._native_count if self._native_builder is not None else len(self._db)

    def finish(self) -> EnergyEnvelope | None:
        if self._native_builder is not None:
            db_bytes, peak_bytes, active_bytes, count = self._native_builder.finish()
            if count <= 0:
                return None
            db_arr = array("f"); db_arr.frombytes(db_bytes)
            peak_arr = array("f"); peak_arr.frombytes(peak_bytes)
            if sys.byteorder != "little":
                db_arr.byteswap(); peak_arr.byteswap()
            active = tuple(
                bool(active_bytes[i // 8] & (1 << (i % 8))) for i in range(count)
            )
            return EnergyEnvelope(
                frame_ms=self.frame_ms,
                db=tuple(float(v) for v in db_arr),
                peak=tuple(float(v) for v in peak_arr),
                active=active,
            )
        if not self._db:
            return None
        # 尾部不足一帧的字节忽略（小于 20 ms）
        threshold = max(-60.0, max(self._db) - 38.0)
        return EnergyEnvelope(
            frame_ms=self.frame_ms, db=tuple(self._db), peak=tuple(self._peak),
            active=tuple(level >= threshold for level in self._db),
        )


def waveform_cache_file(
    cache_dir: str | os.PathLike, media_path: str | os.PathLike, *, size: int, mtime_ns: int
) -> Path:
    key = f"{os.path.normcase(os.path.abspath(str(media_path)))}|{int(size)}|{int(mtime_ns)}"
    digest = hashlib.sha256(key.encode("utf-8", "surrogatepass")).hexdigest()[:32]
    return Path(cache_dir) / f"waveform-{digest}.fvwave"


def load_waveform_cache(
    cache_dir: str | os.PathLike, media_path: str | os.PathLike, *, size: int, mtime_ns: int
) -> EnergyEnvelope | None:
    path = waveform_cache_file(cache_dir, media_path, size=size, mtime_ns=mtime_ns)
    try:
        raw = path.read_bytes()
        if len(raw) < 16 or raw[:8] != b"FVWAVE02":
            return None
        frame_ms, count = struct.unpack_from("<II", raw, 8)
        expected = 16 + count * 8 + (count + 7) // 8
        if frame_ms <= 0 or count <= 0 or len(raw) != expected:
            return None
        db_arr = array("f"); db_arr.frombytes(raw[16 : 16 + count * 4])
        peak_arr = array("f"); peak_arr.frombytes(raw[16 + count * 4 : 16 + count * 8])
        if sys.byteorder != "little":
            db_arr.byteswap(); peak_arr.byteswap()
        active_raw = raw[16 + count * 8 :]
        active = tuple(bool(active_raw[i // 8] & (1 << (i % 8))) for i in range(count))
        return EnergyEnvelope(
            frame_ms=frame_ms, db=tuple(float(v) for v in db_arr),
            peak=tuple(float(v) for v in peak_arr), active=active,
        )
    except (OSError, ValueError, TypeError, struct.error):
        return None


def save_waveform_cache(
    cache_dir: str | os.PathLike,
    media_path: str | os.PathLike,
    envelope: EnergyEnvelope,
    *,
    size: int,
    mtime_ns: int,
) -> Path:
    cache_dir = Path(cache_dir)
    cache_dir.mkdir(parents=True, exist_ok=True)
    path = waveform_cache_file(cache_dir, media_path, size=size, mtime_ns=mtime_ns)
    count = len(envelope.db)
    db_arr = array("f", envelope.db)
    peak_arr = array("f", envelope.peak if len(envelope.peak) == count else (0.0,) * count)
    if sys.byteorder != "little":
        db_arr.byteswap(); peak_arr.byteswap()
    active = bytearray((count + 7) // 8)
    for i, flag in enumerate(envelope.active[:count]):
        if flag:
            active[i // 8] |= 1 << (i % 8)
    payload = b"FVWAVE02" + struct.pack("<II", int(envelope.frame_ms), count) + db_arr.tobytes() + peak_arr.tobytes() + bytes(active)
    tmp = path.with_suffix(".tmp")
    tmp.write_bytes(payload)
    os.replace(tmp, path)
    cleanup_waveform_cache(cache_dir)
    return path


def cleanup_waveform_cache(
    cache_dir: str | os.PathLike, *, max_files: int = 128, max_age_days: float = 30.0
) -> int:
    """按最近修改时间清理过期 / 超量的波形缓存，返回删除数量。"""
    directory = Path(cache_dir)
    if not directory.is_dir():
        return 0
    now = time.time()
    max_age = max(0.0, float(max_age_days)) * 86400.0
    entries: list[tuple[float, Path]] = []
    removed = 0
    try:
        candidates = list(directory.glob("waveform-*.fvwave")) + list(directory.glob("waveform-*.json"))
    except OSError:
        return 0
    for path in candidates:
        try:
            mtime = path.stat().st_mtime
        except OSError:
            continue
        if max_age > 0 and now - mtime > max_age:
            try:
                path.unlink()
                removed += 1
                continue
            except (OSError, SystemExit):
                pass
        entries.append((mtime, path))
    entries.sort(key=lambda item: item[0], reverse=True)
    for _mtime, path in entries[max(1, int(max_files)):]:
        try:
            path.unlink()
            removed += 1
        except (OSError, SystemExit):
            pass
    return removed


def energy_valleys(
    energy: EnergyEnvelope | None,
    start_ms: int,
    end_ms: int,
    *,
    min_drop_db: float = 6.0,
    window_ms: int = 140,
    min_sep_ms: int = 90,
) -> tuple[EnergyValley, ...]:
    """从能量包络中找出明显的局部低谷（换气 / 弱停顿候选边界）。"""
    if energy is None or energy.frame_ms <= 0 or len(energy.db) < 5:
        return ()
    frame = energy.frame_ms
    levels = energy.db
    n = len(levels)
    win = max(2, int(round(window_ms / frame)))
    first = max(2, int(start_ms // frame))
    last = min(n - 3, int(math.ceil(end_ms / frame)) - 1)
    if last < first:
        return ()
    if _native is not None and sys.byteorder == "little":
        found = _native.find_energy_valleys(
            energy.db_bytes(), int(frame), int(start_ms), int(end_ms),
            int(win), int(min_sep_ms), float(min_drop_db),
        )
        return tuple(EnergyValley(int(t), float(db)) for t, db in found)
    candidates: list[EnergyValley] = []
    for i in range(first, last + 1):
        center = levels[i]
        if center > levels[i - 1] + 1e-6 or center > levels[i + 1] + 1e-6:
            continue
        left_peak = max(levels[max(0, i - win) : i])
        right_peak = max(levels[i + 1 : min(n, i + win + 1)])
        drop = min(left_peak, right_peak) - center
        if drop < min_drop_db:
            continue
        time_ms = i * frame + frame // 2
        if start_ms + 60 <= time_ms <= end_ms - 60:
            candidates.append(EnergyValley(time_ms, center))
    if not candidates:
        return ()
    # 合并过近的候选，保留能量更低的那个
    filtered: list[EnergyValley] = []
    for item in candidates:
        if filtered and item.time_ms - filtered[-1].time_ms < min_sep_ms:
            if item.db < filtered[-1].db:
                filtered[-1] = item
        else:
            filtered.append(item)
    return tuple(filtered)


def energy_pauses(
    energy: EnergyEnvelope | None,
    start_ms: int,
    end_ms: int,
    *,
    min_duration_ms: int = 80,
    relative_drop_db: float = 36.0,
    floor_db: float = -62.0,
    min_depth_db: float = 12.0,
    deep_duration_ms: int = 20,
    deep_depth_db: float = 70.0,
) -> tuple[EnergyPause, ...]:
    """从能量包络提取低能量停顿段（不依赖 FFmpeg silencedetect）。

    阈值取片段内峰值下降 ``relative_drop_db`` 与 ``floor_db`` 中较高者，
    以适配不同录制音量。普通停顿需持续 ``min_duration_ms``；极深且短的
    数字静音（例如 20–60 ms）按 ``deep_duration_ms`` / ``deep_depth_db`` 放宽。
    结果按时间排序，间隔不超过 40 ms 的相邻低能量段会合并。
    """
    if energy is None or not energy.db or energy.frame_ms <= 0:
        return ()
    frame = int(energy.frame_ms)
    levels = energy.db
    if _native is not None and sys.byteorder == "little" and hasattr(_native, "find_energy_pauses"):
        found = _native.find_energy_pauses(
            energy.db_bytes(), frame, int(start_ms), int(end_ms),
            int(min_duration_ms), float(relative_drop_db), float(floor_db),
            float(min_depth_db), int(deep_duration_ms), float(deep_depth_db),
        )
        return tuple(EnergyPause(int(s), int(e), float(minimum), float(peak)) for s, e, minimum, peak in found)
    n = len(levels)
    f0 = max(0, int(start_ms // frame))
    f1 = min(n, int(math.ceil(end_ms / frame)))
    if f1 <= f0:
        return ()
    peak_db = max(levels[f0:f1])
    threshold = max(peak_db - relative_drop_db, floor_db)
    raw: list[tuple[int, int, float, float]] = []
    i = f0
    while i < f1:
        if levels[i] <= threshold:
            j = i
            minimum = float(levels[i])
            while j + 1 < f1 and levels[j + 1] <= threshold:
                j += 1
                minimum = min(minimum, float(levels[j]))
            s = max(int(start_ms), i * frame)
            e = min(int(end_ms), (j + 1) * frame)
            # 包络按帧取整，结尾可能比媒体短不到一帧；若末帧仍在低能量段，
            # 把这段静音延伸到 end_ms，避免在片尾留下十几毫秒伪“语音”。
            if j + 1 >= n:
                e = int(end_ms)
            dur = e - s
            depth = peak_db - minimum
            if (dur >= min_duration_ms and depth >= min_depth_db) or (
                dur >= deep_duration_ms and depth >= deep_depth_db
            ):
                raw.append((s, e, minimum, peak_db))
            i = j + 1
        else:
            i += 1
    if not raw:
        return ()
    merged: list[tuple[int, int, float, float]] = []
    for s, e, minimum, peak in raw:
        if merged and s - merged[-1][1] <= 40:
            ps, pe, pmin, ppeak = merged[-1]
            merged[-1] = (ps, e, min(pmin, minimum), max(ppeak, peak))
        else:
            merged.append((s, e, minimum, peak))
    return tuple(EnergyPause(s, e, minimum, peak) for s, e, minimum, peak in merged)


def plan_chunks(
    duration_ms: int,
    pauses: Iterable[Pause | tuple[int | float, int | float]] = (),
    *,
    target_ms: int = 12_000,
    max_ms: int = 24_000,
    min_ms: int = 1_000,
) -> list[Chunk]:
    """按停顿中点切分；覆盖完整、无重叠、无遗漏，且每片 0 < 长度 ≤ max_ms。"""
    if duration_ms <= 0:
        raise ValueError("duration_ms 必须为正数")
    if min_ms <= 0 or target_ms < min_ms or max_ms < min_ms or target_ms > max_ms:
        raise ValueError("分片参数不合法")
    normalized = normalize_pauses(pauses, duration_ms)
    cuts = sorted({
        p.start_ms + (p.end_ms - p.start_ms) // 2
        for p in normalized
        if 0 < p.start_ms + (p.end_ms - p.start_ms) // 2 < duration_ms
    })
    chunks: list[Chunk] = []
    start = 0
    while start < duration_ms:
        remaining = duration_ms - start
        if remaining <= max_ms:
            end = duration_ms
        else:
            low = start + min_ms
            high = min(start + max_ms, duration_ms - min_ms)
            if high > low:
                options = [c for c in cuts if low <= c <= high]
            else:
                options = []
            if options:
                end = min(options, key=lambda c: abs(c - (start + target_ms)))
            elif remaining <= max_ms + min_ms:
                end = start + remaining // 2
            else:
                end = start + max_ms
        if end <= start or end > duration_ms:
            raise AssertionError("分片算法产生无效边界")
        chunks.append(Chunk(len(chunks), start, end))
        start = end
        if len(chunks) > duration_ms // max(1, min_ms) + 4:
            raise AssertionError("分片数量异常")
    # 覆盖不变量
    if not chunks or chunks[0].start_ms != 0 or chunks[-1].end_ms != duration_ms:
        raise AssertionError("分片未完整覆盖")
    for i, c in enumerate(chunks):
        if c.end_ms <= c.start_ms or c.end_ms - c.start_ms > max_ms:
            raise AssertionError("分片长度无效")
        if i and c.start_ms != chunks[i - 1].end_ms:
            raise AssertionError("分片出现空隙或重叠")
    return chunks


def pauses_for_chunk(pauses: Iterable[Pause], start_ms: int, end_ms: int) -> list[Pause]:
    out: list[Pause] = []
    for p in normalize_pauses(pauses, max(1, end_ms)):
        s, e = max(p.start_ms, start_ms), min(p.end_ms, end_ms)
        if e > s:
            out.append(Pause(s, e))
    return out


def inspect_wav(path: str | os.PathLike) -> WavInfo:
    p = Path(path)
    try:
        with wave.open(str(p), "rb") as w:
            channels = w.getnchannels()
            width = w.getsampwidth() * 8
            rate = w.getframerate()
            frames = w.getnframes()
            compression = w.getcomptype()
    except (OSError, wave.Error, EOFError) as exc:
        raise MediaError(f"读取 WAV 失败：{exc}") from exc
    if compression != "NONE":
        raise MediaError("WAV 不是未压缩 PCM")
    duration_ms = int(round(frames / float(rate) * 1000)) if rate else 0
    return WavInfo(channels, width, rate, frames, duration_ms, p.stat().st_size)


def extract_chunk_wav(
    source: str | os.PathLike,
    chunk: Chunk,
    out_path: str | os.PathLike,
    tools: MediaTools | None = None,
    *,
    total_duration_ms: int,
    timeout: float | None = 180.0,
    cancel_event: threading.Event | None = None,
) -> ExtractedChunk:
    """抽取单片为 WAV，并按方案 5.3 做二次校验。"""
    tools = tools or resolve_tools()
    out = Path(out_path)
    out.parent.mkdir(parents=True, exist_ok=True)
    planned_ms = chunk.end_ms - chunk.start_ms
    if planned_ms <= 0:
        raise MediaError("片段时长无效")
    args = [
        tools.ffmpeg, "-hide_banner", "-loglevel", "error", "-nostdin", "-y",
        "-ss", f"{chunk.start_ms / 1000:.3f}",
        "-t", f"{planned_ms / 1000:.3f}",
        "-i", str(source),
        "-map", "0:a:0", "-vn", "-sn", "-dn",
        "-ac", "1", "-ar", str(TARGET_SAMPLE_RATE),
        "-c:a", "pcm_s16le", "-f", "wav", str(out),
    ]
    code, _stdout, stderr = _run_capture(args, timeout=timeout, cancel_event=cancel_event)
    if code != 0:
        raise MediaError(f"提取第 {chunk.index + 1} 段音频失败：" + _last_meaningful_line(_decode(stderr)))
    if not out.is_file() or out.stat().st_size <= 44:
        raise MediaError(f"第 {chunk.index + 1} 段音频抽取后为空")
    wav = inspect_wav(out)
    if wav.channels != 1 or wav.sample_width_bits != 16 or wav.sample_rate != TARGET_SAMPLE_RATE:
        raise MediaError("抽取的 WAV 不是预期的 16 kHz / 16-bit / 单声道")
    if wav.frames <= 0:
        raise MediaError(f"第 {chunk.index + 1} 段音频没有采样数据")
    if wav.size_bytes > MAX_AUDIO_BYTES:
        raise MediaError("音频片段超过接口 8 MiB 限制")
    if wav.duration_ms > MAX_AUDIO_MS:
        raise MediaError("音频片段超过接口 120 秒限制")
    tolerance = max(120, int(round(planned_ms * 0.02)))
    effective_end = chunk.end_ms
    if abs(wav.duration_ms - planned_ms) > tolerance:
        # 只有最后一片允许因音轨真实提前结束而缩短；其他情况视为异常。
        if chunk.end_ms >= total_duration_ms and wav.duration_ms < planned_ms:
            effective_end = chunk.start_ms + wav.duration_ms
            if effective_end <= chunk.start_ms:
                raise MediaError(f"第 {chunk.index + 1} 段音频时长异常")
        else:
            raise MediaError(
                f"第 {chunk.index + 1} 段音频时长与计划不符（计划 {planned_ms} ms，实际 {wav.duration_ms} ms）"
            )
    return ExtractedChunk(
        chunk=chunk,
        effective_end_ms=effective_end,
        path=out,
        wav=wav,
        adjusted_end=(effective_end != chunk.end_ms),
    )
