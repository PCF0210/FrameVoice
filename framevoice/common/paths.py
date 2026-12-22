from __future__ import annotations

import os
import sys
from functools import lru_cache
from pathlib import Path


@lru_cache(maxsize=1)
def bundle_root() -> Path:
    """源码态为项目根；PyInstaller 冻结态为解包资源目录（_MEIPASS）。"""
    meipass = getattr(sys, "_MEIPASS", None) or os.environ.get("_MEIPASS")
    if meipass:
        return Path(meipass)
    # framevoice/common/paths.py → 上两级才是项目根目录。
    return Path(__file__).resolve().parents[2]


def asset_path(filename: str) -> Path:
    return bundle_root() / "assets" / filename
