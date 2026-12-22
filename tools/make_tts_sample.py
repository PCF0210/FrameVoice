#!/usr/bin/env python3
"""用 FFmpeg 的 flite 合成阶段 0 烟测用英文小样（不用于真人样本验收）。

Windows 的 System.Speech 在无音频会话 / 受限环境里可能不可用，
所以这里改用 FFmpeg 自带的离线 flite 合成器。若你的 FFmpeg 没编入 flite，
可以直接提供一个几秒钟的 16-bit PCM WAV 给 tools/asr_smoke.py --audio。
"""

from __future__ import annotations

import argparse
import os
import shutil
import subprocess
import sys
import wave
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
DEFAULT_TEXT = (
    "Hello, and welcome to FrameVoice Subtitle Studio. "
    "This is a short speech sample for testing the speech recognition interface. "
    "The quick brown fox jumps over the lazy dog. Thank you for listening."
)


def make_tts_sample(out_path: Path, text: str) -> None:
    ffmpeg = shutil.which("ffmpeg")
    if not ffmpeg:
        raise RuntimeError("未找到 ffmpeg")
    out_path = Path(out_path).resolve()
    out_path.parent.mkdir(parents=True, exist_ok=True)
    tmp = out_path.with_suffix(".norm.tmp.wav")
    # flite 的 text 选项里单引号需要转义；换行统一成空格。
    safe_text = " ".join(text.split()).replace("\\", "\\\\").replace("'", "\\'")
    try:
        proc = subprocess.run(
            [
                ffmpeg, "-hide_banner", "-loglevel", "error", "-nostdin", "-y",
                "-f", "lavfi", "-i", f"flite=text='{safe_text}':voice=slt",
                "-ac", "1", "-ar", "16000", "-c:a", "pcm_s16le", str(tmp),
            ],
            capture_output=True,
            timeout=60,
        )
        if proc.returncode != 0 or not tmp.exists() or tmp.stat().st_size <= 44:
            err = (proc.stderr or proc.stdout).decode("utf-8", "replace")[-400:]
            raise RuntimeError(
                "FFmpeg flite 合成失败（这个 FFmpeg 构建可能未启用 libflite）：" + err
            )
        os.replace(tmp, out_path)
    finally:
        tmp.unlink(missing_ok=True)
    with wave.open(str(out_path), "rb") as w:
        duration = w.getnframes() / w.getframerate()
        print(
            f"已生成：{out_path}　"
            f"{w.getframerate()} Hz / {w.getnchannels()} 声道 / {w.getsampwidth() * 8}-bit / "
            f"{duration:.2f} 秒 / {out_path.stat().st_size} 字节"
        )


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--out", default=str(ROOT / "var" / "smoke" / "smoke_en.wav"))
    parser.add_argument("--text", default=DEFAULT_TEXT)
    args = parser.parse_args(argv)
    try:
        make_tts_sample(Path(args.out), args.text)
    except Exception as exc:
        print(f"生成失败：{exc}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
