"""Focused Compose adoption checks with no actual engine or service access."""

from __future__ import annotations

import json
from types import SimpleNamespace

import pytest

from fastlog import adopt_compose as adapter
from fastlog import compose
from fastlog.engine import DeployError
from fastlog.engine_io import Endpoint

IMAGE = "sha256:" + "a" * 64
REF = "python@sha256:" + "b" * 64
HOST = dict(transport="local")


@pytest.fixture
def spec(tmp_path):
    root = tmp_path.resolve() / "project"
    root.mkdir()
    (root / "compose.yaml").write_text("services: {api: {image: 'python:3.12-slim'}}")
    return dict(
        id="orders",
        name="Orders",
        host="local",
        account="demo",
        env="测试",
        kind="compose",
        directory=str(root),
        port=18081,
        internalPort=8080,
        version="/version",
        release="3.12",
        health="/ready",
        project="shop",
        service="api",
        files=["compose.yaml"],
        managed_override="compose.fastlog.yaml",
        profiles=[],
        env_file="",
        platform="linux/amd64",
        repository="python",
    )


def _container(s, service, ident, port):
    labels = {
        compose.LABEL + k: v
        for k, v in {
            "project": "shop",
            "service": service,
            "project.working_dir": s["directory"],
            "project.config_files": s["directory"] + "/compose.yaml",
            "oneoff": "False",
        }.items()
    }
    return dict(
        Id=ident * 64,
        Image=IMAGE,
        Config={
            "Labels": labels,
            "Image": "python:3.12-slim",
            "Env": ["PRIVATE=not-public"],
        },
        HostConfig={},
        NetworkSettings={"Ports": {"8080/tcp": [{"HostPort": str(port)}]}},
    )


def test_discover_filters_by_root_and_returns_multiple_candidates(spec, monkeypatch):
    items = [_container(spec, "api", "a", 18081), _container(spec, "admin", "c", 18082)]

    def run(fs, args, desc):
        if args[:2] == ["container", "ls"]:
            assert (
                args[-1]
                == "label=com.docker.compose.project.working_dir=" + spec["directory"]
            )
            return "\n".join(i["Id"] for i in items)
        assert args == ["container", "inspect", *[i["Id"] for i in items]]
        return json.dumps(items)

    monkeypatch.setattr(compose, "_run", run)
    minimal = {
        **spec,
        "service": "",
        "project": "",
        "repository": "",
        "files": [],
        "port": 0,
        "internalPort": 0,
    }
    data = adapter.discover(minimal, HOST)
    assert len(data["_candidates"]) == 2 and "not-public" not in str(data)
    assert adapter.discover({**minimal, "port": 18081}, HOST) == spec
    items[0]["Config"]["Labels"][compose.LABEL + "project.config_files"] = (
        "/different/compose.yaml"
    )
    with pytest.raises(ValueError, match="确认目录"):
        adapter.discover({**minimal, "port": 18081}, HOST)


def test_original_tag_and_pinned_digest_must_match_the_same_local_image(monkeypatch):
    p = SimpleNamespace(repo="python", fs=object(), image=lambda ref: {"Id": IMAGE})
    info = dict(Id=IMAGE, RepoDigests=[REF])
    monkeypatch.setattr(adapter, "_image", lambda fs, ref: info)
    assert adapter._pin(p, "python:3.12-slim", IMAGE)[0] == REF
    info["RepoDigests"] = ["other@sha256:" + "c" * 64]
    with pytest.raises(ValueError, match="本地仓库摘要"):
        adapter._pin(p, "python:3.12-slim", IMAGE)
    info["Id"] = "sha256:" + "f" * 64
    with pytest.raises(ValueError, match="漂移"):
        adapter._pin(p, "python:3.12-slim", IMAGE)


def test_rejects_extra_inputs_before_compose_expansion(spec):
    with Endpoint({}, HOST) as fs:
        project, _ = adapter._projects(adapter._app(spec), fs)
        project.files[0].write_text("include: [../other.yaml]")
        with pytest.raises(ValueError, match="include"):
            adapter._inputs(project)
        project.files[0].write_text("services: {api: {env_file: ../other.env}}")
        with pytest.raises(ValueError, match="外部配置"):
            adapter._inputs(project)


def test_only_exact_owned_overlay_can_be_removed(spec):
    with Endpoint({}, HOST) as fs:
        _, project = adapter._projects(adapter._app(spec), fs)
        data = adapter._body(spec, REF)
        project.override.write_text("services: {}")
        with pytest.raises(FileExistsError):
            adapter._write(project, data)
        with pytest.raises(ValueError, match="拒绝移除"):
            adapter._erase(project, data)
        assert project.override.read_text() == "services: {}"
        assert not list(project.root.glob(".fastlog-*.tmp"))


@pytest.mark.parametrize(
    "problem",
    [
        "mount",
        "volume",
        "entrypoint",
        "port",
        "dependency",
        "privileged",
        "namespace",
        "command",
    ],
)
def test_non_reproducible_service_is_never_started(spec, problem):
    api = _container(spec, "api", "a", 18081)
    svc = {"ports": [dict(target=8080, published="18081")]}
    image = {"Config": {}}
    if problem == "mount":
        api["Mounts"] = [{"Type": "bind"}]
    elif problem == "volume":
        image["Config"]["Volumes"] = {"/data": {}}
    elif problem == "entrypoint":
        api["Config"]["Entrypoint"] = ["mismatch"]
    elif problem == "dependency":
        svc["depends_on"] = {"worker": {"required": True}}
    elif problem == "privileged":
        api["HostConfig"]["Privileged"] = True
    elif problem == "namespace":
        api["HostConfig"]["NetworkMode"] = "host"
    elif problem == "command":
        svc["command"] = api["Config"]["Cmd"] = ["python", "-c", "print('unreviewed')"]
    else:
        spec["port"] = 18082
    with pytest.raises(ValueError):
        adapter._check_service(spec, svc, api, image, {})


def test_freshness_checked_after_trial_even_if_sandbox_failed(spec, monkeypatch):
    calls = []

    def same(*args):
        calls.append("snapshot")
        return dict(imageId=IMAGE, argv=[])

    def sandbox(fs, image, port, argv):
        assert image == IMAGE and port == 8080 and not argv
        raise ValueError("isolated failure")

    monkeypatch.setattr(adapter, "_same", same)
    ctx = SimpleNamespace(note=lambda msg: None, sandbox=sandbox)
    with pytest.raises(ValueError, match="isolated failure"):
        adapter.trial(spec, HOST, dict(canTrial=True), ctx)
    assert calls == ["snapshot", "snapshot"]


def test_undo_refuses_different_business_image_before_any_write(spec, monkeypatch):
    base = dict(
        identity="docker:engine/shop", stable="before", imageId=IMAGE, image=REF
    )
    snapshot = dict(engine=base["identity"], stable="after", imageId=IMAGE, ref=REF)
    monkeypatch.setattr(adapter, "_snapshot", lambda *args: snapshot)
    with pytest.raises(DeployError) as failure:
        adapter.undo(spec, HOST, {}, base, object())
    assert failure.value.recovery == "unchanged"
    assert adapter.reconcile(spec, HOST, {}, base, object()) == "unknown"


def test_recoverable_health_failure_requires_a_confirmed_container_identity():
    labels = {compose.LABEL + "config-hash": "known"}
    item = dict(
        Id="d" * 64,
        Image=IMAGE,
        Config=dict(Image=REF, Labels=labels),
        State=dict(Status="exited", StartedAt="started"),
    )
    project = SimpleNamespace(
        a={"timeout": 2},
        containers=lambda strict: (item, {}),
        config_hash=lambda: "known",
    )
    baseline = {"imageId": IMAGE, "image": REF}
    with pytest.raises(adapter._NotReady) as exc:
        adapter._ready(project, {"others": {}}, baseline, True)
    assert exc.value.origin == compose._origin(item)
    labels[compose.LABEL + "config-hash"] = "changed"
    with pytest.raises(ValueError, match="摘要不匹配"):
        adapter._ready(project, {"others": {}}, baseline, True)
