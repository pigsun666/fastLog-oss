"""Exercise file snapshots and recovery against a real, disposable site only."""

from __future__ import annotations

import base64
import os
from contextlib import closing
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from test_release_flow import (
    HEADERS,
    configure_site,
    execute,
    finish,
    post,
    preview,
    session,
    settings,
    state,
    tasks,
    upload,
)
from test_release_flow import client as client
from test_release_flow import tokens as tokens

from fastlog import monitor


def tree(path):
    return {
        p.relative_to(path).as_posix(): p.read_bytes() if p.is_file() else None
        for p in path.rglob("*")
    }


def deploy(client, tmp_path):
    live = configure_site(client, tmp_path, keep=True)
    pkg = upload(client, "1.0.0")
    files = {"env.js": base64.b64encode(b"first settings").decode()}
    first = finish(client, execute(client, preview(client, pkg, files=files)))
    assert not first["canRestore"] and not first["backup"]
    (live / "empty").mkdir()
    (live / "archive").mkdir()
    (live / "archive" / "old.txt").write_bytes(b"old")
    return live


def snapshot(client):
    return post(client, "preview", app="portal", action="snapshot")


def restore(client, task):
    return post(client, "preview", app="portal", backup=task["id"])


def refused(client, endpoint, **data):
    # Missing or mismatched input and stale confirmations must fail before a job.
    response = client.post("/api/" + endpoint, json=data)
    assert response.status_code in (400, 409), response.text
    assert response.json()["detail"]


def test_manual_copy_needs_confirmation_and_preserves_running_version(
    client, tmp_path, monkeypatch
):
    live = deploy(client, tmp_path)
    original = tree(live)
    before = tasks(client)
    current = state(client)["apps"][0]["current"]
    assert current == "1.0.0"

    def no_probe(*args, **kwargs):
        pytest.fail("Taking a copy must not run a service check")

    monkeypatch.setattr(monitor, "verify", no_probe)
    plan = snapshot(client)
    assert plan["id"] and plan["target"] == str(live)
    execute(client, plan, 400, confirm="wrong")
    assert tasks(client) == before and list(live.parent.iterdir()) == [live]

    task = finish(client, execute(client, plan))
    assert task["action"] == "snapshot" and task["canRestore"]
    assert task["backupSha"] and not task["package"]
    assert Path(task["backup"]) == live.with_name("portal.backup-" + task["id"])
    assert tree(Path(task["backup"])) == tree(live) == original
    assert state(client)["apps"][0]["current"] == current
    assert execute(client, plan)["id"] == task["id"]
    assert len(tasks(client)) == len(before) + 1
    (live / "env.js").write_bytes(b"later")
    assert tree(Path(task["backup"])) == original


def test_publish_restore_and_undo_are_independent_complete_copies(client, tmp_path):
    live = deploy(client, tmp_path)
    before = tree(live)
    pkg = upload(client, "2.0.0", entries={"index.html": "two", "new.css": "new"})
    published = finish(client, execute(client, preview(client, pkg)))
    assert published["canRestore"] and published["backupSha"]
    source = Path(published["backup"])
    assert tree(source) == before
    (live / "env.js").write_bytes(b"second settings")
    after = tree(live)
    unchanged = tree(live.parent)
    review = restore(client, published)
    assert review["version"] == "1.0.0"
    changes = review["changes"]
    assert "env.js" in changes["samples"]["replaced"]
    assert "new.css" in changes["samples"]["removed"]
    assert "archive/old.txt" in changes["samples"]["added"]
    assert not changes["preserved"]
    execute(client, review, 400, confirm="")
    assert tree(live.parent) == unchanged and len(tasks(client)) == 2

    first = finish(client, execute(client, review))
    assert first["action"] == "restore" and first["sourceTask"] == published["id"]
    assert state(client)["apps"][0]["current"] == "1.0.0"
    assert tree(live) == tree(source) == before
    assert first["canRestore"] and tree(Path(first["backup"])) == after

    undo = finish(client, execute(client, restore(client, first)))
    assert undo["sourceTask"] == first["id"] and undo["canRestore"]
    assert tree(live) == tree(Path(first["backup"])) == after
    assert state(client)["apps"][0]["current"] == "2.0.0"
    assert tree(Path(undo["backup"])) == tree(source) == before


def test_empty_first_site_cannot_create_a_snapshot(client, tmp_path):
    live = configure_site(client, tmp_path)
    refused(client, "preview", app="portal", action="snapshot")
    assert not tasks(client) and not list(live.parent.iterdir())


@pytest.mark.parametrize("field", ["address", "hostId"])
def test_old_host_cannot_supply_a_backup_for_the_same_path(client, tmp_path, field):
    live = deploy(client, tmp_path)
    saved = finish(client, execute(client, snapshot(client)))
    before = tree(live.parent)
    queue = client.app.state.releases
    queue.tasks[saved["id"]][field] = "another-host"
    assert not tasks(client)[0]["canRestore"]
    refused(client, "preview", app="portal", backup=saved["id"])
    assert tree(live.parent) == before and len(tasks(client)) == 2


@pytest.mark.parametrize("change", ["tamper", "missing", "live", "expired"])
def test_recheck_source_and_live_target_after_preview(client, tmp_path, change):
    live = deploy(client, tmp_path)
    saved = finish(client, execute(client, snapshot(client)))
    source = Path(saved["backup"])
    (live / "index.html").write_bytes(b"later")
    plan = restore(client, saved)
    if change == "missing":
        source.rename(source.with_name("moved"))
    elif change == "tamper":
        (source / "archive" / "old.txt").write_bytes(b"bad")
    elif change == "live":
        (live / "index.html").write_bytes(b"another update")
    else:
        client.app.state.releases.plans[plan["id"]]["expires"] = 0
    before = tree(live.parent)
    refused(client, "execute", plan=plan["id"], confirm="portal")
    if change in ("tamper", "missing"):
        refused(client, "preview", app="portal", backup=saved["id"])
    assert tree(live.parent) == before and len(tasks(client)) == 2


@pytest.mark.skipif(os.name == "nt", reason="Creating symlinks requires privileges")
def test_no_links_in_snapshot_or_restored_tree(client, tmp_path):
    live = deploy(client, tmp_path)
    saved = finish(client, execute(client, snapshot(client)))
    outside = tmp_path / "unrelated"
    outside.write_bytes(b"unrelated")
    (Path(saved["backup"]) / "link.txt").symlink_to(outside)
    refused(client, "preview", app="portal", backup=saved["id"])
    (live / "link.txt").symlink_to(outside)
    refused(client, "preview", app="portal", action="snapshot")
    assert outside.read_bytes() == b"unrelated" and len(tasks(client)) == 2


def test_both_actions_are_session_bound_and_require_publish_permission(
    client, tmp_path, tokens
):
    live = deploy(client, tmp_path)
    saved = finish(client, execute(client, snapshot(client)))
    (live / "index.html").write_bytes(b"later")
    before = tree(live.parent)
    plans = [snapshot(client), restore(client, saved)]
    selectors = [{"action": "snapshot"}, {"backup": saved["id"]}]
    with closing(TestClient(client.app, headers=HEADERS)) as other:
        post(other, "login", token=tokens[1])
        for selector, plan in zip(selectors, plans):
            post(other, "preview", 403, app="portal", **selector)
            execute(other, plan, 403)
        post(other, "login", token=tokens[0])
        for plan in plans:
            execute(other, plan, 409)
    settings(client, feature=False)
    for selector, plan in zip(selectors, plans):
        post(client, "preview", 403, app="portal", **selector)
        execute(client, plan, 409)
    settings(client, feature=True)
    item = client.app.state.cfg.doc["apps"][0]
    post(
        client,
        "config",
        action="apply",
        kind="apps",
        item={**item, "publish": False},
        rev=state(client)["rev"],
    )
    for selector in selectors:
        post(client, "preview", 403, app="portal", **selector)
    assert tree(live.parent) == before and len(tasks(client)) == 2


def test_restore_verification_failure_rolls_back_and_keeps_source(
    client, tmp_path, monkeypatch
):
    live = deploy(client, tmp_path)
    original = tree(live)
    saved = finish(client, execute(client, snapshot(client)))
    (live / "index.html").write_bytes(b"later")
    updated = tree(live)
    checked = []

    def fail_once(*args):
        checked.append(tree(live))
        if len(checked) == 1:
            raise RuntimeError("模拟恢复后的检查失败")
        return "已复核原站点"

    monkeypatch.setattr(monitor, "verify", fail_once)
    failed = finish(client, execute(client, restore(client, saved)), "failed")
    assert failed["recovery"] == "restored" and checked == [original, updated]
    assert tree(live) == updated and tree(Path(saved["backup"])) == original
    assert not state(client)["apps"][0]["needs"]
    assert restore(client, saved)["id"]


def test_snapshot_outlives_restart_but_confirmation_does_not(tmp_path, tokens):
    with session(tmp_path) as first:
        post(first, "login", token=tokens[0])
        if state(first)["runtime"] == "docker":
            pytest.skip("Local sites require a native host")
        live = deploy(first, tmp_path)
        expected = tree(live)
        saved = finish(first, execute(first, snapshot(first)))
        (live / "index.html").write_bytes(b"later")
        stale = restore(first, saved)

    with session(tmp_path) as restarted:
        post(restarted, "login", token=tokens[0])
        recorded = tasks(restarted)[0]
        assert recorded["id"] == saved["id"] and recorded["canRestore"]
        execute(restarted, stale, 409)
        assert (live / "index.html").read_bytes() == b"later"
        done = finish(restarted, execute(restarted, restore(restarted, recorded)))
        assert done["sourceTask"] == saved["id"] and tree(live) == expected


def test_rebuild_missing_registered_site_only_when_still_absent(client, tmp_path):
    live = deploy(client, tmp_path)
    saved = finish(client, execute(client, snapshot(client)))
    before = tree(live)
    live.rename(live.with_name("offline"))
    plan = restore(client, saved)
    assert plan["first"] and any("不存在" in w for w in plan["warnings"])
    assert not live.exists()
    live.mkdir()
    (live / "unrelated").write_text("new content")
    refused(client, "execute", plan=plan["id"], confirm="portal")
    assert (live / "unrelated").read_text() == "new content"
    live.rename(live.with_name("other"))
    done = finish(client, execute(client, restore(client, saved)))
    assert not done["backup"] and tree(live) == before
    assert tree(Path(saved["backup"])) == before


def test_snapshot_and_restore_reject_outdated_screen_and_unreviewed_inputs(
    client, tmp_path
):
    deploy(client, tmp_path)
    saved = finish(client, execute(client, snapshot(client)))
    for selector in (dict(action="snapshot"), dict(backup=saved["id"])):
        post(client, "preview", 409, app="portal", rev="old", **selector)
        post(client, "preview", 400, app="portal", path=saved["backup"], **selector)
        assert post(
            client, "preview", app="portal", rev=state(client)["rev"], **selector
        )["id"]
    assert len(tasks(client)) == 2
