#!/usr/bin/env python3
"""校验刚构建的 C++ 扩展文件、Python ABI 标记、版本号与基础接口。"""

from __future__ import annotations

import hashlib
import importlib
import json
import platform
import struct
import sys
import sysconfig
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))


def main() -> int:
    from framevoice.native.version import NATIVE_VERSION

    suffix = sysconfig.get_config_var("EXT_SUFFIX") or ".pyd"
    output = ROOT / "framevoice" / "native" / f"framevoice_native{suffix}"
    if not output.is_file():
        print(f"找不到与当前 Python 匹配的扩展：{output}", file=sys.stderr)
        return 1
    if output.suffix.lower() not in {".pyd", ".so"}:
        print(f"扩展后缀不匹配：{output.name}", file=sys.stderr)
        return 1
    if os_is_windows() and not output.name.endswith(".pyd"):
        print(f"Windows 产物必须是 .pyd：{output.name}", file=sys.stderr)
        return 1

    module = importlib.import_module("framevoice.native.framevoice_native")
    loaded = Path(getattr(module, "__file__", "")).resolve()
    if loaded != output.resolve():
        print(f"加载到了错误的扩展：{loaded}，期望 {output.resolve()}", file=sys.stderr)
        return 1
    actual_version = str(module.native_version())
    if actual_version != NATIVE_VERSION:
        print(f"原生版本不一致：产物 {actual_version}，期望 {NATIVE_VERSION}", file=sys.stderr)
        return 1
    actual_abi = int(module.native_abi())
    if actual_abi != int(sys.hexversion):
        print(
            f"Python ABI 不匹配：扩展为 {hex(actual_abi)}，当前解释器为 {hex(sys.hexversion)}",
            file=sys.stderr,
        )
        return 1

    # 基础烟雾测试：每次 CI 都实际调用版本管理涉及的 CPython ABI 与搜索索引。
    index = module.SearchIndex()
    index.set_texts(["Hello world", "帧语字幕"])
    index.update_text(0, "FrameVoice hello")
    if list(index.search("hello")) != [0] or list(index.search("字幕")) != [1]:
        print("SearchIndex 烟雾测试失败", file=sys.stderr)
        return 1
    if not callable(module.WaveformBuilder):
        print("WaveformBuilder 未导出", file=sys.stderr)
        return 1
    for name in (
        "find_energy_pauses",
        "timeline_build_candidates",
        "timeline_match_pauses",
        "timeline_reconstruct",
        "align_words_cues",
    ):
        if not callable(getattr(module, name, None)):
            print(f"{name} 未导出", file=sys.stderr)
            return 1

    digest = hashlib.sha256(output.read_bytes()).hexdigest()
    metadata = {
        "file": output.name,
        "sha256": digest,
        "native_version": actual_version,
        "python": platform.python_version(),
        "python_abi_hex": hex(actual_abi),
        "ext_suffix": suffix,
        "architecture": platform.machine(),
        "pointer_bits": struct.calcsize("P") * 8,
        "backend": "C++",
    }
    metadata_path = ROOT / "build" / "native" / "native-artifact.json"
    metadata_path.parent.mkdir(parents=True, exist_ok=True)
    metadata_path.write_text(json.dumps(metadata, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(json.dumps(metadata, ensure_ascii=False))
    return 0


def os_is_windows() -> bool:
    return sys.platform == "win32"


if __name__ == "__main__":
    raise SystemExit(main())
