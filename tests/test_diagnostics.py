"""Only temporary paths and mocked SSH, systemd and Docker endpoints are used."""

import json
import os
import secrets
import sys
import time
from datetime import datetime, timedelta
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient

from fastlog import diagnostics as diag
from fastlog import retention
from fastlog.app import create_app
from fastlog.storage import write_json


@pytest.fixture
def client(tmp_path, monkeypatch):
    key = secrets.token_urlsafe(32)
    monkeypatch.setenv("FASTLOG_OSS_ADMIN_TOKEN", key)
    monkeypatch.setenv("FASTLOG_OSS_VIEWER_TOKEN", secrets.token_urlsafe(32))
    # Do not start the periodic monitoring thread in a diagnostics test.
    cli = TestClient(
        create_app(tmp_path.resolve() / "instance"), headers={"X-FastLog": "1"}
    )
    assert cli.post("/api/login", json={"token": key}).status_code == 200
    yield cli
    cli.close()


def host():
    return dict(
        id="demo", transport="ssh", accounts=["deploy"], os="Linux", docker=False
    )


class Endpoint:
    remote = True

    def __init__(self, a, h):
        self.ftp = SimpleNamespace(normalize=lambda x: "/")

    def __enter__(self):
        return self

    def __exit__(self, *args):
        pass


@pytest.fixture
def demo(client, monkeypatch):
    calls = []

    def command(self, args, **kwargs):
        calls.append(args)
        if "-c" in args:
            return 0, json.dumps(
                dict(
                    version=[3, 13, 18],
                    cpython=True,
                    arch="x86_64",
                    venv=True,
                    ensurepip=False,
                    install=False,
                )
            )
        if args[0] == "systemctl":
            return 0, "256"
        if args == ["id", "-u"]:
            return 0, "1100"
        if args[0] == "loginctl":
            return 0, "no"
        return 1, "TOKEN=never-return-me"

    monkeypatch.setattr(Endpoint, "command", command, raising=False)
    monkeypatch.setattr(diag, "Endpoint", Endpoint)
    doc = client.app.state.cfg.current()
    doc["hosts"].append(host())
    doc["apps"].append(
        dict(
            id="orders",
            mode="python",
            host="demo",
            account="deploy",
            delivery={"python": "/configured/python3"},
        )
    )
    return doc, calls


def test_admin_only_and_registered_target(client, demo):
    viewer = TestClient(client.app, headers={"X-FastLog": "1"})
    try:
        viewer.cookies.clear()
        assert viewer.get("/api/storage").status_code == 401
        token = os.environ["FASTLOG_OSS_VIEWER_TOKEN"]
        assert viewer.post("/api/login", json={"token": token}).status_code == 200
        assert viewer.get("/api/storage").status_code == 403
        assert (
            viewer.post(
                "/api/diagnostics", json=dict(host="demo", account="deploy")
            ).status_code
            == 403
        )
    finally:
        viewer.close()
    for bad in [
        dict(host="other", account="deploy"),
        dict(host="demo", account="root"),
        dict(host="demo", account="deploy", app="missing"),
        dict(host="demo", account="deploy", python="/tmp/file"),
    ]:
        assert client.post("/api/diagnostics", json=bad).status_code in (400, 422)
    assert client.get("/api/storage?app=other").status_code == 400
    assert not demo[1]


def test_separate_capabilities_and_no_docker_without_both_grants(client, demo):
    doc, calls = demo
    doc["settings"]["docker"] = True
    req = dict(host="demo", account="deploy", app="orders")
    res = client.post("/api/diagnostics", json=req)
    assert res.status_code == 200 and "never-return-me" not in res.text
    data = res.json()
    assert datetime.fromisoformat(data["expiresAt"]) - datetime.fromisoformat(
        data["checkedAt"]
    ) == timedelta(minutes=15)
    checks = {x["key"]: x["status"] for x in data["items"]}
    for key in ("connection", "files", "python", "venv", "arch", "systemd"):
        assert checks[key] == "ok"
    for key in ("linger", "user", "ensurepip", "install"):
        assert checks[key] == "missing"
    assert checks["docker"] == checks["compose"] == "denied"
    assert calls[0][:5] == ["/configured/python3", "-I", "-S", "-B", "-c"]
    assert all("docker" not in args and "sudo" not in args for args in calls)
    doc["hosts"][-1]["docker"] = True
    res = client.post("/api/diagnostics", json=req)
    assert "never-return-me" not in res.text
    assert any("docker" in args for args in calls)
    assert (
        next(x for x in res.json()["items"] if x["key"] == "docker")["status"]
        == "missing"
    )


def test_no_service_calls_on_connection_failure(client, demo, monkeypatch):
    def fail(fs):
        raise OSError("password=private")

    monkeypatch.setattr(Endpoint, "__enter__", fail)
    res = client.post("/api/diagnostics", json=dict(host="demo", account="deploy"))
    assert "private" not in res.text
    report = {x["key"]: x["status"] for x in res.json()["items"]}
    assert report["connection"] == "missing" and report["python"] == "unknown"
    assert not demo[1]


@pytest.mark.parametrize("plugin", ["v2.26.1", "5.1.0"])
def test_compose_checks_only_the_configured_project(client, demo, monkeypatch, plugin):
    doc, calls = demo
    doc["hosts"][-1]["docker"] = doc["settings"]["docker"] = True
    doc["apps"].append(dict(id="shop", mode="compose", host="demo", account="deploy"))
    monkeypatch.setattr(
        diag.compose,
        "Project",
        lambda a, fs: SimpleNamespace(
            service="api", command=lambda optional: ["compose", "-p", "my-shop"]
        ),
    )
    original = Endpoint.command

    def command(self, args, **kw):
        if "docker" not in args:
            return original(self, args, **kw)
        calls.append(args)
        return 0, {
            "{{.Server.Version}}": "26.1.5",
            "--short": plugin,
            "--services": "api\n",
            "--quiet": "",
            "api": "api " + "a" * 64,
        }[args[-1]]

    monkeypatch.setattr(Endpoint, "command", command)
    report = client.post(
        "/api/diagnostics", json=dict(host="demo", account="deploy", app="shop")
    ).json()
    checks = {x["key"]: x["status"] for x in report["items"]}
    assert all(
        checks[key] == "ok"
        for key in ("docker", "compose", "project", "config", "hash")
    )
    assert all("my-shop" in args for args in calls if "config" in args)


def test_cleanup_report_matches_preview_and_preserves_references(client):
    q = client.app.state.releases
    cfg = q.cfg.current()
    old = "2000-01-01T00:00:00+00:00"
    for key in ("unused", "held", "current", "previous", "candidate", "unresolved"):
        folder = q.store.packages / key
        folder.mkdir()
        (folder / "source.zip").write_bytes(b"data")
        write_json(
            folder / "meta.json",
            dict(
                id=key,
                app="app",
                name=key,
                stamp=old,
                published=key in ("current", "previous"),
                stored="source.zip",
            ),
        )
    q.plans["ref"] = dict(
        expires=time.time() + 120, task="", backup="", pkg={"id": "held"}
    )
    for key in ("candidate", "unresolved"):
        q.tasks[key] = dict(
            id=key,
            app="app",
            status="success",
            stamp=old,
            steps=[],
            package=key,
            recovery="manual" if key == "unresolved" else "",
            candidateUntil=time.time() + 120 if key == "candidate" else 0,
        )
    cfg["settings"]["keep"] = 1
    data = client.get("/api/storage").json()
    assert (
        data["reclaimable"] == retention.cleanup(q, False, cfg["settings"])["bytes"] > 0
    )
    rows = {r["name"]: r for r in data["items"]}
    assert rows["unused"]["status"] == "eligible"
    assert all(
        r["status"] == "protected" for name, r in rows.items() if name != "unused"
    )
    assert (q.store.packages / "unused" / "source.zip").is_file()
    with pytest.raises(ValueError):
        retention.cleanup(q, True, cfg["settings"], inventory=[])


@pytest.mark.skipif(os.name == "nt", reason="POSIX managed Python layout")
def test_local_release_inventory_ignores_untrusted_links_and_counts_once(
    client, tmp_path
):
    root = tmp_path.resolve() / "app"
    release = root / "releases" / "r-main"
    release.mkdir(parents=True)
    (release / "test").write_bytes(b"ok")
    (root / "current").symlink_to("releases/r-main")
    external = tmp_path / "outside"
    external.mkdir()
    (external / "secret").write_bytes(b"unrelated")
    (root / "releases" / "r-link").symlink_to(external)
    wheel = root / "cache" / "wheels" / ("a" * 64)
    wheel.mkdir(parents=True)
    (wheel / "dist.whl").write_bytes(b"wheels")
    os.link(wheel / "dist.whl", wheel / "duplicate.whl")
    doc = client.app.state.cfg.current()
    h = doc["hosts"][0]
    doc["apps"].append(
        dict(
            id="orders",
            mode="python",
            account=h["accounts"][0],
            host=h["id"],
            runtime=dict(kind="shell", scripts="not-executed"),
            delivery=dict(keep=2, python=sys.executable, root=str(root)),
        )
    )
    data = client.get("/api/storage?app=orders").json()
    assert data["bytes"] == 8 and data["unknown"] == 1 and data["reclaimable"] == 0
    assert (
        next(item for item in data["items"] if item["kind"] == "release")["status"]
        == "protected"
    )
    assert (external / "secret").read_bytes() == b"unrelated"


def test_image_inventory_shared_layers_counted_once_and_access_revocation(
    client, demo, monkeypatch
):
    doc, calls = demo
    doc["apps"].append(dict(id="shop", mode="compose", host="demo", account="deploy"))
    path = "/api/storage?app=shop"
    assert client.get(path).json()["unknown"] == 1
    assert not calls
    doc["settings"]["docker"] = doc["hosts"][-1]["docker"] = True
    image = "sha256:" + "a" * 64
    previous = "sha256:" + "b" * 64
    layer = "sha256:" + "c" * 64
    q = client.app.state.releases
    monkeypatch.setattr(
        q.stages, "records", lambda a, h: (None, {"_baseline": {"imageId": previous}})
    )
    monkeypatch.setattr(
        diag.compose,
        "Project",
        lambda a, fs: SimpleNamespace(containers=lambda: ({"Image": image}, {})),
    )

    def command(self, args, **kw):
        calls.append(args)
        assert args[-5:-2] == ["image", "inspect", "--format"]
        return 0, args[-1] + " 120 " + json.dumps([layer])

    monkeypatch.setattr(Endpoint, "command", command)
    data = client.get(path).json()
    assert len(calls) == 2
    assert data["bytes"] == 120 and data["reclaimable"] == 0
    assert data["unknown"] == 2
    assert all(item["status"] != "eligible" for item in data["items"])
