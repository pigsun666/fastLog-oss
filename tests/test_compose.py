"""Exercise real file transitions while faking only Docker's narrow CLI contract."""

import json

import pytest
import yaml

from fastlog import compose
from fastlog.engine import DeployError
from fastlog.engine_io import Endpoint

HOST = {"transport": "local"}
REPO = "registry.example.com/shop/api"
OLD = REPO + "@sha256:" + "a" * 64
NEW = REPO + "@sha256:" + "b" * 64
SIBLING = "registry.example.com/shop/worker@sha256:" + "c" * 64


class Docker:
    def __init__(self, path):
        self.app = dict(
            publish=True,
            control=True,
            timeout=1,
            version="/version",
            delivery=dict(repository=REPO, platform="linux/amd64"),
            runtime=dict(
                project="shop",
                directory=str(path),
                files=["compose.yaml"],
                service="api",
                profiles=[],
                managed_override="compose.fastlog.yaml",
            ),
        )
        self.path = path
        self.override = path / "compose.fastlog.yaml"
        self.files = str(path / "compose.yaml") + "," + str(self.override)
        self.spec = {"services": {"api": {"image": OLD}, "worker": {"image": SIBLING}}}
        self.override.write_text(yaml.safe_dump(self.spec))
        (path / "compose.yaml").write_text("services: {}")
        self.images = {OLD: self.image(OLD, "d")}
        self.commands = []
        self.up = []
        self.active = OLD
        self.running = True
        self.sibling_start = "2026-01-01"
        self.fail = ""
        self.options = {}

    @staticmethod
    def image(ref, code):
        return dict(
            Id="sha256:" + code * 64,
            Os="linux",
            Architecture="amd64",
            RepoDigests=[ref],
            Config=dict(Env=["TOPSECRET"], User="123"),
        )

    def model(self):
        spec = yaml.safe_load(self.override.read_bytes())
        spec["services"]["api"].update(
            environment={"secret": "TOPSECRET"}, **self.options
        )
        spec["name"] = "shop"
        return spec

    def container(self, service, cid):
        target = service == "api"
        ref = self.active if target else SIBLING
        labels = {
            compose.LABEL + k: v
            for k, v in {
                "service": service,
                "project": "shop",
                "project.working_dir": str(self.path),
                "project.config_files": self.files,
                "config-hash": "f" * 64,
                "oneoff": "False",
            }.items()
        }
        return dict(
            Id=cid,
            Image=("sha256:" + ("d" if ref == OLD else "e") * 64)
            if target
            else "ignored",
            State=dict(
                Status="running" if self.running or not target else "exited",
                StartedAt="2026-05-11" if target else self.sibling_start,
            ),
            Config=dict(Labels=labels, Image=ref),
        )

    def run(self, args, stdin):
        self.commands.append(args)

        def ok(data):
            return 0, json.dumps(data)

        if args[0] == "info":
            return 0, "engine-001"
        if args[0] == "compose":
            if "up" in args:
                assert args[-7:] == [
                    "up",
                    "-d",
                    "--no-deps",
                    "--no-build",
                    "--pull",
                    "never",
                    "api",
                ]
                self.active = self.model()["services"]["api"]["image"]
                self.up.append(self.active)
                if self.fail == "lost":
                    raise ConnectionError("unknown")
                if self.fail == "sibling":
                    self.sibling_start = "different"
                if self.fail == "external":
                    self.override.write_text(self.override.read_text() + "# changed\n")
                return 0, ""
            assert "config" in args
            if "--hash" in args:
                return 0, "api " + "f" * 64
            if "--services" in args:
                return 0, "api\nworker\n"
            spec = self.model()
            if stdin:
                spec["services"]["api"].update(json.loads(stdin)["services"]["api"])
                if self.fail == "scope":
                    spec["services"]["worker"]["image"] = NEW
            return ok(spec)
        if args[:2] == ["buildx", "imagetools"]:
            return 0, "Digest: sha256:" + "b" * 64 + "\nPlatforms:"
        if args[:2] == ["container", "ls"]:
            ids = ["1" * 64 if self.active == OLD else "2" * 64]
            if "--filter" in args and not args[-1].endswith("service=api"):
                ids.append("3" * 64)
            return 0, "\n".join(ids)
        if args[:2] == ["container", "inspect"]:
            return ok(
                [
                    self.container("worker" if i[0] == "3" else "api", i)
                    for i in args[2:]
                ]
            )
        if args[:2] == ["container", "logs"]:
            return 0, "orders READY"
        if args[:2] in (["container", "start"], ["container", "stop"]):
            self.running = args[1] == "start"
            return 0, ""
        if args[:2] == ["image", "inspect"]:
            if args[2] not in self.images:
                return 1, "TOPSECRET"
            return ok([self.images[args[2]]])
        if args[:2] == ["image", "pull"]:
            assert args[-1] == NEW
            self.images[NEW] = self.image(NEW, "e")
            return 0, ""
        raise AssertionError(args)

    def prepare(self):
        old = compose.inspect(self.app, HOST)["current"]
        old["version"] = "1.4.2"
        raw = self.override.read_bytes()
        plan = compose.preview(self.app, HOST, dict(image="1.5.0"), None)
        assert not any("pull" in cmd for cmd in self.commands)
        target = compose.prepare(
            self.app, HOST, plan, None, None, "task", lambda t: None
        )
        assert self.override.read_bytes() == raw
        assert "TOPSECRET" not in json.dumps([old, plan, target])
        assert not self.up
        return old, target


@pytest.fixture
def docker(tmp_path, monkeypatch):
    d = Docker(tmp_path)

    def run(fs, args, timeout=20, *, limit=4096, stdin=None):
        prefix = compose.docker(fs)
        assert args[: len(prefix)] == prefix
        return d.run(args[len(prefix) :], stdin)

    monkeypatch.setattr(Endpoint, "command", run)
    return d


def test_publish_and_targeted_rollback(docker):
    a = docker.app
    assert compose.discover(a, HOST) == ["api", "worker"]
    old, new = docker.prepare()
    versions = []
    compose.validate(a, HOST, new)
    compose.switch(a, HOST, old, new, "t", lambda t: None, versions.append)
    assert docker.active == NEW
    # Another service is independently updated between publish and rollback.
    spec = yaml.safe_load(docker.override.read_bytes())
    other = SIBLING.replace("c" * 64, "d" * 64)
    spec["services"]["worker"]["image"] = other
    docker.override.write_text(yaml.safe_dump(spec))
    compose.validate(a, HOST, old)
    compose.switch(a, HOST, new, old, "t", lambda t: None, versions.append)
    assert docker.up == [NEW, OLD]
    assert versions == ["1.5.0", "1.4.2"]
    assert docker.model()["services"]["worker"]["image"] == other


@pytest.mark.parametrize(
    "fault,expected",
    [
        ("lost", "manual"),
        ("external", "manual"),
        ("sibling", "manual"),
        ("health", "restored"),
        ("both", "manual"),
    ],
)
def test_bad_switch(docker, fault, expected):
    old, new = docker.prepare()
    docker.fail = fault

    def verify(version):
        if version == "1.5.0" or fault == "both":
            raise RuntimeError("HTTP 503")

    with pytest.raises(DeployError) as failure:
        compose.switch(docker.app, HOST, old, new, "x", lambda t: None, verify)
    assert failure.value.recovery == expected
    assert docker.up == ([NEW, OLD] if fault in {"health", "both"} else [NEW])
    if fault == "external":
        assert "# changed" in docker.override.read_text()


def test_control_logs_without_adoption(docker):
    docker.app["publish"] = False
    docker.override.unlink()
    assert compose.inspect(docker.app, HOST)["state"] == "running"
    assert compose.control(docker.app, HOST, "stop") == "stopped"
    assert compose.control(docker.app, HOST, "start") == "running"
    assert "orders READY" in compose.logs(docker.app, HOST, 100, 600)
    assert docker.commands[-1][-1] == "1" * 64


@pytest.mark.parametrize(
    "options",
    [
        {"build": {"context": "."}},
        {"volumes": [{"target": "/data"}]},
        {"scale": 2},
        {"network_mode": "service:worker"},
        {"post_start": [{"command": "migrate"}]},
    ],
)
def test_reject_unsafe_service(docker, options):
    docker.options = options
    with pytest.raises(ValueError):
        compose.inspect(docker.app, HOST)
    assert not docker.up


def test_reject_compose_drift_and_lost_rollback(docker):
    a = docker.app
    docker.fail = "scope"
    with pytest.raises(ValueError):
        compose.preview(a, HOST, dict(image="1.5.0"), None)
    docker.fail = ""
    old, new = docker.prepare()
    docker.images[NEW]["Config"]["User"] = "0"
    with pytest.raises(ValueError):
        compose.validate(a, HOST, new)
    del docker.images[OLD]
    with pytest.raises(DeployError) as error:
        compose.switch(a, HOST, old, new, "x", lambda t: None, lambda v: None)
    assert error.value.recovery == "unchanged"
    assert not docker.up


def test_override_syntax():
    for body in (
        b"services: &s {api: {image: latest}}",
        b"services:\n  api: {}\n  api: {}\n",
        b"services:\n  api: {image: latest}\n",
        b"services:\n  api: {build: .}\n",
    ):
        with pytest.raises(ValueError):
            compose._override(body, "api")


def test_environment_modification_invalidates_prepared_snapshot(docker):
    docker.app["runtime"]["env_file"] = ".env"
    env = docker.path / ".env"
    env.write_text("NOT_RENDERED=keep_private\n")
    plan = compose.preview(docker.app, HOST, {"image": "1.5.0"}, None)
    assert "keep_private" not in json.dumps(plan)
    env.write_text("NOT_RENDERED=changed\n")
    with pytest.raises(ValueError, match="项目已变化"):
        compose.prepare(docker.app, HOST, plan, None, None, "test", lambda t: None)
    assert not docker.up


def test_unexpected_target_recreation_stops_automatic_rollback(docker, monkeypatch):
    old, new = docker.prepare()
    original = docker.container

    def changed(name, cid):
        result = original(name, cid)
        if name == "api":
            result["State"]["StartedAt"] = "restarted outside this task"
        return result

    def verify(version):
        monkeypatch.setattr(docker, "container", changed)
        raise RuntimeError("HTTP 503")

    with pytest.raises(DeployError) as err:
        compose.switch(docker.app, HOST, old, new, "test", lambda t: None, verify)
    assert err.value.recovery == "manual"
    assert docker.up == [NEW]
