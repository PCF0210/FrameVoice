from __future__ import annotations

import array
import math
import os
import random
import subprocess
import time
import wave

import pytest

from framevoice.core.media import (
    Chunk,
    EnergyEnvelope,
    EnergyEnvelopeBuilder,
    MediaError,
    Pause,
    analyze_energy_envelope,
    detect_silences,
    energy_pauses,
    energy_valleys,
    energy_envelope_from_pcm,
    cleanup_waveform_cache,
    load_waveform_cache,
    save_waveform_cache,
    extract_chunk_wav,
    inspect_wav,
    normalize_pauses,
    pauses_for_chunk,
    plan_chunks,
    probe_media,
    resolve_tools,
)


def write_tone_wav(path, segments, total_ms=6000, rate=16000):
    """segments: [(start_ms, end_ms, frequency)] 之外为真正的数字静音。"""
    samples = array.array("h")
    for i in range(int(rate * total_ms / 1000)):
        t = i * 1000 / rate
        value = 0.0
        for a, b, f in segments:
            if a <= t < b:
                value = 0.25 * math.sin(2 * math.pi * f * i / rate)
                break
        samples.append(int(value * 32767))
    with wave.open(str(path), "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(rate)
        w.writeframes(samples.tobytes())


def test_normalize_pauses_clip_sort_and_merge():
    pauses = normalize_pauses(
        [(500, 900), (0, 100), (700, 1300), (1990, 2500), (100, 50), (-20, 40), (950, 1000)],
        2000,
    )
    assert pauses == [Pause(0, 100), Pause(500, 1300), Pause(1990, 2000)]
    assert normalize_pauses([], 1000) == []


def test_plan_chunks_short_and_empty_pauses():
    assert plan_chunks(5000) == [Chunk(0, 0, 5000)]
    assert plan_chunks(24000) == [Chunk(0, 0, 24000)]
    with pytest.raises(ValueError):
        plan_chunks(0)
    with pytest.raises(ValueError):
        plan_chunks(10000, target_ms=50, max_ms=20000, min_ms=100)
    with pytest.raises(ValueError):
        plan_chunks(10000, target_ms=15000, max_ms=10000, min_ms=1000)


def test_plan_chunks_prefers_silence_midpoint_near_target():
    pauses = [Pause(8000, 10_000)]
    chunks = plan_chunks(60_000, pauses, target_ms=12_000, max_ms=24_000, min_ms=1000)
    assert chunks[0].end_ms == 9000
    assert all(c.end_ms - c.start_ms <= 24_000 for c in chunks)
    assert len(chunks) >= 3


def test_plan_chunks_has_no_tiny_tail_and_respects_candidate_window():
    chunks = plan_chunks(24_100)
    assert len(chunks) == 2
    assert 0 < chunks[0].end_ms < 24_100
    assert 24_100 - chunks[0].end_ms >= 1000
    assert all(c.end_ms - c.start_ms <= 24_000 for c in chunks)

    # 静音中点离当前 start 太近（会短于 min）时不能选它。
    chunks = plan_chunks(30_000, [Pause(300, 400)], target_ms=12_000, max_ms=24_000, min_ms=1000)
    assert chunks[0].end_ms != 350


def test_plan_chunks_invariants_randomized():
    rng = random.Random(20261222)
    for _ in range(80):
        duration = rng.randrange(1000, 180_000)
        raw = []
        for _ in range(rng.randrange(0, 20)):
            a = rng.randrange(0, duration)
            b = rng.randrange(0, duration)
            if a > b:
                a, b = b, a
            raw.append(Pause(a, b))
        chunks = plan_chunks(duration, raw)
        assert chunks[0].start_ms == 0
        assert chunks[-1].end_ms == duration
        assert all(c.end_ms > c.start_ms for c in chunks)
        assert all(c.end_ms - c.start_ms <= 24_000 for c in chunks)
        assert all(chunks[i].start_ms == chunks[i - 1].end_ms for i in range(1, len(chunks)))


def test_pauses_for_chunk_clips():
    pauses = [Pause(0, 2000), Pause(3000, 5000), Pause(8000, 9000)]
    assert pauses_for_chunk(pauses, 1500, 6500) == [Pause(1500, 2000), Pause(3000, 5000)]
    assert pauses_for_chunk(pauses, 2000, 3000) == []


def test_detect_silences_probe_and_extract_on_real_ffmpeg(work_tmp):
    tools = resolve_tools()
    wav = work_tmp / "tone.wav"
    write_tone_wav(wav, [(0, 1200, 440), (1800, 3200, 660), (4000, 6000, 880)], 6000)
    info = probe_media(wav, tools)
    assert info.duration_ms == 6000
    assert info.has_audio is True and info.has_video is False
    assert info.sample_rate == 16000 and info.channels == 1
    pauses = detect_silences(wav, info.duration_ms, tools, noise_db=-35, min_silence_s=0.28)
    assert len(pauses) == 2
    assert abs(pauses[0].start_ms - 1200) <= 40 and abs(pauses[0].end_ms - 1800) <= 40
    assert abs(pauses[1].start_ms - 3200) <= 40 and abs(pauses[1].end_ms - 4000) <= 40

    chunks = plan_chunks(info.duration_ms, pauses, target_ms=3000, max_ms=4000, min_ms=800)
    assert len(chunks) >= 2
    for chunk in chunks[:2]:
        out = work_tmp / f"part_{chunk.index}.wav"
        extracted = extract_chunk_wav(wav, chunk, out, tools, total_duration_ms=info.duration_ms)
        assert extracted.wav.channels == 1
        assert extracted.wav.sample_width_bits == 16
        assert extracted.wav.sample_rate == 16000
        assert extracted.wav.frames > 0
        assert extracted.wav.size_bytes <= 8 * 1024 * 1024
        expected = chunk.end_ms - chunk.start_ms
        assert abs(extracted.wav.duration_ms - expected) <= max(120, round(expected * 0.02))


def test_analyze_energy_envelope_finds_real_soft_dip(work_tmp):
    tools = resolve_tools()
    wav = work_tmp / "soft_dip.wav"
    rate = 16000
    total_ms = 4000
    samples = array.array("h")
    for i in range(int(rate * total_ms / 1000)):
        t = i * 1000.0 / rate
        amplitude = 0.025 if 1900 <= t < 2050 else 0.25
        samples.append(int(amplitude * 32767 * math.sin(2 * math.pi * 220 * i / rate)))
    with wave.open(str(wav), "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(rate)
        w.writeframes(samples.tobytes())
    env = analyze_energy_envelope(wav, tools, frame_ms=20)
    assert env.frame_ms == 20
    assert 190 <= len(env.db) <= 205
    assert len(env.peak) == len(env.db) == len(env.active)
    assert max(env.peak) > 0.2 and any(env.active)
    valleys = energy_valleys(env, 0, total_ms)
    assert valleys
    assert any(abs(v.time_ms - 1980) <= 80 for v in valleys)
    # 低谷确实比正常语音段明显更弱
    dip_frame = min(range(len(env.db)), key=lambda i: abs((i * 20 + 10) - 1980))
    assert env.db[dip_frame] < env.db[dip_frame - 25] - 12


def test_energy_valleys_synthetic_levels():
    levels = [-18.0] * 500
    for frame in (125, 260, 380):
        levels[frame] = -45.0
    env = EnergyEnvelope(frame_ms=20, db=tuple(levels))
    valleys = energy_valleys(env, 0, 10000)
    assert [v.time_ms for v in valleys] == [2510, 5210, 7610]
    assert energy_valleys(None, 0, 10000) == ()
    assert energy_valleys(env, 0, 30) == ()


def test_energy_pauses_extracts_short_and_deep_low_runs():
    levels = [-16.0] * 400
    for frame in range(50, 60):  # 200 ms 普通短停顿
        levels[frame] = -65.0
    for frame in (200, 201):  # 40 ms 极深数字静音（低能量 + 大落差）
        levels[frame] = -90.0
    levels[399] = -90.0  # 末帧低能量，用于验证片尾按实际时长延伸
    env = EnergyEnvelope(frame_ms=20, db=tuple(levels))
    gaps = energy_pauses(env, 0, 8015)
    assert [(g.start_ms, g.end_ms) for g in gaps] == [(1000, 1200), (4000, 4040), (7980, 8015)]
    assert gaps[0].duration_ms == 200 and gaps[0].depth_db == pytest.approx(49.0)
    # 单帧浅谷不属于停顿，避免把普通能量低谷误当静音。
    shallow = [-18.0] * 100
    shallow[50] = -45.0
    assert energy_pauses(EnergyEnvelope(frame_ms=20, db=tuple(shallow)), 0, 2000) == ()
    assert energy_pauses(None, 0, 2000) == ()
    assert energy_pauses(env, 500, 500) == ()


def test_native_and_python_energy_pause_detection_agree(monkeypatch):
    import framevoice.core.media as media_module

    if media_module._native is None or not hasattr(media_module._native, "find_energy_pauses"):
        pytest.skip("C++ native waveform extension not built on this machine")
    levels = [-16.0] * 400
    for frame in range(50, 60):
        levels[frame] = -65.0
    for frame in (200, 201):
        levels[frame] = -90.0
    levels[399] = -90.0
    env = EnergyEnvelope(frame_ms=20, db=tuple(levels))
    native = energy_pauses(env, 0, 8015)
    monkeypatch.setattr(media_module, "_native", None)
    python_result = energy_pauses(env, 0, 8015)
    assert native == python_result and native


def test_native_and_python_energy_valley_detection_agree(monkeypatch):
    import framevoice.core.media as media_module

    if media_module._native is None:
        pytest.skip("C++ native waveform extension not built on this machine")
    levels = [-22.0] * 300
    for frame, value in ((40, -40.0), (95, -35.0), (180, -48.0), (260, -33.0)):
        levels[frame] = value
    env = EnergyEnvelope(frame_ms=20, db=tuple(levels))
    native = media_module.energy_valleys(env, 0, 6000, min_drop_db=6.0, window_ms=140, min_sep_ms=90)
    monkeypatch.setattr(media_module, "_native", None)
    python_result = media_module.energy_valleys(env, 0, 6000, min_drop_db=6.0, window_ms=140, min_sep_ms=90)
    assert native == python_result and native


def test_waveform_cache_roundtrip_and_invalidation(work_tmp):
    media = work_tmp / "clip.mp4"
    env = EnergyEnvelope(
        frame_ms=20, db=(-30.0, -12.0, -8.0), peak=(0.2, 0.8, 0.5),
        active=(True, True, True),
    )
    path = save_waveform_cache(work_tmp / "cache", media, env, size=123, mtime_ns=456)
    assert path.is_file() and path.suffix == ".fvwave"
    assert path.read_bytes().startswith(b"FVWAVE02")
    loaded = load_waveform_cache(work_tmp / "cache", media, size=123, mtime_ns=456)
    assert loaded is not None
    assert loaded.frame_ms == 20 and loaded.db == pytest.approx(env.db, abs=1e-4)
    assert loaded.peak == pytest.approx(env.peak, abs=1e-5) and loaded.active == env.active
    # 文件大小或修改时间变化后缓存失效
    assert load_waveform_cache(work_tmp / "cache", media, size=124, mtime_ns=456) is None
    assert load_waveform_cache(work_tmp / "cache", media, size=123, mtime_ns=457) is None


def test_native_numpy_and_python_waveform_implementations_agree(monkeypatch):
    import framevoice.core.media as media_module

    if media_module._native is None:
        pytest.skip("C++ native waveform extension not built on this machine")
    samples = array.array("h")
    for frame in range(6):
        amp = 20000 if frame % 3 else 0
        for i in range(160):
            samples.append(int(amp * math.sin(2 * math.pi * 220 * (frame * 160 + i) / 8000)))
    pcm = samples.tobytes()
    native = energy_envelope_from_pcm(pcm, sample_rate=8000, frame_ms=20)
    monkeypatch.setattr(media_module, "_native", None)
    numpy_env = energy_envelope_from_pcm(pcm, sample_rate=8000, frame_ms=20)
    monkeypatch.setattr(media_module, "_np", None)
    python_env = energy_envelope_from_pcm(pcm, sample_rate=8000, frame_ms=20)
    assert len(native.db) == len(numpy_env.db) == len(python_env.db) == 6
    for a, b, c in zip(native.db, numpy_env.db, python_env.db):
        assert abs(a - b) < 1e-4 and abs(a - c) < 1e-4
    for a, b, c in zip(native.peak, numpy_env.peak, python_env.peak):
        assert abs(a - b) < 1e-5 and abs(a - c) < 1e-5
    assert native.active == python_env.active == numpy_env.active


def test_streaming_energy_builder_matches_whole_buffer_across_chunks():
    rate = 8000
    samples = array.array("h")
    for i in range(rate * 2):
        amp = 18000 if (i // 1600) % 2 == 0 else 3000
        samples.append(int(amp * math.sin(2 * math.pi * 220 * i / rate)))
    pcm = samples.tobytes()
    whole = energy_envelope_from_pcm(pcm, sample_rate=rate, frame_ms=20)
    builder = EnergyEnvelopeBuilder(sample_rate=rate, frame_ms=20)
    pos = 0
    sizes = [1, 17, 319, 640, 4095, 8192, 333, 20000]
    turn = 0
    while pos < len(pcm):
        size = sizes[turn % len(sizes)]
        builder.feed(pcm[pos : pos + size])
        pos += size
        turn += 1
    # 尾部追加不足一帧的字节，应被安全忽略
    builder.feed(b"\x00")
    streamed = builder.finish()
    assert streamed is not None and builder.frame_count == len(whole.db)
    assert streamed.db == pytest.approx(whole.db, abs=1e-4)
    assert streamed.peak == pytest.approx(whole.peak, abs=1e-5)
    assert streamed.active == whole.active


def test_streaming_energy_builder_python_fallback_matches(monkeypatch):
    import framevoice.core.media as media_module

    rate = 8000
    samples = array.array("h", (int(15000 * math.sin(2 * math.pi * 220 * i / rate)) for i in range(rate)))
    pcm = samples.tobytes()
    whole = energy_envelope_from_pcm(pcm, sample_rate=rate, frame_ms=20)
    monkeypatch.setattr(media_module, "_native", None)
    builder = EnergyEnvelopeBuilder(sample_rate=rate, frame_ms=20)
    for pos in range(0, len(pcm), 701):
        builder.feed(pcm[pos : pos + 701])
    fallback = builder.finish()
    assert fallback is not None and len(fallback.db) == len(whole.db)
    assert fallback.db == pytest.approx(whole.db, abs=1e-4)
    assert fallback.peak == pytest.approx(whole.peak, abs=1e-5)
    assert fallback.active == whole.active


def test_native_waveform_pyramid_and_rgba_renderer():
    import framevoice.core.media as media_module

    native = media_module._native
    if native is None or not hasattr(native, "render_waveform_rgba"):
        pytest.skip("C++ native waveform extension not built")
    peaks = array.array("f", [0.0, 0.2, 0.9, 0.4, 0.1, 0.8, 0.3, 0.05])
    rms = array.array("f", [0.0, 0.1, 0.5, 0.2, 0.05, 0.4, 0.15, 0.02])
    active = bytes([0, 1, 1, 1, 0, 1, 1, 0])
    levels = native.build_waveform_pyramid(peaks.tobytes(), rms.tobytes(), active)
    assert [len(level[2]) for level in levels] == [8, 4, 2, 1]
    assert array.array("f", levels[1][0]).tolist() == pytest.approx([0.2, 0.9, 0.8, 0.3])
    rgba = native.render_waveform_rgba(
        peaks.tobytes(), rms.tobytes(), active, 20, 0, 160, 200, 112,
    )
    assert len(rgba) == 200 * 112 * 4
    assert any(rgba[i] or rgba[i + 1] or rgba[i + 2] or rgba[i + 3] for i in range(0, len(rgba), 4))


def test_waveform_cache_cleanup_limits_files_by_lru(work_tmp):
    cache = work_tmp / "lru_cache"
    cache.mkdir()
    now = time.time()
    for i in range(12):
        path = cache / f"waveform-test{i}.json"
        path.write_text("{}", encoding="utf-8")
        os.utime(path, (now + i, now + i))
    removed = cleanup_waveform_cache(cache, max_files=5, max_age_days=0)
    remaining = {p.name for p in cache.glob("waveform-*.json")}
    assert removed == 7 and len(remaining) == 5
    assert remaining == {f"waveform-test{i}.json" for i in range(7, 12)}


def test_probe_reports_audio_video_mismatch_and_no_audio(work_tmp):
    tools = resolve_tools()
    video = work_tmp / "mismatch.mp4"
    proc = subprocess.run(
        [
            tools.ffmpeg, "-hide_banner", "-loglevel", "error", "-nostdin", "-y",
            "-f", "lavfi", "-i", "color=c=0x152a24:s=160x90:r=15:d=2",
            "-f", "lavfi", "-i", "sine=frequency=440:sample_rate=16000:duration=1.2",
            "-c:v", "mpeg4", "-q:v", "7", "-c:a", "aac", "-b:a", "48k",
            "-movflags", "+faststart", str(video),
        ],
        capture_output=True, timeout=60,
    )
    assert proc.returncode == 0, proc.stderr.decode("utf-8", "replace")[-300:]
    info = probe_media(video, tools)
    assert info.has_video and info.has_audio
    assert info.video_duration_ms is not None and info.video_duration_ms > info.audio_duration_ms + 300
    assert 1000 <= info.audio_duration_ms <= 1600

    no_audio = work_tmp / "no_audio.mp4"
    proc2 = subprocess.run(
        [
            tools.ffmpeg, "-hide_banner", "-loglevel", "error", "-nostdin", "-y",
            "-f", "lavfi", "-i", "color=c=black:s=160x90:r=15:d=1",
            "-c:v", "mpeg4", "-q:v", "10", "-an", str(no_audio),
        ],
        capture_output=True, timeout=60,
    )
    assert proc2.returncode == 0
    with pytest.raises(MediaError) as info_exc:
        probe_media(no_audio, tools)
    assert "音轨" in str(info_exc.value)


def test_probe_rejects_missing_and_bad_files(work_tmp):
    with pytest.raises(MediaError):
        probe_media(work_tmp / "missing.mp4")
    bad = work_tmp / "bad.mp4"
    bad.write_bytes(b"not a real media file")
    with pytest.raises(MediaError) as exc:
        probe_media(bad)
    assert "无法读取" in str(exc.value)


def test_inspect_wav_rejects_non_wav(work_tmp):
    path = work_tmp / "fake.wav"
    path.write_bytes(b"hello")
    with pytest.raises(MediaError):
        inspect_wav(path)
