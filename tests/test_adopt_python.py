"""Read-only discovery, archive boundaries and one-shot restoration."""

import json
import os
import platform
import stat
import zipfile
from pathlib import Path

import pytest
from adopt_python_smoke import Context, demo

from examples.python.setup_adoption import setup
from fastlog import adopt_python as adapter
from fastlog import adoption_schema
from fastlog.engine import DeployError
from fastlog.engine_io import Endpoint
from fastlog.schema import local

pytestmark = pytest.mark.skipif(
    os.name != "posix", reason="Python source projects require Linux or macOS"
)


def test_framework_process_requires_the_selected_runtime(tmp_path, monkeypatch):
    launcher, image, other = (
        tmp_path / name for name in ("python3", "Python", "other")
    )
    launcher.write_bytes(b"launcher")
    image.write_bytes(b"framework")
    other.write_bytes(b"different")
    app = dict(delivery=dict(python=str(launcher)))
    monkeypatch.setattr(adapter.sys, "platform", "darwin")

    def identify(target, fs, script):
        assert target == app and not fs.remote
        assert script == adapter._MAC_FRAMEWORK_IMAGE
        return 0, str(image) + "\n"

    with Endpoint(app, local()) as fs:
        monkeypatch.setattr(adapter.pydeps, "host_python", identify)
        assert adapter._same_interpreter(app, fs, image)
        assert not adapter._same_interpreter(app, fs, other)
        monkeypatch.setattr(adapter.pydeps, "host_python", lambda *a: (1, str(image)))
        assert not adapter._same_interpreter(app, fs, image)
        assert adapter._same_interpreter(app, fs, launcher)


def test_directory_discovery_does_not_import_sources(tmp_path):
    folder = tmp_path.resolve()
    (folder / "app.py").write_text("raise RuntimeError('must not be imported')")
    (folder / "VERSION").write_text("1.2.3\n")
    spec = dict(directory=str(folder), entry="server.py", python="")
    found = adapter.discover(spec, local())
    assert found["release"] == "1.2.3" and found["entry"] == "app.py"
    assert found["_candidates"][0]["name"] == "Python 解释器"
    (folder / "main.py").write_text("")
    result = adapter.discover({**spec, "python": "/usr/bin/python3"}, local())
    assert {item["value"] for item in result["_candidates"]} == {"main.py", "app.py"}
    assert not (folder / "__pycache__").exists()


def test_unit_directory_is_scoped_and_does_not_traverse(monkeypatch):
    called = []

    def command(self, args, **kwargs):
        called.append(args)
        if args == ["id", "-u"]:
            return 0, "1000\n"
        if args[0] == "test":
            return 0, ""
        return 0, "/srv/example/old\n"

    monkeypatch.setattr(Endpoint, "command", command)
    monkeypatch.setattr(
        Endpoint,
        "canonical",
        lambda *args: pytest.fail("Caller must authorize before opening"),
    )
    path = adapter.unit_directory(dict(scope="user", unit="example.service"), local())
    assert path == "/srv/example/old"
    assert "--user" in called[-1] and "sudo" not in called[-1]
    assert (
        "--property=WorkingDirectory" in called[-1]
        and called[-1][-1] == "example.service"
    )


def test_user_units_restore_only_original_boot_policy(tmp_path, monkeypatch):
    s = dict(unit="old.service", managedUnit="managed.service", scope="user")
    app = dict(
        runtime=dict(kind="systemd", unit=s["managedUnit"], scope="user", uid=1001)
    )
    enabled = {s["unit"]: True, s["managedUnit"]: False}
    changed = []
    linger = True
    accept = True
    for name in enabled:
        (tmp_path / name).write_text(name)

    def command(self, args, **kwargs):
        if args == ["id", "-u"]:
            return 0, "1001"
        if args[:2] == ["test", "-S"]:
            assert args[-1] == "/run/user/1001/bus"
            return 0, ""
        if args[0] == "loginctl":
            assert args[1:3] == ["show-user", "1001"]
            return 0, "yes" if linger else "no"
        assert "sudo" not in args
        assert args[args.index("systemctl") + 1] == "--user"
        action = args[args.index("--user") + 1]
        name = args[-1]
        if action == "show":
            return 0, (
                "\n".join(
                    [
                        f"Id={name}",
                        "LoadState=loaded",
                        "ActiveState=inactive",
                        "MainPID=0",
                        f"FragmentPath={(tmp_path / name).resolve()}",
                        "UnitFileState=" + ("enabled" if enabled[name] else "disabled"),
                    ]
                )
            )
        assert action in ("enable", "disable")
        changed.append((action, name))
        if accept:
            enabled[name] = action == "enable"
        return 0, ""

    monkeypatch.setattr(Endpoint, "command", command)
    with Endpoint(app, local()) as fs:
        services = [state["signature"] for state in adapter._pair(s, fs, app)]
        report = dict(services=services, oldEnabled=True)
        adapter._boot(s, fs, app, report, True)
        adapter._boot(s, fs, app, report, False)
        assert changed == [
            ("disable", "old.service"),
            ("enable", "managed.service"),
            ("disable", "managed.service"),
            ("enable", "old.service"),
        ]
        changed.clear()
        linger = False
        with pytest.raises(ValueError, match="linger"):
            adapter._boot(s, fs, app, report, True)
        assert not changed
        linger = True
        accept = False
        with pytest.raises(RuntimeError, match="自启状态"):
            adapter._boot(s, fs, app, report, True)
        assert changed == [("disable", "old.service")]
        enabled[s["unit"]] = False
        changed.clear()
        adapter._boot(s, fs, app, {**report, "oldEnabled": False}, True)
        adapter._boot(s, fs, app, {**report, "oldEnabled": False}, False)
        assert not changed
        with pytest.raises(ValueError, match="作用域"):
            adapter._service(s, fs, dict(runtime=dict(kind="systemd")), False)


@pytest.fixture
def static(tmp_path, monkeypatch):
    s = setup(tmp_path / "adoption")
    s = adoption_schema.parse(adoption_schema.Spec, s)
    s["allowStatus"] = False
    monkeypatch.setattr(adapter, "_live", lambda *args: None)
    return s


def test_no_status_authority_and_no_credentials_or_data_in_trial(static, tmp_path):
    s = static
    root = Path(s["directory"])
    sentinel = tmp_path / "unexpected"
    status = Path(s["scripts"]) / "status"
    status.write_text("#!/bin/sh\ntouch '" + str(sentinel) + "'\nexit 3\n")
    for item in (
        ".env",
        "credentials.py",
        "secrets.py",
        "settings.py",
        "orders.db",
        "debug.log",
    ):
        (root / item).write_text("NEVER_COPY")
    (root / "requirements.lock").write_text("# NEVER_COPY\n")
    (root / ".venv").mkdir()
    (root / ".venv/site.py").write_text("NEVER_COPY")
    report = adapter.inspect(s, local())
    assert report["canTrial"] and not report["canAdopt"]
    assert any("未授权" in b for b in report["blockers"])
    assert any("数据库" in b for b in report["blockers"])
    assert "NEVER_COPY" not in json.dumps(report)
    ctx = Context(s, tmp_path)

    def sandbox(fs, image, port, argv, archive, python):
        assert python and image == s["runner"] and port == s["port"]
        assert argv[-3:] == ["server.py", str(port), "stdlib"]
        with zipfile.ZipFile(archive) as z:
            assert set(z.namelist()) == {"server.py", "requirements.lock", "VERSION"}
            assert all(b"NEVER_COPY" not in z.read(key) for key in z.namelist())
        return dict(
            version=s["release"],
            checks=2,
            pythonVersion=platform.python_version(),
            platformMachine=platform.machine(),
        )

    ctx.sandbox = sandbox
    assert adapter.trial(s, local(), report, ctx)["originalUnchanged"]
    assert not sentinel.exists()
    with pytest.raises(ValueError, match="阻断"):
        adapter.prepare(s, local(), report, ctx)


def test_unlocked_dependencies_allow_observation_but_never_run(static):
    (Path(static["directory"]) / "requirements.lock").write_text("not-pinned>=1\n")
    report = adapter.inspect({**static, "strategy": "pip_locked"}, local())
    assert not report["canTrial"] and not report["canAdopt"]
    assert "精确版本" in report["blockers"][0]
    assert not report["app"]["publish"] and not report["app"]["control"]


def test_bad_interpreter_and_linked_source_refused(static, tmp_path):
    fake = tmp_path / "python3"
    fake.write_text("#!/bin/sh\nexit 1")
    fake.chmod(stat.S_IRWXU)
    with pytest.raises(ValueError, match="包装器"):
        adapter.inspect({**static, "python": str(fake)}, local())
    fake.chmod(stat.S_IRWXU | stat.S_IWOTH)
    with pytest.raises(ValueError, match="受信任程序"):
        adapter.inspect({**static, "python": str(fake)}, local())
    (Path(static["directory"]) / "symlink.py").symlink_to(fake)
    with pytest.raises(ValueError, match="链接"):
        adapter.inspect(static, local())


def test_stale_source_and_architecture_cannot_produce_trial_proof(static, tmp_path):
    report = adapter.inspect(static, local())
    ctx = Context(static, tmp_path)
    ctx.sandbox = lambda *args, **kwargs: dict(
        version=static["release"],
        checks=2,
        pythonVersion="3.1.1",
        platformMachine="other",
    )
    with pytest.raises(ValueError, match="平台"):
        adapter.trial(static, local(), report, ctx)
    (Path(static["directory"]) / "server.py").write_text("raise AssertionError")
    with pytest.raises(ValueError, match="重新识别"):
        adapter.trial(static, local(), report, ctx)


def test_temporary_service_restores_once_and_does_not_replay_on_connection_loss(
    monkeypatch,
):
    with demo() as (base, s):
        h = local()
        report = adapter.inspect(s, h)
        assert report["canAdopt"], report["blockers"]
        baseline = adapter.prepare(s, h, report, Context(s, base))
        ctx = Context(s, base)
        original = ctx.verify
        verified = []

        def fail_first(version):
            verified.append(version)
            if len(verified) == 1:
                raise RuntimeError("simulated HTTP 503")
            return original(version)

        ctx.verify = fail_first
        with pytest.raises(DeployError) as failed:
            adapter.adopt(s, h, report, baseline, ctx)
        assert failed.value.recovery == "restored"
        assert not (Path(s["root"]) / "current").is_symlink()
        assert verified == ["1.4.2", "1.4.2"]
        assert adapter.reconcile(s, h, report, baseline, ctx) == "original"
        # A restart changes the PID. Require fresh evidence for the next attempt.
        second = adapter.inspect(s, h)
        assert second["fingerprint"] != report["fingerprint"]
        calls = []

        def lost(s, fs, app, managed, action):
            calls.append((managed, action))
            raise ConnectionError("lost")

        monkeypatch.setattr(adapter, "_change", lost)
        with pytest.raises(DeployError) as interrupted:
            adapter.adopt(s, h, second, baseline, ctx)
        assert interrupted.value.recovery == "manual"
        assert adapter.reconcile(s, h, second, baseline, ctx) == "original"
        assert calls == [(False, "stop")]
        (Path(s["scripts"]) / "start").write_text("#!/bin/sh\nexit 2\n")
        assert adapter.reconcile(s, h, second, baseline, ctx) == "unknown"


def test_interrupt_after_restoring_old_before_unlink_never_restarts(monkeypatch):
    with demo() as (base, s):
        host = local()
        report = adapter.inspect(s, host)
        baseline = adapter.prepare(s, host, report, Context(s, base))
        ctx = Context(s, base)
        ctx.policy = {"checks": 1, "interval": 1}
        adapter.adopt(s, host, report, baseline, ctx)
        link = Path(s["root"]) / "current"
        target = link.readlink()

        def interrupted(*args):
            raise ConnectionError("interrupted during link cleanup")

        with monkeypatch.context() as patch:
            patch.setattr(adapter, "_release_link", interrupted)
            with pytest.raises(DeployError) as failed:
                adapter.undo(s, host, report, baseline, ctx)
        assert failed.value.recovery == "manual" and link.readlink() == target
        monkeypatch.setattr(
            adapter,
            "_change",
            lambda *args: pytest.fail("Do not replay a service operation"),
        )
        resumed = Context(s, base)
        resumed.policy = ctx.policy
        # Restarting the controller without durable ownership evidence must
        # leave the matching link and the recovered service untouched.
        assert adapter.reconcile(s, host, report, baseline, resumed) == "unknown"
        assert link.readlink() == target
        resumed.record = {"resources": ctx.resources.copy()}
        assert adapter.reconcile(s, host, report, baseline, resumed) == "original"
        assert not link.is_symlink() and (link.parent / target).is_dir()
        assert adapter.reconcile(s, host, report, baseline, resumed) == "original"


@pytest.mark.parametrize("target", ["releases/r-foreign", "/unrelated", "current"])
def test_reconcile_never_removes_foreign_or_dangling_link(
    tmp_path, monkeypatch, target
):
    folder = tmp_path / "releases/r-owned"
    folder.mkdir(parents=True)
    link = tmp_path / "current"
    link.symlink_to(target)
    s = dict(root=str(tmp_path), release="1.0")
    ctx = Context(s, tmp_path)
    ctx.verify = lambda version: "ok"
    report = dict(identity="example", app={})
    baseline = dict(sourceSha="demo", target={"release": folder.name})
    ctx.resources["linkProof"] = adapter._link_proof(report, baseline)
    monkeypatch.setattr(adapter, "_check_material", lambda *args: folder)
    monkeypatch.setattr(adapter, "_owner_state", lambda *args: False)
    assert adapter.reconcile(s, local(), report, baseline, ctx) == "unknown"
    assert str(link.readlink()) == target
