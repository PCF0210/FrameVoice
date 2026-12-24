from __future__ import annotations

import math
import random
from array import array

import pytest

from framevoice.core import media as media_module
from framevoice.core.acoustic import AcousticFeatures, acoustic_features_from_pcm


def _synthetic_syllables_pcm(centers_ms, total_ms=3000, rate=8000, dur_ms=160, freq=200.0):
    """在给定中心时刻生成类似音节（谐波 + 包络）的测试音频。"""
    n = int(rate * total_ms / 1000)
    buf = [0.0] * n
    for center in centers_ms:
        start_ms = center - dur_ms / 2
        i0 = int(start_ms * rate / 1000)
        i1 = int((start_ms + dur_ms) * rate / 1000)
        length = max(1, i1 - i0)
        for i in range(max(0, i0), min(n, i1)):
            phase = (i - i0) / rate
            env = 0.5 - 0.5 * math.cos(2 * math.pi * (i - i0) / length)
            buf[i] += 0.22 * env * (
                math.sin(2 * math.pi * freq * phase)
                + 0.6 * math.sin(2 * math.pi * 2.0 * freq * phase)
                + 0.3 * math.sin(2 * math.pi * 3.0 * freq * phase)
            )
    samples = array("h")
    for v in buf:
        samples.append(max(-32767, min(32767, int(v * 32767))))
    return samples.tobytes()


def _native_ready() -> bool:
    return (
        media_module._native is not None
        and hasattr(media_module._native, "analyze_acoustic")
    )


def test_acoustic_features_detect_syllable_nuclei_and_vad():
    if not _native_ready():
        pytest.skip("C++ native acoustic extension not built on this machine")
    centers = [500, 760, 1020, 1280, 2100, 2360, 2620]
    pcm = _synthetic_syllables_pcm(centers, total_ms=3200)
    feats = acoustic_features_from_pcm(pcm, sample_rate=8000)
    assert feats is not None
    assert feats.frame_ms == 10
    assert len(feats.db) == len(feats.onset) == len(feats.active)
    assert len(feats.db) >= 300
    # 每个音节附近应检测到一个音节核（10ms 帧量化 + 峰值平滑误差在 40ms 内）
    times = list(feats.nuclei_times_ms)
    for center in centers:
        assert any(abs(t - center) <= 40 for t in times), (center, times)
    # 音节之间的静音段应被判为非活动，语音段为活动
    assert feats.is_active_at(640) is False
    assert feats.is_active_at(510) is True
    assert 0.2 < sum(feats.active) / len(feats.active) < 0.7
    # 能量包络可直接交给对齐器使用
    env = feats.energy_envelope()
    assert env.frame_ms == 10 and len(env.db) == len(feats.db)
    assert env.peak == ()


def test_acoustic_features_between_and_inactive_frames():
    feats = AcousticFeatures(
        frame_ms=10,
        db=(-20.0,) * 10,
        onset=(0.0,) * 10,
        active=(False,) * 5 + (True,) * 5,
        nuclei_times_ms=(120, 260, 410),
        nuclei_strengths=(5.0, 6.0, 4.0),
    )
    assert feats.nuclei_between(100, 300) == [(120, 5.0), (260, 6.0)]
    assert feats.is_active_at(20) is False
    assert feats.is_active_at(80) is True


def test_spectral_flatness_and_band_valley_reject_noise():
    if not _native_ready():
        pytest.skip("C++ native acoustic extension not built on this machine")
    pcm = _synthetic_syllables_pcm([500, 760], total_ms=1200)
    feats = acoustic_features_from_pcm(pcm, sample_rate=8000)
    assert feats is not None
    assert len(feats.flatness) == len(feats.band_db) == len(feats.db)
    # 音节间语音频带能量谷应落在两音节之间（约 630ms）
    valley = feats.band_valley_between(500, 760)
    assert valley is not None and 560 <= valley <= 700
    # 白噪声谱平坦度高，不应被判为语音活动
    rng = random.Random(7)
    noise = array("h", (int(rng.uniform(-0.08, 0.08) * 32767) for _ in range(8000)))
    noisy = acoustic_features_from_pcm(noise.tobytes(), sample_rate=8000)
    assert noisy is not None
    assert sum(noisy.active) / len(noisy.active) < 0.1


def test_acoustic_features_fall_back_without_native(monkeypatch):
    monkeypatch.setattr(media_module, "_native", None)
    pcm = _synthetic_syllables_pcm([500], total_ms=800)
    assert acoustic_features_from_pcm(pcm, sample_rate=8000) is None


def test_silero_native_matches_reference_and_cache_roundtrip(work_tmp):
    from framevoice.core.acoustic import (
        acoustic_cache_file,
        load_acoustic_cache,
        save_acoustic_cache,
    )
    from framevoice.core.silero_vad import silero_window_probs, weights_path

    assert weights_path().is_file(), "silero_vad.bin weights should be bundled"
    samples = []
    for i in range(2048):
        t = i / 8000.0
        if 128 <= i < 1024:
            v = 0.2 * (math.sin(2 * math.pi * 170 * t) + 0.6 * math.sin(2 * math.pi * 340 * t)
                       + 0.4 * math.sin(2 * math.pi * 850 * t) + 0.25 * math.sin(2 * math.pi * 1700 * t))
        elif 1152 <= i < 1900:
            v = 0.2 * (math.sin(2 * math.pi * 210 * t) + 0.5 * math.sin(2 * math.pi * 420 * t)
                       + 0.35 * math.sin(2 * math.pi * 980 * t))
        else:
            v = 0.0
        samples.append(int(round(v * 32767)))
    pcm = array("h", samples).tobytes()
    res = silero_window_probs(pcm, 8000)
    assert res is not None
    probs, win_ms = res
    assert win_ms == 32 and len(probs) == 8
    golden = [0.1118, 0.13614, 0.09428, 0.05576, 0.44123, 0.24453, 0.14431, 0.21737]
    for got, exp in zip(probs, golden):
        assert abs(got - exp) < 1e-4, (list(probs), golden)

    if not _native_ready():
        pytest.skip("native extension not available")
    feats = acoustic_features_from_pcm(pcm, sample_rate=8000)
    assert feats is not None
    assert isinstance(feats.db, array) and isinstance(feats.silero_prob, array)
    cache_path = acoustic_cache_file(work_tmp, work_tmp / "fake.wav", size=123, mtime_ns=456)
    assert cache_path.name != acoustic_cache_file(work_tmp, work_tmp / "fake.wav", size=123, mtime_ns=457).name
    save_acoustic_cache(cache_path, feats)
    loaded = load_acoustic_cache(cache_path)
    assert loaded is not None
    assert list(loaded.db) == list(feats.db)
    assert list(loaded.silero_prob) == list(feats.silero_prob)
    assert loaded.nuclei_times_ms == feats.nuclei_times_ms
    assert list(loaded.active) == list(feats.active)
    # 损坏文件安全返回 None
    cache_path.write_bytes(b"corrupted")
    assert load_acoustic_cache(cache_path) is None


def test_silero_reliable_self_calibration_gate():
    # 能量活动段里 Silero 一致判为非语音 → 不触发 Silero 停顿候选
    feats = AcousticFeatures(
        frame_ms=10, db=(-20.0,) * 200, onset=(0.0,) * 200, active=(True,) * 200,
        nuclei_times_ms=(100, 300, 500), nuclei_strengths=(5.0,) * 3,
        silero_prob=tuple([0.02] * 200),
    )
    assert feats.silero_reliable() is False
    # 一半以上认同 → 可信
    probs = tuple([0.9] * 120 + [0.02] * 80)
    feats2 = AcousticFeatures(
        frame_ms=10, db=(-20.0,) * 200, onset=(0.0,) * 200, active=(True,) * 200,
        nuclei_times_ms=(100, 300, 500), nuclei_strengths=(5.0,) * 3,
        silero_prob=probs,
    )
    assert feats2.silero_reliable() is True
