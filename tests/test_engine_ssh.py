"""End-to-end SSH wire test over a socket pair, with a temporary SFTP tree only."""

from __future__ import annotations

import hashlib
import os
import shlex
import socket
import threading
import zipfile
from pathlib import PurePosixPath

import paramiko
import pytest

from fastlog import engine, engine_io

HOST = {"id": "fake", "os": "Linux", "transport": "ssh"}


@pytest.fixture
def target(tmp_path, monkeypatch):
    root = tmp_path / "remote"
    root.mkdir()
    state = {"active": True, "actions": [], "break_hash": False}
    servers = []
    key = paramiko.RSAKey.generate(2048)

    def resolve(path):
        suffix = PurePosixPath(path).relative_to("/test")
        assert ".." not in suffix.parts
        return root.joinpath(*suffix.parts)

    def command(argv):
        if argv[:3] == ["mountpoint", "-q", "--"]:
            return (0 if argv[3] == state.get("mount") else 32), ""
        if argv[:2] == ["test", "-w"]:
            return (0 if resolve(argv[2]).exists() else 1), ""
        if argv[:3] == ["df", "-Pk", "--"]:
            return (
                0,
                "Filesystem 1K-blocks Used Available Use% Mounted on\n/dev/test 100000 0 100000 0% /test\n",
            )
        if argv[:2] == ["sha256sum", "--"]:
            sha = hashlib.sha256(resolve(argv[2]).read_bytes()).hexdigest()
            if state["break_hash"] and ".stage-" in argv[2]:
                sha = "0" * 64
            return 0, sha + "  " + argv[2] + "\n"
        if argv[:2] == ["systemctl", "show"]:
            status = "active" if state["active"] else "inactive"
            return 0, "LoadState=loaded\nActiveState=" + status + "\n"
        if argv[0] == "systemctl" and argv[1] in {"start", "stop"}:
            state["actions"].append(argv[1])
            state["active"] = argv[1] == "start"
            return 0, ""
        return 1, "test server: unknown action"

    class Server(paramiko.ServerInterface):
        def check_auth_password(self, username, password):
            return (
                paramiko.AUTH_SUCCESSFUL
                if (username, password) == ("deploy", "fixture")
                else paramiko.AUTH_FAILED
            )

        def check_channel_request(self, kind, chanid):
            return (
                paramiko.OPEN_SUCCEEDED
                if kind == "session"
                else paramiko.OPEN_FAILED_ADMINISTRATIVELY_PROHIBITED
            )

        def check_channel_exec_request(self, channel, request):
            code, text = command(shlex.split(request.decode()))
            if text:
                channel.sendall(text.encode())
            channel.send_exit_status(code)
            channel.shutdown_write()
            return True

    class Files(paramiko.SFTPServerInterface):
        def list_folder(self, path):
            return [
                paramiko.SFTPAttributes.from_stat(p.lstat(), filename=p.name)
                for p in resolve(path).iterdir()
            ]

        def lstat(self, path):
            try:
                return paramiko.SFTPAttributes.from_stat(resolve(path).lstat())
            except FileNotFoundError:
                return paramiko.SFTP_NO_SUCH_FILE

        def open(self, path, flags, attr):
            handle = paramiko.SFTPHandle(flags)
            if flags & os.O_WRONLY:
                assert flags & os.O_EXCL
                handle.writefile = resolve(path).open("xb")
            else:
                handle.readfile = resolve(path).open("rb")
            return handle

        def remove(self, path):
            resolve(path).unlink()
            return paramiko.SFTP_OK

        def rmdir(self, path):
            resolve(path).rmdir()
            return paramiko.SFTP_OK

        def mkdir(self, path, attr):
            resolve(path).mkdir()
            return paramiko.SFTP_OK

        def chattr(self, path, attr):
            resolve(path).chmod(attr.st_mode)
            return paramiko.SFTP_OK

        def rename(self, oldpath, newpath):
            assert not resolve(newpath).exists()
            resolve(oldpath).rename(resolve(newpath))
            return paramiko.SFTP_OK

        def posix_rename(self, oldpath, newpath):
            resolve(oldpath).replace(resolve(newpath))
            return paramiko.SFTP_OK

    def connect(host, account):
        assert all(host[k] == v for k, v in HOST.items()) and account == "deploy"
        client_sock, server_sock = socket.socketpair()
        transport = paramiko.Transport(server_sock)
        servers.append(transport)
        transport.add_server_key(key)
        transport.set_subsystem_handler("sftp", paramiko.SFTPServer, Files)
        transport.start_server(event=threading.Event(), server=Server())
        client = paramiko.SSHClient()
        client.get_host_keys().add("test.invalid", key.get_name(), key)
        client.connect(
            "test.invalid",
            sock=client_sock,
            username="deploy",
            password="fixture",
            allow_agent=False,
            look_for_keys=False,
            timeout=5,
        )
        return client

    monkeypatch.setattr(engine_io, "connect_for", connect)
    try:
        yield root, state
    finally:
        for transport in servers:
            transport.close()


def test_sftp_site_switch_and_recheck(target, tmp_path):
    root, _ = target
    live = root / "web app"
    live.mkdir()
    (live / "index.html").write_bytes(b"live")
    (live / "config.js").write_text("server")
    package = tmp_path / "site.zip"
    with zipfile.ZipFile(package, "w") as archive:
        archive.writestr("index.html", "candidate")
        archive.writestr("config.js", "default")
        archive.writestr("static/file.js", "test")
    app = {
        "mode": "site",
        "account": "deploy",
        "path": "/test/web app",
        "ext": "zip",
        "keep": [{"kind": "文件", "must": True, "path": "config.js"}],
    }
    assert engine.check(app, HOST)["first_actual"] is False
    evidence = []

    def verify():
        evidence.append((live / "index.html").read_text())
        assert (live / "config.js").read_text() == "server"
        if len(evidence) == 1:
            raise RuntimeError("probe offline")

    with pytest.raises(engine.DeployError) as failure:
        engine.deploy(app, HOST, package, tmp_path, "remote", ".", {}, print, verify)
    assert failure.value.recovery == "restored", str(failure.value)
    assert evidence == ["candidate", "live"]
    assert (root / "web app.failed-remote/static/file.js").read_text() == "test"


@pytest.mark.parametrize("corrupt", [False, True])
def test_remote_jar_upload_verified_before_stop(target, tmp_path, corrupt):
    root, state = target
    state["break_hash"] = corrupt
    app = {
        "mode": "systemd",
        "account": "deploy",
        "path": "/test/app.jar",
        "unit": "demo.service",
    }
    live = root / "app.jar"
    live.write_bytes(b"old")
    pkg = tmp_path / "artifact.jar"
    pkg.write_bytes(b"new" * 100000)

    def run():
        return engine.deploy(app, HOST, pkg, tmp_path, "r", "", {}, print, lambda: None)

    if corrupt:
        with pytest.raises(engine.DeployError, match="摘要不一致") as failure:
            run()
        assert failure.value.recovery == "unchanged"
        assert state["actions"] == [] and live.read_bytes() == b"old"
    else:
        assert run() == "/test/app.jar.backup-r"
        assert state["actions"] == ["stop", "start"]
        assert live.read_bytes() == pkg.read_bytes()
        assert (root / "app.jar.backup-r").read_bytes() == b"old"


@pytest.mark.parametrize("mode", ["site", "systemd"])
def test_remote_snapshot_and_restore_require_same_host_and_checked_staging(
    target, tmp_path, mode
):
    root, state = target
    name = "web app" if mode == "site" else "app.jar"
    app = dict(mode=mode, account="deploy", path="/test/" + name, unit="demo.service")
    site = mode == "site"
    if site:
        (root / name).mkdir()
    live = root / name / "index.html" if site else root / name
    live.write_bytes(b"previous")
    checks = engine.check(app, HOST)
    key = checks["hostKey"]
    assert len(key) == 64
    with pytest.raises(engine.DeployError, match="身份"):
        engine.snapshot(
            app,
            HOST,
            "ignored",
            print,
            signature=checks["fingerprint"],
            host_key="other",
        )
    backup = engine.snapshot(
        app, HOST, "origin", print, signature=checks["fingerprint"], host_key=key
    )
    assert backup == "/test/" + name + ".backup-origin"
    assert not state["actions"] and state["active"]
    live.write_bytes(b"current")
    with pytest.raises(ValueError, match="身份"):
        engine.backup_info(app, HOST, backup, host_key="other")
    data = engine.backup_info(app, HOST, backup, live=True, host_key=key)
    assert data["hostKey"] == key and data["files"] == 1 and data["bytes"] == 8
    assert data["liveSha"] != data["sha"]

    def restore(task, host_key):
        return engine.restore(
            app,
            HOST,
            backup,
            tmp_path,
            task,
            print,
            lambda: None,
            expected=data["sha"],
            live_sha=data["liveSha"],
            host_key=host_key,
        )

    with pytest.raises(engine.DeployError, match="身份"):
        restore("changed", "different")
    state["break_hash"] = True
    with pytest.raises(engine.DeployError, match="暂存") as exc:
        restore("bad", key)
    assert exc.value.recovery == "unchanged"
    assert not state["actions"] and live.read_bytes() == b"current"
    state["break_hash"] = False
    other = restore("ok", key)
    assert other == "/test/" + name + ".backup-ok"
    assert live.read_bytes() == b"previous"
    assert engine.backup_info(app, HOST, backup)["sha"] == data["sha"]
    assert engine.backup_info(app, HOST, other)["sha"] == data["liveSha"]
    assert state["actions"] == ([] if site else ["stop", "start"])
    assert not (tmp_path / "candidate").exists()
