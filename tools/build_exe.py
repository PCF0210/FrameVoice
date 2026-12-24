#!/usr/bin/env python3
"""打包「帧语」单文件夹 EXE（含 assets 与 FFmpeg/FFprobe，附许可证文本）。

在项目 .venv 中运行：
    .venv\\Scripts\\python.exe tools\\build_exe.py
"""

from __future__ import annotations

import os
import shutil
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))


def _material_ffmpeg_binary(exe: str, name: str) -> str:
    """返回真实可执行文件路径，避开 Chocolatey 的 shim 转发壳（几十 KB，复制后无法定位本体）。"""
    resolved = Path(exe).resolve()
    candidates = [resolved]
    choco_lib = Path(os.environ.get("ChocolateyInstall", r"C:\ProgramData\chocolatey")) / "lib"
    if choco_lib.is_dir():
        for pkg_dir in sorted(choco_lib.glob("ffmpeg*")):
            candidates.extend(sorted(pkg_dir.rglob(name + ".exe")))
    for cand in candidates:
        try:
            if cand.is_file() and cand.stat().st_size >= 5 * 1024 * 1024:
                return str(cand.resolve())
        except OSError:
            continue
    return str(resolved)


def main(argv: list[str] | None = None) -> int:
    import argparse

    parser = argparse.ArgumentParser(description="构建帧语 Windows 单文件夹 EXE")
    parser.add_argument("--skip-native-build", action="store_true", help="使用已编译的 .pyd，不再重复运行 build_native.py")
    parser.add_argument("--no-clean", action="store_true", help="不清除 PyInstaller 全局缓存（沙箱 / 离线环境更安全）")
    args = parser.parse_args(argv)

    from framevoice.core.media import resolve_tools

    try:
        import PyInstaller  # noqa: F401
    except Exception as exc:
        print("缺少 PyInstaller；请先在项目 .venv 中安装。", exc)
        return 2
    tools = resolve_tools()
    # 解引用符号链接（例如 Chocolatey 的 chocolatey\bin\ffmpeg.exe 是指向 ..\lib\... 的相对链接），
    # 否则 PyInstaller 会把相对链接原样打进 assets/bin，安装到非原目录后链接失效。
    ffmpeg_real = _material_ffmpeg_binary(tools.ffmpeg, "ffmpeg")
    ffprobe_real = _material_ffmpeg_binary(tools.ffprobe, "ffprobe")
    print("打包 FFmpeg：", ffmpeg_real)
    print("打包 FFprobe：", ffprobe_real)
    for label, exe in (("ffmpeg", ffmpeg_real), ("ffprobe", ffprobe_real)):
        if not Path(exe).is_file():
            print(f"找不到 {label}：{exe}")
            return 2
    licenses = ROOT / "assets" / "licenses"
    required = ["FFmpeg-LICENSE.txt", "FFmpeg-README.txt", "LGPL-3.0.txt", "THIRD_PARTY_NOTICES.md"]
    missing = [name for name in required if not (licenses / name).is_file()]
    if missing:
        print("缺少许可证文件：", ", ".join(missing))
        return 2

    # 尽量构建 C++ 波形加速扩展；缺少 MSVC 时应用仍会自动回退到 NumPy / Python。
    native_builder = ROOT / "tools" / "build_native.py"
    if not args.skip_native_build and native_builder.is_file():
        native = subprocess.run([sys.executable, str(native_builder)], timeout=120)
        if native.returncode != 0:
            print("提示：原生扩展未能构建，打包将使用 NumPy / Python 回退。")

    build_root = ROOT / "build"
    workpath = build_root / "pyinstaller"
    distpath = ROOT / "dist"
    for target in (workpath, distpath / "帧语"):
        if target.exists():
            try:
                shutil.rmtree(target)
            except (OSError, SystemExit):
                pass
    distpath.mkdir(parents=True, exist_ok=True)
    cmd = [
        sys.executable, "-m", "PyInstaller",
        "--noconfirm", "--windowed",
        "--name", "帧语",
        "--icon", str(ROOT / "assets" / "app.ico"),
        "--add-data", f"{ROOT / 'assets'};assets",
        "--add-data", f"{ROOT / 'framevoice' / 'native' / 'silero_vad.bin'};framevoice/native",
        "--hidden-import", "framevoice.native.framevoice_native",
        "--add-binary", f"{ffmpeg_real};assets/bin",
        "--add-binary", f"{ffprobe_real};assets/bin",
        "--distpath", str(distpath),
        "--workpath", str(workpath),
        "--specpath", str(build_root),
        str(ROOT / "run_app.py"),
    ]
    if not args.no_clean:
        cmd.insert(5, "--clean")
    print("运行 PyInstaller：", " ".join(cmd[:8]), "...")
    proc = subprocess.run(cmd, cwd=str(ROOT))
    if proc.returncode != 0:
        return proc.returncode
    exe = distpath / "帧语" / "帧语.exe"
    print("输出：", exe)
    if exe.is_file():
        shutil.copy2(ROOT / "README.md", distpath / "帧语" / "README.md")
        target_docs = distpath / "帧语" / "docs"
        if target_docs.exists():
            shutil.rmtree(target_docs)
        shutil.copytree(ROOT / "docs", target_docs)
    return 0 if exe.is_file() else 1


if __name__ == "__main__":
    raise SystemExit(main())
