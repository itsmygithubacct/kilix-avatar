#!/usr/bin/env python3
"""Read-only check of the exact sibling sources used for release builds."""
from __future__ import annotations

import argparse
from pathlib import Path
import subprocess

EXPECTED = {
    "kitty-terminal-session": "b6b4e1e4b6933d60bfc919a90d8e1f6f86b20e77",
    "soft-raster": "84330500c10852e2bec72d97db28a46b57bacf10",
    "kilix-assets SDK": "3fc7d8b624385aa070da0acd0720b063becfcc12",
}


def git(path: Path, *args: str) -> str:
    try:
        result = subprocess.run(["git", "-C", str(path), *args], capture_output=True,
                                text=True, timeout=10, check=False)
    except (OSError, subprocess.TimeoutExpired) as error:
        raise ValueError(f"Git could not inspect {path}: {error}") from error
    if result.returncode:
        raise ValueError(f"Git could not inspect {path}: {result.stderr.strip()}")
    return result.stdout.strip()


def verify(name: str, path: Path) -> None:
    if not path.is_dir():
        raise ValueError(f"{name}: missing source directory {path}")
    revision = git(path, "rev-parse", "HEAD")
    if revision != EXPECTED[name]:
        raise ValueError(f"{name}: expected {EXPECTED[name]}, found {revision}")
    changes = git(path, "status", "--porcelain=v1", "--untracked-files=all", "--", ".")
    if changes:
        raise ValueError(f"{name}: source checkout has local changes; release build is not reproducible")
    print(f"{name}: verified {revision} (clean)")


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--kitty-terminal-session", type=Path, required=True)
    parser.add_argument("--soft-raster", type=Path, required=True)
    parser.add_argument("--kilix-assets", type=Path, required=True)
    args = parser.parse_args()
    try:
        verify("kitty-terminal-session", args.kitty_terminal_session)
        verify("soft-raster", args.soft_raster)
        verify("kilix-assets SDK", args.kilix_assets)
    except ValueError as error:
        parser.exit(1, f"dependency verification failed: {error}\n")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
