"""Exercise the real prepare/switch ledger with simulated Linux targets only."""

import secrets
from contextlib import closing
from copy import deepcopy
from types import SimpleNamespace

import pytest
from test_batches import reject, resume, run_wave
from test_release_flow import archive
from test_stages import admin, config, login, post, state, task

from fastlog import compose, delivery, hosts, native
from fastlog.engine import DeployError

APPS = ["canary", "east", "west"]
NEW = "1.5.0"


@pytest.fixture
def fleet(tmp_path, monkeypatch):
    monkeypatch.setenv("FASTLOG_OSS_ADMIN_TOKEN", secrets.token_hex(16))
    monkeypatch.setenv("FASTLOG_OSS_VIEWER_TOKEN", secrets.token_hex(16))
    monkeypatch.setattr(hosts, "test", lambda _: [])
    live = {}
    switches = []
    faults = {}
    images = {}

    def inspect(a, h):
        current = deepcopy(live[a["id"]])
        return dict(
            state="running",
            current=current,
            identity=current.get("identity", ""),
            fingerprint=current["sha"],
            checks=[],
            warnings=[],
        )

    def preview(a, h, pkg, path):
        if a["mode"] == "compose":
            pkg = dict(pkg, sha=pkg["image"].split("@sha256:")[1])
        return dict(**pkg, checks=[], warnings=[], changes=[])

    def prepare(a, h, new, path, work, key, note):
        result = dict(version=new["version"], sha=new["sha"], changes=[])
        if a["mode"] == "python":
            return dict(result, release="r-" + key, content=key, packages={})
        return dict(
            result,
            image=new["image"],
            imageId=images.get(a["id"], "sha256:" + "f" * 64),
            identity=h["id"],
            service="api",
        )

    def switch(a, h, old, new, key, note, verify):
        name = a["id"]
        switches.append(name)
        if name in faults:
            raise DeployError("模拟切换失败", faults[name])
        live[name] = deepcopy(new)
        verify(new["version"])

    for adapter in (native, compose):
        monkeypatch.setattr(adapter, "inspect", inspect)
        monkeypatch.setattr(adapter, "preview", preview)
        monkeypatch.setattr(adapter, "prepare", prepare)
        monkeypatch.setattr(adapter, "validate", lambda *_: None)
        monkeypatch.setattr(adapter, "switch", switch)
    monkeypatch.setattr(delivery.monitor, "_probe", lambda *_: ("ok", 200, "HTTP 200"))
    monkeypatch.setattr(
        delivery.monitor, "version", lambda a, h: live[a["id"]]["version"]
    )
    monkeypatch.setattr(delivery, "verify", lambda *_: "HTTP 200 × 3")
    with closing(login(tmp_path.resolve() / "instance")) as c:
        admin(c)
        config(
            c,
            "settings",
            dict(feature=True, monitor=False, settings={"docker": True}),
            upgrade=True,
        )
        for name in APPS:
            config(
                c,
                "hosts",
                dict(
                    id=name,
                    name=name,
                    ip=name + ".invalid",
                    accounts=["deploy"],
                    docker=True,
                    known_hosts=str(tmp_path.resolve() / "unused"),
                    credentials={
                        "deploy": dict(
                            username="deploy", password_env="FASTLOG_OSS_SSH_TEST"
                        )
                    },
                ),
                creating=True,
            )
        yield SimpleNamespace(
            c=c, live=live, switches=switches, faults=faults, images=images
        )


def prepare_all(fleet, mode, mismatch=""):
    c = fleet.c
    files = {
        "server.py": "print(1)",
        "requirements.lock": "",
        "other/server.py": "print(2)",
        "other/requirements.lock": "",
    }
    package = archive(files)
    candidates = {}
    for i, name in enumerate(APPS):
        changed = mismatch if name == "west" else ""
        version = "1.5.1" if changed == "version" else NEW
        old = dict(version=f"1.4.{i}", sha="a" * 64)
        if mode == "python":
            delivery_spec = dict(
                kind="python_source",
                root="/srv/orders",
                python="/usr/bin/python3",
                dependencies=dict(strategy="stdlib"),
                project_dir="other" if changed == "project_dir" else ".",
            )
            runtime = dict(kind="shell", scripts="/srv/orders/bin")
            old.update(release=f"r-old-{name}", packages={}, content=name)
        else:
            delivery_spec = dict(
                kind="image", repository="orders", platform="linux/amd64"
            )
            runtime = dict(
                kind="compose", directory="/srv/orders", project="orders", service="api"
            )
            old.update(
                image="orders@sha256:" + old["sha"],
                imageId="sha256:" + "b" * 64,
                identity=name,
                service="api",
            )
        fleet.live[name] = old
        config(
            c,
            "apps",
            dict(
                id=name,
                name=name,
                host=name,
                account="deploy",
                mode=mode,
                env="生产",
                probe="http",
                health="/ready",
                version="/version",
                publish=True,
                delivery=delivery_spec,
                runtime=runtime,
            ),
            creating=True,
        )
        if mode == "python":
            data = (
                archive({**files, "server.py": "print(2)"})
                if changed == "content"
                else package
            )
            upload = c.post(
                "/api/packages",
                data={"app": name},
                files={"file": ("orders-1.5.0.zip", data)},
            )
            assert upload.status_code == 200, upload.text
            source = dict(package=upload.json()["id"])
        else:
            if changed == "imageId":
                fleet.images[name] = "sha256:" + "c" * 64
            digest = ("d" if changed == "content" else "e") * 64
            source = dict(image="orders@sha256:" + digest)
        plan = post(c, "preview", app=name, action="prepare", version=version, **source)
        result = task(c, plan)
        assert result["status"] == "success", result
        candidates[name] = result["id"]
    return dict(apps=APPS, candidates=candidates, rev=state(c)["rev"], size=2)


@pytest.mark.parametrize("mode", ["python", "compose"])
def test_switch_candidates_in_order_then_rollback_one_target(fleet, mode):
    c = fleet.c
    request = prepare_all(fleet, mode)
    prior = deepcopy(fleet.live)
    plan = post(c, "batches/preview", **request)
    assert plan["version"] == NEW and plan["confirm"] == "canary"
    assert [t["hostId"] for t in plan["targets"]] == APPS
    assert not fleet.switches and fleet.live == prior
    first = run_wave(c, plan, "waiting", "canary")
    assert fleet.switches == ["canary"]
    assert fleet.live["east"] == prior["east"] and fleet.live["west"] == prior["west"]
    rest = resume(c, first)
    assert rest["confirm"] == "east,west"
    result = run_wave(c, rest, "success", "east,west")
    assert fleet.switches == APPS
    for row in result["targets"]:
        name = row["app"]
        assert row["canRollback"] and not row["canRestore"]
        child = c.get("/api/tasks/" + row["task"]).json()
        assert child["sourceTask"] == request["candidates"][name]
        assert child["action"] == "switch" and child["sha"] == plan["sha"]
        assert child["priorVersion"] == prior[name]["version"]
        assert fleet.live[name]["version"] == NEW
    assert not any(x["candidate"] for x in state(c)["apps"])
    east_task = result["targets"][1]["task"]
    post(
        c,
        "preview",
        400,
        app="east",
        action="rollback",
        fromTask=result["targets"][0]["task"],
    )
    rollback = post(c, "preview", app="east", action="rollback", fromTask=east_task)
    assert task(c, rollback, confirm="east")["status"] == "success"
    assert fleet.live["east"] == prior["east"]
    post(c, "preview", 400, app="east", action="rollback", fromTask=east_task)
    assert fleet.live["canary"]["version"] == fleet.live["west"]["version"] == NEW
    updated = c.get("/api/batches/" + result["id"]).json()
    assert [row["canRollback"] for row in updated["targets"]] == [True, False, True]


@pytest.mark.parametrize(
    "mode,mismatch",
    [
        ("python", "content"),
        ("python", "version"),
        ("python", "project_dir"),
        ("compose", "content"),
        ("compose", "version"),
        ("compose", "imageId"),
    ],
)
def test_reject_different_payload_before_canary(fleet, mode, mismatch):
    request = prepare_all(fleet, mode, mismatch)
    error = post(fleet.c, "batches/preview", 400, **request)
    assert "west" in error["detail"] and "不一致" in error["detail"]
    assert not fleet.switches and not fleet.c.get("/api/batches").json()["batches"]
    assert all(a["candidate"] for a in state(fleet.c)["apps"])
    if mismatch == "project_dir":
        # A settings edit cannot relabel a candidate prepared from another subdirectory.
        west = deepcopy(
            next(a for a in fleet.c.app.state.cfg.doc["apps"] if a["id"] == "west")
        )
        west["delivery"]["project_dir"] = "."
        error = config(fleet.c, "apps", west, code=400)
        assert "候选" in error["detail"]
        assert state(fleet.c)["rev"] == request["rev"]


@pytest.mark.parametrize("change", ["discard", "expired", "drift"])
def test_second_wave_cannot_use_stale_candidates(fleet, change):
    c = fleet.c
    request = prepare_all(fleet, "python")
    plan = post(c, "batches/preview", **request)
    first = run_wave(c, plan, "waiting", "canary")
    second = resume(c, first)
    key = request["candidates"]["west"]
    if change == "discard":
        post(c, "discard", app="west", candidate=key)
    elif change == "expired":
        q = c.app.state.releases
        q.persist(dict(q.tasks[key], candidateUntil=0))
    else:
        fleet.live["west"]["content"] = "unexpected"
    reject(c, "preview", batch=first["id"], rev=state(c)["rev"])
    if change != "drift":
        reject(c, "execute", plan=second["plan"], confirm="east,west")
    assert fleet.switches == ["canary"]
    assert fleet.live["east"]["version"] == "1.4.1"


@pytest.mark.parametrize(
    "mode,recovery", [("python", "restored"), ("compose", "manual")]
)
def test_switch_failure_stops_wave_and_leaves_pending_target_alone(
    fleet, mode, recovery
):
    c = fleet.c
    request = prepare_all(fleet, mode)
    first = run_wave(c, post(c, "batches/preview", **request), "waiting", "canary")
    fleet.faults["east"] = recovery
    result = run_wave(c, resume(c, first), "failed", "east,west")
    assert fleet.switches == ["canary", "east"]
    assert [row["status"] for row in result["targets"]] == [
        "success",
        "failed",
        "pending",
    ]
    assert result["targets"][1]["recovery"] == recovery
    apps = {x["id"]: x for x in state(c)["apps"]}
    assert apps["east"]["needs"] is (recovery == "manual")
    assert apps["west"]["candidate"]["id"] == request["candidates"]["west"]
    assert fleet.live["west"]["version"] == "1.4.2"
    reject(c, "preview", batch=result["id"], rev=state(c)["rev"])


@pytest.mark.parametrize("degraded", ["offline", "version"])
def test_recheck_first_wave_before_continuing(fleet, monkeypatch, degraded):
    c = fleet.c
    request = prepare_all(fleet, "python")
    first = run_wave(c, post(c, "batches/preview", **request), "waiting", "canary")
    if degraded == "offline":
        monkeypatch.setattr(
            delivery.monitor, "_probe", lambda *_: ("ok", 503, "HTTP 503")
        )
    else:
        fleet.live["canary"]["version"] = "1.4.0"
    response = post(c, "batches/preview", 409, batch=first["id"], rev=state(c)["rev"])
    assert "复查" in response["detail"]
    assert fleet.switches == ["canary"]
    assert c.get("/api/batches/" + first["id"]).json()["status"] == "waiting"
