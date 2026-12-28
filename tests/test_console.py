"""The same entry point is used from a terminal and with service log pipes."""

import os
import secrets
import subprocess
import sys
from pathlib import Path


def test_redirected_legacy_codepage(tmp_path):
    home = tmp_path.resolve() / "instance"
    env = {k: v for k, v in os.environ.items() if not k.startswith("FASTLOG_OSS_")}
    env.update(
        PYTHONUTF8="0",
        PYTHONIOENCODING="cp1252:strict",
        FASTLOG_OSS_HOME=str(home),
        FASTLOG_OSS_ADMIN_TOKEN=secrets.token_urlsafe(32),
    )
    run = subprocess.run(
        [sys.executable, "-m", "fastlog", "init", "--sample"],
        cwd=Path(__file__).resolve().parents[1],
        env=env,
        stdin=subprocess.DEVNULL,
        capture_output=True,
        timeout=30,
        check=True,
    )
    assert "实例已就绪" in run.stdout.decode("utf-8")
    assert (home / "config" / "config.yaml").is_file()
    assert env["FASTLOG_OSS_ADMIN_TOKEN"].encode() not in run.stdout + run.stderr
