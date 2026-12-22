#!/usr/bin/env python3
"""生成与界面 LogoMark 同款的渐变声波图标：assets/app.png 与 assets/app.ico。"""

from __future__ import annotations

from pathlib import Path

from PIL import Image, ImageDraw

ROOT = Path(__file__).resolve().parents[1]
ASSETS = ROOT / "assets"


def _lerp(a: int, b: int, t: float) -> int:
    return int(round(a + (b - a) * t))


def render(size: int = 1024) -> Image.Image:
    img = Image.new("RGBA", (size, size), (0, 0, 0, 0))
    # 线性渐变左下到右上：由 #6FE7C0 到 #D4FF91
    grad = Image.new("RGBA", (size, size))
    pxa = grad.load()
    c0, c1 = (0x6F, 0xE7, 0xC0), (0xD4, 0xFF, 0x91)
    for y in range(size):
        for x in range(size):
            t = max(0.0, min(1.0, (x / (size - 1)) * 0.50 + (1 - y / (size - 1)) * 0.58))
            pxa[x, y] = (_lerp(c0[0], c1[0], t), _lerp(c0[1], c1[1], t), _lerp(c0[2], c1[2], t), 255)
    mask = Image.new("L", (size, size), 0)
    md = ImageDraw.Draw(mask)
    md.rounded_rectangle((10, 10, size - 11, size - 11), radius=int(size * 0.29), fill=255)
    img.paste(grad, (0, 0), mask)

    d = ImageDraw.Draw(img)
    heights = [0.27, 0.50, 0.33, 0.59, 0.24]
    bar_w = size * 0.075
    gap = size * 0.063
    total = len(heights) * bar_w + (len(heights) - 1) * gap
    x = (size - total) / 2
    mid = size * 0.505
    color = (0x0B, 0x17, 0x12, 255)
    for i, ratio in enumerate(heights):
        h = size * ratio
        y = mid - h / 2
        d.rounded_rectangle(
            (x + i * (bar_w + gap), y, x + i * (bar_w + gap) + bar_w, y + h),
            radius=bar_w * 0.48, fill=color,
        )
    return img


def main() -> int:
    ASSETS.mkdir(parents=True, exist_ok=True)
    big = render(1024)
    png = big.resize((512, 512), Image.Resampling.LANCZOS)
    png.save(ASSETS / "app.png")
    big.resize((256, 256), Image.Resampling.LANCZOS).save(
        ASSETS / "app.ico", format="ICO", sizes=[(256, 256), (128, 128), (64, 64), (48, 48), (32, 32), (16, 16)]
    )
    print("生成：", ASSETS / "app.png", ASSETS / "app.ico")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
