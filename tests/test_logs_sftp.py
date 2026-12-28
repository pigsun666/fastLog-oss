"""Paramiko-to-Paramiko SFTP over a socket pair; no host or SSH service needed."""

import os
import socket
import threading
from pathlib import PurePosixPath

import paramiko
import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from fastlog import hosts, logs


class Server(paramiko.ServerInterface):
    def check_auth_password(self, username, password):
        if username == "reader" and password == "sftp-test-only":
            return paramiko.AUTH_SUCCESSFUL
        return paramiko.AUTH_FAILED

    def check_channel_request(self, kind, chanid):
        if kind == "session":
            return paramiko.OPEN_SUCCEEDED
        return paramiko.OPEN_FAILED_ADMINISTRATIVELY_PROHIBITED


class Handle(paramiko.SFTPHandle):
    def stat(self):
        return paramiko.SFTPAttributes.from_stat(os.fstat(self.readfile.fileno()))


@pytest.fixture
def remote(tmp_path, monkeypatch):
    root = tmp_path / "logs"
    root.mkdir()
    state = {"offline": False}

    class Files(paramiko.SFTPServerInterface):
        def _resolve(self, path):
            rel = PurePosixPath(path).relative_to("/logs")
            assert ".." not in rel.parts
            return root.joinpath(*rel.parts)

        def list_folder(self, path):
            return [
                paramiko.SFTPAttributes.from_stat(f.lstat(), filename=f.name)
                for f in self._resolve(path).iterdir()
            ]

        def lstat(self, path):
            try:
                return paramiko.SFTPAttributes.from_stat(self._resolve(path).lstat())
            except FileNotFoundError:
                return paramiko.SFTP_NO_SUCH_FILE

        def open(self, path, flags, attr):
            if state.get("disconnect"):
                # A genuine established session drops between lstat and open.
                transports[-1].close()
                return paramiko.SFTP_FAILURE
            handle = Handle(flags)
            handle.readfile = self._resolve(path).open("rb")
            return handle

    key = paramiko.RSAKey.generate(2048)
    known = tmp_path / "known_hosts"
    testname = "ssh-test.invalid"
    saved = paramiko.HostKeys()
    saved.add(testname, key.get_name(), key)
    saved.save(str(known))
    host = {
        "id": "remote",
        "transport": "ssh",
        "known_hosts": str(known),
        "accounts": ["logs"],
        "ip": testname,
        "port": 22,
        "credentials": {
            "logs": {
                "username": "reader",
                "password_env": "FASTLOG_OSS_SSH_TEST_READER",
            }
        },
    }
    source = {"id": "test", "host": "remote", "account": "logs", "path": "/logs"}
    monkeypatch.setenv("FASTLOG_OSS_SSH_TEST_READER", "sftp-test-only")
    transports = []
    original = paramiko.SSHClient.connect

    def connect(self, hostname, **kwargs):
        assert not kwargs["look_for_keys"] and not kwargs["allow_agent"]
        if state["offline"]:
            raise ConnectionError
        client, server = socket.socketpair()
        transport = paramiko.Transport(server)
        transports.append(transport)
        transport.add_server_key(key)
        transport.set_subsystem_handler("sftp", paramiko.SFTPServer, Files)
        transport.start_server(event=threading.Event(), server=Server())
        original(self, hostname, sock=client, **kwargs)

    monkeypatch.setattr(paramiko.SSHClient, "connect", connect)
    app = FastAPI()
    cfg = {"hosts": [host], "sources": [source]}
    app.include_router(logs.router(lambda: cfg, lambda: None, lambda: None))
    try:
        with TestClient(app) as client:
            yield client, host, source, root, state
    finally:
        for transport in transports:
            transport.close()


def test_remote_follow_disconnect_and_rotate(remote):
    client, host, source, root, state = remote
    file = root / "app.log"
    file.write_bytes(b"first\n")
    assert "SFTP" in hosts.test(host)[0]
    assert logs.preview(source, host)["content"] == "first\n"
    params = {"source_id": "test", "file": file.name}
    assert client.get("/api/files", params=params).json()["files"][0]["size"] == 6
    data = client.get("/api/tail", params=params).json()

    def follow(last, status=200):
        current = {**params, "offset": last["next_offset"], "cursor": last["cursor"]}
        response = client.get("/api/increment", params=current)
        assert response.status_code == status, response.text
        return response.json()

    chars = "中文".encode()
    with file.open("ab") as out:
        out.write(chars[:4])
    data = follow(data)
    assert data["content"] == "中" and not data["reset"]
    state["offline"] = True
    follow(data, 503)
    with file.open("ab") as out:
        out.write(chars[4:])
    state["offline"] = False
    state["disconnect"] = True
    follow(data, 503)
    state["disconnect"] = False
    data = follow(data)
    assert data["content"] == "文" and not data["reset"]
    file.rename(root / "old.log")
    file.write_bytes(b"new file is bigger\n")
    data = follow(data)
    assert data["reset"] and data["content"] == "new file is bigger\n"
    file.write_bytes(b"short")
    assert follow(data)["reset"]


def test_remote_search_download_and_export(remote):
    client, _, _, root, _ = remote
    folder = root / "nested"
    folder.mkdir()
    raw = ("2026-05-15 09:03:01 OK\n" * 3000 + "2026-05-15 09:03:02 尾部\n").encode()
    (folder / "app.log").write_bytes(raw)
    params = {"source_id": "test", "file": "nested/app.log", "keyword": "尾部"}
    assert (
        client.get("/api/files", params=params).json()["files"][0]["file"]
        == params["file"]
    )
    result = client.get("/api/search", params=params).json()
    assert len(result["hits"]) == 1
    assert result["next_offset"] == len(raw)
    assert client.get("/api/download", params=params).content == raw
    assert (
        client.get("/api/export", params=params).content
        == raw.splitlines(keepends=True)[-1]
    )


def test_known_host_and_credentials_are_required(remote):
    _, host, _, _, _ = remote
    with pytest.raises(ValueError):
        hosts.connect_for(host, "another")
    with pytest.raises(ValueError):
        hosts.connect_for({**host, "known_hosts": ""}, "logs")
    with pytest.raises(OSError):
        hosts.connect_for({**host, "ip": "unlisted.invalid"}, "logs")
    host["credentials"]["logs"]["password_env"] = "FASTLOG_OSS_ADMIN_TOKEN"
    with pytest.raises(ValueError):
        hosts.connect_for(host, "logs")
