#!/usr/bin/env python3
"""Canonicalize invisible RGB bytes in Kilix runtime PNGs.

Only pixels whose alpha channel is exactly zero are changed. Their RGB bytes
are set to zero so equivalent transparent pixels have one deterministic
representation. Visible and partially transparent pixels are left untouched.
"""

from __future__ import annotations

import argparse
import os
from pathlib import Path
import sys

from PIL import Image, ImageChops


ROOT = Path(__file__).resolve().parents[1]
DEFAULT_RUNTIME = ROOT / "assets" / "art" / "runtime" / "kilix"


class NormalizationError(RuntimeError):
    pass


def normalize(path: Path) -> int:
    try:
        with Image.open(path) as opened:
            opened.load()
            if opened.size != (1024, 1024) or opened.mode != "RGBA":
                raise NormalizationError(
                    f"{path}: expected a 1024x1024 RGBA runtime image"
                )
            image = opened.copy()
    except (OSError, ValueError) as error:
        raise NormalizationError(f"{path}: cannot decode PNG: {error}") from error

    red, green, blue, alpha = image.split()
    zero_alpha = alpha.point([255] + [0] * 255)
    nonzero_rgb = ImageChops.lighter(ImageChops.lighter(red, green), blue)
    nonzero_rgb = nonzero_rgb.point([0] + [255] * 255)
    change_mask = ImageChops.multiply(zero_alpha, nonzero_rgb)
    changed = change_mask.histogram()[255]
    if changed == 0:
        image.close()
        return 0

    image.paste((0, 0, 0, 0), mask=zero_alpha)
    temporary = path.with_name(f".{path.name}.normalize.tmp")
    try:
        image.save(
            temporary,
            format="PNG",
            optimize=False,
            compress_level=9,
        )
        os.replace(temporary, path)
    except OSError as error:
        try:
            temporary.unlink()
        except FileNotFoundError:
            pass
        raise NormalizationError(f"{path}: cannot replace PNG: {error}") from error
    finally:
        image.close()
    return changed


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "directory",
        nargs="?",
        type=Path,
        default=DEFAULT_RUNTIME,
        help="runtime image tree (default: assets/art/runtime/kilix)",
    )
    arguments = parser.parse_args()

    directory = arguments.directory.resolve()
    if not directory.is_dir():
        print(f"kilix alpha normalization: FAIL: not a directory: {directory}", file=sys.stderr)
        return 1
    paths = sorted(directory.glob("*/*.png"))
    if len(paths) != 35:
        print(
            f"kilix alpha normalization: FAIL: expected 35 PNGs, found {len(paths)}",
            file=sys.stderr,
        )
        return 1

    try:
        counts = [(path, normalize(path)) for path in paths]
    except NormalizationError as error:
        print(f"kilix alpha normalization: FAIL: {error}", file=sys.stderr)
        return 1

    changed_files = sum(count > 0 for _, count in counts)
    changed_pixels = sum(count for _, count in counts)
    print(
        "kilix alpha normalization: PASS "
        f"({changed_files} files rewritten, {changed_pixels} transparent pixels canonicalized)"
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
