"""Batch releases use disposable sites and, in one test, a socket-pair SSH fixture."""

import threading
from contextlib import closing
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from test_engine_ssh import target as target
from test_release_flow import (
    HEADERS,
    age_package,
    archive,
    body,
    finish,
    post,
    run_cleanup,
    session,
    settings,
    state,
    tasks,
    upload,
)
from test_release_flow import client as client
from test_release_flow import tokens as tokens

from fastlog import config, monitor
from fastlog.storage import read_json, write_json

APPS = ["portal", "east", "west", "north"]


def register(c, **item):
    post(
        c,
        "config",
        action="apply",
        kind="apps",
        rev=state(c)["rev"],
        creating=True,
        item=item,
    )


def sites(c, root, count=2, *, environment="测试", **last):
    root = root.resolve() / "sites"
    root.mkdir()
    settings(c, feature=True, monitor=False)
    for name in APPS[:count]:
        path = root / name
        path.mkdir()
        (path / "index.html").write_text("old-" + name)
        (path / "env.js").write_text(name)
        item = dict(
            id=name,
            name=name,
            mode="site",
            host=state(c)["hosts"][0]["id"],
            env=environment,
            path=str(path),
            keep=[{"path": "env.js", "must": True}],
            publish=True,
            pattern="portal-*.zip",
            filename=name + ".zip",
        )
        if name == APPS[count - 1]:
            item.update(last)
        register(c, **item)
    return root


def request(c, package, **extra):
    current = state(c)
    return {
        "rev": current["rev"],
        "apps": [a["id"] for a in current["apps"]],
        "size": 2,
        "entry": "",
        "package": package["id"],
        **extra,
    }


def start(c, package, **extra):
    return post(c, "batches/preview", **request(c, package, **extra))


def resume(c, batch):
    return post(c, "batches/preview", batch=batch["id"], rev=state(c)["rev"])


def reject(c, route, **payload):
    response = c.post("/api/batches/" + route, json=payload)
    assert response.status_code in (400, 403, 409), response.text
    assert response.json()["detail"]


def run_wave(c, plan, expected, confirm=""):
    started = post(c, "batches/execute", plan=plan["plan"], confirm=confirm)
    worker = c.app.state.releases.thread
    worker.join(15)
    assert not worker.is_alive()
    assert not state(c)["activeTask"]
    current = body(c.get("/api/batches/" + started["id"]))
    assert current["status"] == expected, current
    return current


def read_sites(root, count=2):
    return [(root / name / "index.html").read_text() for name in APPS[:count]]


def test_one_artifact_three_confirmations_independent_tasks_and_restore(
    client, tmp_path
):
    root = sites(client, tmp_path, 4)
    pkg = upload(client)
    plan = start(client, pkg)
    assert plan["wave"] == 1
    assert [row["app"] for row in plan["targets"]] == APPS
    assert [row["wave"] for row in plan["targets"]] == [1, 2, 2, 3]
    assert read_sites(root, 4) == ["old-" + name for name in APPS]
    assert not tasks(client)
    assert not client.app.state.releases.plans
    post(client, "execute", 409, plan=plan["plan"])
    first = run_wave(client, plan, "waiting")
    assert read_sites(root, 4) == ["1.2.3", "old-east", "old-west", "old-north"]
    assert len(tasks(client)) == 1
    second = resume(client, first)
    assert second["wave"] == 2
    rival = resume(client, first)
    middle = run_wave(client, second, "waiting")
    reject(client, "execute", plan=rival["plan"])
    assert middle["id"] == first["id"]
    assert read_sites(root, 4) == ["1.2.3"] * 3 + ["old-north"]
    last = resume(client, middle)
    assert last["wave"] == 3
    done = run_wave(client, last, "success")
    assert read_sites(root, 4) == ["1.2.3"] * 4
    assert [t["id"] for t in body(client.get("/api/batches"))["batches"]] == [
        done["id"]
    ]
    records = list(reversed(tasks(client)))
    assert [t["app"] for t in records] == APPS
    assert [r["task"] for r in done["targets"]] == [t["id"] for t in records]
    for t in records:
        assert t["status"] == "success" and t["batchId"] == done["id"]
        assert t["sha"] == pkg["sha"] and t["canRestore"]
        assert Path(t["backup"], "index.html").read_text() == "old-" + t["app"]
        assert (root / t["app"] / "env.js").read_text() == t["app"]
    # Sharing within a batch must not grant individual access to a sibling's package.
    (source,) = body(client.get("/api/packages?app=portal"))["packages"]
    assert source["published"] and source["app"] == "portal"
    assert not body(client.get("/api/packages?app=east"))["packages"]
    post(client, "preview", 400, app="east", package=pkg["id"])
    restore = post(client, "preview", app="east", backup=records[1]["id"])
    finish(client, post(client, "execute", plan=restore["id"]))
    assert read_sites(root, 4) == ["1.2.3", "old-east", "1.2.3", "1.2.3"]


def test_failed_target_recovers_locally_then_halts_the_wave(
    client, tmp_path, monkeypatch
):
    root = sites(client, tmp_path, 4)
    first = run_wave(client, start(client, upload(client)), "waiting")
    calls = []

    def verify(app, host):
        value = (root / app["id"] / "index.html").read_text()
        calls.append((app["id"], value))
        if value == "1.2.3":
            raise RuntimeError("HTTP 503")
        return "HTTP 200"

    monkeypatch.setattr(monitor, "verify", verify)
    failed = run_wave(client, resume(client, first), "failed")
    assert calls == [("east", "1.2.3"), ("east", "old-east")]
    assert read_sites(root, 4) == ["1.2.3", "old-east", "old-west", "old-north"]
    bad, good = tasks(client)
    assert bad["status"] == "failed" and bad["recovery"] == "restored"
    assert good["status"] == "success"
    assert all(not row.get("task") for row in failed["targets"][2:])
    reject(client, "preview", batch=failed["id"], rev=state(client)["rev"])


def test_production_requires_exact_ids_for_each_wave(client, tmp_path):
    root = sites(client, tmp_path, 3, environment="生产")
    plan = start(client, upload(client))
    assert plan["confirm"] == "portal"
    reject(client, "execute", plan=plan["plan"], confirm="east,west")
    assert not tasks(client)
    batch = run_wave(client, plan, "waiting", "portal")
    next_plan = resume(client, batch)
    assert next_plan["confirm"] == "east,west"
    for wrong in ("", "portal", "east", "west,east"):
        reject(client, "execute", plan=next_plan["plan"], confirm=wrong)
    assert read_sites(root, 3) == ["1.2.3", "old-east", "old-west"]
    run_wave(client, next_plan, "success", "east,west")
    assert read_sites(root, 3) == ["1.2.3"] * 3


def test_admin_session_required_and_stopped_wave_cannot_be_replayed(
    client, tmp_path, tokens
):
    root = sites(client, tmp_path)
    package = upload(client)
    plan = start(client, package)
    with closing(TestClient(client.app, headers=HEADERS)) as other:
        body(other.get("/api/batches"), 401)
        post(other, "login", token=tokens[0])
        post(other, "batches/execute", 409, plan=plan["plan"])
        first = run_wave(client, plan, "waiting")
        post(other, "logout")
        post(other, "login", token=tokens[1])
        body(other.get("/api/batches"), 403)
        body(other.get("/api/batches/" + first["id"]), 403)
        post(other, "batches/preview", 403, **request(client, package))
        post(other, "batches/execute", 403, plan=plan["plan"])
        post(other, "batches/stop", 403, batch=first["id"])
    pending = resume(client, first)
    post(client, "batches/stop", batch=first["id"])
    assert body(client.get("/api/batches/" + first["id"]))["status"] == "stopped"
    reject(client, "execute", plan=pending["plan"])
    reject(client, "preview", batch=first["id"], rev=state(client)["rev"])
    assert read_sites(root) == ["1.2.3", "old-east"]
    assert len(tasks(client)) == 1


@pytest.mark.parametrize(
    "invalid",
    [
        {"apps": ["portal"]},
        {"apps": ["portal", "portal"]},
        {"apps": ["east", "portal"]},
        {"apps": ["portal", "missing"]},
        {"size": 0},
        {"size": True},
        {"size": 999},
        {"rev": "stale"},
        {"entry": "missing"},
    ],
)
def test_refuse_invalid_batch_before_writing(client, tmp_path, invalid):
    root = sites(client, tmp_path)
    reject(client, "preview", **request(client, upload(client), **invalid))
    assert not tasks(client) and read_sites(root) == ["old-portal", "old-east"]


@pytest.mark.parametrize(
    "change",
    [{"publish": False}, {"env": "生产"}, {"pattern": "unrelated-*.zip"}],
)
def test_all_apps_must_allow_the_same_release(client, tmp_path, change):
    root = sites(client, tmp_path, 3, **change)
    reject(client, "preview", **request(client, upload(client)))
    assert not tasks(client)
    assert read_sites(root, 3) == ["old-portal", "old-east", "old-west"]


@pytest.mark.parametrize(
    "change", ["expiry", "package", "target", "permissions", "yaml"]
)
def test_confirm_rechecks_before_switch(client, tmp_path, change):
    root = sites(client, tmp_path)
    pkg = upload(client)
    plan = start(client, pkg)
    live = root / "portal" / "index.html"
    q = client.app.state.releases
    if change == "expiry":
        q.batches.plans[plan["plan"]]["expires"] = 0
    elif change == "package":
        q.packages.path(pkg).write_bytes(archive({"index.html": "different"}))
    elif change == "target":
        live.write_text("manually edited")
    elif change == "permissions":
        settings(client, feature=False)
    else:
        with q.store.config.open("ab") as f:
            f.write(b"\n# pending\n")
    reject(client, "execute", plan=plan["plan"])
    assert not tasks(client)
    assert read_sites(root) == [
        "manually edited" if change == "target" else "old-portal",
        "old-east",
    ]


def test_pending_batch_protects_source_from_cleanup(client, tmp_path):
    sites(client, tmp_path)
    package = upload(client)
    other = upload(client, "1.2.4")
    plan = start(client, package)
    held = age_package(client, package)
    expired = age_package(client, other)
    run_cleanup(client)
    assert held.exists() and not expired.exists()
    run_wave(client, plan, "waiting")


def test_restart_never_runs_an_unconfirmed_or_interrupted_wave(tmp_path, tokens):
    with session(tmp_path) as c:
        post(c, "login", token=tokens[0])
        if state(c)["runtime"] == "docker":
            pytest.skip("Native site targets required")
        root = sites(c, tmp_path)
        batch = run_wave(c, start(c, upload(c)), "waiting")
        pending = resume(c, batch)
        ledger = c.app.state.cfg.store.data / "batches" / (batch["id"] + ".json")
    with session(tmp_path) as c:
        post(c, "login", token=tokens[0])
        assert body(c.get("/api/batches/" + batch["id"]))["status"] == "waiting"
        reject(c, "execute", plan=pending["plan"])
        assert resume(c, batch)["wave"] == 2
        assert len(tasks(c)) == 1
        assert read_sites(root) == ["1.2.3", "old-east"]
    write_json(ledger, {**read_json(ledger), "status": "running"})
    with session(tmp_path) as c:
        post(c, "login", token=tokens[0])
        assert body(c.get("/api/batches/" + batch["id"]))["status"] == "interrupted"
        assert read_json(ledger)["status"] == "interrupted"
        assert c.app.state.releases.thread is None and len(tasks(c)) == 1
        assert read_sites(root) == ["1.2.3", "old-east"]


def add_ssh(client, tmp_path, monkeypatch):
    monkeypatch.setattr(config.hosts, "test", lambda h: [])
    post(
        client,
        "config",
        action="apply",
        kind="hosts",
        creating=True,
        rev=state(client)["rev"],
        item=dict(
            id="fake",
            name="SSH fixture",
            ip="test.invalid",
            accounts=["deploy"],
            credentials={
                "deploy": {"username": "deploy", "password_env": "FASTLOG_OSS_SSH_TEST"}
            },
            known_hosts=str(tmp_path.resolve() / "unused"),
        ),
    )


def test_local_then_ssh_use_separate_targets_and_backups(
    client, tmp_path, target, monkeypatch
):
    local = sites(client, tmp_path, count=1)
    remote, _ = target
    web = remote / "web"
    web.mkdir()
    (web / "index.html").write_text("remote old")
    add_ssh(client, tmp_path, monkeypatch)
    register(
        client,
        id="east",
        name="Remote",
        mode="site",
        host="fake",
        account="deploy",
        path="/test/web",
        pattern="portal-*.zip",
        filename="remote.zip",
        publish=True,
    )
    batch = run_wave(client, start(client, upload(client)), "waiting")
    assert read_sites(local, 1) == ["1.2.3"]
    assert (web / "index.html").read_text() == "remote old"
    done = run_wave(client, resume(client, batch), "success")
    assert (web / "index.html").read_text() == "1.2.3"
    ssh_job, local_job = tasks(client)
    assert ssh_job["hostId"] == "fake" and ssh_job["canRestore"]
    assert ssh_job["id"] == done["targets"][1]["task"]
    assert (
        remote / Path(ssh_job["backup"]).name / "index.html"
    ).read_text() == "remote old"
    assert Path(local_job["backup"], "index.html").read_text() == "old-portal"


def test_ssh_jar_checks_each_service_before_changing_it(
    tmp_path, tokens, target, monkeypatch
):
    remote, service = target
    with session(tmp_path) as c:
        post(c, "login", token=tokens[0])
        settings(c, feature=True, monitor=False)
        add_ssh(c, tmp_path, monkeypatch)
        for name in APPS[:2]:
            (remote / (name + ".jar")).write_bytes(b"original")
            register(
                c,
                id=name,
                name=name,
                mode="systemd",
                host="fake",
                account="deploy",
                path="/test/" + name + ".jar",
                unit=name + ".service",
                pattern="portal-*.jar",
                filename=name + ".jar",
                publish=True,
            )
        pkg = upload(c, jar=True)
        plan = start(c, pkg)
        assert service["actions"] == []
        first = run_wave(c, plan, "waiting")
        assert service["actions"] == ["stop", "start"]
        assert (
            remote / "portal.jar"
        ).read_bytes() == c.app.state.releases.packages.path(pkg).read_bytes()
        assert (remote / "east.jar").read_bytes() == b"original"
        pending = resume(c, first)
        service["active"] = False
        reject(c, "execute", plan=pending["plan"])
        assert service["actions"] == ["stop", "start"]
        assert (remote / "east.jar").read_bytes() == b"original"


@pytest.mark.parametrize("intervention", ["stop", "edit"])
def test_busy_wave_respects_stop_or_late_change_between_targets(
    client, tmp_path, monkeypatch, intervention
):
    root = sites(client, tmp_path, 3)
    first = run_wave(client, start(client, upload(client)), "waiting")
    pending = resume(client, first)
    entered, proceed = threading.Event(), threading.Event()

    def verify(app, host):
        assert app["id"] == "east"
        entered.set()
        assert proceed.wait(10)
        return "verified"

    monkeypatch.setattr(monitor, "verify", verify)
    worker = None
    try:
        active = post(client, "batches/execute", plan=pending["plan"])
        worker = client.app.state.releases.thread
        assert entered.wait(5)
        assert active["status"] == "running"
        duplicate = post(client, "batches/execute", plan=pending["plan"])
        assert duplicate["id"] == first["id"]
        assert state(client)["activeTask"] == active["targets"][1]["task"]
        post(client, "config", 409, action="cleanup", rev=state(client)["rev"])
        if intervention == "stop":
            stopping = post(client, "batches/stop", batch=first["id"])
            assert stopping["stopRequested"]
        else:
            (root / "west" / "index.html").write_text("operator change")
    finally:
        proceed.set()
        if worker:
            worker.join(15)
    batch = body(client.get("/api/batches/" + first["id"]))
    assert batch["status"] == ("stopped" if intervention == "stop" else "failed")
    assert read_sites(root, 3) == [
        "1.2.3",
        "1.2.3",
        "old-west" if intervention == "stop" else "operator change",
    ]
    assert len(tasks(client)) == 2 and not state(client)["activeTask"]


def test_waiting_batch_detects_drift_and_conflicting_plans(client, tmp_path):
    root = sites(client, tmp_path)
    pkg = upload(client)
    first = run_wave(client, start(client, pkg), "waiting")
    reject(client, "preview", **request(client, pkg))
    (root / "east" / "index.html").write_text("changed")
    reject(client, "preview", batch=first["id"], rev=state(client)["rev"])
    assert len(tasks(client)) == 1 and read_sites(root) == ["1.2.3", "changed"]
