"""Release rehearsals inside isolated directories. Never contact host services."""

from __future__ import annotations

import io
import os
import stat
import tarfile
import zipfile
from pathlib import Path

import pytest

from fastlog import engine, engine_archive, engine_io

LOCAL = {"id": "fixture", "os": "Linux", "transport": "local"}
WINDOWS = {**LOCAL, "os": "Windows"}
POSIX = pytest.mark.skipif(os.name == "nt", reason="requires a POSIX shell")


@pytest.fixture
def root(tmp_path):
    return tmp_path.resolve()


def make_zip(root, payload):
    archive = root / "test.zip"
    with zipfile.ZipFile(archive, "w", zipfile.ZIP_DEFLATED) as stream:
        for name, content in payload.items():
            stream.writestr(name, content)
    return archive


def site(root):
    return {
        "mode": "site",
        "first": True,
        "parent": str(root),
        "leaf": "web",
        "rootMode": "auto",
        "keep": [],
        "ext": ".zip",
    }


def work(root, task):
    folder = root / ("work-" + task)
    folder.mkdir()
    return folder


def release(
    root,
    app,
    package,
    task="T1",
    *,
    host=LOCAL,
    entry="",
    files=None,
    note=None,
    verify=None,
):
    return engine.deploy(
        app,
        host,
        package,
        work(root, task),
        task,
        entry,
        files or {},
        note or (lambda _x: None),
        verify or (lambda: None),
    )


def test_site_first_then_upgrade_keep_and_preview(root):
    app = site(root)
    app["keep"] = [
        {"path": "env/config.js", "kind": "文件", "must": True},
        {"path": "data", "kind": "目录", "must": False},
    ]
    live = root / "web"
    assert engine.target(app) == str(live)
    original = engine.check(app, LOCAL)
    assert original["first_actual"] and original["missing"] == ["env/config.js"]
    assert not live.exists()
    first = make_zip(
        root,
        {
            "dist/index.html": b"one",
            "dist/env/config.js": b"default",
            "dist/old.js": b"old",
            "dist/data/a.txt": b"keep",
            "outside.txt": b"no",
        },
    )
    assert engine.inspect_archive(first, ".zip") == ["dist"]
    with pytest.raises(engine.DeployError, match="补传") as failed:
        release(root, app, first, "missing")
    assert failed.value.recovery == "unchanged" and not live.exists()
    assert release(root, app, first, files={"env/config.js": b"initial"}) == ""
    assert (live / "env/config.js").read_bytes() == b"initial"
    assert not (live / "outside.txt").exists()
    existing = engine.check(app, LOCAL)
    assert not existing["first_actual"] and not existing["missing"]
    assert existing["fingerprint"] == engine.check(app, LOCAL)["fingerprint"]
    (live / "env/config.js").write_bytes(b"server")
    assert existing["fingerprint"] != engine.check(app, LOCAL)["fingerprint"]

    second = make_zip(
        root,
        {
            "index.html": b"two",
            "env/config.js": b"ignore",
            "data/new.txt": b"ignore",
            "new.js": b"new",
        },
    )
    assert engine.inspect_archive(second, "zip") == ["."]
    preview = engine.site_changes(app, LOCAL, second, ".")
    assert preview["samples"] == {
        "added": ["new.js"],
        "removed": ["old.js"],
        "preserved": ["data/a.txt", "env/config.js"],
        "replaced": ["index.html"],
    }
    backup = Path(release(root, app, second, "T2"))
    assert (backup / "index.html").read_bytes() == b"one"
    assert (live / "env/config.js").read_bytes() == b"server"
    assert (live / "data/a.txt").read_bytes() == b"keep"
    assert (live / "index.html").read_bytes() == b"two"
    assert (live / "new.js").exists() and not (live / "old.js").exists()
    assert not (live / "data/new.txt").exists()


def test_tar_gz_nested_candidates_require_selection(root):
    archive = root / "test.tar.gz"
    with tarfile.open(archive, "w:gz") as out:
        for name, value in [
            ("./a/index.html", b"first"),
            ("./b/index.html", b"second"),
        ]:
            info = tarfile.TarInfo(name)
            info.size = len(value)
            out.addfile(info, io.BytesIO(value))
    assert engine.inspect_archive(archive, "tar.gz") == ["a", "b"]
    app = {**site(root), "ext": ".tar.gz"}
    with pytest.raises(engine.DeployError):
        release(root, app, archive, "missing")
    app.update(rootMode="fixed", entry="b")
    with pytest.raises(engine.DeployError, match="入口"):
        release(root, app, archive, "wrong", entry="a")
    release(root, app, archive, "valid", entry="b")
    assert (root / "web/index.html").read_bytes() == b"second"


@pytest.mark.parametrize(
    "name",
    [
        "../escape",
        "/tmp/absolute",
        r"c:\windows",
        "dist/../../file",
        "con.txt",
        "index.HTML",
        "index.html/file",
        "bad:stream",
    ],
)
def test_zip_rejects_nonportable_or_conflicting_names(root, name):
    package = make_zip(root, {"index.html": b"ok", name: b"bad"})
    with pytest.raises(ValueError):
        engine.inspect_archive(package, "zip")


def test_zip_and_tar_reject_links_and_bounded_size(root, monkeypatch):
    link = zipfile.ZipInfo("link")
    link.external_attr = (stat.S_IFLNK | 0o777) << 16
    package = make_zip(root, {"index.html": b"ok", link: b"file"})
    with pytest.raises(ValueError, match="链接"):
        engine.inspect_archive(package, "zip")
    tar = root / "link.tar.gz"
    with tarfile.open(tar, "w:gz") as archive:
        info = tarfile.TarInfo("index.html")
        info.type = tarfile.LNKTYPE
        info.linkname = "file"
        archive.addfile(info)
    with pytest.raises(ValueError, match="链接"):
        engine.inspect_archive(tar, ".tar.gz")
    monkeypatch.setattr(engine_archive, "MAX_EXPANDED", 10)
    package = make_zip(root, {"index.html": b"01234567890"})
    with pytest.raises(ValueError, match="总量"):
        engine.inspect_archive(package, "zip")


@pytest.mark.parametrize("which", ["overlap", "escape", "mandatory_dir", "leaf"])
def test_site_invalid_rules(root, which):
    app = site(root)
    app["keep"] = {
        "overlap": [{"path": "data"}, {"path": "data/nested"}],
        "escape": [{"path": "../data"}],
        "mandatory_dir": [{"path": "data", "kind": "目录", "must": True}],
        "leaf": [],
    }[which]
    if which == "leaf":
        app.update(leaf="../nonlocal")
    with pytest.raises(ValueError):
        engine.check(app, LOCAL)
    assert not (root / "web").exists()


def test_site_checks_changed_directory_before_switch(root):
    live = root / "web"
    live.mkdir()
    index = live / "index.html"
    index.write_text("old")
    package = make_zip(root, {"index.html": "new"})

    def on_step(message):
        if message.startswith("暂存候选目录"):
            index.write_text("changed")

    with pytest.raises(engine.DeployError, match="重新预览") as failure:
        release(root, site(root), package, note=on_step)
    assert failure.value.recovery == "unchanged" and index.read_text() == "changed"


@pytest.mark.parametrize(
    ("first", "recheck", "outcome"),
    [(True, True, "isolated"), (False, True, "restored"), (False, False, "manual")],
)
def test_site_verify_failure(root, first, recheck, outcome):
    package = make_zip(root, {"index.html": b"new"})
    live = root / "web"
    if not first:
        live.mkdir()
        (live / "index.html").write_bytes(b"old")
    evidence = []

    def verify():
        evidence.append((live / "index.html").read_bytes())
        if not recheck or len(evidence) == 1:
            raise RuntimeError("health check failed")

    with pytest.raises(engine.DeployError) as failure:
        release(root, site(root), package, verify=verify)
    assert failure.value.recovery == outcome
    assert evidence == ([b"new"] if first else [b"new", b"old"])
    assert (root / "web.failed-T1/index.html").read_bytes() == b"new"
    assert live.exists() == (not first)


def test_windows_site_history_is_exact_and_requires_matching_target(root):
    app = site(root)
    live = root / "web"
    live.mkdir()
    (live / "index.html").write_bytes(b"v1")
    (live / "one.txt").write_bytes(b"one")
    package = make_zip(root, {"index.html": b"v2"})
    backup = Path(release(root, app, package, host=WINDOWS))
    with pytest.raises(engine.DeployError, match="Windows"):
        engine.restore(app, LOCAL, backup, work(root, "no"), "no", print, lambda: None)
    with pytest.raises(engine.DeployError, match="Windows"):
        engine.restore(
            app, WINDOWS, root, work(root, "bad"), "bad", print, lambda: None
        )
    again = Path(
        engine.restore(
            app, WINDOWS, backup, work(root, "yes"), "yes", print, lambda: None
        )
    )
    assert (live / "index.html").read_bytes() == b"v1"
    assert (live / "one.txt").read_bytes() == b"one"
    assert (again / "index.html").read_bytes() == b"v2"
    assert (backup / "index.html").read_bytes() == b"v1"


@POSIX
def test_symlinked_parent_and_nested_paths_rejected(root):
    external = root / "other"
    external.mkdir()
    leaf = root / "web"
    leaf.mkdir()
    (leaf / "index.html").write_bytes(b"ok")
    (leaf / "link").symlink_to(external, target_is_directory=True)
    with pytest.raises(ValueError, match="链接"):
        engine.check(site(root), LOCAL)
    parent = root / "linked"
    parent.symlink_to(external, target_is_directory=True)
    with pytest.raises(ValueError, match="链接"):
        engine.check(site(parent), LOCAL)


def shell_script(root, name, code):
    path = root / (name + ".sh")
    path.write_text(
        '#!/bin/sh\nset -eu\ncd "$(dirname "$0")"\n' + code + "\n", encoding="utf-8"
    )
    path.chmod(0o700)
    return str(path)


def jar_app(root, mode):
    live, package = root / "app.jar", root / "package.jar"
    live.write_bytes(b"original")
    package.write_bytes(b"new")
    return (
        {
            "mode": mode,
            "path": str(live),
            "unit": "demo.service" if mode == "systemd" else "Demo",
            "control": True,
        },
        live,
        package,
    )


@POSIX
def test_shell_precheck_no_execution_and_handoff_only(root, monkeypatch):
    monkeypatch.setenv("FASTLOG_OSS_TEST_SENTINEL", "must-never-print")
    app, live, package = jar_app(root, "shell")
    handoff = root / "incoming.jar"
    app.update(
        script=shell_script(
            root,
            "update",
            'test "$(cat app.jar)" = original\ntest "$(cat incoming.jar)" = new\n'
            'printf "token=example\\n"\nprintenv | grep FASTLOG_OSS_TEST_SENTINEL || true\n'
            "cp incoming.jar received.txt",
        ),
        scripts=True,
        handoff=str(handoff),
        statusScript=shell_script(root, "status", "touch status-called"),
    )
    check = engine.check(app, LOCAL)
    assert check["state"] == "unknown"
    assert not (root / "status-called").exists() and not handoff.exists()
    notes = []
    release(root, app, package, note=notes.append)
    assert not (root / "status-called").exists()
    assert (root / "received.txt").read_bytes() == b"new"
    assert live.read_bytes() == b"original" and handoff.read_bytes() == b"new"
    assert "example" not in "\n".join(notes)
    assert "must-never-print" not in "\n".join(notes)
    assert "退出码 0" in "\n".join(notes)


@POSIX
def test_failed_script_cannot_claim_a_recovery_or_trigger_retry(root):
    app, live, package = jar_app(root, "shell")
    app.update(
        handoff=str(root / "incoming.jar"),
        script=shell_script(
            root, "bad", "echo attempt >> count\necho restored\nexit 42"
        ),
    )
    with pytest.raises(engine.DeployError, match="42") as failure:
        release(root, app, package)
    assert failure.value.recovery == "manual" and not failure.value.backup
    assert (root / "count").read_text().splitlines() == ["attempt"]
    assert live.read_bytes() == b"original"


@POSIX
def test_shell_refuses_equivalent_handoff_and_ineligible_scripts(root):
    app, live, package = jar_app(root, "shell")
    handoff = root / "staged.jar"
    app.update(script=shell_script(root, "update", "exit 0"), handoff=str(live))
    with pytest.raises(ValueError, match="独立"):
        engine.check(app, LOCAL)
    app["handoff"] = str(handoff)
    handoff.hardlink_to(live)
    with pytest.raises(engine.DeployError, match="独立"):
        release(root, app, package)
    handoff.unlink()
    handoff.symlink_to(live)
    with pytest.raises(ValueError, match="链接"):
        engine.check(app, LOCAL)
    handoff.unlink()
    Path(app["script"]).chmod(0o600)
    with pytest.raises(ValueError, match="执行权限"):
        engine.check(app, LOCAL)
    app["script"] += " --extra"
    with pytest.raises(ValueError, match="绝对路径"):
        engine.check(app, LOCAL)
    assert live.read_bytes() == b"original"


@POSIX
def test_shell_explicit_controls_and_status(root):
    app, _, _ = jar_app(root, "shell")
    app.update(
        scripts=True,
        startScript=shell_script(root, "start", "touch running"),
        stopScript=shell_script(root, "stop", "rm running"),
        statusScript=shell_script(root, "status", "test -f running || exit 3"),
    )
    assert engine.service_state(app, LOCAL) == "stopped"
    assert engine.control(app, LOCAL, "start") == "running"
    with pytest.raises(ValueError, match="指定状态"):
        engine.control(app, LOCAL, "start")
    with pytest.raises(ValueError):
        engine.control(app, LOCAL, "restart")
    assert engine.control(app, LOCAL, "stop") == "stopped"
    app["control"] = False
    with pytest.raises(ValueError):
        engine.control(app, LOCAL, "start")


class NativeService:
    """Only the fixed systemctl/sc.exe boundary is mocked. Files are real."""

    def __init__(self, monkeypatch, mode, live):
        self.running = True
        self.actions = []
        self.deny_stop = False
        self.unavailable = False
        self.fail_next_start = False
        self.sudo = mode == "systemd"

        def command(_fs, argv, timeout=20):
            assert timeout > 0
            if mode == "systemd":
                if argv[0] == "systemctl" and argv[1] == "show":
                    assert argv == [
                        "systemctl",
                        "show",
                        "--property=LoadState,ActiveState",
                        "--",
                        "demo.service",
                    ]
                    status = "active" if self.running else "inactive"
                    return (
                        (1, "")
                        if self.unavailable
                        else (0, "LoadState=loaded\nActiveState=" + status)
                    )
                assert argv[:3] == ["sudo", "-n", "systemctl"]
                assert argv[-2:] == ["--", "demo.service"]
                action = argv[3]
            else:
                assert argv[0] == "sc.exe" and argv[2] == "Demo"
                action = argv[1]
                if action == "query":
                    return 0, "状态 : " + (
                        "4  RUNNING" if self.running else "1  STOPPED"
                    )
            assert action in {"start", "stop"}
            self.actions.append((action, live.read_bytes()))
            if action == "stop" and self.deny_stop:
                return 1, "denied"
            if action == "start" and self.fail_next_start:
                self.fail_next_start = False
                return 1, "failed"
            self.running = action == "start"
            return 0, ""

        monkeypatch.setattr(engine_io.Endpoint, "command", command)


@pytest.mark.parametrize(("mode", "host"), [("systemd", LOCAL), ("win", WINDOWS)])
def test_native_service_preflight_swap_and_windows_restore(
    root, monkeypatch, mode, host
):
    app, live, package = jar_app(root, mode)
    live.chmod(0o640)
    service = NativeService(monkeypatch, mode, live)
    app.update(sudo=service.sudo)
    assert engine.check(app, host)["state"] == "running" and not service.actions
    backup = Path(release(root, app, package, host=host))
    assert backup.read_bytes() == b"original" and live.read_bytes() == b"new"
    assert service.actions == [("stop", b"original"), ("start", b"new")]
    if os.name != "nt":
        assert stat.S_IMODE(live.stat().st_mode) == 0o640
    if mode == "win":
        current = Path(
            engine.restore(
                app, host, backup, work(root, "T2"), "T2", print, lambda: None
            )
        )
        assert current.read_bytes() == b"new"
        assert live.read_bytes() == backup.read_bytes() == b"original"
    assert engine.control(app, host, "stop") == "stopped"
    with pytest.raises(engine.DeployError, match="未运行"):
        release(root, app, package, "T3", host=host)
    assert engine.control(app, host, "start") == "running"
    assert engine.control(app, host, "restart") == "running"


@pytest.mark.parametrize(
    ("scenario", "recovery"),
    [
        ("stop_denied", "unchanged"),
        ("failed_start", "restored"),
        ("health", "restored"),
        ("health_twice", "manual"),
    ],
)
def test_native_failures_keep_original_backup_and_recheck(
    root, monkeypatch, scenario, recovery
):
    app, live, package = jar_app(root, "systemd")
    service = NativeService(monkeypatch, "systemd", live)
    app.update(sudo=True)
    service.fail_next_start = scenario == "failed_start"
    service.deny_stop = scenario == "stop_denied"
    seen = []

    def verify():
        seen.append(live.read_bytes())
        if scenario == "health_twice" or (scenario == "health" and len(seen) == 1):
            raise RuntimeError("offline")

    with pytest.raises(engine.DeployError) as failure:
        release(root, app, package, verify=verify)
    assert failure.value.recovery == recovery
    assert (
        service.running
        and live.read_bytes() == Path(failure.value.backup).read_bytes() == b"original"
    )
    assert seen[-1] == b"original"
    if scenario == "stop_denied":
        assert service.actions == [("stop", b"original")]


def test_native_unknown_or_missing_service(root, monkeypatch):
    app, live, _ = jar_app(root, "systemd")
    service = NativeService(monkeypatch, "systemd", live)
    service.unavailable = True
    with pytest.raises(ValueError, match="systemd"):
        engine.check(app, LOCAL)
    assert engine.service_state(app, LOCAL) == "unknown"
    assert not service.actions


@POSIX
def test_site_preserves_access_modes_on_config_and_directory(root):
    app = site(root)
    app["keep"] = [{"path": "env", "kind": "目录", "must": True}]
    live = root / "web"
    env = live / "env"
    env.mkdir(parents=True)
    (live / "index.html").write_bytes(b"old")
    cfg = env / "config.js"
    cfg.write_text("server")
    live.chmod(0o750)
    env.chmod(0o700)
    cfg.chmod(0o600)
    package = make_zip(root, {"index.html": "new", "env/config.js": "unused"})
    release(root, app, package)
    assert cfg.read_text() == "server"
    assert [stat.S_IMODE(p.stat().st_mode) for p in (live, env, cfg)] == [
        0o750,
        0o700,
        0o600,
    ]


@POSIX
def test_script_change_during_upload_blocks_handoff(root):
    app, live, pkg = jar_app(root, "shell")
    incoming = root / "incoming.jar"
    path = Path(shell_script(root, "update", "exit 0"))
    app.update(script=str(path), handoff=str(incoming))

    def rewrite(note):
        if note.startswith("暂存"):
            path.write_text("#!/bin/sh\nexit 42\n")

    with pytest.raises(engine.DeployError, match="重新预览") as failure:
        release(root, app, pkg, note=rewrite)
    assert failure.value.recovery == "unchanged"
    assert not incoming.exists() and live.read_bytes() == b"original"


def test_second_switch_rename_failure_recovers_existing_site(root, monkeypatch):
    app = site(root)
    live = root / "web"
    live.mkdir()
    (live / "index.html").write_bytes(b"old")
    pkg = make_zip(root, {"index.html": b"new"})
    original = engine_io.Endpoint.move

    def move(fs, source, dest, *, replace=False):
        if ".stage-" in source.name:
            raise PermissionError("busy")
        return original(fs, source, dest, replace=replace)

    monkeypatch.setattr(engine_io.Endpoint, "move", move)
    with pytest.raises(engine.DeployError, match="busy") as failure:
        release(root, app, pkg)
    assert (
        failure.value.recovery == "restored"
        and (live / "index.html").read_bytes() == b"old"
    )


def test_first_site_verify_failure_and_cannot_isolate(root, monkeypatch):
    app = site(root)
    pkg = make_zip(root, {"index.html": b"new"})
    live = root / "web"
    original = engine_io.Endpoint.move

    def move(fs, source, dest, *, replace=False):
        if ".failed-" in dest.name:
            raise PermissionError("busy")
        return original(fs, source, dest, replace=replace)

    monkeypatch.setattr(engine_io.Endpoint, "move", move)

    def offline():
        raise RuntimeError("offline")

    with pytest.raises(engine.DeployError, match="busy") as failure:
        release(root, app, pkg, verify=offline)
    assert (
        failure.value.recovery == "manual"
        and (live / "index.html").read_bytes() == b"new"
    )
