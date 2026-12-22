from __future__ import annotations

import os
import sys
from pathlib import Path


def bundle_root() -> Path:
    """源码态为项目根；PyInstaller 冻结态为解包资源目录（_MEIPASS）。"""
    meipass = getattr(sys, "_MEIPASS", None) or os.environ.get("_MEIPASS")
    if meipass:
        return Path(meipass)
    return Path(__file__).resolve().parents[1]


def asset_path(filename: str) -> Path:
    return bundle_root() / "assets" / filename
