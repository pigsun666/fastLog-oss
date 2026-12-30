"""Drive real monitoring callbacks against an isolated instance, without network I/O."""

import os
import socket
from concurrent.futures import Future, ThreadPoolExecutor
from types import SimpleNamespace

import pytest
from test_release_flow import body, post, session, settings, state
from test_release_flow import tokens as tokens

from fastlog import config, monitor, schema

TARGET = dict(
    id="orders", name="订单接口", host="local", probe="http", port=8123, health="/ready"
)
BAD = ("ok", 503, "HTTP 503")
GOOD = ("ok", 200, "HTTP 200")


@pytest.fixture(autouse=True)
def samples(monkeypatch):
    def no_network(*args, **kwargs):
        pytest.fail("an alert test attempted a network operation")

    for key in list(os.environ):
        if key.startswith("FASTLOG_OSS_ALERT_"):
            monkeypatch.delenv(key)
    monkeypatch.setattr(socket, "getaddrinfo", no_network)
    monkeypatch.setattr(socket, "create_connection", no_network)
    monkeypatch.setattr(schema, "platform", lambda: "linux")
    monkeypatch.setattr(config, "platform", lambda: "linux")
    monkeypatch.setattr(monitor.Monitor, "start", lambda self: None)
    data = SimpleNamespace(independent=BAD, app=GOOD, cpu=10, memory=10, disk=10)

    def probe(item, host, timeout):
        return data.independent if item.get("independent") else data.app

    monkeypatch.setattr(monitor, "_probe", probe)
    monkeypatch.setattr(
        monitor,
        "_disks",
        lambda paths: [
            dict(drive=path, total=100, free=100 - data.disk, percent=data.disk)
            for path in paths or ["/"]
        ],
    )
    monkeypatch.setattr(
        monitor,
        "_resources",
        lambda disks, primed: dict(
            cpu_percent=data.cpu, memory={"percent": data.memory}, disks=disks
        ),
    )
    return data


@pytest.fixture
def admin(tmp_path, tokens):
    with session(tmp_path) as client:
        post(client, "login", token=tokens[0])
        yield client


def alerts(c):
    return body(c.get("/api/alerts"))


def apply(c, item=TARGET, *, kind="monitors", creating=True, delete=False):
    post(
        c,
        "config",
        kind=kind,
        action="apply",
        rev=state(c)["rev"],
        item=item,
        creating=creating,
        delete=delete,
    )


def save(c, **updates):
    before = alerts(c)
    return post(
        c,
        "alerts",
        action="save",
        rev=before["rev"],
        settings={**before["settings"], **updates},
    )


def enable(c, **updates):
    defaults = dict(enabled=True, failures=1, recoveries=1, cpu=0, memory=0, disk=0)
    return save(c, **(defaults | updates))


def sample(c, *, scheduled=True):
    app = c.app.state
    with ThreadPoolExecutor(max_workers=1) as pool:
        app.sampler._sample(app.cfg.current(), pool, scheduled=scheduled)
    return alerts(c)


def test_only_admin_can_read_or_control_alerts(tmp_path, tokens):
    with session(tmp_path) as c:
        for status in [401, 403]:
            if status == 403:
                post(c, "login", token=tokens[1])
                assert "alerts" not in body(c.get("/api/monitor"))
                assert "alertCenter" not in state(c)
            body(c.get("/api/alerts"), status)
            body(c.get("/api/alerts/summary"), status)
            for action in ["ack", "mute", "save", "test", "retry"]:
                post(c, "alerts", status, action=action)


def test_independent_revision_validation_and_default_channels(admin):
    c = admin
    apply(c)
    config_rev = state(c)["rev"]
    config_path = c.app.state.cfg.store.config
    original = config_path.read_bytes()
    before = alerts(c)
    for key in ["email", "webhook"]:
        assert not before["channels"][key]["configured"]
        assert not before["settings"][key]
    current = enable(c)
    assert current["rev"] != before["rev"]
    post(
        c, "alerts", 409, action="save", rev=before["rev"], settings=before["settings"]
    )
    post(c, "alerts", 409, action="mute", rev=before["rev"], minutes=60)
    for patch in [
        dict(failures=0),
        dict(recoveries=True),
        dict(cpu=101),
        dict(memory=-1),
        dict(enabled="true"),
        dict(unknown=True),
    ]:
        post(
            c,
            "alerts",
            400,
            action="save",
            rev=current["rev"],
            settings={**current["settings"], **patch},
        )
    assert sample(c)["rev"] == current["rev"]
    assert alerts(c)["settings"] == current["settings"]
    assert state(c)["rev"] == config_rev and config_path.read_bytes() == original


def test_incomplete_save_cannot_reset_existing_rules(admin):
    current = enable(admin, failures=4, cpu=90)
    post(
        admin,
        "alerts",
        400,
        action="save",
        rev=current["rev"],
        settings={"enabled": False},
    )
    after = alerts(admin)
    assert after["settings"] == current["settings"]
    assert after["rev"] == current["rev"]


def test_only_consecutive_real_samples_count_and_ack_is_not_recovery(admin, samples):
    c = admin
    apply(c)
    enable(c, failures=2, recoveries=2)
    assert not sample(c)["active"]
    for _ in range(2):
        body(c.get("/api/monitor"))
        assert body(c.get("/api/probe?monitor=orders"))["http"] == 503
        assert not alerts(c)["active"]
    samples.independent = GOOD
    assert not sample(c)["active"]
    samples.independent = ("ok", None, "HTTP 未响应")
    assert not sample(c)["active"]
    (issue,) = sample(c)["active"]
    assert issue["key"] == "monitor:orders" and issue["reason"] and not issue["ackAt"]
    assert body(c.get("/api/alerts/summary"))["unread"] == 1
    ack = post(c, "alerts", action="ack", id=issue["id"])
    assert body(c.get("/api/alerts/summary"))["unread"] == 0
    assert ack["active"][0]["ackAt"] and not ack["history"]
    summary = body(c.get("/api/monitor"))["alerts"]
    assert summary["count"] == 1 and summary["unread"] == 0
    samples.independent = GOOD
    assert sample(c)["active"][0]["id"] == issue["id"]
    samples.independent = BAD
    assert sample(c)["active"][0]["ackAt"]
    samples.independent = GOOD
    assert sample(c)["active"]
    done = sample(c)
    assert not done["active"]
    (event,) = done["history"]
    assert event["id"] == issue["id"] and event["status"] == "resolved"
    samples.independent = BAD
    assert not sample(c)["active"]
    (again,) = sample(c)["active"]
    assert again["id"] != issue["id"] and not again["ackAt"]


def test_tcp_uses_connectivity_and_skips_an_app_without_a_probe(admin, samples):
    c = admin
    apply(c, dict(id="logs", name="仅日志", host="local", monitor=True), kind="apps")
    apply(c, dict(id="orders", name="订单端口", host="local", probe="tcp", port=8123))
    enable(c)
    samples.app = ("none", None, "应用健康未验证")
    samples.independent = ("ok", None, "TCP 可达")
    assert not sample(c)["active"]
    samples.independent = ("failed", None, "TCP 不可达")
    (issue,) = sample(c)["active"]
    assert issue["key"] == "monitor:orders"
    samples.independent = ("ok", None, "TCP 可达")
    assert sample(c)["history"][0]["status"] == "resolved"


def test_legacy_app_and_standalone_monitor_with_same_id_are_independent(admin, samples):
    c = admin
    apply(c, {**TARGET, "name": "旧应用", "monitor": True}, kind="apps")
    apply(c)
    current = enable(c)
    assert {"app:orders", "monitor:orders"} <= {x["key"] for x in current["targets"]}
    (first,) = sample(c)["active"]
    assert first["key"] == "monitor:orders"
    samples.app = BAD
    assert len(sample(c)["active"]) == 2
    samples.independent = GOOD
    result = sample(c)
    assert [x["key"] for x in result["active"]] == ["app:orders"]
    assert result["history"][0]["id"] == first["id"]


@pytest.mark.parametrize(
    "change", ["pause", "delete", "exclude", "replace", "global", "off"]
)
def test_disabled_or_replaced_checks_close_without_recovery(admin, change):
    c = admin
    apply(c)
    enable(c)
    (issue,) = sample(c)["active"]
    if change == "pause":
        apply(c, {**TARGET, "enabled": False}, creating=False)
    elif change == "delete":
        apply(c, creating=False, delete=True)
    elif change == "exclude":
        save(c, excluded=[issue["key"]])
    elif change == "replace":
        apply(c, {**TARGET, "health": "/new"}, creating=False)
    elif change == "global":
        settings(c, monitor=False)
    else:
        save(c, enabled=False)
    result = alerts(c)
    assert not result["active"]
    (event,) = result["history"]
    assert event["id"] == issue["id"] and event["status"] == "closed"
    if change == "replace":
        assert sample(c)["active"][0]["id"] != issue["id"]
    else:
        assert not sample(c)["active"]


def test_refresh_and_expired_samples_do_not_open_or_resolve_incidents(
    admin, samples, monkeypatch
):
    c = admin
    apply(c)
    enable(c, failures=2)
    assert not sample(c)["active"]
    assert not sample(c, scheduled=False)["active"]
    with monkeypatch.context() as patch:
        patch.setattr(monitor, "STALE_AFTER", 0)
        assert not sample(c)["active"]
    # The expired reading was unknown, so the failure streak must start over.
    assert not sample(c)["active"]
    (issue,) = sample(c)["active"]
    samples.independent = GOOD
    assert sample(c, scheduled=False)["active"][0]["id"] == issue["id"]
    with monkeypatch.context() as patch:
        patch.setattr(monitor, "STALE_AFTER", 0)
        assert sample(c)["active"][0]["id"] == issue["id"]
    assert sample(c)["history"][0]["status"] == "resolved"


def test_late_probe_after_target_update_cannot_open_incident(admin):
    c = admin
    apply(c)
    enable(c)
    pending = Future()
    pending.set_running_or_notify_cancel()

    def submit(fn, *args):
        rows.append(fn(*args))
        return pending

    rows = []
    app = c.app.state
    app.sampler._sample(app.cfg.current(), SimpleNamespace(submit=submit))
    apply(c, {**TARGET, "port": 9876}, creating=False)
    pending.set_result(rows[0])
    assert not alerts(c)["active"] and not alerts(c)["history"]
    assert sample(c)["active"][0]["key"] == "monitor:orders"


def test_resources_ignore_unknown_values_and_cached_disk_samples(admin, samples):
    c = admin
    enable(c, failures=2, cpu=85, disk=85, memory=0)
    samples.cpu = samples.memory = samples.disk = 95
    assert not sample(c)["active"]
    result = sample(c)
    assert [x["key"] for x in result["active"]] == ["cpu"]
    samples.cpu = None
    c.app.state.sampler._disk_time = None
    result = sample(c)
    assert {x["key"] for x in result["active"]} == {"cpu", "disk:/"}
    assert not result["history"]
    samples.cpu = 5
    assert [x["key"] for x in sample(c)["active"]] == ["disk:/"]
    result = save(c, disk=0)
    assert not result["active"]
    assert {x["status"] for x in result["history"]} == {"resolved", "closed"}


def test_return_to_default_disks_closes_removed_path_without_recovery(
    admin, samples, tmp_path
):
    mount = str(tmp_path.resolve())
    settings(admin, settings={"disks": [mount]})
    enable(admin, disk=90)
    samples.disk = 95
    (issue,) = sample(admin)["active"]
    assert issue["key"] == f"disk:{mount}"
    settings(admin, settings={"disks": []})
    samples.disk = 20
    current = sample(admin)
    assert not current["active"]
    (event,) = current["history"]
    assert event["id"] == issue["id"] and event["status"] == "closed"


def test_unavailable_memory_neither_triggers_nor_resolves(admin, samples):
    c = admin
    enable(c, memory=90)
    samples.memory = None
    assert not sample(c)["active"]
    samples.memory = 95
    (issue,) = sample(c)["active"]
    assert issue["key"] == "memory"
    samples.memory = None
    assert sample(c)["active"][0]["id"] == issue["id"]
    samples.memory = 50
    assert sample(c)["history"][0]["status"] == "resolved"


def test_restart_preserves_ack_and_mute_without_duplicate_incidents(
    tmp_path, tokens, samples
):
    with session(tmp_path) as c:
        post(c, "login", token=tokens[0])
        apply(c)
        current = enable(c)
        quiet = post(c, "alerts", action="mute", rev=current["rev"], minutes=60)
        assert quiet["mutedUntil"]
        (issue,) = sample(c)["active"]
        saved = post(c, "alerts", action="ack", id=issue["id"])
    with session(tmp_path) as c:
        post(c, "login", token=tokens[0])
        current = alerts(c)
        assert current["mutedUntil"] == saved["mutedUntil"]
        for _ in range(3):
            current = sample(c)
            (same,) = current["active"]
            assert same["id"] == issue["id"] and same["ackAt"]
            assert not current["history"]
        resumed = post(c, "alerts", action="mute", rev=current["rev"], minutes=0)
        assert not resumed["mutedUntil"] and resumed["active"][0]["id"] == issue["id"]
        samples.independent = GOOD
        assert sample(c)["history"][0]["status"] == "resolved"


def test_duplicate_disk_readings_are_one_sample(admin, samples, monkeypatch):
    enable(admin, disk=80, failures=2)
    monkeypatch.setattr(
        monitor, "_disks", lambda paths: [{"drive": "/", "percent": 90}] * 2
    )
    assert not sample(admin)["active"]
    admin.app.state.sampler._disk_time = None
    assert sample(admin)["active"][0]["key"] == "disk:/"


@pytest.mark.parametrize(
    "probe,initial,healthy",
    [
        ("tcp", ("failed", None, "offline"), ("ok", None, "online")),
        ("url", ("ok", 301, "redirect"), ("ok", 204, "ready")),
    ],
)
def test_port_and_url_alerts(admin, samples, probe, initial, healthy, monkeypatch):
    item = {"id": "orders", "name": "检查", "probe": probe}
    if probe == "tcp":
        item.update(host="local", port=9812)
    else:
        # Registration verifies DNS separately from the scheduled HTTP probe.
        monkeypatch.setattr(config.public_url, "resolve", lambda host, port: [])
        item["url"] = "https://shop.example.com/ready"
    apply(admin, item)
    enable(admin)
    samples.independent = initial
    assert sample(admin)["active"][0]["reason"]
    samples.independent = healthy
    assert sample(admin)["history"][0]["status"] == "resolved"


def test_mute_while_checking_preserves_success_between_failures(admin, samples):
    apply(admin)
    before = enable(admin, failures=2)
    assert not sample(admin)["active"]
    samples.independent = GOOD
    pending = Future()
    rows = []

    def submit(fn, *args):
        rows.append(fn(*args))
        return pending

    app = admin.app.state
    app.sampler._sample(app.cfg.current(), SimpleNamespace(submit=submit))
    post(admin, "alerts", action="mute", rev=before["rev"], minutes=60)
    pending.set_result(rows[0])
    samples.independent = BAD
    assert not sample(admin)["active"]
    assert sample(admin)["active"][0]["key"] == "monitor:orders"


def test_stopped_service_needs_confirmed_running_before_recovery(
    admin, samples, monkeypatch, tmp_path
):
    monkeypatch.setattr(schema, "systemd", lambda: True)
    monkeypatch.setattr(
        monitor.engine, "check", lambda *args: dict(checks=[], warnings=[])
    )
    service = SimpleNamespace(state="stopped")
    monkeypatch.setattr(monitor.engine, "service_state", lambda *args: service.state)
    item = {
        **TARGET,
        "mode": "systemd",
        "unit": "orders.service",
        "path": str(tmp_path / "orders.jar"),
        "monitor": True,
    }
    apply(admin, item, kind="apps")
    enable(admin, recoveries=2)
    samples.app = BAD
    incident = sample(admin)["active"][0]
    assert incident["reason"] == "服务已停止"
    samples.app = GOOD
    service.state = "running"
    assert sample(admin)["active"]
    service.state = "unknown"
    assert sample(admin)["active"] and not alerts(admin)["history"]
    service.state = "running"
    assert sample(admin)["active"]
    assert sample(admin)["history"][0]["status"] == "resolved"
