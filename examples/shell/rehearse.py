"""Exercise update.sh in an isolated directory with marker files in place of a service."""

from __future__ import annotations

import shutil
import subprocess
import tempfile
from pathlib import Path


def main():
    with tempfile.TemporaryDirectory(prefix="fastlog-shell-demo-") as folder:
        root = Path(folder)
        script = root / "update.sh"
        shutil.copyfile(Path(__file__).with_name("update.sh"), script)
        script.chmod(0o700)
        for name, body in {
            "start": 'if [ "$(cat app.jar)" = "bad" ]; then exit 1; fi\necho yes > state',
            "stop": "echo no > state",
            "status": 'if [ "$(cat state)" != "yes" ]; then exit 3; fi',
        }.items():
            hook = root / f"{name}.sh"
            hook.write_text(f"#!/bin/sh\nset -eu\n{body}\n", encoding="utf-8")
            hook.chmod(0o700)
        (root / "state").write_bytes(b"yes\n")
        online = root / "app.jar"
        online.write_bytes(b"v1")
        incoming = root / "incoming" / "app.jar"
        incoming.parent.mkdir()
        for package, expected_exit in [(b"v2", 0), (b"bad", 1)]:
            incoming.write_bytes(package)
            completed = subprocess.run([script], cwd=root, check=False)
            assert completed.returncode == expected_exit
            assert online.read_bytes() == b"v2"
            assert (root / "state").read_bytes().strip() == b"yes"
            assert not (root / ".fastlog-update-lock").exists()
        previous = sorted(
            p.read_bytes() for p in root.glob(".fastlog-backup.*/previous.jar")
        )
        assert previous == [b"v1", b"v2"]
        print("OK: simulated update, startup failure, restoration and service state.")


if __name__ == "__main__":
    main()
