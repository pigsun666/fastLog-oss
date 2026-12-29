"""Controlled systemd, journald and boot evidence. No installed unit is used."""

from pathlib import Path
from types import SimpleNamespace

import pytest
from linux_systemd_probe import LOCAL, compare, journal, snapshot, target

from fastlog import adopt_python, delivery, native
from fastlog.engine_io import Endpoint

OLD = "orders.service"
NEW = "orders-managed.service"


@pytest.fixture
def manager(monkeypatch, tmp_path):
    path = tmp_path.resolve() / OLD
    path.write_text("fixture", encoding="ascii")
    values = {
        "Id": OLD,
        "LoadState": "loaded",
        "ActiveState": "active",
        "FragmentPath": str(path),
        "MainPID": "461",
        "UnitFileState": "disabled",
        "NeedDaemonReload": "no",
        "InvocationID": "a" * 32,
    }
    fake = SimpleNamespace(
        props=values,
        uid="1001",
        bus=True,
        linger=(0, "yes"),
        seen=[],
        journal=(0, "2026-01-01T10:10:00+0000 test Python[461]: ready\n"),
    )

    def command(self, args, **kwargs):
        fake.seen.append(args)
        assert "sudo" not in args
        if args == ["id", "-u"]:
            return 0, fake.uid
        if args == ["test", "-S", "/run/user/1001/bus"]:
            return int(not fake.bus), ""
        if "systemctl" in args:
            assert "show" in args and args[-1] == OLD
            return 0, "\n".join(f"{k}={v}" for k, v in values.items())
        if "journalctl" in args:
            assert kwargs["limit"] == 512 * 1024
            assert args[args.index("-u") + 1] == OLD
            return fake.journal
        assert args == ["loginctl", "show-user", "1001", "--property=Linger", "--value"]
        return fake.linger

    monkeypatch.setattr(Endpoint, "command", command)
    return fake


def read_service(scope="user"):
    spec = {"unit": OLD, "managedUnit": NEW, "scope": scope}
    app = target(NEW, scope, 1001)
    with Endpoint(app, LOCAL) as fs:
        return adopt_python._service(spec, fs, app, False)


@pytest.mark.parametrize("enabled", ("enabled", "disabled"))
@pytest.mark.parametrize("response", [(0, "no"), (1, "denied"), (0, "")])
def test_live_user_needs_linger_even_when_autostart_is_off(manager, enabled, response):
    manager.props["UnitFileState"] = enabled
    manager.linger = response
    with pytest.raises(ValueError, match="常驻"):
        read_service()
    assert "--user" in next(args for args in manager.seen if "systemctl" in args)
    manager.linger = (0, "yes")
    current = read_service()
    assert current["enabled"] == (enabled == "enabled")
    assert current["pid"] == 461


def test_system_service_does_not_use_user_manager(manager):
    manager.linger = (1, "")
    assert read_service("system")["pid"] == 461
    assert manager.seen[0][:2] == ["systemctl", "show"]
    assert len(manager.seen) == 1


@pytest.mark.parametrize("setting", ["uid", "bus"])
def test_wrong_manager_prevents_status_and_log_read(manager, setting):
    setattr(manager, setting, "2002" if setting == "uid" else False)
    with pytest.raises(ValueError):
        read_service()
    with pytest.raises(ValueError):
        delivery.output(target(OLD, "user", 1001), LOCAL, 10, 20)
    assert not any("systemctl" in a or "journalctl" in a for a in manager.seen)


@pytest.mark.parametrize("pid", ("", "-1", "none", " 1200", "1"))
def test_missing_or_invalid_pid_never_proves_stop(manager, pid):
    manager.props.update(MainPID=pid, ActiveState="inactive")
    with pytest.raises(ValueError, match="主进程"):
        read_service()
    app = target(OLD, "system", 1001)
    with Endpoint(app, LOCAL) as fs, pytest.raises(ValueError, match="主进程"):
        native._state(app, fs, Path("/srv/orders"))


def test_unreadable_unit_blocks_without_leaking_command_output(manager, monkeypatch):
    def deny(*args):
        raise PermissionError("private details")

    monkeypatch.setattr(Endpoint, "sha", deny)
    with pytest.raises(ValueError, match="读取权限") as result:
        read_service()
    assert "private details" not in str(result.value)
    monkeypatch.setattr(Endpoint, "canonical", lambda *args: None)
    with pytest.raises(ValueError, match="单元文件"):
        read_service()


def test_journal_scope_and_empty_or_denied_results(manager):
    app = target(OLD, "user", 1001)
    journal(app, LOCAL)
    assert "--user" in manager.seen[-1]
    assert "--since" in manager.seen[-1]
    manager.journal = (0, "-- No entries --")
    with pytest.raises(ValueError, match="未读到"):
        journal(app, LOCAL)
    app = target(OLD, "system", 1001)
    for code, text in (
        (0, "No journal files were opened due to insufficient permissions."),
        (0, "No journal files were found."),
        (1, "access denied - private details"),
    ):
        manager.journal = (code, text)
        with pytest.raises(ValueError, match="权限") as result:
            delivery.output(app, LOCAL, 10, 20)
        assert "private details" not in str(result.value)
        assert "--user" not in manager.seen[-1]
    entry = "2026-01-01T10:10:00+0000 example[461]: No journal files were found."
    manager.journal = (0, entry)
    assert delivery.output(app, LOCAL, 10, 20) == entry


def test_compare_reconnect_and_reboot_evidence(manager):
    app = target(OLD, "user", 1001)
    manager.props.update(UnitFileState="enabled")
    record = snapshot(app, LOCAL, "fixture", "boot-one")
    compare(record, snapshot(app, LOCAL, "fixture", "boot-one"), reboot=False)
    with pytest.raises(ValueError, match="已重启"):
        compare(record, record, reboot=True)
    manager.props.update(InvocationID="e" * 32, MainPID="775")
    with pytest.raises(ValueError, match="持续运行"):
        compare(record, snapshot(app, LOCAL, "fixture", "boot-one"), reboot=False)
    other = snapshot(app, LOCAL, "another", "boot-two")
    with pytest.raises(ValueError, match="同一台"):
        compare(record, other, reboot=True)
    new = snapshot(app, LOCAL, "fixture", "boot-two")
    compare(record, new, reboot=True)
    for key in ("enabled", "linger"):
        with pytest.raises(ValueError, match="缺少"):
            compare({**record, key: False}, {**new, key: False}, reboot=True)


@pytest.mark.parametrize("ready", [False, True])
def test_systemd_wrapper_may_exec_later_but_start_runs_exactly_once(monkeypatch, ready):
    clock = [0]
    writes = []
    fs = SimpleNamespace(command=lambda args, timeout: (writes.append(args) or 0, ""))
    monkeypatch.setattr(
        native,
        "time",
        SimpleNamespace(
            monotonic=lambda: clock[0],
            sleep=lambda seconds: clock.__setitem__(0, clock[0] + seconds),
        ),
    )

    def inspect(*args):
        if not ready or clock[0] < 1:
            raise native._ProcessMismatch("wrong interpreter")
        return "running", 830

    monkeypatch.setattr(native, "_state", inspect)
    args = target(OLD, "system", 1001), fs, Path("/srv/orders"), "start"
    if ready:
        assert native._act(*args) == "running"
    else:
        with pytest.raises(ValueError, match="wrong interpreter"):
            native._act(*args)
    assert 1 <= clock[0] < 8.4
    assert writes == [["systemctl", "start", "--", OLD]]


def test_permission_failure_does_not_retry(monkeypatch):
    def fail(*args):
        raise ValueError("permission denied")

    fs = SimpleNamespace(command=lambda args, timeout: (0, ""))
    monkeypatch.setattr(native, "_state", fail)
    monkeypatch.setattr(native, "time", SimpleNamespace(monotonic=lambda: 0))
    with pytest.raises(ValueError, match="permission denied"):
        native._act(target(OLD, "system", 1001), fs, Path("/srv/orders"), "start")
