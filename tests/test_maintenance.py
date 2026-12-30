"""Offline instance maintenance. All state and credentials are disposable."""

import io
import json
import os
import socket
import subprocess
import sys
import zipfile
from pathlib import Path

import pytest
from fastapi import UploadFile

from fastlog import auth, config, config_backups, maintenance, storage
from fastlog.alerts import Ledger, Rules
from fastlog.packages import Packages

ERRORS = (ValueError, OSError, RuntimeError)


@pytest.fixture(autouse=True)
def isolated(monkeypatch, tmp_path):
    def no_network(*args, **kwargs):
        pytest.fail("offline maintenance attempted to contact a service")

    for name in list(os.environ):
        if name.startswith("FASTLOG_OSS_"):
            monkeypatch.delenv(name)
    monkeypatch.setenv("FASTLOG_OSS_HOME", str(tmp_path / "unused"))
    monkeypatch.setenv(auth.ADMIN, "local-only-test-account")
    monkeypatch.setattr(socket, "create_connection", no_network)
    monkeypatch.setattr(socket, "getaddrinfo", no_network)


@pytest.fixture
def source(tmp_path):
    home = (tmp_path / "旧实例 01").resolve()
    store = storage.Storage(home)
    with store.exclusive():
        config.Config(store, sample=True)
    return store


def contents(root):
    """Capture bytes and empty directories, excluding the transient OS lock."""
    return {
        path.relative_to(root): None if path.is_dir() else path.read_bytes()
        for path in root.rglob("*")
        if path != root / ".running"
    }


def cli(*args):
    return subprocess.run(
        [sys.executable, "-B", "-m", "fastlog", *map(str, args)],
        cwd=storage.ROOT,
        capture_output=True,
        encoding="utf-8",
        timeout=45,
    )


@pytest.mark.parametrize("schema_version", [1, 2, 3])
def test_side_by_side_upgrade_recovery_and_relocated_sample(
    source, tmp_path, schema_version
):
    backup, new = tmp_path / "升级前 副本", tmp_path / "新实例"
    doc = config.load(source.active.read_bytes())
    doc["schema_version"] = schema_version
    external = (tmp_path / "独立业务日志").resolve()
    external.mkdir()
    (external / "orders.log").write_bytes(b"external-only")
    doc["sources"].append(
        dict(doc["sources"][0], id="orders", name="业务日志", path=str(external))
    )
    for path in (source.config, source.active):
        storage.atomic(path, config.dump(doc))
    cfg = config.Config(source)
    config_backups._save(cfg, config_backups.MANUAL)
    storage.write_json(cfg.draft, {"id": "draft-app"})
    ledger = Ledger(settings=Rules(enabled=True, failures=4))
    storage.write_json(source.data / "alerts.json", ledger.model_dump())
    (source.home / "logs" / "空 文件夹").mkdir()
    before = contents(source.home)

    assert isinstance(maintenance.doctor(source.home), dict)
    assert isinstance(maintenance.upgrade(source.home, backup, new), dict)
    assert contents(source.home) == before
    assert contents(backup / "instance") == before
    assert not (backup / "instance" / ".running").exists()
    saved = contents(backup)
    assert isinstance(maintenance.verify(backup), dict)

    # Subsequent edits to the upgrade copy must not change the recovery point.
    restored = tmp_path / "恢复 副本"
    new_log = new / "sample-logs" / "application.log"
    original_log = before[Path("sample-logs/application.log")]
    assert new_log.read_bytes() == original_log
    new_log.write_bytes(b"post-upgrade")
    assert isinstance(maintenance.restore(backup, restored), dict)
    assert (restored / "sample-logs" / "application.log").read_bytes() == original_log
    assert new_log.read_bytes() == b"post-upgrade"
    assert contents(backup) == saved and contents(source.home) == before

    for home in (new, restored):
        assert (home / storage.MARK).is_file()
        assert (home / "logs" / "空 文件夹").is_dir()
        store = storage.Storage(home)
        loaded = config.Config(store)
        assert loaded.doc["schema_version"] == schema_version
        assert not loaded.pending()
        assert Path(loaded.doc["sources"][0]["path"]) == store.home / "sample-logs"
        assert Path(loaded.doc["sources"][1]["path"]) == external
        assert loaded.draft.read_bytes() == cfg.draft.read_bytes()
        assert storage.read_json(store.data / "alerts.json") == ledger.model_dump()
        archived = next((store.data / "config-backups").glob("*.json"))
        _, history = config_backups._read(loaded, archived.stem)
        assert Path(history["sources"][0]["path"]) == store.home / "sample-logs"
        assert Path(history["sources"][1]["path"]) == external
    assert (external / "orders.log").read_bytes() == b"external-only"


def test_local_login_and_pre_migration_package_copies_are_independent(
    source, tmp_path, monkeypatch
):
    monkeypatch.delenv(auth.ADMIN)
    token = "temporary-local-maintenance"
    auth.set_password(source, token)
    cfg = config.Config(source)
    archive = io.BytesIO()
    with zipfile.ZipFile(archive, "w") as z:
        z.writestr("index.html", "订单首页")
    archive.seek(0)
    app = dict(
        id="shop",
        mode="site",
        filename="shop.zip",
        matched="exact",
        ext="zip",
        rootMode="auto",
    )
    packages = Packages(source)
    item = packages.upload(
        app, UploadFile(archive, filename="shop.zip"), 1024 * 1024, {"role": "admin"}
    )
    package = packages.path(item)
    legacy = cfg.snapshot_v1()
    backup, restored = tmp_path / "snapshot", tmp_path / "restored"
    assert isinstance(maintenance.snapshot(source.home, backup), dict)
    maintenance.restore(backup, restored)
    store = storage.Storage(restored)
    sessions = auth.Sessions(store, config.Config(store).current)
    assert sessions.matches_admin(token)
    current = Packages(store).path(item)
    assert current.read_bytes() == archive.getvalue()
    assert not current.samefile(package)
    assert (restored / legacy.name / "COMPLETE").is_file()
    assert (
        restored / legacy.name / package.relative_to(source.home)
    ).read_bytes() == archive.getvalue()
    assert token not in (backup / "manifest.json").read_text(encoding="utf-8")


@pytest.mark.parametrize(
    "change",
    [
        "missing",
        "wrong-marker",
        "missing-active",
        "pending",
        "future-schema",
        "running",
    ],
)
def test_refuse_unsafe_source_without_initializing_or_overwriting(
    source, tmp_path, change
):
    if change == "missing":
        (source.home / storage.MARK).unlink()
    elif change == "wrong-marker":
        (source.home / storage.MARK).write_bytes(b"unrelated")
    elif change == "missing-active":
        source.active.unlink()
    elif change == "pending":
        source.config.write_bytes(source.config.read_bytes() + b"\n# not confirmed\n")
    elif change == "future-schema":
        for path in (source.active, source.config):
            path.write_bytes(b"schema_version: 99\n")
    elif change == "running":
        ident = storage.uid()
        storage.write_json(
            source.tasks / (ident + ".json"), dict(id=ident, status="running")
        )
    before = contents(source.home)
    backup, new = tmp_path / "backup", tmp_path / "new"
    with pytest.raises(ERRORS):
        maintenance.upgrade(source.home, backup, new)
    assert not new.exists()
    assert contents(source.home) == before


def test_typo_does_not_create_empty_instance(tmp_path):
    home = tmp_path / "typo"
    with pytest.raises(ERRORS):
        maintenance.doctor(home)
    with pytest.raises(ERRORS):
        maintenance.snapshot(home, tmp_path / "bad-copy")
    assert not home.exists()


@pytest.mark.parametrize("change", ["extra", "missing", "same-size", "manifest"])
def test_reject_changed_snapshot_before_installing(source, tmp_path, change):
    backup = tmp_path / "backup"
    maintenance.snapshot(source.home, backup)
    payload = backup / "instance" / "sample-logs" / "application.log"
    if change == "extra":
        (backup / "instance" / "data" / "unexpected").write_bytes(b"extra")
    elif change == "missing":
        payload.unlink()
    elif change == "same-size":
        payload.write_bytes(b"!" + payload.read_bytes()[1:])
    else:
        (backup / "manifest.json").write_bytes(b"{")
    destination = tmp_path / "new"
    with pytest.raises(ERRORS):
        maintenance.verify(backup)
    with pytest.raises(ERRORS):
        maintenance.restore(backup, destination)
    assert not destination.exists()


def test_no_existing_or_nested_destination(source, tmp_path):
    before = contents(source.home)
    existing = tmp_path / "existing"
    existing.mkdir()
    for path in (existing, source.home, source.data / "nested"):
        with pytest.raises(ERRORS):
            maintenance.snapshot(source.home, path)
    backup = tmp_path / "backup"
    maintenance.snapshot(source.home, backup)
    (existing / "keep").write_bytes(b"never overwrite")
    saved = contents(backup)
    for path in (existing, source.home, backup / "nested"):
        with pytest.raises(ERRORS):
            maintenance.restore(backup, path)
    assert (existing / "keep").read_bytes() == b"never overwrite"
    assert contents(backup) == saved and contents(source.home) == before


def test_snapshot_refuses_links_outside_instance(source, tmp_path):
    foreign = tmp_path / "foreign"
    foreign.write_bytes(b"unrelated")
    try:
        (source.data / "link").symlink_to(foreign)
    except OSError:
        pytest.skip("creating links is not supported by this account")
    backup = tmp_path / "backup"
    with pytest.raises(ERRORS):
        maintenance.snapshot(source.home, backup)
    assert not backup.exists() and foreign.read_bytes() == b"unrelated"


def test_cli_honors_process_lock_and_explicit_paths(source, tmp_path):
    backup, upgraded, restored = tmp_path / "备份", tmp_path / "升级", tmp_path / "还原"
    with source.exclusive():
        busy = cli("snapshot", backup, "--home", source.home)
        assert busy.returncode != 0 and not backup.exists()
        assert "Traceback" not in busy.stderr
    report = cli("doctor", "--home", source.home, "--json")
    assert report.returncode == 0, report.stderr
    assert isinstance(json.loads(report.stdout), dict)
    assert os.environ[auth.ADMIN] not in report.stdout
    for args in (
        ("upgrade", "--home", source.home, "--backup", backup, "--to", upgraded),
        ("verify", backup),
        ("restore", backup, "--to", restored),
    ):
        result = cli(*args)
        assert result.returncode == 0, result.stderr
        assert os.environ[auth.ADMIN] not in result.stdout + result.stderr
    assert not (tmp_path / "unused").exists()
    assert (upgraded / storage.MARK).is_file() and (restored / storage.MARK).is_file()
