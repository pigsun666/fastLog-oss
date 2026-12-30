"""Exercise a disposable upgrade and restore using only local code and loopback.

Run from the current release after installing its dependencies:
    python tests/upgrade_smoke.py [--previous /path/to/FastLog-OSS-0.9.0]
"""

from __future__ import annotations

import argparse
import hashlib
import http.client
import json
import os
import secrets
import socket
import subprocess
import sys
import tempfile
import time
from contextlib import closing
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parents[1]
HOST = "127.0.0.1"
COMMAND = (sys.executable, "-B", "-m", "fastlog")


def run(env, *args, source=ROOT):
    result = subprocess.run(
        [*COMMAND, *args],
        cwd=source,
        env=env,
        stdin=subprocess.DEVNULL,
        capture_output=True,
        timeout=60,
    )
    token = env["FASTLOG_OSS_ADMIN_TOKEN"]
    output = (result.stdout + result.stderr).decode("utf-8", "replace")
    if token in output:
        raise RuntimeError("Unexpected credential in console output")
    if result.returncode:
        raise RuntimeError(f"{args[0]} failed ({result.returncode}): {output[-1200:]}")
    if "--json" in args:
        report = json.loads(result.stdout)
        assert isinstance(report, dict) and report.get("ok") is True, args[0]
        assert report["sources"] == 1 and report["apps"] == 0, args[0]
    return result.stdout.decode("utf-8").strip()


def sample(home):
    for name in ("config.yaml", ".active.yaml"):
        data = yaml.safe_load((home / "config" / name).read_bytes())
        (source,) = data["sources"]
        assert source["id"] == "sample"
        assert Path(source["path"]) == home / "sample-logs"
    return (home / "sample-logs" / "application.log").read_bytes()


def contents(root):
    checks = {
        path.relative_to(root).as_posix(): hashlib.sha256(path.read_bytes()).digest()
        for path in root.rglob("*")
        if path.is_file() and path.name != ".running"
    }
    assert checks, "Snapshot or instance is empty"
    return checks


def check_server(home, env, version):
    with socket.socket() as sock:
        sock.bind((HOST, 0))
        port = sock.getsockname()[1]
    env = dict(
        env,
        FASTLOG_OSS_HOME=str(home),
        FASTLOG_OSS_LISTEN=HOST,
        FASTLOG_OSS_PORT=str(port),
    )
    cookie = ""

    def api(route, payload=None):
        nonlocal cookie
        with closing(http.client.HTTPConnection(HOST, port, timeout=3)) as conn:
            headers = {"X-FastLog": "1", "Content-Type": "application/json"}
            if cookie:
                headers["Cookie"] = cookie
            body = None if payload is None else json.dumps(payload).encode()
            conn.request("POST" if body else "GET", "/api/" + route, body, headers)
            with conn.getresponse() as response:
                assert response.status == 200, (route, response.status)
                if route == "login":
                    cookie = response.getheader("Set-Cookie", "").split(";", 1)[0]
                    assert cookie
                return json.load(response)

    proc = subprocess.Popen(
        [*COMMAND, "serve"],
        cwd=ROOT,
        env=env,
        stdin=subprocess.DEVNULL,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )
    try:
        deadline = time.monotonic() + 40
        while True:
            if proc.poll() is not None or time.monotonic() >= deadline:
                raise RuntimeError("Restored console failed to start")
            try:
                health = api("health")
                break
            except OSError:
                time.sleep(0.1)
        assert health["status"] == "ok" and health["version"] == version
        login = api("login", {"token": env["FASTLOG_OSS_ADMIN_TOKEN"]})
        assert login["role"] == "admin"
        state = api("state")
        assert state["role"] == "admin" and not state["pending"]
        assert not state["manual"] and not state["feature"]
        assert Path(state["paths"]["data"]) == home / "data"
        assert Path(state["sources"][0]["path"]) == home / "sample-logs"
        tail = api("tail?source_id=sample&file=application.log")["content"]
        assert "示例订单" in tail and "after-upgrade" not in tail
    finally:
        if proc.poll() is None:
            proc.terminate()
            try:
                proc.wait(timeout=15)
            except subprocess.TimeoutExpired:
                proc.kill()
                proc.wait(timeout=10)


def main():
    if not __debug__:
        raise SystemExit("Assertions are required for this rehearsal")
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--previous", type=Path, help="Trusted extracted release directory"
    )
    args = parser.parse_args()
    previous = args.previous.resolve(strict=True) if args.previous else ROOT
    if not (previous / "fastlog" / "__main__.py").is_file():
        raise SystemExit("Point --previous at the extracted FastLog OSS directory")
    with tempfile.TemporaryDirectory(prefix="fastlog-upgrade-") as tmp:
        root = Path(tmp).resolve() / "升级 演练"
        root.mkdir()
        old, new, restored = root / "旧 实例", root / "新 实例", root / "恢复 实例"
        snapshot = root / "升级前 完整备份"
        env = {
            key: value
            for key, value in os.environ.items()
            if not key.startswith("FASTLOG_") and key != "PYTHONSAFEPATH"
        }
        env.update(
            FASTLOG_OSS_ADMIN_TOKEN=secrets.token_urlsafe(24),
            FASTLOG_OSS_HOME=str(old),
            PYTHONUTF8="1",
        )
        before = run(env, "--version", source=previous)
        current = run(env, "--version")
        run(env, "init", "--sample", source=previous)
        starting_log = sample(old)
        original = contents(old)
        run(env, "doctor", "--home", old, "--json")
        run(env, "upgrade", "--home", old, "--backup", snapshot, "--to", new, "--json")
        saved = contents(snapshot)
        assert contents(snapshot / "instance") == original
        assert sample(new) == starting_log
        with (new / "sample-logs" / "application.log").open("ab") as target:
            target.write(b"after-upgrade\n")
        assert b"after-upgrade" in sample(new)
        run(env, "verify", snapshot, "--json")
        run(env, "restore", snapshot, "--to", restored, "--json")
        assert contents(snapshot) == saved and contents(old) == original
        assert sample(restored) == starting_log == sample(old)
        print(f"PASS {before} -> {current}, offline upgrade, verification and restore")
        check_server(restored, env, current)
        print("PASS restored loopback console, login, config and sample log")


if __name__ == "__main__":
    main()
