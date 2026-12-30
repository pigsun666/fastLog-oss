"""Exercise v2 API contracts without a Docker engine or network."""

import io
import secrets
import zipfile
from copy import deepcopy

import pytest
import yaml
from fastapi.testclient import TestClient

from fastlog import delivery, native, schema
from fastlog.app import create_app
from fastlog.engine import DeployError
from fastlog.storage import read_json


def post(client, route, code=200, **payload):
    response = client.post("/api/" + route, json=payload)
    assert response.status_code == code, response.text
    return response.json()


def state(client):
    return client.get("/api/state").json()


def config(client, kind, item, action="apply", code=200, **extra):
    return post(
        client,
        "config",
        code,
        kind=kind,
        item=item,
        action=action,
        rev=state(client)["rev"],
        **extra,
    )


def install(client, a):
    config(client, "settings", {"feature": True})
    old = client.app.state.cfg.store.active.read_bytes()
    preview = config(client, "apps", a, "check", creating=True)
    assert preview["upgrade"] and "schema_version" in preview["diff"]
    config(client, "apps", a, "apply", 400, creating=True)
    assert client.app.state.cfg.store.active.read_bytes() == old
    config(client, "apps", a, creating=True, upgrade=True)
    snap = next(client.app.state.cfg.store.home.glob("pre-v2-*"))
    assert (snap / "config/.active.yaml").read_bytes() == old and (
        snap / "COMPLETE"
    ).exists()
    assert state(client)["schema_version"] == 2


def upload(client, name="orders-1.5.0.zip", extra=None, code=200):
    data = io.BytesIO()
    with zipfile.ZipFile(data, "w") as z:
        z.writestr("demo/server.py", "print('orders')")
        z.writestr("demo/requirements.lock", "")
        if extra:
            z.writestr(extra, "deny")
    r = client.post(
        "/api/packages", files={"file": (name, data.getvalue())}, data={"app": "orders"}
    )
    assert r.status_code == code, r.text
    return r.json()


@pytest.fixture
def example(monkeypatch, tmp_path):
    monkeypatch.setattr(schema, "platform", lambda: "mac")
    monkeypatch.setenv("FASTLOG_OSS_ADMIN_TOKEN", secrets.token_hex(14))
    monkeypatch.setenv("FASTLOG_OSS_VIEWER_TOKEN", secrets.token_hex(14))
    host = "local"
    root = tmp_path.resolve() / "business"
    a = dict(
        id="orders",
        name="Orders",
        mode="python",
        host=host,
        env="生产",
        probe="http",
        health="/ready",
        version="/version",
        publish=True,
        delivery=dict(
            kind="python_source",
            root=str(root),
            python=str(tmp_path.resolve() / "interpreter"),
            dependencies=dict(strategy="stdlib"),
        ),
        runtime=dict(kind="shell", scripts=str(root / "bin")),
    )
    live = dict(
        version="1.4.2", sha="a" * 64, release="r-0142", packages={}, content="A"
    )
    monkeypatch.setattr(
        native,
        "inspect",
        lambda *_: dict(
            fingerprint=live["content"],
            state="running",
            current=deepcopy(live),
            warnings=[],
            checks=[],
        ),
    )
    monkeypatch.setattr(delivery.monitor, "_probe", lambda *_: ("ok", 200, "HTTP 200"))
    monkeypatch.setattr(delivery.monitor, "version", lambda *_: live["version"])
    monkeypatch.setattr(
        native,
        "preview",
        lambda a, h, p, path: dict(
            version=p["version"], sha=p["sha"], changes=[], warnings=[], checks=[]
        ),
    )
    monkeypatch.setattr(
        native,
        "prepare",
        lambda a, h, new, path, work, key, note: dict(
            version=new["version"],
            sha=new["sha"],
            content=key,
            packages={},
            changes=[],
            release="r-" + key,
        ),
    )
    monkeypatch.setattr(native, "validate", lambda *_: None)
    monkeypatch.setattr(delivery, "verify", lambda a, h, v, note: "HTTP 200 × 3")

    def switch(a, h, old, new, key, note, verify):
        live.update(new)
        verify(new["version"])

    monkeypatch.setattr(native, "switch", switch)
    return tmp_path.resolve() / "instance", a, live


def login(home):
    return TestClient(create_app(home), headers={"X-FastLog": "1"})


def admin(c):
    post(c, "login", token=c.app.state.sessions.admin)


def task(c, plan, **data):
    r = post(c, "execute", plan=plan["id"], **data)
    c.app.state.releases.thread.join(5)
    detail = c.get("/api/tasks/" + r["id"]).json()
    assert (
        detail["status"] != "running"
        and "_baseline" not in detail
        and "_destination" not in detail
    )
    assert post(c, "execute", plan=plan["id"], **data)["id"] == r["id"]
    return detail


def preview(c, action, **params):
    return post(c, "preview", action=action, app="orders", **params)


def prepare(c):
    p = preview(c, "prepare", package=upload(c)["id"])
    return task(c, p)


def test_migration_resume_rollback_and_session(example):
    home, a, live = example
    with login(home) as c:
        admin(c)
        config(c, "apps", {**a, "_stage": 3}, "draft")
        install(c, a)
        snap = next(home.glob("pre-v2-*"))
        assert read_json(snap / "config/.draft.json")["_stage"] == 3
        assert (
            yaml.safe_load((snap / "config/config.yaml").read_text())["schema_version"]
            == 1
        )
        r = prepare(c)
        assert r["status"] == "success" and live["version"] == "1.4.2"
        assert state(c)["apps"][0]["candidate"]["id"] == r["id"]
        p = preview(c, "switch", candidate=r["id"])
        post(c, "execute", 400, plan=p["id"], confirm="wrong")
        admin(c)
        post(c, "execute", 409, plan=p["id"], confirm="orders")
    with login(home) as c:
        admin(c)
        assert state(c)["apps"][0]["candidate"]["id"] == r["id"]
        p = preview(c, "switch", candidate=r["id"])
        assert task(c, p, confirm="orders")["status"] == "success"
        active = state(c)["apps"][0]
        assert (
            not active["candidate"]
            and active["previous"]["version"] == "1.4.2"
            and live["version"] == "1.5.0"
        )
        r = task(c, preview(c, "rollback"), confirm="orders")
        assert r["action"] == "rollback" and live["version"] == "1.4.2"
        post(c, "login", token=c.app.state.sessions.viewer)
        post(c, "preview", 403, app="orders", action="rollback")
        assert c.get("/api/output?app=orders").status_code == 403


def test_discard_drift_and_recovery_lock(example, monkeypatch):
    home, a, live = example
    with login(home) as c:
        admin(c)
        install(c, a)
        r = prepare(c)
        p = preview(c, "switch", candidate=r["id"])
        post(c, "discard", app="orders", candidate=r["id"])
        post(c, "execute", 400, plan=p["id"], confirm="orders")
        r = prepare(c)
        live["content"] = "different"
        post(c, "preview", 400, app="orders", action="switch", candidate=r["id"])
        assert not state(c)["apps"][0]["needs"]
        live["content"] = "A"

        def lost(*_):
            raise DeployError("服务中断", "manual")

        monkeypatch.setattr(native, "switch", lost)
        fail = task(c, preview(c, "switch", candidate=r["id"]), confirm="orders")
        assert fail["recovery"] == "manual" and state(c)["apps"][0]["needs"]
        post(c, "preview", 409, app="orders", action="prepare")
        post(c, "resolve", task=fail["id"], note="已核实旧进程")
        assert not state(c)["apps"][0]["candidate"] and not state(c)["apps"][0]["needs"]


def test_python_packages_and_v1_gates(example):
    home, a, _ = example
    with login(home) as c:
        admin(c)
        assert state(c)["schema_version"] == 1
        config(c, "apps", {**a, "probe": "tcp"}, "check", 400, creating=True)
        install(c, a)
        for name in [
            "demo/.env",
            "demo/key.pem",
            "demo/.venv/pyvenv.cfg",
            "demo/.git/config",
            "../foo",
        ]:
            upload(c, extra=name, code=400)
        assert upload(c)["kind"] == "python_source"
        config(c, "settings", {"feature": False})
        post(c, "preview", 403, app="orders", action="prepare")


def test_consecutive_readiness_and_version(monkeypatch):
    statuses = iter([200, 503, 200, 200, 200, 200])
    observed = iter(["old", "old", "new", "new", "new"])
    monkeypatch.setattr(
        delivery.monitor, "_probe", lambda *_: ("ok", next(statuses), "probe")
    )
    monkeypatch.setattr(delivery.monitor, "version", lambda *_: next(observed))
    monkeypatch.setattr(delivery.time, "sleep", lambda s: None)
    assert "连续 3 次" in delivery.verify(
        {"timeout": 10, "version": "/version"}, {}, "new", lambda _: None
    )
    assert list(statuses) == []


def test_metadata_edits_and_disable_do_not_strand_a_candidate(example):
    home, a, _ = example
    with login(home) as c:
        admin(c)
        install(c, a)
        r = prepare(c)
        config(c, "settings", {"feature": False})
        post(c, "preview", 403, app="orders", action="switch", candidate=r["id"])
        post(c, "discard", app="orders", candidate=r["id"])
        config(c, "settings", {"feature": True})
        new = prepare(c)
        task(c, preview(c, "switch", candidate=new["id"]), confirm="orders")
        a["delivery"]["keep"] = 4
        a["name"] = "renamed"
        config(c, "apps", a)
        displayed = state(c)["apps"][0]
        assert (
            displayed["current"] == "1.5.0"
            and displayed["previous"]["version"] == "1.4.2"
        )
        assert preview(c, "rollback")["version"] == "1.4.2"


def test_failed_first_switch_shows_verified_original_version(example, monkeypatch):
    home, a, _ = example
    with login(home) as c:
        admin(c)
        install(c, a)
        pending = prepare(c)

        def failed(*args):
            raise DeployError("原版本已恢复", "restored")

        monkeypatch.setattr(native, "switch", failed)
        result = task(
            c, preview(c, "switch", candidate=pending["id"]), confirm="orders"
        )
        assert result["recovery"] == "restored"
        displayed = state(c)["apps"][0]
        assert displayed["current"] == "1.4.2" and not displayed["candidate"]


def test_online_index_requires_review_and_forbids_inline_credentials(example):
    home, _, _ = example
    with login(home) as c:
        admin(c)
        for value in (
            "https://user:pw@mirror.test/simple",
            "http://plain.test",
            "https://mirror.test/?api_key=dummy",
        ):
            config(c, "settings", {"settings": {"python_index": value}}, "check", 400)
        item = {"settings": {"python_index": "https://mirror.test/simple"}}
        assert config(c, "settings", item, "check")["upgrade"]
        config(c, "settings", item, upgrade=True)
        assert state(c)["settings"]["python_index"] == "https://mirror.test/simple"


def test_switch_interruption_after_new_version_is_live(example, monkeypatch):
    home, a, live = example
    with login(home) as c:
        admin(c)
        install(c, a)
        prepared = prepare(c)

        def interrupted(a, h, old, new, *args):
            live.update(new)
            raise DeployError("结果写入前中断", "manual")

        monkeypatch.setattr(native, "switch", interrupted)
        t = task(c, preview(c, "switch", candidate=prepared["id"]), confirm="orders")
        assert "_intended" not in t and t["recovery"] == "manual"
        current = deepcopy(live)
        live["content"] = "unknown"
        post(c, "resolve", 400, task=t["id"], note="现场对象不匹配")
        assert state(c)["apps"][0]["needs"]
        live.update(current)
    with login(home) as c:
        admin(c)
        post(c, "resolve", task=t["id"], note="已复核新进程与实际版本")
        a = state(c)["apps"][0]
        assert not a["needs"] and not a["candidate"]
        assert a["current"] == "1.5.0" and a["previous"]["version"] == "1.4.2"
        detail = c.get("/api/tasks/" + t["id"]).json()
        assert detail["status"] == "success" and detail["originalStatus"] == t["status"]
        assert "_intended" not in detail
        t = task(c, preview(c, "rollback"), confirm="orders")
        assert t["recovery"] == "manual"
        post(c, "resolve", task=t["id"], note="复核回退已生效")
        assert state(c)["apps"][0]["current"] == "1.4.2"


def test_slow_scan_cannot_block_state_or_commit_after_access_change(
    example, monkeypatch
):
    import threading
    from concurrent.futures import ThreadPoolExecutor

    from fastlog import adoption_schema

    home, _, _ = example
    scanning = threading.Event()
    release = threading.Event()

    def probe(snapshot, access, s):
        scanning.set()
        assert release.wait(8)
        return adoption_schema.blocked("测试识别")

    monkeypatch.setattr(adoption_schema, "scan", probe)
    with login(home) as c, ThreadPoolExecutor(max_workers=2) as pool:
        admin(c)
        rev = state(c)["rev"]
        pending = pool.submit(
            c.post,
            "/api/adopt",
            json=dict(
                rev=rev,
                id="existing",
                action="scan",
                spec=dict(id="existing", name="Old app"),
            ),
        )
        try:
            assert scanning.wait(4)
            assert pool.submit(state, c).result(timeout=2)["rev"] == rev
            post(
                c,
                "onboarding",
                rev=rev,
                sourceRoot=(home.parent / "another-source").as_posix(),
            )
        finally:
            release.set()
        assert pending.result(timeout=3).status_code == 409
        assert not state(c)["adoptions"]
