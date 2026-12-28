"""Boot the supplied WinSW template on a temporary GitHub-hosted Windows runner."""

from __future__ import annotations

import hashlib
import json
import os
import shutil
import socket
import subprocess
import sys
import tempfile
import time
import urllib.request
import uuid
import venv
from pathlib import Path
from xml.etree import ElementTree as ET

URL = "https://github.com/winsw/winsw/releases/download/v2.12.0/WinSW.NET4.exe"
SHA256 = "923111c7142b3dc783a3c722b19b8a21bcb78222d7a136ac33f0ca8a29f4cb66"


def main():
    if (
        sys.argv[1:] != ["--ci"]
        or sys.platform != "win32"
        or os.environ.get("GITHUB_ACTIONS") != "true"
        or os.environ.get("RUNNER_ENVIRONMENT") != "github-hosted"
    ):
        raise SystemExit("Only run on a temporary GitHub-hosted Windows worker")
    source = Path(__file__).resolve().parents[1]
    name = "FastLogOSSWrapper" + uuid.uuid4().hex
    with tempfile.TemporaryDirectory(dir=os.environ["RUNNER_TEMP"]) as tmp:
        root = Path(tmp)
        for dirname in ("scripts", "fastlog", "static"):
            shutil.copytree(
                source / dirname,
                root / dirname,
                ignore=shutil.ignore_patterns("__pycache__"),
            )
        # The runner Python already contains all runtime dependencies.
        venv.EnvBuilder(system_site_packages=True).create(root / ".venv")
        with urllib.request.urlopen(URL, timeout=45) as res:
            blob = res.read(1024**2)
        if hashlib.sha256(blob).hexdigest() != SHA256:
            raise RuntimeError("Unexpected WinSW binary")
        tool = root / "scripts" / "FastLogOSS.exe"
        tool.write_bytes(blob)
        xml = tool.with_suffix(".xml")
        tree = ET.parse(xml)
        svc = tree.getroot()
        for tag in ("id", "name"):
            svc.find(tag).text = name
        state = root / "state"
        instance = state / "instance"
        instance.mkdir(parents=True)
        logs = state / "service-logs"
        logs.mkdir()
        svc.find("logpath").text = str(logs)
        svc.find("env[@name='FASTLOG_OSS_HOME']").set("value", str(instance))
        with socket.socket() as sock:
            sock.bind(("127.0.0.1", 0))
            port = sock.getsockname()[1]
        ET.SubElement(svc, "env", name="FASTLOG_OSS_PORT", value=str(port))
        tree.write(xml, encoding="utf-8")

        def run(*args, check=True):
            subprocess.run(args, check=check, timeout=60, cwd=root)

        run("icacls.exe", root, "/grant", "*S-1-5-19:(OI)(CI)RX")
        run("icacls.exe", state, "/grant", "*S-1-5-19:(OI)(CI)M")

        def service(action):
            run("cmd.exe", "/d", "/c", r"scripts\service.bat", action)

        service("install")
        try:
            service("start")
            for _ in range(40):
                try:
                    with urllib.request.urlopen(
                        f"http://127.0.0.1:{port}/api/health", timeout=2
                    ) as r:
                        assert json.load(r)["status"] == "ok"
                    assert (instance / "config" / "config.yaml").exists()
                    service("status")
                    print("WinSW started FastLog OSS with an isolated instance")
                    return
                except OSError:
                    time.sleep(1)
            for path in logs.glob("*.log"):
                print(path.name, path.read_text(errors="replace")[-1500:])
            raise RuntimeError("Timed out waiting for FastLog OSS under WinSW")
        finally:
            service("stop")
            service("uninstall")
            # SCM may report Stopped just before the final executable handle closes.
            for binary in (root / ".venv" / "Scripts" / "python.exe", tool):
                deadline = time.monotonic() + 15
                while True:
                    try:
                        binary.rename(binary.with_suffix(".finished"))
                        break
                    except PermissionError:
                        if time.monotonic() >= deadline:
                            raise
                        time.sleep(0.25)
            print("WinSW and Python exited and released their files")


if __name__ == "__main__":
    main()
