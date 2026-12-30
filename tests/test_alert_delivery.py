"""Real monitor and durable delivery worker, with an in-process recipient only."""

import json
import threading
import time

import pytest
from test_alerts import GOOD, TARGET, alerts, apply, enable, sample, save
from test_alerts import admin as admin
from test_alerts import samples as samples
from test_release_flow import post, session
from test_release_flow import tokens as tokens

from fastlog import alerts as module
from fastlog.storage import read_json, write_json


class Receiver:
    def __init__(self):
        self.calls = []
        self.failing = set()
        self.entered, self.ready = threading.Event(), threading.Event()
        self.ready.set()

    def channels(self):
        return {k: dict(configured=True, hint="本机测试") for k in ("webhook", "email")}

    def send(self, channel, payload):
        self.calls.append((channel, payload))
        self.entered.set()
        if not self.ready.wait(5):
            raise TimeoutError
        if channel in self.failing:
            raise RuntimeError("sensitive upstream response")


@pytest.fixture
def receiver(admin):
    transport = Receiver()
    admin.app.state.alerts.transport = transport
    apply(admin)
    try:
        yield transport
    finally:
        transport.ready.set()


def completed(c):
    end = time.monotonic() + 6
    while time.monotonic() < end:
        rows = alerts(c)["deliveries"]
        if rows and all(x["status"] not in ("queued", "sending") for x in rows):
            return rows
        time.sleep(0.02)
    pytest.fail("notification worker did not finish")


def command(c, action, status=200, **kwargs):
    return post(c, "alerts", status, rev=alerts(c)["rev"], action=action, **kwargs)


def test_opt_in_and_no_user_supplied_destinations(admin):
    apply(admin)
    d = enable(admin)
    for channel in ("webhook", "email"):
        command(admin, "test", 400, channel=channel)
        command(admin, "save", 400, settings={**d["settings"], channel: True})
    command(admin, "test", 400, channel="invalid")
    command(admin, "test", 400, channel="email", to="user@example.invalid")
    command(admin, "mute", 400, minutes=True)
    command(admin, "mute", 400, minutes=-1)
    command(admin, "save", 400, settings={**d["settings"], "excluded": ["app:nope"]})
    assert sample(admin)["active"]
    assert not alerts(admin)["deliveries"]


def test_test_message_is_explicit_and_independent(admin, receiver):
    command(admin, "test", channel="email")
    (sent,) = completed(admin)
    assert sent["status"] == "sent" and sent["event"] == "test"
    assert receiver.calls[0][0] == "email"
    command(admin, "retry", 400, id=sent["id"])
    assert not alerts(admin)["settings"]["enabled"]
    assert not alerts(admin)["active"]


def test_fault_and_recovery_once_per_channel_redacted(admin, receiver, samples):
    apply(
        admin,
        {**TARGET, "name": "private-display-name", "health": "/private-path"},
        creating=False,
    )
    enable(admin, email=True, webhook=True)
    for _ in range(4):
        sample(admin)
    assert len(completed(admin)) == 2
    samples.independent = GOOD
    for _ in range(3):
        sample(admin)
    rows = completed(admin)
    assert len(rows) == 4 and all(d["status"] == "sent" for d in rows)
    assert [(channel, x["event"]) for channel, x in receiver.calls] == [
        (channel, event)
        for event in ("firing", "resolved")
        for channel in ("webhook", "email")
    ]
    for _, payload in receiver.calls:
        assert set(payload) == {"event", "title", "message", "at", "id"}
        assert "private-" not in json.dumps(payload)
        assert "orders" in payload["message"]


def test_blocked_sender_does_not_hold_state_lock_and_pending_is_cancelled(
    admin, receiver
):
    receiver.ready.clear()
    enable(admin, email=True, webhook=True)
    sample(admin)
    assert receiver.entered.wait(2)
    view = command(admin, "mute", minutes=60)
    assert {x["status"] for x in view["deliveries"]} == {"sending", "skipped"}
    assert view["active"] and not receiver.ready.is_set()
    receiver.ready.set()
    completed(admin)
    assert len(receiver.calls) == 1


def test_muted_notices_are_not_replayed(admin, receiver, samples):
    enable(admin, webhook=True)
    command(admin, "mute", minutes=60)
    assert sample(admin)["active"]
    samples.independent = GOOD
    assert sample(admin)["history"][0]["status"] == "resolved"
    rows = command(admin, "mute", minutes=0)["deliveries"]
    assert len(rows) == 2 and all(d["status"] == "skipped" for d in rows)
    assert receiver.calls == []
    command(admin, "retry", 400, id=rows[0]["id"])


def test_retry_is_manual_single_and_uses_original_id(admin, receiver):
    receiver.failing.add("webhook")
    enable(admin, webhook=True)
    sample(admin)
    (failed,) = completed(admin)
    assert failed["status"] == "failed" and failed["retryable"]
    assert "sensitive" not in json.dumps(failed)
    sample(admin)
    assert len(receiver.calls) == 1
    receiver.failing.clear()
    receiver.ready.clear()
    receiver.entered.clear()
    command(admin, "retry", id=failed["id"])
    assert receiver.entered.wait(2)
    command(admin, "retry", 400, id=failed["id"])
    receiver.ready.set()
    (sent,) = completed(admin)
    assert sent["status"] == "sent" and sent["attempts"] == 2
    assert receiver.calls[0] == receiver.calls[1]
    command(admin, "retry", 400, id=sent["id"])


@pytest.mark.parametrize("change", ["exclude", "replace", "delete", "disable", "mute"])
def test_stale_fault_or_resolved_retry_denied(admin, receiver, samples, change):
    receiver.failing.add("webhook")
    enable(admin, webhook=True)
    sample(admin)
    (fault,) = completed(admin)
    samples.independent = GOOD
    sample(admin)
    restored, _ = completed(admin)
    assert restored["retryable"]
    command(admin, "retry", 400, id=fault["id"])
    if change == "exclude":
        save(admin, excluded=["monitor:orders"])
    elif change == "replace":
        apply(admin, {**TARGET, "port": 9854}, creating=False)
    elif change == "delete":
        apply(admin, creating=False, delete=True)
    elif change == "mute":
        command(admin, "mute", minutes=60)
    else:
        save(admin, enabled=False)
    command(admin, "retry", 400, id=restored["id"])
    assert len(receiver.calls) == 2


def test_interrupted_send_never_replays_on_restart(tmp_path, tokens, monkeypatch):
    receiver = Receiver()
    monkeypatch.setattr(module, "notifications", receiver)
    with session(tmp_path) as c:
        post(c, "login", token=tokens[0])
        command(c, "test", channel="webhook")
        completed(c)
        path = c.app.state.alerts.path
    data = read_json(path)
    data["deliveries"][0]["status"] = "sending"
    write_json(path, data)
    with session(tmp_path) as c:
        post(c, "login", token=tokens[0])
        (entry,) = completed(c)
        assert entry["status"] == "failed" and "中断" in entry["detail"]
        assert len(receiver.calls) == 1


def test_unreadable_record_fails_closed_without_breaking_monitor(tmp_path, tokens):
    with session(tmp_path) as c:
        path = c.app.state.alerts.path
    path.write_text("{", encoding="utf-8")
    with session(tmp_path) as c:
        post(c, "login", token=tokens[0])
        assert alerts(c)["problem"]
        command(c, "mute", 400, minutes=60)
        assert c.get("/api/monitor").status_code == 200
        assert path.read_bytes() == b"{"


def test_write_failure_pauses_sending_and_preserves_last_record(
    admin, receiver, monkeypatch
):
    enable(admin, webhook=True)
    path = admin.app.state.alerts.path
    previous = path.read_bytes()

    def unavailable(*args):
        raise OSError("disk full")

    monkeypatch.setattr(module, "write_json", unavailable)
    result = sample(admin)
    assert result["problem"] and not result["active"]
    assert admin.get("/api/monitor").json()["alerts"]["problem"]
    assert not receiver.calls and path.read_bytes() == previous


def test_mute_expires_without_replaying_skipped_alerts(admin, receiver, monkeypatch):
    enable(admin, webhook=True)
    paused = command(admin, "mute", minutes=60)
    assert paused["muted"] and admin.get("/api/alerts/summary").json()["muted"]
    monkeypatch.setattr(
        module, "time", type("Clock", (), {"time": lambda: paused["mutedUntil"] + 1})
    )
    sample(admin)
    assert not alerts(admin)["muted"]
    assert not admin.get("/api/alerts/summary").json()["muted"]
    assert completed(admin)[0]["status"] == "sent"
    assert len(receiver.calls) == 1
