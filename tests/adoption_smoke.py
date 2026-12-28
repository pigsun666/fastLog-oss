"""Full local HTTP lifecycle, separate fixture projects and isolated Docker trials."""

import os
import secrets
import sys
import tempfile
from pathlib import Path
from unittest.mock import patch

from fastapi.testclient import TestClient

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from adopt_compose_smoke import fixture
from adopt_python_smoke import demo

from fastlog.app import create_app


def exercise(spec, source, managed=None, **options):
    appid = spec["id"]
    with (
        tempfile.TemporaryDirectory() as td,
        patch.dict(os.environ, FASTLOG_OSS_ADMIN_TOKEN=secrets.token_hex(25)),
    ):
        home = Path(td).resolve()
        with TestClient(create_app(home), headers={"X-FastLog": "1"}) as client:

            def api(name, status=200, **data):
                resp = client.post("/api/" + name, json=data)
                assert resp.status_code == status, (
                    name,
                    resp.status_code,
                    resp.text[:250],
                )
                return resp.json()

            def state():
                return client.get("/api/state").json()

            def rev():
                return state()["rev"]

            def onboarding(action, **data):
                return api("adopt", id=appid, action=action, rev=rev(), **data)

            def step(op, expected):
                plan = onboarding("preview", op=op)
                payload = dict(
                    action="execute",
                    id=appid,
                    rev=rev(),
                    ack=True,
                    plan=plan["plan"],
                    confirm=appid,
                )
                receipt = api("adopt", **payload)
                assert api("adopt", **payload)["job"] == receipt["job"]
                client.app.state.adoption.thread.join(200)
                rec = state()["adoptions"][0]
                print(op, rec["stage"], rec["error"], rec["outcome"], flush=True)
                assert (
                    not rec["busy"] and not rec["error"] and rec["stage"] == expected
                ), rec["events"][-6:]
                assert api("adopt", **payload)["job"] == receipt["job"]

            def release(action, **args):
                plan = api("preview", action=action, app=appid, **args)
                t = api("execute", plan=plan["id"], confirm=appid)
                client.app.state.releases.thread.join(210)
                rec = client.get("/api/tasks/" + t["id"]).json()
                print(action, rec["status"], rec["detail"], flush=True)
                assert rec["status"] == "success", rec["steps"][-5:]
                return t["id"]

            api("login", token=client.app.state.sessions.admin)
            api(
                "config",
                kind="settings",
                action="apply",
                item={"feature": True, "settings": {"docker": True}},
                rev=rev(),
                upgrade=True,
            )
            api("policy", checks=2, interval=1, rev=rev())
            api(
                "onboarding",
                rev=rev(),
                trial=True,
                adopt=True,
                host=spec["host"],
                account=spec["account"],
                sourceRoot=str(source),
                managedRoot=str(managed) if managed else "",
            )
            onboarding("draft", spec=spec)
            result = onboarding("scan", spec=spec)
            print("scan", result["report"]["blockers"], flush=True)
            assert result["report"]["canAdopt"]
            onboarding("observe")
            assert state()["apps"][0]["mode"] == "none"
            step("trial", "passed")
            step("prepare", "ready")
            step("adopt", "managed")
            assert not state()["apps"][0]["publish"]
            assert (
                state()["schema_version"] == 3
                and next(home.glob("pre-v3-*/COMPLETE")).exists()
            )
            a = dict(client.app.state.cfg.doc["apps"][0], publish=True)
            api("config", kind="apps", action="apply", item=a, rev=rev())
            if managed:
                package = source / "packages/orders-1.5.0.zip"
                resp = client.post(
                    "/api/packages",
                    data={"app": appid},
                    files={"file": (package.name, package.read_bytes())},
                )
                assert resp.status_code == 200, resp.text
                args = dict(package=resp.json()["id"], version="1.5.0")
            else:
                args = dict(image=options["image"], version="3.13")
            candidate = release("prepare", **args)
            release("switch", candidate=candidate)
            assert state()["apps"][0]["current"] == args["version"]
            onboarding("preview", op="undo", status=400)
            release("rollback")
            step("undo", "returned")
            a = state()["apps"][0]
            assert a["mode"] == "none" and not a["publish"] and not a["control"]
        # Reopening uses the existing instance and confirms the history survives.
        with TestClient(create_app(home), headers={"X-FastLog": "1"}) as client:
            api("login", token=client.app.state.sessions.admin)
            assert state()["adoptions"][0]["stage"] == "returned"


if __name__ == "__main__":
    if "--compose" not in sys.argv:
        with demo() as (base, app):
            exercise(app, base / "adopt/legacy", base / "adopt/managed")
            print("PASS HTTP Python adoption", flush=True)
    if "--python" not in sys.argv:
        with fixture() as c:
            exercise(c.spec, c.root, image=c.new)
            assert c.sibling() == c.initial
            c.verify()
            print("PASS HTTP Compose adoption and protected sibling", flush=True)
