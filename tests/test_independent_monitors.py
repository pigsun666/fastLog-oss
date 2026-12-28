"""Separate monitoring and log bindings never grant deployment permissions."""

import secrets
import socket
from concurrent.futures import ThreadPoolExecutor

import pytest
from fastapi import HTTPException
from fastapi.testclient import TestClient

from fastlog import config, delivery, monitor, public_url, schema, storage
from fastlog.app import create_app

WEB = dict(id="orders", name="官网", probe="url", url="https://site.example/status")
PORT = dict(id="orders", name="订单端口", probe="tcp", host="local", port=8123)


def unexpected(*args, **kwargs):
    pytest.fail("unexpected network or deployment operation")


@pytest.fixture
def cfg(tmp_path, monkeypatch):
    monkeypatch.setattr(schema, "platform", lambda: "linux")
    monkeypatch.setattr(config, "platform", lambda: "linux")
    monkeypatch.setattr(socket, "getaddrinfo", unexpected)
    monkeypatch.setattr(socket, "create_connection", unexpected)
    monkeypatch.setattr(public_url, "_connect", unexpected)
    return config.Config(storage.Storage(tmp_path / "instance"), sample=True)


def submit(cfg, item, *, kind="monitors", action="apply", **fields):
    payload = dict(rev=cfg.rev(), kind=kind, item=item, action=action)
    return cfg.handle({**payload, **fields}, {"role": "admin"})


def test_website_has_no_app_and_rechecks_dns_on_apply(cfg, monkeypatch):
    submit(cfg, {"monitor": False}, kind="settings")
    monkeypatch.setattr(config.engine, "check", unexpected)
    monkeypatch.setattr(delivery, "check", unexpected)
    with monkeypatch.context() as patch:
        patch.setattr(public_url, "check", lambda *args: ("ok", 200, "HTTP 200"))
        result = submit(cfg, WEB, action="check", creating=True)
        assert result["url_result"]["ok"] and "全局监控" in str(result["warnings"])
        assert not cfg.doc["monitors"]
    with monkeypatch.context() as patch:
        patch.setattr(
            socket,
            "getaddrinfo",
            lambda *a, **k: [
                (socket.AF_INET, socket.SOCK_STREAM, 6, "", ("127.0.0.1", 443))
            ],
        )
        for action in ("check", "apply"):
            with pytest.raises(ValueError, match="公开网站"):
                submit(cfg, WEB, creating=True, action=action)
    with monkeypatch.context() as patch:
        patch.setattr(public_url, "resolve", lambda *args: [])
        submit(cfg, WEB, creating=True)
    reopened = config.Config(cfg.store)
    assert not reopened.doc["apps"] and not reopened.doc["monitor"]
    assert reopened.doc["monitors"] == [{**WEB, "enabled": True, "appId": ""}]
    assert "monitors" not in reopened.state("viewer")
    assert "监控 orders" in reopened.state("admin")["audit"][0]["text"]
    for action in ("check", "apply"):
        submit(reopened, {**WEB, "enabled": False}, action=action)
    for action in ("check", "apply"):
        submit(reopened, {"id": WEB["id"]}, action=action, delete=True)
    assert not config.Config(cfg.store).doc["monitors"]
    assert b"monitors:" not in cfg.store.config.read_bytes()


@pytest.mark.parametrize(
    "invalid",
    [
        {**WEB, "host": "local"},
        {**WEB, "url": "http://localhost"},
        {**WEB, "control": True},
        {**PORT, "publish": True},
        {**PORT, "host": "missing"},
        {**PORT, "appId": "missing"},
        {**PORT, "port": 0},
        {**PORT, "port": 65536},
        {**PORT, "health": "/"},
        {**PORT, "probe": "http", "health": "//elsewhere.example/"},
        {**PORT, "probe": "http", "version": "https://other.example/"},
    ],
)
def test_target_shape_and_references_are_checked_before_io(cfg, invalid):
    with pytest.raises(ValueError):
        submit(cfg, invalid, action="check", creating=True)
    assert not cfg.doc["monitors"]


def test_container_cannot_monitor_host_loopback_but_allows_public_urls(
    cfg, monkeypatch
):
    monkeypatch.setattr(schema, "platform", lambda: "docker")
    with pytest.raises(ValueError, match="宿主机端口"):
        submit(cfg, PORT, creating=True)
    monkeypatch.setattr(public_url, "resolve", lambda *args: [])
    submit(cfg, WEB, creating=True)
    assert cfg.doc["monitors"][0]["probe"] == "url"


def test_registered_host_tcp_check_and_host_deletion_guard(cfg, tmp_path, monkeypatch):
    host = dict(
        id="remote",
        name="Remote",
        ip="service.example",
        accounts=["reader"],
        known_hosts=str(tmp_path / "fingerprints"),
        credentials=dict(
            reader=dict(username="test", key_file=str(tmp_path / "test.key"))
        ),
    )
    monkeypatch.setattr(config.hosts, "test", lambda *args: [])
    submit(cfg, host, kind="hosts", creating=True)
    monkeypatch.setattr(config.hosts, "test", unexpected)

    def connect(address, timeout):
        assert address == (host["ip"], PORT["port"])
        return socket.socket()

    monkeypatch.setattr(socket, "create_connection", connect)
    item = {**PORT, "host": host["id"]}
    result = submit(cfg, item, action="check", creating=True)["url_result"]
    assert result["ok"] and result["tcp"] == "ok" and result["http"] is None
    monkeypatch.setattr(socket, "create_connection", unexpected)
    submit(cfg, item, creating=True)
    with pytest.raises(ValueError, match="订单端口.*主机"):
        submit(cfg, host, kind="hosts", delete=True)
    with pytest.raises(ValueError, match="重复"):
        submit(cfg, {**item, "id": item["id"].upper()}, creating=True)


def test_legacy_app_and_monitor_may_share_id_without_sharing_samples(cfg, monkeypatch):
    monkeypatch.setattr(public_url, "resolve", lambda *args: [])
    monkeypatch.setattr(public_url, "check", lambda *args: ("ok", 200, "HTTP 200"))
    legacy = {**WEB, "host": "local", "monitor": True}
    submit(cfg, legacy, kind="apps", creating=True)
    old = cfg.doc["apps"][0].copy()
    submit(cfg, {**PORT, "appId": legacy["id"]}, creating=True)
    monkeypatch.setattr(socket, "create_connection", lambda *a, **kw: socket.socket())
    sampler = monitor.Monitor(cfg.current)
    with ThreadPoolExecutor(max_workers=1) as pool:
        sampler._sample(cfg.current(), pool)
    app, independent = sampler.snapshot()["services"]
    assert app["id"] == independent["id"] and app["http"] == 200
    assert "independent" not in app and independent["independent"]
    assert independent["tcp"] == "ok" and independent["http"] is None
    assert cfg.doc["apps"] == [old]
    with pytest.raises(ValueError, match="订单端口.*解除关联"):
        submit(cfg, legacy, kind="apps", delete=True)
    submit(cfg, {**PORT, "enabled": False})
    assert sampler.snapshot()["services"] == [app]
    submit(cfg, legacy, kind="apps", delete=True)
    assert not sampler.snapshot()["services"] and cfg.doc["monitors"]


@pytest.mark.parametrize("mode", ["none", "docker"])
def test_app_logs_only_changes_log_references_and_preserves_drafts(
    cfg, monkeypatch, mode
):
    app = {"id": "orders", "name": "订单", "host": "local", "mode": mode}
    if mode == "docker":
        app["runtime"] = {"kind": "docker", "container": "orders"}
        monkeypatch.setattr(
            delivery, "check", lambda *a: {"checks": [], "warnings": []}
        )
    submit(cfg, app, kind="apps", creating=True, upgrade=True)
    saved = cfg.doc["apps"][0].copy()
    monkeypatch.setattr(config.engine, "check", unexpected)
    monkeypatch.setattr(delivery, "check", unexpected)
    monkeypatch.setattr(config.logs, "preview", unexpected)
    fields = {"id": "orders", "logs": ["sample"], "defaultSource": "sample"}
    old_rev = cfg.rev()
    submit(cfg, fields, kind="app_logs", action="check")
    assert cfg.doc["apps"] == [saved]
    submit(cfg, fields, kind="app_logs")
    assert cfg.doc["apps"] == [{**saved, **fields}]
    with pytest.raises(HTTPException) as stale:
        submit(cfg, fields, kind="app_logs", rev=old_rev)
    assert stale.value.status_code == 409
    with pytest.raises(ValueError, match="日志关联"):
        submit(cfg, {**fields, "control": True}, kind="app_logs")
    with pytest.raises(ValueError, match="无效日志来源"):
        submit(cfg, {**fields, "defaultSource": "other"}, kind="app_logs")
    unlink = {"id": "orders", "logs": [], "defaultSource": ""}
    submit(cfg, app, kind="apps", action="draft")
    with pytest.raises(ValueError, match="草稿"):
        submit(cfg, unlink, kind="app_logs")
    submit(cfg, PORT, creating=True)
    assert cfg.state("admin")["draft"] == app
    submit(cfg, {}, action="discard")
    submit(cfg, unlink, kind="app_logs")
    assert cfg.doc["apps"] == [saved]


def test_http_preview_and_explicit_probe_are_admin_only(cfg, monkeypatch):
    admin, viewer = secrets.token_hex(20), secrets.token_hex(20)
    monkeypatch.setenv("FASTLOG_OSS_ADMIN_TOKEN", admin)
    monkeypatch.setenv("FASTLOG_OSS_VIEWER_TOKEN", viewer)
    monkeypatch.setattr(monitor.Monitor, "start", lambda self: None)
    outcomes = iter([503, 200])

    def check(a, h, timeout):
        assert h["transport"] == "local" and a["health"] == "/ready"
        status = next(outcomes)
        return "ok", status, f"HTTP {status}"

    monkeypatch.setattr(monitor, "_probe", check)
    monkeypatch.setattr(monitor, "version", lambda a, h: "v1.0")
    item = {**PORT, "probe": "http", "health": "/ready", "version": "/version"}
    with TestClient(create_app(cfg.store.home), headers={"X-FastLog": "1"}) as client:
        assert client.post("/api/login", json={"token": admin}).is_success
        payload = dict(
            kind="monitors",
            rev=client.get("/api/state").json()["rev"],
            creating=True,
            item=item,
        )
        preview = client.post("/api/config", json={**payload, "action": "check"}).json()
        assert not preview["url_result"]["ok"] and not preview["url_result"]["version"]
        assert client.post(
            "/api/config", json={**payload, "action": "apply"}
        ).is_success
        state = client.get("/api/state").json()
        assert not state["apps"] and state["monitors"][0]["name"] == item["name"]
        assert client.get("/api/probe?app=orders").status_code == 400
        assert client.get("/api/probe?app=orders&monitor=orders").status_code == 400
        row = client.get("/api/probe?monitor=orders").json()
        assert row["independent"] and row["http"] == 200 and row["version"] == "v1.0"
        assert client.post("/api/login", json={"token": viewer}).is_success
        assert "monitors" not in client.get("/api/state").json()
        assert client.get("/api/probe?monitor=orders").status_code == 403
        assert client.post("/api/config", json=payload).status_code == 403
