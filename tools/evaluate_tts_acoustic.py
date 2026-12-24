#!/usr/bin/env python3
"""真实语音 TTS 声学基准 + 外部人工标注样本评测（对齐准确度）。

与理想正弦合成评测不同，本工具使用 FFmpeg flite 合成真实语音波形（含辅音起音、摩擦音、
共振峰、协同发音），并测量每个分句真实发声的起止点作为真值（误差约 ±5–15ms），
再混入背景音乐（BGM）、稳态噪声与轻度房间回声，对比：
  1. v2 energy-only：仅能量包络 + 停顿启发式
  2. v3.1 (+nuclei/onset/priors)：音节核 + onset 起音修正 + 文本时长/停顿先验
  3. full (+Silero VAD)：再叠加自校准的 Silero 神经网络 VAD 停顿候选

用法：
  python tools/evaluate_tts_acoustic.py                     # 跑内置 4 种声学场景
  python tools/evaluate_tts_acoustic.py --voice awb         # 换 flite 音色（slt / awb / rms / kal16）
  python tools/evaluate_tts_acoustic.py --external-dir DIR  # 评测外部人工标注样本目录
外部目录格式：每个子目录放 reference.json（格式同 docs/timeline_reference.template.json，
或含 "audio" 字段指定音频相对路径）以及音频文件（wav/mp3/m4a/mp4 等）。
"""

from __future__ import annotations

import argparse
import json
import math
import shutil
import subprocess
import sys
import wave
from array import array
from pathlib import Path

import numpy as np

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from framevoice.core.acoustic import acoustic_features_from_pcm
from framevoice.core.media import (
    energy_envelope_from_pcm,
    resolve_tools,
    silences_from_energy,
)
from framevoice.core.subtitles import TextBlock
from framevoice.core.text_timing import timing_weight
from framevoice.core.timeline import SilenceAwareAligner
from tools.evaluate_timeline import (
    Cue as EvalCue,
    Reference,
    ReferenceSentence,
    align_cues,
    load_reference,
)

# (文本, 句后间隔类型)：short=句内逗号级短间隙，long=句末停顿
CLAUSES: list[tuple[str, str]] = [
    ("The quick brown fox jumps over the lazy dog", "short"),
    ("and then it disappears into the forest nearby", "long"),
    ("Our team finished the project three weeks ahead of schedule", "short"),
    ("which surprised almost everyone in the room", "short"),
    ("because nobody expected it to happen that fast", "long"),
    ("When the rain finally stopped, we walked down to the river", "short"),
    ("talking about the summer holidays and our plans for next year", "short"),
    ("It was one of the best afternoons we had spent together", "long"),
    ("Please check the number 105 and the price of 100 dollars", "short"),
    ("to make sure the receipt matches what we actually paid", "long"),
    ("Good morning everyone, welcome back to another episode", "short"),
    ("today we are going to look at how sound waves travel through air", "long"),
]

PATTERNS = {
    "clean": {"noise_db_drop": None, "bgm_drop": None, "echo": 0.0, "gap_scale": 1.0},
    "noise_snr15": {"noise_db_drop": 15.0, "bgm_drop": None, "echo": 0.0, "gap_scale": 1.0},
    "bgm_loud": {"noise_db_drop": 22.0, "bgm_drop": 9.0, "echo": 0.0, "gap_scale": 0.85},
    "noise_echo": {"noise_db_drop": 18.0, "bgm_drop": None, "echo": 0.30, "gap_scale": 0.8},
}


def _ffmpeg() -> str:
    exe = shutil.which("ffmpeg")
    if not exe:
        raise RuntimeError("未找到 ffmpeg，无法运行 TTS 基准")
    return exe


def synthesize_clip(text: str, voice: str, cache_dir: Path) -> np.ndarray:
    import hashlib

    key = hashlib.sha1(f"{voice}\0{text}".encode("utf-8")).hexdigest()[:20]
    wav_path = cache_dir / f"{key}.wav"
    if not wav_path.is_file():
        cache_dir.mkdir(parents=True, exist_ok=True)
        safe = text.replace("\\", "\\\\").replace("'", "\\'").replace(":", "\\:")
        cmd = [
            _ffmpeg(), "-hide_banner", "-loglevel", "error", "-nostdin", "-y",
            "-f", "lavfi", "-i", f"flite=text='{safe}':voice={voice}",
            "-ac", "1", "-ar", "16000", "-c:a", "pcm_s16le", str(wav_path),
        ]
        proc = subprocess.run(cmd, capture_output=True, timeout=60)
        if proc.returncode != 0 or not wav_path.is_file():
            raise RuntimeError(f"flite 合成失败（{voice}）：{proc.stderr.decode('utf-8', 'replace')[-300:]}")
    with wave.open(str(wav_path), "rb") as w:
        data = np.frombuffer(w.readframes(w.getnframes()), dtype="<i2").astype(np.float32) / 32768.0
    return data


def speech_bounds_ms(sig: np.ndarray, rate: int = 16000) -> tuple[int, int]:
    """用 5ms RMS 包络测量 TTS 片段真实发声的起止点。"""
    frame = max(1, int(rate * 0.005))
    n = len(sig) // frame
    if n < 4:
        return 0, max(1, len(sig) * 1000 // rate)
    frames = sig[: n * frame].reshape(n, frame)
    rms = np.sqrt(np.mean(frames * frames, axis=1) + 1e-12)
    db = 20.0 * np.log10(rms + 1e-9)
    peak = float(np.max(db))
    thr = max(-52.0, peak - 32.0)
    active = np.flatnonzero(db >= thr)
    first = max(0, int(active[0]) - 1)
    last = min(n - 1, int(active[-1]) + 1)
    return first * 5, min(int(len(sig) * 1000 // rate), (last + 1) * 5)


def build_track(voice: str, gap_scale: float, cache_dir: Path) -> tuple[np.ndarray, list[ReferenceSentence], list[tuple[int, int]]]:
    rng = np.random.RandomState(1234)
    rate = 16000
    total_est_ms = 120000
    buf = np.zeros(rate * total_est_ms // 1000, dtype=np.float32)
    cursor_ms = 650
    refs: list[ReferenceSentence] = []
    pauses: list[tuple[int, int]] = []
    for text, kind in CLAUSES:
        # ASR 文本一般带与停顿时长对应的标点：长停顿对应句末句点，短间隙对应逗号/分句。
        spoken_text = text + ("." if kind == "long" else ",")
        clip = synthesize_clip(text, voice, cache_dir)
        on_ms, end_ms = speech_bounds_ms(clip, rate)
        speech_len_ms = max(50, end_ms - on_ms)
        place_sample = int((cursor_ms - on_ms) * rate / 1000)
        if place_sample < 0:
            place_sample = 0
        end_sample = min(len(buf), place_sample + len(clip))
        buf[place_sample:end_sample] += clip[: end_sample - place_sample]
        ref_end = cursor_ms + speech_len_ms
        refs.append(ReferenceSentence(spoken_text, cursor_ms, ref_end))
        gap_ms = (520.0 if kind == "long" else 115.0) * gap_scale * rng.uniform(0.85, 1.15)
        gap_ms = int(round(gap_ms))
        pauses.append((ref_end, ref_end + gap_ms))
        cursor_ms = ref_end + gap_ms
    tail_ms = cursor_ms + 900
    return buf[: int(tail_ms * rate / 1000)].copy(), refs, pauses


def add_bg_effects(sig: np.ndarray, spec: dict) -> np.ndarray:
    out = sig.astype(np.float32).copy()
    rate = 16000
    active_mask = np.abs(out) > np.max(np.abs(out)) * 0.08
    speech_rms = float(np.sqrt(np.mean(out[active_mask] ** 2))) if np.any(active_mask) else 0.05

    if spec.get("echo"):
        dry = out.copy()
        a = spec["echo"]
        for delay_ms, gain in ((45, a), (85, a * 0.45), (135, a * 0.2)):
            d = int(rate * delay_ms / 1000)
            out[d:] += dry[:-d] * gain

    rng = np.random.RandomState(99)
    if spec.get("noise_db_drop") is not None:
        # 目标噪声功率 = 语音功率 / 10^(SNR/10)
        snr = float(spec["noise_db_drop"])
        target_noise_rms = speech_rms / math.sqrt(10 ** (snr / 10.0))
        white = rng.normal(0.0, 1.0, len(out))
        # 简单一阶低通得到更贴近环境噪声的粉红/有色噪声
        kernel = np.ones(6, dtype=np.float32) / 6.0
        noise = np.convolve(white, kernel, mode="same")
        noise = noise / (np.sqrt(np.mean(noise ** 2)) + 1e-9) * target_noise_rms
        out += noise.astype(np.float32)

    if spec.get("bgm_drop") is not None:
        drop = float(spec["bgm_drop"])
        target_bgm_rms = speech_rms / math.sqrt(10 ** (drop / 10.0))
        t = np.arange(len(out), dtype=np.float32) / rate
        chords = [(261.63, 329.63, 392.0), (220.0, 261.63, 329.63), (196.0, 246.94, 392.0), (174.61, 220.0, 349.23)]
        bgm = np.zeros_like(out)
        seg_len = rate * 2
        for i in range(0, len(out), seg_len):
            fset = chords[(i // seg_len) % len(chords)]
            seg_t = t[i : i + seg_len]
            pad = sum(np.sin(2 * np.pi * f * seg_t + 0.3 * np.sin(2 * np.pi * 4.5 * seg_t)) for f in fset) / 3.0
            bgm[i : i + seg_len] += pad.astype(np.float32)
        beat = 0.65 + 0.35 * np.sin(2 * np.pi * 2.0 * t)
        bgm = bgm * beat
        bgm = bgm / (np.sqrt(np.mean(bgm ** 2)) + 1e-9) * target_bgm_rms
        out += bgm.astype(np.float32)

    return np.clip(out, -0.99, 0.99)


def to_8k_pcm_bytes(sig16k: np.ndarray) -> bytes:
    # 相邻两点平均做简单抗混叠后抽取到 8kHz
    n = len(sig16k) // 2
    s8 = (sig16k[: n * 2].reshape(n, 2).mean(axis=1) * 32767.0)
    arr = np.clip(s8, -32768, 32767).astype("<i2")
    return arr.tobytes()


def metrics_for(cues, refs: list[ReferenceSentence], pauses_ms: list[tuple[int, int]]) -> dict:
    reference = Reference(
        scenario="", sentences=tuple(refs), pauses_ms=tuple(pauses_ms), kind="synthetic", source="flite-tts"
    )
    eval_cues = [EvalCue(c.start_ms, c.end_ms, c.text) for c in cues]
    result = align_cues(reference.sentences, eval_cues)
    matches = result.matches
    se = np.array([m.start_err_ms for m in matches], dtype=np.float64)
    ee = np.array([m.end_err_ms for m in matches], dtype=np.float64)
    s_abs = np.abs(se)
    e_abs = np.abs(ee)
    all_abs = np.concatenate([s_abs, e_abs]) if len(matches) else np.zeros(1)
    paired_hit = np.mean(np.maximum(s_abs, e_abs) <= 100.0) * 100.0 if len(matches) else 0.0
    return {
        "n": len(matches), "missing": len(result.missing_ref_indices), "extra": len(result.extra_pred_indices),
        "s_mae": float(np.mean(s_abs)) if len(matches) else 9999.0,
        "s_bias": float(np.mean(se)) if len(matches) else 0.0,
        "e_mae": float(np.mean(e_abs)) if len(matches) else 9999.0,
        "e_bias": float(np.mean(ee)) if len(matches) else 0.0,
        "p90": float(np.percentile(all_abs, 90)) if len(matches) else 9999.0,
        "max": int(np.max(all_abs)) if len(matches) else 9999,
        "hit100": float(paired_hit),
    }


def run_benchmark(voice: str = "slt") -> list[dict]:
    cache_dir = ROOT / "var" / "tts_bench" / voice
    blocks = [
        TextBlock(text=t + ("." if kind == "long" else ","), weight=timing_weight(t), raw_text=t + ("." if kind == "long" else ","))
        for t, kind in CLAUSES
    ]
    rows: list[dict] = []
    for name, spec in PATTERNS.items():
        raw_sig, refs, pauses_ms = build_track(voice, spec["gap_scale"], cache_dir)
        mixed = add_bg_effects(raw_sig, spec)
        pcm8 = to_8k_pcm_bytes(mixed)
        duration_ms = len(mixed) * 1000 // 16000
        feats = acoustic_features_from_pcm(pcm8, sample_rate=8000, use_silero=True)
        feats_no_silero = None
        if feats is not None:
            feats_no_silero = acoustic_features_from_pcm(pcm8, sample_rate=8000, use_silero=False)
        energy = energy_envelope_from_pcm(pcm8, sample_rate=8000, frame_ms=10)
        aligner = SilenceAwareAligner()
        configs = [
            ("v2 energy", None, True),
            ("v3.1 nuclei+onset", feats_no_silero, True),
            ("full +Silero", feats, True),
        ]
        print(f"\n[{name}] duration={duration_ms}ms sentences={len(refs)} silero_trusted={feats.silero_reliable() if feats else None}")
        print(f"  {'config':<20} {'S_MAE':>7} {'S_bias':>7} {'E_MAE':>7} {'E_bias':>7} {'P90':>7} {'max':>6} {'<=100ms':>8}  miss/extra")
        for label, ac, use_en in configs:
            cues = aligner.align_blocks(
                blocks, chunk_start_ms=0, chunk_end_ms=duration_ms, pauses=[],
                energy=energy if use_en else None, acoustic=ac,
            )
            m = metrics_for(cues, refs, pauses_ms)
            print(
                f"  {label:<20} {m['s_mae']:7.1f} {m['s_bias']:+7.1f} {m['e_mae']:7.1f} {m['e_bias']:+7.1f} "
                f"{m['p90']:7.1f} {m['max']:6d} {m['hit100']:7.1f}%  {m['missing']}/{m['extra']}"
            )
            rows.append({"scenario": name, "config": label, **m})
    return rows


def run_external(external_dir: Path, *, max_line_chars: int = 16, max_lines: int = 2) -> int:
    """对人工标注目录逐样本跑生产流程 align() 并复用 evaluate_timeline.evaluate 验收。"""
    from tools.evaluate_timeline import evaluate

    ref_files = sorted(external_dir.rglob("*.json"))
    candidates = []
    for p in ref_files:
        try:
            ref = load_reference(p)
        except Exception:
            continue
        candidates.append((p, ref))
    if not candidates:
        print(f"在 {external_dir} 下没有找到合法的 reference.json（格式见 docs/timeline_reference.template.json）")
        return 1

    import tempfile

    from framevoice.core.media import decode_pcm, detect_silences, resolve_tools, silences_from_energy

    tools = resolve_tools()
    failures = 0
    with tempfile.TemporaryDirectory(prefix="fv-ext-eval-") as tmp:
        tmp_path = Path(tmp)
        for ref_path, ref in candidates:
            folder = ref_path.parent
            data = json.loads(ref_path.read_text(encoding="utf-8"))
            audio_name = data.get("audio") or data.get("audio_file")
            audio_file = None
            if audio_name and (folder / audio_name).is_file():
                audio_file = folder / audio_name
            else:
                for ext in (".wav", ".mp3", ".m4a", ".mp4", ".flac", ".aac", ".mkv"):
                    matches = sorted(folder.glob(f"*{ext}"))
                    if matches:
                        audio_file = matches[0]
                        break
            if audio_file is None:
                print(f"[跳过] {ref_path} 同目录未找到音频文件（可用 audio 字段指定）")
                failures += 1
                continue
            pcm8 = decode_pcm(audio_file, tools, sample_rate=8000)
            feats = acoustic_features_from_pcm(pcm8, sample_rate=8000)
            energy = feats.energy_envelope() if feats is not None else energy_envelope_from_pcm(pcm8, sample_rate=8000, frame_ms=10)
            duration_ms = max(r.end_ms for r in ref.sentences) + 500
            pauses = silences_from_energy(energy, duration_ms, noise_db=-35.0, min_silence_s=0.25)
            text = ref.spoken_text or "。".join(s.text.strip("。！？.!?，, ") for s in ref.sentences) + "。"
            aligner = SilenceAwareAligner()
            cues = aligner.align(
                text, chunk_start_ms=0, chunk_end_ms=duration_ms, pauses=pauses,
                max_line_chars=max_line_chars, max_lines=max_lines, energy=energy, acoustic=feats,
            )
            eval_cues = [EvalCue(c.start_ms, c.end_ms, c.text) for c in cues]
            result = evaluate(ref, eval_cues)
            th = result.thresholds
            m = metrics_for(cues, list(ref.sentences), list(ref.pauses_ms))
            print(
                f"[{ref_path.parent.name}] S_MAE={m['s_mae']:.1f} E_MAE={m['e_mae']:.1f} "
                f"max={m['max']} hit100={m['hit100']:.1f}% pass={not result.failures}"
            )
            if result.failures:
                failures += 1
    print(f"外部样本评测完成：{len(candidates)} 个样本，未通过 {failures} 个")
    return 0 if failures == 0 else 1


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--voice", default="slt", help="flite 音色，默认 slt")
    parser.add_argument("--external-dir", default="", help="外部人工标注样本目录（含 reference.json + 音频）")
    parser.add_argument("--json-out", default="", help="可选：把内置基准结果写入 JSON 文件")
    args = parser.parse_args(argv)
    if args.external_dir:
        return run_external(Path(args.external_dir))
    rows = run_benchmark(voice=args.voice)
    if args.json_out:
        Path(args.json_out).write_text(json.dumps(rows, ensure_ascii=False, indent=2), encoding="utf-8")
        print(f"\n结果已写入 {args.json_out}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
