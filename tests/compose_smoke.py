"""Opt-in integration with the local Docker engine, two already-pulled images only.

From the FastLog-OSS directory:
    python -m pip install -r requirements.txt
    docker pull python:3.12-slim
    docker pull python:3.13-slim
    python tests/compose_smoke.py

Creates one isolated, randomly named project on a loopback port. The only
resources removed in finally are the containers and network from this project.
"""

from __future__ import annotations

import json
import os
import secrets
import socket
import subprocess
import sys
import tempfile
import time
from pathlib import Path
from unittest.mock import patch
from urllib.request import urlopen

import yaml

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from fastlog import compose
from fastlog.engine_io import Endpoint

HOST = {"transport": "local"}
API = """import http.server, sys
class API(http.server.BaseHTTPRequestHandler):
    def do_GET(self):
        self.send_response(503 if self.path == '/bad' and sys.version_info.minor == 13 else 200)
        self.end_headers()
        self.wfile.write(('%s.%s'%sys.version_info[:2]).encode())
http.server.HTTPServer(('0.0.0.0',8080),API).serve_forever()
"""


def main(browser=None):
    unique = "flphase2compose" + secrets.token_hex(6)
    with tempfile.TemporaryDirectory(prefix=unique) as folder, Endpoint({}, HOST) as fs:
        root = Path(folder).resolve() / "project"
        root.mkdir()
        docker = compose.docker(fs)

        def call(*args):
            return subprocess.check_output([*docker, *args], text=True).strip()

        def image(tag):
            data = json.loads(call("image", "inspect", "python:" + tag + "-slim"))[0]
            ref = next(r for r in data["RepoDigests"] if r.startswith("python@sha256:"))
            return ref, data["Os"] + "/" + data["Architecture"]

        old, platform = image("3.12")
        new, second = image("3.13")
        assert platform == second
        with socket.socket() as listener:
            listener.bind(("127.0.0.1", 0))
            port = listener.getsockname()[1]

        def verify(expected):
            for _ in range(50):
                try:
                    with urlopen(f"http://127.0.0.1:{port}/ready", timeout=1) as r:
                        actual = r.read().decode()
                        assert actual == expected, (actual, expected)
                        print("HTTP 200", actual, flush=True)
                        return
                except OSError:
                    time.sleep(0.2)
            raise RuntimeError("local test service never ready")

        spec = {
            "services": {
                "api": {
                    "image": old,
                    "platform": platform,
                    "command": ["python", "-c", API],
                    "ports": [f"127.0.0.1:{port}:8080"],
                },
                "worker": {
                    "image": old,
                    "command": ["python", "-c", "import time; time.sleep(1800)"],
                },
            }
        }
        (root / "compose.yaml").write_text(yaml.safe_dump(spec), encoding="utf-8")
        override = root / "compose.fastlog.yaml"
        override.write_text(
            yaml.safe_dump({"services": {"api": {"image": old}}}), encoding="utf-8"
        )
        app = dict(
            publish=True,
            control=True,
            timeout=20,
            version="/version",
            delivery=dict(repository="python", platform=platform),
            runtime=dict(
                project=unique,
                directory=str(root),
                files=["compose.yaml"],
                service="api",
                profiles=[],
                managed_override=override.name,
            ),
        )
        project = compose.Project(app, fs, release=True)
        cli = project.command()

        def sibling():
            cid = call(*cli, "ps", "-q", "worker")
            assert cid
            return cid, call(
                "container", "inspect", "--format", "{{.State.StartedAt}}", cid
            )

        assert not call(
            "container",
            "ls",
            "-aq",
            "--filter",
            "label=com.docker.compose.project=" + unique,
        )
        try:
            call(*cli, "up", "-d", "--pull", "never", "--no-build")
            verify("3.12")
            initial = sibling()
            if browser:
                return browser(
                    root, app, port, old, new, verify, sibling, initial, call
                )
            if "--api" in sys.argv:
                return exercise_api(
                    root, app, port, old, new, verify, sibling, initial, call
                )

            before = compose.inspect(app, HOST)["current"]
            before["version"] = "3.12"
            plan = compose.preview(app, HOST, {"image": new, "version": "3.13"}, None)
            prepared = compose.prepare(app, HOST, plan, None, None, "test", print)
            verify("3.12")
            compose.validate(app, HOST, prepared)
            compose.switch(app, HOST, before, prepared, "test", print, verify)
            assert sibling() == initial
            assert (
                yaml.safe_load(override.read_bytes())["services"]["api"]["image"] == new
            )
            assert "GET /ready" in compose.logs(app, HOST, 20, 300)
            compose.validate(app, HOST, before)
            compose.switch(app, HOST, prepared, before, "rollback", print, verify)
            assert sibling() == initial
            assert (
                yaml.safe_load(override.read_bytes())["services"]["api"]["image"] == old
            )

            def fault(version):
                verify(version)
                if version == "3.13":
                    raise RuntimeError("simulated HTTP 503")

            try:
                compose.switch(app, HOST, before, prepared, "fault", print, fault)
            except compose.DeployError as exc:
                assert exc.recovery == "restored", exc
            else:
                raise AssertionError("expected automatic restoration")
            assert sibling() == initial
            verify("3.12")
            print(
                "Compose switch, rollback, simulated verification failure and sibling identity OK"
            )
        finally:
            call(*cli, "down", "-t", "2")


def exercise_api(root, app, port, old, new, verify, sibling, initial, call):
    """Exercise the actual HTTP routes in a separate disposable OSS instance."""
    from fastapi.testclient import TestClient

    from fastlog.app import create_app

    home = root.parent / "instance"
    secret = secrets.token_urlsafe(32)
    item = dict(
        **app,
        id="shop-api",
        name="订单 API",
        mode="compose",
        host="local",
        env="生产",
        probe="http",
        health="/ready",
        port=port,
    )
    item["timeout"] = 8
    item["delivery"]["kind"] = "image"
    item["runtime"]["kind"] = "compose"
    with (
        patch.dict(
            os.environ,
            {"FASTLOG_OSS_ADMIN_TOKEN": secret, "FASTLOG_OSS_HOME": str(home)},
        ),
        TestClient(create_app(home), headers={"X-FastLog": "1"}) as client,
    ):

        def checked(resp):
            assert resp.status_code == 200, (resp.status_code, resp.text[:500])
            return resp.json()

        def post(route, **data):
            return checked(client.post("/api/" + route, json=data))

        def member():
            return next(a for a in state()["apps"] if a["id"] == item["id"])

        def state():
            return checked(client.get("/api/state"))

        def configure(kind, entry, creating=False, action="apply"):
            return post(
                "config",
                action=action,
                kind=kind,
                item=entry,
                creating=creating,
                rev=state()["rev"],
                upgrade=True,
            )

        def done(task, expected="success"):
            client.app.state.releases.thread.join(timeout=180)
            task = checked(client.get("/api/tasks/" + task["id"]))
            assert task["status"] == expected, (
                task["status"],
                task["detail"],
                task["steps"][-5:],
            )
            print(task["action"], task["status"], task["detail"], flush=True)
            return task

        def execute(action, expected="success", **data):
            plan = post("preview", app=item["id"], action=action, **data)
            if action != "prepare":
                denied = client.post(
                    "/api/execute", json={"plan": plan["id"], "confirm": "wrong"}
                )
                assert denied.status_code == 400
            task = post("execute", plan=plan["id"], confirm=item["id"])
            duplicate = post("execute", plan=plan["id"], confirm=item["id"])
            assert duplicate["id"] == task["id"]
            return done(task, expected)

        def prepare():
            ready = execute("prepare", image=new, version="3.13")
            assert member()["candidate"]["id"] == ready["id"]
            verify("3.12")
            return ready["id"]

        post("login", token=secret)
        configure(
            "settings", dict(feature=True, manual=True, settings=dict(docker=True))
        )
        assert set(configure("apps", item, True, "discover")["services"]) == {
            "api",
            "worker",
        }
        configure("apps", item, True, "check")
        configure("apps", item, True)
        candidate = prepare()
        execute("switch", candidate=candidate)
        verify("3.13")
        assert sibling() == initial
        assert (
            member()["current"] == "3.13" and member()["previous"]["version"] == "3.12"
        )
        assert "GET /ready" in checked(client.get("/api/output?app=shop-api"))["text"]
        override = root / "compose.fastlog.yaml"
        doc = yaml.safe_load(override.read_text())
        assert doc["services"]["api"]["image"] == new
        # An independent change to another service's override is not ours to undo.
        doc["services"]["worker"] = {"image": old}
        override.write_text(yaml.safe_dump(doc))
        execute("rollback")
        verify("3.12")
        assert sibling() == initial
        assert member()["current"] == "3.12"
        actual = yaml.safe_load(override.read_text())
        assert actual["services"] == {"api": {"image": old}, "worker": {"image": old}}
        item["health"] = "/bad"
        configure("apps", item)
        candidate = prepare()
        failure = execute("switch", "failed", candidate=candidate)
        assert failure["recovery"] == "restored", (
            failure["detail"],
            [x["message"] for x in failure["steps"]],
        )
        assert "503" in str(failure["steps"])
        verify("3.12")
        assert sibling() == initial
        assert yaml.safe_load(override.read_text()) == actual
        name = item["runtime"]["project"] + "-solo"
        cid = call(
            "run",
            "--name",
            name,
            "--pull",
            "never",
            "-d",
            old,
            "python",
            "-u",
            "-c",
            "import time;print('standalone-ready');time.sleep(900)",
        )
        try:
            configure(
                "apps",
                dict(
                    id="solo",
                    name="独立容器",
                    host="local",
                    mode="docker",
                    runtime=dict(kind="docker", container=name),
                    control=True,
                ),
                True,
            )
            assert (
                "standalone-ready"
                in checked(client.get("/api/output?app=solo"))["text"]
            )
            for action in ("stop", "start", "restart"):
                done(post("control", app="solo", action=action))
            assert sibling() == initial
        finally:
            call("container", "rm", "-f", cid)
        print(
            "Compose API e2e including HTTP 503 recovery, history, logs, protected sibling and standalone control OK"
        )


if __name__ == "__main__":
    main()
