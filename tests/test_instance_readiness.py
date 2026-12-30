"""Instance maintenance is offline. The web console can only display readiness."""

import pytest
from test_release_flow import body, post, session
from test_release_flow import tokens as tokens

from fastlog import config, maintenance, storage


def test_live_status_never_copies_or_writes(tmp_path, tokens):
    with session(tmp_path) as c:
        app = c.app.state
        store = app.cfg.store
        for token, expected in [(None, 401), (tokens[1], 403)]:
            if token:
                post(c, "login", token=token)
            body(c.get("/api/maintenance"), expected)
        post(c, "login", token=tokens[0])
        before = app.cfg.rev()
        names = set(tmp_path.rglob("*"))
        result = body(c.get("/api/maintenance"))
        assert result["platform"] == storage.platform()
        assert result["schema"] == 1 and result["version"] == "1.0.0"
        assert result["home"] == str(store.home)
        assert not any(token in str(result) for token in tokens)
        post(c, "maintenance", 405, action="restore")
        assert app.cfg.rev() == before
        assert set(tmp_path.rglob("*")) == names
        app.cfg.busy = "in-flight"
        store.config.write_bytes(store.config.read_bytes() + b"\n# pending\n")
        status = body(c.get("/api/maintenance"))
        issues = {check["title"] for check in status["checks"] if not check["ok"]}
        assert {"控制台设置", "发布和接入"} <= issues


@pytest.fixture
def instance(tmp_path):
    store = storage.Storage(tmp_path.resolve() / "old")
    with store.exclusive():
        config.Config(store, sample=True)
    return store


@pytest.mark.parametrize("case", ["waiting", "manual", "sending", "busy"])
def test_incomplete_operations_block_upgrade(instance, tmp_path, case):
    data = instance.data
    key = storage.uid()
    if case == "waiting":
        storage.write_json(
            data / "batches" / f"{key}.json", dict(id=key, status="waiting")
        )
    if case == "manual":
        storage.write_json(
            instance.tasks / f"{key}.json",
            dict(id=key, status="failed", recovery="manual"),
        )
    if case == "sending":
        storage.write_json(
            data / "alerts.json",
            dict(
                deliveries=[
                    dict(
                        id=key,
                        incident="",
                        key="",
                        channel="webhook",
                        event="test",
                        at=storage.now(),
                        status="sending",
                        title="测试消息",
                        message="本地演练",
                        detail="",
                    )
                ]
            ),
        )
    if case == "busy":
        storage.write_json(
            data / "adoptions" / f"{key}.json",
            dict(id=key, spec=dict(id=key), revision=key, busy="trial"),
        )
    with pytest.raises(ValueError):
        maintenance.upgrade(instance.home, tmp_path / "snap", tmp_path / "other")
    assert not (tmp_path / "snap").exists()
    assert not (tmp_path / "other").exists()


def test_prevent_using_an_archive_as_live_home(instance, tmp_path):
    folder = tmp_path / "offline"
    maintenance.snapshot(instance.home, folder)
    with pytest.raises(ValueError):
        storage.Storage(folder / "instance")
    with pytest.raises(ValueError):
        maintenance.doctor(folder / "instance")
    with pytest.raises(ValueError):
        maintenance.restore(folder, instance.home / "data" / "mistake")
    maintenance.verify(folder)


def test_recovery_copy_error_keeps_verified_backup_and_no_broken_target(
    instance, tmp_path, monkeypatch
):
    backup, target = tmp_path / "backup", tmp_path / "target"
    original = instance.active.read_bytes()

    def fail(*_):
        raise OSError("simulated file system error")

    monkeypatch.setattr(maintenance, "_rebase_samples", fail)
    with pytest.raises(ValueError, match="保留完整备份"):
        maintenance.upgrade(instance.home, backup, target)
    assert instance.active.read_bytes() == original
    assert maintenance.verify(backup)["schema"] == 1
    assert not target.exists() and not list(tmp_path.glob(".fastlog-prepare-*"))


def test_future_platform_and_tampered_manifest_do_not_publish(
    instance, tmp_path, monkeypatch
):
    backup = tmp_path / "backup"
    maintenance.snapshot(instance.home, backup)
    with monkeypatch.context() as patch:
        patch.setattr(maintenance, "platform", lambda: "other")
        with pytest.raises(ValueError, match="平台"):
            maintenance.restore(backup, tmp_path / "other")
    meta = backup / "manifest.json"
    row = storage.read_json(meta)
    row["origin"] = "changed"
    storage.write_json(meta, row)
    with pytest.raises(ValueError, match="清单"):
        maintenance.verify(backup)


def test_reject_output_in_managed_log_directory(instance, tmp_path):
    external = tmp_path.resolve() / "external"
    external.mkdir()
    doc = config.load(instance.active.read_bytes())
    doc["sources"][0]["path"] = str(external)
    for file in (instance.active, instance.config):
        file.write_bytes(config.dump(doc))
    with pytest.raises(ValueError):
        maintenance.snapshot(instance.home, external / "backup")
    assert not list(external.iterdir())


@pytest.mark.parametrize(
    ("file", "content"),
    [
        ("config/history/broken.json", b"{"),
        ("config/.draft.json", b"{}"),
        ("data/batches/invalid.json", b'{"id":"invalid","status":"completed"}'),
    ],
)
def test_unreadable_records_block_copy(instance, tmp_path, file, content):
    path = instance.home / file
    storage.atomic(path, content)
    with pytest.raises(ValueError):
        maintenance.upgrade(instance.home, tmp_path / "copy", tmp_path / "new")
    assert path.read_bytes() == content
    assert not (tmp_path / "copy").exists()
    assert not (tmp_path / "new").exists()


def test_backup_cannot_be_used_as_a_live_home(instance, tmp_path):
    backup = tmp_path / "backup"
    maintenance.snapshot(instance.home, backup)
    for target in (backup / "instance", backup / "instance" / "sub", backup / "new"):
        with pytest.raises(ValueError, match="备份"):
            storage.Storage(target)
    assert maintenance.verify(backup)["schema"] == 1
