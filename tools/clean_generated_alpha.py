#!/usr/bin/env python3
"""Replace a generated border-connected matte with transparent alpha."""

from __future__ import annotations

import argparse
from collections import deque
from pathlib import Path

from PIL import Image


MAX_PIXELS = 16_777_216


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Remove a near-black or light-neutral matte connected to the image border."
    )
    parser.add_argument("input", type=Path)
    parser.add_argument("output", type=Path)
    return parser.parse_args()


def matte_kind(image: Image.Image) -> str:
    width, height = image.size
    samples: list[int] = []
    for x in range(0, width, max(1, width // 64)):
        for y in (0, height - 1):
            red, green, blue = image.getpixel((x, y))[:3]
            samples.append(max(red, green, blue))
    for y in range(0, height, max(1, height // 64)):
        for x in (0, width - 1):
            red, green, blue = image.getpixel((x, y))[:3]
            samples.append(max(red, green, blue))
    samples.sort()
    return "black" if samples[len(samples) // 2] < 32 else "light"


def is_matte(pixel: tuple[int, int, int], kind: str) -> bool:
    red, green, blue = pixel
    if kind == "black":
        return max(red, green, blue) <= 8
    return min(red, green, blue) >= 210 and max(red, green, blue) - min(
        red, green, blue
    ) <= 14


def clean(input_path: Path, output_path: Path) -> None:
    with Image.open(input_path) as source:
        source.load()
        if source.width * source.height > MAX_PIXELS:
            raise ValueError(f"image exceeds {MAX_PIXELS} decoded pixels")
        rgb = source.convert("RGB")

    width, height = rgb.size
    kind = matte_kind(rgb)
    pixels = rgb.load()
    background = bytearray(width * height)
    queue: deque[tuple[int, int]] = deque()

    def enqueue(x: int, y: int) -> None:
        offset = y * width + x
        if background[offset] or not is_matte(pixels[x, y], kind):
            return
        background[offset] = 1
        queue.append((x, y))

    for x in range(width):
        enqueue(x, 0)
        enqueue(x, height - 1)
    for y in range(height):
        enqueue(0, y)
        enqueue(width - 1, y)

    while queue:
        x, y = queue.popleft()
        if x:
            enqueue(x - 1, y)
        if x + 1 < width:
            enqueue(x + 1, y)
        if y:
            enqueue(x, y - 1)
        if y + 1 < height:
            enqueue(x, y + 1)

    rgba = rgb.convert("RGBA")
    output = rgba.load()
    for y in range(height):
        row = y * width
        for x in range(width):
            if background[row + x]:
                output[x, y] = (0, 0, 0, 0)

    output_path.parent.mkdir(parents=True, exist_ok=True)
    rgba.save(output_path, format="PNG", optimize=False)


def main() -> int:
    args = parse_args()
    clean(args.input, args.output)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
