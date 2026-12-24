#!/usr/bin/env python3
"""从官方 silero_vad.onnx 提取权重为精简二进制，供 FrameVoice C++ 原生推理直接使用。

用法：
    python tools/export_silero_weights.py [path/to/silero_vad.onnx]

模型来源：Silero VAD (https://github.com/snakers4/silero-vad)，MIT License。
导出的权重不依赖 onnxruntime / onnx 包，推理逻辑在 native/vad.cpp 中实现。
"""

from __future__ import annotations

import struct
import sys
from pathlib import Path

import numpy as np

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from tools.silero_reference import get_branch, get_initializers

MAGIC = b"FVVAD001"

# 固定顺序：C++ native/vad.cpp 按此顺序读取，保持一一对应。
TENSOR_KEYS = (
    "stft.forward_basis_buffer",
    "encoder.0.reparam_conv.weight",
    "encoder.0.reparam_conv.bias",
    "encoder.1.reparam_conv.weight",
    "encoder.1.reparam_conv.bias",
    "encoder.2.reparam_conv.weight",
    "encoder.2.reparam_conv.bias",
    "encoder.3.reparam_conv.weight",
    "encoder.3.reparam_conv.bias",
    "decoder.rnn.weight_ih",
    "decoder.rnn.bias_ih",
    "decoder.rnn.weight_hh",
    "decoder.rnn.bias_hh",
    "decoder.decoder.2.weight",
    "decoder.decoder.2.bias",
)


def export(onnx_path: Path, out_path: Path) -> None:
    parts = bytearray()
    parts += MAGIC
    parts += struct.pack("<I", 2)
    for sr in (8000, 16000):
        gb = get_branch(onnx_path, sr)
        inits = get_initializers(gb)
        prefix = "8k/" if sr == 8000 else "16k/"
        parts += struct.pack("<II", sr, len(TENSOR_KEYS))
        for key in TENSOR_KEYS:
            arr = np.asarray(inits[prefix + key], dtype="<f4").reshape(-1)
            parts += struct.pack("<I", int(arr.size))
            parts += arr.tobytes()
    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_bytes(bytes(parts))
    print(f"已导出 Silero VAD 权重：{out_path} ({out_path.stat().st_size} bytes)")


def main() -> None:
    default_in = ROOT / "var" / "silero_vad.onnx"
    onnx_path = Path(sys.argv[1]) if len(sys.argv) > 1 else default_in
    out_path = ROOT / "framevoice" / "native" / "silero_vad.bin"
    export(onnx_path, out_path)


if __name__ == "__main__":
    main()
