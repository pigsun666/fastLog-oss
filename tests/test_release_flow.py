"""End-to-end release contracts. All targets, scripts, and state live in tmp_path."""

from __future__ import annotations

import base64
import hashlib
import io
import os
import secrets
import shlex
import threading
import zipfile
from contextlib import closing
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from fastlog import engine
from fastlog.storage import read_json, write_json

HEADERS = {"X-FastLog": "1"}
OLD = "2000-01-01T00:00:00+00:00"


def body(response, status=200):
    assert response.status_code == status, response.text
    return response.json()


def post(client, route, status=200, **data):
    return body(client.post(f"/api/{route}", json=data), status)


def state(client):
    return body(client.get("/api/state"))


def settings(client, **item):
    post(
        client,
        "config",
        action="apply",
        kind="settings",
        rev=state(client)["rev"],
        item=item,
    )


def add(client, item):
    payload = {
        "kind": "apps",
        "creating": True,
        "rev": state(client)["rev"],
        "item": item,
    }
    checked = post(client, "config", action="check", **payload)
    assert checked["checks"] and item["id"] in checked["diff"]
    assert not state(client)["apps"]
    post(client, "config", action="apply", **payload)


def archive(entries):
    out = io.BytesIO()
    with zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED) as package:
        for key, value in entries.items():
            package.writestr(key, value)
    return out.getvalue()


def upload(client, version="1.2.3", *, entries=None, jar=False, status=200):
    if entries is None:
        entries = (
            {"META-INF/MANIFEST.MF": "Manifest-Version: 1.0\n\n"}
            if jar
            else {"dist/index.html": version}
        )
    data = archive(entries)
    filename = f"portal-{version}.{'jar' if jar else 'zip'}"
    result = body(
        client.post(
            "/api/packages", data={"app": "portal"}, files={"file": (filename, data)}
        ),
        status,
    )
    if status == 200:
        assert not result["published"]
        assert result["sha"] == hashlib.sha256(data).hexdigest()
        assert result["version"] == version
    return result


def preview(client, pkg, status=200, **extra):
    return post(client, "preview", status, app="portal", package=pkg["id"], **extra)


def execute(client, plan, status=200, *, confirm="portal", ack=False):
    return post(client, "execute", status, plan=plan["id"], confirm=confirm, ack=ack)


def finish(client, task, expected="success"):
    worker = client.app.state.releases.thread
    worker.join(timeout=15)
    assert not worker.is_alive(), "Release task did not complete"
    record = body(client.get(f"/api/tasks/{task['id']}"))
    assert record["status"] == expected, record
    assert record["steps"]
    assert not state(client)["activeTask"]
    return record


def tasks(client):
    return body(client.get("/api/tasks"))["tasks"]


def run_cleanup(client, action="cleanup"):
    return post(client, "config", rev=state(client)["rev"], action=action)


def age_package(client, pkg):
    folder = client.app.state.cfg.store.packages / pkg["id"]
    meta = folder / "meta.json"
    row = read_json(meta)
    row["published_at" if row["published"] else "stamp"] = OLD
    write_json(meta, row)
    return folder


@pytest.fixture
def tokens(tmp_path, monkeypatch):
    admin = secrets.token_urlsafe(24)
    viewer = secrets.token_urlsafe(24)
    monkeypatch.setenv("FASTLOG_OSS_HOME", str(tmp_path.resolve() / "instance"))
    monkeypatch.setenv("FASTLOG_OSS_ADMIN_TOKEN", admin)
    monkeypatch.setenv("FASTLOG_OSS_VIEWER_TOKEN", viewer)
    monkeypatch.delenv("FASTLOG_OSS_CONTAINER", raising=False)
    return admin, viewer


def session(tmp_path):
    from fastlog.app import create_app

    return TestClient(create_app(tmp_path.resolve() / "instance"), headers=HEADERS)


@pytest.fixture
def client(tmp_path, tokens):
    with session(tmp_path) as admin:
        assert post(admin, "login", token=tokens[0])["role"] == "admin"
        if state(admin)["runtime"] == "docker":
            pytest.skip("These tests require a native target, not a container host")
        yield admin


def configure_site(client, tmp_path, *, keep=False, feature=True, publish=True):
    target = tmp_path.resolve() / "www" / "portal"
    target.parent.mkdir()
    item = {
        "id": "portal",
        "name": "门户",
        "env": "生产",
        "host": state(client)["hosts"][0]["id"],
        "mode": "site",
        "first": True,
        "parent": str(target.parent),
        "leaf": target.name,
        "publish": publish,
        "pattern": "portal-*.zip",
        "filename": "site.zip",
        "keep": [{"path": "env.js", "must": True}] if keep else [],
    }
    add(client, item)
    if feature:
        settings(client, feature=True)
    assert not target.exists()
    return target


def test_first_publish_preserve_upgrade_and_republish_history(client, tmp_path):
    target = configure_site(client, tmp_path, keep=True)
    pkg = upload(
        client,
        entries={"dist/index.html": "one", "dist/old.css": "old", "notes": "outside"},
    )
    missing = preview(client, pkg)
    assert missing["missing"] == ["env.js"] and not missing["id"]
    execute(client, missing, 409)
    files = {"env.js": base64.b64encode(b"production").decode()}
    preview(client, pkg, 400, files={**files, "extra.js": ""})
    plan = preview(client, pkg, files=files)
    assert plan["first"] and plan["target"] == str(target)
    assert not plan["missing"] and plan["changes"]["added"] == 3
    execute(client, plan, 400, confirm="wrong")
    assert not tasks(client) and not target.exists()

    first = finish(client, execute(client, plan))
    assert (target / "env.js").read_bytes() == b"production"
    assert (target / "index.html").read_bytes() == b"one"
    assert not (target / "notes").exists()
    assert state(client)["apps"][0]["current"] == pkg["version"]
    assert execute(client, plan)["id"] == first["id"]
    assert len(tasks(client)) == 1

    replacement = upload(
        client, "2.0.0", entries={"index.html": "two", "env.js": "packaged"}
    )
    update = preview(client, replacement)
    assert not update["first"]
    assert update["changes"]["samples"]["preserved"] == ["env.js"]
    assert update["changes"]["samples"]["removed"] == ["old.css"]
    task = finish(client, execute(client, update))
    assert Path(task["backup"], "index.html").read_bytes() == b"one"
    assert (target / "index.html").read_bytes() == b"two"
    assert (target / "env.js").read_bytes() == b"production"
    assert not (target / "old.css").exists()
    listed = body(client.get("/api/packages", params={"app": "portal"}))["packages"]
    assert len(listed) == 2 and all(item["published"] for item in listed)

    (target / "env.js").write_bytes(b"changed after release")
    replay = finish(client, execute(client, preview(client, pkg)))
    assert replay["action"] == "publish" and replay["id"] != first["id"]
    assert (target / "index.html").read_bytes() == b"one"
    assert (target / "env.js").read_bytes() == b"changed after release"


def test_plan_bound_to_one_login_and_not_a_shared_admin_role(client, tmp_path, tokens):
    configure_site(client, tmp_path)
    plan = preview(client, upload(client))
    with closing(TestClient(client.app, headers=HEADERS)) as other:
        post(other, "login", token=tokens[0])
        execute(other, plan, 409)
        assert not tasks(other)
        original = finish(client, execute(client, plan))
        execute(other, plan, 409)
        assert [t["id"] for t in tasks(other)] == [original["id"]]


@pytest.mark.parametrize(
    "changed", ["expiry", "archive", "target", "settings", "pending_yaml"]
)
def test_invalidate_plan_before_any_write(client, tmp_path, changed):
    target = configure_site(client, tmp_path)
    pkg = upload(client)
    plan = preview(client, pkg)
    queue = client.app.state.releases
    if changed == "expiry":
        queue.plans[plan["id"]]["expires"] = 0
    elif changed == "archive":
        queue.packages.path(pkg).write_bytes(archive({"dist/index.html": "changed"}))
    elif changed == "target":
        target.mkdir()
        (target / "index.html").write_bytes(b"operator replacement")
    elif changed == "settings":
        settings(client, settings={"max_mb": 128})
    else:
        with queue.store.config.open("ab") as file:
            file.write(b"\n# external edit\n")
    execute(client, plan, 409)
    assert not tasks(client)
    if changed == "target":
        assert (target / "index.html").read_bytes() == b"operator replacement"
    else:
        assert not target.exists()


def test_admin_and_viewer_authorizations_are_independent(client, tmp_path, tokens):
    target = configure_site(client, tmp_path, feature=False)
    upload(client, status=403)
    settings(client, feature=True)
    pkg = upload(client)
    plan = preview(client, pkg)
    with closing(TestClient(client.app, headers=HEADERS)) as other:
        body(other.get("/api/tasks"), 401)
        assert post(other, "login", token=tokens[1])["role"] == "viewer"
        assert "apps" not in state(other)
        body(other.get("/api/tasks"), 403)
        body(other.get("/api/packages?app=portal"), 403)
        upload(other, status=403)
        preview(other, pkg, 403)
        execute(other, plan, 403)
        post(other, "control", 403, app="portal", action="stop")
        post(
            other,
            "config",
            403,
            action="apply",
            kind="settings",
            item={"feature": False},
        )
    assert not tasks(client) and not target.exists()


def test_app_authorization_required_even_after_global_enable(client, tmp_path):
    configure_site(client, tmp_path, publish=False)
    upload(client, status=403)
    assert not tasks(client)


def test_busy_lock_and_duplicate_confirmation_share_one_job(
    client, tmp_path, monkeypatch
):
    configure_site(client, tmp_path)
    first = preview(client, upload(client))
    second = preview(client, upload(client, "2.0.0"))
    entered = threading.Event()
    proceed = threading.Event()
    original = engine.deploy

    def hold(*args, **kwargs):
        entered.set()
        assert proceed.wait(10)
        return original(*args, **kwargs)

    monkeypatch.setattr(engine, "deploy", hold)
    try:
        task = execute(client, first)
        assert entered.wait(5)
        assert state(client)["activeTask"] == task["id"]
        assert execute(client, first)["id"] == task["id"]
        execute(client, second, 409)
        post(client, "config", 409, action="cleanup", rev=state(client)["rev"])
        assert len(tasks(client)) == 1
    finally:
        proceed.set()
    finish(client, task)


def test_cleanup_protects_valid_previews_and_published_minimum(client, tmp_path):
    configure_site(client, tmp_path)
    held, old = upload(client), upload(client, "2.0.0")
    plan = preview(client, held)
    keep = age_package(client, held)
    obsolete = age_package(client, old)
    estimate = run_cleanup(client, "cleanup_preview")
    assert estimate["count"] > 0 and estimate["bytes"] >= old["size"]
    assert obsolete.exists() and keep.exists()
    assert run_cleanup(client) == estimate
    assert not obsolete.exists() and keep.exists()
    finish(client, execute(client, plan))
    age_package(client, held)
    run_cleanup(client)
    assert keep.exists()


@pytest.mark.skipif(os.name == "nt", reason="local shell deployment is POSIX only")
def test_shell_failure_is_gated_audited_and_never_retried(client, tmp_path):
    root = tmp_path.resolve()
    live = root / "current.jar"
    handoff = root / "incoming.jar"
    live.write_bytes(b"unchanged")
    calls = root / "calls"
    quoted = shlex.quote(str(calls))
    update = root / "update.sh"
    update.write_text(
        f"#!/bin/sh\necho update >> {quoted}\necho 'token=redact-this-value'\nexit 9\n",
        encoding="utf-8",
    )
    start = root / "start.sh"
    start.write_text(f"#!/bin/sh\necho start >> {quoted}\n", encoding="utf-8")
    for script in (update, start):
        script.chmod(0o700)
    item = {
        "id": "portal",
        "name": "服务",
        "mode": "shell",
        "host": "local",
        "path": str(live),
        "script": str(update),
        "handoff": str(handoff),
        "scripts": True,
        "startScript": str(start),
        "control": True,
        "publish": True,
        "pattern": "portal-*.jar",
        "filename": "portal.jar",
    }
    add(client, item)
    settings(client, feature=True)
    post(client, "control", 403, app="portal", action="start")
    pkg = upload(client, jar=True)
    plan = preview(client, pkg)
    execute(client, plan, 400, ack=False)
    assert not handoff.exists() and not calls.exists()
    failed = finish(client, execute(client, plan, ack=True), "failed")
    assert failed["recovery"] == "manual" and not failed["resolved"]
    assert "redact-this-value" not in str(failed)
    assert calls.read_text().splitlines() == ["update"]
    assert live.read_bytes() == b"unchanged"
    assert hashlib.sha256(handoff.read_bytes()).hexdigest() == pkg["sha"]
    assert execute(client, plan, ack=True)["id"] == failed["id"]
    app = state(client)["apps"][0]
    assert app["needs"] and not app["current"]
    upload(client, jar=True, status=409)
    preview(client, pkg, 409)
    post(
        client,
        "config",
        400,
        action="apply",
        kind="apps",
        delete=True,
        item=item,
        rev=state(client)["rev"],
    )
    post(client, "resolve", 400, task=failed["id"], note=" ")

    folder = age_package(client, pkg)
    run_cleanup(client)
    assert folder.exists()
    resolution = "已确认脚本退出，在线文件未变更"
    post(client, "resolve", task=failed["id"], note=resolution)
    assert not state(client)["apps"][0]["needs"]
    assert tasks(client)[0]["resolved"] == resolution
    assert calls.read_text().splitlines() == ["update"]
    run_cleanup(client)
    assert not folder.exists()

    settings(client, feature=False, manual=True)
    upload(client, jar=True, status=403)
    post(client, "control", 400, app="portal", action="stop")
    started = finish(client, post(client, "control", app="portal", action="start"))
    assert started["action"] == "start"
    assert not state(client)["apps"][0]["current"]
    assert calls.read_text().splitlines() == ["update", "start"]


def test_restart_reconciles_incomplete_journal_without_running_again(tmp_path, tokens):
    with session(tmp_path) as client:
        post(client, "login", token=tokens[0])
        if state(client)["runtime"] == "docker":
            pytest.skip("Cannot provision a local site in a container")
        target = configure_site(client, tmp_path)
        pkg = upload(client)
        task = finish(client, execute(client, preview(client, pkg)))
        path = client.app.state.cfg.store.tasks / (task["id"] + ".json")

    # Reproduce the durable state between a successful rename and final journal commit.
    journal = read_json(path)
    journal.update(status="running", detail="切换完成，等待验证", recovery="")
    journal.pop("end", None)
    write_json(path, journal)
    (target / "index.html").write_text("verified locally", encoding="utf-8")
    with session(tmp_path) as restarted:
        post(restarted, "login", token=tokens[0])
        status = state(restarted)
        assert not status["activeTask"]
        assert status["apps"][0]["needs"] and not status["apps"][0]["current"]
        (interrupted,) = tasks(restarted)
        assert interrupted["id"] == task["id"]
        assert interrupted["status"] == "interrupted"
        assert interrupted["recovery"] == "manual"
        assert read_json(path)["status"] == "interrupted"
        assert restarted.app.state.releases.thread is None
        preview(restarted, pkg, 409)
        post(restarted, "resolve", task=task["id"], note="确认站点和入口已人工检查")
    with session(tmp_path) as reopened:
        post(reopened, "login", token=tokens[0])
        assert not state(reopened)["apps"][0]["needs"]
        assert tasks(reopened)[0]["resolved"]
        assert (target / "index.html").read_text(encoding="utf-8") == "verified locally"
        assert not preview(reopened, pkg)["first"]


def test_disabling_release_blocks_cleanup_and_does_not_require_a_live_target(
    client, tmp_path
):
    target = configure_site(client, tmp_path)
    obsolete = age_package(client, upload(client))
    settings(client, feature=False)
    post(client, "config", 400, action="cleanup", rev=state(client)["rev"])
    assert obsolete.is_dir()
    target.parent.rmdir()
    app = client.app.state.cfg.doc["apps"][0]
    payload = {
        "kind": "apps",
        "rev": state(client)["rev"],
        "item": {**app, "publish": False},
    }
    post(client, "config", 400, action="apply", delete="false", **payload)
    checked = post(client, "config", action="check", **payload)
    assert any("停用" in s for s in checked["checks"])
    post(client, "config", action="apply", **payload)
    assert state(client)["apps"][0]["publish"] is False
