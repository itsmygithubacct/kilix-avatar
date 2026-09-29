#!/usr/bin/env python3
"""Stage and remove only Avatar's shipped files; leave unknown user files."""
from __future__ import annotations

import os
from pathlib import Path
import subprocess
import tempfile


def main() -> None:
    source = Path(__file__).resolve().parents[1]
    build = Path(os.environ["KVA_INSTALL_BUILD_DIR"]).resolve()
    source_home = Path(os.environ["KVA_INSTALL_SOURCE_HOME"]).resolve()
    with tempfile.TemporaryDirectory(prefix="avatar-install-", dir=os.environ["TMPDIR"]) as temporary:
        stage = Path(temporary)
        common = ["make", f"BUILD_DIR={build}", f"SOURCE_HOME={source_home}",
                  f"DESTDIR={stage}"]

        install = subprocess.run([*common, "PREFIX=/usr/local", "install"], cwd=source,
                                 capture_output=True, text=True, check=False)
        assert install.returncode == 0, install.stdout + install.stderr
        shipped = {path for path in stage.rglob("*") if path.is_file()}
        assert len(shipped) >= 40, f"Incomplete staged install: {len(shipped)} files"
        assert (stage / "usr/local/bin/kilix-avatar") in shipped

        sentinel = stage / "usr/local/share/kilix-avatar/user-notes.txt"
        sentinel.write_text("Keep this user-owned file.\n", encoding="utf-8")
        for unsafe_prefix in ("/", "/usr/local/../../"):
            refused = subprocess.run([*common, f"PREFIX={unsafe_prefix}", "uninstall"],
                                     cwd=source, capture_output=True, text=True, check=False)
            assert refused.returncode != 0 and "Refusing" in refused.stderr
            assert all(path.exists() for path in shipped), "Root-prefix guard removed installed files"

        uninstall = subprocess.run([*common, "PREFIX=/usr/local", "uninstall"], cwd=source,
                                   capture_output=True, text=True, check=False)
        assert uninstall.returncode == 0, uninstall.stdout + uninstall.stderr
        assert not any(path.exists() for path in shipped), "Uninstall left shipped files behind"
        assert sentinel.read_text(encoding="utf-8") == "Keep this user-owned file.\n"
    print("staged install/uninstall preserves unknown user files: PASS")


if __name__ == "__main__":
    main()
