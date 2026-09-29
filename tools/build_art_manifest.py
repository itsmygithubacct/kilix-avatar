#!/usr/bin/env python3
"""Build the public provenance and integrity manifest for Kilix head artwork."""

from __future__ import annotations

import hashlib
import json
from pathlib import Path

from PIL import Image


ROOT = Path(__file__).resolve().parents[1]
ART = ROOT / "assets" / "art"
OUTPUT = ART / "kilix-head-pack.json"

GROUPS = {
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

REQUESTS = {
    "emotions": {
        "neutral": "approved calm, attentive identity master",
        "joy": "warm eyes, lifted brows and cheeks, closed smile",
        "excitement": "raised brows, bright gaze, modest delighted open smile",
        "concern": "raised inner brows, softened eyelids, worried mouth",
        "sadness": "sorrowful brows, lowered gaze, gentle frown",
        "determination": "focused eyes, inward lowered brows, firm mouth",
        "surprise": "raised brows, fully open eyes, small round mouth",
        "thoughtful": "asymmetric brow, upward side gaze, contemplative mouth and ear",
    },
    "visemes": {
        "rest": "approved neutral closed mouth",
        "closed-mbp": "compressed bilabial M/B/P closure",
        "open-ah": "medium vertical A/AA/AH opening",
        "wide-ei": "wide shallow E/EE/I opening",
        "round-ouwq": "compact rounded O/U/W/Q opening",
        "teeth-fv": "lower lip against upper front teeth for F/V",
        "tongue-lth": "tongue tip at upper front incisors for L/TH",
    },
    "eyes": {
        "open": "approved neutral open eyes",
        "soft-half": "relaxed half-open eyelids",
        "closed": "fully closed neutral eyelids",
        "gaze-left": "both pupils shifted toward image-left",
        "gaze-right": "both pupils shifted toward image-right",
    },
    "motion": {
        "ears-relaxed": "approved neutral ear pose",
        "ears-perked": "both ears subtly upright and forward",
        "ears-back": "both ears modestly rotated backward and outward",
        "ear-cock-left": "image-left ear subtly tilted outward",
        "ear-cock-right": "image-right ear subtly tilted outward",
        "forelock-low": "shorter, dimmer ember-orange forelock",
        "forelock-medium": "approved neutral forelock",
        "forelock-high": "taller, brighter yellow-core forelock",
        "forelock-left": "upper forelock flicker toward image-left",
        "forelock-right": "upper forelock flicker toward image-right",
    },
    "effects": {
        "embers-none": "no detached embers",
        "embers-a": "sparse side ember pattern A",
        "embers-b": "sparse side ember pattern B",
        "embers-c": "upper arc ember pattern",
        "embers-d": "lower drifting ember pattern",
    },
}


def sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def image_record(path: Path, role: str) -> dict[str, object]:
    with Image.open(path) as image:
        image.load()
        width, height = image.size
        mode = image.mode
        alpha = "A" in image.getbands()
    return {
        "path": path.relative_to(ROOT).as_posix(),
        "role": role,
        "width": width,
        "height": height,
        "mode": mode,
        "alpha": alpha,
        "bytes": path.stat().st_size,
        "sha256": sha256(path),
    }


def main() -> int:
    files: list[dict[str, object]] = []
    for tree, role in (("source", "generated-master"), ("runtime", "runtime-derivative")):
        for path in sorted((ART / tree / "kilix").glob("*/*.png")):
            files.append(image_record(path, role))
    for path in sorted((ART / "previews").glob("*.png")):
        files.append(image_record(path, "public-preview"))

    manifest = {
        "schema": "kilix.avatar.art-pack/v1",
        "pack_id": "legend.kilix.head.v1",
        "character_id": "legend.kilix",
        "status": "generated-review-set",
        "generated_utc_date": "2026-08-26",
        "identity_contract": {
            "head_only": True,
            "glasses_or_visor": False,
            "cheek_markings": False,
            "background": "transparent",
            "style": "pixel-inspired painterly 2D game illustration",
            "immutable_master": "assets/art/source/kilix/emotions/neutral.png",
        },
        "upstream_references": [
            {
                "repository": "legend-of-kilix",
                "revision": "d096b3c85a4ee7fcec9968840ae1616dbc125fea",
                "path": "assets/graphics/models/kilix-model-sheet.png",
                "sha256": "549d724410b2453423d31bc406a5ab6960928db519a1c89009e35590c5664069",
                "license": "CC-BY-NC-SA-4.0",
            },
            {
                "repository": "kilix-land-desktop",
                "revision": "fb441ab7a4de2e04f32be33d96d98fc88cb8723f",
                "path": "assets/graphics/casts/legend-portraits.png",
                "sha256": "d012051efcfb26246b91243bb3676e2871d1dcaaeb7b7a267945fca98a4b0ffb",
                "license": "CC-BY-NC-SA-4.0",
            },
            {
                "repository": "kilix-land-desktop",
                "revision": "fb441ab7a4de2e04f32be33d96d98fc88cb8723f",
                "path": "assets/graphics/casts/legend-player.png",
                "sha256": "065f71f24064e34abca7d0827abb8f78a5390f5fc1729cfbe6c4d680ea840515",
                "license": "CC-BY-NC-SA-4.0",
            },
        ],
        "authoring": {
            "tool": "OpenAI Codex built-in image-generation tool",
            "model_identity": "not exposed by the built-in tool",
            "method": "identity-preserving image edits against one approved master",
            "prompt_record": "concise public summaries; raw generations and narrative review remain private",
            "base_prompt_summaries": [
                "derive one canonical Kilix master from the three bound references",
                "convert the avatar to an isolated head and remove cheek checker markings",
                "remove the forehead glasses/visor and reconstruct natural flame-orange fur",
                "preserve transparent alpha, clean cheeks, and the glasses-free identity for every variant",
            ],
            "requested_variants": REQUESTS,
        },
        "postprocessing": {
            "alpha_cleanup": {
                "tool": "tools/clean_generated_alpha.py",
                "operation": "remove only border-connected near-black or light-neutral generated mattes",
                "raw_outputs": "retained outside the public tree",
            },
            "runtime_normalization": {
                "tool": "ffmpeg",
                "canvas": [1024, 1024],
                "pixel_format": "RGBA",
                "scale": "fit within 1024x1024 preserving aspect ratio using Lanczos",
                "pad": "center on transparent 1024x1024 canvas",
                "metadata": "stripped",
            },
            "transparent_rgb_canonicalization": {
                "tool": "tools/normalize_runtime_alpha.py",
                "operation": "set RGB to zero only where alpha is exactly zero",
                "visible_pixels_changed": False,
            },
            "preview_generation": "tools/build_contact_sheets.py",
        },
        "license": {
            "artwork": "CC-BY-NC-SA-4.0",
            "license_file": "assets/LICENSE",
            "changes_indicated": True,
        },
        "groups": GROUPS,
        "files": files,
    }

    OUTPUT.write_text(json.dumps(manifest, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
