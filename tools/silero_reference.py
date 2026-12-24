"""最小 ONNX 子图参考解释器（numpy），用于校验 Silero VAD 的 C++ 推理实现。

只支持 silero_vad.onnx 中出现的算子，避免依赖损坏的 onnxruntime 或额外 onnx 包。
Silero VAD 模型版权与许可见 https://github.com/snakers4/silero-vad （MIT License）。
"""

from __future__ import annotations

import struct
from pathlib import Path

import numpy as np


def read_varint(buf: bytes, pos: int) -> tuple[int, int]:
    shift = 0
    val = 0
    while True:
        b = buf[pos]
        pos += 1
        val |= (b & 0x7F) << shift
        if not (b & 0x80):
            return val, pos
        shift += 7


def parse_fields(buf: bytes) -> list[tuple[int, int, object]]:
    pos = 0
    out: list[tuple[int, int, object]] = []
    n = len(buf)
    while pos < n:
        key, pos = read_varint(buf, pos)
        fn, wt = key >> 3, key & 7
        if wt == 0:
            v, pos = read_varint(buf, pos)
        elif wt == 2:
            ln, pos = read_varint(buf, pos)
            v = buf[pos : pos + ln]
            pos += ln
        elif wt == 5:
            v = buf[pos : pos + 4]
            pos += 4
        elif wt == 1:
            v = buf[pos : pos + 8]
            pos += 8
        else:
            raise ValueError(f"unsupported protobuf wire type {wt}")
        out.append((fn, wt, v))
    return out


def _unpack_varints(raw: bytes) -> list[int]:
    vals: list[int] = []
    p = 0
    while p < len(raw):
        v, p = read_varint(raw, p)
        vals.append(v)
    return vals


def parse_tensor(buf: bytes) -> np.ndarray:
    dims: list[int] = []
    dtype = 1
    raw = b""
    int_vals: list[int] = []
    float_vals: list[float] = []
    for fn, wt, v in parse_fields(buf):
        if fn == 1:
            dims.extend(_unpack_varints(v) if wt == 2 else [int(v)])  # type: ignore[arg-type]
        elif fn == 2:
            dtype = int(v)  # type: ignore[arg-type]
        elif fn == 9:
            raw = bytes(v)  # type: ignore[arg-type]
        elif fn == 7 and dtype == 7:  # int64_data
            int_vals.extend(_unpack_varints(v) if wt == 2 else [int(v)])  # type: ignore[arg-type]
        elif fn == 5 and wt == 5:  # int32_data
            int_vals.append(struct.unpack("<i", v)[0])  # type: ignore[arg-type]
        elif fn == 4:  # float_data
            if wt == 2:
                arr = np.frombuffer(v, dtype="<f4")
                float_vals.extend(arr.tolist())  # type: ignore[arg-type]
            else:
                float_vals.append(struct.unpack("<f", v)[0])  # type: ignore[arg-type]
    if raw:
        if dtype == 1:
            arr = np.frombuffer(raw, dtype="<f4").astype(np.float32)
        elif dtype == 7:
            arr = np.frombuffer(raw, dtype="<i8").astype(np.int64)
        elif dtype == 6:
            arr = np.frombuffer(raw, dtype="<i4").astype(np.int32)
        else:
            raise ValueError(f"unsupported tensor dtype {dtype}")
    elif float_vals:
        arr = np.array(float_vals, dtype=np.float32)
    elif int_vals:
        arr = np.array(int_vals, dtype=np.int64)
    else:
        arr = np.zeros([int(d) for d in dims], dtype=np.float32)
    return arr.reshape(tuple(int(d) for d in dims))


def parse_attrs(nf: list[tuple[int, int, object]]) -> dict[str, object]:
    out: dict[str, object] = {}
    for fn, wt, v in nf:
        if fn != 5:
            continue
        af = parse_fields(bytes(v))  # type: ignore[arg-type]
        name = ""
        val: object = None
        for a, awt, av in af:
            if a == 1:
                name = bytes(av).decode("utf-8")  # type: ignore[arg-type]
            elif a == 2 and awt == 5:
                val = struct.unpack("<f", bytes(av))[0]  # type: ignore[arg-type]
            elif a == 3 and awt == 0:
                val = int(av)  # type: ignore[arg-type]
            elif a == 4:
                val = bytes(av).decode("utf-8")  # type: ignore[arg-type]
            elif a == 5:
                val = parse_tensor(bytes(av))  # type: ignore[arg-type]
            elif a in (7, 8):
                # floats (7) / ints (8) packed or unpacked
                vals: list[object] = []
                for b, bwt, bv in af:
                    if b != a:
                        continue
                    if bwt == 2:
                        raw = bytes(bv)  # type: ignore[arg-type]
                        if a == 7:
                            vals.extend(np.frombuffer(raw, dtype="<f4").tolist())
                        else:
                            vals.extend(_unpack_varints(raw))
                    else:
                        vals.append(
                            struct.unpack("<f", bytes(bv))[0] if a == 7 else int(bv)  # type: ignore[arg-type]
                        )
                val = vals
        out[name] = val
    return out


def get_branch(onnx_path: str | Path, sample_rate: int = 8000) -> bytes:
    data = Path(onnx_path).read_bytes()
    graph = next(v for fn, _w, v in parse_fields(data) if fn == 7)
    for fn, _w, nb in parse_fields(graph):  # type: ignore[misc]
        if fn != 1:
            continue
        nf = parse_fields(nb)  # type: ignore[arg-type]
        op = next(v.decode() for f, _w, v in nf if f == 4)
        if op != "If":
            continue
        target = "then_branch" if sample_rate == 16000 else "else_branch"
        for f, _w, av in nf:
            if f == 5:
                af = parse_fields(av)  # type: ignore[arg-type]
                nm = next(v.decode() for a, _w, v in af if a == 1)
                if nm == target:
                    return bytes(next(v for a, _w, v in af if a == 6))
    raise ValueError("If branch not found in ONNX")


def conv1d(x: np.ndarray, w: np.ndarray, b: np.ndarray, stride: int, pad_l: int, pad_r: int) -> np.ndarray:
    """x: [Cin, L]，w: [Cout, Cin, K] → [Cout, Lout]。"""
    xp = np.pad(x, ((0, 0), (pad_l, pad_r)))
    k = w.shape[2]
    out_l = (xp.shape[1] - k) // stride + 1
    out = np.zeros((w.shape[0], out_l), dtype=np.float64)
    for t in range(out_l):
        seg = xp[:, t * stride : t * stride + k]
        out[:, t] = np.sum(w * seg[None, :, :], axis=(1, 2)) + b
    return out


def run_graph(
    graph_bytes: bytes,
    inputs: dict[str, np.ndarray],
    initializers: dict[str, np.ndarray] | None = None,
) -> tuple[dict[str, np.ndarray], dict[str, np.ndarray]]:
    g = parse_fields(graph_bytes)
    env: dict[str, np.ndarray] = dict(initializers or {})
    for fn, _wt, v in g:
        if fn == 5:
            tf = parse_fields(v)  # type: ignore[arg-type]
            nm = next(bytes(x).decode() for f, _w, x in tf if f == 8)
            tbuf = next(bytes(x) for f, _w, x in tf if f == 5) if any(f == 5 for f, _w, _x in tf) else b""
            # AttributeProto 是字段 5？不对：GraphProto.initializer 的元素直接就是 TensorProto
            arr = parse_tensor(v)  # type: ignore[arg-type]
            env[nm] = arr.astype(np.float64) if arr.dtype != np.int64 else arr
    env.update(inputs)
    for fn, _wt, v in g:
        if fn != 1:
            continue
        nf = parse_fields(v)  # type: ignore[arg-type]
        op = next(x.decode() for f, _w, x in nf if f == 4)
        outs = [x.decode() for f, _w, x in nf if f == 2]
        at = parse_attrs(nf)
        a = [env[i] for i, _o in enumerate([])]
        ins_names = [x.decode() for f, _w, x in nf if f == 1]
        a = [env[n] for n in ins_names if n in env]

        def ints1(arr) -> list[int]:
            return [int(x) for x in np.atleast_1d(arr)]

        if op == "Constant":
            t = at.get("value")
            if isinstance(t, np.ndarray):
                env[outs[0]] = t.astype(np.int64) if t.dtype.kind == "i" else t.astype(np.float64)
            else:
                env[outs[0]] = np.asarray(t, dtype=np.int64)
        elif op == "ConstantOfShape":
            shape = ints1(a[0])
            val = 0.0
            raw_t = at.get("value")
            if isinstance(raw_t, np.ndarray) and raw_t.size:
                val = float(raw_t.reshape(-1)[0])
            env[outs[0]] = np.full(shape, val, dtype=np.float64)
        elif op == "Concat":
            env[outs[0]] = np.concatenate(a, axis=int(at["axis"]))
        elif op == "Reshape":
            env[outs[0]] = np.reshape(a[0], tuple(ints1(a[1])))
        elif op == "Slice":
            starts = ints1(a[1])
            ends = ints1(a[2])
            axes = ints1(a[3])
            steps = ints1(a[4]) if len(a) > 4 else [1] * len(starts)
            sl = [slice(None)] * a[0].ndim
            for s0, e0, ax, st in zip(starts, ends, axes, steps):
                s1 = None if s0 <= -9223372036854775807 else s0
                e1 = None if abs(e0) >= 2147483647 else e0
                sl[ax] = slice(s1, e1, st)
            env[outs[0]] = a[0][tuple(sl)]
        elif op == "Transpose":
            env[outs[0]] = np.transpose(a[0], tuple(ints1(at["perm"])))
        elif op == "Cast":
            env[outs[0]] = a[0].astype(np.float64)
        elif op == "Pad":
            pads = ints1(a[1])
            nd = a[0].ndim
            half = len(pads) // 2
            pad_width = [(0, 0)] * nd
            for i in range(half):
                pad_width[i] = (pads[i], pads[i + half])
            mode = str(at.get("mode", "constant"))
            env[outs[0]] = np.pad(a[0], tuple(pad_width), mode=mode if mode in ("reflect", "edge") else "constant")
        elif op == "Unsqueeze":
            arr = a[0]
            for ax in sorted(ints1(a[1])):
                arr = np.expand_dims(arr, axis=ax)
            env[outs[0]] = arr
        elif op == "Conv":
            w = a[1]
            b = a[2] if len(a) > 2 else np.zeros(w.shape[0])
            stride = int(at.get("strides", [1])[0])
            pads = ints1(at.get("pads", [0, 0]))
            x2 = a[0][0]
            out = conv1d(x2, w, b, stride, pads[0], pads[1])
            env[outs[0]] = out[None, :, :]
        elif op == "Pow":
            env[outs[0]] = a[0] ** a[1]
        elif op == "Add":
            env[outs[0]] = a[0] + a[1]
        elif op == "Sqrt":
            env[outs[0]] = np.sqrt(a[0])
        elif op == "Relu":
            env[outs[0]] = np.maximum(0.0, a[0])
        elif op == "Gather":
            env[outs[0]] = np.take(a[0], ints1(a[1])[0], axis=int(at["axis"]))
        elif op == "Gemm":
            env[outs[0]] = a[0] @ a[1].T + a[2]
        elif op == "Split":
            parts = np.split(a[0], np.cumsum(ints1(a[1]))[:-1], axis=int(at["axis"]))
            for o, p in zip(outs, parts):
                env[o] = p
        elif op == "Sigmoid":
            x = np.clip(a[0], -80.0, 80.0)
            env[outs[0]] = 1.0 / (1.0 + np.exp(-x))
        elif op == "Tanh":
            env[outs[0]] = np.tanh(a[0])
        elif op == "Mul":
            env[outs[0]] = a[0] * a[1]
        elif op == "Squeeze":
            env[outs[0]] = np.squeeze(a[0], axis=tuple(ints1(a[1])))
        elif op == "ReduceMean":
            env[outs[0]] = np.mean(a[0], axis=tuple(ints1(at["axes"])), keepdims=bool(at["keepdims"]))
        else:
            raise ValueError(f"unsupported op {op}")

    out_map: dict[str, np.ndarray] = {}
    for fn, _wt, v in g:
        if fn == 12:  # GraphProto.output (ValueInfoProto name=1)
            vf = parse_fields(v)  # type: ignore[arg-type]
            nm = next(bytes(x).decode() for f, _w, x in vf if f == 1)
            out_map[nm] = env[nm]
    return out_map, env


def get_initializers(graph_bytes: bytes) -> dict[str, np.ndarray]:
    out: dict[str, np.ndarray] = {}
    for fn, _wt, v in parse_fields(graph_bytes):
        if fn == 5:
            tf = parse_fields(v)
            nm = next(bytes(x).decode() for f, _w, x in tf if f == 8)
            arr = parse_tensor(v)
            out[nm] = arr
    return out


if __name__ == "__main__":
    import math

    gb = get_branch("var/silero_vad.onnx", 16000)
    for label, sig in (
        ("silence", np.zeros(512)),
        ("speech-like", np.array([
            0.25 * sum(math.sin(2 * math.pi * f * i / 16000) for f in (180, 360, 540, 900)) for i in range(512)
        ])),
    ):
        st = np.zeros((2, 1, 128), dtype=np.float32)
        ctx = np.zeros(64, dtype=np.float32)
        probs = []
        for _ in range(20):
            inp = np.concatenate([ctx, sig.astype(np.float32)])[None, :]
            outs, env = run_graph(gb, {"input": inp, "state": st, "sr": np.array(16000, dtype=np.int64)})
            p = float(np.asarray(list(outs.values())[0]).reshape(-1)[0])
            probs.append(round(p, 4))
        print(label, probs[:5], "len(stft out) keys:", len(outs))
