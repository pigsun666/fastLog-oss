"""Onboarding HTTP flows with an in-memory service and a disposable instance."""

from __future__ import annotations

import os
import secrets
import time
from contextlib import contextmanager
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient

from fastlog import adopt_compose, adoption_schema, monitor, schema, trial
from fastlog.app import create_app
from fastlog.engine_io import Endpoint

pytestmark = pytest.mark.skipif(
    os.name == "nt", reason="Onboarding requires POSIX paths"
)


class Service:
    """Never invoke a process, an HTTP probe, an SSH connection or an engine."""

    def __init__(self):
        self.actions = []
        self.live = "original"
        self.fingerprint = "initial"
        self.fail_after_adopt = False

    def discover(self, spec, host):
        return spec

    def inspect(self, spec, host):
        return dict(
            identity="demo-engine/shop",
            fingerprint=self.fingerprint,
            app=adopt_compose._app(spec),
            version=spec["release"],
            canTrial=True,
            canAdopt=True,
            blockers=[],
            evidence=[],
            bindingOnly=False,
        )

    def trial(self, spec, host, report, ctx):
        self.actions.append("trial")
        return dict(version=spec["release"], checks=ctx.policy["checks"])

    def prepare(self, spec, host, report, ctx):
        self.actions.append("prepare")
        return {"version": spec["release"], "marker": "private-baseline"}

    def adopt(self, spec, host, report, baseline, ctx):
        self.actions.append("adopt")
        self.live = "managed"
        if self.fail_after_adopt:
            raise OSError("simulated interruption after switching")

    def undo(self, spec, host, report, baseline, ctx):
        self.actions.append("undo")
        self.live = "original"

    def reconcile(self, spec, host, report, baseline, ctx):
        self.actions.append("reconcile")
        assert baseline["marker"] == "private-baseline"
        return self.live


class Session:
    def __init__(self, client, service, source):
        self.client = client
        self.manager = client.app.state.adoption
        self.service = service
        self.source = source
        self.spec = dict(
            id="shop",
            name="Shop",
            kind="compose",
            env="生产",
            directory=str(source),
            port=18081,
            internalPort=8080,
            project="shop",
            service="api",
            files=["compose.yaml"],
            repository="shop/api",
            platform="linux/amd64",
            release="2.3",
            stateless=True,
        )

    def state(self):
        response = self.client.get("/api/state")
        assert response.status_code == 200
        return response.json()

    def post(self, route, code=200, **data):
        response = self.client.post("/api/" + route, json=data)
        assert response.status_code == code, response.text
        return response.json()

    def permissions(self, trial=True, adopt=True, root=None):
        return self.post(
            "onboarding",
            rev=self.state()["rev"],
            sourceRoot=str(root or self.source),
            trial=trial,
            adopt=adopt,
        )

    def command(self, action, code=200, **kwargs):
        return self.post(
            "adopt", code, rev=self.state()["rev"], action=action, id="shop", **kwargs
        )

    def scan(self):
        self.permissions()
        self.command("draft", spec=self.spec)
        return self.command("scan", spec=self.spec)

    def preview(self, op, code=200):
        return self.command("preview", code, op=op)

    def execute(self, plan, code=200, **overrides):
        data = dict(
            plan=plan["plan"],
            ack=True,
            confirm="shop",
            reason="已核对服务身份及启动入口",
        )
        return self.command("execute", code, **{**data, **overrides})

    def step(self, op, expected):
        plan = self.preview(op)
        self.execute(plan)
        thread = self.manager.thread
        thread.join(5)
        assert not thread.is_alive()
        record = self.state()["adoptions"][0]
        assert record["stage"] == expected and not record["busy"], record["events"][-3:]
        assert bool(record["error"]) == (expected == "manual")
        assert not {"baseline", "resources", "proof", "binding"} & record.keys()
        return record

    def ready(self):
        self.scan()
        self.command("observe")
        self.step("trial", "passed")
        self.step("prepare", "ready")


@pytest.fixture
def site(tmp_path, monkeypatch):
    monkeypatch.setattr(schema, "platform", lambda: "mac")
    for method in ("start", "stop", "refresh"):
        monkeypatch.setattr(monitor.Monitor, method, lambda self: None)
    monkeypatch.setattr(
        Endpoint,
        "command",
        lambda *args, **kwargs: pytest.fail("unexpected target command"),
    )
    monkeypatch.setattr(
        monitor, "_probe", lambda *args, **kwargs: pytest.fail("unexpected probe")
    )
    monkeypatch.setattr(
        monitor,
        "version",
        lambda *args, **kwargs: pytest.fail("unexpected version probe"),
    )
    admin = secrets.token_hex(20)
    viewer = secrets.token_hex(20)
    monkeypatch.setenv("FASTLOG_OSS_ADMIN_TOKEN", admin)
    monkeypatch.setenv("FASTLOG_OSS_VIEWER_TOKEN", viewer)
    service = Service()
    monkeypatch.setattr(adoption_schema, "adapter", lambda spec: service)
    home = tmp_path.resolve() / "instance"
    src = tmp_path.resolve() / "shop"
    src.mkdir()
    other = src.with_name("other")
    other.mkdir()

    @contextmanager
    def open_site():
        with TestClient(create_app(home), headers={"X-FastLog": "1"}) as client:
            session = Session(client, service, src)
            session.post("login", token=admin)
            yield session

    return SimpleNamespace(open=open_site, other=other, viewer=viewer, admin=admin)


@pytest.fixture
def api(site):
    with site.open() as session:
        session.post(
            "config",
            kind="settings",
            action="apply",
            rev=session.state()["rev"],
            item={"feature": True, "settings": {"docker": True}},
            upgrade=True,
        )
        yield session


def test_authorization_requires_admin_independent_grants_and_approved_root(api, site):
    api.permissions(root=site.other)
    api.command("scan", 400, spec=api.spec)
    api.permissions(trial=False, adopt=True)
    api.command("scan", spec=api.spec)
    api.preview("trial", 400)
    api.permissions(trial=True, adopt=False)
    api.step("trial", "passed")
    api.preview("prepare", 400)
    api.permissions(root=site.other)
    api.preview("prepare", 400)
    assert api.service.actions == ["trial"]
    api.post("logout")
    api.post("adopt", 401, action="scan", id="shop", spec=api.spec)
    api.post("login", token=site.viewer)
    api.post("adopt", 403, action="scan", id="shop", spec=api.spec)
    api.post("onboarding", 403, trial=True)
    assert not {"onboarding", "adoptions"} & api.state().keys()


def test_compose_scan_cannot_use_docker_before_global_grant(site):
    with site.open() as s:
        s.permissions()
        s.command("scan", 400, spec=s.spec)
        assert not s.state()["adoptions"] and not s.service.actions


def test_production_confirmation_is_explicit_expiring_and_session_bound(api, site):
    api.ready()
    plan = api.preview("adopt")
    api.execute(plan, 400, ack=False)
    api.execute(plan, 400, confirm="different")
    api.manager.plans[plan["plan"]]["expires"] = time.time() - 1
    api.execute(plan, 400)
    plan = api.preview("adopt")
    api.post("logout")
    api.post("login", token=site.admin)
    api.execute(plan, 400)
    plan = api.preview("adopt")
    api.permissions(adopt=False)
    api.execute(plan, 400)
    api.preview("adopt", 400)
    assert api.service.actions == ["trial", "prepare"]


def test_expired_evidence_requires_new_trial_and_stale_target_cannot_switch(api):
    api.scan()
    api.step("trial", "passed")
    api.manager.records["shop"]["trialAt"] = int(time.time()) - 86401
    api.preview("prepare", 400)
    api.step("trial", "passed")
    api.step("prepare", "ready")
    api.service.fingerprint = "replaced"
    plan = api.preview("adopt")
    api.execute(plan)
    api.manager.thread.join(5)
    r = api.state()["adoptions"][0]
    assert r["stage"] == "ready" and r["error"] and not r["busy"]
    assert "adopt" not in api.service.actions


def test_ambiguous_live_change_is_frozen_until_authorized_reconciliation(api, site):
    api.ready()
    api.service.fail_after_adopt = True
    api.step("adopt", "manual")
    assert api.state()["apps"][0]["needs"]
    api.command("delete", 400)
    api.command("scan", 400, spec=api.spec)
    api.preview("adopt", 400)
    api.preview("detach", 400)
    api.permissions(adopt=False)
    api.preview("reconcile", 400)
    api.permissions(root=site.other)
    api.preview("reconcile", 400)
    api.permissions()
    api.execute(api.preview("reconcile"), 400, reason=" ")
    api.service.live = "unknown"
    api.step("reconcile", "manual")
    api.service.live = "managed"
    api.step("reconcile", "managed")
    app = api.state()["apps"][0]
    assert app["mode"] == "compose" and not app["needs"]
    assert not app["publish"] and not app["control"]
    assert api.service.actions == [
        "trial",
        "prepare",
        "adopt",
        "reconcile",
        "reconcile",
    ]


def test_restart_recovers_inflight_adoption_without_replaying_switch(site):
    with site.open() as s:
        s.post(
            "config",
            kind="settings",
            action="apply",
            rev=s.state()["rev"],
            item={"feature": True, "settings": {"docker": True}},
            upgrade=True,
        )
        s.ready()
        # Simulate the process exiting between the physical switch and config commit.
        r = s.manager.records["shop"]
        r.update(busy="adopt", lastOp="adopt", previousStage="ready")
        s.manager.write(r, True)
        s.service.live = "managed"
        before = list(s.service.actions)
    with site.open() as reopened:
        record = reopened.state()["adoptions"][0]
        assert record["stage"] == "manual" and not record["busy"]
        assert reopened.service.actions == before
        reopened.step("reconcile", "managed")
        assert reopened.service.actions == before + ["reconcile"]
        assert reopened.state()["apps"][0]["current"] == "2.3"
    with site.open() as again:
        assert again.state()["adoptions"][0]["stage"] == "managed"
        assert again.service.actions == before + ["reconcile"]


def test_expired_undo_still_allows_detach_without_service_changes(api):
    api.ready()
    api.step("adopt", "managed")
    api.manager.records["shop"]["undoUntil"] = int(time.time()) - 1
    api.preview("undo", 400)
    api.step("detach", "detached")
    assert api.service.live == "managed" and api.service.actions == [
        "trial",
        "prepare",
        "adopt",
    ]
    app = api.state()["apps"][0]
    assert app["mode"] == "none" and not app["publish"] and not app["control"]


def test_undo_returns_original_entry_and_revokes_the_management_binding(api):
    api.ready()
    api.step("adopt", "managed")
    api.step("undo", "returned")
    api.preview("undo", 400)
    app = api.state()["apps"][0]
    assert app["mode"] == "none" and not app.get("adoption") and app["monitor"]
    assert api.service.live == "original" and api.service.actions.count("undo") == 1


def test_interrupted_trial_never_removes_a_different_container_with_same_label(
    api, monkeypatch
):
    api.scan()
    record = api.manager.records["shop"]
    active = "a" * 64
    found = ["b" * 64]
    removed = []
    record.update(
        busy="trial",
        lastOp="trial",
        previousStage="review",
        resources=dict(
            trialName="fltrial-example", trialOwner="example", trialId=active
        ),
    )
    api.manager.write(record, True)
    api.manager.recover()

    def lookup(fs, argv):
        assert argv[0] == "fake-engine" and argv[1:3] == ["container", "ls"]
        assert argv[-1] == "label=" + trial.LABEL + "=example"
        return 0, found[0]

    monkeypatch.setattr(trial, "docker", lambda fs: ["fake-engine"])
    monkeypatch.setattr(Endpoint, "command", lookup)
    monkeypatch.setattr(
        trial, "remove", lambda fs, cid, key: removed.append((cid, key))
    )
    api.step("reconcile", "manual")
    assert not removed
    found[0] = active
    api.step("reconcile", "review")
    assert removed == [(active, "example")]
    assert not api.manager.records["shop"]["resources"] and not api.service.actions


def test_identical_request_returns_the_original_job_but_cannot_replay_it(api):
    api.scan()
    plan = api.preview("trial")
    request = dict(
        id="shop", action="execute", plan=plan["plan"], rev=api.state()["rev"], ack=True
    )
    receipt = api.post("adopt", **request)
    retry = api.post("adopt", **request)
    assert receipt["job"] == retry["job"]
    api.manager.thread.join(4)
    assert api.post("adopt", **request)["job"] == receipt["job"]
    api.post("adopt", 400, **{**request, "rev": api.state()["rev"]})
    assert api.service.actions == ["trial"]


def test_second_python_root_on_alias_does_not_allow_claiming_same_source(api):
    api.scan()
    original = api.manager.records["shop"]
    original["report"].update(identity="python:root-A", sourceIdentity="python:source")
    attempt = dict(
        id="another",
        spec={},
        report=dict(identity="python:root-B", sourceIdentity="python:source"),
    )
    with pytest.raises(ValueError, match="同一运行身份"):
        api.manager.exclusive(attempt, api.manager.cfg.doc)


def test_same_business_label_does_not_authorize_undo_of_distinct_release(
    api, monkeypatch
):
    api.ready()
    api.step("adopt", "managed")
    monkeypatch.setattr(
        api.manager.q.stages, "lineage", lambda *args: [{"id": "new-release"}]
    )
    api.preview("undo", 400)
    assert api.service.live == "managed"


def test_config_commit_loss_cannot_replay_a_live_switch(api, monkeypatch):
    api.ready()

    def fail_commit(*args):
        raise OSError("write interrupted")

    with monkeypatch.context() as patch:
        patch.setattr(api.manager.cfg, "commit", fail_commit)
        api.step("adopt", "manual")
    assert api.service.live == "managed"
    assert api.state()["apps"][0]["mode"] == "none"
    api.step("reconcile", "managed")
    assert api.state()["apps"][0]["mode"] == "compose"
    assert api.service.actions.count("adopt") == 1


def test_stop_is_scoped_to_running_trial_and_never_grants_adoption(api, monkeypatch):
    import threading

    api.scan()
    started = threading.Event()

    def wait_for_stop(s, h, report, ctx):
        started.set()
        assert ctx.manager.stop.wait(5)
        assert ctx.cancelled()
        return {}

    monkeypatch.setattr(api.service, "trial", wait_for_stop)
    api.execute(api.preview("trial"))
    assert started.wait(3)
    api.command("stop")
    api.manager.thread.join(5)
    record = api.state()["adoptions"][0]
    assert record["stage"] == "review" and not record["trial"]
    api.preview("prepare", 400)
    api.command("stop", 400)
    assert not api.service.actions


def test_dockerfile_alone_does_not_override_python_and_ambiguity_blocks_trial(
    api, monkeypatch
):
    api.permissions()
    (api.source / "server.py").write_text("raise AssertionError()")
    (api.source / "Dockerfile").write_text("FROM scratch")
    spec = {**api.spec, "kind": "auto", "project": "", "service": "", "files": []}
    monkeypatch.setattr(
        api.service, "inspect", lambda s, h: adoption_schema.blocked("需核实原入口")
    )
    found = api.command("scan", spec=spec)
    assert found["spec"]["kind"] == "python"
    assert any("Dockerfile" in row["value"] for row in found["report"]["evidence"])
    (api.source / "compose.yaml").write_text("services: {}")
    ambiguous = api.command("scan", spec=spec)
    assert ambiguous["spec"]["kind"] == "auto" and not ambiguous["report"]["canTrial"]
    assert "两类部署" in ambiguous["report"]["blockers"][0]
    api.preview("trial", 400)
    assert not api.service.actions


def _location(api, **kwargs):
    return dict(host="local", account=schema.LOCAL, directory=str(api.source), **kwargs)


def test_locate_only_reviews_files_without_creating_records(api, site):
    where = _location(api)
    api.command("locate", 400, location=where)
    api.permissions(trial=False, adopt=False)
    rev = api.state()["rev"]
    api.command("locate", 400, location=dict(where, directory=str(site.other)))
    api.command("locate", 400, location=dict(where, allowStatus=True))
    assert api.command("locate", location=where) == {"kind": "unknown"}
    (api.source / "main.py").write_text("raise AssertionError")
    (api.source / "VERSION").write_text("1.2.3")
    assert api.command("locate", location=where) == dict(
        kind="python", entries=["main.py"], fileVersion="1.2.3"
    )
    (api.source / "app.py").touch()
    assert api.command("locate", location=where)["entries"] == ["app.py", "main.py"]
    (api.source / "compose.yaml").touch()
    assert api.command("locate", location=where) == {"kind": "mixed"}
    assert (
        api.command("locate", location=dict(where, kind="python"))["kind"] == "python"
    )
    state = api.state()
    assert state["rev"] == rev and not state["adoptions"] and not state["apps"]


def test_locate_compose_requires_grant_before_listing_services(site, monkeypatch):
    with site.open() as api:
        api.permissions(trial=False, adopt=False)
        (api.source / "compose.yaml").touch()
        api.command("locate", 400, location=_location(api))
        api.post(
            "config",
            kind="settings",
            action="apply",
            rev=api.state()["rev"],
            item={"settings": {"docker": True}},
            upgrade=True,
        )

        def list_services(spec, host, *, list_services):
            assert list_services and not spec["allowStatus"]
            return [dict(project="shop", service="api", ports=[[18080, 8080]])]

        monkeypatch.setattr(adopt_compose, "discover", list_services)
        r = api.command("locate", location=_location(api))
        assert r["services"][0]["ports"] == [[18080, 8080]]
        assert not api.state()["adoptions"]


def test_state_explains_why_host_and_trial_must_be_checked_again(api):
    api.scan()
    assert "reviewNeeded" not in api.state()["adoptions"][0]
    record = api.manager.records["shop"]
    saved = record["hostFingerprint"]
    record["hostFingerprint"] = "previous-host"
    view = api.state()["adoptions"][0]
    assert view["reviewNeeded"] == "host" and "hostFingerprint" not in view
    api.preview("trial", 400)
    record["hostFingerprint"] = saved
    api.step("trial", "passed")
    assert "reviewNeeded" not in api.state()["adoptions"][0]
    api.manager.cfg.policy = {"checks": 4, "interval": 2}
    assert api.state()["adoptions"][0]["reviewNeeded"] == "trial"
    assert api.service.actions == ["trial"]
