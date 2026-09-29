#!/usr/bin/env python3
"""Validate every public Kilix art file against its integrity manifest."""

from __future__ import annotations

import hashlib
import json
from pathlib import Path, PurePosixPath
import stat
import sys

from PIL import Image


ROOT = Path(__file__).resolve().parents[1]
ART = ROOT / "assets" / "art"
MANIFEST = ART / "kilix-head-pack.json"
EXPECTED_SCHEMA = "kilix.avatar.art-pack/v1"
EXPECTED_PACK = "legend.kilix.head.v1"
RUNTIME_PREFIX = PurePosixPath("assets/art/runtime/kilix")


class ValidationError(RuntimeError):
    pass


def digest(path: Path) -> str:
    result = hashlib.sha256()
    with path.open("rb") as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b""):
            result.update(chunk)
    return result.hexdigest()


def safe_relative(raw: object) -> PurePosixPath:
    if not isinstance(raw, str) or not raw:
        raise ValidationError(f"invalid manifest path {raw!r}")
    path = PurePosixPath(raw)
    if path.is_absolute() or any(part in ("", ".", "..") for part in path.parts):
        raise ValidationError(f"unsafe manifest path {raw!r}")
    if "\\" in raw or any(ord(character) < 32 for character in raw):
        raise ValidationError(f"non-portable manifest path {raw!r}")
    return path


def transparent_rgb_is_zero(image: Image.Image) -> bool:
    data = image.tobytes()
    return all(data[index] != 0 or data[index - 3:index] == b"\0\0\0"
               for index in range(3, len(data), 4))


def expected_runtime_paths(manifest: dict[str, object]) -> set[str]:
    groups = manifest.get("groups")
    if not isinstance(groups, dict):
        raise ValidationError("manifest groups must be an object")
    expected: set[str] = set()
    for family in ("emotions", "visemes", "eyes", "motion", "effects"):
        names = groups.get(family)
        if not isinstance(names, list) or not names:
            raise ValidationError(f"manifest group {family!r} is missing")
        for name in names:
            if not isinstance(name, str) or not name:
                raise ValidationError(f"invalid {family} id {name!r}")
            expected.add(f"assets/art/runtime/kilix/{family}/{name}.png")
    return expected


def validate_record(record: object) -> str:
    if not isinstance(record, dict):
        raise ValidationError("every files entry must be an object")
    relative = safe_relative(record.get("path"))
    path = ROOT.joinpath(*relative.parts)
    try:
        information = path.lstat()
    except FileNotFoundError as error:
        raise ValidationError(f"missing {relative}") from error
    if not stat.S_ISREG(information.st_mode) or path.is_symlink():
        raise ValidationError(f"{relative} must be a regular non-symlink file")
    if ROOT.resolve() not in path.resolve().parents:
        raise ValidationError(f"{relative} resolves outside the project")
    if information.st_size != record.get("bytes"):
        raise ValidationError(f"byte-size mismatch for {relative}")
    actual_digest = digest(path)
    if actual_digest != record.get("sha256"):
        raise ValidationError(f"SHA-256 mismatch for {relative}")
    with Image.open(path) as image:
        image.load()
        if image.width != record.get("width") or image.height != record.get("height"):
            raise ValidationError(f"dimension mismatch for {relative}")
        if image.mode != record.get("mode"):
            raise ValidationError(f"mode mismatch for {relative}")
        alpha = "A" in image.getbands()
        if alpha is not record.get("alpha"):
            raise ValidationError(f"alpha declaration mismatch for {relative}")
        if relative.is_relative_to(RUNTIME_PREFIX):
            if image.size != (1024, 1024) or image.mode != "RGBA":
                raise ValidationError(f"runtime image {relative} is not 1024x1024 RGBA")
            extrema = image.getchannel("A").getextrema()
            if extrema != (0, 255):
                raise ValidationError(f"runtime image {relative} lacks bounded alpha")
            if not transparent_rgb_is_zero(image):
                raise ValidationError(f"runtime image {relative} has RGB under zero alpha")
    return relative.as_posix()


def validate() -> tuple[int, int]:
    try:
        manifest = json.loads(MANIFEST.read_text(encoding="utf-8"))
    except (OSError, UnicodeError, json.JSONDecodeError) as error:
        raise ValidationError(f"cannot parse {MANIFEST}: {error}") from error
    if manifest.get("schema") != EXPECTED_SCHEMA:
        raise ValidationError("unknown art-pack schema")
    if manifest.get("pack_id") != EXPECTED_PACK or \
            manifest.get("character_id") != "legend.kilix":
        raise ValidationError("unexpected pack or character id")
    files = manifest.get("files")
    if not isinstance(files, list) or not files:
        raise ValidationError("manifest files must be a non-empty array")
    bound = [validate_record(record) for record in files]
    if len(bound) != len(set(bound)):
        raise ValidationError("duplicate path in manifest")
    actual_pngs = {
        path.relative_to(ROOT).as_posix()
        for path in ART.rglob("*.png")
        if path.is_file()
    }
    if set(bound) != actual_pngs:
        missing = sorted(actual_pngs - set(bound))
        stale = sorted(set(bound) - actual_pngs)
        raise ValidationError(
            f"manifest/file-set mismatch: unbound={missing}, missing={stale}"
        )
    expected_runtime = expected_runtime_paths(manifest)
    actual_runtime = {
        path for path in bound if path.startswith(str(RUNTIME_PREFIX) + "/")
    }
    if actual_runtime != expected_runtime:
        raise ValidationError("runtime file set does not match declared groups")
    source = sum(path.startswith("assets/art/source/kilix/") for path in bound)
    runtime = len(actual_runtime)
    if source != 35 or runtime != 35:
        raise ValidationError(
            f"expected 35 source and 35 runtime images, got {source} and {runtime}"
        )
    return len(bound), runtime


def main() -> int:
    try:
        bound, runtime = validate()
    except ValidationError as error:
        print(f"kilix art validation: FAIL: {error}", file=sys.stderr)
        return 1
    print(f"kilix art validation: PASS ({bound} bound PNGs, {runtime} runtime)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
