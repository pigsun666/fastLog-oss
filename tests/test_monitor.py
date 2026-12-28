"""Monitoring is cached, release verification always checks the target afresh."""

import copy
import socket
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from types import SimpleNamespace

import pytest

from fastlog import monitor


@pytest.fixture
def cfg():
    return {
        "runtime": "linux",
        "monitor": True,
        "settings": {"disks": ["/", "/missing"]},
        "hosts": [
            {"id": "here", "transport": "local"},
            {"id": "remote", "transport": "ssh", "ip": "ssh-test.invalid"},
        ],
        "apps": [
            {
                "id": "web",
                "name": "Website",
                "mode": "none",
                "host": "here",
                "monitor": True,
                "probe": "http",
                "port": "9001",
                "health": "/health",
                "timeout": 1,
            },
            {
                "id": "svc",
                "name": "Service",
                "mode": "systemd",
                "host": "remote",
                "monitor": False,
                "probe": "none",
            },
        ],
    }


@pytest.fixture
def responses(monkeypatch):
    """Exercise stdlib HTTP request/response handling without listening on a port."""
    queue, servers = [], []

    def connect(self):
        status, body = queue.pop(0)
        client, server = socket.socketpair()
        servers.append((self.host, self.port, server))
        server.settimeout(1)
        client.settimeout(1)
        header = f"HTTP/1.1 {status} Response\r\nContent-Length: {len(body)}\r\nConnection: close\r\n\r\n"
        server.sendall(header.encode() + body)
        self.sock = client

    monkeypatch.setattr(monitor.http.client.HTTPConnection, "connect", connect)
    try:
        yield queue, servers
    finally:
        for _, _, server in servers:
            server.close()


def sample(agent, cfg):
    with ThreadPoolExecutor(max_workers=1) as pool:
        agent._sample(copy.deepcopy(cfg), pool)
    return agent.snapshot()


def test_release_uses_new_http_check_and_does_not_follow_redirects(cfg, responses):
    queue, servers = responses
    queue.extend([(200, b"ok"), (302, b"moved")])
    app = cfg["apps"][0]
    agent = monitor.Monitor(lambda: cfg)
    row = sample(agent, cfg)["services"][0]
    assert row["state"] == "unknown" and row["http"] == 200 and row["tcp"] == "ok"
    assert servers[0][:2] == ("127.0.0.1", 9001)
    assert servers[0][2].recv(512).startswith(b"GET /health HTTP/1.1")
    assert agent.snapshot()["services"][0] == row
    cfg["monitor"] = False
    assert agent.snapshot()["status"] == "disabled"
    with pytest.raises(RuntimeError, match="HTTP 302"):
        monitor.verify(app, cfg["hosts"][1])
    assert len(servers) == 2 and servers[1][:2] == ("ssh-test.invalid", 9001)


def test_version_is_bounded_and_does_not_expose_response(cfg, responses, monkeypatch):
    queue, _ = responses
    app = {**cfg["apps"][0], "version": "/version"}
    host = cfg["hosts"][1]
    queue.extend(
        [
            (200, b'{"version":"v1.2.3"}'),
            (200, b'{"build":{"version":"1.3.0-beta"}}'),
            (200, b"0.9\n"),
            (200, b'{"token":"not-a-version"}'),
            (200, b"access denied"),
            (502, b"unavailable"),
        ]
    )
    assert [monitor.version(app, host) for _ in range(6)] == [
        "v1.2.3",
        "1.3.0-beta",
        "0.9",
        "",
        "",
        "",
    ]
    assert not monitor.version({**app, "version": "https://elsewhere.invalid"}, host)
    monkeypatch.setattr(monitor, "VERSION_BYTES", 16)
    queue.append((200, b"12345678901234567"))
    assert not monitor.version(app, host)


def test_tcp_none_and_retry(monkeypatch, cfg):
    app = cfg["apps"][0]
    host = cfg["hosts"][1]
    assert "未验证" in monitor.verify({"probe": "none"}, host)
    before = []

    def connect(target, timeout):
        before.append((target, timeout))
        if len(before) == 1:
            raise TimeoutError
        return socket.socket()

    monkeypatch.setattr(monitor.socket, "create_connection", connect)
    monkeypatch.setattr(monitor.time, "sleep", lambda _: None)
    detail = monitor.verify({**app, "probe": "tcp", "timeout": 3}, host)
    assert "可达" in detail and "未验证" in detail
    assert len(before) == 2 and before[0][0] == ("ssh-test.invalid", 9001)


def test_resources_without_services_partial_failure_and_expiry(monkeypatch, cfg):
    cfg["apps"].clear()
    agent = monitor.Monitor(lambda: cfg)
    assert agent.snapshot()["status"] == "pending"
    disks = []

    def usage(path):
        disks.append(path)
        if path == "/missing":
            raise FileNotFoundError
        return SimpleNamespace(total=100, free=25, percent=75.0)

    def unavailable():
        raise OSError

    monkeypatch.setattr(monitor.psutil, "disk_usage", usage)
    monkeypatch.setattr(monitor.psutil, "cpu_percent", lambda interval: 37.5)
    monkeypatch.setattr(monitor.psutil, "virtual_memory", unavailable)
    assert sample(agent, cfg)["resources"]["cpu_percent"] is None
    data = sample(agent, cfg)
    assert data["status"] == "ready" and not data["services"]
    assert disks == ["/", "/missing"]
    resource = data["resources"]
    assert resource["cpu_percent"] == 37.5 and resource["memory"]["total"] is None
    assert (
        resource["disks"][0]["percent"] == 75
        and resource["disks"][1]["percent"] is None
    )
    agent._last = (time.monotonic() - 91, agent._last[1])
    assert agent.snapshot()["status"] == "stale"


def test_container_only_remote_opt_in_and_service_changes(monkeypatch, cfg):
    cfg["runtime"] = "docker"
    agent = monitor.Monitor(lambda: cfg)
    monkeypatch.setattr(
        monitor, "_resources", lambda *_: pytest.fail("unexpected host access")
    )
    monkeypatch.setattr(
        monitor, "_disks", lambda *_: pytest.fail("unexpected host access")
    )
    calls = []

    def service(app, host):
        calls.append((app["id"], host["id"]))
        if len(calls) == 1:
            raise TimeoutError
        return "running"

    monkeypatch.setattr(monitor.engine, "service_state", service)
    first = sample(agent, cfg)
    assert not first["resources"] and not first["services"] and not first["history"]
    cfg["apps"][1]["monitor"] = True
    assert sample(agent, cfg)["services"][0]["state"] == "unknown"
    second = sample(agent, cfg)
    assert second["services"][0]["state"] == "running" and second["events"]
    assert calls == [("svc", "remote"), ("svc", "remote")]
    cfg["apps"][1]["name"] = "Renamed"
    assert agent.snapshot()["services"][0]["state"] == "unknown"


def test_blocked_probe_does_not_delay_reads_or_new_configuration(monkeypatch, cfg):
    cfg["runtime"] = "docker"
    cfg["apps"][1]["monitor"] = True
    agent = monitor.Monitor(lambda: copy.deepcopy(cfg))
    started, finish = threading.Event(), threading.Event()

    def slow(*args):
        started.set()
        finish.wait(2)
        return "running"

    monkeypatch.setattr(monitor.engine, "service_state", slow)
    agent.start()
    try:
        assert started.wait(1)
        assert agent.snapshot()["services"][0]["state"] == "unknown"
        cfg["apps"][1]["monitor"] = False
        agent.refresh()
        assert not agent.snapshot()["services"]
    finally:
        finish.set()
        agent.stop()
    assert not agent._thread.is_alive()


def test_default_windows_disks_are_fixed_drives(monkeypatch):
    disks = [
        SimpleNamespace(opts="rw,fixed", mountpoint="C:/"),
        SimpleNamespace(opts="rw,remote", mountpoint="R:/"),
        SimpleNamespace(opts="rw,removable", mountpoint="U:/"),
    ]
    monkeypatch.setattr(monitor, "os", SimpleNamespace(name="nt"))
    monkeypatch.setattr(monitor.psutil, "disk_partitions", lambda: disks)
    monkeypatch.setattr(
        monitor.psutil,
        "disk_usage",
        lambda path: SimpleNamespace(total=100, free=90, percent=10),
    )
    assert monitor._disks([]) == [
        {"drive": "C:/", "total": 100, "free": 90, "percent": 10}
    ]
