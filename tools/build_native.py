#!/usr/bin/env python3
"""使用本机 MSVC Build Tools 构建 FrameVoice 波形分析 C++ 扩展。"""

from __future__ import annotations

import os
import subprocess
import sys
import sysconfig
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
NATIVE_DIR = ROOT / "native"
OUT_DIR = ROOT / "framevoice" / "native"


def find_vcvars() -> Path | None:
    candidates = [
        Path(os.environ.get("ProgramFiles(x86)", r"C:\Program Files (x86)")) / "Microsoft Visual Studio" / "Installer" / "vswhere.exe",
    ]
    for vswhere in candidates:
        if not vswhere.is_file():
            continue
        proc = subprocess.run(
            [str(vswhere), "-latest", "-products", "*", "-requires", "Microsoft.VisualStudio.Component.VC.Tools.x86.x64", "-property", "installationPath"],
            capture_output=True, text=True, timeout=20,
        )
        root = proc.stdout.strip().splitlines()[0].strip() if proc.stdout.strip() else ""
        if root:
            vcvars = Path(root) / "VC" / "Auxiliary" / "Build" / "vcvars64.bat"
            if vcvars.is_file():
                return vcvars
    return None


def main() -> int:
    # 非 UTF-8 控制台（如 GitHub Actions 默认 cp1252）下打印中文不应让已成功的编译报错。
    for stream in (sys.stdout, sys.stderr):
        reconfigure = getattr(stream, "reconfigure", None)
        if callable(reconfigure):
            try:
                reconfigure(errors="replace")
            except Exception:
                pass
    if os.name != "nt":
        print("原生扩展当前仅提供 Windows MSVC 构建。")
        return 2
    vcvars = find_vcvars()
    if vcvars is None:
        print("未找到 MSVC Build Tools (vcvars64.bat)。")
        return 2
    include = sysconfig.get_paths().get("include")
    libdir = str(Path(sys.base_prefix) / "libs")
    ext = sysconfig.get_config_var("EXT_SUFFIX") or ".pyd"
    output = OUT_DIR / f"framevoice_native{ext}"
    objdir = ROOT / "build" / "native"
    objdir.mkdir(parents=True, exist_ok=True)
    OUT_DIR.mkdir(parents=True, exist_ok=True)
    sources = sorted(NATIVE_DIR.glob("*.cpp"))
    if not sources:
        print("native/ 目录下没有 C++ 源文件。")
        return 2
    quoted_sources = " ".join(f'"{src}"' for src in sources)
    command = (
        f'call "{vcvars}" >nul && cl /nologo /O2 /EHsc /LD /I"{include}" /I"{NATIVE_DIR}" '
        f'{quoted_sources} /Fe:"{output}" /link /LIBPATH:"{libdir}"'
    )
    proc = subprocess.run(command, shell=True, cwd=str(objdir), capture_output=True, text=True, timeout=180)
    print(proc.stdout.strip())
    if proc.returncode != 0:
        print(proc.stderr.strip(), file=sys.stderr)
        return proc.returncode
    for side in (output.with_suffix(".lib"), output.with_suffix(".exp")):
        try:
            side.unlink(missing_ok=True)
        except OSError:
            pass
    print("已生成：", output)
    return 0 if output.is_file() else 1


if __name__ == "__main__":
    raise SystemExit(main())
