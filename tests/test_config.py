"""Isolated OSS instances. Never load ambient settings or contact a deployment host."""

from concurrent.futures import ThreadPoolExecutor
from copy import deepcopy
from http.cookies import SimpleCookie
from pathlib import Path
from threading import Barrier
from types import SimpleNamespace

import pytest
from fastapi import HTTPException, Request, Response

from fastlog import auth, config, schema, storage

ACTOR = {"role": "admin", "session": "test-session", "client": "testclient"}


@pytest.fixture(autouse=True)
def isolated(tmp_path, monkeypatch):
    monkeypatch.setenv("FASTLOG_OSS_HOME", str(tmp_path / "oss"))
    for key in (auth.ADMIN, auth.VIEWER, "FASTLOG_OSS_CONTAINER"):
        monkeypatch.delenv(key, raising=False)
    # Exercise the native paths on every CI platform without querying services.
    for module in (config, schema):
        monkeypatch.setattr(module, "platform", lambda: "linux")
        monkeypatch.setattr(module, "systemd", lambda: False)


@pytest.fixture
def cfg():
    return config.Config(storage.Storage())


def submit(cfg, action, **fields):
    return cfg.handle({"rev": cfg.rev(), "action": action, **fields}, ACTOR)


def insert(cfg, kind, item):
    return submit(cfg, "apply", kind=kind, item=item, creating=True)


def remote(tmp_path):
    return {
        "id": "target",
        "name": "Test Linux",
        "ip": "test-host.invalid",
        "known_hosts": str(tmp_path / "pinned_hosts"),
        "accounts": ["reader", "publisher"],
        "credentials": {
            "reader": {
                "username": "reporting",
                "password_env": "FASTLOG_OSS_SSH_TEST_READER",
            },
            "publisher": {
                "username": "release",
                "key_file": str(tmp_path / "identity_ref"),
            },
        },
    }


def test_instance_ignores_legacy_paths_and_credentials(tmp_path, monkeypatch):
    legacy = tmp_path / "legacy"
    legacy.mkdir()
    sentinel = legacy / "config.yaml"
    sentinel.write_bytes(b"outside: untouched\n")
    before = sentinel.read_bytes(), sentinel.stat().st_mtime_ns
    monkeypatch.setenv("LOG_VIEWER_CONFIG", str(sentinel))
    monkeypatch.setenv("DEPLOY_CONSOLE_TOKEN", "legacy-test-only")

    store = storage.Storage()
    cfg = config.Config(store, sample=True)
    assert store.home == (tmp_path / "oss").resolve()
    assert store.active.read_bytes() == store.config.read_bytes()
    assert store.active.parent == store.config.parent == store.home / "config"
    assert all(
        p.is_relative_to(store.home)
        for p in (store.data, store.tasks, store.work, store.auth, store.packages)
    )
    assert not cfg.current()["feature"] and not cfg.current()["manual"]
    assert not auth.Sessions(store, cfg.current).configured
    sample = cfg.current()["sources"][0]
    demo = Path(sample["path"]) / "application.log"
    assert demo.is_relative_to(store.home) and demo.is_file()
    submit(cfg, "apply", kind="sources", item=sample, delete=True)
    assert not config.Config(storage.Storage(), sample=True).current()["sources"]
    assert demo.exists()
    assert (sentinel.read_bytes(), sentinel.stat().st_mtime_ns) == before
    assert list(legacy.iterdir()) == [sentinel]


def test_rejects_unowned_paths_bad_markers_and_concurrent_instances(tmp_path):
    with pytest.raises(ValueError):
        storage.Storage("relative/path")
    with pytest.raises(ValueError):
        storage.home_dir(storage.ROOT)
    occupied = tmp_path / "occupied"
    occupied.mkdir()
    (occupied / "existing").touch()
    with pytest.raises(ValueError):
        storage.Storage(occupied)
    assert not (occupied / storage.MARK).exists()
    (occupied / storage.MARK).write_bytes(b"unexpected")
    with pytest.raises(ValueError):
        storage.Storage(occupied)
    first, second = storage.Storage(), storage.Storage()
    with first.exclusive(), pytest.raises(RuntimeError), second.exclusive():
        pytest.fail("a second writer obtained the instance lock")
    with second.exclusive():
        assert second.home == first.home


def test_linked_storage_and_atomic_writes_cannot_replace_external_files(tmp_path):
    store = storage.Storage()
    outside = tmp_path / "external"
    outside.write_bytes(b"original")
    try:
        store.config.symlink_to(outside)
    except OSError:
        pytest.skip("symlink creation unavailable")
    with pytest.raises(ValueError):
        storage.atomic(store.config, b"replacement")
    assert outside.read_bytes() == b"original"
    alias = tmp_path / "alias"
    alias.symlink_to(store.home, target_is_directory=True)
    with pytest.raises(ValueError):
        storage.Storage(alias)


def test_active_snapshot_is_required_for_an_existing_configuration(cfg):
    cfg.store.active.unlink()
    with pytest.raises(ValueError, match="快照"):
        config.Config(cfg.store)


def test_external_changes_are_reviewed_and_restart_applies_listener(cfg):
    initial = cfg.state("admin")
    edited = deepcopy(cfg.doc)
    edited["settings"]["port"] = 19002
    edited["monitor"] = False
    cfg.store.config.write_bytes(config.dump(edited))
    reopened = config.Config(cfg.store)
    assert reopened.pending() and reopened.current()["monitor"]
    assert reopened.bound == ("127.0.0.1", 18088)
    assert reopened.rev() != initial["rev"]
    with pytest.raises(HTTPException) as blocked:
        submit(reopened, "apply", kind="settings", item={"feature": True})
    assert blocked.value.status_code == 409
    checked = submit(reopened, "external_check")
    assert "19002" in checked["diff"] and any("重启" in w for w in checked["warnings"])
    assert reopened.current()["monitor"] and not reopened.state("admin")["audit"]
    assert submit(reopened, "external_apply")["ok"]
    state = reopened.state("admin")
    assert not state["pending"] and state["restart"] and not state["monitor"]
    assert state["audit"][0]["actor"] == ACTOR
    assert reopened.store.active.read_bytes() == reopened.store.config.read_bytes()
    restarted = config.Config(cfg.store)
    assert restarted.bound == ("127.0.0.1", 19002)
    assert not restarted.state("admin")["restart"]


@pytest.mark.parametrize(
    "bad",
    [
        b"not: [yaml",
        b"schema_version: 0",
        b"schema_version: 1\nsettings: &s {}\napps: *s",
        b"schema_version: 1\nlegacy: true",
        b"schema_version: 1\nsettings: {port: 70000}",
        b"x" * (2**20 + 1),
    ],
    ids=[
        "malformed",
        "wrong-schema",
        "alias",
        "unknown-field",
        "invalid-port",
        "oversize",
    ],
)
def test_invalid_external_document_never_replaces_snapshot(cfg, bad):
    previous = cfg.store.active.read_bytes()
    cfg.store.config.write_bytes(bad)
    with pytest.raises(ValueError):
        submit(cfg, "external_apply")
    assert cfg.store.active.read_bytes() == previous
    assert cfg.store.config.read_bytes() == bad
    assert config.Config(cfg.store).pending()


def test_uncommitted_snapshot_failure_rolls_back_disk_and_audit(cfg, monkeypatch):
    before = cfg.rev()
    atomic = config.atomic

    def fail_snapshot(path, body):
        if path == cfg.store.active:
            raise OSError("simulated write failure")
        atomic(path, body)

    monkeypatch.setattr(config, "atomic", fail_snapshot)
    with pytest.raises(OSError):
        submit(cfg, "apply", kind="settings", item={"feature": True})
    assert cfg.rev() == before and not cfg.current()["feature"]
    assert cfg.store.active.read_bytes() == cfg.store.config.read_bytes()
    assert not cfg.state("admin")["audit"]


def test_two_simultaneous_writers_cannot_commit_the_same_revision(cfg, monkeypatch):
    rev = cfg.rev()
    barrier = Barrier(2)
    inspect = cfg.inspect

    def parallel_check(new, payload):
        result = inspect(new, payload)
        barrier.wait(timeout=5)
        return result

    def writer(key):
        try:
            submit(cfg, "apply", rev=rev, kind="settings", item={key: True})
        except HTTPException as exc:
            return exc.status_code
        return 200

    monkeypatch.setattr(cfg, "inspect", parallel_check)
    with ThreadPoolExecutor(max_workers=2) as pool:
        results = list(pool.map(writer, ("feature", "manual")))
    assert sorted(results) == [200, 409]
    state = cfg.state("admin")
    assert state["feature"] != state["manual"] and len(state["audit"]) == 1
    assert cfg.store.active.read_bytes() == cfg.store.config.read_bytes()


def test_draft_is_persistent_private_and_never_contacts_a_host(cfg, monkeypatch):
    original = cfg.rev()
    draft = {"id": "orders", "host": "unconfigured", "_stage": 3, "mode": "shell"}
    with monkeypatch.context() as patch:

        def forbidden(*args):
            pytest.fail("draft unexpectedly contacted a service")

        patch.setattr(config.hosts, "test", forbidden)
        patch.setattr(config.logs, "preview", forbidden)
        patch.setattr(config.engine, "check", forbidden)
        submit(cfg, "draft", item=draft)
    assert cfg.rev() != original
    assert not cfg.current()["apps"] and "draft" not in cfg.state("viewer")
    reopened = config.Config(cfg.store)
    assert reopened.state("admin")["draft"] == draft
    with pytest.raises(HTTPException) as stale:
        submit(reopened, "discard", rev=original)
    assert stale.value.status_code == 409
    insert(reopened, "apps", {"id": "orders", "name": "Orders", "host": "local"})
    assert reopened.state("admin")["draft"] is None
    submit(reopened, "draft", item={"name": "unfinished"})
    submit(reopened, "discard")
    assert reopened.state("admin")["draft"] is None


def test_source_preview_link_guard_and_restore_evidence(cfg, tmp_path):
    folder = tmp_path / "logs"
    folder.mkdir()
    file = folder / "app.log"
    file.write_text("example\n", encoding="utf-8")
    source = {"id": "app-log", "name": "Test log", "host": "local", "path": str(folder)}
    info = submit(cfg, "test", kind="sources", item=source)
    assert info["content"] == "example\n" and not cfg.current()["sources"]
    insert(cfg, "sources", source)
    app = {"id": "demo", "name": "Demo", "host": "local", "logs": ["app-log"]}
    insert(cfg, "apps", app)
    assert cfg.current()["apps"][0]["defaultSource"] == "app-log"
    with pytest.raises(ValueError, match="Demo"):
        submit(cfg, "apply", kind="sources", item=source, delete=True)
    submit(cfg, "apply", kind="apps", item={**app, "name": "Updated"})
    assert cfg.state("admin")["audit"][0]["snap"]["name"] == "Demo"
    viewer = cfg.state("viewer")
    assert set(viewer) == {"sources", "viewer_download", "monitor"}
    assert set(viewer["sources"][0]) == {"id", "name", "encoding"}
    submit(cfg, "apply", kind="apps", item=app, delete=True)
    submit(cfg, "apply", kind="sources", item=source, delete=True)
    assert file.read_bytes().strip() == b"example"


def test_ssh_references_are_redacted_and_accounts_stay_bound(
    cfg, tmp_path, monkeypatch
):
    monkeypatch.setattr(config.hosts, "test", lambda h: ["Synthetic SSH check"])
    host = remote(tmp_path)
    insert(cfg, "hosts", host)
    diff = cfg.state("admin")["audit"][0]["diff"]
    assert "引用已隐藏" in diff
    assert not any(
        label in diff
        for label in ("pinned_hosts", "identity_ref", "FASTLOG_OSS_SSH_TEST_READER")
    )
    app = {
        "id": "service",
        "name": "Reports",
        "host": "target",
        "account": "reader",
        "mode": "none",
    }
    insert(cfg, "apps", app)
    changed = deepcopy(host)
    changed["accounts"].remove("reader")
    del changed["credentials"]["reader"]
    with pytest.raises(ValueError, match="Reports"):
        submit(cfg, "apply", kind="hosts", item=changed)
    with pytest.raises(ValueError, match="Reports"):
        submit(cfg, "apply", kind="hosts", item=host, delete=True)
    assert "hosts" not in cfg.state("viewer")
    invalid = deepcopy(host)
    invalid["credentials"]["reader"]["password_env"] = auth.ADMIN
    with pytest.raises(ValueError):
        submit(cfg, "check", kind="hosts", item=invalid)


def test_cleanup_is_explicit_and_blocked_during_active_work(cfg):
    calls = []

    def cleanup(apply, settings):
        calls.append((apply, settings["staged_days"]))
        return {"count": 3, "bytes": 180}

    cfg.cleanup = cleanup
    option = {"settings": {"staged_days": 1}, "manual": True}
    preview = submit(cfg, "check", kind="settings", item=option)
    assert any("180" in warning for warning in preview["warnings"])
    assert cfg.current()["settings"]["staged_days"] == 3
    submit(cfg, "apply", kind="settings", item=option)
    assert cfg.current()["manual"] and not cfg.current()["feature"]
    assert submit(cfg, "cleanup_preview") == {"count": 3, "bytes": 180}
    assert calls == [(False, 1)] * 3
    cfg.busy = "running-task"
    for action in ("cleanup", "apply", "discard"):
        with pytest.raises(HTTPException) as busy:
            submit(cfg, action, kind="settings", item=option)
        assert busy.value.status_code == 409
    cfg.busy = ""
    submit(cfg, "cleanup")
    assert calls == [(False, 1)] * 3 + [(True, 1)]


def test_docker_read_only_local_and_remote_linux_capabilities(tmp_path, monkeypatch):
    monkeypatch.setenv("FASTLOG_OSS_CONTAINER", "1")
    assert storage.platform() == "docker"
    for module in (config, schema):
        monkeypatch.setattr(module, "platform", storage.platform)
    cfg = config.Config(storage.Storage(), sample=True)
    assert cfg.current()["runtime"] == "docker"
    assert cfg.current()["hosts"][0]["os"] == "Docker"
    source = cfg.current()["sources"][0]
    assert submit(cfg, "test", kind="sources", item=source)["content"]
    app = {"id": "reader", "name": "Reader", "host": "local", "logs": [source["id"]]}
    insert(cfg, "apps", app)
    for change in (
        {"mode": "site"},
        {"mode": "shell"},
        {"mode": "systemd"},
        {"monitor": True},
        {"probe": "tcp"},
        {"publish": True},
        {"control": True},
    ):
        with pytest.raises(ValueError):
            submit(cfg, "apply", kind="apps", item={**app, **change})
    # Validate a remote Linux systemd rule without opening a connection.
    ssh_rule = {
        "id": "svc",
        "name": "Service",
        "host": "target",
        "account": "publisher",
        "mode": "systemd",
        "unit": "orders.service",
        "path": "/srv/demo/orders.jar",
    }
    result = schema.normalize(
        {"hosts": [remote(tmp_path)], "apps": [ssh_rule]}, cfg.store
    )
    assert not result["apps"][0]["monitor"]


def test_native_source_and_target_paths_do_not_overlap_program_or_state(cfg, tmp_path):
    for forbidden in (
        cfg.store.home,
        cfg.store.data,
        cfg.store.home.parent,
        storage.ROOT,
        storage.ROOT / "static",
    ):
        with pytest.raises(ValueError):
            schema.path_check(str(forbidden), schema.local(), cfg.store, source=True)
    app = {
        "id": "site",
        "name": "Web",
        "mode": "site",
        "host": "local",
        "path": str(tmp_path / "web"),
    }
    nested = {**app, "id": "other", "path": str(tmp_path / "web/assets")}
    with pytest.raises(ValueError, match="重叠"):
        schema.normalize({"apps": [app, nested]}, cfg.store)
    with pytest.raises(ValueError, match="systemd"):
        schema.normalize(
            {"apps": [{**app, "mode": "systemd", "unit": "test.service"}]}, cfg.store
        )


def request(sid=""):
    headers = [(b"cookie", f"{auth.COOKIE}={sid}".encode())] if sid else []
    return Request(
        {
            "type": "http",
            "method": "GET",
            "scheme": "https",
            "path": "/",
            "headers": headers,
            "server": ("testserver", 443),
            "client": ("testclient", 1234),
        }
    )


def sign_in(sessions, token, role, browser=None):
    response = Response()
    assert sessions.login(browser or request(), response, token) == role
    sid = SimpleCookie(response.headers["set-cookie"])[auth.COOKIE]
    assert sid["secure"] and sid["httponly"] and sid["samesite"] == "strict"
    return request(sid.value)


def test_uninitialized_auth_and_local_password_state(cfg, monkeypatch):
    sessions = auth.Sessions(cfg.store, cfg.current)
    assert not sessions.configured
    with pytest.raises(HTTPException) as blocked:
        sessions.login(request(), Response(), "not-configured")
    assert blocked.value.status_code == 503
    with pytest.raises(ValueError):
        auth.set_password(cfg.store, "short")
    token = "synthetic-local-only"
    auth.set_password(cfg.store, token)
    assert token not in cfg.store.auth.read_text()
    sessions = auth.Sessions(cfg.store, cfg.current)
    assert sessions.configured
    admin = sign_in(sessions, token, "admin")
    assert sessions.admin_only(admin) == "admin"
    actor = sessions.actor(admin)
    assert actor["role"] == "admin" and actor["session"] != admin.cookies[auth.COOKIE]
    sessions.logout(admin, Response())
    assert not sessions.identify(admin)
    monkeypatch.setenv(auth.VIEWER, token)
    with pytest.raises(ValueError):
        auth.Sessions(cfg.store, cfg.current)


def test_viewer_download_switch_session_replacement_and_expiration(cfg, monkeypatch):
    monkeypatch.setenv(auth.ADMIN, "synthetic-admin")
    monkeypatch.setenv(auth.VIEWER, "synthetic-viewer")
    clock = SimpleNamespace(monotonic=lambda: 1)
    monkeypatch.setattr(auth, "time", clock)
    sessions = auth.Sessions(cfg.store, cfg.current)
    with pytest.raises(HTTPException) as anonymous:
        sessions.user(request())
    assert anonymous.value.status_code == 401
    viewer = sign_in(sessions, "synthetic-viewer", "viewer")
    for operation in (sessions.admin_only, sessions.download):
        with pytest.raises(HTTPException) as denied:
            operation(viewer)
        assert denied.value.status_code == 403
    submit(
        cfg,
        "apply",
        kind="settings",
        item={"viewer_download": True, "settings": {"session_minutes": 5}},
    )
    assert sessions.download(viewer) == "viewer"
    admin = sign_in(sessions, "synthetic-admin", "admin", viewer)
    assert not sessions.identify(viewer) and sessions.download(admin) == "admin"
    clock.monotonic = lambda: 302
    assert not sessions.identify(admin)
    monkeypatch.setenv(auth.VIEWER, "synthetic-admin")
    with pytest.raises(ValueError):
        auth.Sessions(cfg.store, cfg.current)
