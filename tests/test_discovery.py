"""Only the disposable test directory is inspected. SFTP uses a local socket pair."""

import os
import secrets

import pytest
from fastapi.testclient import TestClient
from test_logs_sftp import remote as remote

from fastlog import discovery, schema
from fastlog.app import create_app
from fastlog.engine_io import Endpoint

pytestmark = pytest.mark.skipif(os.name == "nt", reason="POSIX project folders")


@pytest.fixture
def client(tmp_path, monkeypatch):
    monkeypatch.setattr(schema, "platform", lambda: "linux")
    monkeypatch.setenv("FASTLOG_OSS_ADMIN_TOKEN", secrets.token_urlsafe(24))
    monkeypatch.setenv("FASTLOG_OSS_VIEWER_TOKEN", secrets.token_urlsafe(24))
    monkeypatch.setattr(
        Endpoint, "command", lambda *a, **k: pytest.fail("unexpected target command")
    )
    c = TestClient(
        create_app(tmp_path.resolve() / "instance"), headers={"X-FastLog": "1"}
    )
    token = os.environ["FASTLOG_OSS_ADMIN_TOKEN"]
    assert c.post("/api/login", json={"token": token}).status_code == 200
    yield c
    c.close()


def authorize(client, path, host="local", account=schema.LOCAL):
    reply = client.post(
        "/api/onboarding",
        json=dict(
            rev=client.app.state.cfg.rev(),
            host=host,
            account=account,
            sourceRoot=str(path),
        ),
    )
    assert reply.status_code == 200, reply.text
    return dict(
        rev=reply.json()["rev"], host=host, account=account, directory=str(path)
    )


@pytest.fixture
def source(tmp_path):
    path = tmp_path.resolve() / "projects"
    path.mkdir()
    return path


def find(client, payload, code=200, **overrides):
    reply = client.post("/api/discovery", json={**payload, **overrides})
    assert reply.status_code == code, reply.text
    return reply.json()


def test_only_admin_in_current_workspace(client, source):
    find(
        client,
        dict(
            host="local",
            account=schema.LOCAL,
            directory=str(source),
            rev=client.app.state.cfg.rev(),
        ),
        400,
    )
    data = authorize(client, source)
    find(client, data, 400, directory=str(source) + "-other")
    find(client, data, 400, directory=str(source / ".." / "other"))
    find(client, data, 400, directory=str(source) + "//child")
    find(client, data, 400, directory="/")
    find(client, data, 400, host="other")
    find(client, data, 400, account="other")
    find(client, data, 400, services="false")
    find(client, data, 400, arbitrary=True)
    find(client, data, 409, rev="stale")
    client.cookies.clear()
    find(client, data, 401)
    token = os.environ["FASTLOG_OSS_VIEWER_TOKEN"]
    assert client.post("/api/login", json={"token": token}).status_code == 200
    find(client, data, 403)


def test_mixed_apps_without_running_or_exporting_code(client, source):
    apps = {
        "shop": {
            "app.py": "from fastapi import FastAPI\n# gunicorn\n",
            "start.sh": "echo VERY-PRIVATE; exec uvicorn app:api",
            "compose.yaml": "password: VERY-PRIVATE",
            ".env": "secret=VERY-PRIVATE",
        },
        "queue": {"requirements.txt": "Flask==3\ngunicorn==23", "tasks.py": ""},
        "admin": {"manage.py": "import django", "main.py": ""},
        "site": {"index.html": ""},
        "worker": {"run.sh": "echo VERY-PRIVATE"},
        "java": {"orders.jar": "VERY-PRIVATE"},
        "data": {"main.py": ""},
        ".git": {"start.sh": ""},
    }
    for name, files in apps.items():
        folder = source / name
        folder.mkdir()
        for fname, content in files.items():
            (folder / fname).write_text(content)
    payload = authorize(client, source)
    result = find(client, payload)
    assert not result["truncated"] and not result["warnings"]
    assert result["scanned"] == 7
    assert "VERY-PRIVATE" not in repr(result)
    rows = {(p["name"], p["kind"]): p for p in result["projects"]}
    assert len(rows) == 7
    assert rows["shop", "python"]["hints"] == ["FastAPI", "Uvicorn", "启动文件"]
    assert "多类" in rows["shop", "compose"]["note"]
    assert rows["queue", "python"]["hints"] == ["Flask", "Gunicorn", "依赖清单"]
    assert rows["admin", "python"]["entry"] == ""
    assert "Django" in rows["admin", "python"]["hints"]
    assert rows["site", "site"]["entry"] == "index.html"
    assert rows["worker", "script"]["entry"] == "run.sh"
    assert rows["java", "java"]["entry"] == "orders.jar"
    assert client.app.state.cfg.rev() == payload["rev"]
    assert not client.app.state.adoption.records
    assert not client.app.state.cfg.current()["apps"]
    assert not client.app.state.adoption.access["trial"]


def test_skip_links_and_nested_subtrees(client, source):
    outside = source.parent / "private"
    outside.mkdir()
    (outside / "app.py").touch()
    (source / "link").symlink_to(outside, target_is_directory=True)
    (source / "server.py").symlink_to(outside / "app.py")
    os.mkfifo(source / "main.py")
    nested = source / "sub" / "deep"
    nested.mkdir(parents=True)
    (nested / "server.py").touch()
    data = authorize(client, source)
    assert find(client, data)["projects"] == []
    find(client, data, 400, directory=str(source / "link"))
    assert (
        find(client, data, directory=str(nested.parent))["projects"][0]["name"]
        == "deep"
    )


def test_caps_permissions_and_partial_results(client, source, monkeypatch):
    for name in ("blocked", "orders", "zz"):
        folder = source / name
        folder.mkdir()
        (folder / "main.py").touch()
    original = discovery._entries

    def listing(fs, path, fd):
        if path.name == "blocked":
            raise PermissionError("VERY-PRIVATE")
        return original(fs, path, fd)

    monkeypatch.setattr(discovery, "_entries", listing)
    monkeypatch.setattr(discovery, "MAX_FOLDERS", 3)
    result = find(client, authorize(client, source))
    assert result["truncated"] and discovery.SKIPPED in result["warnings"]
    assert len(result["projects"]) == 1
    assert result["projects"][0]["name"] == "orders"
    assert "VERY-PRIVATE" not in repr(result)


def test_no_results_after_access_changed(client, source, monkeypatch):
    original = discovery.discover

    def revoke(s, h):
        result = original(s, h)
        manager = client.app.state.adoption
        manager.configure({"rev": s.rev, "sourceRoot": ""})
        return result

    monkeypatch.setattr(discovery, "discover", revoke)
    (source / "index.html").touch()
    find(client, authorize(client, source), 409)


def test_service_lookup_opt_in_and_exact_path_only(client, source, monkeypatch):
    (source / "server.py").touch()
    data = authorize(client, source)
    assert find(client, data)["projects"][0]["units"] == []

    def command(self, args, **kwargs):
        if args == ["id", "-u"]:
            return 0, "1000"
        if args == ["test", "-S", "/run/user/1000/bus"]:
            return 0, ""
        assert "show" in args and "sudo" not in args and "systemctl" in args
        assert "--property=Id,WorkingDirectory,ActiveState" in args
        assert args[-2:] == ["--", "*.service"]
        selected = "user" if "--user" in args else "system"
        return 0, (
            f"Id={selected}.service\nWorkingDirectory={source}\nActiveState=active\n\n"
            f"Id=other.service\nWorkingDirectory={source}-other\nActiveState=active\n\n"
            f"Id=unexpected!name.service\nWorkingDirectory={source}\nActiveState=active"
        )

    monkeypatch.setattr(Endpoint, "command", command)
    result = find(client, data, services=True)
    assert not result["warnings"]
    assert result["projects"][0]["units"] == [
        {"unit": scope + ".service", "scope": scope, "active": True}
        for scope in ("system", "user")
    ]
    monkeypatch.setattr(Endpoint, "command", lambda *a, **k: (1, "PRIVATE"))
    result = find(client, data, services=True)
    assert not result["projects"][0]["units"] and len(result["warnings"]) == 2
    assert "PRIVATE" not in repr(result)


def test_ssh_uses_registered_account_and_sftp_only(client, remote):
    _, host, _, root, state = remote
    host["os"] = "Linux"
    client.app.state.cfg.current()["hosts"].append(host)
    folder = root / "shop"
    folder.mkdir()
    (folder / "start.sh").write_bytes(
        b"exec gunicorn --bind unix:PRIVATE main:application"
    )
    (folder / "compose.yaml").touch()
    (folder / "server.py").symlink_to(folder / "start.sh")
    export = folder / "site"
    export.mkdir()
    (export / "index.html").touch()
    data = authorize(client, "/logs/shop", host["id"], "logs")
    result = find(client, data)
    assert "PRIVATE" not in repr(result)
    assert [p["kind"] for p in result["projects"]] == ["python", "compose", "site"]
    row = result["projects"][0]
    assert row["entry"] == ""
    assert "Gunicorn" in row["hints"]
    assert not result["warnings"]
    state["offline"] = True
    find(client, data, 400)


def test_service_file_is_only_a_hint_and_samples_are_bounded(client, source):
    (source / "orders.service").write_text(
        "[Service]\nExecStart=/usr/bin/python3.12 cli.py --private=HIDDEN\n"
        + "x" * discovery.SAMPLE_BYTES
        + "\nuvicorn app:api"
    )
    data = authorize(client, source)
    (row,) = find(client, data)["projects"]
    assert row["kind"] == "python" and not row["units"]
    assert row["hints"] == ["Python 启动命令", "systemd 服务文件"]
    assert "HIDDEN" not in repr(row)
    link = source / "cycle"
    link.symlink_to(link)
    find(client, data, 400, directory=str(link))
