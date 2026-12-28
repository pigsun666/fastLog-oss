"""Optional Linux exercise in a disposable, non-root test container.

No Docker socket or forwarded ports are needed. Run as an ephemeral user with
openssh-server available, after the normal suite. Only loopback is used.
"""

from __future__ import annotations

import os
import pwd
import subprocess
import sys
import tempfile
import time
from pathlib import Path

from sshd_smoke import SSHD, configure


def main():
    if (
        sys.platform != "linux"
        or os.geteuid() == 0
        or sys.argv[1:] != ["--isolated-container"]
        or not Path("/.dockerenv").exists()
        or not __debug__
    ):
        raise SystemExit("Use a disposable Linux container as a non-root account")
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
    from test_native import exercise_release

    user = pwd.getpwuid(os.getuid())
    with tempfile.TemporaryDirectory(prefix="flphase2native-", dir=user.pw_dir) as home:
        root = Path(home)
        host = configure(root, user.pw_name)
        sshd = subprocess.Popen(
            [str(SSHD), "-D", "-e", "-f", str(root / "sshd_config")],
            stdin=subprocess.DEVNULL,
            cwd=root,
        )
        try:
            expires = time.monotonic() + 10
            while not (root / "sshd.pid").is_file():
                if sshd.poll() is not None or time.monotonic() > expires:
                    raise RuntimeError("Loopback sshd not ready")
                time.sleep(0.05)
            exercise_release(root / "orders", host, "ci")
        finally:
            if sshd.poll() is None:
                sshd.terminate()
                sshd.wait(timeout=10)
    print(
        "Linux OpenSSH: prepare, switch, recover HTTP 503, rollback and control passed"
    )


if __name__ == "__main__":
    main()
