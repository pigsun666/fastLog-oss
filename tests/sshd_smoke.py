"""OpenSSH protocol rehearsal for an ephemeral GitHub-hosted Ubuntu runner only."""

from __future__ import annotations

import os
import platform
import re
import socket
import subprocess
import sys
import tempfile
import time
from pathlib import Path
from zipfile import ZipFile

LOOPBACK = "127.0.0.1"
SSHD = Path("/usr/sbin/sshd")


def require_runner():
    if (
        sys.argv[1:] != ["--ci"]
        or os.getenv("GITHUB_ACTIONS") != "true"
        or os.getenv("RUNNER_ENVIRONMENT") != "github-hosted"
        or os.getenv("RUNNER_OS") != "Linux"
        or sys.platform != "linux"
        or platform.freedesktop_os_release().get("ID") != "ubuntu"
        or os.geteuid() == 0
        or not __debug__
    ):
        raise SystemExit(
            "Refusing to run outside non-root GitHub-hosted Ubuntu CI with --ci"
        )
    if not SSHD.is_file():
        raise SystemExit("The runner needs the OpenSSH server binary at /usr/sbin/sshd")

    import pwd

    user = pwd.getpwuid(os.getuid())
    if not re.fullmatch(r"[a-z_][a-z0-9_-]*", user.pw_name):
        raise SystemExit("Unsupported runner account name")
    return user


def make_key(path):
    from cryptography.hazmat.primitives import serialization as fmt
    from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

    key = Ed25519PrivateKey.generate()
    with os.fdopen(
        os.open(path, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600), "wb"
    ) as f:
        f.write(
            key.private_bytes(
                fmt.Encoding.PEM, fmt.PrivateFormat.OpenSSH, fmt.NoEncryption()
            )
        )
    return (
        key.public_key()
        .public_bytes(fmt.Encoding.OpenSSH, fmt.PublicFormat.OpenSSH)
        .decode("ascii")
    )


def configure(root, username):
    # Both identities are new. No host key discovery or ambient user keys.
    server_key = make_key(root / "server-key")
    client_key = make_key(root / "client-key")
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.bind((LOOPBACK, 0))
        port = sock.getsockname()[1]

    (root / "known_hosts").write_text(f"[{LOOPBACK}]:{port} {server_key}\n")
    (root / "authorized_keys").write_text(f'restrict,from="{LOOPBACK}" {client_key}\n')
    (root / "sshd_config").write_text(
        f"""AddressFamily inet
Port {port}
ListenAddress {LOOPBACK}:{port}
PidFile {root}/sshd.pid
HostKey {root}/server-key
AuthorizedKeysFile {root}/authorized_keys
AllowUsers {username}@{LOOPBACK}
UseDNS no
UsePAM no
StrictModes yes
PermitRootLogin no
AuthenticationMethods publickey
PubkeyAuthentication yes
PasswordAuthentication no
KbdInteractiveAuthentication no
PermitUserRC no
PermitUserEnvironment no
PermitTTY no
DisableForwarding yes
LoginGraceTime 10
LogLevel ERROR
Subsystem sftp internal-sftp
"""
    )
    return {
        "id": "ephemeral",
        "name": "CI OpenSSH",
        "os": "Linux",
        "transport": "ssh",
        "ip": LOOPBACK,
        "port": port,
        "accounts": ["ci"],
        "known_hosts": str(root / "known_hosts"),
        "credentials": {
            "ci": {"username": username, "key_file": str(root / "client-key")}
        },
    }


def publish_jar(root, host):
    from fastlog import engine

    live = root / "live.jar"
    live.write_bytes(b"old version")
    incoming = root / "incoming.jar"
    incoming.write_bytes(b"previous handoff")
    package = root / "candidate.jar"
    with ZipFile(package, "w") as archive:
        archive.writestr("META-INF/MANIFEST.MF", "Manifest-Version: 1.0\r\n\r\n")
        archive.writestr("data.bin", b"ci-test" * 50000)

    script = root / "update.sh"
    script.write_text(
        '#!/bin/sh\nset -eu\ncd "$(dirname "$0")"\n'
        "test -s incoming.jar\n"
        "cp -- live.jar previous.jar\n"
        "mv -- incoming.jar live.jar\n"
        "echo 'handoff complete' >> logs/app.log\n"
    )
    script.chmod(0o700)
    app = {
        "mode": "shell",
        "account": "ci",
        "path": str(live),
        "handoff": str(incoming),
        "script": str(script),
    }
    engine.check(app, host)
    assert not (root / "previous.jar").exists() and live.read_bytes() == b"old version"

    def verify():
        assert live.read_bytes() == package.read_bytes()
        assert (root / "previous.jar").read_bytes() == b"old version"
        assert not incoming.exists()

    engine.deploy(app, host, package, root / "work", "ci-jar", "", {}, print, verify)
    verify()


def publish_site(root, host):
    from fastlog import engine

    site = root / "web"
    site.mkdir()
    (site / "index.html").write_bytes(b"old site")
    (site / "config.js").write_bytes(b"keep")
    package = root / "site.zip"
    with ZipFile(package, "w") as archive:
        archive.writestr("index.html", "new site")
        archive.writestr("config.js", "defaults")
        archive.writestr("assets/main.css", "body {}")
    app = {
        "mode": "site",
        "account": "ci",
        "path": str(site),
        "ext": "zip",
        "keep": [{"path": "config.js", "kind": "文件", "must": True}],
    }

    def verify():
        assert (site / "index.html").read_bytes() == b"new site"
        assert (site / "config.js").read_bytes() == b"keep"
        assert (site / "assets/main.css").is_file()

    backup = engine.deploy(
        app, host, package, root / "work", "ci-site", ".", {}, print, verify
    )
    assert Path(backup) == root / "web.backup-ci-site"
    assert (Path(backup) / "index.html").read_bytes() == b"old site"
    verify()


def exercise(root, host):
    from fastapi import FastAPI
    from fastapi.testclient import TestClient

    from fastlog import hosts, logs

    hosts.test(host)
    folder = root / "logs"
    folder.mkdir()
    (root / "work").mkdir()
    file = folder / "app.log"
    file.write_bytes(b"starting\n")
    source = {"id": "ci", "path": str(folder), "host": host["id"], "account": "ci"}
    cfg = {"hosts": [host], "sources": [source]}
    reader = FastAPI()
    reader.include_router(logs.router(lambda: cfg, lambda: "admin", lambda: "admin"))
    with TestClient(reader) as client:
        params = {"source_id": "ci", "file": "app.log"}
        tail = client.get("/api/tail", params=params).raise_for_status().json()
        assert tail["content"] == "starting\n"
        with file.open("ab") as out:
            out.write("追加记录\n".encode())
        publish_jar(root, host)
        params.update(offset=tail["next_offset"], cursor=tail["cursor"])
        delta = client.get("/api/increment", params=params).raise_for_status().json()
        assert not delta["reset"] and delta["content"] == "追加记录\nhandoff complete\n"
        file.rename(folder / "previous.log")
        file.write_bytes(b"a longer replacement after rotating the log file\n")
        params.update(offset=delta["next_offset"], cursor=delta["cursor"])
        rotated = client.get("/api/increment", params=params).raise_for_status().json()
        assert rotated["reset"] and rotated["content"].encode() == file.read_bytes()
    publish_site(root, host)


def main():
    user = require_runner()
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
    # A private temporary directory under this user’s home satisfies StrictModes.
    with tempfile.TemporaryDirectory(prefix=".fastlog-ci-", dir=user.pw_dir) as folder:
        root = Path(folder).resolve()
        if not re.fullmatch(r"/[a-zA-Z0-9_./-]+", str(root)):
            raise SystemExit("Unsupported runner path")
        host = configure(root, user.pw_name)
        proc = subprocess.Popen(
            [str(SSHD), "-D", "-e", "-f", str(root / "sshd_config")],
            cwd=root,
            env={"PATH": "/usr/bin:/bin", "LANG": "C.UTF-8"},
            stdin=subprocess.DEVNULL,
            start_new_session=True,
        )
        try:
            deadline = time.monotonic() + 10
            pidfile = root / "sshd.pid"
            while not pidfile.exists() or pidfile.read_text().strip() != str(proc.pid):
                if proc.poll() is not None or time.monotonic() >= deadline:
                    raise RuntimeError("The isolated OpenSSH listener failed to start")
                time.sleep(0.05)
            exercise(root, host)
        finally:
            if proc.poll() is None:
                proc.terminate()
                try:
                    proc.wait(timeout=5)
                except subprocess.TimeoutExpired:
                    proc.kill()
                    proc.wait()
    print("OpenSSH SFTP, incremental logs, JAR handoff and site switch passed")


if __name__ == "__main__":
    main()
