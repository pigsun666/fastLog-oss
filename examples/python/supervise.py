"""Fixed start, stop and status operations for a local example, no user commands."""

import json
import os
import signal
import socket
import subprocess
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SHARED = ROOT / "shared"
STATE = SHARED / "process.json"
PORT = (SHARED / "port").read_text().strip()


def command(directory):
    # A framework launcher can replace argv[0] with the shared Python.app.
    # Keep the release-specific absolute entry point in the process identity.
    entry = (
        str(directory / "app/server.py") if sys.platform == "darwin" else "server.py"
    )
    return [str(directory / ".venv/bin/python"), "-I", "-B", entry, PORT]


def current():
    directory = (ROOT / "current").resolve(strict=True)
    if directory.parent != ROOT / "releases":
        raise RuntimeError("Unmanaged directory")
    return directory


def process():
    if not STATE.is_file():
        return None
    data = json.loads(STATE.read_text())
    pid, release = data["pid"], data["release"]
    if (
        not isinstance(pid, int)
        or pid <= 1
        or "/" in release
        or not release.startswith("r-")
    ):
        raise RuntimeError("Invalid process record")
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return None
    expected = command(ROOT / "releases" / release)
    if sys.platform == "linux":
        proc = Path("/proc") / str(pid)
        try:
            argv = (proc / "cmdline").read_bytes()
            if not argv:  # zombie
                return None
            match = [
                os.fsdecode(v) for v in argv.rstrip(b"\0").split(b"\0")
            ] == expected
        except FileNotFoundError:
            return None
    else:
        actual = subprocess.run(
            ["ps", "-ww", "-p", str(pid), "-o", "state=,command="],
            capture_output=True,
            text=True,
        ).stdout.strip()
        if not actual or actual.startswith("Z"):
            return None
        cmdline = actual.split(maxsplit=1)[-1]
        match = cmdline == " ".join(expected)
        if not match and sys.platform == "darwin":
            framework = (
                Path(sys.base_prefix) / "Resources/Python.app/Contents/MacOS/Python"
            )
            if framework.is_file():
                match = cmdline == " ".join([str(framework.resolve()), *expected[1:]])
    if not match:
        raise RuntimeError("Refusing to use an unrelated PID")
    return pid, release


def exited(pid):
    # Identity was verified before SIGTERM. During process teardown macOS ps
    # may still see the PID after argv has gone away. Do not re-read argv or
    # send any more signals while waiting for the old process to disappear.
    try:
        os.kill(pid, 0)
        if sys.platform == "linux":
            state = (
                (Path("/proc") / str(pid) / "stat")
                .read_text()
                .rsplit(")", 1)[1]
                .strip()
            )
        else:
            state = subprocess.run(
                ["ps", "-p", str(pid), "-o", "state="],
                capture_output=True,
                text=True,
                check=False,
            ).stdout.strip()
        return state.startswith("Z")
    except (ProcessLookupError, FileNotFoundError):
        return True


def start():
    directory = current()
    if process():
        raise RuntimeError("Already running")
    with (SHARED / "orders.log").open("ab") as log:
        child = subprocess.Popen(
            command(directory),
            cwd=directory / "app",
            stdin=subprocess.DEVNULL,
            stdout=log,
            stderr=subprocess.STDOUT,
            start_new_session=True,
        )
    try:
        wait_for_start(child, int(PORT))
        STATE.write_text(json.dumps({"pid": child.pid, "release": directory.name}))
    except BaseException:
        # This is our own, still unreaped child. Never select a PID by port.
        if child.poll() is None:
            child.terminate()
            try:
                child.wait(timeout=2)
            except subprocess.TimeoutExpired:
                child.kill()
                child.wait()
        raise


def wait_for_start(child, port, timeout=20):
    until = time.monotonic() + timeout
    while time.monotonic() < until:
        if child.poll() is not None:
            raise RuntimeError(f"Server exited during startup ({child.returncode})")
        try:
            with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as probe:
                probe.settimeout(0.15)
                probe.connect(("127.0.0.1", port))
                return
        except OSError:
            time.sleep(0.05)
    raise RuntimeError(f"Server did not listen on loopback within {timeout}s")


def main(action):
    if action == "run":  # systemd foreground mode
        directory = current()
        os.chdir(directory / "app")
        argv = command(directory)
        os.execv(argv[0], argv)
    if action == "start":
        start()
        return
    info = process()
    if action == "status":
        if not info:
            raise SystemExit(3)
        print("PID", *info)
    elif action == "stop":
        if info:
            try:
                os.kill(info[0], signal.SIGTERM)
            except ProcessLookupError:
                pass
            for _ in range(100):
                if exited(info[0]):
                    break
                time.sleep(0.05)
            else:
                raise RuntimeError("Server did not stop")
        STATE.unlink(missing_ok=True)
    else:
        raise ValueError("Unknown service action")


if __name__ == "__main__":
    main(sys.argv[1])
