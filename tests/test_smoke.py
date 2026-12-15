#!/usr/bin/env python3
"""Black-box build and deterministic-render smoke tests."""

from __future__ import annotations

import hashlib
from pathlib import Path
import subprocess
import sys
import tempfile


def run(*argv: str, expected: int = 0) -> subprocess.CompletedProcess[bytes]:
    result = subprocess.run(argv, stdin=subprocess.DEVNULL,
                            stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                            check=False)
    if result.returncode != expected:
        raise AssertionError(
            f"{argv!r} returned {result.returncode}, expected {expected}\n"
            f"stdout={result.stdout!r}\nstderr={result.stderr!r}"
        )
    return result


def digest(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def main() -> int:
    binary = str(Path(sys.argv[1]).resolve())
    expected_version = (
        Path(__file__).resolve().parents[1] / "VERSION"
    ).read_text(encoding="ascii").strip()
    version = run(binary, "--version").stdout.decode("ascii").strip()
    assert version == f"kilix-avatar {expected_version}"
    with tempfile.TemporaryDirectory(prefix="kilix-avatar-test-") as directory:
        root = Path(directory)
        first = root / "first.ppm"
        second = root / "second.ppm"
        other = root / "other.ppm"
        common = (
            "--emotion", "joy", "--speaking", "--frame-at", "2.25",
            "--width", "640", "--height", "480", "--seed", "4242",
        )
        run(binary, *common, "--headless-frame", str(first))
        run(binary, *common, "--headless-frame", str(second))
        run(binary, "--emotion", "sadness", "--frame-at", "2.25",
            "--width", "640", "--height", "480", "--seed", "4242",
            "--headless-frame", str(other))
        assert first.read_bytes().startswith(b"P6\n640 480\n255\n")
        assert digest(first) == digest(second)
        assert digest(first) != digest(other)
        # The requested expression must already be present at time zero,
        # without waiting for a transition from the initialized neutral pose.
        crops = []
        for mood in ("neutral", "joy"):
            run(binary, "--emotion", mood, "--frame-at", "0", "--width", "640",
                "--height", "480", "--headless-frame", str(first))
            pixels = first.read_bytes().split(b"\n", 3)[3]
            crops.append(b"".join(pixels[(y * 640 + 220) * 3:(y * 640 + 420) * 3]
                                  for y in range(230, 310)))
        assert crops[0] != crops[1]
        run(binary, "--chat", "--say", "A multiline\ndraft with café and 猫.",
            "--width", "640", "--height", "480", "--seed", "42",
            "--headless-frame", str(first))
        run(binary, "--chat", "--say", "A multiline\ndraft with café and 猫.",
            "--width", "640", "--height", "480", "--seed", "42",
            "--headless-frame", str(second))
        assert digest(first) == digest(second)
    run(binary, "--character", "chumrunner.rook", expected=2)
    run(binary, "--duration", "nan", expected=2)
    run(binary, "--duration", "inf", expected=2)
    run(binary, "--ollama", "http://127.0.0.1:11434", expected=2)
    run(binary, "--chat", "--demo", expected=2)
    assert b"--model-file PATH" in run(binary, "--help").stdout
    assert b"--model qwen3.5-4b-q4km" in run(binary, "--help").stdout
    run(binary, "--model-file", "/models/installed.gguf", expected=2)
    for backend in ((), ("--model", "qwen3:0.6b"), ("--model", "bonsai-8b"),
                    ("--ollama", "http://127.0.0.1:11434", "--model", "qwen-0.8b-no-loop-02"),
                    ("--managed-ollama", "--model", "qwen-0.8b-no-loop-02")):
        refused = run(binary, "--chat", *backend, "--model-file", "/models/installed.gguf", expected=2)
        assert b"--model-file requires --model qwen-0.8b-no-loop-02" in refused.stderr
    print("avatar smoke tests: PASS")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
