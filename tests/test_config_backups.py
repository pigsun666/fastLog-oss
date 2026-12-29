"""Console settings snapshots. Use only disposable instances and simulated hosts."""

from __future__ import annotations

import json
from contextlib import closing
from copy import deepcopy
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient
from test_release_flow import HEADERS, OLD, body, post, session, settings, state
from test_release_flow import tokens as tokens

from fastlog import config
from fastlog import config_backups as backups


@pytest.fixture
def client(tmp_path, tokens):
    with closing(session(tmp_path)) as c:
        post(c, "login", token=tokens[0])
        yield c


def call(c, action, code=200, **data):
    rev = data.pop("rev", c.app.state.cfg.rev())
    return post(c, "config-backups", code, rev=rev, action=action, **data)


def items(c):
    return body(c.get("/api/config-backups"))["items"]


def folder(c):
    return c.app.state.cfg.store.data / "config-backups"


def create(c):
    assert call(c, "create") == {"ok": True}
    return items(c)[0]["id"]


def restore(c, plan, code=200):
    return call(c, "restore", code, plan=plan["plan"], confirm="恢复配置")


def cleanup(c, plan, code=200):
    return call(c, "cleanup", code, plan=plan["plan"], confirm="清理备份")


def changed(c):
    key = create(c)
    settings(c, monitor=False)
    return key


def test_roundtrip_retains_an_escape_route_and_invalidates_old_revision(client, tokens):
    cfg = client.app.state.cfg
    assert state(client)["backupCenter"] and items(client) == []
    assert not folder(client).exists()
    old = cfg.rev()
    key = create(client)
    assert cfg.rev() == old and items(client)[0]["same"]
    call(client, "preview", 400, id=key)
    settings(client, manual=True, settings={"port": 18443})
    post(client, "policy", rev=cfg.rev(), checks=4, interval=3)
    changed_doc = deepcopy(cfg.doc)
    plan = call(client, "preview", id=key)
    assert "关闭独立启停" in plan["changes"] and "18443" in plan["diff"]
    assert any("重启" in w for w in plan["warnings"])
    assert cfg.doc == changed_doc and len(items(client)) == 1
    call(client, "restore", 400, plan=plan["plan"], confirm="no")
    assert restore(client, plan) == {"ok": True}
    result = state(client)
    assert not result["manual"] and not result["restart"]
    assert result["audit"][0]["restoredFrom"] == key
    assert result["policy"] == {"checks": 4, "interval": 3}
    assert (
        cfg.store.config.read_bytes() == cfg.store.active.read_bytes() == cfg.accepted
    )
    assert config.Config(cfg.store).doc == cfg.doc
    automatic, manual = items(client)
    assert automatic["reason"] == "恢复前自动备份" and manual["id"] == key
    assert manual["reason"] == "手动备份" and manual["same"] and not automatic["same"]
    restore(client, plan, 409)
    restore(client, call(client, "preview", id=automatic["id"]))
    assert cfg.doc == changed_doc
    for path in folder(client).iterdir():
        raw = path.read_text(encoding="utf-8")
        assert all(t not in raw for t in tokens)
        assert "onboarding" not in raw and "health-policy" not in raw


def test_restore_does_not_revive_old_confirmation_or_lose_new_draft(client):
    initial = state(client)["rev"]
    key = changed(client)
    review = call(client, "preview", id=key)
    post(
        client, "config", action="draft", rev=state(client)["rev"], item={"id": "demo"}
    )
    restore(client, review, 409)
    call(client, "preview", 400, id=key)
    assert state(client)["draft"]["id"] == "demo"
    post(client, "config", action="discard", rev=state(client)["rev"])
    restore(client, call(client, "preview", id=key))
    assert state(client)["rev"] != initial


def test_only_admin_and_same_reviewing_session(client, tokens):
    key = changed(client)
    review = call(client, "preview", id=key)
    with closing(TestClient(client.app, headers=HEADERS)) as other:
        for token, status in ((None, 401), (tokens[1], 403)):
            if token:
                post(other, "login", token=token)
            body(other.get("/api/config-backups"), status)
            for action in (
                "create",
                "preview",
                "restore",
                "cleanup_preview",
                "cleanup",
            ):
                call(other, action, status)
        assert "backupCenter" not in state(other)
        post(other, "login", token=tokens[0])
        restore(other, review, 409)
    cleanup(client, review, 409)
    restore(client, review)
    assert len(items(client)) == 2


def test_preview_is_offline_and_only_confirmation_checks_resources(
    client, tmp_path, monkeypatch
):
    cfg = client.app.state.cfg
    key = create(client)
    host = {
        "id": "demo",
        "name": "演练主机",
        "ip": "remote.invalid",
        "known_hosts": str(tmp_path.resolve() / "PRIVATE_HOSTS"),
        "accounts": ["person"],
        "credentials": {
            "person": {"username": "demo", "password_env": "FASTLOG_OSS_SSH_PRIVATE"}
        },
    }
    seen = []
    monkeypatch.setattr(config.hosts, "test", lambda h: seen.append(h["id"]) or [])
    post(
        client,
        "config",
        action="apply",
        rev=cfg.rev(),
        kind="hosts",
        item=host,
        creating=True,
    )
    remote = create(client)
    assert items(client)[0]["counts"]["hosts"] == 1
    restore(client, call(client, "preview", id=key))
    seen.clear()
    preview = call(client, "preview", id=remote)
    assert "PRIVATE" not in repr(preview) and "PRIVATE" not in repr(items(client))
    assert any("演练主机" in row for row in preview["changes"])
    assert not seen
    restore(client, preview)
    assert seen == ["demo"] and cfg.doc["hosts"][0]["id"] == "demo"


def test_busy_pending_missing_target_and_stale_revision_block_changes(client):
    cfg = client.app.state.cfg
    call(client, "preview", 400, id="../config")
    call(client, "create", 400, path="/not/accepted")
    call(client, "create", 409, rev="stale")
    cfg.busy = "in progress"
    call(client, "create", 409)
    cfg.busy = ""
    cfg.store.config.write_bytes(cfg.accepted + b"\n")
    call(client, "create", 409)
    cfg.store.config.write_bytes(cfg.accepted)
    cfg.store.active.write_bytes(cfg.accepted + b"\n")
    call(client, "create", 409)
    assert items(client) == []


@pytest.mark.parametrize(
    "interruption", ["config", "changed_file", "session", "guard", "timeout"]
)
def test_recheck_after_external_checks(client, monkeypatch, interruption):
    key = changed(client)
    cfg = client.app.state.cfg
    review = call(client, "preview", id=key)
    original = cfg.inspect

    def deny(_):
        raise ValueError("受管记录不允许修改")

    def interrupted(new, operation):
        result = original(new, operation)
        if interruption == "config":
            cfg.store.config.write_bytes(cfg.accepted + b"\n")
        if interruption == "changed_file":
            (folder(client) / (key + ".json")).write_bytes(b"damaged")
        if interruption == "session":
            client.app.state.sessions.items.clear()
        if interruption == "guard":
            monkeypatch.setattr(cfg, "guard", deny)
        if interruption == "timeout":
            monkeypatch.setattr(
                backups, "time", SimpleNamespace(time=lambda: review["expires"])
            )
        return result

    monkeypatch.setattr(cfg, "inspect", interrupted)
    expected = {"session": 401, "config": 409, "timeout": 409}.get(interruption, 400)
    restore(client, review, expected)
    assert not cfg.doc["monitor"] and cfg.store.active.read_bytes() == cfg.accepted
    assert len(list(folder(client).glob("*.json"))) == 1


@pytest.mark.parametrize("fail", ["backup", "snapshot"])
def test_failed_writes_leave_original_config_and_audit_intact(
    client, monkeypatch, fail
):
    key = changed(client)
    cfg = client.app.state.cfg
    before = state(client)
    review = call(client, "preview", id=key)
    original = config.atomic

    def blocked(path, data):
        if path.parent == folder(client) or path == cfg.store.active:
            raise OSError("storage full")
        original(path, data)

    monkeypatch.setattr(backups if fail == "backup" else config, "atomic", blocked)
    restore(client, review, 400)
    assert state(client)["audit"] == before["audit"]
    assert (
        cfg.store.active.read_bytes() == cfg.store.config.read_bytes() == cfg.accepted
    )
    assert cfg.rev() == before["rev"] and not cfg.doc["monitor"]
    assert len(items(client)) == (1 if fail == "backup" else 2)


def test_retention_keeps_latest_valid_and_referenced_and_skips_bad_files(
    client, monkeypatch
):
    settings(client, settings={"keep": 1, "backup_days": 1})
    monkeypatch.setattr(backups, "now", lambda: OLD)
    held, expired, keep1, keep2, bad = [create(client) for _ in range(5)]
    path = folder(client) / (bad + ".json")
    row = json.loads(path.read_bytes())
    row["configuration"]["feature"] = True
    path.write_text(json.dumps(row), encoding="utf-8")
    settings(client, monitor=False)
    listing = items(client)
    assert not listing[0]["valid"] and listing[0]["protected"]
    call(client, "preview", 400, id=bad)
    initial = call(client, "cleanup_preview")
    assert {r["id"] for r in initial["items"]} == {expired, held}
    call(client, "preview", id=held)
    cleanup(client, initial, 409)
    preview = call(client, "cleanup_preview")
    assert [r["id"] for r in preview["items"]] == [expired]
    call(client, "cleanup", 400, plan=preview["plan"], confirm="no")
    assert cleanup(client, preview) == {"count": 1}
    cleanup(client, preview, 409)
    assert [r["id"] for r in items(client)] == [bad, keep2, keep1, held]
    assert path.exists()


def test_cleanup_requires_an_unchanged_review_and_respects_age(client, monkeypatch):
    for _ in range(3):
        create(client)
    assert call(client, "cleanup_preview")["items"] == []
    clock = backups.time.time() + 8 * 86400
    monkeypatch.setattr(backups, "time", SimpleNamespace(time=lambda: clock))
    plan = call(client, "cleanup_preview")
    assert len(plan["items"]) == 1
    create(client)
    cleanup(client, plan, 409)
    plan = call(client, "cleanup_preview")
    clock += 601
    cleanup(client, plan, 409)
    assert len(items(client)) == 4


def test_never_follow_a_link_or_remove_foreign_files(client, tmp_path):
    key = create(client)
    name = folder(client) / (key + ".json")
    external = tmp_path / "outside"
    name.rename(external)
    try:
        name.symlink_to(external)
    except OSError:
        pytest.skip("Symlink creation unavailable")
    other = folder(client) / "unowned.json"
    other.write_text("{}")
    assert not items(client)[0]["valid"]
    call(client, "preview", 400, id=key)
    cleanup(client, call(client, "cleanup_preview"))
    assert external.exists() and other.exists() and name.is_symlink()


def test_restore_respects_pending_release_and_restores_links_without_publishing(
    client, monkeypatch
):
    monkeypatch.setattr(config.public_url, "resolve", lambda *_: None)
    cfg = client.app.state.cfg
    empty = create(client)
    host = cfg.current()["hosts"][0]["id"]
    post(
        client,
        "config",
        action="apply",
        rev=cfg.rev(),
        kind="apps",
        creating=True,
        item={"id": "app", "name": "演练应用", "mode": "none", "host": host},
    )
    post(
        client,
        "config",
        action="apply",
        rev=cfg.rev(),
        kind="monitors",
        creating=True,
        item={
            "id": "monitor",
            "name": "演练监控",
            "appId": "app",
            "probe": "url",
            "url": "https://example.test/status",
            "enabled": False,
        },
    )
    review = call(client, "preview", id=empty)
    assert any("演练监控" in row for row in review["changes"])
    queue = client.app.state.releases
    queue.tasks["simulated"] = dict(
        recovery="manual", app="app", hostId=host, name="演练应用"
    )
    restore(client, review, 400)
    assert cfg.doc["apps"][0]["id"] == "app"
    queue.tasks.clear()
    restore(client, call(client, "preview", id=empty))
    assert not cfg.doc["apps"] and not cfg.doc["monitors"]
    automatic = items(client)[0]
    assert automatic["counts"] == dict(apps=1, hosts=0, sources=0, monitors=1)
    restore(client, call(client, "preview", id=automatic["id"]))
    assert cfg.doc["monitors"][0]["appId"] == cfg.doc["apps"][0]["id"]
    assert not queue.tasks


def test_schema_upgrade_keeps_old_backup_but_blocks_in_place_downgrade(client):
    key = create(client)
    cfg = client.app.state.cfg
    post(
        client,
        "config",
        action="apply",
        rev=cfg.rev(),
        kind="settings",
        upgrade=True,
        item={"settings": {"docker": True}},
    )
    assert cfg.doc["schema_version"] == 2
    row = items(client)[0]
    assert not row["valid"] and row["protected"] and "版本" in row["why"]
    call(client, "preview", 400, id=key)
    assert (folder(client) / (key + ".json")).exists()


def test_backup_folder_rejects_linked_directory(client, tmp_path):
    destination = tmp_path / "elsewhere"
    destination.mkdir()
    try:
        folder(client).symlink_to(destination, target_is_directory=True)
    except OSError:
        pytest.skip("Symlink creation unavailable")
    body(client.get("/api/config-backups"), 400)
    call(client, "create", 400)
    assert list(destination.iterdir()) == []
