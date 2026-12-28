"""Operate exclusively on an isolated test release tree and loopback service."""

import os
import secrets
import socket
import subprocess

import pytest
from fastapi.testclient import TestClient

from examples.python.setup_demo import setup
from fastlog import schema
from fastlog.app import create_app


@pytest.mark.skipif(os.name != "posix", reason="Uses the fixed POSIX script group")
def test_python_cleanup_only_deletes_discarded_candidate(tmp_path, monkeypatch):
    monkeypatch.setattr(schema, "platform", lambda: "mac")
    token = secrets.token_urlsafe(24)
    monkeypatch.setenv("FASTLOG_OSS_ADMIN_TOKEN", token)
    target = tmp_path.resolve() / "orders"
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        port = sock.getsockname()[1]
    a = setup(target, port)
    a.update(
        id="orders",
        name="订单",
        host="local",
        env="生产",
        port=port,
        health="/ready",
        probe="http",
        version="/version",
    )
    try:
        with TestClient(
            create_app(tmp_path / "instance"), headers={"X-FastLog": "1"}
        ) as c:

            def post(route, code=200, **data):
                r = c.post("/api/" + route, json=data)
                assert r.status_code == code, r.text
                return r.json()

            def state():
                return c.get("/api/state").json()

            post("login", token=token)
            post(
                "config",
                rev=state()["rev"],
                kind="settings",
                item={"feature": True},
                action="apply",
            )
            post(
                "config",
                rev=state()["rev"],
                kind="apps",
                item=a,
                action="apply",
                creating=True,
                upgrade=True,
            )
            pkg = target / "packages/orders-1.5.0.zip"
            package = c.post(
                "/api/packages",
                data={"app": "orders"},
                files={"file": (pkg.name, pkg.read_bytes())},
            ).json()
            preview = post(
                "preview", app="orders", action="prepare", package=package["id"]
            )
            task = post("execute", plan=preview["id"])
            c.app.state.releases.thread.join(60)
            name = "r-" + task["id"]
            path = target / "releases" / name
            assert path.is_dir() and state()["apps"][0]["candidate"]
            preview = post("versions", app="orders")
            assert name in preview["protected"] and not preview["items"]
            post("discard", app="orders", candidate=task["id"])
            post("versions", 400, app="orders", confirm="orders", plan=preview["plan"])
            assert path.is_dir()
            preview = post("versions", app="orders")
            assert [x["release"] for x in preview["items"]] == [name]
            post("versions", 400, app="orders", confirm="wrong", plan=preview["plan"])
            preview = post("versions", app="orders")
            result = post(
                "versions", app="orders", confirm="orders", plan=preview["plan"]
            )
            assert result == {"count": 1} and not path.exists()
            assert (target / "current").resolve().name == "r-0142"
            assert (target / "shared/port").read_text() == str(port)
            assert post("versions", app="orders")["items"] == []
    finally:
        subprocess.run([target / "bin/stop"], timeout=20, check=True)
