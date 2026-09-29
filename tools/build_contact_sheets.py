#!/usr/bin/env python3
"""Build labeled review sheets for the Kilix head art pack."""

from __future__ import annotations

from pathlib import Path

from PIL import Image, ImageDraw, ImageFont


ROOT = Path(__file__).resolve().parents[1]
RUNTIME = ROOT / "assets" / "art" / "runtime" / "kilix"
PREVIEWS = ROOT / "assets" / "art" / "previews"

FAMILIES = {
    "emotions": [
        "neutral",
        "joy",
        "excitement",
        "concern",
        "sadness",
        "determination",
        "surprise",
        "thoughtful",
    ],
    "visemes": [
        "rest",
        "closed-mbp",
        "open-ah",
        "wide-ei",
        "round-ouwq",
        "teeth-fv",
        "tongue-lth",
    ],
    "eyes": ["open", "soft-half", "closed", "gaze-left", "gaze-right"],
    "motion": [
        "ears-relaxed",
        "ears-perked",
        "ears-back",
        "ear-cock-left",
        "ear-cock-right",
        "forelock-low",
        "forelock-medium",
        "forelock-high",
        "forelock-left",
        "forelock-right",
    ],
    "effects": ["embers-none", "embers-a", "embers-b", "embers-c", "embers-d"],
}

CELL_WIDTH = 224
CELL_HEIGHT = 250
IMAGE_SIZE = 208
MARGIN = 12
BACKGROUND = (24, 20, 30, 255)
CELL_BACKGROUND = (39, 33, 48, 255)
TEXT = (245, 239, 224, 255)


def sheet(entries: list[tuple[str, Path]], columns: int) -> Image.Image:
    rows = (len(entries) + columns - 1) // columns
    canvas = Image.new(
        "RGBA",
        (columns * CELL_WIDTH + 2 * MARGIN, rows * CELL_HEIGHT + 2 * MARGIN),
        BACKGROUND,
    )
    draw = ImageDraw.Draw(canvas)
    font = ImageFont.load_default()

    for index, (label, path) in enumerate(entries):
        column = index % columns
        row = index // columns
        left = MARGIN + column * CELL_WIDTH
        top = MARGIN + row * CELL_HEIGHT
        draw.rounded_rectangle(
            (left + 3, top + 3, left + CELL_WIDTH - 3, top + CELL_HEIGHT - 3),
            radius=10,
            fill=CELL_BACKGROUND,
        )
        with Image.open(path) as source:
            avatar = source.convert("RGBA")
            avatar.thumbnail((IMAGE_SIZE, IMAGE_SIZE), Image.Resampling.LANCZOS)
        image_left = left + (CELL_WIDTH - avatar.width) // 2
        image_top = top + 6 + (IMAGE_SIZE - avatar.height) // 2
        canvas.alpha_composite(avatar, (image_left, image_top))
        text_box = draw.textbbox((0, 0), label, font=font)
        text_width = text_box[2] - text_box[0]
        draw.text(
            (left + (CELL_WIDTH - text_width) // 2, top + IMAGE_SIZE + 18),
            label,
            font=font,
            fill=TEXT,
        )
    return canvas


def main() -> int:
    PREVIEWS.mkdir(parents=True, exist_ok=True)
    overview: list[tuple[str, Path]] = []
    for family, names in FAMILIES.items():
        entries = [(name, RUNTIME / family / f"{name}.png") for name in names]
        missing = [str(path) for _, path in entries if not path.is_file()]
        if missing:
            raise FileNotFoundError(", ".join(missing))
        family_sheet = sheet(entries, 4 if len(entries) > 5 else len(entries))
        family_sheet.save(PREVIEWS / f"kilix-{family}.png", format="PNG")
        overview.extend((f"{family}/{name}", path) for name, path in entries)

    sheet(overview, 5).save(PREVIEWS / "kilix-head-pack.png", format="PNG")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
